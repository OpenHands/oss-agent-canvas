import importlib.util
import json
import threading
import unittest
from copy import deepcopy
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

SCRIPT = (
    Path(__file__).resolve().parents[1] / "plugins/github-pr-metrics/scripts/main.py"
)
spec = importlib.util.spec_from_file_location("github_pr_metrics", SCRIPT)
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)

REPO = "OpenHands/OpenHands"
BOT = "all-hands-bot"
NOW = metrics.utc("2026-12-21T17:00:00Z")


def requested(when, event="review_requested"):
    return {"event": event, "created_at": when, "requested_reviewer": {"login": BOT}}


def review(when, head="head1", state="approved", body=""):
    return {
        "event": "reviewed",
        "submitted_at": when,
        "user": {"login": BOT},
        "commit_id": head,
        "state": state,
        "body": body,
    }


def pr(number, days_ago):
    merged = NOW - timedelta(days=days_ago)
    return {
        "id": 1000 + number,
        "number": number,
        "merged_at": merged.isoformat(),
        "created_at": (merged - timedelta(hours=number)).isoformat(),
    }


# These fakes stand in for remote APIs; no test sends outcomes to a live factory.
class RecordedFactory:
    def __init__(self):
        self.states = {}
        self.events = {}
        self.snapshots = {}
        self.fail_on = None

    def load(self, key):
        return deepcopy(self.states.get(key, {})), "version"

    def save(self, key, value, _condition):
        self.states[key] = deepcopy(value)

    def publish(self, values, *, dedupe_key=None, **metadata):
        if self.fail_on and dedupe_key == self.fail_on:
            raise OSError("transient write failure")
        if dedupe_key:
            for key, value in values.items():
                self.events.setdefault((key, dedupe_key), (value, metadata))
        else:
            self.snapshots.update(values)


class GitHubHistory:
    def __init__(self, prs=(), opened=()):
        self.prs = prs
        self.opened = opened
        self.since = None

    def merged(self, _repo, since, _now):
        self.since = since
        return self.prs

    def timeline(self, _repo, _number):
        return []

    def open_prs(self, _repo, _bot):
        return self.opened


class MetricsTests(unittest.TestCase):
    def test_queue_retries_transient_gateway_failure(self):
        class GraphQLHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.server.requests.append(body["variables"])
                if len(self.server.requests) == 1:
                    self.send_error(502)
                    return
                self.send_response(200)
                self.end_headers()
                page = {"nodes": [{"number": 17}], "pageInfo": {"hasNextPage": False}}
                self.wfile.write(
                    json.dumps(
                        {"data": {"repository": {"pullRequests": page}}}
                    ).encode()
                )

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), GraphQLHandler) as server:
            server.requests = []
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(
                    metrics, "GITHUB", f"http://127.0.0.1:{server.server_port}"
                ):
                    self.assertEqual(
                        list(metrics.GitHub("test-token").open_prs(REPO, BOT)),
                        [{"number": 17}],
                    )
                self.assertEqual(len(server.requests), 2)
                self.assertEqual(*server.requests)
            finally:
                server.shutdown()
                thread.join()

    def test_closed_prs_without_a_merge_and_old_merges_are_not_counted(self):
        class GitHubPages(metrics.GitHub):
            def pages(self, _path, **params):
                self.params = params
                yield pr(1, 1) | {"updated_at": NOW.isoformat(), "merged_at": None}
                yield pr(2, 31) | {"updated_at": NOW.isoformat()}
                yield pr(3, 2) | {"updated_at": (NOW - timedelta(hours=1)).isoformat()}
                yield pr(4, 2) | {"updated_at": (NOW - timedelta(hours=3)).isoformat()}
                raise AssertionError("should stop once the update cursor is crossed")

        github = GitHubPages("unused")
        results = list(github.merged(REPO, NOW - timedelta(hours=2), NOW))
        self.assertEqual([item["number"] for item in results], [3])
        self.assertEqual(
            github.params, {"state": "closed", "sort": "updated", "direction": "desc"}
        )

    def test_only_a_review_by_merge_time_counts_and_withdrawn_requests_do_not(self):
        first = "2026-12-21T10:00:00Z"
        withdrawn = "2026-12-21T10:20:00Z"
        renewed = "2026-12-21T11:00:00Z"
        merged = metrics.utc("2026-12-21T12:00:00Z")
        late = review("2026-12-21T13:00:00Z")
        self.assertEqual(
            metrics.review_metrics([late, requested(first)], BOT, merged),
            (False, None, False),
        )
        self.assertEqual(
            metrics.review_metrics(
                [
                    requested(first),
                    requested(withdrawn, "review_request_removed"),
                    review("2026-12-21T10:30:00Z"),
                    requested(renewed),
                    review("2026-12-21T11:05:00Z"),
                    late,
                ],
                BOT,
                merged,
            ),
            (True, 300, False),
        )

    def test_rework_requires_a_verdict_and_follow_up_review_on_a_different_head(self):
        change = review(
            "2026-12-21T10:00:00Z",
            state="commented",
            body="Review\n🔄 CHANGES REQUESTED",
        )
        same = review("2026-12-21T11:00:00Z")
        follow_up = review("2026-12-21T12:00:00Z", head="head2")
        self.assertEqual(
            metrics.review_metrics([change, same], BOT, NOW), (True, None, False)
        )
        self.assertEqual(
            metrics.review_metrics([follow_up, change, same], BOT, NOW),
            (True, None, True),
        )

    def test_resolver_attribution_needs_marker_author_and_same_repository(self):
        candidate = {
            "user": {"login": BOT},
            "head": {"repo": {"full_name": REPO}},
            "body": f"Fix issue\n\n{metrics.RESOLVER_MARKER}",
        }
        self.assertTrue(metrics.is_resolver_pr(candidate, REPO, BOT))
        self.assertFalse(
            metrics.is_resolver_pr(candidate | {"body": "No marker"}, REPO, BOT)
        )
        self.assertFalse(metrics.is_resolver_pr(candidate, REPO, "other-bot"))
        self.assertFalse(metrics.is_resolver_pr(candidate, "Other/fork", BOT))

    def test_failed_write_does_not_advance_cursor_and_replay_deduplicates(self):
        github = GitHubHistory([pr(1, 2), pr(2, 1)])
        factory = RecordedFactory()
        factory.fail_on = "github-pr:1002"
        with self.assertRaises(OSError):
            metrics.collect_merges(github, factory, REPO, BOT, BOT, NOW)
        self.assertEqual(factory.states, {})
        factory.fail_on = None
        ready, records = metrics.collect_merges(github, factory, REPO, BOT, BOT, NOW)
        self.assertTrue(ready)
        self.assertEqual(len(records), 2)
        self.assertEqual(len(factory.events), 4)
        value, metadata = factory.events[("prs_merged", "github-pr:1001")]
        self.assertEqual((value, metadata["effective_at"]), (1, pr(1, 2)["merged_at"]))
        metrics.collect_merges(
            github, factory, REPO, BOT, BOT, NOW + timedelta(hours=1)
        )
        self.assertEqual(github.since, NOW - metrics.OVERLAP)
        self.assertEqual(len(factory.events), 4)

    def test_partial_backfill_advances_records_without_publishing_partial_summary(self):
        github = GitHubHistory(
            [pr(i, 1) for i in range(1, metrics.MERGES_PER_REPO + 2)]
        )
        factory = RecordedFactory()
        metrics.collect(github, factory, [REPO], BOT, BOT, NOW)
        self.assertEqual(len(factory.events), 2 * metrics.MERGES_PER_REPO)
        self.assertNotIn("pr_delivery_summary", factory.snapshots)
        self.assertIn("pr_review_queue", factory.snapshots)
        metrics.collect(github, factory, [REPO], BOT, BOT, NOW + timedelta(hours=1))
        self.assertEqual(
            factory.snapshots["pr_delivery_summary"]["rows"][1][2],
            metrics.MERGES_PER_REPO + 1,
        )

    def test_summary_excludes_partial_day_and_uses_exact_median_and_denominator(self):
        records = [
            [(NOW - timedelta(days=days)).timestamp(), seconds, latency, covered]
            for days, seconds, latency, covered in [
                (0, 3600, None, False),
                (1, 7200, 1800, True),
                (2, 10800, None, False),
                (8, 100000, 3600, True),
            ]
        ]
        rows = metrics.delivery_summary(records, NOW)["rows"]
        self.assertEqual(rows[0][1:], [0.29, 2, 0.14])
        self.assertEqual(rows[1][1:], [2.5, 4, None])
        self.assertEqual(rows[2][1:], [0.75, 2, None])
        self.assertEqual(rows[3][1], {"v": 50.0, "f": "50.0% (2/4)"})

    def test_queue_links_prs_excludes_unrequested_drafts_and_shows_total(self):
        pr = {
            "number": 1,
            "title": "Draft",
            "url": "https://github.com/OpenHands/OpenHands/pull/1",
            "createdAt": "2026-12-20T16:00:00Z",
            "isDraft": True,
            "headRefOid": "head1",
            "commits": {
                "nodes": [{"commit": {"statusCheckRollup": {"state": "PENDING"}}}]
            },
            "reviews": {"nodes": []},
            "reviewRequests": {"nodes": []},
        }
        live = pr | {"isDraft": False}
        draft_requested = pr | {
            "reviewRequests": {"nodes": [{"requestedReviewer": {"login": BOT}}]}
        }
        github = GitHubHistory(
            opened=[pr, draft_requested] + [live] * metrics.MAX_QUEUE_ROWS
        )
        snapshot = metrics.review_queue(github, [REPO], BOT, NOW)
        self.assertEqual(snapshot["total_rows"], metrics.MAX_QUEUE_ROWS + 1)
        self.assertEqual(len(snapshot["rows"]), metrics.MAX_QUEUE_ROWS)
        self.assertEqual(snapshot["rows"][0][1]["href"], pr["url"])
        self.assertEqual(snapshot["rows"][0][2], "Awaiting bot review")
        self.assertEqual(snapshot["rows"][0][3]["f"], "1d 1h")
        self.assertEqual(snapshot["rows"][1][2], "CI pending or failing")
