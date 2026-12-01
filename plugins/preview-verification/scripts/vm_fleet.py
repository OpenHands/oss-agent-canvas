"""Verify on a fleet VM: one fixed instance, left alone for a while after any fleet workflow run.

The fleet is a few shared machines with no reservation system. A fleet workflow run
on the instance is the only sign that someone may be using it, so the runner does
not touch it until the last run ended COOLDOWN_SECONDS ago. It then reinstalls the VM
on a Replicated channel that carries the PR's image and seeds the test login again.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import deployment
from deployment import CLEAN_INSTALL, FLEET_RUN_TITLE, FLEET_WORKFLOW, INFRA, INSTANCE, KEYCLOAK_REALM, SEED_TEST_IDENTITY
from preview_pr import GitHub, PreviewError, keycloak_login_url, serves

COOLDOWN_SECONDS = 30 * 60
CLEAN_INSTALL_WAIT_SECONDS = 20 * 60
SEED_WAIT_SECONDS = 5 * 60
# After the install, the app and Keycloak may still be settling.
UP_WAIT_SECONDS = 5 * 60
# The seed creates PREVIEW_TEST_ORG without a LiteLLM team, so the built-in LLM has a key only in the
# member's personal org, which the org switcher names PERSONAL_WORKSPACE.
PREVIEW_TEST_ORG = "Feature Preview Tests"
PERSONAL_WORKSPACE = "Personal Workspace"


def app_url(instance: str = INSTANCE) -> str:
    return deployment.VM_APP_URL.format(instance=instance)


def auth_url(instance: str = INSTANCE) -> str:
    return deployment.VM_AUTH_URL.format(instance=instance)


def login_url(instance: str = INSTANCE) -> str:
    return keycloak_login_url(app_url(instance), auth_url(instance))


def _epoch(timestamp: str) -> float:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()


def instance_runs(runs: list[dict], instance: str = INSTANCE) -> list[dict]:
    """The runs whose title starts with FLEET_RUN_TITLE for `instance`."""
    return [run for run in runs if (run.get("display_title") or "").startswith(FLEET_RUN_TITLE.format(instance=instance))]


def busy_reason(runs: list[dict], now: float, instance: str = INSTANCE) -> str | None:
    """Why the instance must not be used yet, or None when it is free."""
    mine = instance_runs(runs, instance)
    if running := [run for run in mine if run["status"] != "completed"]:
        return (
            f"A fleet workflow run on {instance} is still in progress ({running[0]['html_url']}). "
            f"It needs to finish and then {COOLDOWN_SECONDS // 60} minutes need to pass."
        )
    if not mine:
        return None
    ended = max(_epoch(run["updated_at"]) for run in mine)
    free_at = ended + COOLDOWN_SECONDS
    if now >= free_at:
        return None
    free_time = datetime.fromtimestamp(free_at, timezone.utc).strftime("%H:%M UTC")
    return (
        f"The last fleet workflow run on {instance} ended {(now - ended) / 60:.0f} minutes ago. "
        f"The instance is left alone for {COOLDOWN_SECONDS // 60} minutes after any run, in case someone is using it. "
        f"It is free after {free_time}."
    )


def fleet_runs(github: GitHub) -> list[dict]:
    return github.request("GET", f"/repos/{INFRA}/actions/workflows/{FLEET_WORKFLOW}/runs?per_page=100")["workflow_runs"]


def run_operation(
    github: GitHub, operation: str, instance: str, channel: str, timeout: float, interval: float = 15
) -> None:
    """Run a fleet workflow operation on the instance and wait for it to succeed.

    `channel` only matters to CLEAN_INSTALL; the workflow requires the input for every operation.
    """
    known = {run["id"] for run in fleet_runs(github)}
    github.request("POST", f"/repos/{INFRA}/actions/workflows/{FLEET_WORKFLOW}/dispatches", {
        "ref": "main",
        "inputs": {"instance": instance, "operation": operation, "channel": channel},
    })
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(interval)
        started = [
            run for run in instance_runs(fleet_runs(github), instance)
            if run["id"] not in known and f" {operation} " in run["display_title"]
        ]
        if started and started[0]["status"] == "completed":
            if started[0]["conclusion"] != "success":
                raise PreviewError(
                    f"The fleet workflow run for `{operation}` on {instance} ended with `{started[0]['conclusion']}`: "
                    f"{started[0]['html_url']}"
                )
            return
    raise PreviewError(f"The fleet workflow run for `{operation}` on {instance} did not finish within {timeout // 60:.0f} minutes.")


def wait_until_up(instance: str = INSTANCE, timeout: float = UP_WAIT_SECONDS, interval: float = 15) -> None:
    urls = [f"{app_url(instance)}/", f"{auth_url(instance)}/realms/{KEYCLOAK_REALM}/.well-known/openid-configuration"]
    deadline = time.monotonic() + timeout
    while not all(serves(url) for url in urls):
        if time.monotonic() >= deadline:
            raise PreviewError(f"{app_url(instance)} and its login did not answer within {timeout // 60:.0f} minutes.")
        time.sleep(interval)
