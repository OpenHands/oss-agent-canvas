#!/usr/bin/env python3
"""Install or update the preview-verification automation from this checkout.

A run starts when a PR in one of deployment.TARGETS is labelled `verify-this`, or a
PR in deployment.VM_REPOS is labelled `verify-this-on-vm`.
automation_main.py deploys it to a deploy-repo feature preview (or reinstalls the fleet VM on it), then starts an
agent conversation that follows verification_prompt.md from a fresh clone of
the configured ref. The plugin-spec endpoint fetches plugins without
credentials, so it cannot install from this private repo on Cloud/OHE; this
script uploads a custom-automation tarball instead, with the settings bundled
as config.json.

Usage:
  OPENHANDS_API_KEY=... python3 install_automation.py --host https://app.all-hands.dev
  python3 install_automation.py --host ... --update <automation_id>
"""
from __future__ import annotations

import argparse
import io
import json
import os
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from deployment import GITHUB_EVENT_SOURCE
from preview_pr import trigger_filter

SCRIPTS_DIR = Path(__file__).resolve().parent
MANIFEST_PATH = SCRIPTS_DIR.parent / ".plugin" / "plugin.json"
# The dispatcher runs only a root-level setup.sh, whatever setup_script_path says.
BUNDLED_FILES = {
    "automation_main.py": "automation_main.py",
    "preview_pr.py": "preview_pr.py",
    "deployment.py": "deployment.py",
    "components.py": "components.py",
    "vm_fleet.py": "vm_fleet.py",
    "channel_release.py": "channel_release.py",
    "automation_setup.sh": "setup.sh",
}


def build_trigger() -> dict:
    # A custom source exposes the bare action (e.g. "labeled") as the event key, so the dotted
    # `pull_request.labeled` would never match; subscribe to every event with `on: "*"` and let the
    # filter do the real matching. For the built-in `github` source `"*"` is just as correct.
    return {"type": "event", "source": GITHUB_EVENT_SOURCE, "on": "*", "filter": trigger_filter()}


def build_tarball(config: dict, deployment_file: Path = SCRIPTS_DIR / "deployment.py") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, arcname in BUNDLED_FILES.items():
            tar.add(deployment_file if name == "deployment.py" else SCRIPTS_DIR / name, arcname=arcname)
        data = (json.dumps(config, indent=2) + "\n").encode()
        info = tarfile.TarInfo("config.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _request(method: str, url: str, api_key: str, body: bytes, content_type: str) -> dict:
    req = urllib.request.Request(url, data=body, method=method, headers={
        "Authorization": f"Bearer {api_key}",
        "Content-Type": content_type,
    })
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"{method} {url} failed: HTTP {exc.code} {exc.read().decode()[:500]}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("OPENHANDS_HOST", "https://app.all-hands.dev"))
    parser.add_argument("--name", default="Preview Verification")
    parser.add_argument("--ref", default="main", help="ref of deployment.PLUGIN_REPO whose prompt and scripts each run uses")
    parser.add_argument("--deployment", type=Path, default=SCRIPTS_DIR / "deployment.py", help="the deployment.py to bundle, with your repos, hosts and fleet")
    parser.add_argument("--timeout", type=int, default=1800, help="seconds; the service caps this at 1800")
    parser.add_argument("--update", metavar="AUTOMATION_ID", help="replace the code and trigger of an existing automation")
    args = parser.parse_args()

    api_key = os.environ.get("OPENHANDS_API_KEY")
    if not api_key:
        raise SystemExit("OPENHANDS_API_KEY is not set")
    base = f"{args.host.rstrip('/')}/api/automation/v1"
    version = json.loads(MANIFEST_PATH.read_text())["version"]

    tarball = build_tarball({"ref": args.ref}, args.deployment)
    query = urllib.parse.urlencode({"name": f"preview-verification-{version}"})
    upload = _request("POST", f"{base}/uploads?{query}", api_key, tarball, "application/gzip")

    fields = {
        "tarball_path": upload["tarball_path"],
        "entrypoint": ".venv/bin/python automation_main.py",
        "setup_script_path": "setup.sh",
        "timeout": args.timeout,
        "trigger": build_trigger(),
    }
    if args.update:
        result = _request("PATCH", f"{base}/{args.update}", api_key, json.dumps(fields).encode(), "application/json")
    else:
        fields["name"] = args.name
        result = _request("POST", base, api_key, json.dumps(fields).encode(), "application/json")
    print(json.dumps({k: result.get(k) for k in ("id", "name", "state", "tarball_path")}, indent=2))


if __name__ == "__main__":
    main()
