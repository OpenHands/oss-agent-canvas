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
    "url": "https://work.example/topics/1",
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
def test_workflow_accepts_an_independent_source_planner_and_destination(preview):
    snapshot = {
        "source": "combined fixture",
        "health": {"status": "healthy"},
        "finding_count": 2,
        "findings": [{"ref": "f1"}, {"ref": "f2"}],
        "collection_errors": 0,
    }
    source = SimpleNamespace(
        key="combined fixture",
        collect=lambda: snapshot,
        current=Mock(return_value={"f2": True}),
    )
    result = {"status": "completed", "filed": [OUTCOME], "run_report": "Reviewed."}
    destination = SimpleNamespace(
        key="work.example/project",
        prepare=Mock(),
        publish=Mock(return_value="https://work.example/reports/1"),
    )

    def planner(
        config, credentials, actual_source, actual_destination, settings, batch, *_
    ):
        assert actual_source is source and actual_destination is destination
        assert actual_source.current(["f2"]) == {"f2": True}
        assert batch is snapshot and settings["preview"] == preview
        return result

    output = run(
        {}, dry_run=preview, source=source, planner=planner, destination=destination
    )

    destination.prepare.assert_called_once_with(preview)
    assert output["status"] == "completed" and output["preview"] == preview
    if preview:
        destination.publish.assert_not_called()
    else:
        _, published_batch, published_result = destination.publish.call_args.args
        assert published_batch is snapshot and published_result == result
        assert output["weekly_report"] == destination.publish.return_value
