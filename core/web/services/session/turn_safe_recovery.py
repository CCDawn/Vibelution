"""Bounded safe retry policy for an empty session model response.

The session worker owns the turn lifecycle and persistence.  This module only
answers whether the current model result is a transient empty response that may
be retried once without replaying tools, side effects, stops, or visible work.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


EMPTY_RESPONSE_RECOVERY_MAX_ATTEMPTS = 1
EMPTY_RESPONSE_RECOVERY_PAUSE_REASON = "empty_response_recovery_exhausted"
EMPTY_RESPONSE_RECOVERY_MANUAL_CONTINUE_HINT = (
    "模型连续返回空响应且没有执行工具；已停止自动重试，发送“继续”可手动接续本轮。"
)
EMPTY_RESPONSE_RECOVERY_NEXT_ACTION = (
    "发送“继续”手动接续本轮；不要重复已完成的工具或文件操作。"
)

SAFE_REASON_ELIGIBLE = "safe_empty_response"
SAFE_REASON_NOT_EMPTY_RESPONSE = "not_empty_response"
SAFE_REASON_VISIBLE_OUTPUT = "visible_output_present"
SAFE_REASON_STRUCTURED_OUTPUT = "structured_output_present"
SAFE_REASON_TOOL_OR_SIDE_EFFECT = "tool_or_side_effect_present"
SAFE_REASON_STOP_OR_INTERRUPT = "stop_or_interrupt_present"
SAFE_REASON_FAILURE = "failure_present"
SAFE_REASON_INTENTIONAL_OUTCOME = "intentional_outcome_present"
SAFE_REASON_ALREADY_PAUSED = "already_paused"
SAFE_REASON_PRIOR_ACTIVITY = "prior_turn_activity_present"

_EMPTY_RESPONSE_STATUSES = frozenset({"completed", "needs_continue"})
_TERMINAL_OVERRIDE_STATUSES = frozenset(
    {
        "failed",
        "failed_provider",
        "failed_runtime",
        "timeout",
        "error",
        "stopped",
        "stopped_by_user",
        "cancelled",
        "canceled",
        "aborted",
        "interrupted",
        "paused",
        "paused_limit",
        "force_stopping",
        "stop_failed",
        "superseded",
    }
)
_VISIBLE_TEXT_KEYS = (
    "raw_output",
    "rawOutput",
    "summary",
    "message",
    "content",
    "assistant_message",
    "assistantMessage",
    "assistant_text",
    "assistantText",
    "visible_reply",
    "visibleReply",
    "final_answer",
    "finalAnswer",
    "final_response",
    "finalResponse",
    "answer",
    "output",
    "text",
)
_STRUCTURED_OUTPUT_KEYS = (
    "thought",
    "reasoning",
    "reasoning_content",
    "reasoningContent",
    "findings",
    "evidence",
    "recommended_next_action",
    "recommendedNextAction",
    "verification_status",
    "verificationStatus",
    "verification_summary",
    "verificationSummary",
    "blocked_reason",
    "blockedReason",
    "required_user_input",
    "requiredUserInput",
)
_STOP_KEYS = (
    "stop_requested",
    "stopRequested",
    "stop_reason",
    "stopReason",
    "interrupted",
    "is_interrupted",
    "isInterrupted",
    "interruption",
    "interruption_reason",
    "turn_pause",
    "turnPause",
    "pause_requested",
    "pauseRequested",
)
_FAILURE_KEYS = (
    "llm_failure",
    "llmFailure",
    "main_loop_exception",
    "mainLoopException",
    "failure",
    "error",
    "error_message",
    "errorMessage",
)
_TOOL_AND_SIDE_EFFECT_KEYS = frozenset(
    {
        "tool_calls",
        "toolCalls",
        "tool_trace",
        "toolTrace",
        "tools",
        "tool_call_count",
        "toolCallCount",
        "read_files",
        "readFiles",
        "changed_files",
        "changedFiles",
        "files_written",
        "filesWritten",
        "executed_tools",
        "executedTools",
        "side_effects",
        "sideEffects",
        "has_side_effects",
        "hasSideEffects",
        "mutations",
        "mutated",
        "write_performed",
        "writePerformed",
    }
)
_INTENTIONAL_OUTCOMES = frozenset(
    {
        "done",
        "blocked",
        "needs_input",
        "needs_user_input",
        "failed",
        "cancelled",
        "canceled",
        "stopped",
        "superseded",
    }
)


@dataclass(frozen=True)
class SafeEmptyResponseAssessment:
    eligible: bool
    reason: str


def safe_empty_response_retry_budget() -> int:
    """Return the operator-gated retry budget, capped at one for this stage."""

    from core.session_recovery_flags import (
        is_session_recovery_enabled,
        session_recovery_max_auto_retries,
    )

    if not is_session_recovery_enabled():
        return 0
    configured = max(0, int(session_recovery_max_auto_retries() or 0))
    return min(EMPTY_RESPONSE_RECOVERY_MAX_ATTEMPTS, configured)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _meaningful(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_meaningful(item) for item in value)
    if isinstance(value, Mapping):
        return any(_meaningful(item) for item in value.values())
    return True


def _normalized_text_has_value(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    return _meaningful(value)


def _has_any_key(root: Mapping[str, Any], keys: tuple[str, ...]) -> bool:
    return any(_meaningful(root.get(key)) for key in keys)


def _nested_activity(root: Mapping[str, Any], depth: int = 0) -> bool:
    if depth > 3:
        return False
    for key, value in root.items():
        if str(key) in _TOOL_AND_SIDE_EFFECT_KEYS and _meaningful(value):
            return True
        if isinstance(value, Mapping) and _nested_activity(value, depth + 1):
            return True
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, Mapping) and _nested_activity(item, depth + 1):
                    return True
    return False


def _capture_value(capture: Any, key: str, default: Any = None) -> Any:
    if isinstance(capture, Mapping):
        return capture.get(key, default)
    return getattr(capture, key, default)


def _turn_capture_has_visible_or_structured_output(capture: Any) -> bool:
    if capture is None:
        return False
    for key in (
        "content",
        "thought",
        "_latest_thought_text",
        "_last_recorded_thought_text",
        "_thought_summary_prefix",
        "_thought_summary_value",
    ):
        if _normalized_text_has_value(_capture_value(capture, key, "")):
            return True
    if _meaningful(_capture_value(capture, "mental_state", {})):
        return True
    if _meaningful(_capture_value(capture, "_evicted_thought_events", [])):
        return True
    feedback_events = _capture_value(capture, "feedback_events", [])
    if isinstance(feedback_events, (list, tuple)):
        for event in feedback_events:
            if not isinstance(event, Mapping):
                continue
            kind = str(event.get("kind") or "").strip().lower()
            if kind not in {"assistant_text", "thought", "mental"}:
                continue
            if any(
                _normalized_text_has_value(event.get(key))
                for key in ("content", "summary", "resultPreview", "text")
            ):
                return True
    return False


def _turn_capture_has_tool_or_side_effect(capture: Any) -> bool:
    if capture is None:
        return False
    if _meaningful(_capture_value(capture, "tool_calls", [])):
        return True
    feedback_events = _capture_value(capture, "feedback_events", [])
    return isinstance(feedback_events, (list, tuple)) and any(
        isinstance(event, Mapping)
        and str(event.get("kind") or "").strip().lower() == "tool"
        for event in feedback_events
    )


def _intentional_outcome(root: Mapping[str, Any], metadata: Mapping[str, Any]) -> bool:
    for key in ("outcome", "task_outcome", "taskOutcome"):
        if str(root.get(key) or "").strip().lower() in _INTENTIONAL_OUTCOMES:
            return True
    for key in ("chat_contract_explicit_outcome", "explicit_outcome"):
        if str(metadata.get(key) or "").strip().lower() in _INTENTIONAL_OUTCOMES:
            return True
    return bool(
        root.get("needs_user_input")
        or root.get("requires_user_input")
        or root.get("needsUserInput")
    )


def result_has_effective_activity(result: Any, *, turn_capture: Any = None) -> bool:
    """True when the turn already produced output, tools, or a side effect."""

    if _turn_capture_has_visible_or_structured_output(turn_capture):
        return True
    if _turn_capture_has_tool_or_side_effect(turn_capture):
        return True
    if not isinstance(result, Mapping):
        return False
    metadata = _mapping(result.get("metadata"))
    if _has_any_key(result, _VISIBLE_TEXT_KEYS) or _has_any_key(result, _STRUCTURED_OUTPUT_KEYS):
        return True
    if _nested_activity(result) or _nested_activity(metadata):
        return True
    return _intentional_outcome(result, metadata)


def assess_safe_empty_response_recovery(
    result: Any,
    *,
    turn_capture: Any = None,
    blocked_by_turn_activity: bool = False,
) -> SafeEmptyResponseAssessment:
    """Classify whether one same-turn retry is safe for this model result."""

    if not isinstance(result, Mapping):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_NOT_EMPTY_RESPONSE)
    status = str(result.get("status") or "").strip().lower()
    if status in _TERMINAL_OVERRIDE_STATUSES or status not in _EMPTY_RESPONSE_STATUSES:
        if status in _TERMINAL_OVERRIDE_STATUSES:
            if status.startswith("failed") or status in {"timeout", "error"}:
                return SafeEmptyResponseAssessment(False, SAFE_REASON_FAILURE)
            return SafeEmptyResponseAssessment(False, SAFE_REASON_STOP_OR_INTERRUPT)
        return SafeEmptyResponseAssessment(False, SAFE_REASON_NOT_EMPTY_RESPONSE)

    metadata = _mapping(result.get("metadata"))
    if _has_any_key(result, _STOP_KEYS) or _has_any_key(metadata, _STOP_KEYS):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_STOP_OR_INTERRUPT)
    if _has_any_key(result, _FAILURE_KEYS) or _has_any_key(metadata, _FAILURE_KEYS):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_FAILURE)
    if _meaningful(metadata.get("continuation_pause_reason")) or bool(
        metadata.get("continuation_limit_reached")
    ):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_ALREADY_PAUSED)
    if _intentional_outcome(result, metadata):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_INTENTIONAL_OUTCOME)
    if _has_any_key(result, _VISIBLE_TEXT_KEYS):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_VISIBLE_OUTPUT)
    if _has_any_key(result, _STRUCTURED_OUTPUT_KEYS):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_STRUCTURED_OUTPUT)
    if _nested_activity(result) or _nested_activity(metadata):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_TOOL_OR_SIDE_EFFECT)
    if _turn_capture_has_visible_or_structured_output(turn_capture):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_VISIBLE_OUTPUT)
    if _turn_capture_has_tool_or_side_effect(turn_capture):
        return SafeEmptyResponseAssessment(False, SAFE_REASON_TOOL_OR_SIDE_EFFECT)
    if blocked_by_turn_activity:
        return SafeEmptyResponseAssessment(False, SAFE_REASON_PRIOR_ACTIVITY)
    return SafeEmptyResponseAssessment(True, SAFE_REASON_ELIGIBLE)


__all__ = [
    "EMPTY_RESPONSE_RECOVERY_MANUAL_CONTINUE_HINT",
    "EMPTY_RESPONSE_RECOVERY_MAX_ATTEMPTS",
    "EMPTY_RESPONSE_RECOVERY_NEXT_ACTION",
    "EMPTY_RESPONSE_RECOVERY_PAUSE_REASON",
    "SafeEmptyResponseAssessment",
    "assess_safe_empty_response_recovery",
    "result_has_effective_activity",
    "safe_empty_response_retry_budget",
]
