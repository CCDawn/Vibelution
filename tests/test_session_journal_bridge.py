"""Focused tests for session journal_bridge slice."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.chat.conversation_ledger import (
    EVENT_TURN_COMPLETED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    append_conversation_event,
    conversation_ledger_path,
    latest_ledger_sequence,
    load_conversation_events,
)
from core.chat.session_catalog import (
    set_session_catalog_dirty_observer,
)
from core.web.services.session import journal_bridge


@pytest.fixture(autouse=True)
def _isolated_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))


def test_journal_bridge_cache_hit_invalidate_and_project_root(tmp_path: Path) -> None:
    session_id = "journal-cache-session"
    journal_bridge.invalidate_session_conversation_events_cache(session_id)

    append_conversation_event(
        tmp_path,
        session_id,
        "turn-1",
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-1",
        EVENT_USER_MESSAGE,
        status="ok",
        payload={"content": "hello"},
        source="test",
    )

    first = journal_bridge.load_session_conversation_events_cached(
        session_id,
        project_root=tmp_path,
    )
    assert len(first) == 2
    second = journal_bridge.load_session_conversation_events_cached(
        session_id,
        project_root=tmp_path,
    )
    assert len(second) == 2
    # defensive list copies
    second.append("mutated")
    third = journal_bridge.load_session_conversation_events_cached(
        session_id,
        project_root=tmp_path,
    )
    assert len(third) == 2

    journal_bridge.invalidate_session_conversation_events_cache(session_id)
    # After invalidate, re-load still works against the same tmp root.
    reloaded = journal_bridge.load_session_conversation_events_snapshot(
        session_id,
        project_root=tmp_path,
    )
    assert len(reloaded) == 2
    assert journal_bridge.session_ledger_sequence(session_id, project_root=tmp_path) == latest_ledger_sequence(
        tmp_path, session_id
    )


def test_journal_bridge_append_invalidates_cache(tmp_path: Path) -> None:
    session_id = "journal-append-session"
    journal_bridge.invalidate_session_conversation_events_cache(session_id)

    journal_bridge.append_session_conversation_event(
        session_id,
        "turn-a",
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="test",
        project_root=tmp_path,
    )
    events = journal_bridge.load_session_conversation_events_cached(
        session_id,
        project_root=tmp_path,
    )
    assert len(events) == 1

    journal_bridge.append_session_conversation_event(
        session_id,
        "turn-a",
        EVENT_USER_MESSAGE,
        status="ok",
        payload={"content": "next"},
        source="test",
        project_root=tmp_path,
    )
    events_after = journal_bridge.load_session_conversation_events_cached(
        session_id,
        project_root=tmp_path,
    )
    assert len(events_after) == 2


def test_journal_bridge_missing_journal_stays_empty_until_created(tmp_path: Path) -> None:
    session_id = "journal-bridge-missing-then-created"
    journal_bridge.invalidate_session_conversation_events_cache(session_id)

    assert (
        journal_bridge.load_session_conversation_events_cached(
            session_id,
            project_root=tmp_path,
        )
        == []
    )

    event = append_conversation_event(
        tmp_path,
        session_id,
        "turn-1",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "created later"},
        source="test",
    )

    loaded = journal_bridge.load_session_conversation_events_cached(
        session_id,
        project_root=tmp_path,
    )
    assert [item.event_id for item in loaded] == [event.event_id]


def test_existing_journal_read_failure_is_retried_after_recovery(
    tmp_path: Path,
    monkeypatch,
) -> None:
    session_id = "journal-bridge-transient-read-failure"
    journal_bridge.invalidate_session_conversation_events_cache(session_id)
    event = append_conversation_event(
        tmp_path,
        session_id,
        "turn-1",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "hello"},
        source="test",
    )
    journal_path = conversation_ledger_path(tmp_path, session_id)
    signature_before = journal_bridge.session_conversation_events_signature(
        session_id,
        project_root=tmp_path,
    )
    cache_key = journal_bridge._cache_key(tmp_path.resolve(), session_id)
    real_open = Path.open
    fault = {"active": True}

    def flaky_open(self, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        if fault["active"] and self == journal_path and "r" in mode:
            fault["active"] = False
            raise PermissionError("injected journal read failure")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", flaky_open)

    with pytest.raises(PermissionError, match="injected journal read failure"):
        journal_bridge.load_session_conversation_events_cached(
            session_id,
            project_root=tmp_path,
        )

    assert journal_bridge.session_conversation_events_signature(
        session_id,
        project_root=tmp_path,
    ) == signature_before
    with journal_bridge._SESSION_CONVERSATION_EVENTS_CACHE_CONDITION:
        assert cache_key not in journal_bridge._SESSION_CONVERSATION_EVENTS_CACHE
        assert cache_key not in journal_bridge._SESSION_CONVERSATION_EVENTS_INFLIGHT

    recovered = journal_bridge.load_session_conversation_events_cached(
        session_id,
        project_root=tmp_path,
    )
    assert [item.event_id for item in recovered] == [event.event_id]
    assert [
        item.event_id for item in load_conversation_events(tmp_path, session_id)
    ] == [event.event_id]


def test_journal_bridge_notifies_catalog_after_successful_append(tmp_path: Path) -> None:
    observed: list[tuple[Path, str, str]] = []
    set_session_catalog_dirty_observer(
        lambda project_root, session_id, source_revision: observed.append(
            (project_root, session_id, source_revision)
        )
    )
    try:
        journal_bridge.append_session_conversation_event(
            "journal-dirty-session",
            "turn-a",
            EVENT_TURN_STARTED,
            status="running",
            payload={},
            source="test",
            project_root=tmp_path,
        )
    finally:
        set_session_catalog_dirty_observer(None)

    assert observed == [(tmp_path, "journal-dirty-session", "journal:1")]


def test_journal_bridge_logs_only_terminal_commit(tmp_path: Path, monkeypatch) -> None:
    observed: list[tuple[tuple[object, ...], dict[str, object]]] = []
    counters = iter((10.0, 20.0, 20.25))
    monkeypatch.setattr(journal_bridge, "_perf_counter", lambda: next(counters))
    monkeypatch.setattr(
        journal_bridge,
        "record_runtime_scene_event",
        lambda *args, **kwargs: observed.append((args, kwargs)),
    )

    journal_bridge.append_session_conversation_event(
        "journal-terminal-session",
        "turn-a",
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="test",
        project_root=tmp_path,
    )
    terminal_event = journal_bridge.append_session_conversation_event(
        "journal-terminal-session",
        "turn-a",
        EVENT_TURN_COMPLETED,
        status="completed",
        payload={"content": "must not enter diagnostics"},
        source="test",
        project_root=tmp_path,
    )

    assert len(observed) == 1
    args, kwargs = observed[0]
    assert args == (
        "conversation",
        "conversation_ledger",
        "conversation.ledger.terminal_committed",
    )
    assert kwargs["outcome"] == "completed"
    assert kwargs["fields"] == {
        "sessionId": "journal-terminal-session",
        "turnId": "turn-a",
        "eventType": EVENT_TURN_COMPLETED,
        "status": "completed",
        "sequence": terminal_event.sequence,
        "eventId": terminal_event.event_id,
        "durationMs": 250.0,
        "durability": "fsync",
    }
    assert "must not enter diagnostics" not in repr(observed)


def test_journal_bridge_append_failure_redacts_exception_message(tmp_path: Path, monkeypatch) -> None:
    secret = "secret-token-must-not-be-logged"
    observed: list[tuple[tuple[object, ...], dict[str, object]]] = []
    counters = iter((30.0, 30.125))

    def fail_append(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(secret)

    monkeypatch.setattr(journal_bridge, "_perf_counter", lambda: next(counters))
    monkeypatch.setattr(
        journal_bridge,
        "append_conversation_event",
        fail_append,
    )
    monkeypatch.setattr(
        journal_bridge,
        "record_runtime_scene_event",
        lambda *args, **kwargs: observed.append((args, kwargs)),
    )

    with pytest.raises(RuntimeError, match="secret-token"):
        journal_bridge.append_session_conversation_event(
            "journal-failed-session",
            "turn-f",
            EVENT_TURN_COMPLETED,
            status="failed",
            payload={"content": "also private"},
            source="test",
            project_root=tmp_path,
        )

    assert len(observed) == 1
    args, kwargs = observed[0]
    assert args == (
        "conversation",
        "conversation_ledger",
        "conversation.ledger.append_failed",
    )
    assert kwargs["fields"] == {
        "sessionId": "journal-failed-session",
        "turnId": "turn-f",
        "eventType": EVENT_TURN_COMPLETED,
        "errorType": "RuntimeError",
        "errorMessageLength": len(secret),
        "durationMs": 125.0,
    }
    assert secret not in repr(observed)
    assert "also private" not in repr(observed)


def test_facade_forwards_monkeypatched_project_root(tmp_path: Path, monkeypatch) -> None:
    from core.web.services import session_service

    session_id = "facade-root-session"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    session_service._invalidate_session_conversation_events_cache(session_id)

    session_service._append_session_conversation_event(
        session_id,
        "turn-f",
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="test",
    )
    events = session_service._load_session_conversation_events_cached(session_id)
    assert len(events) == 1
    assert session_service._session_ledger_sequence(session_id) >= 1
    snapshot = session_service.load_session_conversation_events_snapshot(session_id)
    assert len(snapshot) == 1


def test_stale_inflight_slot_is_taken_over(tmp_path: Path, monkeypatch) -> None:
    session_id = "journal-stale-takeover"
    journal_bridge.invalidate_session_conversation_events_cache(session_id)
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-1",
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="test",
    )
    root = tmp_path.resolve()
    cache_key = journal_bridge._cache_key(root, session_id)
    stale_owner = object()
    with journal_bridge._SESSION_CONVERSATION_EVENTS_CACHE_CONDITION:
        journal_bridge._SESSION_CONVERSATION_EVENTS_INFLIGHT[cache_key] = (
            stale_owner,
            journal_bridge._perf_counter() - journal_bridge._SESSION_EVENTS_INFLIGHT_STALE_SECONDS - 1.0,
        )

    events = journal_bridge.load_session_conversation_events_cached(session_id, project_root=root)

    assert events, "stale slot must be taken over and the load must complete"
    assert cache_key not in journal_bridge._SESSION_CONVERSATION_EVENTS_INFLIGHT


def test_base_exception_releases_inflight_slot(tmp_path: Path, monkeypatch) -> None:
    session_id = "journal-base-exc-cleanup"
    journal_bridge.invalidate_session_conversation_events_cache(session_id)
    root = tmp_path.resolve()
    cache_key = journal_bridge._cache_key(root, session_id)

    def raise_interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(journal_bridge, "load_conversation_events", raise_interrupt)

    with pytest.raises(KeyboardInterrupt):
        journal_bridge.load_session_conversation_events_cached(session_id, project_root=root)

    assert cache_key not in journal_bridge._SESSION_CONVERSATION_EVENTS_INFLIGHT


def test_cache_key_resolves_each_root_once(tmp_path: Path, monkeypatch) -> None:
    """Warm cache-key builds must not re-resolve; distinct roots stay isolated."""

    journal_bridge._RESOLVED_ROOT_CACHE.clear()
    calls = {"count": 0}
    original_resolve = Path.resolve

    def counting_resolve(self, *args, **kwargs):
        calls["count"] += 1
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counting_resolve)

    root = tmp_path
    first = journal_bridge._cache_key(root, "s1")
    assert calls["count"] == 1
    # Warm call: another session on the same root adds no resolve.
    second = journal_bridge._cache_key(root, "s2")
    assert calls["count"] == 1
    assert second.endswith(":s2") and second != first

    # A different root value gets its own resolve and its own namespace.
    other_root = tmp_path / "other-root"
    other_key = journal_bridge._cache_key(other_root, "s1")
    assert calls["count"] == 2
    assert other_key != first

    monkeypatch.undo()
    assert first == f"{Path(root).resolve()}:s1"
    assert other_key == f"{Path(other_root).resolve()}:s1"
    journal_bridge._RESOLVED_ROOT_CACHE.clear()


def test_cache_key_values_agree_with_legacy_resolved_format(tmp_path: Path) -> None:
    journal_bridge._RESOLVED_ROOT_CACHE.clear()
    unresolved_root = tmp_path
    resolved_root = unresolved_root.resolve()
    key = journal_bridge._cache_key(unresolved_root, "format-session")
    assert key == f"{resolved_root}:format-session"
    journal_bridge.invalidate_session_conversation_events_cache("format-session")
    assert journal_bridge._cache_key(unresolved_root, "format-session").endswith(
        ":format-session"
    )
    journal_bridge._RESOLVED_ROOT_CACHE.clear()
