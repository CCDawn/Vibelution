# -*- coding: utf-8 -*-
"""Submit-path journal scan sharing: cold load and first append parse once.

Coverage:
- a cold ``load_turn_events`` populates transition/terminal summaries for the
  parsed bytes, so the immediately following batched submit append performs no
  second full journal scan;
- shared-cache appends write the same journal events and recovery hint as the
  cold-scan baseline;
- external appends, same-size in-place edits, and watermark epoch changes
  invalidate the shared state and rebuild it from disk;
- concurrent loaders and batched writers stay consistent;
- the full cold submit path (reconcile load then acceptance scaffold append)
  triggers zero transition/terminal scans.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from core.chat import conversation_ledger as conversation_ledger_module
from core.chat import turn_journal
from core.chat.conversation_ledger import (
    EVENT_TURN_COMPLETED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    append_conversation_event,
    load_conversation_events,
)
from core.chat.turn_journal import (
    EVENT_ASSISTANT_MESSAGE,
    EVENT_TOOL_RESULT,
    TURN_STATE_OPEN,
    TurnJournalPostTerminalWriteError,
    append_turn_event,
    append_turn_events,
    load_turn_events,
    turn_journal_path,
)
from core.chat.turn_journal_hint import read_journal_hint
from core.infrastructure import developer_sandbox
from core.web.services import session_service
from core.web.services.session import journal_bridge, signals_format, submit


def _reset_journal_caches() -> None:
    turn_journal._TURN_EVENTS_PREFIX_CACHE.clear()
    turn_journal._TURN_TRANSITION_CACHE.clear()
    turn_journal._TERMINAL_SET_CACHE.clear()
    turn_journal._SEQUENCE_CACHE.clear()
    turn_journal._MKDIR_CACHE.clear()
    journal_bridge.invalidate_session_conversation_events_cache()
    conversation_ledger_module._CONVERSATION_EVENTS_DISK_CACHE.clear()
    signals_format._reset_session_ledger_visible_messages_cache()


@pytest.fixture(autouse=True)
def _isolate_journal_caches(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(
        developer_sandbox,
        "is_developer_mode_enabled",
        lambda *_args, **_kwargs: False,
    )
    _reset_journal_caches()
    yield
    _reset_journal_caches()


def _seed_prior_turn(project_root: Path, session_id: str) -> None:
    append_turn_event(
        project_root,
        session_id,
        "turn-old",
        EVENT_TURN_STARTED,
        status="running",
        timestamp="2026-12-18T00:00:01Z",
    )
    append_turn_event(
        project_root,
        session_id,
        "turn-old",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "older question"},
        timestamp="2026-12-18T00:00:02Z",
    )
    append_turn_event(
        project_root,
        session_id,
        "turn-old",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "older answer"},
        timestamp="2026-12-18T00:00:03Z",
    )
    append_turn_event(
        project_root,
        session_id,
        "turn-old",
        EVENT_TURN_COMPLETED,
        status="completed",
        timestamp="2026-12-18T00:00:04Z",
    )


def _new_turn_specs() -> list[dict]:
    return [
        {
            "event_type": EVENT_TURN_STARTED,
            "status": "running",
            "payload": {"agentId": "agent-a", "leases": ["readonly_chat"], "source": "raw"},
            "source": "submit_session_message",
            "visible_in_model": False,
            "correlation_id": "submission-a",
            "timestamp": "2026-12-18T00:01:01Z",
        },
        {
            "event_type": EVENT_USER_MESSAGE,
            "status": "recorded",
            "payload": {"content": "cold submit", "metadata": {"clientSubmissionId": "submission-a"}},
            "source": "submit_session_message",
            "correlation_id": "submission-a",
            "timestamp": "2026-12-18T00:01:02Z",
        },
    ]


def _spy_scans(monkeypatch):
    transition_scans: list[Path] = []
    terminal_scans: list[Path] = []
    parse_offsets: list[int] = []
    real_transition_scan = turn_journal._scan_turn_transition_summaries
    real_terminal_scan = turn_journal._scan_terminal_turn_ids
    real_parse = turn_journal._parse_journal_segment

    def counted_transition_scan(path):
        transition_scans.append(path)
        return real_transition_scan(path)

    def counted_terminal_scan(path):
        terminal_scans.append(path)
        return real_terminal_scan(path)

    def spy_parse(handle, *, start_offset):
        parse_offsets.append(int(start_offset))
        return real_parse(handle, start_offset=start_offset)

    monkeypatch.setattr(turn_journal, "_scan_turn_transition_summaries", counted_transition_scan)
    monkeypatch.setattr(turn_journal, "_scan_terminal_turn_ids", counted_terminal_scan)
    monkeypatch.setattr(turn_journal, "_parse_journal_segment", spy_parse)
    return transition_scans, terminal_scans, parse_offsets


def test_cold_load_then_batched_append_reuses_shared_summary_without_rescan(
    tmp_path, monkeypatch,
):
    session_id = "session-share"
    _seed_prior_turn(tmp_path, session_id)
    _reset_journal_caches()
    transition_scans, terminal_scans, parse_offsets = _spy_scans(monkeypatch)

    loaded = load_turn_events(tmp_path, session_id)
    assert [event.sequence for event in loaded] == [1, 2, 3, 4]
    assert parse_offsets == [0]
    assert transition_scans == []
    assert terminal_scans == []

    appended = append_turn_events(tmp_path, session_id, "turn-new", _new_turn_specs())

    # Only the cold load parsed the journal; the batched append reused it.
    assert transition_scans == []
    assert terminal_scans == []
    assert parse_offsets == [0]
    assert [event.event_type for event in appended] == [EVENT_TURN_STARTED, EVENT_USER_MESSAGE]
    assert [event.sequence for event in appended] == [5, 6]
    assert appended[-1].payload == {
        "content": "cold submit",
        "metadata": {"clientSubmissionId": "submission-a"},
    }

    path = turn_journal_path(tmp_path, session_id)
    hint = read_journal_hint(path)
    assert hint is not None
    assert hint["turnId"] == "turn-new"
    assert hint["turnState"] == TURN_STATE_OPEN
    assert hint["eventType"] == EVENT_TURN_STARTED
    assert hint["sequence"] == appended[0].sequence
    assert hint["journalSize"] == path.stat().st_size


def test_shared_summary_append_matches_cold_scan_baseline(tmp_path, monkeypatch):
    shared_session = "session-parity-aaaa"
    scan_session = "session-parity-bbbb"
    transition_scans, terminal_scans, _ = _spy_scans(monkeypatch)

    # Shared path: cold load primes the parsed-prefix summaries.
    _seed_prior_turn(tmp_path, shared_session)
    _reset_journal_caches()
    transition_scans.clear()
    terminal_scans.clear()
    assert len(load_turn_events(tmp_path, shared_session)) == 4
    shared_events = append_turn_events(tmp_path, shared_session, "turn-new", _new_turn_specs())
    assert transition_scans == []
    assert terminal_scans == []
    shared_hint = read_journal_hint(turn_journal_path(tmp_path, shared_session))

    # Baseline path in another journal: no load, so append scans cold.
    _seed_prior_turn(tmp_path, scan_session)
    _reset_journal_caches()
    transition_scans.clear()
    terminal_scans.clear()
    baseline_events = append_turn_events(tmp_path, scan_session, "turn-new", _new_turn_specs())
    assert len(transition_scans) == 1
    assert len(terminal_scans) == 1
    baseline_hint = read_journal_hint(turn_journal_path(tmp_path, scan_session))

    def normalize_events(events):
        return [
            {
                key: value
                for key, value in event.to_dict().items()
                if key not in {"eventId", "sessionId"}
            }
            for event in events
        ]

    assert normalize_events(shared_events) == normalize_events(baseline_events)
    assert shared_hint is not None and baseline_hint is not None
    for field in ("schemaVersion", "turnId", "turnState", "terminalType", "eventType", "sequence"):
        assert shared_hint[field] == baseline_hint[field]
    assert shared_hint["journalSize"] == baseline_hint["journalSize"]


def test_external_append_invalidates_shared_summary_and_keeps_guard(
    tmp_path, monkeypatch,
):
    session_id = "session-external"
    append_turn_event(
        tmp_path, session_id, "turn-old", EVENT_TURN_STARTED, status="running",
        timestamp="2026-12-18T00:00:01Z",
    )
    append_turn_event(
        tmp_path, session_id, "turn-old", EVENT_USER_MESSAGE, status="recorded",
        payload={"content": "question"}, timestamp="2026-12-18T00:00:02Z",
    )
    path = turn_journal_path(tmp_path, session_id)
    _reset_journal_caches()
    assert len(load_turn_events(tmp_path, session_id)) == 2
    transition_scans, terminal_scans, _ = _spy_scans(monkeypatch)

    # A foreign process appends a terminal event without touching our caches.
    foreign_event = {
        "schemaVersion": 2,
        "eventId": "turn-old-000003-deadbeef",
        "sessionId": session_id,
        "turnId": "turn-old",
        "sequence": 3,
        "eventType": EVENT_TURN_COMPLETED,
        "status": "completed",
        "timestamp": "2026-12-18T00:00:03Z",
        "source": "foreign_writer",
        "payload": {},
        "parentEventId": "",
        "visibleInModel": True,
        "projectionKind": "",
        "providerRole": "",
        "toolCallId": "",
        "correlationId": "",
        "sourceKind": "",
    }
    with path.open("ab") as handle:
        handle.write((json.dumps(foreign_event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        handle.flush()

    with pytest.raises(TurnJournalPostTerminalWriteError, match="terminal event"):
        append_turn_events(
            tmp_path,
            session_id,
            "turn-old",
            [{"event_type": EVENT_TOOL_RESULT, "status": "done", "payload": {}}],
        )
    # The foreign append changed the size signature, forcing a rebuild scan.
    assert len(terminal_scans) == 1

    # A fresh turn batch reuses the terminal set rebuilt by the rejected
    # attempt; only the still-missing transition summary needs one scan.
    transition_scans.clear()
    terminal_scans.clear()
    appended = append_turn_events(tmp_path, session_id, "turn-new", _new_turn_specs())
    assert [event.sequence for event in appended] == [4, 5]
    assert len(transition_scans) == 1
    assert terminal_scans == []


def test_same_size_in_place_edit_invalidates_shared_summary(tmp_path, monkeypatch):
    session_id = "session-inplace"
    append_turn_event(
        tmp_path, session_id, "turn-old", EVENT_TURN_STARTED, status="running",
        timestamp="2026-12-18T00:00:01Z",
    )
    append_turn_event(
        tmp_path, session_id, "turn-old", EVENT_TURN_COMPLETED, status="completed",
        timestamp="2026-12-18T00:00:02Z",
    )
    path = turn_journal_path(tmp_path, session_id)
    _reset_journal_caches()
    assert len(load_turn_events(tmp_path, session_id)) == 2
    assert len(turn_journal._TURN_EVENTS_PREFIX_CACHE[str(path)]["events"]) == 2
    transition_scans, terminal_scans, _ = _spy_scans(monkeypatch)

    # Rewrite the terminal line's turn id in place, keeping byte size identical.
    raw = path.read_bytes()
    tail_index = raw.rfind(b'"turnId":"turn-old"')
    assert tail_index >= 0
    edited = raw[:tail_index] + raw[tail_index:].replace(b'"turnId":"turn-old"', b'"turnId":"turn-new"', 1)
    assert len(edited) == len(raw)
    path.write_bytes(edited)
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))

    # The old turn is no longer terminal; the new turn is. A stale shared
    # summary would get both wrong.
    with pytest.raises(TurnJournalPostTerminalWriteError, match="terminal event"):
        append_turn_events(
            tmp_path,
            session_id,
            "turn-new",
            [{"event_type": EVENT_TOOL_RESULT, "status": "done", "payload": {}}],
        )
    assert len(terminal_scans) == 1
    appended = append_turn_events(
        tmp_path,
        session_id,
        "turn-old",
        [{"event_type": EVENT_USER_MESSAGE, "status": "recorded", "payload": {"content": "again"}}],
    )
    assert appended[0].turn_id == "turn-old"
    assert len(transition_scans) >= 1


def test_watermark_epoch_change_invalidates_shared_summary(tmp_path, monkeypatch):
    session_id = "session-watermark-share"
    _seed_prior_turn(tmp_path, session_id)
    path = turn_journal_path(tmp_path, session_id)
    _reset_journal_caches()
    assert len(load_turn_events(tmp_path, session_id)) == 4
    transition_scans, terminal_scans, _ = _spy_scans(monkeypatch)

    # Rewrite epoch moves without the journal bytes themselves changing.
    turn_journal._write_sequence_watermark(
        path,
        turn_journal._read_sequence_watermark(path) or 4,
        force_touch=True,
    )

    appended = append_turn_events(tmp_path, session_id, "turn-new", _new_turn_specs())
    assert [event.event_type for event in appended] == [EVENT_TURN_STARTED, EVENT_USER_MESSAGE]
    assert len(transition_scans) == 1
    assert len(terminal_scans) == 1


def test_rewrite_invalidates_shared_summary_and_rebuilds_terminal_state(
    tmp_path, monkeypatch,
):
    session_id = "session-rewrite-share"
    _seed_prior_turn(tmp_path, session_id)
    _reset_journal_caches()
    events = load_turn_events(tmp_path, session_id)
    transition_scans, terminal_scans, _ = _spy_scans(monkeypatch)

    # Drop the terminal event through the supported rewrite path.
    retained = [event for event in events if event.event_type != EVENT_TURN_COMPLETED]
    turn_journal.rewrite_turn_events(tmp_path, session_id, retained)

    appended = append_turn_events(
        tmp_path,
        session_id,
        "turn-old",
        [{"event_type": EVENT_TOOL_RESULT, "status": "done", "tool_call_id": "call-1", "payload": {}}],
    )
    assert appended[0].turn_id == "turn-old"
    assert len(transition_scans) == 1
    assert len(terminal_scans) == 1


def test_concurrent_loaders_and_batched_writers_stay_consistent(tmp_path):
    session_id = "session-concurrent-share"
    _seed_prior_turn(tmp_path, session_id)
    path = turn_journal_path(tmp_path, session_id)
    _reset_journal_caches()

    writer_count = 4
    reader_count = 2
    barrier = threading.Barrier(writer_count + reader_count)
    errors: list[BaseException] = []

    def writer(index: int) -> None:
        try:
            barrier.wait(timeout=10)
            turn_id = f"turn-shared-{index}"
            append_turn_events(
                tmp_path,
                session_id,
                turn_id,
                [
                    {
                        "event_type": EVENT_TURN_STARTED,
                        "status": "running",
                        "payload": {"index": index},
                        "visible_in_model": False,
                        "timestamp": f"2026-12-18T00:02:0{index}Z",
                    },
                    {
                        "event_type": EVENT_USER_MESSAGE,
                        "status": "recorded",
                        "payload": {"content": f"concurrent {index}"},
                        "timestamp": f"2026-12-18T00:02:1{index}Z",
                    },
                ],
            )
            load_turn_events(tmp_path, session_id)
        except BaseException as exc:  # noqa: BLE001 - surface every thread failure
            errors.append(exc)

    def reader() -> None:
        try:
            barrier.wait(timeout=10)
            for _ in range(5):
                loaded = load_turn_events(tmp_path, session_id)
                sequences = [event.sequence for event in loaded]
                assert len(sequences) == len(set(sequences))
        except BaseException as exc:  # noqa: BLE001 - surface every thread failure
            errors.append(exc)

    threads = [
        *[threading.Thread(target=writer, args=(index,), daemon=True) for index in range(writer_count)],
        *[threading.Thread(target=reader, daemon=True) for _ in range(reader_count)],
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert errors == []
    assert all(not thread.is_alive() for thread in threads)
    final_events = load_turn_events(tmp_path, session_id)
    assert len(final_events) == 4 + writer_count * 2
    assert len({event.sequence for event in final_events}) == len(final_events)
    for index in range(writer_count):
        turn_events = [event for event in final_events if event.turn_id == f"turn-shared-{index}"]
        assert [event.event_type for event in turn_events] == [EVENT_TURN_STARTED, EVENT_USER_MESSAGE]
    raw_lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(raw_lines) == len(final_events)


def _prepare_submit_session(tmp_path: Path, monkeypatch, session_id: str) -> None:
    from core.web.services import agent_directory_service
    from tests.helpers.web_chat_state import (
        _bind_seeded_submittable_agent,
        _seed_chat_state,
    )

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("VIBELUTION_SESSION_SQLITE_ADMISSION_ROOT", raising=False)
    _seed_chat_state(
        tmp_path,
        conversations=[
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
        ],
    )
    _bind_seeded_submittable_agent(tmp_path, session_id=session_id)
    # Give the journal a terminal-bearing history so both shared summaries
    # carry real turns, not just the seeded message rows.
    for index in range(4):
        turn_id = f"turn-history-{index}"
        append_conversation_event(
            tmp_path, session_id, turn_id, EVENT_TURN_STARTED,
            status="running", timestamp=f"2026-05-18T11:5{index}:00",
        )
        append_conversation_event(
            tmp_path, session_id, turn_id, EVENT_USER_MESSAGE,
            status="recorded", payload={"content": f"history {index}"},
            timestamp=f"2026-05-18T11:5{index}:01",
        )
        append_conversation_event(
            tmp_path, session_id, turn_id, EVENT_TURN_COMPLETED,
            status="completed", timestamp=f"2026-05-18T11:5{index}:02",
        )


def test_cold_submit_reuses_prefix_journal_summaries_without_full_rescan(
    tmp_path, monkeypatch,
):
    from tests.helpers.web_chat_state import _reset_seeded_session_runtime

    session_id = "session-live"
    _prepare_submit_session(tmp_path, monkeypatch, session_id)
    _reset_journal_caches()
    transition_scans, terminal_scans, parse_offsets = _spy_scans(monkeypatch)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: None)
    monkeypatch.setattr(
        session_service,
        "_submit_session_cycle_message_projection",
        lambda *args, **kwargs: None,
    )

    try:
        result = submit.submit_session_message_lightweight(
            session_id,
            "cold submit",
            mental_model_enabled=False,
        )

        assert result["accepted"] is True
        # Only the reconcile read parsed the journal; the acceptance scaffold
        # reused its summaries plus the terminal set instead of rescanning.
        assert transition_scans == []
        assert terminal_scans == []
        assert parse_offsets.count(0) == 1

        events = load_conversation_events(tmp_path, session_id)
        new_turn_events = [event for event in events if event.turn_id == result["turnId"]]
        assert [event.event_type for event in new_turn_events] == [
            EVENT_TURN_STARTED,
            EVENT_USER_MESSAGE,
        ]
        assert new_turn_events[-1].payload["content"] == "cold submit"

        path = turn_journal_path(tmp_path, session_id)
        hint = read_journal_hint(path)
        assert hint is not None
        assert hint["turnId"] == result["turnId"]
        assert hint["turnState"] == TURN_STATE_OPEN
        assert hint["eventType"] == EVENT_TURN_STARTED
        assert hint["journalSize"] == path.stat().st_size
    finally:
        _reset_seeded_session_runtime(session_id)
