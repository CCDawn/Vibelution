"""Native session cleanup service behavior and platform-cleanup wrappers."""

from __future__ import annotations

import copy
import json
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

import vibelution_storage
from core.web.services import session_service
from core.web.services.local_assistant import platform_cleanup_native
from core.web.services.session import agent_sessions, directory_runtime, session_index_stream


class _AdmitLock:
    def __init__(self) -> None:
        self.acquired = 0
        self.released = 0

    def acquire(self) -> None:
        self.acquired += 1

    def release(self) -> None:
        self.released += 1


class _GuardFakeService:
    _DIRECT_SESSION_COLLISION_REPAIR_LOCK = threading.RLock()
    SessionBusyError = session_service.SessionBusyError
    SessionNotFoundError = session_service.SessionNotFoundError
    SessionValidationError = session_service.SessionValidationError
    CHAT_STATE_VERSION = 1

    def __init__(self, conversations, *, agent=None, fail_on_event=None) -> None:
        self.PROJECT_ROOT = Path("C:/fake-project")
        self._conversations = copy.deepcopy(conversations)
        self._agent = agent
        self._fail_on_event = fail_on_event
        self._admit_lock = _AdmitLock()
        self._CHAT_STATE_LOCK = nullcontext()
        self.events = []
        self.sentinel = RuntimeError("reached-after-guard")

    def _perf_counter(self):
        return time.perf_counter()

    def _elapsed_ms(self, started_at):
        return 0

    def get_web_language(self):
        return "zh"

    def text_for(self, lang, **kwargs):
        return str(kwargs.get("en") or kwargs.get("zh") or "error")

    def _session_has_openable_body(self, session_id):
        return True

    def _session_submit_admit_lock(self, session_id):
        return self._admit_lock

    def load_chat_state(self, project_root):
        return {
            "version": 1,
            "active_conversation_id": "",
            "conversations": copy.deepcopy(self._conversations),
        }

    def _materialize_agent_directory_conversation_locked(self, payload, session_id, source=""):
        return None

    def _repair_stale_running_conversations(self, payload):
        return payload

    def _ensure_conversation_workspace_metadata(self, conversation):
        return None

    def get_agent(self, agent_id, include_archived=False):
        if self._agent is None:
            return None
        if (
            not include_archived
            and str(self._agent.get("status") or "").strip().lower() == "archived"
        ):
            return None
        return self._agent

    def _invalidate_session_list_cache_core(self):
        return None

    def _is_session_workspace_intentionally_deleted(self, session_id):
        return False

    def _is_session_stop_requested(self, session_id):
        return False

    def _is_session_running(self, session_id):
        return False

    def _record_session_delete_event(self, event, **kwargs):
        if event == self._fail_on_event:
            raise self.sentinel
        self.events.append((event, kwargs))


def _fake_domain_service(monkeypatch, fake):
    import core.web.services as services

    monkeypatch.setattr(services, "session_service", fake)
    return fake


def _archived_conversation(session_id="s1", *, agent_id="agent-1"):
    return {
        "conversation_id": session_id,
        "agent_id": agent_id,
        "archive_state": {"status": "archived", "source": "session_archive"},
        "archiveState": {"status": "archived", "source": "session_archive"},
        "messages": [],
        "last_turn_status": "ready",
    }


def _assert_no_path_or_secret(payload, *needles):
    text = json.dumps(payload, ensure_ascii=False)
    for needle in needles:
        assert str(needle) not in text
        assert str(needle).replace("\\", "/") not in text.replace("\\", "/")


# ---------------------------------------------------------------------------
# cleanup_only hard gates inside _delete_chat_session_state
# ---------------------------------------------------------------------------


def test_cleanup_only_blocks_not_archived_and_releases_admit_lock(monkeypatch):
    conversation = _archived_conversation()
    conversation.pop("archive_state")
    conversation.pop("archiveState")
    fake = _fake_domain_service(
        monkeypatch,
        _GuardFakeService([conversation]),
    )
    with pytest.raises(agent_sessions._SessionCleanupBlocked) as raised:
        agent_sessions._delete_chat_session_state("s1", cleanup_only=True)
    assert raised.value.code == "not_archived"
    assert fake._admit_lock.acquired == 1 and fake._admit_lock.released == 1


def test_cleanup_only_blocks_agent_direct_session(monkeypatch):
    fake = _fake_domain_service(
        monkeypatch,
        _GuardFakeService(
            [_archived_conversation()],
            agent={"agentId": "agent-1", "directSessionId": "s1"},
        ),
    )
    with pytest.raises(agent_sessions._SessionCleanupBlocked) as raised:
        agent_sessions._delete_chat_session_state("s1", cleanup_only=True)
    assert raised.value.code == "agent_direct_session"
    assert fake._admit_lock.released == 1


def test_cleanup_only_blocks_archived_agent_direct_session(monkeypatch):
    fake = _fake_domain_service(
        monkeypatch,
        _GuardFakeService(
            [_archived_conversation()],
            agent={
                "agentId": "agent-1",
                "status": "archived",
                "directSessionId": "s1",
            },
        ),
    )
    with pytest.raises(agent_sessions._SessionCleanupBlocked) as raised:
        agent_sessions._delete_chat_session_state("s1", cleanup_only=True)
    assert raised.value.code == "agent_direct_session"
    assert fake._admit_lock.released == 1


@pytest.mark.parametrize(
    "child_link",
    [
        {"parent_session_id": "s1"},
        {"parentSessionId": " s1 "},
        {"root_session_id": "s1"},
        {"rootSessionId": "s1"},
    ],
)
def test_cleanup_only_blocks_any_child_session_reference(monkeypatch, child_link):
    conversations = [
        _archived_conversation(),
        {"conversation_id": "child", **child_link},
    ]
    fake = _fake_domain_service(monkeypatch, _GuardFakeService(conversations))
    with pytest.raises(agent_sessions._SessionCleanupBlocked) as raised:
        agent_sessions._delete_chat_session_state("s1", cleanup_only=True)
    assert raised.value.code == "has_child_sessions"
    assert fake._admit_lock.released == 1


def test_default_delete_path_does_not_apply_cleanup_only_gates(monkeypatch):
    conversation = _archived_conversation()
    conversation.pop("archive_state")
    conversation.pop("archiveState")
    fake = _fake_domain_service(
        monkeypatch,
        _GuardFakeService([conversation], fail_on_event="requested"),
    )
    with pytest.raises(RuntimeError) as raised:
        agent_sessions._delete_chat_session_state("s1")
    assert raised.value is fake.sentinel
    assert fake._admit_lock.released == 1


# ---------------------------------------------------------------------------
# delete_archived_session_for_cleanup
# ---------------------------------------------------------------------------


class _Future:
    def __init__(self, value=None, exc=None) -> None:
        self._value = value
        self._exc = exc

    def result(self, timeout=None):
        if self._exc is not None:
            raise self._exc
        return self._value


class _FakeRepository:
    def __init__(self, outcome=None, exc=None) -> None:
        self.outcome = outcome or {"status": "purged"}
        self.exc = exc
        self.calls = []

    def purge_archived_directory_session(self, session_id):
        self.calls.append(session_id)
        return _Future(self.outcome, self.exc)


@pytest.fixture
def delete_env(tmp_path, monkeypatch):
    state = SimpleNamespace(
        root=tmp_path,
        runtime=tmp_path / "runtime",
        conversations={},
        tombstones=set(),
        deleted=[],
        delete_exception=None,
        load_calls=[],
        published=[],
        invalidated=0,
        store=None,
        repository=None,
        store_root=tmp_path,
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        vibelution_storage,
        "resolve_project_runtime_home",
        lambda root: state.runtime,
    )

    def load_session_chat_state(project_root, session_id):
        state.load_calls.append(session_id)
        return copy.deepcopy(state.conversations.get(session_id))

    def delete_chat_session_state(session_id, **kwargs):
        if state.delete_exception is not None:
            raise state.delete_exception
        state.deleted.append((session_id, dict(kwargs)))

    monkeypatch.setattr(
        session_service, "load_session_chat_state", load_session_chat_state
    )
    monkeypatch.setattr(
        session_service,
        "_is_session_workspace_intentionally_deleted",
        lambda session_id: session_id in state.tombstones,
    )
    monkeypatch.setattr(
        session_service, "_delete_chat_session_state", delete_chat_session_state
    )
    monkeypatch.setattr(
        session_service,
        "_invalidate_session_list_cache",
        lambda: setattr(state, "invalidated", state.invalidated + 1),
    )
    monkeypatch.setattr(
        session_index_stream,
        "publish_session_index_change_safely",
        lambda session_id, change_type: state.published.append((session_id, change_type)),
    )
    monkeypatch.setattr(
        directory_runtime, "get_open_directory_store", lambda: state.store
    )
    monkeypatch.setattr(
        directory_runtime, "directory_store_project_root", lambda: state.store_root
    )

    def set_directory_outcome(outcome=None, *, exc=None):
        repository = _FakeRepository(outcome, exc)
        state.repository = repository
        state.store = SimpleNamespace(repository=repository)
        return repository

    state.set_directory_outcome = set_directory_outcome
    return state


@pytest.mark.parametrize("bad_id", ["", " s1", "bad/id", "a" * 161, "../s1", None, 7])
def test_delete_archived_session_rejects_unsafe_ids_without_loading(delete_env, bad_id):
    result = agent_sessions.delete_archived_session_for_cleanup(bad_id)
    assert result["schemaVersion"] == 1
    assert result["ok"] is True
    assert result["status"] == "blocked"
    assert result["reason"] == "validation_failed"
    assert delete_env.load_calls == []


def test_delete_archived_session_missing_uses_tombstone(delete_env):
    missing = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert missing["status"] == "not_found" and missing["ok"] is True
    delete_env.tombstones.add("s1")
    deleted = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert deleted["status"] == "already_deleted" and deleted["sessionId"] == "s1"
    assert delete_env.deleted == []


@pytest.mark.parametrize(
    "task_dir",
    ["local_assistant_tasks", "external_agents"],
)
def test_delete_archived_session_blocks_task_reference(delete_env, task_dir):
    delete_env.conversations["s1"] = _archived_conversation()
    tasks = delete_env.runtime / task_dir / "tasks"
    tasks.mkdir(parents=True)
    (tasks / "eat-1.json").write_text(
        json.dumps({"taskId": "eat-1", "sessionId": "s1"}), encoding="utf-8"
    )
    result = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert result == {
        "schemaVersion": 1,
        "ok": True,
        "status": "blocked",
        "reason": "task_bound_session",
        "sessionId": "s1",
    }
    assert delete_env.deleted == []


def test_delete_archived_session_fails_closed_on_unreadable_task_store(delete_env):
    delete_env.conversations["s1"] = _archived_conversation()
    tasks = delete_env.runtime / "local_assistant_tasks" / "tasks"
    tasks.mkdir(parents=True)
    (tasks / "eat-bad.json").write_text("{not-json", encoding="utf-8")
    result = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert result["ok"] is True
    assert result["status"] == "blocked"
    assert result["reason"] == "task_store_unreadable"
    assert delete_env.deleted == []


@pytest.mark.parametrize("reader", ["records", "state"])
def test_delete_archived_session_blocks_archived_agent_direct_binding(
    delete_env, monkeypatch, reader
):
    delete_env.conversations["s1"] = _archived_conversation()
    archived_agent = {
        "agentId": "agent-1",
        "status": "archived",
        "directSessionId": "s1",
    }
    if reader == "records":
        directory = SimpleNamespace(
            load_agent_records=lambda *, direct_session_ids: [archived_agent]
        )
    else:
        directory = SimpleNamespace(
            load_state=lambda: {"agents": [archived_agent]}
        )
    monkeypatch.setattr(session_service, "agent_directory_service", directory)
    result = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert result == {
        "schemaVersion": 1,
        "ok": True,
        "status": "blocked",
        "reason": "agent_direct_session",
        "sessionId": "s1",
    }
    assert delete_env.deleted == []


@pytest.mark.parametrize(
    ("exception_factory", "expected_status", "expected_reason"),
    [
        (lambda: agent_sessions._SessionCleanupBlocked("not_archived"), "blocked", "not_archived"),
        (lambda: agent_sessions._SessionCleanupBlocked("agent_direct_session"), "blocked", "agent_direct_session"),
        (lambda: agent_sessions._SessionCleanupBlocked("has_child_sessions"), "blocked", "has_child_sessions"),
        (lambda: session_service.SessionBusyError("secret busy detail"), "busy", "busy"),
        (lambda: session_service.SessionValidationError("secret validation"), "blocked", "validation_failed"),
    ],
)
def test_delete_archived_session_maps_native_refusals_without_leaking_text(
    delete_env, exception_factory, expected_status, expected_reason
):
    delete_env.conversations["s1"] = _archived_conversation()
    delete_env.delete_exception = exception_factory()
    result = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert result["schemaVersion"] == 1
    assert result["ok"] is True
    assert result["status"] == expected_status
    assert result["reason"] == expected_reason
    _assert_no_path_or_secret(result, "secret", delete_env.root)


def test_delete_archived_session_maps_not_found_race_with_tombstone(delete_env):
    delete_env.conversations["s1"] = _archived_conversation()
    delete_env.delete_exception = session_service.SessionNotFoundError("gone")
    result = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert result["status"] == "not_found" and result["ok"] is True
    delete_env.tombstones.add("s1")
    result_with_tombstone = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert result_with_tombstone["status"] == "already_deleted"


def test_delete_archived_session_hides_unexpected_exception(delete_env):
    delete_env.conversations["s1"] = _archived_conversation()
    delete_env.delete_exception = RuntimeError(f"secret at {delete_env.root}\\private")
    result = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert result == {
        "schemaVersion": 1,
        "ok": False,
        "status": "failed",
        "error": "session_delete_failed",
    }
    _assert_no_path_or_secret(result, "secret", delete_env.root, "private")


def test_delete_archived_session_purges_directory_row_and_publishes(delete_env):
    delete_env.conversations["s1"] = _archived_conversation()
    repository = delete_env.set_directory_outcome({"status": "purged"})
    result = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert result == {
        "schemaVersion": 1,
        "ok": True,
        "status": "deleted",
        "sessionId": "s1",
        "indexRowPurged": True,
    }
    assert delete_env.deleted == [("s1", {"cleanup_only": True})]
    assert delete_env.published == [("s1", "remove")]
    assert repository.calls == ["s1"]
    assert delete_env.invalidated == 1


def test_delete_archived_session_succeeds_when_directory_store_closed_or_fails(delete_env):
    delete_env.conversations["s1"] = _archived_conversation()
    delete_env.store = None
    result = agent_sessions.delete_archived_session_for_cleanup("s1")
    assert result["status"] == "deleted" and result["indexRowPurged"] is False

    delete_env.conversations["s2"] = _archived_conversation("s2")
    delete_env.set_directory_outcome(exc=RuntimeError("secret directory detail"))
    result = agent_sessions.delete_archived_session_for_cleanup("s2")
    assert result["status"] == "deleted" and result["indexRowPurged"] is False
    _assert_no_path_or_secret(result, "secret", delete_env.root)


def test_cleanup_delete_writes_tombstone_and_purges_real_directory_row(tmp_path, monkeypatch):
    from core.chat.conversation_store import ConversationStore

    store = ConversationStore(tmp_path / "workspace" / "chat" / "conversations.sqlite3")
    store.open()
    try:
        agent = store.repository.create_agent(
            agent_id="agent-a",
            display_name="Agent A",
            kind="assistant",
            config={"modelId": "test-model", "tools": []},
            source="test",
        ).result(timeout=5)
        revision = str(agent["configRevisionId"])
        for session_id in ("s1", "s2"):
            store.repository.create_session(
                session_id=session_id,
                agent_id="agent-a",
                agent_config_revision_id=revision,
                title=session_id,
            ).result(timeout=5)
        store.repository.replace_chat_state(
            {
                "version": 1,
                "active_conversation_id": "s2",
                "updated_at": "2026-12-19T00:00:00",
                "conversations": [
                    {
                        "conversation_id": "s1",
                        "title": "Archived",
                        "archive_state": {"status": "archived"},
                        "archiveState": {"status": "archived"},
                        "messages": [],
                        "last_turn_status": "ready",
                    },
                    {
                        "conversation_id": "s2",
                        "title": "Keep",
                        "messages": [],
                        "last_turn_status": "ready",
                    },
                ],
            }
        ).result(timeout=5)
        monkeypatch.setattr(directory_runtime, "get_open_directory_store", lambda: store)
        monkeypatch.setattr(directory_runtime, "directory_store_project_root", lambda: tmp_path)
        monkeypatch.setattr(directory_runtime, "is_directory_store_open", lambda: True)
        monkeypatch.setattr(
            vibelution_storage,
            "resolve_project_runtime_home",
            lambda root: tmp_path / "runtime",
        )
        result = agent_sessions.delete_archived_session_for_cleanup("s1")
        assert result == {
            "schemaVersion": 1,
            "ok": True,
            "status": "deleted",
            "sessionId": "s1",
            "indexRowPurged": True,
        }
        assert store.repository.get_session("s1", include_archived=True) is None
        assert store.repository.get_session("s2", include_archived=True) is not None
        marker = session_service._session_deleted_marker_path("s1")
        assert marker is not None and marker.is_file()
        assert session_service._is_session_workspace_intentionally_deleted("s1") is True
        marker_payload = json.loads(marker.read_text(encoding="utf-8"))
        assert marker_payload["sessionId"] == "s1"
        assert marker_payload["deleted"] is True
    finally:
        store.close()


# ---------------------------------------------------------------------------
# purge_retired_session_record_for_cleanup
# ---------------------------------------------------------------------------


@pytest.fixture
def retired_env(tmp_path, monkeypatch):
    workspace_root = tmp_path / "workspace" / "sessions"
    workspace_root.mkdir(parents=True)
    state = SimpleNamespace(
        root=tmp_path,
        runtime=tmp_path / "runtime",
        conversation=None,
        active="",
        direct_agent=None,
        roots_error=None,
        roots=[workspace_root],
        workspace_root=workspace_root,
        reparse_paths=set(),
        tombstones=set(),
        published=[],
        invalidated=0,
        store=None,
        repository=None,
        store_root=tmp_path,
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        vibelution_storage,
        "resolve_project_runtime_home",
        lambda root: state.runtime,
    )
    monkeypatch.setattr(
        session_service,
        "load_session_chat_state",
        lambda project_root, session_id: state.conversation,
    )
    monkeypatch.setattr(
        session_service, "load_active_conversation_id", lambda project_root: state.active
    )
    monkeypatch.setattr(
        session_service,
        "_agent_for_direct_session",
        lambda session_id: state.direct_agent,
    )
    monkeypatch.setattr(
        session_service, "_safe_session_workspace_token", lambda session_id: session_id
    )

    def workspace_roots():
        if state.roots_error is not None:
            raise state.roots_error
        return state.roots

    monkeypatch.setattr(session_service, "_agent_session_workspace_roots", workspace_roots)
    monkeypatch.setattr(
        session_service,
        "_path_is_reparse_point",
        lambda path: Path(path) in state.reparse_paths,
    )
    monkeypatch.setattr(
        session_service,
        "_is_session_workspace_intentionally_deleted",
        lambda session_id: session_id in state.tombstones,
    )
    monkeypatch.setattr(
        session_service,
        "_invalidate_session_list_cache",
        lambda: setattr(state, "invalidated", state.invalidated + 1),
    )
    monkeypatch.setattr(
        session_index_stream,
        "publish_session_index_change_safely",
        lambda session_id, change_type: state.published.append((session_id, change_type)),
    )
    monkeypatch.setattr(
        directory_runtime, "get_open_directory_store", lambda: state.store
    )
    monkeypatch.setattr(
        directory_runtime, "directory_store_project_root", lambda: state.store_root
    )

    def set_directory_outcome(outcome=None, *, exc=None):
        repository = _FakeRepository(outcome, exc)
        state.repository = repository
        state.store = SimpleNamespace(repository=repository)
        return repository

    state.set_directory_outcome = set_directory_outcome
    return state


def _write_task_reference(env, session_id: str) -> None:
    tasks = env.runtime / "local_assistant_tasks" / "tasks"
    tasks.mkdir(parents=True, exist_ok=True)
    (tasks / "eat-1.json").write_text(
        json.dumps({"taskId": "eat-1", "sessionId": session_id}), encoding="utf-8"
    )


@pytest.mark.parametrize("bad_id", ["", " s1", "bad/id", "a" * 161, "../s1", None])
def test_purge_retired_session_validates_id(retired_env, bad_id):
    result = agent_sessions.purge_retired_session_record_for_cleanup(bad_id)
    assert result["ok"] is True
    assert result["status"] == "blocked"
    assert result["reason"] == "validation_failed"


def test_purge_retired_session_refuses_runtime_and_active_session(retired_env):
    retired_env.conversation = {"conversation_id": "s1"}
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result["status"] == "blocked" and result["reason"] == "has_runtime_state"

    retired_env.conversation = None
    retired_env.active = "s1"
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result["status"] == "blocked" and result["reason"] == "active_session"


def test_purge_retired_session_refuses_direct_binding_and_task_reference(retired_env):
    retired_env.direct_agent = {"agentId": "agent-1", "directSessionId": "s1"}
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result["status"] == "blocked" and result["reason"] == "agent_direct_session"

    retired_env.direct_agent = None
    _write_task_reference(retired_env, "s1")
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result["status"] == "blocked" and result["reason"] == "task_bound_session"


def test_purge_retired_session_refuses_unsafe_or_active_workspace(retired_env):
    retired_env.roots_error = ValueError("secret resolution detail")
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result["status"] == "blocked" and result["reason"] == "unsafe_workspace"

    retired_env.roots_error = None
    candidate = retired_env.workspace_root / "s1"
    retired_env.reparse_paths.add(candidate)
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result["status"] == "blocked" and result["reason"] == "unsafe_workspace"

    retired_env.reparse_paths.clear()
    candidate.mkdir(parents=True)
    (candidate / "turn_journal.jsonl").write_text("private transcript", encoding="utf-8")
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result["status"] == "blocked" and result["reason"] == "workspace_activity"
    assert (candidate / "turn_journal.jsonl").read_text(encoding="utf-8") == "private transcript"


def test_purge_retired_session_purges_row_without_touching_tombstoned_workspace(retired_env):
    candidate = retired_env.workspace_root / "s1"
    candidate.mkdir(parents=True)
    (candidate / "turn_journal.jsonl").write_text("kept body", encoding="utf-8")
    (candidate / ".session_deleted").write_text('{"deleted":true}', encoding="utf-8")
    retired_env.tombstones.add("s1")
    repository = retired_env.set_directory_outcome({"status": "purged"})
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result == {
        "schemaVersion": 1,
        "ok": True,
        "status": "purged",
        "sessionId": "s1",
    }
    assert repository.calls == ["s1"]
    assert retired_env.published == [("s1", "remove")]
    assert retired_env.invalidated == 1
    assert (candidate / "turn_journal.jsonl").read_text(encoding="utf-8") == "kept body"


def test_purge_retired_session_allows_absent_workspace(retired_env):
    retired_env.set_directory_outcome({"status": "purged"})
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result["status"] == "purged"


@pytest.mark.parametrize(
    ("outcome", "expected_status", "expected_reason"),
    [
        ({"status": "missing"}, "already_missing", None),
        ({"status": "not_archived"}, "not_archived", None),
        ({"status": "referenced"}, "blocked", "has_dependent_rows"),
    ],
)
def test_purge_retired_session_maps_repository_outcomes(
    retired_env, outcome, expected_status, expected_reason
):
    retired_env.set_directory_outcome(outcome)
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result["ok"] is True
    assert result["status"] == expected_status
    if expected_reason is not None:
        assert result["reason"] == expected_reason
    else:
        assert "reason" not in result


def test_purge_retired_session_requires_open_directory_store(retired_env):
    retired_env.store = None
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result == {
        "schemaVersion": 1,
        "ok": False,
        "status": "failed",
        "error": "directory_store_unavailable",
    }

    retired_env.set_directory_outcome(exc=RuntimeError(f"secret {retired_env.root}"))
    result = agent_sessions.purge_retired_session_record_for_cleanup("s1")
    assert result == {
        "schemaVersion": 1,
        "ok": False,
        "status": "failed",
        "error": "directory_purge_failed",
    }
    _assert_no_path_or_secret(result, "secret", retired_env.root)


# ---------------------------------------------------------------------------
# platform_cleanup_native session wrappers
# ---------------------------------------------------------------------------


def test_native_session_wrappers_forward_whitelisted_fields_and_sanitize(monkeypatch):
    monkeypatch.setattr(
        session_service,
        "delete_archived_session_for_cleanup",
        lambda session_id: {
            "schemaVersion": 1,
            "ok": True,
            "status": "deleted",
            "sessionId": session_id,
            "indexRowPurged": True,
            "secretPath": "C:/private",
        },
    )
    monkeypatch.setattr(
        session_service,
        "purge_retired_session_record_for_cleanup",
        lambda session_id: {
            "schemaVersion": 1,
            "ok": True,
            "status": "purged",
            "sessionId": session_id,
        },
    )
    deleted = platform_cleanup_native.delete_archived_session("s1")
    assert deleted == {
        "schemaVersion": 1,
        "ok": True,
        "status": "deleted",
        "sessionId": "s1",
        "indexRowPurged": True,
    }
    purged = platform_cleanup_native.purge_retired_session_record("s1")
    assert purged == {
        "schemaVersion": 1,
        "ok": True,
        "status": "purged",
        "sessionId": "s1",
    }


def test_native_session_wrappers_hide_unexpected_exceptions(monkeypatch):
    def fail(session_id):
        raise RuntimeError("C:/private/secret path")

    monkeypatch.setattr(
        session_service, "delete_archived_session_for_cleanup", fail
    )
    monkeypatch.setattr(
        session_service, "purge_retired_session_record_for_cleanup", fail
    )
    deleted = platform_cleanup_native.delete_archived_session("s1")
    assert deleted == {
        "schemaVersion": 1,
        "ok": False,
        "status": "failed",
        "error": "session_delete_failed",
    }
    purged = platform_cleanup_native.purge_retired_session_record("s1")
    assert purged == {
        "schemaVersion": 1,
        "ok": False,
        "status": "failed",
        "error": "session_purge_failed",
    }
    _assert_no_path_or_secret(deleted, "private", "secret")
    _assert_no_path_or_secret(purged, "private", "secret")


def test_native_session_wrapper_rejects_malformed_service_result(monkeypatch):
    monkeypatch.setattr(
        session_service,
        "delete_archived_session_for_cleanup",
        lambda session_id: {"schemaVersion": 1, "ok": "yes", "status": "deleted"},
    )
    result = platform_cleanup_native.delete_archived_session("s1")
    assert result == {
        "schemaVersion": 1,
        "ok": False,
        "status": "failed",
        "error": "session_delete_failed",
    }
