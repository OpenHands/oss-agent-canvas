import copy
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tarball"))
import topic_issue
from topic_issue import SECTIONS, public_issue_errors


def public_body(evidence="Source and run links remain available below."):
    content = (
        "The review bot reports success when required checks did not complete, misleading maintainers.",
        "A compiler was killed, but the review called its check successful.",
        "Report each check's own completed result and explicitly disclose interrupted checks.",
        "Compare the same failing and control inputs; a killed check must remain incomplete while a real pass stays passing.",
        "Investigation underway; no improvement is established yet.",
        evidence + "\n<!-- topic-evidence:start -->\n<!-- topic-evidence:end -->",
        "Previous attempts remain in comments.\n<!-- topic-attempts:start -->\n<!-- topic-attempts:end -->",
    )
    return "\n\n".join(
        f"## {name}\n\n{text}" for name, text in zip(SECTIONS, content, strict=True)
    )


class GitHub:
    def __init__(self, private=True):
        self.private = private
        self.issues, self.comments, self.calls = [], [], []
        self.labels = set()
        self.drop_topic_labels = False
        self.lose_topic_response = False
        self.lose_comment_response = False
        self.lose_epic_response = False
        self.hidden_issues = set()
        self.hide_comments = False

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[:3] == ["gh", "label", "create"]:
            self.labels.add(argv[3])
            return ""
        assert argv[:2] == ["gh", "api"]
        endpoint = next(item for item in argv if item.startswith("repos/"))
        payload = (
            json.loads(Path(argv[argv.index("--input") + 1]).read_text())
            if "--input" in argv
            else None
        )
        method = argv[argv.index("--method") + 1] if "--method" in argv else "GET"
        repository = "/".join(endpoint.split("/")[1:3])
        if endpoint == "repos/" + repository:
            value = {"private": self.private}
        elif "/labels?" in endpoint:
            value = [{"name": name} for name in sorted(self.labels)]
        elif "/issues/comments/" in endpoint:
            identifier = int(endpoint.rsplit("/", 1)[1])
            value = next(item for item in self.comments if item["id"] == identifier)
            if method == "PATCH":
                value.update(payload)
        elif "/comments" in endpoint:
            number = int(endpoint.split("/issues/")[1].split("/")[0])
            issue_url = f"https://api.github.com/repos/{repository}/issues/{number}"
            if method == "POST":
                assert len(payload["body"]) < 65536
                value = {
                    "id": len(self.comments) + 1,
                    "html_url": next(
                        item["html_url"]
                        for item in self.issues
                        if item["number"] == number
                    )
                    + f"#issuecomment-{len(self.comments) + 1}",
                    "issue_url": issue_url,
                    **payload,
                }
                self.comments.append(value)
                if self.lose_comment_response:
                    self.lose_comment_response = False
                    raise TimeoutError("Comment creation response was lost")
            else:
                value = [
                    item
                    for item in self.comments
                    if item["issue_url"] == issue_url and not self.hide_comments
                ]
        elif re.search(r"/issues/[0-9]+$", endpoint):
            number = int(endpoint.rsplit("/", 1)[1])
            value = next(item for item in self.issues if item["number"] == number)
            if method == "PATCH":
                value.update(payload)
        elif method == "POST":
            is_topic = "improvement-topic" in payload["labels"]
            if is_topic and self.drop_topic_labels:
                payload["labels"] = []
            value = {
                "number": len(self.issues) + 1,
                "id": 1000 + len(self.issues) + 1,
                "url": f"https://api.github.com/repos/{repository}/issues/{len(self.issues) + 1}",
                "html_url": f"https://github.com/{repository}/issues/{len(self.issues) + 1}",
                "state": "open",
                **payload,
            }
            self.issues.append(value)
            if is_topic and self.lose_topic_response:
                self.lose_topic_response = False
                raise TimeoutError("Issue creation response was lost")
            if self.lose_epic_response and payload["body"].startswith(
                "<!-- automation-improvement-epic:"
            ):
                self.lose_epic_response = False
                raise TimeoutError("Epic creation response was lost")
        else:
            value = [
                item
                for item in self.issues
                if item["html_url"].startswith(f"https://github.com/{repository}/")
                and item["number"] not in self.hidden_issues
            ]
            query = parse_qs(urlsplit(endpoint).query)
            if query.get("state") not in (None, ["all"]):
                value = [item for item in value if [item["state"]] == query["state"]]
            if "labels" in query:
                value = [
                    item
                    for item in value
                    if set(query["labels"]) <= set(item["labels"])
                ]
        body = json.dumps(copy.deepcopy(value))
        return "HTTP/2.0 201 Created\n\n" + body if "--include" in argv else body


@pytest.mark.parametrize("http_status", [403, 503])
def test_retry_requires_a_definitive_github_rejection(
    tmp_path, monkeypatch, http_status
):
    github, posts = GitHub(), []

    def request(argv):
        if "--include" in argv:
            posts.append(argv)
            if len(posts) == 1:
                raise subprocess.CalledProcessError(
                    1, argv, output=f"HTTP/2.0 {http_status}\n\n{{}}"
                )
        return github(argv)

    monkeypatch.setattr(topic_issue, "command", request)
    args = ("Example/source", tmp_path / "output", "<!-- test marker -->", "Example")
    with pytest.raises(ValueError, match="rejected POST|outcome is unknown"):
        topic_issue.TopicIssue.ensure_brief(*args, state_dir=tmp_path)
    if http_status == 403:
        issue = topic_issue.TopicIssue.ensure_brief(*args, state_dir=tmp_path)
        assert issue.value["number"] == 1 and len(posts) == 2
    else:
        for _ in range(2):
            with pytest.raises(ValueError, match="outcome is unknown"):
                topic_issue.TopicIssue.ensure_brief(*args, state_dir=tmp_path)
        assert not github.issues and len(posts) == 1


@pytest.mark.parametrize(
    "defect", ["missing", "duplicate", "order", "empty", "private", "generic"]
)
def test_public_issue_contract_rejects_unreviewable_bodies(defect):
    body = public_body()
    if defect == "missing":
        body = body.replace("## Proposed prevention", "### Proposed prevention")
    elif defect == "duplicate":
        body += "\n## Current status\nAn obsolete verdict"
    elif defect == "order":
        body = (
            body.replace("## Observed example", "## TEMP")
            .replace("## Evidence", "## Observed example")
            .replace("## TEMP", "## Evidence")
        )
    elif defect == "empty":
        body = body.replace(
            "Investigation underway; no improvement is established yet.",
            "<!-- only a marker -->",
        )
    elif defect == "private":
        body = body.replace(
            "A compiler was killed",
            "/var/lib/agent-canvas/raw-data.json: A compiler was killed",
        )
    else:
        body += "\nSupporting observations and impact assessments are in the private evidence records linked below."
    assert public_issue_errors(body)
