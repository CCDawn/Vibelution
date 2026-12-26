"""Conversation / agent directory index helpers for sessions.

Claim scope: create/select/query chat sessions, ensure direct session binding,
conversation agent metadata, and conversation index repair.

Late-bound facade keeps monkeypatches stable.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any
from core.infrastructure.atomic_io import atomic_write_json
from core.infrastructure.developer_sandbox import snapshot_formal_workspace_paths
from core.llm.agent_model_parameters import resolve_agent_model_context_window
from core.web.services import agent_directory_service


def _service():
    from core.web.services import session_service

    return session_service


# Per-process negative-result cache for the masterless-conversation agent
# binding probes in ``_ensure_conversation_agent_metadata``. Without it, every
# ``_load_conversations(repair=True)`` re-ran the archived/active reverse
# lookups for every conversation that has no bound agent, because a
# "nothing found" outcome is inherently not persisted. Keyed by project root;
# the stored signature invalidates the probed set whenever the agent directory
# changes (any create/update/bind/archive/delete flips agentId, directSessionId,
# status, timestamp or count), so a later binding still gets discovered on the
# next load.
_CONVERSATION_AGENT_PROBE_LOCK = threading.Lock()
_CONVERSATION_AGENT_PROBE_STATE: dict[str, tuple[str, frozenset[str]]] = {}

# Memoized hidden-team-member id sets for agent-directory conversation stubs.
# ``list_teams_compact`` re-reads and re-parses the Team index plus the whole
# chat-room state file on every call, and ``query_sessions`` used to pay that
# I/O per request. The hidden set is a pure function of exactly two files
# (see ``_agent_directory_stub_hidden_team_member_ids_signature``), so an
# unchanged stat signature guarantees the memoized value; any mutation of
# either file is an atomic replace that flips mtime_ns/size and invalidates.
# Signature collection failures bypass the cache (fail-open, nothing memoized).
_AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE: dict[tuple[Any, ...], frozenset[str]] = {}
_AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE_LOCK = threading.Lock()
_AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE_MAX_ENTRIES = 16


def _reset_agent_directory_stub_hidden_team_member_ids_cache_for_tests() -> None:
    """Drop memoized hidden-team-member id sets (test isolation only)."""

    with _AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE_LOCK:
        _AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE.clear()


def _agent_directory_stub_hidden_team_member_ids_signature() -> tuple[Any, ...] | None:
    """Cheap stat identity of every file behind the hidden-team-member set.

    The compact Team projection reads only ``teams.json`` (members are carried
    verbatim; ``_members_to_api`` is pure) and ``chat_rooms.json`` (linked-room
    metadata repair feeds ``teamSource``/``teamKind``). Round reconciliation
    may consult the WorkRun store, but it can only change this set's inputs by
    rewriting the room state file, whose mtime/size then changes. Paths come
    from the owning modules so routing drift keeps the signature correct.
    """

    s = _service()
    try:
        from .. import chat_room_service
        from .. import team_service

        # list_teams_compact syncs chat_room_service.PROJECT_ROOT from the
        # team service before reading; mirror that so the stat path is the
        # path actually read.
        team_service._sync_chat_room_root()
        paths = (
            team_service._teams_index_path(),
            chat_room_service._store().state_path,
        )
    except Exception:
        return None
    signature: list[tuple[Any, ...]] = [str(s.PROJECT_ROOT)]
    for path in paths:
        try:
            stat_result = path.stat()
        except OSError:
            signature.append((str(path), None))
            continue
        signature.append((str(path), int(stat_result.st_mtime_ns), int(stat_result.st_size)))
    return tuple(signature)


def _conversation_agent_binding_probe_signature(
    agent_by_id: dict[str, dict[str, Any]],
) -> str:
    parts = [
        "{agent_id}:{direct_session_id}:{status}:{updated_at}".format(
            agent_id=str(agent_id or "").strip(),
            direct_session_id=str((agent or {}).get("directSessionId") or "").strip(),
            status=str((agent or {}).get("status") or "").strip(),
            updated_at=str((agent or {}).get("updatedAt") or (agent or {}).get("createdAt") or "").strip(),
        )
        for agent_id, agent in agent_by_id.items()
    ]
    digest = hashlib.sha1("\n".join(sorted(parts)).encode("utf-8")).hexdigest()
    return f"{len(parts)}:{digest}"


def _conversation_agent_binding_probe_pending(
    session_id: str,
    *,
    agent_by_id: dict[str, dict[str, Any]] | None,
) -> bool:
    """True when this load may run the direct-session reverse lookups.

    Callers without a lookup map (direct unit calls) always probe so their
    behavior stays unchanged.
    """

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id or not isinstance(agent_by_id, dict):
        return True
    signature = s._conversation_agent_binding_probe_signature(agent_by_id)
    with _CONVERSATION_AGENT_PROBE_LOCK:
        current = _CONVERSATION_AGENT_PROBE_STATE.get(str(s.PROJECT_ROOT))
        if current is None or current[0] != signature:
            _CONVERSATION_AGENT_PROBE_STATE[str(s.PROJECT_ROOT)] = (signature, frozenset())
            return True
        return normalized_session_id not in current[1]


def _conversation_agent_binding_probe_completed(
    session_id: str,
    *,
    agent_by_id: dict[str, dict[str, Any]] | None,
) -> None:
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id or not isinstance(agent_by_id, dict):
        return
    signature = s._conversation_agent_binding_probe_signature(agent_by_id)
    with _CONVERSATION_AGENT_PROBE_LOCK:
        key = str(s.PROJECT_ROOT)
        current = _CONVERSATION_AGENT_PROBE_STATE.get(key)
        if current is None or current[0] != signature:
            _CONVERSATION_AGENT_PROBE_STATE[key] = (signature, frozenset({normalized_session_id}))
            return
        _CONVERSATION_AGENT_PROBE_STATE[key] = (signature, current[1] | {normalized_session_id})


_SESSION_CREATE_IDEMPOTENCY_SCHEMA_VERSION = 1
_SESSION_CREATE_IDEMPOTENCY_MAX_KEY_LENGTH = 200


def _session_create_idempotency_path(project_root: Path, key_hash: str) -> Path:
    """Keep retry receipts beside the active ConversationStore in app data."""

    from . import directory_runtime

    store_path = directory_runtime.conversation_store_path(Path(project_root))
    return store_path.with_name("session_create_idempotency") / f"{key_hash}.json"


def _normalize_session_create_idempotency_key(value: Any) -> str:
    s = _service()
    key = str(value or "").strip()
    if len(key) > _SESSION_CREATE_IDEMPOTENCY_MAX_KEY_LENGTH:
        raise s.SessionValidationError("Idempotency-Key exceeds 200 characters.")
    return key


def _session_create_request_digest(*, agent_id: str, title: str) -> str:
    canonical = json.dumps(
        {"agentId": str(agent_id or "").strip(), "title": str(title or "").strip()},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _read_session_create_idempotency_record(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError("not a regular file")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        raise RuntimeError("Session creation idempotency record is unavailable.") from None
    if not isinstance(payload, dict):
        raise RuntimeError("Session creation idempotency record is unavailable.")
    session_id = str(payload.get("sessionId") or "").strip()
    agent_id = str(payload.get("agentId") or "").strip()
    request_digest = str(payload.get("requestDigest") or "").strip()
    state = str(payload.get("state") or "").strip()
    if (
        payload.get("schemaVersion") != _SESSION_CREATE_IDEMPOTENCY_SCHEMA_VERSION
        or not session_id
        or len(request_digest) != 64
        or state not in {"pending", "committed"}
    ):
        raise RuntimeError("Session creation idempotency record is unavailable.")
    return {
        "sessionId": session_id,
        "agentId": agent_id,
        "requestDigest": request_digest,
        "state": state,
    }


def _write_session_create_idempotency_record(
    path: Path,
    *,
    session_id: str,
    agent_id: str = "",
    request_digest: str,
    state: str,
) -> None:
    atomic_write_json(
        path,
        {
            "schemaVersion": _SESSION_CREATE_IDEMPOTENCY_SCHEMA_VERSION,
            "sessionId": str(session_id or "").strip(),
            "agentId": str(agent_id or "").strip(),
            "requestDigest": str(request_digest or "").strip(),
            "state": state,
        },
        sort_keys=True,
        strict_replace=True,
    )


@contextmanager
def _timed_session_create_state_lock(
    s: Any,
    timings: dict[str, int],
    *,
    serialize_agent_lifecycle: bool = False,
):
    waiting_started = time.perf_counter()
    with s._CHAT_STATE_LOCK:
        acquired_at = time.perf_counter()
        timings["chatStateLockWaitMs"] = timings.get("chatStateLockWaitMs", 0) + max(
            0, int((acquired_at - waiting_started) * 1000)
        )
        try:
            if serialize_agent_lifecycle:
                with s.agent_directory_service.agent_session_lifecycle_transaction():
                    yield
            else:
                yield
        finally:
            timings["chatStateLockHoldMs"] = timings.get("chatStateLockHoldMs", 0) + max(
                0, int((time.perf_counter() - acquired_at) * 1000)
            )


def _record_session_create_timing(
    s: Any,
    *,
    started_at: float,
    timings: dict[str, int],
    session_id: str = "",
    lightweight: bool,
    idempotency_enabled: bool,
    idempotency_replay: bool,
    outcome: str = "succeeded",
    failure_stage: str = "",
    error_type: str = "",
) -> None:
    fields: dict[str, Any] = {
        "sessionId": str(session_id or "").strip(),
        "lightweight": bool(lightweight),
        "idempotencyEnabled": bool(idempotency_enabled),
        "idempotencyReplay": bool(idempotency_replay),
        "stageDurationsMs": dict(timings),
        "totalMs": max(0, int((time.perf_counter() - started_at) * 1000)),
    }
    if failure_stage:
        fields["failureStage"] = str(failure_stage)[:80]
    if error_type:
        fields["errorType"] = str(error_type)[:80]
    try:
        s.record_runtime_scene_event(
            "conversation",
            "session_lifecycle",
            "conversation.session.create.timing",
            level="warning" if outcome != "succeeded" else "info",
            outcome=outcome,
            message="Session create request timing.",
            fields=fields,
            lifecycle=True,
        )
    except Exception:
        pass


def _accumulate_session_create_stage_ms(
    timings: dict[str, int],
    name: str,
    started_at: float,
) -> None:
    timings[name] = timings.get(name, 0) + max(
        0,
        int((time.perf_counter() - started_at) * 1000),
    )


@contextmanager
def _timed_session_select_state_lock(s: Any, timings: dict[str, int]):
    """Chat-state transaction that reports lock wait separately from lock hold.

    Session switching and running-turn persistence serialize on the same
    cross-process ``.chat_state.lock``. Only splitting wait from hold can tell
    "the switch is queued behind a live turn" from "the locked body is slow".
    """

    waiting_started = time.perf_counter()
    with s._CHAT_STATE_LOCK:
        acquired_at = time.perf_counter()
        timings["chatStateLockWaitMs"] = timings.get("chatStateLockWaitMs", 0) + max(
            0, int((acquired_at - waiting_started) * 1000)
        )
        try:
            yield
        finally:
            timings["chatStateLockHoldMs"] = timings.get("chatStateLockHoldMs", 0) + max(
                0, int((time.perf_counter() - acquired_at) * 1000)
            )


def _record_session_switch_timing(
    s: Any,
    *,
    started_at: float,
    timings: dict[str, int],
    session_id: str = "",
    surface: str = "select",
    outcome: str = "succeeded",
) -> None:
    """Publish one bounded switch-timing sample for the switch latency probe."""

    try:
        s.record_runtime_scene_event(
            "conversation",
            "session_lifecycle",
            "conversation.session.switch.timing",
            level="warning" if outcome != "succeeded" else "info",
            outcome=outcome,
            message="Session switch request timing.",
            fields={
                "sessionId": str(session_id or "").strip(),
                "surface": str(surface or "")[:40],
                "stageDurationsMs": dict(timings),
                "totalMs": max(0, int((time.perf_counter() - started_at) * 1000)),
            },
            lifecycle=True,
        )
    except Exception:
        pass


def _commit_session_create_idempotency_record(
    path: Path,
    *,
    session_id: str,
    agent_id: str,
    request_digest: str,
    timings: dict[str, int],
) -> None:
    started_at = time.perf_counter()
    _write_session_create_idempotency_record(
        path,
        session_id=session_id,
        agent_id=agent_id,
        request_digest=request_digest,
        state="committed",
    )
    _accumulate_session_create_stage_ms(timings, "idempotencyStoreWriteMs", started_at)


def _session_create_response(
    s: Any,
    conversation: dict[str, Any],
    *,
    session_id: str,
    agent_id: str,
    title: str,
    lightweight: bool,
) -> dict[str, Any]:
    if not lightweight:
        return s.get_session_detail(session_id) or {}
    normalized = s._normalize_conversation(conversation, lightweight=True)
    detail = s._build_lightweight_session_detail(normalized) if isinstance(normalized, dict) else None
    if not isinstance(detail, dict):
        return {"id": session_id, "messages": [], "createdLightweight": True}
    detail.setdefault("messages", [])
    detail.setdefault("id", session_id)
    if agent_id and not str(detail.get("agentId") or "").strip():
        detail["agentId"] = agent_id
    if title and not str(detail.get("title") or "").strip():
        detail["title"] = title
    detail["createdLightweight"] = True
    return detail


def _sync_session_create_directory_state(
    s: Any,
    conversation: dict[str, Any],
    timings: dict[str, int],
) -> None:
    from . import directory_bridge

    directory_sync_started_at = time.perf_counter()
    directory_bridge.sync_conversation_record(conversation)
    _accumulate_session_create_stage_ms(timings, "directorySyncMs", directory_sync_started_at)
    cache_invalidate_started_at = time.perf_counter()
    s._invalidate_session_list_cache()
    _accumulate_session_create_stage_ms(timings, "listCacheInvalidateMs", cache_invalidate_started_at)


def _ensure_conversation_workspace_metadata(conversation: dict[str, Any]) -> bool:
    s = _service()
    conversation_id = str(conversation.get("conversation_id") or s.DEFAULT_CHAT_CONVERSATION_ID).strip()
    if not conversation_id:
        return False
    workspace_path = s._session_workspace_relative_path(conversation_id)
    s._ensure_session_workspace(conversation_id)
    changed = conversation.get("workspace_path") != workspace_path
    if changed:
        conversation["workspace_path"] = workspace_path
    return changed


def _conversation_index_kind_from_raw(raw: dict[str, Any]) -> tuple[str, str]:
    s = _service()
    raw_kind = str(raw.get("conversation_index_kind") or raw.get("conversationIndexKind") or "").strip()
    return raw_kind, s.agent_directory_service.normalize_conversation_index_kind(raw_kind)


def _conversation_index_classification(
    raw: dict[str, Any],
    agent: dict[str, Any] | None,
    *,
    hidden_team_member_agent_ids: set[str] | None = None,
) -> dict[str, Any]:
    s = _service()
    raw_kind, normalized_raw_kind = s._conversation_index_kind_from_raw(raw)
    errors: list[str] = []
    if raw_kind and not normalized_raw_kind:
        errors.append("invalid_conversation_index_kind")

    agent_classification = (
        s.agent_directory_service.agent_conversation_index_classification(
            agent,
            hidden_team_member_agent_ids=hidden_team_member_agent_ids,
        )
        if isinstance(agent, dict)
        else {"kind": s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN, "errors": []}
    )
    agent_kind = str(agent_classification.get("kind") or "").strip()
    agent_errors = list(agent_classification.get("errors") or [])

    if normalized_raw_kind:
        kind = normalized_raw_kind
        if (
            isinstance(agent, dict)
            and agent_kind
            and agent_kind not in {
                s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN,
                s.agent_directory_service.CONVERSATION_INDEX_KIND_INVALID,
            }
            and agent_kind != kind
        ):
            errors.append("conversation_agent_index_kind_conflict")
    elif isinstance(agent, dict) and agent_kind != s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN:
        kind = agent_kind
        errors.extend(agent_errors)
    else:
        kind = s.agent_directory_service.CONVERSATION_INDEX_KIND_INVALID
        errors.append("missing_conversation_index_kind")

    if kind in {
        agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT,
        s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT,
    } and not isinstance(agent, dict):
        errors.append("agent_required_for_agent_index_kind")
    if kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT and isinstance(agent, dict):
        metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
        has_team_marker = bool(
            str(metadata.get("teamId") or "").strip()
            or str(metadata.get("challengeCupTeamId") or "").strip()
            or str(metadata.get("knowledgeExpansionTeamId") or "").strip()
        )
        if not has_team_marker:
            errors.append("team_agent_missing_team_id")
    if kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_INVALID:
        errors.extend(agent_errors)

    errors = sorted(set(str(item) for item in errors if str(item or "").strip()))
    if errors and kind != s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN:
        kind = s.agent_directory_service.CONVERSATION_INDEX_KIND_INVALID
    return {"kind": kind, "errors": errors}


def repair_conversation_index_records() -> dict[str, Any]:
    """Explicitly migrate legacy direct-agent conversation index records.

    This is intentionally not part of the read path. Missing or invalid records
    still surface as invalid until this migration is called.
    """
    s = _service()

    s._sync_agent_directory_project_root()
    hidden_team_member_agent_ids = s._agent_directory_stub_hidden_team_member_ids()
    state = s.agent_directory_service.load_state()
    agents = list(state.get("agents") or []) if isinstance(state.get("agents"), list) else []
    repaired_agents: list[dict[str, str]] = []
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        repair_kind = s._legacy_agent_conversation_index_repair_kind(
            agent,
            hidden_team_member_agent_ids=hidden_team_member_agent_ids,
        )
        if not repair_kind:
            continue
        s._apply_agent_conversation_index_repair_metadata(agent, repair_kind)
        agent["updatedAt"] = s.agent_directory_service.utc_now_iso()
        repaired_agents.append(
            {
                "agentId": str(agent.get("agentId") or "").strip(),
                "directSessionId": str(agent.get("directSessionId") or "").strip(),
                "kind": repair_kind,
            }
        )
    if repaired_agents:
        state["agents"] = agents
        s.agent_directory_service.save_state(state)

    payload = s.load_chat_state(s.PROJECT_ROOT)
    conversations = payload.get("conversations")
    repaired_conversations = []
    agent_by_id = {
        str(agent.get("agentId") or "").strip(): agent
        for agent in agents
        if isinstance(agent, dict) and str(agent.get("agentId") or "").strip()
    }
    sync_candidates = []
    if isinstance(conversations, list):
        for conversation in conversations:
            if not isinstance(conversation, dict):
                continue
            raw_kind, normalized_raw_kind = s._conversation_index_kind_from_raw(conversation)
            if raw_kind and not normalized_raw_kind:
                continue
            agent_id = str(conversation.get("agent_id") or conversation.get("agentId") or "").strip()
            agent = agent_by_id.get(agent_id)
            if not isinstance(agent, dict):
                continue
            agent_classification = s.agent_directory_service.agent_conversation_index_classification(
                agent,
                hidden_team_member_agent_ids=hidden_team_member_agent_ids,
            )
            agent_kind = str(agent_classification.get("kind") or "").strip()
            if agent_kind not in {
                agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT,
                s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT,
                s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN,
            }:
                continue
            if normalized_raw_kind == agent_kind and s._conversation_repair_flags_match_kind(conversation, agent_kind):
                continue
            s._apply_conversation_index_repair_fields(conversation, agent_kind)
            repaired_conversations.append(
                {
                    "sessionId": str(conversation.get("conversation_id") or "").strip(),
                    "agentId": agent_id,
                    "kind": agent_kind,
                }
            )
            sync_candidates.append(conversation)
    if repaired_conversations:
        s._persist_dirty_session_runtime_rows(sync_candidates)
    if repaired_conversations:
        from . import directory_bridge

        repaired_ids = {
            str(item.get("sessionId") or "").strip()
            for item in repaired_conversations
            if str(item.get("sessionId") or "").strip()
        }
        directory_bridge.sync_conversation_records(
            [
                item
                for item in sync_candidates
                if isinstance(item, dict)
                and str(item.get("conversation_id") or item.get("id") or "").strip()
                in repaired_ids
            ]
        )

    if repaired_agents or repaired_conversations:
        s._invalidate_session_list_cache()
    result = {
        "changed": bool(repaired_agents or repaired_conversations),
        "agentCount": len(repaired_agents),
        "conversationCount": len(repaired_conversations),
        "agents": repaired_agents,
        "conversations": repaired_conversations,
    }
    if result["changed"]:
        try:
            s.record_runtime_scene_event(
                "conversation",
                "session_lifecycle",
                "conversation.index.repaired",
                level="info",
                outcome="succeeded",
                message="Conversation index records repaired.",
                fields={
                    "agentCount": result["agentCount"],
                    "conversationCount": result["conversationCount"],
                },
                lifecycle=True,
            )
        except Exception:
            pass
    return result


def _legacy_agent_conversation_index_repair_kind(
    agent: dict[str, Any],
    *,
    hidden_team_member_agent_ids: set[str],
) -> str:
    s = _service()
    metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
    raw_kind = str(agent.get("conversationIndexKind") or metadata.get("conversationIndexKind") or "").strip()
    agent_id = str(agent.get("agentId") or "").strip()
    creation_spec = metadata.get("creationSpec") if isinstance(metadata.get("creationSpec"), dict) else {}
    created_by = str(agent.get("createdBy") or creation_spec.get("source") or "").strip()
    if raw_kind:
        # API-created direct Agents used to inherit the generic user_chat
        # default. That classification is invalid for a direct Agent and hid
        # the record from the personal-Agent directory. Other explicit kinds
        # remain authoritative and are never rewritten by this repair.
        if not (
            raw_kind == agent_directory_service.CONVERSATION_INDEX_KIND_USER_CHAT
            and created_by == "api_agents"
        ):
            return ""
    if created_by in s.agent_directory_service.INTERNAL_RECOVERY_DIRECT_SESSION_CREATED_BY:
        return s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN
    if created_by == "session_repair":
        return agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    role_key = str(agent.get("roleKey") or "").strip()
    has_team_marker = bool(
        str(metadata.get("teamId") or "").strip()
        or str(metadata.get("challengeCupTeamId") or "").strip()
        or str(metadata.get("knowledgeExpansionTeamId") or "").strip()
        or (agent_id and agent_id in hidden_team_member_agent_ids)
    )
    looks_team_owned = (
        has_team_marker
        or role_key.startswith("challenge_cup_")
        or role_key.startswith("knowledge_expansion_")
        or created_by in s.agent_directory_service.TEAM_PRIVATE_DIRECT_SESSION_CREATED_BY
    )
    if looks_team_owned:
        return s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT
    if (
        created_by == "user"
        and str(agent.get("status") or "active").strip() != "archived"
        and str(agent.get("primaryMode") or "").strip() == "chat"
        and not role_key
        and str(agent.get("directSessionId") or "").strip()
    ):
        return agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    if created_by == "api_agents" and str(agent.get("directSessionId") or "").strip():
        return agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    return ""


def _apply_agent_conversation_index_repair_metadata(agent: dict[str, Any], kind: str) -> None:
    s = _service()
    metadata = dict(agent.get("metadata") or {})
    metadata["conversationIndexKind"] = kind
    metadata["conversationIndexVisibility"] = s._conversation_index_visibility_for_kind(kind)
    if kind in {
        s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT,
        s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN,
    }:
        metadata["showInSessionIndex"] = False
    if kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT:
        metadata.setdefault("directSessionVisibility", "active_session")
        if s._agent_needs_ai_search_team_marker(agent, metadata):
            metadata.setdefault("teamId", s._ai_search_team_id_for_repair())
    agent["metadata"] = metadata


def _conversation_repair_flags_match_kind(conversation: dict[str, Any], kind: str) -> bool:
    s = _service()
    hidden_flag = bool(conversation.get("hidden_from_index") or conversation.get("hiddenFromIndex"))
    if kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN:
        return hidden_flag
    return not hidden_flag


def _apply_conversation_index_repair_fields(conversation: dict[str, Any], kind: str) -> None:
    s = _service()
    conversation["conversation_index_kind"] = kind
    conversation["conversationIndexKind"] = kind
    if kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN:
        conversation["hidden_from_index"] = True
        conversation["hiddenFromIndex"] = True
    else:
        conversation["hidden_from_index"] = False
        conversation["hiddenFromIndex"] = False


def _conversation_index_visibility_for_kind(kind: str) -> str:
    s = _service()
    if kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT:
        return s.agent_directory_service.CONVERSATION_INDEX_VISIBILITY_TEAM_PRIVATE
    if kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN:
        return s.agent_directory_service.CONVERSATION_INDEX_VISIBILITY_HIDDEN
    return s.agent_directory_service.CONVERSATION_INDEX_VISIBILITY_USER_VISIBLE


def _conversation_index_visibility_for_classification(
    kind: str,
    agent: dict[str, Any] | None,
    *,
    hidden_team_member_agent_ids: set[str] | None = None,
) -> str:
    s = _service()
    normalized_kind = str(kind or "").strip()
    if normalized_kind and normalized_kind != s.agent_directory_service.CONVERSATION_INDEX_KIND_INVALID:
        return s._conversation_index_visibility_for_kind(normalized_kind)
    if isinstance(agent, dict):
        return s.agent_directory_service.agent_conversation_index_visibility(
            agent,
            hidden_team_member_agent_ids=hidden_team_member_agent_ids,
        )
    return s.agent_directory_service.CONVERSATION_INDEX_VISIBILITY_USER_VISIBLE


def _raw_conversation_session_kind(conversation: dict[str, Any]) -> str:
    s = _service()
    return s._normalize_session_kind(conversation.get("session_kind") or conversation.get("sessionKind"))


def _raw_conversation_root_session_id(conversation: dict[str, Any], conversation_id: str) -> str:
    s = _service()
    parent_session_id = str(conversation.get("parent_session_id") or conversation.get("parentSessionId") or "").strip()
    root_session_id = str(conversation.get("root_session_id") or conversation.get("rootSessionId") or "").strip()
    if root_session_id:
        return root_session_id
    if s._raw_conversation_session_kind(conversation) == "child" and parent_session_id:
        return parent_session_id
    return conversation_id


def _conversation_agent_direct_session_is_allowed(
    *,
    conversation: dict[str, Any],
    conversation_id: str,
    direct_session_id: str,
) -> bool:
    s = _service()
    if not direct_session_id or direct_session_id == conversation_id:
        return True
    if str(conversation.get("session_role") or conversation.get("sessionRole") or "").strip() == "workspace":
        return True
    session_kind = s._raw_conversation_session_kind(conversation)
    if session_kind == "child":
        root_id = s._raw_conversation_root_session_id(conversation, conversation_id)
        parent_id = str(conversation.get("parent_session_id") or conversation.get("parentSessionId") or "").strip()
        return direct_session_id in {root_id, parent_id}
    return False


def _repair_conversation_agent_legacy_model_fields(
    conversation: dict[str, Any],
    *,
    conversation_id: str,
    agent_id: str,
    agent: dict[str, Any] | None = None,
) -> bool:
    s = _service()
    previous_fields = {
        "agent_profile_id": str(conversation.get("agent_profile_id") or "").strip(),
        "agentProfileId": str(conversation.get("agentProfileId") or "").strip(),
        "agentTemplateId": str(conversation.get("agentTemplateId") or "").strip(),
        "agentTemplateLabel": str(conversation.get("agentTemplateLabel") or "").strip(),
    }
    changed = False
    for key in ("agent_profile_id", "agentProfileId", "agentTemplateId", "agentTemplateLabel"):
        if key in conversation:
            conversation.pop(key, None)
            changed = True
    if changed:
        s._record_session_agent_legacy_model_fields_repaired_event(
            conversation_id,
            agent_id=agent_id,
            previous_fields=previous_fields,
            prompt_template_id=str((agent or {}).get("promptTemplateId") or "").strip(),
            role_key=str((agent or {}).get("roleKey") or "").strip(),
        )
    return changed


def _ensure_conversation_agent_metadata(
    conversation: dict[str, Any],
    *,
    agent_by_id: dict[str, dict[str, Any]] | None = None,
) -> bool:
    s = _service()
    s._sync_agent_directory_project_root()
    conversation_id = str(conversation.get("conversation_id") or s.DEFAULT_CHAT_CONVERSATION_ID).strip()
    if not conversation_id:
        return False
    title = str(conversation.get("title") or s.DEFAULT_CHAT_CONVERSATION_TITLE).strip() or s.DEFAULT_CHAT_CONVERSATION_TITLE
    session_workspace = str(conversation.get("workspace_path") or s._session_workspace_relative_path(conversation_id))
    existing_agent_id = str(conversation.get("agent_id") or conversation.get("agentId") or "").strip()
    session_kind = s._raw_conversation_session_kind(conversation)
    agent_status_code = str(conversation.get("agentStatusCode") or "").strip()
    if agent_status_code == "deleted_agent":
        deleted_agent_id = str(
            conversation.get("agent_deleted_id")
            or conversation.get("agentDeletedId")
            or conversation.get("agent_missing_id")
            or conversation.get("agentMissingId")
            or existing_agent_id
            or ""
        ).strip()
        changed = False
        for key in ("agent_id", "agentId"):
            if conversation.get(key) != "":
                conversation[key] = ""
                changed = True
        for key in ("agent_deleted_id", "agentDeletedId", "agent_missing_id", "agentMissingId"):
            if deleted_agent_id and conversation.get(key) != deleted_agent_id:
                conversation[key] = deleted_agent_id
                changed = True
        if conversation.get("agentMissing") is not True:
            conversation["agentMissing"] = True
            changed = True
        if conversation.get("agentStatusCode") != "deleted_agent":
            conversation["agentStatusCode"] = "deleted_agent"
            changed = True
        if conversation.get("agentDirectSessionMismatch"):
            conversation["agentDirectSessionMismatch"] = False
            changed = True
        if conversation.get("agentPrimaryDirectSessionId"):
            conversation["agentPrimaryDirectSessionId"] = ""
            changed = True
        changed = s._repair_conversation_agent_legacy_model_fields(
            conversation,
            conversation_id=conversation_id,
            agent_id=deleted_agent_id,
        ) or changed
        return changed
    # A missing binding still declares an identity. Clearing the public bound
    # fields must not turn the next read into a new, masterless Session.
    existing_agent_id = existing_agent_id or str(
        conversation.get("agent_missing_id") or conversation.get("agentMissingId") or ""
    ).strip()
    if not existing_agent_id:
        from . import directory_runtime

        # Observe only the already-open control plane. A legacy/partial runtime
        # payload cannot authorize minting a second owner for an existing row.
        pin = directory_runtime.pin_open_directory_store(s.PROJECT_ROOT)
        if pin is not None:
            directory_session = pin.store.repository.get_session(conversation_id, include_archived=True)
            if not directory_runtime.directory_store_pin_is_current(pin):
                raise ValueError("Directory store binding changed during Session Agent metadata repair")
            existing_agent_id = str((directory_session or {}).get("agentId") or "").strip()
    existing_agent = s._agent_from_lookup(agent_by_id, existing_agent_id) if existing_agent_id else None
    if existing_agent is None and not existing_agent_id:
        recovered_agent = s._recover_active_direct_session_agent(
            conversation_id,
            agent_by_id=agent_by_id,
        )
        if recovered_agent is not None:
            existing_agent = recovered_agent
            existing_agent_id = str(recovered_agent.get("agentId") or "").strip()
    default_primary_mode = s.agent_directory_service.DEFAULT_AGENT_PRIMARY_MODE
    primary_mode = str((existing_agent or {}).get("primaryMode") or default_primary_mode).strip() or default_primary_mode
    role_key = str((existing_agent or {}).get("roleKey") or "").strip()
    prompt_template_id = str((existing_agent or {}).get("promptTemplateId") or "").strip()
    if existing_agent_id and not existing_agent:
        changed = False
        if conversation.get("agent_id") != "":
            conversation["agent_id"] = ""
            changed = True
        if conversation.get("agentId") != "":
            conversation["agentId"] = ""
            changed = True
        if conversation.get("agent_missing_id") != existing_agent_id:
            conversation["agent_missing_id"] = existing_agent_id
            changed = True
        if conversation.get("agentMissingId") != existing_agent_id:
            conversation["agentMissingId"] = existing_agent_id
            changed = True
        if conversation.get("agentMissing") is not True:
            conversation["agentMissing"] = True
            changed = True
        if conversation.get("agentStatusCode") != "missing_agent":
            conversation["agentStatusCode"] = "missing_agent"
            changed = True
        if conversation.get("agentDirectSessionMismatch"):
            conversation["agentDirectSessionMismatch"] = False
            changed = True
        changed = s._repair_conversation_agent_legacy_model_fields(
            conversation,
            conversation_id=conversation_id,
            agent_id=existing_agent_id,
        ) or changed
        return changed
    if existing_agent and str(existing_agent.get("status") or "active").strip().lower() == "archived":
        changed = False
        if conversation.get("agent_id") != existing_agent_id:
            conversation["agent_id"] = existing_agent_id
            changed = True
        if conversation.get("agentId") != existing_agent_id:
            conversation["agentId"] = existing_agent_id
            changed = True
        changed = s._repair_conversation_agent_legacy_model_fields(
            conversation,
            conversation_id=conversation_id,
            agent_id=existing_agent_id,
            agent=existing_agent,
        ) or changed
        return changed
    if existing_agent and str(existing_agent.get("directSessionId") or "").strip() == conversation_id:
        changed = False
        recovered_missing_agent = bool(
            conversation.get("agentMissing")
            or conversation.get("agentStatusCode")
            or conversation.get("agent_missing_id")
            or conversation.get("agentMissingId")
        )
        if conversation.get("agent_id") != existing_agent_id:
            conversation["agent_id"] = existing_agent_id
            changed = True
        if conversation.get("agentId") != existing_agent_id:
            conversation["agentId"] = existing_agent_id
            changed = True
        for key in ("agent_missing_id", "agentMissingId"):
            if conversation.get(key):
                conversation[key] = ""
                changed = True
        if conversation.get("agentMissing"):
            conversation["agentMissing"] = False
            changed = True
        if conversation.get("agentStatusCode"):
            conversation["agentStatusCode"] = ""
            changed = True
        changed = s._repair_conversation_agent_legacy_model_fields(
            conversation,
            conversation_id=conversation_id,
            agent_id=existing_agent_id,
            agent=existing_agent,
        ) or changed
        if conversation.get("agentDirectSessionMismatch"):
            conversation["agentDirectSessionMismatch"] = False
            changed = True
        if conversation.get("agentPrimaryDirectSessionId"):
            conversation["agentPrimaryDirectSessionId"] = ""
            changed = True
        if recovered_missing_agent and changed:
            s._record_session_agent_binding_recovered_event(conversation_id, agent_id=existing_agent_id)
        return changed
    if existing_agent:
        changed = False
        if conversation.get("agent_id") != existing_agent_id:
            conversation["agent_id"] = existing_agent_id
            changed = True
        if conversation.get("agentId") != existing_agent_id:
            conversation["agentId"] = existing_agent_id
            changed = True
        changed = s._repair_conversation_agent_legacy_model_fields(
            conversation,
            conversation_id=conversation_id,
            agent_id=existing_agent_id,
            agent=existing_agent,
        ) or changed
        existing_direct_session_id = str(existing_agent.get("directSessionId") or "").strip()
        child_session_ids = s._raw_conversation_child_session_ids(conversation)
        if (
            session_kind != "child"
            and existing_direct_session_id
            and existing_direct_session_id in child_session_ids
        ):
            previous_direct_session_id = existing_direct_session_id
            repaired_agent = s.ensure_agent_for_session(
                conversation_id,
                display_name=title,
                llm_bindings=s.agent_directory_service.normalize_agent_llm_bindings(existing_agent.get("llmBindings")),
                primary_mode=primary_mode,
                role_key=role_key,
                prompt_template_id=prompt_template_id,
                existing_agent_id=existing_agent_id,
                session_workspace_path=session_workspace,
                project_root=_agent_directory_startup_project_root(),
            )
            existing_agent = s._conversation_agent_from_state(repaired_agent)
            if agent_by_id is not None:
                agent_by_id[existing_agent_id] = existing_agent
            existing_direct_session_id = str(existing_agent.get("directSessionId") or "").strip()
            changed = True
            s._record_session_agent_child_direct_binding_repaired_event(
                conversation_id,
                agent_id=existing_agent_id,
                previous_direct_session_id=previous_direct_session_id,
            )
        if s._conversation_agent_direct_session_is_allowed(
            conversation=conversation,
            conversation_id=conversation_id,
            direct_session_id=existing_direct_session_id,
        ):
            if conversation.get("agentDirectSessionMismatch"):
                conversation["agentDirectSessionMismatch"] = False
                changed = True
            if conversation.get("agentPrimaryDirectSessionId"):
                conversation["agentPrimaryDirectSessionId"] = ""
                changed = True
        elif existing_direct_session_id:
            if conversation.get("agentDirectSessionMismatch") is not True:
                conversation["agentDirectSessionMismatch"] = True
                changed = True
            if conversation.get("agentPrimaryDirectSessionId") != existing_direct_session_id:
                conversation["agentPrimaryDirectSessionId"] = existing_direct_session_id
                changed = True
        return changed
    if existing_agent:
        changed = False
        if conversation.get("agent_id") != existing_agent_id:
            conversation["agent_id"] = existing_agent_id
            changed = True
        if conversation.get("agentId") != existing_agent_id:
            conversation["agentId"] = existing_agent_id
            changed = True
        changed = s._repair_conversation_agent_legacy_model_fields(
            conversation,
            conversation_id=conversation_id,
            agent_id=existing_agent_id,
            agent=existing_agent,
        ) or changed
        return changed
    probe_direct_binding = not existing_agent_id and s._conversation_agent_binding_probe_pending(
        conversation_id,
        agent_by_id=agent_by_id,
    )
    archived_direct_agent = (
        s._archived_agent_for_direct_session(conversation_id, agent_by_id=agent_by_id)
        if probe_direct_binding
        else None
    )
    if archived_direct_agent:
        archived_agent_id = str(archived_direct_agent.get("agentId") or "").strip()
        changed = False
        if conversation.get("agent_id") != archived_agent_id:
            conversation["agent_id"] = archived_agent_id
            changed = True
        if conversation.get("agentId") != archived_agent_id:
            conversation["agentId"] = archived_agent_id
            changed = True
        changed = s._repair_conversation_agent_legacy_model_fields(
            conversation,
            conversation_id=conversation_id,
            agent_id=archived_agent_id,
            agent=archived_direct_agent,
        ) or changed
        return changed
    direct_agent = (
        s._agent_for_direct_session(conversation_id, agent_by_id=agent_by_id)
        if probe_direct_binding
        else None
    )
    if probe_direct_binding:
        s._conversation_agent_binding_probe_completed(conversation_id, agent_by_id=agent_by_id)
    if not direct_agent and not s._conversation_requires_agent_materialization(conversation):
        return False
    llm_bindings_for_ensure = (
        s.agent_directory_service.normalize_agent_llm_bindings(existing_agent.get("llmBindings"))
        if existing_agent
        else s.agent_directory_service.normalize_agent_llm_bindings((direct_agent or {}).get("llmBindings"))
    )
    if not llm_bindings_for_ensure and not direct_agent:
        llm_bindings_for_ensure = s._normalize_session_agent_llm_bindings(None)
    agent = s.ensure_agent_for_session(
        conversation_id,
        display_name=title,
        llm_bindings=llm_bindings_for_ensure,
        primary_mode=primary_mode,
        role_key=role_key,
        prompt_template_id=prompt_template_id,
        existing_agent_id=existing_agent_id,
        session_workspace_path=session_workspace,
        project_root=_agent_directory_startup_project_root(),
    )
    agent_id = str(agent.get("agentId") or "").strip()
    if agent_by_id is not None and agent_id:
        agent_by_id[agent_id] = agent
    changed = False
    if agent_id and conversation.get("agent_id") != agent_id:
        conversation["agent_id"] = agent_id
        changed = True
    if agent_id and conversation.get("agentId") != agent_id:
        conversation["agentId"] = agent_id
        changed = True
    changed = s._repair_conversation_agent_legacy_model_fields(
        conversation,
        conversation_id=conversation_id,
        agent_id=agent_id,
        agent=agent,
    ) or changed
    return changed


def _conversation_requires_agent_materialization(conversation: dict[str, Any]) -> bool:
    s = _service()
    if str(conversation.get("agent_id") or conversation.get("agentId") or "").strip():
        return True
    conversation_id = str(conversation.get("conversation_id") or conversation.get("id") or s.DEFAULT_CHAT_CONVERSATION_ID).strip()
    if list(conversation.get("messages") or []):
        return True
    if conversation_id.startswith("session-seed-"):
        return False
    if "workspace_path" not in conversation and "workspacePath" not in conversation:
        return True
    if conversation_id and s._session_ledger_visible_messages(conversation_id):
        return True
    active_task = conversation.get("active_task") or conversation.get("activeTask")
    if isinstance(active_task, dict) and active_task:
        return True
    if str(conversation.get("session_kind") or conversation.get("sessionKind") or "").strip().lower() in {"child", "supervised"}:
        return True
    last_status = str(conversation.get("last_turn_status") or conversation.get("status") or "").strip().lower()
    return last_status not in {"", "ready", "idle"}


def _sync_agent_directory_project_root() -> None:
    s = _service()
    project_root = s.PROJECT_ROOT
    if s.agent_directory_service.PROJECT_ROOT != project_root:
        s.agent_directory_service.PROJECT_ROOT = project_root
        s._invalidate_session_list_cache()


def _agent_directory_startup_project_root() -> Path | None:
    """Startup-pinned session directory root for Agent repair calls.

    ``agent_directory_service.PROJECT_ROOT`` is a mutable module global that
    research background streams can briefly repoint at identity-less data
    directories; the session-repair ensure calls then mint into the wrong
    store. The directory runtime root is fixed at startup and only cleared on
    shutdown, so passing it explicitly pins repair to the correct root. When
    the directory runtime is not open (pytest/legacy), returns None and the
    calls keep their existing module-root behavior.
    """

    from . import directory_runtime

    return directory_runtime.directory_store_project_root()


def _conversation_agent_from_state(
    agent: dict[str, Any],
    *,
    avatar_url_cache: dict[str, str] | None = None,
) -> dict[str, Any]:
    s = _service()
    agent_id = str(agent.get("agentId") or "").strip()
    metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
    team_identity = s._agent_team_identity(agent, metadata)
    workspace_path = str(agent.get("workspacePath") or "").strip()
    avatar_path = s._agent_avatar_path(agent, metadata)
    avatar_image_url = (
        avatar_url_cache.get(avatar_path)
        if avatar_url_cache is not None and avatar_path
        else None
    )
    if avatar_image_url is None:
        avatar_image_url = s.agent_directory_service.agent_avatar_image_url(avatar_path)
        if avatar_url_cache is not None and avatar_path:
            avatar_url_cache[avatar_path] = avatar_image_url
    llm_bindings = s.agent_directory_service.normalize_agent_llm_bindings(agent.get("llmBindings"))
    return {
        "agentId": agent_id,
        "agentCode": str(agent.get("agentCode") or "").strip(),
        "displayName": str(agent.get("displayName") or "").strip(),
        "kind": str(agent.get("kind") or s.agent_directory_service.DEFAULT_AGENT_KIND).strip()
        or s.agent_directory_service.DEFAULT_AGENT_KIND,
        "primaryMode": str(agent.get("primaryMode") or s.agent_directory_service.DEFAULT_AGENT_PRIMARY_MODE).strip()
        or s.agent_directory_service.DEFAULT_AGENT_PRIMARY_MODE,
        "roleKey": str(agent.get("roleKey") or "").strip(),
        "promptTemplateId": str(agent.get("promptTemplateId") or "").strip(),
        "llmBindings": llm_bindings,
        "directSessionId": str(agent.get("directSessionId") or "").strip(),
        "conversationIndexKind": str(agent.get("conversationIndexKind") or metadata.get("conversationIndexKind") or "").strip(),
        "teamId": str(team_identity.get("teamId") or "").strip(),
        "teamName": str(team_identity.get("teamName") or "").strip(),
        "workspacePath": workspace_path,
        "avatarImagePath": avatar_path,
        "avatarImageUrl": avatar_image_url,
        "status": str(agent.get("status") or "active").strip() or "active",
        "createdBy": str(agent.get("createdBy") or "").strip(),
        "metadata": dict(metadata),
        "createdAt": str(agent.get("createdAt") or "").strip(),
        "updatedAt": str(agent.get("updatedAt") or "").strip(),
    }


def _get_cached_session_query_sessions(*, now: float) -> list[dict[str, Any]] | None:
    s = _service()
    s._sync_agent_directory_project_root()
    # Query paths must never repair canonical Agent/session collisions.
    signature = (s._session_list_source_signature(), False)
    cached = s._get_session_list_cache(
        now=now,
        signature=signature,
        allow_stale_matching_signature=True,
    )
    if cached is None:
        return None
    sessions, cache_age_ms, conversation_count, agent_count = cached
    s._record_session_list_loaded_event(
        session_count=len(sessions),
        conversation_count=conversation_count,
        agent_count=agent_count,
        elapsed_ms=s._elapsed_ms(now),
        cache_hit=True,
        cache_age_ms=cache_age_ms,
        cache_ttl_ms=int(round(s._SESSION_LIST_CACHE_TTL_SECONDS * 1000)),
        waited_for_inflight=False,
    )
    return sessions


def _agent_direct_session_query_summary(*, agent_id: str) -> dict[str, Any] | None:
    """Project one Agent-owned direct session without widening the global index."""
    s = _service()

    normalized_agent_id = str(agent_id or "").strip()
    if not normalized_agent_id:
        return None
    agent_by_id = s._agent_lookup_for_conversations(agent_ids=(normalized_agent_id,))
    agent = s._agent_from_lookup(agent_by_id, normalized_agent_id)
    if not isinstance(agent, dict) or str(agent.get("status") or "active").strip().lower() == "archived":
        return None
    direct_session_id = str(agent.get("directSessionId") or "").strip()
    if not direct_session_id:
        return None

    raw = s.load_session_chat_state(s.PROJECT_ROOT, direct_session_id)
    if not isinstance(raw, dict):
        return None
    raw_agent_id = str(raw.get("agent_id") or raw.get("agentId") or "").strip()
    if raw_agent_id != normalized_agent_id:
        # Legacy bindings can refer to another live Agent, or recover through
        # a competing direct-session owner. Preserve the full lookup's ordering
        # and ownership checks while projecting only that identity closure.
        agent_by_id = s._agent_lookup_for_conversations(
            session_id=direct_session_id,
            agent_ids=(normalized_agent_id, raw_agent_id),
        )
    conversation = s._normalize_conversation(
        raw,
        agent_by_id=agent_by_id,
        ensure_workspace=False,
        lightweight=True,
    )
    if not isinstance(conversation, dict):
        return None
    if (
        str(conversation.get("id") or "").strip() != direct_session_id
        or str(conversation.get("agentId") or "").strip() != normalized_agent_id
        or str(conversation.get("sessionKind") or "").strip().lower() != "main"
        or bool(conversation.get("agentDirectSessionMismatch"))
    ):
        return None
    return s._build_session_summary(conversation, hydrate_agent=False)


@snapshot_formal_workspace_paths()
def query_sessions(
    *,
    limit: int = 50,
    cursor: str = "",
    q: str = "",
    agent_id: str = "",
    session_kind: str = "",
    state: str = "",
    sort: str = "updatedAt_desc",
    team_id: str = "",
    agent_by_id: dict[str, dict[str, Any]] | None = None,
    session_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Return a paginated, filtered session summary payload."""
    s = _service()

    started_at = s._perf_counter()
    normalized_limit = s._coerce_session_query_limit(limit)
    normalized_cursor = s._coerce_nonnegative_int(cursor)
    normalized_query = str(q or "").strip().lower()
    normalized_agent_id = str(agent_id or "").strip()
    normalized_session_kind = str(session_kind or "").strip().lower()
    normalized_state = str(state or "").strip().lower()
    normalized_team_id = str(team_id or "").strip()
    normalized_sort = s._normalize_session_query_sort(sort)
    normalized_session_ids = tuple(
        dict.fromkeys(
            str(item or "").strip()
            for item in session_ids
            if str(item or "").strip()
        )
    )

    def filter_payload(effective_cursor: int) -> dict[str, Any]:
        return {
            "q": str(q or "").strip(),
            "agentId": normalized_agent_id,
            "sessionKind": normalized_session_kind,
            "state": normalized_state,
            "sort": normalized_sort,
            "teamId": normalized_team_id,
            "limit": normalized_limit,
            "cursor": str(effective_cursor) if effective_cursor > 0 else "",
        }

    query_request = {
        "limit": normalized_limit,
        "cursor": str(normalized_cursor) if normalized_cursor > 0 else "",
        "q": str(q or "").strip(),
        "agent_id": normalized_agent_id,
        "session_kind": normalized_session_kind,
        "state": normalized_state,
        "sort": normalized_sort,
        "team_id": normalized_team_id,
    }
    # A team scope resolves to the roster's agent ids once, then behaves like a
    # hard agent-set filter in every read path (directory store, canonical).
    if agent_by_id is None and normalized_team_id:
        agent_by_id = s._agent_lookup_for_conversations()
    team_agent_ids: tuple[str, ...] = ()
    if normalized_team_id:
        team_agent_ids = tuple(sorted(
            str(candidate_id or "").strip()
            for candidate_id, candidate in (agent_by_id or {}).items()
            if isinstance(candidate, dict)
            and s._agent_team_identity(
                candidate,
                candidate.get("metadata") if isinstance(candidate.get("metadata"), dict) else {},
            ).get("teamId", "") == normalized_team_id
        ))
    if normalized_team_id and not team_agent_ids:
        # Unknown or member-less team: deterministic empty page without a store
        # or catalog round-trip. An empty ``IN ()`` scope cannot be expressed
        # downstream, so the contract is honored here.
        return {
            "items": [],
            "nextCursor": "",
            "totalEstimate": 0,
            "filters": filter_payload(0),
        }
    agent_direct_summary = (
        _agent_direct_session_query_summary(agent_id=normalized_agent_id)
        if normalized_agent_id
        else None
    )
    agent_direct_hidden_from_index = bool(
        isinstance(agent_direct_summary, dict)
        and (agent_direct_summary.get("hiddenFromIndex") or agent_direct_summary.get("hidden_from_index"))
    )
    try:
        catalog_config = getattr(s.get_config(), "session_catalog", None)
        catalog_mode = str(getattr(catalog_config, "mode", "off") or "off").strip().lower()
    except Exception:
        catalog_mode = "off"

    catalog_status = "disabled"
    catalog_error_type = ""
    from . import directory_bridge
    from . import read_health

    directory_payload = None
    directory_error_type = ""
    try:
        directory_payload = directory_bridge.query_session_summaries(
            limit=normalized_limit,
            cursor=str(cursor or ""),
            q=str(q or "").strip(),
            agent_id=normalized_agent_id,
            session_kind=normalized_session_kind,
            state=normalized_state,
            sort=normalized_sort,
            agent_by_id=agent_by_id,
            agent_ids=team_agent_ids,
            session_ids=normalized_session_ids,
        )
    except Exception as exc:
        # A raising directory read used to vanish into the canonical fallback
        # with no signal; the warning and event fields below keep it visible.
        directory_payload = None
        directory_error_type = type(exc).__name__
        read_health.note_session_read_degraded(
            source="session query",
            error_type=directory_error_type,
        )
    if directory_payload is not None:
        page_items = list(directory_payload.get("items") or [])
        total = max(0, int(directory_payload.get("totalEstimate") or 0))
        payload = {
            "items": page_items,
            "nextCursor": str(directory_payload.get("nextCursor") or ""),
            "totalEstimate": total,
            "filters": filter_payload(0),
        }
        s._record_session_list_query_event(
            result_count=len(page_items),
            matched_count=total,
            total_count=total,
            limit=normalized_limit,
            cursor=0,
            elapsed_ms=s._elapsed_ms(started_at),
            has_query=bool(normalized_query),
            has_agent_filter=bool(normalized_agent_id),
            has_kind_filter=bool(normalized_session_kind),
            has_state_filter=bool(normalized_state),
            sort=normalized_sort,
            source="directory_store",
            directory_error_type=directory_error_type,
        )
        return payload
    if (
        catalog_mode == "read_preferred"
        and not normalized_session_ids
        and not agent_direct_hidden_from_index
        and not normalized_team_id
    ):
        # The catalog intentionally mirrors the indexed query contract without a
        # team scope; a team-scoped read stays on the canonical paths below so
        # the roster filter cannot be silently dropped.
        candidate_payload: dict[str, Any] | None = None
        try:
            from . import catalog_bridge

            candidate_read = catalog_bridge.read_session_query_catalog(
                request=query_request,
            )
            catalog_status = str(candidate_read.status or "degraded")
            catalog_error_type = str(candidate_read.error_type or "")
            if candidate_read.payload is not None:
                candidate_payload = dict(candidate_read.payload)
        except Exception as exc:
            catalog_status = "degraded"
            catalog_error_type = type(exc).__name__

        if candidate_payload is not None:
            page_items = list(candidate_payload.get("items") or [])
            try:
                total = max(0, int(candidate_payload.get("totalEstimate") or 0))
            except (TypeError, ValueError):
                total = 0
            start = min(normalized_cursor, total)
            payload = {
                "items": page_items,
                "nextCursor": str(candidate_payload.get("nextCursor") or ""),
                "totalEstimate": total,
                "filters": filter_payload(start),
            }
            s._record_session_list_query_event(
                result_count=len(page_items),
                matched_count=total,
                total_count=total,
                limit=normalized_limit,
                cursor=start,
                elapsed_ms=s._elapsed_ms(started_at),
                has_query=bool(normalized_query),
                has_agent_filter=bool(normalized_agent_id),
                has_kind_filter=bool(normalized_session_kind),
                has_state_filter=bool(normalized_state),
                sort=normalized_sort,
                source="catalog",
                directory_error_type=directory_error_type,
                catalog_status=catalog_status or "healthy",
            )
            s._record_session_catalog_read_event(
                source="catalog",
                catalog_status="healthy",
                error_type="",
                result_count=len(page_items),
                matched_count=total,
                total_count=total,
                limit=normalized_limit,
                cursor=start,
                has_query=bool(normalized_query),
                has_agent_filter=bool(normalized_agent_id),
                has_kind_filter=bool(normalized_session_kind),
                has_state_filter=bool(normalized_state),
                sort=normalized_sort,
                elapsed_ms=s._elapsed_ms(started_at),
            )
            return payload
    elif (
        catalog_mode == "read_preferred"
        and not normalized_session_ids
        and agent_direct_hidden_from_index
    ):
        # The catalog intentionally mirrors the user session index. A hidden
        # direct session remains canonical-only for its owning Agent query.
        catalog_status = "canonical_direct_session"

    sessions = s._get_cached_session_query_sessions(now=started_at)
    if sessions is None:
        # A cache miss remains a read-only legacy projection.
        sessions = s.list_sessions(repair_collisions=False)
    if isinstance(agent_direct_summary, dict) and not any(
        str(item.get("id") or "").strip() == str(agent_direct_summary.get("id") or "").strip()
        for item in sessions
    ):
        sessions = [*sessions, agent_direct_summary]

    requested_session_ids = set(normalized_session_ids)
    has_filters = bool(
        normalized_query
        or normalized_agent_id
        or normalized_session_kind
        or normalized_state
        or team_agent_ids
        or requested_session_ids
    )
    if not has_filters and normalized_sort == "updatedAt_desc":
        filtered = sessions
    else:
        filtered = [
            item
            for item in sessions
            if s._session_query_matches(
                item,
                query=normalized_query,
                agent_id=normalized_agent_id,
                session_kind=normalized_session_kind,
                state=normalized_state,
            )
            and (
                not requested_session_ids
                or str(item.get("id") or "").strip() in requested_session_ids
            )
            and (
                not team_agent_ids
                or str(item.get("agentId") or "").strip() in set(team_agent_ids)
            )
        ]
    if normalized_sort != "updatedAt_desc":
        filtered.sort(
            key=s._session_query_sort_key(normalized_sort),
            reverse=normalized_sort.endswith("_desc"),
        )

    total = len(filtered)
    start = min(normalized_cursor, total)
    end = min(start + normalized_limit, total)
    page_items = filtered[start:end]
    next_cursor = str(end) if end < total else ""
    s._record_session_list_query_event(
        result_count=len(page_items),
        matched_count=total,
        total_count=len(sessions),
        limit=normalized_limit,
        cursor=start,
        elapsed_ms=s._elapsed_ms(started_at),
        has_query=bool(normalized_query),
        has_agent_filter=bool(normalized_agent_id),
        has_kind_filter=bool(normalized_session_kind),
        has_state_filter=bool(normalized_state),
        sort=normalized_sort,
        source="canonical_projection",
        directory_error_type=directory_error_type,
        catalog_status=catalog_status,
    )
    payload = {
        "items": page_items,
        "nextCursor": next_cursor,
        "totalEstimate": total,
        "filters": filter_payload(start),
    }
    try:
        if catalog_mode == "shadow" and not normalized_session_ids:
            from . import catalog_bridge

            comparison = catalog_bridge.run_session_query_shadow(
                payload,
                request={**query_request, "cursor": str(start) if start > 0 else ""},
            )
            s._record_session_catalog_shadow_query_event(
                comparison=comparison,
                limit=normalized_limit,
                cursor=start,
                has_query=bool(normalized_query),
                has_agent_filter=bool(normalized_agent_id),
                has_kind_filter=bool(normalized_session_kind),
                has_state_filter=bool(normalized_state),
                sort=normalized_sort,
            )
        elif catalog_mode == "read_preferred":
            s._record_session_catalog_read_event(
                source="legacy",
                catalog_status=catalog_status,
                error_type=catalog_error_type,
                result_count=len(page_items),
                matched_count=total,
                total_count=len(sessions),
                limit=normalized_limit,
                cursor=start,
                has_query=bool(normalized_query),
                has_agent_filter=bool(normalized_agent_id),
                has_kind_filter=bool(normalized_session_kind),
                has_state_filter=bool(normalized_state),
                sort=normalized_sort,
                elapsed_ms=s._elapsed_ms(started_at),
            )
    except Exception:
        # Catalog observation failures must never change the canonical legacy response.
        pass
    return payload


def _session_has_openable_body(session_id: str) -> bool:
    """True when select/delete can open this id without inventing a ghost row.

    Runs without ``_CHAT_STATE_LOCK`` so a directory-only miss can 404 quickly
    instead of queuing behind an unrelated turn/delete.
    """
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return False
    if s._is_session_workspace_intentionally_deleted(normalized_session_id):
        return False
    if s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id) is not None:
        return True
    if s._session_workspace_has_recoverable_activity(normalized_session_id):
        return True
    if s._agent_for_direct_session(normalized_session_id):
        return True
    return False


def _retire_unopenable_directory_session(session_id: str, *, source: str) -> None:
    """Drop a directory row that can no longer be opened so the tab list matches."""
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return
    from . import directory_bridge

    directory_bridge.archive_directory_session_safe(normalized_session_id, wait=True)
    s._invalidate_session_list_cache()
    try:
        s.record_runtime_scene_event(
            "conversation",
            "chat_state",
            "conversation.directory_ghost_retired",
            level="info",
            outcome="retired",
            message="Retired an unopenable session from the directory index.",
            fields={
                "sessionId": normalized_session_id,
                "source": str(source or "").strip()[:64],
            },
            lifecycle=True,
        )
    except Exception:
        pass


def select_chat_session(session_id: str, *, lightweight: bool = False) -> dict:
    """Make an existing or AgentDirectory direct session the active chat session.

    ``lightweight=True`` returns a handoff detail from the conversation index
    without rebuilding a full windowed transcript (UI Prefer: respond-async).
    """
    s = _service()
    switch_started_at = time.perf_counter()
    timings: dict[str, int] = {}

    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        raise s.SessionNotFoundError("Session not found")
    if not s._session_has_openable_body(normalized_session_id):
        s._retire_unopenable_directory_session(
            normalized_session_id,
            source="s.select_chat_session",
        )
        raise s.SessionNotFoundError("Session not found")
    agent_lookup_started_at = time.perf_counter()
    s._sync_agent_directory_project_root()
    # Read the row once, then resolve only this session's identity closure: the
    # argument-less lookup deep-copies every Agent row on every switch. Declared
    # bound ids plus the direct-session owner cover both binding shapes, and an
    # empty closure still falls back to the full registry so an unbound legacy
    # row resolves exactly as before.
    initial_conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
    if initial_conversation is None:
        s._ensure_session_conversation_record(
            normalized_session_id,
            source="s.select_chat_session",
        )
        initial_conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
    bound_agent_ids = tuple(dict.fromkeys(
        str((initial_conversation or {}).get(key) or "").strip()
        for key in ("agent_id", "agentId")
        if str((initial_conversation or {}).get(key) or "").strip()
    ))
    agent_by_id = s._agent_lookup_for_conversations(
        session_id=normalized_session_id,
        agent_ids=bound_agent_ids,
    )
    if not agent_by_id and not bound_agent_ids:
        agent_by_id = s._agent_lookup_for_conversations()
    _accumulate_session_create_stage_ms(timings, "agentLookupMs", agent_lookup_started_at)
    missing_after_lock = False
    selected_conversation: dict[str, Any] | None = None
    metadata_changed = False
    read_only = False
    with _timed_session_select_state_lock(s, timings):
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        changed = False
        if conversation is None:
            missing_after_lock = True
        else:
            read_only = s._conversation_is_read_only(conversation)
            # Opening sealed history is a read. Do not repair, save or activate it.
            if not read_only:
                s._ensure_session_mutable(normalized_session_id, conversation=conversation)
                changed = s._ensure_conversation_workspace_metadata(conversation) or changed
                changed = s._ensure_conversation_agent_metadata(conversation, agent_by_id=agent_by_id) or changed
                previous_active_id = s.load_active_conversation_id(s.PROJECT_ROOT)
                need_activate = previous_active_id != normalized_session_id
                if changed or need_activate:
                    if changed:
                        conversation["updated_at"] = str(conversation.get("updated_at") or s._now_timestamp())
                    s.save_session_chat_state(
                        s.PROJECT_ROOT,
                        normalized_session_id,
                        conversation,
                        activate=need_activate,
                    )
            selected_conversation = dict(conversation)
            metadata_changed = changed
    if missing_after_lock or selected_conversation is None:
        s._retire_unopenable_directory_session(
            normalized_session_id,
            source="s.select_chat_session",
        )
        raise s.SessionNotFoundError("Session not found")
    from . import directory_bridge

    # Viewing a session is not session activity: the directory list must keep
    # ordering by last activity, so a select must not touch recency.
    if not read_only:
        directory_sync_started_at = time.perf_counter()
        directory_bridge.sync_conversation_record(selected_conversation, touch_recency=False)
        _accumulate_session_create_stage_ms(timings, "directorySyncMs", directory_sync_started_at)
    if metadata_changed:
        # Plain view switches keep the index signature stable; invalidating on
        # every select forced the next poll to rebuild the whole projection.
        s._invalidate_session_list_cache()
    if lightweight:
        normalized = s._normalize_conversation(
            selected_conversation,
            agent_by_id=agent_by_id,
            lightweight=True,
            load_message_preview=False,
        ) or selected_conversation
        detail = s._build_lightweight_session_detail(normalized)
        if isinstance(detail, dict):
            detail.setdefault("id", normalized_session_id)
            detail.setdefault("messages", [])
            detail["selectedLightweight"] = True
            _record_session_switch_timing(
                s,
                started_at=switch_started_at,
                timings=timings,
                session_id=normalized_session_id,
                surface="select_lightweight",
            )
            return detail
        raise s.SessionNotFoundError("Session not found")
    # Match the chat-switch window contract so /select does not rebuild a full
    # unwindowed transcript (historically the same cost as a heavy GET detail).
    projection_started_at = time.perf_counter()
    detail = s.get_session_detail(
        normalized_session_id,
        message_limit=s._SESSION_STREAM_DETAIL_MESSAGE_LIMIT,
        transcript_scope=s._SESSION_STREAM_DETAIL_TRANSCRIPT_SCOPE,
    )
    _accumulate_session_create_stage_ms(timings, "detailProjectionMs", projection_started_at)
    if detail is None:
        raise s.SessionNotFoundError("Session not found")
    _record_session_switch_timing(
        s,
        started_at=switch_started_at,
        timings=timings,
        session_id=normalized_session_id,
        surface="select_full",
    )
    return detail


def _normalize_forked_from_metadata(raw: Any) -> dict[str, str] | None:
    """Bound the session fork provenance record (no prompts, no free text)."""

    if not isinstance(raw, dict):
        return None
    normalized = {
        "sessionId": str(raw.get("sessionId") or "").strip()[:160],
        "nodeId": str(raw.get("nodeId") or "").strip()[:200],
        "scope": str(raw.get("scope") or "").strip()[:40],
        "forkedAt": str(raw.get("forkedAt") or "").strip()[:40],
    }
    if not normalized["sessionId"] or not normalized["nodeId"]:
        return None
    return normalized


def create_chat_session(
    *,
    title: str = "",
    title_source: str = "",
    agent_id: str = "",
    llm_bindings: dict[str, Any] | None = None,
    created_by: str = "user",
    conversation_index_kind: str = agent_directory_service.CONVERSATION_INDEX_KIND_USER_CHAT,
    experiment_binding: dict[str, Any] | None = None,
    session_metadata: dict[str, Any] | None = None,
    forked_from: dict[str, Any] | None = None,
    lightweight: bool = False,
    activate: bool = True,
    idempotency_key: str = "",
) -> dict:
    """Create a new empty chat session, active by default.

    ``lightweight=True`` (UI Prefer: respond-async) skips full detail projection and
    returns a handoff payload built from the just-created conversation so the chat
    shell can switch tabs without waiting on ledger/agent hydration.

    ``activate=False`` is the narrow managed-background seam. Such callers must
    use a hidden index kind, or bind an explicit Agent owner with the personal
    Agent kind; the current workbench conversation is preserved byte-for-byte.
    ``session_metadata`` is allowlisted and bounded so task pointers can be
    audited without storing prompts or arbitrary payloads.
    """
    s = _service()
    create_started_at = time.perf_counter()
    timings: dict[str, int] = {}
    normalize_started_at = time.perf_counter()

    lang = s.get_web_language()
    requested_agent_id = str(agent_id or "").strip()
    normalized_agent_id = requested_agent_id
    normalized_index_kind = str(conversation_index_kind or "").strip()
    inactive_personal_agent = (
        normalized_index_kind
        == agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
        and bool(requested_agent_id)
    )
    if not activate and (
        normalized_index_kind != agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN
        and not inactive_personal_agent
    ):
        raise s.SessionValidationError(
            "Non-activating sessions must use the hidden index kind or an "
            "explicit Agent-owned personal Agent kind."
        )
    raw_session_metadata = session_metadata if isinstance(session_metadata, dict) else {}
    normalized_session_metadata = {
        key: str(raw_session_metadata.get(key) or "").strip()[:240]
        for key in (
            "source",
            "externalTaskId",
            "effectivePermissionProfile",
            "runtimeRevision",
            "hostType",
            "mcpClientName",
            "mcpClientVersion",
        )
        if str(raw_session_metadata.get(key) or "").strip()
    }
    normalized_llm_bindings = s._normalize_session_agent_llm_bindings(llm_bindings)
    raw_experiment_binding = experiment_binding if isinstance(experiment_binding, dict) else {}
    try:
        experiment_attempt = max(1, int(raw_experiment_binding.get("attempt") or 1))
    except (TypeError, ValueError):
        experiment_attempt = 1
    normalized_experiment_binding = {
        "teamId": str(raw_experiment_binding.get("teamId") or "").strip()[:160],
        "researchProjectId": str(raw_experiment_binding.get("researchProjectId") or "").strip()[:160],
        "experimentName": str(raw_experiment_binding.get("experimentName") or "").strip()[:160],
        "agentId": str(raw_experiment_binding.get("agentId") or "").strip()[:160],
        "roleKey": str(raw_experiment_binding.get("roleKey") or "").strip()[:80],
        "roleLabel": str(raw_experiment_binding.get("roleLabel") or "").strip()[:80],
        "attempt": experiment_attempt,
        "retryOfSessionId": str(raw_experiment_binding.get("retryOfSessionId") or "").strip()[:160],
        "createdFromTaskId": str(raw_experiment_binding.get("createdFromTaskId") or "").strip()[:160],
        "createdAt": str(raw_experiment_binding.get("createdAt") or "").strip()[:120],
    } if raw_experiment_binding else {}
    if normalized_experiment_binding:
        workflow_run_id = str(raw_experiment_binding.get("workflowRunId") or "").strip()[:160]
        workflow_node_id = str(raw_experiment_binding.get("workflowNodeId") or "").strip()[:80]
        if bool(workflow_run_id) != bool(workflow_node_id):
            raise s.SessionValidationError(
                "Experiment binding workflow scope requires both workflowRunId and workflowNodeId."
            )
        if workflow_run_id and workflow_node_id:
            normalized_experiment_binding["workflowRunId"] = workflow_run_id
            normalized_experiment_binding["workflowNodeId"] = workflow_node_id
        selection_id = str(raw_experiment_binding.get("selectionId") or "").strip()[:160]
        candidate_id = str(raw_experiment_binding.get("candidateId") or "").strip()[:160]
        if bool(selection_id) != bool(candidate_id):
            raise s.SessionValidationError(
                "Experiment binding candidate scope requires both selectionId and candidateId."
            )
        if selection_id and candidate_id:
            normalized_experiment_binding["selectionId"] = selection_id
            normalized_experiment_binding["candidateId"] = candidate_id
        raw_scope = raw_experiment_binding.get("scope")
        if isinstance(raw_scope, dict):
            scope = {
                key: raw_scope[key]
                for key in (
                    "version",
                    "kind",
                    "teamId",
                    "researchProjectId",
                    "agentId",
                    "workflowRunId",
                    "workflowNodeId",
                    "selectionId",
                    "candidateId",
                )
                if key in raw_scope and key != "attempt"
            }
            if scope:
                normalized_experiment_binding["scope"] = scope
        from .discussion_scope_binding import (
            DiscussionScopeBindingError,
            normalize_discussion_scope_binding,
        )

        try:
            normalized_experiment_binding.update(
                normalize_discussion_scope_binding(
                    raw_experiment_binding,
                    team_id=normalized_experiment_binding["teamId"],
                    research_project_id=normalized_experiment_binding["researchProjectId"],
                    workflow_run_id=workflow_run_id,
                    workflow_node_id=workflow_node_id,
                    selection_id=selection_id,
                    candidate_id=candidate_id,
                )
            )
        except DiscussionScopeBindingError as exc:
            raise s.SessionValidationError(str(exc)) from exc
    binding_agent_id = str(normalized_experiment_binding.get("agentId") or "").strip()
    if binding_agent_id and binding_agent_id != requested_agent_id:
        raise s.SessionValidationError("Experiment binding Agent id does not match the bound Agent.")
    explicit_title = s.trim_lines(title or "", max_lines=1).strip()
    # A new session always starts from one placeholder label; the first user
    # turn generates the real title (see session/title_generation.py). The
    # bound Agent name stays session metadata, never the session title.
    fallback_title = s.text_for(lang, zh="新会话", en="New session")
    normalized_title = explicit_title or fallback_title
    declared_title_source = str(title_source or "").strip().lower()
    if declared_title_source not in {"placeholder", "auto", "manual"}:
        declared_title_source = "manual" if explicit_title else "placeholder"

    normalized_idempotency_key = _normalize_session_create_idempotency_key(idempotency_key)
    idempotency_enabled = bool(normalized_idempotency_key)
    idempotency_key_hash = (
        hashlib.sha256(normalized_idempotency_key.encode("utf-8")).hexdigest()
        if idempotency_enabled
        else ""
    )
    request_digest = _session_create_request_digest(
        agent_id=requested_agent_id,
        title=explicit_title,
    )
    idempotency_path = (
        _session_create_idempotency_path(Path(s.PROJECT_ROOT), idempotency_key_hash)
        if idempotency_enabled
        else None
    )
    _accumulate_session_create_stage_ms(timings, "requestNormalizationMs", normalize_started_at)

    reserved_session_id = ""
    reserved_agent_id = ""
    replay_conversation: dict[str, Any] | None = None
    replay_needs_directory_sync = False
    if idempotency_path is not None:
        lookup_started_at = time.perf_counter()
        try:
            with _timed_session_create_state_lock(s, timings):
                idempotency_record = _read_session_create_idempotency_record(idempotency_path)
                if idempotency_record is not None:
                    if idempotency_record["requestDigest"] != request_digest:
                        raise s.SessionIdempotencyConflictError(
                            "Idempotency-Key is already bound to another session creation request."
                        )
                    reserved_session_id = str(idempotency_record["sessionId"])
                    reserved_agent_id = str(idempotency_record.get("agentId") or "")
                    replay_conversation = s.load_session_chat_state(s.PROJECT_ROOT, reserved_session_id)
                    if s._is_session_workspace_intentionally_deleted(reserved_session_id):
                        if idempotency_record["state"] == "pending":
                            _commit_session_create_idempotency_record(
                                idempotency_path,
                                session_id=reserved_session_id,
                                agent_id=reserved_agent_id,
                                request_digest=request_digest,
                                timings=timings,
                            )
                        raise s.SessionIdempotencyReplayGoneError(
                            "The session previously created for this Idempotency-Key no longer exists."
                        )
                    if replay_conversation is None and idempotency_record["state"] == "committed":
                        raise s.SessionIdempotencyReplayGoneError(
                            "The session previously created for this Idempotency-Key no longer exists."
                        )
                    replay_needs_directory_sync = bool(
                        replay_conversation is not None
                        and idempotency_record["state"] == "pending"
                    )
        finally:
            _accumulate_session_create_stage_ms(timings, "idempotencyLookupMs", lookup_started_at)

        if replay_conversation is not None:
            replay_agent_id = str(
                replay_conversation.get("agent_id")
                or replay_conversation.get("agentId")
                or reserved_agent_id
            ).strip()
            if replay_needs_directory_sync:
                _sync_session_create_directory_state(s, replay_conversation, timings)
                with _timed_session_create_state_lock(s, timings):
                    replay_conversation = s.load_session_chat_state(
                        s.PROJECT_ROOT,
                        reserved_session_id,
                    )
                    replay_was_deleted = (
                        replay_conversation is None
                        or s._is_session_workspace_intentionally_deleted(reserved_session_id)
                    )
                if replay_was_deleted:
                    from . import directory_bridge

                    directory_bridge.archive_directory_session_safe(
                        reserved_session_id,
                        wait=True,
                    )
                    cache_invalidate_started_at = time.perf_counter()
                    s._invalidate_session_list_cache()
                    _accumulate_session_create_stage_ms(
                        timings,
                        "listCacheInvalidateMs",
                        cache_invalidate_started_at,
                    )
                    _commit_session_create_idempotency_record(
                        idempotency_path,
                        session_id=reserved_session_id,
                        agent_id=replay_agent_id,
                        request_digest=request_digest,
                        timings=timings,
                    )
                    raise s.SessionIdempotencyReplayGoneError(
                        "The session previously created for this Idempotency-Key no longer exists."
                    )
                replay_agent_id = str(
                    replay_conversation.get("agent_id")
                    or replay_conversation.get("agentId")
                    or replay_agent_id
                ).strip()
                _commit_session_create_idempotency_record(
                    idempotency_path,
                    session_id=reserved_session_id,
                    agent_id=replay_agent_id,
                    request_digest=request_digest,
                    timings=timings,
                )
            replay_started_at = time.perf_counter()
            try:
                response = _session_create_response(
                    s,
                    replay_conversation,
                    session_id=reserved_session_id,
                    agent_id=replay_agent_id,
                    title=str(replay_conversation.get("title") or normalized_title).strip(),
                    lightweight=lightweight,
                )
            finally:
                _accumulate_session_create_stage_ms(timings, "responseProjectionMs", replay_started_at)
            _record_session_create_timing(
                s,
                started_at=create_started_at,
                timings=timings,
                session_id=reserved_session_id,
                lightweight=lightweight,
                idempotency_enabled=True,
                idempotency_replay=True,
            )
            return response

    agent_lookup_started_at = time.perf_counter()
    bound_agent: dict[str, Any] | None = None
    if requested_agent_id:
        s._sync_agent_directory_project_root()
        bound_agent = s.get_agent(requested_agent_id, include_archived=False)
        if not bound_agent:
            raise s.SessionValidationError(s._session_agent_unavailable_message("missing_agent", lang=lang))
    _accumulate_session_create_stage_ms(timings, "agentLookupMs", agent_lookup_started_at)

    session_id = ""
    created_conversation: dict[str, Any] = {}
    idempotency_replay = False
    idempotency_directory_sync_required = False
    with _timed_session_create_state_lock(
        s,
        timings,
        serialize_agent_lifecycle=idempotency_path is not None,
    ):
        idempotency_record = (
            _read_session_create_idempotency_record(idempotency_path)
            if idempotency_path is not None
            else None
        )
        if idempotency_record is not None:
            if idempotency_record["requestDigest"] != request_digest:
                raise s.SessionIdempotencyConflictError(
                    "Idempotency-Key is already bound to another session creation request."
                )
            session_id = str(idempotency_record["sessionId"])
            reserved_agent_id = str(idempotency_record.get("agentId") or reserved_agent_id or "")
            existing_conversation = s.load_session_chat_state(s.PROJECT_ROOT, session_id)
            if existing_conversation is not None:
                if idempotency_record["state"] == "pending":
                    idempotency_directory_sync_required = True
                created_conversation = dict(existing_conversation)
                idempotency_replay = True
            elif (
                idempotency_record["state"] == "committed"
                or s._is_session_workspace_intentionally_deleted(session_id)
            ):
                if idempotency_record["state"] == "pending":
                    _commit_session_create_idempotency_record(
                        idempotency_path,
                        session_id=session_id,
                        agent_id=reserved_agent_id,
                        request_digest=request_digest,
                        timings=timings,
                    )
                raise s.SessionIdempotencyReplayGoneError(
                    "The session previously created for this Idempotency-Key no longer exists."
                )
        else:
            existing_ids = set(s.list_session_runtime_ids(s.PROJECT_ROOT))
            session_id = s._new_conversation_id(existing_ids)
            if idempotency_path is not None:
                store_write_started_at = time.perf_counter()
                _write_session_create_idempotency_record(
                    idempotency_path,
                    session_id=session_id,
                    request_digest=request_digest,
                    state="pending",
                )
                _accumulate_session_create_stage_ms(timings, "idempotencyStoreWriteMs", store_write_started_at)

        if not idempotency_replay:
            idempotency_directory_sync_required = idempotency_path is not None
            now = s._now_timestamp()
            conversation = s._make_empty_conversation(
                session_id,
                title=normalized_title,
                timestamp=now,
                conversation_index_kind=conversation_index_kind,
                # An Agent display-name fallback is still a create placeholder: the
                # first user turn may replace it with a generated title.
                title_source=declared_title_source,
            )
            if normalized_session_metadata:
                conversation["metadata"] = normalized_session_metadata
            normalized_forked_from = _normalize_forked_from_metadata(forked_from)
            if normalized_forked_from:
                conversation["forkedFrom"] = normalized_forked_from
            if bound_agent is not None:
                conversation.update(
                    {
                        "agent_id": normalized_agent_id,
                        "agentId": normalized_agent_id,
                        "session_role": "workspace",
                        "sessionRole": "workspace",
                    }
                )
                if normalized_experiment_binding:
                    conversation["experiment_binding"] = normalized_experiment_binding
                    conversation["experimentBinding"] = normalized_experiment_binding
            s._ensure_conversation_workspace_metadata(conversation)
            if bound_agent is None:
                s._sync_agent_directory_project_root()
                agent_started_at = time.perf_counter()
                agent = None
                if idempotency_path is not None and reserved_agent_id:
                    reserved_agent = s.get_agent(reserved_agent_id, include_archived=False)
                    reserved_direct_session_id = str(
                        (reserved_agent or {}).get("directSessionId") or ""
                    ).strip()
                    if reserved_agent is not None and reserved_direct_session_id == session_id:
                        agent = reserved_agent
                    else:
                        # A pending receipt must never pull an Agent away from a
                        # different session. Re-resolve by this reserved session
                        # id (creating a replacement Agent if necessary) while the
                        # shared Agent lifecycle lock is held.
                        reserved_agent_id = ""
                if agent is None:
                    agent = s.ensure_agent_for_session(
                        session_id,
                        display_name=normalized_title if not s._is_default_empty_session_title(normalized_title) else "",
                        llm_bindings=normalized_llm_bindings,
                        session_workspace_path=str(
                            conversation.get("workspace_path") or s._session_workspace_relative_path(session_id)
                        ),
                        created_by=created_by,
                        conversation_index_kind=conversation_index_kind,
                        project_root=_agent_directory_startup_project_root(),
                    )
                normalized_agent_id = str(agent.get("agentId") or "").strip()
                if idempotency_path is not None and normalized_agent_id:
                    store_write_started_at = time.perf_counter()
                    _write_session_create_idempotency_record(
                        idempotency_path,
                        session_id=session_id,
                        agent_id=normalized_agent_id,
                        request_digest=request_digest,
                        state="pending",
                    )
                    _accumulate_session_create_stage_ms(timings, "idempotencyStoreWriteMs", store_write_started_at)
                _accumulate_session_create_stage_ms(timings, "agentInitializationMs", agent_started_at)
                if normalized_agent_id:
                    conversation["agent_id"] = normalized_agent_id
                    conversation["agentId"] = normalized_agent_id
                    conversation["session_role"] = "primary"
                    conversation["sessionRole"] = "primary"
            save_started_at = time.perf_counter()
            s.save_session_chat_state(
                s.PROJECT_ROOT,
                session_id,
                conversation,
                activate=activate,
            )
            _accumulate_session_create_stage_ms(timings, "sessionPersistMs", save_started_at)
            created_conversation = dict(conversation)
        else:
            normalized_agent_id = str(
                created_conversation.get("agent_id")
                or created_conversation.get("agentId")
                or ""
            ).strip()
    if not idempotency_replay or idempotency_directory_sync_required:
        _sync_session_create_directory_state(s, created_conversation, timings)
    if idempotency_directory_sync_required and idempotency_path is not None:
        _commit_session_create_idempotency_record(
            idempotency_path,
            session_id=session_id,
            agent_id=normalized_agent_id or reserved_agent_id,
            request_digest=request_digest,
            timings=timings,
        )

    # Prompt snapshot warm must not block create latency.
    if normalized_agent_id and not idempotency_replay:
        prompt_warm_started_at = time.perf_counter()
        warm_agent_snapshot = bound_agent if isinstance(bound_agent, dict) else None
        warm_agent_id = normalized_agent_id
        warm_session_id = session_id

        def _warm_prompt_snapshot() -> None:
            try:
                agent_payload = warm_agent_snapshot or s.get_agent(warm_agent_id, include_archived=False)
                if isinstance(agent_payload, dict):
                    s._ensure_session_agent_prompt_snapshot(warm_session_id, agent_payload)
            except Exception:
                pass

        try:
            threading.Thread(
                target=_warm_prompt_snapshot,
                name=f"session-create-prompt-warm-{session_id[-8:]}",
                daemon=True,
            ).start()
        except Exception:
            _warm_prompt_snapshot()
        _accumulate_session_create_stage_ms(timings, "promptSnapshotDispatchMs", prompt_warm_started_at)

    if not idempotency_replay:
        try:
            s.record_runtime_scene_event(
                "conversation",
                "session_lifecycle",
                "conversation.session.created",
                level="info",
                outcome="succeeded",
                message="Chat session created.",
                fields={
                    "sessionId": session_id,
                    "agentId": normalized_agent_id,
                    "sessionRole": "workspace" if bound_agent is not None else "primary",
                    "createdAgent": bound_agent is None,
                    "lightweight": bool(lightweight),
                    "stageDurationsMs": dict(timings),
                },
                lifecycle=True,
            )
        except Exception:
            pass

    projection_started_at = time.perf_counter()
    response = _session_create_response(
        s,
        created_conversation,
        session_id=session_id,
        agent_id=normalized_agent_id,
        title=normalized_title,
        lightweight=lightweight,
    )
    _accumulate_session_create_stage_ms(timings, "responseProjectionMs", projection_started_at)
    _record_session_create_timing(
        s,
        started_at=create_started_at,
        timings=timings,
        session_id=session_id,
        lightweight=lightweight,
        idempotency_enabled=idempotency_enabled,
        idempotency_replay=idempotency_replay,
    )
    return response



def ensure_agent_direct_session(
    *,
    agent_id: str,
    title: str = "",
    created_by: str = "agent_direct_session_repair",
    conversation_index_kind: str = agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT,
) -> dict[str, Any]:
    """Ensure an existing Agent has an ordinary direct chat session."""
    s = _service()

    normalized_agent_id = str(agent_id or "").strip()
    if not normalized_agent_id:
        raise s.SessionValidationError(s.text_for(s.get_web_language(), zh="缺少 Agent 绑定。", en="Agent binding is missing."))
    agent = s.get_agent(normalized_agent_id, include_archived=False)
    if not agent:
        raise s.SessionValidationError(s._session_agent_unavailable_message("missing_agent", lang=s.get_web_language()))
    current_session_id = str(agent.get("directSessionId") or "").strip()
    if current_session_id and not s._is_session_workspace_intentionally_deleted(current_session_id):
        return {
            "id": current_session_id,
            "agentId": normalized_agent_id,
            "title": str(title or agent.get("displayName") or "").strip(),
        }
    lang = s.get_web_language()
    explicit_title = s.trim_lines(title or "", max_lines=1).strip()
    with s._CHAT_STATE_LOCK:
        existing_ids = set(s.list_session_runtime_ids(s.PROJECT_ROOT))
        now = s._now_timestamp()
        session_id = s._new_conversation_id(existing_ids)
        display_title = (
            explicit_title
            or str(agent.get("displayName") or "").strip()
            or s.text_for(lang, zh="Agent 私聊", en="Agent chat")
        )
        conversation = s._make_empty_conversation(
            session_id,
            title=display_title,
            timestamp=now,
            conversation_index_kind=conversation_index_kind,
            # Repair/auto-created direct sessions start from the Agent display
            # name as a placeholder, so first-turn generation still runs.
            title_source="placeholder",
        )
        conversation["created_by"] = str(created_by or "agent_direct_session_repair").strip() or "agent_direct_session_repair"
        conversation["createdBy"] = conversation["created_by"]
        s._ensure_conversation_workspace_metadata(conversation)
        s._bind_conversation_to_agent_instance(
            conversation,
            agent,
            session_id=session_id,
            source="s.ensure_agent_direct_session",
            conversation_index_kind=conversation_index_kind,
        )
        s.save_session_chat_state(s.PROJECT_ROOT, session_id, conversation)
    from . import directory_bridge

    directory_bridge.sync_conversation_record(conversation)
    s._invalidate_session_list_cache()
    return {
        "id": session_id,
        "agentId": normalized_agent_id,
        "title": display_title,
    }


def _bind_conversation_to_agent_instance(
    conversation: dict[str, Any],
    agent: dict[str, Any],
    *,
    session_id: str,
    source: str,
    conversation_index_kind: str = "",
) -> None:
    s = _service()
    agent_id = str(agent.get("agentId") or "").strip()
    if not agent_id:
        return
    s._release_other_direct_session_agents(session_id, keep_agent_id=agent_id)
    conversation["agent_id"] = agent_id
    conversation["agentId"] = agent_id
    s._repair_conversation_agent_legacy_model_fields(
        conversation,
        conversation_id=session_id,
        agent_id=agent_id,
        agent=agent,
    )
    try:
        if str(agent.get("directSessionId") or "").strip() != str(session_id or "").strip():
            s.update_agent_instance(agent_id, status="active", metadata={"previousDirectSessionId": str(agent.get("directSessionId") or "").strip()})
            s.agent_directory_service.ensure_agent_for_session(
                session_id,
                display_name=str(agent.get("displayName") or conversation.get("title") or s.DEFAULT_CHAT_CONVERSATION_TITLE),
                llm_bindings=agent.get("llmBindings") if isinstance(agent.get("llmBindings"), dict) else None,
                primary_mode=str(agent.get("primaryMode") or "chat"),
                role_key=str(agent.get("roleKey") or ""),
                prompt_template_id=str(agent.get("promptTemplateId") or ""),
                existing_agent_id=agent_id,
                session_workspace_path=str(conversation.get("workspace_path") or conversation.get("workspacePath") or s._session_workspace_relative_path(session_id)),
                created_by="session_agent_binding",
                conversation_index_kind=conversation_index_kind,
                project_root=_agent_directory_startup_project_root(),
            )
    except s.AgentNotFoundError:
        raise s.SessionValidationError(f"Session Agent not found: {agent_id}") from None
    s._record_session_agent_binding_updated_event(
        session_id,
        agent_id=agent_id,
        source=source,
        prompt_template_id=str(agent.get("promptTemplateId") or "").strip(),
        role_key=str(agent.get("roleKey") or "").strip(),
    )


def _direct_session_collision_repair_fingerprint() -> tuple[Any, ...]:
    """Fingerprint the collision repair's only detection input: the registry.

    Duplicate direct-session groups are fully determined by the persisted
    agent registry (each agent's ``directSessionId``); conversation-store/WAL
    and inbox-file churn during active streaming cannot change the scan
    outcome. Keying the repair memo on the volatile list signature forced a
    full ``_CHAT_STATE_LOCK`` chat-state reload per streaming disk write. The
    memo stays eventual-correct because any ``directSessionId`` write rewrites
    ``agents.json`` (new stat) and mutation paths reset the memo through
    ``_invalidate_session_list_cache``.
    """

    s = _service()
    project_root = getattr(s, "PROJECT_ROOT", None)
    root_key = str(Path(project_root).resolve()) if project_root else ""
    return (root_key, agent_directory_service._registry_state_signature())


def _repair_agent_direct_session_collisions() -> bool:
    s = _service()
    s._sync_agent_directory_project_root()
    fingerprint = _direct_session_collision_repair_fingerprint()
    with s._DIRECT_SESSION_COLLISION_REPAIR_LOCK:
        if s._DIRECT_SESSION_COLLISION_REPAIR_SIGNATURE == fingerprint:
            return False
    with s._CHAT_STATE_LOCK:
        payload = s.load_chat_state(s.PROJECT_ROOT)
        conversations = payload.get("conversations")
        if not isinstance(conversations, list):
            conversations = []
            payload["conversations"] = conversations
        state = s.agent_directory_service.load_state()
        raw_agents = list(state.get("agents") or []) if isinstance(state.get("agents"), list) else []
        agents = [item for item in raw_agents if isinstance(item, dict)]
        session_to_agents: dict[str, list[dict[str, Any]]] = {}
        for agent in agents:
            if str(agent.get("status") or "active").strip().lower() == "archived":
                continue
            session_id = str(agent.get("directSessionId") or "").strip()
            agent_id = str(agent.get("agentId") or "").strip()
            if not session_id or not agent_id:
                continue
            session_to_agents.setdefault(session_id, []).append(agent)
        duplicate_groups = {
            session_id: items
            for session_id, items in session_to_agents.items()
            if len(items) > 1
        }
        if not duplicate_groups:
            with s._DIRECT_SESSION_COLLISION_REPAIR_LOCK:
                s._DIRECT_SESSION_COLLISION_REPAIR_SIGNATURE = fingerprint
            return False

        existing_session_ids = {
            str(item.get("conversation_id") or "").strip()
            for item in conversations
            if isinstance(item, dict) and str(item.get("conversation_id") or "").strip()
        }
        existing_session_ids.update(
            str(agent.get("directSessionId") or "").strip()
            for agent in agents
            if str(agent.get("directSessionId") or "").strip()
        )
        conversations_by_id = {
            str(item.get("conversation_id") or "").strip(): item
            for item in conversations
            if isinstance(item, dict) and str(item.get("conversation_id") or "").strip()
        }
        now = s._now_timestamp()
        repaired: list[dict[str, str]] = []
        preserved_session_ids: set[str] = set()
        synced_rows: list[dict[str, Any]] = []
        for session_id, colliding_agents in sorted(duplicate_groups.items()):
            owner = s._select_direct_session_collision_owner(
                session_id,
                colliding_agents,
                conversations_by_id.get(session_id),
            )
            owner_id = str(owner.get("agentId") or "").strip()
            preserved_session_ids.add(session_id)
            conversation = conversations_by_id.get(session_id)
            if conversation is not None and owner_id:
                if conversation.get("agent_id") != owner_id:
                    conversation["agent_id"] = owner_id
                if conversation.get("agentId") != owner_id:
                    conversation["agentId"] = owner_id
            for agent in sorted(colliding_agents, key=s._agent_direct_session_collision_repair_sort_key):
                agent_id = str(agent.get("agentId") or "").strip()
                if not agent_id or agent_id == owner_id:
                    continue
                replacement_session_id = s._new_conversation_id(existing_session_ids)
                existing_session_ids.add(replacement_session_id)
                previous_metadata = dict(agent.get("metadata") or {})
                metadata = dict(previous_metadata)
                metadata["previousDirectSessionId"] = session_id
                metadata["directSessionCollisionRepairedAt"] = now
                agent["metadata"] = metadata
                agent["directSessionId"] = replacement_session_id
                agent["updatedAt"] = now
                conversation = s._agent_directory_conversation_record(agent, session_id=replacement_session_id)
                conversations.append(conversation)
                conversations_by_id[replacement_session_id] = conversation
                repaired.append(
                    {
                        "agentId": agent_id,
                        "agentCode": str(agent.get("agentCode") or "").strip(),
                        "previousSessionId": session_id,
                        "replacementSessionId": replacement_session_id,
                    }
                )
                synced_rows.append(dict(conversation))
        if not repaired:
            return False
        dirty_rows = list(synced_rows)
        owner_rows = [
            conversations_by_id[session_id]
            for session_id in preserved_session_ids
            if isinstance(conversations_by_id.get(session_id), dict)
        ]
        dirty_rows.extend(owner_rows)
        activate_id = ""
        current_active = str(payload.get("active_conversation_id") or "").strip()
        if current_active not in existing_session_ids:
            activate_id = str(conversations[0].get("conversation_id") or "").strip() if conversations else ""
        state["agents"] = raw_agents
        s.agent_directory_service.save_state(state)
        s._persist_dirty_session_runtime_rows(dirty_rows, activate_session_id=activate_id)
        collision_snapshots = list(synced_rows)
    from . import directory_bridge

    directory_bridge.sync_conversation_records(collision_snapshots)
    s._invalidate_session_list_cache()
    with s._DIRECT_SESSION_COLLISION_REPAIR_LOCK:
        s._DIRECT_SESSION_COLLISION_REPAIR_SIGNATURE = _direct_session_collision_repair_fingerprint()
    s._record_agent_direct_session_collision_repaired_event(
        preserved_session_ids=sorted(preserved_session_ids),
        repaired=repaired,
    )
    return True


def _select_direct_session_collision_owner(
    session_id: str,
    agents: list[dict[str, Any]],
    conversation: dict[str, Any] | None,
) -> dict[str, Any]:
    s = _service()
    for agent in agents:
        if (
            str(agent.get("agentId") or "").strip() == s.agent_directory_service.KNOWLEDGE_STEWARD_AGENT_ID
            and str(session_id or "").strip() == s.agent_directory_service.KNOWLEDGE_STEWARD_DIRECT_SESSION_ID
        ):
            return agent
        if (
            str(agent.get("agentId") or "").strip() == s.agent_directory_service.CODE_DELIVERY_AUDIT_AGENT_ID
            and str(session_id or "").strip() == s.agent_directory_service.CODE_DELIVERY_AUDIT_DIRECT_SESSION_ID
        ):
            return agent
    protected_agents = [agent for agent in agents if s._agent_direct_session_collision_owner_protected(agent)]
    if protected_agents:
        return sorted(protected_agents, key=s._agent_direct_session_collision_owner_sort_key)[0]
    bound_agent_id = str((conversation or {}).get("agent_id") or (conversation or {}).get("agentId") or "").strip()
    if bound_agent_id:
        for agent in agents:
            if str(agent.get("agentId") or "").strip() == bound_agent_id:
                return agent
    direct_match = [
        agent
        for agent in agents
        if str(agent.get("directSessionId") or "").strip() == str(session_id or "").strip()
    ]
    candidates = direct_match or list(agents)
    return sorted(candidates, key=s._agent_direct_session_collision_owner_sort_key)[0]


def _agent_direct_session_collision_owner_protected(agent: dict[str, Any]) -> bool:
    s = _service()
    metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
    system_role = str(metadata.get("systemRole") or metadata.get("researchOrgRole") or "").strip()
    return bool(metadata.get("protected")) or system_role in {
        "ceo",
        "organization_advisor",
        s.agent_directory_service.KNOWLEDGE_STEWARD_ROLE_KEY,
        s.agent_directory_service.CODE_DELIVERY_AUDIT_ROLE_KEY,
    }


def _agent_directory_stub_hidden_from_user_index(
    agent: dict[str, Any],
    hidden_team_member_agent_ids: set[str],
) -> bool:
    """Hide non-user Agent conversation stubs from the ordinary chat index."""
    s = _service()

    classification = s.agent_directory_service.agent_conversation_index_classification(
        agent,
        hidden_team_member_agent_ids=hidden_team_member_agent_ids,
    )
    kind = str(classification.get("kind") or "").strip()
    if kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN:
        return True
    agent_id = str(agent.get("agentId") or "").strip()
    if agent_id and agent_id in hidden_team_member_agent_ids:
        visibility = s.agent_directory_service.agent_conversation_index_visibility(
            agent,
            hidden_team_member_agent_ids=hidden_team_member_agent_ids,
        )
        return visibility == s.agent_directory_service.CONVERSATION_INDEX_VISIBILITY_TEAM_PRIVATE
    return False


def _compute_agent_directory_stub_hidden_team_member_ids() -> set[str]:
    """Unmemoized hidden-team-member id computation (the ordinary read path)."""

    s = _service()
    try:
        from .. import team_service

        payload = team_service.list_teams_compact(include_archived=False)
    except Exception:
        return set()
    hidden_agent_ids: set[str] = set()
    for team in list((payload or {}).get("teams") or []):
        if not isinstance(team, dict):
            continue
        source = str(team.get("teamSource") or "").strip()
        kind = str(team.get("teamKind") or "").strip()
        if (
            source not in s._AGENT_DIRECTORY_STUB_HIDDEN_TEAM_SOURCES
            and kind not in s._AGENT_DIRECTORY_STUB_HIDDEN_TEAM_KINDS
        ):
            continue
        for member in list(team.get("members") or []):
            if not isinstance(member, dict):
                continue
            agent_id = str(member.get("agentId") or "").strip()
            if agent_id:
                hidden_agent_ids.add(agent_id)
    return hidden_agent_ids


def _agent_directory_stub_hidden_team_member_ids() -> set[str]:
    """Hidden team-member agent ids, memoized per backing-file stat signature.

    Stored and returned as copies so callers cannot pollute the memoized set
    in place; a changed signature (any team/room state rewrite) recomputes.
    """

    try:
        signature = _agent_directory_stub_hidden_team_member_ids_signature()
    except Exception:
        # Fail open: an unusable signature just recomputes and caches nothing.
        signature = None
    if signature is not None:
        with _AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE_LOCK:
            cached = _AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE.get(signature)
            if cached is not None:
                return set(cached)
    hidden_agent_ids = _compute_agent_directory_stub_hidden_team_member_ids()
    if signature is not None:
        with _AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE_LOCK:
            _AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE[signature] = frozenset(
                hidden_agent_ids
            )
            while (
                len(_AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE)
                > _AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE_MAX_ENTRIES
            ):
                oldest_key = next(iter(_AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE))
                _AGENT_DIRECTORY_STUB_HIDDEN_TEAM_MEMBER_IDS_CACHE.pop(oldest_key, None)
    return hidden_agent_ids


def _ensure_agent_directory_conversation_materialized(
    session_id: str,
    *,
    source: str,
    activate: bool = False,
    sync_wait: bool = True,
) -> bool:
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return False
    from . import directory_runtime

    if directory_runtime.is_legacy_discard_in_progress():
        return False
    with s._CHAT_STATE_LOCK:
        if s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id) is not None:
            return False
        payload = {"conversations": []}
        changed = s._materialize_agent_directory_conversation_locked(
            payload,
            normalized_session_id,
            source=source,
            activate=activate,
        )
        snapshot = None
        if changed:
            materialized = s._find_conversation_entry(payload, normalized_session_id)
            if isinstance(materialized, dict):
                snapshot = dict(materialized)
                s.save_session_chat_state(
                    s.PROJECT_ROOT,
                    normalized_session_id,
                    snapshot,
                    activate=activate,
                )
    if snapshot is not None:
        from . import directory_bridge

        directory_bridge.sync_conversation_record(snapshot, wait=sync_wait)
        s._invalidate_session_list_cache()
    return changed


def _ensure_session_conversation_record(
    session_id: str,
    *,
    source: str,
    sync_wait: bool = True,
    touch_recency: bool = True,
) -> bool:
    """Ensure chat_state has a conversation row for this session.

    Used by mutations (e.g. reasoning effort) that only write chat_state, while
    list/detail can surface agent-directory or workspace-backed sessions that
    were never (or no longer) indexed in chat_state.

    ``sync_wait=False`` keeps read-path callers (GET llm-options) from blocking
    on the directory SQLite upsert: the write is still enqueued (eventually
    consistent) instead of joining the writer queue before the response.

    ``touch_recency=False`` is for pure read callers: re-syncing an existing
    row must not refresh ``recency_at_ms``, or a bare GET (e.g. the financial
    team's model-readiness probe) would reorder the user's session list
    without any real user interaction.
    """
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return False
    from . import directory_runtime

    if directory_runtime.is_legacy_discard_in_progress():
        return False
    if not s._session_has_openable_body(normalized_session_id):
        s._retire_unopenable_directory_session(
            normalized_session_id,
            source=source,
        )
        return False
    s._ensure_agent_directory_conversation_materialized(
        normalized_session_id,
        source=source,
        sync_wait=sync_wait,
    )
    with s._CHAT_STATE_LOCK:
        entry = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if entry is None:
            payload = {"conversations": []}
            recovered = s._recover_missing_conversation_from_workspace_locked(
                payload,
                normalized_session_id,
                source=source,
            )
            if recovered:
                entry = s._find_conversation_entry(payload, normalized_session_id)
                if isinstance(entry, dict):
                    s.save_session_chat_state(s.PROJECT_ROOT, normalized_session_id, entry)
                    s._invalidate_session_list_cache()
        snapshot = dict(entry) if isinstance(entry, dict) else None
    if snapshot is not None:
        from . import directory_bridge

        directory_bridge.sync_conversation_record(
            snapshot, wait=sync_wait, touch_recency=touch_recency
        )
    return snapshot is not None


SESSION_DELETED_MARKER_NAME = ".session_deleted"


def _session_workspace_dir_if_present(session_id: str) -> Path | None:
    """Locate an existing session workspace without creating one."""
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return None
    try:
        token = s._safe_session_workspace_token(normalized_session_id)
        sessions_root = s.developer_sandbox.sandboxed_workspace_path(s.PROJECT_ROOT, "sessions").resolve()
        workspace_path = (sessions_root / token).resolve()
        if not workspace_path.is_relative_to(sessions_root):
            return None
        if not workspace_path.exists():
            formal = s.developer_sandbox.formal_workspace_path(s.PROJECT_ROOT, "sessions", token)
            if formal.exists():
                return Path(formal).resolve()
            return None
        return workspace_path
    except Exception:
        return None


def _session_deleted_marker_path(session_id: str) -> Path | None:
    """Return the intentional-delete tombstone path for a session workspace."""
    workspace = _session_workspace_dir_if_present(session_id)
    if workspace is None:
        return None
    return workspace / SESSION_DELETED_MARKER_NAME


def _is_session_workspace_intentionally_deleted(session_id: str) -> bool:
    """True when this session was intentionally deleted and must not be recovered."""
    marker = _session_deleted_marker_path(session_id)
    if marker is None:
        # Also check ensure path in case workspace was just recreated empty without marker.
        # Prefer explicit marker only when workspace exists.
        return False
    try:
        return marker.is_file()
    except OSError:
        return False


def _session_workspace_has_recoverable_activity(session_id: str) -> bool:
    """Require real transcript/journal activity before workspace recovery."""
    workspace = _session_workspace_dir_if_present(session_id)
    if workspace is None:
        return False
    candidates = (
        workspace / "turn_journal.jsonl",
        workspace / "logs" / "conversation.jsonl",
        workspace / "conversation.jsonl",
    )
    for path in candidates:
        try:
            if path.is_file() and path.stat().st_size > 0:
                return True
        except OSError:
            continue
    return False


def _mark_session_workspace_intentionally_deleted(
    session_id: str,
    *,
    reason: str = "deleted",
    agent_id: str = "",
) -> bool:
    """Write a durable tombstone so workspace recovery cannot resurrect the session.

    Clear/reset/delete only remove chat_state rows; leftover workspaces were being
    auto-recovered via llm-options and list materialization. The marker blocks that.
    """
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return False
    try:
        workspace = s._ensure_session_workspace(normalized_session_id)
        marker = Path(workspace) / SESSION_DELETED_MARKER_NAME
        payload = {
            "schemaVersion": 1,
            "sessionId": normalized_session_id,
            "deleted": True,
            "reason": str(reason or "deleted").strip()[:64] or "deleted",
            "agentId": str(agent_id or "").strip(),
            "deletedAt": s._now_timestamp(),
        }
        marker.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True
    except Exception as exc:
        try:
            s.record_runtime_scene_event(
                "conversation",
                "chat_state",
                "conversation.tombstone_write_failed",
                level="warning",
                outcome="failed",
                message="Failed to write session deleted tombstone; workspace recovery guard may be missing.",
                fields={
                    "sessionId": normalized_session_id,
                    "reason": str(reason or "deleted").strip()[:64],
                    "agentId": str(agent_id or "").strip(),
                    "errorType": type(exc).__name__,
                },
                lifecycle=True,
            )
        except Exception:
            pass
        return False


def _recover_agent_id_from_session_journal(session_id: str) -> str:
    """Best-effort agentId from turn_journal when chat_state entry is missing."""
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return ""
    if s._is_session_workspace_intentionally_deleted(normalized_session_id):
        return ""
    try:
        workspace = s._ensure_session_workspace(normalized_session_id)
    except Exception:
        return ""
    journal_path = workspace / "turn_journal.jsonl"
    if not journal_path.is_file():
        return ""
    try:
        # Only scan a bounded prefix — agentId is typically on turn_started.
        with journal_path.open("r", encoding="utf-8", errors="replace") as handle:
            for index, line in enumerate(handle):
                if index >= 40:
                    break
                text = str(line or "").strip()
                if not text:
                    continue
                try:
                    event = json.loads(text)
                except Exception:
                    continue
                if not isinstance(event, dict):
                    continue
                payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
                for raw in (
                    payload.get("agentId"),
                    payload.get("agent_id"),
                    event.get("agentId"),
                    event.get("agent_id"),
                ):
                    agent_id = str(raw or "").strip()
                    if agent_id:
                        return agent_id
    except Exception:
        return ""
    return ""


def _recover_stage_task_workspace_conversation(session_id: str) -> dict[str, Any] | None:
    """Recover a stage-task session only when its journal has a complete identity."""
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return None
    workspace = s._session_workspace_dir_if_present(normalized_session_id)
    if workspace is None:
        return None
    journal_path = workspace / "turn_journal.jsonl"
    if not journal_path.is_file():
        return None
    journal_agent_id = s._recover_agent_id_from_session_journal(normalized_session_id)
    if not journal_agent_id:
        return None
    try:
        with journal_path.open("r", encoding="utf-8", errors="replace") as handle:
            for index, line in enumerate(handle):
                if index >= 120:
                    break
                try:
                    event = json.loads(str(line or ""))
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if not isinstance(event, dict) or str(event.get("eventType") or "") != "user_message":
                    continue
                payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
                metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
                if (
                    str(metadata.get("kind") or "") != "source_collection_stage_session_task"
                    or str(metadata.get("sourceSurface") or "") != "team_workflow_stage_task"
                ):
                    continue
                team_id = str(metadata.get("teamId") or "").strip()[:160]
                project_id = str(metadata.get("researchProjectId") or "").strip()[:160]
                experiment_name = str(metadata.get("experimentName") or "").strip()[:160]
                agent_id = str(metadata.get("agentId") or "").strip()[:160]
                role_key = str(metadata.get("agentRole") or "").strip()[:80]
                task_id = str(metadata.get("sourceCollectionStageTaskId") or "").strip()[:160]
                if (
                    not all((team_id, project_id, experiment_name, agent_id, role_key, task_id))
                    or agent_id != journal_agent_id
                ):
                    return None
                try:
                    attempt = max(1, int(metadata.get("sessionAttempt") or 1))
                except (TypeError, ValueError):
                    return None
                agent = s.get_agent(agent_id, include_archived=True)
                if not isinstance(agent, dict):
                    return None
                agent_metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
                role_label = str(
                    agent.get("roleLabel")
                    or agent_metadata.get("functionalDisplayName")
                    or agent_metadata.get("roleLabel")
                    or agent.get("displayName")
                    or role_key
                ).strip()[:80]
                if not role_label:
                    return None
                retry_of_session_id = str(metadata.get("retryOfSessionId") or "").strip()[:160]
                created_at = str(event.get("timestamp") or "").strip()[:120] or s._now_timestamp()
                retry_suffix = f"｜重试 {attempt}" if attempt > 1 else ""
                suffix = f"｜{role_label}{retry_suffix}"
                title = f"{experiment_name[:max(1, 120 - len(suffix))]}{suffix}"
                conversation = s._make_empty_conversation(
                    normalized_session_id,
                    title=title,
                    timestamp=created_at,
                    conversation_index_kind=s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT,
                )
                conversation.update(
                    {
                        "agent_id": agent_id,
                        "agentId": agent_id,
                        "session_role": "workspace",
                        "sessionRole": "workspace",
                        "experiment_binding": {
                            "teamId": team_id,
                            "researchProjectId": project_id,
                            "experimentName": experiment_name,
                            "agentId": agent_id,
                            "roleKey": role_key,
                            "roleLabel": role_label,
                            "attempt": attempt,
                            "retryOfSessionId": retry_of_session_id,
                            "createdFromTaskId": task_id,
                            "createdAt": created_at,
                        },
                    }
                )
                conversation["experimentBinding"] = dict(conversation["experiment_binding"])
                s._ensure_conversation_workspace_metadata(conversation)
                return conversation
    except OSError:
        return None
    return None


def _recover_missing_conversation_from_workspace_locked(
    payload: dict[str, Any],
    session_id: str,
    *,
    source: str,
) -> bool:
    """Append a chat_state conversation recovered from on-disk session workspace."""
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return False
    if s._find_conversation_entry(payload, normalized_session_id) is not None:
        return False
    # Intentional delete/clear/reset: never resurrect from leftover workspace files.
    if s._is_session_workspace_intentionally_deleted(normalized_session_id):
        try:
            s.record_runtime_scene_event(
                "conversation",
                "chat_state",
                "conversation.workspace_recover_blocked",
                level="info",
                outcome="blocked",
                message="Skipped recovering a session marked intentionally deleted.",
                fields={
                    "sessionId": normalized_session_id,
                    "source": str(source or "").strip()[:64],
                    "reason": "session_deleted_tombstone",
                },
                lifecycle=True,
            )
        except Exception:
            pass
        return False
    # Require real activity — bare empty workspaces must not re-enter the index.
    if not s._session_workspace_has_recoverable_activity(normalized_session_id):
        return False
    stage_task_conversation = s._recover_stage_task_workspace_conversation(
        normalized_session_id
    )
    agent_id = str((stage_task_conversation or {}).get("agentId") or "").strip()
    agent = s.get_agent(agent_id, include_archived=True) if agent_id else None
    if isinstance(stage_task_conversation, dict):
        conversation = stage_task_conversation
    elif isinstance(agent, dict) and agent:
        conversation = s._agent_directory_conversation_record(
            agent,
            session_id=normalized_session_id,
        )
    else:
        journal_agent_id = s._recover_agent_id_from_session_journal(
            normalized_session_id
        )
        journal_agent = (
            s.get_agent(journal_agent_id, include_archived=True) if journal_agent_id else None
        )
        if isinstance(journal_agent, dict) and journal_agent:
            conversation = s._agent_directory_conversation_record(
                journal_agent,
                session_id=normalized_session_id,
            )
            agent_id = journal_agent_id
        else:
            # Bare conversation so session-scoped settings (reasoning effort) can persist.
            conversation = s._make_empty_conversation(
                normalized_session_id,
                title=normalized_session_id,
                timestamp=s._now_timestamp(),
            )
            if agent_id:
                conversation["agent_id"] = agent_id
                conversation["agentId"] = agent_id
    conversations = payload.get("conversations")
    if not isinstance(conversations, list):
        conversations = []
        payload["conversations"] = conversations
    conversations.append(conversation)
    payload["version"] = int(payload.get("version") or s.CHAT_STATE_VERSION)
    payload["updated_at"] = str(conversation.get("updated_at") or s._now_timestamp())
    try:
        s.record_runtime_scene_event(
            "conversation",
            "chat_state",
            "conversation.workspace_recovered",
            level="info",
            outcome="recovered",
            message="Recovered missing chat_state conversation from session workspace.",
            fields={
                "sessionId": normalized_session_id,
                "agentId": agent_id,
                "source": str(source or "").strip()[:64],
            },
            lifecycle=True,
        )
    except Exception:
        pass
    return True


def _materialize_agent_directory_conversation_locked(
    payload: dict[str, Any],
    session_id: str,
    *,
    source: str,
    activate: bool = False,
) -> bool:
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id or s._find_conversation_entry(payload, normalized_session_id) is not None:
        return False
    # Intentional delete/clear/reset: never resurrect an agent-direct session
    # from a stale binding while the workspace tombstone is present.
    if s._is_session_workspace_intentionally_deleted(normalized_session_id):
        try:
            s.record_runtime_scene_event(
                "conversation",
                "chat_state",
                "conversation.materialize_blocked",
                level="info",
                outcome="blocked",
                message="Skipped materializing a session marked intentionally deleted.",
                fields={
                    "sessionId": normalized_session_id,
                    "source": str(source or "").strip()[:64],
                    "reason": "session_deleted_tombstone",
                },
                lifecycle=True,
            )
        except Exception:
            pass
        return False
    agent = s._agent_for_direct_session(normalized_session_id)
    if not agent:
        return False
    conversation = s._agent_directory_conversation_record(agent, session_id=normalized_session_id)
    if s._agent_directory_stub_hidden_from_user_index(agent, s._agent_directory_stub_hidden_team_member_ids()):
        conversation["hidden_from_index"] = True
        conversation["hiddenFromIndex"] = True
    conversations = payload.get("conversations")
    if not isinstance(conversations, list):
        conversations = []
        payload["conversations"] = conversations
    conversations.append(conversation)
    payload["version"] = int(payload.get("version") or s.CHAT_STATE_VERSION)
    if activate:
        payload["active_conversation_id"] = normalized_session_id
    payload["updated_at"] = str(conversation.get("updated_at") or s._now_timestamp())
    s._record_agent_directory_conversation_materialized_event(agent, session_id=normalized_session_id, source=source)
    return True


def _agent_directory_conversation_record(agent: dict[str, Any], *, session_id: str) -> dict[str, Any]:
    s = _service()
    timestamp = str(agent.get("updatedAt") or agent.get("createdAt") or "").strip() or s._now_timestamp()
    display_name = str(agent.get("displayName") or agent.get("agentCode") or session_id).strip() or session_id
    classification = s.agent_directory_service.agent_conversation_index_classification(agent)
    conversation = s._make_empty_conversation(
        session_id,
        title=display_name,
        timestamp=timestamp,
        conversation_index_kind=str(classification.get("kind") or ""),
        # The Agent display name is a display fallback, not an operator title:
        # first-turn generation may replace it.
        title_source="placeholder",
    )
    conversation["agent_id"] = str(agent.get("agentId") or "").strip()
    conversation["agentId"] = str(agent.get("agentId") or "").strip()
    s._ensure_conversation_workspace_metadata(conversation)
    return conversation


def _conversation_agent_deleted_tombstone_matches(conversation: dict[str, Any], *, agent_id: str) -> bool:
    s = _service()
    if not isinstance(conversation, dict):
        return False
    normalized_agent_id = str(agent_id or "").strip()
    tombstone = conversation.get("agentDeletedTombstone") if isinstance(conversation.get("agentDeletedTombstone"), dict) else {}
    tombstone_agent_id = str(tombstone.get("agentId") or "").strip()
    deleted_agent_id = str(conversation.get("agentDeletedId") or conversation.get("agent_deleted_id") or "").strip()
    return bool(normalized_agent_id and (tombstone_agent_id == normalized_agent_id or deleted_agent_id == normalized_agent_id))


def _mark_conversation_agent_deleted(
    conversation: dict[str, Any],
    *,
    session_id: str,
    agent_id: str,
    agent_display_name: str,
    previous_status: str,
    hide_from_index: bool = False,
    timestamp: str,
) -> bool:
    s = _service()
    changed = False
    deleted_agent_id = str(agent_id or "").strip()
    for key in ("agent_id", "agentId"):
        if conversation.get(key) != "":
            conversation[key] = ""
            changed = True
    for key in ("agent_deleted_id", "agentDeletedId", "agent_missing_id", "agentMissingId"):
        if deleted_agent_id and conversation.get(key) != deleted_agent_id:
            conversation[key] = deleted_agent_id
            changed = True
    display_name = s.trim_lines(agent_display_name, max_lines=1).strip()
    if display_name and conversation.get("agentDeletedDisplayName") != display_name:
        conversation["agentDeletedDisplayName"] = display_name
        changed = True
    if conversation.get("agentMissing") is not True:
        conversation["agentMissing"] = True
        changed = True
    if conversation.get("agentStatusCode") != "deleted_agent":
        conversation["agentStatusCode"] = "deleted_agent"
        changed = True
    if hide_from_index:
        if conversation.get("hiddenFromIndex") is not True:
            conversation["hiddenFromIndex"] = True
            changed = True
        if conversation.get("conversationIndexKind") != s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN:
            conversation["conversationIndexKind"] = s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN
            changed = True
        if conversation.get("conversationIndexVisibility") != s.agent_directory_service.CONVERSATION_INDEX_VISIBILITY_HIDDEN:
            conversation["conversationIndexVisibility"] = s.agent_directory_service.CONVERSATION_INDEX_VISIBILITY_HIDDEN
            changed = True
    if conversation.get("agentDirectSessionMismatch"):
        conversation["agentDirectSessionMismatch"] = False
        changed = True
    if conversation.get("agentPrimaryDirectSessionId"):
        conversation["agentPrimaryDirectSessionId"] = ""
        changed = True
    next_tombstone = {
        "agentId": deleted_agent_id,
        "sessionId": str(session_id or "").strip(),
        "deletedAt": str(timestamp or "").strip(),
        "previousStatus": str(previous_status or "").strip(),
        "historyRetention": "preserved_tombstone",
    }
    if dict(conversation.get("agentDeletedTombstone") or {}) != next_tombstone:
        conversation["agentDeletedTombstone"] = next_tombstone
        changed = True
    if str(timestamp or "").strip() and conversation.get("updated_at") != timestamp:
        conversation["updated_at"] = timestamp
        changed = True
    return changed


def _agent_directory_conversation_stub(
    agent: dict[str, Any],
    *,
    session_id: str,
    hidden_team_member_agent_ids: set[str] | None = None,
) -> dict[str, Any]:
    s = _service()
    display_name = str(agent.get("displayName") or agent.get("agentCode") or session_id).strip() or session_id
    hidden_team_member_agent_ids = (
        hidden_team_member_agent_ids
        if hidden_team_member_agent_ids is not None
        else s._agent_directory_stub_hidden_team_member_ids()
    )
    team_identity = {
        "teamId": str(agent.get("teamId") or "").strip(),
        "teamName": str(agent.get("teamName") or "").strip(),
    }
    classification = s.agent_directory_service.agent_conversation_index_classification(
        agent,
        hidden_team_member_agent_ids=hidden_team_member_agent_ids,
    )
    return {
        "id": session_id,
        "title": display_name,
        "agentId": str(agent.get("agentId") or "").strip(),
        "workspacePath": s._session_workspace_relative_path(session_id),
        "messages": [],
        "lastTurnStatus": "",
        "lastTurnError": {},
        "updatedAt": str(agent.get("updatedAt") or agent.get("createdAt") or "").strip(),
        "activeTask": None,
        "conversationIndexVisibility": s.agent_directory_service.agent_conversation_index_visibility(
            agent,
            hidden_team_member_agent_ids=hidden_team_member_agent_ids,
        ),
        "conversationIndexKind": str(classification.get("kind") or "").strip(),
        "conversationIndexErrors": list(classification.get("errors") or []),
        "teamId": team_identity["teamId"],
        "teamName": team_identity["teamName"],
        "_agent": dict(agent),
        "agentDirectoryOnly": True,
    }


def _conversation_agent_dialogue_context_window(cfg: Any, conversation: dict[str, Any] | None) -> int:
    s = _service()
    return s._coerce_nonnegative_int(s._conversation_agent_dialogue_context_window_payload(cfg, conversation).get("limit") or 0)


def _conversation_agent_dialogue_context_window_payload(cfg: Any, conversation: dict[str, Any] | None) -> dict[str, Any]:
    """Resolve the Agent/model context limit within its declared model maximum."""
    s = _service()
    agent = s._conversation_agent_for_context_limit(conversation)
    agent_id = str((agent or {}).get("agentId") or "").strip() if isinstance(agent, dict) else ""
    requested_model_id = s.agent_dialogue_model_id(agent)
    if not requested_model_id:
        return {
            "limit": 0,
            "maxLimit": 0,
            "modelId": "",
            "modelRef": "",
            "agentId": agent_id,
            "source": "missing",
        }
    model_library = getattr(cfg.llm, "model_library", {})
    model_library = model_library if isinstance(model_library, dict) else {}
    model_id = requested_model_id
    try:
        resolver = getattr(cfg.llm, "resolve_model_ref", None)
        if callable(resolver):
            model_id = str(resolver(requested_model_id) or requested_model_id).strip() or requested_model_id
    except Exception:
        model_id = requested_model_id
    entry = model_library.get(model_id)
    if not isinstance(entry, dict) and model_id != requested_model_id:
        entry = model_library.get(requested_model_id)
        if isinstance(entry, dict):
            model_id = requested_model_id
    model_ref = str((entry or {}).get("model_ref") or model_id).strip()
    if not isinstance(entry, dict):
        return {
            "limit": 0,
            "maxLimit": 0,
            "modelId": model_id,
            "modelRef": model_ref,
            "agentId": agent_id,
            "source": "missing",
        }
    explicit_limit = s._first_positive_int(
        entry.get("context_window"),
        entry.get("contextWindow"),
        entry.get("max_model_len"),
        entry.get("context_length"),
    )
    if explicit_limit:
        declared_limit = explicit_limit
        declared_source = "model_library"
    else:
        provider_id = str(entry.get("provider_id") or "").strip()
        if not provider_id:
            declared_limit = 0
            declared_source = "missing"
        else:
            try:
                provider = cfg.llm.get_provider(provider_id)
                provider_limit = int(getattr(provider, "context_window", 0) or 0)
                if provider_limit > 0:
                    declared_limit = provider_limit
                    declared_source = "provider_config"
                else:
                    declared_limit = 0
                    declared_source = "missing"
            except Exception:
                declared_limit = 0
                declared_source = "missing"
    resolved = resolve_agent_model_context_window(
        agent,
        model_ref,
        declared_limit,
        declared_source=declared_source,
    )
    return {
        "limit": resolved["limit"],
        "maxLimit": resolved["max_limit"],
        "modelId": model_id,
        "modelRef": model_ref,
        "agentId": agent_id,
        "source": resolved["source"],
        "declaredSource": declared_source,
    }


def _conversation_agent_for_context_limit(conversation: dict[str, Any] | None) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(conversation, dict):
        return None
    cached_agent = conversation.get("_agent")
    if isinstance(cached_agent, dict):
        return cached_agent
    agent_id = str(conversation.get("agentId") or conversation.get("agent_id") or "").strip()
    if not agent_id:
        return None
    return s.get_agent(agent_id)


def _find_conversation_entry(payload: dict[str, Any], session_id: str) -> dict[str, Any] | None:
    s = _service()
    conversations = payload.get("conversations")
    if not isinstance(conversations, list):
        return None
    for item in conversations:
        if not isinstance(item, dict):
            continue
        if str(item.get("conversation_id") or "").strip() == session_id:
            return item
    return None


def _new_conversation_id(existing_ids: set[str] | None = None) -> str:
    s = _service()
    existing = set(existing_ids or set())
    base = f"session-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    candidate = base
    suffix = 2
    while candidate in existing:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def _make_empty_conversation(
    session_id: str,
    *,
    title: str,
    timestamp: str,
    conversation_index_kind: str = agent_directory_service.CONVERSATION_INDEX_KIND_USER_CHAT,
    title_source: str = "",
) -> dict[str, Any]:
    s = _service()
    normalized_index_kind = s.agent_directory_service.normalize_conversation_index_kind(conversation_index_kind)
    if not normalized_index_kind:
        normalized_index_kind = s.agent_directory_service.CONVERSATION_INDEX_KIND_INVALID
    normalized_index_visibility = s._conversation_index_visibility_for_kind(normalized_index_kind)
    normalized_title = str(title or "").strip()
    declared_source = str(title_source or "").strip().lower()
    if declared_source not in {"placeholder", "auto", "manual"}:
        # Fallback inference for callers that do not declare intent: a create
        # placeholder (or a bare title) stays replaceable by first-turn title
        # generation; any other pre-set title is treated as an operator title.
        declared_source = (
            "placeholder"
            if not normalized_title or s._is_default_empty_session_title(normalized_title)
            else "manual"
        )
    conversation = {
        "conversation_id": str(session_id or "").strip(),
        "title": normalized_title or s.DEFAULT_CHAT_CONVERSATION_TITLE,
        "title_source": declared_source,
        "workspace_path": s._session_workspace_relative_path(session_id),
        "updated_at": str(timestamp or "").strip() or s._now_timestamp(),
        "last_turn_status": "ready",
        "last_turn_error": None,
        "active_task": None,
        "conversation_index_kind": normalized_index_kind,
        "conversationIndexKind": normalized_index_kind,
        "conversation_index_visibility": normalized_index_visibility,
        "conversationIndexVisibility": normalized_index_visibility,
    }
    if normalized_index_kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN:
        conversation["hidden_from_index"] = True
        conversation["hiddenFromIndex"] = True
    return conversation


def _record_agent_directory_conversation_index_event(
    agent: dict[str, Any],
    *,
    session_id: str,
) -> None:
    _record_agent_directory_conversation_index_events([(agent, session_id)])


def _record_agent_directory_conversation_index_events(
    entries: list[tuple[dict[str, Any], str]],
) -> None:
    """Record bounded index diagnostics without one scene write per stub.

    Keep identity-level deduplication and every identity field. A single entry
    retains the existing event contract; batches fit the scene field item cap.
    """
    if not entries:
        return
    s = _service()
    project_root = str(s.PROJECT_ROOT.resolve())
    pending: list[dict[str, str]] = []
    for agent, session_id in entries:
        normalized_session_id = str(session_id or "").strip()
        agent_id = str(agent.get("agentId") or "").strip()
        if not normalized_session_id or not agent_id:
            continue
        dedupe_key = (project_root, normalized_session_id, agent_id)
        if not s._claim_index_event_key_once(s._AGENT_DIRECTORY_INDEX_EVENT_KEYS, dedupe_key):
            continue
        pending.append({
            "sessionId": normalized_session_id,
            "agentId": agent_id,
            "agentCode": str(agent.get("agentCode") or "").strip(),
            "primaryMode": str(agent.get("primaryMode") or "").strip(),
            "roleKey": str(agent.get("roleKey") or "").strip(),
            "promptTemplateId": str(agent.get("promptTemplateId") or "").strip(),
        })
    # Runtime scene telemetry retains up to 24 list items. Stay below that cap
    # and split rather than dropping identities from a large directory.
    for offset in range(0, len(pending), 16):
        batch = pending[offset:offset + 16]
        single = len(batch) == 1
        try:
            s.record_runtime_scene_event(
                "conversation",
                "agent_directory_index",
                "session.agent_directory_index_added" if single else "session.agent_directory_index_added.batch",
                level="info",
                outcome="indexed",
                message=(
                    "Agent Directory direct session added to the conversation index." if single
                    else "Agent Directory direct sessions added to the conversation index."
                ),
                fields=batch[0] if single else {"indexedCount": len(batch), "indexedSessions": batch},
                lifecycle=True,
            )
        except Exception:
            # Index diagnostics remain best-effort, as for the single event.
            continue


def _record_agent_direct_session_collision_repaired_event(
    *,
    preserved_session_ids: list[str],
    repaired: list[dict[str, str]],
) -> None:
    s = _service()
    cleaned = [
        {
            "agentId": str(item.get("agentId") or "").strip(),
            "agentCode": str(item.get("agentCode") or "").strip(),
            "previousSessionId": str(item.get("previousSessionId") or "").strip(),
            "replacementSessionId": str(item.get("replacementSessionId") or "").strip(),
        }
        for item in list(repaired or [])
        if str(item.get("agentId") or "").strip()
    ]
    if not cleaned:
        return
    try:
        s.record_runtime_scene_event(
            "conversation",
            "agent_direct_session_collision",
            "session.agent_direct_session_collision.repaired",
            level="warning",
            outcome="repaired",
            message="Duplicate active Agent directSessionId bindings were repaired before building the session index.",
            fields={
                "preservedSessionId": str((preserved_session_ids or [""])[0] or "").strip(),
                "preservedSessionIds": [str(item or "").strip() for item in list(preserved_session_ids or []) if str(item or "").strip()],
                "repairedCount": len(cleaned),
                "repairedAgents": cleaned[:12],
            },
            lifecycle=True,
        )
    except Exception:
        return


def _record_agent_directory_conversation_materialized_event(
    agent: dict[str, Any],
    *,
    session_id: str,
    source: str,
) -> None:
    s = _service()
    try:
        s.record_runtime_scene_event(
            "conversation",
            "agent_directory_materialize",
            "session.agent_directory_conversation_materialized",
            level="info",
            outcome="materialized",
            message="Agent Directory direct session materialized into chat state.",
            fields={
                "sessionId": str(session_id or "").strip(),
                "agentId": str(agent.get("agentId") or "").strip(),
                "agentCode": str(agent.get("agentCode") or "").strip(),
                "primaryMode": str(agent.get("primaryMode") or "").strip(),
                "roleKey": str(agent.get("roleKey") or "").strip(),
                "promptTemplateId": str(agent.get("promptTemplateId") or "").strip(),
                "source": str(source or "").strip(),
            },
            child_log_path=f"conversations/{s._safe_session_workspace_token(session_id)}-agent-bindings.jsonl",
            child_log_payload={
                "session_id": str(session_id or "").strip(),
                "agent_id": str(agent.get("agentId") or "").strip(),
                "agent_code": str(agent.get("agentCode") or "").strip(),
                "source": str(source or "").strip(),
                "action": "materialized_from_agent_directory",
            },
            lifecycle=True,
        )
    except Exception:
        return


def _record_session_agent_legacy_model_fields_repaired_event(
    session_id: str,
    *,
    agent_id: str,
    previous_fields: dict[str, str],
    prompt_template_id: str = "",
    role_key: str = "",
) -> None:
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    cleaned_previous = {
        key: s.trim_lines(str(value or ""), max_lines=1)
        for key, value in dict(previous_fields or {}).items()
        if str(value or "").strip()
    }
    try:
        s.record_runtime_scene_event(
            "conversation",
            "session_agent_legacy_model_fields_repaired",
            "session.agent_legacy_model_fields_repaired",
            level="info",
            outcome="repaired",
            message="Session legacy Agent model fields were removed from chat state.",
            fields={
                "sessionId": normalized_session_id,
                "agentId": str(agent_id or "").strip(),
                "removedFieldNames": sorted(cleaned_previous),
                "promptTemplateId": str(prompt_template_id or "").strip(),
                "roleKey": str(role_key or "").strip(),
                "source": "AgentInstance",
            },
            child_log_path=f"conversations/{s._safe_session_workspace_token(normalized_session_id)}-agent-bindings.jsonl",
            child_log_payload={
                "session_id": normalized_session_id,
                "agent_id": str(agent_id or "").strip(),
                "removed_field_names": sorted(cleaned_previous),
                "previous_fields": cleaned_previous,
                "prompt_template_id": str(prompt_template_id or "").strip(),
                "role_key": str(role_key or "").strip(),
                "source": "AgentInstance",
                "action": "legacy_model_fields_removed",
            },
            lifecycle=True,
        )
    except Exception:
        return
