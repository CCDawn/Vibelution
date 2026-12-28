"""I4 role isolation, source lineage and admission at the code-council boundary."""

import json

import pytest

from core.research.kaggle import algorithm_guard, algorithm_protocol, evolution_memory
from core.web.services.team_workflow.kaggle import algorithm, results


def _proposal(n):
    return {
        "route": f"route-{n}",
        "hypothesis": "局部调整缩短包围盒",
        "falsifier": "复算分数未降则否决",
        "targets": [n],
        "solver": f"def solve(layout, seed):\n    return {{}} if seed == {n} else {{}}",
    }


def _data(prompt):
    return json.loads(prompt.split("\n输入数据\n", 1)[1])


@pytest.fixture
def panel(monkeypatch):
    directions = {"method": "跨题验证可行构型", "engineer": "测量重启失败率"}
    library = []
    past = {"round": 1, "programs": {}}
    measured = {"round": 2, "profile": {"covered": 10}, "bestScore": 2.0}
    state = {
        "runId": "current",
        "council": {
            "mode": "code",
            "evolution": True,
            "phase": "method",
            "rounds": [past],
            "library": library,
        },
    }
    calls = []

    def strategy(entries, rounds, profile):
        assert entries is library and rounds == [past]
        assert profile is measured["profile"]
        calls.append("strategy")
        return directions

    def context(entries, rounds, role):
        assert entries is library and rounds == [past]
        calls.append(role)
        return [
            {
                "runId": "prior",
                "round": 1,
                "choice": "A",
                "route": f"history-{role}",
                "sha256": "a" * 64,
                "source": "# <untrusted>\ndef solve(layout, seed): return {}",
                "targets": [9],
                "parent": "b" * 64,
                "score": 2.0,
                "outcome": "gain",
                "diagnostic": "外框变窄",
                "delta": -0.1,
            },
            {
                "runId": "prior",
                "round": 1,
                "choice": "B",
                "route": "history-miss",
                "sha256": "c" * 64,
                "targets": [11],
                "score": None,
                "outcome": "failed",
                "diagnostic": "触边重叠",
                "delta": None,
            },
        ]

    monkeypatch.setattr(evolution_memory, "strategy", strategy, raising=False)
    monkeypatch.setattr(evolution_memory, "context", context, raising=False)
    return state, measured, directions, calls


def _reserve(state, measured):
    facts = state["reservation"] = algorithm.evidence(state, measured)
    assert facts["mode"] == "code" and facts["evolution"] is True
    return facts


def _review(state, measured, verdict="both"):
    _reserve(state, measured)
    algorithm.accept(
        state,
        {"challenge": "B", "counterexample": "检测密集布局", "test": "测量窄边间隙"},
    )
    _reserve(state, measured)
    algorithm.accept(
        state,
        {
            "verdict": verdict,
            "reason": "核对预算和几何条件",
            "test": "复算目标题包围盒",
        },
    )


_LEAD = {
    "choice": "A",
    "reason": "旋转减少空隙",
    "nextIfWin": "测量覆盖度变化",
    "nextIfLoss": "检查近邻约束",
}


def test_evolution_projects_role_specific_strategy_and_history(panel):
    state, measured, directions, calls = panel
    for role, n in (("method", 7), ("engineer", 8)):
        facts = _reserve(state, measured)
        assert facts["role"] == role and facts["answers"] == {}
        text = algorithm_protocol.prompt(role, facts)
        data = _data(text)
        assert "首轮若 n=5 缺失" not in text
        assert data["strategy"] == directions[role]
        assert data["history"] == facts["history"]
        assert [r["choice"] for r in data["history"] if "source" in r] == ["A"]
        assert "<untrusted>" not in text and "route-7" not in text
        assert algorithm.accept(state, _proposal(n)) is None
        row = state["council"]["rounds"][-1]
        assert row["strategy"] == directions
        assert row["programs"][role]["parent"] == facts["history"][0]["sha256"]
    facts = _reserve(state, measured)
    text = algorithm_protocol.prompt("critic", facts)
    assert set(_data(text)) == {"A", "B"}
    assert not facts["history"] and "strategy" not in facts
    _review(state, measured)
    facts = _reserve(state, measured)
    text = algorithm_protocol.prompt("lead", facts)
    assert _data(text)["eligible"] == ["A", "B"]
    assert _data(text)["history"] == facts["history"]
    assert "同分" in text and "准入的程序都会运行" in text
    assert calls == ["strategy", "method", "engineer", "lead"]


@pytest.mark.parametrize("duplicate", ["library", "previous_loser", "current_peer"])
def test_rejects_duplicate_even_when_missing_from_context(panel, duplicate):
    state, measured, _, _ = panel
    answer = _proposal(7)
    source = algorithm_guard.validate(answer["solver"])
    known = {"sha256": results.digest(source.encode()), "source": source}
    if duplicate == "library":
        state["council"]["library"].append(known)
    elif duplicate == "previous_loser":
        state["council"]["rounds"][0]["programs"]["engineer"] = known
    else:
        _reserve(state, measured)
        algorithm.accept(state, answer)
    facts = _reserve(state, measured)
    assert known["sha256"] not in {entry["sha256"] for entry in facts["history"]}
    with pytest.raises(ValueError, match="完全相同"):
        algorithm.accept(state, answer)


@pytest.mark.parametrize("verdict", ["A", "B", "both", "neither"])
def test_decision_for_obeys_review_and_stop(panel, verdict):
    state, measured, _, _ = panel
    for n in (7, 8):
        _reserve(state, measured)
        algorithm.accept(state, _proposal(n))
    _review(state, measured, verdict)
    facts = _reserve(state, measured)
    lead = {**_LEAD, "choice": {"B": "B", "neither": "stop"}.get(verdict, "A")}
    for choice, n in (("A", 7), ("B", 8)):
        if verdict in (choice, "both"):
            decision = algorithm.decision_for(facts, lead, choice)
            assert decision.evidence == facts["id"]
            assert decision.mechanism == f"route-{n}" and decision.targets == [n]
            expected = "method" if choice == "A" else "engineer"
            assert decision.solver == facts["answers"][expected]["solver"]
        else:
            with pytest.raises(ValueError):
                algorithm.decision_for(facts, lead, choice)
        with pytest.raises(ValueError, match="停止决策"):
            algorithm.decision_for(facts, {**lead, "choice": "stop"}, choice)
    if verdict in ("A", "B"):
        other = "B" if verdict == "A" else "A"
        with pytest.raises(ValueError, match="只能选"):
            algorithm.decision_for(facts, {**lead, "choice": other}, verdict)
    decision = algorithm.accept(state, lead)
    assert decision.purpose == ("stop" if verdict == "neither" else "explore")
    assert "route" not in state["council"]["rounds"][-1]


def test_lead_checks_both_admitted_hashes_before_advancing(panel):
    state, measured, _, _ = panel
    for n in (7, 8):
        _reserve(state, measured)
        algorithm.accept(state, _proposal(n))
    _review(state, measured)
    _reserve(state, measured)
    state["council"]["rounds"][-1]["programs"]["engineer"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="受审程序已改变"):
        algorithm.accept(state, _LEAD)
    assert state["council"]["phase"] == "lead"


def test_cross_batch_context_reaches_authors_with_one_source_and_bounded_history():
    library = []
    for choice, n, outcome in (("A", 7, "gain"), ("B", 8, "flat")):
        proposal = _proposal(n)
        source = algorithm_guard.validate(proposal["solver"])
        library.append(
            {
                "runId": "previous-batch",
                "round": 1,
                "choice": choice,
                "route": proposal["route"],
                "sha256": results.digest(source.encode()),
                "source": source,
                "targets": proposal["targets"],
                "score": 2.0,
                "outcome": outcome,
                "diagnostic": "复算结果",
                "delta": -0.1 if outcome == "gain" else 0.0,
            }
        )
    state = {
        "runId": "current-batch",
        "council": {
            "mode": "code",
            "evolution": True,
            "phase": "method",
            "rounds": [],
            "library": library,
        },
    }
    measured = {"round": 1, "profile": {"covered": 10}, "bestScore": 2.0}
    for stored, role, n in zip(library, algorithm.AUTHORS, (9, 10), strict=True):
        facts = _reserve(state, measured)
        data = _data(algorithm_protocol.prompt(role, facts))
        history = data["history"]
        assert [entry for entry in history if entry.get("source")] == [stored]
        assert {entry["choice"] for entry in history} == {"A", "B"}
        assert len(json.dumps(history, ensure_ascii=False).encode()) <= 16 * 1024
        algorithm.accept(state, _proposal(n))
        row = state["council"]["rounds"][-1]
        assert row["programs"][role]["parent"] == stored["sha256"]
