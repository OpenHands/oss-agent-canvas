import hashlib
import json
import re
from pathlib import Path

from common import read_artifact, redact, write_artifact
from github_io import IMPROVEMENT_LABEL, command, github_pages, label_names
from topic_issue import SECTIONS, TopicIssue, public_issue_errors

TOPIC = "improvement-topic"
READY = "improvement-ready"
ACTIVE = "improvement-in-progress"
BLOCKED = "improvement-blocked"
PRIORITIES = tuple(f"priority:P{i}" for i in range(4))
LABELS = {
    TOPIC: "6056B3",
    READY: "0E8A16",
    **dict.fromkeys(PRIORITIES, "FBCA04"),
}
IDENTITY = re.compile(
    r"(?m)^<!-- automation-improvement-backlog: ([a-f0-9]{20})/([a-f0-9]{20}) -->$"
)
REFERENCE = re.compile(r"<!-- automation-improvement-input: ([a-f0-9]{64}\.json) -->")
BRIEF_FIELDS = ("problem", "example", "prevention", "validation")


def namespace(config, state_dir):
    values = [
        config["repository"].casefold(),
        config["project_id"],
        config["signal_id"],
    ]
    if config.get("isolated_validation"):
        values.append(str(state_dir))
    return hashlib.sha256("/".join(values).encode()).hexdigest()[:20]


def identity(item, scope):
    if item["kind"] != "issue":
        return None
    matches = IDENTITY.findall(item["body"])
    if len(matches) == 1 and matches[0][0] == scope:
        return matches[0][1]
    return None


def evidence_root(state_dir, repository, topic_id):
    return Path(state_dir) / "issue-evidence" / repository.casefold() / topic_id


def issue_guides(source):
    if not source or not source.get("revision"):
        return []
    files = command(
        ["git", "ls-tree", "-r", "--name-only", source["revision"]],
        source["checkout"],
    )
    guides = {"agents.md", "contributing.md", "readme.md", "issue_template.md"}
    return [
        path
        for path in files.splitlines()
        if path.casefold().startswith(
            (".github/issue_template/", "docs/issue_template/")
        )
        or path.casefold().removeprefix(".github/").removeprefix("docs/") in guides
    ]


def ensure_labels(repository, *, topics=True):
    existing = {
        name.casefold(): name
        for name in label_names(
            {"labels": github_pages(f"repos/{repository}/labels?per_page=100", command)}
        )
    }
    required = {IMPROVEMENT_LABEL: "5319E7"} | (LABELS if topics else {})
    for name, color in required.items():
        if name.casefold() not in existing:
            command(
                ["gh", "label", "create", name, "--repo", repository, "--color", color]
            )
            existing[name.casefold()] = name
    return existing


def safe_brief(topic):
    brief = topic["brief"]
    sections = brief.get("submission", [])
    labels = brief.get("labels", [])
    if (
        not isinstance(sections, list)
        or len(sections) > 10
        or any(
            not isinstance(section, dict)
            or set(section) != {"heading", "text"}
            or not isinstance(section["heading"], str)
            or len(section["heading"]) > 100
            or "\n" in section["heading"]
            for section in sections
        )
        or not isinstance(labels, list)
        or len(labels) > 8
        or any(
            not isinstance(name, str) or not name.strip() or len(name) > 50
            for name in labels
        )
    ):
        raise ValueError("Invalid repository issue submission details")
    safe_title(topic["title"])
    for value in [
        *(brief[field] for field in BRIEF_FIELDS),
        *(section[field] for section in sections for field in ("heading", "text")),
    ]:
        if not safe_text(value):
            raise ValueError(
                "Topic needs plain-language public text without private references"
            )
    return brief


def safe_text(value):
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= 2000
        and redact(value) == value
        and not re.search(
            r"[<>\\`]|https?://|(?:^|[\s(])/?[\w.-]+/[\w./-]+"
            r"|(?m:^\s*#)|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",
            value,
            re.I,
        )
    )


def safe_title(title):
    if not safe_text(title) or "\n" in title or "\r" in title:
        raise ValueError(
            "Topic title needs one line of public text without private references"
        )


def public_reason(reason):
    if (
        not reason
        or len(reason) > 600
        or redact(reason) != reason
        or re.search(
            r"[<>\\`]|https?://|[\w.-]+/[\w./-]+|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",
            reason,
            re.I,
        )
    ):
        return (
            "Supporting priority rationale is retained in the private evidence index."
        )
    return " ".join(reason.split()).replace("@", "&#64;")


def event_markers(topic):
    return "".join(
        "<!-- automation-improvement-finding: "
        + hashlib.sha256(value.encode()).hexdigest()
        + " -->\n"
        for value in sorted(set(topic["representative_event_ids"]))
    )


def block(name, text):
    return f"<!-- {name}:start -->\n{text}\n<!-- {name}:end -->"


def input_text(reference):
    return (
        f"<!-- automation-improvement-input: {reference} -->\n"
        f"Authorized workers can read the private topic index `{reference}` with "
        "`read_issue_artifact`. Original Signals, traces and preparation records are retained privately."
    )


def publish(config, context, topic, existing, output, known_labels):
    scope = namespace(config, context["state_dir"])
    repository = existing["repository"] if existing else config["repository"]
    topic_id = identity(existing, scope) if existing else topic["id"]
    if not topic_id:
        raise ValueError("Topic issue is outside the discovery scope")
    root = evidence_root(context["state_dir"], repository, topic_id)
    output.mkdir(parents=True, mode=0o700, exist_ok=True)
    old_refs = []
    if existing:
        number = int(existing["url"].rsplit("/", 1)[1])
        issue = TopicIssue(repository, output, {"number": number})
        issue.refresh()
        if (
            issue.value["html_url"].casefold() != existing["url"].casefold()
            or identity({"kind": "issue", "body": issue.value["body"]}, scope)
            != topic_id
        ):
            raise ValueError("GitHub topic identity changed during publication")
        old_refs = REFERENCE.findall(issue.value["body"])
        if len(old_refs) != 1:
            raise ValueError("Topic issue needs one private evidence reference")

    topic = topic | {"id": topic_id}
    data = {
        "topic": topic,
        "namespace": scope,
        "repository": repository.casefold(),
        "inventory_path": context["inventory_path"],
        "records_path": context["records_path"],
        "triage_issue": context["triage_issue"],
        "triage_evidence_dir": context["triage_evidence_dir"],
        "previous_reference": old_refs[0] if old_refs else None,
    }
    reference = None
    if old_refs:
        current = json.loads(read_artifact(root, old_refs[0]))
        if (
            current.get("repository") != data["repository"]
            or current.get("namespace") != scope
            or current.get("topic", {}).get("id") != topic_id
        ):
            raise ValueError("Private evidence does not belong to this topic")
        topic = current["topic"] | topic
        data["topic"] = topic
        if current.get("records_path") == data["records_path"] and current[
            "topic"
        ] == redact(topic):
            reference = old_refs[0]
    if reference is None:
        reference = write_artifact(root, "topic-input.json", data)["reference"]

    weekly_url = context["triage_issue"]["url"]
    evidence = input_text(reference)
    if repository.casefold() == config["repository"].casefold():
        evidence += f"\n\n[Weekly discovery summary]({weekly_url})."
    if existing:
        issue.update_block(
            "backlog-input",
            evidence,
            expected=f"<!-- automation-improvement-input: {old_refs[0]} -->",
        )
        return issue.value["html_url"]

    brief = safe_brief(topic)
    texts = (
        brief["problem"],
        block("backlog-observation", brief["example"]),
        brief["prevention"],
        brief["validation"]
        + "".join(
            f"\n\n### {section['heading']}\n\n{section['text']}"
            for section in brief.get("submission", [])
        ),
        block(
            "backlog-status",
            "Ready for investigation. Proposed prevention and validation describe work to investigate.",
        ),
        block("backlog-input", evidence) + "\n\n" + block("topic-evidence", ""),
        f"Discovery ranked this topic **P{topic['priority']}**. {public_reason(topic['reason'])}"
        + "\n\n"
        + block("topic-attempts", ""),
    )
    body = (
        f"<!-- automation-improvement-backlog: {scope}/{topic_id} -->\n"
        f"<!-- automation-improvement-topic: {topic_id} -->\n"
        + event_markers(topic)
        + "\n"
        + "\n\n".join(
            f"## {heading}\n\n{text}"
            for heading, text in zip(SECTIONS, texts, strict=True)
        )
    )
    if public_issue_errors(body):
        raise ValueError("Topic issue needs all public brief sections")
    labels = [IMPROVEMENT_LABEL, TOPIC, READY, PRIORITIES[topic["priority"]]]
    reserved = {
        label.casefold() for label in (*LABELS, ACTIVE, BLOCKED, IMPROVEMENT_LABEL)
    }
    for name in brief.get("labels", []):
        key = name.casefold()
        if key not in known_labels or key in reserved:
            raise ValueError("Issue guide requested an unavailable or reserved label")
        if known_labels[key] not in labels:
            labels.append(known_labels[key])
    issue = TopicIssue.ensure_brief(
        repository,
        output,
        body,
        topic["title"],
        labels=labels,
        state_dir=Path(context["state_dir"]),
    )
    if REFERENCE.findall(issue.value["body"]) != [reference]:
        raise ValueError("GitHub did not confirm the topic evidence reference")
    return issue.value["html_url"]
