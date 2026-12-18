import datetime as dt
import hashlib
import json
import os
import re
import uuid
from collections import Counter
from pathlib import Path
from urllib.request import Request, build_opener
from urllib.parse import urlparse

from common import NoRedirect, encode, native_secret, read_json, redact, timestamp

IN_PROGRESS = ("PENDING", "PROCESSING")
EMPTY_EVENT = str(uuid.UUID(int=0))
URL = re.compile(r"https?://[^\s)>]+")


def definition_key(definition):
    keys = ("prompt", "structuredOutput", "model", "llmProfileId")
    return tuple(definition.get(key) for key in keys)


def latest_events(rows):
    latest = {}
    for row in rows:
        event = row.get("event_id")
        if row["status"] in IN_PROGRESS:
            event = ""
        elif row["status"] != "COMPLETED" or event in ("", EMPTY_EVENT):
            event = None
        trace = row["trace_id"]
        observed = (timestamp(row["updated_at"]), row["run_id"], event)
        previous = latest.get(trace)
        if previous is None or observed[:2] > previous[:2]:
            latest[trace] = observed
        elif observed[:2] == previous[:2] and observed[2] != previous[2]:
            if previous[2] == "":
                latest[trace] = observed
            elif observed[2] != "":
                latest[trace] = (*observed[:2], None)
    return {trace: value[2] for trace, value in latest.items()}


def health(window, attempts, statuses):
    if attempts is None or statuses is None:
        status = "unknown"
    elif not attempts:
        status = "no_activity"
    elif not statuses.get("COMPLETED"):
        status = "incomplete"
    else:
        status = "healthy" if statuses["COMPLETED"] == attempts else "degraded"
    return {
        "window": window,
        "attempts": attempts,
        "statuses": statuses,
        "status": status,
    }


class LaminarFindingSource:
    def __init__(self, config, credentials):
        self.config = config
        self.project = str(uuid.UUID(config["project_id"]))
        self.signal = str(uuid.UUID(config["signal_id"]))
        self.base = config["laminar_base_url"].rstrip("/")
        self.token = credentials.get("LMNR_PROJECT_API_KEY")
        self.records = {}

    @property
    def key(self):
        return f"laminar:{self.project}:{self.signal}"

    def request(self, path, body=None):
        parsed = urlparse(self.base)
        if not (
            parsed.scheme == "https"
            or parsed.scheme == "http"
            and parsed.hostname in ("localhost", "127.0.0.1", "::1")
        ):
            raise ValueError("Set a Laminar credential and an HTTPS or loopback URL")
        if not self.token and os.environ.get("AGENT_SERVER_URL"):
            self.token = native_secret(
                self.config.get("laminar_key_secret", "LMNR_PROJECT_API_KEY")
            )
        if not self.token:
            raise ValueError("A Laminar credential is required")
        request = Request(
            self.base + path,
            data=encode(body).encode() if body is not None else None,
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
            },
        )
        with build_opener(NoRedirect()).open(request, timeout=30) as response:
            raw = response.read(8_000_001)
        if len(raw) > 8_000_000:
            raise ValueError("Laminar response exceeds its byte budget")
        return json.loads(raw)

    def query(self, sql):
        return self.request("/v1/sql/query", {"query": sql})["data"]

    def versions(self):
        path = f"/v1/signals/{self.signal}"
        definition = self.request(path)
        if (
            definition.get("id") != self.signal
            or definition.get("projectId") != self.project
            or definition.get("model") != "flow-1"
            or not definition.get("llmProfileId")
        ):
            raise ValueError("Require a Flow-1 Signal in the configured project")
        signature = definition_key(definition)
        versions = {int(definition["version"])}
        for entry in self.request(path + "/versions")["versions"]:
            fields = dict(entry["definition"])
            for key, alias in (
                ("model", "llmModel"),
                ("structuredOutput", "structuredOutputSchema"),
            ):
                if alias in fields:
                    fields[key] = fields.pop(alias)
            if definition_key(definition | fields) == signature:
                versions.add(int(entry["version"]))
        return versions

    def collect(self):
        if path := self.config.get("input"):
            return self.frozen(Path(path))
        until = timestamp(
            self.config.get("until")
            or dt.datetime.now(dt.UTC) - dt.timedelta(minutes=10)
        )
        since = timestamp(
            self.config.get("since")
            or until - dt.timedelta(days=self.config.get("lookback_days", 7))
        )
        if not dt.timedelta(0) < until - since <= dt.timedelta(days=30):
            raise ValueError("Choose a positive window of at most 30 days")
        window = {"since": since.isoformat(), "until": until.isoformat()}
        versions = ",".join(map(str, sorted(self.versions())))
        limit = self.config.get("population_limit", 10_000)
        rows = self.query(
            "SELECT signal_id,signal_version,run_id,trace_id,status,event_id,updated_at "
            f"FROM signal_runs WHERE signal_id='{self.signal}' AND signal_version IN ({versions}) "
            f"AND updated_at >= '{since:%Y-%m-%d %H:%M:%S}' AND updated_at < '{until:%Y-%m-%d %H:%M:%S}' "
            f"ORDER BY updated_at,run_id LIMIT {limit + 1}"
        )
        if len(rows) > limit:
            raise ValueError("Signal run window exceeds its population budget")
        observed = latest_events(rows)
        attempts = {}
        candidates = {}
        for row in sorted(
            rows,
            key=lambda row: (
                timestamp(row["updated_at"]),
                row["status"] not in IN_PROGRESS,
            ),
        ):
            attempts[row["run_id"]] = row["status"]
            if (
                row["status"] == "COMPLETED"
                and row.get("event_id")
                and observed[row["trace_id"]] == row["event_id"]
            ):
                candidates[str(uuid.UUID(row["event_id"]))] = row
        events = []
        identifiers = list(candidates)
        for offset in range(0, len(identifiers), 100):
            batch = identifiers[offset : offset + 100]
            ids = ",".join(f"'{identifier}'" for identifier in batch)
            events.extend(
                self.query(
                    "SELECT id,signal_id,signal_version,run_id,trace_id,payload,leaf_clusters "
                    f"FROM signal_events WHERE signal_id='{self.signal}' AND id IN ({ids}) LIMIT {len(batch) + 1}"
                )
            )
        snapshot_health = health(
            window, len(attempts), dict(Counter(attempts.values()))
        )
        return self.snapshot(events, candidates, snapshot_health)

    def frozen(self, path):
        inventory = read_json(path, 32_000_000)
        definition = inventory["flow1_signal"]
        if definition["id"] != self.signal or definition["projectId"] != self.project:
            raise ValueError("Frozen inventory belongs to a different Signal")
        entries = inventory.get("events", [])
        runs = [entry["run"] for entry in entries]
        observed = latest_events([*inventory.get("latest_runs", []), *runs])
        candidates = {
            run["event_id"]: run
            for run in runs
            if run["status"] == "COMPLETED"
            and run["event_id"]
            and observed[run["trace_id"]] == run["event_id"]
        }
        summary = inventory.get("signal_run_summary") or {}
        frozen_health = health(
            inventory.get("window"), summary.get("attempts"), summary.get("statuses")
        )
        return self.snapshot(
            [entry["event"] for entry in entries if entry["event"]["id"] in candidates],
            candidates,
            frozen_health,
            len(inventory.get("collection_errors", [])),
        )

    def snapshot(self, events, candidates, snapshot_health, errors=0):
        by_id = {}
        for event in events:
            by_id.setdefault(event["id"], []).append(event)
        findings = []
        eligible = 0
        batch_size = self.config.get("finding_batch_size", 60)
        self.records.clear()
        for event_id, run in sorted(
            candidates.items(),
            key=lambda item: (timestamp(item[1]["updated_at"]), item[0]),
        ):
            matching = by_id.get(event_id, [])
            if (
                len(matching) != 1
                or run.get("signal_id") != self.signal
                or any(
                    matching[0].get(key) != run.get(key)
                    for key in ("signal_id", "signal_version", "run_id", "trace_id")
                )
            ):
                errors += 1
                continue
            event = matching[0]
            payload = event["payload"]
            try:
                payload = json.loads(payload) if isinstance(payload, str) else payload
            except json.JSONDecodeError:
                payload = None
            if not isinstance(payload, dict) or not isinstance(
                payload.get("summary"), str
            ):
                errors += 1
                continue
            eligible += 1
            if len(findings) >= batch_size:
                continue
            ref = f"f{len(findings) + 1}"
            self.records[ref] = run
            findings.append(
                {
                    "ref": ref,
                    "finding_id": hashlib.sha256(event_id.encode()).hexdigest(),
                    "observed_at": run["updated_at"],
                    "group_hint": str(
                        min(
                            event.get("leaf_clusters")
                            or [str(payload.get("signature") or event_id)]
                        )
                    )[:160],
                    **{
                        key: URL.sub("[source link]", str(payload.get(key) or ""))[
                            :limit
                        ]
                        for key, limit in (
                            ("summary", 600),
                            ("cause", 100),
                            ("outcome", 100),
                            ("recommendation", 800),
                            ("evidence", 1200),
                        )
                    },
                }
            )
        return redact(
            {
                "source": "Laminar Flow-1",
                "health": snapshot_health,
                "collection_errors": errors,
                "finding_count": eligible,
                "findings": findings,
            }
        )

    def current(self, references):
        return {
            reference: self.is_current(self.records[reference])
            for reference in references
        }

    def is_current(self, run):
        trace = str(uuid.UUID(run["trace_id"]))
        observed = timestamp(run["updated_at"])
        rows = self.query(
            "SELECT trace_id,run_id,status,event_id,updated_at FROM signal_runs "
            f"WHERE signal_id='{self.signal}' AND trace_id='{trace}' "
            f"AND updated_at >= '{observed:%Y-%m-%d %H:%M:%S}' ORDER BY updated_at DESC LIMIT 101"
        )
        return (
            bool(rows)
            and len(rows) <= 100
            and latest_events(rows).get(trace) == run["event_id"]
        )
