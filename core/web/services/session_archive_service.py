"""Session-level archive/unarchive (ZCode-style lightweight archive).

Archive is a metadata flip on the conversation row: ``archive_state``
(status ``archived`` + timestamp) plus index-hidden flags. Session data files
are never moved or deleted, and the flip is fully reversible by ``unarchive``.

User archive does not force read-only. A session that was already manually
read-only keeps that flag (snapshotted as ``previousConversationReadOnly``).
Agent archive (``source=agent_archive``) is a separate seal and stays
read-only; this module will not unseal it.

Index sync reuses the existing directory bridge:

- archive clears a directory pin, seals the directory row (``archived_at_ms``)
  and re-syncs it with ``hidden_from_index`` so default listings exclude it
  even if a later directory upsert resurrects the row;
- unarchive re-derives the conversation index kind/visibility from the owning
  Agent and upserts the directory row, which clears ``archived_at_ms`` and
  restores default visibility. The pin stays cleared.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_ARCHIVE_SOURCE = "session_archive"
_BUSY_PHASES = {"queued", "running", "stopping", "paused"}


def _service():
    from core.web.services import session_service

    return session_service


def _conversation_archive_state(conversation: dict[str, Any]) -> dict[str, Any]:
    raw = conversation.get("archive_state") or conversation.get("archiveState")
    return dict(raw) if isinstance(raw, dict) else {}


def conversation_is_archived(conversation: dict[str, Any] | None) -> bool:
    """True when the conversation row carries an archived archive_state."""

    if not isinstance(conversation, dict):
        return False
    archive_state = _conversation_archive_state(conversation)
    return str(archive_state.get("status") or "").strip().lower() == "archived"


def _archive_state_source(conversation: dict[str, Any]) -> str:
    """Source discriminant of the archived flag ("" when absent)."""

    return str(_conversation_archive_state(conversation).get("source") or "").strip().lower()


def _response(session_id: str, conversation: dict[str, Any], *, changed: bool) -> dict[str, Any]:
    s = _service()
    archive_state = _conversation_archive_state(conversation)
    return {
        "sessionId": session_id,
        "status": str(archive_state.get("status") or ""),
        "changed": changed,
        "archivedAt": str(archive_state.get("archivedAt") or ""),
        "readOnly": s._conversation_is_read_only(conversation),
    }


def _require_conversation(session_id: str) -> dict[str, Any]:
    s = _service()
    normalized = str(session_id or "").strip()
    if not normalized:
        raise s.SessionNotFoundError("Session id is required.")
    conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized)
    if conversation is None:
        raise s.SessionNotFoundError(f"Session not found: {normalized}")
    return conversation


def _apply_archive_flags(conversation: dict[str, Any], timestamp: str) -> None:
    s = _service()
    ads = s.agent_directory_service
    archive_state = {
        "status": "archived",
        "source": _ARCHIVE_SOURCE,
        "archivedAt": timestamp,
        # Snapshot of the index metadata this archive flip replaced, so
        # unarchive restores the exact previous visibility.
        "previousConversationIndexKind": str(
            conversation.get("conversation_index_kind")
            or conversation.get("conversationIndexKind")
            or ""
        ),
        "previousConversationIndexVisibility": str(
            conversation.get("conversation_index_visibility")
            or conversation.get("conversationIndexVisibility")
            or ""
        ),
        "previousConversationReadOnly": bool(
            conversation.get("read_only") or conversation.get("readOnly")
        ),
        "previousHiddenFromIndex": bool(
            conversation.get("hidden_from_index") or conversation.get("hiddenFromIndex")
        ),
    }
    conversation["archive_state"] = dict(archive_state)
    conversation["archiveState"] = dict(archive_state)
    conversation["hidden_from_index"] = True
    conversation["hiddenFromIndex"] = True
    conversation["conversation_index_kind"] = ads.CONVERSATION_INDEX_KIND_HIDDEN
    conversation["conversationIndexKind"] = ads.CONVERSATION_INDEX_KIND_HIDDEN
    conversation["conversation_index_visibility"] = ads.CONVERSATION_INDEX_VISIBILITY_HIDDEN
    conversation["conversationIndexVisibility"] = ads.CONVERSATION_INDEX_VISIBILITY_HIDDEN
    conversation["updated_at"] = timestamp


def _clear_archive_flags(conversation: dict[str, Any], timestamp: str) -> None:
    s = _service()
    archive_state = _conversation_archive_state(conversation)
    previous_kind = str(archive_state.get("previousConversationIndexKind") or "")
    previous_visibility = str(archive_state.get("previousConversationIndexVisibility") or "")
    if not previous_kind:
        # Legacy row archived before snapshots existed: re-derive from the Agent.
        agent_id = str(conversation.get("agent_id") or conversation.get("agentId") or "").strip()
        agent = s.get_agent(agent_id, include_archived=True) if agent_id else None
        classification = s._conversation_index_classification(conversation, agent)
        previous_kind = str(classification.get("kind") or "").strip()
        previous_visibility = s._conversation_index_visibility_for_classification(
            previous_kind,
            agent,
        )
    previous_hidden = bool(archive_state.get("previousHiddenFromIndex"))
    previous_read_only = bool(archive_state.get("previousConversationReadOnly"))
    conversation.pop("archive_state", None)
    conversation.pop("archiveState", None)
    conversation["read_only"] = previous_read_only
    conversation["readOnly"] = previous_read_only
    conversation["hidden_from_index"] = previous_hidden
    conversation["hiddenFromIndex"] = previous_hidden
    conversation["conversation_index_kind"] = previous_kind
    conversation["conversationIndexKind"] = previous_kind
    conversation["conversation_index_visibility"] = previous_visibility
    conversation["conversationIndexVisibility"] = previous_visibility
    conversation["updated_at"] = timestamp


def _unpin_directory_session(session_id: str) -> None:
    """Drop a directory pin before the archive seal hides the row.

    ``set_session_pinned`` only sees rows that are not yet archived. A missing
    directory store or a session that was never pinned must not fail archive.
    """

    normalized = str(session_id or "").strip()
    if not normalized:
        return
    try:
        from core.web.services.session import session_pin_ops

        session_pin_ops.set_chat_session_pinned(normalized, pinned=False)
    except Exception as exc:
        logger.info(
            "Session archive pin clear skipped (%s).",
            type(exc).__name__,
        )


def _sync_directory(conversation: dict[str, Any], *, archive: bool) -> None:
    s = _service()
    session_id = str(
        conversation.get("conversation_id") or conversation.get("id") or ""
    ).strip()
    from core.web.services.session import directory_bridge

    if archive:
        # Unpin first: set_session_pinned only sees rows that are not yet
        # sealed, and the sync below now derives the seal from the payload
        # archive_state (it used to seal only at the explicit archive call).
        _unpin_directory_session(session_id)
        directory_bridge.sync_conversation_record(conversation, touch_recency=False)
        directory_bridge.archive_directory_session_safe(session_id, wait=True)
    else:
        # Upsert re-derives archived from the now-unarchived payload (clears
        # archived_at_ms) and hidden_from_index=False, restoring listing
        # visibility.
        directory_bridge.sync_conversation_record(conversation, wait=True)
    s._invalidate_session_list_cache()


def _publish_index_change(session_id: str, change_type: str) -> None:
    """Forward one archive-state change to the global session index stream."""

    from core.web.services.session import session_index_stream

    session_index_stream.publish_session_index_change_safely(session_id, change_type)


def archive_session(session_id: str) -> dict[str, Any]:
    """Archive one session: metadata flag + directory index seal. Idempotent."""

    s = _service()
    normalized = str(session_id or "").strip()
    timestamp = s._now_timestamp()
    with s._CHAT_STATE_LOCK:
        conversation = _require_conversation(normalized)
        if conversation_is_archived(conversation):
            return _response(normalized, conversation, changed=False)
        normalized_conversation = s._normalize_conversation(
            conversation,
            agent_by_id=s._agent_lookup_for_conversations(),
            ensure_workspace=False,
            lightweight=True,
        ) or {"id": normalized}
        phase = s._conversation_phase(normalized, normalized_conversation)
        if phase in _BUSY_PHASES:
            raise s.SessionBusyError(
                s.text_for(
                    s.get_web_language(),
                    zh=f"会话 {normalized} 仍在运行或停止中，暂时不能归档。",
                    en=f"Session {normalized} is still running or stopping; it cannot be archived yet.",
                )
            )
        _apply_archive_flags(conversation, timestamp)
        s.save_session_chat_state(s.PROJECT_ROOT, normalized, conversation)
    _sync_directory(conversation, archive=True)
    s._publish_session_detail_snapshot(normalized)
    # Archiving removes the row from the default rail, which is a different
    # signal than a field change: drop it there instead of refetching.
    _publish_index_change(normalized, "remove")
    s.record_runtime_scene_event(
        "conversation",
        "chat_state",
        "conversation.session_archive.archived",
        level="info",
        outcome="archived",
        message="Session archived (metadata flag only).",
        fields={"sessionId": normalized},
        lifecycle=True,
    )
    return _response(normalized, conversation, changed=True)


def unarchive_session(session_id: str) -> dict[str, Any]:
    """Unarchive one session previously archived through this service."""

    s = _service()
    normalized = str(session_id or "").strip()
    timestamp = s._now_timestamp()
    with s._CHAT_STATE_LOCK:
        conversation = _require_conversation(normalized)
        if not conversation_is_archived(conversation):
            return _response(normalized, conversation, changed=False)
        # Agent-archive seals sessions under source="agent_archive"; only the
        # Agent lifecycle may unseal them. User unarchive must not break the
        # "agent archived implies sessions sealed" invariant.
        if _archive_state_source(conversation) != _ARCHIVE_SOURCE:
            raise s.SessionValidationError(
                s.text_for(
                    s.get_web_language(),
                    zh=f"会话 {normalized} 随 Agent 归档封存，请通过恢复 Agent 解除封存。",
                    en=f"Session {normalized} was sealed by an Agent archive; restore the Agent to unseal it.",
                )
            )
        _clear_archive_flags(conversation, timestamp)
        s.save_session_chat_state(s.PROJECT_ROOT, normalized, conversation)
    _sync_directory(conversation, archive=False)
    s._publish_session_detail_snapshot(normalized)
    # Restoring puts the row back; the rail fetches that one row instead of
    # rebuilding the whole index.
    _publish_index_change(normalized, "upsert")
    s.record_runtime_scene_event(
        "conversation",
        "chat_state",
        "conversation.session_archive.unarchived",
        level="info",
        outcome="restored",
        message="Session unarchived (metadata flag cleared).",
        fields={"sessionId": normalized},
        lifecycle=True,
    )
    return _response(normalized, conversation, changed=True)


def list_archived_sessions(
    *,
    limit: int = 200,
    cursor: str = "",
) -> dict[str, Any]:
    """Return one cursor-paginated page of archived session summaries.

    Mirrors the ``session_service.query_sessions`` envelope so the frontend can
    reuse the same row rendering. Archived rows are excluded from the canonical
    session list projection, so this reads the persisted chat-state rows
    directly (same source the Agent-archive lifecycle uses) and normalizes each
    with the shared lightweight projection.
    """

    s = _service()
    with s._CHAT_STATE_LOCK:
        payload = s.load_chat_state(s.PROJECT_ROOT)
        conversations = payload.get("conversations") if isinstance(payload, dict) else []
        if not isinstance(conversations, list):
            conversations = []
        archived_raw = [
            raw
            for raw in conversations
            if isinstance(raw, dict)
            and conversation_is_archived(raw)
            # Agent-sealed rows (source="agent_archive") belong to the Agent
            # lifecycle view, not the user's session archive.
            and _archive_state_source(raw) == _ARCHIVE_SOURCE
        ]
    # The archive date is stable across renames. Legacy rows only have an
    # update time. Keep the ID tiebreak consistent across page boundaries.
    archived_raw.sort(
        key=lambda row: (
            str(_conversation_archive_state(row).get("archivedAt") or row.get("updated_at") or row.get("updatedAt") or ""),
            str(row.get("conversation_id") or row.get("conversationId") or ""),
        ),
        reverse=True,
    )
    total = len(archived_raw)
    try:
        limit_value = int(limit)
    except (TypeError, ValueError):
        limit_value = 200
    normalized_limit = max(1, min(200, limit_value if limit_value > 0 else 200))
    try:
        offset = int(str(cursor or "").strip() or "0")
    except (TypeError, ValueError):
        offset = 0
    offset = max(0, min(offset, total))
    raw_page = archived_raw[offset : offset + normalized_limit]
    page = []
    if raw_page:
        from .session.directory_bridge import _session_runtime_status_snapshot

        # Use the directory activity contract only for returned rows. Reading
        # archives must not settle turns or convert a failed lookup to idle.
        statuses = _session_runtime_status_snapshot(reconcile=False)
        agent_by_id = s._agent_lookup_for_conversations()
        for raw in raw_page:
            session_id = str(raw.get("conversation_id") or raw.get("conversationId") or "").strip()
            row = s._normalize_conversation(
                raw,
                agent_by_id=agent_by_id,
                ensure_workspace=False,
                lightweight=True,
                load_message_preview=False,
            ) or {"id": session_id}
            session_id = row["id"]
            phase = "unknown"
            if statuses is not None:
                phase = s._conversation_phase(
                    session_id,
                    row,
                    active_work_run_status=statuses.get(session_id, ""),
                    reconcile_work_runs=False,
                )
            row["status"] = row["currentPhase"] = phase
            row["lastActive"] = row.get("updatedAt") or ""
            row["taskSummary"] = row.get("taskTitle") or ""
            row["agentDisplayName"] = (row.get("_agent") or {}).get("displayName") or ""
            page.append({key: value for key, value in row.items() if not key.startswith("_") and key != "messages"})
    next_offset = offset + len(page)
    return {
        "items": page,
        "nextCursor": str(next_offset) if next_offset < total else "",
        "totalEstimate": total,
    }
