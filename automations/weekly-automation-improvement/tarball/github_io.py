import json
import os
import re
import subprocess

IMPROVEMENT_LABEL = "automation-improvement"
WORK_URL = re.compile(
    r"https://github\.com/([\w.-]+/[\w.-]+)/(issues|pull)/([1-9][0-9]*)(?:#issuecomment-([1-9][0-9]*))?"
)


def command(argv, cwd=None, strip=True, **kwargs):
    output = subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, check=True, timeout=60, **kwargs
    ).stdout
    return output.strip() if strip else output


class GitHubClient:
    def __init__(self, config):
        self.config = config
        self.token = None

    def __call__(self, argv, cwd=None, strip=True):
        from common import register_secret
        from sources import github_token

        if self.token is None:
            self.token = github_token(self.config)
            register_secret(self.token)
        names = (
            "PATH",
            "HOME",
            "XDG_CONFIG_HOME",
            "GH_CONFIG_DIR",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "NO_PROXY",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
        )
        environment = {name: os.environ[name] for name in names if name in os.environ}
        environment.update(
            GH_TOKEN=self.token, GH_HOST="github.com", GH_PROMPT_DISABLED="1"
        )
        return command(argv, cwd, strip, env=environment)


def github_pages(endpoint, request=command):
    return json_pages(request(["gh", "api", "--paginate", endpoint]))


def json_pages(text):
    pending = text.strip()
    decoder, rows = json.JSONDecoder(), []
    while pending:
        page, end = decoder.raw_decode(pending)
        if not isinstance(page, list):
            raise ValueError("Expected a GitHub collection page")
        rows.extend(page)
        pending = pending[end:].lstrip()
    return rows


def repository_private(repository, request):
    value = json.loads(request(["gh", "api", "repos/" + repository]))
    if value.get("visibility") in ("public", "private", "internal"):
        return value["visibility"] != "public"
    if type(value.get("private")) is bool:
        return value["private"]
    raise ValueError("Repository visibility is unavailable")


def label_names(row):
    return [
        label["name"] if isinstance(label, dict) else label
        for label in row.get("labels", [])
    ]


def safe_work_link(destination, url, visibility, request=None):
    request = request or command
    match = WORK_URL.fullmatch(url)
    if not match:
        return False
    repository = match[1]
    if repository.casefold() == destination.casefold():
        return True
    key = repository.casefold()
    if key not in visibility:
        try:
            visibility[key] = not repository_private(repository, request)
        except (OSError, ValueError, subprocess.SubprocessError):
            visibility[key] = False
    return visibility[key]


def work_item(row, repository):
    return {
        "url": row["html_url"],
        "repository": repository,
        "title": row["title"],
        "body": row.get("body") or "",
        "state": row["state"].upper(),
        "createdAt": row.get("created_at"),
        "closedAt": row.get("closed_at"),
        "labels": label_names(row),
        "id": row.get("id"),
        "locked": row.get("locked", False),
        "kind": "pull" if "pull_request" in row else "issue",
    }
