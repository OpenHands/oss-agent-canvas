import hashlib
import uuid
from pathlib import Path
from types import SimpleNamespace

from attribution import automation_ids, candidates, conversation_ids
from common import encode, page, read_json, redact, timestamp
from events import collect_events, signal_health
from flow1 import definition_key, signal_definition
from laminar import Laminar, object_value
from raw_evidence import list_spans, population, read_span
from signal_runs import latest_events


class LaminarFindingSource:
    def __init__(self, config, credentials):
        self.input = config.get("input")
        self.options = SimpleNamespace(
            project_id=str(uuid.UUID(config["project_id"])),
            signal_id=str(uuid.UUID(config["signal_id"])),
            since=config.get("since"),
            until=config.get("until"),
            lookback_days=config.get("lookback_days", 7),
            max_response_bytes=8_000_000,
            population_limit=config.get("population_limit", 10_000),
            base=config["laminar_base_url"],
            key=credentials.get("LMNR_PROJECT_API_KEY"),
        )
        self.client = None
        self.rows = None

    @property
    def key(self):
        return f"laminar:{self.options.project_id}:{self.options.signal_id}"

    def collect(self):
        self.inventory = (
            read_json(Path(self.input), 32_000_000)
            if self.input
            else collect_events(self._client())
        )
        definition = signal_definition(
            self.inventory["flow1_signal"], self.options.project_id
        )
        if definition["id"] != self.options.signal_id:
            raise ValueError("Frozen inventory belongs to a different Signal")
        definition_hash = definition_key(definition)
        records = self.inventory.get("events", [])
        latest = latest_events(
            [*self.inventory.get("latest_runs", []), *(row["run"] for row in records)]
        )
        valid = []
        for record in records:
            event, run = record["event"], record["run"]
            event_id = str(uuid.UUID(event["id"]))
            uuid.UUID(event["trace_id"])
            if (
                definition_key(record["definition"]) != definition_hash
                or event["signal_id"] != self.options.signal_id
                or run["status"] != "COMPLETED"
                or run["event_id"] != event_id
                or any(
                    event[key] != run[key]
                    for key in ("signal_id", "signal_version", "trace_id", "run_id")
                )
            ):
                raise ValueError("Finding differs from its collected Signal run")
            if latest[event["trace_id"]] == event_id:
                valid.append(record)
        valid.sort(
            key=lambda row: (timestamp(row["run"]["updated_at"]), row["event"]["id"])
        )
        self.records = {f"f{index}": row for index, row in enumerate(valid, 1)}
        return redact(
            {
                "source": "Laminar Flow-1",
                "health": signal_health(self.inventory),
                "collection_errors": len(self.inventory.get("collection_errors", [])),
                "attribution_warnings": len(
                    self.inventory.get("attribution_warnings", [])
                ),
                "finding_count": len(self.records),
            }
        )

    def _card(self, reference, record):
        event, run = record["event"], record["run"]
        payload = object_value(event["payload"])
        clusters = event.get("leaf_clusters") or []
        group = min(clusters) if clusters else payload.get("signature") or event["id"]
        return {
            "ref": reference,
            "finding_id": hashlib.sha256(event["id"].encode()).hexdigest(),
            "observed_at": run["updated_at"],
            "group_hint": hashlib.sha256(str(group).encode()).hexdigest()[:16],
            "severity": event.get("severity"),
            "attribution": record.get(
                "attribution_status",
                "resolved" if record.get("owner") else "unresolved",
            ),
            "automations": automation_ids(record),
            "automation_names": sorted(
                {
                    str(owner.get("automation_name") or "")[:120]
                    for owner in candidates(record)
                }
                - {""}
            ),
            "conversations": [_alias(value) for value in conversation_ids(record)],
            "trace": _alias(event["trace_id"]),
            "summary": str(payload.get("summary", ""))[:400],
            "outcome": str(payload.get("outcome", ""))[:200],
        }

    def _client(self):
        if self.client is None:
            self.client = Laminar(self.options)
        return self.client

    def read(self, section, reference, offset, part, field):
        if type(offset) is not int or not 0 <= offset <= 10_000_000:
            raise ValueError("Invalid evidence offset")
        if section == "catalog":
            end = min(offset + 8, len(self.records))
            findings = []
            for index in range(offset + 1, end + 1):
                ref = f"f{index}"
                card = self._card(ref, self.records[ref])
                findings.append(
                    {
                        "ref": ref,
                        "finding_id": card["finding_id"],
                        "group_hint": card["group_hint"],
                        "observed_at": card["observed_at"],
                        "attribution": card["attribution"],
                        "automation_names": card["automation_names"][:3],
                        "summary": card["summary"],
                        "outcome": card["outcome"],
                    }
                )
            return {
                "findings": findings,
                "next_offset": end if end < len(self.records) else None,
            }
        if section == "finding":
            record = self.records[reference]
            payload = object_value(record["event"]["payload"])
            detail = {
                key: str(payload.get(key, ""))[:3000]
                for key in (
                    "summary",
                    "cause",
                    "outcome",
                    "recommendation",
                    "evidence",
                )
            }
            return page(
                encode({"finding": self._card(reference, record), **detail}), offset
            )
        origin = self.inventory.get("api_origin", self.options.base)
        if origin.rstrip("/") != self.options.base.rstrip("/"):
            raise ValueError(
                "The live evidence endpoint differs from the frozen inventory"
            )
        if section == "runs":
            allowed = {
                owner for row in self.records.values() for owner in automation_ids(row)
            }
            if reference not in allowed:
                raise ValueError("Select an automation in the prepared findings")
            if self.rows is None:
                self.rows = population(self._client(), self.inventory, allowed)
            rows = [
                {
                    "trace": _alias(row["trace_id"]),
                    "classification": row["classification"],
                    "conversation": _alias(row["conversation_id"]),
                }
                for row in self.rows
                if row["automation_id"] == reference
                and (part in ("", "all") or row["classification"] == part)
            ]
            return {
                "runs": rows[offset : offset + 20],
                "next_offset": offset + 20 if len(rows) > offset + 20 else None,
            }
        record = self.records[reference]
        if section == "current":
            return {"current": self.is_current(record)}
        trace = record["event"]["trace_id"]
        if section == "spans":
            return list_spans(self._client(), trace, offset)
        if section == "span":
            return read_span(self._client(), trace, part, field, offset)
        raise ValueError("Unknown evidence section")

    def is_current(self, record):
        run = record["run"]
        trace = str(uuid.UUID(run["trace_id"]))
        observed = timestamp(run["updated_at"]).strftime("%Y-%m-%d %H:%M:%S")
        rows = self._client().query(
            "SELECT trace_id,run_id,status,event_id,updated_at FROM signal_runs "
            f"WHERE signal_id='{self.options.signal_id}' AND trace_id='{trace}' "
            f"AND updated_at >= '{observed}' ORDER BY updated_at DESC LIMIT 101"
        )
        return (
            bool(rows)
            and len(rows) <= 100
            and latest_events(rows).get(trace) == run["event_id"]
        )


def _alias(value):
    return hashlib.sha256(value.encode()).hexdigest()[:16]
