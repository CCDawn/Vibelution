"""Direct launches must remain attached to their validated source Session."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.web.services import cli_agent_workbench as workbench
from core.web.services import cli_agent_terminal_service as terminals
from core.web.services import session_service


@pytest.fixture
def launch_owner(monkeypatch):
    calls = []
    monkeypatch.setattr(workbench, "validate_source_session", lambda source: calls.append(("validate", source)))
    state = {"terminalSessionId": "term-one", "sourceSessionId": "session-one", "adapterId": "codex_code", "alive": True}
    monkeypatch.setattr(terminals, "ensure_cli_agent_terminal_session", lambda **kwargs: calls.append(kwargs) or dict(state))
    monkeypatch.setattr(session_service, "append_cli_agent_lifecycle_event", lambda *a, **kw: {"eventId": "linked-one"})
    return calls, state


def test_launch_uses_owner_without_sending_task_and_returns_link(launch_owner):
    calls, _ = launch_owner
    result = workbench.launch(agent_type="codex_code", source_session_id="session-one")
    assert calls[0] == ("validate", "session-one")
    assert [item["intent"] for item in calls[1:]] == ["view", "start"]
    assert all(item["send_initial_task"] is False for item in calls[1:])
    assert result["lifecycleEvent"]["eventId"] == "linked-one"


def test_launch_does_not_take_another_sessions_terminal(launch_owner):
    calls, state = launch_owner
    state["sourceSessionId"] = "someone-else"
    with pytest.raises(terminals.CliAgentTerminalError, match="另一会话"):
        workbench.launch(agent_type="codex_code", source_session_id="session-one")
    assert not any(isinstance(item, dict) and item["intent"] == "start" for item in calls)


def test_invalid_source_cannot_spawn(monkeypatch, launch_owner):
    calls, _ = launch_owner
    def deny(_):
        raise terminals.CliAgentTerminalError("SESSION_UNAVAILABLE", "unavailable")
    monkeypatch.setattr(workbench, "validate_source_session", deny)
    with pytest.raises(terminals.CliAgentTerminalError):
        workbench.launch(agent_type="codex_code", source_session_id="session-one")
    assert calls == []


def test_launch_route_rejects_unsafe_modes_and_extra_fields(launch_owner):
    from core.web.routes.cli_agents import router
    app = FastAPI()
    app.include_router(router, prefix="/api")
    with TestClient(app) as client:
        for bad in ({"mode": "unrestricted"}, {"allowUnsafePermissions": True}):
            assert client.post("/api/cli-agents/terminal-sessions/launch", json={"sourceSessionId": "session-one", **bad}).status_code == 422
        response = client.post("/api/cli-agents/terminal-sessions/launch", json={"sourceSessionId": "session-one"})
        assert response.status_code == 200
        assert response.json()["terminalSessionId"] == "term-one"


def test_launch_does_not_claim_link_when_journal_unconfirmed(monkeypatch, launch_owner):
    monkeypatch.setattr(session_service, "append_cli_agent_lifecycle_event", lambda *a, **kw: None)
    with pytest.raises(terminals.CliAgentTerminalError) as caught:
        workbench.launch(agent_type="codex_code", source_session_id="session-one")
    assert caught.value.code == "OPERATION_UNCONFIRMED"


def test_stop_does_not_publish_closed_until_owner_confirms(monkeypatch):
    from core.web.routes import cli_agents as routes
    events = []
    monkeypatch.setattr(routes, "stop_cli_agent_terminal_session", lambda _: {
        "terminalSessionId": "term-one", "sourceSessionId": "session-one", "status": "stopping", "alive": True})
    monkeypatch.setattr(routes, "append_cli_agent_lifecycle_event", lambda *a, **kw: events.append(kw))
    assert routes.cli_agent_terminal_stop("term-one")["status"] == "stopping"
    assert events == []
