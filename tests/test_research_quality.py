"""Evidence conflicts, selective recovery, protocol boundaries and blind rotation."""

import json
from types import SimpleNamespace

import pytest

from core.research.autonomy import benchmarks, quality
from core.research.kaggle import santa_protocol
from core.web.services.team_workflow.autonomous import advice, checkpoints, formation
from core.web.services.team_workflow.generic import native
from core.web.services.team_workflow.kaggle import (
    native_run,
    santa_driver,
    santa_native,
    santa_research,
)
from tests.test_autonomy_formal import drive, engine, lab, launch, roster, runtime  # noqa: F401


def test_replay_count_direction_and_independent_samples():
    for domain, name in (("retrieval", "bm25"), ("compression", "xz-6")):
        rows = {}
        t = benchmarks.evaluate(domain, name, sample_results=rows)
        assert benchmarks.review(domain, [t], sample_results=rows)[0] != "reject"
        facts = benchmarks.decision_facts(domain, [t], rows)
        assert facts["samples"] == len(rows[name])
        rows[name][0] += 1
        assert benchmarks.review(domain, [t], sample_results=rows)[0] == "reject"
        rows[name].pop()
        assert benchmarks.review(domain, [t], sample_results=rows)[0] == "reject"
    assert quality.facts(["A"], [3, 2, 1], [2, 2, 3]) == {
        "samples": 3,
        "tested": ["A"],
        "improved": 1,
        "worse": 1,
    }
    with pytest.raises(ValueError):
        quality.facts(["A"], [1], [])


def test_exact_shapes_and_ambiguous_evidence():
    def parse(rule):
        return santa_protocol.parse(
            "method",
            json.dumps({"strategy": "synthesize", "rules": [rule], "note": "规则"}),
        )["rules"]

    assert parse("(x*x)-(x-x)") == parse("((x*x)-(x-x))") == ["xx*xx--"]
    for invalid in ("(x*x)-(x-y)", "((x*x)-x)-x", "eval(x)", "((x*x)-(x-x)"):
        with pytest.raises(ValueError):
            parse(invalid)
    facts = quality.facts(["B"], [2], [1])
    reply = {
        "choice": "stop",
        "note": "有退化风险",
        "evidence": dict(facts, falsifier="独立样本全部改善"),
    }
    result = santa_protocol.parse("lead", json.dumps(reply))
    assert quality.grounded(result, facts)
    assert not quality.grounded(result, dict(facts, samples=True))
    assert not quality.grounded(result, dict(facts, tested=["A"]))
    with pytest.raises(ValueError):
        santa_protocol.parse("lead", json.dumps(dict(reply, falsifier="相反")))


def test_prioritize_different_mechanism_and_model(lab):  # noqa: F811
    h = [{"candidate": "zlib-1"}, {"candidate": "bz2-9"}]
    assert (
        quality.prefer_unseen(
            ["zlib-9", "xz-6"], h, lambda c: benchmarks.mechanism("compression", c)
        )[0]
        == "xz-6"
    )
    plan = launch().plan
    pins = {m.agentId + "-model": "a" for m in plan.members + plan.pool}
    pins["c2-model"] = "b"
    assert formation.assign_round(plan, [], pins=pins).critic.agentId == "c2"


@pytest.mark.parametrize("failure", ["invalid_decision", "output_truncated"])
def test_one_repair_only_preserves_sibling_and_budget(
    engine,  # noqa: F811
    lab,  # noqa: F811
    monkeypatch,
    failure,
):
    run = launch()
    snapshot = native.snapshot
    first = []

    def observed(a):
        if not first:
            first.append(a["turnId"])
        if a["turnId"] == first[0]:
            if failure == "invalid_decision":
                return {
                    **snapshot(a),
                    "assistantText": '{"reason":"' + "长" * 161 + '"}',
                }
            return {
                "terminal": True,
                "completionSource": "turn_journal",
                "terminalStatus": "failed_runtime",
                "turnId": a["turnId"],
            }
        return snapshot(a)

    monkeypatch.setattr(native, "snapshot", observed)
    monkeypatch.setattr(
        native,
        "_detail",
        lambda a, **_: {
            "lastTurnError": {
                "turnId": a["turnId"],
                "reasonDetail": "output_truncated: limit",
            }
        },
    )
    done = drive(engine)
    assert done.status == "completed", done.reason
    assert done.modelCalls == len(lab.calls) == 7 and len(done.rounds) == 1
    attempts = checkpoints.read("lab", run.runId).turns
    (failed,) = [a for a in attempts.values() if a.get("failure")]
    assert (
        failed["failure"] == failure
        and attempts[failed["retry"]]["agentId"] == failed["agentId"]
    )
    assert len([k for k in attempts if k.endswith(":repair")]) == 1


def test_conflicting_decision_gets_independent_review_and_cannot_lift_stop(
    engine,  # noqa: F811
    lab,  # noqa: F811
    monkeypatch,
):
    launch()
    request = advice.request
    seen = []

    def respond(state, role, agent, prompt, pin):
        if role == "1:decide:reviewer":
            seen.append(agent)
            return {
                "vote": "pass",
                "continue": True,
                "evidence": json.loads(prompt.split("\n", 1)[1])["facts"],
                "reason": "复测",
                "falsifier": "回放不符",
            }
        reply = request(state, role, agent, prompt, pin)
        if reply and role == "1:decide:lead":
            reply["evidence"]["samples"] += 1
            reply["continue"] = False
        return reply

    monkeypatch.setattr(advice, "request", respond)
    v = drive(engine)
    assert v.status == "completed" and len(v.rounds) == 1 and seen == ["id-reviewer"]
    assert "独立复核" in v.rounds[0].reason


def test_santa_failure_proof_and_no_unknown_replay(monkeypatch):
    from core.web.services import session_service as sessions

    t = SimpleNamespace(
        event_type=sessions.EVENT_TURN_FAILED, turn_id="t", event_id="e", payload={}
    )
    monkeypatch.setattr(
        sessions, "_load_session_conversation_events_cached", lambda _: [t]
    )
    a = {
        "originTurnId": "t",
        "turnId": "t",
        "sessionId": "s",
        "recoveryTurnIds": [],
        "modelId": "fixture-model",
        "mode": "santa",
    }
    r = {
        "terminalStatus": "failed_runtime",
        "completionSource": "turn_journal",
        "turnId": "t",
    }
    error = {"turnId": "t", "reasonDetail": "output_truncated: x"}
    monkeypatch.setattr(native, "_detail", lambda *args, **kw: {"lastTurnError": error})
    assert native_run.settle(a, r)[2] == "native_output_truncated"
    t.payload = {"llmUsage": {
        "source": "provider_usage", "inputTokens": 3, "outputTokens": 1,
        "llmModelId": "different-model",
    }}
    assert native_run.settle(a, r)[2] == "native_turn_failed"
    t.payload = {}
    for change in (
        {"turnId": "other"},
        {"httpStatus": 402},
        {"reasonDetail": "unknown"},
    ):
        monkeypatch.setattr(
            native,
            "_detail",
            lambda *args, change=change, **kw: {"lastTurnError": {**error, **change}},
        )
        assert native_run.settle(a, r)[2] == "native_turn_failed"


@pytest.mark.parametrize("failure", ["native_turn_failed", "native_output_truncated"])
def test_no_santa_redelivery_on_unconfirmed_or_second_failure(monkeypatch, failure):
    calls = []

    def ask(role, **kwargs):
        calls.append(role)
        if role == "engineer":
            return None, {}, failure
        return {"note": "已完成"}, {}, ""

    run = SimpleNamespace(
        view=santa_research.Status(runId="1" * 32),
        bindings={},
        scope=SimpleNamespace(teamId="team"),
        stopped=lambda: False,
        save=lambda: None,
        check=lambda: None,
        record={"calls": []},
    )
    monkeypatch.setattr(santa_native, "ask", ask)
    with pytest.raises(ValueError):
        santa_driver._ask(run, {"method": {}, "engineer": {}})
    assert calls.count("method") == 1
    assert calls.count("engineer") == 1 + (failure == "native_output_truncated")
    if failure == "native_output_truncated":
        assert run.record["calls"][-1]["retryOf"] == 2


def test_derived_model_comparison_preserves_prior_plan(lab, monkeypatch):  # noqa: F811
    from core.web.services.team_workflow.autonomous import service

    plan = launch().plan
    original = advice.pins
    monkeypatch.setattr(
        advice, "pins", lambda p: {**original(p), "c2-model": "another"}
    )
    current, pins = service._plan("lab", plan.mission)
    old, old_pins = service._plan("lab", plan.mission, quality_enabled=False)
    assert current == old == plan
    assert "c2-model" in pins and "c2-model" not in old_pins


def test_canonical_printed_shapes_round_trip():
    cases = {
        "method": {"(x*x)+(x/x)": "xx*xx/+", "(x+x)*(x*x)": "xx+xx**"},
        "engineer": {"((x+x)*x)+x": "xx+x*x+", "(((x-x)*x)+x)": "xx-x*x+"},
    }
    for role, pairs in cases.items():
        reply = {"strategy": "synthesize", "rules": list(pairs), "note": "复核"}
        assert santa_protocol.parse(role, json.dumps(reply))["rules"] == list(
            pairs.values()
        )
