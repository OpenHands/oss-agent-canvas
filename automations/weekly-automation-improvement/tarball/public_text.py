import re

from common import redact

BRIEF_FIELDS = ("problem", "example", "prevention", "validation")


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
    for name in BRIEF_FIELDS:
        if not safe_text(brief[name]):
            raise ValueError(
                f"brief.{name} needs plain-language public text without private references or code formatting"
            )
    for section in sections:
        if not safe_text(section["heading"]) or not safe_text(section["text"]):
            raise ValueError(
                "brief.submission needs plain-language public text without private references or code formatting"
            )
    return brief


def safe_text(value):
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= 2000
        and redact(value) == value
        and not re.search(
            r"[<>\\`]|https?://|(?:^|[\s(])/?[\w.-]+/[\w./-]+"
            r"|(?m:^\s*#)|\bw[1-9][0-9]*\b|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",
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
    fallback = (
        "Supporting priority rationale is retained in the private evidence index."
    )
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
        return fallback
    reason = re.sub(
        r"^(?:(?:ranked|priority)\s+)?P[0-3](?:\s*\([^)]*\))?\s*[:—-]\s*",
        "",
        reason.strip(),
        flags=re.IGNORECASE,
    )
    return " ".join(reason.split()).replace("@", "&#64;") or fallback
