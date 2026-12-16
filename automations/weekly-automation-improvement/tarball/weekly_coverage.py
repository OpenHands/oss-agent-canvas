import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

START = "<!-- automation-improvement-coverage:start -->"
END = "<!-- automation-improvement-coverage:end -->"
HEADING = "| Start (UTC) | End (UTC) | Eligible findings | Signal attempts |"
DIVIDER = "| --- | --- | ---: | --- |"
COVERAGE = re.compile(r"^#{2,6} Coverage[ \t]*\n(.*?)(?=^#{1,6} |\Z)", re.M | re.S)
TIMESTAMP = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)"
)


def utc(value):
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("Coverage timestamps need a timezone")
    return timestamp.astimezone(UTC).isoformat().replace("+00:00", "Z")


def attempts_text(statuses):
    if statuses is None:
        return "Unknown"
    return ", ".join(
        f"{count} {status.lower().replace('_', ' ')}"
        for status, count in sorted(statuses.items())
        if count
    ) or "0"


def legacy_rows(prose):
    rows = {}
    lines = prose.splitlines()
    for index, line in enumerate(lines):
        times = TIMESTAMP.findall(line)
        if len(times) != 2:
            continue
        key = tuple(map(utc, times))
        eligible = re.search(r"Eligible findings\s*:\s*(\d+)", line, re.I)
        following = lines[index + 1] if index + 1 < len(lines) else ""
        counts = re.search(
            r"Signal attempts\s*:\s*(\d+)\s*(?:\(([^)]*)\))?",
            line if TIMESTAMP.search(following) else f"{line} {following}",
            re.I,
        )
        attempts = "Unknown"
        if counts:
            breakdown = {
                status: int(count)
                for status, count in re.findall(
                    r"([A-Za-z_]+)\s*:\s*(\d+)", counts[2] or ""
                )
            }
            attempts = attempts_text(breakdown) if breakdown else counts[1]
        rows.setdefault(key, (eligible[1] if eligible else "Unknown", attempts))
    return rows


def table_rows(block):
    header, divider, *lines = block.strip().splitlines()
    if header != HEADING or divider != DIVIDER:
        raise ValueError("Unrecognized weekly coverage table")
    rows = {}
    for line in lines:
        start, end, findings, attempts = (
            cell.strip() for cell in line.strip("|").split("|")
        )
        key = (utc(start), utc(end))
        data = (findings, attempts)
        if key in rows and rows[key] != data:
            raise ValueError("Conflicting coverage for an existing window")
        rows[key] = data
    return rows


def update_coverage(body, snapshot):
    health = snapshot["health"]
    window = health["window"]
    key = (utc(window["since"]), utc(window["until"]))
    statuses = None if health.get("status") == "unknown" else health["statuses"]
    counts = (str(snapshot["finding_count"]), attempts_text(statuses))

    if START in body or END in body:
        if (
            body.count(START) != 1
            or body.count(END) != 1
            or body.index(START) > body.index(END)
        ):
            raise ValueError("Expected one complete weekly coverage block")
        before, _, remaining = body.partition(START)
        block, _, after = remaining.partition(END)
        rows = table_rows(block)
    else:
        coverage = COVERAGE.search(body)
        prose = coverage[1] if coverage else ""
        rows = legacy_rows(prose)
        before = (
            body[: coverage.start(1)] + "\n"
            if coverage
            else body.rstrip() + "\n\n### Coverage\n\n"
        )
        after = "\n\n"
        if prose.strip():
            after += f"#### Earlier coverage notes\n\n{prose.strip()}\n\n"
        if coverage:
            after += body[coverage.end() :]

    rows[key] = counts
    lines = [
        "| " + " | ".join((*window, *data)) + " |" for window, data in rows.items()
    ]
    rendered = "\n".join([START, "", HEADING, DIVIDER, *lines, "", END])
    return before + rendered + after


if __name__ == "__main__":
    original, edited = map(Path, sys.argv[1:])
    snapshot = json.loads(Path("weekly-coverage-source.json").read_text(encoding="utf-8"))
    body = update_coverage(original.read_text(encoding="utf-8"), snapshot)
    edited.write_text(body, encoding="utf-8")
