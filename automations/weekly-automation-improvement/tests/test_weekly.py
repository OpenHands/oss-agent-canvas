import json
from uuid import UUID

from finding_source import LaminarFindingSource, latest_events

PROJECT = str(UUID(int=1))
SIGNAL = str(UUID(int=10))
SINCE = "2026-10-19T00:00:00Z"
UNTIL = "2026-10-20T00:00:00Z"
CONFIG = {
    "project_id": PROJECT,
    "signal_id": SIGNAL,
    "laminar_base_url": "https://laminar.example",
    "since": SINCE,
    "until": UNTIL,
    "repository": "Example/source",
}


def definition():
    return {
        "id": SIGNAL,
        "projectId": PROJECT,
        "model": "flow-1",
        "llmProfileId": str(UUID(int=2)),
        "version": 4,
        "prompt": "Identify a failure.",
        "structuredOutput": {"type": "object"},
    }


def record(number, status="COMPLETED", version=4):
    event = {
        "id": str(UUID(int=100 + number)),
        "trace_id": str(UUID(int=200 + number)),
        "run_id": str(UUID(int=300 + number)),
        "signal_id": SIGNAL,
        "signal_version": version,
        "payload": json.dumps(
            {
                "summary": "The check report reused old data.",
                "evidence": "https://laminar.example/trace/raw",
                "signature": "stale-status",
            }
        ),
    }
    run = {
        key: event[key] for key in ("trace_id", "run_id", "signal_id", "signal_version")
    }
    run |= {
        "status": status,
        "event_id": event["id"],
        "updated_at": "2026-10-19T12:00:00Z",
    }
    return {"event": event, "run": run}


def test_collector_returns_bounded_redacted_findings_and_full_counts(monkeypatch):
    entries = [record(1), record(2, version=3), record(3, "FAILED")]
    source = LaminarFindingSource(CONFIG | {"finding_batch_size": 1}, {})
    queries = []
    requests = {
        f"/v1/signals/{SIGNAL}": definition(),
        f"/v1/signals/{SIGNAL}/versions": {
            "versions": [
                {"version": 3, "definition": {"llmModel": "flow-1"}},
                {"version": 2, "definition": {"prompt": "Older policy."}},
            ]
        },
    }

    def query(sql):
        queries.append(sql)
        mode = sql.split(" FROM ", 1)[1]
        if mode.startswith("signal_runs"):
            return [entry["run"] for entry in entries]
        assert mode.startswith("signal_events")
        return [entry["event"] for entry in entries[:2]]

    monkeypatch.setattr(source, "request", requests.__getitem__)
    monkeypatch.setattr(source, "query", query)
    snapshot = source.collect()

    assert "signal_version IN (3,4)" in queries[0]
    assert len(queries) == 2
    assert snapshot["finding_count"] == 2
    assert snapshot["health"]["statuses"] == {"COMPLETED": 2, "FAILED": 1}
    assert [finding["ref"] for finding in snapshot["findings"]] == ["f1"]
    assert snapshot["findings"][0]["evidence"] == "[source link]"
    assert entries[0]["event"]["trace_id"] not in json.dumps(snapshot)


def test_current_and_frozen_sources_recognize_superseded_findings(
    monkeypatch, tmp_path
):
    entry = record(1)
    failure = entry["run"] | {"status": "FAILED", "updated_at": "2026-10-20T00:00:00Z"}
    source = LaminarFindingSource(CONFIG, {})
    snapshot = source.snapshot(
        [entry["event"]], {entry["event"]["id"]: entry["run"]}, {}
    )
    monkeypatch.setattr(source, "query", lambda _: [failure, entry["run"]])

    assert snapshot["finding_count"] == 1
    assert source.current(["f1"]) == {"f1": False}

    path = tmp_path / "inventory.json"
    path.write_text(
        json.dumps(
            {
                "flow1_signal": definition(),
                "events": [entry],
                "latest_runs": [failure],
                "window": {"since": SINCE, "until": UNTIL},
            }
        )
    )
    assert (
        LaminarFindingSource(CONFIG | {"input": str(path)}, {}).collect()["findings"]
        == []
    )


def test_tied_progress_does_not_replace_a_completed_event():
    run = record(1)["run"]
    pending = run | {"status": "PROCESSING", "event_id": None}
    assert (
        latest_events([run, pending])
        == latest_events([pending, run])
        == {run["trace_id"]: run["event_id"]}
    )
