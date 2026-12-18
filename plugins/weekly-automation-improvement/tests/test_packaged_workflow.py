import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_weekly import CONFIG, SINCE, UNTIL, definition
from discovery_workflow import run

PLUGIN = Path(__file__).parents[1]
OUTCOME = {
    "url": "https://work.example/topics/1",
    "summary": "Stale PR check.",
}


def test_packaged_frozen_preview_finishes_without_credentials(tmp_path):
    package = shutil.copytree(
        PLUGIN,
        tmp_path / "plugin source",
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", "tests"),
    )
    manifest = json.loads((package / ".plugin/plugin.json").read_text())["automation"]
    for alias in (".claude-plugin", ".codex-plugin"):
        assert (package / alias / "plugin.json").samefile(
            package / ".plugin/plugin.json"
        )
    entrypoint = manifest["entrypoint"]
    assert (package / entrypoint["setup_script"]).is_file()
    metadata = tmp_path / "run work" / ".automation"
    bin_directory = metadata / ".venv/bin"
    bin_directory.mkdir(parents=True)
    (bin_directory / "python").symlink_to(sys.executable)
    config = metadata / "config.json"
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
    config.write_text(json.dumps(CONFIG | {"input": str(inventory)}))
    process = subprocess.run(
        entrypoint["command"].split(),
        cwd=package / entrypoint["working_dir"],
        env={"AUTOMATION_CONFIG_PATH": str(config)},
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    report = json.loads(process.stdout)
    assert report["preview"] and report["status"] == "completed"
    assert report["finding_count"] == 0 and report["weekly_report"] is None


def test_direct_entrypoint_requires_explicit_config():
    process = subprocess.run(
        [sys.executable, str(PLUGIN / "scripts/discovery_workflow.py")],
        env={},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert process.returncode == 2 and "--config" in process.stderr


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
        assert settings["max_representatives_per_topic"] == 2
        return result

    output = run(
        {"dry_run": preview, "max_representatives_per_topic": 2},
        source=source,
        planner=planner,
        destination=destination,
    )

    destination.prepare.assert_called_once_with(preview)
    assert output["status"] == "completed" and output["preview"] == preview
    if preview:
        destination.publish.assert_not_called()
    else:
        _, published_batch, published_result = destination.publish.call_args.args
        assert published_batch is snapshot and published_result == result
        assert output["weekly_report"] == destination.publish.return_value
