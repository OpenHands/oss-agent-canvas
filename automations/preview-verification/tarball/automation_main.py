"""Automation entrypoint: verify a labelled PR on a deploy-repo feature preview or a fleet VM.

`verify-this`: the runner waits for the PR's image, opens a deploy-repo `feature`
PR pinning it, and waits for the preview to run it. `verify-this-on-vm` (see
vm_fleet.py and channel_release.py): unless a fleet workflow ran on the fleet VM
recently, the runner waits for the image, releases it to a Replicated channel,
reinstalls the VM on that channel and seeds the test login. Either way it then
starts an agent conversation that follows
verification_prompt.md from a fresh clone of this repo and posts the evidence on
the labelled PR, and finally removes the label. The service's prompt/plugin
presets build a CLI-mode agent without the browser tool that the feature test
needs, which is why this runner builds its own.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
from pathlib import Path

import channel_release
import vm_fleet
from deployment import PLUGIN_REPO
from components import Row, attach_section, plugin_row, preview_rows, render_section, running_row, vm_rows
from preview_pr import (
    FEATURE_LABEL,
    DEPLOY_REPO,
    ENV_TARGETS,
    GITHUB_TOKEN_SECRET,
    PIN_TARGETS,
    SOURCE_REPOS,
    TARGETS,
    TRIGGER_PERMISSIONS,
    VERIFY_LABEL,
    VERIFY_ON_VM_LABEL,
    VM_REPOS,
    GitHub,
    Pin,
    PreviewError,
    app_url,
    auth_url,
    build_blocker,
    embed_screenshots,
    fork_reason,
    get_secret,
    keycloak_login_url,
    parse_sibling_choice,
    pr_references,
    sibling_prompt,
    smoke_environment,
    wait_for_image,
    wait_for_preview,
)

PROMPT_PATH = Path("plugins/preview-verification/scripts/verification_prompt.md")
PLUGIN_MANIFEST = Path("plugins/preview-verification/.plugin/plugin.json")
CONFIG_PATH = Path(__file__).resolve().parent / "config.json"
AI_NOTE = "\n\n_This comment was posted by an AI agent (OpenHands) on behalf of the user._"

# The OpenHands LLM proxies only serve requests whose leading system text starts with the
# SDK's agent-identity sentence (see openhands.sdk.llm.utils.openhands_provider).
# OPENHANDS_SYSTEM_IDENTITY. The SDK prepends it automatically only for the production
# proxy URL, so lead with it here to stay correct on any proxy base URL.
SIBLING_SYSTEM_PROMPT = (
    "You are OpenHands agent, a helpful AI assistant that can interact"
    " with a computer to solve tasks.\n\n"
    "You choose which related pull requests a preview verification must deploy together with "
    "the change under test. Answer only with the requested JSON list."
)
# Runs are capped at 30 minutes; these leave the agent about 10.
IMAGE_WAIT_SECONDS = 8 * 60
DEPLOY_WAIT_SECONDS = 12 * 60
# The VM path adds a release and a reinstall to the same 30 minute run; each stage gets what is left after the
# agent's share.
RUN_SECONDS = 29 * 60
AGENT_RESERVE_SECONDS = 10 * 60
# Only the runner publishes releases. The agent tests the PR's code and must not hold a token that can release.
WITHHELD_SECRETS = frozenset({"REPLICATED_API_TOKEN"})
# The App token in `github_token` cannot upload attachments; this personal access token can.
SCREENSHOT_TOKEN_SECRET = "ALL_HANDS_BOT_GITHUB_TOKEN"
# A deploy-repo change may not restart the app, so an already-running preview gets this long after its head commit.
SYNC_SETTLE_SECONDS = 8 * 60


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.is_file() else {}


def labelled_pr(event_payload: str) -> tuple[str, dict, str]:
    # Three event shapes reach here. The built-in `github` source hands scripts its parsed GitHub model
    # under `event` (with `action`). A custom webhook source wraps the raw GitHub payload under `payload`
    # and carries the bare action (e.g. "labeled") under `_event_key`. And this deployment's dispatcher
    # nests the raw payload one level deeper, as `event.payload`, keeping the raw payload's own top-level
    # `action`. Either way the webhook's top-level `label` is dropped, so check the PR's own labels.
    message = json.loads(event_payload or "{}")
    event = message.get("event") or {}
    if "payload" in event:
        event = event.get("payload") or {}
        action = event.get("action")
    elif "payload" in message:
        event = message.get("payload") or {}
        action = message.get("_event_key") or event.get("action")
    else:
        action = event.get("action")
    repo = (event.get("repository") or {}).get("full_name")
    pr = event.get("pull_request") or {}
    labels = {label.get("name") for label in pr.get("labels") or []}
    if repo not in SOURCE_REPOS or action != "labeled" or not labels & {VERIFY_LABEL, VERIFY_ON_VM_LABEL}:
        raise PreviewError(
            f"Expected a `{VERIFY_LABEL}` or `{VERIFY_ON_VM_LABEL}` pull_request.labeled event from {sorted(SOURCE_REPOS)}"
        )
    return repo, pr, event["sender"]["login"]


def triggering_label(github: GitHub, repo: str, pr: dict) -> str:
    """The verify label that started this run; with both on the PR, the one added last."""
    present = [label for label in (VERIFY_LABEL, VERIFY_ON_VM_LABEL) if label in {l["name"] for l in pr["labels"]}]
    if len(present) == 1:
        return present[0]
    return next(name for name in reversed(github.labeled_names(repo, pr["number"])) if name in present)


def evidence_instructions(source_repo: str, number: int) -> str:
    return (
        f"- Screenshot upload (GitHub attachments of {source_repo}; nothing is committed): "
        f"`cd plugins/preview-verification/scripts && {SCREENSHOT_TOKEN_SECRET}=\"${SCREENSHOT_TOKEN_SECRET}\" "
        f"PREVIEW_EVIDENCE_REPOS={','.join(sorted(SOURCE_REPOS))} "
        f"python3 upload_screenshots.py --repo {source_repo} evidence/*.png`\n"
        f"- Evidence comment: post it on {source_repo}#{number}, the PR that was labelled: "
        f"`gh pr comment {number} --repo {source_repo} --body-file <comment-file>`"
    )


def smoke_instruction(env: str) -> str:
    return (
        "- Smoke command: `cd plugins/preview-verification/scripts && bash setup.sh && "
        'PREVIEW_TEST_EMAIL="$PREVIEW_TEST_EMAIL" PREVIEW_TEST_USERNAME="$PREVIEW_TEST_USERNAME" '
        f'PREVIEW_TEST_PASSWORD="$PREVIEW_TEST_PASSWORD" {env} python3 preview_verification.py`'
    )


class Budget:
    """Stage timeouts that leave the agent its share of the run."""

    def __init__(self, total: float, reserve: float):
        self.deadline = time.monotonic() + total - reserve
        self.reserve = reserve

    def cap(self, stage: str, limit: float) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise PreviewError(
                f"Not enough of the run was left to {stage}: the agent needs the last {self.reserve // 60:.0f} minutes."
            )
        return min(limit, left)


def vm_target(instance: str, channel: str, image: str) -> tuple[str, str, str]:
    """The Target section's where, what-is-deployed and smoke-command lines for a fleet VM."""
    where = (
        f"- Fleet VM: {instance}, a self-hosted OHE install. There is no deploy-repo PR.\n"
        f"- APP_URL={vm_fleet.app_url(instance)}  AUTH_URL={vm_fleet.auth_url(instance)}\n"
    )
    deployed = (
        f"- The VM was reinstalled from the Replicated channel `{channel}`, whose release runs the change under test "
        f"as `{image}`. The change is deployed, so test it as you would on a preview.\n"
        "- This is a self-hosted OHE install, not saas, so a behavior that only exists in saas may be absent; say so "
        "when a feature step cannot apply.\n"
        f"- Conversations use the install's built-in LLM, which has no key in the seeded org `{vm_fleet.PREVIEW_TEST_ORG}`, "
        f"so a conversation there cannot start. The member's `{vm_fleet.PERSONAL_WORKSPACE}` has a working key. The smoke script "
        f"picks `{vm_fleet.PERSONAL_WORKSPACE}` in the org switcher at the bottom of the sidebar (step `positive:workspace`) before "
        f"its conversation steps. Do the same before you start a conversation, and switch back to `{vm_fleet.PREVIEW_TEST_ORG}` "
        "for checks that need the member role in an organization; the member owns that workspace.\n"
        f"- The app's own login page offers only GitHub and GitLab. The smoke script signs in at {vm_fleet.login_url(instance)} "
        "instead; use that URL for any browser session of your own."
    )
    env = (
        smoke_environment(instance, vm_fleet.app_url(instance), vm_fleet.auth_url(instance), fleet_vm=True)
    )
    return where, deployed, env


def _sibling_line(pin: Pin, preview: int | None) -> str:
    """One deployed-with-it line for a sibling pin: an env sibling sets an env var, an image sibling serves a path."""
    head = f"\n  - {pin.pr['html_url']} ({pin.ref}, `{pin.pr['title']}`), head {pin.pr['head']['sha']}, "
    if pin.target.kind == "env":
        return head + (
            f"as `{pin.target.pin_text(pin.value)}` in every conversation sandbox (no image, no served path). "
            f"Why: {pin.reason}"
        )
    return head + f"as `{pin.target.image}` served at {app_url(preview)}{pin.target.served_at}. Why: {pin.reason}"


def build_task(
    prompt: str,
    repos_context: str,
    source_repo: str,
    source_pr: dict,
    preview: int | None,
    run_id: str,
    siblings: list[Pin] = (),
    vm_instance: str | None = None,
    vm_channel: str | None = None,
) -> str:
    change = (
        f"- Change under test: {source_pr['html_url']} ({source_repo}#{source_pr['number']}, "
        f"`{source_pr['title']}`), head {source_pr['head']['sha']}\n"
    )
    if vm_instance:
        image = f"{TARGETS[source_repo].image}:{TARGETS[source_repo].tag(source_pr['head']['sha'])}"
        where, deployed, smoke_env = vm_target(vm_instance, vm_channel, image)
    elif source_repo == DEPLOY_REPO:
        deployed = (
            "- The change under test is the deploy-repo PR itself, and the preview is already deployed from its head. "
            "Read its diff to see what it deploys (pinned image tags, values) and follow the upstream PRs it references."
        )
    else:
        target = PIN_TARGETS[source_repo]
        if target.kind == "env":
            value = target.value(source_repo, source_pr["head"]["sha"])
            deployed = (
                f"- The preview is already deployed and loads that head as `{target.pin_text(value)}` in every "
                "conversation sandbox the preview starts; there is no image or served path for this change"
            )
        else:
            deployed = (
                f"- The preview is already deployed and runs that head as `{target.image}`, "
                f"served at {app_url(preview)}{target.served_at}"
            )
        if target.agent_note:
            deployed += f"\n- {target.agent_note}"
        if siblings:
            deployed += "\n- Deployed with it, because the change needs them, so test the combined behavior:" + "".join(
                _sibling_line(pin, preview) for pin in siblings
            )
    if not vm_instance:
        where = (
            f"- deploy-repo PR: {DEPLOY_REPO}#{preview} (N = {preview}), preview {app_url(preview)}\n"
            f"- APP_URL={app_url(preview)}  AUTH_URL={auth_url(preview)}\n"
            f"- LOGIN_URL={keycloak_login_url(app_url(preview), auth_url(preview))}\n"
            "  The app's own login page offers only GitHub and GitLab. Use LOGIN_URL for any browser session of your own.\n"
        )
        smoke_env = smoke_environment(f"PR {preview}", app_url(preview), auth_url(preview))
    target_section = (
        "## Target\n\n" + where + change + deployed
        + "\n" + smoke_instruction(smoke_env)
        + "\n" + evidence_instructions(source_repo, source_pr["number"])
    )
    run = f"## Automation run\n\nRun ID: {run_id}" if run_id else ""
    return "\n\n".join(s for s in (repos_context, run, target_section, f"## Task\n\n{prompt}") if s)


def open_workspace():
    from openhands.sdk.workspace.remote.base import RemoteWorkspace
    from openhands.workspace import OpenHandsCloudWorkspace

    session_key = os.environ.get("OH_SESSION_API_KEYS_0") or os.environ.get("SESSION_API_KEY")
    if agent_server_url := os.environ.get("AGENT_SERVER_URL"):
        return RemoteWorkspace(
            host=agent_server_url,
            api_key=session_key,
            working_dir=os.path.expanduser(os.environ.get("WORKSPACE_BASE", "/workspace")),
        )
    return OpenHandsCloudWorkspace(
        local_agent_server_mode=True,
        cloud_api_url=os.environ["OPENHANDS_CLOUD_API_URL"],
        cloud_api_key=os.environ["OPENHANDS_API_KEY"],
        keep_alive=True,
    )


def load_llm(workspace):
    model_profile = os.environ.get("AUTOMATION_MODEL") or None
    try:
        return workspace.get_llm(profile_name=model_profile)
    except FileNotFoundError:
        if not model_profile:
            raise
        return workspace.get_llm()


def sibling_candidates(github: GitHub, source_repo: str, pr: dict) -> list[tuple[str, dict, list[str]]]:
    """Open, same-repo PRs in other supported repos that this PR links to or that link to it."""
    refs = pr_references(f"{pr['title']}\n{pr.get('body') or ''}") | github.cross_referencing_prs(source_repo, pr["number"])
    candidates = []
    for repo, number in sorted(refs):
        if repo == source_repo or repo not in PIN_TARGETS:
            continue
        try:
            other = github.pull(repo, number)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:  # `owner/repo#N` also names issues, which /pulls does not know.
                continue
            raise
        if other["state"] == "open" and fork_reason(repo, other) is None:
            candidates.append((repo, other, github.pr_files(repo, number)))
    return candidates


def choose_siblings(workspace, github: GitHub, source_repo: str, pr: dict) -> list[Pin]:
    """The related PRs the change needs deployed with it; one LLM call, made only when there are candidates."""
    from openhands.sdk import Message, TextContent

    candidates = sibling_candidates(github, source_repo, pr)
    if not candidates:
        return []
    prompt = sibling_prompt(source_repo, pr, github.pr_files(source_repo, pr["number"]), candidates)
    llm = load_llm(workspace)
    response = llm.completion([
        Message(role="system", content=[TextContent(text=SIBLING_SYSTEM_PROMPT)]),
        Message(role="user", content=[TextContent(text=prompt)]),
    ])
    text = "".join(part.text for part in response.message.content if isinstance(part, TextContent))
    by_ref = {(repo, other["number"]): other for repo, other, _ in candidates}
    return [
        Pin(repo, by_ref[(repo, number)], PIN_TARGETS[repo], reason)
        for repo, number, reason in parse_sibling_choice(text, candidates)
    ]


def wait_for_images(github: GitHub, pins: list[Pin], timeout: float) -> None:
    """Wait for every pinned image within one shared deadline; a sibling's failure names that sibling.

    Env pins set an env var from the PR head, not an image, so there is nothing to build or wait for; skip them.
    """
    deadline = time.monotonic() + timeout
    for pin in pins:
        if pin.target.kind == "env":
            continue
        current = github.pull(pin.repo, pin.pr["number"])
        sha = pin.pr["head"]["sha"]
        try:
            wait_for_image(
                pin.target.image,
                pin.tag,
                max(0.0, deadline - time.monotonic()),
                blocker=lambda waited, pin=pin, sha=sha, current=current: build_blocker(
                    github.workflow_runs(pin.repo, pin.target.build_workflow, sha),
                    pin.target,
                    pin.tag,
                    current["mergeable"],
                    waited,
                ),
            )
        except PreviewError as exc:
            if pin.reason:
                raise PreviewError(f"{pin.ref}, which this PR needs deployed with it: {exc}") from exc
            raise


def agent_secrets(secrets: dict) -> dict:
    return {name: secret for name, secret in secrets.items() if name not in WITHHELD_SECRETS}


def run_conversation(workspace, task_parts: dict) -> Path:
    """Run the agent on a fresh clone of this repo and return the clone."""
    # SDK imports stay here so the pure helpers above import without the SDK installed.
    from openhands.sdk import Conversation
    from openhands.sdk.automation import automation_conversation_kwargs
    from openhands.tools.preset.default import get_default_agent

    clone = workspace.clone_repos([{"url": PLUGIN_REPO, "ref": load_config().get("ref", "main")}])
    if clone.failed_repos:
        raise RuntimeError(f"Could not clone {PLUGIN_REPO}; check the GitHub connection")
    repo_dir = Path(next(iter(clone.repo_mappings.values())).local_path)

    conversation = Conversation(
        agent=get_default_agent(llm=load_llm(workspace), cli_mode=False),
        workspace=workspace,
        delete_on_close=False,
        **automation_conversation_kwargs(),
    )
    conversation.update_secrets(agent_secrets(workspace.get_secrets()))
    task = build_task(
        (repo_dir / PROMPT_PATH).read_text(),
        workspace.get_repos_context(clone.repo_mappings),
        **task_parts,
    )
    try:
        conversation.send_message(task)
        conversation.run()
    finally:
        conversation.close()
    return repo_dir


def drop_label(github: GitHub, repo: str, number: int, label: str) -> None:
    """The last step of a run. The verdict is already posted, so a GitHub error here is logged and does not fail the run."""
    try:
        github.remove_label(repo, number, label)
    except Exception as exc:
        print(f"Could not remove `{label}` from {repo}#{number}; remove it by hand: {exc}", file=sys.stderr)


def authorize(github: GitHub, source_repo: str, number: int, sender: str, label: str = VERIFY_LABEL) -> None:
    """Only users with write access or above may start a run, since it deploys the PR's code with stored credentials."""
    permission = github.permission(source_repo, sender)
    if permission in TRIGGER_PERMISSIONS:
        return
    github.remove_label(source_repo, number, label)
    github.comment(source_repo, number, (
        f"Removed `{label}`: only users with write access to this repository can start preview verification."
        + AI_NOTE
    ))
    raise PreviewError(f"{sender} has `{permission}` permission on {source_repo}; write or admin required")


def verify_deploy_pr(workspace, github: GitHub, pr: dict) -> None:
    """The labelled deploy-repo PR is the preview: make sure it has one, test it, and leave the PR open."""
    number = pr["number"]
    try:
        note_screenshot_secret()
        if pr["base"]["ref"] != "main":
            raise PreviewError(f"feature previews are only built for PRs into main, and this PR targets `{pr['base']['ref']}`")
        if FEATURE_LABEL in {label["name"] for label in pr["labels"]}:
            settle_until = github.commit_time(DEPLOY_REPO, pr["head"]["sha"]) + SYNC_SETTLE_SECONDS
            time.sleep(max(0.0, settle_until - time.time()))
            since = None
        else:
            since = time.time()
            github.add_label(DEPLOY_REPO, number, FEATURE_LABEL)
        wait_for_preview(number, since, "/", DEPLOY_WAIT_SECONDS)
        rows = [*safe_rows("Components", lambda: preview_rows(github, number, TARGETS, ENV_TARGETS, [])), running_row(app_url(number))]
        comment = run_and_publish_evidence(workspace, github, DEPLOY_REPO, number, {
            "source_repo": DEPLOY_REPO,
            "source_pr": pr,
            "preview": number,
            "run_id": os.environ.get("AUTOMATION_RUN_ID", ""),
        }, rows)
        if not comment:
            github.comment(DEPLOY_REPO, number, "Preview verification finished without an evidence comment." + AI_NOTE)
    except Exception as exc:
        github.comment(DEPLOY_REPO, number, f"Preview verification could not run: {exc}" + AI_NOTE)
        raise
    finally:
        drop_label(github, DEPLOY_REPO, number, VERIFY_LABEL)


def safe_rows(component: str, compute) -> list[Row]:
    """Rows for the comment's component list. The list is a report, so a failure shows in it and does not fail the run."""
    try:
        rows = compute()
    except Exception as exc:
        print(f"Could not determine {component}: {exc}", file=sys.stderr)
        return [Row(component, "unavailable", f"could not be determined: {exc}")]
    return rows if isinstance(rows, list) else [rows]


def run_and_publish_evidence(workspace, github: GitHub, source_repo: str, number: int, task: dict, rows: list[Row]) -> dict | None:
    """Run the agent, whose evidence comment lands on the labelled PR, then add the component versions and show its screenshots as images."""
    previous = github.evidence_comment(source_repo, number)
    repo_dir = run_conversation(workspace, task)
    comment = github.evidence_comment(source_repo, number, after_id=previous["id"] if previous else 0)
    if comment:
        ref = load_config().get("ref", "main")
        rows = [*rows, *safe_rows("Verification plugin", lambda: plugin_row(repo_dir, PLUGIN_REPO, ref, PLUGIN_MANIFEST))]
        body = attach_section(embed_screenshots(comment["body"]), render_section(rows))
        if body != comment["body"]:
            github.edit_comment(source_repo, comment["id"], body)
    return comment


def verify(workspace, github: GitHub, source_repo: str, source_pr: dict) -> None:
    if source_repo == DEPLOY_REPO:
        verify_deploy_pr(workspace, github, source_pr)
        return
    # An env-pinned source repo (e.g. OpenHands/extensions) has no image Target: its head reaches the
    # preview as an env var, so there is no image wait and the preview is read at "/".
    target = TARGETS.get(source_repo)
    source_target = PIN_TARGETS[source_repo]
    readiness_path = target.readiness_path if target else "/"
    number = source_pr["number"]
    preview = None
    try:
        note_screenshot_secret()
        current = github.pull(source_repo, number)
        if reason := fork_reason(source_repo, current):
            raise PreviewError(reason)
        siblings = choose_siblings(workspace, github, source_repo, current)
        pins = [Pin(source_repo, source_pr, source_target), *siblings]
        wait_for_images(github, pins, IMAGE_WAIT_SECONDS)
        pinned_at = time.time()
        preview = github.open_preview_pr(pins)
        wait_for_preview(preview, pinned_at, readiness_path, DEPLOY_WAIT_SECONDS)
        rows = [*safe_rows("Components", lambda: preview_rows(github, preview, TARGETS, ENV_TARGETS, pins)), running_row(app_url(preview))]
        comment = run_and_publish_evidence(workspace, github, source_repo, number, {
            "source_repo": source_repo,
            "source_pr": source_pr,
            "preview": preview,
            "run_id": os.environ.get("AUTOMATION_RUN_ID", ""),
            "siblings": siblings,
        }, rows)
        if not comment:
            note = f"Preview verification finished without an evidence comment; see {DEPLOY_REPO}#{preview}."
            github.comment(source_repo, number, note + AI_NOTE)
    except Exception as exc:
        # Source PRs can be public: error text goes to the private deploy-repo PR, only a link goes here.
        if preview:
            details = github.comment(DEPLOY_REPO, preview, f"Preview verification could not run: {exc}" + AI_NOTE)
            note = f"Preview verification could not run. Details: {details}"
        elif isinstance(exc, PreviewError):
            note = f"Preview verification could not run: {exc}"
        else:
            note = "Preview verification could not run, and stopped before a preview was created; the automation run log has the details."
        github.comment(source_repo, number, note + AI_NOTE)
        raise
    finally:
        if preview:
            github.close_preview_pr(preview)
        drop_label(github, source_repo, number, VERIFY_LABEL)


def required_secret(name: str) -> str:
    try:
        return get_secret(name)
    except urllib.error.HTTPError as exc:
        raise PreviewError(f"The `{name}` secret is not available to the automation.") from exc


def optional_secret(name: str) -> str | None:
    """None when the deployment doesn't register the secret; PreviewError for anything else."""
    try:
        return get_secret(name)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def note_screenshot_secret() -> None:
    """Evidence works without the screenshot bot token; only uploads are skipped."""
    if optional_secret(SCREENSHOT_TOKEN_SECRET) is None:
        print(f"note: {SCREENSHOT_TOKEN_SECRET} is not registered; evidence will be text-only", flush=True)


def verify_on_vm(workspace, github: GitHub, source_repo: str, source_pr: dict) -> None:
    """Reinstall the fleet VM on a channel that carries the PR's image, unless a fleet workflow ran on it recently."""
    number = source_pr["number"]
    instance = vm_fleet.INSTANCE
    try:
        if source_repo not in VM_REPOS:
            raise PreviewError(f"`{VERIFY_ON_VM_LABEL}` works only on PRs in {sorted(VM_REPOS)}.")
        if busy := vm_fleet.busy_reason(vm_fleet.fleet_runs(github), time.time()):
            github.comment(source_repo, number, (
                f"Preview verification on the fleet VM {instance} did not run. {busy} "
                f"The `{VERIFY_ON_VM_LABEL}` label was removed; add it again later to run the verification."
                + AI_NOTE
            ))
            return
        replicated_token = required_secret("REPLICATED_API_TOKEN")
        required_secret(SCREENSHOT_TOKEN_SECRET)
        budget = Budget(RUN_SECONDS, AGENT_RESERVE_SECONDS)
        if reason := fork_reason(source_repo, github.pull(source_repo, number)):
            raise PreviewError(reason)
        pin = Pin(source_repo, source_pr, TARGETS[source_repo])
        wait_for_images(github, [pin], budget.cap("wait for the image", IMAGE_WAIT_SECONDS))
        channel = channel_release.channel_name(source_repo, number)
        release = channel_release.publish_release(channel, pin.tag, get_secret(GITHUB_TOKEN_SECRET), replicated_token)
        vm_fleet.run_operation(
            github, vm_fleet.CLEAN_INSTALL, instance, channel,
            budget.cap("reinstall the VM", vm_fleet.CLEAN_INSTALL_WAIT_SECONDS),
        )
        vm_fleet.run_operation(
            github, vm_fleet.SEED_TEST_IDENTITY, instance, "Stable",
            budget.cap("seed the test login", vm_fleet.SEED_WAIT_SECONDS),
        )
        vm_fleet.wait_until_up(instance, budget.cap("wait for the VM", vm_fleet.UP_WAIT_SECONDS))
        rows = [
            *safe_rows("Components", lambda: vm_rows(release.commit, release.values_files, channel, pin.target.image, pin.tag, pin.ref)),
            running_row(vm_fleet.app_url(instance)),
        ]
        comment = run_and_publish_evidence(workspace, github, source_repo, number, {
            "source_repo": source_repo,
            "source_pr": source_pr,
            "preview": None,
            "vm_instance": instance,
            "vm_channel": channel,
            "run_id": os.environ.get("AUTOMATION_RUN_ID", ""),
        }, rows)
        if not comment:
            github.comment(source_repo, number, f"Preview verification on {instance} finished without an evidence comment." + AI_NOTE)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, PreviewError) else "the automation run log has the details."
        github.comment(source_repo, number, f"Preview verification on the fleet VM {instance} could not run: {reason}" + AI_NOTE)
        raise
    finally:
        drop_label(github, source_repo, number, VERIFY_ON_VM_LABEL)


def main() -> None:
    # Everything runs inside the workspace so any failure still sends the completion callback.
    with open_workspace() as workspace:
        source_repo, source_pr, sender = labelled_pr(os.environ.get("AUTOMATION_EVENT_PAYLOAD", ""))
        github = GitHub(lambda: get_secret(GITHUB_TOKEN_SECRET))
        label = triggering_label(github, source_repo, source_pr)
        authorize(github, source_repo, source_pr["number"], sender, label)
        if label == VERIFY_ON_VM_LABEL:
            verify_on_vm(workspace, github, source_repo, source_pr)
        else:
            verify(workspace, github, source_repo, source_pr)


if __name__ == "__main__":
    main()
