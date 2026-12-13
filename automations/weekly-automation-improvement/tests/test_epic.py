from backlog import TOPIC
from test_topic_issue import GitHub
from test_tracked_work import destination, issue


def test_index_reuses_catalog_and_prefers_direct_issue_readback(tmp_path):
    github = GitHub()
    adapter = destination(tmp_path, github)
    row = issue(
        1,
        labels=[TOPIC],
        body=f"<!-- automation-improvement-backlog: {adapter.scope}/{'a' * 20} -->",
    )
    github.issues = [row]
    assert len(adapter.discover()) == 1
    row["state"] = "closed"
    receipt = adapter.refresh_index([{"url": row["html_url"]}], None)
    epic = github.issues[-1]
    assert receipt["open_issues"] == 0
    assert row["html_url"] not in epic["body"]
    assert (
        sum("issues?state=open&per_page=100" in " ".join(call) for call in github.calls)
        == 1
    )


def test_index_uses_readback_for_new_topic_missing_from_listing(tmp_path):
    github = GitHub()
    adapter = destination(tmp_path, github)
    row = issue(
        1,
        labels=[TOPIC],
        body=f"<!-- automation-improvement-backlog: {adapter.scope}/{'a' * 20} -->",
    )
    github.issues = [row]
    github.hidden_issues.add(1)
    assert not adapter.discover()
    receipt = adapter.refresh_index([{"url": row["html_url"]}], None)
    assert receipt["open_issues"] == 1
    assert row["html_url"] in github.issues[-1]["body"]


def test_index_does_not_link_private_cross_repository_work(tmp_path):
    github = GitHub()
    adapter = destination(tmp_path, github, repositories={"Example/other": {}})
    row = issue(1, "Example/other")
    github.issues = [row]
    assert adapter.refresh_index([{"url": row["html_url"]}], None)["open_issues"] == 0
    assert row["html_url"] not in github.issues[-1]["body"]
