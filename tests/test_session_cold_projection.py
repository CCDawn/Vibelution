"""Cold detail projection speed path: parity, compact stats, scoped timeline cache.

Covers:
- compact statistics turn items yield the same runtime metrics as full
  normalization (including tool/commentary/reasoning/canonical journal rows,
  coalesced assistant messages, compression markers, turn errors and side
  envelopes);
- the compact statistics path bypasses the full canonical turn-item builder
  and shared turn-item cache for canonical history;
- scoped window timeline results are cached by ledger signature + scoped turn
  set without writing into the shared full-projection snapshot;
- the content-complete active-slice fingerprint still distinguishes payload and
  metadata edits after the faster serialization.
"""

from __future__ import annotations

import pytest

from core.chat import conversation_ledger as conversation_ledger_module
from core.chat import turn_journal
from core.chat.conversation_ledger import (
    EVENT_ASSISTANT_MESSAGE,
    EVENT_TURN_COMPLETED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    append_conversation_event,
)
from core.chat.turn_journal import (
    EVENT_ASSISTANT_ITEM_COMMITTED,
    EVENT_TOOL_CALL_STARTED,
    EVENT_TOOL_RESULT,
    TurnJournalEvent,
)
from core.infrastructure import developer_sandbox
from core.web.services import session_service
from core.web.services.session import (
    journal_bridge,
    projection,
    signals_format,
    timeline as session_timeline,
    turn_steer,
)
from tests.test_agent_config_workspace_service import _use_tmp_project_root

SESSION_ID = "session-cold-projection"


def _reset_all_caches() -> None:
    projection._LEDGER_PROJECTION_CACHE.clear()
    projection._LEDGER_PROJECTION_SWR_DECISIONS.clear()
    projection._clear_turn_item_cache()
    projection._reset_assistant_turn_header_index_cache()
    session_timeline._reset_assistant_timeline_scoped_cache()
    journal_bridge.invalidate_session_conversation_events_cache()
    turn_journal._TURN_EVENTS_PREFIX_CACHE.clear()
    conversation_ledger_module._CONVERSATION_EVENTS_DISK_CACHE.clear()
    signals_format._reset_session_ledger_visible_messages_cache()


@pytest.fixture(autouse=True)
def _clean_cold_projection_caches(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(
        developer_sandbox,
        "is_developer_mode_enabled",
        lambda *_args, **_kwargs: False,
    )
    _reset_all_caches()
    yield
    _reset_all_caches()


def _append_canonical_turn(root, turn_number: int, *, session_id: str = SESSION_ID) -> None:
    turn_id = f"turn-{turn_number}"
    append_conversation_event(
        root, session_id, turn_id, EVENT_TURN_STARTED, status="running", payload={},
    )
    append_conversation_event(
        root, session_id, turn_id, EVENT_USER_MESSAGE, status="recorded",
        payload={"content": f"第 {turn_number} 轮问题"},
    )
    append_conversation_event(
        root, session_id, turn_id, EVENT_ASSISTANT_ITEM_COMMITTED, status="completed",
        payload={
            "kind": "reasoning",
            "itemId": f"reason-{turn_number}",
            "text": f"先思考第 {turn_number} 轮。",
        },
    )
    append_conversation_event(
        root, session_id, turn_id, EVENT_ASSISTANT_ITEM_COMMITTED, status="completed",
        payload={
            "kind": "retry",
            "itemId": f"retry-{turn_number}",
            "text": f"第 {turn_number} 轮重试说明。",
            "status": "completed",
        },
    )
    append_conversation_event(
        root, session_id, turn_id, EVENT_TOOL_CALL_STARTED, status="running",
        payload={"toolCall": {"callId": f"call-{turn_number}", "name": "rg"}},
    )
    append_conversation_event(
        root, session_id, turn_id, EVENT_ASSISTANT_ITEM_COMMITTED, status="ready",
        payload={
            "kind": "tool_call",
            "itemId": f"tool-{turn_number}",
            "callId": f"call-{turn_number}",
            "toolName": "rg",
            "input": '{"pattern":"needle"}',
            "status": "ready",
        },
    )
    append_conversation_event(
        root, session_id, turn_id, EVENT_TOOL_RESULT, status="done",
        payload={
            "toolCall": {
                "callId": f"call-{turn_number}",
                "status": "done",
                "summary": f"第 {turn_number} 轮工具结果",
            }
        },
    )
    append_conversation_event(
        root, session_id, turn_id, EVENT_ASSISTANT_ITEM_COMMITTED, status="completed",
        payload={
            "kind": "assistant_message",
            "itemId": f"answer-{turn_number}",
            "text": f"第 {turn_number} 轮完整回答。",
            "status": "completed",
        },
    )
    append_conversation_event(
        root, session_id, turn_id, EVENT_TURN_COMPLETED, status="completed", payload={},
    )


def _append_commentary_turn(root, turn_number: int, *, session_id: str = SESSION_ID) -> None:
    turn_id = f"commentary-{turn_number}"
    append_conversation_event(
        root, session_id, turn_id, EVENT_USER_MESSAGE, status="recorded",
        payload={"content": f"过程问题 {turn_number}"},
    )
    append_conversation_event(
        root, session_id, turn_id, EVENT_ASSISTANT_ITEM_COMMITTED, status="committed",
        payload={
            "kind": "commentary",
            "itemId": f"commentary-item-{turn_number}",
            "text": f"第 {turn_number} 段过程说明。",
        },
    )


def test_compact_statistics_matches_full_metrics_on_rich_history(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    for number in range(1, 4):
        _append_canonical_turn(tmp_path, number)
    monkeypatch.setattr(session_service, "_build_live_output_message", lambda _sid: None)
    monkeypatch.setattr(
        session_service, "_assistant_timeline_events_by_turn", lambda *_a, **_k: {}
    )
    raw = list(session_service._ledger_visible_messages_for_session(SESSION_ID))
    raw.extend(
        [
            {
                "role": "assistant",
                "content": "隐藏检查点",
                "turnId": "turn-checkpoint",
                "metadata": {"kind": "checkpoint", "turnId": "turn-checkpoint"},
            },
            {
                "role": "assistant",
                "content": "这一轮的完整回答更长，用来覆盖同轮合并。",
                "turnId": "turn-1",
                "metadata": {
                    "turnId": "turn-1",
                    "llmUsage": {
                        "source": "provider_usage",
                        "inputTokens": 9000,
                        "outputTokens": 300,
                        "cachedInputTokens": 6000,
                        "cacheUsageObserved": True,
                        "recordedAt": "2026-12-18T01:00:00Z",
                    },
                },
            },
            {
                "role": "assistant",
                "content": "",
                "turnId": "turn-2",
                "toolCalls": [
                    {
                        "id": "shell-bubble",
                        "name": "shell",
                        "status": "done",
                        "resultPreview": "bubble result",
                    }
                ],
                "metadata": {"kind": "tool_result", "turnId": "turn-2"},
            },
            {
                "role": "assistant",
                "content": "",
                "turnId": "turn-compress",
                "metadata": {
                    "kind": "context_compression_marker",
                    "status": "applied",
                    "title": "上下文已压缩",
                    "detail": "压缩后继续",
                    "eventId": "compress-1",
                    "turnId": "turn-compress",
                },
            },
            {
                "role": "assistant",
                "content": "失败原因说明",
                "turnId": "turn-error",
                "metadata": {
                    "kind": "turn_error",
                    "turnId": "turn-error",
                    "providerFailure": True,
                    "errorType": "provider_timeout",
                    "message": "provider timed out",
                },
            },
            {
                "role": "user",
                "content": "带附件的补充",
                "turnId": "turn-side",
                "attachments": [
                    {"kind": "image", "path": "workspace/a.png", "name": "a.png"}
                ],
                "metadata": {"turnId": "turn-side"},
            },
        ]
    )
    monkeypatch.setattr(
        session_service,
        "_ledger_visible_messages_for_session",
        lambda _sid, **_kwargs: raw,
    )
    monkeypatch.setattr(
        projection,
        "_session_compaction_tokens",
        lambda *_args: (0, ""),
    )

    baseline = session_service._normalize_messages(
        SESSION_ID,
        raw,
        transcript_scope="none",
        include_timeline=False,
        include_display_metadata=False,
    )
    _reset_all_caches()
    detail, window, stats = session_service._session_detail_messages_with_window(
        SESSION_ID,
        message_limit=4,
        transcript_scope="window",
    )
    conversation = {"id": SESSION_ID}
    assert len(stats) == len(baseline)
    assert len(stats) > len(detail)
    assert session_service._session_runtime_metrics(conversation, stats) == (
        session_service._session_runtime_metrics(conversation, baseline)
    )

    # Rebuild path (SWR bundle) must use the same compact statistics snapshot.
    _reset_all_caches()
    signature = session_service._session_conversation_events_signature(SESSION_ID)
    projection._rebuild_stat_messages_snapshot(SESSION_ID, raw, signature=signature)
    entry = projection._ledger_projection_cache_entry(SESSION_ID, signature)
    assert entry is not None
    rebuilt_stats = list(entry.get("stat_messages") or ())
    assert session_service._session_runtime_metrics(conversation, rebuilt_stats) == (
        session_service._session_runtime_metrics(conversation, baseline)
    )


def test_compact_statistics_bypasses_full_turn_item_builder_and_cache(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    for number in range(1, 4):
        _append_canonical_turn(tmp_path, number)
    raw = session_service._ledger_visible_messages_for_session(SESSION_ID)
    baseline = session_service._normalize_messages(
        SESSION_ID,
        raw,
        transcript_scope="none",
        include_timeline=False,
        include_display_metadata=False,
    )
    builder_calls: list[str] = []
    original_builder = session_service._build_session_turn_items_projection

    def counting_builder(*args, **kwargs):
        builder_calls.append(str(kwargs.get("turn_id") or ""))
        return original_builder(*args, **kwargs)

    monkeypatch.setattr(session_service, "_build_session_turn_items_projection", counting_builder)
    _reset_all_caches()
    stats = session_service._normalize_messages(
        SESSION_ID,
        raw,
        transcript_scope="none",
        include_timeline=False,
        include_display_metadata=False,
        statistics_only=True,
    )
    assert builder_calls == []
    assert projection._TURN_ITEM_CACHE == {}
    conversation = {"id": SESSION_ID}
    assert session_service._session_runtime_metrics(conversation, stats) == (
        session_service._session_runtime_metrics(conversation, baseline)
    )


def test_statistics_reuses_empty_turn_slice_for_plain_history(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    _append_canonical_turn(tmp_path, 1)
    for number in (2, 3):
        for event, status, payload in (
            (EVENT_TURN_STARTED, "running", {}),
            (EVENT_USER_MESSAGE, "recorded", {"content": "问题"}),
            (EVENT_ASSISTANT_MESSAGE, "completed", {"content": f"回答 {number}"}),
            (EVENT_TURN_COMPLETED, "completed", {}),
        ):
            append_conversation_event(
                tmp_path, SESSION_ID, f"turn-{number}", event, status=status, payload=payload,
            )
    raw = session_service._ledger_visible_messages_for_session(SESSION_ID)
    options = dict(transcript_scope="none", include_timeline=False, include_display_metadata=False)
    baseline = session_service._normalize_messages(SESSION_ID, raw, **options)
    _reset_all_caches()
    monkeypatch.setattr(
        projection._SessionJournalProjection, "for_turn",
        lambda *_: pytest.fail("Statistics re-read the shared turn cache"),
    )
    stats = session_service._normalize_messages(SESSION_ID, raw, statistics_only=True, **options)
    assert [m["turnId"] for m in stats if m["role"] == "assistant"] == ["turn-1", "turn-2", "turn-3"]
    assert projection._TURN_ITEM_CACHE == {}
    assert session_service._session_runtime_metrics({"id": SESSION_ID}, stats) == (
        session_service._session_runtime_metrics({"id": SESSION_ID}, baseline)
    )


def test_display_headers_share_one_index_and_only_fill_gaps_from_work_runs(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    index_reads, snapshot_reads = [], []
    start, end = "2026-12-18T00:00:01Z", "2026-12-18T00:00:04Z"

    def read_index(session_id):
        index_reads.append(session_id)
        return {"t1": (start, end, "completed"), "t2": (start, end, "failed"), "t3": (start, "", "completed")}

    def read_snapshot(kind, turn_id):
        snapshot_reads.append((kind, turn_id))
        return {"finishedAt": end}

    monkeypatch.setattr(projection, "_assistant_turn_header_index", read_index)
    monkeypatch.setattr(type(session_service._WORK_RUN_STORE), "load_snapshot", staticmethod(read_snapshot))
    raw = [
        {"role": "assistant", "content": tid, "turnId": tid, "metadata": {"turnId": tid}}
        for tid in ("t1", "t2", "t3")
    ]
    rows = session_service._normalize_messages(
        SESSION_ID, raw, transcript_scope="none", include_timeline=False, include_turn_items=False,
    )
    assert [row["turnState"] for row in rows] == ["completed", "failed", "completed"]
    assert [row["turnActiveMs"] for row in rows] == [3000, 3000, 3000]
    assert index_reads == [SESSION_ID]
    assert snapshot_reads == [("chat_turn", "t3")]


def test_scoped_timeline_cache_reuses_and_invalidates_by_signature(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    _append_commentary_turn(tmp_path, 1)
    _append_commentary_turn(tmp_path, 2)
    events_calls: list[str] = []
    original_load = session_service._load_session_conversation_events_cached

    def counting_load(session_id, **kwargs):
        events_calls.append(str(session_id))
        return original_load(session_id, **kwargs)

    monkeypatch.setattr(session_service, "_load_session_conversation_events_cached", counting_load)
    scoped_turns = {"commentary-1", "commentary-2"}
    first = session_service._assistant_timeline_events_by_turn(
        SESSION_ID, turn_ids=scoped_turns,
    )
    assert set(first) == scoped_turns
    first_loads = len(events_calls)
    second = session_service._assistant_timeline_events_by_turn(
        SESSION_ID, turn_ids=set(scoped_turns),
    )
    assert second == first
    assert len(events_calls) == first_loads, "scoped cache hit must not rescan the journal"
    cache_key = projection._ledger_projection_cache_key(SESSION_ID)
    entry = projection._LEDGER_PROJECTION_CACHE.get(cache_key)
    assert entry is None or entry.get("timeline_events_by_turn") is None, (
        "scoped results must not fill the shared full-projection snapshot"
    )

    _append_commentary_turn(tmp_path, 3)
    third = session_service._assistant_timeline_events_by_turn(
        SESSION_ID, turn_ids={"commentary-1", "commentary-2", "commentary-3"},
    )
    assert set(third) == {"commentary-1", "commentary-2", "commentary-3"}
    assert len(events_calls) == first_loads + 1


def test_scoped_timeline_cache_stays_bounded(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    _append_commentary_turn(tmp_path, 1)
    _append_commentary_turn(tmp_path, 2)
    monkeypatch.setattr(session_timeline, "_ASSISTANT_TIMELINE_SCOPED_CACHE_MAX_ENTRIES", 2)
    for index in range(3):
        session_service._assistant_timeline_events_by_turn(
            SESSION_ID,
            turn_ids={f"commentary-{index + 1}"},
        )
    cache = session_timeline._ASSISTANT_TIMELINE_SCOPED_CACHE
    assert 0 < len(cache) <= 2
    assert projection._LEDGER_PROJECTION_CACHE.get(
        projection._ledger_projection_cache_key(SESSION_ID)
    ) is None


def test_turn_item_event_fingerprint_tracks_content_and_metadata():
    base_payload = {
        "eventId": "evt-1",
        "sessionId": "fingerprint-session",
        "turnId": "turn-1",
        "sequence": 1,
        "eventType": "assistant_item_committed",
        "status": "completed",
        "timestamp": "2026-12-18T00:00:01Z",
        "payload": {"kind": "assistant_message", "itemId": "a1", "text": "answer"},
    }
    original = TurnJournalEvent.from_dict(base_payload)
    equal = TurnJournalEvent.from_dict(dict(base_payload))
    reordered = TurnJournalEvent.from_dict(
        {**base_payload, "payload": {"text": "answer", "itemId": "a1", "kind": "assistant_message"}}
    )
    assert original is not None and equal is not None and reordered is not None
    assert projection._turn_item_event_fingerprint(original) == (
        projection._turn_item_event_fingerprint(equal)
    )
    assert projection._turn_item_event_fingerprint(original) == (
        projection._turn_item_event_fingerprint(reordered)
    )

    payload_changed = TurnJournalEvent.from_dict(
        {**base_payload, "payload": {"kind": "assistant_message", "itemId": "a1", "text": "changed"}}
    )
    status_changed = TurnJournalEvent.from_dict({**base_payload, "status": "failed"})
    visible_changed = TurnJournalEvent.from_dict({**base_payload, "visibleInModel": False})
    assert payload_changed is not None and status_changed is not None and visible_changed is not None
    assert projection._turn_item_event_fingerprint(payload_changed) != (
        projection._turn_item_event_fingerprint(original)
    )
    assert projection._turn_item_event_fingerprint(status_changed) != (
        projection._turn_item_event_fingerprint(original)
    )
    assert projection._turn_item_event_fingerprint(visible_changed) != (
        projection._turn_item_event_fingerprint(original)
    )


def test_window_normalization_skips_discarded_codex_transcript_builders(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    _append_canonical_turn(tmp_path, 1)
    raw = session_service._ledger_visible_messages_for_session(SESSION_ID)

    def unexpected(*_args, **_kwargs):
        raise AssertionError("window detail must not build a discarded codex transcript")

    monkeypatch.setattr(session_service, "_build_codex_transcript_from_turn_items", unexpected)
    monkeypatch.setattr(session_service, "_build_window_final_answer_transcript", unexpected)

    messages = session_service._normalize_messages(
        SESSION_ID,
        raw,
        transcript_scope="window",
    )
    assistant_messages = [message for message in messages if message.get("role") == "assistant"]
    assert assistant_messages
    assert any(message.get("turnItems") for message in assistant_messages)
    assert all("codexTranscript" not in message for message in messages)


def test_statistics_turn_projection_bypasses_turn_item_cache(monkeypatch):
    events = [
        TurnJournalEvent.from_dict(
            {
                "eventId": "evt-1",
                "sessionId": "stats-session",
                "turnId": "turn-1",
                "sequence": 1,
                "eventType": "user_message",
                "status": "recorded",
                "timestamp": "2026-12-18T00:00:01Z",
                "payload": {"content": "question"},
            }
        ),
        TurnJournalEvent.from_dict(
            {
                "eventId": "evt-2",
                "sessionId": "stats-session",
                "turnId": "turn-1",
                "sequence": 2,
                "eventType": EVENT_ASSISTANT_ITEM_COMMITTED,
                "status": "completed",
                "timestamp": "2026-12-18T00:00:02Z",
                "payload": {"kind": "assistant_message", "itemId": "a1", "text": "answer"},
            }
        ),
    ]
    assert all(event is not None for event in events)
    monkeypatch.setattr(
        session_service,
        "_load_session_conversation_events_cached",
        lambda _session_id: list(events),
    )
    projection._clear_turn_item_cache()
    snapshot = projection._SessionJournalProjection(
        "stats-session", entry_signature=("journal", 0, 0, 0),
    )
    items, order = snapshot.for_turn_statistics("stats-session", "turn-1")
    assert projection._TURN_ITEM_CACHE == {}
    assert items == turn_journal.session_turn_items_from_events(events, turn_id="turn-1")
    assert order == turn_steer.display_item_order_provenance(events, "turn-1")
