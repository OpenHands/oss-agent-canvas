import hashlib
import json
import re

from backlog import IDENTITY, event_markers, identity
from common import encode, write_artifact
from github_create import ensure_created
from github_io import WORK_URL, command, safe_work_link
from repository_scope import permits


def matching(topic, existing):
    selected = set(topic.get("existing_work_urls", []))
    identities = {topic["id"]}
    findings = (
        event_markers(topic).splitlines()
        if topic.get("representative_event_ids")
        else []
    )
    while True:
        before = (len(selected), len(identities))
        for item in existing:
            markers = set(
                re.findall(
                    r"<!-- automation-improvement-topic: ([a-f0-9]{20}) -->",
                    item.get("body", ""),
                )
            )
            if (
                item["url"] in selected
                or markers.intersection(identities)
                or any(marker in item["body"] for marker in findings)
            ):
                selected.add(item["url"])
                identities.update(markers)
        if before == (len(selected), len(identities)):
            return sorted(selected)


def comment(
    topic, targets, records, issue, output, policy, scope, *, state_dir, evidence_dir
):
    events = sorted(set(topic["representative_event_ids"]))
    reference = write_artifact(
        evidence_dir,
        "recurrence-evidence.json",
        {
            "topic": topic,
            "records": [row for row in records if row["event"]["id"] in events],
            "related_work": [target["url"] for target in targets],
            "triage_issue": issue.value["html_url"],
        },
    )["reference"]
    visibility, receipts = {}, []
    weekly = issue.value["html_url"]
    for target in targets:
        url = target["url"]
        match = WORK_URL.fullmatch(url)
        if not match or match[4] or not permits(policy, match[1]):
            raise ValueError("Recurrence target is outside the discovery scope")
        repository, _, number, _ = match.groups()
        endpoint = f"repos/{repository}/issues/{number}"
        current = json.loads(command(["gh", "api", endpoint]))
        current_body = current.get("body") or ""
        current_item = {"kind": target["kind"], "body": current_body}
        if (
            current["html_url"].casefold() != url.casefold()
            or current_body.lstrip().startswith(
                (
                    "<!-- automation-improvement-triage:",
                    "<!-- automation-improvement-epic:",
                )
            )
            or (IDENTITY.search(current_body) and not identity(current_item, scope))
        ):
            raise ValueError("Recurrence destination changed since discovery")
        marker = hashlib.sha256(encode([url, events]).encode()).hexdigest()
        first_line = f"<!-- automation-improvement-recurrence: {marker} -->"
        links = [
            item["url"]
            for item in targets
            if item["url"] != url
            and safe_work_link(repository, item["url"], visibility)
        ]
        body = (
            f"{first_line}\n\n## Automation improvement recurrence\n\n"
            f"Discovery matched {len(events)} new finding(s) to this work. These are investigation leads."
        )
        if safe_work_link(repository, weekly, visibility):
            body += f"\n\n[Weekly discovery summary]({weekly})."
        if repository.casefold() == issue.repository.casefold():
            body += f" Private evidence reference: `{reference}`."
        if links:
            body += "\n\nRelated work: " + ", ".join(links)
        found = ensure_created(
            state_dir,
            repository,
            first_line,
            output / (marker + ".json"),
            {"body": body},
            discussion=url,
            request=command,
        )
        receipts.append({"target": url, "url": found["html_url"]})
    return receipts
