import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from test_support import arguments
from budget import RunBudget
from common import read_artifact, read_json, write_json
from test_support import install_sdk
from test_triage import topic
from test_weekly import inventory, record
import topic_issue
import triage
import triage_agent


@pytest.mark.parametrize("status", ["finished", "error"])
def test_triage_agent_reads_the_issue_and_private_preparation_before_ranking(
    tmp_path, monkeypatch, capsys, status
):
    rows = [record(1), record(2, automation=2)]
    rows[0]["event"]["payload"] = json.dumps(
        {"summary": "PRIVATE ORIGINAL OBSERVATION", "signature": "example"}
    )
    frame = tmp_path / "inventory.json"
    write_json(frame, inventory(rows))
    output = tmp_path / "run" / "triage"
    output.mkdir(parents=True)
    monkeypatch.setattr(
        topic_issue, "command", lambda *a: pytest.fail("Rank must not write to GitHub")
    )
    monkeypatch.delenv("LMNR_PROJECT_API_KEY", raising=False)

    def execute(workspace):
        root = output / "triage-agent"
        context = root / "context.json"
        triage_agent.evidence(context, "read_issue", {"section": "all", "offset": 0})
        brief = json.loads(capsys.readouterr().out)
        assert "Prepared 2 findings across 2 automations" in brief["content"]
        assert "PRIVATE ORIGINAL OBSERVATION" not in brief["content"]
        reference = re.search(r"catalog `([^`]+)`", brief["content"])[1]
        triage_agent.evidence(
            context, "read_issue_artifact", {"reference": reference, "offset": 0}
        )
        index = json.loads(json.loads(capsys.readouterr().out)["content"])
        reference = next(
            row["reference"] for row in index if row["name"] == "signal-records.json"
        )
        snapshot = read_json(context)
        assert (
            Path(snapshot["signal_records_path"])
            == Path(snapshot["issue_evidence_dir"]) / reference
        )
        triage_agent.evidence(
            context, "read_issue_artifact", {"reference": reference, "offset": 0}
        )
        data = json.loads(capsys.readouterr().out)
        assert "PRIVATE ORIGINAL OBSERVATION" in data["content"]
        (root / "result.json").write_text(
            json.dumps(
                {
                    "topics": [topic("e1", "one-issue", 1)],
                    "recurrences": [],
                    "no_action_reason": "",
                }
            )
        )
        check = subprocess.run(
            [
                sys.executable,
                triage_agent.__file__,
                "validate",
                "--context",
                str(context),
            ],
            text=True,
            capture_output=True,
        )
        assert check.returncode == 0, check.stderr
        assert check.stdout.strip() == "Valid triage result"
        captured["instance"].state.execution_status.value = status

    captured = install_sdk(monkeypatch, execute)
    args = arguments(
        output,
        model="openai/gpt-6-luna",
        repository="Example/source",
        checkout=str(tmp_path),
        state_dir=str(tmp_path / "state"),
        triage_week="2026-W44",
        run_id="run",
        repositories={},
        work_scope={},
        isolated_validation=False,
        topic_namespace="shared",
        inventory_path=str(frame),
        evidence_location="Authenticated worker",
    )
    args.budget = RunBudget({"max_inference_cost_usd": 2, "max_run_seconds": 60})
    if status == "error":
        with pytest.raises(ValueError, match="did not finish"):
            triage.triage(args, rows, [])
        assert not (output / "triage-result.json").exists()
    else:
        plan = triage.triage(args, rows, [])
        assert plan["updates"][0]["topic"]["priority"] == 1
        assert "Private ranking receipt" in plan["brief_body"]
        assert "PRIVATE ORIGINAL OBSERVATION" not in plan["brief_body"]
        assert (
            plan["records_path"]
            == read_json(output / "triage-agent" / "context.json")[
                "signal_records_path"
            ]
        )
    assert args.budget.cost == 0.12
    assert captured["llm"]["model"] == "openai/gpt-6-luna"
    assert captured["instance"].max_budget_per_run == 2
    assert captured["conversation"]["max_iteration_per_run"] == 40
    assert "Start with the private brief" in captured["prompt"]
    assert (
        "Return recurrence decisions even if all findings are already tracked"
        in captured["prompt"]
    )
    assert captured["closed"]
    measurement = json.loads((output / "triage-agent/measurement.json").read_text())
    assert measurement["role"] == "triage"
    context = read_json(output / "triage-agent" / "context.json")
    assert "Prepared 2 findings across 2 automations" in context["issue"]["body"]
    assert not list(output.rglob("signal-records.json"))


def test_private_catalog_is_complete_paged_and_scoped(tmp_path):
    root = tmp_path / "private"
    content = "Observation. " * 2200
    catalog, _ = triage_agent.archive(
        root, {"trace.json": {"content": content, "api_key": "private-key"}}
    )
    reference = json.loads(read_artifact(root, catalog))[0]["reference"]
    context = {"issue_evidence_dir": str(root)}
    data, offset = "", 0
    while offset is not None:
        page = triage_agent.read_preparation(
            context, "read_issue_artifact", {"reference": reference, "offset": offset}
        )
        data += page["content"]
        offset = page["next_offset"]
    assert json.loads(data) == {"content": content, "api_key": "[REDACTED]"}
    with pytest.raises(ValueError, match="reference"):
        read_artifact(root, "../foreign.json")
    with pytest.raises(ValueError, match="modified"):
        (root / reference).write_text("{}")
        read_artifact(root, reference)


def test_raw_triage_reads_reject_other_automations_before_contacting_laminar(tmp_path):
    context = tmp_path / "context.json"
    write_json(
        context,
        {
            "issue": {"number": 0, "url": None, "body": "preview"},
            "repository": "Example/source",
            "issue_evidence_dir": str(tmp_path),
            "automation_ids": ["approved"],
        },
    )
    with pytest.raises(ValueError, match="prepared inventory"):
        triage_agent.evidence(
            context, "search_runs", {"classification": "all", "offset": 0}, "foreign"
        )
