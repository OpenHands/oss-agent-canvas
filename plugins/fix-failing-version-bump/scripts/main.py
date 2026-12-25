"""
Fix Failing Version Bump - OpenHands Automation Script

Cron-polls one or more GitHub repositories for open pull requests authored by
dependabot (`dependabot[bot]`) whose CI is failing on the head commit, then
spawns an OpenHands conversation to diagnose and fix the failing checks and
push the fix to the dependabot branch.

With `auto_merge_dependabot` enabled, the poll also closes the loop: a
dependabot PR whose CI is green is approved and squash-merged when the change
is a version-only bump or a minimal companion fix, and otherwise a maintainer
is asked to review it, mirroring the code-review automation's handoff. Green
PRs whose CI was failing get here naturally: the pushed fix advances the head
SHA, the next poll sees the new key, and the green head is classified then.
There is no cap on how many green PRs a single poll merges.

The script is deterministic: PR discovery, dependabot authorship, CI-status
checks, merge-eligibility classification, dedup, and conversation lifecycle
are all handled in Python. The LLM is invoked only for the actual repair.

A fix is attempted at most once per (repo, PR, head SHA): pushing a new
version-bump commit by dependabot is new information and re-triggers the
attempt. A PR whose CI is still running is left alone this poll and retried
next time. Closed/merged PRs are dropped from state.

With `pin_bump_branch` set, the poll also looks after the rolling pull request
that the release bot keeps open from that branch to move a repository's pins of
upstream releases (the `bump-pins` workflow in OpenHands/release-actions). It
is fixed and merged the same way, under stricter rules: see "Pin bumps" below.

With `release_branches` naming a repository's release branch, the poll also
merges that repository's release pull request (release-please) once it would
ship a merged pin bump: see "Release pull requests" below.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlencode

# Configuration. The constants stay as the defaults and a config.json is
# the override. Two setup paths write that file:
#
#   - the agent-driven path substitutes these constants directly into a copy
#     of this script before packaging it;
#   - the plugin path packs this script unmodified and lets the host render
#     config.json, which the host points at with AUTOMATION_CONFIG_PATH.
#
# A declarative host cannot rewrite Python - its config schema admits data,
# not code - so config.json is the override rather than one path being
# expressed in terms of the other. See load_config() below.
DEFAULT_REPOS = [
    {"repo": "OpenHands/extensions"},
    {"repo": "OpenHands/OpenHands"},
    {"repo": "OpenHands/software-agent-sdk"},
    {"repo": "OpenHands/automation"},
    {"repo": "OpenHands/enterprise"},
]

DEFAULT_OPENHANDS_URL = "https://oss-agent-canvas.ngrok.dev"

# When False (default) the automation only fixes failing CI, exactly as
# before. When True, a dependabot PR with green CI is additionally approved
# and squash-merged if the diff is a version-only dependency bump or a
# minimal companion fix (bounded by the two thresholds below); anything
# larger is handed to a maintainer for review instead.
DEFAULT_AUTO_MERGE_DEPENDABOT = False
DEFAULT_MAINTAINERS: list[str] = []
DEFAULT_MINIMAL_FIX_MAX_FILES = 10
DEFAULT_MINIMAL_FIX_MAX_CHANGED_LINES = 100

# Pin bumps are off until `pin_bump_branch` names the branch the release bot's
# rolling pull request comes from. `handle_dependabot` turns the dependabot
# side off, so one deployment can do pin bumps only, on its own schedule.
DEFAULT_HANDLE_DEPENDABOT = True
DEFAULT_PIN_BUMP_BRANCH = ""
DEFAULT_PIN_BUMP_AUTHOR = "openhands-release-bot[bot]"
# Per repository ("owner/repo"): the files a pin bump is expected to change,
# and status checks that must pass on top of the ones the base branch requires.
DEFAULT_PIN_BUMP_FILES: dict[str, list[str]] = {}
DEFAULT_PIN_BUMP_CHECKS: dict[str, list[str]] = {}
# In a dry run a pin bump gets one comment per head saying what a live run
# would do. Nothing is approved, merged, requested or fixed.
DEFAULT_PIN_BUMP_DRY_RUN = False
# A pin-bump pull request carrying this label is left alone.
DEFAULT_HOLD_LABEL = "release: hold"

# Release pull requests are off for a repository until `release_branches` names
# the branch its release pull request comes from ("owner/repo" -> branch). The
# next two are per repository as well: the files a release is expected to
# change, and status checks that must pass on top of the ones the base branch
# requires.
DEFAULT_RELEASE_BRANCHES: dict[str, str] = {}
DEFAULT_RELEASE_FILES: dict[str, list[str]] = {}
DEFAULT_RELEASE_CHECKS: dict[str, list[str]] = {}
# In a dry run a release pull request gets one comment per head saying what a
# live run would do. Nothing is approved, merged or requested.
DEFAULT_RELEASE_DRY_RUN = False

REPOS = DEFAULT_REPOS
AUTO_MERGE_DEPENDABOT = DEFAULT_AUTO_MERGE_DEPENDABOT
MAINTAINERS: list[str] = list(DEFAULT_MAINTAINERS)
MINIMAL_FIX_MAX_FILES = DEFAULT_MINIMAL_FIX_MAX_FILES
MINIMAL_FIX_MAX_CHANGED_LINES = DEFAULT_MINIMAL_FIX_MAX_CHANGED_LINES
HANDLE_DEPENDABOT = DEFAULT_HANDLE_DEPENDABOT
PIN_BUMP_BRANCH = DEFAULT_PIN_BUMP_BRANCH
PIN_BUMP_AUTHOR = DEFAULT_PIN_BUMP_AUTHOR
PIN_BUMP_FILES: dict[str, list[str]] = dict(DEFAULT_PIN_BUMP_FILES)
PIN_BUMP_CHECKS: dict[str, list[str]] = dict(DEFAULT_PIN_BUMP_CHECKS)
PIN_BUMP_DRY_RUN = DEFAULT_PIN_BUMP_DRY_RUN
HOLD_LABEL = DEFAULT_HOLD_LABEL
RELEASE_BRANCHES: dict[str, str] = dict(DEFAULT_RELEASE_BRANCHES)
RELEASE_FILES: dict[str, list[str]] = dict(DEFAULT_RELEASE_FILES)
RELEASE_CHECKS: dict[str, list[str]] = dict(DEFAULT_RELEASE_CHECKS)
RELEASE_DRY_RUN = DEFAULT_RELEASE_DRY_RUN

CONFIG_FILENAME = os.environ.get("AUTOMATION_CONFIG_PATH") or "config.json"

# Config keys, paired with the type each must have. A wrong type is a hard
# error at import: the alternative is silently merging PRs with a boolean
# that never made it through as one.
_CONFIG_TYPES: dict[str, type] = {
    "repos": list,
    "maintainers": list,
    "auto_merge_dependabot": bool,
    "minimal_fix_max_files": int,
    "minimal_fix_max_changed_lines": int,
    "openhands_url": str,
    "handle_dependabot": bool,
    "pin_bump_branch": str,
    "pin_bump_author": str,
    "pin_bump_files": dict,
    "pin_bump_checks": dict,
    "pin_bump_dry_run": bool,
    "hold_label": str,
    "release_branches": dict,
    "release_files": dict,
    "release_checks": dict,
    "release_dry_run": bool,
}


def load_config(directory: Path | None = None) -> dict:
    """Return the rendered config shipped beside this script, or {} if absent.

    Only the keys above are read; anything else in the file is ignored, so a
    host may ship provenance there without this script caring.
    """
    path = (directory or Path(__file__).resolve().parent) / CONFIG_FILENAME
    if not path.is_file():
        return {}

    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{CONFIG_FILENAME} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise SystemExit(f"{CONFIG_FILENAME} must contain a JSON object")

    config = {}
    for key, expected in _CONFIG_TYPES.items():
        if key not in raw:
            continue
        value = raw[key]
        # bool is an int in Python, so an unguarded int check would accept
        # `"minimal_fix_max_files": true` and then silently clamp to it.
        if not isinstance(value, expected) or (
            expected is not bool and isinstance(value, bool)
        ):
            raise SystemExit(
                f"{CONFIG_FILENAME}: {key} must be {expected.__name__}, "
                f"got {type(value).__name__}"
            )
        config[key] = value
    if "repos" in config and not config["repos"]:
        raise SystemExit(f'{CONFIG_FILENAME}: repos must be a non-empty list of "owner/repo" entries')
    for key in ("minimal_fix_max_files", "minimal_fix_max_changed_lines"):
        if key in config and config[key] < 1:
            raise SystemExit(f"{CONFIG_FILENAME}: {key} must be at least 1")
    for key in ("pin_bump_files", "pin_bump_checks", "release_files", "release_checks"):
        for repo, names in config.get(key, {}).items():
            if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
                raise SystemExit(f'{CONFIG_FILENAME}: {key}["{repo}"] must be a list of strings')
    for repo, branch in config.get("release_branches", {}).items():
        if not isinstance(branch, str) or not branch:
            raise SystemExit(f'{CONFIG_FILENAME}: release_branches["{repo}"] must be a branch name')
    return config


def apply_config(directory: Path | None = None) -> None:
    """Load config.json beside this script into the module constants."""
    global REPOS, AUTO_MERGE_DEPENDABOT, MAINTAINERS
    global MINIMAL_FIX_MAX_FILES, MINIMAL_FIX_MAX_CHANGED_LINES
    global HANDLE_DEPENDABOT, PIN_BUMP_BRANCH, PIN_BUMP_AUTHOR, PIN_BUMP_FILES
    global PIN_BUMP_CHECKS, PIN_BUMP_DRY_RUN, HOLD_LABEL
    global RELEASE_BRANCHES, RELEASE_FILES, RELEASE_CHECKS, RELEASE_DRY_RUN

    config = load_config(directory)
    RELEASE_BRANCHES = config.get("release_branches", RELEASE_BRANCHES)
    RELEASE_FILES = config.get("release_files", RELEASE_FILES)
    RELEASE_CHECKS = config.get("release_checks", RELEASE_CHECKS)
    RELEASE_DRY_RUN = config.get("release_dry_run", RELEASE_DRY_RUN)
    HANDLE_DEPENDABOT = config.get("handle_dependabot", HANDLE_DEPENDABOT)
    PIN_BUMP_BRANCH = config.get("pin_bump_branch", PIN_BUMP_BRANCH)
    PIN_BUMP_AUTHOR = config.get("pin_bump_author", PIN_BUMP_AUTHOR)
    PIN_BUMP_FILES = config.get("pin_bump_files", PIN_BUMP_FILES)
    PIN_BUMP_CHECKS = config.get("pin_bump_checks", PIN_BUMP_CHECKS)
    PIN_BUMP_DRY_RUN = config.get("pin_bump_dry_run", PIN_BUMP_DRY_RUN)
    HOLD_LABEL = config.get("hold_label", HOLD_LABEL)
    if "repos" in config:
        REPOS = [{"repo": repo} for repo in config["repos"]]
    AUTO_MERGE_DEPENDABOT = config.get("auto_merge_dependabot", AUTO_MERGE_DEPENDABOT)
    MAINTAINERS = config.get("maintainers", MAINTAINERS)
    MINIMAL_FIX_MAX_FILES = config.get("minimal_fix_max_files", MINIMAL_FIX_MAX_FILES)
    MINIMAL_FIX_MAX_CHANGED_LINES = config.get(
        "minimal_fix_max_changed_lines", MINIMAL_FIX_MAX_CHANGED_LINES
    )


apply_config()

DEPENDABOT_LOGIN = "dependabot[bot]"

DONE_DEBOUNCE = 15
TERMINAL_STATUSES = {"idle", "finished", "error", "stuck"}
HTTP_TIMEOUT = 30
# At most this many fix conversations may be in flight at once, PER REPO.
MAX_CONCURRENT_FIXES = 2
# Handled fix keys, newest last. Bounded so state stays small and a key can
# eventually age out, letting a previously-failed fix be retried after a
# dependabot re-bump.
MAX_SEEN_FIXES = 200


def _get_env_key() -> str:
    return os.environ.get("SESSION_API_KEY") or os.environ.get("OH_SESSION_API_KEYS_0", "")


def get_secret(name: str) -> str:
    url = os.environ.get("AGENT_SERVER_URL", "").rstrip("/")
    key = _get_env_key()
    req = urllib.request.Request(
        f"{url}/api/settings/secrets/{name}",
        headers={"X-Session-API-Key": key},
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        return r.read().decode().strip()


def fire_callback(
    status: str = "COMPLETED",
    error: str | None = None,
    conversation_id: str | None = None,
) -> None:
    url = os.environ.get("AUTOMATION_CALLBACK_URL", "")
    if not url:
        return
    body: dict = {"status": status, "run_id": os.environ.get("AUTOMATION_RUN_ID", "")}
    if error:
        body["error"] = error
    if conversation_id:
        body["conversation_id"] = conversation_id
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {os.environ.get('AUTOMATION_CALLBACK_API_KEY', '')}",
        },
    )
    try:
        urllib.request.urlopen(req, timeout=HTTP_TIMEOUT)
    except Exception as exc:
        print(f"Callback error (non-fatal): {exc}")


# ── State persistence (KV store with local-file fallback) ─────────────────────

_KV_TOKEN = os.environ.get("AUTOMATION_KV_TOKEN", "")
_KV_BASE = os.environ.get("AUTOMATION_API_URL", "").rstrip("/")
_STATE_KEY = "state"


def _kv_available() -> bool:
    return bool(_KV_TOKEN and _KV_BASE)


def _kv_get(key: str) -> dict | None:
    req = urllib.request.Request(
        f"{_KV_BASE}/v1/kv/{key}",
        headers={"Authorization": f"Bearer {_KV_TOKEN}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return json.loads(r.read())["value"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def _kv_set(key: str, value: dict) -> None:
    req = urllib.request.Request(
        f"{_KV_BASE}/v1/kv/{key}",
        data=json.dumps(value).encode(),
        headers={
            "Authorization": f"Bearer {_KV_TOKEN}",
            "Content-Type": "application/json",
        },
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        r.read()


def _state_file_path() -> str:
    workspace_base = os.environ.get("WORKSPACE_BASE", "")
    event_payload = json.loads(os.environ.get("AUTOMATION_EVENT_PAYLOAD", "{}"))
    automation_id = event_payload.get("automation_id", "default")

    if workspace_base:
        root = Path(workspace_base).resolve().parent.parent
    else:
        root = Path.home() / ".openhands" / "workspaces"

    state_dir = root / "automation-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return str(state_dir / f"fix_failing_version_bump_{automation_id}.json")


def _default_state() -> dict:
    return {
        "version": 1,
        "repos": {},
    }


def load_state() -> dict:
    if _kv_available():
        data = _kv_get(_STATE_KEY)
        if data is not None:
            print("State loaded from KV store")
            return data
        return _default_state()
    path = _state_file_path()
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            print(f"Warning: state file {path} unreadable ({exc}); starting fresh")
    return _default_state()


def save_state(state: dict) -> None:
    if _kv_available():
        _kv_set(_STATE_KEY, state)
        print("State saved to KV store")
        return
    path = _state_file_path()
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)
    os.replace(tmp_path, path)
    print(f"State saved to {path}")


# ── GitHub API helpers ────────────────────────────────────────────────────────

def _github_request(
    token: str,
    method: str,
    path: str,
    params: dict | None = None,
    body: dict | None = None,
    accept: str = "application/vnd.github+json",
) -> tuple:
    url = f"https://api.github.com{path}"
    if params:
        url = f"{url}?{urlencode(params)}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        raw = r.read()
        return (json.loads(raw) if raw.strip() else {}), dict(r.headers)


def _github_paginate(token: str, path: str, params: dict | None = None) -> list:
    results: list = []
    page = 1
    base_params = dict(params or {})
    base_params.setdefault("per_page", 100)
    while True:
        base_params["page"] = page
        data, _ = _github_request(token, "GET", path, params=base_params)
        if not isinstance(data, list):
            break
        results.extend(data)
        if len(data) < base_params["per_page"]:
            break
        page += 1
    return results


def _resolve_github_token() -> str:
    try:
        token = get_secret("GITHUB_TOKEN")
        if token:
            return token
    except Exception:
        pass
    raise RuntimeError(
        "GITHUB_TOKEN secret is not set. "
        "Go to OpenHands Settings → Secrets and add your GitHub token."
    )


def _verify_token(token: str) -> str:
    try:
        user_data, _ = _github_request(token, "GET", "/user")
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise RuntimeError("GITHUB_TOKEN is invalid or expired.") from exc
        raise RuntimeError(f"GitHub /user check failed: {exc.code}") from exc
    login = user_data.get("login", "?")
    print(f"Authenticated as GitHub user: {login}")
    return login


def _verify_repo(token: str, repo: str) -> None:
    try:
        _github_request(token, "GET", f"/repos/{repo}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError(f"Repository '{repo}' is not accessible with the current token.") from exc
        raise RuntimeError(f"GitHub /repos/{repo} check failed: {exc.code}") from exc


def _list_open_prs(token: str, repo: str) -> list[dict]:
    return _github_paginate(
        token,
        f"/repos/{repo}/pulls",
        {"state": "open", "sort": "updated", "direction": "desc"},
    )


def _get_pr(token: str, repo: str, pr_number: int) -> dict:
    pr, _ = _github_request(token, "GET", f"/repos/{repo}/pulls/{pr_number}")
    return pr


def _post_github_comment(token: str, repo: str, pr_number: int, body: str) -> None:
    try:
        _github_request(
            token,
            "POST",
            f"/repos/{repo}/issues/{pr_number}/comments",
            body={"body": body},
        )
    except Exception as exc:
        print(f"  Warning: failed to post comment on PR #{pr_number}: {exc}")


def _ci_status(token: str, repo: str, head_sha: str) -> str:
    """Returns "running", "failed", "clear", or "unknown" for the given commit.

    A commit with no checks configured is "clear". On API errors returns
    "unknown" (treated like "running": skip this poll, re-check next time)
    so a transient network error never looks like CI passing.
    """
    try:
        page = 1
        any_failed = False
        while True:
            data, _ = _github_request(
                token, "GET", f"/repos/{repo}/commits/{head_sha}/check-runs",
                params={"per_page": 100, "page": page},
            )
            runs = data.get("check_runs", [])
            if any(run.get("status") != "completed" for run in runs):
                return "running"
            if any(run.get("conclusion") in ("failure", "timed_out", "action_required") for run in runs):
                any_failed = True
            if len(runs) < 100:
                break
            page += 1
        status_data, _ = _github_request(token, "GET", f"/repos/{repo}/commits/{head_sha}/status")
        if int(status_data.get("total_count", 0)) > 0:
            legacy_state = status_data.get("state")
            if legacy_state == "pending":
                return "running"
            if legacy_state == "failure":
                any_failed = True
        return "failed" if any_failed else "clear"
    except Exception as exc:
        print(f"  Warning: could not determine CI status for {head_sha[:12]}: {exc}")
        return "unknown"


def _failed_check_names(token: str, repo: str, head_sha: str) -> list[str]:
    """Names of check runs that failed on the head commit, for the fix prompt."""
    names: list[str] = []
    try:
        page = 1
        while True:
            data, _ = _github_request(
                token, "GET", f"/repos/{repo}/commits/{head_sha}/check-runs",
                params={"per_page": 100, "page": page},
            )
            for run in data.get("check_runs", []):
                if run.get("status") == "completed" and run.get("conclusion") in (
                    "failure", "timed_out", "action_required",
                ):
                    names.append(run.get("name", "(unnamed)"))
            if len(data.get("check_runs", [])) < 100:
                break
            page += 1
    except Exception as exc:
        print(f"  Warning: could not list failed check names: {exc}")
    return names


# ── Agent server (conversation) helpers ───────────────────────────────────────

def _oh_request(agent_url: str, api_key: str, method: str, path: str, body: dict | None = None) -> dict:
    url = f"{agent_url}{path}"
    headers = {"X-Session-API-Key": api_key, "Content-Type": "application/json"}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            raw = r.read()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode()
        raise RuntimeError(f"Agent API {method} {path} → {exc.code}: {body_text}") from exc


def _fetch_settings(agent_url: str, api_key: str) -> dict:
    req = urllib.request.Request(
        f"{agent_url}/api/settings",
        headers={"X-Session-API-Key": api_key, "X-Expose-Secrets": "plaintext"},
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        return json.loads(r.read())


def _get_agent_dict(agent_url: str, api_key: str) -> dict:
    data = _fetch_settings(agent_url, api_key)
    llm = data.get("agent_settings", {}).get("llm", {})
    return {
        "kind": "Agent",
        "llm": llm,
        "tools": [{"name": "terminal"}, {"name": "file_editor"}],
    }


def _get_mcp_config(agent_url: str, api_key: str) -> dict | None:
    try:
        data = _fetch_settings(agent_url, api_key)
        mcp_config = data.get("agent_settings", {}).get("mcp_config")
        if isinstance(mcp_config, dict) and mcp_config.get("mcpServers"):
            return mcp_config
    except Exception as exc:
        print(f"Warning: could not fetch MCP config: {exc}")
    return None


def _list_secret_names(agent_url: str, api_key: str) -> list[dict]:
    try:
        result = _oh_request(agent_url, api_key, "GET", "/api/settings/secrets")
        return result.get("secrets", [])
    except Exception as exc:
        print(f"Warning: could not list secrets: {exc}")
        return []


def _build_secrets_payload(agent_url: str, api_key: str) -> dict:
    secrets = {}
    for secret in _list_secret_names(agent_url, api_key):
        name = secret.get("name", "")
        if not name:
            continue
        lookup: dict = {
            "kind": "LookupSecret",
            "url": f"/api/settings/secrets/{name}",
        }
        if api_key:
            lookup["headers"] = {"X-Session-API-Key": api_key}
        desc = secret.get("description")
        if desc:
            lookup["description"] = desc
        secrets[name] = lookup
    return secrets


def create_conversation(agent_url: str, api_key: str, initial_message: str) -> str:
    workspace_dir = os.environ.get("WORKSPACE_BASE", "/workspace")
    payload: dict = {
        "workspace": {"working_dir": workspace_dir},
        "agent": _get_agent_dict(agent_url, api_key),
        "initial_message": {"content": [{"text": initial_message}]},
    }
    secrets = _build_secrets_payload(agent_url, api_key)
    if secrets:
        payload["secrets"] = secrets
    mcp_config = _get_mcp_config(agent_url, api_key)
    if mcp_config:
        payload["mcp_config"] = mcp_config
    if run_id := os.environ.get("AUTOMATION_RUN_ID"):
        tags = payload.setdefault("tags", {})
        tags.update(automationtrigger="automation", automationrunid=run_id)
        if automation_id := os.environ.get("AUTOMATION_ID"):
            tags["automationid"] = automation_id
        if automation_name := os.environ.get("AUTOMATION_NAME"):
            tags["automationname"] = automation_name[:256]

    result = _oh_request(agent_url, api_key, "POST", "/api/conversations", payload)
    return result["id"]


def conversation_status(agent_url: str, api_key: str, conv_id: str) -> str:
    result = _oh_request(agent_url, api_key, "GET", f"/api/conversations/{conv_id}")
    return result.get("execution_status", "unknown")


def conversation_final_response(agent_url: str, api_key: str, conv_id: str) -> str:
    result = _oh_request(agent_url, api_key, "GET", f"/api/conversations/{conv_id}/agent_final_response")
    return result.get("response", "")


def _stop_conversation(agent_url: str, api_key: str, conv_id: str) -> None:
    try:
        _oh_request(agent_url, api_key, "POST", f"/api/conversations/{conv_id}/stop")
    except Exception as exc:
        print(f"  Warning: could not stop conversation {conv_id}: {exc}")


# ── Domain logic ──────────────────────────────────────────────────────────────

def _author_login(pr: dict) -> str:
    return (pr.get("user") or {}).get("login", "")


def _is_dependabot(pr: dict) -> bool:
    return _author_login(pr).lower() == DEPENDABOT_LOGIN.lower()


def _head_sha(pr: dict) -> str:
    return ((pr.get("head") or {}).get("sha") or "").strip()


def _head_branch(pr: dict) -> str:
    return (pr.get("head") or {}).get("ref", "")


def _fix_key(repo: str, pr_number: int, head_sha: str) -> str:
    return f"{repo}#{pr_number}@{head_sha}"


def _with_ai_disclosure(body: str) -> str:
    disclosure = "_This comment was posted by an AI agent (OpenHands)._"
    body = (body or "").strip()
    if disclosure.lower() in body.lower():
        return body
    return f"{body}\n\n{disclosure}" if body else disclosure


# ── Auto-merge (version-only bumps and minimal companion fixes) ───────────────

# Dependency manifests and lockfiles dependabot is allowed to touch, keyed by
# file basename. A PR whose changed files all land here is a version-only bump.
_BUMP_FILENAMES: frozenset[str] = frozenset({
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock",
    "pnpm-lock.yaml", "bun.lockb", "bun.lock",
    "requirements.txt", "pyproject.toml", "poetry.lock", "uv.lock",
    "Pipfile", "Pipfile.lock", "setup.py", "setup.cfg",
    "Cargo.toml", "Cargo.lock", "go.mod", "go.sum",
    "Gemfile", "Gemfile.lock", ".ruby-version", ".tool-versions",
    "composer.json", "composer.lock", "pom.xml", "build.gradle",
    "build.gradle.kts", "gradle.lockfile", "packages.lock.json",
    "pubspec.yaml", "pubspec.lock", "mix.exs", "mix.lock",
    "Podfile.lock", "Cartfile.resolved", "packages.config",
    "packages.props", "packages.deps.json", "versions.props",
    "flake.nix", "flake.lock",
})


def _is_bump_path(path: str) -> bool:
    """Whether a changed file is a dependency manifest/lockfile."""
    name = path.rsplit("/", 1)[-1].lower()
    if name in {n.lower() for n in _BUMP_FILENAMES}:
        return True
    parts = path.lower().split("/")
    # requirements/*.txt, containers/*/requirements.txt, vendored trees, etc.
    if name.endswith(".txt") and "requirements" in parts:
        return True
    if name.endswith(".lock") or name.endswith(".lockb"):
        return True
    return "vendored" in parts or "vendor" in parts and name.endswith(".sbt")


def _pr_files(token: str, repo: str, number: int) -> list[dict]:
    return _github_paginate(token, f"/repos/{repo}/pulls/{number}/files", {"per_page": 100})


def _classify_bump(token: str, repo: str, pr: dict) -> tuple[str, str]:
    """Classify a green dependabot PR as ("version-only"|"minimal-fix"|"large", reason).

    - "version-only": every changed file is a dependency manifest or lockfile,
      i.e. dependabot's own bump with nothing else riding along.
    - "minimal-fix": the PR carries source changes (typically the agent's
      companion fix for the bumped dependency) but stays small: at most
      MINIMAL_FIX_MAX_FILES files and MINIMAL_FIX_MAX_CHANGED_LINES added+deleted
      lines. The thresholds are the deterministic stand-in for "minimal".
    - "large": anything else needs a maintainer's judgement.
    """
    files = _pr_files(token, repo, pr["number"])
    if not files:
        return "large", "no changed files could be listed for the PR"
    if all(_is_bump_path(f.get("filename", "")) for f in files):
        return "version-only", "the diff only touches dependency manifests and lockfiles"

    changes = sum(int(f.get("additions") or 0) + int(f.get("deletions") or 0) for f in files)
    if len(files) > MINIMAL_FIX_MAX_FILES:
        return "large", (
            f"the diff touches {len(files)} files (beyond the "
            f"{MINIMAL_FIX_MAX_FILES}-file minimal-fix threshold)"
        )
    if changes > MINIMAL_FIX_MAX_CHANGED_LINES:
        return "large", (
            f"the diff changes {changes} lines (beyond the "
            f"{MINIMAL_FIX_MAX_CHANGED_LINES}-line minimal-fix threshold)"
        )
    return "minimal-fix", (
        f"the diff stays within the minimal-fix bounds "
        f"({len(files)} files, {changes} changed lines)"
    )


def _approve_pr(token: str, repo: str, number: int, body: str) -> bool:
    try:
        _github_request(
            token,
            "POST",
            f"/repos/{repo}/pulls/{number}/reviews",
            body={"event": "APPROVE", "body": _with_ai_disclosure(body)},
        )
        return True
    except Exception as exc:
        print(f"  Warning: could not approve {repo} PR #{number}: {exc}")
        return False


def _merge_pr(token: str, repo: str, pr: dict, body: str) -> bool:
    number = pr["number"]
    title = (pr.get("title") or "").strip() or f"#{number}"
    payload = {
        "merge_method": "squash",
        "commit_title": f"{title} (#{number})"[:250],
        "commit_message": _with_ai_disclosure(body),
        "sha": _head_sha(pr),
    }
    try:
        _github_request(token, "PUT", f"/repos/{repo}/pulls/{number}/merge", body=payload)
        return True
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        print(f"  Could not merge {repo} PR #{number}: {exc.code} {detail}")
        return False
    except Exception as exc:
        print(f"  Could not merge {repo} PR #{number}: {exc}")
        return False


def _parse_maintainers(value) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in value or []:
        login = str(item).strip().lstrip("@")
        key = login.lower()
        if login and key not in seen and key != DEPENDABOT_LOGIN.lower():
            seen.add(key)
            result.append(login)
    return result


def _request_maintainer_review(token: str, repo: str, pr: dict, reason: str) -> str | None:
    """Ask one configured maintainer to review the PR, like the code-review automation.

    Skips roster members who already reviewed the current head, are already
    requested, or authored the PR. Returns the requested login, or None when
    the roster cannot produce one (the caller comments so a human still sees it).
    """
    roster = _parse_maintainers(MAINTAINERS)
    if not roster:
        return None

    number = pr["number"]
    head_sha = _head_sha(pr)
    author = _author_login(pr).lower()
    requested = {
        (item.get("login") or "").lower() for item in pr.get("requested_reviewers", [])
    }
    reviewed = set()
    try:
        reviews, _ = _github_request(token, "GET", f"/repos/{repo}/pulls/{number}/reviews")
        for review in reviews if isinstance(reviews, list) else []:
            review_sha = review.get("commit_id")
            login = ((review.get("user") or {}).get("login") or "").lower()
            if review_sha == head_sha and login:
                reviewed.add(login)
    except Exception as exc:
        print(f"  Warning: could not list reviews on {repo} PR #{number}: {exc}")

    candidates = [
        login for login in roster
        if login.lower() not in requested
        and login.lower() not in reviewed
        and login.lower() != author
    ]
    for login in candidates:
        try:
            _github_request(
                token,
                "POST",
                f"/repos/{repo}/pulls/{number}/requested_reviewers",
                body={"reviewers": [login]},
            )
            return login
        except Exception as exc:
            print(f"  Warning: could not request review from {login} on {repo} PR #{number}: {exc}")
    return None


def _maintainer_handoff_comment(login: str | None, reason: str, kind: str = "dependabot") -> str:
    mention = f"@{login}" if login else "maintainers"
    return (
        f"{mention} — this {kind} PR's CI is green, but the auto-merge policy "
        f"skipped it because {reason}. Please review and decide whether to merge."
    )


def _maybe_merge_green_dependabot(
    github_token: str,
    repo: str,
    pr: dict,
    head_sha: str,
    fixes: dict,
    merges: dict,
) -> bool:
    """Approve and merge a green dependabot PR, or hand it to a maintainer.

    Returns True when the PR was merged this poll. Every other outcome (still
    unclassified, handed off, merge refused) records the head key in `fixes`
    with a terminal status so later polls do not re-approve or re-ask.
    """
    number = pr["number"]
    key = _fix_key(repo, number, head_sha)
    kind, reason = _classify_bump(github_token, repo, pr)
    print(f"  PR #{number} (dependabot, CI green) classified: {kind} — {reason}")

    if kind == "large":
        login = _request_maintainer_review(github_token, repo, pr, reason)
        comment = _maintainer_handoff_comment(login, reason)
        _post_github_comment(github_token, repo, number, _with_ai_disclosure(comment))
        fixes[key] = {
            "repo": repo,
            "pr_number": number,
            "head_sha": head_sha,
            "status": "handoff",
            "maintainer": login,
            "last_activity": time.time(),
        }
        return False

    if not _approve_pr(
        github_token, repo, number,
        f"✅ Auto-approved by OpenHands: CI is green and {reason}.",
    ):
        fixes[key] = {
            "repo": repo, "pr_number": number, "head_sha": head_sha,
            "status": "handoff", "last_activity": time.time(),
        }
        return False

    merge_body = (
        f"Auto-merged by OpenHands after a green CI run. {reason.capitalize()}."
        f"\n\nApproved-by: all-hands-bot"
    )
    if _merge_pr(github_token, repo, pr, merge_body):
        merges[key] = {
            "repo": repo,
            "pr_number": number,
            "head_sha": head_sha,
            "classification": kind,
            "merged_at": time.time(),
        }
        print(f"  Merged {repo} PR #{number} at {head_sha[:12]} ({kind})")
        return True

    # Approved but not merged (branch protection, conflict, stale head, ...).
    # Leave the approval in place and let a maintainer close the loop.
    _post_github_comment(
        github_token, repo, number,
        _with_ai_disclosure(
            "✅ OpenHands approved this PR (CI green, version-only/minimal change) but "
            "GitHub refused the merge. A maintainer merge may be needed."
        ),
    )
    fixes[key] = {
        "repo": repo, "pr_number": number, "head_sha": head_sha,
        "status": "handoff", "last_activity": time.time(),
    }
    return False


# ── Pin bumps (the release bot's rolling bump-pins pull request) ──────────────
#
# The rules differ from dependabot's on purpose:
#
# - Only the pull request opened by PIN_BUMP_AUTHOR from PIN_BUMP_BRANCH of the
#   repository itself, into its default branch, is touched. The author alone is
#   not enough: the same bot opens the release pull requests, and an old
#   per-version bump branch left open would downgrade the pins if merged.
# - "Green" means every gating check reported success on the head commit: the
#   status checks the base branch requires, plus PIN_BUMP_CHECKS. A check that
#   has not reported yet counts as running, and checks outside the gate are
#   ignored, so a flaky optional job neither blocks the merge nor starts a fix.
# - The branch must have been pushed only by the bot and by this automation's
#   own account (its fix commits land there). Anyone with write access can push
#   to the branch, and the pull request would still read as the bot's.
# - "Version-only" means the diff stays within PIN_BUMP_FILES for that repo;
#   the minimal-fix thresholds apply to whatever else the pull request touches.

_GATE_FAILED = ("failure", "timed_out", "action_required", "startup_failure")


def _is_bot_pr_from(pr: dict, repo: str, branch: str) -> bool:
    """Whether the release bot opened this pull request from `branch` of the
    repository itself, into its default branch."""
    head = pr.get("head") or {}
    base = pr.get("base") or {}
    return (
        bool(branch)
        and _author_login(pr).lower() == PIN_BUMP_AUTHOR.lower()
        and head.get("ref") == branch
        and ((head.get("repo") or {}).get("full_name") or "").lower() == repo.lower()
        and bool(base.get("ref"))
        and base.get("ref") == (base.get("repo") or {}).get("default_branch")
    )


def _is_pin_bump(pr: dict, repo: str) -> bool:
    return _is_bot_pr_from(pr, repo, PIN_BUMP_BRANCH)


def _list_pin_bump_prs(token: str, repo: str) -> list[dict]:
    owner = repo.split("/", 1)[0]
    prs = _github_paginate(
        token,
        f"/repos/{repo}/pulls",
        {"state": "open", "head": f"{owner}:{PIN_BUMP_BRANCH}"},
    )
    return [pr for pr in prs if _is_pin_bump(pr, repo)]


def _required_checks(token: str, repo: str, branch: str) -> list[str]:
    """Names of the status checks the branch's rulesets require."""
    names: list[str] = []
    for rule in _github_paginate(token, f"/repos/{repo}/rules/branches/{quote(branch, safe='')}"):
        if rule.get("type") != "required_status_checks":
            continue
        for check in (rule.get("parameters") or {}).get("required_status_checks") or []:
            name = check.get("context")
            if name and name not in names:
                names.append(name)
    return names


def _gate_status(
    token: str, repo: str, base_branch: str, head_sha: str, extra: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Returns ("running" | "failed" | "clear" | "unknown", names) for a head.

    The gate is the status checks the base branch requires plus `extra`, which
    defaults to this repository's PIN_BUMP_CHECKS. `names` are the gating
    checks that failed, or that are still awaited. With no gating check known
    the answer is "unknown", never "clear": merging needs a check that said
    yes, not the absence of one that said no.
    """
    try:
        gate = _required_checks(token, repo, base_branch)
        if extra is None:
            extra = PIN_BUMP_CHECKS.get(repo, [])
        gate += [name for name in extra if name not in gate]
        if not gate:
            print(f"  No gating checks known for {repo}; not treating any head as green")
            return "unknown", []

        # Check name -> conclusion of its newest run (None while it is running).
        conclusions: dict[str, str | None] = {}
        newest: dict[str, int] = {}
        page = 1
        while True:
            data, _ = _github_request(
                token, "GET", f"/repos/{repo}/commits/{head_sha}/check-runs",
                params={"per_page": 100, "page": page},
            )
            runs = data.get("check_runs", [])
            for run in runs:
                name, run_id = run.get("name"), int(run.get("id") or 0)
                if run_id < newest.get(name, 0):
                    continue
                newest[name] = run_id
                conclusions[name] = run.get("conclusion") if run.get("status") == "completed" else None
            if len(runs) < 100:
                break
            page += 1
        status_data, _ = _github_request(token, "GET", f"/repos/{repo}/commits/{head_sha}/status")
        for status in status_data.get("statuses", []):
            if status.get("context") not in conclusions:
                conclusions[status.get("context")] = {"success": "success", "pending": None}.get(
                    status.get("state"), "failure"
                )
    except Exception as exc:
        print(f"  Warning: could not determine the gate status for {head_sha[:12]}: {exc}")
        return "unknown", []

    failed = [name for name in gate if conclusions.get(name) in _GATE_FAILED]
    # Not reported yet, still running, or ended without a verdict (cancelled, skipped).
    awaited = [name for name in gate if name not in failed and conclusions.get(name) != "success"]
    if awaited:
        return "running", awaited
    if failed:
        return "failed", failed
    return "clear", []


def _foreign_pushers(
    token: str, repo: str, head_sha: str, trusted: set[str], branch: str = "",
) -> list[str] | None:
    """Accounts outside `trusted` that pushed to `branch` (the pin-bump branch
    unless given) since the bot last rebuilt it. None when the activity log
    cannot vouch for this head: it is unreadable, has not caught up, or shows
    no rebuild by the bot.
    """
    branch = branch or PIN_BUMP_BRANCH
    try:
        log, _ = _github_request(
            token, "GET", f"/repos/{repo}/activity",
            params={"ref": f"refs/heads/{branch}", "per_page": 100},
        )
    except Exception as exc:
        print(f"  Warning: could not read the activity of {branch} in {repo}: {exc}")
        return None
    if not isinstance(log, list) or not log or log[0].get("after") != head_sha:
        return None

    foreign: list[str] = []
    for entry in log:  # newest first
        actor = (entry.get("actor") or {}).get("login") or "(unknown)"
        if actor.lower() not in trusted and actor not in foreign:
            foreign.append(actor)
        rebuilt = entry.get("activity_type") in ("branch_creation", "force_push")
        if rebuilt and actor.lower() == PIN_BUMP_AUTHOR.lower():
            return foreign
    return None


def _classify_pin_bump(token: str, repo: str, pr: dict) -> tuple[str, str]:
    """Classify a green pin bump as ("version-only"|"minimal-fix"|"large", reason).

    Like _classify_bump, except that "version-only" is this repository's own
    list of pin files, and the minimal-fix bounds count only what lies outside it.
    """
    files = _pr_files(token, repo, pr["number"])
    if not files:
        return "large", "no changed files could be listed for the PR"
    pins = set(PIN_BUMP_FILES.get(repo, []))
    extra = [f for f in files if f.get("filename", "") not in pins]
    if not extra:
        return "version-only", "the diff only touches this repository's pin files"

    changes = sum(int(f.get("additions") or 0) + int(f.get("deletions") or 0) for f in extra)
    if len(extra) > MINIMAL_FIX_MAX_FILES:
        return "large", (
            f"besides the pin files the diff touches {len(extra)} files (beyond the "
            f"{MINIMAL_FIX_MAX_FILES}-file minimal-fix threshold)"
        )
    if changes > MINIMAL_FIX_MAX_CHANGED_LINES:
        return "large", (
            f"besides the pin files the diff changes {changes} lines (beyond the "
            f"{MINIMAL_FIX_MAX_CHANGED_LINES}-line minimal-fix threshold)"
        )
    return "minimal-fix", (
        f"besides the pin files the diff stays within the minimal-fix bounds "
        f"({len(extra)} files, {changes} changed lines)"
    )


def _pin_bump_record(repo: str, pr: dict, head_sha: str, status: str, **extra) -> dict:
    return {
        "repo": repo, "pr_number": pr["number"], "head_sha": head_sha,
        "status": status, "last_activity": time.time(), **extra,
    }


def _pin_bump_dry_run(token: str, repo: str, pr: dict, head_sha: str, fixes: dict, would: str) -> None:
    """Say once per head what a live run would have done, and do nothing else."""
    number = pr["number"]
    print(f"  DRY RUN: would {would} ({repo} PR #{number} at {head_sha[:12]})")
    _post_github_comment(
        token, repo, number,
        _with_ai_disclosure(
            f"🧪 **Dry run.** At `{head_sha[:12]}` OpenHands would {would}.\n\n"
            "Nothing was approved, merged, requested or pushed."
        ),
    )
    fixes[_fix_key(repo, number, head_sha)] = _pin_bump_record(repo, pr, head_sha, "dry-run")


def _maybe_merge_green_pin_bump(
    github_token: str,
    repo: str,
    pr: dict,
    head_sha: str,
    self_login: str,
    fixes: dict,
    merges: dict,
) -> bool:
    """Approve and merge a green pin bump, or hand it to a maintainer.

    Returns True when the PR was merged this poll.
    """
    number = pr["number"]
    key = _fix_key(repo, number, head_sha)
    foreign = _foreign_pushers(github_token, repo, head_sha, {PIN_BUMP_AUTHOR.lower(), self_login.lower()})
    if foreign is None:
        print(f"  PR #{number} (pin bump): branch activity does not cover {head_sha[:12]} yet; re-checking next poll")
        return False
    if foreign:
        kind, reason = "large", f"the branch was also pushed to by {', '.join(foreign)}"
    else:
        kind, reason = _classify_pin_bump(github_token, repo, pr)
    print(f"  PR #{number} (pin bump, gate green) classified: {kind} — {reason}")

    if kind == "large":
        if PIN_BUMP_DRY_RUN:
            _pin_bump_dry_run(
                github_token, repo, pr, head_sha, fixes,
                f"ask a maintainer to review this pull request instead of merging it, because {reason}",
            )
            return False
        login = _request_maintainer_review(github_token, repo, pr, reason)
        comment = _maintainer_handoff_comment(login, reason, "pin-bump")
        _post_github_comment(github_token, repo, number, _with_ai_disclosure(comment))
        fixes[key] = _pin_bump_record(repo, pr, head_sha, "handoff", maintainer=login)
        return False

    if PIN_BUMP_DRY_RUN:
        _pin_bump_dry_run(
            github_token, repo, pr, head_sha, fixes,
            f"approve and squash-merge this pull request, because the gating checks passed and {reason}",
        )
        return False

    if not _approve_pr(
        github_token, repo, number,
        f"✅ Auto-approved by OpenHands: the gating checks passed and {reason}.",
    ):
        fixes[key] = _pin_bump_record(repo, pr, head_sha, "handoff")
        return False

    merge_body = (
        f"Auto-merged by OpenHands after the gating checks passed. {reason.capitalize()}."
        f"\n\nApproved-by: {self_login or 'all-hands-bot'}"
    )
    if _merge_pr(github_token, repo, pr, merge_body):
        merges[key] = {
            "repo": repo,
            "pr_number": number,
            "head_sha": head_sha,
            "classification": kind,
            "merged_at": time.time(),
        }
        print(f"  Merged {repo} PR #{number} at {head_sha[:12]} ({kind})")
        return True

    # Approved but not merged (branch protection, conflict, stale head, ...).
    _post_github_comment(
        github_token, repo, number,
        _with_ai_disclosure(
            "✅ OpenHands approved this pin bump (gating checks green, version-only/minimal "
            "change) but GitHub refused the merge. A maintainer merge may be needed."
        ),
    )
    fixes[key] = _pin_bump_record(repo, pr, head_sha, "handoff")
    return False


def _process_pin_bump(
    repo: str,
    pr: dict,
    github_token: str,
    self_login: str,
    agent_url: str,
    api_key: str,
    openhands_url: str,
    fixes: dict,
    merges: dict,
    active_count: int,
) -> tuple[str | None, bool]:
    """One poll of a pin-bump PR. Returns (fix conversation started, merged)."""
    number = pr["number"]
    pr = _get_pr(github_token, repo, number)  # current head, labels and draft state
    head_sha = _head_sha(pr)
    if pr.get("state") != "open" or not _is_pin_bump(pr, repo) or not head_sha:
        return None, False

    rec = fixes.get(_fix_key(repo, number, head_sha))
    status = (rec or {}).get("status")
    # A finished fix attempt may have turned this same head green by re-running a
    # flaky job rather than pushing, so the head stays eligible for the merge.
    fix_attempted = status == "closed"
    # A dry-run note does not count as handled once dry run is switched off.
    if rec and not fix_attempted and (PIN_BUMP_DRY_RUN or status != "dry-run"):
        print(f"  PR #{number} (pin bump) at {head_sha[:12]} already handled ({status})")
        return None, False
    labels = {(label.get("name") or "").lower() for label in pr.get("labels") or []}
    if HOLD_LABEL and HOLD_LABEL.lower() in labels:
        print(f"  PR #{number} (pin bump) carries the '{HOLD_LABEL}' label; leaving it alone")
        return None, False
    if pr.get("draft"):
        print(f"  PR #{number} (pin bump) is a draft; leaving it alone")
        return None, False

    gate, names = _gate_status(github_token, repo, (pr.get("base") or {}).get("ref", ""), head_sha)
    print(f"  PR #{number} (pin bump) at {head_sha[:12]} gate={gate}" + (f" ({', '.join(names)})" if names else ""))
    if gate in ("running", "unknown"):
        return None, False

    if gate == "clear":
        return None, _maybe_merge_green_pin_bump(github_token, repo, pr, head_sha, self_login, fixes, merges)

    if fix_attempted:
        print(f"  PR #{number} (pin bump) still fails after the fix attempt on {head_sha[:12]}; one attempt per head")
        return None, False
    if PIN_BUMP_DRY_RUN:
        _pin_bump_dry_run(
            github_token, repo, pr, head_sha, fixes,
            f"start a fix conversation for the failing gating checks ({', '.join(names)})",
        )
        return None, False
    if active_count >= MAX_CONCURRENT_FIXES:
        print(f"  PR #{number} needs a fix but {active_count} in-flight (max {MAX_CONCURRENT_FIXES}); deferring")
        return None, False
    conv_id = _process_fix_request(
        github_token, agent_url, api_key, openhands_url, repo, pr, head_sha, fixes,
        failed_checks=names, pin_bump=True,
    )
    return conv_id, False


# ── Release pull requests (release-please) ────────────────────────────────────
#
# A release pull request is always open and usually green, so green alone is no
# reason to merge it: every merge to the default branch would become a release.
# The reason is a pin bump. Once a pin-bump pull request has been merged and no
# release has shipped it yet, the release pull request is merged as soon as:
#
# - it is the pull request opened by PIN_BUMP_AUTHOR from RELEASE_BRANCHES[repo]
#   of the repository itself, into its default branch, and it carries
#   release-please's `autorelease: pending` label, without which a merge
#   releases nothing;
# - no pin-bump pull request is open: the bump goes first, or the release ships
#   the old pins;
# - it is built on the tip of its base branch, so that what gets released is
#   what the checks ran on;
# - every gating check reported success: the status checks the base branch
#   requires, plus RELEASE_CHECKS[repo] (PIN_BUMP_CHECKS do not apply here);
# - the branch was pushed only by the bot;
# - the diff stays within RELEASE_FILES[repo], plus the root `.pr` directory,
#   which the release commit deletes.
#
# A release pull request that is still a draft (release-please can open it as
# one, and marking it ready is then how a release is announced) is taken out of
# draft once all of the above holds, and merged at a later poll. That happens
# once per head: a pull request someone turned back into a draft stays one.
#
# No fix conversation is started for a failing release pull request. It is
# rebuilt from the base branch on every push there, so the fix belongs on the
# base branch, and a commit pushed to the release branch would be lost.

_RELEASE_LABEL = "autorelease: pending"
_RELEASE_REMOVED_DIR = ".pr/"


def _is_release_pr(pr: dict, repo: str) -> bool:
    labels = {(label.get("name") or "").lower() for label in pr.get("labels") or []}
    return _is_bot_pr_from(pr, repo, RELEASE_BRANCHES.get(repo, "")) and _RELEASE_LABEL in labels


def _list_release_prs(token: str, repo: str) -> list[dict]:
    branch = RELEASE_BRANCHES.get(repo, "")
    if not branch:
        return []
    owner = repo.split("/", 1)[0]
    prs = _github_paginate(token, f"/repos/{repo}/pulls", {"state": "open", "head": f"{owner}:{branch}"})
    return [pr for pr in prs if _is_release_pr(pr, repo)]


def _last_merged(token: str, repo: str, branch: str) -> dict | None:
    """The bot's most recently merged pull request from `branch`, if any."""
    owner = repo.split("/", 1)[0]
    prs, _ = _github_request(
        token, "GET", f"/repos/{repo}/pulls",
        params={
            "state": "closed", "head": f"{owner}:{branch}",
            "sort": "updated", "direction": "desc", "per_page": 100,
        },
    )
    merged = [
        pr for pr in (prs if isinstance(prs, list) else [])
        if pr.get("merged_at") and _is_bot_pr_from(pr, repo, branch)
    ]
    return max(merged, key=lambda pr: pr["merged_at"], default=None)


def _unreleased_pin_bump(token: str, repo: str) -> dict | None:
    """The merged pin-bump pull request that no release has shipped yet, if any.

    Both pull requests are squash-merged into the same branch, so the one with
    the later `merged_at` is the later commit there.
    """
    if not PIN_BUMP_BRANCH:
        return None
    bump = _last_merged(token, repo, PIN_BUMP_BRANCH)
    if bump is None:
        return None
    release = _last_merged(token, repo, RELEASE_BRANCHES[repo])
    if release is not None and release["merged_at"] >= bump["merged_at"]:
        return None
    return bump


def _behind_base(token: str, repo: str, base_branch: str, head_sha: str) -> int | None:
    """How many commits of the base branch the head is not built on. None when unknown."""
    try:
        data, _ = _github_request(token, "GET", f"/repos/{repo}/compare/{quote(base_branch)}...{head_sha}")
        return int(data["behind_by"])
    except Exception as exc:
        print(f"  Warning: could not compare {head_sha[:12]} with {base_branch} in {repo}: {exc}")
        return None


def _release_extra_files(token: str, repo: str, pr: dict) -> list[str] | None:
    """Changed files that a release is not expected to change. None when the
    files cannot be listed."""
    files = _pr_files(token, repo, pr["number"])
    if not files:
        return None
    expected = set(RELEASE_FILES.get(repo, []))
    extra: list[str] = []
    for f in files:
        name = f.get("filename", "")
        removed_evidence = f.get("status") == "removed" and name.startswith(_RELEASE_REMOVED_DIR)
        if name not in expected and not removed_evidence:
            extra.append(name)
    return extra


def _mark_ready(token: str, pr: dict) -> bool:
    """Take a draft pull request out of draft. Only the GraphQL API can."""
    query = (
        "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
        "{ pullRequest { isDraft } } }"
    )
    try:
        data, _ = _github_request(
            token, "POST", "/graphql", body={"query": query, "variables": {"id": pr.get("node_id")}},
        )
    except Exception as exc:
        print(f"  Could not mark PR #{pr['number']} ready for review: {exc}")
        return False
    if data.get("errors"):
        print(f"  Could not mark PR #{pr['number']} ready for review: {str(data['errors'])[:300]}")
        return False
    return True


def _release_handoff(token: str, repo: str, pr: dict, head_sha: str, fixes: dict, reason: str) -> None:
    """Leave a green release pull request to a maintainer, once per head."""
    number = pr["number"]
    print(f"  PR #{number} (release, gate green) not merged: {reason}")
    if RELEASE_DRY_RUN:
        _pin_bump_dry_run(
            token, repo, pr, head_sha, fixes,
            f"ask a maintainer to review this release pull request instead of merging it, because {reason}",
        )
        return
    login = _request_maintainer_review(token, repo, pr, reason)
    comment = _maintainer_handoff_comment(login, reason, "release")
    _post_github_comment(token, repo, number, _with_ai_disclosure(comment))
    fixes[_fix_key(repo, number, head_sha)] = _pin_bump_record(repo, pr, head_sha, "handoff", maintainer=login)


def _process_release(
    repo: str,
    pr: dict,
    github_token: str,
    self_login: str,
    fixes: dict,
    merges: dict,
    open_pin_bumps: list[dict],
) -> bool:
    """One poll of a release PR. Returns True when it was merged."""
    number = pr["number"]
    pr = _get_pr(github_token, repo, number)  # current head, labels and draft state
    head_sha = _head_sha(pr)
    if pr.get("state") != "open" or not _is_release_pr(pr, repo) or not head_sha:
        return False

    key = _fix_key(repo, number, head_sha)
    status = (fixes.get(key) or {}).get("status")
    # A dry-run note does not count as handled once dry run is switched off, and
    # a head this automation took out of draft is still to be merged.
    to_resume = (status == "dry-run" and not RELEASE_DRY_RUN) or (status == "marked-ready" and not pr.get("draft"))
    if status and not to_resume:
        print(f"  PR #{number} (release) at {head_sha[:12]} already handled ({status})")
        return False
    labels = {(label.get("name") or "").lower() for label in pr.get("labels") or []}
    if HOLD_LABEL and HOLD_LABEL.lower() in labels:
        print(f"  PR #{number} (release) carries the '{HOLD_LABEL}' label; leaving it alone")
        return False

    bump = _unreleased_pin_bump(github_token, repo)
    if bump is None:
        print(f"  PR #{number} (release): no pin bump merged since the last release; leaving it to a maintainer")
        return False
    if open_pin_bumps:
        print(f"  PR #{number} (release) waits for pin-bump PR #{open_pin_bumps[0]['number']} to be merged first")
        return False
    base_branch = (pr.get("base") or {}).get("ref", "")
    if _behind_base(github_token, repo, base_branch, head_sha) != 0:
        print(f"  PR #{number} (release) at {head_sha[:12]} is not built on the tip of {base_branch}; re-checking next poll")
        return False

    gate, names = _gate_status(github_token, repo, base_branch, head_sha, RELEASE_CHECKS.get(repo, []))
    print(f"  PR #{number} (release) at {head_sha[:12]} gate={gate}" + (f" ({', '.join(names)})" if names else ""))
    if gate != "clear":
        return False

    foreign = _foreign_pushers(github_token, repo, head_sha, {PIN_BUMP_AUTHOR.lower()}, RELEASE_BRANCHES[repo])
    if foreign is None:
        print(f"  PR #{number} (release): branch activity does not cover {head_sha[:12]} yet; re-checking next poll")
        return False
    if foreign:
        _release_handoff(
            github_token, repo, pr, head_sha, fixes,
            f"the branch was also pushed to by {', '.join(foreign)}",
        )
        return False
    extra = _release_extra_files(github_token, repo, pr)
    if extra is None:
        _release_handoff(github_token, repo, pr, head_sha, fixes, "no changed files could be listed for the PR")
        return False
    if extra:
        _release_handoff(
            github_token, repo, pr, head_sha, fixes,
            f"the diff touches files a release does not change ({', '.join(extra[:5])})",
        )
        return False

    reason = (
        f"the gating checks passed, it ships pin bump #{bump['number']} "
        "and the diff only touches this repository's release files"
    )
    print(f"  PR #{number} (release, gate green) ships pin bump #{bump['number']}")
    if pr.get("draft"):
        if RELEASE_DRY_RUN:
            _pin_bump_dry_run(
                github_token, repo, pr, head_sha, fixes,
                "mark this release pull request ready for review, then approve and squash-merge it "
                f"at a later poll, because {reason}",
            )
        elif _mark_ready(github_token, pr):
            print(f"  Marked {repo} PR #{number} ready for review at {head_sha[:12]}; merging at a later poll")
            fixes[key] = _pin_bump_record(repo, pr, head_sha, "marked-ready")
        else:
            _post_github_comment(
                github_token, repo, number,
                _with_ai_disclosure(
                    "OpenHands would merge this release pull request (gating checks green, it ships a "
                    "pin bump) but could not mark it ready for review. A maintainer may need to."
                ),
            )
            fixes[key] = _pin_bump_record(repo, pr, head_sha, "handoff")
        return False
    if RELEASE_DRY_RUN:
        _pin_bump_dry_run(
            github_token, repo, pr, head_sha, fixes,
            f"approve and squash-merge this release pull request, because {reason}",
        )
        return False

    if not _approve_pr(github_token, repo, number, f"✅ Auto-approved by OpenHands: {reason}."):
        fixes[key] = _pin_bump_record(repo, pr, head_sha, "handoff")
        return False

    merge_body = (
        f"Auto-merged by OpenHands after the gating checks passed: it ships pin bump #{bump['number']}."
        f"\n\nApproved-by: {self_login or 'all-hands-bot'}"
    )
    if _merge_pr(github_token, repo, pr, merge_body):
        merges[key] = {
            "repo": repo,
            "pr_number": number,
            "head_sha": head_sha,
            "classification": "release",
            "merged_at": time.time(),
        }
        print(f"  Merged {repo} PR #{number} at {head_sha[:12]} (release)")
        return True

    # Approved but not merged (branch protection, conflict, stale head, ...).
    _post_github_comment(
        github_token, repo, number,
        _with_ai_disclosure(
            "✅ OpenHands approved this release pull request (gating checks green, it ships a "
            "pin bump) but GitHub refused the merge. A maintainer merge may be needed."
        ),
    )
    fixes[key] = _pin_bump_record(repo, pr, head_sha, "handoff")
    return False


def _build_fix_prompt(
    repo: str, pr: dict, head_sha: str, head_branch: str, failed_checks: list[str], pin_bump: bool = False,
) -> str:
    number = pr.get("number", "?")
    title = pr.get("title", "(no title)")
    body = (pr.get("body") or "").strip() or "(no description)"
    html_url = pr.get("html_url", "")
    base_branch = (pr.get("base") or {}).get("ref", "?")
    clone_url = f"https://github.com/{repo}.git"
    checks_str = "\n".join(f"- {c}" for c in failed_checks) or "- (names unavailable; inspect the check runs via the API)"

    if pin_bump:
        pin_files = ", ".join(PIN_BUMP_FILES.get(repo, [])) or "dependency manifests and lockfiles"
        intro = (
            "You are an AI software engineer. A pin-bump pull request's CI is failing, and "
            "your job is to diagnose the failure and push a fix commit to its branch so CI "
            "goes green. The release bot opened it to move this repository's pins of upstream "
            f"OpenHands releases to newly published versions; it only edits the pin files "
            f"({pin_files}). The failure is almost always a downstream incompatibility "
            "introduced by the new upstream release, not a mistake in the bump itself.\n\n"
        )
        author_kind = "release bot"
        checks_note = (
            "Only the checks listed above gate the merge. Ignore any other failing check on "
            "this commit.\n"
        )
        bump_rule = (
            "Do NOT edit the pin files or the pinned versions: the bump-pins workflow "
            "rebuilds this branch, dropping your commit, as soon as one of them differs from "
            "what it would write. If a pinned release is genuinely unusable (e.g. yanked), "
            "say so and stop.\n"
        )
        branch_note = (
            "The bump-pins workflow owns this branch and keeps commits pushed to it until "
            "the pins next change; pushing a follow-up commit is expected and safe.\n"
        )
    else:
        intro = (
            "You are an AI software engineer. A dependabot version-bump pull request's CI is "
            "failing, and your job is to diagnose the failure and push a fix commit to the "
            "dependabot branch so CI goes green. Dependabot only edits dependency manifests "
            "(package.json, requirements.txt, pyproject.toml, Cargo.toml, go.mod, etc.) and "
            "lockfiles; the failure is almost always a downstream incompatibility introduced by "
            "the bumped version, not a mistake in the bump itself.\n\n"
        )
        author_kind = "dependabot"
        checks_note = ""
        bump_rule = (
            "Do NOT modify the manifest/lockfile bump itself unless the bump is genuinely wrong "
            "(e.g. a yanked release) — explain such a revert explicitly.\n"
        )
        branch_note = (
            "Dependabot owns "
            "this branch; pushing a follow-up commit is expected and safe.\n"
        )

    return (
        f"{intro}"
        f"Repository : {repo}\n"
        f"Clone URL  : {clone_url}\n"
        f"PR #{number}: \"{title}\"\n"
        f"Author     : @{_author_login(pr)} ({author_kind})\n"
        f"Base → Head: {base_branch} ← {head_branch}\n"
        f"Head SHA   : {head_sha}\n"
        f"URL        : {html_url}\n"
        f"\nFailing checks on {head_sha[:12]}:\n{checks_str}\n{checks_note}"
        f"\nPR Description:\n---\n{body}\n---\n\n"
        "Required workflow:\n"
        "1. Clone the repository into a fresh working directory inside the workspace.\n"
        f"   Example: `git clone {clone_url} fix-{number}` then `cd fix-{number}`.\n"
        "   Use the GITHUB_TOKEN secret for any authenticated git/gh operations; never print it.\n"
        "2. Fetch and check out the PR head branch, then verify HEAD matches the SHA above.\n"
        f"   Example: `git fetch origin {head_branch}` then `git checkout {head_branch}` then "
        f"`git rev-parse HEAD` (must equal {head_sha}).\n"
        "3. Identify the failing checks. Use `gh run list` / `gh run view` / `gh api` with "
        "GITHUB_TOKEN, or the GitHub REST API, to fetch logs for the failed check runs. "
        "Do NOT rerun CI yet.\n"
        "4. Read the failing log and pinpoint the root cause. Correlate it with the dependency "
        "version change in the PR diff (`gh pr diff` or `git diff` against the base branch).\n"
        "5. Make the minimal source fix needed for the bumped dependency to work. Prefer "
        "adapting call sites, types, or config over pinning or reverting the version bump. "
        f"{bump_rule}"
        "6. Run the repo's own test/lint/build commands locally to confirm the fix works "
        "before pushing. Only push once local checks pass (or are clearly unrelated).\n"
        f"7. Commit the fix with a clear message and push to `{head_branch}`. {branch_note}"
        "8. Optionally rerun just the failed CI jobs with `gh run rerun <id> --failed`.\n"
        "9. Report back concisely: what was failing, the root cause, the fix you pushed "
        "(commit SHA), and the resulting CI status. Do NOT close or merge the PR.\n\n"
        "Constraints:\n"
        "- Push only to the PR head branch listed above. Never force-push, never push to the "
        "base branch, never merge or close the PR.\n"
        "- Keep the change minimal and focused on restoring CI. Do not reformat unrelated code.\n"
        "- If after genuine effort the failure cannot be fixed from source (e.g. an upstream "
        "bug in the released dependency), say so clearly and leave the PR open rather than "
        "reverting the bump silently.\n"
        "- Delete the cloned working directory you created in step 1 before finishing.\n"
    )


def _process_fix_request(
    github_token: str,
    agent_url: str,
    api_key: str,
    openhands_url: str,
    repo: str,
    pr: dict,
    head_sha: str,
    fixes: dict,
    failed_checks: list[str] | None = None,
    pin_bump: bool = False,
) -> str | None:
    number = pr["number"]
    head_branch = _head_branch(pr)
    title = pr.get("title", "(no title)")
    key = _fix_key(repo, number, head_sha)

    print(f"  Queuing fix for {repo} PR #{number} at {head_sha[:12]}: {title}")
    if failed_checks is None:
        failed_checks = _failed_check_names(github_token, repo, head_sha)
    prompt = _build_fix_prompt(repo, pr, head_sha, head_branch, failed_checks, pin_bump=pin_bump)

    try:
        conv_id = create_conversation(agent_url, api_key, prompt)
    except Exception as exc:
        print(f"  Error creating fix conversation for {repo} PR #{number}: {exc}")
        return None

    fixes[key] = {
        "repo": repo,
        "pr_number": number,
        "head_sha": head_sha,
        "head_branch": head_branch,
        "status": "active",
        "conversation_id": conv_id,
        "last_activity": time.time(),
    }
    print(f"  Created fix conversation {conv_id}")

    conv_url = f"{openhands_url}/conversations/{conv_id}"
    _post_github_comment(
        github_token,
        repo,
        number,
        _with_ai_disclosure(
            "🤖 **OpenHands is fixing the failing CI on this "
            f"{'pin bump' if pin_bump else 'dependabot version bump'}.**\n\n"
            f"Head commit: `{head_sha}`\n"
            f"View the conversation: {conv_url}"
        ),
    )
    return conv_id


def _check_fix_completion(
    rec: dict,
    latest_open_prs: dict[int, dict],
    repo: str,
    github_token: str,
    agent_url: str,
    api_key: str,
) -> None:
    if (time.time() - rec.get("last_activity", 0.0)) < DONE_DEBOUNCE:
        return

    conv_id = rec["conversation_id"]
    pr_number = rec["pr_number"]
    reviewed_sha = rec.get("head_sha", "")
    current_pr = latest_open_prs.get(pr_number)

    if not current_pr:
        rec["status"] = "closed"
        _stop_conversation(agent_url, api_key, conv_id)
        print(f"  {repo} PR #{pr_number} closed/merged — abandoning fix")
        return

    current_sha = _head_sha(current_pr)
    # If the head advanced (e.g. OpenHands already pushed, or dependabot re-bumped),
    # mark the prior attempt done; a new key will pick up the new SHA.
    if current_sha and reviewed_sha and current_sha != reviewed_sha:
        rec["status"] = "closed"
        print(f"  {repo} PR #{pr_number} head advanced {reviewed_sha[:12]} → {current_sha[:12]}; prior fix attempt closed")
        return

    try:
        status = conversation_status(agent_url, api_key, conv_id)
    except Exception as exc:
        print(f"  Warning: could not get status for {conv_id}: {exc}")
        return

    print(f"  {repo} PR #{pr_number} conversation {conv_id} → status={status}")
    if status not in TERMINAL_STATUSES:
        return

    try:
        final = conversation_final_response(agent_url, api_key, conv_id)
    except Exception:
        final = ""

    if status in {"error", "stuck"}:
        comment_body = _with_ai_disclosure(
            f"⚠️ **OpenHands encountered a problem** fixing the failing CI at commit "
            f"`{reviewed_sha[:12]}` (status: `{status}`).\n\n{final}".strip()
        )
    else:
        comment_body = _with_ai_disclosure(
            final
            or f"✅ **OpenHands finished working on the failing CI for commit `{reviewed_sha[:12]}`.** "
            "See the conversation for details."
        )

    _post_github_comment(github_token, repo, pr_number, comment_body)
    rec["status"] = "closed"
    rec["completed_at"] = time.time()
    print(f"  Posted fix summary for {repo} PR #{pr_number} at {reviewed_sha[:12]}")


def _trim_seen(repo_state: dict, open_prs: dict) -> None:
    # A record is only ever looked up for an open pull request. Kept after the
    # pull request is merged or closed, they pile up until the state is larger
    # than the KV store takes for one value (64 KB), and no later poll can save.
    fixes = repo_state.setdefault("fixes", {})
    for k in [
        k for k, v in fixes.items()
        if v.get("status") != "active" and v.get("pr_number") not in open_prs
    ]:
        del fixes[k]
    if len(fixes) > MAX_SEEN_FIXES:
        # Drop oldest closed entries first.
        closed = sorted(
            (k for k, v in fixes.items() if v.get("status") != "active"),
            key=lambda k: fixes[k].get("last_activity", 0),
        )
        for k in closed[: len(fixes) - MAX_SEEN_FIXES]:
            del fixes[k]

    merges = repo_state.setdefault("merges", {})
    for k in [k for k, v in merges.items() if v.get("pr_number") not in open_prs]:
        del merges[k]
    if len(merges) > MAX_SEEN_FIXES:
        # Drop oldest merged keys first; a merged PR cannot reopen.
        oldest = sorted(merges, key=lambda k: merges[k].get("merged_at", 0))
        for k in oldest[: len(merges) - MAX_SEEN_FIXES]:
            del merges[k]


def _process_repo(
    repo: str,
    github_token: str,
    agent_url: str,
    api_key: str,
    openhands_url: str,
    state: dict,
    self_login: str = "",
) -> str | None:
    print(f"=== {repo} ===")
    try:
        _verify_repo(github_token, repo)
    except Exception as exc:
        print(f"  Skipping {repo}: {exc}")
        return None

    repo_state = state.setdefault("repos", {}).setdefault(repo, {"fixes": {}, "merges": {}})
    fixes: dict = repo_state.setdefault("fixes", {})
    merges: dict = repo_state.setdefault("merges", {})

    open_prs = _list_open_prs(github_token, repo) if HANDLE_DEPENDABOT else []
    pin_bumps = _list_pin_bump_prs(github_token, repo) if PIN_BUMP_BRANCH else []
    releases = _list_release_prs(github_token, repo)
    latest_open_prs = {pr["number"]: pr for pr in [*open_prs, *pin_bumps, *releases]}
    if HANDLE_DEPENDABOT:
        print(f"Found {len(open_prs)} open PR(s) in {repo}")
    if PIN_BUMP_BRANCH:
        print(f"Found {len(pin_bumps)} open pin-bump PR(s) from {PIN_BUMP_BRANCH}")
    if repo in RELEASE_BRANCHES:
        print(f"Found {len(releases)} open release PR(s) from {RELEASE_BRANCHES[repo]}")

    last_conversation_id = None
    active_count = sum(1 for v in fixes.values() if v.get("status") == "active")

    for pr in open_prs:
        number = pr["number"]
        head_sha = _head_sha(pr)

        if not _is_dependabot(pr):
            continue
        if not head_sha:
            print(f"  PR #{number} has no head SHA; skipping")
            continue

        key = _fix_key(repo, number, head_sha)
        if key in fixes:
            rec = fixes[key]
            print(f"  PR #{number} (dependabot) at {head_sha[:12]} already handled ({rec.get('status')})")
            continue

        fresh_pr = _get_pr(github_token, repo, number)
        fresh_head_sha = _head_sha(fresh_pr)
        if fresh_head_sha != head_sha:
            print(f"  PR #{number} head changed during poll ({head_sha[:12]} → {fresh_head_sha[:12]}); using latest")
            head_sha = fresh_head_sha
            key = _fix_key(repo, number, head_sha)
            if key in fixes:
                continue
        if not _is_dependabot(fresh_pr):
            print(f"  PR #{number} no longer by dependabot; skipping")
            continue

        ci = _ci_status(github_token, repo, head_sha)
        print(f"  PR #{number} (dependabot) at {head_sha[:12]} CI={ci}")
        if ci in ("running", "unknown"):
            continue

        if AUTO_MERGE_DEPENDABOT and ci == "clear":
            # A green head: merge it if it is a version-only bump or a minimal
            # companion fix, otherwise hand it to a maintainer. PRs whose CI
            # was fixed by this automation arrive here on a later poll, once
            # the pushed fix has advanced the head SHA. Every mergeable PR in
            # a poll is merged; there is no per-run cap.
            _maybe_merge_green_dependabot(github_token, repo, fresh_pr, head_sha, fixes, merges)
            continue
        if ci == "clear":
            continue

        if active_count >= MAX_CONCURRENT_FIXES:
            print(f"  PR #{number} needs a fix but {active_count} in-flight (max {MAX_CONCURRENT_FIXES}); deferring")
            continue

        conv_id = _process_fix_request(
            github_token, agent_url, api_key, openhands_url, repo, fresh_pr, head_sha, fixes,
        )
        if conv_id:
            last_conversation_id = conv_id
            active_count += 1

    for pr in pin_bumps:
        conv_id, _ = _process_pin_bump(
            repo, pr, github_token, self_login, agent_url, api_key, openhands_url,
            fixes, merges, active_count,
        )
        if conv_id:
            last_conversation_id = conv_id
            active_count += 1

    for pr in releases:
        _process_release(repo, pr, github_token, self_login, fixes, merges, pin_bumps)

    for rec in list(fixes.values()):
        if rec.get("status") != "active":
            continue
        _check_fix_completion(rec, latest_open_prs, repo, github_token, agent_url, api_key)

    _trim_seen(repo_state, latest_open_prs)
    repo_state["updated_at"] = time.time()
    return last_conversation_id


def main() -> str | None:
    state = load_state()
    agent_url = os.environ.get("AGENT_SERVER_URL", "").rstrip("/")
    api_key = _get_env_key()

    github_token = _resolve_github_token()
    self_login = _verify_token(github_token)

    try:
        openhands_url = get_secret("OPENHANDS_URL").rstrip("/") or DEFAULT_OPENHANDS_URL
    except Exception:
        openhands_url = DEFAULT_OPENHANDS_URL

    last_conversation_id = None
    for entry in REPOS:
        repo = entry["repo"]
        try:
            conv_id = _process_repo(repo, github_token, agent_url, api_key, openhands_url, state, self_login)
            if conv_id:
                last_conversation_id = conv_id
        except Exception as exc:
            print(f"Error processing {repo}: {exc}")

    state["updated_at"] = time.time()
    save_state(state)
    return last_conversation_id


if __name__ == "__main__":
    try:
        conversation_id = main()
        fire_callback("COMPLETED", conversation_id=conversation_id)
    except Exception as exc:
        import traceback

        traceback.print_exc()
        fire_callback("FAILED", str(exc))
        sys.exit(1)
