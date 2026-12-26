"""Independent checks for Dawn decisive state cases."""

from __future__ import annotations

import re
from collections import Counter

import pytest

from core.research.workflow.dawn_binding import fingerprint
from core.research.workflow.dawn_decisive_data import make_cases

PEOPLE = ("甲", "乙", "丙", "丁")
COLORS = ("蓝", "红", "黄", "绿")
CASE_KEYS = {"id", "target", "gold", "state", "wrong", "suffix", "foil"}

_HEADER = re.compile(
    r"^最初，([甲乙丙丁])、([甲乙丙丁])、([甲乙丙丁])、([甲乙丙丁])"
    r"分别持有蓝夹、红夹、黄夹、绿夹，每人一件。"
    r"按下列顺序交接，每次两人交换当时手里的文件夹，其他人不动。$"
)
_QUESTION = re.compile(r"^最后谁持有([蓝红黄绿])夹？$")
_STATE = re.compile(
    r"^第6步后，甲持有([蓝红黄绿])夹，乙持有([蓝红黄绿])夹，"
    r"丙持有([蓝红黄绿])夹，丁持有([蓝红黄绿])夹。$"
)


def _parse_target(
    target: str,
) -> tuple[
    tuple[str, ...],
    tuple[tuple[str, str], ...],
    str,
    list[str],
    str,
]:
    lines = target.split("\n")
    assert len(lines) == 3
    header_match = _HEADER.fullmatch(lines[0])
    assert header_match is not None
    initial = header_match.groups()
    assert len(set(initial)) == 4

    assert lines[1].endswith("。")
    step_parts = lines[1][:-1].split("；")
    assert len(step_parts) == 9
    swaps: list[tuple[str, str]] = []
    for number, part in enumerate(step_parts, start=1):
        prefix = f"{number}）"
        assert part.startswith(prefix)
        pair = part[len(prefix) :]
        assert len(pair) == 3 and pair[1] == "和"
        left, right = pair[0], pair[2]
        assert left in PEOPLE and right in PEOPLE and left != right
        swaps.append((left, right))

    question_match = _QUESTION.fullmatch(lines[2])
    assert question_match is not None
    return (
        (initial[0], initial[1], initial[2], initial[3]),
        tuple(swaps),
        question_match.group(1),
        step_parts,
        lines[2],
    )


def _parse_state(text: str) -> dict[str, str]:
    match = _STATE.fullmatch(text)
    assert match is not None
    colors = match.groups()
    assert len(set(colors)) == 4 and set(colors) == set(COLORS)
    return dict(zip(PEOPLE, colors, strict=True))


def _parse_suffix(suffix: str) -> tuple[tuple[tuple[str, str], ...], str]:
    lines = suffix.split("\n")
    assert len(lines) == 2
    assert lines[0].endswith("。")
    parts = lines[0][:-1].split("；")
    assert len(parts) == 3
    swaps: list[tuple[str, str]] = []
    for number, part in enumerate(parts, start=7):
        prefix = f"{number}）"
        assert part.startswith(prefix)
        pair = part[len(prefix) :]
        assert len(pair) == 3 and pair[1] == "和"
        left, right = pair[0], pair[2]
        assert left in PEOPLE and right in PEOPLE and left != right
        swaps.append((left, right))
    question_match = _QUESTION.fullmatch(lines[1])
    assert question_match is not None
    return tuple(swaps), question_match.group(1)


def _simulate(
    held: dict[str, str], swaps: tuple[tuple[str, str], ...]
) -> dict[str, str]:
    current = dict(held)
    for left, right in swaps:
        current[left], current[right] = current[right], current[left]
    return current


def _holder(held: dict[str, str], color: str) -> str:
    matches = [person for person in PEOPLE if held[person] == color]
    assert len(matches) == 1
    return matches[0]


def _verify_case(row: dict) -> str:
    assert set(row) == CASE_KEYS
    assert all(isinstance(value, str) and value for value in row.values())
    assert row["gold"] in PEOPLE and len(row["gold"]) == 1
    assert row["foil"] in PEOPLE and len(row["foil"]) == 1

    initial, swaps, color, step_parts, question = _parse_target(row["target"])
    state_held = _parse_state(row["state"])
    expected_state = _simulate(
        dict(zip(initial, COLORS, strict=True)),
        swaps[:6],
    )
    assert state_held == expected_state
    expected_state_text = (
        "第6步后，"
        + "，".join(f"{person}持有{state_held[person]}夹" for person in PEOPLE)
        + "。"
    )
    assert row["state"] == expected_state_text
    assert "最后谁" not in row["state"]
    assert "答案" not in row["state"]
    assert all(f"{number}）" not in row["state"] for number in range(1, 10))

    suffix_swaps, suffix_color = _parse_suffix(row["suffix"])
    assert suffix_swaps == swaps[6:]
    assert suffix_color == color
    assert row["suffix"] == "；".join(step_parts[6:]) + "。\n" + question
    assert "最初" not in row["suffix"]
    assert "第6步" not in row["suffix"]
    assert all(f"{number}）" not in row["suffix"] for number in range(1, 7))

    gold = _holder(_simulate(state_held, suffix_swaps), color)
    assert gold == row["gold"]
    holder = _holder(state_held, color)
    step_six_holder = holder
    moved = False
    for left, right in suffix_swaps:
        if holder == left:
            holder = right
            moved = True
        elif holder == right:
            holder = left
            moved = True
    assert moved
    assert holder == gold
    assert gold != step_six_holder

    assert len(row["wrong"]) == len(row["state"])
    wrong_held = _parse_state(row["wrong"])
    assert wrong_held != state_held
    changed = [person for person in PEOPLE if wrong_held[person] != state_held[person]]
    assert len(changed) == 2
    asked_holder = _holder(state_held, color)
    assert asked_holder in changed
    other_holder = next(person for person in changed if person != asked_holder)
    assert state_held[asked_holder] == color
    assert state_held[other_holder] != color
    assert wrong_held[asked_holder] == state_held[other_holder]
    assert wrong_held[other_holder] == color

    foil = _holder(_simulate(wrong_held, suffix_swaps), color)
    assert foil == row["foil"]
    assert foil != gold
    return gold


def test_cases_recompute_state_counterfactual_tail_and_balance() -> None:
    cases = make_cases("verify-seed", set())
    assert set(cases) == {"test", "fit"}
    assert [len(cases["test"]), len(cases["fit"])] == [32, 8]
    for group, per_gold in (("test", 8), ("fit", 2)):
        golds = [_verify_case(row) for row in cases[group]]
        assert Counter(golds) == Counter({person: per_gold for person in PEOPLE})
        assert golds != [person for person in PEOPLE for _ in range(per_gold)]


def test_fingerprints_and_ids_are_unique_and_do_not_encode_answers() -> None:
    cases = make_cases("unique-seed", set())
    rows = [*cases["test"], *cases["fit"]]
    all_fingerprints = [fingerprint(row["target"]) for row in rows]
    assert len(all_fingerprints) == len(set(all_fingerprints)) == 40
    test_fingerprints = {fingerprint(row["target"]) for row in cases["test"]}
    fit_fingerprints = {fingerprint(row["target"]) for row in cases["fit"]}
    assert len(test_fingerprints) == 32
    assert len(fit_fingerprints) == 8
    assert test_fingerprints.isdisjoint(fit_fingerprints)

    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids)) == 40
    for case_id in ids:
        assert re.fullmatch(r"dd-[0-9a-f]{24}", case_id)
        assert all(person not in case_id for person in PEOPLE)


def test_excluded_fingerprints_and_cross_group_duplicates_are_avoided() -> None:
    baseline = make_cases("exclude-seed", set())
    excluded = {
        fingerprint(baseline["test"][0]["target"]),
        fingerprint(baseline["test"][17]["target"]),
        fingerprint(baseline["fit"][0]["target"]),
        fingerprint(baseline["fit"][-1]["target"]),
    }
    snapshot = set(excluded)
    filtered = make_cases("exclude-seed", excluded)
    assert excluded == snapshot
    assert [len(filtered["test"]), len(filtered["fit"])] == [32, 8]
    rows = [*filtered["test"], *filtered["fit"]]
    fingerprints = [fingerprint(row["target"]) for row in rows]
    assert len(fingerprints) == len(set(fingerprints)) == 40
    assert set(fingerprints).isdisjoint(excluded)
    for group, per_gold in (("test", 8), ("fit", 2)):
        golds = [_verify_case(row) for row in filtered[group]]
        assert Counter(golds) == Counter({person: per_gold for person in PEOPLE})


def test_deterministic_reproducibility_and_seed_shuffling() -> None:
    first = make_cases("repeatable-seed", set())
    second = make_cases("repeatable-seed", set())
    other = make_cases("different-seed", set())
    assert first == second
    assert first != other
    first_ids = {row["id"] for group in first.values() for row in group}
    other_ids = {row["id"] for group in other.values() for row in group}
    assert first_ids.isdisjoint(other_ids)


@pytest.mark.parametrize("seed", [None, 0, 1.5, b"seed", ["seed"]])
def test_make_cases_rejects_non_string_seed(seed: object) -> None:
    with pytest.raises(TypeError):
        make_cases(seed, set())  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "excluded",
    [None, [], ("fingerprint",), {"fingerprint": "value"}],
)
def test_make_cases_rejects_non_set_excluded(excluded: object) -> None:
    with pytest.raises(TypeError):
        make_cases("seed", excluded)  # type: ignore[arg-type]


def test_make_cases_rejects_non_string_excluded_items() -> None:
    with pytest.raises(TypeError):
        make_cases("seed", {"fingerprint", 7})  # type: ignore[set-item-type]
