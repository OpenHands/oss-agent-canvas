from urllib.parse import urlparse

import pytest

from github_report import END, START, ReportError, WeeklyReport, update_coverage

REPO = "Example/source"
BASE = f"https://github.com/{REPO}"
ISSUES = f"repos/{REPO}/issues"
SINCE = "2026-10-19T00:00:00Z"
EARLIER = "2026-10-20T00:00:00Z"
LATER = "2026-10-21T00:00:00Z"
SETTINGS = {
    "repository": REPO,
    "repositories": [REPO],
    "scope": "scope",
    "week": "2026-W43",
    "maintain_epic": True,
}
OUTCOMES = {
    "filed": [{"url": f"{BASE}/issues/1", "summary": "Evidence handling"}],
    "evidence": [
        {"url": f"{BASE}/issues/1#issuecomment-7", "summary": "Earlier evidence"}
    ],
}
NOTE = "Maintainer's note."


def snapshot(until, findings):
    return {
        "finding_count": findings,
        "health": {
            "window": {"since": SINCE, "until": until},
            "statuses": {"COMPLETED": findings},
        },
    }


class GitHubFixture:
    def __init__(self):
        self.issues = {
            1: {
                "number": 1,
                "title": "Evidence handling",
                "state": "open",
                "html_url": f"{BASE}/issues/1",
                "body": "Existing topic",
            }
        }
        self.comments = {}
        self.writes = []
        self.failure = None
        self.deny_readback = False

    def __call__(self, method, path, body=None, *, pages=False):
        target = urlparse(path).path
        if target == "search/issues":
            match = [
                row
                for row in self.issues.values()
                if row["title"] == "Automation improvement report"
            ]
            return {
                "total_count": len(match),
                "incomplete_results": False,
                "items": match,
            }
        if method != "GET":
            self.writes.append((method, target))
        if method == "POST" and target == ISSUES:
            number = len(self.issues) + 1
            self.issues[number] = body | {
                "number": number,
                "html_url": f"{BASE}/issues/{number}",
            }
            return self.issues[number]
        if target == ISSUES:
            return list(self.issues.values())
        if target == f"{ISSUES}/2/comments":
            if method == "POST":
                self.comments[9] = {
                    "id": 9,
                    "body": body,
                    "html_url": f"{BASE}/issues/2#issuecomment-9",
                }
                if self.failure == "create":
                    self.failure = None
                    raise ReportError("Lost create response")
                return self.comments[9]
            return list(self.comments.values())
        number = int(target.rsplit("/", 1)[-1])
        if target.startswith(ISSUES + "/comments/"):
            row = self.comments[number]
            if method == "GET" and self.deny_readback:
                raise ReportError("Unavailable readback")
            if method == "PATCH":
                failure, self.failure = self.failure, None
                if failure == "before":
                    row["body"] += f"\n{NOTE}\n"
                elif failure == "unreadable":
                    self.deny_readback = True
                else:
                    row["body"] = body
                if failure:
                    raise ReportError("Lost edit response")
            return row
        row = self.issues[number]
        if method == "PATCH":
            row["body"] = body
        return row


@pytest.mark.parametrize("failure", ["before", "after"])
def test_weekly_recovery_keeps_overlapping_windows_and_replay_is_a_noop(failure):
    github = GitHubFixture()
    report = WeeklyReport(github, SETTINGS)
    first, second = snapshot(EARLIER, 1), snapshot(LATER, 2)
    url = report.publish(first, OUTCOMES)
    if failure == "after":
        github.comments[9]["body"] += f"\n{NOTE}\n"
    github.failure = failure

    assert report.publish(second, {}) == url
    body = github.comments[9]["body"]
    assert f"| {SINCE} | {EARLIER} | 1 | 1 completed |" in body
    assert f"| {SINCE} | {LATER} | 2 | 2 completed |" in body
    assert body.count(START) == body.count(END) == 1
    assert f"{BASE}/issues/1#issuecomment-7" in body and NOTE in body
    assert github.writes.count(("PATCH", f"{ISSUES}/comments/9")) == (
        2 if failure == "before" else 1
    )

    github.writes.clear()
    assert report.publish(first, {}) == report.publish(second, {}) == url
    assert github.writes == [] and github.comments[9]["body"] == body


def test_unreadable_report_leaves_the_comment_and_dashboard_intact():
    github = GitHubFixture()
    report = WeeklyReport(github, SETTINGS)
    report.publish(snapshot(EARLIER, 1), OUTCOMES)
    saved = github.comments[9]["body"], github.issues[2]["body"]
    github.failure = "unreadable"
    github.writes.clear()

    with pytest.raises(ReportError, match="Unavailable readback"):
        report.publish(snapshot(LATER, 2), {})

    assert github.writes == [("PATCH", f"{ISSUES}/comments/9")]
    assert saved == (github.comments[9]["body"], github.issues[2]["body"])


def test_lost_create_response_uses_the_existing_comment_and_quiet_run_prunes_closed_work():
    github = GitHubFixture()
    report = WeeklyReport(github, SETTINGS)
    github.failure = "create"
    assert report.publish(snapshot(EARLIER, 1), OUTCOMES).endswith("issuecomment-9")
    assert github.writes.count(("POST", f"{ISSUES}/2/comments")) == 1
    github.issues[1]["state"] = "closed"

    report.publish(snapshot(LATER, 0), {})

    assert "No open topics." in github.issues[2]["body"]
    assert f"| {SINCE} | {LATER} | 0 | 0 |" in github.comments[9]["body"]


def test_dashboard_updates_keep_an_existing_report_marker_and_maintainer_note():
    github = GitHubFixture()
    report = WeeklyReport(github, SETTINGS)
    report.publish(snapshot(EARLIER, 1), OUTCOMES)
    original = f"## Open work\n\n{NOTE}\n\n{report.issue_marker}\n"
    github.issues[2]["body"] = original

    report.publish(snapshot(LATER, 0), {})
    saved = github.issues[2]["body"]
    assert saved.startswith(original)
    assert report.find_issue()["number"] == 2
    github.writes.clear()
    report.publish(snapshot(LATER, 0), {})
    assert not github.writes


def test_coverage_count_correction_changes_one_row():
    earlier = snapshot(EARLIER, 1)
    body = update_coverage("## 2026-W43\n", earlier)
    updated = update_coverage(body, snapshot(EARLIER, 2))
    assert updated == body.replace("| 1 | 1 completed |", "| 2 | 2 completed |")
