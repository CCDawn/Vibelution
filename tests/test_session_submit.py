"""Focused tests for session submit slice (pure helpers + facade re-export)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import psutil
import pytest

from core.chat.conversation_ledger import (
    EVENT_TURN_COMPLETED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    append_conversation_event,
    load_conversation_events,
)
from core.logging.trace_context import bind_trace_context, new_trace_context
from core.web.services import session_service
from core.web.services.session import submit
from tests.helpers.web_chat_state import (
    _bind_seeded_submittable_agent,
    _reset_seeded_session_runtime,
    _seed_chat_state,
)


def test_resolve_user_message_content_plain_and_base64() -> None:
    assert submit._resolve_user_message_content("  hello  ") == "hello"
    import base64

    encoded = base64.b64encode("你好".encode()).decode("ascii")
    assert submit._resolve_user_message_content("", content_utf8_base64=encoded) == "你好"
    # invalid base64 falls back to content
    assert submit._resolve_user_message_content("fallback", content_utf8_base64="%%%") == "fallback"


def test_accepted_session_turn_payload_shape() -> None:
    payload = submit._accepted_session_turn_payload(
        "sess-1",
        "turn-1",
        status="running",
        client_submission_id="client-xyz",
    )
    assert payload["accepted"] is True
    assert payload["sessionId"] == "sess-1"
    assert payload["turnId"] == "turn-1"
    assert payload["status"] == "running"
    assert payload["clientSubmissionId"] == "client-xyz"
    assert payload["acceptedAt"]


def test_facade_reexports_submit_entrypoints() -> None:
    assert session_service.submit_session_message is submit.submit_session_message
    assert session_service.submit_session_message_lightweight is submit.submit_session_message_lightweight
    assert session_service.edit_and_resubmit_session_message is submit.edit_and_resubmit_session_message
    assert session_service.regenerate_session_message is submit.regenerate_session_message
    assert session_service.submit_session_guidance is submit.submit_session_guidance


def test_turn_started_is_deferred_fsync_event() -> None:
    from core.chat import turn_journal

    assert turn_journal.EVENT_TURN_STARTED in turn_journal.DEFERRED_FSYNC_EVENT_TYPES
    assert turn_journal.EVENT_USER_MESSAGE not in turn_journal.DEFERRED_FSYNC_EVENT_TYPES


def test_initial_journal_markers_keep_the_journal_as_the_only_transcript(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT", raising=False)

    receipt = submit._append_initial_session_journal_markers(
        session_id="session-a",
        turn_id="turn-a",
        client_submission_id="submission-a",
        agent={"agentId": "agent-a", "displayName": "Agent A"},
        conversation={"title": "Session A"},
        source="raw",
        leases=["readonly_chat"],
        user_payload={"content": "hello", "metadata": {"clientSubmissionId": "submission-a"}},
    )

    events = load_conversation_events(tmp_path, "session-a")
    assert [event.event_type for event in events] == [EVENT_TURN_STARTED, EVENT_USER_MESSAGE]
    assert receipt["turnId"] == "turn-a"
    assert receipt["journalSequence"] == events[-1].sequence
    assert receipt["journalEventId"] == events[-1].event_id


def test_development_submit_bridge_reuses_the_journaled_submission(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from core.web.services.session import admission

    project_root = tmp_path / "project"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", project_root)
    monkeypatch.setenv(
        "VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT",
        str(tmp_path / "development-data"),
    )
    arguments = {
        "session_id": "session-a",
        "client_submission_id": "submission-a",
        "agent": {"agentId": "agent-a", "displayName": "Agent A"},
        "conversation": {"title": "Session A"},
        "source": "raw",
        "leases": ["readonly_chat"],
        "user_payload": {"content": "hello", "metadata": {"clientSubmissionId": "submission-a"}},
    }
    try:
        first = submit._append_initial_session_journal_markers(turn_id="turn-a", **arguments)
        second = submit._append_initial_session_journal_markers(turn_id="turn-new", **arguments)

        assert first["admissionDisposition"] == "appended"
        assert second["admissionDisposition"] == "already_journaled"
        assert second["turnId"] == "turn-a"
        assert [event.event_type for event in load_conversation_events(project_root, "session-a")] == [
            EVENT_TURN_STARTED,
            EVENT_USER_MESSAGE,
        ]
    finally:
        admission.close_development_submission_admission_runtimes()


def test_development_submit_bridge_recovers_partial_marker_without_duplicate_turn_start(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Retry after a partial marker append keeps the initial process chain singular."""

    from core.web.services.session import admission

    project_root = tmp_path / "project"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", project_root)
    monkeypatch.setenv(
        "VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT",
        str(tmp_path / "development-data"),
    )
    append_conversation_event(
        project_root,
        "session-a",
        "turn-a",
        EVENT_TURN_STARTED,
        status="running",
        correlation_id="submission-a",
        visible_in_model=False,
    )
    try:
        receipt = submit._append_initial_session_journal_markers(
            session_id="session-a",
            turn_id="turn-a",
            client_submission_id="submission-a",
            agent={"agentId": "agent-a", "displayName": "Agent A"},
            conversation={"title": "Session A"},
            source="raw",
            leases=["readonly_chat"],
            user_payload={"content": "hello", "metadata": {"clientSubmissionId": "submission-a"}},
        )

        events = load_conversation_events(project_root, "session-a")
        assert receipt["admissionDisposition"] == "appended"
        assert [event.event_type for event in events] == [
            EVENT_TURN_STARTED,
            EVENT_USER_MESSAGE,
        ]
        assert [event.turn_id for event in events] == ["turn-a", "turn-a"]
    finally:
        admission.close_development_submission_admission_runtimes()


def test_development_submit_bridge_starts_new_turn_after_partial_marker_was_terminal(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from core.web.services.session import admission

    project_root = tmp_path / "project"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", project_root)
    monkeypatch.setenv(
        "VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT",
        str(tmp_path / "development-data"),
    )
    append_conversation_event(
        project_root,
        "session-a",
        "turn-old",
        EVENT_TURN_STARTED,
        status="running",
        correlation_id="submission-a",
        visible_in_model=False,
    )
    append_conversation_event(
        project_root,
        "session-a",
        "turn-old",
        EVENT_TURN_COMPLETED,
        status="completed",
        correlation_id="submission-a",
    )
    try:
        receipt = submit._append_initial_session_journal_markers(
            session_id="session-a",
            turn_id="turn-new",
            client_submission_id="submission-a",
            agent={"agentId": "agent-a", "displayName": "Agent A"},
            conversation={"title": "Session A"},
            source="raw",
            leases=["readonly_chat"],
            user_payload={"content": "hello", "metadata": {"clientSubmissionId": "submission-a"}},
        )

        events = load_conversation_events(project_root, "session-a")
        correlated_events = [event for event in events if event.correlation_id == "submission-a"]
        assert [event.event_type for event in correlated_events] == [
            EVENT_TURN_STARTED,
            EVENT_TURN_COMPLETED,
            EVENT_TURN_STARTED,
            EVENT_USER_MESSAGE,
        ]
        assert [event.turn_id for event in correlated_events] == [
            "turn-old",
            "turn-old",
            "turn-new",
            "turn-new",
        ]
        assert receipt["turnId"] == "turn-new"
    finally:
        admission.close_development_submission_admission_runtimes()


def test_submit_entrypoint_reuses_one_journal_backed_turn_in_development_mode(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A browser retry reuses the journal-backed admission, not transcript rows."""

    from core.web.services import agent_directory_service
    from core.web.services.session import admission

    session_id = "session-live"
    development_root = tmp_path / "development-data"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv(
        "VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT",
        str(development_root),
    )
    _seed_chat_state(tmp_path)
    seeded_agent = _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    resolved_reference_context: dict = {}

    def capture_knowledge_reference_context(_session_id, _references, **kwargs):
        resolved_reference_context.update(kwargs)
        return []

    monkeypatch.setattr(
        submit.conversation_references,
        "resolve_knowledge_file_references",
        capture_knowledge_reference_context,
    )
    scheduled_contexts: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)),
    )

    try:
        first = submit.submit_session_message_lightweight(
            session_id,
            "development journal bridge",
            client_submission_id="submission-development-1",
            mental_model_enabled=False,
            references=[{"kind": "knowledge_base", "knowledgeBaseId": "kb-test"}],
        )
        retried = submit.submit_session_message_lightweight(
            session_id,
            "development journal bridge",
            client_submission_id="submission-development-1",
            mental_model_enabled=False,
            references=[{"kind": "knowledge_base", "knowledgeBaseId": "kb-test"}],
        )

        matching_events = [
            event
            for event in load_conversation_events(tmp_path, session_id)
            if event.correlation_id == "submission-development-1"
        ]
        assert first["turnId"]
        assert retried["accepted"] is True
        assert retried["turnId"] == first["turnId"]
        assert resolved_reference_context["memory_policy"] == (seeded_agent.get("memoryPolicy") or {})
        assert [event.event_type for event in matching_events] == [
            EVENT_TURN_STARTED,
            EVENT_USER_MESSAGE,
        ]
        assert [context["turn_id"] for context in scheduled_contexts] == [first["turnId"]]
        assert (
            development_root / "conversation-control" / "session_admission.sqlite3"
        ).is_file()
    finally:
        _reset_seeded_session_runtime(session_id)
        admission.close_development_submission_admission_runtimes()


def _prepare_default_submit_session(tmp_path: Path, monkeypatch) -> str:
    from core.web.services import agent_directory_service

    session_id = "session-live"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT", raising=False)
    _seed_chat_state(tmp_path)
    _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    return session_id


@pytest.mark.parametrize("projected", [False, True])
def test_terminal_partial_development_receipt_requires_a_new_submission(
    tmp_path: Path, monkeypatch, projected: bool,
) -> None:
    from core.web.services.session import admission

    session_id = _prepare_default_submit_session(tmp_path, monkeypatch)
    monkeypatch.setenv("VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT", str(tmp_path / "development-data"))
    runtime = admission.get_development_submission_admission_runtime(tmp_path)
    assert runtime is not None
    conversation = session_service.load_session_chat_state(tmp_path, session_id)
    assert conversation is not None
    submission_id = "submission-terminal-partial-receipt"
    old_turn_id = "turn-terminal-partial-receipt"
    scheduled: list[dict] = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: scheduled.append(dict(context)))

    def append_only_start(record: dict) -> dict:
        event = append_conversation_event(
            tmp_path, session_id, record["turnId"], EVENT_TURN_STARTED,
            status="running", correlation_id=submission_id, visible_in_model=False,
        )
        return {"journalSequence": event.sequence, "journalEventId": event.event_id}

    try:
        receipt = runtime.admit(
            session_id=session_id, agent={"agentId": conversation["agent_id"]}, conversation=conversation,
            client_submission_id=submission_id, turn_id=old_turn_id,
            journal_lookup=lambda _record: None, journal_append=append_only_start,
        )
        if projected:
            runtime.admission.mark_projected(
                session_id=session_id, client_submission_id=submission_id,
                journal_sequence=int(receipt["journalSequence"]),
            )
        append_conversation_event(tmp_path, session_id, old_turn_id, EVENT_TURN_COMPLETED, status="completed")
        before = load_conversation_events(tmp_path, session_id)

        with pytest.raises(session_service.SessionValidationError, match="重新发送|new submission"):
            submit.submit_session_message_lightweight(
                session_id, "not previously accepted", client_submission_id=submission_id,
                mental_model_enabled=False,
            )
        assert not scheduled
        assert not session_service._is_session_running(session_id)
        assert load_conversation_events(tmp_path, session_id) == before
    finally:
        _reset_seeded_session_runtime(session_id)
        admission.close_development_submission_admission_runtimes()


def test_submit_reuses_open_partial_submission_turn_identity(tmp_path: Path, monkeypatch) -> None:
    session_id = _prepare_default_submit_session(tmp_path, monkeypatch)
    partial_turn_id = "turn-partial-submit"
    submission_id = "submission-partial-submit"
    append_conversation_event(
        tmp_path,
        session_id,
        partial_turn_id,
        EVENT_TURN_STARTED,
        status="running",
        correlation_id=submission_id,
        visible_in_model=False,
    )
    scheduled: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled.append(dict(context)),
    )
    try:
        result = submit.submit_session_message_lightweight(
            session_id,
            "retry the partial submission",
            client_submission_id=submission_id,
            mental_model_enabled=False,
        )

        correlated_events = [
            event
            for event in load_conversation_events(tmp_path, session_id)
            if event.correlation_id == submission_id
        ]
        assert result["turnId"] == partial_turn_id
        assert [event.event_type for event in correlated_events] == [
            EVENT_TURN_STARTED,
            EVENT_USER_MESSAGE,
        ]
        assert [event.turn_id for event in correlated_events] == [
            partial_turn_id,
            partial_turn_id,
        ]
        assert [context["turn_id"] for context in scheduled] == [partial_turn_id]
    finally:
        _reset_seeded_session_runtime(session_id)


def test_lightweight_submit_appends_acceptance_markers_in_one_batch(tmp_path: Path, monkeypatch) -> None:
    """The acceptance scaffold lands turn_started + user_message in one lock section.

    Both markers share a single journal lock acquisition (same append order
    and per-event durability as two sequential appends), and the journal ends
    up with exactly the same two correlated events for the submission.
    """

    from core.web.services import agent_directory_service

    session_id = _prepare_default_submit_session(tmp_path, monkeypatch)
    batch_calls: list[list[dict]] = []
    real_batch = submit.append_turn_events

    def spy_batch(project_root, batch_session_id, batch_turn_id, event_specs):
        specs = [dict(spec) for spec in event_specs]
        batch_calls.append(specs)
        return real_batch(project_root, batch_session_id, batch_turn_id, specs)

    monkeypatch.setattr(submit, "append_turn_events", spy_batch)
    scheduled: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled.append(dict(context)),
    )

    try:
        receipt = submit.submit_session_message_lightweight(
            session_id,
            "batched acceptance markers",
            client_submission_id="submission-batch-markers",
            mental_model_enabled=False,
        )

        assert receipt["turnId"]
        assert len(batch_calls) == 1
        assert [spec["event_type"] for spec in batch_calls[0]] == [
            EVENT_TURN_STARTED,
            EVENT_USER_MESSAGE,
        ]
        assert batch_calls[0][0]["visible_in_model"] is False
        assert batch_calls[0][1]["payload"]["content"] == "batched acceptance markers"
        correlated_events = [
            event
            for event in load_conversation_events(tmp_path, session_id)
            if event.correlation_id == "submission-batch-markers"
        ]
        assert [event.event_type for event in correlated_events] == [
            EVENT_TURN_STARTED,
            EVENT_USER_MESSAGE,
        ]
        assert [event.turn_id for event in correlated_events] == [
            receipt["turnId"],
            receipt["turnId"],
        ]
        assert [context["turn_id"] for context in scheduled] == [receipt["turnId"]]
    finally:
        _reset_seeded_session_runtime(session_id)


def test_journal_correlation_index_hits_cache_and_refreshes_after_append(tmp_path: Path, monkeypatch) -> None:
    from core.web.services.session import journal_bridge

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    journal_bridge.invalidate_session_conversation_events_cache("session-indexed")
    build_calls: list[int] = []
    original_build = journal_bridge._conversation_events_by_correlation

    def track_build(events):
        build_calls.append(len(events))
        return original_build(events)

    monkeypatch.setattr(journal_bridge, "_conversation_events_by_correlation", track_build)
    session_service._append_session_conversation_event(
        "session-indexed",
        "turn-a",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "first"},
        source="test",
        correlation_id="submission-a",
    )
    first = journal_bridge.load_session_conversation_events_by_correlation(
        "session-indexed",
        event_type=EVENT_USER_MESSAGE,
        correlation_id="submission-a",
        project_root=tmp_path,
    )
    cached = journal_bridge.load_session_conversation_events_by_correlation(
        "session-indexed",
        event_type=EVENT_USER_MESSAGE,
        correlation_id="submission-a",
        project_root=tmp_path,
    )
    assert first == cached
    assert len(build_calls) == 1

    session_service._append_session_conversation_event(
        "session-indexed",
        "turn-b",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "second"},
        source="test",
        correlation_id="submission-b",
    )
    appended = journal_bridge.load_session_conversation_events_by_correlation(
        "session-indexed",
        event_type=EVENT_USER_MESSAGE,
        correlation_id="submission-b",
        project_root=tmp_path,
    )
    assert [event.turn_id for event in appended] == ["turn-b"]
    assert len(build_calls) == 2


def test_default_submit_replay_returns_original_turn_after_terminal(tmp_path: Path, monkeypatch) -> None:
    session_id = _prepare_default_submit_session(tmp_path, monkeypatch)
    scheduled: list[dict] = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: scheduled.append(dict(context)))
    try:
        first = submit.submit_session_message_lightweight(
            session_id,
            "native idempotent submit",
            client_submission_id="submission-native-terminal",
            mental_model_enabled=False,
        )
        session_service._append_session_conversation_event(
            session_id,
            first["turnId"],
            EVENT_TURN_COMPLETED,
            status="completed",
            payload={"summary": "done"},
            source="test",
        )

        retried = submit.submit_session_message_lightweight(
            session_id,
            "native idempotent submit",
            client_submission_id="submission-native-terminal",
            mental_model_enabled=False,
        )

        user_events = [
            event
            for event in load_conversation_events(tmp_path, session_id)
            if event.event_type == EVENT_USER_MESSAGE
            and event.correlation_id == "submission-native-terminal"
        ]
        assert retried["turnId"] == first["turnId"]
        assert retried["status"] == "completed"
        assert len(user_events) == 1
        assert len(scheduled) == 1
    finally:
        _reset_seeded_session_runtime(session_id)


def test_default_submit_rejects_reused_id_with_different_content(tmp_path: Path, monkeypatch) -> None:
    session_id = _prepare_default_submit_session(tmp_path, monkeypatch)
    scheduled: list[dict] = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: scheduled.append(dict(context)))
    try:
        first = submit.submit_session_message_lightweight(
            session_id,
            "first content",
            client_submission_id="submission-conflict",
            mental_model_enabled=False,
        )
        with pytest.raises(session_service.SessionValidationError, match="不同内容|different content"):
            submit.submit_session_message_lightweight(
                session_id,
                "different content",
                client_submission_id="submission-conflict",
                mental_model_enabled=False,
            )

        user_events = [
            event
            for event in load_conversation_events(tmp_path, session_id)
            if event.event_type == EVENT_USER_MESSAGE and event.correlation_id == "submission-conflict"
        ]
        assert len(user_events) == 1
        assert len(scheduled) == 1
        assert scheduled[0]["turn_id"] == first["turnId"]
    finally:
        _reset_seeded_session_runtime(session_id)


def test_concurrent_same_id_submit_appends_and_schedules_once(tmp_path: Path, monkeypatch) -> None:
    session_id = _prepare_default_submit_session(tmp_path, monkeypatch)
    scheduled: list[dict] = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: scheduled.append(dict(context)))
    start = threading.Barrier(3)

    def submit_once() -> dict:
        start.wait(timeout=5)
        return submit.submit_session_message_lightweight(
            session_id,
            "same concurrent submit",
            client_submission_id="submission-concurrent",
            mental_model_enabled=False,
        )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(submit_once) for _ in range(2)]
            start.wait(timeout=5)
            results = [future.result(timeout=20) for future in futures]

        events = [
            event
            for event in load_conversation_events(tmp_path, session_id)
            if event.event_type == EVENT_USER_MESSAGE and event.correlation_id == "submission-concurrent"
        ]
        assert results[0]["turnId"] == results[1]["turnId"]
        assert len(events) == 1
        assert len(scheduled) == 1
    finally:
        _reset_seeded_session_runtime(session_id)


def test_queued_submit_retry_after_drain_reuses_the_accepted_turn(tmp_path: Path, monkeypatch) -> None:
    from core.web.services.session import queued_turns

    session_id = _prepare_default_submit_session(tmp_path, monkeypatch)
    scheduled: list[dict] = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: scheduled.append(dict(context)))
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _session_id: None)
    try:
        active = submit.submit_session_message_lightweight(
            session_id,
            "active turn",
            client_submission_id="submission-active",
            mental_model_enabled=False,
        )
        queued = submit.submit_session_message_lightweight(
            session_id,
            "queued content",
            client_submission_id="submission-queued",
            mental_model_enabled=False,
            queue_if_busy=True,
        )
        queued_retry = submit.submit_session_message_lightweight(
            session_id,
            "queued content",
            client_submission_id="submission-queued",
            mental_model_enabled=False,
            queue_if_busy=True,
        )
        assert queued["status"] == queued_retry["status"] == "queued"
        assert queued["queuedTurnId"] == queued_retry["queuedTurnId"]

        # Simulate the worker's durable settlement before releasing its runtime slot.
        append_conversation_event(tmp_path, session_id, active["turnId"], EVENT_TURN_COMPLETED, status="completed")
        session_service._persist_chat_turn_work_run(session_id=session_id, turn_id=active["turnId"], status="completed")
        session_service._set_session_running(session_id, False, turn_id=active["turnId"])
        session_service._clear_session_turn_control(session_id, turn_id=active["turnId"])
        assert queued_turns.drain_session_queued_turns(session_id) is True

        queued_turn_id = scheduled[1]["turn_id"]
        append_conversation_event(
            tmp_path,
            session_id,
            queued_turn_id,
            EVENT_TURN_COMPLETED,
            status="completed",
        )
        session_service._set_session_running(session_id, False, turn_id=queued_turn_id)
        session_service._clear_session_turn_control(session_id, turn_id=queued_turn_id)

        retried_after_settle = submit.submit_session_message_lightweight(
            session_id,
            "queued content",
            client_submission_id="submission-queued",
            mental_model_enabled=False,
            queue_if_busy=True,
        )
        queued_user_events = [
            event
            for event in load_conversation_events(tmp_path, session_id)
            if event.event_type == EVENT_USER_MESSAGE and event.correlation_id == "submission-queued"
        ]
        assert retried_after_settle["turnId"] == queued_turn_id
        assert retried_after_settle["status"] == "completed"
        assert len(queued_user_events) == 1
        assert len(scheduled) == 2
    finally:
        _reset_seeded_session_runtime(session_id)


def test_journaled_sqlite_turn_started_without_user_message_is_not_accepted(tmp_path: Path, monkeypatch) -> None:
    from core.web.services.session import admission

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path / "project")
    development_root = tmp_path / "development-data"
    monkeypatch.setenv("VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT", str(development_root))
    runtime = admission.get_development_submission_admission_runtime(session_service.PROJECT_ROOT)
    assert runtime is not None
    session_id = "session-partial-admission"

    def append_only_turn_started(record: dict) -> dict:
        event = session_service._append_session_conversation_event(
            session_id,
            str(record["turnId"]),
            EVENT_TURN_STARTED,
            status="running",
            payload={},
            source="test_partial_admission",
            visible_in_model=False,
            correlation_id="submission-partial",
        )
        return {"journalSequence": event.sequence, "journalEventId": event.event_id}

    try:
        partial_admission = runtime.admit(
            session_id=session_id,
            agent={"agentId": "agent-partial", "displayName": "Partial"},
            conversation={"title": "Partial"},
            client_submission_id="submission-partial",
            turn_id="turn-partial",
            journal_lookup=lambda _record: None,
            journal_append=append_only_turn_started,
        )
        runtime.admission.mark_projected(
            session_id=session_id,
            client_submission_id="submission-partial",
            journal_sequence=int(partial_admission["journalSequence"]) + 1,
        )
        fingerprint = submit._session_submission_fingerprint(
            content="partial user input",
            attachment_ids=None,
            references=None,
            mental_model_enabled=None,
            runtime_status_enabled=None,
            turn_mode="",
            write_intent=None,
            message_metadata=None,
            message_source="raw",
            turn_status_tail=None,
            model_selection=None,
        )
        assert submit._existing_submission_replay(
            session_service,
            session_id=session_id,
            client_submission_id="submission-partial",
            submission_fingerprint=fingerprint,
            lang="en",
            content="partial user input",
            attachment_ids=None,
            references=None,
            mental_model_enabled=None,
            runtime_status_enabled=None,
            turn_mode="",
            write_intent=None,
            message_metadata=None,
            message_source="raw",
            model_selection=None,
            turn_status_tail=None,
        ) is None

        receipt = submit._append_initial_session_journal_markers(
            session_id=session_id,
            turn_id="turn-partial",
            client_submission_id="submission-partial",
            agent={"agentId": "agent-partial", "displayName": "Partial"},
            conversation={"title": "Partial"},
            source="raw",
            leases=["readonly_chat"],
            user_payload={"content": "partial user input", "metadata": {"clientSubmissionId": "submission-partial"}},
            client_submission_fingerprint=fingerprint,
        )
        events = load_conversation_events(session_service.PROJECT_ROOT, session_id)
        assert receipt["admissionDisposition"] == "appended"
        assert runtime.existing(
            session_id=session_id,
            client_submission_id="submission-partial",
        )["state"] == "projected"
        assert [event.event_type for event in events] == [EVENT_TURN_STARTED, EVENT_USER_MESSAGE]
        assert sum(event.event_type == EVENT_TURN_STARTED for event in events) == 1
    finally:
        admission.close_development_submission_admission_runtimes()


def test_submit_scheduled_context_carries_trace_context_carrier(
    tmp_path: Path,
    monkeypatch,
) -> None:
    session_id = "session-trace-carrier"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_chat_state(tmp_path)
    _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    scheduled_contexts: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)),
    )
    carrier = new_trace_context(request_id="submit-request").to_carrier()

    try:
        result = submit.submit_session_message_lightweight(
            session_id,
            "trace carrier",
            client_submission_id="submission-trace-carrier",
            trace_context_carrier=carrier,
            mental_model_enabled=False,
        )

        assert result["accepted"] is True
        assert scheduled_contexts
        assert scheduled_contexts[0]["trace_context_carrier"] == carrier
    finally:
        _reset_seeded_session_runtime(session_id)


def test_initial_source_stage_submit_carries_only_ephemeral_challenge_deadline(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
        challenge_task_deadline_scope,
    )
    from core.web.services.team_workflow.source_collection import stage_session

    session_id = "session-source-stage-deadline"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "_session_context_limit_payload",
        lambda _conversation: {"limit": 128000, "source": "test"},
    )
    _seed_chat_state(tmp_path)
    _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    scheduled_contexts: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)),
    )
    monkeypatch.setattr(
        stage_session,
        "_read_source_collection_stage_session_task_record",
        lambda team_id, task_id: {
            "taskId": task_id,
            "teamId": team_id,
            "challengeTaskContract": {
                "workflowRunId": "workflow-1",
                "nodeRunId": "node-1",
            },
        },
    )

    try:
        with challenge_task_deadline_scope(1_000):
            result = submit.submit_session_message(
                session_id,
                "start formal source stage",
                client_submission_id="submission-source-stage-deadline",
                mental_model_enabled=False,
                message_source="agent_inbox",
                message_metadata={
                    "kind": "source_collection_stage_session_task",
                    "teamId": "team-1",
                    "sourceCollectionStageTaskId": "stage-task-1",
                },
                include_started_turn_id=True,
                lightweight_response=True,
            )

        from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
            CHALLENGE_LOGICAL_TASK_TIMEOUT_MS,
        )

        assert result["accepted"] is True
        assert (
            scheduled_contexts[0]["_challenge_task_deadline_at_ms"]
            == 1_000 + CHALLENGE_LOGICAL_TASK_TIMEOUT_MS
        )
        assert "_challenge_task_deadline_at_ms" not in scheduled_contexts[0]["message_metadata"]
    finally:
        _reset_seeded_session_runtime(session_id)


def test_continuation_submit_carries_same_ephemeral_challenge_deadline(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
        challenge_task_deadline_scope,
    )

    session_id = "session-continuation-deadline"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_chat_state(tmp_path)
    _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    scheduled_contexts: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)),
    )

    try:
        with challenge_task_deadline_scope(2_000):
            result = submit.submit_session_message(
                session_id,
                "继续",
                client_submission_id="submission-continuation-deadline",
                mental_model_enabled=False,
                message_source="agent_inbox",
                message_metadata={
                    "sourceSurface": "team_workflow_agent_turn_continuation",
                    "workflowRunId": "workflow-1",
                    "nodeRunId": "node-1",
                },
                include_started_turn_id=True,
                lightweight_response=True,
            )

        assert result["accepted"] is True
        from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
            CHALLENGE_LOGICAL_TASK_TIMEOUT_MS,
        )

        assert (
            scheduled_contexts[0]["_challenge_task_deadline_at_ms"]
            == 2_000 + CHALLENGE_LOGICAL_TASK_TIMEOUT_MS
        )
        assert "_challenge_task_deadline_at_ms" not in scheduled_contexts[0]["message_metadata"]
    finally:
        _reset_seeded_session_runtime(session_id)


def test_session_lifecycle_event_prefers_explicit_trace_carrier(monkeypatch) -> None:
    current_context = new_trace_context(request_id="current-request")
    carrier_context = new_trace_context(request_id="carrier-request")
    recorded: list[dict] = []

    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: recorded.append(dict(kwargs)),
    )

    with bind_trace_context(current_context):
        session_service._record_session_turn_lifecycle_event(
            "session-trace-lifecycle",
            "scheduled",
            turn_id="turn-trace-lifecycle",
            trace_context_carrier=carrier_context.to_carrier(),
        )

    assert len(recorded) == 1
    expected = carrier_context.to_fields()
    for payload_name in ("fields", "child_log_payload"):
        payload = recorded[0][payload_name]
        for field_name, expected_value in expected.items():
            assert payload[field_name] == expected_value
        assert payload["traceId"] != current_context.trace_id
        assert payload["spanId"] != current_context.span_id
        assert payload["requestId"] != current_context.request_id


def test_steer_guidance_stays_in_model_history_but_is_not_editable() -> None:
    original = {
        "role": "user",
        "content": "do the work",
        "metadata": {"kind": "journal_user_message"},
    }
    steer = {
        "role": "user",
        "content": "line1\nline2\nline3 keep me",
        "metadata": {"kind": "user_guidance", "source": "steer"},
    }
    assert session_service._is_real_user_message_entry(original) is True
    assert session_service._is_real_user_message_entry(steer) is False
    assert session_service._is_steer_guidance_message_entry(steer) is True
    assert session_service._should_omit_message_from_agent_history(steer) is False
    messages = [original, {"role": "assistant", "content": "working"}, steer]
    assert session_service._latest_user_message_index(messages) == 0


def _chat_state_lock_held() -> bool:
    lock = session_service._CHAT_STATE_LOCK
    return bool(getattr(lock._local, "transactions", None))


def _seed_submittable_sessions(tmp_path: Path, session_ids: list[str]) -> None:
    conversations = [
        {
            "conversation_id": session_id,
            "title": session_id,
            "updated_at": "2026-05-18T12:00:00",
            "last_turn_status": "ready",
            "messages": [
                {
                    "role": "user",
                    "content": "seed",
                    "timestamp": "2026-05-18T11:55:00",
                }
            ],
        }
        for session_id in session_ids
    ]
    _seed_chat_state(tmp_path, conversations=conversations)
    for session_id in session_ids:
        _bind_seeded_submittable_agent(tmp_path, session_id=session_id)


def test_new_turn_ledger_io_runs_outside_chat_state_lock(tmp_path: Path, monkeypatch) -> None:
    from core.web.services import agent_directory_service

    session_id = "session-live"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])
    held_during_ledger: list[tuple[str, bool]] = []

    def fake_reconcile(target_session_id, **kwargs):
        held_during_ledger.append(("reconcile", _chat_state_lock_held()))
        assert kwargs.get("reason") == "new_turn_submitted"
        assert target_session_id == session_id

    def fake_visible(target_session_id, *, for_runtime=False):
        held_during_ledger.append(("visible", _chat_state_lock_held()))
        assert target_session_id == session_id
        assert for_runtime is True
        return []

    monkeypatch.setattr(session_service, "_reconcile_stale_session_ledger", fake_reconcile)
    monkeypatch.setattr(session_service, "_session_ledger_visible_messages", fake_visible)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: None)

    try:
        result = submit.submit_session_message_lightweight(
            session_id,
            "outside lock",
            mental_model_enabled=False,
        )
        assert result["accepted"] is True
        assert held_during_ledger == [("reconcile", False), ("visible", False)]
    finally:
        _reset_seeded_session_runtime(session_id)


def test_same_session_second_submit_stays_busy(tmp_path: Path, monkeypatch) -> None:
    from core.web.services import agent_directory_service

    session_id = "session-live"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: None)

    try:
        first = submit.submit_session_message_lightweight(
            session_id,
            "first turn",
            mental_model_enabled=False,
        )
        assert first["accepted"] is True
        with pytest.raises(session_service.SessionBusyError) as exc_info:
            submit.submit_session_message_lightweight(
                session_id,
                "second turn",
                mental_model_enabled=False,
            )
        message = str(exc_info.value)
        assert "仍在运行" in message or "still running" in message.lower()
    finally:
        _reset_seeded_session_runtime(session_id)


def _spawn_hidden_child(code: str, *, stdin=subprocess.DEVNULL):
    """Spawn a real foreign process for ownership stamps (no console window)."""

    hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=stdin,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **hidden,
    )


def _seed_foreign_owner_work_run(
    store,
    *,
    session_id: str,
    turn_id: str,
    owner_pid: int,
    owner_create_time: float,
) -> None:
    """An active chat_turn snapshot stamped with a foreign writer identity."""

    now = datetime.now(timezone.utc).isoformat()
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": turn_id,
            "runKind": "chat_turn",
            "status": "running",
            "sessionId": session_id,
            "startedAt": now,
            "updatedAt": now,
            "finishedAt": "",
            "ownerPid": int(owner_pid),
            "ownerCreateTime": float(owner_create_time),
        },
        active_run_id=turn_id,
    )


def _prepare_hot_restart_submit_env(tmp_path: Path, monkeypatch, session_id: str):
    from core.runtime_manager.work_run_store import WorkRunStore

    from core.web.services import agent_directory_service

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT", raising=False)
    _seed_submittable_sessions(tmp_path, [session_id])
    store = WorkRunStore(root=tmp_path / "work-runs")
    monkeypatch.setattr(session_service, "_WORK_RUN_STORE", store)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: None)
    return store


def test_hot_restart_resume_rejects_live_foreign_work_run_snapshot(tmp_path: Path, monkeypatch) -> None:
    """快照归属活进程（他进程仍在跑该轮）时，热重启恢复按 busy 拒绝。

    豁免只该放行死进程残留：活 writer 的运行中快照说明已有并发恢复方，
    再提交同一恢复轮会把两份写入 fork 进同一 journal（脑裂）。
    """

    session_id = "session-live"
    store = _prepare_hot_restart_submit_env(tmp_path, monkeypatch, session_id)
    child = _spawn_hidden_child("import time; time.sleep(30)")
    try:
        _seed_foreign_owner_work_run(
            store,
            session_id=session_id,
            turn_id="turn-live-owner",
            owner_pid=child.pid,
            owner_create_time=psutil.Process(child.pid).create_time(),
        )
        with pytest.raises(session_service.SessionBusyError):
            submit.submit_session_message(
                session_id,
                "热重启恢复",
                turn_mode="hot_restart_resume",
                message_source="hot_restart_resume",
                lightweight_response=True,
            )
    finally:
        child.kill()
        child.wait(timeout=15)
        _reset_seeded_session_runtime(session_id)


def test_hot_restart_resume_exempt_past_dead_process_work_run_residue(tmp_path: Path, monkeypatch) -> None:
    """死进程残留的运行中快照保持豁免：热重启恢复轮照常提交。

    正常热重启（快照 writer 已死）是豁免存在的唯一场景，回归锁定其行为
    与修复前一致。
    """

    session_id = "session-live"
    store = _prepare_hot_restart_submit_env(tmp_path, monkeypatch, session_id)
    # Hold the child alive until the ownership timestamp has been captured.
    with _spawn_hidden_child("import sys; sys.stdin.read()", stdin=subprocess.PIPE) as child:
        child_create_time = psutil.Process(child.pid).create_time()
        child.communicate(timeout=15)
    try:
        _seed_foreign_owner_work_run(
            store,
            session_id=session_id,
            turn_id="turn-dead-owner",
            owner_pid=child.pid,
            owner_create_time=child_create_time,
        )
        result = submit.submit_session_message(
            session_id,
            "热重启恢复",
            turn_mode="hot_restart_resume",
            message_source="hot_restart_resume",
            lightweight_response=True,
        )
        assert result["accepted"] is True
    finally:
        _reset_seeded_session_runtime(session_id)


def test_raw_submit_recovers_past_own_pid_work_run_residue(tmp_path: Path, monkeypatch) -> None:
    """普通提交要能越过本进程残迹快照恢复，而不是楔死在 busy。

    回归 10-21 预存红：turn 线程崩溃（或调度被吞）会留下 ownerPid=本进程的
    running 快照，而运行注册表已清。运行注册表才是本进程活轮权威，own-pid
    残迹不得把后续普通提交挡成「仍在运行」等 reconcile 清扫。
    """

    session_id = "session-live"
    store = _prepare_hot_restart_submit_env(tmp_path, monkeypatch, session_id)
    try:
        first = submit.submit_session_message_lightweight(
            session_id,
            "first turn",
            mental_model_enabled=False,
        )
        assert first["accepted"] is True
        snapshots = store.load_run_index("chat_turn").get("activeRunIds") or []
        assert snapshots, "admission should have persisted an active work-run snapshot"
        # Simulate the crashed-turn-thread state: registry cleared, own-pid
        # running snapshot still on disk.
        _reset_seeded_session_runtime(session_id)
        second = submit.submit_session_message_lightweight(
            session_id,
            "second turn",
            mental_model_enabled=False,
        )
        assert second["accepted"] is True
    finally:
        _reset_seeded_session_runtime(session_id)


def test_raw_submit_rejects_live_foreign_work_run_snapshot(tmp_path: Path, monkeypatch) -> None:
    """活异进程 writer 的 running 快照对普通提交仍按 busy 拒绝（防脑裂）。"""

    session_id = "session-live"
    store = _prepare_hot_restart_submit_env(tmp_path, monkeypatch, session_id)
    child = _spawn_hidden_child("import time; time.sleep(30)")
    try:
        _seed_foreign_owner_work_run(
            store,
            session_id=session_id,
            turn_id="turn-live-owner-raw",
            owner_pid=child.pid,
            owner_create_time=psutil.Process(child.pid).create_time(),
        )
        with pytest.raises(session_service.SessionBusyError):
            submit.submit_session_message_lightweight(
                session_id,
                "普通消息",
                mental_model_enabled=False,
            )
    finally:
        child.kill()
        child.wait(timeout=15)
        _reset_seeded_session_runtime(session_id)


def test_submit_recovers_after_corrupt_chat_turn_index_self_heal(tmp_path: Path, monkeypatch) -> None:
    """chat_turn 索引损坏时先自愈再判活：提交照常放行，不楔死在项目级 busy。

    回归 10-25 预存红：闸门层裸解析 index.json，形状异常即 suspicious →
    busy 挡住一切新 turn → 无 persist_snapshot 重建索引 → 死锁到手工修
    文件。store 的自愈读（隔离损坏文件 + 有界归一）才是唯一权威。
    """

    session_id = "session-live"
    store = _prepare_hot_restart_submit_env(tmp_path, monkeypatch, session_id)
    index_path = store.index_path("chat_turn")
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text('{"activeRunIds": [not valid json', encoding="utf-8")
    try:
        result = submit.submit_session_message_lightweight(
            session_id,
            "after corrupt index",
            mental_model_enabled=False,
        )
        assert result["accepted"] is True
        # The damaged index was quarantined and the admission submit rebuilt a
        # fresh readable index through the normal persist path.
        assert list(index_path.parent.glob("index.json.corrupt-*"))
        assert store.load_active_run_ids("chat_turn")
    finally:
        _reset_seeded_session_runtime(session_id)


def test_submit_reports_recovery_path_when_work_run_index_self_heal_fails(tmp_path: Path, monkeypatch) -> None:
    """自愈读本身失败时按保守 busy 拒绝，且文案可区分并指引恢复路径。

    防脑裂内核保留：读不出归属时不放行；出口是可辨识的错误文案，不再把
    「索引读不出」伪装成「仍有轮在跑」让用户原地等待。
    """

    from core.runtime_manager.work_run_store import WorkRunStore

    session_id = "session-live"
    store = _prepare_hot_restart_submit_env(tmp_path, monkeypatch, session_id)
    original_reader = WorkRunStore.load_active_run_ids

    def broken_self_heal(self, run_kind):
        if run_kind == "chat_turn":
            raise TimeoutError("work-run index lock budget exhausted")
        return original_reader(self, run_kind)

    monkeypatch.setattr(WorkRunStore, "load_active_run_ids", broken_self_heal)
    try:
        with pytest.raises(session_service.SessionBusyError) as exc_info:
            submit.submit_session_message_lightweight(
                session_id,
                "during unreadable index",
                mental_model_enabled=False,
            )
        message = str(exc_info.value)
        assert "索引" in message or "index" in message.lower()
        assert "index.json.lock" in message or "恢复" in message or "inspect" in message.lower()
        # Distinguishable from the plain live-turn busy loop.
        assert "仍在运行" not in message and "still running" not in message.lower()
    finally:
        _reset_seeded_session_runtime(session_id)


def test_parallel_session_submits_do_not_serialize_on_ledger_io(tmp_path: Path, monkeypatch) -> None:
    from core.web.services import agent_directory_service

    session_ids = ["session-a", "session-b", "session-c"]
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, session_ids)

    barrier = threading.Barrier(len(session_ids))
    held_during_ledger: list[bool] = []
    accepted_timings: list[dict] = []
    results: dict[str, object] = {}
    errors: list[BaseException] = []

    def slow_reconcile(session_id, **kwargs):
        held_during_ledger.append(_chat_state_lock_held())
        barrier.wait(timeout=2)
        time.sleep(0.15)

    def capture_accepted(context, timing_fields):
        accepted_timings.append(dict(timing_fields))

    monkeypatch.setattr(session_service, "_reconcile_stale_session_ledger", slow_reconcile)
    monkeypatch.setattr(session_service, "_session_ledger_visible_messages", lambda session_id, **kwargs: [])
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: None)
    monkeypatch.setattr(session_service, "_record_session_turn_accepted_event", capture_accepted)

    def submit_one(session_id: str) -> None:
        try:
            results[session_id] = submit.submit_session_message_lightweight(
                session_id,
                f"parallel {session_id}",
                mental_model_enabled=False,
            )
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=submit_one, args=(session_id,), daemon=True)
        for session_id in session_ids
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    try:
        assert errors == []
        assert all(thread.is_alive() is False for thread in threads)
        assert all(isinstance(results.get(session_id), dict) and results[session_id]["accepted"] for session_id in session_ids)
        # Reaching the shared barrier means the 150ms ledger sleeps overlapped.
        # Holding _CHAT_STATE_LOCK across that I/O would deadlock the barrier.
        assert held_during_ledger == [False, False, False]
        assert len(accepted_timings) == 3
        assert all(int(item.get("chatStateLockWaitMs") or 0) == 0 for item in accepted_timings)
        remaining_ids = {
            str(item.get("conversation_id") or "")
            for item in session_service.load_chat_state(tmp_path).get("conversations") or []
            if isinstance(item, dict)
        }
        assert remaining_ids == set(session_ids)
    finally:
        for session_id in session_ids:
            _reset_seeded_session_runtime(session_id)


def test_submit_uses_session_row_io_and_keeps_siblings(tmp_path: Path, monkeypatch) -> None:
    from core.web.services import agent_directory_service

    session_ids = ["session-a", "session-b"]
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, session_ids)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: None)

    document_loads: list[str] = []
    document_saves: list[int] = []
    original_load = session_service.load_chat_state
    original_save = session_service.save_chat_state

    def spy_load(project_root):
        document_loads.append("load")
        return original_load(project_root)

    def spy_save(project_root, state, **kwargs):
        conversations = state.get("conversations") if isinstance(state, dict) else []
        document_saves.append(len(conversations) if isinstance(conversations, list) else -1)
        return original_save(project_root, state, **kwargs)

    monkeypatch.setattr(session_service, "load_chat_state", spy_load)
    monkeypatch.setattr(session_service, "save_chat_state", spy_save)
    before_b = session_service.load_session_chat_state(tmp_path, "session-b")

    try:
        result = submit.submit_session_message_lightweight(
            "session-a",
            "row io",
            mental_model_enabled=False,
        )
        after_b = session_service.load_session_chat_state(tmp_path, "session-b")
        after_a = session_service.load_session_chat_state(tmp_path, "session-a")
        assert result["accepted"] is True
        assert document_loads == []
        assert document_saves == []
        assert after_b["title"] == before_b["title"]
        assert after_b["updated_at"] == before_b["updated_at"]
        assert after_a["last_turn_status"] == "running"
    finally:
        for session_id in session_ids:
            _reset_seeded_session_runtime(session_id)


def test_get_session_detail_does_not_assemble_full_document(tmp_path: Path, monkeypatch) -> None:
    from core.web.services import agent_directory_service

    session_ids = ["session-a", "session-b"]
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, session_ids)

    document_loads: list[str] = []
    original_load = session_service.load_chat_state

    def spy_load(project_root):
        document_loads.append("load")
        return original_load(project_root)

    monkeypatch.setattr(session_service, "load_chat_state", spy_load)
    try:
        detail = session_service.get_session_detail(
            "session-a",
            message_limit=0,
            transcript_scope="none",
            include_secondary=False,
        )
        assert detail is not None
        assert str(detail.get("id") or detail.get("sessionId") or "") == "session-a"
        assert document_loads == []
        sibling = session_service.load_session_chat_state(tmp_path, "session-b")
        assert sibling is not None
        assert sibling["title"] == "session-b"
    finally:
        for session_id in session_ids:
            _reset_seeded_session_runtime(session_id)


def test_submit_records_persist_segment_timing(tmp_path: Path, monkeypatch) -> None:
    session_id = "session-persist-timing"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_chat_state(tmp_path)
    _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    scheduled_contexts: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)),
    )
    monkeypatch.setattr(
        session_service,
        "_session_context_limit_payload",
        lambda conversation: {"limit": 128000},
    )
    persisted_work_runs: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_persist_chat_turn_work_run",
        lambda **kwargs: persisted_work_runs.append(kwargs),
    )
    accepted_timings: list[dict] = []

    def capture_accepted(context, timing_fields):
        accepted_timings.append(dict(timing_fields))

    monkeypatch.setattr(session_service, "_record_session_turn_accepted_event", capture_accepted)

    try:
        result = submit.submit_session_message_lightweight(
            session_id,
            "persist timing",
            mental_model_enabled=False,
        )
        assert result["accepted"] is True
    finally:
        _reset_seeded_session_runtime(session_id)

    assert len(accepted_timings) == 1
    timings = accepted_timings[0]
    for key in (
        "chatStateLockWaitMs",
        "persistResolveMs",
        "persistMessageBuildMs",
        "chatStateSaveMs",
        "setSessionRunningMs",
        "workRunPersistMs",
        "chatStateLockedMs",
    ):
        assert key in timings, key
        assert isinstance(timings[key], int), key
        assert timings[key] >= 0, key
    # The resolve segment is the first slice of the locked window, so the total
    # must never be smaller than it.
    assert timings["chatStateLockedMs"] >= timings["persistResolveMs"]
    assert len(persisted_work_runs) == 1
    assert persisted_work_runs[0]["session_id"] == session_id


def test_submit_acceptance_window_failure_settles_running_turn(tmp_path: Path, monkeypatch) -> None:
    """A journal failure after running is set must settle the turn, not wedge it.

    Regression guard for the acceptance window between ``_set_session_running``
    and ``_schedule_session_turn``: the failure has to run the same settlement
    sequence as a schedule failure (work run failed -> turn failure persisted
    while still current -> running cleared -> turn control cleared -> snapshot
    published) and re-raise the original error.
    """

    from core.web.services import agent_directory_service

    session_id = "session-admission-window-failure"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])

    def raise_journal_lock_timeout(**kwargs):
        raise TimeoutError("journal file lock timed out")

    monkeypatch.setattr(submit, "_append_initial_session_journal_markers", raise_journal_lock_timeout)
    work_run_calls: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_persist_chat_turn_work_run",
        lambda **kwargs: work_run_calls.append(dict(kwargs)),
    )
    published_sessions: list[str] = []
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda target: published_sessions.append(target),
    )
    scene_events: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda component, phase, event_code, **kwargs: scene_events.append(
            {"component": component, "phase": phase, "event_code": event_code, **kwargs}
        ),
    )

    try:
        with pytest.raises(TimeoutError):
            submit.submit_session_message_lightweight(
                session_id,
                "admission window failure",
                mental_model_enabled=False,
            )

        failed_calls = [call for call in work_run_calls if str(call.get("status")) == "failed"]
        assert failed_calls, "expected the turn work run to be settled as failed"
        handler_call = next(
            call for call in failed_calls if call.get("user_message") == "admission window failure"
        )
        assert str(handler_call.get("summary", "")).startswith("TimeoutError:")
        assert handler_call.get("turn_id")
        assert session_service._is_session_running(session_id) is False
        assert session_service._get_session_turn_control(session_id) is None
        assert published_sessions == [session_id]
        admission_failure_events = [
            event for event in scene_events if event["event_code"] == "conversation.submit.admission_window_failed"
        ]
        assert len(admission_failure_events) == 1
        assert admission_failure_events[0]["fields"]["failedStage"] == "initial_journal_markers"
        assert admission_failure_events[0]["fields"]["errorType"] == "TimeoutError"
    finally:
        _reset_seeded_session_runtime(session_id)


@pytest.mark.parametrize("failed_stage", ["initial_journal", "schedule"])
def test_failed_submit_preserves_controller_of_turn_admitted_by_drain(
    tmp_path: Path, monkeypatch, failed_stage: str,
) -> None:
    from core.web.services import agent_directory_service

    session_id = "session-settlement-drain"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])
    submission_error = RuntimeError("first submission failed")

    def fail(*args, **kwargs):
        raise submission_error

    if failed_stage == "initial_journal":
        monkeypatch.setattr(submit, "_append_initial_session_journal_markers", fail)
    else:
        monkeypatch.setattr(session_service, "_schedule_session_turn", fail)
    successor = None

    def run_drain_inline(target):
        nonlocal successor
        successor = session_service._create_session_turn_control(target, turn_id="drained-successor")
        session_service._set_session_running(target, True, turn_id=successor.turn_id)

    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", run_drain_inline)

    try:
        with pytest.raises(RuntimeError) as caught:
            submit.submit_session_message_lightweight(session_id, "fails before the worker")

        assert caught.value is submission_error
        assert successor is not None
        assert session_service._is_session_running(session_id)
        assert session_service._get_session_turn_control(session_id) is successor
    finally:
        _reset_seeded_session_runtime(session_id)


@pytest.mark.parametrize("failed_step", ["work_run", "terminal"])
def test_submit_schedule_failure_survives_failure_persist_error(
    tmp_path: Path, monkeypatch, failed_step: str,
) -> None:
    from core.web.services import agent_directory_service

    session_id = "session-schedule-settlement"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])
    submission_error = RuntimeError("scheduler unavailable")
    scheduled_contexts = []
    work_runs = []
    terminals = []
    snapshots = []

    def schedule(context):
        scheduled_contexts.append(context)
        if len(scheduled_contexts) == 1:
            raise submission_error

    def persist_work_run(**kwargs):
        work_runs.append(kwargs)
        if failed_step == "work_run" and kwargs["status"] == "failed":
            raise OSError("work run unavailable")

    def persist_terminal(target, context, exc):
        terminals.append((target, context, exc, session_service._get_session_turn_control(target)))
        if failed_step == "terminal":
            raise OSError("journal unavailable")

    monkeypatch.setattr(session_service, "_schedule_session_turn", schedule)
    monkeypatch.setattr(session_service, "_persist_chat_turn_work_run", persist_work_run)
    monkeypatch.setattr(session_service, "_persist_session_turn_failure", persist_terminal)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", snapshots.append)

    try:
        with pytest.raises(RuntimeError) as caught:
            submit.submit_session_message_lightweight(session_id, "fails to schedule")

        assert caught.value is submission_error
        context = scheduled_contexts[0]
        assert [row["status"] for row in work_runs] == ["running", "failed"]
        assert terminals == [(session_id, context, submission_error, context["turn_control"])]
        assert session_service._get_session_turn_control(session_id) is None
        assert not session_service._is_session_running(session_id)
        assert snapshots == [session_id]
        assert submit.submit_session_message_lightweight(session_id, "fresh submission")["accepted"]
        assert len(scheduled_contexts) == 2
    finally:
        _reset_seeded_session_runtime(session_id)


def test_direct_user_submit_resumes_stop_hold_only_on_new_admission(tmp_path: Path, monkeypatch) -> None:
    from core.web.services import agent_directory_service
    from core.web.services.session import queued_turns

    session_id = "session-stop-hold-direct-submit"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])
    scheduled = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", scheduled.append)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda target: None)

    try:
        args = (session_id, "first user message")
        first = submit.submit_session_message_lightweight(
            *args, client_submission_id="same-id", _resume_queue_after_stop=True,
        )
        session_service._set_session_running(session_id, False, turn_id=first["turnId"])
        queued_turns.set_session_queue_hold(session_id, turn_id=first["turnId"])
        replay = submit.submit_session_message_lightweight(
            *args, client_submission_id="same-id", _resume_queue_after_stop=True,
        )
        assert replay["turnId"] == first["turnId"]
        assert queued_turns.session_queue_hold_active(session_id)
        assert len(scheduled) == 1

        with pytest.raises(session_service.SessionValidationError):
            submit.submit_session_message_lightweight(
                session_id, "", client_submission_id="empty-id", _resume_queue_after_stop=True,
            )
        assert queued_turns.session_queue_hold_active(session_id)

        machine = submit.submit_session_message(
            session_id, "machine notification", message_source="agent_inbox",
            lightweight_response=True, _resume_queue_after_stop=True,
        )
        assert queued_turns.session_queue_hold_active(session_id)
        session_service._set_session_running(session_id, False, turn_id=machine["turnId"])

        automation = submit.submit_session_message_lightweight(session_id, "automated raw submit")
        assert queued_turns.session_queue_hold_active(session_id)
        session_service._set_session_running(session_id, False, turn_id=automation["turnId"])

        resumed = submit.submit_session_message_lightweight(
            session_id, "继续", client_submission_id="resume-id", _resume_queue_after_stop=True,
        )
        assert resumed["accepted"] is True
        assert len(scheduled) == 4
        assert not queued_turns.session_queue_hold_active(session_id)
    finally:
        _reset_seeded_session_runtime(session_id)


@pytest.mark.parametrize("journal_failure", [False, True])
def test_direct_user_submit_does_not_clear_hold_before_journal_or_clear_a_new_stop(
    tmp_path: Path, monkeypatch, journal_failure: bool,
) -> None:
    from core.web.services import agent_directory_service
    from core.web.services.session import queued_turns

    session_id = "session-admission-hold-race"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])
    queued_turns.set_session_queue_hold(session_id, turn_id="prior-turn")
    append_markers = submit._append_initial_session_journal_markers

    def append_and_stop(**kwargs):
        if journal_failure:
            raise OSError("journal unavailable")
        receipt = append_markers(**kwargs)
        queued_turns.set_session_queue_hold(session_id, turn_id=kwargs["turn_id"])
        return receipt

    monkeypatch.setattr(submit, "_append_initial_session_journal_markers", append_and_stop)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda target: None)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: None)

    try:
        if journal_failure:
            with pytest.raises(OSError, match="journal unavailable"):
                submit.submit_session_message_lightweight(session_id, "新的消息", _resume_queue_after_stop=True)
            held_turn_id = "prior-turn"
        else:
            receipt = submit.submit_session_message_lightweight(session_id, "新的消息", _resume_queue_after_stop=True)
            held_turn_id = receipt["turnId"]

        state = session_service.load_session_chat_state(tmp_path, session_id)
        assert queued_turns.session_queue_hold_marker(state)["turnId"] == held_turn_id
    finally:
        _reset_seeded_session_runtime(session_id)


def test_submit_waits_for_index_sync_and_retries_a_failed_flush(tmp_path: Path, monkeypatch) -> None:
    session_id = "session-durable-submit"
    store = _prepare_hot_restart_submit_env(tmp_path, monkeypatch, session_id)
    scheduled = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: scheduled.append(context))
    syncing, release = threading.Event(), threading.Event()
    sync = os.fsync

    def block_first_index(fd):
        if not syncing.is_set():
            info = os.fstat(fd)
            for pending in store.kind_dir("chat_turn").glob(".index.json.*.tmp"):
                if os.path.samestat(info, pending.stat()):
                    syncing.set()
                    assert release.wait(5)
                    raise OSError("index flush failed")
        sync(fd)

    monkeypatch.setattr(os, "fsync", block_first_index)

    def send():
        return submit.submit_session_message_lightweight(
            session_id, "durable submit", client_submission_id="retry-sync", mental_model_enabled=False,
        )

    try:
        with ThreadPoolExecutor(1) as pool:
            response = pool.submit(send)
            try:
                assert syncing.wait(5)
                assert not response.done()
                assert not store.index_path("chat_turn").exists()
                assert not scheduled
            finally:
                release.set()
            with pytest.raises(OSError, match="index flush failed"):
                response.result(timeout=10)
        assert not scheduled
        assert not session_service._is_session_running(session_id)
        receipt = send()
        assert receipt["accepted"] and len(scheduled) == 1
        assert store.load_active_run_ids("chat_turn") == [receipt["turnId"]]
        messages = [e for e in load_conversation_events(tmp_path, session_id)
                    if e.event_type == EVENT_USER_MESSAGE and e.correlation_id == "retry-sync"]
        assert [e.turn_id for e in messages] == [receipt["turnId"]]
    finally:
        _reset_seeded_session_runtime(session_id)


def test_running_work_run_persist_failure_settles_and_allows_same_session_retry(
    tmp_path: Path, monkeypatch,
) -> None:
    """A failed running snapshot write must release admission state for retry."""

    from core.web.services import agent_directory_service

    session_id = "session-running-work-run-persist-failure"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])

    fail_first_running_snapshot = True
    work_run_calls: list[dict] = []

    def persist_work_run(**kwargs):
        nonlocal fail_first_running_snapshot
        if kwargs.get("status") == "running" and fail_first_running_snapshot:
            fail_first_running_snapshot = False
            raise OSError("work-run snapshot lock path is unavailable")
        work_run_calls.append(dict(kwargs))

    monkeypatch.setattr(session_service, "_persist_chat_turn_work_run", persist_work_run)
    scheduled_turns: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_turns.append(dict(context)),
    )
    monkeypatch.setattr(
        session_service,
        "_submit_session_cycle_message_projection",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        session_service,
        "_enqueue_direct_session_submit_kernel_trace",
        lambda **kwargs: None,
    )
    scene_events: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda component, phase, event_code, **kwargs: scene_events.append(
            {"component": component, "phase": phase, "event_code": event_code, **kwargs}
        ),
    )

    try:
        with pytest.raises(OSError, match="work-run snapshot lock path is unavailable"):
            submit.submit_session_message_lightweight(
                session_id,
                "first submit hits snapshot failure",
                mental_model_enabled=False,
            )

        assert session_service._is_session_running(session_id) is False
        assert session_service._get_session_turn_control(session_id) is None
        with session_service._RUNNING_SESSIONS_LOCK:
            assert session_id not in session_service._SESSION_ACTIVE_TURN_IDS
            assert session_id not in session_service._SESSION_ACTIVE_TURN_LEASES
        failed_calls = [call for call in work_run_calls if call.get("status") == "failed"]
        assert failed_calls, "expected the admitted turn work run to be settled as failed"
        assert failed_calls[0]["session_id"] == session_id
        assert failed_calls[0]["leases"]
        assert scheduled_turns == [], "the failed admission must not reach the worker scheduler"
        failure_events = [
            event for event in scene_events if event["event_code"] == "conversation.submit.admission_window_failed"
        ]
        assert len(failure_events) == 1
        assert failure_events[0]["fields"]["failedStage"] == "work_run_running"
        assert failure_events[0]["fields"]["errorType"] == "OSError"

        retry = submit.submit_session_message_lightweight(
            session_id,
            "retry after snapshot failure",
            mental_model_enabled=False,
        )
        assert retry["accepted"] is True
        assert [context["user_message"] for context in scheduled_turns] == ["retry after snapshot failure"]
        running_retry_calls = [call for call in work_run_calls if call.get("status") == "running"]
        assert len(running_retry_calls) == 1
    finally:
        _reset_seeded_session_runtime(session_id)


def test_submit_acceptance_window_failure_survives_settlement_step_errors(tmp_path: Path, monkeypatch) -> None:
    """A settlement step that raises must not mask the original submission error."""

    from core.web.services import agent_directory_service

    session_id = "session-admission-settle-failure"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])

    def raise_journal_lock_timeout(**kwargs):
        raise TimeoutError("journal file lock timed out")

    monkeypatch.setattr(submit, "_append_initial_session_journal_markers", raise_journal_lock_timeout)

    def raise_still_locked(**kwargs):
        if str(kwargs.get("status")) != "failed":
            return
        raise TimeoutError("journal still locked")

    # The failed-status settlement persist itself fails; the remaining steps
    # must still clear running/turn control and the original error must win.
    monkeypatch.setattr(session_service, "_persist_chat_turn_work_run", raise_still_locked)
    settle_step_events: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda component, phase, event_code, **kwargs: settle_step_events.append(
            {"component": component, "phase": phase, "event_code": event_code, **kwargs}
        ),
    )

    try:
        with pytest.raises(TimeoutError, match="journal file lock timed out"):
            submit.submit_session_message_lightweight(
                session_id,
                "settlement step failure",
                mental_model_enabled=False,
            )

        assert session_service._is_session_running(session_id) is False
        assert session_service._get_session_turn_control(session_id) is None
        settle_step_failures = [
            event
            for event in settle_step_events
            if event["event_code"] == "conversation.submit.admission_settle_step_failed"
        ]
        assert settle_step_failures, "expected the failing settlement step to be reported"
        assert settle_step_failures[0]["fields"]["settlementStep"] == "persist_work_run_failed"
    finally:
        _reset_seeded_session_runtime(session_id)


def test_steer_guidance_after_turn_terminal_is_queued(tmp_path: Path, monkeypatch) -> None:
    """A guide that loses the terminal race is queued, not dropped."""

    from core.chat.conversation_ledger import EVENT_TURN_COMPLETED, EVENT_TURN_STEER
    from core.chat.turn_journal import model_visible_messages_from_events

    session_id = "session-guidance-late"
    turn_id = "turn-already-settled"
    guidance = "focus on the failing test"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _session_id: None)
    _seed_submittable_sessions(tmp_path, [session_id])
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        visible_in_model=False,
    )
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_COMPLETED,
        status="completed",
        visible_in_model=False,
    )

    class _SettledTurnControl:
        turn_id = "turn-already-settled"

        def snapshot(self) -> dict:
            return {
                "turnId": turn_id,
                "releasedToUser": False,
                "stopRequested": False,
                "stopRequestedAt": "",
                "stopReason": "",
            }

    monkeypatch.setattr(
        session_service,
        "_get_session_turn_control",
        lambda _session_id: _SettledTurnControl(),
    )
    monkeypatch.setattr(session_service, "_is_session_running", lambda _session_id: False)

    detail = submit.submit_session_guidance(session_id, guidance, mode="safe")

    assert str(detail.get("id") or detail.get("sessionId") or "") == session_id
    events = load_conversation_events(tmp_path, session_id)
    steer_events = [event for event in events if event.event_type == EVENT_TURN_STEER]
    assert [event.payload.get("disposition") for event in steer_events] == [
        "admitted",
        "delivery_changed",
    ]
    assert steer_events[0].payload["delivery"] == "guide"
    assert steer_events[1].payload["delivery"] == "queue"
    assert steer_events[1].payload["fromDelivery"] == "guide"
    assert steer_events[0].payload["steerId"] == steer_events[1].payload["steerId"]
    assert all(event.visible_in_model is False for event in steer_events)
    assert not [
        event
        for event in events
        if event.event_type == EVENT_USER_MESSAGE and event.payload.get("content") == guidance
    ]
    queued = session_service.list_session_queued_turns(session_id)
    assert [row["id"] for row in queued] == [steer_events[0].payload["steerId"]]
    assert queued[0]["content"] == guidance
    visible = model_visible_messages_from_events(events)
    assert guidance not in [str(item.get("content") or "") for item in visible]



def test_resubmit_acceptance_window_failure_settles_running_turn(tmp_path: Path, monkeypatch) -> None:
    """A journal failure after running is set must settle the resubmit turn.

    Regression guard for the shared edit/regenerate acceptance window between
    ``_set_session_running`` and ``_schedule_session_turn``: a failure there
    (here: the user message journal append) has to run the same settlement
    sequence as a schedule failure (work run failed -> turn failure persisted
    while still current -> running cleared -> turn control cleared -> snapshot
    published) and re-raise the original error.
    """

    from core.web.services import agent_directory_service

    session_id = "session-resubmit-window-failure"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])

    original_append = session_service._append_session_conversation_event

    def raise_journal_lock_timeout(*args, **kwargs):
        if str(kwargs.get("source") or "") == "regenerate_session_message":
            raise TimeoutError("journal file lock timed out")
        return original_append(*args, **kwargs)

    monkeypatch.setattr(session_service, "_append_session_conversation_event", raise_journal_lock_timeout)
    work_run_calls: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_persist_chat_turn_work_run",
        lambda **kwargs: work_run_calls.append(dict(kwargs)),
    )
    turn_failure_calls: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_persist_session_turn_failure",
        lambda target, context, exc: turn_failure_calls.append(
            {"session_id": target, "context": dict(context), "exc": exc}
        ),
    )
    published_sessions: list[str] = []
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda target: published_sessions.append(target),
    )
    scene_events: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda component, phase, event_code, **kwargs: scene_events.append(
            {"component": component, "phase": phase, "event_code": event_code, **kwargs}
        ),
    )

    try:
        with pytest.raises(TimeoutError, match="journal file lock timed out"):
            submit.regenerate_session_message(
                session_id,
                f"{session_id}-message-1",
                mental_model_enabled=False,
            )

        failed_calls = [call for call in work_run_calls if str(call.get("status")) == "failed"]
        assert failed_calls, "expected the resubmit turn work run to be settled as failed"
        settle_call = failed_calls[-1]
        assert settle_call.get("session_id") == session_id
        assert settle_call.get("user_message") == "seed"
        assert str(settle_call.get("summary", "")).startswith("TimeoutError:")
        turn_id = str(settle_call.get("turn_id") or "")
        assert turn_id
        # The failure persist ran with the still-current turn identity.
        assert turn_failure_calls, "expected the turn failure to be persisted while still current"
        assert turn_failure_calls[-1]["session_id"] == session_id
        assert turn_failure_calls[-1]["context"] == {"turn_id": turn_id}
        assert isinstance(turn_failure_calls[-1]["exc"], TimeoutError)
        assert session_service._is_session_running(session_id) is False
        assert session_service._get_session_turn_control(session_id) is None
        assert published_sessions == [session_id]
        admission_failure_events = [
            event for event in scene_events if event["event_code"] == "conversation.submit.admission_window_failed"
        ]
        assert len(admission_failure_events) == 1
        assert admission_failure_events[0]["fields"]["failedStage"] == "user_message_journal"
        assert admission_failure_events[0]["fields"]["errorType"] == "TimeoutError"
        assert not [
            event
            for event in scene_events
            if event["event_code"] == "conversation.submit.admission_settle_step_failed"
        ], "expected a clean settlement with no step failures"
    finally:
        _reset_seeded_session_runtime(session_id)


def test_resubmit_acceptance_window_failure_survives_settlement_step_errors(tmp_path: Path, monkeypatch) -> None:
    """A settlement step that raises must not mask the original resubmit error."""

    from core.web.services import agent_directory_service

    session_id = "session-resubmit-settle-failure"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])

    original_append = session_service._append_session_conversation_event

    def raise_journal_lock_timeout(*args, **kwargs):
        if str(kwargs.get("source") or "") == "regenerate_session_message":
            raise TimeoutError("journal file lock timed out")
        return original_append(*args, **kwargs)

    monkeypatch.setattr(session_service, "_append_session_conversation_event", raise_journal_lock_timeout)

    def raise_still_locked(**kwargs):
        if str(kwargs.get("status")) != "failed":
            return
        raise TimeoutError("journal still locked")

    # The failed-status settlement persist itself fails; the remaining steps
    # must still clear running/turn control and the original error must win.
    monkeypatch.setattr(session_service, "_persist_chat_turn_work_run", raise_still_locked)
    settle_step_events: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda component, phase, event_code, **kwargs: settle_step_events.append(
            {"component": component, "phase": phase, "event_code": event_code, **kwargs}
        ),
    )

    try:
        with pytest.raises(TimeoutError, match="journal file lock timed out"):
            submit.regenerate_session_message(
                session_id,
                f"{session_id}-message-1",
                mental_model_enabled=False,
            )

        assert session_service._is_session_running(session_id) is False
        assert session_service._get_session_turn_control(session_id) is None
        settle_step_failures = [
            event
            for event in settle_step_events
            if event["event_code"] == "conversation.submit.admission_settle_step_failed"
        ]
        assert settle_step_failures, "expected the failing settlement step to be reported"
        assert settle_step_failures[0]["fields"]["settlementStep"] == "persist_work_run_failed"
        assert settle_step_failures[0]["fields"]["failedStage"] == "user_message_journal"
    finally:
        _reset_seeded_session_runtime(session_id)


def test_enqueue_busy_session_turn_response_and_events_carry_queue_facts(
    tmp_path: Path, monkeypatch
) -> None:
    """Defect-① observability: a busy-session queue acceptance must answer with
    queue facts and emit structured + projectable events instead of silently
    returning 200."""
    from core.web.services import agent_directory_service

    session_id = "session-busy-queue"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _seed_submittable_sessions(tmp_path, [session_id])
    monkeypatch.setattr(
        session_service, "_schedule_session_queued_turn_drain", lambda target: None
    )

    scene_events: list[dict] = []
    lifecycle_events: list[tuple[str, str, dict]] = []

    def capture_scene(component, phase, event_code, **kwargs):
        scene_events.append({"phase": phase, "eventCode": event_code, **kwargs})
        return {}

    def capture_lifecycle(target_session_id, phase, *, turn_id="", outcome="", fields=None, **kwargs):
        lifecycle_events.append((phase, turn_id, dict(fields or {})))

    monkeypatch.setattr(session_service, "record_runtime_scene_event", capture_scene)
    monkeypatch.setattr(
        session_service, "_record_session_turn_lifecycle_event", capture_lifecycle
    )

    session_service._create_session_turn_control(session_id, turn_id="turn-active")
    session_service._set_session_running(session_id, True, turn_id="turn-active")
    try:
        result = submit.submit_session_message_lightweight(
            session_id,
            "busy queue me",
            mental_model_enabled=False,
            client_submission_id="sub-busy-1",
            queue_if_busy=True,
        )
    finally:
        session_service._set_session_running(session_id, False, turn_id="turn-active")
        session_service._clear_session_turn_control(session_id, turn_id="turn-active")
        _reset_seeded_session_runtime(session_id)

    assert result["accepted"] is True
    assert result["status"] == "queued"
    assert result["queued"] is True
    assert result["queuedTurnId"]
    assert result["queuePosition"] == 1
    assert result["queuedAt"]
    assert result["queuedBehindTurnId"] == "turn-active"

    queued_scene_events = [event for event in scene_events if event["phase"] == "busy_turn_queued"]
    assert queued_scene_events, "expected the busy-queue acceptance to be scene-logged"
    assert queued_scene_events[0]["eventCode"] == "conversation.submit.busy_turn_queued"
    assert queued_scene_events[0]["outcome"] == "queued"
    assert queued_scene_events[0]["fields"]["queuePosition"] == 1
    assert queued_scene_events[0]["fields"]["queuedBehindTurnId"] == "turn-active"
    assert queued_scene_events[0]["fields"]["clientSubmissionId"] == "sub-busy-1"

    assert lifecycle_events, "expected a projectable lifecycle event for the queued turn"
    assert lifecycle_events[0][0] == "busy_turn_queued"
    assert lifecycle_events[0][1] == result["queuedTurnId"]
    assert lifecycle_events[0][2]["contentPreview"] == "busy queue me"


def test_normalize_turn_model_selection_validates_against_llm_options(monkeypatch) -> None:
    """Unknown model ids / unsupported efforts fail closed with clear copy."""

    monkeypatch.setattr(
        session_service,
        "_session_llm_model_choices",
        lambda: [
            {
                "modelId": "qwen3.6-plus",
                "modelRef": "dashscope_main/qwen3.6-plus",
                "providerId": "dashscope_main",
                "reasoningEffortValues": ["low", "high"],
            },
            {
                "modelId": "glm-5.3-flash",
                "modelRef": "autodl/GLM-5.3-flash",
                "providerId": "autodl",
                "reasoningEffortValues": [],
            },
        ],
    )

    assert submit._normalize_turn_model_selection(None, "zh") is None
    normalized = submit._normalize_turn_model_selection(
        {"modelId": "dashscope_main/qwen3.6-plus", "reasoningEffort": "HIGH"},
        "zh",
    )
    assert normalized == {
        "modelId": "qwen3.6-plus",
        "modelRef": "dashscope_main/qwen3.6-plus",
        "providerId": "dashscope_main",
        "reasoningEffort": "high",
    }
    # Bare modelId (library id) resolves to the same candidate.
    by_library_id = submit._normalize_turn_model_selection({"modelId": "glm-5.3-flash"}, "zh")
    assert by_library_id is not None
    assert by_library_id["modelRef"] == "autodl/GLM-5.3-flash"
    assert "reasoningEffort" not in by_library_id

    with pytest.raises(submit.SessionModelSelectionError):
        submit._normalize_turn_model_selection({"modelId": "missing/model-x"}, "zh")
    with pytest.raises(submit.SessionModelSelectionError):
        submit._normalize_turn_model_selection({"modelId": ""}, "zh")
    with pytest.raises(submit.SessionModelSelectionError):
        submit._normalize_turn_model_selection(
            {"modelId": "dashscope_main/qwen3.6-plus", "reasoningEffort": "ultra"},
            "zh",
        )


def test_submit_model_selection_flows_into_context_and_turn_metadata(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """The per-turn override reaches the worker context and the turn record."""

    session_id = "session-model-selection"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_chat_state(tmp_path)
    _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    monkeypatch.setattr(
        session_service,
        "_session_llm_model_choices",
        lambda: [
            {
                "modelId": "qwen3.6-plus",
                "modelRef": "dashscope_main/qwen3.6-plus",
                "providerId": "dashscope_main",
                "reasoningEffortValues": ["low", "high"],
            },
        ],
    )
    scheduled_contexts: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)),
    )

    try:
        result = submit.submit_session_message(
            session_id,
            "用另一个模型回答这一条",
            client_submission_id="submission-model-selection",
            model_selection={"modelId": "dashscope_main/qwen3.6-plus", "reasoningEffort": "high"},
            include_started_turn_id=True,
            lightweight_response=True,
        )

        assert result["accepted"] is True
        assert len(scheduled_contexts) == 1
        context = scheduled_contexts[0]
        assert context["model_selection"] == {
            "modelId": "qwen3.6-plus",
            "modelRef": "dashscope_main/qwen3.6-plus",
            "providerId": "dashscope_main",
            "reasoningEffort": "high",
        }
        assert context["message_metadata"]["modelSelection"] == context["model_selection"]

        events = session_service._load_session_conversation_events_cached(session_id)
        user_events = [
            event for event in events if event.event_type == session_service.EVENT_USER_MESSAGE
        ]
        assert user_events
        journaled = user_events[-1].payload.get("metadata") or {}
        assert journaled.get("modelSelection") == context["model_selection"]
    finally:
        _reset_seeded_session_runtime(session_id)


def test_submit_model_selection_rejects_unknown_model_before_turn_opens(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """An unknown override model fails with the dedicated 400-class error."""

    session_id = "session-model-selection-bad"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_chat_state(tmp_path)
    _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    monkeypatch.setattr(
        session_service,
        "_session_llm_model_choices",
        lambda: [],
    )
    scheduled_contexts: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)),
    )

    try:
        with pytest.raises(submit.SessionModelSelectionError):
            submit.submit_session_message(
                session_id,
                "这一条不该被受理",
                client_submission_id="submission-model-selection-bad",
                model_selection={"modelId": "missing/model-x"},
            )
        assert scheduled_contexts == []
        assert not session_service._is_session_running(session_id)
    finally:
        _reset_seeded_session_runtime(session_id)


def test_queued_turn_persists_and_drains_model_selection(tmp_path: Path, monkeypatch) -> None:
    """The override rides the queue row and reaches the drained submit."""

    session_id = "session-live"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_chat_state(tmp_path)
    _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    # Keep the drain deterministic: enqueue must not trigger the async drain
    # that would race the explicit drain below.
    monkeypatch.setattr(
        session_service,
        "_schedule_session_queued_turn_drain",
        lambda _session_id: None,
    )

    row = session_service.enqueue_session_queued_turn(
        session_id,
        content="排队换模型发送",
        attachments=[],
        references=[],
        mental_model_enabled=False,
        runtime_status_enabled=False,
        turn_mode="",
        write_intent=False,
        client_submission_id="submission-queue-model",
        model_selection={
            "modelId": "qwen3.6-plus",
            "modelRef": "dashscope_main/qwen3.6-plus",
            "providerId": "dashscope_main",
            "reasoningEffort": "high",
        },
    )
    assert row["modelSelection"]["modelRef"] == "dashscope_main/qwen3.6-plus"
    rows = session_service.list_session_queued_turns(session_id)
    assert rows[0]["modelSelection"]["reasoningEffort"] == "high"

    captured_kwargs: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "submit_session_message",
        lambda _session_id, content, **kwargs: captured_kwargs.append(dict(kwargs)) or {"accepted": True},
    )
    assert session_service._drain_session_queued_turns(session_id) is True
    assert len(captured_kwargs) == 1
    assert captured_kwargs[0]["model_selection"] == row["modelSelection"]
    assert session_service.list_session_queued_turns(session_id) == []
