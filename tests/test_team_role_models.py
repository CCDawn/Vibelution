"""Model policy changes neither Agent defaults nor the number of research proposals."""
from types import SimpleNamespace

import pytest

from core.web.services import session_service
from core.web.services.team_workflow import role_models
from core.web.services.team_workflow.generic import native, store
from core.web.services.team_workflow.generic.models import Flow
from core.web.services.team_workflow.kaggle import santa_native
from tests.test_generic_team_workflows import command, definition, env, save, start, tick  # noqa: F401


def route(ref):
    return {"modelId": ref, "providerId": "test", "modelName": ref.split("/")[-1]}


def steps():
    return [
        dict(id="author", kind="agent", label="设计", owner="agent-a", resultContract="outcome_v1",
             modelPolicy={"modelRef": "flash", "escalateTo": "pro"}),
        dict(id="review", kind="agent", label="验收", owner="agent-b", resultContract="outcome_v1",
             modelPolicy={"modelRef": "other"}, independentReviewOf="author"),
    ]


@pytest.fixture
def routed(env, monkeypatch):
    env.teams["team-a"]["members"].append({"agentId": "agent-b"})
    monkeypatch.setattr(native, "live_config", lambda _: {"toolPolicy": {"allowedTools": []}, "delegationPolicy": {}})
    monkeypatch.setattr(role_models, "resolve", route)
    monkeypatch.setattr(native, "submit_pinned", lambda a, p, h: env.sessions.submit(a, p))
    monkeypatch.setattr(native, "snapshot", lambda a: {
        **env.sessions.snapshot(a), "originTurnId": a["turnId"], "completionSource": "turn_journal",
    })
    env.stats = dict(usageKnown=True, modelChanged=False, tools=False, outputTokens=10, failed=False)
    monkeypatch.setattr(role_models, "usage", lambda a, m: env.stats)
    return env


STALLED = '{"taskStatus":"failed","problemCode":"no_progress","evidenceRefs":["score=7"]}'
OK = '{"taskStatus":"succeeded","evidenceRefs":["calc=5"]}'


def test_upgrade_restarts_once_with_evidence_and_independent_review(routed):
    save(definition(steps=steps()))
    run = tick(start())
    assert run["attempts"][0]["modelSelection"] == route("flash")
    routed.sessions.finish(run["attempts"][-1], content=STALLED)
    run = tick(run)
    assert run["status"] == "running"
    run = tick(start(), 2)
    assert len(routed.sessions.submitted) == 2
    assert "score=7" in routed.sessions.submitted[-1][1]
    assert run["attempts"][-1]["escalationReason"] == "no_progress"
    routed.sessions.finish(run["attempts"][-1], content=OK)
    run = tick(run, 2)
    assert "calc=5" in routed.sessions.submitted[-1][1]
    assert "score=7" not in routed.sessions.submitted[-1][1]
    routed.sessions.finish(run["attempts"][-1], content=OK)
    run = tick(run, 2)
    assert run["status"] == "completed"
    assert [a["verifiedModelId"] for a in run["attempts"]] == ["flash", "pro", "other"]
    assert len({a["sessionId"] for a in run["attempts"]}) == 3


@pytest.mark.parametrize("problem", ["twice", "stop", "missing", "mismatch", "invalid", "tools", "provider"])
def test_fail_closed_without_unbounded_retry(routed, problem):
    save(definition(steps=steps()))
    run = tick(start())
    routed.stats.update(usageKnown=problem != "missing", modelChanged=problem == "mismatch", tools=problem == "tools")
    routed.sessions.finish(run["attempts"][0], status="failed" if problem == "provider" else "completed",
                           content="no_progress" if problem == "invalid" else STALLED)
    run = tick(run)
    if problem == "stop":
        run = command(run, "stop")
    if problem == "twice":
        run = tick(run)
        routed.sessions.finish(run["attempts"][-1], content=STALLED)
    run = tick(run, 3)
    assert run["status"] == ("stopped" if problem == "stop" else "failed")
    assert len(routed.sessions.submitted) == (2 if problem == "twice" else 1)


def test_reject_aliases_same_agent_and_tool_risk(routed, monkeypatch):
    nodes = steps()
    nodes[1]["owner"] = "agent-a"
    with pytest.raises(ValueError):
        Flow.model_validate(definition(steps=nodes))
    nodes = steps()
    nodes[1]["modelPolicy"]["modelRef"] = "another-provider/PRO"
    save(definition(steps=nodes))
    with pytest.raises(store.WorkflowError, match="独立复核"):
        start()
    monkeypatch.setattr(native, "live_config", lambda _: {"toolPolicy": {"allowedTools": ["write"]}})
    with pytest.raises(store.WorkflowError, match="无工具"):
        start()
    assert not routed.sessions.submitted


def test_santa_upgrade_only_after_measured_misses(monkeypatch):
    monkeypatch.setattr(role_models, "resolve", route)
    roster = {k: {} for k in santa_native.native_run.ROLES}
    policy = {k: {"modelRef": "flash"} for k in roster}
    policy["lead"]["escalateTo"] = "pro"
    with pytest.raises(ValueError, match="独立复核"):
        santa_native.configure(roster, policy)
    policy["reviewer"] = {"modelRef": "other"}
    pins = santa_native.configure(roster, policy)
    def choose(history, results):
        return santa_native.selection(pins["lead"], {"history": history, "results": results})["modelSelection"]
    assert choose([{"gain": 0}], {}) == route("flash")
    assert choose([], dict(before=7, a=7, b=7, unique={"A": 0, "B": 0})) == route("pro")
    assert choose([{"gain": 0}, {"gain": 0}], dict(before=7, a=5, unique={"A": 2})) == route("flash")
    assert santa_native.selection({}, {}) == {}


def test_runtime_does_not_reread_default_in_place_of_per_turn_model(tmp_path, monkeypatch):
    captured = {}
    def factory(**kw):
        captured.update(kw)
        return SimpleNamespace()
    monkeypatch.setattr(session_service, "create_chat_agent", factory)
    member = {"agentId": "agent-a", "llmBindings": {"dialogue": {"modelId": "flash"}}}
    session_service._create_chat_agent_for_session(
        tmp_path, agent_instance=member, resolved_llm=SimpleNamespace(config=object(), model_ref="pro"))
    assert captured["runtime_agent_binding"]["llmBindings"]["dialogue"]["modelId"] == "pro"
    assert member["llmBindings"]["dialogue"]["modelId"] == "flash"
