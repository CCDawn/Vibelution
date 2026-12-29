"""Session diagnosis must not fall through to another workspace."""
from types import SimpleNamespace

from core.infrastructure import developer_sandbox, mental_model
from core.web.services.session import timeline


def test_diagnosis_prefers_explicit_workspace_then_current_sandbox(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(timeline, "_service", lambda: SimpleNamespace(PROJECT_ROOT=tmp_path))
    monkeypatch.setattr(developer_sandbox, "sandboxed_workspace_path", lambda root: root / "active")
    monkeypatch.setattr(developer_sandbox, "formal_workspace_path", lambda root: root / "formal")

    def observe(*, workspace_root):
        seen.append(workspace_root)
        raise FileNotFoundError

    monkeypatch.setattr(mental_model, "get_mental_model", observe)
    timeline._diagnosis_mental_snapshot("zh", session_workspace=tmp_path / "session")
    timeline._diagnosis_mental_snapshot("zh")
    assert seen == [str(tmp_path / "session"), str(tmp_path / "active")]
