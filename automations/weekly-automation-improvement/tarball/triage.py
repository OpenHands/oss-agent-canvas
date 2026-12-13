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


def plan_schema(limit):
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
        "finding_refs": {"type": "array", "items": TEXT, "minItems": 1},
        "representative_refs": {
            "type": "array",
            "items": TEXT,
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
                            "items": TEXT,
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
                        "finding_refs": {"type": "array", "items": TEXT, "minItems": 1},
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
            "automations": item["automations"],
            "automation_names": item["automation_names"],
            "attribution": item["attribution"],
            "summary": item["detail"]["summary"][:400],
        }
        for reference, item in references.items()
    }
    catalog = {f"w{index}": item for index, item in enumerate(work.values(), 1)}
    return {"groups": cards, "findings": rows, "recent": recent}, references, catalog


def _references(values, available, maximum=None):
    if (
        not isinstance(values, list)
        or not values
        or (maximum is not None and len(values) > maximum)
        or any(not isinstance(value, str) or value not in available for value in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("Decision contains an unknown, repeated, or invalid reference")
    return set(values)


def validate(result, findings, work, limit, batch):
    from jsonschema import validate as validate_schema

    validate_schema(result, plan_schema(limit))
    topics, dispositions, seen = [], [], set()

    def assign(references):
        members = _references(references, findings)
        if members & seen:
            raise ValueError("A finding was assigned to multiple decisions")
        seen.update(members)
        return sorted(findings[ref]["id"] for ref in members)

    for kind, field in (("topic", "topics"), ("recurrence", "recurrences")):
        for value in result[field]:
            members = assign(value["finding_refs"])
            examples = _references(
                value["representative_refs"], value["finding_refs"], limit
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
                _references(value["work_refs"], work, 5)
                targets = [work[ref]["target"] for ref in value["work_refs"]]
            else:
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
    if seen != findings.keys():
        raise ValueError("Every prepared finding needs exactly one disposition")
    return sorted(topics, key=lambda topic: topic["priority"]), dispositions


def search_work(catalog, query, offset):
    terms = set(re.findall(r"[\w-]+", query.casefold()))
    matches = []
    for reference, item in catalog.items():
        public = item["card"]
        text = encode(public).casefold()
        score = sum(term in text for term in terms)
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
