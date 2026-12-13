import hashlib
import re
from collections import defaultdict

from common import encode, timestamp
from public_text import BRIEF_FIELDS, safe_brief, safe_title

TEXT = {"type": "string"}


def object_schema(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def plan_schema(limit, finding_refs=None):
    fref = TEXT | {
        "description": "Use a supplied f-number reference, such as f1. Never use a raw trace or event ID."
    }
    if finding_refs:
        fref = fref | {"enum": list(finding_refs)}
    wref = TEXT | {
        "pattern": r"^w[1-9][0-9]*$",
        "description": "Use the w-number returned by work search.",
    }
    brief = object_schema(
        dict.fromkeys(BRIEF_FIELDS, TEXT)
        | {
            "submission": {
                "type": "array",
                "items": object_schema({"heading": TEXT, "text": TEXT}),
            },
            "labels": {"type": "array", "items": TEXT},
        }
    )
    fields = {
        "title": TEXT,
        "reason": TEXT,
        "priority": {"type": "integer", "minimum": 0, "maximum": 3},
        "finding_refs": {"type": "array", "items": fref, "minItems": 1},
        "representative_refs": {
            "type": "array",
            "description": "Choose a subset of this decision's finding_refs.",
            "items": fref,
            "minItems": 1,
            "maxItems": limit,
        },
    }
    return object_schema(
        {
            "topics": {
                "type": "array",
                "items": object_schema(fields | {"brief": brief}),
            },
            "recurrences": {
                "type": "array",
                "items": object_schema(
                    fields
                    | {
                        "work_refs": {
                            "type": "array",
                            "items": wref,
                            "minItems": 1,
                            "maxItems": 5,
                        },
                    }
                ),
            },
            "dispositions": {
                "type": "array",
                "items": object_schema(
                    {
                        "finding_refs": {"type": "array", "items": fref, "minItems": 1},
                        "status": {"enum": ["declined", "deferred"]},
                        "reason": TEXT,
                        "reconsider": {"enum": ["never", "next_week", "new_evidence"]},
                    }
                ),
            },
        }
    )


def prepare(findings, work, recent):
    references = {f"f{index}": finding for index, finding in enumerate(findings, 1)}
    groups = defaultdict(list)
    for reference, finding in references.items():
        groups[finding["group"]].append(reference)
    cards = []
    for group, members in groups.items():
        examples, units = [], set()
        for reference in sorted(
            members,
            key=lambda member: (
                -references[member]["severity"],
                -timestamp(references[member]["observed_at"]).timestamp(),
            ),
        ):
            finding = references[reference]
            if finding["unit"] not in units:
                examples.append({"ref": reference, **finding["detail"]})
                units.add(finding["unit"])
            if len(examples) == 2:
                break
        cards.append({"group": group, "members": members, "examples": examples})
    rows = {
        reference: {
            "group": item["group"],
            "severity": item["severity"],
            "observed_at": item["observed_at"],
            "automations": item["automations"],
            "automation_names": item["automation_names"],
            "attribution": item["attribution"],
            "summary": item["detail"]["summary"][:400],
        }
        for reference, item in references.items()
    }
    catalog = {f"w{index}": item for index, item in enumerate(work.values(), 1)}
    for reference, matches in recorded_findings(references, catalog).items():
        rows[reference]["already_recorded_on"] = matches
    return (
        {
            "finding_refs": list(references),
            "findings": rows,
            "groups": cards,
            "recent": recent,
        },
        references,
        catalog,
    )


def recorded_findings(findings, catalog):
    by_key = defaultdict(list)
    for reference, work in catalog.items():
        for key in work.get("finding_keys", ()):
            by_key[key].append(reference)
    return {
        reference: matches
        for reference, item in findings.items()
        if (matches := by_key.get(hashlib.sha256(item["id"].encode()).hexdigest()))
    }


def _references(values, available, label, maximum=None):
    if (
        not isinstance(values, list)
        or not values
        or (maximum is not None and len(values) > maximum)
        or any(not isinstance(value, str) or value not in available for value in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError(
            f"{label} must contain distinct references from its allowed set"
        )
    return set(values)


def validate(result, findings, work, limit, batch):
    from jsonschema import validate as validate_schema

    validate_schema(result, plan_schema(limit))
    topics, dispositions, seen = [], [], set()
    recorded = recorded_findings(findings, work)

    def assign(references):
        members = _references(references, findings, "finding_refs")
        if members & seen:
            raise ValueError("A finding was assigned to multiple decisions")
        seen.update(members)
        return sorted(findings[ref]["id"] for ref in members)

    for kind, field in (("topic", "topics"), ("recurrence", "recurrences")):
        for value in result[field]:
            members = assign(value["finding_refs"])
            existing = sorted(set(value["finding_refs"]) & recorded.keys())
            if existing:
                raise ValueError(
                    "These findings are already recorded on existing work and must be declined: "
                    + ", ".join(existing)
                )
            examples = _references(
                value["representative_refs"],
                value["finding_refs"],
                "representative_refs",
                limit,
            )
            used_units, used_conversations = set(), set()
            for reference in examples:
                finding = findings[reference]
                conversations = set(finding["conversations"])
                if finding["unit"] in used_units or conversations & used_conversations:
                    raise ValueError(
                        "Topic representatives repeat an evidence unit or conversation"
                    )
                used_units.add(finding["unit"])
                used_conversations.update(conversations)
            if (
                not 1 <= len(value["reason"].strip()) <= 2000
                or len(value["title"]) > 200
            ):
                raise ValueError("Decision needs a bounded title and reason")
            safe_title(value["title"])
            targets = []
            if kind == "recurrence":
                _references(value["work_refs"], work, "work_refs", 5)
                if any(
                    work[ref]["card"].get("can_comment") is False
                    for ref in value["work_refs"]
                ):
                    raise ValueError(
                        "A matching work item is read-only. Decline the covered finding instead of adding a recurrence."
                    )
                targets = [work[ref]["target"] for ref in value["work_refs"]]
            else:
                references = set(
                    re.findall(r"\bw[1-9][0-9]*\b", value["reason"].casefold())
                )
                if references & work.keys():
                    raise ValueError(
                        "A new topic cites an existing work reference. Use recurrence for the same mechanism, decline read-only coverage, or explain what is distinct without internal references."
                    )
                title = re.sub(r"\W+", " ", value["title"].casefold()).strip()
                if any(
                    entry["card"].get("state") != "CLOSED"
                    and title
                    == re.sub(r"\W+", " ", entry["card"]["title"].casefold()).strip()
                    for entry in work.values()
                ):
                    raise ValueError(
                        "A new topic repeats an existing work title. Reuse the matching work."
                    )
                safe_brief(value)
            identifiers = sorted(findings[ref]["id"] for ref in examples)
            topics.append(
                {
                    "id": hashlib.sha256(
                        encode([batch, kind, members]).encode()
                    ).hexdigest()[:20],
                    "kind": kind,
                    "finding_ids": members,
                    "representative_event_ids": identifiers,
                    "title": value["title"],
                    "reason": value["reason"],
                    "priority": value["priority"],
                    "targets": targets,
                }
                | ({"brief": value["brief"]} if kind == "topic" else {})
            )
    for value in result["dispositions"]:
        reason = value["reason"].strip()
        if not 1 <= len(reason) <= 1000 or (
            (value["status"] == "declined") != (value["reconsider"] == "never")
        ):
            raise ValueError(
                "Disposition needs a reason and a matching reconsideration rule"
            )
        dispositions.append(
            {
                "finding_ids": assign(value["finding_refs"]),
                "status": value["status"],
                "reason": reason,
                "reconsider": value["reconsider"],
            }
        )
    missing = findings.keys() - seen
    if missing:
        raise ValueError(
            "Assign each of these findings exactly once: " + ", ".join(sorted(missing))
        )
    return sorted(topics, key=lambda topic: topic["priority"]), dispositions


def search_work(catalog, query, offset):
    terms = set(re.findall(r"[\w]+", query.casefold())) - {
        "the",
        "of",
        "a",
        "to",
        "and",
        "in",
        "with",
        "for",
    }
    matches = []
    for reference, item in catalog.items():
        public = item["card"]
        text = set(re.findall(r"[\w]+", encode(public).casefold()))
        title = set(re.findall(r"[\w]+", public["title"].casefold()))
        score = len(terms & text) + 2 * len(terms & title)
        if score or not terms:
            matches.append((-score, reference, public))
    matches.sort(key=lambda result: result[0])
    rows = [
        {"ref": reference, **item}
        for _, reference, item in matches[offset : offset + 15]
    ]
    return {
        "work": rows,
        "next_offset": offset + 15 if len(matches) > offset + 15 else None,
    }
