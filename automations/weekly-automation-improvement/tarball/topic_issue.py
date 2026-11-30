import hashlib
import json
import re

from common import redact, replace_json, write_json
from github_io import IMPROVEMENT_LABEL, command, github_pages, label_names
from raw_evidence import schema, PAGE

SECTIONS = (
    "Problem and impact",
    "Observed example",
    "Proposed prevention",
    "Validation",
    "Current status",
    "Evidence",
    "Attempts and decisions",
)
READ_SECTIONS = (
    *SECTIONS,
    "Findings",
    "Prioritized topics",
    "Goal",
    "Scope and source",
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
    def __init__(
        self,
        repository,
        output,
        evidence_root,
        value,
        comments,
        preview=False,
    ):
        self.repository, self.output, self.evidence_root = (
            repository,
            output,
            evidence_root,
        )
        self.value, self.comments, self.preview = value, comments, preview
        self.endpoint = f"repos/{repository}/issues/{value['number']}"
        self.sequence = 0

    @classmethod
    def ensure_brief(
        cls,
        repository,
        output,
        evidence_root,
        body,
        title,
        preview=False,
        *,
        labels=None,
    ):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
            raise ValueError("Invalid issue repository")
        if preview:
            return cls(
                repository,
                output,
                evidence_root,
                {"number": 0, "html_url": None, "body": body, "state": "open"},
                [],
                True,
            )
        marker = body.splitlines()[0]
        payload = output / "create-issue.json"
        required = [IMPROVEMENT_LABEL] if labels is None else labels
        query = "state=all"
        if not payload.exists():
            query += f"&labels={IMPROVEMENT_LABEL}"
        found = [
            row
            for row in github_pages(
                f"repos/{repository}/issues?{query}&per_page=100", command
            )
            if "pull_request" not in row
            and marker in (row.get("body") or "").splitlines()
        ]
        if len(found) > 1:
            raise ValueError("Multiple issues have the same discovery identity")
        if found:
            value = found[0]
        else:
            replace_json(payload, {"title": title, "body": body, "labels": required})
            value = json.loads(
                command(
                    [
                        "gh",
                        "api",
                        "--method",
                        "POST",
                        f"repos/{repository}/issues",
                        "--input",
                        str(payload),
                    ]
                )
            )
        issue = cls(repository, output, evidence_root, value, [])
        created_here = payload.exists()
        if created_here:
            issue.refresh()
        if (
            issue.value["html_url"].casefold()
            != f"https://github.com/{repository}/issues/{issue.value['number']}".casefold()
            or "pull_request" in issue.value
            or (issue.value.get("body") or "").splitlines().count(marker) != 1
        ):
            raise ValueError("GitHub did not confirm the issue identity")
        if created_here:
            missing = {label.casefold() for label in required} - {
                label.casefold() for label in label_names(issue.value)
            }
            if missing:
                raise ValueError(
                    "GitHub issue is missing publication labels: "
                    + ", ".join(sorted(missing))
                )
        return issue

    def refresh(self, *, comments=False):
        if not self.preview:
            self.value = json.loads(command(["gh", "api", self.endpoint]))
            if comments:
                self.comments = github_pages(
                    self.endpoint + "/comments?per_page=100", command
                )
        return self.context()

    def context(self):
        return {
            "url": self.value["html_url"],
            "number": self.value["number"],
            "body": self.value["body"],
            "sections": list(READ_SECTIONS),
            "records": [
                {
                    "id": item["id"],
                    "url": item.get("html_url"),
                    "heading": next(
                        (
                            line
                            for line in item["body"].splitlines()
                            if line.startswith("## ")
                        ),
                        "Discussion",
                    ),
                }
                for item in self.comments
            ],
        }

    def artifact(self, name, value):
        value = redact(value)
        text = json.dumps(value, ensure_ascii=False, indent=2)
        if len(text.encode()) > 32_000_000:
            raise ValueError("Private evidence exceeds its byte budget")
        digest = hashlib.sha256(text.encode()).hexdigest()
        reference = digest + ".json"
        path = self.evidence_root / reference
        if path.is_symlink():
            raise ValueError("Private evidence must be a regular file")
        if not path.exists():
            write_json(path, value)
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Private evidence was modified")
        return {"name": name, "reference": reference}

    def update_body(self, body):
        if redact(body) != body:
            raise ValueError(
                "Issue body contains a possible credential; sanitize before publishing"
            )
        if self.preview:
            self.value["body"] = body
            return
        self.sequence += 1
        payload = self.output / f"issue-body-{self.sequence:04d}.json"
        replace_json(payload, {"body": body})
        self.value = json.loads(
            command(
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

    def read_artifact(self, reference):
        if not isinstance(reference, str) or not re.fullmatch(
            r"[a-f0-9]{64}\.json", reference
        ):
            raise ValueError("Invalid evidence reference")
        path = self.evidence_root / reference
        if path.is_symlink() or not path.is_file():
            raise ValueError("Evidence is missing or outside this repair topic")
        if path.stat().st_size > 32_000_000:
            raise ValueError("Evidence exceeds its byte budget")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != reference[:-5]:
            raise ValueError("Private evidence was modified")
        return data.decode()

    def archive(self, artifacts):
        catalog = [self.artifact(name, value) for name, value in artifacts.items()]
        return self.artifact("evidence-index.json", catalog)["reference"]


class IssueReader:
    def __init__(self, reader, issue, output):
        self.reader, self.issue, self.output, self.calls = reader, issue, output, 0
        self.schemas = [
            *reader.schemas,
            schema(
                "read_issue",
                "Read a named section of the central repair issue and discover prior attempt catalogs",
                {
                    "section": {"type": "string", "enum": ["all", *READ_SECTIONS]},
                    "offset": PAGE,
                },
                ["section", "offset"],
            ),
            schema(
                "read_issue_comment",
                "Read a catalog or discussion belonging to the central repair issue",
                {"comment_id": {"type": "integer", "minimum": 1}, "offset": PAGE},
                ["comment_id", "offset"],
            ),
            schema(
                "read_issue_artifact",
                "Read the complete private task, source, attempted patch, replay prompt, tool events or outcome referenced by an issue catalog",
                {
                    "reference": {"type": "string", "pattern": "^[a-f0-9]{64}\\.json$"},
                    "offset": PAGE,
                },
                ["reference", "offset"],
            ),
        ]

    def execute(self, name, arguments):
        if name not in ("read_issue", "read_issue_comment", "read_issue_artifact"):
            return self.reader.execute(name, arguments)
        field = {
            "read_issue": "section",
            "read_issue_comment": "comment_id",
            "read_issue_artifact": "reference",
        }[name]
        if (
            set(arguments) != {field, "offset"}
            or type(arguments["offset"]) is not int
            or not 0 <= arguments["offset"] <= 32_000_000
        ):
            raise ValueError("Invalid issue evidence request")
        records = []
        if name == "read_issue_artifact":
            text = self.issue.read_artifact(arguments["reference"])
        elif name == "read_issue":
            self.issue.refresh(comments=True)
            text, section = self.issue.value["body"], arguments["section"]
            if section != "all":
                if section not in READ_SECTIONS:
                    raise ValueError("Unknown issue section")
                match = re.search(r"(?m)^## " + re.escape(section) + r"\n", text)
                if not match:
                    raise ValueError("Issue section is missing")
                end = re.search(r"(?m)^## ", text[match.end() :])
                text = text[
                    match.start() : match.end() + end.start() if end else len(text)
                ]
            records = self.issue.context()["records"]
        else:
            identifier = arguments["comment_id"]
            if type(identifier) is not int or identifier < 1:
                raise ValueError("Invalid issue comment")
            if self.issue.preview:
                value = next(
                    (item for item in self.issue.comments if item["id"] == identifier),
                    None,
                )
                if not value:
                    raise ValueError("Issue comment is missing")
            else:
                value = json.loads(
                    command(
                        [
                            "gh",
                            "api",
                            f"repos/{self.issue.repository}/issues/comments/{identifier}",
                        ]
                    )
                )
                if (
                    value["issue_url"]
                    != "https://api.github.com/" + self.issue.endpoint
                ):
                    raise ValueError("Comment is outside this repair issue")
            text = value["body"]
        offset = arguments["offset"]
        result = redact(
            {
                "content": text[offset : offset + 12000],
                "total_chars": len(text),
                "next_offset": offset + 12000 if len(text) > offset + 12000 else None,
                "records": records,
            }
        )
        self.calls += 1
        write_json(
            self.output / f"issue-read-{self.calls:03d}.json",
            {"tool": name, "arguments": arguments, "result": result},
        )
        return result
