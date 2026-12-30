"""Exercise the bounded net savings search without any competition data."""

import json

import pytest

from core.research.kaggle import santa, santa_joint, santa_protocol, santa_rewrite


def recipe(strategy):
    return {"strategy": strategy, "radices": [2, 3, 4], "order": "desc", "reuse": True}


@pytest.mark.skipif(not santa_joint.available(), reason="native calculator worker")
@pytest.mark.parametrize("name", ["exchange", "cut"])
def test_new_shared_value_actually_pays_for_two_omissions(name):
    puzzle = santa._Puzzle([2, 3], frozenset({7}), 40)
    cell = json.dumps([["+", 0, 1, 2], ["*", 2, 0, 3], ["-", 3, 1, 4]])
    new = santa_joint.candidate(puzzle, cell, recipe(name + "_short"))
    assert new is not None
    assert santa._replay("new", puzzle, new) == 2
    a, b = [set(santa_rewrite._values(puzzle, text)) for text in (cell, new)]
    assert len(a - b) == 2 and len(b - a) == 1
    for kind in ("exchange", "linked", "split", "cut", "complement", "cone"):
        assert santa_joint.candidate(puzzle, new, recipe(kind + "_short")) is None


def test_disjoint_length_bands_and_strict_recipes():
    for kind in ("exchange", "linked", "split", "cut", "complement", "cone"):
        for band in ("short", "long"):
            plan = {**recipe(kind + "_" + band), "note": "净节步"}
            assert santa_protocol.parse("method", json.dumps(plan)) == plan
            assert santa_joint.selected(128, plan["strategy"]) == (band == "short")
            assert santa_joint.selected(129, plan["strategy"]) == (band == "long")
            assert not santa_joint.selected(321, plan["strategy"])
    with pytest.raises(ValueError):
        santa_protocol.parse("method", json.dumps(dict(recipe("exchange"), note="x")))


@pytest.mark.skipif(not santa_joint.available(), reason="native calculator worker")
@pytest.mark.parametrize("family", ["linked", "split", "complement"])
def test_two_helpers_must_save_multiple_old_values(family):
    puzzle = santa._Puzzle([2, 3], frozenset({840}), 10**18)
    code = [["+", i, x, i + 1] for i, x in enumerate([1, 1, 0, 2, 4, 0], 1)]
    cell = json.dumps([*code, ["*", 7, 6, 8]])
    evidence = {} if family == "complement" else None
    new = santa_joint.candidate(
        puzzle, cell, recipe(family + "_short"), trials=512, evidence=evidence
    )
    assert santa._replay("new", puzzle, new) < santa._replay("old", puzzle, cell)
    a, b = [santa_rewrite._values(puzzle, text) for text in (cell, new)]
    helpers = b.keys() - a.keys()
    assert len(helpers) == 2 and len(a.keys() - b.keys()) >= 3
    if evidence is not None:
        assert evidence["feasible"] == evidence["allocated"] == 1
        assert evidence["pairPool"] >= evidence["screened"] >= evidence["passed"] > 0
        assert evidence["witnesses"] == sum(
            evidence[x] for x in ("unreachable", "unused", "noGain", "feasible")
        )
        return
    assert any(helpers.intersection(b[k][1:]) for k in helpers) == (family == "linked")


def test_director_retires_mechanism_and_respects_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from core.research.kaggle import santa_trials
    from core.web.services.team_workflow.kaggle import (
        santa_director,
        santa_driver,
        santa_native,
        santa_research,
    )

    puzzles, programs = santa_trials.proxy()
    settings = {
        "model": "gpt-6.3-astra",
        "effort": "xhigh",
        "goalBelow": 1,
        "netSearch": True,
        "brief": "",
    }
    run = SimpleNamespace(
        home=tmp_path,
        folder=tmp_path / "round",
        view=santa_research.Status(source="dataset"),
        scope=SimpleNamespace(teamId="test"),
        bindings={},
        record={"director": settings, "calls": [], "history": []},
        check=lambda: None,
        stopped=lambda: False,
        save=lambda: None,
    )
    run.folder.mkdir()
    options = []

    def call(args, prompt, schema, stopped):
        facts = json.loads(prompt.splitlines()[-1])
        if "family" in schema["properties"]:
            families = facts["families"][1:]
            options.append(families)
            answer = {
                "family": families[0],
                "method": "长",
                "engineer": "短",
                "note": "换方向",
                "falsifier": "净收益",
            }
        else:
            assert facts["facts"] == {
                "tested": ["A", "B"],
                "samples": 1000,
                "improved": 0,
                "worse": 0,
            }
            assert facts.get("nextDirections", []) == (
                options[-1][1:] if len(options) < 3 else []
            )
            choice = "continue" if facts.get("nextDirections") else "stop"
            if choice == "stop":
                assert schema["properties"]["choice"]["enum"] == ["stop"]
            answer = {
                "choice": choice,
                "note": "切换",
                "falsifier": "省一步",
                "evidence": facts["facts"],
            }
        return json.dumps(answer), {"usageKnown": True}

    def member(role, context, **kwargs):
        family = context["profile"]["netSearch"]
        item = {
            "method": recipe(family + "_long"),
            "engineer": recipe(family + "_short"),
            "critic": {"challenge": "A"},
            "reviewer": {"verdict": "both"},
        }[role]
        assert family in santa_protocol.prompt(role, context)
        return {**item, "note": "净测试"}, {}, ""

    monkeypatch.setattr(santa_joint, "available", lambda: True)
    monkeypatch.setattr(santa_director, "_call", call)
    monkeypatch.setattr(santa_native, "ask", member)
    monkeypatch.setattr(
        santa_driver.santa_worker, "run", lambda *args: (programs, [0, 1])
    )
    santa_driver.execute(run, puzzles, programs)
    assert options == [
        [
            "exchange",
            "linked",
            "split",
            "schedule",
            "cut",
            "frontier",
            "complement",
            "pressure",
            "cone",
        ],
        [
            "linked",
            "split",
            "schedule",
            "cut",
            "frontier",
            "complement",
            "pressure",
            "cone",
        ],
        ["split", "schedule", "cut", "frontier", "complement", "pressure", "cone"],
    ]
    assert run.view.calls == 18 and run.view.submissionEligible is False
    assert santa_director.directions(santa_driver.santa_recall.brief(run)) == [
        "cut",
        "complement",
        "cone",
    ]
    assert [r.choice for r in run.view.rounds] == ["continue", "continue", "stop"]


@pytest.mark.parametrize(
    "band",
    ["schedule_forward", "schedule_backward", "frontier_local", "frontier_pressure"],
)
def test_duplicate_can_be_shared_without_new_values(band, monkeypatch):
    puzzle = santa._Puzzle([2, 3], frozenset({10, 15}), 40)
    cell = json.dumps([["+", 0, 1, 2], ["*", 2, 0, 2], ["+", 0, 1, 1], ["+", 2, 1, 1]])
    plan = recipe(band)
    assert (
        santa_protocol.parse("method", json.dumps(dict(plan, note="去重")))["strategy"]
        == plan["strategy"]
    )
    assert santa._replay("old", puzzle, cell) == 4
    monkeypatch.setattr(santa, "_REGISTERS", 3)
    new = santa_joint.candidate(puzzle, cell, plan)
    assert santa._replay("new", puzzle, new) == 3
    assert santa_rewrite._values(puzzle, cell) == santa_rewrite._values(puzzle, new)
    assert santa_joint.candidate(puzzle, new, plan) is None


def test_measured_pairs_survive_cross_batch_recall():
    from types import SimpleNamespace

    from core.web.services.team_workflow.kaggle import santa_director, santa_recall

    run = SimpleNamespace(record={"director": {"netSearch": True}})
    old = [{"plan": recipe("joint"), "gain": 7}]
    rows = [{"plan": recipe(s), "gain": 0} for s in santa_joint.EXCHANGES]
    known = santa_recall._window(run, old + rows[:6])
    assert len(known) == 6
    assert santa_director.directions(known) == ["cut", "complement", "cone"]
    assert santa_director.directions(known, repeat=True) == [
        "schedule",
        "cut",
        "frontier",
        "complement",
        "pressure",
        "cone",
    ]
    assert (
        santa_director.directions(santa_recall._window(run, known + rows), repeat=True)
        == []
    )


@pytest.mark.parametrize("mode", ["local", "pressure"])
def test_beam_reserves_write_slot_and_can_abandon_original_order(mode, monkeypatch):
    monkeypatch.setattr(santa, "_REGISTERS", 3)
    puzzle = santa._Puzzle([2, 3, 7], frozenset({15, 27}), 100)
    graph = {5: ("+", 2, 3), 9: ("+", 2, 7), 15: ("*", 3, 5), 27: ("*", 9, 3)}
    plan = recipe("frontier_" + mode)
    # First step would overwrite an input still needed later. Start with 9 instead.
    new = santa_joint._frontier(puzzle, graph, plan, 8)
    assert santa._replay("ok", puzzle, new) == 4
    blocked = {5: ("+", 2, 3), 9: ("+", 2, 7), 10: ("+", 3, 7)}
    blocked_puzzle = santa._Puzzle([2, 3, 7], frozenset(blocked), 100)
    assert santa_joint._frontier(blocked_puzzle, blocked, plan, 8) is None


@pytest.mark.skipif(not santa_joint.available(), reason="native calculator worker")
@pytest.mark.parametrize("mode", ["move", "rewire"])
def test_complete_order_repair_does_not_overwrite_live_inputs(mode):
    puzzle = santa._Puzzle(
        list(range(2, 49)),
        frozenset({143, 94, 142, *(i * 48 for i in range(2, 48))}),
        4096,
    )
    # Recomputing 95 frees a slot for 94. Deduplication alone would require
    # a 49th register until a source's last use has been moved earlier.
    cell = json.dumps(
        [
            ["+", 45, 46, 47],
            ["+", 47, 46, 47],
            ["+", 44, 46, 47],
            ["+", 45, 46, 47],
            ["+", 47, 45, 47],
            *[["*", i, 46, i] for i in range(46)],
        ]
    )
    evidence = {}
    assert santa._replay("old", puzzle, cell) == 51
    new = santa_joint.candidate(
        puzzle, cell, recipe("pressure_" + mode), trials=2, evidence=evidence
    )
    assert santa._replay("new", puzzle, new) <= 50
    assert evidence["initialPeak"] == 49 and evidence["bestPeak"] <= 48
    assert evidence["initialBlocked"] == 2 and evidence["bestBlocked"] == 0
    assert evidence["firstOverflow"] == 2 and evidence["moves"] > 0
    assert mode == "rewire" or not evidence["edgeChanges"]


@pytest.mark.skipif(not santa_joint.available(), reason="native calculator worker")
def test_worker_reports_separate_from_replayed_csv(tmp_path):
    import csv

    from core.research.kaggle import santa_worker
    from core.web.services.team_workflow.kaggle import santa_driver

    with (
        (tmp_path / "puzzles.csv").open("w", newline="") as inputs,
        (tmp_path / "ref.csv").open("w", newline="") as outputs,
    ):
        data, ref = csv.writer(inputs), csv.writer(outputs)
        data.writerow(santa._PUZZLE_HEADER)
        ref.writerow(santa._PROGRAM_HEADER)
        for key in santa._SCORED_IDS:
            data.writerow([key, "[2,3]", "[10,15]", 40, 48])
            ref.writerow(
                [
                    key,
                    json.dumps(
                        [["+", 0, 1, 2], ["*", 2, 0, 2], ["+", 0, 1, 1], ["+", 2, 1, 1]]
                    ),
                ]
            )
    evidence = {}
    result, _ = santa_worker.run(
        tmp_path, "ref.csv", recipe("pressure_move"), lambda: False, evidence=evidence
    )
    assert santa.evaluate((tmp_path / "puzzles.csv").read_bytes(), result).score == 3000
    row = {"eligibleRows": 1000, "shorter": 1000}
    santa_driver._search(row, "pressure", evidence)
    assert row["search"]["accepted"] == 1000
    with pytest.raises(ValueError):
        santa_driver._search(row, "pressure", dict(evidence, accepted=999))


@pytest.mark.skipif(not santa_joint.available(), reason="native calculator worker")
@pytest.mark.parametrize("reuse", [False, True])
def test_cone_keeps_the_exit_and_discards_only_private_predecessors(reuse):
    # (3*3)*4 - (2/2) can be replaced by (2+3)*(3+4). Keep a downstream
    # consumer so an identity using that consumer must not be accepted.
    code = [
        ["*", 1, 1, 3],
        ["*", 3, 2, 4],
        ["/", 0, 0, 5],
        ["-", 4, 5, 6],
        ["+", 6, 1, 7],
    ]
    cell = json.dumps(code)
    plan = dict(recipe("cone_short"), reuse=reuse)
    p = santa._Puzzle([2, 3, 4], frozenset({35, 38}), 200)
    evidence = {}
    assert santa._replay("old", p, cell) == 5
    alt = santa_joint.candidate(p, cell, plan, evidence=evidence)
    assert santa._replay("new", p, alt) == 4
    assert {35, 38} <= santa_rewrite._values(p, alt).keys()
    assert evidence["feasible"] == evidence["allocated"] == 1
    assert evidence["matched"] == 1 + evidence["blocked"]
    assert evidence["oneNew"] == 0
    # The same values, but all intermediate outputs are required too.
    required = santa._Puzzle([2, 3, 4], frozenset({1, 9, 36, 35, 38}), 200)
    assert santa_joint.candidate(required, cell, plan) is None


@pytest.mark.skipif(not santa_joint.available(), reason="native calculator worker")
def test_cone_counts_but_does_not_use_circular_or_removed_operands():
    puzzle = santa._Puzzle([2, 3], frozenset({840}), 10**18)
    code = [["+", i, x, i + 1] for i, x in enumerate([1, 1, 0, 2, 4, 0], 1)]
    cell = json.dumps([*code, ["*", 7, 6, 8]])
    assert santa._replay("old", puzzle, cell) == 7
    report = {}
    assert (
        santa_joint.candidate(puzzle, cell, recipe("cone_short"), evidence=report)
        is None
    )
    assert report["regions"] == 2 and report["matched"] == report["blocked"] > 0
    assert report["feasible"] == 0


@pytest.mark.skipif(not santa_joint.available(), reason="native calculator worker")
def test_cone_reverse_subtraction_single_helper():
    puzzle = santa._Puzzle([2, 3], frozenset({7}), 40)
    cell = json.dumps([["+", 0, 1, 2], ["*", 2, 0, 3], ["-", 3, 1, 4]])
    report = {}
    alt = santa_joint.candidate(puzzle, cell, recipe("cone_short"), evidence=report)
    assert santa._replay("new", puzzle, alt) == 2 and report["oneNew"] == 1


@pytest.mark.parametrize("net,count", [(True, 5), (False, 4)])
def test_fifth_replayed_run_can_retire_an_arm_but_not_supply_a_program(
    tmp_path, monkeypatch, net, count
):
    import os
    from types import SimpleNamespace

    from core.web.services.team_workflow.kaggle import santa_recall

    run = SimpleNamespace(
        home=tmp_path,
        folder=tmp_path / "next",
        record={"director": {"netSearch": net}},
        check=lambda: None,
    )
    folders = []
    for i in range(7):
        f = tmp_path / f"{i:032x}"
        f.mkdir()
        os.utime(f, (100 + i, 100 + i))
        folders.append(f)

    def prior(run, folder, puzzles):
        i = folders.index(folder)
        if i == 0:
            return None, 10, b"other baseline"
        if i == 1:
            raise ValueError("mismatched artifact")
        return (
            [
                {
                    "plan": recipe(santa_joint.EXCHANGES[i]),
                    "gain": 0,
                    "unique": 0,
                    "source": folder.name,
                    "round": 1,
                    "arm": "A",
                }
            ],
            10 if i == 2 else 100,
            b"old",
        )

    monkeypatch.setattr(santa_recall, "_prior", prior)
    monkeypatch.setattr(santa_recall.experience, "window", lambda rows: rows)
    original = b"current"
    assert santa_recall.recall(run, b"data", original, 100) is original
    assert [x["source"] for x in run.record["recall"]] == [
        f.name for f in folders[-count:]
    ]
    assert run.record["resumedFrom"] is None
