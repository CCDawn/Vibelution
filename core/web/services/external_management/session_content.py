"""ACL-gated, redacted, bounded session content summary reader."""
from __future__ import annotations

import unicodedata
from itertools import islice
from pathlib import Path
from typing import Any

from core.logging.value_redaction import redact_sensitive_text
from core.web.services.personal_assistant_project.workspace import redact as redact_literal_credentials
from core.web.services.session.export_html import _group_messages_into_turns, _message_turn_id

from .service import ManagementError
from .session_content_contracts import (
    SessionContentSummaryQuery,
    SessionContentSummaryResponse,
)
from .workspace import _validated_session_snapshot


def _clean_control_chars(text: str) -> str:
    return "".join(
        ch if ch in ("\n", "\t") or unicodedata.category(ch) not in {"Cc", "Cf", "Cs"} else " "
        for ch in text
    ).strip()


def _extract_message_text(message: dict[str, Any]) -> str:
    raw = message.get("content")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text") or item.get("content")
                if isinstance(text, str) and text.strip():
                    parts.append(text)
        return "\n".join(parts)
    for fallback_key in ("text", "summary"):
        val = message.get(fallback_key)
        if isinstance(val, str):
            return val
    return ""


def _redact_text(text: str) -> tuple[str, bool]:
    cleaned = _clean_control_chars(text)
    if not cleaned:
        return "", False
    # Redact using both project-wide value-level scanner and literal-credential scanner.
    step1 = redact_sensitive_text(cleaned)
    step2 = redact_literal_credentials(step1)
    return step2, (step2 != cleaned)


def _truncate_text(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    if limit <= 3:
        return text[:limit], True
    return text[: limit - 3] + "...", True


def _summarize_message(
    message: dict[str, Any] | None,
    *,
    role: str,
    max_chars: int,
) -> tuple[dict[str, Any] | None, bool, bool]:
    if not isinstance(message, dict):
        return None, False, False
    raw_text = _extract_message_text(message)
    redacted_text, was_redacted = _redact_text(raw_text)
    bounded_text, was_truncated = _truncate_text(redacted_text, max_chars)
    created_at = _clean_control_chars(
        str(message.get("createdAt") or message.get("created_at") or message.get("timestamp") or "")
    )[:64]
    status = _clean_control_chars(str(message.get("status") or ""))[:32] if role == "assistant" else ""
    return (
        {
            "role": role,
            "text": bounded_text,
            "truncated": was_truncated,
            "createdAt": created_at,
            "status": status,
        },
        was_truncated,
        was_redacted,
    )


def _turn_text_chars(turn: dict[str, Any]) -> int:
    total = 0
    for key in ("user", "assistant"):
        part = turn.get(key)
        if isinstance(part, dict):
            total += len(part.get("text") or "")
    return total


def _apply_total_budget(turns: list[dict[str, Any]], max_total_chars: int) -> tuple[list[dict[str, Any]], bool]:
    """Keep the most recent turns within max_total_chars; trim oldest first."""
    selected_rev: list[dict[str, Any]] = []
    used = 0
    budget_truncated = False

    for turn in reversed(turns):
        cost = _turn_text_chars(turn)
        if used + cost <= max_total_chars:
            selected_rev.append(turn)
            used += cost
            continue
        remaining = max_total_chars - used
        if not selected_rev and remaining > 0:
            # Always preserve at least a clipped version of the latest turn.
            clipped = {"turnId": turn["turnId"], "user": None, "assistant": None}
            budget = remaining
            for key in ("user", "assistant"):
                part = turn.get(key)
                if isinstance(part, dict) and budget > 0:
                    share = budget if key == "assistant" or turn.get("assistant") is None else max(1, budget // 2)
                    text, did_clip = _truncate_text(part["text"], share)
                    clipped[key] = {**part, "text": text, "truncated": bool(part["truncated"] or did_clip)}
                    budget -= len(text)
            selected_rev.append(clipped)
            budget_truncated = True
        else:
            budget_truncated = True
        break

    selected_rev.reverse()
    return selected_rev, budget_truncated


def read_session_content_summary(
    project_root: Path,
    directory: Any,
    query: SessionContentSummaryQuery,
) -> dict[str, Any]:
    """Validate ordinary-session ACL, then return redacted summaries of recent turns."""
    from core.web.services import session_service

    # Enforce ordinary-session ACL & visibility gate before touching any transcript.
    _repository, row, _runtime = _validated_session_snapshot(project_root, directory, query.session_id)

    try:
        detail = session_service.get_session_detail(
            query.session_id,
            message_limit=max(40, query.max_turns * 6),
            transcript_scope="none",
            include_secondary=False,
            read_only=True,
        )
    except Exception:  # noqa: BLE001
        raise ManagementError("SESSION_CONTENT_UNAVAILABLE", 503) from None

    if not isinstance(detail, dict):
        raise ManagementError("SESSION_UNAVAILABLE", 404)

    raw_messages = detail.get("messages")
    if not isinstance(raw_messages, list):
        raw_messages = []

    # Only user & assistant messages enter turn grouping; system prompts are excluded.
    visible_messages = [
        msg for msg in raw_messages
        if isinstance(msg, dict) and str(msg.get("role") or "").strip().lower() in {"user", "assistant"}
    ]
    all_turns = _group_messages_into_turns(visible_messages)
    total_turns = len(all_turns)
    selected_raw_turns = all_turns[-query.max_turns:]
    truncated = total_turns > len(selected_raw_turns)

    title_raw = str(row.get("title") or detail.get("title") or "").strip()
    title_redacted, title_was_redacted = _redact_text(title_raw)
    title_bounded, _ = _truncate_text(title_redacted, 120)
    any_redacted = title_was_redacted

    projected_turns: list[dict[str, Any]] = []
    projected_user_turn_ids = []
    for raw_turn in selected_raw_turns:
        user_summary, u_trunc, u_red = _summarize_message(
            raw_turn.get("user"), role="user", max_chars=query.max_message_chars
        )
        asst_summary, a_trunc, a_red = _summarize_message(
            raw_turn.get("assistant"), role="assistant", max_chars=query.max_message_chars
        )
        if user_summary is None and asst_summary is None:
            continue
        truncated = truncated or u_trunc or a_trunc
        any_redacted = any_redacted or u_red or a_red
        turn_id = _clean_control_chars(str(raw_turn.get("turnId") or ""))[:160]
        projected_turns.append({"turnId": turn_id, "user": user_summary, "assistant": asst_summary})
        if query.include_activity:
            projected_user_turn_ids.append(_message_turn_id(raw_turn["user"]) if user_summary is not None else "")

    bounded_turns, budget_truncated = _apply_total_budget(projected_turns, query.max_total_chars)
    truncated = truncated or budget_truncated

    activity = {}
    if query.include_activity:
        from core.web.services.session.journal_bridge import load_session_conversation_events_cached
        from core.web.services.session.managed_continuation import session_waits_for_person, waits_for_person_rail_enabled
        from .session_message import is_subscription_input

        events = load_session_conversation_events_cached(query.session_id, project_root=project_root)
        subscription_turns = {event.turn_id for event in events
                              if is_subscription_input(event, query.session_id, str(row["agentId"]))}
        retained_user_turn_ids = islice(projected_user_turn_ids, len(projected_turns) - len(bounded_turns), None)
        activity["activity"] = {
            "waitingForPerson": waits_for_person_rail_enabled()
            and session_waits_for_person(session_service, query.session_id),
            "launcherSubscriptionTurnIds": [
                turn["turnId"] for turn, user_turn in zip(bounded_turns, retained_user_turn_ids, strict=True)
                if turn["user"] is not None and user_turn in subscription_turns
            ],
        }
    return SessionContentSummaryResponse.model_validate(
        {
            "untrustedContent": True,
            "sessionId": query.session_id,
            "agentId": str(row["agentId"]),
            "title": title_bounded,
            "totalTurns": total_turns,
            "returnedTurns": len(bounded_turns),
            "truncated": truncated,
            "redacted": any_redacted,
            "turns": bounded_turns,
            **activity,
        }
    ).model_dump(exclude_unset=True)
