import copy

import pytest
from backlog import TOPIC
from discovery_contracts import NeedsAttention
from test_topic_issue import GitHub
from work_destination import GitHubWorkDestination


def issue(number, repository="Example/source", **changes):
    return {
        "id": number + 1000,
        "number": number,
        "html_url": f"https://github.com/{repository}/issues/{number}",
        "state": "open",
        "title": f"Investigation {number}",
        "body": "Existing investigation",
        "labels": [],
    } | changes


def destination(tmp_path, github, **config):
    config = {
        "repository": "Example/source",
        "project_id": "p",
        "signal_id": "s",
    } | config
    return GitHubWorkDestination(config, tmp_path, tmp_path / "run", request=github)


def test_discovery_uses_compact_cards_and_explicit_repository_scope(tmp_path):
    github = GitHub()
    github.issues = [
        issue(1, body="A searchable problem. " * 5000),
        issue(2, locked=True),
        issue(3, state="closed"),
        issue(4, "Example/other"),
        issue(5, body="<!-- automation-improvement-triage: example -->"),
    ]
    adapter = destination(tmp_path, github)
    (item,) = adapter.discover().values()
    assert len(item["card"]["excerpt"]) == 360
    assert "body" not in item["target"]
    assert len(adapter.detail(item["target"], 0)["content"]) == 6000
    assert not any("Example/other" in arg for call in github.calls for arg in call)


@pytest.mark.parametrize(
    "changes", [{"state": "closed"}, {"locked": True}, {"id": 1234}]
)
def test_recurrence_revalidates_current_identity_and_state(tmp_path, changes):
    github = GitHub()
    github.issues = [issue(1)]
    adapter = destination(tmp_path, github)
    (item,) = adapter.discover().values()
    github.issues[0].update(changes)
    with pytest.raises(NeedsAttention):
        adapter.publish(
            "comment:0", {"id": "decision", "targets": [item["target"]]}, {}
        )
    assert not github.comments


def test_isolated_scope_exposes_only_its_managed_topics(tmp_path):
    github = GitHub()
    adapter = destination(tmp_path, github, isolated_validation=True)
    github.issues = [
        issue(1),
        issue(
            2,
            labels=[TOPIC],
            body=f"<!-- automation-improvement-backlog: {adapter.scope}/{'a' * 20} -->",
        ),
    ]
    (item,) = adapter.discover().values()
    assert item["target"]["id"] == 1002


def test_work_reference_survives_serialization_without_model_url(tmp_path):
    github = GitHub()
    github.issues = [issue(1)]
    adapter = destination(tmp_path, github)
    (item,) = adapter.discover().values()
    target = copy.deepcopy(item["target"])
    target["url"] = "https://github.com/Other/unapproved/issues/1"
    with pytest.raises(NeedsAttention, match="outside"):
        adapter.detail(target, 0)


def test_foreign_managed_topic_is_a_read_only_duplicate_candidate(tmp_path):
    from hashlib import sha256

    github = GitHub()
    digest = sha256(b"example-finding").hexdigest()
    github.issues = [
        issue(
            1,
            body=f"<!-- automation-improvement-backlog: {'a' * 20}/{'b' * 20} -->\n"
            f"<!-- automation-improvement-finding: {digest} -->\nKnown previous work",
        )
    ]
    adapter = destination(tmp_path, github)
    (item,) = adapter.discover().values()
    assert item["card"]["can_comment"] is False
    assert item["finding_keys"] == [digest]
    assert "Known previous work" in adapter.detail(item["target"], 0)["content"]
    with pytest.raises(NeedsAttention):
        adapter.publish(
            "comment:0", {"id": "decision", "targets": [item["target"]]}, {}
        )
    assert not github.comments


def test_closed_improvement_is_read_only_and_preserves_old_evidence_links(tmp_path):
    from hashlib import sha256

    github = GitHub()
    event = "abcdef00-0000-0000-0000-000000000001"
    github.issues = [
        issue(
            1,
            state="closed",
            labels=["automation-improvement"],
            body=f"<!-- automation-improvement-topic: {'a' * 20} -->\n- Signal event `{event}` (private evidence).",
        )
    ]
    adapter = destination(tmp_path, github)
    (item,) = adapter.discover().values()
    assert item["card"]["state"] == "CLOSED" and item["card"]["can_comment"] is False
    assert item["finding_keys"] == [sha256(event.encode()).hexdigest()]
    assert "private evidence" in adapter.detail(item["target"], 0)["content"]
    with pytest.raises(NeedsAttention):
        adapter.publish(
            "comment:0", {"id": "decision", "targets": [item["target"]]}, {}
        )
