import datetime as dt
import hashlib
import json
import uuid
from collections import Counter
from pathlib import Path

from attribution import ownership
from common import encode, redact, timestamp
from flow1 import definition_key, estimated_cost, signal_definition
from laminar import META, SESSION, object_value
from signal_history import latest_events


def signal_health(inventory):
    observed = inventory.get("signal_run_summary") or {}
    attempts, statuses = observed.get("attempts"), observed.get("statuses")
    if attempts is None or statuses is None:
        status = "unknown"
    elif not attempts:
        status = "no_activity"
    elif not statuses.get("COMPLETED"):
        status = "incomplete"
    elif statuses["COMPLETED"] < attempts:
        status = "degraded"
    else:
        status = "healthy"
    return {
        "status": status,
        "attempts": attempts,
        "statuses": statuses,
        "window": inventory.get("window"),
    }


def collect_events(client):
    args = client.args
    until = timestamp(
        args.until or (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=10)).isoformat()
    )
    since = timestamp(args.since or (until - dt.timedelta(days=7)).isoformat())
    if not dt.timedelta(0) < until - since <= dt.timedelta(days=7):
        raise ValueError("Choose a positive window of at most seven days")
    identifier = str(uuid.UUID(args.signal_id))
    definition = signal_definition(
        client.request(client.base + "/v1/signals/" + identifier), args.project_id
    )
    profile = client.request(
        client.base + "/v1/llm-profiles/" + definition["llmProfileId"]
    )
    profile = {key: profile[key] for key in ("id", "provider", "config", "models")}
    definitions = {str(definition["version"]): definition}
    history = client.request(client.base + "/v1/signals/" + identifier + "/versions")
    for entry in history["versions"]:
        fields = dict(entry["definition"])
        if "llmModel" in fields:
            fields["model"] = fields.pop("llmModel")
        if "structuredOutputSchema" in fields:
            fields["structuredOutput"] = fields.pop("structuredOutputSchema")
        older = definition | fields | {"version": entry["version"]}
        if definition_key(older) == definition_key(definition):
            definitions[str(older["version"])] = signal_definition(
                older, args.project_id
            )
    versions = ",".join(str(int(version)) for version in definitions)
    scope = (
        f"signal_id='{identifier}' AND signal_version IN ({versions}) "
        f"AND updated_at >= '{since.strftime('%Y-%m-%d %H:%M:%S')}' "
        f"AND updated_at < '{until.strftime('%Y-%m-%d %H:%M:%S')}'"
    )
    rows = client.query(
        "SELECT signal_id,signal_version,run_id,trace_id,status,event_id,updated_at,"
        "input_tokens,cache_read_tokens,output_tokens FROM signal_runs "
        f"WHERE {scope} ORDER BY updated_at,run_id LIMIT {args.population_limit + 1}"
    )
    if len(rows) > args.population_limit:
        raise ValueError("Signal run window exceeds its population budget")
    latest = latest_events(definition_key(definition), rows)
    attempts, observed = {}, {}
    for run in sorted(
        rows,
        key=lambda row: (
            timestamp(row["updated_at"]),
            row["run_id"],
            row["status"] not in ("PENDING", "PROCESSING"),
        ),
    ):
        attempts[run["run_id"]] = run
        trace = run["trace_id"]
        previous = observed.get(trace)
        if (
            previous
            and previous["run_id"] == run["run_id"]
            and timestamp(previous["updated_at"]) == timestamp(run["updated_at"])
        ):
            if latest[trace] is None and (
                previous.get("event_id") or run.get("event_id")
            ) not in (None, "", str(uuid.UUID(int=0))):
                run = run | {"status": "UNKNOWN", "event_id": None}
        observed[trace] = run
    candidates = {
        str(uuid.UUID(run["event_id"])): run
        for run in observed.values()
        if run["status"] == "COMPLETED"
        and run.get("event_id")
        and latest[run["trace_id"]] == run["event_id"]
    }
    selected = sorted(candidates)
    pricing = json.loads(Path(__file__).with_name("flow1-pricing.json").read_text())
    snapshot = {
        "schema_version": 1,
        "project_id": args.project_id,
        "app_url": args.app_url.rstrip("/"),
        "api_origin": client.base,
        "analysis_backend": "flow1",
        "flow1_signal": definition,
        "flow1_definitions": definitions,
        "flow1_profile": profile,
        "flow1_pricing": pricing,
        "window": {"since": since.isoformat(), "until": until.isoformat()},
        "selection": {
            "method": "all_persisted_findings",
            "unit": "unhandled_signal_event",
            "population_size": len(candidates),
            "sample_size": len(selected),
            "selected_event_ids": selected,
            "inclusion_probability": len(selected) / len(candidates)
            if candidates
            else 0,
            "population_sha256": hashlib.sha256(
                encode(sorted(candidates)).encode()
            ).hexdigest(),
            "frame": "Latest completed findings across compatible Signal versions",
        },
        "signal_run_summary": {
            "attempts": len(attempts),
            "statuses": dict(Counter(run["status"] for run in attempts.values())),
            "completed_no_event": sum(
                run["status"] == "COMPLETED"
                and run.get("event_id") in (None, "", str(uuid.UUID(int=0)))
                and int(run.get("input_tokens", 0)) + int(run.get("output_tokens", 0))
                > 0
                for run in attempts.values()
            ),
            "completed_without_recorded_usage": sum(
                run["status"] == "COMPLETED"
                and int(run.get("input_tokens", 0)) + int(run.get("output_tokens", 0))
                == 0
                for run in attempts.values()
            ),
            "estimated_gross_usd": estimated_cost(list(attempts.values()), pricing)
            if attempts
            else 0,
            "estimated_cost_scope": "all observed attempts in the window, not new charges for this reader",
        },
        "collection_errors": [],
        "attribution_warnings": [],
    }
    snapshot["latest_runs"] = list(observed.values())
    snapshot["run_owners"] = {}
    snapshot["events"] = collect_cards(client, snapshot, candidates)
    snapshot["collection_measurements"] = client.measurements
    return redact(snapshot)


def collect_cards(client, snapshot, candidates):
    records = []
    identifiers = sorted(candidates)
    for offset in range(0, len(identifiers), 100):
        batch = identifiers[offset : offset + 100]
        traces = sorted({str(uuid.UUID(candidates[key]["trace_id"])) for key in batch})
        trace_ids = ",".join("'" + key + "'" for key in traces)
        event_ids = ",".join("'" + key + "'" for key in batch)
        owners = client.query(
            f"SELECT DISTINCT trace_id,JSONExtractString(attributes,'{SESSION}') AS conversation_id,"
            f"JSONExtractString(attributes,'{META}automation.id') AS automation_id,"
            f"JSONExtractString(attributes,'{META}automation.run_id') AS run_id,"
            f"JSONExtractString(attributes,'{META}automation.name') AS automation_name "
            f"FROM spans WHERE trace_id IN ({trace_ids}) AND name='automation.conversation' LIMIT {len(batch) * 3 + 1}"
        )
        events = client.query(
            "SELECT id,signal_id,signal_version,run_id,trace_id,payload,severity,timestamp,leaf_clusters "
            f"FROM signal_events WHERE signal_id='{snapshot['flow1_signal']['id']}' "
            f"AND id IN ({event_ids}) LIMIT {len(batch) + 1}"
        )
        ownership_incomplete = len(owners) > len(batch) * 3
        by_trace = {trace: [] for trace in traces}
        for owner in owners:
            by_trace.setdefault(owner["trace_id"], []).append(owner)
        if not ownership_incomplete and "run_owners" in snapshot:
            snapshot["run_owners"].update(by_trace)
        if len(events) > len(batch):
            snapshot["collection_errors"].extend(
                {
                    "event_id": key,
                    "error": "Ownership/event lookup exceeded its row budget",
                }
                for key in batch
            )
            continue
        by_id = {}
        for event in events:
            by_id.setdefault(event["id"], []).append(event)
        for event_id in batch:
            run = candidates[event_id]
            matches = by_trace[run["trace_id"]]
            try:
                if len(by_id.get(event_id, [])) != 1:
                    raise ValueError("Missing or ambiguous Signal event")
                event = by_id[event_id][0]
                attribution = ownership(matches, ownership_incomplete)
                if any(
                    event[key] != run[key]
                    for key in ("signal_id", "signal_version", "run_id", "trace_id")
                ):
                    raise ValueError("Finding differs from its completed Signal run")
                payload = object_value(event["payload"])
                if not payload or not isinstance(payload.get("summary"), str):
                    raise ValueError("Finding has no structured summary")
                records.append(
                    {
                        "event": event,
                        **attribution,
                        "run": run,
                        "definition": snapshot["flow1_definitions"][
                            str(event["signal_version"])
                        ],
                    }
                )
                if attribution["owner"] is None:
                    snapshot.setdefault("attribution_warnings", []).append(
                        {
                            "event_id": event_id,
                            "status": attribution["attribution_status"],
                            "candidate_count": len(matches),
                        }
                    )
            except (ValueError, KeyError, TypeError) as error:
                snapshot["collection_errors"].append(
                    {"event_id": event_id, "error": str(error)}
                )
    return records
