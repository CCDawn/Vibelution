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
