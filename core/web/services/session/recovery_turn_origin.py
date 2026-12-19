"""Classify whether a startup-recovery turn belongs to an ordinary user.

External task sessions can also carry ordinary workbench turns and queued user
rows. A restart must resume those ordinary turns, but it must never replay an
external task's own turns: external task authority and its approval bindings
are process-local, so the external agent owner reconciles those turns itself.

The decision reads the journal's durable ``user_message`` event and, for a
startup-resumed chain, follows ``recoveredTurnId`` back to its origin with a
bounded depth. Missing, damaged, unknown, or external-marked origins fail
closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

EVENT_USER_MESSAGE = "user_message"
EXTERNAL_TASK_SOURCE = "external_agent_task"
MAX_ANCESTOR_DEPTH = 32

_GUIDANCE_KINDS = frozenset({"user_guidance", "user_interrupt_guidance"})
_EXTERNAL_MARKER_KEYS = frozenset({
    "externalTaskId",
    "taskId",
    "effectivePermissionProfile",
    "runtimeRevision",
})

# An external-marked session requires explicit proof that a turn started from
# an ordinary user submission; a damaged/old task turn with a stripped source
# must not be mistaken for one.
_EXTERNAL_SESSION_USER_SOURCES = frozenset({
    "raw",
    "edited_user_message",
    "regenerated_user_message",
    "queued_turn",
})

_EVENT_SUBMIT_SOURCES = frozenset({
    "submit",
    "test",
    "submit_session_message",
    "edit_and_resubmit_session_message",
    "regenerate_session_message",
    "agent_kernel_collab_landing",
    "legacy_chat_state_import",
    "queued_turn_control_notice",
    "session_service",
})

_PAYLOAD_SOURCES = frozenset({
    "raw",
    "edited_user_message",
    "regenerated_user_message",
    "queued_turn",
    "queued_notice_batch",
    "queued_turn_control_notice",
    "task_notification",
    "subagent_message",
    "generic_team_workflow",
    "managed_continuation",
    "agent_inbox",
    "agent_perception",
    "supervised_evolution",
    "child_session_autostart",
    "self_evolution_candidate_review",
    "launcher_assistant_subscription",
    "agent_collaboration",
    "proactive_plugin",
    "self_observation",
    "hot_restart_resume",
    "external_team_blueprint",
    "external_operator_management",
    "financial_team_synthesis",
})


@dataclass(frozen=True)
class TurnOriginVerdict:
    ordinary_user: bool
    reason: str = ""


def classify_turn_origin(
    events: Any,
    turn_id: str,
    *,
    external_session: bool = False,
) -> TurnOriginVerdict:
    """Whether ``turn_id`` traces back to an ordinary user submission.

    ``reason`` is empty for ordinary turns, ``external_task`` when the turn
    or any ancestor carries external task markers, or ``unknown_origin`` when
    the chain is missing, malformed, cyclic, too deep, or from an unknown
    source. Every non-ordinary outcome is fail-closed.
    """

    normalized_turn_id = str(turn_id or "").strip()
    if not normalized_turn_id:
        return TurnOriginVerdict(False, "unknown_origin")
    rows = list(events or ())
    seen: set[str] = set()
    cursor = normalized_turn_id
    for _ in range(MAX_ANCESTOR_DEPTH):
        if not cursor or cursor in seen:
            return TurnOriginVerdict(False, "unknown_origin")
        seen.add(cursor)
        user_events = _user_events_for_turn(rows, cursor)
        if not user_events:
            return TurnOriginVerdict(False, "unknown_origin")
        if any(_has_external_marker(row) for row in _all_user_events_for_turn(rows, cursor)):
            return TurnOriginVerdict(False, "external_task")
        inspected = _inspect_origin_event(user_events[0])
        if inspected is None:
            return TurnOriginVerdict(False, "unknown_origin")
        event_source, payload_source, metadata = inspected
        if _is_hot_restart_resume(event_source, payload_source, metadata):
            parent = metadata.get("recoveredTurnId")
            if not isinstance(parent, str) or not parent.strip():
                return TurnOriginVerdict(False, "unknown_origin")
            cursor = parent.strip()
            continue
        if _is_ordinary_origin(
            event_source,
            payload_source,
            external_session=external_session,
        ):
            return TurnOriginVerdict(True)
        return TurnOriginVerdict(False, "unknown_origin")
    return TurnOriginVerdict(False, "unknown_origin")


def _payload(event: Any) -> dict[str, Any] | None:
    payload = getattr(event, "payload", None)
    return payload if isinstance(payload, dict) else None


def _metadata(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if payload is None:
        return None
    metadata = payload.get("metadata")
    if metadata is None:
        return {}
    return metadata if isinstance(metadata, dict) else None


def _all_user_events_for_turn(rows: list[Any], turn_id: str) -> list[Any]:
    return [
        event
        for event in rows
        if str(getattr(event, "event_type", "") or "").strip() == EVENT_USER_MESSAGE
        and str(getattr(event, "turn_id", "") or "").strip() == turn_id
    ]


def _user_events_for_turn(rows: list[Any], turn_id: str) -> list[Any]:
    events: list[Any] = []
    for event in _all_user_events_for_turn(rows, turn_id):
        metadata = _metadata(_payload(event))
        if metadata is not None and str(metadata.get("kind") or "").strip() in _GUIDANCE_KINDS:
            continue
        events.append(event)
    return events


def _has_external_marker(event: Any) -> bool:
    payload = _payload(event)
    if payload is None:
        return False
    metadata = _metadata(payload)
    if metadata is None:
        return False
    event_source = str(getattr(event, "source", "") or "").strip()
    raw_payload_source = payload.get("source")
    payload_source = (
        str(raw_payload_source).strip() if isinstance(raw_payload_source, str) else ""
    )
    metadata_source = str(metadata.get("source") or "").strip()
    if EXTERNAL_TASK_SOURCE in {event_source, payload_source, metadata_source}:
        return True
    if str(metadata.get("kind") or "").strip() == EXTERNAL_TASK_SOURCE:
        return True
    if any(key in metadata for key in _EXTERNAL_MARKER_KEYS):
        return True
    if metadata.get("allowInternalAutoContinue") is True:
        return True
    if "continuationIndex" in metadata:
        return True
    return False


def _inspect_origin_event(event: Any) -> tuple[str, str, dict[str, Any]] | None:
    payload = _payload(event)
    if payload is None:
        return None
    metadata = _metadata(payload)
    if metadata is None:
        return None
    event_source = str(getattr(event, "source", "") or "").strip()
    raw_payload_source = payload.get("source")
    if raw_payload_source in (None, ""):
        payload_source = ""
    elif isinstance(raw_payload_source, str):
        payload_source = raw_payload_source.strip()
        if not payload_source:
            return None
    else:
        return None
    return event_source, payload_source, metadata


def _is_hot_restart_resume(
    event_source: str,
    payload_source: str,
    metadata: dict[str, Any],
) -> bool:
    return (
        str(metadata.get("kind") or "").strip() == "hot_restart_resume"
        or payload_source == "hot_restart_resume"
        or event_source == "hot_restart_resume"
    )


def _is_ordinary_origin(
    event_source: str,
    payload_source: str,
    *,
    external_session: bool,
) -> bool:
    if external_session:
        return payload_source in _EXTERNAL_SESSION_USER_SOURCES
    if payload_source:
        return payload_source in _PAYLOAD_SOURCES
    return event_source in _EVENT_SUBMIT_SOURCES
