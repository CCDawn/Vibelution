"""Session UI stream capture (batching + journal tool/delta hooks).

Claim scope: live UI capture of thought/response/tools into SessionTurnCapture,
batching to live_output, and journal assistant_delta_committed / tool events.
Do not put SSE transport, session_detail publish, or submit/worker orchestration here.

Bodies late-bind ``session_service`` for sanitizers, live_output, and journal helpers
so facade monkeypatches remain effective.

Capture invariants（回归保护清单，行为测试见 tests/test_stream_capture_invariants.py）:
1. feedback sequence 单一计数器严格递增且唯一（_append_feedback_event /
   reserve_feedback_sequence）；_last_committed_thought_sequence 经 max 合并单调不减
   （mark_thought_events_committed）；uncommitted 恰为 sequence > 水位的 thought 事件
   （uncommitted_thought_events）。
2. note_thought 驱动下 self.thought 单调前缀延伸，非空 _latest_thought_text 恒为
   self.thought 的后缀（_resolve_thought_text_update）。
3. thought 判重仅在归一化后完全相等，或双方 >=48 字符且包含比 >=85% 时生效；
   判重只把 _pending_related_thought_sequence 指回旧段，不改 feedback_events /
   已提交 journal（_is_repeated_recorded_thought）。
4. mark_content_committed 后 _committed_content_length == len(sanitize(content))；
   流式快照单调不减时恒有 _committed_content_length <= len(sanitize(content))，
   快照长度回退由 uncommitted_content_segment 的 clamp 兜底（依赖 sanitize 幂等）。
5. reset_stream_restart_boundary 只丢弃 in-progress 状态（仍 running 的最新未提交
   thought 事件、thought/content 累积、_committed_content_length、running 工具条目
   及其 running 反馈事件），保留已提交水位与已完成工具历史；去重记忆
   _last_recorded_thought_* 仅在指向被移除的 running thought 时重置——provider
   重试不双写已提交 journal。
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from core.chat.chat_task_types import trim_lines
from core.chat.turn_journal import TurnJournalPostTerminalWriteError
from core.web.services.session.turn_diagnostics import (
    _heartbeat_chat_turn_work_run,
)


def _service():
    """Late-bound facade module (avoids import cycles at package import time)."""

    from core.web.services import session_service

    return session_service


def _record_capture_late_write_dropped(
    session_id: str,
    turn_id: str,
    *,
    event_type: str,
    source: str,
) -> None:
    """Record that a settled turn rejected a late capture write.

    Dropping is expected during restart reconciliation or stop races; telemetry
    keeps the race visible without turning an already-settled turn into a failure.
    """

    s = _service()
    try:
        s.record_runtime_scene_event(
            "conversation",
            "capture_write_dropped",
            "chat.capture.write_dropped",
            level="warning",
            outcome="discarded",
            message="Capture write arrived after the turn terminal event and was dropped.",
            fields={
                "reason": "post_terminal_write",
                "sessionId": session_id,
                "turnId": turn_id,
                "eventType": event_type,
                "source": source,
            },
        )
    except Exception:
        pass


def _append_capture_journal_event(
    session_id: str,
    turn_id: str,
    event_type: str,
    *,
    source: str,
    **kwargs: Any,
) -> bool:
    """Append one capture-owned journal event, dropping late writes on settled turns.

    A turn terminal written by restart reconciliation or a stop request settles the
    ledger while capture may still be committing. That arrival is a race, not a
    journal bug, so the late event is dropped and reported instead of escalating
    into ``turn_failed`` (which would leave the turn with two terminal events).

    Returns ``True`` when the event was handed to the journal, ``False`` when it
    was dropped because the turn had already settled.
    """

    s = _service()
    try:
        s._append_session_conversation_event(
            session_id,
            turn_id,
            event_type,
            source=source,
            **kwargs,
        )
    except TurnJournalPostTerminalWriteError:
        _record_capture_late_write_dropped(
            session_id,
            turn_id,
            event_type=event_type,
            source=source,
        )
        return False
    return True


def _append_capture_turn_outcome(
    session_id: str,
    turn_id: str,
    outcome: Any,
) -> bool:
    """Commit a canonical outcome unless the turn already settled."""

    s = _service()
    try:
        s.append_conversation_turn_outcome(s.PROJECT_ROOT, session_id, turn_id, outcome)
    except TurnJournalPostTerminalWriteError:
        _record_capture_late_write_dropped(
            session_id,
            turn_id,
            event_type="canonical_turn_outcome",
            source="session_ui_capture_llm_response",
        )
        return False
    return True


_SESSION_UI_CAPTURE_LOCK = threading.Lock()
_SESSION_UI_CAPTURE_CONTEXT: ContextVar[dict[str, Any]] = ContextVar(
    "vibelution_session_ui_capture_context",
    default={},
)

_SESSION_UI_CAPTURE_RESPONSE_BATCH_MIN_CHARS = 24

# ZCode 协议合帧窗口是 30ms（continuous profile flushWindowMs=30，coalesce 保证
# 合并后终态与逐条投递一致）；批量窗对齐 30ms 后最坏每帧只付一个窗口的固定延迟，
# 不再叠加 120ms。字符阈值保留：快速流按下限即时冲刷（零附加延迟，冲刷更密只
# 是帧更小，前端 rAF 调度器 smooth 每帧渲染一帧、积压≥8 或最老≥120ms 才追帧，
# 天然合批不产生新抖动），窗口只兜慢速流的延迟上界；latency_min_chars=8 保持
# 对 1-2 字符碎片冲刷的抑制。
_SESSION_UI_CAPTURE_RESPONSE_BATCH_MAX_LATENCY_SECONDS = 0.03

_SESSION_UI_CAPTURE_RESPONSE_BATCH_LATENCY_MIN_CHARS = 8

_SESSION_UI_CAPTURE_THOUGHT_BATCH_MIN_CHARS = 24

_SESSION_UI_CAPTURE_THOUGHT_BATCH_MAX_LATENCY_SECONDS = 0.03

_SESSION_UI_CAPTURE_THOUGHT_BATCH_LATENCY_MIN_CHARS = 8

@dataclass
class SessionTurnCapture:
    """Collect live UI breadcrumbs so the web session can replay them."""

    session_id: str
    turn_id: str = ""
    thought: str = ""
    content: str = ""
    mental_state: dict[str, str] = field(default_factory=dict)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    feedback_events: list[dict[str, Any]] = field(default_factory=list)
    model_invocation_receipt_context: dict[str, Any] | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    challenge_receipt_failure_code: str = field(
        default="",
        repr=False,
        compare=False,
    )
    _next_feedback_sequence: int = 1
    _latest_thought_sequence: int = 0
    _latest_thought_text: str = ""
    _last_recorded_thought_sequence: int = 0
    _last_recorded_thought_text: str = ""
    _last_committed_thought_sequence: int = 0
    _pending_related_thought_sequence: int = 0
    _evicted_thought_events: list[dict[str, Any]] = field(default_factory=list)
    _tool_loop_call_count: int = 0
    _tool_loop_failure_count: int = 0
    _tool_loop_last_failure: str = ""
    _committed_content_length: int = 0
    _latest_tool_feedback_sequence: int = 0
    _thought_summary_prefix: str = field(default="", repr=False, compare=False)
    _thought_summary_value: str = field(default="", repr=False, compare=False)
    _turn_mismatch_discard_recorded: bool = False
    _display_order_item_ids: set[str] = field(default_factory=set, repr=False)
    _native_thought_item_id: str = ""
    _native_response_item_id: str = ""
    _display_content_offset: int = 0
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False, compare=False)

    def note_protocol_item(self, event: Any) -> None:
        """Persist one content-free creation anchor before the first UI delta."""
        item_id = str(getattr(event, "item_id", "") or "").strip()
        if (
            not item_id
            or str(getattr(event, "session_id", "") or "").strip() != self.session_id
            or str(getattr(event, "turn_id", "") or self.turn_id).strip() != self.turn_id
            or item_id in self._display_order_item_ids
        ):
            return
        event_kind = str(getattr(event, "kind", "") or "")
        call_id = str(getattr(event, "call_id", "") or "").strip()
        if event_kind == "reasoning_delta" and getattr(event, "text", ""):
            kind = "reasoning"
        elif event_kind in {"answer_delta", "commentary_delta", "interim_text_delta"} and getattr(event, "text", ""):
            kind = "agent_message"
        elif call_id and event_kind in {"tool_call_started", "tool_arguments_delta", "tool_call_ready"}:
            kind = "tool_call"
        else:
            return
        s = _service()
        projection_item_id = ""
        if kind == "reasoning":
            if self._native_thought_item_id and self._native_thought_item_id != item_id:
                self.close_latest_thought_boundary()
            self._native_thought_item_id = item_id
            feedback_sequence = self._latest_thought_sequence or self._next_feedback_sequence
            projection_item_id = f"{s._session_turn_item_base_id(self.session_id, self.turn_id)}-reasoning-{feedback_sequence}"
        elif kind == "agent_message":
            self._native_response_item_id = item_id
            self._display_content_offset = len(self.content)
        self._display_order_item_ids.add(item_id)
        from .turn_steer import record_display_item_started

        record_display_item_started(
            self.session_id, self.turn_id, item_id=item_id, kind=kind,
            projection_item_id=projection_item_id, call_id=call_id, content_offset=len(self.content),
        )

    def rebase_protocol_content(self) -> None:
        """A done/clear replacement starts at zero, unlike cumulative deltas."""
        if not self._native_response_item_id or self._display_content_offset <= 0:
            return
        from .turn_steer import record_display_content_rebased

        self._display_content_offset = 0
        try:
            record_display_content_rebased(
                self.session_id, self.turn_id, item_id=self._native_response_item_id,
            )
        except Exception:
            # Display bookkeeping must not interrupt an authoritative response.
            pass

    def note_thought(self, text: str) -> None:
        s = _service()
        cleaned = s._sanitize_thought_delta_text(text)
        if cleaned:
            self._note_cleaned_thought(cleaned)

    def _note_cleaned_thought(self, cleaned: str) -> None:
        if not cleaned:
            return
        previous_total = self.thought
        previous_segment = self._latest_thought_text if self._latest_thought_sequence else ""
        if previous_total and not previous_segment and cleaned == previous_total:
            self._mark_repeated_thought_after_boundary()
            return
        next_total, next_text = self._resolve_thought_text_update(cleaned, previous_total, previous_segment)
        if not next_text:
            return
        if not previous_segment and self._is_repeated_recorded_thought(next_text):
            self._mark_repeated_thought_after_boundary()
            return
        if previous_segment and next_text == previous_segment:
            self.thought = next_total
            return
        self.thought = next_total
        self._latest_thought_text = next_text
        self._pending_related_thought_sequence = 0
        if self._latest_thought_sequence:
            self._update_latest_thought_event(next_text)
            self._remember_recorded_thought(self._latest_thought_sequence, next_text)
        else:
            self._latest_thought_sequence = self._append_feedback_event(
                {
                    "kind": "thought",
                    "status": "running",
                    "revision": 0,
                    "summary": trim_lines(next_text, max_lines=2),
                    "resultPreview": next_text,
                }
            )
            self._remember_recorded_thought(self._latest_thought_sequence, next_text)

    def _mark_repeated_thought_after_boundary(self) -> None:
        s = _service()
        if self._last_recorded_thought_sequence:
            self._pending_related_thought_sequence = self._last_recorded_thought_sequence

    def _remember_recorded_thought(self, sequence: int, text: str) -> None:
        s = _service()
        if sequence > 0 and text:
            self._last_recorded_thought_sequence = sequence
            self._last_recorded_thought_text = text

    def _is_repeated_recorded_thought(self, text: str) -> bool:
        s = _service()
        previous = self._normalize_thought_for_dedupe(self._last_recorded_thought_text)
        current = self._normalize_thought_for_dedupe(text)
        if not previous or not current:
            return False
        if current == previous:
            return True
        if len(current) < 48 or len(previous) < 48:
            return False
        if current in previous or previous in current:
            shorter = min(len(current), len(previous))
            longer = max(len(current), len(previous))
            return shorter >= int(longer * 0.85)
        return False

    @staticmethod
    def _normalize_thought_for_dedupe(text: str) -> str:
        s = _service()
        return re.sub(r"\s+", " ", str(text or "")).strip()

    def _resolve_thought_text_update(self, cleaned: str, previous_total: str, previous_segment: str) -> tuple[str, str]:
        s = _service()
        if not previous_total:
            return cleaned, cleaned
        if cleaned.startswith(previous_total):
            suffix = cleaned[len(previous_total):]
            if previous_segment:
                return cleaned, f"{previous_segment}{suffix}" if suffix else previous_segment
            return cleaned, suffix
        if previous_segment and cleaned.startswith(previous_segment):
            if previous_total.endswith(previous_segment):
                next_total = f"{previous_total[:-len(previous_segment)]}{cleaned}"
            else:
                next_total = f"{previous_total}{cleaned}"
            return next_total, cleaned
        next_total = f"{previous_total}{cleaned}"
        next_segment = f"{previous_segment}{cleaned}" if previous_segment else cleaned
        return next_total, next_segment

    def _thought_summary_for(self, text: str) -> str:
        prefix = self._thought_summary_prefix
        if prefix and text.startswith(prefix):
            return self._thought_summary_value
        summary = trim_lines(text, max_lines=2)
        sealed = _sealed_two_line_prefix(text)
        if sealed:
            self._thought_summary_prefix = sealed
            self._thought_summary_value = summary
        else:
            self._thought_summary_prefix = ""
            self._thought_summary_value = ""
        return summary

    def _update_latest_thought_event(self, text: str) -> None:
        s = _service()
        summary = self._thought_summary_for(text)
        for index in range(len(self.feedback_events) - 1, -1, -1):
            latest = self.feedback_events[index]
            if (
                latest.get("kind") == "thought"
                and s._coerce_nonnegative_int(latest.get("sequence")) == self._latest_thought_sequence
            ):
                updated = dict(latest)
                updated["status"] = "running"
                updated["revision"] = s._coerce_nonnegative_int(latest.get("revision")) + 1
                updated["summary"] = summary
                updated["resultPreview"] = text
                updated["timestamp"] = s._now_timestamp()
                self.feedback_events[index] = updated
                return

    def complete_latest_thought_segment(self) -> None:
        """Close only the active reasoning segment without collapsing turn history."""

        s = _service()
        with self._lock:
            if self._latest_thought_sequence <= 0:
                return
            for index in range(len(self.feedback_events) - 1, -1, -1):
                latest = self.feedback_events[index]
                if (
                    latest.get("kind") == "thought"
                    and s._coerce_nonnegative_int(latest.get("sequence")) == self._latest_thought_sequence
                ):
                    status = str(latest.get("status") or "").strip().lower()
                    if status not in {"completed", "done", "success", "failed"}:
                        updated = dict(latest)
                        updated["status"] = "completed"
                        updated["revision"] = s._coerce_nonnegative_int(latest.get("revision")) + 1
                        updated["timestamp"] = s._now_timestamp()
                        self.feedback_events[index] = updated
                    return

    def close_latest_thought_boundary(self) -> None:
        """Complete the current segment and make the next delta allocate a new item."""

        self.complete_latest_thought_segment()
        with self._lock:
            if self._latest_thought_sequence > 0:
                self._pending_related_thought_sequence = self._latest_thought_sequence
            self._latest_thought_sequence = 0
            self._latest_thought_text = ""

    def uncommitted_thought_events(self) -> list[dict[str, Any]]:
        s = _service()
        with self._lock:
            candidates = sorted(
                [*self.feedback_events, *self._evicted_thought_events],
                key=lambda event: s._coerce_nonnegative_int(event.get("sequence")),
            )
            return [
                dict(event)
                for event in candidates
                if event.get("kind") == "thought"
                and s._coerce_nonnegative_int(event.get("sequence")) > self._last_committed_thought_sequence
            ]

    def mark_thought_events_committed(self, sequence: int) -> None:
        s = _service()
        with self._lock:
            self._last_committed_thought_sequence = max(
                self._last_committed_thought_sequence,
                s._coerce_nonnegative_int(sequence),
            )

    def clear_thought(self) -> None:
        s = _service()
        self.thought = ""

    def note_content(self, text: str) -> None:
        s = _service()
        cleaned = s._sanitize_message_content("assistant", text)
        if cleaned:
            self.content = cleaned

    def uncommitted_content_segment(self) -> str:
        s = _service()
        content = s._sanitize_message_content("assistant", self.content)
        if not content:
            return ""
        committed_length = max(0, min(int(self._committed_content_length or 0), len(content)))
        return content[committed_length:].strip()

    def mark_content_committed(self) -> None:
        s = _service()
        self._committed_content_length = len(s._sanitize_message_content("assistant", self.content))

    def reserve_feedback_sequence(self) -> int:
        s = _service()
        with self._lock:
            sequence = self._next_feedback_sequence
            self._next_feedback_sequence += 1
            return sequence

    def clear_content(self) -> None:
        s = _service()
        self.rebase_protocol_content()
        self.content = ""
        self._committed_content_length = 0

    def reset_stream_restart_boundary(self) -> None:
        """Drop in-progress stream state when the LLM stream restarts a retry.

        LLM client 在 partial emission 后重试会整段重生成；capture 的追加语义
        若不重置边界，会把新 attempt 的内容拼在失败 attempt 的残段之后（转写
        与 UI 出现重复断裂内容，对齐消费端按边界去重的成熟实践）。只清未提交
        的进行中边界：已提交的 journal 历史、已完成/已失败的工具调用与对应
        journal 事件保持不变，最终 persist 的仍是成功 attempt 的完整结果。
        """

        s = _service()
        with self._lock:
            latest_thought_sequence = self._latest_thought_sequence
            if (
                latest_thought_sequence > 0
                and latest_thought_sequence > self._last_committed_thought_sequence
            ):
                self.feedback_events = [
                    event
                    for event in self.feedback_events
                    if not (
                        event.get("kind") == "thought"
                        and s._coerce_nonnegative_int(event.get("sequence")) == latest_thought_sequence
                    )
                ]
            self._latest_thought_sequence = 0
            self._latest_thought_text = ""
            self._pending_related_thought_sequence = 0
            if (
                latest_thought_sequence > 0
                and self._last_recorded_thought_sequence == latest_thought_sequence
            ):
                # 去重记忆仍指向被移除的进行中 thought：不清掉会把重试 attempt
                # 重生成的相似推理误判为重复而整个丢弃（内容丢失）。
                self._last_recorded_thought_sequence = 0
                self._last_recorded_thought_text = ""
            self.thought = ""
            # 与 clear_content 同语义：新 attempt 从零累积。
            self.clear_content()
            # 失败 attempt 发出的仍处于 running 的工具调用不可能再被执行（工具
            # 执行发生在两次 invocation 之间，不跨同一 invocation 的 attempt），
            # 从 live 边界摘除；新 attempt 的工具调用事件会重新进入。
            stale_running_call_ids = {
                str(entry.get("callId") or "").strip()
                for entry in self.tool_calls
                if s._normalize_tool_call_status(entry.get("status"), default="running") == "running"
                and str(entry.get("callId") or "").strip()
            }
            if stale_running_call_ids:
                self.tool_calls = [
                    entry
                    for entry in self.tool_calls
                    if s._normalize_tool_call_status(entry.get("status"), default="running") != "running"
                ]
                self.feedback_events = [
                    event
                    for event in self.feedback_events
                    if not (
                        event.get("kind") == "tool"
                        and str(event.get("callId") or "").strip() in stale_running_call_ids
                        and s._normalize_tool_call_status(event.get("status"), default="running") == "running"
                    )
                ]

    def note_mental_state(self, *, mood: str = "", feeling: str = "", whisper: str = "") -> None:
        s = _service()
        self.mental_state = {
            "mood": str(mood or "").strip(),
            "feeling": str(feeling or "").strip(),
            "whisper": str(whisper or "").strip(),
        }
        summary = trim_lines(
            self.mental_state.get("feeling") or self.mental_state.get("whisper") or self.mental_state.get("mood") or "",
            max_lines=2,
        )
        if summary:
            self._append_feedback_event(
                {
                    "kind": "mental",
                    "status": "running",
                    "summary": summary,
                }
            )

    def note_status_event(self, stage: str, summary: str, *, status: str = "running", name: str = "") -> None:
        s = _service()
        stage_key = str(stage or "").strip().lower()
        cleaned_summary = trim_lines(summary or "", max_lines=3)
        if not stage_key and not cleaned_summary:
            return
        status_name = str(name or stage_key or "status").strip()
        self.feedback_events = s._close_previous_running_status_events(self.feedback_events, status_name)
        for existing in self.feedback_events:
            if existing.get("kind") == "status" and existing.get("name") == status_name:
                existing["status"] = s._normalize_tool_call_status(status, default="running")
                if cleaned_summary:
                    existing["summary"] = cleaned_summary
                    existing["resultPreview"] = cleaned_summary
                existing["timestamp"] = s._now_timestamp()
                return
        self._append_feedback_event(
            {
                "kind": "status",
                "status": s._normalize_tool_call_status(status, default="running"),
                "name": status_name,
                "summary": cleaned_summary or stage_key,
                "resultPreview": cleaned_summary or stage_key,
            }
        )

    def note_tool_event(
        self,
        name: str,
        status: str,
        summary: str = "",
        *,
        call_id: str = "",
        arguments: dict[str, Any] | None = None,
        result: Any = "",
        error: Any = "",
        duration_ms: Any = None,
        timeout_seconds: Any = None,
        transport_status: Any = None,
        semantic_status: Any = None,
        failure_class: Any = None,
        exit_code: Any = None,
        timed_out: Any = None,
        result_kind: Any = None,
        truncated: Any = None,
        original_length: Any = None,
        event_at_epoch_ms: Any = None,
    ) -> None:
        s = _service()
        tool_name = str(name or "").strip()
        if not tool_name:
            return
        self.complete_latest_thought_segment()
        normalized_call_id = str(call_id or "").strip()
        entry = {
            "name": tool_name,
            "status": s._normalize_tool_call_status(semantic_status or status, default="running"),
            "revision": 0,
            "createdAt": s._now_timestamp(),
            "updatedAt": s._now_timestamp(),
        }
        if normalized_call_id:
            entry["callId"] = normalized_call_id
        exact_start_epoch_ms = s._coerce_tool_number(event_at_epoch_ms)
        if entry["status"] == "running" and exact_start_epoch_ms is not None:
            entry["executionStartedAtEpochMs"] = exact_start_epoch_ms
        cleaned_summary = trim_lines(summary or "", max_lines=2)
        if cleaned_summary:
            entry["summary"] = cleaned_summary
        safe_arguments = s._safe_tool_argument_details(arguments or {})
        if safe_arguments:
            entry["arguments"] = safe_arguments
        result_preview = s._trim_tool_detail_text(result, max_chars=1200, max_lines=10)
        if result_preview:
            entry["resultPreview"] = result_preview
            entry["resultType"] = type(result).__name__
            entry["resultLength"] = len(str(result or ""))
        error_preview = s._trim_tool_detail_text(error, max_chars=1200, max_lines=10)
        if error_preview:
            entry["error"] = error_preview
        numeric_duration = s._coerce_tool_number(duration_ms)
        if numeric_duration is not None:
            entry["durationMs"] = numeric_duration
        numeric_timeout = s._coerce_tool_number(timeout_seconds)
        if numeric_timeout is not None:
            entry["timeoutSeconds"] = numeric_timeout
        s._copy_tool_result_fact_fields(
            {
                "transportStatus": transport_status,
                "semanticStatus": semantic_status,
                "failureClass": failure_class,
                "exitCode": exit_code,
                "timedOut": timed_out,
                "resultKind": result_kind,
                "truncated": truncated,
                "originalLength": original_length,
            },
            entry,
        )
        with self._lock:
            related_thought_sequence = self._latest_thought_sequence or self._pending_related_thought_sequence or 0
            for index in range(len(self.tool_calls) - 1, -1, -1):
                existing = self.tool_calls[index]
                existing_call_id = str(existing.get("callId") or "").strip()
                if normalized_call_id:
                    if existing_call_id != normalized_call_id:
                        continue
                    existing_status = s._normalize_tool_call_status(existing.get("status"), default="running")
                    if existing_status != "running" and entry["status"] == "running":
                        return
                elif existing.get("status") != "running" or existing_call_id or existing.get("name") != tool_name:
                    continue
                if existing.get("name") == tool_name:
                    entry["revision"] = s._coerce_nonnegative_int(existing.get("revision")) + 1
                    entry["createdAt"] = str(existing.get("createdAt") or entry["createdAt"])
                    if existing.get("executionStartedAtEpochMs") is not None:
                        entry["executionStartedAtEpochMs"] = existing["executionStartedAtEpochMs"]
                    self.tool_calls[index] = entry
                    self._update_running_tool_feedback_event(entry, related_thought_sequence=related_thought_sequence)
                    self._latest_tool_feedback_sequence = self._feedback_sequence_for_tool(tool_name, normalized_call_id)
                    self._remember_tool_loop_outcome(entry)
                    self._update_long_loop_progress_event(tool_name)
                    self._latest_thought_sequence = 0
                    self._latest_thought_text = ""
                    self._pending_related_thought_sequence = 0
                    return
            self.tool_calls.append(entry)
            self._tool_loop_call_count += 1
            if len(self.tool_calls) > 30:
                self.tool_calls = self.tool_calls[-30:]
            self._append_tool_feedback_event(entry, related_thought_sequence=related_thought_sequence)
            self._latest_tool_feedback_sequence = self._feedback_sequence_for_tool(tool_name, normalized_call_id)
            self._remember_tool_loop_outcome(entry)
            self._update_long_loop_progress_event(tool_name)
            self._latest_thought_sequence = 0
            self._latest_thought_text = ""
            self._pending_related_thought_sequence = 0

    def _feedback_sequence_for_tool(self, tool_name: str, call_id: str = "") -> int:
        s = _service()
        normalized = str(tool_name or "").strip()
        if not normalized:
            return 0
        normalized_call_id = str(call_id or "").strip()
        for existing in reversed(self.feedback_events):
            if existing.get("kind") != "tool":
                continue
            existing_call_id = str(existing.get("callId") or "").strip()
            if normalized_call_id:
                if existing_call_id != normalized_call_id:
                    continue
            elif existing_call_id or existing.get("name") != normalized:
                continue
            return s._coerce_nonnegative_int(existing.get("sequence"))
        return 0

    def _remember_tool_loop_outcome(self, tool_call: dict[str, Any]) -> None:
        s = _service()
        status = s._normalize_tool_call_status(tool_call.get("status"), default="running")
        if status == "running":
            return
        details = " ".join(
            str(tool_call.get(key) or "")
            for key in ("summary", "error", "resultPreview", "failureClass")
            if tool_call.get(key)
        )
        if status in {"failed", "timeout"}:
            failure_hint = s._compact_tool_loop_failure_hint(details)
            self._tool_loop_failure_count += 1
            self._tool_loop_last_failure = failure_hint or trim_lines(details, max_lines=1)

    def _update_long_loop_progress_event(self, tool_name: str) -> None:
        s = _service()
        if self._tool_loop_call_count < 3:
            return
        failure_suffix = ""
        if self._tool_loop_failure_count > 0:
            latest = self._tool_loop_last_failure or "工具返回失败"
            failure_suffix = f"；失败 {self._tool_loop_failure_count} 次，最近失败：{latest}"
        summary = f"尚未形成最终回答 · {tool_name} 第 {self._tool_loop_call_count} 次工具调用{failure_suffix}"
        preview = (
            f"{summary}\n"
            "当前仍在工具循环中，过程会继续更新；如果中断，可发送“继续”恢复这轮现场。"
        )
        for existing in self.feedback_events:
            if existing.get("kind") == "status" and existing.get("name") == "long_loop_progress":
                existing["status"] = "running"
                existing["summary"] = summary
                existing["resultPreview"] = preview
                existing["timestamp"] = s._now_timestamp()
                return
        self._append_feedback_event(
            {
                "kind": "status",
                "status": "running",
                "name": "long_loop_progress",
                "summary": summary,
                "resultPreview": preview,
            }
        )

    def _append_feedback_event(self, event: dict[str, Any]) -> int:
        s = _service()
        with self._lock:
            sequence = self._next_feedback_sequence
            self._next_feedback_sequence += 1
            entry = {
                "sequence": sequence,
                "timestamp": s._now_timestamp(),
                **event,
            }
            self.feedback_events.append(entry)
            if len(self.feedback_events) > 120:
                evicted, kept = self.feedback_events[:-120], self.feedback_events[-120:]
                # 被上限逐出的未提交 thought 段移入旁路列表：uncommitted 消费端
                # 只扫主列表，不保留的话一轮内 120 条上限就会把 durably 捕获的
                # 推理段静默丢掉（journal 里永不落盘）。
                if evicted:
                    self._evicted_thought_events.extend(
                        event for event in evicted if event.get("kind") == "thought"
                    )
                    del self._evicted_thought_events[:-120]
                self.feedback_events = kept
            return sequence

    def _append_tool_feedback_event(self, tool_call: dict[str, Any], *, related_thought_sequence: int = 0) -> None:
        s = _service()
        entry = {
            "kind": "tool",
            "status": s._normalize_tool_call_status(tool_call.get("status"), default="running"),
            "name": str(tool_call.get("name") or "").strip(),
            "summary": trim_lines(tool_call.get("summary") or "", max_lines=2),
        }
        for key in (
            "callId",
            "revision",
            "createdAt",
            "updatedAt",
            "executionStartedAtEpochMs",
            "arguments",
            "resultPreview",
            "resultType",
            "resultLength",
            "error",
            "durationMs",
            "durationSeconds",
            "timeoutSeconds",
            "transportStatus",
            "semanticStatus",
            "failureClass",
            "exitCode",
            "timedOut",
            "resultKind",
            "truncated",
            "originalLength",
            "tracePath",
        ):
            if key in tool_call:
                entry[key] = tool_call[key]
        if related_thought_sequence > 0:
            entry["relatedThoughtSequence"] = related_thought_sequence
        self._append_feedback_event(entry)

    def _update_running_tool_feedback_event(self, tool_call: dict[str, Any], *, related_thought_sequence: int = 0) -> None:
        s = _service()
        tool_name = str(tool_call.get("name") or "").strip()
        if not tool_name:
            return
        call_id = str(tool_call.get("callId") or "").strip()
        for index in range(len(self.feedback_events) - 1, -1, -1):
            existing = self.feedback_events[index]
            existing_call_id = str(existing.get("callId") or "").strip()
            if (
                existing.get("kind") == "tool"
                and (
                    (call_id and existing_call_id == call_id)
                    or (
                        not call_id
                        and not existing_call_id
                        and existing.get("status") == "running"
                        and existing.get("name") == tool_name
                    )
                )
            ):
                sequence = existing.get("sequence")
                timestamp = existing.get("timestamp")
                updated = {
                    "sequence": sequence,
                    "timestamp": timestamp,
                    "kind": "tool",
                    "status": s._normalize_tool_call_status(tool_call.get("status"), default="done"),
                    "name": tool_name,
                    "summary": trim_lines(tool_call.get("summary") or "", max_lines=2),
                    "revision": s._coerce_nonnegative_int(tool_call.get("revision")),
                    "createdAt": str(tool_call.get("createdAt") or "").strip(),
                    "updatedAt": str(tool_call.get("updatedAt") or "").strip(),
                }
                for key in (
                    "callId",
                    "revision",
                    "executionStartedAtEpochMs",
                    "arguments",
                    "resultPreview",
                    "resultType",
                    "resultLength",
                    "error",
                    "durationMs",
                    "durationSeconds",
                    "timeoutSeconds",
                    "transportStatus",
                    "semanticStatus",
                    "failureClass",
                    "exitCode",
                    "timedOut",
                    "resultKind",
                    "truncated",
                    "originalLength",
                    "tracePath",
                ):
                    if key in tool_call:
                        updated[key] = tool_call[key]
                related = s._coerce_nonnegative_int(existing.get("relatedThoughtSequence") or related_thought_sequence)
                if related > 0:
                    updated["relatedThoughtSequence"] = related
                self.feedback_events[index] = updated
                return
        self._append_tool_feedback_event(tool_call, related_thought_sequence=related_thought_sequence)

_INCREMENTAL_TEXT_SENTINEL = "\x01"
_LF = chr(10)
_CR = chr(13)

_NAMED_PROTOCOL_BLOCK_PATTERN = r"(?:state|active_components|invoke|parameter)"
_PROTOCOL_BLOCK_OPEN_RE = re.compile(
    rf"<(?P<named>{_NAMED_PROTOCOL_BLOCK_PATTERN})\b[^>]*>"
    r"|<(?P<tool>[\w:.-]*tool_call)\b[^>]*>"
    r"|<(?P<dsml>[^>\n]*DSML[^>]*)>",
    re.IGNORECASE,
)
_PROTOCOL_BLOCK_CLOSE_RE = re.compile(
    rf"</(?P<named>{_NAMED_PROTOCOL_BLOCK_PATTERN})\s*>"
    r"|</(?P<tool>[\w:.-]*tool_call)\s*>"
    r"|</(?P<dsml>[^>\n]*DSML[^>]*)>",
    re.IGNORECASE,
)
_PROTOCOL_STANDALONE_TAG_RE = re.compile(
    rf"</?(?:{_NAMED_PROTOCOL_BLOCK_PATTERN})[^>]*>"
    r"|</?[\w:.-]*tool_call[^>]*>"
    r"|</?[^>\n]*DSML[^>]*>",
    re.IGNORECASE,
)
_PROTOCOL_TAG_PREFIX_RE = re.compile(
    rf"</?(?:"
    rf"{_NAMED_PROTOCOL_BLOCK_PATTERN}\b"
    r"|[\w:.-]*tool_call\b"
    r"|[^>\n]*DSML)",
    re.IGNORECASE,
)
_THINK_TAG_TOKEN_RE = re.compile(r"</?(?:think|thinking)[^>]*>", re.IGNORECASE)
_THINK_TAG_PREFIX_RE = re.compile(r"</?think", re.IGNORECASE)
_VISIBLE_THINK_OPEN_RE = re.compile(r"<(?:think|thinking)\b[^>]*>", re.IGNORECASE)
_VISIBLE_THINK_CLOSE_RE = re.compile(r"</(?:think|thinking)\s*>", re.IGNORECASE)
_VISIBLE_FOREIGN_CLOSE_RE = re.compile(r"</([a-zA-Z][a-zA-Z0-9-]*)\b[^>]*>", re.IGNORECASE)
_SUSPECT_TAG_PREFIX_RE = re.compile(
    r"</?(?:state|active_components|invoke|parameter|think)"
    r"|</?[\w:.-]*tool_call"
    r"|</?[^>\n]*DSML",
    re.IGNORECASE,
)
_SPECIAL_LINE_BREAK_RE = re.compile(r"[\v\f\x1c-\x1e\x85\u2028\u2029]")
_CR_OR_LF_RE = re.compile(r"[\r\n]")
_TEXT_PAYLOAD_KEYS = frozenset(
    ("content", "text", "delta", "visible", "thought", "visibleText", "thoughtText")
)
_ENVELOPE_PAYLOAD_KEYS = frozenset(
    ("message", "payload", "messages", "items", "history", "parts", "chunks")
)
_CONTROL_MARKER_KEYWORDS = ("outcome", "task_outcome", "status")
_BARE_CONTROL_MARKER_VALUES = (
    "done",
    "success",
    "failed",
    "ready",
    "blocked",
    "needs_input",
    "progress",
)
_COMPLETE_PROTOCOL_TAG_NAMES = (
    "state",
    "active_components",
    "invoke",
    "parameter",
    "tool_call",
    "think",
    "thinking",
)
_THINK_TRAILING_PREFIXES = ("thi", "think", "thinking")


def _strip_trailing_partial_fast(
    text: str,
    *,
    extra_prefixes: tuple[str, ...] = (),
) -> str:
    """Fast equivalent of the protocol module's trailing partial tag stripper."""

    cleaned = text
    names = _COMPLETE_PROTOCOL_TAG_NAMES + tuple(extra_prefixes)
    while True:
        length = len(cleaned)
        if not length:
            return cleaned
        effective_end = length - 1 if cleaned.endswith("\n") else length
        if effective_end <= 0:
            return cleaned
        lt = cleaned.rfind("<", 0, effective_end)
        if lt < 0:
            return cleaned
        if (
            cleaned.rfind(">", lt + 1, effective_end) >= 0
            or cleaned.rfind("\n", lt + 1, effective_end) >= 0
        ):
            return cleaned
        normalized = cleaned[lt + 1 : effective_end].strip().lower()
        token = normalized.split()[0].strip().lstrip("/").strip() if normalized else ""
        if not token or "dsml" in normalized or any(name.startswith(token) for name in names):
            cleaned = cleaned[:lt]
            continue
        return cleaned


def _sealed_two_line_prefix(text: str) -> str:
    """Return the prefix whose first two non-empty lines are fixed, if any.

    ``trim_lines`` only reads the first two non-empty lines.  Once the second
    line is terminated by a newline, appending more text cannot change the
    summary as long as the original prefix stays intact.
    """

    if "\n" not in text and "\r" not in text:
        return ""
    if _SPECIAL_LINE_BREAK_RE.search(text):
        return ""
    length = len(text)
    pos = 0
    nonempty = 0
    while pos < length:
        match = _CR_OR_LF_RE.search(text, pos)
        if match is not None:
            line_end = match.start()
            if text[line_end] == "\r" and line_end + 1 < length and text[line_end + 1] == "\n":
                next_pos = line_end + 2
            else:
                next_pos = line_end + 1
        else:
            line_end = length
            next_pos = length
        if text[pos:line_end].strip():
            nonempty += 1
            if nonempty >= 2:
                if match is None:
                    return ""
                return text[:next_pos]
        pos = next_pos
    return ""


def _marker_prefix_or_match(low: str) -> bool:
    """Whether a lower-cased, left-stripped line can be/remain a marker line."""

    if not low:
        return True
    if low.startswith("["):
        for keyword in _CONTROL_MARKER_KEYWORDS:
            head = f"[{keyword}"
            if head.startswith(low):
                return True
            if not low.startswith(head):
                continue
            tail = low[len(head):]
            if not tail or tail[0] in (" ", "	", "\f", "\v"):
                return True
            if tail[0] != "=":
                continue
            close = tail.find("]")
            if close < 0:
                return True
            after = tail[close + 1:]
            return after.strip(" 	") == ""
        if "[system:".startswith(low):
            return True
        system_tail = low[len("[system:"):] if low.startswith("[system:") else None
        if system_tail is not None:
            for phrase in (
                " empty message content sanitized to satisfy protocol]",
                " empty message content sanitised to satisfy protocol]",
            ):
                if phrase.startswith(system_tail):
                    return True
                if system_tail.startswith(phrase):
                    return system_tail[len(phrase):].strip(" 	") == ""
            return False
        return False
    for keyword in _CONTROL_MARKER_KEYWORDS:
        if keyword.startswith(low):
            return True
        if not low.startswith(keyword):
            continue
        tail = low[len(keyword):]
        if not tail or tail[0] in (" ", "	", "\f", "\v"):
            return True
        if tail[0] != "=":
            continue
        value_part = tail[1:].lstrip(" 	\f\v")
        if not value_part:
            return True
        if any(value.startswith(value_part) for value in _BARE_CONTROL_MARKER_VALUES):
            return True
        for value in _BARE_CONTROL_MARKER_VALUES:
            if value_part.startswith(value):
                return value_part[len(value):].strip(" 	") == ""
        return False
    return False


def _line_could_be_control_marker(line: str) -> bool:
    """Whether an unterminated line must stay mutable in the tail.

    A line is unsafe when it is currently a marker line at end-of-string,
    can still become one after more characters arrive, or starts with a tag
    whose removal could expose a marker.
    """

    if "\r" in line or _SPECIAL_LINE_BREAK_RE.search(line):
        return True
    stripped = line.lstrip(" 	")
    if not stripped:
        return True
    if "<" in stripped:
        before = stripped.split("<", 1)[0].strip()
        if not before:
            return True
        return _marker_prefix_or_match(before.lower())
    return _marker_prefix_or_match(stripped.lower())


def _match_block_kind(match: re.Match[str]) -> tuple[str, str]:
    named = match.group("named")
    if named:
        return "named", named.lower()
    if match.groupdict().get("tool") is not None:
        return "tool", ""
    return "dsml", ""


def _close_open_block(open_blocks: list[tuple[str, str, int]], kind: str, name: str) -> bool:
    if not open_blocks:
        return False
    entry_kind, entry_name, _start = open_blocks[-1]
    if entry_kind != kind:
        return False
    if kind == "named" and entry_name != name:
        return False
    open_blocks.pop()
    return True


def _trailing_lt_start(raw: str, start: int, end: int) -> int | None:
    """Start of a trailing `<...` cascade that a chunk sanitizer could touch."""

    if end <= start:
        return None
    effective_end = end - 1 if raw[end - 1] == _LF else end
    if effective_end <= start:
        return None
    last_gt = raw.rfind(">", start, effective_end)
    last_nl = raw.rfind(_LF, start, effective_end)
    boundary = last_gt if last_gt > last_nl else last_nl
    region_start = boundary + 1 if boundary >= start else start
    if region_start >= effective_end:
        return None
    found = raw.find("<", region_start, effective_end)
    return found if found >= 0 else None


def _scan_protocol_tag_limit(
    raw: str, start: int, *, strip_think_blocks: bool
) -> tuple[int, bool, bool]:
    """Largest prefix that is stable w.r.t. protocol tag removal.

    Returns ``(limit, unclosed_visible_think, ambiguous)``.  ``limit`` is the
    first position where an open protocol/think block, an unfinished suspect
    tag token, or an unclosed visible think block obstructs freezing.
    ``ambiguous`` flags malformed or improperly nested tag structure where
    exact regex ordering cannot be guaranteed by incremental chunks.
    """

    length = len(raw)
    open_blocks: list[tuple[str, str, int]] = []
    suspect_limit = length
    visible_unclosed_think = False
    ambiguous = False
    index = start
    while index < length:
        lt = raw.find("<", index)
        if lt < 0:
            break
        if strip_think_blocks and open_blocks and open_blocks[-1][0] == "think":
            match = _VISIBLE_THINK_CLOSE_RE.match(raw, lt)
            if match is not None:
                if not _close_open_block(open_blocks, "think", ""):
                    ambiguous = True
                    break
                index = match.end()
                continue
            match = _VISIBLE_FOREIGN_CLOSE_RE.match(raw, lt)
            if match is not None:
                if match.group(1).lower() not in {"think", "thinking"}:
                    if not _close_open_block(open_blocks, "think", ""):
                        ambiguous = True
                        break
                    index = match.end()
                    continue
                token = _THINK_TAG_TOKEN_RE.match(raw, lt)
                if token is not None:
                    index = token.end()
                    continue
                index = lt + 1
                continue
            token = _THINK_TAG_TOKEN_RE.match(raw, lt)
            if token is not None:
                index = token.end()
                continue
            index = lt + 1
            continue
        if raw.startswith("</", lt):
            match = _PROTOCOL_BLOCK_CLOSE_RE.match(raw, lt)
            if match is not None:
                kind, name = _match_block_kind(match)
                if not _close_open_block(open_blocks, kind, name):
                    ambiguous = True
                    break
                index = match.end()
                continue
            match = _THINK_TAG_TOKEN_RE.match(raw, lt)
            if match is not None:
                index = match.end()
                continue
            match = _PROTOCOL_STANDALONE_TAG_RE.match(raw, lt)
            if match is not None:
                index = match.end()
                continue
            if _SUSPECT_TAG_PREFIX_RE.match(raw, lt):
                suspect_limit = lt
                if strip_think_blocks and _THINK_TAG_PREFIX_RE.match(raw, lt):
                    visible_unclosed_think = True
                break
            index = lt + 1
            continue
        match = _PROTOCOL_BLOCK_OPEN_RE.match(raw, lt)
        if match is not None:
            kind, name = _match_block_kind(match)
            if any(
                entry_kind == kind and (kind != "named" or entry_name == name)
                for entry_kind, entry_name, _entry_start in open_blocks
            ):
                ambiguous = True
                break
            open_blocks.append((kind, name, lt))
            index = match.end()
            continue
        if strip_think_blocks:
            match = _VISIBLE_THINK_OPEN_RE.match(raw, lt)
            if match is not None:
                if any(entry_kind == "think" for entry_kind, _n, _s in open_blocks):
                    ambiguous = True
                    break
                open_blocks.append(("think", "", lt))
                index = match.end()
                continue
            match = _THINK_TAG_TOKEN_RE.match(raw, lt)
            if match is not None:
                index = match.end()
                continue
            if _THINK_TAG_PREFIX_RE.match(raw, lt):
                suspect_limit = lt
                visible_unclosed_think = True
                break
        else:
            match = _THINK_TAG_TOKEN_RE.match(raw, lt)
            if match is not None:
                index = match.end()
                continue
            if _THINK_TAG_PREFIX_RE.match(raw, lt):
                suspect_limit = lt
                break
        match = _PROTOCOL_STANDALONE_TAG_RE.match(raw, lt)
        if match is not None:
            index = match.end()
            continue
        if _SUSPECT_TAG_PREFIX_RE.match(raw, lt):
            suspect_limit = lt
            break
        index = lt + 1
    limit = suspect_limit
    if open_blocks:
        limit = min(limit, min(entry[2] for entry in open_blocks))
        if strip_think_blocks and any(entry[0] == "think" for entry in open_blocks):
            visible_unclosed_think = True
    return limit, visible_unclosed_think, ambiguous


def _incremental_region_needs_full_fallback(text: str, mode: str) -> bool:
    """Conservative exactness gate for malformed interactive markup."""

    if not text:
        return False
    if "dsml" in text.lower():
        return True
    think_matches = list(_THINK_TAG_TOKEN_RE.finditer(text))
    for match in think_matches:
        token = match.group(0)
        if "<" in token[1:] or _LF in token or _CR in token:
            return True
    if mode == "content":
        stack: list[str] = []
        last_open_end = 0
        for match in think_matches:
            token = match.group(0).lower()
            closing = token.startswith("</")
            inner = token[2:-1] if closing else token[1:-1]
            if closing:
                name = inner.strip()
                if name not in ("think", "thinking"):
                    return True
                if not stack or stack[-1] != name:
                    return True
                stack.pop()
            else:
                if stack:
                    return True
                parts = inner.split(None, 1)
                if not parts or parts[0] not in ("think", "thinking"):
                    return True
                if len(parts) > 1 and not parts[1].strip():
                    return True
                stack.append(parts[0])
                last_open_end = match.end()
        if stack:
            suffix = text[last_open_end:]
            if _VISIBLE_FOREIGN_CLOSE_RE.search(suffix):
                return True
    for line in text.split(_LF):
        if "<" not in line:
            continue
        stripped = line.lstrip(" 	").lower()
        if not stripped:
            continue
        if stripped.startswith(("[outcome", "[task_outcome", "[status", "[system:")):
            return True
        for keyword in _CONTROL_MARKER_KEYWORDS:
            if stripped.startswith(keyword):
                rest = stripped[len(keyword):].lstrip(" 	" + chr(12) + chr(11))
                if rest.startswith("="):
                    return True
    return False


def _incremental_freeze_cut(raw: str, start: int, *, strip_think_blocks: bool) -> tuple[int, bool]:
    if start >= len(raw):
        return start, False
    limit, visible_unclosed_think, ambiguous = _scan_protocol_tag_limit(
        raw, start, strip_think_blocks=strip_think_blocks
    )
    fallback_full = visible_unclosed_think or ambiguous
    if limit < start:
        limit = start
    while limit > start:
        changed = False
        trailing_start = _trailing_lt_start(raw, start, limit)
        if trailing_start is not None and trailing_start < limit:
            limit = trailing_start
            changed = True
        elif raw[limit - 1] != _LF:
            line_start = raw.rfind(_LF, 0, limit) + 1
            if _line_could_be_control_marker(raw[line_start:limit]):
                new_limit = line_start if line_start >= start else start
                if new_limit < limit:
                    limit = new_limit
                    changed = True
        if not changed:
            prefix_limit, _unclosed, _ambiguous = _scan_protocol_tag_limit(
                raw[:limit], start, strip_think_blocks=strip_think_blocks
            )
            if prefix_limit < start:
                prefix_limit = start
            if prefix_limit < limit:
                limit = prefix_limit
                changed = True
        if not changed:
            break
    return limit, fallback_full


def _join_incremental_cleaned(prefix: str, chunk: str) -> str:
    if not prefix:
        return chunk
    if not chunk:
        return prefix
    trailing = 0
    while trailing < len(prefix) and prefix[-1 - trailing] == "\n":
        trailing += 1
    leading = 0
    while leading < len(chunk) and chunk[leading] == "\n":
        leading += 1
    if trailing and leading and trailing + leading > 2:
        keep_tail = max(0, 2 - min(trailing, 2))
        if leading > keep_tail:
            chunk = chunk[leading - keep_tail:] if keep_tail else chunk[leading:]
        if trailing > 2:
            prefix = prefix[: len(prefix) - (trailing - 2)]
    return prefix + chunk


def _top_level_text_json_would_coerce(snapshot: str) -> bool:
    left = snapshot.lstrip()
    if not left or left[0] not in "{[":
        return False
    right = snapshot.rstrip()
    if not right or right[-1] not in "}]":
        return False
    try:
        parsed = json.loads(snapshot)
    except (TypeError, ValueError):
        return False
    if isinstance(parsed, dict):
        return any(key in parsed for key in _TEXT_PAYLOAD_KEYS) or any(
            key in parsed for key in _ENVELOPE_PAYLOAD_KEYS
        )
    if isinstance(parsed, list):
        if not parsed:
            return False
        for item in parsed:
            if isinstance(item, (str, bytes, bytearray, memoryview, dict)):
                continue
            if getattr(item, "content", None) is not None:
                continue
            return False
        return True
    return False


def _plain_chunk_for_sanitizer(chunk: str) -> bool:
    return not any(char in chunk for char in "<[={")


def _collapse_plain_newlines(chunk: str) -> str:
    newline = chr(10)
    if newline * 3 not in chunk:
        return chunk
    return re.sub(newline + "{3,}", newline * 2, chunk)


class _IncrementalStreamTextSanitizer:
    """Incremental snapshot sanitizer for cumulative streamed thought/content.

    Full snapshots grow monotonically in the common path.  We freeze a stable
    prefix once it cannot be affected by later appends (no open protocol/think
    block, no trailing partial tag, no unterminated control-marker line), clean
    only the newly appended region, and sanitize the bounded unfrozen tail for
    the current snapshot.  The result is identical to cleaning the whole
    cumulative snapshot while doing O(total) sanitizer work.
    """

    def __init__(self, mode: str) -> None:
        self._mode = mode
        self._strip_think_blocks = mode == "content"
        self.reset()

    def reset(self) -> None:
        self._raw = ""
        self._frozen_len = 0
        self._cleaned_prefix = ""
        self._last_snapshot: str | None = None
        self._last_result = ""
        self._force_full = False

    def _sanitize_full(self, text: str) -> str:
        s = _service()
        if self._mode == "thought":
            return s._sanitize_thought_text(text)
        return s._sanitize_message_content("assistant", text)

    def _sanitize_delta(self, text: str) -> str:
        s = _service()
        if self._mode == "thought":
            return s._sanitize_thought_delta_text(text)
        return s._sanitize_message_delta_content("assistant", text)

    def _sanitize_chunk(self, chunk: str, at_line_start: bool) -> str:
        if not chunk:
            return ""
        if _plain_chunk_for_sanitizer(chunk):
            return _collapse_plain_newlines(chunk)
        guard_start = not at_line_start
        if at_line_start and _top_level_text_json_would_coerce(chunk):
            guard_start = True
        prefix = _INCREMENTAL_TEXT_SENTINEL if guard_start else ""
        suffix = _INCREMENTAL_TEXT_SENTINEL + "\n\n"
        text = f"{prefix}{chunk}{suffix}"
        cleaned = self._sanitize_delta(text)
        if guard_start and cleaned.startswith(_INCREMENTAL_TEXT_SENTINEL):
            cleaned = cleaned[1:]
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
        return cleaned

    def _sanitize_tail(self, chunk: str, at_line_start: bool) -> str:
        if not chunk:
            return ""
        if _plain_chunk_for_sanitizer(chunk):
            return _collapse_plain_newlines(chunk)
        guard_start = not at_line_start
        if at_line_start and _top_level_text_json_would_coerce(chunk):
            guard_start = True
        text = f"{_INCREMENTAL_TEXT_SENTINEL}{chunk}" if guard_start else chunk
        cleaned = self._sanitize_delta(text)
        if guard_start and cleaned.startswith(_INCREMENTAL_TEXT_SENTINEL):
            cleaned = cleaned[len(_INCREMENTAL_TEXT_SENTINEL):]
        return cleaned

    def sanitize(self, snapshot: str) -> str:
        snapshot = str(snapshot or "")
        if self._mode == "content":
            snapshot = snapshot.strip()
        if self._last_snapshot is not None and snapshot == self._last_snapshot:
            return self._last_result
        if self._raw and not snapshot.startswith(self._raw[: self._frozen_len]):
            self.reset()
        if self._force_full:
            result = self._sanitize_full(snapshot)
            self._raw = snapshot
            self._last_snapshot = snapshot
            self._last_result = result
            return result
        if snapshot and _top_level_text_json_would_coerce(snapshot):
            self.reset()
            result = self._sanitize_delta(snapshot).strip()
            self._raw = snapshot
            self._last_snapshot = snapshot
            self._last_result = result
            return result
        region = snapshot[self._frozen_len:]
        if _incremental_region_needs_full_fallback(region, self._mode):
            self.reset()
            self._force_full = True
            result = self._sanitize_full(snapshot)
            self._raw = snapshot
            self._last_snapshot = snapshot
            self._last_result = result
            return result
        cut, fallback_full = _incremental_freeze_cut(
            snapshot,
            self._frozen_len,
            strip_think_blocks=self._strip_think_blocks,
        )
        if fallback_full:
            self.reset()
            result = self._sanitize_full(snapshot)
            self._raw = snapshot
            self._last_snapshot = snapshot
            self._last_result = result
            return result
        if cut > self._frozen_len:
            chunk = snapshot[self._frozen_len:cut]
            at_line_start = self._frozen_len == 0 or snapshot[self._frozen_len - 1] == _LF
            cleaned_chunk = self._sanitize_chunk(chunk, at_line_start)
            self._cleaned_prefix = _join_incremental_cleaned(
                self._cleaned_prefix, cleaned_chunk
            )
            self._frozen_len = cut
        self._raw = snapshot
        tail = snapshot[self._frozen_len:]
        if tail:
            at_line_start = self._frozen_len == 0 or snapshot[self._frozen_len - 1] == _LF
            cleaned_tail = self._sanitize_tail(tail, at_line_start)
            combined = _join_incremental_cleaned(self._cleaned_prefix, cleaned_tail)
        else:
            combined = self._cleaned_prefix
        cleaned = _strip_trailing_partial_fast(
            combined, extra_prefixes=_THINK_TRAILING_PREFIXES
        )
        result = cleaned.strip()
        self._last_snapshot = snapshot
        self._last_result = result
        return result


@dataclass
class _SessionUiCaptureTextBatcher:
    session_id: str
    capture: SessionTurnCapture
    response_batch_min_chars: int = _SESSION_UI_CAPTURE_RESPONSE_BATCH_MIN_CHARS
    response_batch_max_latency_seconds: float = _SESSION_UI_CAPTURE_RESPONSE_BATCH_MAX_LATENCY_SECONDS
    response_batch_latency_min_chars: int = _SESSION_UI_CAPTURE_RESPONSE_BATCH_LATENCY_MIN_CHARS
    thought_batch_min_chars: int = _SESSION_UI_CAPTURE_THOUGHT_BATCH_MIN_CHARS
    thought_batch_max_latency_seconds: float = _SESSION_UI_CAPTURE_THOUGHT_BATCH_MAX_LATENCY_SECONDS
    thought_batch_latency_min_chars: int = _SESSION_UI_CAPTURE_THOUGHT_BATCH_LATENCY_MIN_CHARS
    _pending_thought_text: str = ""
    _pending_thought_started_at: float = 0.0
    _published_thought_text: str = ""
    _pending_response_content: str = ""
    _pending_response_started_at: float = 0.0
    _published_response_content: str = ""
    _thought_sanitizer: _IncrementalStreamTextSanitizer | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _response_sanitizer: _IncrementalStreamTextSanitizer | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _thought_publish_sanitizer: _IncrementalStreamTextSanitizer | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _thought_live_sanitizer: _IncrementalStreamTextSanitizer | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _response_publish_sanitizer: _IncrementalStreamTextSanitizer | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _response_live_sanitizer: _IncrementalStreamTextSanitizer | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def _thought_sanitizer_state(self) -> _IncrementalStreamTextSanitizer:
        if self._thought_sanitizer is None:
            self._thought_sanitizer = _IncrementalStreamTextSanitizer("thought")
        return self._thought_sanitizer

    def _response_sanitizer_state(self) -> _IncrementalStreamTextSanitizer:
        if self._response_sanitizer is None:
            self._response_sanitizer = _IncrementalStreamTextSanitizer("content")
        return self._response_sanitizer

    def _thought_publish_sanitizer_state(self) -> _IncrementalStreamTextSanitizer:
        if self._thought_publish_sanitizer is None:
            self._thought_publish_sanitizer = _IncrementalStreamTextSanitizer("thought")
        return self._thought_publish_sanitizer

    def _thought_live_sanitizer_state(self) -> _IncrementalStreamTextSanitizer:
        if self._thought_live_sanitizer is None:
            self._thought_live_sanitizer = _IncrementalStreamTextSanitizer("thought")
        return self._thought_live_sanitizer

    def _response_publish_sanitizer_state(self) -> _IncrementalStreamTextSanitizer:
        if self._response_publish_sanitizer is None:
            self._response_publish_sanitizer = _IncrementalStreamTextSanitizer("content")
        return self._response_publish_sanitizer

    def _response_live_sanitizer_state(self) -> _IncrementalStreamTextSanitizer:
        if self._response_live_sanitizer is None:
            self._response_live_sanitizer = _IncrementalStreamTextSanitizer("content")
        return self._response_live_sanitizer

    def note_thought(self, thought: str, *, feedback_events: list[dict[str, Any]] | None = None) -> None:
        s = _service()
        cleaned = self._thought_sanitizer_state().sanitize(thought)
        if not cleaned:
            return
        self._pending_thought_text = cleaned
        if self._pending_thought_started_at <= 0:
            self._pending_thought_started_at = s._perf_counter()
        if self._should_flush_thought(cleaned):
            self.flush_thought(feedback_events=feedback_events)

    def note_response(self, content: str, *, done: bool = False) -> None:
        s = _service()
        cleaned = self._response_sanitizer_state().sanitize(str(content or "").strip())
        if not cleaned:
            if done:
                self.flush_all()
            return
        self.flush_thought()
        self._pending_response_content = cleaned
        if self._pending_response_started_at <= 0:
            self._pending_response_started_at = s._perf_counter()
        if done or self._should_flush_response(cleaned):
            self.flush_response()

    def flush_thought(self, *, feedback_events: list[dict[str, Any]] | None = None) -> None:
        s = _service()
        pending = self._pending_thought_text
        if not pending:
            self._pending_thought_text = ""
            self._pending_thought_started_at = 0.0
            return
        thought = self._thought_publish_sanitizer_state().sanitize(pending)
        if not thought:
            self._pending_thought_text = ""
            self._pending_thought_started_at = 0.0
            return
        if thought != self._published_thought_text or feedback_events is not None:
            live_thought = self._thought_live_sanitizer_state().sanitize(thought)
            s._set_session_live_output(
                self.session_id,
                turn_id=self.capture.turn_id,
                thought=live_thought,
                feedback_events=feedback_events if feedback_events is not None else self.capture.feedback_events,
                thought_sanitized=True,
            )
            self._published_thought_text = thought
        self._pending_thought_text = ""
        self._pending_thought_started_at = 0.0

    def flush_response(self) -> None:
        s = _service()
        pending = self._pending_response_content
        if not pending:
            self._pending_response_content = ""
            self._pending_response_started_at = 0.0
            return
        content = self._response_publish_sanitizer_state().sanitize(pending)
        if not content:
            self._pending_response_content = ""
            self._pending_response_started_at = 0.0
            return
        if content != self._published_response_content:
            live_content = self._response_live_sanitizer_state().sanitize(content)
            s._set_session_live_output(
                self.session_id,
                turn_id=self.capture.turn_id,
                stage="assistant_response",
                content=live_content,
                content_sanitized=True,
            )
            self._published_response_content = content
        self._pending_response_content = ""
        self._pending_response_started_at = 0.0

    def clear_thought(self) -> None:
        s = _service()
        if self._thought_sanitizer is not None:
            self._thought_sanitizer.reset()
        if self._thought_publish_sanitizer is not None:
            self._thought_publish_sanitizer.reset()
        if self._thought_live_sanitizer is not None:
            self._thought_live_sanitizer.reset()
        self._pending_thought_text = ""
        self._pending_thought_started_at = 0.0
        self._published_thought_text = ""
        s._set_session_live_output(self.session_id, turn_id=self.capture.turn_id, thought="")

    def clear_response(self) -> None:
        s = _service()
        if self._response_sanitizer is not None:
            self._response_sanitizer.reset()
        if self._response_publish_sanitizer is not None:
            self._response_publish_sanitizer.reset()
        if self._response_live_sanitizer is not None:
            self._response_live_sanitizer.reset()
        self._pending_response_content = ""
        self._pending_response_started_at = 0.0
        self._published_response_content = ""
        s._set_session_live_output(self.session_id, turn_id=self.capture.turn_id, content="")

    def flush_all(self) -> None:
        s = _service()
        self.flush_thought()
        self.flush_response()

    def _should_flush_thought(self, thought: str) -> bool:
        s = _service()
        pending_delta, replace = s._live_output_delta(self._published_thought_text, thought)
        pending_chars = len(thought if replace else pending_delta)
        if pending_chars >= max(1, int(self.thought_batch_min_chars or 1)):
            return True
        if self._pending_thought_started_at <= 0:
            return False
        elapsed = s._perf_counter() - self._pending_thought_started_at
        return (
            elapsed >= max(0.0, float(self.thought_batch_max_latency_seconds or 0.0))
            and pending_chars >= max(1, int(self.thought_batch_latency_min_chars or 1))
        )

    def _should_flush_response(self, content: str) -> bool:
        s = _service()
        pending_delta, replace = s._live_output_delta(self._published_response_content, content)
        pending_chars = len(content if replace else pending_delta)
        if pending_chars >= max(1, int(self.response_batch_min_chars or 1)):
            return True
        if self._pending_response_started_at <= 0:
            return False
        elapsed = s._perf_counter() - self._pending_response_started_at
        if elapsed < max(0.0, float(self.response_batch_max_latency_seconds or 0.0)):
            return False
        latency_min_chars = max(1, int(self.response_batch_latency_min_chars or 1))
        if pending_chars >= latency_min_chars:
            return True
        return pending_chars > 0

def _seed_capture_from_live_feedback_events(session_id: str, capture: SessionTurnCapture) -> None:
    s = _service()
    live_state = s._snapshot_session_live_output(session_id)
    if live_state is None:
        return
    live_turn_id = str(live_state.turn_id or "").strip()
    if live_turn_id and capture.turn_id and live_turn_id != capture.turn_id:
        return
    events = s._normalize_message_feedback_events(live_state.feedback_events)
    if not events:
        return
    capture.feedback_events = events
    capture._next_feedback_sequence = max(s._coerce_nonnegative_int(item.get("sequence")) for item in events) + 1
    latest_thought = 0
    latest_thought_text = ""
    for item in events:
        if item.get("kind") == "thought":
            sequence = s._coerce_nonnegative_int(item.get("sequence"))
            capture._last_recorded_thought_sequence = sequence
            capture._last_recorded_thought_text = str(item.get("resultPreview") or item.get("summary") or "")
            if str(item.get("status") or "").strip().lower() in {"running", "pending", "in_progress"}:
                latest_thought = sequence
                latest_thought_text = capture._last_recorded_thought_text
    capture._latest_thought_sequence = latest_thought
    capture._latest_thought_text = latest_thought_text

def _active_session_turn_capture(session_id: str, turn_id: str = "") -> SessionTurnCapture | None:
    s = _service()
    context = _SESSION_UI_CAPTURE_CONTEXT.get({})
    if not isinstance(context, dict):
        return None
    capture = context.get("capture")
    if not isinstance(capture, SessionTurnCapture):
        return None
    expected_session_id = str(context.get("sessionId") or "").strip()
    if expected_session_id and expected_session_id != str(session_id or "").strip():
        return None
    requested_turn_id = str(turn_id or "").strip()
    if requested_turn_id and capture.turn_id and requested_turn_id != capture.turn_id:
        return None
    return capture

def _attach_turn_capture_to_result(
    result: Any,
    capture: SessionTurnCapture,
    *,
    mental_model_enabled: bool | None = None,
) -> Any:
    s = _service()
    if not isinstance(result, dict):
        return result
    if s._is_provider_failed_result(result):
        if capture.thought and not result.get("thought") and not result.get("reasoning_content"):
            result["thought"] = capture.thought
        if (
            s._is_mental_model_enabled_for_turn(mental_model_enabled)
            and capture.mental_state
            and not result.get("state_info")
            and not result.get("stateInfo")
        ):
            result["state_info"] = dict(capture.mental_state)
        if capture.tool_calls and not result.get("tool_trace") and not result.get("tool_calls"):
            result["tool_trace"] = list(capture.tool_calls)
        if capture.feedback_events and not result.get("feedback_events") and not result.get("feedbackEvents"):
            result["feedback_events"] = list(capture.feedback_events)
        return result
    if capture.thought and not result.get("thought") and not result.get("reasoning_content"):
        result["thought"] = capture.thought
    live_state = s._snapshot_session_live_output(capture.session_id)
    live_turn_id = str(getattr(live_state, "turn_id", "") if live_state else "").strip()
    capture_turn_id = str(capture.turn_id or "").strip()
    live_content = (
        s._sanitize_message_content("assistant", getattr(live_state, "content", "") if live_state else "")
        if (
            live_state is not None
            and str(getattr(live_state, "stage", "") or "").strip().lower() == "assistant_response"
            and (not capture_turn_id or live_turn_id == capture_turn_id)
        )
        else ""
    )
    captured_content = capture.content or live_content
    visible_result = s._visible_reply_candidate(result)
    raw_visible_result = str(result.get("raw_output") or result.get("summary") or result.get("message") or "").strip()
    raw_visible_was_control_only = bool(raw_visible_result and not s._sanitize_message_content("assistant", raw_visible_result))
    derived_tool_activity_visible = s._visible_reply_matches_derived_tool_activity(result, visible_result)
    if captured_content and (
        not visible_result
        or s._looks_like_structured_payload(visible_result)
        or raw_visible_was_control_only
        or derived_tool_activity_visible
    ):
        result["raw_output"] = captured_content
        result["summary"] = captured_content
    if (
        s._is_mental_model_enabled_for_turn(mental_model_enabled)
        and capture.mental_state
        and not result.get("state_info")
        and not result.get("stateInfo")
    ):
        result["state_info"] = dict(capture.mental_state)
    if capture.tool_calls and not result.get("tool_trace") and not result.get("tool_calls"):
        result["tool_trace"] = list(capture.tool_calls)
    if capture.feedback_events and not result.get("feedback_events") and not result.get("feedbackEvents"):
        result["feedback_events"] = list(capture.feedback_events)
    return result

def _append_session_reasoning_item_if_needed(
    session_id: str,
    turn_id: str,
    thought: str,
    *,
    source: str = "session_ui_capture",
    done: bool = True,
    feedback_sequence: int = 0,
    revision: int = 0,
) -> bool:
    """Durable-commit one reasoning segment under a stable capture identity.

    Wire protocol emits reasoning_delta but only item_completed for the answer, so
    reload/detail would otherwise lose thinking after package_cells takes over.
    """
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    thought_text = s._sanitize_thought_text(thought)
    if not normalized_session_id or not normalized_turn_id or not thought_text:
        return False
    existing = s.conversation_turn_items_from_events(
        s._load_session_conversation_events_cached(normalized_session_id),
        turn_id=normalized_turn_id,
    )
    normalized_feedback_sequence = s._coerce_nonnegative_int(feedback_sequence)
    reasoning_suffix = f"-{normalized_feedback_sequence}" if normalized_feedback_sequence > 0 else ""
    reasoning_id = (
        f"{s._session_turn_item_base_id(normalized_session_id, normalized_turn_id)}"
        f"-reasoning{reasoning_suffix}"
    )
    from .projection import _is_session_turn_reasoning_item, _session_turn_item_identity

    # The unnumbered thought is only a fallback for non-streaming turns.
    # Numbered segments retain their own identity even when their text matches.
    if any(
        _session_turn_item_identity(item) == reasoning_id
        or (not normalized_feedback_sequence and _is_session_turn_reasoning_item(item) and item.get("text"))
        for item in existing
        if isinstance(item, dict)
    ):
        return False
    appended = _append_capture_journal_event(
        normalized_session_id,
        normalized_turn_id,
        s.EVENT_ASSISTANT_ITEM_COMMITTED,
        status="completed" if done else "in_progress",
        payload={
            "schemaVersion": 2,
            "sessionId": normalized_session_id,
            "turnId": normalized_turn_id,
            "invocationId": "",
            "iteration": 0,
            "itemId": reasoning_id,
            "revision": s._coerce_nonnegative_int(revision),
            "sequence": normalized_feedback_sequence,
            "kind": "reasoning",
            "channel": "analysis",
            "phase": "reasoning",
            "status": "completed" if done else "in_progress",
            "protocol": "session_capture",
            "provisional": not bool(done),
            "terminal": False,
            "text": thought_text,
            "callId": "",
            "toolName": "",
            "diagnosticSummary": {
                "reasoningSource": "session_ui_capture",
                "feedbackSequence": normalized_feedback_sequence,
            },
        },
        source=source,
        visible_in_model=False,
        projection_kind="session_turn_item_v2",
        source_kind="session_reasoning",
    )
    s._invalidate_session_conversation_events_cache(normalized_session_id)
    return appended


def _outcome_contains_reasoning_item(outcome: Any) -> bool:
    return any(
        str(getattr(event, "kind", "") or "").strip() == "item_completed"
        and (
            str(getattr(event, "channel", "") or "").strip().lower() in {"reasoning", "analysis"}
            or str(getattr(event, "phase", "") or "").strip().lower() == "reasoning"
        )
        for event in tuple(getattr(outcome, "events", ()) or ())
    )


def _commit_session_capture_reasoning_segments(
    session_id: str,
    capture: SessionTurnCapture,
    *,
    source: str,
    outcome: Any = None,
) -> int:
    """Commit newly completed reasoning segments before later protocol items."""

    s = _service()
    capture.close_latest_thought_boundary()
    pending = capture.uncommitted_thought_events()
    if not pending:
        return 0
    last_sequence = max(s._coerce_nonnegative_int(event.get("sequence")) for event in pending)
    if outcome is not None and _outcome_contains_reasoning_item(outcome):
        # Provider-native reasoning is already ordered inside the canonical outcome.
        capture.mark_thought_events_committed(last_sequence)
        return 0

    committed = 0
    for event in pending:
        sequence = s._coerce_nonnegative_int(event.get("sequence"))
        text = event.get("resultPreview") or event.get("summary") or ""
        if _append_session_reasoning_item_if_needed(
            session_id,
            capture.turn_id,
            str(text),
            source=source,
            done=True,
            feedback_sequence=sequence,
            revision=s._coerce_nonnegative_int(event.get("revision")),
        ):
            committed += 1
    capture.mark_thought_events_committed(last_sequence)
    return committed


def _commit_session_capture_assistant_segment(
    session_id: str,
    capture: SessionTurnCapture,
    *,
    boundary: str,
    status: str = "completed",
) -> None:
    s = _service()
    segment = capture.uncommitted_content_segment()
    if not segment:
        return
    sequence = capture._append_feedback_event(
        {
            "kind": "assistant_text",
            "status": s._normalize_tool_call_status(status, default="done"),
            "content": segment,
        }
    )
    appended = _append_capture_journal_event(
        session_id,
        capture.turn_id,
        s.EVENT_ASSISTANT_DELTA_COMMITTED,
        status=status,
        payload={
            "content": segment,
            "feedbackSequence": sequence,
            "metadata": {
                "boundary": str(boundary or "").strip(),
                "source": "session_ui_capture",
            },
        },
        source="session_ui_capture",
        projection_kind="assistant_timeline_segment",
    )
    capture.mark_content_committed()
    if not appended:
        return
    s._set_session_live_output(
        session_id,
        turn_id=capture.turn_id,
        content=capture.content,
        feedback_events=capture.feedback_events,
    )


def _commit_session_capture_guidance_prefix(
    session_id: str,
    capture: SessionTurnCapture,
    *,
    boundary: str = "guidance",
) -> str:
    s = _service()
    prefix = capture.uncommitted_content_segment()
    if not prefix:
        return ""
    feedback_sequence = capture._append_feedback_event(
        {
            "kind": "assistant_text",
            "phase": "commentary",
            "status": "completed",
            "content": prefix,
            "source": "session_ui_capture_guidance",
        }
    )
    item_id = str(capture._native_response_item_id or "").strip()
    if not item_id:
        base_id = s._session_turn_item_base_id(session_id, capture.turn_id)
        item_id = f"{base_id}-commentary-{feedback_sequence}"
    appended = _append_capture_journal_event(
        session_id,
        capture.turn_id,
        s.EVENT_ASSISTANT_ITEM_COMMITTED,
        status="completed",
        payload={
            "schemaVersion": 2,
            "sessionId": session_id,
            "turnId": capture.turn_id,
            "invocationId": "",
            "iteration": 0,
            "itemId": item_id,
            "revision": 0,
            "sequence": feedback_sequence,
            "kind": "commentary",
            "channel": "commentary",
            "phase": "commentary",
            "status": "completed",
            "protocol": "session_capture",
            "provisional": False,
            "terminal": False,
            "text": prefix,
            "callId": "",
            "toolName": "",
            "diagnosticSummary": {
                "boundary": str(boundary or "guidance").strip() or "guidance",
                "reason": "interrupted_by_guidance",
                "feedbackSequence": feedback_sequence,
            },
        },
        source="session_ui_capture_guidance",
        projection_kind="session_turn_item_v2",
        source_kind="session_commentary",
    )
    capture.mark_content_committed()
    if appended:
        s._invalidate_session_conversation_events_cache(session_id)
    return prefix


def _persist_challenge_model_invocation_receipt(
    capture: SessionTurnCapture,
    outcome: Any,
) -> bool:
    """Persist formal Challenge Cup evidence outside conversation state.

    The binding is server-created by the session worker after re-reading the
    canonical research task. Ordinary sessions have no binding and are a
    no-op. The existing Workflow Ledger outbox owns restart-safe delivery;
    the conversation journal is not a receipt retry source.
    """

    context = capture.model_invocation_receipt_context
    if not isinstance(context, dict):
        return False
    receipt = getattr(outcome, "model_invocation_receipt", None)
    if not isinstance(receipt, Mapping):
        capture.challenge_receipt_failure_code = (
            "challenge_model_invocation_receipt_missing"
        )
        return False
    binding = context.get("operatorInvocationBinding") or context.get("questionStageBinding")
    if not isinstance(binding, Mapping):
        capture.challenge_receipt_failure_code = "challenge_receipt_context_invalid"
        return False
    team_id = str(context.get("teamId") or "").strip()
    question_id = str(binding.get("questionId") or "").strip().upper()
    workflow_run_id = str(binding.get("workflowRunId") or "").strip()
    if not team_id or not question_id or not workflow_run_id:
        capture.challenge_receipt_failure_code = "challenge_receipt_context_invalid"
        return False
    try:
        from core.web.services.team_workflow.research_runtime.budget_window_resolver import (
            injected_research_runtime_store,
        )
        from core.web.services.team_workflow.research_runtime.receipt_persistence import (
            enqueue_question_model_invocation_receipt,
        )

        ledger_store = injected_research_runtime_store()
        if ledger_store is None:
            # Backward-compatible fallback: the production singleton runtime,
            # for turns running outside an injected runtime assembly.
            from core.web.services.team_workflow.research_runtime.runtime_factory import (
                production_workflow_runtime,
            )

            runtime = production_workflow_runtime()
            if runtime is None:
                raise RuntimeError("research workflow runtime is unavailable")
            ledger_store = runtime.store
        enqueue_question_model_invocation_receipt(
            ledger_store,
            team_id=team_id,
            question_id=question_id,
            workflow_run_id=workflow_run_id,
            receipt=dict(receipt),
        )
    except Exception as exc:  # noqa: BLE001 - formal evidence must fail closed
        capture.challenge_receipt_failure_code = (
            "challenge_receipt_durable_enqueue_failed"
        )
        from core.web.services.runtime_scene_service import (
            record_runtime_scene_event_quietly,
        )

        record_runtime_scene_event_quietly(
            "session_service",
            "stream_capture",
            "challenge_model_invocation_receipt_durable_enqueue_failed",
            level="error",
            outcome="failed",
            fields={
                "teamId": team_id,
                "questionId": question_id,
                "workflowRunId": workflow_run_id,
                "errorType": type(exc).__name__,
            },
        )
        return False
    try:
        from core.web.services.team_workflow.research_runtime.runtime_factory import (
            wake_production_workflow_runtime,
        )

        wake_production_workflow_runtime()
    except Exception as exc:  # noqa: BLE001 - the durable intent remains replayable
        from core.web.services.runtime_scene_service import (
            record_runtime_scene_event_quietly,
        )

        record_runtime_scene_event_quietly(
            "session_service",
            "stream_capture",
            "challenge_model_invocation_receipt_pump_wake_failed",
            level="warning",
            outcome="deferred",
            fields={
                "teamId": team_id,
                "questionId": question_id,
                "workflowRunId": workflow_run_id,
                "errorType": type(exc).__name__,
            },
        )
    return True


@contextmanager
def _capture_session_ui_stream(
    session_id: str,
    capture: SessionTurnCapture,
    *,
    mental_model_enabled: bool | None = None,
):
    s = _service()
    from core.ui import get_ui

    ui = get_ui()
    _ensure_session_ui_capture_hooks(ui)
    _seed_capture_from_live_feedback_events(session_id, capture)
    event_bus = s.get_event_bus()
    callback_ids: list[str] = []

    def tool_event_proxy(event):
        s = _service()
        context = _SESSION_UI_CAPTURE_CONTEXT.get({})
        data = event.data or {}
        event_session_id = str(data.get("sessionId") or data.get("session_id") or "").strip()
        event_turn_id = str(data.get("turnId") or data.get("turn_id") or "").strip()
        context_matches = isinstance(context, dict) and context.get("capture") is capture
        explicit_identity_present = bool(event_session_id or event_turn_id)
        explicit_identity_matches = (
            event_session_id == session_id
            and event_turn_id == capture.turn_id
        )
        if (explicit_identity_present and not explicit_identity_matches) or (
            not explicit_identity_present and not context_matches
        ):
            reason = "turn_mismatch" if explicit_identity_present else "capture_missing"
            if reason == "turn_mismatch" and capture._turn_mismatch_discard_recorded:
                return
            if reason == "turn_mismatch":
                capture._turn_mismatch_discard_recorded = True
            try:
                s.record_runtime_scene_event(
                    "conversation",
                    "tool_event_discarded",
                    "chat.tool_event.discarded",
                    level="warning",
                    outcome="discarded",
                    message="Tool event did not belong to the active session capture.",
                    fields={
                        "reason": reason,
                        "sessionId": session_id,
                        "turnId": capture.turn_id,
                        "eventSessionId": event_session_id,
                        "eventTurnId": event_turn_id,
                        "callIdPresent": bool(str(data.get("callId") or data.get("call_id") or "").strip()),
                    },
                )
            except Exception:
                pass
            return
        batcher = context.get("textBatcher") if isinstance(context, dict) else None
        if isinstance(batcher, _SessionUiCaptureTextBatcher):
            batcher.flush_all()
        _commit_session_capture_assistant_segment(
            session_id,
            capture,
            boundary="tool_event",
        )
        name = str(data.get("name") or "").strip()
        if not name:
            return
        call_id = str(data.get("callId") or data.get("call_id") or "").strip()
        if not call_id:
            try:
                s.record_runtime_scene_event(
                    "conversation",
                    "tool_event_discarded",
                    "chat.tool_event.discarded",
                    level="warning",
                    outcome="discarded",
                    message="Tool event was missing its canonical call identity.",
                    fields={
                        "reason": "call_id_missing",
                        "sessionId": session_id,
                        "turnId": capture.turn_id,
                        "toolName": name,
                    },
                )
            except Exception:
                pass
            return
        event_at_epoch_ms = s._coerce_tool_number(data.get("eventAtEpochMs") or data.get("event_at_epoch_ms"))
        semantic_status = str(data.get("semanticStatus") or data.get("semantic_status") or "").strip()
        status = {
            s.EventNames.TOOL_START: "running",
            s.EventNames.TOOL_SUCCESS: semantic_status or "done",
            s.EventNames.TOOL_ERROR: semantic_status or "failed",
        }.get(event.name, "running")
        status = s._normalize_tool_call_status(status, default="running")
        result = data.get("result") if "result" in data else ""
        error = data.get("error") if "error" in data else ""
        summary = str(data.get("summary") or result or error or "").strip()
        fact_fields = {
            "transportStatus": s._first_present_mapping_value(data, ("transportStatus", "transport_status")),
            "semanticStatus": semantic_status,
            "failureClass": s._first_present_mapping_value(data, ("failureClass", "failure_class")),
            "exitCode": s._first_present_mapping_value(data, ("exitCode", "exit_code")),
            "timedOut": s._first_present_mapping_value(data, ("timedOut", "timed_out")),
            "resultKind": s._first_present_mapping_value(data, ("resultKind", "result_kind")),
            "truncated": data.get("truncated"),
            "originalLength": s._first_present_mapping_value(data, ("originalLength", "original_length")),
        }
        capture.note_tool_event(
            name,
            status,
            summary,
            call_id=call_id,
            arguments=data.get("args") if isinstance(data.get("args"), dict) else None,
            result=result,
            error=error,
            duration_ms=data.get("durationMs") or data.get("duration_ms"),
            timeout_seconds=data.get("timeoutSeconds") or data.get("timeout_seconds"),
            transport_status=fact_fields["transportStatus"],
            semantic_status=fact_fields["semanticStatus"],
            failure_class=fact_fields["failureClass"],
            exit_code=fact_fields["exitCode"],
            timed_out=fact_fields["timedOut"],
            result_kind=fact_fields["resultKind"],
            truncated=fact_fields["truncated"],
            original_length=fact_fields["originalLength"],
            event_at_epoch_ms=event_at_epoch_ms,
        )
        tool_call_payload = {
            "name": name,
            "status": status,
            "feedbackSequence": capture._latest_tool_feedback_sequence,
            "arguments": data.get("args") if isinstance(data.get("args"), dict) else {},
            "result": result,
            "error": error,
            "durationMs": data.get("durationMs") or data.get("duration_ms"),
            "timeoutSeconds": data.get("timeoutSeconds") or data.get("timeout_seconds"),
        }
        if call_id:
            tool_call_payload["callId"] = call_id
        if event.name == s.EventNames.TOOL_START:
            # The started event carries the short human preview. The result event
            # would only repeat "result" verbatim, and every reader already falls
            # back to it, so the duplicate copy stays out of the journal.
            tool_call_payload["summary"] = summary
        s._copy_tool_result_fact_fields(fact_fields, tool_call_payload)
        _append_capture_journal_event(
            session_id,
            capture.turn_id,
            s.EVENT_TOOL_CALL_STARTED if event.name == s.EventNames.TOOL_START else s.EVENT_TOOL_RESULT,
            status=status,
            payload={
                "toolCall": tool_call_payload
            },
            source="session_ui_capture",
            tool_call_id=call_id,
            correlation_id=call_id,
        )
        if event.name == s.EventNames.TOOL_SUCCESS:
            # Record actual progress before publishing a snapshot can run stale recovery.
            s._touch_chat_turn_work_run(
                session_id=session_id, turn_id=capture.turn_id, stage="tool_result",
            )
        s._set_session_live_output(
            session_id,
            turn_id=capture.turn_id,
            tool_calls=capture.tool_calls,
            feedback_events=capture.feedback_events,
        )
        if event.name == s.EventNames.TOOL_START and str(data.get("lifecyclePhase") or "").strip() != "arguments_ready":
            try:
                publish_finished_at_ms = time.time() * 1000
                s.record_runtime_scene_event(
                    "conversation",
                    "tool_start_delta_published",
                    "chat.tool_start.delta_published",
                    level="info",
                    outcome="published",
                    message="Tool start was projected into the assistant delta stream.",
                    fields={
                        "sessionId": session_id,
                        "turnId": capture.turn_id,
                        "callIdPresent": bool(call_id),
                        "toolStartToDeltaPublishMs": max(
                            0,
                            round(publish_finished_at_ms - event_at_epoch_ms),
                        ) if event_at_epoch_ms is not None else None,
                    },
                )
            except Exception:
                pass
        if event.name == s.EventNames.TOOL_ERROR:
            error_preview = trim_lines(summary or str(error or ""), max_lines=2)
            work_run_summary = s.text_for(
                s.get_web_language(),
                zh=f"工具失败：{name}。" + (f" {error_preview}" if error_preview else ""),
                en=f"Tool failed: {name}." + (f" {error_preview}" if error_preview else ""),
            )
            timed_out_flag = bool(fact_fields.get("timedOut"))
            failure_class = str(fact_fields.get("failureClass") or "").strip().lower()
            if failure_class in {"timeout", "timed_out", "tool_timeout"}:
                timed_out_flag = True
            s._touch_chat_turn_work_run(
                session_id=session_id,
                turn_id=capture.turn_id,
                stage="tool_error",
                summary=work_run_summary,
                last_tool_error={
                    "callId": call_id,
                    "toolName": name,
                    "summary": work_run_summary,
                    "errorPreview": error_preview,
                    "relatedEventCode": "conversation.tool_error",
                    "timedOut": timed_out_flag,
                    "failureClass": failure_class or ("timeout" if timed_out_flag else ""),
                    "updatedAt": s._now_timestamp(),
                },
            )
            s._record_chat_next_state_signal(
                session_id=session_id,
                turn_id=capture.turn_id,
                source="tool",
                kind="tool_error",
                polarity="negative",
                mode="evaluative",
                related_event_code="conversation.tool_error",
                summary=f"Tool failed: {name}",
                metadata={
                    "toolName": name,
                    "errorPreview": summary,
                },
            )

    def llm_status_event_proxy(event):
        s = _service()
        context = _SESSION_UI_CAPTURE_CONTEXT.get({})
        data = event.data if isinstance(event.data, dict) else {}
        event_session_id = str(data.get("session_id") or data.get("sessionId") or "").strip()
        event_turn_id = str(data.get("turn_id") or data.get("turnId") or "").strip()
        expected_session_id = str(context.get("sessionId") or session_id or "").strip() if isinstance(context, dict) else str(session_id or "").strip()
        if event_session_id and event_session_id != expected_session_id:
            return
        if event_turn_id and capture.turn_id and event_turn_id != capture.turn_id:
            return
        if not event_session_id and (not isinstance(context, dict) or context.get("capture") is not capture):
            return
        target_session_id = event_session_id or expected_session_id
        if not target_session_id:
            return
        if s._coerce_nonnegative_int(data.get("streamRestart")) > 0:
            # LLM client 在 partial emission 后重试的内部边界标记（复用既有
            # LLM_STATUS 通道新增的 streamRestart 字段，不改任何 SSE 事件名）：
            # 先清失败 attempt 的进行中边界，再继续常规状态处理。处理绝不抛
            # 错：重置失败最多重复显示，不得中断流。
            try:
                _reset_capture_stream_restart_boundary(s, target_session_id, context, capture)
            except Exception:
                pass
        status = str(data.get("status") or "").strip()
        if not status:
            return
        if status == "payload_trace" and isinstance(data.get("llmPayloadTrace"), dict):
            s._set_session_llm_payload_trace_live_output(
                target_session_id,
                data.get("llmPayloadTrace"),
                turn_id=event_turn_id or capture.turn_id,
            )
            return
        batcher = context.get("textBatcher") if isinstance(context, dict) else None
        if isinstance(batcher, _SessionUiCaptureTextBatcher):
            batcher.flush_all()
        s._set_session_llm_status_live_output(
            target_session_id,
            status,
            turn_id=capture.turn_id,
            fields=data,
        )

    def llm_response_event_proxy(event):
        s = _service()
        context = _SESSION_UI_CAPTURE_CONTEXT.get({})
        if not isinstance(context, dict) or context.get("capture") is not capture:
            return
        data = event.data if isinstance(event.data, dict) else {}
        outcome = data.get("turn_outcome")
        if outcome is None:
            return
        _commit_session_capture_reasoning_segments(
            session_id,
            capture,
            source="session_ui_capture_llm_response",
            outcome=outcome,
        )
        s._set_session_live_output(
            session_id,
            turn_id=capture.turn_id,
            feedback_events=capture.feedback_events,
        )
        if not _persist_challenge_model_invocation_receipt(capture, outcome) and isinstance(
            capture.model_invocation_receipt_context,
            dict,
        ):
            # EventBus isolates handler exceptions, so record the failure on
            # the in-memory capture and let the worker enter the canonical
            # failed_runtime persistence path.  Never commit a success outcome
            # that has no durable receipt intent.
            return
        if not _append_capture_turn_outcome(session_id, capture.turn_id, outcome):
            return
        s._invalidate_session_conversation_events_cache(session_id)
        capture.mark_content_committed()

    for event_name in (s.EventNames.TOOL_START, s.EventNames.TOOL_SUCCESS, s.EventNames.TOOL_ERROR):
        callback_ids.append(
            event_bus.subscribe(
                event_name,
                tool_event_proxy,
                callback_id=f"web_chat_{session_id}_{event_name}_{id(capture)}",
            )
        )
    callback_ids.append(
        event_bus.subscribe(
            s.EventNames.LLM_RESPONSE,
            llm_response_event_proxy,
            callback_id=f"web_chat_{session_id}_{s.EventNames.LLM_RESPONSE}_{id(capture)}",
        )
    )
    callback_ids.append(
        event_bus.subscribe(
            s.EventNames.LLM_STATUS,
            llm_status_event_proxy,
            callback_id=f"web_chat_{session_id}_{s.EventNames.LLM_STATUS}_{id(capture)}",
        )
    )
    with s.llm_status_context(session_id=session_id, turn_id=capture.turn_id):
        token = _SESSION_UI_CAPTURE_CONTEXT.set(
            {
                "ui": ui,
                "sessionId": session_id,
                "capture": capture,
                "mentalModelEnabled": mental_model_enabled,
                "textBatcher": _SessionUiCaptureTextBatcher(session_id=session_id, capture=capture),
            }
        )
        try:
            yield
        finally:
            context = _SESSION_UI_CAPTURE_CONTEXT.get({})
            batcher = context.get("textBatcher") if isinstance(context, dict) else None
            if isinstance(batcher, _SessionUiCaptureTextBatcher):
                batcher.flush_all()
            _commit_session_capture_reasoning_segments(
                session_id,
                capture,
                source="session_ui_capture_close",
            )
            _commit_session_capture_assistant_segment(
                session_id,
                capture,
                boundary="capture_close",
            )
            _SESSION_UI_CAPTURE_CONTEXT.reset(token)
            for callback_id in callback_ids:
                event_bus.unsubscribe_by_id(callback_id)


def _reset_capture_stream_restart_boundary(
    s: Any,
    session_id: str,
    context: Any,
    capture: SessionTurnCapture,
) -> None:
    """Reset the live capture boundary for an LLM stream restart marker.

    清空失败 attempt 的进行中 thought 边界、partial content 与残留 running
    工具条目，并同步 text batcher / live output，让重试 attempt 的内容从干净
    边界开始写入。调用方（llm_status_event_proxy）负责兜底 try/except。
    """

    batcher = context.get("textBatcher") if isinstance(context, dict) else None
    capture.reset_stream_restart_boundary()
    if isinstance(batcher, _SessionUiCaptureTextBatcher):
        batcher.clear_thought()
        batcher.clear_response()
    else:
        s._set_session_live_output(session_id, turn_id=capture.turn_id, thought="")
        s._set_session_live_output(session_id, turn_id=capture.turn_id, content="")


def peek_uncommitted_live_stream_tail() -> tuple[str, str]:
    """Read the live assistant tail that has not been committed yet.

    Does not clear the capture. A recovery plan that declines must leave the
    tail in place for the existing failure path.
    """

    context = _SESSION_UI_CAPTURE_CONTEXT.get({})
    if not isinstance(context, dict):
        return "", ""
    capture = context.get("capture")
    batcher = context.get("textBatcher")
    text = ""
    thought = ""
    if capture is not None:
        try:
            text = str(capture.uncommitted_content_segment() or "")
        except Exception:
            text = str(getattr(capture, "content", "") or "")
        thought = str(getattr(capture, "thought", "") or "")
        if not thought:
            thought = str(getattr(capture, "_latest_thought_text", "") or "")
    if batcher is not None:
        pending_text = str(getattr(batcher, "_pending_response_content", "") or "")
        pending_thought = str(getattr(batcher, "_pending_thought_text", "") or "")
        if len(pending_text) > len(text):
            text = pending_text
        if len(pending_thought) > len(thought):
            thought = pending_thought
    return text, thought


def discard_uncommitted_live_stream_tail() -> None:
    """Drop the live uncommitted tail without journaling it as an assistant message."""

    context = _SESSION_UI_CAPTURE_CONTEXT.get({})
    if not isinstance(context, dict):
        return
    capture = context.get("capture")
    if not isinstance(capture, SessionTurnCapture):
        return
    session_id = str(context.get("sessionId") or "").strip()
    _reset_capture_stream_restart_boundary(_service(), session_id, context, capture)


def _ensure_session_ui_capture_hooks(ui: Any) -> None:
    s = _service()
    if bool(getattr(ui, "_vibelution_session_capture_wrapped", False)):
        return
    with _SESSION_UI_CAPTURE_LOCK:
        if bool(getattr(ui, "_vibelution_session_capture_wrapped", False)):
            return
        originals = {
            "note_protocol_item": getattr(ui, "note_protocol_item", None),
            "stream_thought": getattr(ui, "stream_thought", None),
            "clear_thought_stream": getattr(ui, "clear_thought_stream", None),
            "stream_response": getattr(ui, "stream_response", None),
            "commit_response_stream": getattr(ui, "commit_response_stream", None),
            "clear_response_stream": getattr(ui, "clear_response_stream", None),
            "set_pet_mental_state": getattr(ui, "set_pet_mental_state", None),
        }

        def active_context() -> dict[str, Any]:
            s = _service()
            context = _SESSION_UI_CAPTURE_CONTEXT.get({})
            if not isinstance(context, dict) or context.get("ui") is not ui:
                return {}
            return context

        def note_protocol_item_proxy(event: Any) -> None:
            original = originals.get("note_protocol_item")
            if callable(original):
                original(event)
            capture = active_context().get("capture")
            if isinstance(capture, SessionTurnCapture):
                capture.note_protocol_item(event)

        def stream_thought_proxy(text: str, done: bool = False):
            s = _service()
            original = originals.get("stream_thought")
            if callable(original):
                original(text, done=done)
            context = active_context()
            capture = context.get("capture")
            session_id = str(context.get("sessionId") or "").strip()
            if not isinstance(capture, SessionTurnCapture) or not session_id:
                return
            cleaned = s._sanitize_thought_delta_text(text)
            if cleaned:
                # Worker liveness heartbeat (throttled inside the helper): a
                # long thinking stream otherwise leaves the work-run updatedAt
                # frozen at the last tool result and can trip the stale sweep.
                _heartbeat_chat_turn_work_run(
                    session_id=session_id,
                    turn_id=capture.turn_id,
                    stage="worker_stream",
                )
                batcher = context.get("textBatcher")
                capture._note_cleaned_thought(cleaned)
                if not done:
                    s._set_session_model_thinking_live_output(
                        session_id,
                        turn_id=capture.turn_id,
                        thought_chars=len(cleaned),
                    )
                if isinstance(batcher, _SessionUiCaptureTextBatcher):
                    batcher.note_thought(capture.thought, feedback_events=capture.feedback_events)
                else:
                    s._set_session_live_output(
                        session_id,
                        turn_id=capture.turn_id,
                        thought=capture.thought,
                        feedback_events=capture.feedback_events,
                    )
            if done:
                capture.close_latest_thought_boundary()
                batcher = context.get("textBatcher")
                if isinstance(batcher, _SessionUiCaptureTextBatcher):
                    batcher.flush_thought(feedback_events=capture.feedback_events)
                else:
                    s._set_session_live_output(
                        session_id,
                        turn_id=capture.turn_id,
                        feedback_events=capture.feedback_events,
                    )

        def clear_thought_stream_proxy():
            s = _service()
            original = originals.get("clear_thought_stream")
            if callable(original):
                original()
            context = active_context()
            capture = context.get("capture")
            session_id = str(context.get("sessionId") or "").strip()
            if not isinstance(capture, SessionTurnCapture) or not session_id:
                return
            batcher = context.get("textBatcher")
            if isinstance(batcher, _SessionUiCaptureTextBatcher):
                batcher.clear_thought()
            else:
                s._set_session_live_output(session_id, turn_id=capture.turn_id, thought="")
            capture.clear_thought()

        def stream_response_proxy(text: str, done: bool = False):
            s = _service()
            original = originals.get("stream_response")
            if callable(original):
                original(text, done=done)
            context = active_context()
            capture = context.get("capture")
            session_id = str(context.get("sessionId") or "").strip()
            if not isinstance(capture, SessionTurnCapture) or not session_id:
                return
            cleaned = (
                s._sanitize_message_content("assistant", text)
                if done
                else s._sanitize_message_delta_content("assistant", text)
            )
            if cleaned or done:
                # Worker liveness heartbeat (throttled inside the helper): a
                # long response stream otherwise leaves the work-run updatedAt
                # frozen at the last tool result and can trip the stale sweep.
                _heartbeat_chat_turn_work_run(
                    session_id=session_id,
                    turn_id=capture.turn_id,
                    stage="worker_stream",
                )
                capture.close_latest_thought_boundary()
                previous = str(capture.content or "")
                next_content = cleaned if done else f"{previous}{cleaned}" if previous else cleaned
                if done:
                    capture.rebase_protocol_content()
                # Stream callbacks provide deltas until the terminal callback,
                # which provides the authoritative complete response.
                capture.content = next_content
                batcher = context.get("textBatcher")
                if isinstance(batcher, _SessionUiCaptureTextBatcher):
                    batcher.note_response(next_content, done=done)
                else:
                    s._set_session_live_output(
                        session_id,
                        turn_id=capture.turn_id,
                        stage="assistant_response",
                        content=next_content,
                    )
            elif done:
                batcher = context.get("textBatcher")
                if isinstance(batcher, _SessionUiCaptureTextBatcher):
                    batcher.flush_all()

        def commit_response_stream_proxy(boundary: str = "guidance") -> str:
            s = _service()
            original = originals.get("commit_response_stream")
            original_text = ""
            if callable(original):
                original_text = str(original(boundary) or "")
            context = active_context()
            capture = context.get("capture")
            session_id = str(context.get("sessionId") or "").strip()
            if not isinstance(capture, SessionTurnCapture) or not session_id:
                return original_text
            batcher = context.get("textBatcher")
            if isinstance(batcher, _SessionUiCaptureTextBatcher):
                batcher.flush_all()
            prefix = _commit_session_capture_guidance_prefix(
                session_id, capture, boundary=boundary,
            )
            capture.clear_content()
            if isinstance(batcher, _SessionUiCaptureTextBatcher):
                batcher.clear_response()
            s._set_session_live_output(
                session_id,
                turn_id=capture.turn_id,
                stage="assistant_response",
                content="",
                feedback_events=capture.feedback_events,
            )
            return prefix or original_text

        def clear_response_stream_proxy():
            s = _service()
            original = originals.get("clear_response_stream")
            if callable(original):
                original()
            context = active_context()
            capture = context.get("capture")
            session_id = str(context.get("sessionId") or "").strip()
            if not isinstance(capture, SessionTurnCapture) or not session_id:
                return
            capture.clear_content()
            batcher = context.get("textBatcher")
            if isinstance(batcher, _SessionUiCaptureTextBatcher):
                batcher.clear_response()
            else:
                s._set_session_live_output(session_id, turn_id=capture.turn_id, content="")

        def set_pet_mental_state_proxy(mood: str = "", feeling: str = "", whisper: str = ""):
            s = _service()
            original = originals.get("set_pet_mental_state")
            if callable(original):
                original(mood=mood, feeling=feeling, whisper=whisper)
            context = active_context()
            capture = context.get("capture")
            session_id = str(context.get("sessionId") or "").strip()
            if not isinstance(capture, SessionTurnCapture) or not session_id:
                return
            if not s._is_mental_model_enabled_for_turn(context.get("mentalModelEnabled")):
                return
            batcher = context.get("textBatcher")
            if isinstance(batcher, _SessionUiCaptureTextBatcher):
                batcher.flush_all()
            capture.note_mental_state(mood=mood, feeling=feeling, whisper=whisper)
            snapshot = s._live_mental_snapshot(capture.mental_state, s.get_web_language())
            if snapshot is not None:
                s._set_session_live_output(
                    session_id,
                    turn_id=capture.turn_id,
                    mental_snapshot=snapshot,
                    feedback_events=capture.feedback_events,
                )

        setattr(ui, "_vibelution_session_capture_originals", originals)
        setattr(ui, "note_protocol_item", note_protocol_item_proxy)
        setattr(ui, "stream_thought", stream_thought_proxy)
        setattr(ui, "clear_thought_stream", clear_thought_stream_proxy)
        setattr(ui, "stream_response", stream_response_proxy)
        setattr(ui, "commit_response_stream", commit_response_stream_proxy)
        setattr(ui, "clear_response_stream", clear_response_stream_proxy)
        setattr(ui, "set_pet_mental_state", set_pet_mental_state_proxy)
        setattr(ui, "_vibelution_session_capture_wrapped", True)
