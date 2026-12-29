"""Offline solver checks using only independently constructed puzzles and samples."""

import csv
import io
import json

import pytest

from core.research.kaggle.santa import evaluate
from core.research.kaggle.santa_solver import solve

_PLAN = {"radices": [2, 3, 7, 10, 16, 32], "order": "asc", "reuse": True}


def _csv(header, rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue().encode()


def _binary_sample(starting, targets):
    """Use a separate in-place binary accumulator for every target."""
    unit = starting.index(1)
    acc = 47 if unit != 47 else 46
    program = []
    for target in targets:
        if target in starting:
            continue
        source = unit
        for bit in bin(target)[3:]:
            program.append(["+", source, source, acc])
            if bit == "1":
                program.append(["+", acc, unit, acc])
            source = acc
    return program


def _dataset(*cases):
    puzzles, sample = [], []
    for index in range(1000):
        starting, targets, limit, program = (
            cases[index] if index < len(cases) else ([1], [1], 1, [])
        )
        if program is None:
            program = _binary_sample(starting, targets)
        puzzle_id = f"scored_{index + 1:04d}"
        puzzles.append(
            (puzzle_id, json.dumps(starting), json.dumps(targets), limit, 48)
        )
        sample.append((puzzle_id, json.dumps(program)))
    return (
        _csv(["id", "starting_values", "targets", "value_limit", "registers"], puzzles),
        _csv(["id", "program"], reversed(sample)),
    )


def _cells(raw):
    return dict(list(csv.reader(io.StringIO(raw.decode())))[1:])


def test_solves_large_values_and_preserves_optimal_sample_cells():
    limit = 10**18
    puzzles, sample = _dataset(
        ([1, 10], [10**15 - 1, 10**15, limit - 1, limit], limit, None),
        ([1, 19, 247], [13], 247, [["/", 2, 1, 47]]),
        ([1, 10**9], [limit], limit, None),
        ([1], [], 1, [["/", 0, 0, 0]]),
        ([], [], 1, []),
    )
    baseline = evaluate(puzzles, sample)
    result = solve(puzzles, sample, _PLAN)
    report = evaluate(puzzles, result)

    assert report.rows == 1000
    assert report.lengths[0] < baseline.lengths[0] // 2
    assert report.lengths[1:5] == (1, 1, 0, 0)
    assert _cells(result)["scored_0002"] == _cells(sample)["scored_0002"]
    assert all(a <= b for a, b in zip(report.lengths, baseline.lengths, strict=True))
    assert solve(puzzles, sample, _PLAN) == result


def test_exact_division_and_equal_length_fallback_after_search():
    # The radix-2 signed construction of 15 takes five instructions with cap 16.
    # Its sample uses a different five-instruction addition chain.
    chain = [
        ["+", 0, 0, 1],
        ["+", 1, 0, 1],
        ["+", 1, 1, 2],
        ["+", 2, 2, 2],
        ["+", 1, 2, 2],
    ]
    puzzles, sample = _dataset(
        ([1], [15], 16, chain),
        ([19, 247], [13], 247, [["/", 0, 0, 2], ["/", 1, 0, 2]]),
    )
    result = solve(puzzles, sample, {**_PLAN, "radices": [2]})
    assert evaluate(puzzles, result).lengths[:2] == (5, 1)
    cells = _cells(result)
    assert cells["scored_0001"] == _cells(sample)["scored_0001"]
    assert json.loads(cells["scored_0002"])[0][:3] == ["/", 1, 0]


def test_order_and_reuse_reduce_instructions_for_nearby_targets():
    puzzles, sample = _dataset(([1, 100], [97, 98, 99], 100, None))
    asc = evaluate(puzzles, solve(puzzles, sample, _PLAN))
    given = evaluate(puzzles, solve(puzzles, sample, {**_PLAN, "order": "given"}))
    desc = evaluate(puzzles, solve(puzzles, sample, {**_PLAN, "order": "desc"}))
    separate = evaluate(
        puzzles, solve(puzzles, sample, {**_PLAN, "order": "desc", "reuse": False})
    )

    assert desc.score == 3
    assert desc.score < asc.score == given.score
    assert desc.score < separate.score


def test_base_choice_and_common_prefixes_both_reduce_cost():
    prefix = 271828182845
    targets = [10**15, 100000 * prefix + 384, 100000 * prefix + 73912]
    puzzles, sample = _dataset(([1, 10], targets, targets[-1], None))
    binary = evaluate(puzzles, solve(puzzles, sample, {**_PLAN, "radices": [2]}))
    mixed = evaluate(puzzles, solve(puzzles, sample, _PLAN))
    separate = evaluate(puzzles, solve(puzzles, sample, {**_PLAN, "reuse": False}))
    assert mixed.score < binary.score
    assert mixed.score < separate.score


def test_full_register_bank_and_coverage_after_overwrites():
    starting = [1, *range(24, 71)]
    targets = list(range(100, 175))
    puzzles, sample = _dataset((starting, targets, 174, None))
    baseline = evaluate(puzzles, sample)
    report = evaluate(puzzles, solve(puzzles, sample, _PLAN))

    assert len(starting) == 48 and len(targets) > 48
    assert 75 <= report.score <= 80 < baseline.score


@pytest.mark.parametrize(
    "override",
    [
        {"radices": []},
        {"radices": [2, 3, 4, 5, 6, 7, 8]},
        {"radices": [1, 32]},
        {"radices": [2, 33]},
        {"radices": [2, 2]},
        {"radices": [True, 3]},
        {"order": "random"},
        {"reuse": 1},
    ],
)
def test_invalid_plan_rejected(override):
    puzzles, sample = _dataset()
    with pytest.raises(ValueError, match="distinct radices"):
        solve(puzzles, sample, {**_PLAN, **override})


def test_invalid_sample_rejected_before_search():
    puzzles, sample = _dataset(([1], [2], 2, []))
    with pytest.raises(ValueError, match="targets not covered"):
        solve(puzzles, sample, _PLAN)


@pytest.mark.parametrize("strategy", ["scale", "splice"])
def test_opt_in_rewrites_replay_and_keep_ties(strategy):
    puzzles, sample = _dataset(
        ([1, 3], [6, 9, 15], 100, None),
        ([2, 4], [8], 8, [["+", 1, 1, 1]]),
        ([1], [12, 13], 13, None),
    )
    result = solve(puzzles, sample, dict(_PLAN, strategy=strategy))
    before, after = evaluate(puzzles, sample), evaluate(puzzles, result)
    assert after.score < before.score
    assert all(a <= b for a, b in zip(after.lengths, before.lengths, strict=True))
    assert _cells(result)["scored_0002"] == _cells(sample)["scored_0002"]
