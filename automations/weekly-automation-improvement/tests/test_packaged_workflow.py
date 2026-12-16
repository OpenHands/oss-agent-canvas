import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_weekly import CONFIG, SINCE, UNTIL, definition
from triage_workflow import run

PACKAGE = Path(__file__).parents[1] / "tarball"
OUTCOME = {
    "url": "https://github.com/Example/source/issues/1",
    "summary": "Stale PR check.",
}


def test_packaged_frozen_preview_finishes_without_credentials(tmp_path):
    package = shutil.copytree(
        PACKAGE, tmp_path / "package", ignore=shutil.ignore_patterns("__pycache__")
    )
    config = tmp_path / "config.json"
    config.write_text(json.dumps(CONFIG))
    inventory = tmp_path / "inventory.json"
    inventory.write_text(
        json.dumps(
            {
                "flow1_signal": definition(),
                "events": [],
                "window": {"since": SINCE, "until": UNTIL},
                "signal_run_summary": {"attempts": 0, "statuses": {}},
            }
        )
    )
    process = subprocess.run(
        [
            sys.executable,
            str(package / "triage_workflow.py"),
            "--config",
            str(config),
            "--input",
            str(inventory),
        ],
        cwd=package,
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    report = json.loads(process.stdout)
    assert report["preview"] and report["status"] == "completed"
    assert report["finding_count"] == 0 and report["weekly_report"] is None


@pytest.mark.parametrize("preview", [False, True])
def test_workflow_passes_source_snapshot_and_verified_outcome_to_destination(
    monkeypatch, preview
):
    snapshot = {
        "source": "fixture",
        "health": {"status": "healthy"},
        "finding_count": 1,
        "findings": [{"ref": "f1"}],
        "collection_errors": 0,
    }
    source = SimpleNamespace(key="fixture", collect=lambda: snapshot)
    result = {"status": "completed", "filed": [OUTCOME], "run_report": "Reviewed."}
    runner = Mock(return_value=result)
    report = Mock()
    report.return_value.publish.return_value = (
        "https://github.com/Example/source/issues/2#issuecomment-1"
    )
    monkeypatch.setattr("triage_workflow.run_agent", runner)
    monkeypatch.setattr("triage_workflow.WeeklyReport", report)
    monkeypatch.setenv("GH_TOKEN", "ghs_fixture_token")
    output = run(CONFIG, dry_run=preview, source=source)

    assert runner.call_args.args[4] is snapshot
    assert output["status"] == "completed" and output["preview"] == preview
    if preview:
        report.assert_not_called()
    else:
        report.return_value.publish.assert_called_once_with(snapshot, result)
        assert output["weekly_report"] == report.return_value.publish.return_value
