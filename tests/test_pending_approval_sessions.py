"""Directory-scoped badges never project approval arguments or hidden sessions."""
from types import SimpleNamespace

from core.web.routes import sessions
from core.web.services.session import tool_approvals


def test_only_visible_pending_session_ids_are_returned(monkeypatch):
    requests = {
        str(index): SimpleNamespace(session_id=session, status=status)
        for index, (session, status) in enumerate([
            ("b", "pending"), ("a", "pending"), ("b", "pending"),
            ("hidden", "pending"), ("decided", "approved"),
        ])
    }
    monkeypatch.setattr(tool_approvals, "_REQUESTS", requests)

    def directory(*, repair_collisions):
        assert not repair_collisions
        return [{"id": name} for name in ("a", "b", "decided")]

    monkeypatch.setattr(sessions, "list_sessions", directory)
    assert sessions.pending_tool_approval_sessions() == ["a", "b"]
    requests["0"].status = requests["2"].status = "declined"
    assert sessions.pending_tool_approval_sessions() == ["a"]


def test_no_pending_work_does_not_scan_the_directory(monkeypatch):
    monkeypatch.setattr(tool_approvals, "_REQUESTS", {})
    monkeypatch.setattr(sessions, "list_sessions", lambda: 1 / 0)
    assert sessions.pending_tool_approval_sessions() == []
