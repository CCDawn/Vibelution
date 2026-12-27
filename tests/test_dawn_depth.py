"""Synthetic contract tests for paired depth recounting."""

from __future__ import annotations

from copy import deepcopy

import pytest

from scripts.research_dawn_depth import recount

DEPTH = "paired-recurrent-depth"
ORDER = "paired-order-control"
COMMON = ("base", "natural", "more")
CORRECT_TEXT = "甲持有红夹。"
TRAJECTORY = [
    {"holder": "甲", "halt": 0.2},
    {"holder": "甲", "halt": 0.8},
    {"holder": "甲", "halt": 0.2},
    {"holder": "甲", "halt": 0.8},
]
ATTENTION = [{"holder": "甲", "halt": 0.7}]


def _answer(text=CORRECT_TEXT, *, stop="eos", tokens=1, ids=None):
    if ids is None:
        ids = [1] if tokens == 1 else [0] * tokens
    return {"text": text, "ids": ids, "tokens": tokens, "stop": stop}


def _cases():
    return [
        {
            "id": f"q{index:02d}",
            "cluster": f"c{index:02d}",
            "color": "红",
            "gold": "甲",
            "trajectory": ["甲"],
        }
        for index in range(16)
    ]


def _row(case, arms):
    out = {arm: _answer() for arm in arms}
    if "zero" in out:
        out["zero"] = deepcopy(out["base"])
    return {
        "id": case["id"],
        "steps": 2,
        "trajectory": [dict(point) for point in TRAJECTORY],
        "attention": [dict(point) for point in ATTENTION],
        "out": out,
    }


def _depth_fixture():
    cases = _cases()
    interrupted = [case["id"] for case in cases[:8]]
    rows = []
    for index, case in enumerate(cases):
        arms = ["base", "natural", "more", "first", "attention"]
        if index < 2:
            arms.append("zero")
        if index < 8:
            arms.extend(["int-base", "int-on"])
        rows.append(_row(case, arms))
    return rows, cases, {"interrupt": interrupted}


def _order_arms(index):
    arms = list(COMMON)
    if index < 2:
        arms.append("zero")
    return arms


def _order_fixture():
    cases = _cases()
    rows = [_row(case, _order_arms(index)) for index, case in enumerate(cases)]
    old = []
    for index, case in enumerate(cases):
        arms = _order_arms(index)
        old.append(
            {
                "id": f"old-{case['id']}",
                "cluster": case["cluster"],
                "gold": "乙",
                "permuted": index % 2 == 0,
                "natural": True,
                "more": True,
                "labels": {
                    arm: {"start": "乙", "first": True, "stable": True} for arm in arms
                },
            }
        )
    return rows, cases, {"old": old}


@pytest.mark.parametrize(
    ("operation", "build"),
    [(DEPTH, _depth_fixture), (ORDER, _order_fixture)],
    ids=("depth", "order"),
)
def test_all_correct_samples_have_zero_primary(operation, build):
    rows, cases, refs = build()

    result = recount(operation, rows, cases, refs)

    assert result["primary"] == [0, 0, 0]


def test_depth_primary_preserves_negative_net_and_requires_both_ends():
    rows, cases, refs = _depth_fixture()
    rows[6]["out"]["more"] = _answer(
        "甲持有红夹。\n乙持有红夹。",
        tokens=2,
        ids=[1, 3],
    )

    result = recount(DEPTH, rows, cases, refs)

    assert result["primary"] == [0, 1, -1]


def test_order_limit_cutoff_is_valid_but_not_stable():
    rows, cases, refs = _order_fixture()
    rows[4]["out"]["more"] = _answer(
        CORRECT_TEXT,
        stop="limit",
        tokens=256,
        ids=[0] * 256,
    )

    result = recount(ORDER, rows, cases, refs)

    assert result["primary"] == [0, 1, -1]


def test_order_primary_requires_stable_old_counterfactual():
    rows, cases, refs = _order_fixture()
    refs["old"][5]["labels"]["more"]["stable"] = False

    result = recount(ORDER, rows, cases, refs)

    assert result["primary"] == [0, 1, -1]


def test_depth_rejects_zero_control_drift():
    rows, cases, refs = _depth_fixture()
    rows[1]["out"]["zero"]["text"] = "乙持有红夹。"

    with pytest.raises(ValueError):
        recount(DEPTH, rows, cases, refs)


def test_recount_rejects_duplicate_sample_id():
    rows, cases, refs = _depth_fixture()
    cases[3]["id"] = cases[2]["id"]
    rows[3]["id"] = cases[2]["id"]

    with pytest.raises(ValueError):
        recount(DEPTH, rows, cases, refs)


def test_depth_rejects_wrong_decode_stop():
    rows, cases, refs = _depth_fixture()
    rows[0]["out"]["natural"]["stop"] = "bogus"

    with pytest.raises(ValueError):
        recount(DEPTH, rows, cases, refs)


def test_order_rejects_mismatched_old_cluster():
    rows, cases, refs = _order_fixture()
    refs["old"][7]["cluster"] = "wrong-cluster"

    with pytest.raises(ValueError):
        recount(ORDER, rows, cases, refs)


def test_depth_rejects_missing_arm():
    rows, cases, refs = _depth_fixture()
    del rows[0]["out"]["attention"]

    with pytest.raises(ValueError):
        recount(DEPTH, rows, cases, refs)


def test_literal_boxed_answer_preserves_frozen_last_line_rule():
    rows, cases, refs = _depth_fixture()
    rows[4]["out"]["natural"] = _answer("甲持有红夹。\n\\boxed{甲}")
    assert recount(DEPTH, rows, cases, refs)["counts"]["natural"]["stable"] == 16
    rows[4]["out"]["natural"] = _answer("甲持有红夹。\n\\boxed{乙}")
    assert recount(DEPTH, rows, cases, refs)["counts"]["natural"]["spoiled"] == 1


def test_bound_old_pairs_are_recomputed_and_must_not_be_relabelled():
    from scripts.research_dawn_depth import validate_pairs

    old_rows, previous, _ = _depth_fixture()
    new_cases = deepcopy(previous)
    _, _, refs = _order_fixture()
    for old, new, saved in zip(previous, new_cases, refs["old"], strict=True):
        old.update(prompt="原始题面", old="乙")
        new.update(prompt="原始题面", old="乙", gold="乙")
        saved.update(id=old["id"], gold="甲", permuted=True)
        label = {
            "start": "甲",
            "end": "甲",
            "eos": True,
            "first": True,
            "last": True,
            "stable": True,
            "spoiled": False,
            "unparsed": False,
            "conflict": False,
        }
        saved["labels"] = {arm: label.copy() for arm in (*COMMON, "attention", "first")}

    validate_pairs(old_rows, previous, new_cases, refs)
    refs["old"][4]["labels"]["more"]["stable"] = False
    with pytest.raises(ValueError, match="prior baseline"):
        validate_pairs(old_rows, previous, new_cases, refs)
