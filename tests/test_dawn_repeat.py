"""Tests for scripts/research_dawn_repeat.py."""

from __future__ import annotations

import copy
import inspect
import re

import pytest

from scripts import research_dawn_repeat as repeat

REQUIRED_FIELDS = (
    "operation",
    "method",
    "question",
    "falsifier",
    "weights",
    "sample",
    "metrics",
    "budget",
)
IDENTITY_FIELDS = ("operation", "method", "weights", "sample", "metrics", "budget")
CONSIDERED_STATUSES = (
    "running",
    "awaiting_review",
    "accepted",
    "rejected",
    "completed",
)


def make_plan(**overrides: object) -> dict:
    plan = {
        "operation": "train-adapter",
        "method": "LoRA rank=8; optimizer=AdamW",
        "question": "Does the adapter reduce held-out error?",
        "falsifier": "No improvement over the seed-matched control.",
        "weights": "w=-0.5,+0.25",
        "sample": "sampler=top_p, p=0.90, seed=7",
        "metrics": "accuracy, macro-F1",
        "budget": "steps=1000; batch=32",
    }
    plan.update(overrides)
    return plan


def test_fingerprint_is_stable_lowercase_sha256() -> None:
    plan = make_plan()
    first = repeat.fingerprint(plan)
    second = repeat.fingerprint(make_plan())

    assert first == second
    assert re.fullmatch(r"[0-9a-f]{64}", first)


def test_identity_ignores_question_falsifier_and_formatting() -> None:
    base = make_plan()
    cosmetic = make_plan(
        operation="TRAIN_ADAPTER",
        method="LoRA rank 8 optimizer adamw",
        question="Completely different question?",
        falsifier="A different falsifier.",
        weights="W = - 0.5 + 0.25",
        sample="SAMPLER top-p P : 0.90 SEED 7",
        metrics="Accuracy macro F1",
        budget="STEPS:1000 BATCH=32",
    )

    assert repeat.fingerprint(base) == repeat.fingerprint(cosmetic)


def test_cosmetic_hyphens_after_letters_are_ignored() -> None:
    base = make_plan(method="phase 2", metrics="top 1 accuracy")
    hyphenated = make_plan(method="phase-2", metrics="top-1 accuracy")

    assert repeat.fingerprint(base) == repeat.fingerprint(hyphenated)


def test_optional_fields_never_alter_identity() -> None:
    base = make_plan()
    annotated = make_plan(
        labels=["priority", "Dawn"],
        title="Display title",
        round="r-2027",
        metadata={"author": "researcher", "nested": [1, 2, 3]},
    )
    changed = make_plan(
        labels="different-shape",
        title=None,
        round=99,
        metadata={"other": True},
    )

    expected = repeat.fingerprint(base)
    assert repeat.fingerprint(annotated) == expected
    assert repeat.fingerprint(changed) == expected


@pytest.mark.parametrize(
    ("field", "replacement"),
    (
        ("operation", "evaluate-adapter"),
        ("method", "LoRA rank=16; optimizer=AdamW"),
        ("weights", "w=-0.5,+0.75"),
        ("sample", "sampler=greedy, seed=7"),
        ("metrics", "accuracy, micro-F1"),
        ("budget", "steps=2000; batch=32"),
    ),
)
def test_different_scientific_intervention_has_distinct_fingerprint(
    field: str, replacement: str
) -> None:
    assert repeat.fingerprint(make_plan()) != repeat.fingerprint(
        make_plan(**{field: replacement})
    )


@pytest.mark.parametrize(
    ("field", "left", "right"),
    (
        ("weights", "w=-0.5", "w=0.5"),
        ("weights", "w=-1", "w=1"),
        ("budget", "steps=0.05", "steps=0.5"),
        ("budget", "steps=0.5", "steps=0.50"),
        ("budget", "steps=1e-3", "steps=1e3"),
        ("budget", "steps=0.5", "steps=05"),
    ),
)
def test_numeric_signs_and_decimals_remain_meaningful(
    field: str, left: str, right: str
) -> None:
    assert repeat.fingerprint(make_plan(**{field: left})) != repeat.fingerprint(
        make_plan(**{field: right})
    )


@pytest.mark.parametrize("status", CONSIDERED_STATUSES)
def test_duplicate_matches_every_considered_status(status: str) -> None:
    historical = make_plan(
        question="Different historical wording",
        method="lora rank 8 optimizer adamw",
        labels=["old"],
        metadata={"source": "history"},
    )
    history = [{"round": "r-17", "status": status, "plan": historical}]

    assert repeat.duplicate(make_plan(), history) == "r-17"


@pytest.mark.parametrize("status", ("draft", "cancelled"))
def test_duplicate_ignores_draft_and_cancelled_rows(status: str) -> None:
    history = [{"round": "r-ignored", "status": status, "plan": make_plan()}]

    assert repeat.duplicate(make_plan(), history) is None


def test_duplicate_returns_first_matching_round_and_ignores_non_matches() -> None:
    history = [
        {"round": "r-1", "status": "running", "plan": make_plan(budget="steps=10")},
        {"round": "r-2", "status": "draft", "plan": make_plan()},
        {"round": "r-3", "status": "accepted", "plan": make_plan()},
        {"round": "r-4", "status": "completed", "plan": make_plan()},
    ]

    assert repeat.duplicate(make_plan(), history) == "r-3"


def test_duplicate_returns_none_without_a_match_or_history() -> None:
    assert repeat.duplicate(make_plan(), []) is None
    history = [
        {"round": "r-1", "status": "rejected", "plan": make_plan(metrics="loss")}
    ]
    assert repeat.duplicate(make_plan(), history) is None


@pytest.mark.parametrize("bad_plan", (None, [], "plan", 7, make_plan()))
def test_plan_must_be_a_valid_dict(bad_plan: object) -> None:
    if isinstance(bad_plan, dict):
        bad_plan = {key: value for key, value in bad_plan.items() if key != "method"}
    with pytest.raises(ValueError):
        repeat.fingerprint(bad_plan)  # type: ignore[arg-type]


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
def test_missing_required_field_is_rejected(field: str) -> None:
    plan = make_plan()
    plan.pop(field)

    with pytest.raises(ValueError):
        repeat.fingerprint(plan)


def test_unexpected_plan_field_is_rejected_fail_closed() -> None:
    plan = make_plan(sampler="a field that would silently change meaning")

    with pytest.raises(ValueError):
        repeat.fingerprint(plan)


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
@pytest.mark.parametrize("bad_value", ("", " \t\n", None, 1, ["x"], {"x": 1}))
def test_required_fields_must_be_nonempty_strings(
    field: str, bad_value: object
) -> None:
    with pytest.raises(ValueError):
        repeat.fingerprint(make_plan(**{field: bad_value}))


@pytest.mark.parametrize("field", IDENTITY_FIELDS)
def test_identity_field_without_content_is_rejected(field: str) -> None:
    with pytest.raises(ValueError):
        repeat.fingerprint(make_plan(**{field: "--- ... ---"}))


@pytest.mark.parametrize("history", (None, {}, (None,), "history", 3))
def test_history_must_be_a_list(history: object) -> None:
    with pytest.raises(ValueError):
        repeat.duplicate(make_plan(), history)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "row",
    (
        None,
        [],
        {"round": "r-1", "status": "running"},
        {"round": "r-1", "status": "running", "plan": make_plan(), "extra": 1},
    ),
)
def test_history_row_shape_is_strict(row: object) -> None:
    with pytest.raises(ValueError):
        repeat.duplicate(make_plan(), [row])  # type: ignore[list-item]


@pytest.mark.parametrize("round_id", ("", "   ", None, 12))
def test_history_round_must_be_nonempty_string(round_id: object) -> None:
    row = {"round": round_id, "status": "running", "plan": make_plan()}

    with pytest.raises(ValueError):
        repeat.duplicate(make_plan(), [row])


@pytest.mark.parametrize("status", ("", "  ", None, 1, "approved", "RUNNING"))
def test_history_status_must_be_known_exact_status(status: object) -> None:
    row = {"round": "r-1", "status": status, "plan": make_plan()}

    with pytest.raises(ValueError):
        repeat.duplicate(make_plan(), [row])


@pytest.mark.parametrize("status", CONSIDERED_STATUSES)
def test_considered_history_plan_is_validated(status: str) -> None:
    row = {"round": "r-1", "status": status, "plan": {"method": "incomplete"}}

    with pytest.raises(ValueError):
        repeat.duplicate(make_plan(), [row])


@pytest.mark.parametrize("status", ("draft", "cancelled"))
def test_ignored_history_plan_must_still_be_a_dict(status: str) -> None:
    row = {"round": "r-1", "status": status, "plan": []}

    with pytest.raises(ValueError):
        repeat.duplicate(make_plan(), [row])


def test_duplicate_validates_history_after_finding_a_match() -> None:
    history = [
        {"round": "r-1", "status": "running", "plan": make_plan()},
        {"round": "r-2", "status": "accepted", "plan": {"bad": "row"}},
    ]

    with pytest.raises(ValueError):
        repeat.duplicate(make_plan(), history)


def test_inputs_are_not_mutated() -> None:
    plan = make_plan(labels=["a"], metadata={"nested": {"value": [1, 2]}})
    history = [
        {
            "round": "r-1",
            "status": "completed",
            "plan": make_plan(title="old", metadata={"tag": "x"}),
        },
        {"round": "r-2", "status": "draft", "plan": make_plan()},
    ]
    plan_before = copy.deepcopy(plan)
    history_before = copy.deepcopy(history)

    first = repeat.fingerprint(plan)
    second = repeat.fingerprint(plan)
    matched = repeat.duplicate(plan, history)

    assert first == second
    assert matched == "r-1"
    assert plan == plan_before
    assert history == history_before


def test_public_interface_has_no_override_knob() -> None:
    assert list(inspect.signature(repeat.fingerprint).parameters) == ["plan"]
    assert list(inspect.signature(repeat.duplicate).parameters) == ["plan", "history"]

    with pytest.raises(TypeError):
        repeat.duplicate(make_plan(), [], override=True)


def test_duplicate_validates_each_eligible_row_once(monkeypatch):
    history = [
        {"round": str(i), "status": "accepted", "plan": make_plan(method=str(i))}
        for i in range(3)
    ]
    calls = []
    original = repeat.fingerprint

    def track(plan):
        calls.append(plan["method"])
        return original(plan)

    monkeypatch.setattr(repeat, "fingerprint", track)
    assert repeat.duplicate(make_plan(method="1"), history) == "1"
    assert sorted(calls) == ["0", "1", "1", "2"]
