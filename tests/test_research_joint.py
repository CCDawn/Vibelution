"""Public-control runs can rebuild a shared graph without compromising the checkpoint."""

import json

import pytest

from core.research.kaggle import santa, santa_joint, santa_protocol, santa_trials


def _long():
    # Targets use a long live chain plus two private, removable computations.
    puzzle = santa._Puzzle([1, 5, 7], frozenset({11, 13, *range(30, 163)}), 200)
    program = [["+", 1, 1, 3], ["+", 3, 0, 4], ["+", 1, 2, 3], ["+", 3, 0, 4]]
    program += [["+", 4, 4, 5], ["+", 5, 0, 5]] + [["+", 5, 0, 5]] * 135
    return puzzle, json.dumps(program)


@pytest.mark.skipif(
    not santa_joint.available(), reason="requires bundled worker compiler"
)
@pytest.mark.parametrize("strategy", ["joint", "bridge"])
def test_reconstruct_overlapping_dependencies_above_old_cutoff(strategy):
    puzzle, cell = _long()
    old = santa._replay("old", puzzle, cell)
    assert old > 128
    plan = {"strategy": strategy, "radices": [2, 5, 13], "order": "desc", "reuse": True}
    assert (
        santa_protocol.parse("method", json.dumps({**plan, "note": "试验"}))["strategy"]
        == strategy
    )
    result = santa_joint.candidate(puzzle, cell, plan)
    assert santa._replay("new", puzzle, result) < old
    assert result == santa_joint.candidate(puzzle, cell, plan)


def test_public_plateau_reaches_joint_search_before_old_tree_generator():
    history = [
        {"plan": {"strategy": v}, "gain": 0, "unique": 0} for v in ("pool", "radix")
    ]
    assert santa_trials.synthesizing(history)
    profile = {"jointRows": 410, "publicSteps": 123587}
    assert santa_joint.active(history, profile)
    hints = santa_trials.directions(
        history, long_programs=True, public=True, joint=True
    )
    assert "joint" in hints["method"] and "bridge" in hints["engineer"]
    assert "bridge" not in str(santa_trials.directions(history))
    assert not santa_joint.active(history, {})
    for strategy in ("joint", "bridge", "joint", "bridge"):
        history.append({"plan": {"strategy": strategy}, "gain": 0})
    assert not santa_joint.active(history, profile)
    history[-1]["gain"] = 1
    assert santa_joint.active(history, profile)


def test_ties_are_visible_but_never_promoted(monkeypatch):
    from core.research.kaggle import santa_solver

    def equivalent(puzzle, cell, plan, *, trials):
        code = json.loads(cell)
        for op in code:
            if op[0] == "+" and op[1] != op[2]:
                op[1], op[2] = op[2], op[1]
                return json.dumps(code, separators=(",", ":"))
        return None

    monkeypatch.setattr(santa_joint, "candidate", equivalent)
    puzzles, baseline = santa_trials.proxy()
    plan = {"strategy": "joint", "radices": [5], "order": "desc", "reuse": True}
    arm = santa_solver.solve(puzzles, baseline, plan)
    count = santa_joint.coverage(baseline, arm)
    assert count["validRewrites"] > 0 and count["shorter"] == 0
    merged, stats = santa_trials.compare(puzzles, baseline, {"A": arm})
    assert merged == baseline and stats["improved"] == 0
    assert not any(santa_joint.eligible(n) for n in (0, 128, 321))


def test_critique_places_counterexample_only_in_note():
    from core.research.autonomy import quality

    for repair in ("", quality.REPAIR):
        text = santa_protocol.prompt(
            "critic", {"profile": {"jointSearch": True}, "repair": repair}
        )
        assert 'challenge 只能填 "A" 或 "B"' in text
        assert "反例只写在 note" in text
        assert "计算节点" in text
    with pytest.raises(ValueError):
        santa_protocol.parse(
            "critic", '{"challenge":"A，因为可能无改进","note":"需复算"}'
        )
    for key in ("A", "B"):
        valid = {"challenge": key, "note": "若只有等长改写则没有节省"}
        assert santa_protocol.parse("critic", json.dumps(valid)) == valid


def test_measured_plateau_brief_distinguishes_rewrites_from_savings():
    results = {
        "rebuild": {
            "A": {"validRewrites": 99, "shorter": 0},
            "B": {"validRewrites": 86, "shorter": 0},
        },
        "stepsSaved": 0,
    }
    data = {
        "profile": {"jointSearch": True},
        "results": results,
        "nextDirections": {"method": "分支型", "engineer": "链式"},
        "facts": {"tested": ["A", "B"], "samples": 1000, "improved": 0, "worse": 0},
    }
    before = json.dumps(data)
    text = santa_protocol.prompt("lead", data)
    assert "185 次" in text and "下一轮不再搜索长程序" in text
    assert json.dumps(data) == before
    assert "禁用" in santa_protocol.prompt("critic", data)


@pytest.mark.skipif(
    not santa_joint.available(), reason="requires bundled worker compiler"
)
def test_removing_a_live_value_requires_a_complete_repair():
    # 6 is a live ancestor of all targets, but 7 can also be reached via 5 + 2.
    puzzle = santa._Puzzle([1, 2, 5], frozenset(range(7, 142)), 200)
    code = [["+", 2, 0, 3]] + [["+", 3, 0, 3]] * 135
    plan = {"strategy": "joint", "radices": [5], "order": "asc", "reuse": True}
    cell = json.dumps(code)
    old = santa._replay("prior", puzzle, cell)
    fixed = santa_joint.candidate(puzzle, cell, plan, trials=1)
    assert santa._replay("result", puzzle, fixed) == old - 1
    # From 1 alone, excluding 2 blocks every nontrivial first operation.
    puzzle = santa._Puzzle([1], frozenset(range(3, 138)), 200)
    code[0][1] = 0
    cell = json.dumps(code)
    assert santa._replay("prior", puzzle, cell) == old
    assert santa_joint.candidate(puzzle, cell, plan, trials=1) is None
