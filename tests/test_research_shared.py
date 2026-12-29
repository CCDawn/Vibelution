import json

import pytest

from core.research.autonomy import quality
from core.research.kaggle import santa, santa_protocol, santa_shared, santa_trials


def test_budget_preserves_latest_unique_gain_and_explores_an_untried_alternative():
    options = ["weak", "better", "new", "old"]
    observations = [("old", 900), ("weak", 0), ("better", 15), ("old", 0)]
    assert quality.allocate_pair(options, observations) == ["new", "better"]
    assert quality.allocate_pair(options, observations + [("new", 7)]) == [
        "new",
        "better",
    ]
    assert quality.allocate_pair(options, observations + [("new", 0)]) == [
        "weak",
        "better",
    ]
    assert quality.allocate_pair(options, [("not-offered", 200)]) == options[:2]
    assert options == ["weak", "better", "new", "old"]


def test_long_programs_can_try_a_new_method_without_dropping_the_productive_one():
    history = [
        {"plan": {"strategy": "scale"}, "gain": 200, "unique": 0},
        {"plan": {"strategy": "radix"}, "gain": 42, "unique": 41},
    ]
    hints = santa_trials.directions(history, long_programs=True)
    assert hints["method"].startswith("优先 pool。")
    assert hints["engineer"].startswith("优先 radix。")
    assert "pool" not in str(santa_trials.directions(history))
    plan = {
        "strategy": "pool",
        "radices": [3, 7, 17],
        "reuse": True,
        "order": "desc",
        "note": "复用",
    }
    assert santa_protocol.parse("engineer", json.dumps(plan)) == plan


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("reuse", [False, True])
def test_shared_replay_under_register_pressure_and_hard_value_limit(order, reuse):
    puzzle = santa._Puzzle(
        [1205, 1563], frozenset(999999997 - 71 * i for i in range(32)), 999999997
    )
    cell = santa_shared.candidate(puzzle, (7, 9, 23), order, reuse, 4096)
    length = santa._replay("check", puzzle, cell)
    assert 32 <= length < 4096
    assert santa_shared.candidate(puzzle, (7, 9, 23), order, reuse, length) is None


def test_shared_reverse_difference_keeps_operands_in_order():
    recipe = santa_shared._recipe(95, {1, 2, 3, 100}, 100)
    assert recipe[95] == ("-", 100, 5)
    assert (
        santa_shared.candidate(
            santa._Puzzle([1], frozenset({2}), 2), (32,), "asc", True, 1
        )
        is None
    )


def test_trim_preserves_first_hits_across_overwrite_and_discards_unused_constants():
    puzzle = santa._Puzzle([1], frozenset({2, 3, 6}), 6)
    steps = [("+", 0, 0, 1), ("+", 1, 1, 2), ("+", 1, 0, 0), ("*", 0, 1, 1)]
    kept = santa_shared._trim(steps, puzzle)
    assert kept == [steps[0], steps[2], steps[3]]
    assert santa._replay("trim", puzzle, json.dumps(kept)) == 3


def test_link_two_private_helpers_via_one_shared_result():
    from core.research.kaggle import santa_relink

    puzzle = santa._Puzzle([1, 5, 7], frozenset({11, 13}), 50)
    cell = json.dumps([["+", 1, 1, 3], ["+", 3, 0, 4], ["+", 1, 2, 3], ["+", 3, 0, 4]])
    assert santa._replay("old", puzzle, cell) == 4
    result = santa_relink.candidate(puzzle, cell, (5, 7), "asc", True, 4)
    assert santa._replay("new", puzzle, result) == 3
    assert santa_trials.directions([], public=True)["method"].startswith(
        "优先 relink。"
    )


def test_public_start_binds_operator_data_and_content_before_any_model_call(tmp_path):
    from types import SimpleNamespace

    from core.research.kaggle import study_store
    from core.research.kaggle.channels import digest
    from core.web.services.team_workflow.kaggle import santa_recall

    ids = santa._SCORED_IDS
    puzzles = (
        "id,starting_values,targets,value_limit,registers\n"
        + "".join(f"{i},[1],[2],9,48\n" for i in ids)
    ).encode()

    def csv(program):
        cell = json.dumps(program).replace('"', '""')
        return ("id,program\n" + "".join(f'{i},"{cell}"\n' for i in ids)).encode()

    public = csv([["+", 0, 0, 1]])
    sample = csv([["+", 0, 0, 1], ["*", 0, 1, 1]])
    record = {
        "scope": {"teamId": "a"},
        "owner": "a",
        "sourceId": "q",
        "snapshotId": "s",
        "evaluator": santa.EVALUATOR,
    }
    run = SimpleNamespace(home=tmp_path, record=record.copy(), view=SimpleNamespace())
    key = digest(puzzles)
    meta = {
        **record,
        "puzzles": key,
        "sha256": digest(public),
        "steps": 1000,
        "dataset": "user/set/versions/1",
        "license": "CC0",
    }
    path = tmp_path / f"public-{key}.json"
    artifact = tmp_path / f"public-{digest(public)}.csv"
    assert santa_recall.public_start(run, puzzles, sample) is sample
    artifact.write_bytes(public)
    for tampered in (
        {"steps": 0},
        {"owner": "b"},
        {"puzzles": "x"},
        {"dataset": "../evil"},
    ):
        study_store.write(path, {**meta, **tampered})
        with pytest.raises(ValueError):
            santa_recall.public_start(run, puzzles, sample)
    study_store.write(path, meta)
    assert (
        santa.evaluate(puzzles, santa_recall.public_start(run, puzzles, sample)).score
        == 1000
    )
    assert run.view.publicSteps == 1000
    artifact.write_bytes(sample)
    with pytest.raises(ValueError, match="摘要"):
        santa_recall.public_start(run, puzzles, sample)
