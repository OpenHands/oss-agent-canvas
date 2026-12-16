import pytest

from weekly_coverage import END, HEADING, START, update_coverage

SINCE = "2026-10-19T00:00:00Z"
EARLIER = "2026-10-20T00:00:00Z"
LATER = "2026-10-21T00:00:00Z"
HISTORY = (
    "### Filed\n- [Original issue](https://github.com/example/repo/issues/1)\n\n"
    "### Added evidence\n- [Earlier evidence](https://github.com/example/repo/issues/1#issuecomment-2)\n\n"
    "Maintainer's note.\n"
)


def snapshot(until, findings, statuses):
    return {
        "finding_count": findings,
        "health": {"window": {"since": SINCE, "until": until}, "statuses": statuses},
    }


def test_coverage_updates_only_the_exact_window():
    first = snapshot(EARLIER, 1, {"COMPLETED": 2, "FAILED": 1})
    second = snapshot(LATER, 2, {"COMPLETED": 3, "FAILED": 1})
    body = update_coverage(f"## 2026-W43\n\n### Coverage\n\n{HISTORY}", first)
    merged = update_coverage(body, second)

    assert merged.count(START) == merged.count(END) == 1
    assert f"| {SINCE} | {EARLIER} | 1 | 2 completed, 1 failed |" in merged
    assert f"| {SINCE} | {LATER} | 2 | 3 completed, 1 failed |" in merged
    assert merged.endswith(HISTORY)
    assert update_coverage(merged, first) == update_coverage(merged, second) == merged

    corrected = update_coverage(merged, snapshot(LATER, 3, {"COMPLETED": 4, "FAILED": 1}))
    assert corrected == merged.replace("| 2 | 3 completed, 1 failed |", "| 3 | 4 completed, 1 failed |")


def test_legacy_coverage_keeps_review_counts_and_notes():
    legacy = (
        "- Reviewed findings: 1, analysis window 2026-10-19T00:00:00+00:00 "
        f"to {EARLIER}.\n- Signal attempts: 3 (COMPLETED: 2, FAILED: 1)."
    )
    s = snapshot(LATER, 0, {})
    merged = update_coverage(f"### Coverage\n{legacy}\n\n{HISTORY}", s)

    assert f"| {SINCE} | {EARLIER} | Unknown | 2 completed, 1 failed |" in merged
    assert f"| {SINCE} | {LATER} | 0 | 0 |" in merged
    assert merged.endswith(f"{END}\n\n#### Earlier coverage notes\n\n{legacy}\n\n{HISTORY}")
    assert update_coverage(merged, s) == merged


def test_rejects_an_incomplete_marked_table():
    with pytest.raises(ValueError, match="one complete weekly coverage block"):
        update_coverage(f"### Coverage\n\n{START}\n{HEADING}", snapshot(LATER, 0, {}))
