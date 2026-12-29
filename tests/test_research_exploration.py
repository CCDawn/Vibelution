"""Stagnation, bounded rule synthesis and a one-way generalization check."""

import json
from types import SimpleNamespace

import pytest

from core.research.autonomy import exploration
from core.research.kaggle import santa, santa_protocol, santa_synthesis, santa_trials
from core.web.services.team_workflow.kaggle import santa_driver, santa_validation


def test_pivot_in_both_directions_only_on_measured_stalls():
    def row(method, gain=0):
        return {"plan": {"strategy": method}, "gain": gain}

    turn = santa_trials.synthesizing
    assert not turn([])
    assert not turn([row("splice")])
    assert not turn([row("splice", 1), row("scale")])
    assert turn([row("splice"), row("scale")])
    assert turn([row("synthesize", 5), row("synthesize", 1)])
    assert not turn([row("synthesize"), row("synthesize")])
    assert not exploration.stalled([{"gain": -1}])


@pytest.mark.parametrize(
    "rules",
    [
        [],
        ["xx+"],
        ["xxxx++!"],
        ["+xxxx++"],
        ["xxxxxxx"],
        ["xx*xx++", "xx+xx*+"],
        ["xx*x*x+"] * 5,
        [1234567],
        ["eval(x)"],
    ],
)
def test_only_bounded_distinct_compositions_are_admitted(rules):
    with pytest.raises(ValueError):
        santa_protocol.parse(
            "method",
            json.dumps({"strategy": "synthesize", "rules": rules, "note": "ok"}),
        )


def test_blind_authors_must_supply_new_trees(monkeypatch):
    def program(*rules):
        return {"strategy": "synthesize", "rules": list(rules), "note": "预测"}

    history = [{"gain": 1, "plan": program("xx+xx*+")}]
    seen = []

    def ask(run, contexts):
        assert all("plans" not in c for c in contexts.values())
        seen.append(set(contexts))
        if len(seen) == 1:
            return {
                "method": program("xx*xx++", "xx*x*x+"),
                "engineer": program("xx*x+x-", "xx*xx*-"),
            }
        assert "repair" in contexts["method"]
        return {"method": program("xx*xx*+", "xx*xx++")}

    monkeypatch.setattr(santa_driver, "_ask", ask)
    run = SimpleNamespace(record={"recall": history, "history": []})
    answers = santa_driver._propose(
        run, {"history": history, "profile": {"synthesis": True}}
    )
    assert seen == [{"method", "engineer"}, {"method"}]
    assert answers == {"A": program("xx*xx*+"), "B": program("xx*x+x-")}


@pytest.mark.parametrize(
    ("rule", "target"),
    [("xx*xx*+", 58), ("xx*x+x*", 55), ("xxxx*--", 6), ("xx*x-x/", 6), ("xxx/-x*", 10)],
)
def test_generated_edges_obey_arithmetic(rule, target):
    from core.research.kaggle.santa_solver import _Program

    sources = [2, 3, 5, 7, 8]
    edges = santa_synthesis.search(
        target, set(sources), 100, santa_synthesis.compile_rules([rule])
    )
    assert edges
    program = _Program(sources)
    assert program.emit(edges, {target})
    assert (
        santa._replay(
            "p",
            santa._Puzzle(sources, frozenset([target]), 100),
            json.dumps(program.instructions),
        )
        <= 3
    )


def test_paired_and_disjoint():
    for second in ([], [1, 2], [3, 3]):
        with pytest.raises(ValueError):
            exploration.independent([1], second)
    with pytest.raises(ValueError):
        exploration.paired_savings([2], [1, 2])
    stats = exploration.paired_savings([3, 2, 2], [1, 2, 3])
    assert stats == {
        "rows": 3,
        "before": 7,
        "after": 6,
        "saved": 1,
        "improved": 1,
        "worse": 1,
    }


def test_holdout_is_post_selection_scoped_and_never_resampled(tmp_path, monkeypatch):
    sample = santa_trials.proxy()
    state = SimpleNamespace(
        view=SimpleNamespace(source="dataset", runId="d" * 32),
        record={
            "history": [
                {
                    "unique": {"A": 1},
                    "plans": {
                        "A": {"strategy": "synthesize", "rules": ["xx*xx*+"]},
                        "B": {},
                    },
                }
            ]
        },
        save=lambda: None,
        check=lambda: None,
        folder=tmp_path,
        stopped=lambda: False,
    )
    santa_validation.validate(state, sample[0])
    assert "validation" not in state.record
    state.view.source = "proxy"
    seen = []

    def replay(folder, name, plan, _):
        assert state.record["validation"]["protocolHash"]
        seen.append(plan)
        return (folder / name).read_bytes(), []

    monkeypatch.setattr(santa_validation.santa_worker, "run", replay)
    santa_validation.validate(state, sample[0])
    assert len(seen) == 6 and seen[-1] == state.record["history"][0]["plans"]["A"]
    assert (
        state.record["validation"]["saved"] == 0
        and state.record["validation"]["rows"] == 1000
    )
    assert (tmp_path / "validation/puzzles.csv").read_bytes() != sample[0]
    with pytest.raises(ValueError, match="already frozen"):
        santa_validation.validate(state, sample[0])


def test_general_team_prefers_unmeasured_after_plateau_and_preserves_old_prompts(
    monkeypatch,
):
    from core.web.services.team_workflow.autonomous import rounds

    author = SimpleNamespace(candidate="", error="")
    view = SimpleNamespace(rounds=[None], trials=[], engine="formal")
    state = SimpleNamespace(
        view=view,
        pivotEnabled=True,
        recall=[{"candidate": "first", "gain": 0}, {"candidate": "second", "gain": -1}],
    )
    current = SimpleNamespace(proposals=[author, author])
    calls = []
    monkeypatch.setattr(rounds, "_available", lambda _: ["first", "second", "fresh"])

    def record(*args, **kwargs):
        calls.append(kwargs["available"])

    monkeypatch.setattr(rounds, "_ask", record)
    rounds._propose(state, current)
    assert calls == [["fresh"], ["first"]]
    state.pivotEnabled = False
    calls.clear()
    rounds._propose(state, current)
    assert calls == [["fresh", "second"], ["first"]]


def test_compact_rule_equivalence_and_review():
    import itertools

    for ops in itertools.product("+-*/", repeat=3):
        a, b, c = ops
        obj = {"strategy": "synthesize", "rules": ["".join(ops)], "note": "推测"}
        for role, expected in [
            ("method", f"xx{a}xx{b}{c}"),
            ("engineer", f"xx{a}x{b}x{c}"),
        ]:
            plan = santa_protocol.parse(role, json.dumps(obj))
            assert plan["rules"] == [expected]
            assert santa_protocol.parse(role, json.dumps(plan)) == plan
    for rules in (["*x+"], ["**+", "xx*xx*+"], ["+++", "xx+xx++"]):
        with pytest.raises(ValueError):
            santa_protocol.parse("method", json.dumps({**obj, "rules": rules}))

    plan = {"strategy": "synthesize", "rules": ["xx*xx*-"]}
    state = {
        "profile": {"synthesis": True},
        "plans": {"A": plan},
        "history": [
            {"arm": "B", "plan": {"strategy": "scale"}, "gain": 0},
            {"arm": "A", "plan": plan, "gain": 4},
        ],
    }

    def facts(role):
        return json.loads(santa_protocol.prompt(role, state).splitlines()[-1])

    assert facts("critic")["plans"] == {"A": ["((x*x)-(x*x))"]}
    assert facts("engineer")["history"] == []
    assert facts("method")["history"] == [{"arm": "A", "gain": 4, "tried": ["**-"]}]
    assert "plans" not in facts("method")
    assert state["plans"]["A"] == plan and len(state["history"]) == 2


def test_recall_across_failed_batches(tmp_path, monkeypatch):
    import os

    from core.web.services.team_workflow.kaggle import santa_recall

    for i in range(9):
        folder = tmp_path / f"{i:032x}"
        folder.mkdir()
        os.utime(folder, (i, i))
    reads = []

    def prior(run, folder, puzzles):
        i = int(folder.name, 16)
        reads.append(i)
        if i < 5:
            return [{"gain": i}], 10 - i, bytes([10 - i])
        return None

    monkeypatch.setattr(santa_recall, "_prior", prior)
    monkeypatch.setattr(santa, "merge", lambda p, items: min(items))
    monkeypatch.setattr(santa, "evaluate", lambda p, x: SimpleNamespace(score=x[0]))
    run = SimpleNamespace(
        home=tmp_path, folder=tmp_path / "now", check=lambda: None, record={}
    )
    assert santa_recall.recall(run, b"", bytes([20]), 20) == bytes([6])
    assert reads == list(range(8, 0, -1))
    assert run.record["resumedFrom"] == f"{4:032x}"
    assert run.record["recall"] == [{"gain": i} for i in range(1, 5)]


@pytest.mark.parametrize("role", ["method", "engineer"])
def test_every_three_operator_proposal_has_one_canonical_form(role):
    """Round-trip each printed role template, including the two rejected proposals."""
    import itertools

    for a, b, c in itertools.product("+-*/", repeat=3):
        if role == "method":
            printed, expected = f"(x{a}x){c}(x{b}x)", f"xx{a}xx{b}{c}"
        else:
            printed, expected = f"((x{a}x){b}x){c}x", f"xx{a}x{b}x{c}"
        for expr in (a + b + c, printed, f"({printed})", expected):
            proposal = {"strategy": "synthesize", "rules": [expr], "note": "test"}
            answer = santa_protocol.parse(role, json.dumps(proposal))
            assert answer["rules"] == [expected]
        duplicate = {
            "strategy": "synthesize",
            "rules": [printed, expected],
            "note": "test",
        }
        with pytest.raises(ValueError):
            santa_protocol.parse(role, json.dumps(duplicate))


def test_small_gains_do_not_starve_the_untried_family():
    def row(name, gain):
        return {"plan": {"strategy": name}, "gain": gain, "unique": gain}

    def preferred(log):
        return [
            prompt.split("。")[0] for prompt in santa_trials.directions(log).values()
        ]

    assert preferred([]) == ["优先 splice", "优先 scale"]
    for a, b in ((743, 2), (6, 0)):
        log = [row("splice", a), row("scale", b)]
        assert preferred(log) == preferred(log[::-1]) == ["优先 radix", "优先 splice"]
    assert preferred([row("scale", 9), row("splice", 4)]) == [
        "优先 radix",
        "优先 scale",
    ]
    assert preferred([row("radix", 500), row("splice", 1)]) == [
        "优先 scale",
        "优先 radix",
    ]
    assert santa_trials.synthesizing([row("splice", 0), row("scale", 0)])
