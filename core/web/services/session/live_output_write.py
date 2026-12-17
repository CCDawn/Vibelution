"""Session live-output write / checkpoint bridge helpers.

Claim scope: set live overlay fields, checkpoint payload I/O wrappers used by
the hot path, and recovered live-output persistence into chat state.

Core store primitives may still live in ``live_output.py``. Late-bound facade
keeps monkeypatches stable.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from pathlib import Path
from core.web.services.session.live_output import SessionLiveOutputState

_UNSET = object()


def _service():
    from core.web.services import session_service

    return session_service


def _session_live_output_checkpoint_path(session_id: str) -> Path:
    s = _service()
    return s._ensure_session_workspace(session_id) / "live_output.json"


def _live_output_checkpoint_payload(state: SessionLiveOutputState) -> dict[str, Any]:
    s = _service()
    session_id = str(getattr(state, "session_id", "") or "").strip()
    turn_id = str(getattr(state, "turn_id", "") or "").strip()
    content = str(getattr(state, "content", "") or "")
    feedback_events = s._normalize_message_feedback_events(getattr(state, "feedback_events", []) or [])
    updated_at = str(getattr(state, "updated_at", "") or "").strip() or s._now_timestamp()
    payload = s.build_live_output_checkpoint_core_payload(
        SessionLiveOutputState(
            session_id=session_id,
            turn_id=turn_id,
            stage=str(getattr(state, "stage", "") or "").strip(),
            thought=str(getattr(state, "thought", "") or ""),
            content=content,
            mental_snapshot=s._normalize_mental_snapshot(getattr(state, "mental_snapshot", None)),
            tool_calls=s._normalize_message_tool_calls(getattr(state, "tool_calls", []) or []),
            feedback_events=feedback_events,
            context_composition=s._normalize_session_context_composition(
                getattr(state, "context_composition", None)
            ),
            llm_payload_trace=s._normalize_session_llm_payload_trace(getattr(state, "llm_payload_trace", None)),
            updated_at=updated_at,
        ),
        updated_at=updated_at,
    )
    # Facade enrichment: timeline/codex projections depend on session_service helpers.
    timeline_items = s._build_message_timeline_items(
        message_id=s._live_assistant_message_id(session_id, turn_id) if session_id else "",
        content=content,
        feedback_events=feedback_events,
        streaming=True,
        include_assistant_text=not any(
            str(event.get("kind") or "").strip() == "assistant_text"
            for event in feedback_events
        ),
    )
    if timeline_items:
        payload["timelineItems"] = timeline_items
    codex_transcript = s._build_codex_transcript_projection(
        message_id=s._live_assistant_message_id(session_id, turn_id) if session_id else "",
        content=content,
        feedback_events=feedback_events,
        tool_calls=payload.get("toolCalls") or [],
        streaming=True,
    )
    if codex_transcript:
        payload["codexTranscript"] = codex_transcript
    return payload


def _write_session_live_output_checkpoint(
    session_id: str,
    state: SessionLiveOutputState,
    *,
    force: bool = False,
) -> None:
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return
    s._write_session_live_output_checkpoint_core(
        normalized_session_id,
        checkpoint_path=s._session_live_output_checkpoint_path(normalized_session_id),
        build_payload=lambda: s._live_output_checkpoint_payload(state),
        force=force,
        interval_seconds=s._SESSION_LIVE_OUTPUT_CHECKPOINT_INTERVAL_SECONDS,
    )


def _delete_session_live_output_checkpoint(session_id: str) -> None:
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return
    s._delete_session_live_output_checkpoint_core(
        normalized_session_id,
        checkpoint_path=s._session_live_output_checkpoint_path(normalized_session_id),
    )


def _discard_session_live_output_state(session_id: str, *, turn_id: str = "") -> None:
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return
    s._discard_session_live_output_state_core(
        normalized_session_id,
        turn_id=turn_id,
        checkpoint_path=s._session_live_output_checkpoint_path(normalized_session_id),
    )


def _load_session_live_output_checkpoint(session_id: str) -> "SessionLiveOutputState | None":
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return None
    payload = s._load_session_live_output_checkpoint_payload(
        s._session_live_output_checkpoint_path(normalized_session_id)
    )
    if payload is None:
        return None
    return s._state_from_checkpoint_payload(
        normalized_session_id,
        payload,
        sanitize_thought=s._sanitize_thought_text,
        sanitize_content=lambda value: s._sanitize_message_content("assistant", value),
        normalize_mental_snapshot=s._normalize_mental_snapshot,
        normalize_tool_calls=s._normalize_message_tool_calls,
        normalize_feedback_events=s._normalize_message_feedback_events,
        normalize_context_composition=s._normalize_session_context_composition,
        normalize_llm_payload_trace=s._normalize_session_llm_payload_trace,
    )


def _persist_recovered_live_output_to_chat_state(
    session_id: str,
    turn_id: str,
    state: SessionLiveOutputState,
) -> None:
    s = _service()
    payload = s._live_output_checkpoint_payload(state)
    content = s._sanitize_message_content("assistant", payload.get("content") or "")
    thought = s._sanitize_thought_text(payload.get("thought") or "")
    tool_calls = s._normalize_message_tool_calls(payload.get("toolCalls") or [])
    feedback_events = s._normalize_message_feedback_events(payload.get("feedbackEvents") or [])
    mental_snapshot = s._normalize_mental_snapshot(payload.get("mentalSnapshot"))
    if not content and not thought and not tool_calls and not feedback_events and mental_snapshot is None:
        return
    normalized_turn_id = str(turn_id or "").strip()
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, session_id)
        if conversation is None:
            return
        if s._find_turn_scoped_assistant_message(s._session_ledger_visible_messages(session_id), normalized_turn_id) is not None:
            return
        assistant_entry = s._make_chat_message(
            "assistant",
            content,
            tool_calls,
            thought=thought,
            feedback_events=feedback_events,
            mental_snapshot=mental_snapshot,
            metadata={"turnId": normalized_turn_id},
        )
        if tool_calls:
            assistant_entry["toolCalls"] = tool_calls
        if feedback_events:
            assistant_entry["feedbackEvents"] = feedback_events
        conversation.pop("messages", None)
        conversation["last_turn_status"] = "ready"
        conversation["updated_at"] = assistant_entry["timestamp"]
        s.save_session_chat_state(s.PROJECT_ROOT, session_id, conversation)


def _build_live_output_message(session_id: str) -> dict[str, Any] | None:
    s = _service()
    with s._SESSION_LIVE_OUTPUTS_LOCK:
        state = s._SESSION_LIVE_OUTPUTS.get(session_id)
        if state is None:
            return None
        turn_id = s._live_assistant_overlay_turn_id(session_id, state.turn_id)
        stage = str(state.stage or "").strip()
        thought = str(state.thought or "").strip()
        content = str(state.content or "").strip()
        mental_snapshot = s._normalize_mental_snapshot(state.mental_snapshot)
        tool_calls = s._normalize_message_tool_calls(state.tool_calls)
        feedback_events = s._normalize_message_feedback_events(state.feedback_events)
        timestamp = str(state.updated_at or "").strip() or s._now_timestamp()
    if not thought and not content and mental_snapshot is None and not tool_calls and not feedback_events:
        return None
    message_id = s._live_assistant_message_id(session_id, turn_id)
    # Input capture may still be incremental while a provider is streaming, but
    # its public projection is one assistant turn package, never a parallel
    # content/thought/tool/timeline envelope.
    codex_transcript = s._build_codex_transcript_projection(
        message_id=message_id,
        content=content,
        feedback_events=feedback_events,
        tool_calls=tool_calls,
        streaming=True,
    )
    turn_items = s._build_session_turn_items_projection(
        session_id=session_id,
        turn_id=turn_id,
        message_id=message_id,
        content=content,
        thought=thought,
        mental_snapshot=mental_snapshot,
        codex_transcript=codex_transcript,
        done=False,
        source="session_live_overlay",
        stage=stage,
    )
    message = {
        "id": message_id,
        "role": "assistant",
        "timestamp": timestamp,
        "turnId": turn_id,
        "status": "running",
        "turnItems": turn_items,
        "metadata": {
            "kind": "session_live_overlay",
            "turnId": turn_id,
            "ledgerSeq": s._session_ledger_sequence(session_id),
        },
    }
    # ZCode turnHeader 对齐：live 阶段至少给 running + startedAt。
    turn_header = s._assistant_turn_header_fields(
        session_id,
        turn_id,
        streaming=True,
        fallback_status="running",
    )
    if turn_header:
        message.update(turn_header)
    return message


def _set_session_live_output(
    session_id: str,
    *,
    turn_id: str = "",
    stage: Any = _UNSET,
    thought: Any = _UNSET,
    content: Any = _UNSET,
    mental_snapshot: Any = _UNSET,
    tool_calls: Any = _UNSET,
    feedback_events: Any = _UNSET,
    context_composition: Any = _UNSET,
    llm_payload_trace: Any = _UNSET,
    thought_sanitized: bool = False,
    content_sanitized: bool = False,
) -> None:
    s = _service()
    requested_turn_id = str(turn_id or "").strip()
    assistant_delta_state: SessionLiveOutputState | None = None
    checkpoint_snapshot: SessionLiveOutputState | None = None
    delete_checkpoint = False
    feedback_events_changed = feedback_events is not _UNSET
    first_answer_delta = False
    # Live progress, assistant text, and tool updates already have a bounded
    # assistant_delta projection. Rebuilding the full session detail for each
    # of those updates blocks the Agent worker before the next LLM invocation.
    # Keep full snapshots for diagnostic structures that must immediately
    # reshape the visible session.  LLM payload trace is already available
    # from the in-memory live state and is persisted in the bounded checkpoint;
    # hydrating a full session detail here blocks the Agent worker before each
    # provider request.  Terminal persistence and reconnect paths still publish
    # the authoritative detail snapshot.
    publish_full_snapshot = mental_snapshot is not _UNSET
    with s._RUNNING_SESSIONS_LOCK:
        current_turn_id = s._SESSION_ACTIVE_TURN_IDS.get(session_id, "")
    if requested_turn_id and current_turn_id and requested_turn_id != current_turn_id:
        return
    output_turn_id = requested_turn_id or current_turn_id
    with s._SESSION_LIVE_OUTPUTS_LOCK:
        state = s._SESSION_LIVE_OUTPUTS.get(session_id)
        if state is None:
            state = SessionLiveOutputState(session_id=session_id, turn_id=output_turn_id)
            s._SESSION_LIVE_OUTPUTS[session_id] = state
        elif output_turn_id and state.turn_id and state.turn_id != output_turn_id:
            state = SessionLiveOutputState(session_id=session_id, turn_id=output_turn_id)
            s._SESSION_LIVE_OUTPUTS[session_id] = state
        elif output_turn_id and not state.turn_id:
            state.turn_id = output_turn_id
        previous_thought = state.thought
        previous_content = state.content
        if stage is not _UNSET:
            state.stage = str(stage or "").strip()
        if thought is not _UNSET:
            state.thought = thought if thought_sanitized else s._sanitize_thought_text(thought)
        if content is not _UNSET:
            state.content = content if content_sanitized else s._sanitize_message_content("assistant", content)
        thought_delta = ""
        content_delta = ""
        replace_thought = False
        replace_content = False
        if thought is not _UNSET:
            thought_delta, replace_thought = s._live_output_delta(previous_thought, state.thought)
        if content is not _UNSET:
            content_delta, replace_content = s._live_output_delta(previous_content, state.content)
        # First answer delta of the turn: surface the user-visible `responding`
        # stage in the UI channel (defect ⑦b — answer streaming previously kept
        # the stale thinking/working stage). Only the answer-streaming flush
        # triggers: the response batcher and the non-batcher stream proxy stamp
        # `assistant_response`, while status copy (retry/failed) carries its own
        # stage and bare content writes (commit bookkeeping, diagnostics) carry
        # none. The transport `stage` value itself is never rewritten: live
        # output stage semantics are consumed by completion reconciliation
        # (stream_capture) and diagnostics.
        first_answer_delta = bool(
            content is not _UNSET
            and stage is not _UNSET
            and str(stage or "").strip().lower() == "assistant_response"
            and str(state.content or "").strip()
            and not str(previous_content or "").strip()
        )
        if mental_snapshot is not _UNSET:
            state.mental_snapshot = s._normalize_mental_snapshot(mental_snapshot)
        if tool_calls is not _UNSET:
            state.tool_calls = s._normalize_message_tool_calls(tool_calls)
        if feedback_events is not _UNSET:
            state.feedback_events = s._normalize_message_feedback_events(feedback_events)
        if context_composition is not _UNSET:
            state.context_composition = s._normalize_session_context_composition(context_composition)
        if llm_payload_trace is not _UNSET:
            state.llm_payload_trace = s._normalize_session_llm_payload_trace(llm_payload_trace)
        state.updated_at = s._now_timestamp()
        if (
            not state.thought
            and not state.content
            and state.mental_snapshot is None
            and not state.tool_calls
            and not state.feedback_events
            and state.context_composition is None
            and state.llm_payload_trace is None
        ):
            if content is not _UNSET or thought is not _UNSET or feedback_events is not _UNSET:
                assistant_delta_state = SessionLiveOutputState(
                    session_id=state.session_id,
                    turn_id=state.turn_id,
                    stage=state.stage,
                    thought=state.thought,
                    content=state.content,
                    thought_delta=thought_delta,
                    content_delta=content_delta,
                    replace_thought=replace_thought,
                    replace_content=replace_content,
                    feedback_events=list(state.feedback_events or []),
                    updated_at=state.updated_at,
                )
            s._SESSION_LIVE_OUTPUTS.pop(session_id, None)
            delete_checkpoint = True
        elif content is not _UNSET or thought is not _UNSET or feedback_events is not _UNSET or tool_calls is not _UNSET:
            assistant_delta_state = SessionLiveOutputState(
                session_id=state.session_id,
                turn_id=state.turn_id,
                stage=state.stage,
                thought=state.thought,
                content=state.content,
                thought_delta=thought_delta,
                content_delta=content_delta,
                replace_thought=replace_thought,
                replace_content=replace_content,
                tool_calls=list(state.tool_calls or []),
                feedback_events=list(state.feedback_events or []),
                updated_at=state.updated_at,
            )
        if state.turn_id and (
            content is not _UNSET
            or thought is not _UNSET
            or tool_calls is not _UNSET
            or feedback_events is not _UNSET
            or mental_snapshot is not _UNSET
            or llm_payload_trace is not _UNSET
        ):
            checkpoint_snapshot = SessionLiveOutputState(
                session_id=state.session_id,
                turn_id=state.turn_id,
                stage=state.stage,
                thought=state.thought,
                content=state.content,
                mental_snapshot=dict(state.mental_snapshot or {}) if isinstance(state.mental_snapshot, dict) else None,
                tool_calls=list(state.tool_calls or []),
                feedback_events=list(state.feedback_events or []),
                context_composition=dict(state.context_composition or {}) if isinstance(state.context_composition, dict) else None,
                llm_payload_trace=dict(state.llm_payload_trace or {}) if isinstance(state.llm_payload_trace, dict) else None,
                updated_at=state.updated_at,
            )
    # Publish the live delta before the recovery checkpoint write.  The
    # checkpoint can touch a busy filesystem and must not delay the browser's
    # first running-tool frame.  The finally block preserves the recovery
    # guarantee even if a subscriber publish unexpectedly raises.
    try:
        if assistant_delta_state is not None:
            s._publish_session_assistant_delta(
                session_id,
                assistant_delta_state,
                include_feedback_events=feedback_events_changed,
            )
    finally:
        if delete_checkpoint:
            s._delete_session_live_output_checkpoint(session_id)
        elif checkpoint_snapshot is not None:
            s._write_session_live_output_checkpoint(session_id, checkpoint_snapshot)
    # The responding status event is emitted after the live-outputs lock is
    # released: the progress helper re-enters the state writes (feedback event)
    # and must not run under this function's lock scope. `set_stage=False`
    # keeps the transport stage semantics (assistant_response) intact while the
    # visible status row moves the projection onto `responding`.
    if first_answer_delta and output_turn_id:
        s._set_session_turn_progress_live_output(
            session_id,
            "model_responding",
            turn_id=output_turn_id,
            set_stage=False,
        )
        control = s._get_session_turn_control(session_id)
        if control is not None and control.turn_id == output_turn_id:
            from .title_generation import start_pending_title

            start_pending_title(control)
    if publish_full_snapshot:
        s._publish_session_detail_snapshot(session_id)


def _append_session_live_feedback_event(session_id: str, event: dict[str, Any], *, turn_id: str = "") -> list[dict[str, Any]]:
    s = _service()
    requested_turn_id = str(turn_id or "").strip()
    with s._RUNNING_SESSIONS_LOCK:
        current_turn_id = s._SESSION_ACTIVE_TURN_IDS.get(session_id, "")
    if requested_turn_id and current_turn_id and requested_turn_id != current_turn_id:
        return []
    output_turn_id = requested_turn_id or current_turn_id
    with s._SESSION_LIVE_OUTPUTS_LOCK:
        state = s._SESSION_LIVE_OUTPUTS.get(session_id)
        if state is None:
            state = SessionLiveOutputState(session_id=session_id, turn_id=output_turn_id)
            s._SESSION_LIVE_OUTPUTS[session_id] = state
        elif output_turn_id and state.turn_id and state.turn_id != output_turn_id:
            state = SessionLiveOutputState(session_id=session_id, turn_id=output_turn_id)
            s._SESSION_LIVE_OUTPUTS[session_id] = state
        elif output_turn_id and not state.turn_id:
            state.turn_id = output_turn_id
        sequence = max((s._coerce_nonnegative_int(item.get("sequence")) for item in state.feedback_events), default=0) + 1
        entry = {
            "sequence": sequence,
            "timestamp": s._now_timestamp(),
            **event,
        }
        duplicate_index = -1
        if str(entry.get("kind") or "").strip() == "status":
            name = str(entry.get("name") or "").strip()
            state.feedback_events = s._close_previous_running_status_events(state.feedback_events, name)
            for index, existing in enumerate(state.feedback_events):
                if existing.get("kind") == "status" and str(existing.get("name") or "").strip() == name:
                    duplicate_index = index
                    break
        if duplicate_index >= 0:
            previous = dict(state.feedback_events[duplicate_index])
            state.feedback_events[duplicate_index] = {
                **previous,
                **entry,
                "sequence": previous.get("sequence") or entry["sequence"],
            }
        else:
            state.feedback_events.append(entry)
        state.feedback_events = s._normalize_message_feedback_events(state.feedback_events)[-120:]
        state.updated_at = s._now_timestamp()
        return list(state.feedback_events)


def _set_session_llm_payload_trace_live_output(
    session_id: str,
    trace: Any,
    *,
    turn_id: str = "",
) -> None:
    s = _service()
    s._set_session_live_output(session_id, turn_id=turn_id, llm_payload_trace=trace)


# Internal pipeline stages collapse onto this small set of user-visible
# progress states.  The original stage stays on lifecycle/trace events
# (`progressStage`) for diagnostics, but the UI channel only carries the
# coarse state so future internal stages never leak as extra status rows.
_SESSION_USER_VISIBLE_PROGRESS_STAGES = {
    "context_prepare": "working",
    "agent_prepare": "working",
    "history_restore": "working",
    "followup_prepare": "working",
    "model_request": "thinking",
    "model_thinking": "thinking",
    "model_responding": "responding",
    "queued": "queued",
}


def _set_session_turn_progress_live_output(
    session_id: str,
    stage: str,
    *,
    turn_id: str = "",
    set_stage: bool = True,
    queue_note: str = "",
) -> None:
    s = _service()
    language = s.get_web_language()
    stage_key = str(stage or "").strip().lower()
    visible_stage = _SESSION_USER_VISIBLE_PROGRESS_STAGES.get(stage_key, "working")
    content = {
        "queued": queue_note
        or s.text_for(
            language,
            zh="排队中，等待空闲槽位...",
            en="Queued; waiting for a free slot...",
        ),
        "thinking": s.text_for(
            language,
            zh="等待模型响应...",
            en="Waiting for the model...",
        ),
        "responding": s.text_for(
            language,
            zh="正在生成回答...",
            en="Generating the answer...",
        ),
    }.get(
        visible_stage,
        s.text_for(
            language,
            zh="正在处理...",
            en="Working...",
        ),
    )
    feedback_events = s._append_session_live_feedback_event(
        session_id,
        {
            "kind": "status",
            "status": "running",
            "name": visible_stage,
            "summary": s.trim_lines(content, max_lines=2),
            "resultPreview": content,
            "metadata": {"queueNote": queue_note} if queue_note else {},
        },
        turn_id=turn_id,
    )
    capture = s._active_session_turn_capture(session_id, turn_id)
    if capture is not None:
        capture.note_status_event(visible_stage, content, status="running", name=visible_stage)
        feedback_events = list(capture.feedback_events)
    s._set_session_live_output(
        session_id,
        turn_id=turn_id,
        # `set_stage=False` appends the visible status row without rewriting the
        # transport stage (used by the first-answer-delta responding emit).
        stage=visible_stage if set_stage else _UNSET,
        feedback_events=feedback_events,
    )
    # Cosmetic progress is already checkpointed by the live-output channel.  Keep
    # durable WorkRun writes for retry/failure/tool-error and terminal transitions.
    s._record_session_turn_lifecycle_event(
        session_id,
        f"ui_progress_{stage_key or 'waiting'}",
        turn_id=turn_id,
        outcome="running",
        fields={
            "progressStage": stage_key,
            "visibleStage": visible_stage,
            "messageLength": len(content),
        },
    )


def _set_session_llm_status_live_output(
    session_id: str,
    status: str,
    *,
    turn_id: str = "",
    fields: dict[str, Any] | None = None,
) -> None:
    s = _service()
    language = s.get_web_language()
    status_key = str(status or "").strip().lower()
    data = fields if isinstance(fields, dict) else {}
    attempt = s._coerce_nonnegative_int(data.get("attempt"))
    max_attempts = s._coerce_nonnegative_int(data.get("max_attempts") or data.get("maxAttempts"))
    category = str(data.get("category") or data.get("reason") or "").strip()
    close_code = s._coerce_nonnegative_int(data.get("closeCode") or data.get("close_code"))
    close_reason = s.trim_lines(str(data.get("closeReason") or data.get("close_reason") or "").strip(), max_lines=1)
    fallback_transport = str(data.get("fallbackTransport") or data.get("fallback_transport") or "").strip()
    transport_detail = close_reason or (f"WebSocket {close_code}" if close_code else "")
    feedback_status = "running"
    feedback_name = status_key or "status"
    feedback_error = ""
    failure_class = ""

    if status_key == "concurrency_waiting":
        # 显式限流时的排队提示：用户必须知道"没反应"是因为在等槽位，而不是
        # 模型在思考。字段来自 client 的 llm_status payload。
        waited_ms = s._coerce_nonnegative_int(data.get("waitedMs") or data.get("waited_ms"))
        limit = s._coerce_nonnegative_int(data.get("limit"))
        budget_ms = s._coerce_nonnegative_int(data.get("waitBudgetMs") or data.get("wait_budget_ms"))
        waited_seconds = max(0, int(waited_ms // 1000))
        remaining_seconds = max(0, int(budget_ms // 1000) - waited_seconds)
        limit_line = (
            s.text_for(language, zh=f"当前通道上限 {limit} 个并发。", en=f"Route limit: {limit} concurrent. ")
            if limit
            else ""
        )
        budget_line = (
            s.text_for(language, zh=f"最多再等 {remaining_seconds} 秒。", en=f"Up to {remaining_seconds}s left. ")
            if budget_ms
            else ""
        )
        content = s.text_for(
            language,
            zh=f"正在排队等待模型通道...\n已等待 {waited_seconds} 秒。{limit_line}{budget_line}本轮请求尚未发出。",
            en=(
                f"Waiting for a model route slot...\n{waited_seconds}s elapsed. "
                f"{limit_line}{budget_line}The request has not been sent yet."
            ),
        )
        stage = "model_queue"
        feedback_name = "model_queue"
    elif status_key == "retrying":
        attempt_line = (
            s.text_for(language, zh=f"第 {attempt}/{max_attempts} 次", en=f"attempt {attempt}/{max_attempts}")
            if attempt and max_attempts
            else s.text_for(language, zh="正在重试", en="retrying")
        )
        reason_line = category or s.text_for(language, zh="上游连接暂时不稳定", en="temporary upstream connection issue")
        content = s.text_for(
            language,
            zh=f"模型连接正在重试...\n{attempt_line}；原因：{reason_line}。本轮仍在继续，请不要重复提交。",
            en=f"Retrying the model connection...\n{attempt_line}; reason: {reason_line}. This turn is still running.",
        )
        stage = "model_retry"
        feedback_name = "model_retry"
    elif status_key == "retry_recovered":
        content = s.text_for(
            language,
            zh="模型连接已恢复，本轮继续完成。",
            en="The model connection recovered and this turn is continuing.",
        )
        stage = "model_retry"
        feedback_status = "recovered"
        feedback_name = "model_retry"
    elif status_key == "transport_degraded":
        content = s.text_for(
            language,
            zh="模型连接中断，正在恢复。",
            en="The model connection was interrupted and is recovering.",
        )
        stage = "model_transport"
        feedback_status = "degraded"
        feedback_name = "model_transport"
        feedback_error = transport_detail or category
        failure_class = category or "provider_transport_unavailable"
    elif status_key == "transport_fallback":
        target = fallback_transport.upper() if fallback_transport else "HTTP"
        content = s.text_for(
            language,
            zh=f"WebSocket 暂时不可用，正在切换到 {target}。",
            en=f"WebSocket is temporarily unavailable; switching to {target}.",
        )
        stage = "model_transport"
        feedback_status = "degraded"
        feedback_name = "model_transport"
        feedback_error = transport_detail or category
        failure_class = category or "provider_transport_unavailable"
    elif status_key == "transport_recovered":
        target = fallback_transport.upper() if fallback_transport else "HTTP"
        content = s.text_for(
            language,
            zh=f"连接已恢复。\n已从 WebSocket 切换到 {target}。",
            en=f"Connection recovered.\nSwitched from WebSocket to {target}.",
        )
        stage = "model_transport"
        feedback_status = "recovered"
        feedback_name = "model_transport"
    elif status_key == "failed":
        reason_line = category or s.text_for(language, zh="模型调用失败", en="model call failed")
        attempt_line = (
            s.text_for(language, zh=f"已重试 {attempt}/{max_attempts} 次。", en=f"Retried {attempt}/{max_attempts} times. ")
            if attempt and max_attempts
            else ""
        )
        hint_line = (
            s.text_for(language, zh="\n请检查网络连接或代理端口是否可用。", en="\nCheck the network connection or proxy port.")
            if category == "network_error"
            else ""
        )
        content = s.text_for(
            language,
            zh=f"模型请求失败。\n原因：{reason_line}。{attempt_line}{hint_line}",
            en=f"The model request failed.\nReason: {reason_line}.{attempt_line}{hint_line}",
        )
        stage = "model_failed"
        feedback_status = "failed"
    else:
        return

    feedback_event = {
        "kind": "status",
        "status": feedback_status if status_key != "failed" else "failed",
        "name": feedback_name,
        "summary": s.trim_lines(content, max_lines=2),
        "resultPreview": content,
        "error": feedback_error,
        "failureClass": failure_class,
        "transportStatus": status_key if status_key.startswith("transport_") else "",
    }
    # Structured retry identity: the live status note renders "第 N/M 次" from
    # these fields, and the provider-failure persist builds the retry trail.
    if status_key in {"retrying", "failed"} and attempt and max_attempts:
        feedback_event["attempt"] = attempt
        feedback_event["maxAttempts"] = max_attempts
        if category:
            feedback_event["category"] = category
    feedback_events = s._append_session_live_feedback_event(
        session_id,
        feedback_event,
        turn_id=turn_id,
    )
    capture = s._active_session_turn_capture(session_id, turn_id)
    if capture is not None:
        capture.note_status_event(
            status_key or stage,
            content,
            status=feedback_status if status_key != "failed" else "failed",
            name=feedback_name,
        )
        for existing in capture.feedback_events:
            if existing.get("kind") == "status" and str(existing.get("name") or "").strip() == feedback_name:
                existing.update(feedback_event)
                break
        feedback_events = list(capture.feedback_events)
    live_output_fields: dict[str, Any] = {
        "turn_id": turn_id,
        "stage": stage,
        "feedback_events": feedback_events,
    }
    if not status_key.startswith("transport_") and status_key != "retry_recovered":
        live_output_fields["content"] = content
    s._set_session_live_output(session_id, **live_output_fields)
    s._touch_chat_turn_work_run(session_id=session_id, turn_id=turn_id, stage=stage, summary=s.trim_lines(content, max_lines=1))
    s._record_session_turn_lifecycle_event(
        session_id,
        f"llm_status_{status_key}",
        turn_id=turn_id,
        outcome=(
            "failed"
            if status_key == "failed"
            else "recovered"
            if feedback_status == "recovered"
            else "running"
        ),
        fields={
            "llmStatus": status_key,
            "attempt": attempt,
            "maxAttempts": max_attempts,
            "category": s.trim_lines(category, max_lines=1),
            "closeCode": close_code,
            "closeReason": close_reason,
            "fallbackTransport": fallback_transport,
            "messageLength": len(content),
        },
    )


def _set_session_model_thinking_live_output(session_id: str, *, turn_id: str = "", thought_chars: int = 0) -> None:
    s = _service()
    live_state = s._snapshot_session_live_output(session_id)
    thinking_visible = live_state is not None and str(live_state.stage or "").strip() == "thinking"
    if not thinking_visible:
        s._set_session_turn_progress_live_output(session_id, "model_thinking", turn_id=turn_id)
    event_status = "reasoning" if max(0, int(thought_chars or 0)) > 0 else "server_thinking"
    if event_status == "reasoning" and thinking_visible:
        # Thought deltas after the thinking stage is visible: keep the UI clean
        # without spamming lifecycle events.
        return
    s._record_session_turn_lifecycle_event(
        session_id,
        "llm_status_reasoning" if event_status == "reasoning" else "llm_status_server_thinking",
        turn_id=turn_id,
        outcome="running",
        fields={
            "llmStatus": event_status,
            "thoughtChars": max(0, int(thought_chars or 0)),
        },
    )
