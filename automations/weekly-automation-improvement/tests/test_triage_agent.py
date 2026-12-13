import os

import pytest
from agent_runtime import ranking_environment
from common import read_artifact, register_secret, replace_json, write_artifact
from finding_source import LaminarFindingSource
from test_weekly import SIGNAL, inventory, record


def test_private_evidence_is_content_addressed_and_tamper_checked(tmp_path):
    sentinel = "fixture-secret-for-redaction"
    register_secret(sentinel)
    reference = write_artifact(tmp_path, "source.json", {"content": sentinel})[
        "reference"
    ]
    assert sentinel not in read_artifact(tmp_path, reference)
    assert "[REDACTED]" in read_artifact(tmp_path, reference)
    (tmp_path / reference).write_text("modified")
    with pytest.raises(ValueError, match="modified"):
        read_artifact(tmp_path, reference)


def test_ranking_environment_does_not_export_laminar_and_github_credentials(
    monkeypatch,
):
    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.setenv("LMNR_PROJECT_API_KEY", "test-laminar")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://telemetry.example.test")
    with ranking_environment():
        assert "GH_TOKEN" not in os.environ
        assert "LMNR_PROJECT_API_KEY" not in os.environ
        assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in os.environ
    assert os.environ["GH_TOKEN"] == "test-token"


def test_frozen_finding_reader_reuses_snapshot_and_reports_foreign_references(tmp_path):
    path = tmp_path / "input.json"
    frozen = inventory([record()])
    replace_json(path, frozen)
    source = LaminarFindingSource(
        {
            "input": str(path),
            "project_id": frozen["project_id"],
            "signal_id": SIGNAL,
            "laminar_base_url": "https://example.test",
        },
        {},
    )
    (finding,) = source.collect()["findings"]
    reader = source.reader({"f1": finding}, tmp_path / "reads")
    assert "Failure hidden" in reader.read("finding", "f1", 0)["content"]
    assert source.client is None
    with pytest.raises(KeyError):
        reader.read("finding", "f2", 0)
