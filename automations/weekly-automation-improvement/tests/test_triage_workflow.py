import datetime as dt
from pathlib import Path

import pytest
from budget import RunBudget
from common import replace_json
from discovery import run_discovery
from discovery_store import DAY
from finding_source import LaminarFindingSource
from test_topic_issue import GitHub
from test_tracked_work import issue
from test_triage import disposition, finding, plan, recurrence, topic
from test_weekly import SIGNAL, inventory, record
from work_destination import GitHubWorkDestination

NOW = dt.datetime(2026, 12, 13, tzinfo=dt.UTC).timestamp()


@pytest.fixture
def discovery(tmp_path):
    github = GitHub()
    config = {
        "repository": "Example/source",
        "project_id": "00000000-0000-0000-0000-000000000001",
        "signal_id": SIGNAL,
        "laminar_base_url": "https://example.test",
        "input": str(tmp_path / "input.json"),
        "publication_retry_seconds": 0,
    }
    calls = []

    def rank(
        config,
        credentials,
        context,
        findings,
        work,
        source,
        destination,
        output,
        schema,
        budget,
    ):
        calls.append(list(findings.values()))
        budget.record(0.25)
        return plan(topic(*findings))

    def run(
        rows=(),
        *,
        override=None,
        ranker=rank,
        now=NOW,
        frame=None,
        dry_run=False,
        limit=1,
        retry=None,
    ):
        output = tmp_path / f"run-{len(list(tmp_path.glob('run-*')))}"
        output.mkdir()
        effective = config | (override or {})
        replace_json(Path(config["input"]), frame or inventory(rows))
        return run_discovery(
            effective,
            tmp_path,
            output,
            LaminarFindingSource(effective, {}),
            GitHubWorkDestination(effective, tmp_path, output, request=github),
            {},
            RunBudget(effective),
            dry_run=dry_run,
            limit=limit,
            ranker=ranker,
            now=now,
            retry=retry,
        )

    return github, run, calls


def topic_issues(github):
    return [
        row
        for row in github.issues
        if row["body"].startswith("<!-- automation-improvement-backlog:")
    ]


def test_all_topic_members_settle_with_one_representative_and_replay_is_idle(discovery):
    github, run, calls = discovery
    rows = [record(n) for n in range(1, 6)]
    result = run(rows)
    assert result["status"] == "published"
    assert result["finding_counts"] == {"handled": 5}
    assert len(result["topics"][0]["topic"]["representative_event_ids"]) == 1
    assert len(github.issues) == 3 and len(topic_issues(github)) == 1
    assert "priority:P2" in topic_issues(github)[0]["labels"]
    summary, topic_issue, epic = github.issues
    assert (
        summary["html_url"] in topic_issue["body"]
        and summary["html_url"] in epic["body"]
    )
    assert "api.github.com" not in topic_issue["body"] + epic["body"]
    writes = len(github.calls)
    assert run(rows, now=NOW + 1)["status"] == "no_unhandled_findings"
    assert len(calls) == 1 and len(github.calls) == writes


def test_declined_findings_do_not_publish_or_reappear(discovery):
    github, run, calls = discovery

    def decline(config, credentials, context, findings, *args):
        calls.append(list(findings))
        return plan(dispositions=[disposition(*findings)])

    rows = [record(n) for n in range(1, 6)]
    assert run(rows, ranker=decline)["status"] == "no_action"
    assert run(rows, ranker=decline, now=NOW + 8 * DAY)["finding_counts"] == {
        "declined": 5
    }
    assert len(calls) == 1 and not github.issues


@pytest.mark.parametrize("condition,expected", [("next_week", 2), ("new_evidence", 1)])
def test_deferrals_wait_for_condition(discovery, condition, expected):
    github, run, calls = discovery

    def defer(config, credentials, context, findings, *args):
        calls.append(list(findings))
        return plan(
            dispositions=[
                disposition(*findings, status="deferred", reconsider=condition)
            ]
        )

    rows = [record(1)]
    assert run(rows, ranker=defer)["finding_counts"] == {"deferred": 1}
    run(rows, ranker=defer, now=NOW + DAY)
    run(rows, ranker=defer, now=NOW + 8 * DAY)
    assert len(calls) == expected
    run([*rows, record(2)], ranker=defer, now=NOW + 9 * DAY)
    assert calls[-1] == ["f1", "f2"]
    assert run(rows, ranker=defer, now=NOW + 55 * DAY)["finding_counts"] == {
        "expired": 2
    }
    assert not github.issues


def test_fresh_work_progresses_while_missing_labels_exhaust_retries(discovery):
    github, run, calls = discovery
    github.drop_topic_labels = True
    first = run([record(1)], override={"publication_attempts": 2})
    decision = first["topics"][0]["topic"]["id"]
    assert first["topics"][0]["status"] == "pending"
    github.drop_topic_labels = False

    def rank_distinct(config, credentials, context, findings, *args):
        calls.append(list(findings.values()))
        return plan(topic(*findings) | {"title": "Recover interrupted issue updates"})

    second = run(
        [record(1), record(2)],
        override={"publication_attempts": 2},
        now=NOW + 1,
        ranker=rank_distinct,
    )
    assert [row["status"] for row in second["topics"]] == [
        "needs_attention",
        "published",
    ]
    assert len(calls) == 2 and len(topic_issues(github)) == 2
    topic_issues(github)[0]["labels"] = topic_issues(github)[1]["labels"][:]
    repaired = run([record(1), record(2)], retry=decision, now=NOW + 2)
    assert repaired["status"] == "published"
    assert repaired["finding_counts"] == {"handled": 2}
    assert len(calls) == 2 and len(topic_issues(github)) == 2


def test_lost_create_stays_in_doubt_then_recovers_unlabeled_without_repost(discovery):
    github, run, calls = discovery
    github.lose_topic_response = True
    github.drop_topic_labels = True
    failed = run([record(1)])
    assert failed["topics"][0]["status"] == "pending"
    row = topic_issues(github)[0]
    github.hidden_issues.add(row["number"])
    assert run([record(1)], now=NOW + 1)["topics"][0]["status"] == "pending"
    assert len(topic_issues(github)) == 1
    github.hidden_issues.clear()
    row["labels"] = [
        "automation-improvement",
        "improvement-topic",
        "improvement-ready",
        "priority:P2",
    ]
    assert run([record(1)], now=NOW + 2)["status"] == "published"
    assert len(topic_issues(github)) == len(calls) == 1
    assert any("state=all&since=" in " ".join(call) for call in github.calls)
    assert not any(
        "state=all&since=" in " ".join(call) and "labels=" in " ".join(call)
        for call in github.calls
    )


def test_same_title_creates_distinct_topic_and_explicit_recurrence_preserves_human_edits(
    discovery,
):
    github, run, calls = discovery
    first = run([record(1)])
    row = topic_issues(github)[0]
    assert first["status"] == "published"
    row["state"] = "closed"
    second = run([record(1), record(2)], now=NOW + 1)
    assert second["status"] == "published" and len(topic_issues(github)) == 2
    latest = topic_issues(github)[1]
    latest["body"] += "\nHuman note."
    latest["labels"].remove("priority:P2")
    latest["labels"].append("priority:P0")

    def recur(config, credentials, context, findings, work, *args):
        reference = next(
            ref
            for ref, item in work.items()
            if item["target"]["url"] == latest["html_url"]
        )
        return plan(recurrences=[recurrence(*findings, work_refs=[reference])])

    result = run([record(3)], ranker=recur, now=NOW + 2)
    assert result["status"] == "published"
    assert (
        len(github.comments) == 1
        and latest["html_url"] in github.comments[0]["html_url"]
    )
    assert "Human note." in latest["body"] and "priority:P0" in latest["labels"]
    assert len(result["topics"][0]["receipts"]) == 2


def test_partial_recurrence_reconciles_only_missing_effects(discovery):
    github, run, _ = discovery
    github.issues = [issue(1), issue(2)]

    def recur(config, credentials, context, findings, work, *args):
        github.lose_comment_response = True
        return plan(recurrences=[recurrence(*findings, work_refs=list(work))])

    first = run([record(1)], ranker=recur)
    assert first["status"] == "triage_incomplete" and len(github.comments) == 1
    second = run([record(1)], now=NOW + 1)
    assert second["status"] == "published" and len(github.comments) == 2
    assert len(second["topics"][0]["receipts"]) == 2


def test_summary_failure_does_not_block_topic_and_index_recovers(
    discovery, monkeypatch
):
    github, run, calls = discovery
    original = GitHubWorkDestination.summarize

    def fail(*args):
        raise TimeoutError("Summary unavailable")

    monkeypatch.setattr(GitHubWorkDestination, "summarize", fail)
    first = run([record(1)])
    assert (
        first["topics"][0]["status"] == "published" and len(topic_issues(github)) == 1
    )
    assert first["status"] == "triage_incomplete"
    monkeypatch.setattr(GitHubWorkDestination, "summarize", original)
    second = run([record(1)], now=NOW + 1)
    assert second["epic"]["status"] == "refreshed"
    assert len(calls) == 1 and len(github.issues) == 3


@pytest.mark.parametrize("status", ["FAILED", "COMPLETED", "PROCESSING"])
def test_failed_or_newer_reanalysis_prevents_stale_publication_and_replay(
    discovery, status
):
    github, run, calls = discovery
    github.drop_topic_labels = True
    old = record(1)
    assert run([old])["topics"][0]["status"] == "pending"
    frame = inventory([])
    frame["latest_runs"] = [
        old["run"]
        | {"status": status, "event_id": None, "updated_at": "2026-12-01T00:00:00Z"}
    ]
    second = run(frame=frame, now=NOW + 1)
    assert second["topics"][0]["status"] == "needs_attention"
    assert run([old], now=NOW + 2)["finding_counts"] == {"superseded": 1}
    assert len(calls) == 1


def test_tied_progress_does_not_supersede_completed_finding(discovery):
    github, run, _ = discovery
    row = record(1)
    frame = inventory([row])
    frame["latest_runs"].insert(
        0, row["run"] | {"status": "PROCESSING", "event_id": None}
    )
    assert run(frame=frame)["finding_counts"] == {"handled": 1}


def test_dry_run_changes_no_canonical_state_and_honors_batch_and_representative_limits(
    discovery,
):
    github, run, calls = discovery
    rows = [record(n) for n in range(1, 5)]
    preview = run(rows, override={"finding_batch_size": 2}, dry_run=True, limit=2)
    assert preview["status"] == "preview"
    assert len(preview["topics"][0]["finding_ids"]) == 2
    assert not github.issues
    root = Path(preview["output"]).parent
    assert not list(root.glob("*.sqlite3"))
    assert run(rows)["finding_counts"] == {"handled": 4}


@pytest.mark.parametrize(
    "statuses,expected",
    [
        ({}, "no_unhandled_findings"),
        ({"FAILED": 2}, "collection_incomplete"),
        ({"PENDING": 1, "COMPLETED": 1}, "no_unhandled_findings"),
    ],
)
def test_signal_health_without_findings_never_lists_github(
    discovery, statuses, expected
):
    github, run, calls = discovery
    frame = inventory([])
    frame["signal_run_summary"] = {
        "attempts": sum(statuses.values()),
        "statuses": statuses,
    }
    assert run(frame=frame)["status"] == expected
    assert not github.calls and not calls


def test_source_and_destination_can_be_replaced_without_laminar_or_github(tmp_path):
    class Source:
        key = "test-source"

        def collect(self):
            return {"findings": [finding("opaque")], "health": {"status": "healthy"}}

        def current(self, findings, state_dir, *, dry_run):
            return {row["id"] for row in findings}

        def in_batch(self, finding):
            return True

    class Destination:
        key = "test-destination"

        def discover(self):
            return {}

        def effects(self, decision):
            return ["record"]

        def publish(self, effect, decision, context):
            return {"destination_receipt": decision["id"]}

        def summarize(self, batch, decisions, checkpoint):
            return {"batch_receipt": batch["id"]}

        def refresh_index(self, recent, latest):
            return {"status": "refreshed"}

    run = tmp_path / "opaque-run"
    run.mkdir()
    report = run_discovery(
        {},
        tmp_path,
        run,
        Source(),
        Destination(),
        {},
        RunBudget({}),
        ranker=lambda *args: plan(topic("f1")),
        now=NOW,
    )
    assert report["status"] == "published"
    assert report["finding_counts"] == {"handled": 1}
    assert report["topics"][0]["receipts"]["record"]["destination_receipt"]


def test_corrupt_saved_evidence_prevents_further_publication(discovery):
    github, run, calls = discovery
    github.drop_topic_labels = True
    failed = run([record(1)])
    output = Path(failed["output"])
    for artifact in (output.parent / "discovery-evidence").glob("*.json"):
        artifact.write_text("changed")
    before = len(topic_issues(github))
    retry = run([record(1)], now=NOW + 1)
    assert retry["topics"][0]["status"] == "needs_attention"
    assert "evidence" in retry["topics"][0]["error"]
    assert len(calls) == 1 and len(topic_issues(github)) == before


def test_collection_auth_failure_writes_report_without_destination_calls(
    discovery, monkeypatch
):
    github, run, calls = discovery

    def denied(self):
        raise ValueError("Laminar HTTP 401")

    monkeypatch.setattr(LaminarFindingSource, "collect", denied)
    report = run([record(1)], dry_run=True)
    assert report["status"] == "collection_incomplete"
    assert report["collection_errors"] == [{"error": "Laminar HTTP 401"}]
    assert (Path(report["output"]) / "triage-report.json").is_file()
    assert not calls and not github.calls
