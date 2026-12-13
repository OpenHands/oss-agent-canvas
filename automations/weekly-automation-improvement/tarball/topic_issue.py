import json
import re

from common import redact, replace_json
from github_create import ensure_created
from github_io import IMPROVEMENT_LABEL, command

SECTIONS = (
    "Problem and impact",
    "Observed example",
    "Proposed prevention",
    "Validation",
    "Current status",
    "Evidence",
    "Attempts and decisions",
)


def public_issue_errors(body):
    headings = list(re.finditer(r"(?m)^## ([^\n]+?)[ \t]*$", body))
    names = [match[1] for match in headings]
    errors = []
    if any(names.count(name) != 1 for name in SECTIONS):
        return ["Issue needs one of each public section: " + "; ".join(SECTIONS)]
    positions = [names.index(name) for name in SECTIONS]
    if positions != sorted(positions):
        errors.append("Issue must explain the problem and prevention before evidence")
    for name in SECTIONS:
        index = names.index(name)
        end = headings[index + 1].start() if index + 1 < len(headings) else len(body)
        text = re.sub(r"<!--[\s\S]*?-->", "", body[headings[index].end() : end])
        if not text.strip():
            errors.append("Issue section is empty: " + name)
    public = body[: headings[names.index("Evidence")].start()]
    if re.search(r"/(?:var/lib|tmp|home|Users)/|[a-f0-9]{64}\.json", public):
        errors.append("Move private artifact paths/references into Evidence")
    if any(
        value in body
        for value in (
            "Supporting observations and impact assessments are in the private evidence records linked below.",
            "Investigate this topic and propose one focused repair",
            "No public example has been written yet.",
        )
    ):
        errors.append(
            "Replace the generic investigation placeholder with a public explanation"
        )
    return errors


class TopicIssue:
    def __init__(self, repository, output, value, *, request=None):
        self.request = request or command
        self.repository, self.output, self.value = repository, output, value
        self.endpoint = f"repos/{repository}/issues/{value['number']}"
        self.sequence = 0

    @classmethod
    def ensure_brief(
        cls,
        repository,
        output,
        body,
        title,
        *,
        state_dir,
        labels=None,
        request=None,
    ):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
            raise ValueError("Invalid issue repository")
        request = request or command
        required = [IMPROVEMENT_LABEL] if labels is None else labels
        value = ensure_created(
            state_dir,
            repository,
            body.splitlines()[0],
            output / "create-issue.json",
            {"title": title, "body": body, "labels": required},
            request=request,
        )
        return cls(repository, output, value, request=request)

    def refresh(self):
        self.value = json.loads(self.request(["gh", "api", self.endpoint]))

    def update_body(self, body):
        if redact(body) != body:
            raise ValueError(
                "Issue body contains a possible credential; sanitize before publishing"
            )
        self.sequence += 1
        payload = self.output / f"issue-body-{self.sequence:04d}.json"
        replace_json(payload, {"body": body})
        self.value = json.loads(
            self.request(
                [
                    "gh",
                    "api",
                    "--method",
                    "PATCH",
                    self.endpoint,
                    "--input",
                    str(payload),
                ]
            )
        )

    def update_blocks(self, blocks, *, expected=None):
        self.refresh()
        body = self.value["body"]
        if expected is not None and expected not in body:
            raise ValueError("Issue evidence changed during publication")
        replacements = {}
        for name, content in blocks.items():
            start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
            if (
                body.count(start) != 1
                or body.count(end) != 1
                or body.index(start) >= body.index(end)
            ):
                raise ValueError(f"Issue section is missing or ambiguous: {name}")
            left = body.index(start)
            right = body.index(end) + len(end)
            replacements[name] = (left, right, f"{start}\n{content.strip()}\n{end}")
        updated = body
        for left, right, replacement in sorted(replacements.values(), reverse=True):
            updated = updated[:left] + replacement + updated[right:]
        if updated != body:
            self.update_body(updated)
            self.refresh()
        if any(
            replacement not in self.value["body"]
            for _, _, replacement in replacements.values()
        ):
            raise ValueError("GitHub did not confirm the issue update")

    def update_block(self, name, content, *, expected=None):
        self.update_blocks({name: content}, expected=expected)
