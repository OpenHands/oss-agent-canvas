import copy

import pytest
from jsonschema.exceptions import ValidationError
from triage import prepare, search_work, validate


def finding(identifier, *, unit=None, conversations=None, group="same"):
    return {
        "id": identifier,
        "unit": unit or identifier,
        "group": group,
        "observed_at": "2026-12-01T00:00:00Z",
        "severity": 1,
        "automations": ["triage"],
        "automation_names": ["Triage"],
        "conversations": conversations or [],
        "attribution": "resolved",
        "detail": {"summary": "False success after an interrupted check"},
    }


def topic(*refs, representatives=None, priority=2):
    return {
        "title": "Verify required check results",
        "priority": priority,
        "reason": "Repeated reports showed incomplete checks.",
        "finding_refs": list(refs),
        "representative_refs": list(representatives or refs[:1]),
        "brief": {
            "problem": "A workflow can report success when a check is interrupted.",
            "example": "A killed compiler was reported as having passed.",
            "prevention": "Verify the check result before reporting success.",
            "validation": "Run a complete check and interrupt a second check.",
            "submission": [],
            "labels": [],
        },
    }


def recurrence(*refs, work_refs=None):
    decision = topic(*refs)
    del decision["brief"]
    return decision | {"work_refs": work_refs or ["w1"]}


def plan(*topics, recurrences=(), dispositions=()):
    return {
        "topics": list(topics),
        "recurrences": list(recurrences),
        "dispositions": list(dispositions),
    }


def disposition(*refs, status="declined", reconsider="never"):
    return {
        "finding_refs": list(refs),
        "status": status,
        "reconsider": reconsider,
        "reason": "Evidence lacks a distinct supported mechanism.",
    }


def test_group_membership_is_independent_of_representatives():
    cards, refs, catalog = prepare([finding(f"id-{n}") for n in range(5)], {}, [])
    assert len(cards["groups"]) == 1
    assert len(cards["groups"][0]["examples"]) == 2
    assert len(cards["groups"][0]["members"]) == 5
    decisions, dispositions = validate(plan(topic(*refs)), refs, catalog, 1, "batch")
    assert len(decisions[0]["finding_ids"]) == 5
    assert decisions[0]["representative_event_ids"] == ["id-0"]
    assert dispositions == []


@pytest.mark.parametrize(
    "bad",
    [
        "omitted",
        "duplicated",
        "repeated_unit",
        "repeated_conversation",
        "foreign",
        "priority",
        "outside_members",
        "too_many",
    ],
)
def test_validate_rejects_bad_assignment(bad):
    rows = [finding("one", conversations=["c"]), finding("two"), finding("three")]
    if bad == "repeated_unit":
        rows[1]["unit"] = rows[0]["unit"]
    if bad == "repeated_conversation":
        rows[1]["conversations"] = ["c"]
    _, refs, catalog = prepare(rows, {}, [])
    selected = topic("f1", "f2", representatives=["f1", "f2"])
    extra = [disposition("f3")]
    limit = 2
    if bad == "omitted":
        extra = []
    elif bad == "duplicated":
        extra.append(disposition("f2"))
    elif bad == "foreign":
        selected["representative_refs"] = ["f4"]
    elif bad == "priority":
        selected["priority"] = 4
    elif bad == "outside_members":
        selected["representative_refs"] = ["f3"]
    elif bad == "too_many":
        limit = 1
    with pytest.raises((ValueError, ValidationError)):
        validate(plan(selected, dispositions=extra), refs, catalog, limit, "batch")


def test_catalog_search_and_validated_targets_are_explicit():
    work = {
        str(number): {
            "card": {"title": "Check result" if number == 40 else f"Other {number}"},
            "target": {"id": number},
        }
        for number in range(50)
    }
    _, refs, catalog = prepare([finding("one")], work, [])
    assert search_work(catalog, "check result", 0)["work"][0]["ref"] == "w41"
    assert search_work(catalog, "", 0)["next_offset"] == 15
    saved, _ = validate(
        plan(recurrences=[recurrence("f1", work_refs=["w41"])]),
        refs,
        copy.deepcopy(catalog),
        1,
        "batch",
    )
    assert saved[0]["targets"] == [{"id": 40}]
    with pytest.raises(ValueError):
        validate(
            plan(recurrences=[recurrence("f1", work_refs=["w51"])]),
            refs,
            {},
            1,
            "batch",
        )


def test_worker_identity_varies_with_batch_and_priorities_sort():
    _, refs, work = prepare([finding("one"), finding("two")], {}, [])
    result = plan(topic("f1", priority=3), topic("f2", priority=0))
    first, _ = validate(result, refs, work, 1, "batch-1")
    second, _ = validate(result, refs, work, 1, "batch-2")
    assert [row["priority"] for row in first] == [0, 3]
    assert len({row["id"] for row in first + second}) == 4


def test_public_quality_feedback_identifies_field_and_removes_duplicate_priority():
    from public_text import public_reason

    _, refs, work = prepare([finding("one")], {}, [])
    draft = topic("f1")
    draft["brief"]["validation"] = "Inspect the `private output`."
    with pytest.raises(ValueError, match=r"brief\.validation"):
        validate(plan(draft), refs, work, 1, "batch")
    assert (
        public_reason("P2 (medium): One check result was misreported.")
        == "One check result was misreported."
    )


def test_replayed_finding_and_read_only_work_are_visible_without_publication():
    from hashlib import sha256

    catalog = {
        "existing": {
            "card": {"title": "Investigate the same failure", "can_comment": False},
            "target": {"id": 1},
            "finding_keys": [sha256(b"one").hexdigest()],
        }
    }
    context, refs, work = prepare([finding("one"), finding("two")], catalog, [])
    assert context["findings"]["f1"]["already_recorded_on"] == ["w1"]
    with pytest.raises(ValueError, match="already recorded"):
        validate(
            plan(topic("f1"), dispositions=[disposition("f2")]), refs, work, 1, "batch"
        )
    with pytest.raises(ValueError, match="read-only"):
        validate(
            plan(recurrences=[recurrence("f2")], dispositions=[disposition("f1")]),
            refs,
            work,
            1,
            "batch",
        )
    redundant = topic("f2") | {"reason": "The workflow defect is tracked by w1."}
    with pytest.raises(ValueError, match="cites an existing"):
        validate(
            plan(redundant, dispositions=[disposition("f1")]), refs, work, 1, "batch"
        )
