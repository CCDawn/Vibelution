"""Santa call contracts with isolated native storage and a fake model transport."""

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from core.infrastructure import developer_sandbox
from core.research.kaggle import santa_protocol
from core.web.services import agent_directory_service as directory
from core.web.services import session_service
from core.web.services.external_management.native import NativeAgentGateway
from core.web.services.session import directory_runtime
from core.web.services.team.kaggle_research import TEAM_ID, ensure_team
from core.web.services.team_workflow.kaggle import native_run, santa_native
from tests._support.team_workflow.helpers import _use_tmp_project_root as workflow_root
from tests.test_agent_llm_runtime import _config_with_agent_models
from tests.test_team_service import _use_tmp_project_root

_RECIPE = {"radices": [32, 2], "order": "given", "reuse": True, "note": "复用高位前缀"}


@pytest.mark.parametrize(
    ("role", "answer"),
    [
        ("method", _RECIPE),
        ("engineer", _RECIPE),
        ("critic", {"challenge": "B", "note": "短目标不受益"}),
        ("reviewer", {"verdict": "both", "note": "两份均可独立复算"}),
        ("lead", {"choice": "stop", "note": "复算收益已经收敛"}),
    ],
)
def test_role_protocol(role, answer):
    raw = json.dumps(answer, ensure_ascii=False)
    assert (
        santa_protocol.parse(role, f"<think>brief</think>\n```json\n{raw}\n```")
        == answer
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"radices": []},
        {"radices": [True, 5]},
        {"radices": [2, 2]},
        {"radices": [2, 33]},
        {"radices": list(range(2, 9))},
        {"order": ["asc"]},
        {"reuse": 1},
        {"note": "多\n行"},
        {"note": "x" * 201},
        {"solver": "return answer"},
    ],
)
def test_recipe_rejects_invalid_values(changes):
    with pytest.raises(ValueError, match="Santa"):
        santa_protocol.parse("method", json.dumps({**_RECIPE, **changes}))


def test_prompt_projects_roles_and_bounds_context():
    context = {
        "history": [{"score": n} for n in range(20)],
        "profile": {"bucket": "<agg>"},
        "plans": {"A": _RECIPE},
        "results": {"A": 23},
        "critique": "检查用量",
        "direction": "小基数",
        "repair": "使用对象",
        "unrecognized": "omit",
    }
    data = json.loads(santa_protocol.prompt("method", context).splitlines()[-1])
    assert data == {
        "history": context["history"][-8:],
        **{key: context[key] for key in ("direction", "profile", "repair")},
    }
    lead = json.loads(santa_protocol.prompt("lead", context).splitlines()[-1])
    assert lead["results"] == {"A": 23} and lead["critique"] == "检查用量"
    assert "direction" not in lead and "unrecognized" not in lead
    for profile in ({"bad": float("nan")}, {"too_long": "字" * 5000}):
        with pytest.raises(ValueError, match="Santa 上下文"):
            santa_protocol.prompt("critic", {"profile": profile})
    with pytest.raises(ValueError, match="Santa"):
        santa_protocol.parse(
            "critic", '{"challenge":"A","challenge":"B","note":"反例"}'
        )


@pytest.fixture
def flash_env(tmp_path, monkeypatch, request):
    workflow_root(tmp_path, monkeypatch)
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(developer_sandbox, "PROJECT_ROOT", tmp_path)
    provider, model = getattr(request, "param", ("deepseek_official", "deepseek-flash"))
    model_id = f"{provider}/{model}"
    config = _config_with_agent_models()
    config.llm.providers[provider] = config.llm.providers["default"].model_copy(
        update={"enabled": True, "base_url": "http://127.0.0.1:1/v1"}
    )
    config.llm.model_library[model_id] = {
        **config.llm.model_library["dialogue-model"],
        "provider_id": provider,
        "model": model,
        "context_window": 128000,
        "reasoning_effort_adapter": "reasoning_effort",
        "reasoning_effort_values": ["low", "high"],
        "default_reasoning_effort": "low",
        "reasoning_effort": "low",
    }
    config.llm.get_profile(profile_id="primary").model_ref = model_id
    monkeypatch.setattr(session_service, "get_config", lambda: config)
    monkeypatch.setattr(
        session_service, "_enqueue_direct_session_submit_kernel_trace", lambda **_: None
    )
    monkeypatch.setattr(
        session_service,
        "_session_context_limit_payload",
        lambda _: {"limit": 128000, "source": "test"},
    )
    scheduled = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", scheduled.append)
    directory_runtime.initialize_session_directory_runtime(
        project_root=tmp_path, migrate_legacy_chat_state=False
    )
    assert directory_runtime.is_directory_store_open()
    try:
        ensure_team()
        yield config, scheduled
    finally:
        for row in scheduled:
            session_service._clear_session_turn_control(
                row["session_id"], turn_id=row["turn_id"]
            )
        directory_runtime.shutdown_session_directory_runtime()


def _terminal(session_id, turn_id, answer, *, model_id=None, usage="provider_usage"):
    if model_id is None:
        model_id = (
            session_service.get_config().llm.get_profile(profile_id="primary").model_ref
        )
    session_service._append_session_conversation_event(
        session_id,
        turn_id,
        session_service.EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": json.dumps(answer)},
        source="test_native_model_transport",
    )
    session_service._append_session_conversation_event(
        session_id,
        turn_id,
        session_service.EVENT_TURN_COMPLETED,
        status="completed",
        payload={
            "llmUsage": {
                "source": usage,
                "llmModelId": model_id,
                "inputTokens": 23,
                "outputTokens": 12,
            }
        },
        source="test_native_model_transport",
    )


def _ask(bindings, role="method", **extra):
    options = {
        "team_id": TEAM_ID,
        "bindings": bindings,
        "role": role,
        "run_id": "test-run",
        "round_no": 1,
        "call_no": 1,
        "context": {},
        "stopped": lambda: False,
    }
    return santa_native.ask(**{**options, **extra})


def test_parallel_roles_and_duplicate_recover_one_native_turn_each(
    flash_env, monkeypatch
):
    _config, scheduled = flash_env
    bindings = santa_native.bindings(TEAM_ID)
    assert set(bindings) == {"method", "engineer", "critic", "reviewer", "lead"}
    original = native_run.submit

    def schedule(row):
        scheduled.append(row)
        _terminal(row["session_id"], row["turn_id"], _RECIPE)

    def lost_ack(team, attempt, evidence):
        original(team, attempt, evidence)
        raise InterruptedError("private model reply must not reach the receipt")

    monkeypatch.setattr(session_service, "_schedule_session_turn", schedule)
    monkeypatch.setattr(native_run, "submit", lost_ack)
    with ThreadPoolExecutor(max_workers=3) as pool:
        roles = ["method", "engineer", "method"]
        responses = list(pool.map(lambda role: _ask(bindings, role), roles))

    assert len(scheduled) == 2
    assert responses[0] == responses[2]
    first, second = responses[:2]
    for decision, receipt, reason in (first, second):
        assert (decision, reason) == (_RECIPE, "")
        assert receipt["usageKnown"] is True
        assert receipt["modelName"] == "deepseek-flash"
        assert (receipt["inputTokens"], receipt["outputTokens"]) == (23, 12)
        assert len(receipt["terminalEventIds"]) == 1
        assert not {"prompt", "reply", "assistantText"} & receipt.keys()
    for key in ("role", "taskId", "sessionId", "turnId", "agentId"):
        assert first[1][key] != second[1][key]
    decision, receipt, reason = _ask(bindings, context={"direction": "已修改"})
    assert decision is None and reason == "native_verification_required"
    assert not receipt["usageKnown"] and len(scheduled) == 2


@pytest.mark.parametrize(
    ("model_id", "usage", "reason"),
    [
        ("another-model", "provider_usage", "native_model_mismatch"),
        (None, "missing", "native_usage_unknown"),
    ],
)
def test_settlement_rejects_unverified_model_usage(
    flash_env, monkeypatch, model_id, usage, reason
):
    _config, scheduled = flash_env

    def schedule(row):
        scheduled.append(row)
        _terminal(
            row["session_id"], row["turn_id"], _RECIPE, model_id=model_id, usage=usage
        )

    monkeypatch.setattr(session_service, "_schedule_session_turn", schedule)
    decision, receipt, failure = _ask(santa_native.bindings(TEAM_ID))
    assert decision is None and failure == reason and receipt["failure"] == reason
    assert len(scheduled) == 1


@pytest.mark.parametrize(
    ("operator_stop", "confirmed"), [(True, True), (False, True), (True, False)]
)
def test_cancel_stops_once_and_reports_usage(
    flash_env, monkeypatch, operator_stop, confirmed
):
    _config, scheduled = flash_env
    bindings = santa_native.bindings(TEAM_ID)
    clock = SimpleNamespace(now=0.0)

    def monotonic():
        return clock.now

    def sleep(_seconds):
        clock.now += _seconds

    # Advance only after admission, to emulate the provider running past 240s.
    original = native_run.submit

    def submit(*args):
        turn = original(*args)
        if not operator_stop:
            clock.now += 241.0
        return turn

    def stop(attempt):
        stop_calls.append(attempt["turnId"])
        if confirmed:
            _terminal(attempt["sessionId"], attempt["turnId"], _RECIPE)

    stop_calls = []
    monkeypatch.setattr(
        santa_native, "time", SimpleNamespace(monotonic=monotonic, sleep=sleep)
    )
    monkeypatch.setattr(native_run, "submit", submit)
    monkeypatch.setattr(native_run, "stop", stop)
    decision, receipt, reason = _ask(
        bindings, stopped=lambda: operator_stop and bool(scheduled)
    )
    assert decision is None
    assert stop_calls == [receipt["turnId"]]
    if confirmed:
        assert reason == ("native_stopped" if operator_stop else "native_timeout")
        assert receipt["usageKnown"] is True and receipt["outputTokens"] == 12
    else:
        assert reason == "native_stop_unconfirmed"
        assert receipt["cancelReason"] == "native_stopped"
        assert receipt["usageKnown"] is False


@pytest.mark.parametrize(
    "flash_env", [("dashscope_main", "deepseek-v4.1-flash")], indirect=True
)
def test_binding_uses_agent_effort_and_syncs_stale_snapshot(flash_env, monkeypatch):
    _config, scheduled = flash_env
    agent_id = native_run.role_agent(TEAM_ID, "method")
    gateway = NativeAgentGateway(session_service.PROJECT_ROOT)
    assert gateway.current_compiled(agent_id)["reasoningEffortBySlot"] == {}

    def effort(value):
        with directory._STATE_LOCK:
            state = directory.load_state()
            agent = directory._find_agent(state, agent_id)
            agent["metadata"]["llmReasoningEffort"] = {"dialogue": value}
            directory.save_state(state)

    effort("high")
    bindings = santa_native.bindings(TEAM_ID)
    assert {row["modelId"] for row in bindings.values()} == {
        "dashscope_main/deepseek-v4.1-flash"
    }
    assert gateway.current_compiled(agent_id)["reasoningEffortBySlot"] == {}

    def schedule(row):
        scheduled.append(row)
        _terminal(row["session_id"], row["turn_id"], _RECIPE)

    monkeypatch.setattr(session_service, "_schedule_session_turn", schedule)
    decision, receipt, reason = _ask(bindings)
    assert (decision, reason) == (_RECIPE, "")
    assert gateway.compiled(agent_id, receipt["sessionId"])[
        "reasoningEffortBySlot"
    ] == {
        "dialogue": "high",
    }


def test_member_model_change_only_applies_to_new_santa_runs(flash_env, monkeypatch):
    config, scheduled = flash_env
    before = santa_native.bindings(TEAM_ID)
    agent_id = before["method"]["agentId"]
    agent = directory._find_agent(directory.load_state(), agent_id)
    mid = "dashscope_main/deepseek-v4.1-flash"
    config.llm.providers["dashscope_main"] = config.llm.providers[
        "deepseek_official"
    ].model_copy()
    config.llm.model_library[mid] = {
        **config.llm.model_library[before["method"]["modelId"]],
        "provider_id": "dashscope_main",
        "model": "deepseek-v4.1-flash",
    }
    directory.update_agent_instance(
        agent_id,
        llm_bindings={**agent["llmBindings"], "dialogue": {"modelId": mid}},
        expected_config_revision=agent["configRevision"],
        expected_updated_at=agent["updatedAt"],
    )
    after = santa_native.bindings(TEAM_ID)
    assert after["method"]["modelId"] == mid
    assert after["engineer"] == before["engineer"]
    assert _ask(before)[2] == "native_binding_changed"
    assert not scheduled

    def schedule(row):
        scheduled.append(row)
        _terminal(row["session_id"], row["turn_id"], _RECIPE, model_id=mid)

    monkeypatch.setattr(session_service, "_schedule_session_turn", schedule)
    decision, receipt, reason = _ask(after, run_id="new-run")
    assert (decision, reason) == (_RECIPE, "")
    assert receipt["modelId"] == mid and len(scheduled) == 1


def test_lead_sees_next_options_but_not_an_unverified_counterexample():
    from core.research.autonomy import quality

    facts = quality.facts(["A"], [10], [10])
    context = {
        "facts": facts,
        "critique": quality.challenge_status("B", facts),
        "nextDirections": {"engineer": "链式", "method": "分支型"},
    }
    prompt = santa_protocol.prompt("lead", context)
    data = json.loads(prompt.splitlines()[-1])
    assert data["critique"] == {"challenge": "B", "tested": False}
    assert data["nextDirections"] == context["nextDirections"]
    assert "未验证" in prompt
    assert "nextDirections" not in santa_protocol.prompt("critic", context)
