from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core.ui.chat_state import CHAT_STATE_VERSION, load_chat_state, save_chat_state
from core.web.services import agent_directory_service, session_service


def _assistant_visible_text(message: dict) -> str:
    return "\n".join(
        str(item.get("text") or "").strip()
        for item in list(message.get("turnItems") or [])
        if str(item.get("type") or "") in {"agent_message", "error"}
        if str(item.get("text") or "").strip()
    )


def _seed_session(root: Path) -> None:
    save_chat_state(
        root,
        {
            "version": CHAT_STATE_VERSION,
            "active_conversation_id": "session-live",
            "updated_at": "2026-05-22T12:00:00",
            "conversations": [
                {
                    "conversation_id": "session-live",
                    "title": "Agent 会话",
                    "updated_at": "2026-05-22T12:00:00",
                    "last_turn_status": "ready",
                    "messages": [],
                    "active_task": None,
                }
            ],
        },
    )


@pytest.mark.parametrize("user_opt_in", [True, False])
def test_bare_done_marker_keeps_previous_visible_continuation_reply(tmp_path, monkeypatch, user_opt_in):
    # The scripted Agent never makes provider calls or needs operator credentials.
    monkeypatch.setattr(session_service, "sync_llm_key_env_from_persisted_user_env", lambda **_: {"ok": True})
    _seed_session(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="Done Marker Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
    )
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    save_chat_state(tmp_path, state)
    monkeypatch.setattr(
        session_service,
        "get_web_chat_config",
        lambda: SimpleNamespace(max_continuation_turns=2),
    )
    calls = []

    class DoneMarkerAgent:
        def seed_chat_history(self, messages):
            self.messages = list(messages)

        def run_single_turn(self, initial_prompt=None):
            calls.append(initial_prompt)
            if len(calls) == 1:
                return {
                    "status": "completed",
                    "summary": "结果如下：项目审查完成，核心问题集中在回答持久化。",
                    "raw_output": "结果如下：项目审查完成，核心问题集中在回答持久化。",
                    "outcome": "progress",
                    "read_files": ["README.md"],
                    "tool_call_count": 1,
                    "tool_trace": [
                        {"name": "read_file_tool", "args": {"file_path": "README.md"}},
                    ],
                }
            return {
                "status": "completed",
                "summary": "outcome=done",
                "raw_output": "outcome=done",
                "outcome": "done",
                "tool_call_count": 0,
                "tool_trace": [],
            }

    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    monkeypatch.setattr(session_service, "create_chat_agent", lambda **_kwargs: DoneMarkerAgent())
    def run_inline(context):
        if not user_opt_in:
            context = {**context, "allow_internal_auto_continue": True}
        return session_service._run_session_turn(context)

    monkeypatch.setattr(session_service, "_schedule_session_turn", run_inline)

    prompt = "自主执行：审查项目并汇报" if user_opt_in else "审查项目并汇报"
    payload = session_service.submit_session_message("session-live", prompt)

    assert len(calls) == 2
    assistant = payload["messages"][-1]
    assert assistant["role"] == "assistant"
    assert _assistant_visible_text(assistant) == "结果如下：项目审查完成，核心问题集中在回答持久化。"
    assert "outcome=done" not in str(payload)
    assert payload["activeTask"] is None
