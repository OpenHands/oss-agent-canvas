import copy
import json
import uuid
from types import SimpleNamespace

import pytest
from events import collect_events

PROJECT = str(uuid.UUID(int=1))
SIGNAL = str(uuid.UUID(int=10))


def signal_definition():
    return {
        "id": SIGNAL,
        "projectId": PROJECT,
        "model": "flow-1",
        "llmProfileId": str(uuid.UUID(int=13)),
        "version": 1,
    }


def record(number=1, automation=1, conversation=None):
    event = {
        "id": str(uuid.UUID(int=100 + number)),
        "trace_id": str(uuid.UUID(int=200 + number)),
        "run_id": str(uuid.UUID(int=300 + number)),
        "signal_id": SIGNAL,
        "signal_version": 1,
        "severity": 1,
        "leaf_clusters": [],
        "payload": json.dumps(
            {
                "summary": "Failure hidden",
                "signature": "same problem",
                "cause": "workflow",
                "outcome": "unresolved",
            }
        ),
    }
    owner = {
        "automation_id": str(uuid.UUID(int=400 + automation)),
        "automation_name": "Automation " + str(automation),
        "conversation_id": str(uuid.UUID(int=500 + (conversation or number))),
        "run_id": str(uuid.UUID(int=600 + number)),
        "trace_id": event["trace_id"],
    }
    run = {
        "signal_id": SIGNAL,
        "signal_version": 1,
        "status": "COMPLETED",
        "updated_at": "2026-10-22T00:00:00Z",
        "input_tokens": 100,
        "output_tokens": 20,
        "event_id": event["id"],
        "trace_id": event["trace_id"],
        "run_id": event["run_id"],
    }
    return {
        "event": event,
        "owner": owner,
        "run": run,
        "definition": signal_definition(),
    }


def inventory(records):
    return {
        "flow1_signal": signal_definition(),
        "events": copy.deepcopy(records),
        "latest_runs": [item["run"] for item in records],
        "signal_run_summary": {
            "attempts": len(records),
            "statuses": {"COMPLETED": len(records)},
        },
        "collection_errors": [],
    }


@pytest.mark.parametrize(
    "previous,rate,patch_count",
    [(5, 50, 1), (50, 50, 0), (50, None, 1), (None, None, 0)],
)
def test_configure_signal_rate_only_and_idempotency(previous, rate, patch_count):
    from configure_signal import configure_rate

    definition = signal_definition() | {"sampleRate": previous, "disabled": False}

    class Client:
        base = "https://example.test"
        patches = []

        def request(self, url, body=None, method=None):
            assert url == self.base + "/v1/signals/" + SIGNAL
            if body is not None:
                assert method == "PATCH" and body == {"sampleRate": rate}
                self.patches.append(body)
                definition.update(body)
                definition["version"] += 1
            return copy.deepcopy(definition)

    client = Client()
    result = configure_rate(client, definition["projectId"], SIGNAL, rate)
    assert result["sample_rate"] == rate and result["disabled"] is False
    assert len(client.patches) == patch_count


def test_configure_signal_rejects_invalid_percentage_without_network():
    from configure_signal import configure_rate

    for rate in (-1, 0, 96, 100, 101, 0.5, True):
        with pytest.raises(ValueError, match="integer percentage"):
            configure_rate(None, "", SIGNAL, rate)


def test_summary_collection_covers_all_events_without_loading_trajectories():
    records = [record(1), record(2), record(3, automation=2), record(4)]
    frame = inventory(records)
    frame["flow1_signal"].update(
        version=2, prompt="same detector", structuredOutput={"type": "object"}
    )
    history = [
        {
            "version": 1,
            "definition": {
                "llmModel": "flow-1",
                "structuredOutputSchema": {"type": "object"},
            },
        },
        {"version": 3, "definition": {"llmModel": "other-model"}},
    ]

    class Client:
        args = SimpleNamespace(
            project_id=PROJECT,
            signal_id=SIGNAL,
            since="2026-10-10T00:00:00Z",
            until="2026-10-17T00:00:00Z",
            population_limit=100,
        )
        base = "https://example.test"

        def request(self, url):
            if url.endswith("/versions"):
                return {"versions": history}
            assert url == f"{self.base}/v1/signals/{SIGNAL}"
            return frame["flow1_signal"]

        def query(self, sql):
            if "FROM signal_runs" in sql:
                return [item["run"] for item in records]
            if "FROM signal_events" in sql:
                return [item["event"] for item in records]
            if "FROM spans" in sql and "name='automation.conversation'" in sql:
                return [item["owner"] for item in records]
            pytest.fail(f"Unexpected collection query: {sql}")

    result = collect_events(Client())
    assert len(result["events"]) == 4
    assert result["signal_run_summary"] == {"attempts": 4, "statuses": {"COMPLETED": 4}}
    assert not result["collection_errors"]
    assert set(result["flow1_definitions"]) == {"1", "2"}
    assert all(item["definition"]["version"] == 1 for item in result["events"])
