"""The compression send and its token budget use the same native receipt notice."""
import json
from types import SimpleNamespace

import pytest

from core.assistant_runtime import native
from core.chat import turn_journal
from core.infrastructure import native_runtime
from core.orchestration.turn_compression import build_context_compression_notice
from core.web.services import agent_directory_service


def _event(request, turn="current", session="one", status="succeeded"):
    call = {
        "name": "personal_assistant_manage_tool", "semanticStatus": status,
        "arguments": {"action": "team_update", "arguments_json": json.dumps({
            "request_id": request, "updates": {"members": [{"role": "private-data"}]},
        })},
        "result": json.dumps({
            "source": "launcher-assistant", "requestId": request, "action": "team_update",
            "status": "completed", "verified": True, "reused": False,
        }),
    }
    return SimpleNamespace(session_id=session, turn_id=turn, event_type="tool_result",
                           payload={"toolCall": call})


@pytest.mark.parametrize("case", ["live", "other_agent", "workbench", "settled", "rotated"])
def test_native_notice_restores_only_current_approved_actions(monkeypatch, tmp_path, case):
    events = [_event("other-turn", turn="previous"), _event("other-session", session="two"),
              _event("saved-first"), _event("conflicting", status="failed"), _event("saved-later")]
    if case == "settled":
        events.append(SimpleNamespace(session_id="one", turn_id="current", event_type="turn_completed"))
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: case != "workbench")
    monkeypatch.setattr(agent_directory_service, "current_agent_runtime", lambda: {
        "agentId": "other" if case == "other_agent" else "agent", "sessionId": "one", "turnId": "current",
    })
    bindings = iter([("one", "agent", 1), ("one", "agent", 2 if case == "rotated" else 1)])
    monkeypatch.setattr(native, "_session_read_binding", lambda: next(bindings))
    monkeypatch.setattr(native, "assistant_native_root", lambda: tmp_path)
    monkeypatch.setattr(turn_journal, "load_turn_events", lambda root, session: events)
    text = build_context_compression_notice(36000, 13000).content
    assert "36000" in text and "13000" in text
    for token in ("saved-first", "saved-later", "members"):
        assert (token in text) == (case == "live")
    assert not any(token in text for token in ("private-data", "other-turn", "other-session", "conflicting"))
