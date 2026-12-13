import hashlib
from pathlib import Path

from common import encode, write_artifact
from github_create import ensure_created
from github_io import safe_work_link


def comment(decision, target, context, repository, output, request):
    findings = sorted(set(decision["finding_ids"]))
    url = target["url"]
    reference = write_artifact(
        Path(context["triage_evidence_dir"]),
        "recurrence-evidence.json",
        {"decision": decision, "records_path": context["records_path"], "target": url},
    )["reference"]
    weekly = (context.get("triage_issue") or {}).get("url")
    marker = hashlib.sha256(encode([url.casefold(), findings]).encode()).hexdigest()
    first_line = f"<!-- automation-improvement-recurrence: {marker} -->"
    body = (
        f"{first_line}\n\n## Automation improvement recurrence\n\n"
        f"Discovery matched {len(findings)} new finding(s) to this work. These are investigation leads."
    )
    if weekly and safe_work_link(target["repository"], weekly, {}, request):
        body += f"\n\n[Weekly discovery summary]({weekly})."
    if target["repository"].casefold() == repository.casefold():
        body += f" Private evidence reference: `{reference}`."
    verified = ensure_created(
        Path(context["state_dir"]),
        target["repository"],
        first_line,
        output / (marker + ".json"),
        {"body": body},
        discussion=url,
        request=request,
    )
    return {"target": url, "url": verified["html_url"]}
