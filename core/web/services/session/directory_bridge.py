"""ConversationStore adapters for session list/create/rename/preview.

List and pagination read SQLite. Transcripts stay in the turn journal.
Callers must not wait on SQLite futures while holding ``_CHAT_STATE_LOCK``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from datetime import datetime
import logging
from typing import Any

from core.chat.conversation_store import (
    directory_cursor_for_row,
    parse_directory_cursor_entry,
)
from core.web.services.agent_config_authority import canonical_agent_config_payload
from core.runtime_manager.work_run_status import resolve_work_run_activity, work_run_has_execution

from . import directory_runtime
from . import session_body_search
from .read_health import note_session_read_degraded


logger = logging.getLogger(__name__)

_DIRECTORY_LIST_PAGE = 200
_SYNC_TIMEOUT_SECONDS = 5.0
_QUERY_VISIBLE_PAGE_ATTEMPTS = 8
# Body-enabled search gathers before paginating; the cap bounds the gather on
# very large installs while staying far above any realistic interactive list.
_BODY_SEARCH_ROW_CAP = 600


def _service():
    from core.web.services import session_service

    return session_service


def is_live() -> bool:
    return directory_runtime.is_directory_store_open()


def _empty_query_payload() -> dict[str, Any]:
    return {"items": [], "nextCursor": "", "totalEstimate": 0}


def _all_directory_rows(store: Any, **filters: Any) -> list[dict[str, Any]]:
    """Collect the store's recency pages before applying a different global order."""
    rows: list[dict[str, Any]] = []
    before: tuple[int, str, int | None] | None = None
    while True:
        page = store.repository.list_directory_page(
            **filters,
            limit=_DIRECTORY_LIST_PAGE,
            before=before,
        )
        batch = list(page.get("rows") or [])
        rows.extend(batch)
        next_cursor = str(page.get("nextCursor") or "")
        if not batch or not next_cursor:
            break
        next_before = parse_directory_cursor_entry(next_cursor)
        if next_before is None or next_before == before:
            break
        before = next_before
    return rows


def query_session_summaries(
    *,
    limit: int = 50,
    cursor: str = "",
    q: str = "",
    agent_id: str = "",
    session_kind: str = "",
    state: str = "",
    sort: str = "updatedAt_desc",
    agent_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    agent_ids: Sequence[str] = (),
    session_ids: Sequence[str] = (),
) -> dict[str, Any] | None:
    if directory_runtime.wait_for_directory_startup(
        timeout=directory_runtime.LIST_QUERY_STARTUP_WAIT_SECONDS,
    ) == "starting":
        return _empty_query_payload()
    store = directory_runtime.get_open_directory_store()
    if store is None:
        note_session_read_degraded(source="session query")
        return None
    s = _service()
    normalized_limit = s._coerce_session_query_limit(limit)
    normalized_query = str(q or "").strip()
    normalized_agent_id = str(agent_id or "").strip()
    normalized_session_kind = str(session_kind or "").strip().lower()
    normalized_state = str(state or "").strip().lower()
    normalized_sort = s._normalize_session_query_sort(sort)
    normalized_session_ids = tuple(
        dict.fromkeys(
            str(item or "").strip()
            for item in session_ids
            if str(item or "").strip()
        )
    )
    agent_by_id = (
        dict(agent_by_id)
        if agent_by_id is not None
        else s._agent_lookup_for_conversations()
    )
    matching_agent_ids: tuple[str, ...] = ()
    if normalized_query and not normalized_agent_id:
        needle = normalized_query.lower()
        matching_agent_ids = tuple(
            str(item.get("agentId") or "").strip()
            for item in agent_by_id.values()
            if needle
            and needle in " ".join(
                (
                    str(item.get("displayName") or ""),
                    str(item.get("agentCode") or ""),
                    str(item.get("agentId") or ""),
                )
            ).lower()
        )
    include_hidden = bool(normalized_agent_id)
    before = parse_directory_cursor_entry(cursor)
    started_at_head = before is None
    runtime_statuses = _session_runtime_status_snapshot()
    agent_inbox_pending_count_cache: dict[str, int] = {}
    _, experiment_bindings = _chat_state_directory_overlay()
    if normalized_session_ids:
        page = store.repository.list_directory_page(
            agent_id=normalized_agent_id,
            session_kind=normalized_session_kind,
            status=normalized_state,
            query=normalized_query,
            include_hidden=include_hidden,
            matching_agent_ids=matching_agent_ids,
            agent_ids=agent_ids,
            session_ids=normalized_session_ids,
            limit=normalized_limit,
        )
        summaries = [
            _summary_from_directory_row(
                row,
                agent_by_id=agent_by_id,
                experiment_binding=experiment_bindings.get(
                    str(row.get("sessionId") or "").strip()
                ),
                runtime_statuses=runtime_statuses,
                agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
            )
            for row in page["rows"]
        ]
        summaries = _filter_user_directory_summaries(
            summaries,
            include_hidden=include_hidden,
        )
        # Exact-id batches do not synthesize every Agent-directory stub.
        # Unresolved rows remain for the caller's Agent-scoped fallback.
        return {
            "items": _with_terminal_states(summaries, store=store),
            "nextCursor": "",
            "totalEstimate": len(summaries),
        }
    if normalized_query:
        return _query_session_summaries_with_body_search(
            store=store,
            limit=normalized_limit,
            query=normalized_query,
            agent_id=normalized_agent_id,
            session_kind=normalized_session_kind,
            state=normalized_state,
            sort=normalized_sort,
            include_hidden=include_hidden,
            matching_agent_ids=matching_agent_ids,
            agent_ids=agent_ids,
            agent_by_id=agent_by_id,
            experiment_bindings=experiment_bindings,
            runtime_statuses=runtime_statuses,
            agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
            cursor=cursor,
        )
    if normalized_sort != "updatedAt_desc":
        rows = _all_directory_rows(
            store,
            agent_id=normalized_agent_id,
            session_kind=normalized_session_kind,
            status=normalized_state,
            query=normalized_query,
            include_hidden=include_hidden,
            matching_agent_ids=matching_agent_ids,
            agent_ids=agent_ids,
        )
        summaries = [
            _summary_from_directory_row(
                row,
                agent_by_id=agent_by_id,
                experiment_binding=experiment_bindings.get(str(row.get("sessionId") or "").strip()),
                runtime_statuses=runtime_statuses,
                agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
            )
            for row in rows
        ]
        summaries = _filter_user_directory_summaries(
            summaries,
            include_hidden=include_hidden,
        )
        summaries = _merge_agent_directory_stub_summaries(
            summaries,
            agent_by_id=agent_by_id,
            include_hidden=include_hidden,
            agent_id=normalized_agent_id,
            query=normalized_query,
            matching_agent_ids=matching_agent_ids,
            runtime_statuses=runtime_statuses,
            agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
        )
        summaries.sort(
            key=s._session_query_sort_key(normalized_sort),
            reverse=normalized_sort.endswith("_desc"),
        )
        offset_cursor = s._coerce_nonnegative_int(cursor)
        start = min(offset_cursor, len(summaries))
        end = min(start + normalized_limit, len(summaries))
        items = summaries[start:end]
        return {
            "items": _with_terminal_states(items, store=store),
            "nextCursor": str(end) if end < len(summaries) else "",
            "totalEstimate": len(summaries),
        }
    items: list[dict[str, Any]] = []
    next_cursor = ""
    known_total = 0
    page: dict[str, Any] = {"total": 0}
    for _ in range(_QUERY_VISIBLE_PAGE_ATTEMPTS):
        page = store.repository.list_directory_page(
            agent_id=normalized_agent_id,
            session_kind=normalized_session_kind,
            status=normalized_state,
            query=normalized_query,
            include_hidden=include_hidden,
            matching_agent_ids=matching_agent_ids,
            agent_ids=agent_ids,
            limit=normalized_limit,
            before=before,
        )
        known_total = max(known_total, int(page.get("total") or 0))
        rows = list(page.get("rows") or [])
        if not rows:
            next_cursor = ""
            break
        filled = False
        for row in rows:
            summary = _summary_from_directory_row(
                row,
                agent_by_id=agent_by_id,
                experiment_binding=experiment_bindings.get(str(row.get("sessionId") or "").strip()),
                runtime_statuses=runtime_statuses,
                agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
            )
            if not include_hidden and not s._session_agent_visible_in_indexes(summary):
                continue
            items.append(summary)
            next_cursor = _directory_cursor_from_row(row)
            if len(items) >= normalized_limit:
                filled = True
                break
        if filled:
            break
        next_cursor = str(page.get("nextCursor") or "")
        if not next_cursor:
            break
        before = parse_directory_cursor_entry(next_cursor)
        if before is None:
            next_cursor = ""
            break
    added_stub_count = 0
    if started_at_head:
        loaded_before_stubs = len(items)
        items = _merge_agent_directory_stub_summaries(
            items,
            agent_by_id=agent_by_id,
            include_hidden=include_hidden,
            agent_id=normalized_agent_id,
            query=normalized_query,
            matching_agent_ids=matching_agent_ids,
            runtime_statuses=runtime_statuses,
            agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
        )
        added_stub_count = max(0, len(items) - loaded_before_stubs)
    # The store COUNT excludes Agent-direct stubs merged into the head page,
    # and an empty/stale page must not erase a total already reported.
    total_estimate = max(known_total + added_stub_count, len(items))
    return {
        "items": _with_terminal_states(items, store=store),
        "nextCursor": next_cursor if len(items) >= normalized_limit else "",
        "totalEstimate": total_estimate,
    }


def _query_session_summaries_with_body_search(
    *,
    store: Any,
    limit: int,
    query: str,
    agent_id: str,
    session_kind: str,
    state: str,
    sort: str,
    include_hidden: bool,
    matching_agent_ids: tuple[str, ...],
    agent_ids: Sequence[str],
    agent_by_id: Mapping[str, Mapping[str, Any]],
    experiment_bindings: Mapping[str, Mapping[str, Any]],
    runtime_statuses: Mapping[str, str] | None,
    agent_inbox_pending_count_cache: dict[str, int],
    cursor: str,
) -> dict[str, Any]:
    """Search path that also matches session journal bodies and returns snippets.

    Title/preview/session-id matches come from the store LIKE query; sessions
    whose journals contain the query text are appended with match-centered
    ``searchSnippets``.  Results are pinned-first, then the requested sort,
    paginated with an offset cursor (the gather must complete before paging).
    """

    s = _service()
    sql_rows: list[dict[str, Any]] = []
    before: tuple[int, str, int | None] | None = None
    while len(sql_rows) < _BODY_SEARCH_ROW_CAP:
        page = store.repository.list_directory_page(
            agent_id=agent_id,
            session_kind=session_kind,
            status=state,
            query=query,
            include_hidden=include_hidden,
            matching_agent_ids=matching_agent_ids,
            agent_ids=agent_ids,
            limit=_DIRECTORY_LIST_PAGE,
            before=before,
        )
        batch = list(page.get("rows") or [])
        sql_rows.extend(batch)
        next_cursor = str(page.get("nextCursor") or "")
        if not batch or not next_cursor:
            break
        before = parse_directory_cursor_entry(next_cursor)
        if before is None:
            break
    sql_matched_ids = {
        str(row.get("sessionId") or "").strip()
        for row in sql_rows
    }
    candidate_rows: list[dict[str, Any]] = []
    if len(sql_rows) < _BODY_SEARCH_ROW_CAP:
        before = None
        while len(candidate_rows) < session_body_search.MAX_BODY_SEARCH_SESSIONS:
            page = store.repository.list_directory_page(
                agent_id=agent_id,
                session_kind=session_kind,
                status=state,
                query="",
                include_hidden=include_hidden,
                matching_agent_ids=(),
                agent_ids=agent_ids,
                limit=_DIRECTORY_LIST_PAGE,
                before=before,
            )
            batch = list(page.get("rows") or [])
            for row in batch:
                session_id = str(row.get("sessionId") or "").strip()
                if session_id and session_id not in sql_matched_ids:
                    candidate_rows.append(row)
            next_cursor = str(page.get("nextCursor") or "")
            if not batch or not next_cursor:
                break
            before = parse_directory_cursor_entry(next_cursor)
            if before is None:
                break
    try:
        body_matches = session_body_search.search_session_bodies(
            query=query,
            session_ids=[
                str(row.get("sessionId") or "").strip()
                for row in candidate_rows
            ],
            workspace_resolver=s._session_workspace_dir_if_present,
        )
    except Exception as exc:
        # Body search is an enhancement over title/preview matching; a scan
        # failure must not take the whole query down.
        note_session_read_degraded(
            source="session body search",
            error_type=type(exc).__name__,
        )
        body_matches = {}
    # SQL matches first, then body-only matches with their full directory rows
    # so summaries keep every store field.
    matched_rows = [
        *sql_rows,
        *(row for row in candidate_rows if str(row.get("sessionId") or "").strip() in body_matches),
    ]
    summaries = [
        _summary_from_directory_row(
            row,
            agent_by_id=agent_by_id,
            experiment_binding=experiment_bindings.get(
                str(row.get("sessionId") or "").strip()
            ),
            runtime_statuses=runtime_statuses,
            search_snippets=body_matches.get(str(row.get("sessionId") or "").strip()),
            agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
        )
        for row in matched_rows
    ]
    summaries = _filter_user_directory_summaries(
        summaries,
        include_hidden=include_hidden,
    )
    summaries = _merge_agent_directory_stub_summaries(
        summaries,
        agent_by_id=agent_by_id,
        include_hidden=include_hidden,
        agent_id=agent_id,
        query=query,
        matching_agent_ids=matching_agent_ids,
        runtime_statuses=runtime_statuses,
        agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
    )
    # Stable two-pass sort: requested order first, then pinned-first tiers.
    summaries.sort(
        key=s._session_query_sort_key(sort),
        reverse=str(sort).endswith("_desc"),
    )
    summaries.sort(key=lambda item: 0 if item.get("pinnedAtMs") else 1)
    offset_cursor = s._coerce_nonnegative_int(cursor)
    start = min(offset_cursor, len(summaries))
    end = min(start + limit, len(summaries))
    return {
        "items": _with_terminal_states(summaries[start:end], store=store),
        "nextCursor": str(end) if end < len(summaries) else "",
        "totalEstimate": len(summaries),
    }


def list_session_summaries(*, include_hidden: bool = False) -> list[dict[str, Any]] | None:
    if directory_runtime.wait_for_directory_startup(
        timeout=directory_runtime.LIST_QUERY_STARTUP_WAIT_SECONDS,
    ) == "starting":
        return []
    store = directory_runtime.get_open_directory_store()
    if store is None:
        note_session_read_degraded(source="session list")
        return None
    s = _service()
    agent_by_id = s._agent_lookup_for_conversations()
    rows = _all_directory_rows(store, include_hidden=include_hidden)
    _, experiment_bindings = _chat_state_directory_overlay()
    runtime_statuses = _session_runtime_status_snapshot()
    agent_inbox_pending_count_cache: dict[str, int] = {}
    summaries = [
        _summary_from_directory_row(
            row,
            agent_by_id=agent_by_id,
            experiment_binding=experiment_bindings.get(str(row.get("sessionId") or "").strip()),
            runtime_statuses=runtime_statuses,
            agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
        )
        for row in rows
    ]
    summaries = _filter_user_directory_summaries(
        summaries,
        include_hidden=include_hidden,
    )
    summaries = _merge_agent_directory_stub_summaries(
        summaries,
        agent_by_id=agent_by_id,
        include_hidden=include_hidden,
        runtime_statuses=runtime_statuses,
        agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
    )
    # (timestamp, session_id) with reverse=True == timestamp DESC, id DESC —
    # the same same-second tiebreak direction as the SQL repository
    # (``recency_at_ms DESC, session_id DESC``) and the legacy projection, so
    # switching read paths cannot reshuffle same-second rows.
    summaries.sort(
        key=lambda item: (
            s._timestamp_sort_key(item.get("updatedAt") or item.get("lastActive") or ""),
            str(item.get("id") or ""),
        ),
        reverse=True,
    )
    return _with_terminal_states(summaries, store=store)


def list_child_session_summaries(session_id: str) -> dict[str, Any] | None:
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return {"rootSessionId": "", "items": []}
    if directory_runtime.wait_for_directory_startup(
        timeout=directory_runtime.LIST_QUERY_STARTUP_WAIT_SECONDS,
    ) == "starting":
        return {"rootSessionId": normalized_session_id, "items": []}
    store = directory_runtime.get_open_directory_store()
    if store is None:
        note_session_read_degraded(source="child session list")
        return None

    root_session_id = normalized_session_id
    source = store.repository.get_session(normalized_session_id)
    visited: set[str] = set()
    while isinstance(source, Mapping):
        parent_session_id = str(source.get("parentSessionId") or "").strip()
        if not parent_session_id or parent_session_id in visited:
            break
        visited.add(root_session_id)
        root_session_id = parent_session_id
        source = store.repository.get_session(parent_session_id)

    agent_by_id = _service()._agent_lookup_for_conversations()
    rows = store.repository.list_child_sessions(root_session_id)
    runtime_statuses = _session_runtime_status_snapshot()
    agent_inbox_pending_count_cache: dict[str, int] = {}
    items = [
        _summary_from_directory_row(
            row,
            agent_by_id=agent_by_id,
            runtime_statuses=runtime_statuses,
            agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
        )
        for row in rows
    ]
    # Same tiebreak contract as the parent list: updatedAt DESC, session id DESC.
    items.sort(
        key=lambda item: (
            str(item.get("updatedAt") or ""),
            str(item.get("id") or ""),
        ),
        reverse=True,
    )
    return {"rootSessionId": root_session_id, "items": _with_terminal_states(items, store=store)}


def sync_conversation_record(
    conversation: Mapping[str, Any] | None,
    *,
    last_preview: str = "",
    status: str = "",
    wait: bool = True,
    touch_recency: bool = True,
) -> None:
    store = directory_runtime.get_open_directory_store()
    if store is None or not isinstance(conversation, Mapping):
        return
    session_id = str(
        conversation.get("conversation_id") or conversation.get("id") or ""
    ).strip()
    agent_id = str(conversation.get("agent_id") or conversation.get("agentId") or "").strip()
    if not session_id or not agent_id:
        return
    try:
        revision_id = _ensure_agent_revision(store, agent_id)
        existing = store.repository.get_session(session_id, include_archived=True)
        if existing is not None and str(existing.get("agentId") or "") != agent_id:
            agent = _service().get_agent(agent_id, include_archived=True)
            archive = conversation.get("archive_state") or conversation.get("archiveState") or {}
            if (isinstance(agent, dict) and agent.get("createdBy") == "session_repair"
                    and str(agent.get("directSessionId") or "") == session_id
                    and isinstance(archive, Mapping) and archive.get("source") == "agent_archive"):
                result = store.repository.repair_archived_directory_owner(
                    session_id=session_id, expected_agent_id=str(existing["agentId"]),
                    agent_id=agent_id, agent_config_revision_id=revision_id,
                ).result(timeout=_SYNC_TIMEOUT_SECONDS)
                directory_runtime._record(
                    "session_directory.owner.repaired", outcome="completed", fields=result,
                )
            elif (isinstance(agent, dict)
                    and str(agent.get("status") or "active").strip().lower() != "archived"
                    and str(agent.get("directSessionId") or "") == session_id
                    and not _directory_archived_from_payload(conversation)
                    and _is_direct_main_conversation(conversation)):
                # Live owner drift behind an Agent rebind (ISS-037): the
                # payload moved to a live Agent that claims the session as
                # its direct session, so the row owner is proven stale —
                # including when the stale owner is already archived or
                # deleted (get_agent no longer resolves deleted Agents at
                # all). Archived payloads keep the seal path as their only
                # ownership proof, and unproven splits keep the upsert
                # refusal below.
                result = store.repository.repair_live_directory_owner(
                    session_id=session_id, expected_agent_id=str(existing["agentId"]),
                    agent_id=agent_id, agent_config_revision_id=revision_id,
                ).result(timeout=_SYNC_TIMEOUT_SECONDS)
                directory_runtime._record(
                    "session_directory.owner.live_repaired", outcome="completed", fields=result,
                )
        future = store.repository.upsert_directory_session(
            session_id=session_id,
            agent_id=agent_id,
            agent_config_revision_id=revision_id,
            title=_conversation_title(conversation),
            parent_session_id=str(
                conversation.get("parent_session_id") or conversation.get("parentSessionId") or ""
            ).strip()
            or None,
            status=str(
                status or conversation.get("last_turn_status") or conversation.get("status") or "ready"
            ).strip() or "ready",
            session_kind=str(
                conversation.get("session_kind") or conversation.get("sessionKind") or "main"
            ).strip()
            or "main",
            session_role=str(
                conversation.get("session_role") or conversation.get("sessionRole") or ""
            ).strip(),
            conversation_index_kind=str(
                conversation.get("conversation_index_kind")
                or conversation.get("conversationIndexKind")
                or ""
            ).strip(),
            conversation_index_visibility=str(
                conversation.get("conversation_index_visibility")
                or conversation.get("conversationIndexVisibility")
                or ""
            ).strip(),
            hidden_from_index=_directory_hidden_from_index(conversation),
            team_id=str(conversation.get("team_id") or conversation.get("teamId") or "").strip(),
            last_preview=str(last_preview or ""),
            touch_recency=touch_recency,
            archived=_directory_archived_from_payload(conversation),
        )
        if wait:
            future.result(timeout=_SYNC_TIMEOUT_SECONDS)
    except Exception as exc:
        logger.warning(
            "Session directory upsert failed for %s (%s).", session_id, type(exc).__name__,
        )
        directory_runtime._record(
            "session_directory.sync.failed", outcome="failed", level="warning",
            fields={"sessionId": session_id, "agentId": agent_id, "errorType": type(exc).__name__},
        )


def sync_conversation_records(
    conversations: list[Mapping[str, Any] | None],
    *,
    last_preview: str = "",
    status: str = "",
    wait: bool = True,
) -> None:
    for conversation in conversations:
        sync_conversation_record(
            conversation,
            last_preview=last_preview,
            status=status,
            wait=wait,
        )


def touch_directory_session_safe(
    session_id: str,
    *,
    status: str = "",
    last_preview: str | None = None,
    title: str | None = None,
    wait: bool = False,
) -> None:
    store = directory_runtime.get_open_directory_store()
    if store is None:
        return
    normalized = str(session_id or "").strip()
    if not normalized:
        return
    try:
        future = store.repository.touch_directory_session(
            session_id=normalized,
            status=status,
            last_preview=last_preview,
            title=title,
        )
        if wait:
            future.result(timeout=_SYNC_TIMEOUT_SECONDS)
    except Exception as exc:
        logger.warning(
            "Session directory touch failed (%s).",
            type(exc).__name__,
        )


def archive_directory_session_safe(
    session_id: str,
    *,
    wait: bool = True,
) -> Future[dict[str, Any] | None] | None:
    store = directory_runtime.get_open_directory_store()
    if store is None:
        return
    normalized = str(session_id or "").strip()
    if not normalized:
        return
    future: Future[dict[str, Any] | None] | None = None
    try:
        future = store.repository.archive_directory_session(normalized)
        if wait:
            future.result(timeout=_SYNC_TIMEOUT_SECONDS)
        else:

            def log_deferred_failure(completed: Future[dict[str, Any] | None]) -> None:
                try:
                    completed.result()
                except Exception as exc:
                    logger.warning(
                        "Deferred session directory archive failed (%s).",
                        type(exc).__name__,
                    )

            future.add_done_callback(log_deferred_failure)
    except Exception as exc:
        logger.warning(
            "Session directory archive failed (%s).",
            type(exc).__name__,
        )
        if future is None and not wait:
            future = Future()
            future.set_exception(exc)
    return future


def _ensure_agent_revision(store: Any, agent_id: str) -> str:
    existing = store.repository.get_agent(agent_id)
    current = str((existing or {}).get("currentConfigRevisionId") or "").strip()
    if current:
        return current
    s = _service()
    agent = s.get_agent(agent_id, include_archived=True)
    if not isinstance(agent, dict):
        raise ValueError("Session directory record requires a live Agent snapshot.")
    snapshots = store.repository.import_agent_config_snapshots(
        [
            {
                "agent_id": agent_id,
                "display_name": str(agent.get("displayName") or agent_id).strip() or agent_id,
                "kind": str(agent.get("kind") or "assistant").strip() or "assistant",
                "status": str(agent.get("status") or "active").strip() or "active",
                "config": canonical_agent_config_payload(agent),
                "source": "session_directory_runtime",
            }
        ]
    ).result(timeout=_SYNC_TIMEOUT_SECONDS)
    if not snapshots:
        raise ValueError("Session directory Agent snapshot import returned no revision.")
    return str(snapshots[0]["configRevisionId"])


def _is_direct_main_conversation(conversation: Mapping[str, Any]) -> bool:
    """The live-owner repair only applies to an Agent's own main session.

    Child/supervised sessions carry family edges the store refuses to
    migrate, so an unproven kind must keep the honest sync refusal instead
    of a guaranteed-to-fail repair call.
    """

    session_kind = str(
        conversation.get("session_kind") or conversation.get("sessionKind") or "main"
    ).strip().lower()
    if session_kind not in {"", "main"}:
        return False
    parent_session_id = str(
        conversation.get("parent_session_id") or conversation.get("parentSessionId") or ""
    ).strip()
    return not parent_session_id


def _directory_archived_from_payload(conversation: Mapping[str, Any]) -> bool:
    """Derive the directory seal from the payload archive_state.

    Every directory sync re-derives archived from the authoritative payload,
    so an unrelated upsert can no longer silently unseal an archived session
    (the historical agent_archive bug: payload sealed, directory row live).
    """

    raw = conversation.get("archive_state") or conversation.get("archiveState")
    if not isinstance(raw, Mapping):
        return False
    return str(raw.get("status") or "").strip().lower() == "archived"


def _directory_hidden_from_index(conversation: Mapping[str, Any]) -> bool:
    """Derive Store list visibility; do not trust a false hiddenFromIndex on team kinds."""
    s = _service()
    ads = s.agent_directory_service
    if conversation.get("hidden_from_index") or conversation.get("hiddenFromIndex"):
        return True
    session_kind = str(
        conversation.get("session_kind") or conversation.get("sessionKind") or "main"
    ).strip().lower()
    if session_kind in {"child", "supervised"}:
        return True
    kind = str(
        conversation.get("conversation_index_kind")
        or conversation.get("conversationIndexKind")
        or ""
    ).strip()
    visibility = str(
        conversation.get("conversation_index_visibility")
        or conversation.get("conversationIndexVisibility")
        or ""
    ).strip()
    binding = _experiment_binding_for_directory(
        conversation.get("experimentBinding") or conversation.get("experiment_binding")
    )
    experiment_bound = bool(
        binding
        and str(binding.get("agentId") or "").strip()
        == str(conversation.get("agent_id") or conversation.get("agentId") or "").strip()
    )
    if kind == ads.CONVERSATION_INDEX_KIND_HIDDEN:
        return True
    if visibility == ads.CONVERSATION_INDEX_VISIBILITY_HIDDEN:
        return True
    if kind == ads.CONVERSATION_INDEX_KIND_TEAM_AGENT and not experiment_bound:
        return True
    if visibility == ads.CONVERSATION_INDEX_VISIBILITY_TEAM_PRIVATE and not experiment_bound:
        return True
    return False


def _experiment_binding_for_directory(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    research_project_id = str(value.get("researchProjectId") or "").strip()[:160]
    agent_id = str(value.get("agentId") or "").strip()[:160]
    team_id = str(value.get("teamId") or "").strip()[:160]
    if not research_project_id or not agent_id or not team_id:
        return None
    try:
        attempt = max(1, int(value.get("attempt") or 1))
    except (TypeError, ValueError):
        attempt = 1
    binding = {
        "teamId": team_id,
        "researchProjectId": research_project_id,
        "experimentName": str(value.get("experimentName") or "").strip()[:160],
        "agentId": agent_id,
        "roleKey": str(value.get("roleKey") or "").strip()[:80],
        "roleLabel": str(value.get("roleLabel") or "").strip()[:80],
        "attempt": attempt,
        "retryOfSessionId": str(value.get("retryOfSessionId") or "").strip()[:160],
        "createdFromTaskId": str(value.get("createdFromTaskId") or "").strip()[:160],
        "createdAt": str(value.get("createdAt") or "").strip()[:120],
    }
    workflow_run_id = str(value.get("workflowRunId") or "").strip()[:160]
    workflow_node_id = str(value.get("workflowNodeId") or "").strip()[:80]
    if bool(workflow_run_id) != bool(workflow_node_id):
        return None
    if workflow_run_id and workflow_node_id:
        binding["workflowRunId"] = workflow_run_id
        binding["workflowNodeId"] = workflow_node_id
    return binding


def _chat_state_directory_overlay() -> tuple[str, dict[str, dict[str, Any]]]:
    store = directory_runtime.get_open_directory_store()
    if store is None:
        return "", {}
    active_id, raw_bindings = store.repository.get_chat_state_directory_overlay()
    bindings = {
        session_id: binding
        for session_id, value in raw_bindings.items()
        if (binding := _experiment_binding_for_directory(value)) is not None
    }
    return str(active_id or "").strip(), bindings


def _with_terminal_states(
    summaries: list[dict[str, Any]], *, store: Any,
) -> list[dict[str, Any]]:
    """Keep idle phase separate from the native turn's outcome in list DTOs."""
    if not summaries:
        return summaries
    try:
        states = store.repository.get_session_terminal_states([item["id"] for item in summaries])
    except Exception as exc:
        note_session_read_degraded(source="session terminal metadata", error_type=type(exc).__name__)
        states = {}
    s = _service()
    for summary in summaries:
        raw = states.get(summary["id"]) or {"last_turn_status": summary.get("status", "")}
        summary["lastTurnStatus"] = str(raw.get("last_turn_status") or "").strip().lower()
        summary["lastTurnTerminalTurnId"] = str(raw.get("last_turn_terminal_turn_id") or "").strip()
        summary["terminalReason"] = s._terminal_reason_from_conversation(raw)
    return summaries


def _session_runtime_status_snapshot(*, reconcile: bool = True) -> dict[str, str] | None:
    """Read active chat-turn state once per request, optionally reconciling stale turns."""
    s = _service()
    try:
        active_items = s.list_active_session_work_runs(reconcile=reconcile)
    except Exception as exc:
        # Losing this read silently renders running sessions as idle.
        note_session_read_degraded(
            source="session runtime status",
            error_type=type(exc).__name__,
        )
        return None
    statuses: dict[str, str] = {}
    for item in active_items:
        if not isinstance(item, Mapping):
            continue
        session_id = str(item.get("sessionId") or "").strip()
        if session_id and work_run_has_execution(item):
            statuses[session_id] = str(resolve_work_run_activity(item)["execution"])
    return statuses


def _merge_agent_directory_stub_summaries(
    summaries: list[dict[str, Any]],
    *,
    agent_by_id: Mapping[str, Mapping[str, Any]],
    include_hidden: bool,
    agent_id: str = "",
    query: str = "",
    matching_agent_ids: tuple[str, ...] = (),
    runtime_statuses: Mapping[str, str] | None = None,
    agent_inbox_pending_count_cache: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Surface Agent direct bindings that exist in agents.json but not yet in Store."""

    s = _service()
    lookup: dict[str, Any] = {
        str(key): value
        for key, value in dict(agent_by_id).items()
        if str(key).strip() and isinstance(value, Mapping)
    }
    normalized_agent_id = str(agent_id or "").strip()
    if normalized_agent_id:
        item = lookup.get(normalized_agent_id)
        lookup = {normalized_agent_id: item} if isinstance(item, Mapping) else {}
    elif str(query or "").strip():
        allowed = {str(item).strip() for item in matching_agent_ids if str(item).strip()}
        lookup = {key: value for key, value in lookup.items() if key in allowed}
    existing = {
        str(item.get("id") or "").strip()
        for item in summaries
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    seed = [{"id": session_id} for session_id in existing]
    try:
        conversations = s._append_agent_directory_conversations(
            seed,
            agent_by_id=lookup,
        )
    except Exception as exc:
        # Dropping these stubs silently removes Agent direct sessions from the
        # index, so keep the failure visible even though the list still renders.
        note_session_read_degraded(
            source="agent direct session stubs",
            error_type=type(exc).__name__,
        )
        return summaries
    extra: list[dict[str, Any]] = []
    for conversation in conversations:
        if not isinstance(conversation, Mapping):
            continue
        session_id = str(conversation.get("id") or "").strip()
        if not session_id or session_id in existing:
            continue
        extra.append(
            _summary_from_directory_row(
                {
                    "sessionId": session_id,
                    "agentId": str(conversation.get("agentId") or "").strip(),
                    "title": str(conversation.get("title") or "").strip(),
                    "status": "ready",
                    "sessionKind": "main",
                    "hiddenFromIndex": False,
                    "conversationIndexKind": str(
                        conversation.get("conversationIndexKind") or ""
                    ).strip(),
                    "conversationIndexVisibility": str(
                        conversation.get("conversationIndexVisibility") or ""
                    ).strip(),
                    "teamId": str(conversation.get("teamId") or "").strip(),
                    "lastPreview": "",
                    "recencyAtMs": 0,
                    "childSessionIds": [],
                },
                agent_by_id=agent_by_id,
                runtime_statuses=runtime_statuses,
                agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
            )
        )
        existing.add(session_id)
    extra = _filter_user_directory_summaries(extra, include_hidden=include_hidden)
    if not extra:
        return summaries
    return summaries + extra


def _filter_user_directory_summaries(
    summaries: list[dict[str, Any]],
    *,
    include_hidden: bool,
) -> list[dict[str, Any]]:
    if include_hidden:
        return summaries
    s = _service()
    return [item for item in summaries if s._session_agent_visible_in_indexes(item)]


def _directory_cursor_from_row(row: Mapping[str, Any]) -> str:
    return directory_cursor_for_row(row)


def _conversation_title(conversation: Mapping[str, Any]) -> str:
    return str(
        conversation.get("title")
        or conversation.get("task_title")
        or conversation.get("taskTitle")
        or ""
    ).strip()


def _iso_from_ms(value: Any) -> str:
    if value is None or value == "":
        return ""
    try:
        millis = int(value)
    except (TypeError, ValueError):
        return ""
    if millis <= 0:
        return ""
    return datetime.fromtimestamp(millis / 1000).isoformat(timespec="seconds")


def _summary_from_directory_row(
    row: Mapping[str, Any],
    *,
    agent_by_id: Mapping[str, Mapping[str, Any]],
    experiment_binding: Mapping[str, Any] | None = None,
    runtime_statuses: Mapping[str, str] | None = None,
    search_snippets: Sequence[str] | None = None,
    agent_inbox_pending_count_cache: dict[str, int] | None = None,
) -> dict[str, Any]:
    s = _service()
    session_id = str(row.get("sessionId") or "").strip()
    agent_id = str(row.get("agentId") or "").strip()
    agent = agent_by_id.get(agent_id) if agent_id else None
    if not isinstance(agent, dict) and agent_id:
        loaded = s.get_agent(agent_id, include_archived=True)
        agent = loaded if isinstance(loaded, dict) else None
    if not isinstance(agent, dict):
        # Mirror the detail projection's recovery for a stored row whose
        # declared Agent no longer resolves: when a live Agent claims the
        # session as its direct session, project the summary under that
        # claimant instead of a dead owner. Sync repairs drifted live owners
        # and archive-sealed owners behind their proof shapes, but a dead
        # owner (no resolvable Agent record) has no sync-side proof, so the
        # list reconciles at read time and keeps the stored row untouched.
        recovered = s._recover_active_direct_session_agent(
            session_id,
            agent_by_id=agent_by_id,
            preferred_agent_id=agent_id,
        )
        if isinstance(recovered, dict):
            agent = recovered
            agent_id = str(recovered.get("agentId") or "").strip() or agent_id
    stored_status = str(row.get("status") or "ready").strip() or "ready"
    phase_source = {
        "id": session_id,
        "last_turn_status": stored_status,
        "status": stored_status,
        "_hasLedgerMessages": bool(str(row.get("lastPreview") or "").strip()),
    }
    status = s._conversation_phase(
        session_id,
        phase_source,
        active_work_run_status=(runtime_statuses or {}).get(session_id, ""),
        persistent_work_runs_reconciled=runtime_statuses is not None,
    )
    updated_at = _iso_from_ms(row.get("recencyAtMs") or row.get("updatedAtMs"))
    preview = str(row.get("lastPreview") or "").strip()
    raw_title = str(row.get("title") or "").strip()
    session_kind = str(row.get("sessionKind") or "main").strip() or "main"
    agent_display_name = str((agent or {}).get("displayName") or "").strip()
    # A new session keeps the placeholder label; Agent identity stays on
    # agentDisplayName, never on the session title.
    display_title = raw_title
    parent_session_id = str(row.get("parentSessionId") or "").strip()
    child_session_ids = list(row.get("childSessionIds") or [])
    agent_status = s._session_agent_status_payload(
        agent_id,
        agent if isinstance(agent, dict) else None,
        hydrate_agent=False,
        agent_lookup_checked=True,
        persisted_status_code="",
    )
    # The count is per Agent, but a page projects many sessions per Agent and
    # each read stats that Agent's inbox paths. Share one lookup per request.
    agent_inbox_pending_count = 0
    if isinstance(agent, dict):
        if (
            agent_inbox_pending_count_cache is not None
            and agent_id in agent_inbox_pending_count_cache
        ):
            agent_inbox_pending_count = agent_inbox_pending_count_cache[agent_id]
        else:
            agent_inbox_pending_count = s._agent_inbox_pending_count_for_summary(agent)
            if agent_inbox_pending_count_cache is not None and agent_id:
                agent_inbox_pending_count_cache[agent_id] = agent_inbox_pending_count
    summary: dict[str, Any] = {
        "id": session_id,
        "title": display_title or raw_title,
        "agentId": agent_id,
        "agentCode": str((agent or {}).get("agentCode") or "").strip(),
        "agentDisplayName": agent_display_name or display_title or raw_title,
        "agentAvatarImagePath": str((agent or {}).get("avatarImagePath") or "").strip(),
        "agentAvatarImageUrl": str((agent or {}).get("avatarImageUrl") or "").strip(),
        "agentPrimaryMode": str((agent or {}).get("primaryMode") or "").strip(),
        "agentRoleKey": str((agent or {}).get("roleKey") or "").strip(),
        "agentPromptTemplateId": str((agent or {}).get("promptTemplateId") or "").strip(),
        "agentPromptSnapshot": {},
        "lastPromptAssembly": {},
        "experimentBinding": dict(experiment_binding) if isinstance(experiment_binding, Mapping) else None,
        "agentInboxPendingCount": agent_inbox_pending_count,
        "agentMissingId": "",
        "agentDirectSessionMismatch": False,
        "agentPrimaryDirectSessionId": str((agent or {}).get("directSessionId") or "").strip(),
        "sessionRole": str(row.get("sessionRole") or "").strip(),
        "dialogueModelId": s.agent_dialogue_model_id(agent) if isinstance(agent, dict) else "",
        "reasoningEffort": "",
        "workspacePath": s._session_workspace_relative_path(session_id),
        "agentWorkspacePath": str((agent or {}).get("workspacePath") or "").strip(),
        **agent_status,
        "status": status,
        "taskSummary": preview,
        "lastActive": updated_at,
        "updatedAt": updated_at,
        "createdAt": _iso_from_ms(row.get("createdAtMs")),
        "currentPhase": status,
        "sessionKind": session_kind,
        "hiddenFromIndex": bool(row.get("hiddenFromIndex")),
        "pinnedAtMs": (
            int(row["pinnedAtMs"])
            if row.get("pinnedAtMs") is not None
            else None
        ),
        "readOnly": False,
        "archiveState": {},
        "conversationIndexVisibility": str(row.get("conversationIndexVisibility") or "").strip(),
        "conversationIndexKind": str(row.get("conversationIndexKind") or "").strip(),
        "conversationIndexErrors": [],
        "teamId": str(row.get("teamId") or "").strip(),
        "teamName": str((agent or {}).get("teamName") or "").strip(),
        "parentSessionId": parent_session_id,
        "rootSessionId": parent_session_id or session_id,
        "childSessionIds": child_session_ids,
        "activeChildSessionId": "",
        "childStatus": status,
        "taskTitle": raw_title,
        "resultCard": {},
        "sourceRef": s._source_authority_ref("session", session_id),
        "projectionEdit": s._projection_edit_contract("session", session_id),
        "agentSourceRef": s._source_authority_ref("agent", agent_id) if agent_id else None,
    }
    if search_snippets:
        summary["searchSnippets"] = [str(item) for item in search_snippets][:4]
    return summary
