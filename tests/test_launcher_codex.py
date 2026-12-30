import json
from types import SimpleNamespace

import pytest

from core.assistant_runtime import server_team
from core.infrastructure import native_runtime
from core.llm import launcher_codex as cli
from core.llm.types import LLMError


def _turn(answer="", tool="", arguments=""):
    value = json.dumps(dict(answer=answer, tool=tool, arguments=arguments))
    return [{"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": value}},
            {"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 2}}]


def test_codex_requires_explicit_launcher_binding(monkeypatch):
    monkeypatch.setattr(cli, "_run", lambda *_: pytest.fail("unexpected inference"))
    monkeypatch.delenv("VIBELUTION_LAUNCHER_CODEX", raising=False)
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    with pytest.raises(LLMError):
        cli.complete({"model": cli.MODEL})
    monkeypatch.setenv("VIBELUTION_LAUNCHER_CODEX", "1")
    with pytest.raises(LLMError):
        cli.complete({"model": "other"})
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: False)
    with pytest.raises(LLMError):
        cli.complete({"model": cli.MODEL})


@pytest.mark.parametrize("stream", [True, False])
def test_native_history_and_tool_projection(monkeypatch, stream):
    monkeypatch.setenv("VIBELUTION_LAUNCHER_CODEX", "1")
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    messages = [{"role": "user", "content": "query42"}, {"role": "assistant", "content": "first answer",
                                                          "reasoning_content": "do not forward this"}]

    def run(prompt, check):
        assert b"query42" in prompt and b"first answer" in prompt
        assert b"do not forward this" not in prompt and b"transport-only" not in prompt
        return _turn(tool="read", arguments='{"q":1}')

    monkeypatch.setattr(cli, "_run", run)
    output = cli.complete({"model": "openai/" + cli.MODEL, "messages": messages, "api_key": "transport-only",
                           "tools": [{"type": "function", "function": {"name": "read"}}], "stream": stream})
    result = next(output) if stream else output
    assert result["usage"]["total_tokens"] == 12
    choice, = result["choices"]
    assert choice["finish_reason"] == "tool_calls"
    call, = choice["delta" if stream else "message"]["tool_calls"]
    assert call["function"] == {"name": "read", "arguments": '{"q":1}'}


def test_reject_out_of_band_execution_and_undeclared_tools():
    assert cli._reply(_turn("你好"), set()) == ({"content": "你好"}, "stop")
    for events in (_turn("ok")[:-1], _turn(tool="absent", arguments="{}"),
                   _turn(tool="read", arguments="[]"),
                   [{"type": "item.completed", "item": {"type": "command_execution"}}] + _turn("ok")):
        with pytest.raises(LLMError):
            cli._reply(events, {"read"})


def test_team_scope_and_projection(monkeypatch):
    monkeypatch.delenv("VIBELUTION_LAUNCHER_SERVER_TEAM", raising=False)
    assert not server_team.contracts()
    api = SimpleNamespace(
        team_config=lambda _: {"version": "1", "team": {"teamId": "t", "purpose": "private"},
                               "members": [{"role": "lead", "mission": "private"}], "flows": []},
        run=lambda *_: {"status": "completed", "payload": "private", "attempts": [{"sessionId": "s"}] * 2})
    result = server_team._project(api, "t", {"key": "k", "flow": "f", "run": "r"})
    assert result["workflow"]["sessions"] == 1 and "private" not in str(result)
    with pytest.raises(ValueError):
        server_team._project(api, "other", None)


def test_stale_rebind_keeps_owner_and_slot_checks(monkeypatch):
    from core.web.services import personal_assistant_service as personal
    from core.web.services.session import agent_runtime
    service = personal.session_service

    def missing(_):
        raise service.SessionValidationError("removed")

    monkeypatch.setattr(service, "get_session_llm_options", missing)
    monkeypatch.setattr(agent_runtime, "_session_parameter_agent", lambda *a, **k: {"agentId": "a"})
    monkeypatch.setattr(service, "agent_dialogue_model_id", lambda _: "old")
    monkeypatch.setattr(service, "_session_llm_model_choices", lambda: [{"modelId": "new"}])
    assert personal._rebind_options("s", {"agentId": "a"}) == {"choices": [{"modelId": "new"}]}
    with pytest.raises(service.SessionValidationError):
        personal._rebind_options("s", {"agentId": "b"})
    monkeypatch.setattr(service, "_session_llm_model_choices", lambda: [{"modelId": "old"}])
    with pytest.raises(service.SessionValidationError):
        personal._rebind_options("s", {"agentId": "a"})


def test_bound_flow_reuses_ledger_and_collects(monkeypatch):
    import sqlite3
    from contextlib import closing
    from core.assistant_runtime import local_actions, action_tiers
    from scripts.assistant_ops.ledger import Ledger

    monkeypatch.setattr(server_team.sys, "platform", "linux")
    monkeypatch.setenv("VIBELUTION_LAUNCHER_SERVER_TEAM", "t")
    monkeypatch.delenv("VIBELUTION_LAUNCHER_SERVER_FLOW", raising=False)
    assert "server_team_run" not in server_team.contracts()
    monkeypatch.setenv("VIBELUTION_LAUNCHER_SERVER_FLOW", "f@1")
    assert server_team.contracts()["server_team_run"]["governed"]
    assert "server_team_run" in action_tiers.OPERATOR_TIER_ACTIONS
    assert local_actions.execute("server_team_run", {}, {})["status"] == "approval_required"
    submitted = []
    run = dict(teamId="t", flow={"id": "f"}, id="run1", status="completed",
               revision=2, current=2, attempts=[dict(sessionId="s")])
    api = SimpleNamespace(health={}, post=lambda url, body: submitted.append(body) or run,
                          run=lambda *_: run, artifacts=lambda _: [{"nodeId": "review", "content": "private"}])
    with closing(sqlite3.connect(":memory:")) as conn:
        store = Ledger(conn)
        args = (api, store, "t", "f", 1, "key")
        assert server_team._exchange(*args, "test")["run"] == "run1"
        assert server_team._exchange(*args, "test")["state"] == "submitted"
        assert len(submitted) == 1
        with pytest.raises(ValueError, match="task_key_conflict"):
            server_team._exchange(*args, "different")
        assert not server_team._exchange(api, store, "other", "f", 1, "key", None)["ok"]
        receipt = server_team._exchange(*args, None)
        assert receipt["state"] == "completed" and receipt["returnedNodes"] == ["review"]
        assert receipt["evidence"] and "private" not in str(receipt)
        assert server_team._exchange(*args, None, include_review=True)["reviewStatus"] == "missing_or_ambiguous"
        item = dict(sessionId="s", turnId="turn", nodeId="review", content="退回，证据不足")
        api.artifacts = lambda _: [item, dict(item, nodeId="next", content="private")]
        full = server_team._exchange(*args, None, include_review=True)
        assert full["reviewStatus"] == "complete" and full["untrustedReview"]["content"] == item["content"]
        assert full["untrustedReview"]["turnId"] == "turn" and "private" not in str(full)
        import hashlib
        assert full["reviewSha256"] == hashlib.sha256(item["content"].encode()).hexdigest()
        api.artifacts = lambda _: [item, item]
        assert "untrustedReview" not in server_team._exchange(*args, None, include_review=True)
        api.artifacts = lambda _: [dict(item, content="x" * 8001)]
        assert server_team._exchange(*args, None, include_review=True)["reviewStatus"] == "oversized"


def test_bound_team_context_is_turn_local_and_preserves_instructions(monkeypatch):
    monkeypatch.setenv("VIBELUTION_LAUNCHER_SERVER_FLOW", "test@1")
    action = {"name": "personal_assistant_action_tool"}
    manage = {"name": "personal_assistant_manage_tool"}
    tools = [action, manage, {"name": "browser"}]
    before = [dict(role="system", content="policy"), dict(role="user", content="previous limit")]
    old = [dict(role="assistant", tool_calls=["old"]), dict(role="tool", content="old data")]
    answer = dict(role="assistant", content="previous answer")
    read = dict(role="user", content="server_team_result")
    current = [read, dict(role="assistant", tool_calls=["current"]), dict(role="tool", content="new")]
    history = before + old + [answer] + current
    assert cli._team_context(history, tools) == (before + [answer] + current, [action])
    assert cli._team_context(history, [manage]) == (history, [manage])
    assert history[2:4] == old
    dispatch = dict(role="user", content=[dict(type="text", text="server_team_run")])
    assert cli._team_context([dispatch], tools) == ([dispatch], [action, manage])
    later = history + [dict(role="user", content="非团队任务")]
    assert cli._team_context(later, tools) == (later, tools)
    monkeypatch.delenv("VIBELUTION_LAUNCHER_SERVER_FLOW")
    assert cli._team_context(history, tools) == (history, tools)


def test_native_flow_context_keeps_constraints_and_current_evidence(monkeypatch):
    monkeypatch.delenv("VIBELUTION_LAUNCHER_SERVER_FLOW", raising=False)
    tools = [{"name": "personal_assistant_action_tool"}, {"name": "personal_assistant_manage_tool"}]
    policy = [dict(role="system", content="policy"), dict(role="user", content="禁止训练")]
    old = [dict(role="assistant", content="查询中", tool_calls=["call"]),
           dict(role="tool", content="stale"), dict(role="assistant", content="已派单")]
    fresh = [dict(role="assistant", tool_calls=["new"]), dict(role="tool", content="actual")]
    for op in ("flow_start", "flow_result", "flow_list", "flow_get"):
        turn = [dict(role="user", content=[dict(type="text", text="用" + op + "查一下")])] + fresh
        history = policy + old + turn
        assert cli._team_context(history, tools) == (
            policy + [dict(role="assistant", content="查询中"), old[-1]] + turn, tools)
        assert old[0]["tool_calls"] == ["call"]
    other = policy + old + [dict(role="user", content="workflow_starting")]
    assert cli._team_context(other, tools) == (other, tools)


def test_launcher_resumes_only_an_exact_session_prefix(monkeypatch):
    from core.llm.client import llm_status_context
    import uuid
    requested = []
    sessions = []
    monkeypatch.setattr(cli, "_cursor", None)

    def run(prompt, check, *, resume):
        requested.append((resume, prompt))
        sessions.append(resume or str(uuid.uuid4()))
        result = _turn(answer="ok")
        if resume:
            result[-1]["usage"].update(input_tokens=21, cached_input_tokens=14, output_tokens=5)
        return [{"type": "thread.started", "thread_id": sessions[-1]}, *result]

    monkeypatch.setattr(cli, "_run", run)
    history = [{"role": "user", "content": "long native history"}]
    tools = [{"name": "read"}]
    bar = {"role": "user", "content": "## Turn Status Bar\niteration: 1"}
    with llm_status_context(session_id="a", turn_id="1"):
        cli._infer(history + [bar], tools, None)
    history.extend([{"role": "assistant", "content": "ok"}, {"role": "user", "content": "new observation"}])
    with llm_status_context(session_id="a", turn_id="2"):
        updated = {**bar, "content": "## Turn Status Bar\niteration: 2"}
        _, _, usage = cli._infer(history + [updated], tools, None)
        assert b"iteration: 2" in requested[-1][1] and b"iteration: 1" not in requested[-1][1]
        assert requested[-1][0] == sessions[0]
        assert b"long native history" not in requested[-1][1]
        assert b"new observation" in requested[-1][1]
        assert usage == dict(prompt_tokens=11, completion_tokens=3, total_tokens=14,
                             prompt_tokens_details={"cached_tokens": 10})
        history.append({"role": "user", "content": "another"})
        cli._infer(history, [], None)
        assert requested[-1][0] == "" and b"long native history" in requested[-1][1]
        history[0]["content"] = "compacted"
        history.append({"role": "user", "content": "more"})
        cli._infer(history, [], None)
        assert requested[-1][0] == "" and b"compacted" in requested[-1][1]
    with llm_status_context(session_id="b", turn_id="3"):
        cli._infer(history + [{"role": "user", "content": "more"}], [], None)
        assert requested[-1][0] == ""


def test_launcher_cache_counter_presence_and_deltas():
    from core.llm.usage_normalize import cache_usage_observation
    total = {"input_tokens": 9, "output_tokens": 2}
    zero = dict(total, cached_input_tokens=0)
    assert not cache_usage_observation(cli._usage(total, {}))[0]
    assert cache_usage_observation(cli._usage(zero, {}))[0]
    assert "prompt_tokens_details" not in cli._usage(dict(zero, input_tokens=10), total)
    for invalid in [dict(zero, input_tokens=7), dict(zero, input_tokens=11, cached_input_tokens=4)]:
        with pytest.raises(LLMError):
            cli._usage(invalid, zero)


@pytest.mark.parametrize("observed", [True, False])
def test_zero_hit_and_unknown_are_distinct_in_turn_journal(observed):
    from core.orchestration.cache_diagnostics import build_llm_usage_from_observation, normalize_runtime_llm_usage
    usage = build_llm_usage_from_observation(
        dict(observed=True, input_tokens=9, output_tokens=1, cached_input_tokens=0),
        response_metadata={"usage_observation": {"cache_usage_observed": observed}},
    )
    result = normalize_runtime_llm_usage(usage)
    assert result["cacheUsageObserved"] is observed
    assert result["uncachedInputTokens"] == (9 if observed else 0)


def test_closed_turn_checks_moved_context_and_tool_content():
    header = [dict(role="assistant", content="[上下文保留合同] same"),
              dict(role="user", content="## Dynamic System Context\nsame"),
              dict(role="user", content="## 个人记忆\nsame")]
    ask = dict(role="user", content="query")
    tool = dict(role="tool", tool_call_id="id", content='[Tool Result Facts]\ntruncated: false\n\nResult:\n{"a":1,"b":2}')
    answer = dict(role="assistant", content="ok")
    expected = cli._prefix(header + [ask, tool, answer], [], closed=True)
    later = [ask, dict(tool, content='{"b": 2, "a": 1}'), answer] + header + [dict(role="user", content="new")]
    assert expected == cli._prefix(later, [], closed=True, count=3)
    for i in range(6):
        modified = later.copy()
        modified[i] = dict(later[i], content=later[i]["content"] + " changed")
        assert expected != cli._prefix(modified, [], closed=True, count=3)
