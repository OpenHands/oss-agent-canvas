import pytest

import backlog
import topic_issue
from test_topic_issue import GitHub
from common import read_json
from tracked_work import matching


def test_topic_publish_labels_privacy_and_identity(tmp_path, monkeypatch):
    config = {"repository": "Example/source", "project_id": "p", "signal_id": "s"}
    context = {
        "state_dir": str(tmp_path),
        "inventory_path": "inventory.json",
        "records_path": "records.json",
        "triage_issue": {"url": "https://github.com/Example/source/issues/9"},
        "triage_evidence_dir": "weekly",
    }
    topic = {
        "id": "a" * 20,
        "title": "Verify submitted comments",
        "priority": 1,
        "reason": "Multiple confirmed examples affect maintainers.",
        "representative_event_ids": ["private-finding"],
        "brief": {
            "problem": "A blank comment can count as submitted.",
            "example": "A review completed with an empty message.",
            "prevention": "Verify the saved comment before reporting success.",
            "validation": "Exercise one empty and one populated submission.",
            "submission": [
                {"heading": "Steps to reproduce", "text": "Submit an empty comment."}
            ],
            "labels": ["Bug"],
        },
    }
    github = GitHub()
    monkeypatch.setattr(topic_issue, "command", github)
    for _ in range(2):
        assert backlog.publish(
            config, context, topic, None, tmp_path / "output", {"bug": "bug"}
        ).endswith("/1")
    assert len(github.issues) == 1
    row = github.issues[0]
    assert row["labels"] == [
        "automation-improvement",
        backlog.TOPIC,
        backlog.READY,
        "priority:P1",
        "bug",
    ]
    assert "### Steps to reproduce\n\nSubmit an empty comment." in row["body"]
    item = {"kind": "issue", "body": row["body"], "url": row["html_url"]}
    assert backlog.identity(item, backlog.namespace(config, tmp_path)) == topic["id"]
    assert matching(topic | {"id": "b" * 20}, [item]) == [item["url"]]
    assert not topic_issue.public_issue_errors(row["body"])
    assert "private-finding" not in row["body"]
    ref = backlog.REFERENCE.search(row["body"])[1]
    assert (
        read_json(
            backlog.evidence_root(tmp_path, config["repository"], topic["id"]) / ref
        )["topic"]
        == topic
    )
    topic["brief"]["example"] = "In PrivateOrg/private-repo the comment was empty."
    with pytest.raises(ValueError, match="public text"):
        backlog.safe_brief(topic)
    assert len(github.issues) == 1
