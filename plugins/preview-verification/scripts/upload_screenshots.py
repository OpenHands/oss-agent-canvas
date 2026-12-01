#!/usr/bin/env python3
"""Upload screenshots as GitHub attachments of a repo and print each file with its image URL.

Usage:
  ALL_HANDS_BOT_GITHUB_TOKEN=... PREVIEW_EVIDENCE_REPOS=OWNER/REPO python3 upload_screenshots.py --repo OWNER/REPO evidence/*.png
  # => evidence/01_home.png https://github.com/user-attachments/assets/<uuid>

This is the upload a drag-and-drop into a GitHub comment does, so nothing is
committed and the PR's head does not change. The endpoint answers 404 to tokens
from third-party GitHub Apps, which is what the automation's GITHUB_TOKEN is, so
the upload uses the all-hands-bot personal access token; that account needs
write access to the repo. In a private repo the image renders only for people
with access.
"""
import argparse
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

TOKEN_ENV = "ALL_HANDS_BOT_GITHUB_TOKEN"
UPLOAD_ENDPOINT = "https://uploads.github.com/user-attachments/assets"


def _request(url: str, token: str, data: bytes | None = None) -> dict:
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if data is not None:
        headers["Content-Type"] = "application/octet-stream"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        hint = " (a 404 here means the token cannot write to the repo or is not a personal access token)" if e.code == 404 else ""
        raise SystemExit(f"{req.get_method()} {url.split('?')[0]} -> {e.code}{hint}: {e.read().decode()[:300]}")


def upload_url(repository_id: int, path: str) -> str:
    query = {"name": os.path.basename(path), "content_type": content_type(path), "repository_id": repository_id}
    return f"{UPLOAD_ENDPOINT}?{urllib.parse.urlencode(query)}"


def content_type(path: str) -> str:
    kind = mimetypes.guess_type(path)[0] or ""
    if not kind.startswith("image/"):
        raise SystemExit(f"{path} is not an image")
    return kind


def allowed_repos() -> list[str]:
    """Where evidence may be uploaded. The runner lists the repos in PREVIEW_EVIDENCE_REPOS."""
    repos = [repo for repo in os.environ.get("PREVIEW_EVIDENCE_REPOS", "").split(",") if repo]
    if not repos:
        raise SystemExit("PREVIEW_EVIDENCE_REPOS not set: the runner's upload command sets it.")
    return repos


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, choices=allowed_repos(), help="repo whose PR the comment goes on")
    parser.add_argument("paths", nargs="+", metavar="png")
    args = parser.parse_args()
    token = os.environ.get(TOKEN_ENV) or sys.exit(f"{TOKEN_ENV} not set")
    repository_id = _request(f"https://api.github.com/repos/{args.repo}", token)["id"]
    for path in args.paths:
        with open(path, "rb") as f:
            print(path, _request(upload_url(repository_id, path), token, f.read())["url"], flush=True)


if __name__ == "__main__":
    main()
