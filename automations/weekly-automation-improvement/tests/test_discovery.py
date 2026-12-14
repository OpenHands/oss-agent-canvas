import copy
import os
from pathlib import Path

import pytest
from agent_runtime import model_config, terminal_environment
from common import encode
from finding_source import LaminarFindingSource
from signal_runs import latest_events
from test_weekly import SIGNAL, inventory, record
from triage_workflow import settings_for


def config_for(tmp_path):
    return {
        "repository": "Example/backlog",
        "repositories": {"Example/other": {}},
        "project_id": "00000000-0000-0000-0000-000000000001",
        "signal_id": SIGNAL,
        "laminar_base_url": "https://example.test",
        "input": str(tmp_path / "inventory.json"),
        "lookback_days": 14,
        "finding_batch_size": 5,
    }


def test_frozen_inventory_uses_current_observations_and_hides_source_ids(tmp_path):
    old = record(1)
    live = record(2)
    frame = inventory([old, live])
    frame["latest_runs"].append(
        old["run"]
        | {
            "status": "FAILED",
            "event_id": None,
            "updated_at": "2026-12-01T00:00:00Z",
        }
    )
    config = config_for(tmp_path)
    Path(config["input"]).write_text(encode(frame))
    source = LaminarFindingSource(config, {})
    snapshot = source.collect()
    assert snapshot["finding_count"] == 1
    catalog = source.read("catalog", "", 0, "", "")
    (item,) = catalog["findings"]
    assert item["ref"] == "f1"
    assert len(item["finding_id"]) == 64
    assert live["event"]["id"] not in encode(catalog)
    assert live["event"]["trace_id"] not in encode(catalog)
    assert "Failure hidden" in source.read("finding", "f1", 0, "", "")["content"]
    assert source.client is None


def test_frozen_catalog_pages_findings_without_live_reads(tmp_path):
    config = config_for(tmp_path)
    Path(config["input"]).write_text(
        encode(inventory([record(i) for i in range(1, 21)]))
    )
    source = LaminarFindingSource(config, {})

    assert source.collect()["finding_count"] == 20
    first = source.read("catalog", "", 0, "", "")
    second = source.read("catalog", "", first["next_offset"], "", "")
    last = source.read("catalog", "", second["next_offset"], "", "")

    assert [len(page["findings"]) for page in (first, second, last)] == [8, 8, 4]
    assert last["next_offset"] is None
    assert [
        card["ref"] for page in (first, second, last) for card in page["findings"]
    ] == [f"f{i}" for i in range(1, 21)]
    assert source.client is None


def test_source_freshness_uses_laminar_without_local_state(tmp_path):
    config = config_for(tmp_path)
    source = LaminarFindingSource(config, {})
    observed = record(1)
    calls = []

    class Client:
        def query(self, sql):
            calls.append(sql)
            return [observed["run"]]

    source.client = Client()
    assert source.is_current(observed)
    source.client.query = lambda _: [
        observed["run"]
        | {"event_id": None, "status": "FAILED", "updated_at": "2026-12-01T00:00:00Z"}
    ]
    assert not source.is_current(observed)
    assert "updated_at >=" in calls[0]
    assert not list(tmp_path.iterdir())


def test_tied_progress_does_not_replace_completed_event():
    row = record()["run"]
    progress = row | {"status": "PROCESSING", "event_id": None}
    assert (
        latest_events([row, progress])
        == latest_events([progress, row])
        == {row["trace_id"]: row["event_id"]}
    )


def test_terminal_only_inherits_approved_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("LMNR_PROJECT_API_KEY", "laminar-private")
    monkeypatch.setenv("LITELLM_API_KEY", "llm-private")
    monkeypatch.setenv("SESSION_API_KEY", "session-private")
    monkeypatch.setenv("GH_TOKEN", "broad-old-token")
    with terminal_environment(tmp_path, "dedicated-token"):
        assert os.environ["GH_TOKEN"] == "dedicated-token"
        assert os.environ["GH_CONFIG_DIR"] == str(tmp_path / "gh-config")
        assert "LMNR_PROJECT_API_KEY" not in os.environ
        assert "LITELLM_API_KEY" not in os.environ
        assert "SESSION_API_KEY" not in os.environ
    with terminal_environment(tmp_path, None):
        assert "GH_TOKEN" not in os.environ
    assert os.environ["GH_TOKEN"] == "broad-old-token"


def test_scope_and_configuration_are_injected(tmp_path):
    config = config_for(tmp_path)
    source = LaminarFindingSource(config, {})
    first = settings_for(config, source, False, 2)
    second = settings_for(copy.deepcopy(config), source, False, 2)
    assert first["scope"] == second["scope"]
    assert first["repositories"] == ["Example/backlog", "Example/other"]
    assert first["finding_batch_size"] == 5
    assert first["max_representatives_per_topic"] == 2
    assert source.options.lookback_days == 14
    isolated = settings_for(
        config | {"summary_namespace": "validation"}, source, False, 2
    )
    assert isolated["scope"] != first["scope"]


def test_saved_openhands_profile_is_still_supported(monkeypatch):
    pytest.importorskip("openhands.sdk")
    import agent_runtime

    monkeypatch.setenv("AGENT_SERVER_URL", "http://localhost:3001")
    calls = []

    def native_request(origin, path, *, expose_secrets=False):
        calls.append((path, expose_secrets))
        if path == "/api/agent-profiles/qa":
            return b'{"profile":{"agent_kind":"openhands","llm_profile_ref":"quality"}}'
        return b'{"config":{"model":"openai/gpt-4o-mini","api_key":"qa-model-private"}}'

    monkeypatch.setattr(agent_runtime, "native_request", native_request)
    llm = model_config({"triage_agent_profile": "qa"}, {}, {})
    assert llm["model"] == "openai/gpt-4o-mini"
    assert calls == [("/api/agent-profiles/qa", False), ("/api/profiles/quality", True)]


def test_mint_scopes_installation_token_to_configured_repositories(monkeypatch):
    from sources import _request_installation_token

    class Response:
        def __enter__(self):
            from io import StringIO

            return StringIO('{"token":"ghs_ephemeral"}')

        def __exit__(self, *exc):
            pass

    class Opener:
        def open(self, request, timeout):
            import json

            assert (
                request.full_url
                == "https://api.github.com/app/installations/42/access_tokens"
            )
            assert request.get_header("Authorization") == "Bearer signed"
            body = json.loads(request.data)
            assert body["repositories"] == ["source", "backlog"]
            assert body["permissions"]["issues"] == "write"
            return Response()

    monkeypatch.setattr("sources.urllib.request.build_opener", lambda *_: Opener())
    assert (
        _request_installation_token(
            "42", "signed", ["Example/source", "Example/backlog"]
        )
        == "ghs_ephemeral"
    )
