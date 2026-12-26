"""Deterministic cases for the Dawn decisive state experiment."""

from __future__ import annotations

import hashlib
import random

from core.research.workflow.dawn_binding import fingerprint, generate

PEOPLE = ("甲", "乙", "丙", "丁")
COLORS = ("蓝", "红", "黄", "绿")
ARMS = ("original", "critical", "irrelevant")
TEST_COUNT = 32
FIT_COUNT = 8
_AFTER_STEP = 6


def _parse_target(
    target: str,
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...], str]:
    header, steps_line, question = target.split("\n")
    names_text = header.split("最初，", 1)[1].split("分别持有", 1)[0]
    initial = tuple(names_text.split("、"))
    steps: list[tuple[str, str]] = []
    for part in steps_line.removesuffix("。").split("；"):
        pair = part.split("）", 1)[1]
        left, right = pair.split("和", 1)
        steps.append((left, right))
    color = question.removeprefix("最后谁持有").removesuffix("夹？")
    return initial, tuple(steps), color


def _holdings(
    initial: tuple[str, ...],
    swaps: tuple[tuple[str, str], ...],
) -> dict[str, str]:
    held = dict(zip(initial, COLORS, strict=True))
    for left, right in swaps:
        held[left], held[right] = held[right], held[left]
    return held


def _apply(
    held: dict[str, str],
    swaps: tuple[tuple[str, str], ...],
) -> dict[str, str]:
    result = dict(held)
    for left, right in swaps:
        result[left], result[right] = result[right], result[left]
    return result


def _holder(held: dict[str, str], color: str) -> str:
    return next(person for person in PEOPLE if held[person] == color)


def _render_state(held: dict[str, str]) -> str:
    body = "，".join(f"{person}持有{held[person]}夹" for person in PEOPLE)
    return f"第{_AFTER_STEP}步后，{body}。"


def _candidate(
    row: dict,
) -> tuple[str, str, tuple[tuple[str, str], ...], str, dict[str, str]] | None:
    original = row["arms"]["original"]
    target = original["target"]
    initial, steps, color = _parse_target(target)
    held_after = _holdings(initial, steps[:_AFTER_STEP])
    step_holder = _holder(held_after, color)
    holder = step_holder
    moved = False
    for left, right in steps[_AFTER_STEP:]:
        if holder == left:
            holder = right
            moved = True
        elif holder == right:
            holder = left
            moved = True
    gold = _holder(_holdings(initial, steps), color)
    if gold != original["gold"] or holder != gold or not moved or gold == step_holder:
        return None
    return gold, target, steps, color, held_after


def _build_case(
    candidate: tuple[str, str, tuple[tuple[str, str], ...], str, dict[str, str]],
    rng: random.Random,
    used_ids: set[str],
) -> dict[str, str]:
    gold, target, steps, color, held_after = candidate
    state = _render_state(held_after)
    other_colors = [item for item in COLORS if item != color]
    rng.shuffle(other_colors)
    for other_color in other_colors:
        wrong_held = dict(held_after)
        asked_holder = _holder(held_after, color)
        other_holder = _holder(held_after, other_color)
        wrong_held[asked_holder] = other_color
        wrong_held[other_holder] = color
        wrong = _render_state(wrong_held)
        foil = _holder(_apply(wrong_held, steps[_AFTER_STEP:]), color)
        if foil != gold:
            break
    else:
        raise AssertionError("no counterfactual state changes the final holder")
    tail = "；".join(
        f"{index}）{left}和{right}"
        for index, (left, right) in enumerate(steps[_AFTER_STEP:], start=7)
    )
    suffix = f"{tail}。\n最后谁持有{color}夹？"
    while True:
        case_id = f"dd-{rng.getrandbits(96):024x}"
        if case_id not in used_ids:
            break
    used_ids.add(case_id)
    return {
        "id": case_id,
        "target": target,
        "gold": gold,
        "state": state,
        "wrong": wrong,
        "suffix": suffix,
        "foil": foil,
    }


def make_cases(
    seed: str,
    excluded: set[str],
) -> dict[str, list[dict[str, str]]]:
    """Return 32 test and 8 fit cases balanced over the four gold people."""
    if not isinstance(seed, str):
        raise TypeError("seed must be a string")
    if not isinstance(excluded, set):
        raise TypeError("excluded must be a set of strings")
    if any(not isinstance(item, str) for item in excluded):
        raise TypeError("excluded must contain only strings")

    digest = hashlib.sha256(b"dawn-decisive.v1\0" + seed.encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(digest, "big"))
    forbidden = set(excluded)
    pools: dict[str, list] = {person: [] for person in PEOPLE}
    test_per_gold = TEST_COUNT // len(PEOPLE)
    fit_per_gold = FIT_COUNT // len(PEOPLE)
    total_per_gold = test_per_gold + fit_per_gold

    batch = 0
    while any(len(pool) < total_per_gold for pool in pools.values()):
        batch_seed = f"dawn-decisive.v1\0{batch}\0{seed}"
        rows = generate(batch_seed, forbidden)
        batch_fingerprints: set[str] = set()
        for row in rows:
            if row["version"] != 0:
                continue
            arm_fingerprints = {fingerprint(row["arms"][arm]["target"]) for arm in ARMS}
            if arm_fingerprints & forbidden or arm_fingerprints & batch_fingerprints:
                raise RuntimeError("generator returned a duplicate cluster")
            batch_fingerprints.update(arm_fingerprints)
            candidate = _candidate(row)
            if candidate is not None:
                pools[candidate[0]].append(candidate)
        forbidden.update(batch_fingerprints)
        batch += 1

    picked_test: list = []
    picked_fit: list = []
    for person in PEOPLE:
        pool = pools[person][:]
        rng.shuffle(pool)
        chosen = pool[:total_per_gold]
        picked_test.extend(chosen[:test_per_gold])
        picked_fit.extend(chosen[test_per_gold : test_per_gold + fit_per_gold])
    rng.shuffle(picked_test)
    rng.shuffle(picked_fit)

    used_ids: set[str] = set()
    test = [_build_case(item, rng, used_ids) for item in picked_test]
    fit = [_build_case(item, rng, used_ids) for item in picked_fit]
    return {"test": test, "fit": fit}
