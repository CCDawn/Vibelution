"""Bounded step summary for the startup-sweep resume prompt.

After a workbench restart the sweep resubmits the interrupted turn's original
prompt verbatim as the newest user message. That verbatim prompt competes with
the replayed ``turn_interrupted`` guidance, and the model tends to redo the
whole task from scratch because it cannot tell which tool calls had finished
and which one was cut off. This module distills the interrupted turn's journal
events into a short step summary — completed tool calls (total + top tool
names), aborted calls (started but never returned a result), and the optional
``pause`` object the step-boundary pause feature may have stamped on the
``turn_interrupted`` payload — plus an explicit continue-from-where-it-broke
instruction.

The summary is appended to the ``session_recovery_resumed`` row content. The
journal projection turns that content into a model-visible assistant message
(``_session_recovery_resumed_message_from_event``); the timeline renders only
its own fixed label plus ``turnLabel``/``attempt`` metadata, so the extra text
never bloats the UI row.

Pure functions only: no I/O, no service state. Tests feed synthetic journal
events directly. The ``VIBELUTION_RESUME_STEP_SUMMARY=0`` kill switch falls
back to the pre-existing plain status text.
"""

from __future__ import annotations

import os
from collections import Counter
from typing import Any

from core.chat.turn_journal import (
    EVENT_CLI_TASK_RESULT,
    EVENT_CLI_TASK_SENT,
    EVENT_TOOL_CALL_STARTED,
    EVENT_TOOL_RESULT,
    EVENT_TURN_INTERRUPTED,
    _event_tool_call_id,
    _event_tool_correlation_key,
    fold_active_events,
)

RESUME_STEP_SUMMARY_ENV = "VIBELUTION_RESUME_STEP_SUMMARY"

# Total cap on the appended summary text (Chinese characters count as one).
_SUMMARY_MAX_CHARS = 600
# Distinct tool names listed per enumeration (completed / aborted / pending).
_SUMMARY_MAX_TOOL_NAMES = 8

# Replay spells nameless CLI task rows ``cli_agent_run_tool``; mirror that so
# the summary names exactly what the model sees in its replayed context.
_CLI_TASK_EVENT_TYPES = frozenset({EVENT_CLI_TASK_SENT, EVENT_CLI_TASK_RESULT})
_CLI_TASK_FALLBACK_NAME = "cli_agent_run_tool"

_STARTED_TOOL_EVENT_TYPES = frozenset({EVENT_TOOL_CALL_STARTED, EVENT_CLI_TASK_SENT})
_RESULT_TOOL_EVENT_TYPES = frozenset({EVENT_TOOL_RESULT, EVENT_CLI_TASK_RESULT})

_GUIDANCE = "继续指引：从上次中断处继续完成原任务，不要重复已经完成的工具调用。"
_SIDE_EFFECT_NOTE = (
    "被中止的调用可能已产生副作用（如写文件、执行命令），"
    "重做前先核对实际状态再决定是否重做。"
)
_PROGRESS_HEAD = "上一轮进度："
_COMPLETED_HEAD = "已完成工具调用"
_ABORTED_HEAD = "被中止（已开始、未返回结果）的调用："
_PAUSE_HEAD = "任务在第"
_PAUSE_ITERATION_TAIL = "步暂停"
_PENDING_HEAD = "未执行的调用："


def resume_step_summary_enabled() -> bool:
    """Kill switch: ``VIBELUTION_RESUME_STEP_SUMMARY=0`` restores the old text."""

    raw = str(os.environ.get(RESUME_STEP_SUMMARY_ENV) or "").strip().lower()
    if not raw:
        return True
    return raw not in {"0", "false", "no", "off", "disabled"}


def turn_interrupted_payload(events: list[Any], turn_id: str) -> dict[str, Any]:
    """The newest ``turn_interrupted`` payload recorded for ``turn_id``."""

    wanted = str(turn_id or "").strip()
    if not wanted:
        return {}
    for event in reversed(list(events or [])):
        if str(getattr(event, "event_type", "") or "").strip() != EVENT_TURN_INTERRUPTED:
            continue
        if str(getattr(event, "turn_id", "") or "").strip() != wanted:
            continue
        payload = getattr(event, "payload", None)
        return dict(payload) if isinstance(payload, dict) else {}
    return {}


def _tool_event_name(event: Any) -> str:
    """The tool name a replayed row would carry for this journal event."""

    payload = getattr(event, "payload", None)
    tool_call = (
        dict(payload.get("toolCall") or payload.get("tool_call") or payload)
        if isinstance(payload, dict)
        else {}
    )
    name = str(
        tool_call.get("name")
        or tool_call.get("toolName")
        or tool_call.get("tool_name")
        or ""
    ).strip()
    if not name and str(getattr(event, "event_type", "") or "") in _CLI_TASK_EVENT_TYPES:
        return _CLI_TASK_FALLBACK_NAME
    return name


def _visible_turn_events(events: list[Any], turn_id: str) -> list[Any]:
    """The folded, model-visible events of ``turn_id`` (mirrors replay input)."""

    wanted = str(turn_id or "").strip()
    if not wanted:
        return []
    return [
        event
        for event in fold_active_events(list(events or []))
        if str(getattr(event, "turn_id", "") or "").strip() == wanted
        and getattr(event, "visible_in_model", True)
    ]


def _dedupe_names(names: list[str], limit: int) -> list[str]:
    unique: list[str] = []
    for name in names:
        if name and name not in unique:
            unique.append(name)
        if len(unique) >= limit:
            break
    return unique


def _top_completed_names(counter: Counter[str], limit: int) -> list[str]:
    """Most frequent tool names first, frequency ties in first-seen order."""

    return [name for name, _count in counter.most_common(limit)]


def _completed_fragment(total: int, counter: Counter[str], name_limit: int) -> str:
    fragment = f"{_COMPLETED_HEAD} {total} 次"
    names = _top_completed_names(counter, name_limit)
    if names:
        fragment += "（" + "、".join(f"{name}×{counter[name]}" for name in names) + "）"
    return fragment


def _aborted_fragment(aborted_names: list[str], name_limit: int) -> str:
    return _ABORTED_HEAD + "、".join(_dedupe_names(aborted_names, name_limit))


def _pause_pending_names(
    pause: dict[str, Any], turn_events: list[Any]
) -> tuple[int, list[str], list[str]]:
    """(iteration, pending call names, pending call ids) from the
    step-boundary ``pause`` object.

    ``pendingToolCallIds`` carries call ids, not names; they are resolved
    against the turn's started tool events. Ids that map to no known started
    call are omitted instead of leaking raw ids into the prompt. Both fields
    are optional: the pause feature may land them independently.
    """

    iteration = 0
    raw_iteration = pause.get("iteration")
    try:
        iteration = int(raw_iteration)
    except (TypeError, ValueError):
        iteration = 0
    pending_ids = [str(item or "").strip() for item in list(pause.get("pendingToolCallIds") or [])]
    pending_ids = [item for item in pending_ids if item]
    names: list[str] = []
    if pending_ids:
        name_by_call_id: dict[str, str] = {}
        for event in turn_events:
            if str(getattr(event, "event_type", "") or "") not in _STARTED_TOOL_EVENT_TYPES:
                continue
            call_id = _event_tool_call_id(event)
            if call_id:
                name_by_call_id.setdefault(call_id, _tool_event_name(event))
        for call_id in pending_ids:
            name = name_by_call_id.get(call_id, "")
            if name:
                names.append(name)
    return iteration, names, pending_ids


def _pause_fragment(
    pause: dict[str, Any], turn_events: list[Any], name_limit: int
) -> tuple[str, set[str]]:
    """The pause sentence plus the pending call ids it already accounts for.

    The ids let the aborted-call scan skip calls the pause object already
    reports, so one interrupted call is never listed twice.
    """

    parts: list[str] = []
    iteration, pending_names, pending_ids = _pause_pending_names(pause, turn_events)
    if iteration >= 1:
        parts.append(f"{_PAUSE_HEAD} {iteration} {_PAUSE_ITERATION_TAIL}")
    if pending_names:
        parts.append(_PENDING_HEAD + "、".join(_dedupe_names(pending_names, name_limit)))
    return "，".join(parts), set(pending_ids)


def _assemble_summary(
    *,
    completed_total: int,
    completed_counter: Counter[str],
    aborted_names: list[str],
    pause_fragment: str,
    name_limit: int,
) -> str:
    sentences: list[str] = [_GUIDANCE]
    if aborted_names:
        sentences.append(_SIDE_EFFECT_NOTE)
    progress_parts: list[str] = []
    if completed_total:
        progress_parts.append(_completed_fragment(completed_total, completed_counter, name_limit))
    if aborted_names:
        progress_parts.append(_aborted_fragment(aborted_names, name_limit))
    if pause_fragment:
        progress_parts.append(pause_fragment)
    if not progress_parts:
        return ""
    sentences.append(_PROGRESS_HEAD + "；".join(progress_parts) + "。")
    return "".join(sentences)


def build_resume_step_summary(
    events: list[Any],
    turn_id: str,
    *,
    interrupted_payload: dict[str, Any] | None = None,
) -> str:
    """The bounded step summary for the interrupted turn, or "" when there is
    nothing to add.

    A turn with no tool activity and no ``pause`` object returns "" so the
    caller keeps the pre-existing plain status text — no invented checklist
    for pure-text turns. Guidance is placed first so even a hard length cut
    never drops the instruction.
    """

    wanted = str(turn_id or "").strip()
    if not wanted:
        return ""
    all_events = list(events or [])
    turn_events = _visible_turn_events(all_events, wanted)
    if not turn_events and not (interrupted_payload or {}).get("pause"):
        return ""
    # Replay resolves started calls against result keys from the whole
    # journal; mirror that scope so "aborted" matches what the model sees.
    resolved_keys = {
        key
        for event in all_events
        if getattr(event, "visible_in_model", True)
        and str(getattr(event, "event_type", "") or "") in _RESULT_TOOL_EVENT_TYPES
        for key in [_event_tool_correlation_key(event)]
        if key
    }
    completed_counter: Counter[str] = Counter()
    completed_total = 0
    started_name_by_key: dict[str, str] = {}
    started_id_by_key: dict[str, str] = {}
    aborted_names: list[str] = []
    # The summary describes the interrupted turn's own work, so the activity
    # scan is turn-scoped; only the resolved-key scope mirrors replay.
    for event in turn_events:
        event_type = str(getattr(event, "event_type", "") or "")
        if event_type in _RESULT_TOOL_EVENT_TYPES:
            completed_total += 1
            name = _tool_event_name(event)
            if name:
                completed_counter[name] += 1
        elif event_type in _STARTED_TOOL_EVENT_TYPES:
            key = _event_tool_correlation_key(event)
            if key:
                started_name_by_key.setdefault(key, _tool_event_name(event))
                started_id_by_key.setdefault(key, _event_tool_call_id(event))
    for key, name in started_name_by_key.items():
        if key not in resolved_keys and name:
            aborted_names.append(name)

    pause: dict[str, Any] = {}
    payload = interrupted_payload if isinstance(interrupted_payload, dict) else {}
    raw_pause = payload.get("pause")
    if isinstance(raw_pause, dict):
        pause = raw_pause

    # The pause object is the finer authority for the calls it explicitly
    # lists; keep them out of the aborted list so one interrupted call is
    # never reported twice.
    pause_fragment, pause_pending_ids = (
        _pause_fragment(pause, turn_events, _SUMMARY_MAX_TOOL_NAMES)
        if pause
        else ("", set())
    )
    if pause_pending_ids:
        aborted_names = [
            name
            for key, name in started_name_by_key.items()
            if key not in resolved_keys
            and name
            and started_id_by_key.get(key, "") not in pause_pending_ids
        ]

    # Progressive compaction: shrink the name lists before ever cutting text.
    summary = ""
    for name_limit in (_SUMMARY_MAX_TOOL_NAMES, 4, 2, 1, 0):
        summary = _assemble_summary(
            completed_total=completed_total,
            completed_counter=completed_counter,
            aborted_names=aborted_names,
            pause_fragment=pause_fragment,
            name_limit=name_limit,
        )
        if len(summary) <= _SUMMARY_MAX_CHARS:
            return summary
    return summary[:_SUMMARY_MAX_CHARS]
