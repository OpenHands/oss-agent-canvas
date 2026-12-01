"""
OHE SaaS feature-preview smoke + auth verification automation.

Given a deploy-repo feature PR number, drive a real browser through:
  1. Preflight: the preview app URL is reachable (HTTP 200).
  2. Positive login: Keycloak username/password login as the seeded member,
     assert the home screen loads, assert the session survives a reload,
     and prove backend integration by starting a conversation.
  3. Negative auth case: a wrong-password login is rejected by Keycloak.

Screenshots and a structured run log are written to ./evidence. A concise
pass/fail summary is printed and posted as the run status_detail.

Credential handling: PREVIEW_TEST_EMAIL / PREVIEW_TEST_USERNAME /
PREVIEW_TEST_PASSWORD are read from the environment (injected by the
automation runtime as the seeded test identity). They are NEVER printed,
logged, or written to artifacts. Before any screenshot, the email is masked
in the DOM wherever it renders (Keycloak username field, settings footer).
PREVIEW_ADMIN_EMAIL / PREVIEW_ADMIN_USERNAME / PREVIEW_ADMIN_PASSWORD are
an optional separate instance-admin identity resolved the
same way and subject to the same never-echo rule; absent == not provisioned.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# On a fleet VM the seed creates that org without a LiteLLM team, so the install's built-in LLM has a key
# only in the member's personal org, which the org switcher names this.
PERSONAL_WORKSPACE = "Personal Workspace"

EVIDENCE_DIR = Path("evidence")
RUN_LOG: dict = {"steps": []}
STARTED_AT = datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Automation plumbing: secrets + completion callback.                          #
# --------------------------------------------------------------------------- #
def get_secret(name: str) -> str:
    """Fetch a named secret from the agent server (local Canvas) or cloud API."""
    url = os.environ.get("AGENT_SERVER_URL", "").rstrip("/")
    key = os.environ.get("SESSION_API_KEY") or os.environ.get("OH_SESSION_API_KEYS_0", "")
    if url:  # local Agent Canvas
        url = f"{url}/api/settings/secrets/{name}"
    else:  # OpenHands Cloud / Enterprise
        api = os.environ["OPENHANDS_CLOUD_API_URL"].rstrip("/")
        url = f"{api}/api/v1/sandboxes/{os.environ['SANDBOX_ID']}/settings/secrets/{name}"
    with urllib.request.urlopen(
        urllib.request.Request(url, headers={"X-Session-API-Key": key})
    ) as r:
        return r.read().decode().strip()


def _callback_api_key() -> str:
    return os.environ.get("AUTOMATION_CALLBACK_API_KEY") or os.environ.get("OPENHANDS_API_KEY", "")


def report_phase(phase: str) -> None:
    """Update the run's current_phase (shown in the UI run list).

    Best-effort: failures here must never mask the real result.
    """
    url = os.environ.get("AUTOMATION_PHASE_URL", "")
    if not url:
        return
    body = {"phase": phase[:280]}  # guard against unreasonable length
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_callback_api_key()}",
        },
    )
    try:
        urllib.request.urlopen(req)
    except Exception as exc:
        print(f"phase report error (non-fatal): {exc}", file=sys.stderr)


def fire_callback(status: str = "COMPLETED", error: str | None = None,
                  task_outcome: dict | None = None) -> None:
    """Signal run completion. MUST be called on every exit path.

    The run-complete schema is additionalProperties: false and accepts
    ``task_outcome`` (arbitrary object) for the structured result — not
    ``status_detail``, which the API rejects with HTTP 422.
    """
    url = os.environ.get("AUTOMATION_CALLBACK_URL", "")
    if not url:
        return
    body: dict = {"status": status, "run_id": os.environ.get("AUTOMATION_RUN_ID", "")}
    if error:
        body["error"] = error
    if task_outcome:
        body["task_outcome"] = task_outcome
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_callback_api_key()}",
        },
    )
    try:
        urllib.request.urlopen(req)
    except Exception as exc:  # callback is best-effort; never mask the real error
        print(f"callback error (non-fatal): {exc}", file=sys.stderr)


# --------------------------------------------------------------------------- #
# Input + config resolution.                                                   #
# --------------------------------------------------------------------------- #
def result_for(exc: Exception) -> str:
    """`could-not-run` when no check could start (setup, settings, credentials), else `fail`."""
    return "could-not-run" if isinstance(exc, (SetupError, ValueError)) else "fail"


class SetupError(RuntimeError):
    """The smoke could not start: the target is unreachable or the tools are missing. No check ran, so this is not a FAIL."""


def resolve_target() -> tuple[str, str, str, str, str]:
    """(label, app URL, auth URL, Keycloak login URL, test org id) of the deployment to test.

    The runner sets PREVIEW_TARGET, PREVIEW_APP_URL, PREVIEW_AUTH_URL, PREVIEW_LOGIN_URL and
    PREVIEW_TEST_ORG_ID. The org is the one the seeded test member belongs to.
    """
    names = ("PREVIEW_TARGET", "PREVIEW_APP_URL", "PREVIEW_AUTH_URL", "PREVIEW_LOGIN_URL", "PREVIEW_TEST_ORG_ID")
    missing = [name for name in names if not os.environ.get(name, "").strip()]
    if missing:
        raise ValueError(f"Set {', '.join(missing)}; the runner's smoke command sets them.")
    target, app_url, auth_url, login_url, org_id = (os.environ[name].strip() for name in names)
    return target, app_url.rstrip("/"), auth_url.rstrip("/"), login_url, org_id


def resolve_credentials() -> tuple[str, str, str]:
    """
    Return (email, username, password) for the seeded preview member.
    Read from env (injected at runtime); fall back to stored secrets.
    Never log these.
    """
    email = os.environ.get("PREVIEW_TEST_EMAIL") or get_secret("PREVIEW_TEST_EMAIL")
    username = (
        os.environ.get("PREVIEW_TEST_USERNAME")
        or get_secret("PREVIEW_TEST_USERNAME")
        or email  # registrationEmailAsUsername=true: username MUST equal email
    )
    password = os.environ.get("PREVIEW_TEST_PASSWORD") or get_secret("PREVIEW_TEST_PASSWORD")
    if not email or not password:
        raise ValueError("Seeded preview credentials are not configured")
    if username != email:
        # The realm is email-as-username; a mismatched username logs in as
        # user_not_found. Fail loudly rather than burn a Keycloak rejection.
        raise ValueError("PREVIEW_TEST_USERNAME must equal PREVIEW_TEST_EMAIL")
    return email, username, password


def resolve_admin_credentials() -> tuple[str, str, str] | None:
    """
    Return (email, username, password) for the seeded preview instance-admin
    identity, or None when the admin identity is not provisioned for this run.

    The member identity from resolve_credentials() is non-admin by design
    (the seed job refuses privileged super roles for it). Admin-gated
    endpoints (e.g. instance-admin quota routes) cannot be exercised with it;
    only a non-admin 403 is observable. The admin identity is a separate
    seeded user provisioned alongside the member so privileged happy paths and
    org-bound-API-key rejection can be tested.

    Read from env (injected at runtime); fall back to stored secrets. Never
    log these. Returns None (not a raise) so a run that does not need admin
    access proceeds normally; callers that do need it treat None as a missing
    prerequisite and mark the affected check skipped.
    """
    email = os.environ.get("PREVIEW_ADMIN_EMAIL") or _safe_get_secret("PREVIEW_ADMIN_EMAIL")
    if not email:
        return None
    username = (
        os.environ.get("PREVIEW_ADMIN_USERNAME")
        or _safe_get_secret("PREVIEW_ADMIN_USERNAME")
        or email  # registrationEmailAsUsername=true: username MUST equal email
    )
    password = os.environ.get("PREVIEW_ADMIN_PASSWORD") or _safe_get_secret("PREVIEW_ADMIN_PASSWORD")
    if not password:
        return None
    if username != email:
        raise ValueError("PREVIEW_ADMIN_USERNAME must equal PREVIEW_ADMIN_EMAIL")
    return email, username, password


def on_fleet_vm() -> bool:
    """The runner sets PREVIEW_ON_FLEET_VM=1 in the smoke command for a fleet VM, not for a feature preview."""
    return os.environ.get("PREVIEW_ON_FLEET_VM", "").strip() == "1"


def _safe_get_secret(name: str) -> str:
    """get_secret() wrapper that swallows retrieval errors (best-effort)."""
    try:
        return get_secret(name)
    except Exception:
        return ""


# --------------------------------------------------------------------------- #
# Evidence helpers.                                                            #
# --------------------------------------------------------------------------- #
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def step(name: str, status: str, detail: str = "", **extra) -> None:
    entry = {"step": name, "status": status, "timestamp": now_iso()}
    if detail:
        entry["detail"] = detail
    entry.update(extra)
    RUN_LOG["steps"].append(entry)
    marker = "PASS" if status == "pass" else "FAIL"
    print(f"[{marker}] {name}: {detail}" if detail else f"[{marker}] {name}")
    # Push live progress to the UI run list (best-effort).
    passed = sum(1 for s in RUN_LOG["steps"] if s["status"] == "pass")
    failed = sum(1 for s in RUN_LOG["steps"] if s["status"] == "fail")
    report_phase(f"{RUN_LOG.get('target','?')}: {passed} pass / {failed} fail — {name}")


def screenshot(page, name: str) -> str:
    path = EVIDENCE_DIR / f"{name}.png"
    page.screenshot(path=str(path), full_page=False)
    RUN_LOG.setdefault("screenshots", []).append(str(path))
    return str(path)


def mask_secrets(page, email: str) -> None:
    """
    Mask the seeded email wherever it renders in the DOM before a screenshot:
      - the Keycloak #username input (Keycloak prefills it after a failed login)
      - the #password input (clears the typed value)
      - any element whose text contains the email (e.g. settings sidebar footer)
    Safe to call after a form submit: the flow has already read the values, so
    mutating the DOM only affects the captured image.
    """
    if not email:
        return
    try:
        page.evaluate(
            """(email) => {
                const mask = '••••@••••';
                const u = document.querySelector('#username');
                if (u) { u.value = mask; u.dispatchEvent(new Event('input', {bubbles: true})); }
                const p = document.querySelector('#password');
                if (p) { p.value = ''; p.dispatchEvent(new Event('input', {bubbles: true})); }
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                const targets = [];
                let n;
                while ((n = walker.nextNode())) {
                    if (n.nodeValue && n.nodeValue.includes(email)) targets.push(n);
                }
                for (const t of targets) t.nodeValue = t.nodeValue.split(email).join(mask);
            }""",
            email,
        )
    except Exception as exc:
        # Masking is a defense-in-depth; a failure here must not fail the run,
        # but it is recorded so the evidence can be audited.
        print(f"warn: secret masking failed for screenshot: {exc}", file=sys.stderr)


# --------------------------------------------------------------------------- #
# Preflight.                                                                   #
# --------------------------------------------------------------------------- #
def system_chromium() -> str | None:
    """setup.sh skips the Playwright browser download when one of these exists."""
    for name in ("chromium", "chromium-browser", "google-chrome"):
        path = shutil.which(name)
        if path:
            return path
    return None


def preflight(app_url: str) -> None:
    try:
        with urllib.request.urlopen(app_url, timeout=30) as r:
            code = r.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except Exception as exc:
        raise SetupError(f"preflight: preview not reachable at {app_url}: {exc}")
    if code != 200:
        raise SetupError(
            f"preflight: {app_url} returned HTTP {code}; preview not reachable / not yet deployed"
        )
    step("preflight", "pass", f"{app_url} -> 200", app_url=app_url)


# --------------------------------------------------------------------------- #
# Browser flow.                                                                #
# --------------------------------------------------------------------------- #
def install_route_guard(page, allowed_origins: list[str]) -> None:
    """
    Abort any navigation that leaves the approved preview origins, mirroring
    loginToPreviewOrigin's guard. Off-origin subresources (fonts, analytics)
    are aborted silently; only an off-origin *navigation* fails the flow.
    """
    def is_allowed(url: str) -> bool:
        try:
            parsed = urllib.parse.urlparse(url)
        except Exception:
            return False
        origin = f"{parsed.scheme}://{parsed.hostname}"
        if origin not in allowed_origins:
            return False
        host = parsed.hostname or ""
        if host.startswith("auth.") or ".auth." in host:
            if not (parsed.path.startswith("/realms/") or parsed.path.startswith("/resources/")):
                return False
        return True

    def guard(route):
        req = route.request
        if not is_allowed(req.url):
            if req.is_navigation_request():
                raise RuntimeError(
                    f"preview login blocked an unapproved origin: {req.url}"
                )
            try:
                route.abort("blockedbyclient")
            except Exception:
                pass
            return
        try:
            route.fallback()
        except Exception:
            pass

    page.context.route("**/*", guard)


def keycloak_login(page, email: str, password: str, *, wrong_password: bool = False) -> str:
    """
    Drive the Keycloak native login form. Returns the outcome:
      'success'        — browser left /realms/ (login accepted)
      'invalid-creds'  — Keycloak re-rendered the form with an error (rejected)
      'timeout'        — neither signal fired in time
    With wrong_password=True the caller asserts 'invalid-creds'. The page is already on the
    Keycloak form.
    """
    username_field = page.locator("#username")
    try:
        username_field.wait_for(state="visible", timeout=30_000)
    except Exception as exc:
        raise RuntimeError(
            "Keycloak login form did not appear; browser is on "
            f"{page.url}."
        ) from exc

    page.locator("#password").fill(password if not wrong_password else password + "-wrong")
    username_field.fill(email)
    page.locator("#kc-login").click()

    # Race: leaving /realms/ (success) vs. the invalid-creds error (rejected).
    # Use a short polling loop on the sync API so we don't mix asyncio in.
    invalid = page.get_by_text(re.compile(r"invalid username or password", re.I))
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if "/realms/" not in page.url:
            return "success"
        try:
            if invalid.is_visible(timeout=250):
                return "invalid-creds"
        except Exception:
            pass
    return "timeout"


def use_personal_workspace(page) -> None:
    """Pick the member's Personal Workspace in the sidebar's org switcher, as a user would."""
    from playwright.sync_api import expect

    switcher = page.get_by_test_id("backend-selector").locator("input").first
    switcher.click()
    page.get_by_role("option", name=PERSONAL_WORKSPACE).first.click()
    try:
        expect(switcher).to_have_value(PERSONAL_WORKSPACE, timeout=15_000)
        expect(page.get_by_test_id("home-llm-not-configured-banner")).to_be_hidden(timeout=30_000)
    except AssertionError as exc:
        raise RuntimeError(f"positive:workspace: {PERSONAL_WORKSPACE} did not become usable: {exc}") from exc
    step("positive:workspace", "pass", f"{PERSONAL_WORKSPACE} picked in the org switcher; no LLM setup warning")


def positive_flow(page, app_url: str, org_id: str, email: str, password: str, personal_workspace: bool = False) -> None:
    # --- Login ---
    outcome = keycloak_login(page, email, password)
    if outcome != "success":
        raise RuntimeError(f"positive login failed: Keycloak outcome={outcome}")
    page.wait_for_url(lambda u: "/realms/" not in u, timeout=30_000)
    step("positive:login", "pass", "Keycloak login accepted")

    # --- Home screen ---
    page.get_by_test_id("home-screen").wait_for(state="visible", timeout=30_000)
    page.get_by_test_id("home-chat-launcher").wait_for(state="visible", timeout=30_000)
    mask_secrets(page, email)
    screenshot(page, "01_home")
    step("positive:home", "pass", "home-screen + chat-launcher visible")

    # --- Backend integration: /api/organizations/{org}/me ---
    me_url = f"{app_url}/api/organizations/{org_id}/me"
    resp = page.request.get(me_url)
    if resp.status != 200:
        raise RuntimeError(f"backend integration: {me_url} returned {resp.status}")
    identity = resp.json()
    if str(identity.get("email", "")).lower() != email.lower():
        raise RuntimeError("backend integration: /me email mismatch")
    if identity.get("role") != "member":
        raise RuntimeError(f"backend integration: role={identity.get('role')!r}, expected 'member'")
    step("positive:backend", "pass", f"/me 200, role=member, org={org_id}")

    if personal_workspace:
        use_personal_workspace(page)

    # --- Reload survival ---
    page.reload()
    page.get_by_test_id("home-screen").wait_for(state="visible", timeout=30_000)
    mask_secrets(page, email)
    screenshot(page, "02_after_reload")
    step("positive:reload", "pass", "login survived reload")

    # --- Start a conversation (proves backend write path) ---
    chat_input = page.get_by_test_id("chat-input")
    chat_input.click()
    chat_input.press_sequentially("preview smoke: confirm backend integration")
    page.get_by_test_id("submit-button").wait_for(state="visible", timeout=15_000)
    page.get_by_test_id("submit-button").click()
    page.wait_for_url(re.compile(r"/conversations/[^/]+"), timeout=60_000)
    mask_secrets(page, email)
    screenshot(page, "03_conversation")
    step("positive:conversation", "pass", f"conversation created at {page.url}")


def negative_flow(browser, app_url: str, email: str, password: str, allowed_origins: list[str], login_url: str) -> None:
    # A fresh browser context is mandatory: the positive flow left a valid
    # keycloak_auth cookie, so reusing that context would skip the login screen
    # and land on /canvas, where there is no login form. The negative case must
    # start from an unauthenticated state.
    context = browser.new_context(
        viewport={"width": 1280, "height": 900},
        ignore_https_errors=True,
    )
    context.set_default_timeout(30_000)
    try:
        page = context.new_page()
        install_route_guard(page, allowed_origins)
        page.goto(login_url, wait_until="domcontentloaded")
        outcome = keycloak_login(page, email, password, wrong_password=True)
        mask_secrets(page, email)
        screenshot(page, "04_negative_rejection")
        if outcome != "invalid-creds":
            raise RuntimeError(
                f"negative case: expected Keycloak rejection, got outcome={outcome}"
            )
        step("negative:rejected", "pass", "wrong-password login rejected by Keycloak")
    finally:
        context.close()


# --------------------------------------------------------------------------- #
# Main.                                                                        #
# --------------------------------------------------------------------------- #
def main() -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    target, app_url, auth_url, login_url, org_id = resolve_target()
    allowed_origins = [app_url, auth_url]

    RUN_LOG.update({
        "target": target,
        "app_url": app_url,
        "auth_url": auth_url,
        "org_id": org_id,
        "started_at": STARTED_AT.isoformat(timespec="seconds"),
    })

    email, username, password = resolve_credentials()

    report_phase(f"{target}: starting smoke — preflight")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SetupError("playwright is not installed (setup.sh did not run?)") from exc

    preflight(app_url)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=system_chromium())
        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            ignore_https_errors=True,
        )
        # Bound the whole browser session so a stalled flow can't hang the run.
        context.set_default_timeout(30_000)

        page = context.new_page()
        install_route_guard(page, allowed_origins)
        page.goto(login_url, wait_until="domcontentloaded")

        positive_flow(page, app_url, org_id, email, password, personal_workspace=on_fleet_vm())
        negative_flow(browser, app_url, email, password, allowed_origins, login_url)

        context.close()
        browser.close()

    RUN_LOG["result"] = "pass"
    RUN_LOG["completed_at"] = now_iso()
    _write_evidence()
    summary = _summary()
    print(summary)
    passed = sum(1 for s in RUN_LOG["steps"] if s["status"] == "pass")
    failed = sum(1 for s in RUN_LOG["steps"] if s["status"] == "fail")
    report_phase(f"PASS — {RUN_LOG.get('target')}: {passed}/{passed+failed} steps")
    fire_callback("COMPLETED", task_outcome=RUN_LOG)


def _write_evidence() -> None:
    (EVIDENCE_DIR / "run-log.json").write_text(json.dumps(RUN_LOG, indent=2))


def _summary() -> str:
    steps = RUN_LOG.get("steps", [])
    passed = sum(1 for s in steps if s["status"] == "pass")
    failed = sum(1 for s in steps if s["status"] == "fail")
    result = RUN_LOG.get("result", "fail").replace("-", " ")
    lines = [
        f"PREVIEW SMOKE RESULT: {result.upper()}",
        f"Target: {RUN_LOG.get('target')}  App: {RUN_LOG.get('app_url')}",
        f"Steps: {passed} passed, {failed} failed",
    ]
    for s in steps:
        lines.append(f"  [{s['status'].upper():4}] {s['step']}: {s.get('detail','')}")
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        RUN_LOG["result"] = result_for(exc)
        RUN_LOG["error"] = str(exc)
        RUN_LOG["traceback"] = traceback.format_exc()
        RUN_LOG["completed_at"] = now_iso()
        try:
            _write_evidence()
        except Exception:
            pass
        label = RUN_LOG["result"].replace("-", " ").upper()
        print(f"PREVIEW SMOKE RESULT: {label}\nError: {exc}", file=sys.stderr)
        traceback.print_exc()
        report_phase(f"{label} — {RUN_LOG.get('target','?')}: {exc}"[:280])
        fire_callback("FAILED", error=str(exc), task_outcome=RUN_LOG)
        sys.exit(1)
