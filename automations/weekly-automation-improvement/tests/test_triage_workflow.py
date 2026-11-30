from pathlib import Path

import pytest

import backlog
import epic
import topic_issue
import tracked_work
import triage
import triage_agent
import triage_workflow
import workflow_runtime
from common import read_json, replace_json
from test_topic_issue import GitHub
from test_triage import recurrence, topic
from test_weekly import SIGNAL, inventory, record


@pytest.fixture
def discovery(tmp_path, monkeypatch):
    github = GitHub()
    for module in (backlog, topic_issue, epic, tracked_work):
        monkeypatch.setattr(module, "command", github)
    monkeypatch.setattr(
        triage_workflow,
        "github_pages",
        lambda endpoint: epic.github_pages(endpoint, github),
    )
    monkeypatch.setattr(workflow_runtime, "load_environment", lambda _: None)
    monkeypatch.setattr(triage_workflow, "github_auth", lambda _: None)
    monkeypatch.setattr(
        triage_workflow, "repository_catalog", lambda _: {"Example/source": {}}
    )
    config = {
        "repository": "Example/source",
        "checkout": str(tmp_path),
        "project_id": "00000000-0000-0000-0000-000000000001",
        "signal_id": SIGNAL,
        "input": str(tmp_path / "input.json"),
        "state_dir": str(tmp_path / "state"),
    }
    replace_json(Path(config["input"]), inventory([record(1)]))
    ranked = []

    def rank(args, context, records, schema):
        ranked.append((args.limit, records))
        args.budget.record(0.1)
        matches = [
            item["url"]
            for item in context["existing_work"]
            if backlog.TOPIC in item["labels"]
        ]
        plan = {
            "topics": [] if matches else [topic("e1")],
            "recurrences": [recurrence("e1", matches)] if matches else [],
            "no_action_reason": "",
        }
        return plan, {}, triage_agent.prepare_brief(args, context, records)

    monkeypatch.setattr(triage, "rank", rank)
    return config, github, ranked


def test_discovery_creates_verified_topic_summary_and_epic_and_records_recurrence(
    discovery,
    monkeypatch,
):
    config, github, ranked = discovery
    result = triage_workflow.run(config, limit=1)
    assert result["status"] == "published"
    weekly, issue, hub = github.issues
    assert result["topics"][0]["issue_url"] == issue["html_url"]
    assert result["epic"]["url"] == hub["html_url"]
    assert issue["html_url"] in weekly["body"] and issue["html_url"] in hub["body"]
    assert weekly["html_url"] in issue["body"] and weekly["html_url"] in hub["body"]
    assert hub["html_url"] in weekly["body"]
    assert "Repeated supported workflow defect" in issue["body"]
    assert "priority:P2" in issue["labels"]
    assert not topic_issue.public_issue_errors(issue["body"])
    assert len(ranked) == 1 and ranked[0][0] == 1
    old_ref = backlog.REFERENCE.findall(issue["body"])[0]
    issue["labels"].remove("priority:P2")
    issue["labels"].append("priority:P0")
    issue["body"] += "\n\nHuman note stays."
    replace_json(Path(config["input"]), inventory([record(1), record(2)]))
    update = triage_workflow.run(config)
    assert update["topics"][0]["status"] == "topic_updated"
    assert len(github.issues) == 4 and len(github.comments) == 1
    assert github.comments[0]["html_url"] in github.issues[-1]["body"]
    assert len(ranked) == 2 and "Human note stays." in issue["body"]
    assert "priority:P0" in issue["labels"] and "priority:P2" not in issue["labels"]
    new_ref = backlog.REFERENCE.findall(issue["body"])[0]
    assert old_ref != new_ref
    state_dir = Path(config["state_dir"])
    evidence = backlog.evidence_root(
        state_dir, config["repository"], update["topics"][0]["topic"]["id"]
    )
    assert read_json(evidence / new_ref)["previous_reference"] == old_ref
    assert (evidence / old_ref).is_file()
    monkeypatch.setattr(
        triage_workflow,
        "pin_revisions",
        lambda _: pytest.fail("No source revisions needed for an idle run"),
    )
    assert triage_workflow.run(config)["status"] == "no_unhandled_findings"
    assert len(github.issues) == 4 and len(github.comments) == 1 and len(ranked) == 2


@pytest.mark.parametrize("failure", ["lose_topic_response", "drop_topic_labels"])
def test_pending_publication_is_reconciled_without_reranking(
    discovery, failure, monkeypatch
):
    config, github, ranked = discovery
    setattr(github, failure, True)
    result = triage_workflow.run(config)
    assert result["status"] == "triage_incomplete"
    assert result["topics"][0]["status"] == "publication_pending"
    assert result["pending_events"] == 1
    state_path = Path(config["state_dir"]) / "state.json"
    state = read_json(state_path)
    assert not state["events"] and state["pending_publication"]
    assert len(github.issues) == 3
    monkeypatch.setattr(
        triage_workflow,
        "pin_revisions",
        lambda _: pytest.fail("No source revisions needed to resume publication"),
    )
    if failure == "drop_topic_labels":
        issue = github.issues[1]
        assert issue["labels"] == []
        still_pending = triage_workflow.run(config)
        assert still_pending["status"] == "triage_incomplete"
        assert len(github.issues) == 3 and len(ranked) == 1
        issue["labels"] = [
            "automation-improvement",
            "improvement-topic",
            "improvement-ready",
            "priority:P2",
        ]

    retry = triage_workflow.run(config)
    assert retry["status"] == "published"
    assert retry["budget"]["requests"] == 0
    assert retry["pending_events"] == 0
    assert len(github.issues) == 3 and len(ranked) == 1
    assert github.issues[1]["html_url"] in github.issues[0]["body"]
    assert read_json(state_path)["pending_publication"] == {}


def test_epic_failure_is_incomplete_and_retries_with_latest_summary(
    discovery, monkeypatch
):
    config, github, ranked = discovery
    with monkeypatch.context() as patch:
        patch.setattr(
            triage_workflow,
            "refresh_epic",
            lambda *args, **kwargs: {"status": "refresh_failed"},
        )
        result = triage_workflow.run(config)
    assert result["status"] == "triage_incomplete"
    assert result["pending_events"] == 0
    result = triage_workflow.run(config)
    weekly, issue, hub = github.issues
    assert result["status"] == "no_unhandled_findings"
    assert len(ranked) == 1 and result["epic"]["status"] == "refreshed"
    assert issue["html_url"] in hub["body"] and weekly["html_url"] in hub["body"]
    assert hub["html_url"] in weekly["body"]


def test_preview_with_legacy_settings_preserves_canonical_state(discovery):
    config, github, ranked = discovery
    config |= {"isolated_validation": True, "repair_agent_profile": "ignored/legacy"}
    result = triage_workflow.run(config, dry_run=True, limit=2)
    assert result["status"] == "preview" and len(result["topics"]) == 1
    assert ranked[0][0] == 2
    assert not github.issues and not github.comments and not github.labels
    assert not (Path(config["state_dir"]) / "state.json").exists()
    assert not (Path(config["state_dir"]) / "signal-history.sqlite3").exists()


def test_epic_includes_confirmed_issue_when_the_list_lags(discovery, monkeypatch):
    config, github, _ = discovery
    pages = epic.github_pages

    def stale(endpoint, *args):
        rows = pages(endpoint, *args)
        if "state=open" in endpoint:
            return [row for row in rows if backlog.TOPIC not in row["labels"]]
        return rows

    monkeypatch.setattr(epic, "github_pages", stale)
    report = triage_workflow.run(config)
    assert report["status"] == "published"
    assert report["epic"]["open_issues"] == 1
    assert github.issues[1]["html_url"] in github.issues[2]["body"]


def test_epic_uses_current_issue_state_over_the_list(discovery, monkeypatch):
    config, github, _ = discovery
    result = triage_workflow.run(config)
    assert result["epic"]["open_issues"] == 1
    _, issue, hub = github.issues
    stale = issue | {"state": "open"}
    issue["state"] = "closed"
    pages = epic.github_pages

    def listings(endpoint, *args):
        rows = pages(endpoint, *args)
        return [*rows, stale] if "state=open" in endpoint else rows

    monkeypatch.setattr(epic, "github_pages", listings)
    replay = triage_workflow.run(config)
    assert replay["status"] == "no_unhandled_findings"
    assert replay["epic"]["open_issues"] == 0
    assert issue["html_url"] not in hub["body"]
