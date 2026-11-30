import copy
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tarball"))
from topic_issue import TopicIssue, IssueReader, SECTIONS, public_issue_errors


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
                    "html_url": f"https://github.com/{repository}/issues/{number}#issuecomment-{len(self.comments) + 1}",
                    "issue_url": issue_url,
                    **payload,
                }
                self.comments.append(value)
            else:
                value = [
                    item for item in self.comments if item["issue_url"] == issue_url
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
                "html_url": f"https://github.com/{repository}/issues/{len(self.issues) + 1}",
                "state": "open",
                **payload,
            }
            self.issues.append(value)
            if is_topic and self.lose_topic_response:
                self.lose_topic_response = False
                raise TimeoutError("Issue creation response was lost")
        else:
            value = [
                item
                for item in self.issues
                if item["html_url"].startswith(f"https://github.com/{repository}/")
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
        return json.dumps(copy.deepcopy(value))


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


def test_private_catalog_is_complete_paged_and_scoped(tmp_path):
    issue = TopicIssue(
        "Example/source",
        tmp_path,
        tmp_path / "private",
        {"number": 0, "html_url": None, "body": "Preview"},
        [],
        preview=True,
    )
    content = "Observation. " * 2200
    catalog = issue.archive(
        {"trace.json": {"content": content, "api_key": "private-key"}}
    )
    index = json.loads(issue.read_artifact(catalog))
    reference = index[0]["reference"]
    reader = IssueReader(SimpleNamespace(schemas=[]), issue, tmp_path / "reads")
    data, offset = "", 0
    while offset is not None:
        page = reader.execute(
            "read_issue_artifact", {"reference": reference, "offset": offset}
        )
        data += page["content"]
        offset = page["next_offset"]
    assert json.loads(data) == {"content": content, "api_key": "[REDACTED]"}
    with pytest.raises(ValueError, match="reference"):
        issue.read_artifact("../foreign.json")
    with pytest.raises(ValueError, match="modified"):
        (issue.evidence_root / reference).write_text("{}")
        issue.read_artifact(reference)
