"""Session SSE transport and stream publish helpers.

Claim scope: EventSource stream_session_events, stream initial payload helpers,
Last-Event-ID resume replay over the session journal, session_detail /
assistant_delta publish, subscriber queue coalescing.

DTO projection lives in ``projection.py``. Capture batching stays in
``stream_capture.py``. Late-bound facade keeps monkeypatches stable.
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
import weakref
from typing import Any
from uuid import uuid4

from core.web.server_shutdown import server_shutdown_requested

from .stream_projection_delta import WITNESS_FIELD, drop_turn_delta_projector, turn_delta_projector
from .stream_subscriber import AsyncSessionStreamSubscriber as _AsyncSessionStreamSubscriber
from .stream_transport_delta import SessionStreamItemDelta

# Last-Event-ID resume replay window (aligns with ZCode eventRetentionPerSession:
# a bounded, order-preserving replay range; older gaps honestly degrade to a
# full initial + client refetch instead of pretending the gap is covered).
SESSION_STREAM_RESUME_MAX_EVENTS = 2000
# Per-replayed-journal-event payload bound: resume replay exists to prove what
# was missed and mark the handover watermark, not to re-ship whole bodies.
SESSION_STREAM_RESUME_MAX_PAYLOAD_CHARS = 8192
_SHUTDOWN_POLL_SECONDS = 0.1

_SESSION_STREAM_PUBLISH_LOCKS_LOCK = threading.Lock()
_SESSION_STREAM_PUBLISH_LOCKS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_SESSION_STREAM_DETAIL_WATERMARKS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_SESSION_DETAIL_PUBLISH_GENERATION = 0


def _service():
    from core.web.services import session_service

    return session_service


def _record_session_stream_lifecycle_event(
    *,
    session_id: str,
    stream_connection_id: str,
    transport: str,
    initial_mode: str,
    phase: str,
    event_count: int = 0,
    heartbeat_count: int = 0,
    duration_ms: int = 0,
    close_reason: str = "",
    error_type: str = "",
) -> None:
    s = _service()
    fields: dict[str, Any] = {
        "sessionId": str(session_id or "").strip(),
        "streamConnectionId": str(stream_connection_id or "").strip(),
        "transport": str(transport or "").strip(),
        "initialMode": str(initial_mode or "").strip(),
    }
    fields.update(
        {
            "eventCount": max(0, int(event_count or 0)),
            "heartbeatCount": max(0, int(heartbeat_count or 0)),
            "durationMs": max(0, int(duration_ms or 0)),
        }
    )
    normalized_close_reason = str(close_reason or "").strip()
    if normalized_close_reason:
        fields["closeReason"] = normalized_close_reason
    normalized_error_type = str(error_type or "").strip()
    if normalized_error_type:
        fields["errorType"] = normalized_error_type
    try:
        s.record_runtime_scene_event(
            "conversation",
            "session_stream",
            f"session.stream.{phase}",
            level="error" if phase == "failed" else "info",
            outcome="failed" if phase == "failed" else "observed",
            message=f"Session SSE stream {phase}.",
            fields=fields,
            lifecycle=True,
        )
    except Exception:
        return


def _stream_duration_ms(started_at: float) -> int:
    return max(0, round((time.perf_counter() - started_at) * 1000))


def _resolve_session_stream_bootstrap(
    session_id: str,
    initial_detail: dict[str, Any] | None,
    *,
    initial: str,
    initial_state: dict[str, Any] | None,
) -> tuple[str, str, dict[str, Any] | None, dict[str, Any] | None]:
    s = _service()

    conversation_id = str(session_id or "").strip()
    if not conversation_id:
        raise s.SessionNotFoundError(
            s.text_for(s.get_web_language(), zh="未找到当前会话。", en="Session not found.")
        )
    initial_mode = s.normalize_session_stream_initial_mode(initial, default="full")
    detail: dict[str, Any] | None = None
    state: dict[str, Any] | None = None
    if initial_mode == "full":
        detail = initial_detail or s.get_session_detail(conversation_id)
        if detail is None:
            raise s.SessionNotFoundError(
                s.text_for(s.get_web_language(), zh="未找到当前会话。", en="Session not found.")
            )
    elif initial_mode == "light":
        state = initial_state or s.get_session_stream_initial_state(conversation_id)
        if state is None:
            raise s.SessionNotFoundError(
                s.text_for(s.get_web_language(), zh="未找到当前会话。", en="Session not found.")
            )
    return conversation_id, initial_mode, detail, state


def _initial_session_stream_event(
    conversation_id: str,
    initial_mode: str,
    detail: dict[str, Any] | None,
    state: dict[str, Any] | None,
) -> str | None:
    s = _service()
    if initial_mode == "full" and detail is not None:
        return s._encode_sse_event(
            "session_detail",
            {
                "type": "session_detail",
                "sessionId": conversation_id,
                "detail": detail,
            },
        )
    if initial_mode == "light" and state is not None:
        return s._encode_sse_event("session_initial", state)
    return None


def _initial_session_stream_watermark(
    initial_mode: str,
    detail: dict[str, Any] | None,
    state: dict[str, Any] | None,
) -> int:
    """Journal watermark the resolved initial snapshot claims to cover.

    Both snapshot builders stamp the watermark BEFORE reading content, so
    journal events at or below it are reflected by the frame's payload.
    ``initial="none"`` has no server-side snapshot and returns 0.
    """

    if initial_mode == "full" and isinstance(detail, dict):
        return _session_stream_nonnegative_int(detail.get("ledgerSeq"))
    if initial_mode == "light" and isinstance(state, dict):
        return _session_stream_nonnegative_int(state.get("ledgerSeq"))
    return 0


def _session_stream_first_connect_resume_from(
    conversation_id: str,
    initial_mode: str,
    detail: dict[str, Any] | None,
    state: dict[str, Any] | None,
) -> int:
    """Resume cursor for a first connect that arrives without Last-Event-ID.

    The initial payload is resolved before this subscriber can be registered
    (route executor resolves, the stream generator registers on first
    iteration), so state changes inside that window are neither in the
    snapshot nor in the queue. Anchor the resume prelude at the snapshot
    watermark so it replays exactly that window and hands over with a
    ``stream_resume`` marker. ``initial="none"`` has no snapshot, so anchor at
    the registration-time journal watermark: the marker becomes the delimiter
    frame the consumer can verify (live frames carry ``ledgerSeq >= toSeq``),
    and the cursor seeded on the marker makes every later reconnect resumable.
    """

    watermark = _initial_session_stream_watermark(initial_mode, detail, state)
    if watermark > 0:
        return watermark
    if initial_mode == "none":
        return max(0, int(_service()._session_ledger_sequence(conversation_id) or 0))
    return 0


def _session_stream_resume_prelude(
    conversation_id: str,
    last_event_id: int,
) -> list[str]:
    """SSE frames that compensate a reconnecting consumer before the live loop.

    ``last_event_id`` is the last journal sequence the consumer received. With
    a replayable gap this replays journal events in ``(last_event_id, toSeq]``
    and closes with a ``stream_resume`` marker; an over-window gap degrades to
    a light initial marked ``resume="partial"`` plus the same marker, so the
    consumer refetches the authoritative body instead of trusting the window.
    """

    if last_event_id <= 0:
        return []
    plan = build_session_stream_resume(conversation_id, last_event_id)
    frames = _session_stream_resume_frames(plan)
    if str(plan.get("resume") or "") != "partial":
        return frames
    s = _service()
    state = s.get_session_stream_initial_state(conversation_id)
    frames = [frames[-1]]
    if isinstance(state, dict):
        marked_state = dict(state)
        marked_state["resume"] = "partial"
        initial_frame = s._encode_sse_event("session_initial", marked_state)
        # The partial marker must carry the watermark so consumers can still
        # verify the live handover even though the replay itself was skipped.
        frames = [initial_frame, *frames]
    return frames


def stream_session_events(
    session_id: str,
    initial_detail: dict[str, Any] | None = None,
    *,
    initial: str = "full",
    initial_state: dict[str, Any] | None = None,
    last_event_id: int = 0,
):
    """Yield SSE events for one persisted chat session."""
    if server_shutdown_requested():
        return
    s = _service()
    stream_connection_id = uuid4().hex
    stream_started_at = time.perf_counter()
    event_count = 0
    heartbeat_count = 0
    opened = False
    failed = False
    conversation_id = ""
    initial_mode = ""
    try:
        conversation_id, initial_mode, detail, state = _resolve_session_stream_bootstrap(
            session_id,
            initial_detail,
            initial=initial,
            initial_state=initial_state,
        )
        subscriber: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=s._SESSION_STREAM_QUEUE_SIZE)
        s._register_session_stream_subscriber(conversation_id, subscriber)
        opened = True
        _record_session_stream_lifecycle_event(
            session_id=conversation_id,
            stream_connection_id=stream_connection_id,
            transport="sse_sync",
            initial_mode=initial_mode,
            phase="opened",
        )
        initial_event = _initial_session_stream_event(conversation_id, initial_mode, detail, state)
        if initial_event is not None:
            event_count += 1
            yield initial_event
        resume_from = last_event_id
        if resume_from <= 0:
            # First connect: anchor at the initial snapshot watermark so the
            # resolve→register window is replayed instead of silently lost.
            resume_from = _session_stream_first_connect_resume_from(
                conversation_id,
                initial_mode,
                detail,
                state,
            )
        for resume_frame in _session_stream_resume_prelude(conversation_id, resume_from):
            event_count += 1
            yield resume_frame
        item_delta = SessionStreamItemDelta()
        heartbeat_seconds = max(0.0, float(s._SESSION_STREAM_HEARTBEAT_SECONDS))
        next_heartbeat_at = time.monotonic() + heartbeat_seconds
        while not server_shutdown_requested():
            remaining_heartbeat = max(0.0, next_heartbeat_at - time.monotonic())
            wait_timeout = min(remaining_heartbeat, _SHUTDOWN_POLL_SECONDS)
            if wait_timeout <= 0:
                heartbeat_count += 1
                yield ": keep-alive\n\n"
                next_heartbeat_at = time.monotonic() + heartbeat_seconds
                continue
            try:
                event = subscriber.get(timeout=wait_timeout)
            except queue.Empty:
                if server_shutdown_requested():
                    break
                if time.monotonic() >= next_heartbeat_at:
                    heartbeat_count += 1
                    yield ": keep-alive\n\n"
                    next_heartbeat_at = time.monotonic() + heartbeat_seconds
                continue
            next_heartbeat_at = time.monotonic() + heartbeat_seconds
            event_count += 1
            yield s._encode_sse_event(
                str(event.get("type") or "message"),
                item_delta.compact(event),
                event_seq=int(event.get("ledgerSeq") or 0),
            )
    except Exception as exc:
        if opened:
            failed = True
            _record_session_stream_lifecycle_event(
                session_id=conversation_id,
                stream_connection_id=stream_connection_id,
                transport="sse_sync",
                initial_mode=initial_mode,
                phase="failed",
                event_count=event_count,
                heartbeat_count=heartbeat_count,
                duration_ms=_stream_duration_ms(stream_started_at),
                error_type=type(exc).__name__,
            )
        raise
    finally:
        if opened:
            try:
                _record_session_stream_lifecycle_event(
                    session_id=conversation_id,
                    stream_connection_id=stream_connection_id,
                    transport="sse_sync",
                    initial_mode=initial_mode,
                    phase="closed",
                    event_count=event_count,
                    heartbeat_count=heartbeat_count,
                    duration_ms=_stream_duration_ms(stream_started_at),
                    close_reason="error" if failed else "client_disconnect",
                )
            finally:
                s._unregister_session_stream_subscriber(conversation_id, subscriber)


async def stream_session_events_async(
    session_id: str,
    initial_detail: dict[str, Any] | None = None,
    *,
    initial: str = "full",
    initial_state: dict[str, Any] | None = None,
    last_event_id: int = 0,
):
    """Yield SSE events without occupying a worker while the stream is idle."""
    if server_shutdown_requested():
        return
    s = _service()
    stream_connection_id = uuid4().hex
    stream_started_at = time.perf_counter()
    event_count = 0
    heartbeat_count = 0
    opened = False
    failed = False
    conversation_id = ""
    initial_mode = ""
    subscriber: _AsyncSessionStreamSubscriber | None = None
    try:
        conversation_id, initial_mode, detail, state = _resolve_session_stream_bootstrap(
            session_id,
            initial_detail,
            initial=initial,
            initial_state=initial_state,
        )
        subscriber = _AsyncSessionStreamSubscriber(
            maxsize=s._SESSION_STREAM_QUEUE_SIZE,
            loop=asyncio.get_running_loop(),
        )
        s._register_session_stream_subscriber(conversation_id, subscriber)
        opened = True
        _record_session_stream_lifecycle_event(
            session_id=conversation_id,
            stream_connection_id=stream_connection_id,
            transport="sse_async",
            initial_mode=initial_mode,
            phase="opened",
        )
        initial_event = _initial_session_stream_event(conversation_id, initial_mode, detail, state)
        if initial_event is not None:
            event_count += 1
            yield initial_event
        resume_from = last_event_id
        if resume_from <= 0:
            # First connect: anchor at the initial snapshot watermark so the
            # resolve→register window is replayed instead of silently lost.
            resume_from = _session_stream_first_connect_resume_from(
                conversation_id,
                initial_mode,
                detail,
                state,
            )
        for resume_frame in _session_stream_resume_prelude(conversation_id, resume_from):
            event_count += 1
            yield resume_frame
        item_delta = SessionStreamItemDelta()
        while not server_shutdown_requested():
            try:
                event = await subscriber.get_async(timeout=s._SESSION_STREAM_HEARTBEAT_SECONDS)
            except TimeoutError:
                if server_shutdown_requested():
                    break
                heartbeat_count += 1
                yield ": keep-alive\n\n"
                continue
            if event is None:
                break
            event_count += 1
            yield s._encode_sse_event(
                str(event.get("type") or "message"),
                item_delta.compact(event),
                event_seq=int(event.get("ledgerSeq") or 0),
            )
    except Exception as exc:
        if opened:
            failed = True
            _record_session_stream_lifecycle_event(
                session_id=conversation_id,
                stream_connection_id=stream_connection_id,
                transport="sse_async",
                initial_mode=initial_mode,
                phase="failed",
                event_count=event_count,
                heartbeat_count=heartbeat_count,
                duration_ms=_stream_duration_ms(stream_started_at),
                error_type=type(exc).__name__,
            )
        raise
    finally:
        try:
            if opened:
                try:
                    _record_session_stream_lifecycle_event(
                        session_id=conversation_id,
                        stream_connection_id=stream_connection_id,
                        transport="sse_async",
                        initial_mode=initial_mode,
                        phase="closed",
                        event_count=event_count,
                        heartbeat_count=heartbeat_count,
                        duration_ms=_stream_duration_ms(stream_started_at),
                        close_reason="error" if failed else "client_disconnect",
                    )
                finally:
                    s._unregister_session_stream_subscriber(conversation_id, subscriber)
        finally:
            if subscriber is not None:
                subscriber.close()


def get_session_stream_initial_state(session_id: str) -> dict | None:
    """Return a lightweight initial SSE payload without hydrating full messages."""
    s = _service()

    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return None

    # The frame's ``ledgerSeq`` doubles as the SSE ``id:`` cursor, so it may
    # only claim coverage of content the frame actually contains. Snapshot the
    # journal watermark BEFORE reading any content (target, summary, latest
    # message): journal events appended after the snapshot get sequences above
    # it and are replayed on Last-Event-ID resume, while stamping after the
    # reads would mark those events seen without ever delivering them.
    ledger_sequence = s._session_ledger_sequence(normalized_session_id)
    with s._RUNNING_SESSIONS_LOCK:
        active_turn_id = str(s._SESSION_ACTIVE_TURN_IDS.get(normalized_session_id) or "").strip()
        session_running = normalized_session_id in s._RUNNING_SESSION_IDS
    agent_by_id = s._agent_lookup_for_conversations()
    target = s._load_conversation_detail_target(
        normalized_session_id,
        repair=False,
        agent_by_id=agent_by_id,
        lightweight=True,
    )
    if target is None:
        return None
    summary = s._build_session_summary(target, hydrate_agent=False)
    latest_message_payload = s._session_stream_initial_latest_message_payload(normalized_session_id)
    return {
        "type": "session_initial",
        "sessionId": normalized_session_id,
        "ledgerSeq": ledger_sequence,
        "summary": summary,
        "latestMessage": latest_message_payload,
        "activeTurnId": active_turn_id,
        "running": bool(session_running),
        "currentPhase": str(summary.get("currentPhase") or summary.get("status") or "").strip(),
        "updatedAt": str(summary.get("updatedAt") or summary.get("lastActive") or "").strip(),
    }


def resolve_session_stream_initial_payload(
    session_id: str,
    initial: str | None = "light",
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve the initial SSE payload once before a session event stream starts."""
    s = _service()

    conversation_id = str(session_id or "").strip()
    if not conversation_id:
        raise s.SessionNotFoundError(
            s.text_for(s.get_web_language(), zh="未找到当前会话。", en="Session not found.")
        )

    initial_mode = s.normalize_session_stream_initial_mode(initial, default="light")
    if initial_mode == "none":
        # The caller already owns the authoritative bootstrap detail. Avoid
        # rebuilding the session summary/message projection before opening the
        # incremental event stream.
        return initial_mode, None, None
    if initial_mode == "full":
        detail = s.get_session_detail(conversation_id)
        if detail is None:
            raise s.SessionNotFoundError(
                s.text_for(s.get_web_language(), zh="未找到当前会话。", en="Session not found.")
            )
        return initial_mode, detail, None

    initial_state = s.get_session_stream_initial_state(conversation_id)
    if initial_state is None:
        raise s.SessionNotFoundError(
            s.text_for(s.get_web_language(), zh="未找到当前会话。", en="Session not found.")
        )
    return initial_mode, None, initial_state


def normalize_session_stream_initial_mode(initial: str | None, *, default: str = "light") -> str:
    normalized_default = str(default or "light").strip().lower()
    if normalized_default not in {"full", "light", "none"}:
        normalized_default = "light"
    initial_mode = str(initial or normalized_default).strip().lower()
    if initial_mode not in {"full", "light", "none"}:
        return normalized_default
    return initial_mode


def _session_stream_initial_latest_message_payload(session_id: str) -> dict[str, Any]:
    s = _service()
    messages = s._messages_with_live_output(session_id)
    latest_message = s._latest_session_stream_preview_message(messages)
    preview = s._session_stream_preview_message_components(latest_message)
    if preview is None:
        return {
            "id": "",
            "role": "",
            "timestamp": "",
            "contentLength": 0,
            "thoughtLength": 0,
            "feedbackEventCount": 0,
            "toolCallCount": 0,
            "streaming": False,
        }
    return {
        "id": str(latest_message.get("id") or "").strip(),
        "role": preview["role"],
        "timestamp": str(latest_message.get("timestamp") or "").strip(),
        "contentLength": len(preview["content"]),
        "thoughtLength": len(preview["thought"]),
        "feedbackEventCount": len(preview["feedbackEvents"]),
        "toolCallCount": len(preview["toolCalls"]),
        "streaming": preview["streaming"],
    }


def _latest_session_stream_preview_message(messages: Any, *, scan_limit: int = 12) -> dict[str, Any] | None:
    s = _service()
    for raw in reversed(list(messages or [])[-scan_limit:]):
        preview = s._session_stream_preview_message_components(raw)
        if preview is None:
            continue
        if (
            preview["role"] == "assistant"
            and preview["content"]
            and s._message_metadata_kind(raw) == "turn_error"
            and not preview["thought"]
            and not preview["feedbackEvents"]
            and not preview["toolCalls"]
        ):
            continue
        return raw
    return None


def _session_stream_preview_message_components(raw: Any) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(raw, dict):
        return None
    role = str(raw.get("role") or "").strip().lower()
    if role not in {"user", "assistant"}:
        return None
    if role == "assistant":
        if not isinstance(raw.get("turnItems"), list):
            return None
        turn_items = [item for item in raw["turnItems"] if isinstance(item, dict)]
        content = "\n".join(
            s._sanitize_message_content("assistant", item.get("text") or "")
            for item in turn_items
            if str(item.get("type") or "").strip() in {"agent_message", "error"}
            and str(item.get("text") or "").strip()
        ).strip()
        thought = "\n".join(
            s._sanitize_thought_text(item.get("text") or "")
            for item in turn_items
            if str(item.get("type") or "").strip() == "reasoning"
            and str(item.get("text") or "").strip()
        ).strip()
        feedback_events = [
            item
            for item in turn_items
            if str(item.get("type") or "").strip() in {"status", "retry", "error"}
        ]
        tool_calls = [
            item for item in turn_items if str(item.get("type") or "").strip() == "tool_call"
        ]
        streaming = str(raw.get("status") or "").strip().lower() == "running" or any(
            str(item.get("status") or "").strip().lower() in {"pending", "running"}
            for item in turn_items
        )
        if not content and not thought and not feedback_events and not tool_calls and not streaming:
            return None
        return {
            "role": role,
            "content": content,
            "thought": thought,
            "feedbackEvents": feedback_events,
            "toolCalls": tool_calls,
            "streaming": streaming,
        }
    content = s._sanitize_message_content("user", raw.get("content") or "")
    if not content:
        return None
    return {
        "role": role,
        "content": content,
        "thought": "",
        "feedbackEvents": [],
        "toolCalls": [],
        "streaming": False,
    }


def _publish_session_detail_snapshot(session_id: str, *, detail: dict[str, Any] | None = None) -> None:
    s = _service()
    started_at = s._perf_counter()
    publication_generation = _next_session_detail_publish_generation()
    with s._SESSION_STREAM_SUBSCRIBERS_LOCK:
        subscribers = list(s._SESSION_STREAM_SUBSCRIBERS.get(session_id) or [])
    # The rail holds one global index connection covering every session, so an
    # index change must fan out even when nobody watches this session's detail
    # stream. Busy snapshots are skipped: the rail draws a running row from its
    # own active-turn layer, and only the settled pass changes what the row shows.
    settled = not s._is_session_running(session_id)
    if settled and not subscribers:
        # No detail watcher to project from. The rail still gets the exact
        # settled row: a bare "this row moved" frame costs every open window a
        # full index read, so hydrate the projection once here and ship the
        # same patch the watched path sends.
        #
        # This runs while a finished turn is being finalized, so a projection
        # failure must never escape: the session already ended, and raising from
        # this path would report a completed turn as a crashed worker. A failed
        # hydration degrades to the bare frame the rail already knows how to
        # handle by re-reading the index.
        from core.web.services.session import session_index_stream

        settled_patch: dict[str, Any] = {}
        try:
            settled_detail = detail if detail is not None else s.get_session_detail(
                session_id,
                message_limit=s._SESSION_STREAM_DETAIL_MESSAGE_LIMIT,
                transcript_scope=s._SESSION_STREAM_DETAIL_TRANSCRIPT_SCOPE,
            )
            settled_patch = session_index_stream.index_patch_from_detail(settled_detail)
        except Exception:
            settled_patch = {}
        session_index_stream.publish_session_index_delta(
            session_id,
            "upsert",
            patch=settled_patch or None,
        )
        return
    if not subscribers:
        return
    # Running turns can emit progress updates much faster than a full detail
    # projection can be assembled. Reserve or skip the busy snapshot interval
    # before hydrating detail, otherwise a throttled publication still pays the
    # expensive s.get_session_detail() cost.
    pre_reserved_busy_snapshot = False
    pre_throttled_count = 0
    if detail is None and s._is_session_running(session_id):
        interval_seconds = s._SESSION_STREAM_MIN_BUSY_SNAPSHOT_INTERVAL_SECONDS
        now = s._perf_counter()
        claim = _claim_session_detail_snapshot_slot(
            s,
            session_id,
            subscribers,
            now=now,
            interval_seconds=interval_seconds,
        )
        if claim is None:
            return
        pre_reserved_busy_snapshot, pre_throttled_count = claim
        if not pre_reserved_busy_snapshot:
            if pre_throttled_count % 10 == 1:
                s._record_session_detail_snapshot_throttled_event(
                    session_id=session_id,
                    subscriber_count=len(subscribers),
                    skipped_count=pre_throttled_count,
                    current_phase="running",
                    interval_ms=int(round(interval_seconds * 1000)),
                )
            return
    detail = detail if detail is not None else s.get_session_detail(
        session_id,
        message_limit=s._SESSION_STREAM_DETAIL_MESSAGE_LIMIT,
        transcript_scope=s._SESSION_STREAM_DETAIL_TRANSCRIPT_SCOPE,
    )
    if detail is None:
        return
    if settled:
        # This watcher already paid for the projection, so the rail gets the
        # settled rows instead of falling back to its own index read.
        from core.web.services.session import session_index_stream

        session_index_stream.publish_session_index_delta(
            session_id,
            "upsert",
            patch=session_index_stream.index_patch_from_detail(detail),
        )
    from core.chat.session_activity import resolve_session_activity, session_activity_policy

    activity_source = detail if isinstance(detail, dict) else {}
    current_phase = resolve_session_activity(activity_source)["execution"]
    is_busy_snapshot = session_activity_policy(activity_source)["executionOwned"]
    interval_seconds = s._SESSION_STREAM_MIN_BUSY_SNAPSHOT_INTERVAL_SECONDS
    now = s._perf_counter()
    should_throttle = False
    if pre_reserved_busy_snapshot:
        skipped_count = pre_throttled_count
        if skipped_count:
            s._record_session_detail_snapshot_throttled_event(
                session_id=session_id,
                subscriber_count=len(subscribers),
                skipped_count=skipped_count,
                current_phase=current_phase,
                interval_ms=int(round(interval_seconds * 1000)),
            )
    elif is_busy_snapshot:
        claim = _claim_session_detail_snapshot_slot(
            s,
            session_id,
            subscribers,
            now=now,
            interval_seconds=interval_seconds,
        )
        if claim is None:
            return
        reserved, skipped_count = claim
        should_throttle = not reserved
        if should_throttle:
            if skipped_count % 10 == 1:
                s._record_session_detail_snapshot_throttled_event(
                    session_id=session_id,
                    subscriber_count=len(subscribers),
                    skipped_count=skipped_count,
                    current_phase=current_phase,
                    interval_ms=int(round(interval_seconds * 1000)),
                )
            return
        if skipped_count:
            s._record_session_detail_snapshot_throttled_event(
                session_id=session_id,
                subscriber_count=len(subscribers),
                skipped_count=skipped_count,
                current_phase=current_phase,
                interval_ms=int(round(interval_seconds * 1000)),
            )
    else:
        skipped_count = _clear_session_detail_snapshot_slot(s, session_id, subscribers, now=now)
        if skipped_count is None:
            return
        if skipped_count:
            s._record_session_detail_snapshot_throttled_event(
                session_id=session_id,
                subscriber_count=len(subscribers),
                skipped_count=skipped_count,
                current_phase=current_phase,
                interval_ms=int(round(interval_seconds * 1000)),
            )
    subscribers = _current_session_stream_subscribers(s, session_id, subscribers)
    if not subscribers:
        return
    event = {
        "type": "session_detail",
        "sessionId": session_id,
        "ledgerSeq": s._coerce_nonnegative_int(detail.get("ledgerSeq") or 0) if isinstance(detail, dict) else 0,
        "detail": detail,
    }
    delivered_count = 0
    dropped_count = 0
    for subscriber in subscribers:
        # Coalescing and enqueue must be one publisher-side critical section:
        # otherwise an older detail can inspect an empty queue while a newer
        # publisher is between its coalesce and put, then land after it.
        with _session_stream_publish_lock(subscriber):
            coalesced_dropped, should_enqueue = _coalesce_session_stream_queue_with_outcome(
                subscriber,
                event_type="session_detail",
                session_id=session_id,
                incoming_ledger_seq=event["ledgerSeq"],
                incoming_generation=publication_generation,
            )
            dropped_count += coalesced_dropped
            if not should_enqueue:
                continue
            delivered, dropped = s._put_session_stream_event(subscriber, event)
            dropped_count += dropped
            if delivered:
                _remember_session_stream_detail_watermark(
                    subscriber,
                    session_id=session_id,
                    ledger_seq=event["ledgerSeq"],
                    generation=publication_generation,
                )
        if delivered:
            delivered_count += 1
    s._record_session_detail_snapshot_published_event(
        session_id=session_id,
        elapsed_ms=s._elapsed_ms(started_at),
        subscriber_count=len(subscribers),
        delivered_count=delivered_count,
        dropped_count=dropped_count,
        message_count=len(detail.get("messages") or []) if isinstance(detail, dict) else 0,
        current_phase=current_phase,
    )


def _publish_session_assistant_delta(
    session_id: str,
    state: Any,
    *,
    done: bool = False,
    include_feedback_events: bool = True,
) -> None:
    s = _service()
    started_at = s._perf_counter()
    with s._SESSION_STREAM_SUBSCRIBERS_LOCK:
        subscribers = list(s._SESSION_STREAM_SUBSCRIBERS.get(session_id) or [])
    if not subscribers:
        return
    turn_id = str(state.turn_id or "").strip()
    delta_seq = s._next_session_delta_seq(session_id)
    ledger_sequence = s._session_ledger_sequence(session_id)
    message_id = s._live_assistant_message_id(session_id, state.turn_id)
    event = {
        "type": "assistant_delta",
        "sessionId": session_id,
        "turnId": turn_id,
        # `ledgerSeq` is the journal watermark at publish time. It is NOT a
        # transport continuity sequence: mid-turn journal boundary appends
        # (reasoning segment commits, tool events) advance it between frames,
        # which made the client continuity gate misread dense streams as gaps.
        # It stays on the frame as the journal cursor for the SSE ``id:`` line
        # (Last-Event-ID resume) and edit-resubmit staleness guards.
        "ledgerSeq": ledger_sequence,
        # `deltaSeq` is this frame's own transport-continuity sequence: one
        # increment per publish, shared by every subscriber of the session.
        # `deltaSeqFrom` equals it until server-side queue coalescing widens
        # the covered range to the oldest merged frame, so a client can tell
        # "frames merged by design" apart from "frames lost in transport".
        "deltaSeq": delta_seq,
        "deltaSeqFrom": delta_seq,
        "stage": str(state.stage or "").strip(),
        "updatedAt": str(state.updated_at or "").strip() or s._now_timestamp(),
        "done": bool(done),
    }
    # `include_feedback_events` is retained only as a caller compatibility
    # parameter. Feedback is represented by status/tool/retry TurnItems now.
    # Dense frames go through the per-turn incremental projector: only the
    # changed rows are patched and their witnesses refreshed; boundary frames
    # and any cache doubt fall back to the authority full rebuild below.
    projection_mode = "legacy"
    projector = turn_delta_projector(session_id, turn_id)
    if projector is not None:
        turn_items, witness = projector.frame_items(
            message_id=message_id,
            content=state.content,
            thought=state.thought,
            feedback_events=state.feedback_events,
            tool_calls=state.tool_calls,
            mental_snapshot=state.mental_snapshot,
            stage=state.stage,
            done=done,
            ledger_sequence=ledger_sequence,
            service=s,
        )
        projection_mode = projector.mode
        event["turnItems"] = turn_items
        # In-process only: the SSE write edge consumes it per connection and
        # strips the field before encoding.
        event[WITNESS_FIELD] = witness
    else:
        codex_transcript = s._build_codex_transcript_projection(
            message_id=message_id,
            content=state.content,
            feedback_events=state.feedback_events,
            tool_calls=state.tool_calls,
            streaming=not done,
        )
        event["turnItems"] = s._build_session_turn_items_projection(
            session_id=session_id,
            turn_id=turn_id,
            message_id=message_id,
            content=state.content,
            thought=state.thought,
            mental_snapshot=state.mental_snapshot,
            codex_transcript=codex_transcript,
            done=done,
            source="assistant_delta",
            stage=state.stage,
        )
    if done and projector is not None:
        # Terminal frame: the incremental cache must not leak into the next
        # turn; the next publish re-baselines through a full rebuild.
        drop_turn_delta_projector(session_id, turn_id)
    recovery_event = s._assistant_delta_recovery_stream_event(event)
    delivered_count = 0
    dropped_count = 0
    for subscriber in subscribers:
        # Coalescing and enqueue must be one publisher-side critical section:
        # an interleaved publisher that drains and refills the queue between
        # this publisher's coalesce and put can strand or reorder frames
        # (same contract as the session_detail publish path above).
        with _session_stream_publish_lock(subscriber):
            queued_event, coalesced_count = s._coalesce_session_assistant_delta_queue(subscriber, event)
            dropped_count += coalesced_count
            delivered, dropped = s._put_session_stream_event(
                subscriber,
                queued_event,
                recover_assistant_delta_on_drop=True,
                assistant_delta_recovery_event=recovery_event,
            )
            dropped_count += dropped
        if delivered:
            delivered_count += 1
    turn_items = event.get("turnItems") or []
    s._record_session_assistant_delta_published_event(
        session_id=session_id,
        turn_id=turn_id,
        stage=str(state.stage or "").strip(),
        elapsed_ms=s._elapsed_ms(started_at),
        subscriber_count=len(subscribers),
        delivered_count=delivered_count,
        dropped_count=dropped_count,
        content_chars=0,
        thought_chars=0,
        item_id=str((turn_items[0] or {}).get("itemId") or "") if turn_items else "",
        turn_item_count=len(turn_items),
        projection_mode=projection_mode,
        done=done,
    )


def _next_session_delta_seq(session_id: str) -> int:
    """Advance and return the per-session assistant-delta stream counter.

    ``deltaSeq`` is the assistant_delta frame's own transport-continuity
    sequence: one increment per publish that has at least one subscriber,
    shared by every subscriber of the session. It is deliberately independent
    of the journal ledger watermark, whose mid-turn boundary appends made the
    client continuity gate misread dense streams as transport gaps. The
    counter is process-local: after a restart the reconnecting subscriber
    re-baselines through the initial snapshot / stream-open gate reset, and
    the counter resets when a session's last subscriber leaves.
    """

    s = _service()
    normalized_session_id = str(session_id or "")
    with s._SESSION_STREAM_SUBSCRIBERS_LOCK:
        next_seq = int(s._SESSION_STREAM_DELTA_SEQ.get(normalized_session_id) or 0) + 1
        s._SESSION_STREAM_DELTA_SEQ[normalized_session_id] = next_seq
        return next_seq


def _assistant_delta_seq_from(event: dict[str, Any]) -> int:
    """Oldest delta sequence covered by one assistant_delta frame (0 = legacy)."""

    return max(0, int(event.get("deltaSeqFrom") or event.get("deltaSeq") or 0))


def _merge_session_assistant_delta_events(
    previous: dict[str, Any],
    current: dict[str, Any],
) -> dict[str, Any]:
    merged = dict(current)
    # Prefer the newest turnItems snapshot (full rebuild from live state). Fall back
    # to the previous package only when the current frame omitted items entirely.
    current_turn_items = current.get("turnItems")
    previous_turn_items = previous.get("turnItems")
    if isinstance(current_turn_items, list) and current_turn_items:
        turn_items = list(current_turn_items)
    elif isinstance(previous_turn_items, list) and previous_turn_items:
        turn_items = list(previous_turn_items)
    else:
        turn_items = []
    if turn_items:
        merged["turnItems"] = turn_items
    else:
        merged.pop("turnItems", None)
    return merged


def _coalesce_session_assistant_delta_queue(
    subscriber: queue.Queue[dict[str, Any]],
    event: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    s = _service()
    queued_events: list[dict[str, Any]] = []
    merged_event = dict(event)
    # Widen the covered delta range to every frame this merge absorbs, so the
    # client continuity gate sees "coalesced by design" instead of a gap.
    merged_from = _assistant_delta_seq_from(merged_event)
    dropped_count = 0
    session_id = str(event.get("sessionId") or "")
    turn_id = str(event.get("turnId") or "")
    while True:
        try:
            existing = subscriber.get_nowait()
        except queue.Empty:
            break
        if (
            str(existing.get("type") or "") == "assistant_delta"
            and str(existing.get("sessionId") or "") == session_id
            and str(existing.get("turnId") or "") == turn_id
        ):
            existing_from = _assistant_delta_seq_from(existing)
            if existing_from > 0:
                merged_from = min(merged_from, existing_from) if merged_from > 0 else existing_from
            merged_event = s._merge_session_assistant_delta_events(existing, merged_event)
            if merged_from > 0:
                # Legacy frames without delta bookkeeping stay field-clean.
                merged_event["deltaSeqFrom"] = merged_from
            dropped_count += 1
            continue
        queued_events.append(existing)
    for existing in queued_events:
        try:
            subscriber.put_nowait(existing)
        except queue.Full:
            dropped_count += 1
    return merged_event, dropped_count


def _put_session_stream_event(
    subscriber: queue.Queue[dict[str, Any]],
    event: dict[str, Any],
    *,
    recover_assistant_delta_on_drop: bool = False,
    assistant_delta_recovery_event: dict[str, Any] | None = None,
) -> tuple[bool, int]:
    s = _service()
    dropped_count = 0
    try:
        subscriber.put_nowait(event)
        return True, dropped_count
    except queue.Full:
        dropped_event, dropped_extra_count = s._drop_session_stream_event_for_room(
            subscriber,
            prefer_non_assistant_delta=recover_assistant_delta_on_drop,
        )
        dropped_count += dropped_extra_count
        if dropped_event is not None:
            dropped_count += 1
        queued_event = event
        if recover_assistant_delta_on_drop and str((dropped_event or {}).get("type") or "") == "assistant_delta":
            queued_event = assistant_delta_recovery_event or s._assistant_delta_recovery_stream_event(event)
        try:
            subscriber.put_nowait(queued_event)
            return True, dropped_count
        except queue.Full:
            return False, dropped_count + 1


def _drop_session_stream_event_for_room(
    subscriber: queue.Queue[dict[str, Any]],
    *,
    prefer_non_assistant_delta: bool = False,
) -> tuple[dict[str, Any] | None, int]:
    queued_events: list[dict[str, Any]] = []
    while True:
        try:
            queued_events.append(subscriber.get_nowait())
        except queue.Empty:
            break
    if not queued_events:
        return None, 0
    drop_index = 0
    if prefer_non_assistant_delta:
        for index, queued_event in enumerate(queued_events):
            if str(queued_event.get("type") or "") != "assistant_delta":
                drop_index = index
                break
    dropped_event = queued_events.pop(drop_index)
    dropped_extra_count = 0
    for queued_event in queued_events:
        try:
            subscriber.put_nowait(queued_event)
        except queue.Full:
            dropped_extra_count += 1
    return dropped_event, dropped_extra_count


def _assistant_delta_recovery_stream_event(event: dict[str, Any]) -> dict[str, Any]:
    return dict(event)


def _coalesce_session_stream_queue(
    subscriber: queue.Queue[dict[str, Any]],
    *,
    event_type: str,
) -> int:
    """Preserve the facade's drop-count contract for legacy callers."""
    dropped_count, _should_enqueue = _coalesce_session_stream_queue_with_outcome(
        subscriber, event_type=event_type,
    )
    return dropped_count


def _coalesce_session_stream_queue_with_outcome(
    subscriber: queue.Queue[dict[str, Any]],
    *,
    event_type: str,
    session_id: str = "",
    incoming_ledger_seq: int | None = None,
    incoming_generation: int | None = None,
) -> tuple[int, bool]:
    """Coalesce queued status snapshots and reject an older detail snapshot.

    The bool reports whether the caller should enqueue its incoming event. For
    session_detail, the queue may already contain a newer journal watermark
    when publishers overlap, so an older incoming snapshot must not replace it.
    """
    s = _service()

    normalized_event_type = str(event_type or "").strip()
    if normalized_event_type not in s._SESSION_STREAM_COALESCED_EVENT_TYPES:
        return 0, True
    kept: list[dict[str, Any]] = []
    dropped_count = 0
    newest_queued_detail: dict[str, Any] | None = None
    should_enqueue = True
    same_seq_older_generation = False
    normalized_session_id = str(session_id or "").strip()
    normalized_incoming_seq = _session_stream_nonnegative_int(incoming_ledger_seq)
    normalized_incoming_generation = (
        _session_stream_nonnegative_int(incoming_generation)
        if incoming_generation is not None
        else None
    )
    if normalized_event_type == "session_detail" and incoming_ledger_seq is not None:
        watermark = _session_stream_detail_watermark(subscriber, normalized_session_id)
        if watermark is not None:
            watermark_seq, watermark_generation = watermark
            if normalized_incoming_generation is None:
                should_enqueue = normalized_incoming_seq >= watermark_seq
            else:
                should_enqueue = (normalized_incoming_seq, normalized_incoming_generation) >= (
                    watermark_seq,
                    watermark_generation,
                )
                same_seq_older_generation = (
                    normalized_incoming_seq == watermark_seq
                    and normalized_incoming_generation < watermark_generation
                )
    while True:
        try:
            existing = subscriber.get_nowait()
        except queue.Empty:
            break
        if str(existing.get("type") or "").strip() == normalized_event_type:
            if normalized_event_type == "session_detail" and incoming_ledger_seq is not None:
                existing_ledger_seq = _session_stream_nonnegative_int(existing.get("ledgerSeq"))
                if existing_ledger_seq > normalized_incoming_seq or (
                    same_seq_older_generation and existing_ledger_seq == normalized_incoming_seq
                ):
                    should_enqueue = False
                    if newest_queued_detail is None:
                        newest_queued_detail = existing
                    else:
                        newest_seq = _session_stream_nonnegative_int(newest_queued_detail.get("ledgerSeq"))
                        if existing_ledger_seq > newest_seq:
                            dropped_count += 1
                            newest_queued_detail = existing
                        else:
                            dropped_count += 1
                    continue
            dropped_count += 1
            continue
        kept.append(existing)
    if newest_queued_detail is not None:
        kept.append(newest_queued_detail)
    if not should_enqueue:
        # The incoming snapshot was skipped; include it in the drop telemetry.
        dropped_count += 1
    for existing in kept:
        try:
            subscriber.put_nowait(existing)
        except queue.Full:
            dropped_count += 1
    return dropped_count, should_enqueue


def _session_stream_publish_lock(subscriber: queue.Queue[dict[str, Any]]) -> threading.Lock:
    """Return a weakly held per-subscriber lock for coalesce+enqueue ordering."""

    with _SESSION_STREAM_PUBLISH_LOCKS_LOCK:
        lock = _SESSION_STREAM_PUBLISH_LOCKS.get(subscriber)
        if lock is None:
            lock = threading.Lock()
            _SESSION_STREAM_PUBLISH_LOCKS[subscriber] = lock
        return lock


def _next_session_detail_publish_generation() -> int:
    """Assign an internal monotone order before detail hydration can overlap."""

    global _SESSION_DETAIL_PUBLISH_GENERATION
    with _SESSION_STREAM_PUBLISH_LOCKS_LOCK:
        _SESSION_DETAIL_PUBLISH_GENERATION += 1
        return _SESSION_DETAIL_PUBLISH_GENERATION


def _session_stream_detail_watermark(
    subscriber: queue.Queue[dict[str, Any]],
    session_id: str,
) -> tuple[int, int] | None:
    if not session_id:
        return None
    with _SESSION_STREAM_PUBLISH_LOCKS_LOCK:
        watermark = _SESSION_STREAM_DETAIL_WATERMARKS.get(subscriber)
        if not isinstance(watermark, tuple) or len(watermark) != 3:
            return None
        watermark_session_id, ledger_seq, generation = watermark
        if watermark_session_id != session_id:
            return None
        return _session_stream_nonnegative_int(ledger_seq), _session_stream_nonnegative_int(generation)


def _remember_session_stream_detail_watermark(
    subscriber: queue.Queue[dict[str, Any]],
    *,
    session_id: str,
    ledger_seq: Any,
    generation: Any,
) -> None:
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return
    watermark = (
        normalized_session_id,
        _session_stream_nonnegative_int(ledger_seq),
        _session_stream_nonnegative_int(generation),
    )
    with _SESSION_STREAM_PUBLISH_LOCKS_LOCK:
        previous = _SESSION_STREAM_DETAIL_WATERMARKS.get(subscriber)
        if (
            isinstance(previous, tuple)
            and len(previous) == 3
            and previous[0] == normalized_session_id
            and (watermark[1], watermark[2]) < (_session_stream_nonnegative_int(previous[1]), _session_stream_nonnegative_int(previous[2]))
        ):
            return
        _SESSION_STREAM_DETAIL_WATERMARKS[subscriber] = watermark


def _session_stream_nonnegative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _register_session_stream_subscriber(session_id: str, subscriber: queue.Queue[dict[str, Any]]) -> None:
    s = _service()
    with s._SESSION_STREAM_SUBSCRIBERS_LOCK:
        bucket = s._SESSION_STREAM_SUBSCRIBERS.setdefault(session_id, set())
        bucket.add(subscriber)


def _unregister_session_stream_subscriber(session_id: str, subscriber: queue.Queue[dict[str, Any]]) -> None:
    s = _service()
    with s._SESSION_STREAM_SUBSCRIBERS_LOCK:
        bucket = s._SESSION_STREAM_SUBSCRIBERS.get(session_id)
        if not bucket:
            return
        bucket.discard(subscriber)
        if not bucket:
            s._SESSION_STREAM_SUBSCRIBERS.pop(session_id, None)
            # The delta counter restarts at 1 for the next subscriber; every
            # reconnect re-baselines the client gate, so a fresh sequence is
            # expected, never a gap.
            s._SESSION_STREAM_DELTA_SEQ.pop(session_id, None)
            # Lock order is always subscribers -> snapshot state. A publisher
            # that already copied the old bucket must revalidate before it can
            # repopulate these per-session throttle maps.
            with s._SESSION_STREAM_LAST_SNAPSHOT_LOCK:
                s._SESSION_STREAM_LAST_SNAPSHOT_AT.pop(session_id, None)
                s._SESSION_STREAM_THROTTLED_COUNTS.pop(session_id, None)


def _has_current_session_stream_subscriber_locked(
    s: Any,
    session_id: str,
    candidates: list[Any],
) -> bool:
    bucket = s._SESSION_STREAM_SUBSCRIBERS.get(session_id) or set()
    return any(candidate in bucket for candidate in candidates)


def _current_session_stream_subscribers(
    s: Any,
    session_id: str,
    candidates: list[Any],
) -> list[Any]:
    with s._SESSION_STREAM_SUBSCRIBERS_LOCK:
        bucket = s._SESSION_STREAM_SUBSCRIBERS.get(session_id) or set()
        return [candidate for candidate in candidates if candidate in bucket]


def _claim_session_detail_snapshot_slot(
    s: Any,
    session_id: str,
    candidates: list[Any],
    *,
    now: float,
    interval_seconds: float,
) -> tuple[bool, int] | None:
    """Reserve one snapshot interval only for a subscriber still in this bucket."""

    with s._SESSION_STREAM_SUBSCRIBERS_LOCK:
        if not _has_current_session_stream_subscriber_locked(s, session_id, candidates):
            return None
        with s._SESSION_STREAM_LAST_SNAPSHOT_LOCK:
            last_snapshot_at = s._SESSION_STREAM_LAST_SNAPSHOT_AT.get(session_id, 0.0)
            if last_snapshot_at and now - last_snapshot_at < interval_seconds:
                skipped_count = s._SESSION_STREAM_THROTTLED_COUNTS.get(session_id, 0) + 1
                s._SESSION_STREAM_THROTTLED_COUNTS[session_id] = skipped_count
                return False, skipped_count
            skipped_count = s._SESSION_STREAM_THROTTLED_COUNTS.pop(session_id, 0)
            s._SESSION_STREAM_LAST_SNAPSHOT_AT[session_id] = now
            return True, skipped_count


def _clear_session_detail_snapshot_slot(
    s: Any,
    session_id: str,
    candidates: list[Any],
    *,
    now: float,
) -> int | None:
    with s._SESSION_STREAM_SUBSCRIBERS_LOCK:
        if not _has_current_session_stream_subscriber_locked(s, session_id, candidates):
            return None
        with s._SESSION_STREAM_LAST_SNAPSHOT_LOCK:
            s._SESSION_STREAM_LAST_SNAPSHOT_AT[session_id] = now
            return s._SESSION_STREAM_THROTTLED_COUNTS.pop(session_id, 0)


def _encode_sse_event(event_name: str, payload: dict[str, Any], *, event_seq: int = 0) -> str:
    body = json.dumps(payload, ensure_ascii=False)
    seq = max(0, int(event_seq or 0))
    if not seq:
        # Payloads carry their own ledger watermark on the session stream.
        seq = max(0, int(payload.get("ledgerSeq") or payload.get("seq") or 0))
    if seq > 0:
        return f"id: {seq}\nevent: {event_name}\ndata: {body}\n\n"
    return f"event: {event_name}\ndata: {body}\n\n"


def parse_session_stream_last_event_id(value: str | None) -> int:
    """Parse an SSE ``Last-Event-ID`` header into a journal sequence."""

    if value is None or not value.strip():
        return 0
    try:
        parsed = int(value.strip())
    except ValueError as exc:
        raise ValueError("Last-Event-ID must be a non-negative journal sequence") from exc
    if parsed < 0:
        raise ValueError("Last-Event-ID must be a non-negative journal sequence")
    return parsed


def _session_stream_journal_event_attributes(event: Any) -> dict[str, Any]:
    sequence = max(0, int(getattr(event, "sequence", 0) or 0))
    payload = getattr(event, "payload", None)
    if not isinstance(payload, dict):
        payload = {}
    return {
        "seq": sequence,
        "eventId": str(getattr(event, "event_id", "") or "").strip(),
        "turnId": str(getattr(event, "turn_id", "") or "").strip(),
        "eventType": str(getattr(event, "event_type", "") or "").strip(),
        "status": str(getattr(event, "status", "") or "").strip(),
        "timestamp": str(getattr(event, "timestamp", "") or "").strip(),
        "payload": payload,
    }


def build_session_stream_resume(
    session_id: str,
    last_event_id: int,
) -> dict[str, Any]:
    """Build a bounded Last-Event-ID resume plan over the session journal.

    The plan covers journal events in ``(last_event_id, watermark]``. When the
    gap exceeds the bounded retention window the mode degrades to ``partial``:
    the caller falls back to a full initial payload and the client refetches
    instead of receiving a replay that silently under-covers the gap.
    """

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    from_seq = max(0, int(last_event_id or 0))
    watermark = s._session_ledger_sequence(normalized_session_id)
    plan: dict[str, Any] = {
        "sessionId": normalized_session_id,
        "resume": "replayed",
        "fromSeq": from_seq,
        "toSeq": max(0, int(watermark or 0)),
        "replayedCount": 0,
        "events": [],
    }
    if not normalized_session_id or watermark <= from_seq:
        return plan
    try:
        events = list(s._load_session_conversation_events_cached(normalized_session_id) or [])
    except Exception:
        events = []
    if not events and watermark > 0:
        # The journal is unreadable while the watermark advanced: replaying an
        # empty window must not masquerade as covered — degrade honestly.
        plan["resume"] = "partial"
        return plan
    missed = sorted(
        (
            _session_stream_journal_event_attributes(event)
            for event in events
            if from_seq < int(getattr(event, "sequence", 0) or 0) <= watermark
        ),
        key=lambda item: item["seq"],
    )
    if len(missed) > SESSION_STREAM_RESUME_MAX_EVENTS:
        # Honest degradation: replay only the newest bounded window and mark
        # the resume partial so the client refetches the authoritative body.
        missed = missed[-SESSION_STREAM_RESUME_MAX_EVENTS:]
        plan["resume"] = "partial"
    plan["events"] = missed
    plan["replayedCount"] = len(missed) if plan["resume"] == "replayed" else 0
    return plan


def _session_stream_resume_journal_payload(
    session_id: str,
    missed_event: dict[str, Any],
) -> dict[str, Any]:
    payload = missed_event.get("payload")
    frame_payload: dict[str, Any] = {
        "type": "session_journal_event",
        "sessionId": str(session_id or "").strip(),
        "seq": max(0, int(missed_event.get("seq") or 0)),
        "eventId": str(missed_event.get("eventId") or ""),
        "turnId": str(missed_event.get("turnId") or ""),
        "eventType": str(missed_event.get("eventType") or ""),
        "status": str(missed_event.get("status") or ""),
        "timestamp": str(missed_event.get("timestamp") or ""),
    }
    encoded_length = len(json.dumps(payload or {}, ensure_ascii=False, default=str))
    if encoded_length <= SESSION_STREAM_RESUME_MAX_PAYLOAD_CHARS:
        frame_payload["payload"] = payload or {}
    else:
        frame_payload["payloadTruncated"] = True
    return frame_payload


def _session_stream_resume_event_payload(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "stream_resume",
        "sessionId": str(plan.get("sessionId") or ""),
        "resume": str(plan.get("resume") or "replayed"),
        "fromSeq": max(0, int(plan.get("fromSeq") or 0)),
        "toSeq": max(0, int(plan.get("toSeq") or 0)),
        "replayedCount": max(0, int(plan.get("replayedCount") or 0)),
    }


def _session_stream_resume_frames(plan: dict[str, Any]) -> list[str]:
    """Encode one SSE frame per missed journal event plus the resume marker.

    The marker's ``toSeq`` is the journal watermark at plan time; live frames
    that follow carry ``ledgerSeq >= toSeq``, so a consumer can verify the
    replay→live handover has no gap and no overlap.
    """

    s = _service()
    session_id = str(plan.get("sessionId") or "")
    frames: list[str] = []
    for missed_event in plan.get("events") or []:
        payload = _session_stream_resume_journal_payload(session_id, missed_event)
        frames.append(
            s._encode_sse_event(
                "session_journal_event",
                payload,
                event_seq=max(0, int(missed_event.get("seq") or 0)),
            )
        )
    resume_payload = _session_stream_resume_event_payload(plan)
    frames.append(
        s._encode_sse_event(
            "stream_resume",
            resume_payload,
            event_seq=max(0, int(resume_payload.get("toSeq") or 0)),
        )
    )
    return frames


def _record_session_assistant_delta_published_event(
    *,
    session_id: str,
    turn_id: str,
    stage: str,
    elapsed_ms: int,
    subscriber_count: int,
    delivered_count: int,
    dropped_count: int,
    content_chars: int,
    thought_chars: int,
    item_id: str,
    turn_item_count: int,
    projection_mode: str,
    done: bool,
) -> None:
    s = _service()
    if subscriber_count <= 0:
        return
    try:
        s.record_runtime_scene_event(
            "conversation",
            "session_stream",
            "session.assistant_delta.published",
            level="info",
            outcome="published",
            message="Session assistant live output was published to active SSE subscribers.",
            fields={
                "sessionId": str(session_id or "").strip(),
                "turnId": str(turn_id or "").strip(),
                "stage": str(stage or "").strip(),
                "elapsedMs": max(0, int(elapsed_ms)),
                "subscriberCount": max(0, int(subscriber_count)),
                "deliveredCount": max(0, int(delivered_count)),
                "droppedCount": max(0, int(dropped_count)),
                "contentChars": max(0, int(content_chars)),
                "thoughtChars": max(0, int(thought_chars)),
                "itemId": str(item_id or "").strip(),
                "turnItemCount": max(0, int(turn_item_count)),
                # "incremental" frames patch only changed rows (O(delta));
                # "rebuild" frames ran the authority full projection; "legacy"
                # frames had no turn identity to cache against.
                "projectionMode": str(projection_mode or "legacy"),
                "done": bool(done),
            },
            lifecycle=False,
        )
    except Exception:
        return


def _record_session_detail_snapshot_published_event(
    *,
    session_id: str,
    elapsed_ms: int,
    subscriber_count: int,
    delivered_count: int,
    dropped_count: int,
    message_count: int,
    current_phase: str,
) -> None:
    s = _service()
    if subscriber_count <= 0:
        return
    try:
        s.record_runtime_scene_event(
            "conversation",
            "session_stream",
            "session.detail_snapshot.published",
            level="info",
            outcome="published",
            message="Session detail snapshot was published to active SSE subscribers.",
            fields={
                "sessionId": str(session_id or "").strip(),
                "elapsedMs": max(0, int(elapsed_ms)),
                "subscriberCount": max(0, int(subscriber_count)),
                "deliveredCount": max(0, int(delivered_count)),
                "droppedCount": max(0, int(dropped_count)),
                "messageCount": max(0, int(message_count)),
                "currentPhase": str(current_phase or "").strip(),
            },
            lifecycle=False,
        )
    except Exception:
        return


def _record_session_detail_snapshot_throttled_event(
    *,
    session_id: str,
    subscriber_count: int,
    skipped_count: int,
    current_phase: str,
    interval_ms: int,
) -> None:
    s = _service()
    if subscriber_count <= 0:
        return
    try:
        s.record_runtime_scene_event(
            "conversation",
            "session_stream",
            "session.detail_snapshot.throttled",
            level="info",
            outcome="skipped",
            message="Session detail snapshot publish was throttled for a busy session.",
            fields={
                "sessionId": str(session_id or "").strip(),
                "subscriberCount": max(0, int(subscriber_count)),
                "skippedCount": max(0, int(skipped_count)),
                "currentPhase": str(current_phase or "").strip(),
                "minIntervalMs": max(0, int(interval_ms)),
            },
            lifecycle=False,
        )
    except Exception:
        return
