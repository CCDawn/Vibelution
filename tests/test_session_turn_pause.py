"""Boundary-pause primitive for operator restarts (turn pause at step boundary).

Covers the SessionTurnControl pause request, the agent's stop-first/pause-second
boundary check (strict stop-only variant for the LLM hooks), the agent's
TurnPauseRequested metadata, the worker pause settlement payload, and the
journal replay of pause terminal events.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import agent as agent_module
from agent import AgentMode, AgentRuntime
from agent import _record_agent_scene_event  # noqa: F401  (harness parity)
from core.chat.conversation_ledger import (
    EVENT_TURN_INTERRUPTED,
    EVENT_TURN_STARTED,
    append_conversation_event,
    load_conversation_events,
)
from core.chat.turn_journal import model_visible_messages_from_events
from core.orchestration.turn_outcome import TurnOutcomeController
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from core.ui.chat_state import load_session_chat_state, save_chat_state
from core.web.services import session_service
from core.web.services.session import control

try:  # the agent module owns the XML tool-call parser under this import path
    from core.orchestration.response_processor import ResponseProcessor
except ImportError:  # pragma: no cover - location moved at some point
    from agent import ResponseProcessor


RESTART_REASON = "electron_user_restart"


# ---------------------------------------------------------------------------
# SessionTurnControl pause request semantics
# ---------------------------------------------------------------------------


def test_stop_then_pause_is_rejected():
    controller = session_service.SessionTurnControl(session_id="s", turn_id="t")
    controller.request_stop(RESTART_REASON)
    assert controller.request_pause(RESTART_REASON) is False
    snapshot = controller.snapshot()
    assert snapshot["pauseRequested"] is False
    assert snapshot["stopRequested"] is True


def test_pause_then_stop_keeps_stop_priority():
    """停止优先于暂停（顺序一）：暂停待决时来了停止，按停止处理。"""

    controller = session_service.SessionTurnControl(session_id="s", turn_id="t")
    assert controller.request_pause(RESTART_REASON) is True
    assert controller.snapshot()["pauseRequested"] is True
    controller.request_stop(RESTART_REASON)
    # The pause getter never reports a pause once a stop is requested.
    assert control._get_turn_control_pause_reason(controller) == ""
    assert session_service._get_turn_control_stop_reason(controller) == RESTART_REASON
    # The pending pause is not cleared silently, but the agent checks stop
    # first, so the turn settles through the ordinary stop path.
    assert controller.snapshot()["pauseRequested"] is True
    assert controller.snapshot()["stopRequested"] is True


def test_pause_request_reports_reason_until_settled():
    controller = session_service.SessionTurnControl(session_id="s", turn_id="t")
    assert control._get_turn_control_pause_reason(controller) == ""
    assert control._get_turn_control_pause_reason(None) == ""
    assert controller.request_pause(RESTART_REASON) is True
    assert control._get_turn_control_pause_reason(controller) == RESTART_REASON


def test_second_pause_request_is_a_noop():
    controller = session_service.SessionTurnControl(session_id="s", turn_id="t")
    assert controller.request_pause(RESTART_REASON) is True
    assert controller.request_pause("electron_user_close") is False
    assert controller.snapshot()["pauseReason"] == RESTART_REASON


# ---------------------------------------------------------------------------
# request_pause_session_turn (control.py entry)
# ---------------------------------------------------------------------------


@pytest.fixture
def pause_control(monkeypatch):
    controller = session_service.SessionTurnControl(session_id="session-pause", turn_id="turn-pause")
    cancelled, markers = [], []
    monkeypatch.setattr(session_service, "get_web_language", lambda: "zh")
    monkeypatch.setattr(session_service, "text_for", lambda lang, zh="", en="": zh)
    monkeypatch.setattr(session_service, "_is_session_running", lambda _: True)
    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _: controller)
    monkeypatch.setattr(
        session_service, "_cancel_queued_session_turn",
        lambda session_id, turn_id: cancelled.append((session_id, turn_id)) or True,
    )
    monkeypatch.setattr(
        session_service, "append_restart_resume_pending",
        lambda session_id, turn_id: markers.append((session_id, turn_id)),
    )
    return controller, cancelled, markers


def test_request_pause_session_turn_accepts_and_writes_marker(pause_control):
    controller, cancelled, markers = pause_control
    assert control.request_pause_session_turn("session-pause", reason=RESTART_REASON) is True
    assert controller.snapshot()["pauseRequested"] is True
    assert cancelled == [("session-pause", "turn-pause")]
    # 重启恢复标记照常写入（与 stop 的登记点一致）。
    assert markers == [("session-pause", "turn-pause")]


def test_request_pause_session_turn_without_running_session_is_noop(pause_control, monkeypatch):
    controller, cancelled, markers = pause_control
    monkeypatch.setattr(session_service, "_is_session_running", lambda _: False)
    assert control.request_pause_session_turn("session-pause", reason=RESTART_REASON) is False
    assert cancelled == []
    assert markers == []


def test_request_pause_session_turn_after_stop_writes_no_pause_marker(pause_control):
    """停止优先于暂停（顺序二）：先 stop，后 pause，pause 无效且不写标记。"""

    controller, cancelled, markers = pause_control
    controller.request_stop(RESTART_REASON)
    assert control.request_pause_session_turn("session-pause", reason=RESTART_REASON) is False
    assert markers == []
    assert cancelled == [("session-pause", "turn-pause")]
    assert control._get_turn_control_pause_reason(controller) == ""


def test_request_pause_session_turn_non_restart_reason_skips_marker(pause_control):
    controller, cancelled, markers = pause_control
    assert control.request_pause_session_turn("session-pause", reason="user_stop") is True
    assert controller.snapshot()["pauseRequested"] is True
    assert markers == []


# ---------------------------------------------------------------------------
# Agent boundary check: stop first, pause second; hooks stay stop-only
# ---------------------------------------------------------------------------


def _agent_with_checkers(state):
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime._turn_interrupt_checker = lambda: RESTART_REASON if state["stop"] else ""
    runtime._turn_pause_checker = lambda: RESTART_REASON if state["pause"] else ""
    return runtime


def test_agent_boundary_stop_wins_over_pause_in_both_orders():
    """停止优先于暂停（agent 侧，两种到达顺序）。"""

    # Order 1: stop already pending, pause arrives.
    state = {"stop": True, "pause": False}
    runtime = _agent_with_checkers(state)
    state["pause"] = True
    with pytest.raises(AgentRuntime_TurnStopRequested()):
        runtime._raise_if_turn_stop_requested()

    # Order 2: pause pending first, stop arrives afterwards.
    state = {"stop": False, "pause": True}
    runtime = _agent_with_checkers(state)
    with pytest.raises(AgentRuntime_TurnPauseRequested()):
        runtime._raise_if_turn_stop_requested()
    state["stop"] = True
    with pytest.raises(AgentRuntime_TurnStopRequested()):
        runtime._raise_if_turn_stop_requested()


def AgentRuntime_TurnStopRequested():
    from agent import TurnStopRequested

    return TurnStopRequested


def AgentRuntime_TurnPauseRequested():
    from agent import TurnPauseRequested

    return TurnPauseRequested


def test_agent_boundary_pause_raises_turn_pause_requested():
    from agent import TurnPauseRequested

    state = {"stop": False, "pause": True}
    runtime = _agent_with_checkers(state)
    with pytest.raises(TurnPauseRequested, match=RESTART_REASON):
        runtime._raise_if_turn_stop_requested()


def test_llm_hook_variant_is_stop_only():
    """暂停绝不通过 LLM 钩子中止进行中的模型流：钩子收到的是 stop-only 变体。"""

    from agent import TurnPauseRequested, TurnStopRequested

    state = {"stop": False, "pause": True}
    runtime = _agent_with_checkers(state)
    # The hooks bind this exact callable shape (agent.run_loop wiring).
    hooks_raise = lambda: runtime._raise_if_turn_stop_requested(pause=False)
    hooks_raise()  # pause pending, but the strict variant does not unwind
    state["stop"] = True
    with pytest.raises(TurnStopRequested):
        hooks_raise()
    state["stop"] = False
    with pytest.raises(TurnPauseRequested):
        runtime._raise_if_turn_stop_requested()


def test_pause_checker_never_binds_cancel_probe_or_stop_event():
    recordings = []

    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime._turn_interrupt_checker = None
    runtime.tool_executor = SimpleNamespace(
        set_cancel_checker=lambda checker, owner=None: recordings.append(checker),
    )

    def pause() -> str:
        return ""

    runtime.set_turn_pause_checker(pause)
    assert runtime._turn_pause_checker is pause
    assert recordings == []
    # The worker never attaches the stop event onto the pause checker.
    assert not hasattr(pause, "_vibelution_stop_event")

    def stop() -> str:
        return ""

    runtime.set_turn_interrupt_checker(stop)
    assert len(recordings) == 1 and callable(recordings[0])


# ---------------------------------------------------------------------------
# Agent run_loop boundaries via the XML think_and_act harness
# ---------------------------------------------------------------------------


def _build_xml_loop_agent(monkeypatch, state, *, tool_ids, executed_tools, model_calls):
    """Build the XML think_and_act harness from test_agent_protocol with a
    pause checker driven by ``state`` so the run_loop boundaries are observable.
    """

    agent = AgentRuntime.__new__(AgentRuntime)
    agent.name = "pause-tester"
    agent.config = SimpleNamespace(
        llm=SimpleNamespace(
            get_profile=lambda role="primary": SimpleNamespace(model="pause-test-model")
        )
    )
    agent.git_memory = SimpleNamespace(refresh_git_memory=lambda force=False: None)
    agent.prompt_manager = SimpleNamespace(
        update_current_goal=lambda goal: None,
        set_runtime_goal_packet=lambda packet: None,
        clear_state_memory=lambda persist=True: None,
        build=lambda **kwargs: "stable system prompt",
    )
    agent._active_turn_messages = []
    agent._active_turn_goal = None
    agent._pending_lifecycle_action = None
    agent._system_prompt_written = False
    agent._cached_system_prompt = ""
    agent._context_window_limit = 8192
    agent._effective_max_token_limit = 8192
    agent._pending_static_context_blocks = []
    agent._pending_runtime_context_blocks = []
    agent._compression_count_this_turn = 0
    agent._last_compression_iteration = 0
    agent._last_turn_metadata = {}
    agent._last_turn_failed = False
    agent._single_turn_mode_active = False
    agent._active_goal = None
    agent._last_runtime_state_memory = ""
    agent._last_runtime_state_memory_key = ""
    agent.event_bus = SimpleNamespace(publish=lambda *args, **kwargs: None)
    agent.mental_model = SimpleNamespace()
    agent._last_visible_response_text = ""
    agent._last_response_tool_calls = []
    agent._turn_interrupt_checker = lambda: RESTART_REASON if state["stop"] else ""
    agent._turn_pause_checker = lambda: RESTART_REASON if state["pause"] else ""

    response_xml = "".join(
        f'<invoke name="read_memory_tool"><parameter name="scope">core_wisdom</parameter></invoke>'
        for _ in tool_ids
    )

    class DummyRoundState:
        max_iterations = 3
        iteration = 0
        no_new_evidence_steps = 0
        consecutive_tool_only_steps = 0
        consecutive_bookkeeping_tool_only_steps = 0
        consecutive_failures = 0
        delegation_failures = 0
        total_tool_calls = 0
        substantive_tool_calls = 0
        turn_had_progress = False

        def next_iteration(self):
            self.iteration = 1
            return 1

        def current_status(self):
            return {}

        def thinking_status(self, user_prompt):
            return {}

        def add_xml_tool_calls(self, count):
            return None

        def note_response_tools(self, *args, **kwargs):
            return None

        def add_tool_calls(self, count):
            self.total_tool_calls += count

        def acting_status(self, *args, **kwargs):
            return {}

        def note_llm_failure(self):
            return 1

        def note_lifecycle_completion(self):
            return None

        def note_turn_outcome(self, kind):
            return None

        def note_progress(self):
            self.turn_had_progress = True

    class DummyOutcomeController:
        def should_stop_for_convergence(self, **kwargs):
            return None

        def handle_lifecycle_action(self, action):
            return SimpleNamespace(
                pending_action=None, info_log=None, continue_main_loop=True, break_round=False,
            )

        def finalize_round(self, round_state):
            return SimpleNamespace(
                last_turn_failed=False,
                turn_stats={"round_tools": round_state.total_tool_calls},
                turn_success=True,
                ui_status="SUCCESS",
            )

        def prepare_tool_state_feedback(self, **kwargs):
            return None

    round_state = DummyRoundState()
    outcome_controller = DummyOutcomeController()

    class DummyUI:
        def update_status(self, *args, **kwargs):
            return None

        def note_context_window(self, *args, **kwargs):
            return None

        def add_log(self, *args, **kwargs):
            return None

        def note_turn_start(self, turn):
            return None

        def note_turn_result(self, *args, **kwargs):
            return None

        def thinking(self, _label):
            return SimpleNamespace(__enter__=lambda self: self, __exit__=lambda self, *a: False)

    class DummySessionState:
        def set_runtime_goal_packet(self, packet):
            return None

        def reset_runtime_constraints(self):
            return None

        def get_active_evolution_txn(self):
            return None

        def note_scope_completion(self, *args, **kwargs):
            return None

    def tool_executor(_tool_call, _messages):
        executed_tools.append(str(_tool_call.get("id")))
        return ("xml tool result", None)

    def execute_tools(tool_calls, messages):
        lifecycle_action = None
        for tool_call in tool_calls:
            result, lifecycle_action = tool_executor(tool_call, messages)
            agent.tool_lifecycle.handle_tool_result(tool_call, result, lifecycle_action, messages)
            if lifecycle_action in ("restart", "hibernated", "turn_complete"):
                break
        return lifecycle_action

    def fake_invoke_llm(messages, replay_state=None):
        model_calls.append("invoke")
        if state.get("flip_pause_during_model"):
            state["pause"] = True
        return AIMessage(content=response_xml, tool_calls=[])

    logger = MagicMock()
    monkeypatch.setattr(agent_module, "logger", logger)
    monkeypatch.setattr(agent_module, "get_ui", lambda: DummyUI())
    monkeypatch.setattr(agent_module, "get_session_state", lambda: DummySessionState())
    monkeypatch.setattr(agent_module, "_record_agent_scene_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        agent_module,
        "build_runtime_goal_packet",
        lambda policy, goal, **_kwargs: SimpleNamespace(
            source="xml_unit", objective_type="unit", allow_auto_continue=True,
            allow_file_writes=True, allow_git_commit=False,
            allow_evolution_transaction=True, allow_subagents=False,
        ),
    )
    monkeypatch.setattr(
        agent_module,
        "build_cacheable_system_prefix_message",
        lambda sp: SystemMessage(content=str(sp)),
    )
    monkeypatch.setattr(
        agent_module, "build_dynamic_system_context_message",
        lambda current_prompt: None,
    )
    monkeypatch.setattr(
        agent_module, "extend_system_message_cacheable_prefix",
        lambda message, blocks: (message, False),
    )
    monkeypatch.setattr(
        TurnOutcomeController, "insert_static_context_after_system",
        lambda messages, context_messages: list(messages),
    )
    monkeypatch.setattr(
        TurnOutcomeController, "insert_volatile_context_before_current_user",
        lambda messages, context_messages: list(messages),
    )
    monkeypatch.setattr(agent_module, "to_string", lambda value: str(value))
    monkeypatch.setattr(
        agent_module, "is_dynamic_system_context_message", lambda message: False,
    )
    monkeypatch.setattr(
        agent_module, "is_volatile_system_context_message", lambda message: False,
    )
    monkeypatch.setattr(agent_module, "estimate_messages_tokens", lambda messages: 0)
    monkeypatch.setattr(
        TurnOutcomeController, "prepare_turn_messages",
        lambda **kwargs: (
            [
                SystemMessage(content=kwargs["system_prompt"]),
                kwargs["build_external_request_message"]("pause task input"),
            ],
            False,
        ),
    )
    monkeypatch.setattr(
        TurnOutcomeController, "finish_turn_message_carryover",
        lambda messages, lifecycle_action, active_goal, turn_identity="": SimpleNamespace(
            messages=messages, goal=active_goal, turn_identity=turn_identity, terminal=False,
        ),
    )
    policy = SimpleNamespace(
        mode=AgentMode.SELF_EVOLUTION,
        orchestrator_kind="agent",
        runtime_input_builder=lambda content: agent_module.build_external_request_message(content),
    )

    agent._get_mode_policy = lambda: policy
    agent.is_mental_model_enabled_for_turn = lambda: False
    agent._sync_runtime_state_memory = lambda force=False: None
    agent._seed_runtime_agent_context_for_turn = lambda run_id: None
    agent._create_round_state = lambda: round_state
    agent._apply_active_components_request = lambda processed: None
    agent._get_response_processor = lambda: ResponseProcessor()
    response_surface = SimpleNamespace()
    response_surface.build_state_block = lambda **kwargs: ""
    response_surface.apply_state_feedback = lambda **kwargs: None
    response_surface.emit_visible_response = lambda **kwargs: {
        "last_visible_response_text": "",
        "last_response_tool_calls": [],
    }
    response_surface.record_token_usage = lambda *args, **kwargs: (0, 0)
    agent._get_response_surface_controller = lambda: response_surface
    agent._get_turn_outcome_controller = lambda: outcome_controller
    agent._capture_chat_dataset_candidate_if_needed = lambda *args, **kwargs: None
    agent._record_turn_cache_diagnostics = lambda **kwargs: None
    agent._refresh_retrospective_state_memory = lambda: None
    agent._is_tool_visible_to_current_agent = lambda tool_name: True
    agent._hidden_tool_call_message = lambda tool_name: f"blocked:{tool_name}"
    agent._remember_tool_output = lambda *args, **kwargs: None
    agent.tool_lifecycle = SimpleNamespace(
        execute_tool=tool_executor,
        handle_tool_result=TurnOutcomeController.handle_tool_result
        if hasattr(TurnOutcomeController, "handle_tool_result")
        else (lambda *args, **kwargs: None),
        execute_tools=execute_tools,
    )
    agent._invoke_llm = fake_invoke_llm
    return agent


def _flip_pause_in_tool(state, executed_tools):
    def tool_executor(_tool_call, _messages):
        executed_tools.append(str(_tool_call.get("id")))
        state["pause"] = True
        return ("xml tool result", None)

    return tool_executor


def test_run_loop_pause_before_model_call_records_no_model_call(monkeypatch):
    """(a) 模型调用前暂停：不发模型调用，元数据带 turn_pause 与空 pending。"""

    from agent import TurnPauseRequested  # noqa: F401

    state = {"stop": False, "pause": True}
    executed_tools, model_calls = [], []
    agent = _build_xml_loop_agent(
        monkeypatch, state, tool_ids=["xml_0"],
        executed_tools=executed_tools, model_calls=model_calls,
    )

    result = agent.think_and_act("步骤边界暂停")

    assert model_calls == []
    assert executed_tools == []
    assert result is True
    metadata = agent._last_turn_metadata
    assert metadata["status"] == "stopped"
    assert metadata["stop_reason"] == RESTART_REASON
    assert metadata["turn_pause"]["reason"] == RESTART_REASON
    assert metadata["turn_pause"]["pendingToolCallIds"] == []
    assert metadata["turn_pause"]["iteration"] == 0


def test_run_loop_pause_after_model_return_keeps_pending_tools(monkeypatch):
    """(b)(d-模型) 模型返回后暂停：在途调用跑完，待执行工具不执行且被记录。"""

    state = {"stop": False, "pause": False, "flip_pause_during_model": True}
    executed_tools, model_calls = [], []
    agent = _build_xml_loop_agent(
        monkeypatch, state, tool_ids=["xml_0"],
        executed_tools=executed_tools, model_calls=model_calls,
    )

    result = agent.think_and_act("模型返回后暂停")

    # The model call itself was NOT aborted: it ran to completion.
    assert model_calls == ["invoke"]
    # The captured tool calls never executed.
    assert executed_tools == []
    assert result is True
    metadata = agent._last_turn_metadata
    assert metadata["status"] == "stopped"
    assert metadata["turn_pause"]["reason"] == RESTART_REASON
    assert metadata["turn_pause"]["pendingToolCallIds"] == ["xml_0"]
    assert metadata["turn_pause"]["iteration"] == 1


def test_run_loop_pause_after_tool_return_records_no_pending(monkeypatch):
    """(c)(d-工具) 工具返回后暂停：在途工具跑完，pendingToolCallIds 为空。"""

    state = {"stop": False, "pause": False}
    executed_tools, model_calls = [], []
    agent = _build_xml_loop_agent(
        monkeypatch, state, tool_ids=["xml_0"],
        executed_tools=executed_tools, model_calls=model_calls,
    )
    # The pause arrives while the tool is executing; the tool must finish.
    agent.tool_lifecycle.execute_tools = (
        lambda tool_calls, messages: _execute_tools_with_pause_flip(
            agent, state, executed_tools, tool_calls, messages,
        )
    )

    result = agent.think_and_act("工具返回后暂停")

    assert executed_tools == ["xml_0"]
    assert model_calls == ["invoke"]
    assert result is True
    metadata = agent._last_turn_metadata
    assert metadata["status"] == "stopped"
    assert metadata["turn_pause"]["pendingToolCallIds"] == []
    assert metadata["turn_pause"]["iteration"] == 1


def _execute_tools_with_pause_flip(agent, state, executed_tools, tool_calls, messages):
    lifecycle_action = None
    for tool_call in tool_calls:
        result, lifecycle_action = agent.tool_lifecycle.execute_tool(tool_call, messages)
        if lifecycle_action in ("restart", "hibernated", "turn_complete"):
            break
        agent.tool_lifecycle.handle_tool_result(tool_call, result, lifecycle_action, messages)
    # The pause lands only after every captured call has finished.
    state["pause"] = True
    return lifecycle_action


# ---------------------------------------------------------------------------
# Worker pause settlement payload
# ---------------------------------------------------------------------------


def test_apply_session_turn_pause_settlement_builds_pause_payload(monkeypatch):
    """(f) worker 结算：pause 增量字段齐全，marker 为具体续跑提示，reason 保持既有重启原因。"""

    controller = session_service.SessionTurnControl(session_id="session-pause", turn_id="turn-pause")
    controller.request_pause(RESTART_REASON)
    monkeypatch.setattr(session_service, "get_web_language", lambda: "zh")
    monkeypatch.setattr(session_service, "text_for", lambda lang, zh="", en="": zh)
    monkeypatch.setattr(session_service, "_load_session_conversation_events_cached", lambda _: [])
    monkeypatch.setattr(session_service, "_now_timestamp", lambda: "2026-11-26T00:00:00Z")
    monkeypatch.setattr(session_service, "_get_session_stop_reason", lambda _: "")
    monkeypatch.setattr(session_service, "_get_turn_control_stop_reason", lambda _: "")

    result = {
        "status": "stopped",
        "summary": "部分进度",
        "raw_output": "部分进度",
        "turn_pause": {
            "reason": RESTART_REASON,
            "iteration": 2,
            "pendingToolCallIds": ["call-1", "call-2"],
        },
    }
    session_service.apply_session_turn_pause_settlement(
        "session-pause", result, turn_control=controller, turn_id="turn-pause",
    )

    assert result["stop_requested"] is True
    assert result["stop_reason"] == RESTART_REASON
    pause = result["pause"]
    assert pause["reason"] == RESTART_REASON
    assert pause["iteration"] == 2
    assert pause["pendingToolCallIds"] == ["call-1", "call-2"]
    assert pause["writeIntent"] is False
    assert pause["modelSelection"] is None
    assert pause["originalPromptTurnId"] == "turn-pause"
    assert pause["pausedAt"] == "2026-11-26T00:00:00Z"
    assert "步骤边界暂停" in pause["marker"]
    assert "不要重复已经完成的工具调用" in pause["marker"]


def test_apply_session_turn_pause_settlement_drops_pause_when_stop_wins(monkeypatch):
    controller = session_service.SessionTurnControl(session_id="session-pause", turn_id="turn-pause")
    controller.request_pause(RESTART_REASON)
    monkeypatch.setattr(session_service, "get_web_language", lambda: "zh")
    monkeypatch.setattr(session_service, "_get_turn_control_stop_reason", lambda _: RESTART_REASON)

    result = {"status": "stopped", "turn_pause": {"reason": RESTART_REASON}}
    session_service.apply_session_turn_pause_settlement(
        "session-pause", result, turn_control=controller, turn_id="turn-pause",
    )
    assert "pause" not in result


# ---------------------------------------------------------------------------
# Persist: terminal payload with pause + concrete marker + journal replay
# ---------------------------------------------------------------------------


@pytest.fixture
def pause_session(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "get_web_language", lambda: "zh")
    monkeypatch.setattr(session_service, "text_for", lambda lang, zh="", en="": zh)
    monkeypatch.setattr(session_service, "_record_session_turn_lifecycle_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_record_session_cycle_message", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_persist_chat_turn_work_run", lambda **kwargs: None)
    monkeypatch.setattr(session_service, "_clear_session_live_output", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_record_session_turn_visible_message", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_record_session_turn_tool_calls", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_record_session_llm_usage_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_record_session_turn_result_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_record_session_execution_registry_event", lambda *args, **kwargs: None)
    save_chat_state(tmp_path, {"version": 1, "conversations": [{
        "conversation_id": "session-pause", "title": "Pause", "last_turn_status": "running",
    }]})
    append_conversation_event(tmp_path, "session-pause", "turn-pause", EVENT_TURN_STARTED, status="running")
    return tmp_path


def _pause_settle_result():
    return {
        "status": "stopped",
        "summary": "已完成一半，剩余步骤待续。",
        "raw_output": "已完成一半，剩余步骤待续。",
        "stop_requested": True,
        "stop_reason": RESTART_REASON,
        "tool_call_count": 1,
        "tool_trace": [],
        "pause": {
            "reason": RESTART_REASON,
            "iteration": 2,
            "pendingToolCallIds": ["call-1"],
            "writeIntent": False,
            "modelSelection": None,
            "originalPromptTurnId": "turn-pause",
            "pausedAt": "2026-11-26T00:00:00Z",
            "marker": (
                "<turn_interrupted>\n上一轮因工作台重启在步骤边界暂停："
                "不要重复已经完成的工具调用。\n</turn_interrupted>"
            ),
        },
    }


def test_persist_pause_result_keeps_restart_reason_and_pause_payload(pause_session, monkeypatch):
    """(f) 终态仍是 turn_interrupted，reason 保持 electron_user_restart，payload 带 pause 与具体 marker。"""

    monkeypatch.setattr(session_service, "_is_session_stop_requested", lambda _: False)
    monkeypatch.setattr(session_service, "_get_session_stop_reason", lambda _: "")
    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda *args: True)
    session_service._persist_session_turn_result(
        "session-pause", _pause_settle_result(), turn_id="turn-pause",
    )

    terminal = [event for event in load_conversation_events(pause_session, "session-pause")
                if event.event_type == EVENT_TURN_INTERRUPTED]
    assert len(terminal) == 1
    payload = terminal[0].payload
    assert payload["reason"] == RESTART_REASON
    assert payload["finalStatus"] == "stopped_by_user"
    assert payload["pause"]["pendingToolCallIds"] == ["call-1"]
    assert payload["pause"]["originalPromptTurnId"] == "turn-pause"
    assert "不要重复已经完成的工具调用" in payload["marker"]
    assert payload["marker"] != session_service.TURN_INTERRUPTED_MARKER
    row = load_session_chat_state(pause_session, "session-pause")
    assert row["last_turn_status"] == "ready"
    assert row["last_turn_terminal_reason"] == "stopped_by_user"


def test_persist_pause_result_without_session_stop_keeps_single_terminal(pause_session, monkeypatch):
    monkeypatch.setattr(session_service, "_is_session_stop_requested", lambda _: False)
    monkeypatch.setattr(session_service, "_get_session_stop_reason", lambda _: "")
    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda *args: True)
    session_service._persist_session_turn_result(
        "session-pause", _pause_settle_result(), turn_id="turn-pause",
    )
    events = load_conversation_events(pause_session, "session-pause")
    terminal = [event for event in events if event.event_type == EVENT_TURN_INTERRUPTED]
    assert len(terminal) == 1


def test_pause_terminal_replay_is_marker_text_without_orphan_tool_calls(pause_session, monkeypatch):
    """(k) 账本回放：system 消息是 marker 文本，没有孤儿 tool_calls。"""

    monkeypatch.setattr(session_service, "_is_session_stop_requested", lambda _: False)
    monkeypatch.setattr(session_service, "_get_session_stop_reason", lambda _: "")
    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda *args: True)
    session_service._persist_session_turn_result(
        "session-pause", _pause_settle_result(), turn_id="turn-pause",
    )

    messages = model_visible_messages_from_events(
        load_conversation_events(pause_session, "session-pause")
    )
    interrupted = [m for m in messages if m.get("metadata", {}).get("kind") == "turn_interrupted"]
    assert len(interrupted) == 1
    assert interrupted[0]["role"] == "system"
    assert interrupted[0]["content"].startswith("<turn_interrupted>")
    assert "不要重复已经完成的工具调用" in interrupted[0]["content"]
    assert interrupted[0]["metadata"]["reason"] == RESTART_REASON
    # The pending tool calls never executed, so replay must not carry any
    # assistant tool_calls (no orphans waiting for results).
    for message in messages:
        assert not message.get("tool_calls")
