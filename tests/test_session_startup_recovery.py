"""Session startup recovery sweep (interrupted turns + queued-turn drain).

After a restart the in-memory running registry is empty and nobody re-triggers
the queue drain, so an open turn and queued rows would stay stuck forever.
These tests lock the sweep contract:

- an interrupted turn (open journal turn + still-active chat_turn work-run
  snapshot) is resubmitted once via the hot_restart_resume path, one
  ``session_recovery_resumed`` status line is journaled, and the interrupted
  partial gets the display-only ``recoverySuperseded`` marker;
- the operator switch, the retry budget and the idempotency key each gate the
  resume independently;
- queue rows schedule exactly one drain; Companion sessions are skipped.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.chat.conversation_ledger import conversation_ledger_path
from core.chat.turn_journal import (
    EVENT_ASSISTANT_PARTIAL,
    EVENT_SESSION_RECOVERY_RESUMED,
    EVENT_TURN_COMPLETED,
    EVENT_TURN_INTERRUPTED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    append_turn_event,
    load_turn_events,
    model_visible_messages_from_events,
)
from core.infrastructure import developer_sandbox
from core.runtime_manager.work_run_store import WorkRunStore
from core.ui.chat_state import save_chat_state
from core.web.services import session_service
from core.web.services.session import (
    queued_turns,
    recovery_sweep_state,
    restart_resume_pending,
    startup_recovery,
)

SESSION_ID = "session-a"
ORIGINAL_TURN_ID = "turn-1"
RESUMED_TURN_ID = "turn-resume-1"
ORIGINAL_PROMPT = "帮我重构导出脚本"


def test_companion_scope_uses_summary_without_losing_identity():
    def list_agents(*, include_archived, detail):
        assert include_archived is True
        assert detail == "summary"
        return [{"directSessionId": "companion-session", "metadata": {"virtualHumanCompanion": True}}]

    service = SimpleNamespace(agent_directory_service=SimpleNamespace(list_agents=list_agents))
    assert startup_recovery._companion_session_ids(service) == {"companion-session"}


@pytest.fixture(autouse=True)
def _isolated_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)


@pytest.fixture(autouse=True)
def _reset_sweep_guards():
    startup_recovery._RESUMED_TURN_KEYS.clear()
    with startup_recovery._SWEEP_LOCK:
        startup_recovery._SWEEP_IN_FLIGHT = False
    yield
    startup_recovery._RESUMED_TURN_KEYS.clear()
    with startup_recovery._SWEEP_LOCK:
        startup_recovery._SWEEP_IN_FLIGHT = False


@pytest.fixture
def work_run_store(tmp_path, monkeypatch) -> WorkRunStore:
    store = WorkRunStore(root=tmp_path / "work-runs")
    monkeypatch.setattr(session_service, "_WORK_RUN_STORE", store)
    return store


@pytest.fixture
def recovery_env(tmp_path, monkeypatch, work_run_store):
    """Isolated session runtime: PROJECT_ROOT, idle registry, no companions."""
    monkeypatch.setattr(session_service, "PROJECT_ROOT", Path(tmp_path))
    monkeypatch.setattr(session_service, "_is_session_running", lambda session_id: False)
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda session_id, **_kwargs: None,
    )
    monkeypatch.setattr(
        session_service.agent_directory_service,
        "list_agents",
        lambda include_archived=False, detail="full": [],
    )
    monkeypatch.setattr(
        startup_recovery, "is_session_recovery_enabled", lambda *args, **kwargs: True
    )
    monkeypatch.setattr(
        startup_recovery, "session_recovery_max_auto_retries", lambda *args, **kwargs: 2
    )
    return work_run_store


@pytest.fixture
def submit_calls(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_submit(session_id, content, **kwargs):
        calls.append({"session_id": session_id, "content": content, **kwargs})
        return {
            "accepted": True,
            "sessionId": session_id,
            "turnId": RESUMED_TURN_ID,
            "startedTurnId": RESUMED_TURN_ID,
            "status": "running",
        }

    monkeypatch.setattr(session_service, "submit_session_message", fake_submit)
    return calls


@pytest.fixture
def drain_calls(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_queued_turn_drain",
        lambda session_id: calls.append(str(session_id)),
    )
    return calls


def _seed_conversation(
    tmp_path,
    *,
    session_id: str = SESSION_ID,
    recovery_state: dict[str, Any] | None = None,
    queued_turns: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    conversation: dict[str, Any] = {
        "conversation_id": session_id,
        "title": "Startup recovery",
    }
    if recovery_state is not None:
        conversation[startup_recovery.RECOVERY_STATE_KEY] = recovery_state
    if queued_turns is not None:
        conversation["queued_turns"] = queued_turns
    if metadata is not None:
        conversation["metadata"] = metadata
    if extra:
        conversation.update(extra)
    save_chat_state(
        tmp_path,
        {
            "version": 1,
            "active_conversation_id": session_id,
            "conversations": [conversation],
        },
    )


def _seed_interrupted_turn(
    tmp_path,
    *,
    session_id: str = SESSION_ID,
    turn_id: str = ORIGINAL_TURN_ID,
    prompt: str = ORIGINAL_PROMPT,
    with_partial: bool = False,
    attachments: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
    message_source: str = "submit",
    payload_source: str = "",
) -> None:
    """An open (never-settled) turn: the crash-left-behind state the sweep owns."""

    append_turn_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="submit",
    )
    payload: dict[str, Any] = {"content": prompt, "metadata": dict(metadata or {})}
    if payload_source:
        payload["source"] = payload_source
    if attachments is not None:
        payload["attachments"] = attachments
    append_turn_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_USER_MESSAGE,
        payload=payload,
        source=message_source,
    )
    if with_partial:
        append_turn_event(
            tmp_path,
            session_id,
            turn_id,
            EVENT_ASSISTANT_PARTIAL,
            payload={"content": "half-streamed answer", "metadata": {}},
            source="capture",
        )


def _seed_active_work_run(work_run_store: WorkRunStore, turn_id: str = ORIGINAL_TURN_ID) -> None:
    work_run_store.persist_snapshot(
        "chat_turn",
        {
            "runId": turn_id,
            "runKind": "chat_turn",
            "status": "running",
            "sessionId": SESSION_ID,
            "finishedAt": "",
        },
        active_run_id=turn_id,
    )


def _seed_recovery_child(
    tmp_path,
    *,
    parent_turn_id: str = ORIGINAL_TURN_ID,
    turn_id: str = RESUMED_TURN_ID,
    prompt: str = ORIGINAL_PROMPT,
) -> None:
    """Journal the native resubmission a previous startup created."""

    append_turn_event(
        tmp_path,
        SESSION_ID,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="submit",
    )
    append_turn_event(
        tmp_path,
        SESSION_ID,
        turn_id,
        EVENT_USER_MESSAGE,
        correlation_id=f"resume:{parent_turn_id}",
        payload={
            "content": prompt,
            "source": "hot_restart_resume",
            "metadata": {
                "kind": "hot_restart_resume",
                "recoverySource": "startup_sweep",
                "recoveredTurnId": parent_turn_id,
            },
        },
        source="hot_restart_resume",
    )
    append_turn_event(
        tmp_path,
        SESSION_ID,
        f"session-recovery:{parent_turn_id}",
        EVENT_SESSION_RECOVERY_RESUMED,
        status="resumed",
        payload={
            "recovery": {
                "content": "Recovered after restart and resumed",
                "attempt": 1,
                "turnLabel": prompt,
                "recoveredTurnId": parent_turn_id,
                "resumedTurnId": turn_id,
            },
        },
        source="startup_recovery",
    )


def _recovery_events(tmp_path, session_id: str = SESSION_ID) -> list[Any]:
    return [
        event
        for event in load_turn_events(Path(tmp_path), session_id)
        if event.event_type == EVENT_SESSION_RECOVERY_RESUMED
    ]


def test_shutdown_stop_fence_prevents_recovery_scan(recovery_env, monkeypatch, submit_calls):
    monkeypatch.setattr(
        session_service,
        "list_session_runtime_ids",
        lambda *_args, **_kwargs: pytest.fail("stopped sweep must not scan sessions"),
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup(
        should_stop=lambda: True
    )

    assert summary["stopped"] is True
    assert summary["scannedSessionCount"] == 0
    assert submit_calls == []


def test_shutdown_stop_fence_releases_recovery_claim_before_submit(
    recovery_env, tmp_path, submit_calls, monkeypatch
):
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    stop_requested = threading.Event()
    original_lock = startup_recovery._RESUMED_TURN_KEYS_LOCK

    class StopAfterClaimLock:
        triggered = False

        def __enter__(self):
            original_lock.acquire()
            return self

        def __exit__(self, *_exc_info):
            original_lock.release()
            if not self.triggered:
                self.triggered = True
                stop_requested.set()

    monkeypatch.setattr(
        startup_recovery, "_RESUMED_TURN_KEYS_LOCK", StopAfterClaimLock()
    )
    summary = startup_recovery.recover_interrupted_session_turns_on_startup(
        should_stop=stop_requested.is_set
    )

    assert summary["resumedCount"] == 0
    assert submit_calls == []
    assert f"{SESSION_ID}:{ORIGINAL_TURN_ID}" not in startup_recovery._RESUMED_TURN_KEYS
    assert _recovery_events(tmp_path) == []


def test_interrupted_turn_is_resubmitted_with_status_line(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert summary["errorCount"] == 0
    assert len(submit_calls) == 1
    call = submit_calls[0]
    assert call["session_id"] == SESSION_ID
    assert call["content"] == ORIGINAL_PROMPT
    assert call["turn_mode"] == "hot_restart_resume"
    assert call["write_intent"] is False
    assert call["message_source"] == "hot_restart_resume"
    assert call["client_submission_id"] == f"resume:{ORIGINAL_TURN_ID}"
    assert call["message_metadata"]["kind"] == "hot_restart_resume"
    assert call["message_metadata"]["recoveredTurnId"] == ORIGINAL_TURN_ID

    history = list(load_turn_events(tmp_path, SESSION_ID))
    closed = [e for e in history if e.event_type == "turn_interrupted" and e.turn_id == ORIGINAL_TURN_ID]
    assert len(closed) == 1 and closed[0].payload["reason"] == "process_restarted"
    assert recovery_env.load_snapshot("chat_turn", ORIGINAL_TURN_ID)["status"] == "stopped"
    events = _recovery_events(tmp_path)
    assert len(events) == 1
    payload = events[0].payload["recovery"]
    assert payload["attempt"] == 1
    assert payload["recoveredTurnId"] == ORIGINAL_TURN_ID
    assert payload["resumedTurnId"] == RESUMED_TURN_ID
    assert payload["turnLabel"] == ORIGINAL_PROMPT

    conversation = session_service.load_session_chat_state(
        session_service.PROJECT_ROOT, SESSION_ID
    )
    state = conversation[startup_recovery.RECOVERY_STATE_KEY]
    assert state["attempts"] == 1
    assert state["originTurnId"] == ORIGINAL_TURN_ID
    assert state["resumedTurnId"] == RESUMED_TURN_ID


@pytest.mark.parametrize("managed_session", [SESSION_ID, "other-session"])
def test_only_owned_dispatch_source_skips_prompt_replay(
    recovery_env, tmp_path, submit_calls, managed_session
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup(
        externally_managed_turns=frozenset({(managed_session, ORIGINAL_TURN_ID)})
    )

    if managed_session == SESSION_ID:
        assert summary["externallyManagedTurnSkipCount"] == 1
        assert summary["resumedCount"] == 0
        assert submit_calls == []
        assert _recovery_events(tmp_path) == []
    else:
        assert summary["externallyManagedTurnSkipCount"] == 0
        assert summary["resumedCount"] == 1
        assert len(submit_calls) == 1


@pytest.mark.parametrize("native_submission", [True, False])
def test_preupgrade_replay_inherits_the_dispatch_fence(recovery_env, tmp_path, submit_calls, native_submission):
    _seed_conversation(tmp_path)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        EVENT_USER_MESSAGE,
        payload={"content": ORIGINAL_PROMPT, "source": "raw", "metadata": {}},
        source="submit_session_message",
    )
    append_turn_event(tmp_path, SESSION_ID, RESUMED_TURN_ID, EVENT_TURN_STARTED, status="running")
    append_turn_event(tmp_path, SESSION_ID, RESUMED_TURN_ID, EVENT_USER_MESSAGE,
        correlation_id=f"resume:{ORIGINAL_TURN_ID}" if native_submission else "unrelated",
        payload={"content": ORIGINAL_PROMPT, "source": "hot_restart_resume", "metadata": {
            "kind": "hot_restart_resume", "recoverySource": "startup_sweep", "recoveredTurnId": ORIGINAL_TURN_ID}})
    _seed_active_work_run(recovery_env, RESUMED_TURN_ID)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup(
        externally_managed_turns=frozenset({(SESSION_ID, ORIGINAL_TURN_ID)})
    )

    assert summary["externallyManagedTurnSkipCount"] == int(native_submission)
    assert len(submit_calls) == int(not native_submission)


def test_recovery_status_line_projects_visible_assistant_message(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    startup_recovery.recover_interrupted_session_turns_on_startup()

    messages = model_visible_messages_from_events(load_turn_events(Path(tmp_path), SESSION_ID))
    recovery_rows = [
        message
        for message in messages
        if message.get("metadata", {}).get("kind") == EVENT_SESSION_RECOVERY_RESUMED
    ]
    assert len(recovery_rows) == 1
    row = recovery_rows[0]
    assert row["role"] == "assistant"
    assert row["content"]
    assert row["metadata"]["attempt"] == 1
    assert row["metadata"]["turnLabel"] == ORIGINAL_PROMPT
    assert row["metadata"]["recoveredTurnId"] == ORIGINAL_TURN_ID


def test_interrupted_partial_gets_recovery_superseded_marker(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path, with_partial=True)
    _seed_active_work_run(recovery_env)

    startup_recovery.recover_interrupted_session_turns_on_startup()

    raw_items = model_visible_messages_from_events(
        load_turn_events(Path(tmp_path), SESSION_ID)
    )
    partials = [
        message
        for message in raw_items
        if message.get("metadata", {}).get("interrupted") is True
        and message.get("metadata", {}).get("kind") == "journal_assistant_partial"
    ]
    assert len(partials) == 1

    normalized = session_service._normalize_messages(SESSION_ID, raw_items)
    normalized_partials = [
        message
        for message in normalized
        if message.get("metadata", {}).get("interrupted") is True
    ]
    assert len(normalized_partials) == 1
    assert normalized_partials[0]["metadata"]["recoverySuperseded"] is True


def test_settled_restart_interrupted_turn_is_recovered(
    recovery_env, tmp_path, submit_calls
) -> None:
    """A restart-stamped settled turn stays continuable, like the continue button."""
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        "turn_interrupted",
        status="interrupted",
        payload={"reason": "process_restarted"},
        source="turn_journal_reconcile",
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert summary["continuableResumeCount"] == 1
    assert len(submit_calls) == 1
    assert len(_recovery_events(tmp_path)) == 1


def test_settled_operator_close_turn_is_not_recovered(
    recovery_env, tmp_path, submit_calls
) -> None:
    """Closing the window stays a deliberate stop even though the outcome is continuable."""
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        "turn_interrupted",
        status="interrupted",
        payload={"reason": "electron_user_close"},
        source="turn_journal_reconcile",
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 0
    assert summary["continuableResumeCount"] == 0
    assert submit_calls == []
    assert _recovery_events(tmp_path) == []


def test_disabled_switch_keeps_status_quo(recovery_env, tmp_path, submit_calls, monkeypatch) -> None:
    monkeypatch.setattr(
        startup_recovery, "is_session_recovery_enabled", lambda *args, **kwargs: False
    )
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["enabled"] is False
    assert submit_calls == []
    assert _recovery_events(tmp_path) == []


def test_retry_limit_skips_resume_and_keeps_interrupted(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(
        tmp_path,
        recovery_state={
            "originTurnId": ORIGINAL_TURN_ID,
            "resumedTurnId": "",
            "attempts": 2,
            "updatedAt": "2026-09-25T00:00:00Z",
        },
    )
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["retryLimitSkipCount"] == 1
    assert summary["resumedCount"] == 0
    assert submit_calls == []
    assert _recovery_events(tmp_path) == []


def test_retry_budget_follows_resume_chain(
    recovery_env, tmp_path, submit_calls
) -> None:
    """A re-interrupted resumed turn keeps counting against the same budget."""

    _seed_conversation(
        tmp_path,
        recovery_state={
            "originTurnId": "turn-0",
            "resumedTurnId": ORIGINAL_TURN_ID,
            "attempts": 1,
            "updatedAt": "2026-09-25T00:00:00Z",
        },
    )
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert len(submit_calls) == 1
    conversation = session_service.load_session_chat_state(
        session_service.PROJECT_ROOT, SESSION_ID
    )
    state = conversation[startup_recovery.RECOVERY_STATE_KEY]
    assert state["attempts"] == 2
    assert state["originTurnId"] == "turn-0"


def test_idempotent_sweep_accepts_resume_once(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    first = startup_recovery.recover_interrupted_session_turns_on_startup()
    second = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert first["resumedCount"] == 1
    assert second.get("resumedCount", 0) == 0
    assert len(submit_calls) == 1
    assert len(_recovery_events(tmp_path)) == 1


@pytest.mark.parametrize("metadata", [
    {"source": "external_agent_task", "externalTaskId": "task-1"},
    {"externalTaskId": "task-1"},
])
def test_external_task_never_resumes_or_drains_after_restart(recovery_env, tmp_path, submit_calls, drain_calls, metadata):
    _seed_conversation(tmp_path, metadata=metadata, queued_turns=[{
        "id": "queued-1", "kind": "task_notification",
        "content": "machine notice", "status": "queued",
    }])
    _seed_interrupted_turn(
        tmp_path,
        metadata={
            "source": "external_agent_task",
            "taskId": "task-1",
            "effectivePermissionProfile": "read_only",
        },
        message_source="external_agent_task",
        payload_source="external_agent_task",
    )
    summary = startup_recovery.recover_interrupted_session_turns_on_startup()
    assert submit_calls == []
    assert drain_calls == []
    assert summary["externalTaskSkipCount"] == 1


def test_external_session_ordinary_user_turn_resumes_after_restart(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    _seed_conversation(
        tmp_path,
        metadata={"source": "external_agent_task", "externalTaskId": "task-1"},
    )
    _seed_interrupted_turn(
        tmp_path,
        message_source="submit_session_message",
        payload_source="raw",
    )
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert summary.get("externalTaskSkipCount", 0) == 0
    assert len(submit_calls) == 1
    call = submit_calls[0]
    assert call["turn_mode"] == "hot_restart_resume"
    assert call["message_source"] == "hot_restart_resume"
    assert call["message_metadata"]["recoveredTurnId"] == ORIGINAL_TURN_ID


def test_external_session_ordinary_resume_chain_traces_to_user_origin(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(
        tmp_path,
        metadata={"source": "external_agent_task", "externalTaskId": "task-1"},
    )
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        EVENT_USER_MESSAGE,
        payload={"content": ORIGINAL_PROMPT, "source": "raw", "metadata": {}},
        source="submit_session_message",
    )
    append_turn_event(
        tmp_path,
        SESSION_ID,
        RESUMED_TURN_ID,
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="submit",
    )
    append_turn_event(
        tmp_path,
        SESSION_ID,
        RESUMED_TURN_ID,
        EVENT_USER_MESSAGE,
        correlation_id=f"resume:{ORIGINAL_TURN_ID}",
        payload={
            "content": ORIGINAL_PROMPT,
            "source": "hot_restart_resume",
            "metadata": {
                "kind": "hot_restart_resume",
                "recoverySource": "startup_sweep",
                "recoveredTurnId": ORIGINAL_TURN_ID,
            },
        },
        source="hot_restart_resume",
    )
    _seed_active_work_run(recovery_env, RESUMED_TURN_ID)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert len(submit_calls) == 1
    assert submit_calls[0]["message_metadata"]["recoveredTurnId"] == RESUMED_TURN_ID


def test_external_session_external_ancestor_is_not_resumed(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(
        tmp_path,
        metadata={"source": "external_agent_task", "externalTaskId": "task-1"},
    )
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        EVENT_USER_MESSAGE,
        payload={
            "content": ORIGINAL_PROMPT,
            "source": "external_agent_task",
            "metadata": {
                "source": "external_agent_task",
                "taskId": "task-1",
                "effectivePermissionProfile": "read_only",
            },
        },
        source="submit_session_message",
    )
    append_turn_event(
        tmp_path,
        SESSION_ID,
        RESUMED_TURN_ID,
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="submit",
    )
    append_turn_event(
        tmp_path,
        SESSION_ID,
        RESUMED_TURN_ID,
        EVENT_USER_MESSAGE,
        correlation_id=f"resume:{ORIGINAL_TURN_ID}",
        payload={
            "content": ORIGINAL_PROMPT,
            "source": "hot_restart_resume",
            "metadata": {
                "kind": "hot_restart_resume",
                "recoverySource": "startup_sweep",
                "recoveredTurnId": ORIGINAL_TURN_ID,
            },
        },
        source="hot_restart_resume",
    )
    _seed_active_work_run(recovery_env, RESUMED_TURN_ID)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert submit_calls == []
    assert summary["externalTaskSkipCount"] == 1


def test_external_session_user_queued_row_drains_while_machine_rows_stay_queued(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    _seed_conversation(
        tmp_path,
        metadata={"source": "external_agent_task", "externalTaskId": "task-1"},
        queued_turns=[
            {
                "id": "machine-1", "kind": "task_notification",
                "content": "machine notice", "status": "queued",
            },
            {
                "id": "user-1", "kind": "user", "content": "queued user input",
                "status": "queued", "attachments": [], "references": [],
            },
        ],
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert submit_calls == []
    assert drain_calls == [SESSION_ID]
    assert summary["queuedDrainScheduledCount"] == 1
    rows = session_service.load_session_chat_state(
        session_service.PROJECT_ROOT, SESSION_ID
    )["queued_turns"]
    assert [row["id"] for row in rows] == ["machine-1", "user-1"]
    assert all(row["status"] == "queued" for row in rows)


def test_external_session_machine_notice_rows_are_not_drained(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    _seed_conversation(
        tmp_path,
        metadata={"source": "external_agent_task", "externalTaskId": "task-1"},
        queued_turns=[
            {"id": "notice", "kind": "task_notification", "content": "notice", "status": "queued"},
            {"id": "subagent", "kind": "subagent_message", "content": "subagent", "status": "queued"},
            {"id": "control", "kind": "control_notice", "content": "control", "status": "queued"},
        ],
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert submit_calls == []
    assert drain_calls == []
    assert summary["queuedDrainScheduledCount"] == 0


@pytest.mark.parametrize("case", ["missing_event", "unknown_event", "unknown_payload"])
def test_turn_with_missing_or_unknown_origin_is_not_resumed(
    recovery_env, tmp_path, submit_calls, case
) -> None:
    _seed_conversation(tmp_path)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        EVENT_TURN_STARTED,
        status="running",
        payload={},
        source="submit",
    )
    if case == "unknown_event":
        append_turn_event(
            tmp_path,
            SESSION_ID,
            ORIGINAL_TURN_ID,
            EVENT_USER_MESSAGE,
            payload={"content": ORIGINAL_PROMPT, "metadata": {}},
            source="unknown_source",
        )
    elif case == "unknown_payload":
        append_turn_event(
            tmp_path,
            SESSION_ID,
            ORIGINAL_TURN_ID,
            EVENT_USER_MESSAGE,
            payload={
                "content": ORIGINAL_PROMPT,
                "source": "unknown_payload_source",
                "metadata": {},
            },
            source="submit_session_message",
        )
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert submit_calls == []
    assert summary["externalTaskSkipCount"] == 1


def test_non_external_session_task_marked_turn_is_not_resumed(
    recovery_env, tmp_path, submit_calls
) -> None:
    """Session metadata alone cannot prove ordinary origin: the turn must too."""
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(
        tmp_path,
        metadata={"source": "external_agent_task", "taskId": "task-1"},
        message_source="submit_session_message",
        payload_source="raw",
    )
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert submit_calls == []
    assert summary["externalTaskSkipCount"] == 1


@pytest.mark.parametrize("metadata", [
    {"source": "external_team_blueprint", "externalTaskId": "a" * 64},
    {"source": "financial_team_synthesis", "externalTaskId": "old-binding"},
])
def test_native_blueprint_and_synthesis_ordinary_turn_resumes(
    recovery_env, tmp_path, submit_calls, metadata
) -> None:
    _seed_conversation(tmp_path, metadata=metadata)
    _seed_interrupted_turn(
        tmp_path, message_source="submit_session_message", payload_source="raw"
    )
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert len(submit_calls) == 1
    assert summary.get("externalTaskSkipCount", 0) == 0


@pytest.mark.parametrize("metadata", [
    {"source": "external_team_blueprint", "externalTaskId": "a" * 64},
    {"source": "financial_team_synthesis", "externalTaskId": "old-binding"},
])
def test_native_blueprint_and_synthesis_queued_row_drains(
    recovery_env, tmp_path, submit_calls, drain_calls, metadata
) -> None:
    _seed_conversation(
        tmp_path,
        metadata=metadata,
        queued_turns=[{
            "id": "queued-1",
            "content": "排队消息",
            "status": "queued",
            "attachments": [],
            "references": [],
        }],
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert submit_calls == []
    assert drain_calls == [SESSION_ID]
    assert summary["queuedDrainScheduledCount"] == 1


def test_queued_session_schedules_drain(recovery_env, tmp_path, submit_calls, drain_calls) -> None:
    _seed_conversation(
        tmp_path,
        queued_turns=[
            {
                "id": "queued-1",
                "content": "排队消息",
                "status": "queued",
                "attachments": [],
                "references": [],
            }
        ],
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert drain_calls == [SESSION_ID]
    assert summary["queuedDrainScheduledCount"] == 1
    assert submit_calls == []


def test_companion_session_is_skipped(
    recovery_env, tmp_path, submit_calls, drain_calls, monkeypatch
) -> None:
    monkeypatch.setattr(
        session_service.agent_directory_service,
        "list_agents",
        lambda include_archived=False, detail="full": [
            {
                "agentId": "agent-companion",
                "directSessionId": SESSION_ID,
                "metadata": {"virtualHumanCompanion": True},
            }
        ],
    )
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["companionSkipCount"] == 1
    assert summary["scannedSessionCount"] == 0
    assert submit_calls == []
    assert _recovery_events(tmp_path) == []


def test_companion_scoping_unavailable_fails_closed(
    recovery_env, tmp_path, submit_calls, monkeypatch
) -> None:
    def broken_list_agents(include_archived=False, detail="full"):
        raise RuntimeError("directory unavailable")

    monkeypatch.setattr(
        session_service.agent_directory_service,
        "list_agents",
        broken_list_agents,
    )
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary.get("skipped") == "companion_scope_unavailable"
    assert submit_calls == []
    assert _recovery_events(tmp_path) == []
    assert restart_resume_pending.load_pending_restart_resume(recovery_env) == {
        SESSION_ID: {ORIGINAL_TURN_ID},
    }
    watermark = recovery_sweep_state.watermark_path_for_store(recovery_env)
    assert watermark is not None and not watermark.exists()


def test_healthy_session_is_a_noop(recovery_env, tmp_path, submit_calls, drain_calls) -> None:
    _seed_conversation(tmp_path)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["scannedSessionCount"] == 1
    assert summary["resumedCount"] == 0
    assert summary["queuedDrainScheduledCount"] == 0
    assert submit_calls == []
    assert drain_calls == []


def test_repeated_startup_sweeps_schedule_one_fresh_starting_retry(
    recovery_env, tmp_path, submit_calls, drain_calls, monkeypatch,
) -> None:
    timers = []

    class Timer:
        def __init__(self, delay, callback, args=()):
            self.delay = delay
            self.callback = callback
            self.args = args
            self.daemon = False
            self.started = False
            timers.append(self)

        def start(self):
            self.started = True

        def cancel(self):
            pass

    monkeypatch.setattr(queued_turns.threading, "Timer", Timer)
    monkeypatch.setattr(queued_turns, "_PENDING_STARTING_RETRIES", {})
    timestamp = datetime.now(timezone.utc).isoformat()
    _seed_conversation(tmp_path, queued_turns=[{
        "id": "fresh-starting", "clientSubmissionId": "sub-fresh",
        "content": "queued input", "status": "starting",
        "createdAt": timestamp, "updatedAt": timestamp,
    }])

    for _ in range(3):
        summary = startup_recovery.recover_interrupted_session_turns_on_startup()
        assert summary["queuedDrainScheduledCount"] == 1

    assert drain_calls == [SESSION_ID] * 3
    assert submit_calls == []
    assert len(timers) == 1
    assert timers[0].started and timers[0].daemon
    assert 0 < timers[0].delay <= queued_turns.STARTING_CLAIM_STALE_SECONDS + 1


def test_finished_work_run_is_not_recovered(
    recovery_env, tmp_path, submit_calls
) -> None:
    """A settled work-run snapshot belongs to the runtime reconcile path."""

    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    recovery_env.persist_snapshot(
        "chat_turn",
        {
            "runId": ORIGINAL_TURN_ID,
            "runKind": "chat_turn",
            "status": "completed",
            "sessionId": SESSION_ID,
            "finishedAt": "2026-09-25T00:00:00Z",
        },
        active_run_id="",
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 0
    assert submit_calls == []


_IMAGE_ATTACHMENT = {
    "artifactId": "user-image-1.png",
    "filename": "user-image-1.png",
    "kind": "user_image",
    "status": "ready",
    "contentType": "image/png",
}


def test_interrupted_turn_with_attachments_resubmits_attachment_ids(
    recovery_env, tmp_path, submit_calls
) -> None:
    """The resume carries the original turn's attachment ids back to submit."""

    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path, attachments=[_IMAGE_ATTACHMENT])
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert len(submit_calls) == 1
    call = submit_calls[0]
    assert call["content"] == ORIGINAL_PROMPT
    assert call["attachment_ids"] == ["user-image-1.png"]


def test_attachment_only_interrupted_turn_is_resubmitted(
    recovery_env, tmp_path, submit_calls
) -> None:
    """An attachment-only turn (empty content) is no longer skipped."""

    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path, prompt="", attachments=[_IMAGE_ATTACHMENT])
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert summary["errorCount"] == 0
    assert len(submit_calls) == 1
    call = submit_calls[0]
    assert call["content"] == ""
    assert call["attachment_ids"] == ["user-image-1.png"]
    assert call["turn_mode"] == "hot_restart_resume"

    events = _recovery_events(tmp_path)
    assert len(events) == 1
    assert events[0].payload["recovery"]["turnLabel"] == "[图片]"


def test_attachment_only_resume_counts_against_retry_budget(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(
        tmp_path,
        recovery_state={
            "originTurnId": ORIGINAL_TURN_ID,
            "resumedTurnId": "",
            "attempts": 2,
            "updatedAt": "2026-09-25T00:00:00Z",
        },
    )
    _seed_interrupted_turn(tmp_path, prompt="", attachments=[_IMAGE_ATTACHMENT])
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["retryLimitSkipCount"] == 1
    assert submit_calls == []


def _seed_interrupted_turn_with_intent(
    tmp_path,
    *,
    session_id: str = SESSION_ID,
    turn_id: str = ORIGINAL_TURN_ID,
    prompt: str = ORIGINAL_PROMPT,
    started_leases: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Interrupted turn whose journal records authorization + model snapshot."""

    append_turn_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        payload={"leases": list(started_leases or [])},
        source="submit",
    )
    append_turn_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_USER_MESSAGE,
        payload={"content": prompt, "metadata": dict(metadata or {})},
        source="submit",
    )


_MODEL_SELECTION = {
    "modelId": "glm-5",
    "modelRef": "glm-5",
    "providerId": "zhipu",
    "reasoningEffort": "high",
}


def test_recovery_resumes_original_write_intent_and_model_selection(
    recovery_env, tmp_path, submit_calls
) -> None:
    """A persisted write-intent lease + modelSelection resume with their original values."""

    _seed_conversation(tmp_path)
    _seed_interrupted_turn_with_intent(
        tmp_path,
        started_leases=["worktree_write", "memory_write"],
        metadata={"modelSelection": dict(_MODEL_SELECTION)},
    )
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert summary["errorCount"] == 0
    assert len(submit_calls) == 1
    call = submit_calls[0]
    assert call["write_intent"] is True
    assert call["model_selection"] == _MODEL_SELECTION
    assert call["model_selection"]["reasoningEffort"] == "high"


def test_recovery_write_intent_defaults_without_journal_evidence(
    recovery_env, tmp_path, submit_calls
) -> None:
    """No authorization/model evidence in the journal keeps the status quo defaults."""

    _seed_conversation(tmp_path)
    _seed_interrupted_turn_with_intent(tmp_path, started_leases=["readonly_chat"])
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    call = submit_calls[0]
    assert call["write_intent"] is False
    assert call["model_selection"] is None


def test_explicit_write_intent_metadata_wins_over_lease_derivation(
    recovery_env, tmp_path, submit_calls
) -> None:
    """An explicit persisted writeIntent beats the lease-derived inference."""

    _seed_conversation(tmp_path)
    _seed_interrupted_turn_with_intent(
        tmp_path,
        started_leases=["worktree_write", "memory_write"],
        metadata={"writeIntent": False},
    )
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert submit_calls[0]["write_intent"] is False


def _seed_restart_interrupted_turn(
    tmp_path,
    *,
    session_id: str = SESSION_ID,
    turn_id: str = ORIGINAL_TURN_ID,
    prompt: str = ORIGINAL_PROMPT,
    reason: str = "process_restarted",
    interrupted_at: str = "",
) -> None:
    """A turn the runtime itself closed as ``turn_interrupted`` after a restart.

    This is the state a hard kill leaves behind: the shutdown marker was never
    written and the chat_turn snapshot is no longer active, so the journal stamp
    is the only surviving evidence that the turn died mid-flight.
    """

    _seed_interrupted_turn(
        tmp_path, session_id=session_id, turn_id=turn_id, prompt=prompt
    )
    extra: dict[str, Any] = {}
    if interrupted_at:
        extra["timestamp"] = interrupted_at
    append_turn_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_INTERRUPTED,
        payload={"reason": reason},
        source="turn_journal_reconcile",
        **extra,
    )


def test_hard_kill_restart_resumes_from_journal_interrupt_evidence(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    """No marker, no active snapshot: the journal stamp alone must resume."""

    _seed_conversation(tmp_path)
    _seed_restart_interrupted_turn(tmp_path)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert summary["journalInterruptResumeCount"] == 1
    assert summary["noActiveTurnSkipCount"] == 0
    assert [call["content"] for call in submit_calls] == [ORIGINAL_PROMPT]
    assert submit_calls[0]["turn_mode"] == "hot_restart_resume"
    assert submit_calls[0]["client_submission_id"] == f"resume:{ORIGINAL_TURN_ID}"


def test_stale_restart_interrupt_is_not_replayed(
    recovery_env, tmp_path, submit_calls, monkeypatch
) -> None:
    """An old interrupted turn must not be resumed at every startup."""

    monkeypatch.setattr(startup_recovery, "_resume_age_window_seconds", lambda: 60.0)
    _seed_conversation(tmp_path)
    _seed_restart_interrupted_turn(tmp_path, interrupted_at="2020-01-01T00:00:00+00:00")

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 0
    assert summary["journalInterruptResumeCount"] == 0
    assert submit_calls == []


def test_operator_cancelled_turn_is_not_resumed_from_journal(
    recovery_env, tmp_path, submit_calls
) -> None:
    """Only restart-reason interruptions are resumable."""

    _seed_conversation(tmp_path)
    _seed_restart_interrupted_turn(tmp_path, reason="operator_cancelled")

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 0
    assert summary["journalInterruptResumeCount"] == 0
    assert submit_calls == []


def test_electron_user_restart_is_resumed_from_journal(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    """The Electron lifecycle stop writes ``electron_user_restart``; resume it."""

    _seed_conversation(tmp_path)
    _seed_restart_interrupted_turn(tmp_path, reason="electron_user_restart")

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert summary["journalInterruptResumeCount"] == 1
    assert [call["content"] for call in submit_calls] == [ORIGINAL_PROMPT]
    assert submit_calls[0]["turn_mode"] == "hot_restart_resume"


def test_electron_user_close_is_not_resumed_from_journal(
    recovery_env, tmp_path, submit_calls
) -> None:
    """Closing the window is a deliberate leave; it must stay stopped."""

    _seed_conversation(tmp_path)
    _seed_restart_interrupted_turn(tmp_path, reason="electron_user_close")

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 0
    assert summary["journalInterruptResumeCount"] == 0
    assert submit_calls == []



def test_nested_recovery_payload_marks_turn_already_resumed(tmp_path) -> None:
    """The resumed ids live under ``payload["recovery"]``, not the top level.

    Reading only the payload top level silently disabled the guard, so one
    crash was replayed on every startup.
    """

    _seed_restart_interrupted_turn(tmp_path)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        RESUMED_TURN_ID,
        EVENT_SESSION_RECOVERY_RESUMED,
        payload={"recovery": {"recoveredTurnId": ORIGINAL_TURN_ID}},
        source="startup_sweep",
    )

    events = load_turn_events(Path(tmp_path), SESSION_ID)
    turn_id, _interrupted_at, already_resumed_skips = (
        startup_recovery._latest_restart_interrupted_turn(events)
    )

    assert turn_id == ""
    assert already_resumed_skips == 1


def test_already_resumed_turn_is_not_resumed_twice(
    recovery_env, tmp_path, submit_calls
) -> None:
    """A turn already resumed once must not be resubmitted on the next startup."""

    _seed_conversation(tmp_path)
    _seed_restart_interrupted_turn(tmp_path)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        RESUMED_TURN_ID,
        EVENT_SESSION_RECOVERY_RESUMED,
        payload={"recovery": {"recoveredTurnId": ORIGINAL_TURN_ID}},
        source="startup_sweep",
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 0
    assert summary["alreadyResumedSkipCount"] == 1
    assert submit_calls == []


def test_sweep_prefilters_settled_ledgers(
    recovery_env, tmp_path, submit_calls, monkeypatch
):
    """A ledger older than the resume window never gets its events read."""

    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    stale_id = "session-settled"
    monkeypatch.setattr(
        session_service,
        "list_session_runtime_ids",
        lambda _root: [SESSION_ID, stale_id],
    )
    monkeypatch.setattr(
        startup_recovery,
        "_ledger_modified_ns",
        lambda _s, session_id, **_kwargs: -1 if session_id == SESSION_ID else 1,
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert summary["prefilterSkippedCount"] == 1
    assert summary["candidateCount"] == 1


def test_clean_sweep_records_watermark(recovery_env, tmp_path):
    """A clean sweep leaves the next startup a durable lower bound."""

    _seed_conversation(tmp_path)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["errorCount"] == 0
    path = recovery_sweep_state.watermark_path_for_store(recovery_env)
    assert path is not None and path.is_file()
    assert recovery_sweep_state.load_sweep_watermark_ns(recovery_env) > 0


def test_sweep_runs_candidates_on_bounded_pool(
    recovery_env, tmp_path, submit_calls, monkeypatch
):
    """Multiple candidates inspect concurrently and merge into one summary."""

    _seed_conversation(tmp_path)
    session_ids = [SESSION_ID, "session-b", "session-c"]
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: session_ids
    )
    monkeypatch.setattr(
        startup_recovery,
        "_ledger_modified_ns",
        lambda _s, _session_id, **_kwargs: time.time_ns(),
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["candidateCount"] == 3
    assert summary["workerCount"] >= 2
    assert summary["resumedCount"] == 0
    assert summary["errorCount"] == 0

def test_stale_worker_gone_interruption_is_continuable() -> None:
    """A lost work-run worker is an abnormal interruption, not an operator stop."""

    assert startup_recovery._interrupt_reason_can_continue(
        "stale_work_run_worker_gone"
    )
    assert not startup_recovery._interrupt_reason_can_continue(
        "electron_user_close"
    )


def test_restart_interruption_does_not_spend_retry_budget(
    recovery_env, tmp_path, submit_calls
) -> None:
    """An operator restart must not consume the bounded auto-retry budget."""

    _seed_conversation(
        tmp_path,
        recovery_state={
            "originTurnId": ORIGINAL_TURN_ID,
            "resumedTurnId": "",
            "attempts": 2,
            "updatedAt": "2026-09-25T00:00:00Z",
        },
    )
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        EVENT_TURN_INTERRUPTED,
        status="interrupted",
        payload={"reason": "process_restarted"},
        source="turn_journal_reconcile",
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["retryLimitSkipCount"] == 0
    assert summary["resumedCount"] == 1
    assert len(submit_calls) == 1


def test_tail_verdict_decides_from_the_probe_alone() -> None:
    """The narrow probe must decide a settled tail without the wide window."""

    settled = [
        {"eventType": "turn_started", "turnId": "turn-1"},
        {"eventType": "turn_completed", "turnId": "turn-1"},
    ]
    open_turn = [{"eventType": "turn_started", "turnId": "turn-2"}]
    undecided = [{"eventType": "assistant_message", "turnId": "turn-2"}]

    assert startup_recovery._tail_verdict(settled) == (False, 0)
    assert startup_recovery._tail_verdict(open_turn) == (True, 0)
    assert startup_recovery._tail_verdict(undecided) == (None, 0)
    assert startup_recovery._tail_verdict([]) == (None, 0)


def test_marker_turn_resumes_even_when_the_journal_tail_looks_settled(
    recovery_env, tmp_path, submit_calls
) -> None:
    """The restart marker outranks a settled-looking tail.

    A stop writes its own terminal fact, so the journal tail can look finished
    even for a turn the restart marker says was interrupted. The marker is the
    authoritative record; resume it instead of skipping on the tail.
    """

    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        EVENT_TURN_COMPLETED,
        status="stopped",
        payload={},
        source="turn_stop",
    )
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["markerResumeCount"] == 1
    assert summary["resumedCount"] == 1
    assert [call["content"] for call in submit_calls] == [ORIGINAL_PROMPT]
    assert submit_calls[0]["turn_mode"] == "hot_restart_resume"


def test_restart_marker_resume_now_ignores_the_prewarm_gate(
    recovery_env, tmp_path, submit_calls
) -> None:
    """The early pass resumes a marker turn without waiting for the sweep."""

    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    summary = startup_recovery.resume_restart_pending_sessions_now()

    assert summary["resumedCount"] == 1
    assert [call["content"] for call in submit_calls] == [ORIGINAL_PROMPT]


def test_restart_marker_resume_records_a_scene_event(
    recovery_env, tmp_path, submit_calls, monkeypatch
) -> None:
    """The pre-prewarm marker pass must leave structured evidence.

    Without this event the only trace was an INFO log line that the runtime
    log level filters out, so neither the operator nor a later investigation
    could tell whether the marker had been consumed at all.
    """

    from core.web.services import session_service

    events: list[tuple] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: events.append((args, kwargs)),
        raising=False,
    )
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    summary = startup_recovery.resume_restart_pending_sessions_now()

    assert summary["markerSessionCount"] == 1
    assert summary["resumedCount"] == 1
    assert summary["resumedSessionIds"] == [SESSION_ID]
    assert any("marker_resume" in str(item) for item in events)


def test_restart_resumes_original_before_queue_and_ignores_steer_as_prompt(
    recovery_env, tmp_path, submit_calls, drain_calls,
) -> None:
    from core.web.lifecycle import _resume_restart_marker_sessions_on_startup

    _seed_conversation(tmp_path, queued_turns=[{"id": "later", "content": "later", "status": "queued"}])
    _seed_interrupted_turn(tmp_path, attachments=[_IMAGE_ATTACHMENT])
    append_turn_event(
        tmp_path, SESSION_ID, ORIGINAL_TURN_ID, EVENT_USER_MESSAGE,
        payload={"content": "steer", "metadata": {"kind": "user_guidance"}}, source="steer",
    )
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )
    _resume_restart_marker_sessions_on_startup(should_stop=lambda: True)
    assert not submit_calls
    summary = _resume_restart_marker_sessions_on_startup(should_stop=lambda: False)
    assert summary["resumedCount"] == 1
    assert submit_calls[0]["content"] == ORIGINAL_PROMPT
    assert submit_calls[0]["attachment_ids"] == ["user-image-1.png"]
    assert not drain_calls


def test_restart_does_not_replay_completed_marker(recovery_env, tmp_path, submit_calls) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    append_turn_event(
        tmp_path, SESSION_ID, ORIGINAL_TURN_ID, EVENT_TURN_COMPLETED,
        status="completed", payload={}, source="worker",
    )
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )
    assert startup_recovery.resume_restart_pending_sessions_now()["resumedCount"] == 0
    assert not submit_calls


def test_restart_marker_resume_now_respects_disabled_switch(
    recovery_env, tmp_path, submit_calls, monkeypatch
) -> None:
    monkeypatch.setattr(
        startup_recovery, "is_session_recovery_enabled", lambda *args, **kwargs: False
    )
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    summary = startup_recovery.resume_restart_pending_sessions_now()

    assert summary["enabled"] is False
    assert submit_calls == []
    assert restart_resume_pending.load_pending_restart_resume(recovery_env) == {
        SESSION_ID: {ORIGINAL_TURN_ID},
    }


def test_early_marker_resume_consumes_marker_across_process_boundary(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    first = startup_recovery.resume_restart_pending_sessions_now()

    assert first["resumedCount"] == 1
    assert restart_resume_pending.load_pending_restart_resume(recovery_env) == {}
    # Simulate the next process: only durable state survives.
    startup_recovery._RESUMED_TURN_KEYS.clear()
    second = startup_recovery.resume_restart_pending_sessions_now()

    assert second["resumedCount"] == 0
    assert len(submit_calls) == 1


@pytest.mark.parametrize("active_snapshot", [True, False])
def test_stale_marker_resumes_open_recovery_child_instead_of_original(
    recovery_env, tmp_path, submit_calls, active_snapshot
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        EVENT_TURN_COMPLETED,
        status="stopped",
        payload={},
        source="turn_stop",
    )
    _seed_recovery_child(tmp_path)
    if active_snapshot:
        _seed_active_work_run(recovery_env, RESUMED_TURN_ID)
    else:
        append_turn_event(
            tmp_path, SESSION_ID, RESUMED_TURN_ID, EVENT_TURN_INTERRUPTED,
            status="interrupted", payload={"reason": "process_restarted"}, source="runtime",
        )
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["markerResumeCount"] == 1
    assert summary["resumedCount"] == 1
    assert len(submit_calls) == 1
    assert submit_calls[0]["client_submission_id"] == f"resume:{RESUMED_TURN_ID}"
    assert submit_calls[0]["message_metadata"]["recoveredTurnId"] == RESUMED_TURN_ID


def test_stale_marker_never_revives_user_stopped_turn(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        ORIGINAL_TURN_ID,
        EVENT_TURN_INTERRUPTED,
        status="stopped",
        payload={"reason": "user_stop"},
        source="turn_stop",
    )
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 0
    assert submit_calls == []


def test_explicit_user_stop_hold_blocks_resume_and_queue_drain(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    _seed_conversation(
        tmp_path,
        queued_turns=[{
            "id": "later",
            "content": "later",
            "status": "queued",
            "kind": "user",
        }],
        extra={
            "queued_turn_hold": {
                "reason": "user_stop",
                "turnId": ORIGINAL_TURN_ID,
                "heldAt": "2026-12-27T00:00:00Z",
            },
        },
    )
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 0
    assert summary["queuedDrainScheduledCount"] == 0
    assert submit_calls == []
    assert drain_calls == []


def test_retry_limit_still_schedules_original_queue(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    _seed_conversation(
        tmp_path,
        recovery_state={
            "originTurnId": ORIGINAL_TURN_ID,
            "resumedTurnId": "",
            "attempts": 2,
            "updatedAt": "2026-12-27T00:00:00Z",
        },
        queued_turns=[{
            "id": "queued-after-limit",
            "content": "继续排队内容",
            "status": "queued",
            "kind": "user",
        }],
    )
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["retryLimitSkipCount"] == 1
    assert summary["resumedCount"] == 0
    assert submit_calls == []
    assert drain_calls == [SESSION_ID]
    assert summary["queuedDrainScheduledCount"] == 1


def test_disabled_full_sweep_preserves_marker_and_watermark(
    recovery_env, tmp_path, submit_calls, monkeypatch
) -> None:
    monkeypatch.setattr(
        startup_recovery, "is_session_recovery_enabled", lambda *args, **kwargs: False
    )
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    _seed_active_work_run(recovery_env)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["enabled"] is False
    assert submit_calls == []
    assert restart_resume_pending.load_pending_restart_resume(recovery_env) == {
        SESSION_ID: {ORIGINAL_TURN_ID},
    }
    watermark = recovery_sweep_state.watermark_path_for_store(recovery_env)
    assert watermark is not None and not watermark.exists()


def test_early_marker_resume_only_consumes_successfully_processed_sessions(
    recovery_env, tmp_path, monkeypatch
) -> None:
    first_session = "session-a"
    second_session = "session-b"
    save_chat_state(
        tmp_path,
        {
            "version": 1,
            "active_conversation_id": first_session,
            "conversations": [
                {"conversation_id": first_session, "title": "First"},
                {"conversation_id": second_session, "title": "Second"},
            ],
        },
    )
    _seed_interrupted_turn(tmp_path, session_id=first_session)
    _seed_interrupted_turn(tmp_path, session_id=second_session)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env,
        [
            {"sessionId": first_session, "turnId": ORIGINAL_TURN_ID},
            {"sessionId": second_session, "turnId": ORIGINAL_TURN_ID},
        ],
    )
    calls: list[str] = []

    def fake_submit(session_id, content, **kwargs):
        calls.append(session_id)
        if session_id == first_session:
            raise RuntimeError("temporary submit failure")
        return {
            "accepted": True,
            "sessionId": session_id,
            "turnId": RESUMED_TURN_ID,
            "startedTurnId": RESUMED_TURN_ID,
            "status": "running",
        }

    monkeypatch.setattr(session_service, "submit_session_message", fake_submit)

    summary = startup_recovery.resume_restart_pending_sessions_now()

    assert summary["errorCount"] == 1
    assert summary["resumedCount"] == 1
    assert calls == [first_session, second_session]
    assert restart_resume_pending.load_pending_restart_resume(recovery_env) == {
        first_session: {ORIGINAL_TURN_ID},
    }


def test_stale_marker_does_not_replay_a_turn_with_recovery_record(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    append_turn_event(
        tmp_path,
        SESSION_ID,
        f"session-recovery:{ORIGINAL_TURN_ID}",
        EVENT_SESSION_RECOVERY_RESUMED,
        status="resumed",
        payload={
            "recovery": {
                "recoveredTurnId": ORIGINAL_TURN_ID,
                "resumedTurnId": RESUMED_TURN_ID,
            },
        },
        source="startup_recovery",
    )
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 0
    assert submit_calls == []


def test_explicit_user_stop_hold_blocks_queue_drain_without_open_turn(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    _seed_conversation(
        tmp_path,
        queued_turns=[{
            "id": "held",
            "content": "held",
            "status": "queued",
            "kind": "user",
        }],
        extra={
            "queued_turn_hold": {
                "reason": "user_stop",
                "turnId": ORIGINAL_TURN_ID,
                "heldAt": "2026-12-27T00:00:00Z",
            },
        },
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["queuedDrainScheduledCount"] == 0
    assert submit_calls == []
    assert drain_calls == []


def test_unresumable_turn_without_prompt_still_schedules_original_queue(
    recovery_env, tmp_path, submit_calls, drain_calls
) -> None:
    _seed_conversation(
        tmp_path,
        queued_turns=[{
            "id": "queued-after-missing-prompt",
            "content": "继续排队内容",
            "status": "queued",
            "kind": "user",
        }],
    )
    _seed_interrupted_turn(tmp_path, prompt="")
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["noInterruptedTurnCount"] == 1
    assert summary["resumedCount"] == 0
    assert submit_calls == []
    assert summary["queuedDrainScheduledCount"] == 1
    assert drain_calls == [SESSION_ID]


def test_clean_sweep_preserves_marker_written_while_it_runs(
    recovery_env, tmp_path, submit_calls, monkeypatch
) -> None:
    """A restart that writes the marker mid-sweep must survive clean-up."""

    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )
    original_submit = session_service.submit_session_message
    appended: list[str] = []

    def submit_then_concurrent_restart(session_id, content, **kwargs):
        result = original_submit(session_id, content, **kwargs)
        if not appended:
            appended.append(session_id)
            # A later backend shutdown interrupts another session while this
            # sweep is still running and appends to the shared marker.
            restart_resume_pending.append_pending_restart_resume(
                recovery_env,
                [{"sessionId": "session-restarted", "turnId": "turn-next"}],
            )
        return result

    monkeypatch.setattr(
        session_service,
        "submit_session_message",
        submit_then_concurrent_restart,
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    assert summary["errorCount"] == 0
    assert len(submit_calls) == 1
    assert restart_resume_pending.load_pending_restart_resume(recovery_env) == {
        "session-restarted": {"turn-next"},
    }



def test_missing_session_is_not_consumed_by_either_recovery_pass(recovery_env, submit_calls):
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )
    startup_recovery.resume_restart_pending_sessions_now()
    startup_recovery.recover_interrupted_session_turns_on_startup()
    assert restart_resume_pending.load_pending_restart_resume(recovery_env) == {
        SESSION_ID: {ORIGINAL_TURN_ID},
    }
    assert not submit_calls


def test_full_sweep_retries_early_failure_before_admission(
    recovery_env, tmp_path, submit_calls, monkeypatch,
):
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )

    def fail(*args, **kwargs):
        raise RuntimeError("scheduler unavailable before admission")

    with monkeypatch.context() as patch:
        patch.setattr(session_service, "submit_session_message", fail)
        assert startup_recovery.resume_restart_pending_sessions_now()["errorCount"] == 1
    startup_recovery.recover_interrupted_session_turns_on_startup()
    assert len(submit_calls) == 1
    assert restart_resume_pending.load_pending_restart_resume(recovery_env) == {}


def test_new_user_turn_wins_between_screen_and_admission(
    recovery_env, tmp_path, submit_calls, monkeypatch,
):
    _seed_conversation(tmp_path)
    _seed_interrupted_turn(tmp_path)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )
    original_lock = session_service._session_submit_admit_lock

    def admit(session_id):
        _seed_interrupted_turn(tmp_path, turn_id="new-user-turn")
        return original_lock(session_id)

    monkeypatch.setattr(session_service, "_session_submit_admit_lock", admit)
    startup_recovery.resume_restart_pending_sessions_now()
    assert not submit_calls


def test_resume_keeps_starting_retry_without_draining_early(
    recovery_env, tmp_path, submit_calls, drain_calls, monkeypatch,
):
    timestamp = datetime.now(timezone.utc).isoformat()
    _seed_conversation(tmp_path, queued_turns=[{
        "id": "starting", "clientSubmissionId": "sub-start", "content": "next",
        "status": "starting", "createdAt": timestamp, "updatedAt": timestamp,
    }])
    _seed_interrupted_turn(tmp_path)
    restart_resume_pending.record_pending_restart_resume(
        recovery_env, [{"sessionId": SESSION_ID, "turnId": ORIGINAL_TURN_ID}]
    )
    retries = []
    monkeypatch.setattr(
        session_service, "_schedule_session_queued_turn_stale_retry",
        lambda sid, **kwargs: retries.append(sid),
    )
    startup_recovery.resume_restart_pending_sessions_now()
    assert len(submit_calls) == 1
    assert retries == [SESSION_ID]
    assert not drain_calls
