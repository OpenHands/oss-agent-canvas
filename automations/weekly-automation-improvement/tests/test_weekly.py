import copy
import json
import uuid
import pytest
from test_support import SIGNAL, frozen
import triage_workflow as weekly
import workflow_runtime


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
        "cache_read_tokens": 0,
        "output_tokens": 20,
        "event_id": event["id"],
        "trace_id": event["trace_id"],
        "run_id": event["run_id"],
    }
    return {
        "event": event,
        "owner": owner,
        "run": run,
        "definition": frozen()["flow1_signal"],
    }


def inventory(records):
    value = frozen()
    value.update(
        events=copy.deepcopy(records),
        latest_runs=[item["run"] for item in records],
        signal_run_summary={"attempts": len(records)},
        collection_errors=[],
    )
    value["selection"]["selected_event_ids"] = [item["event"]["id"] for item in records]
    return value


def test_backlog_survives_window_and_sampling_only_version_changes():
    old = record()
    old["definition"].update(prompt="same instruction", sampleRate=5)
    state = {"events": {}, "backlog": {old["event"]["id"]: old}}
    current = inventory([])
    current["flow1_signal"].update(prompt="same instruction", sampleRate=50, version=2)
    assert weekly.update_backlog(state, current, []) == [old]
    current["flow1_signal"]["prompt"] = "a different detector"
    assert weekly.update_backlog(state, current, []) == []
    assert len(state["backlog"]) == 1


def test_handled_and_superseded_findings_leave_backlog():
    old = record()
    identifier = old["event"]["id"]
    state = {
        "events": {identifier: {"status": "rejected"}},
        "backlog": {identifier: old},
    }
    assert weekly.update_backlog(state, inventory([old]), []) == []
    state["events"] = {}
    state["backlog"][identifier] = old
    current = inventory([])
    current["latest_runs"] = [old["run"] | {"event_id": str(uuid.UUID(int=0))}]
    assert weekly.update_backlog(state, current, []) == []
    assert not state["backlog"]


@pytest.mark.parametrize(
    "previous,rate,patch_count",
    [(5, 50, 1), (50, 50, 0), (50, None, 1), (None, None, 0)],
)
def test_configure_signal_rate_only_and_idempotency(previous, rate, patch_count):
    from configure_signal import configure_rate

    definition = frozen()["flow1_signal"] | {"sampleRate": previous, "disabled": False}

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


def test_failed_reanalysis_does_not_reuse_older_finding():
    old = record()
    identifier = old["event"]["id"]
    state = {"events": {}, "backlog": {identifier: old}}
    current = inventory([])
    current["latest_runs"] = [old["run"] | {"status": "FAILED"}]
    assert weekly.update_backlog(state, current, []) == []
    assert not state["backlog"]


def test_laminar_sdk_uses_reachable_http_transport(monkeypatch):
    monkeypatch.delenv("LMNR_FORCE_HTTP", raising=False)
    workflow_runtime.load_environment(
        {
            "laminar_base_url": "https://example.test",
            "llm_base_url": "https://proxy.test",
        }
    )
    import os

    assert os.environ["LMNR_FORCE_HTTP"] == "true"


@pytest.mark.parametrize(
    "name,value",
    [
        ("triage_agent_profile", "not/a/profile"),
        ("work_scope", "anywhere"),
        ("work_scope", None),
        ("isolated_validation", "false"),
        ("repositories", []),
    ],
)
def test_invalid_top_level_config_fails_before_access(name, value, monkeypatch):
    monkeypatch.setattr(
        workflow_runtime,
        "load_environment",
        lambda c: pytest.fail("access before validation"),
    )
    with pytest.raises(ValueError):
        weekly.run({"repository": "Example/automation", name: value})


def test_only_explicit_repositories_are_registered_and_missing_checkouts_are_context(
    tmp_path, monkeypatch
):
    def revision(config):
        if config["repository"].endswith("software-agent-sdk"):
            raise FileNotFoundError("canonical checkout unavailable")
        return "a" * 40

    monkeypatch.setattr(weekly, "source_revision", revision)
    catalog = weekly.repository_catalog(
        {
            "repository": "Example/automation",
            "checkout": str(tmp_path / "automation"),
            "repositories": {
                "OpenHands/software-agent-sdk": {"checkout": str(tmp_path / "sdk")}
            },
        }
    )
    weekly.pin_revisions(catalog)
    assert catalog["Example/automation"]["revision"] == "a" * 40
    assert "unavailable" in catalog["OpenHands/software-agent-sdk"]["error"]
    assert "OpenHands/extensions" not in catalog


@pytest.mark.parametrize("status", ["FAILED", "COMPLETED", "PROCESSING"])
def test_older_inventory_cannot_revive_a_superseded_finding(tmp_path, status):
    old = record()
    state, history = {"events": {}}, tmp_path / "history.sqlite3"
    assert weekly.update_backlog(state, inventory([old]), [], history) == [old]
    newer = inventory([])
    newer["latest_runs"] = [
        old["run"]
        | {"status": status, "event_id": None, "updated_at": "2026-12-01T00:00:00Z"}
    ]
    assert weekly.update_backlog(state, newer, [], history) == []
    assert weekly.update_backlog(state, inventory([old]), [], history) == []


def test_completed_finding_wins_over_tied_progress_in_either_order(tmp_path):
    old = record()
    state, history = {"events": {}}, tmp_path / "history.sqlite3"
    frame = inventory([old])
    frame["latest_runs"].append(old["run"] | {"status": "PROCESSING", "event_id": None})
    assert weekly.update_backlog(state, frame, [], history) == [old]
    frame["latest_runs"].reverse()
    assert weekly.update_backlog(state, frame, [], history) == [old]
