from core.infrastructure import developer_sandbox
from core.web.services import agent_directory_service, session_service
from tests.helpers.web_chat_state import _seed_chat_state


def test_detail_resolves_formal_workspace_once_and_refreshes_on_next_read(monkeypatch, tmp_path):
    resolutions = []
    workspace = tmp_path / "active-workspace"

    def resolve(root):
        resolutions.append(root)
        return workspace

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(developer_sandbox, "load_project_identity", lambda _: {})
    monkeypatch.setattr(developer_sandbox, "resolve_project_workspace_home", resolve)
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)
    _seed_chat_state(tmp_path)
    resolutions.clear()

    detail = session_service.get_session_detail("session-live", include_secondary=False)

    assert detail is not None
    assert detail["id"] == "session-live"
    assert resolutions == [tmp_path]
    assert developer_sandbox._FORMAL_WORKSPACE_SNAPSHOT.get() is None

    # The next read rechecks routing, even if the same project/session is used.
    workspace = tmp_path / "next-workspace"
    resolutions.clear()
    _seed_chat_state(tmp_path, conversations=[{
        "conversation_id": "session-live",
        "title": "Next workspace",
        "last_turn_status": "ready",
        "messages": [{"role": "user", "content": "Only in the next workspace"}],
    }])
    resolutions.clear()
    next_detail = session_service.get_session_detail("session-live", include_secondary=False)

    assert next_detail is not None
    assert next_detail["title"] == "Next workspace"
    assert any(item.get("content") == "Only in the next workspace" for item in next_detail["messages"])
    assert resolutions == [tmp_path]
    assert (workspace / "sessions" / "session-live").exists()
    assert developer_sandbox._FORMAL_WORKSPACE_SNAPSHOT.get() is None
