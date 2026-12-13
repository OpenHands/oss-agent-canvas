import hashlib
import uuid
from pathlib import Path
from types import SimpleNamespace

from attribution import automation_ids, candidates, conversation_ids
from common import encode, page, read_json, redact
from discovery_contracts import Collection, Finding
from events import collect_events, signal_health
from flow1 import definition_key, signal_definition
from laminar import Laminar, object_value
from raw_evidence import EvidenceReader, population
from signal_history import latest_events


class LaminarFindingSource:
    def __init__(self, config, credentials):
        self.config = config
        self.options = SimpleNamespace(
            project_id=str(uuid.UUID(config["project_id"])),
            signal_id=str(uuid.UUID(config["signal_id"])),
            app_url=config.get("app_url", "https://laminar.app.all-hands.dev"),
            since=config.get("since"),
            until=config.get("until"),
            max_response_bytes=8_000_000,
            population_limit=config.get("population_limit", 10_000),
            base=config["laminar_base_url"],
            key=credentials.get("LMNR_PROJECT_API_KEY"),
        )
        if (
            type(self.options.population_limit) is not int
            or not 1 <= self.options.population_limit <= 10_000
        ):
            raise ValueError("population_limit must be an integer from 1 to 10000")
        self.client = None

    @property
    def key(self):
        return f"laminar:{self.options.project_id}:{self.options.signal_id}"

    def collect(self) -> Collection:
        if self.config.get("input"):
            inventory = read_json(Path(self.config["input"]), 32_000_000)
        else:
            self.client = Laminar(self.options)
            inventory = collect_events(self.client)
        definition = signal_definition(
            inventory["flow1_signal"], self.options.project_id
        )
        if definition["id"] != self.options.signal_id:
            raise ValueError("Frozen inventory belongs to a different Signal")
        self.inventory = redact(inventory)
        self.definition = definition_key(definition)
        return {
            "findings": [
                self.finding(record) for record in self.inventory.get("events", [])
            ],
            "health": signal_health(self.inventory),
            "collection_errors": self.inventory.get("collection_errors", []),
            "attribution_warnings": self.inventory.get("attribution_warnings", []),
        }

    def finding(self, record) -> Finding:
        event, run = record["event"], record["run"]
        identity = str(uuid.UUID(event["id"]))
        trace = str(uuid.UUID(event["trace_id"]))
        if (
            definition_key(record["definition"]) != self.definition
            or event["signal_id"] != self.options.signal_id
            or run["status"] != "COMPLETED"
            or run["event_id"] != identity
            or any(
                event[key] != run[key]
                for key in ("signal_id", "signal_version", "trace_id", "run_id")
            )
        ):
            raise ValueError("Finding differs from its collected Signal run")
        payload = object_value(event["payload"])
        clusters = event.get("leaf_clusters") or []
        signature = str(payload.get("signature") or "").strip().casefold()
        group = (
            [str(min(clusters))]
            if clusters
            else [str(payload.get("cause", "unknown")), signature or identity]
        )
        return {
            "id": identity,
            "unit": trace,
            "group": hashlib.sha256(encode(group).encode()).hexdigest()[:16],
            "observed_at": run["updated_at"],
            "severity": int(event.get("severity") or 0),
            "automations": automation_ids(record),
            "automation_names": sorted(
                {
                    str(owner.get("automation_name") or "")[:120]
                    for owner in candidates(record)
                }
                - {""}
            ),
            "conversations": conversation_ids(record),
            "attribution": record.get(
                "attribution_status",
                "resolved" if record.get("owner") else "unresolved",
            ),
            "detail": {
                field: str(payload.get(field, ""))[:1000]
                for field in (
                    "summary",
                    "cause",
                    "outcome",
                    "recommendation",
                    "evidence",
                )
            },
            "source": {"definition": self.definition, "record": record},
        }

    def current(self, findings, state_dir, *, dry_run=False):
        by_definition = {self.definition: list(self.inventory.get("latest_runs", []))}
        for item in findings:
            value = item["source"]
            by_definition.setdefault(value["definition"], []).append(
                value["record"]["run"]
            )
        latest = {
            definition: latest_events(
                definition, rows, state_dir / "signal-history.sqlite3", dry_run=dry_run
            )
            for definition, rows in by_definition.items()
        }
        return {
            item["id"]
            for item in findings
            if latest[item["source"]["definition"]][item["unit"]] == item["id"]
        }

    def in_batch(self, finding):
        return finding["source"]["definition"] == self.definition

    def legacy_finding(self, record):
        if definition_key(record["definition"]) != self.definition:
            return None
        return self.finding(record)

    def reader(self, findings, output):
        return LaminarEvidence(self, findings, output)


class LaminarEvidence:
    def __init__(self, source, findings, output):
        self.source = source
        self.findings = findings
        self.output = output
        self.readers = {}
        self.rows = None

    def read(self, section, reference, offset, part="", field=""):
        if section == "finding":
            value = self.findings[reference]["source"]["record"]
            return page(encode(value), offset)
        source = self.source
        if source.inventory.get("api_origin", source.options.base).rstrip(
            "/"
        ) != source.options.base.rstrip("/"):
            raise ValueError(
                "The live evidence endpoint differs from the frozen inventory"
            )
        if source.client is None:
            source.client = Laminar(source.options)
        if section == "runs":
            allowed = {
                owner
                for finding in self.findings.values()
                for owner in finding["automations"]
            }
            if reference not in allowed:
                raise ValueError("Select an automation in the prepared findings")
            if self.rows is None:
                self.rows = population(source.client, source.inventory, allowed)
            rows = [
                row
                for row in self.rows
                if row["automation_id"] == reference
                and (not part or part == "all" or row["classification"] == part)
            ]
            return {
                "runs": rows[offset : offset + 20],
                "next_offset": offset + 20 if len(rows) > offset + 20 else None,
            }
        finding = self.findings[reference]
        if reference not in self.readers:
            self.readers[reference] = EvidenceReader(
                source.client,
                None,
                {"events": [finding["source"]["record"]]},
                self.output / reference,
                finding_id=finding["id"],
            )
        reader = self.readers[reference]
        arguments = {"trace_id": finding["unit"], "offset": offset}
        if section == "spans":
            return reader.execute("list_spans", arguments)
        if section == "span":
            return reader.execute(
                "read_trace", arguments | {"span_id": part, "field": field}
            )
        raise ValueError("Unknown evidence section")
