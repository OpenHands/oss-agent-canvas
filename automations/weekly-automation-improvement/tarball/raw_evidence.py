import uuid

from attribution import conversation_ids, ownership
from common import encode
from laminar import META, SESSION


def population(client, inventory, automation_ids):
    latest = inventory.get("latest_runs", [])
    owners = {
        trace: {encode(row): row for row in rows}
        for trace, rows in inventory.get("run_owners", {}).items()
    }
    traces = sorted({str(uuid.UUID(row["trace_id"])) for row in latest} - owners.keys())
    for start in range(0, len(traces), 100):
        ids = ",".join(
            "'" + identifier + "'" for identifier in traces[start : start + 100]
        )
        rows = client.query(
            f"SELECT DISTINCT trace_id,JSONExtractString(attributes,'{META}automation.id') AS automation_id,"
            f"JSONExtractString(attributes,'{SESSION}') AS conversation_id,"
            f"JSONExtractString(attributes,'{META}automation.run_id') AS run_id,"
            f"JSONExtractString(attributes,'{META}automation.name') AS automation_name "
            f"FROM spans WHERE trace_id IN ({ids}) AND name='automation.conversation'"
        )
        for row in rows:
            owners.setdefault(row["trace_id"], {})[encode(row)] = row
    result, ambiguous_conversations = [], set()
    for run in latest:
        attribution = ownership(list(owners.get(run["trace_id"], {}).values()))
        if attribution["owner"] is None:
            ambiguous_conversations.update(conversation_ids(attribution))
            continue
        owner = attribution["owner"]
        if owner["automation_id"] not in automation_ids:
            continue
        event = run.get("event_id")
        has_event = event not in (None, "", str(uuid.UUID(int=0)))
        classified = "unknown"
        if run["status"] == "COMPLETED":
            if has_event:
                classified = "negative"
            elif int(run.get("input_tokens", 0)) + int(run.get("output_tokens", 0)) > 0:
                classified = "non_negative"
        result.append(
            {
                "automation_id": owner["automation_id"],
                "conversation_id": owner["conversation_id"],
                "trace_id": run["trace_id"],
                "classification": classified,
            }
        )
    uncertain = ambiguous_conversations | {
        row["conversation_id"]
        for row in result
        if row["classification"] != "non_negative"
    }
    return sorted(
        [
            row
            for row in result
            if row["classification"] != "non_negative"
            or row["conversation_id"] not in uncertain
        ],
        key=lambda row: (row["conversation_id"], row["trace_id"]),
    )


def list_spans(client, trace_id, offset):
    trace = str(uuid.UUID(trace_id))
    rows = client.query(
        f"SELECT span_id,name,span_type,status,start_time,JSONExtractString(attributes,'{SESSION}') AS conversation_id,length(input) AS input_bytes,length(output) AS output_bytes FROM spans WHERE trace_id='{trace}' ORDER BY start_time,span_id LIMIT 21 OFFSET {offset}"
    )
    return {
        "spans": rows[:20],
        "next_offset": offset + 20 if len(rows) > 20 else None,
    }


def read_span(client, trace_id, span_id, field, offset):
    trace = str(uuid.UUID(trace_id))
    span = str(uuid.UUID(span_id))
    if field not in ("input", "output"):
        raise ValueError("Invalid trace field")
    rows = client.query(
        f"SELECT span_id,lengthUTF8({field}) AS total_chars,substringUTF8({field},{offset + 1},12000) AS content FROM spans WHERE trace_id='{trace}' AND span_id='{span}' LIMIT 2"
    )
    if len(rows) != 1:
        raise ValueError("Span is missing or ambiguous")
    end = offset + 12000
    return rows[0] | {"next_offset": end if rows[0]["total_chars"] > end else None}
