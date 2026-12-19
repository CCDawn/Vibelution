"""Native project-backend operations for platform cleanup.

These functions run inside the project backend process that owns native
Sessions, the Agent directory and the ConversationStore. The assistant host
reaches them through the private local-assistant RPC and never edits project
state directly. Every result is a bounded JSON object with safe status and
lowercase codes; no exception text or absolute path is returned.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "delete_archived_session",
    "purge_retired_session_record",
    "purge_archived_agent",
]

_PLATFORM_CLEANUP_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
_SAFE_CODE_RE = re.compile(r"[a-z0-9_]+")
_RESULT_ID_KEYS = ("sessionId", "agentId")
_RESULT_BOOL_KEYS = ("indexRowPurged", "workspaceDeleted")


def _safe_code(value: Any, fallback: str) -> str:
    if isinstance(value, str) and _SAFE_CODE_RE.fullmatch(value):
        return value
    return fallback


def _result(ok: bool, status: str, **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schemaVersion": 1,
        "ok": bool(ok),
        "status": str(status),
    }
    for key in ("reason", "error"):
        value = extra.get(key)
        if value is not None:
            result[key] = _safe_code(
                value,
                "invalid_reason" if key == "reason" else "operation_failed",
            )
    for key in _RESULT_ID_KEYS:
        value = extra.get(key)
        if isinstance(value, str) and _PLATFORM_CLEANUP_ID_RE.fullmatch(value):
            result[key] = value
    for key in _RESULT_BOOL_KEYS:
        value = extra.get(key)
        if type(value) is bool:
            result[key] = value
    return result


def _failed(error: str) -> dict[str, Any]:
    return _result(False, "failed", error=_safe_code(error, "operation_failed"))


def _coerce_result(value: Any, *, fallback_error: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        return _failed(fallback_error)
    ok = value.get("ok")
    status = value.get("status")
    if type(ok) is not bool or not isinstance(status, str) or _SAFE_CODE_RE.fullmatch(status) is None:
        return _failed(fallback_error)
    extra = {
        key: value.get(key)
        for key in ("reason", "error", "sessionId", "agentId", "indexRowPurged", "workspaceDeleted")
    }
    result = _result(ok, status, **extra)
    if not ok and "error" not in result:
        result["error"] = _safe_code(fallback_error, "operation_failed")
    return result


def delete_archived_session(session_id: Any) -> dict[str, Any]:
    """Delete one archived native session on the project backend."""

    try:
        from core.web.services import session_service

        result = session_service.delete_archived_session_for_cleanup(session_id)
    except Exception:
        return _failed("session_delete_failed")
    return _coerce_result(result, fallback_error="session_delete_failed")


def purge_retired_session_record(session_id: Any) -> dict[str, Any]:
    """Purge one archived/retired directory row without deleting body or workspace."""

    try:
        from core.web.services import session_service

        result = session_service.purge_retired_session_record_for_cleanup(session_id)
    except Exception:
        return _failed("session_purge_failed")
    return _coerce_result(result, fallback_error="session_purge_failed")


def _load_agent_record(agent_routes: Any, agent_id: str) -> dict[str, Any] | None:
    """Read one raw Agent registry record without triggering read repair writes."""

    directory_service = getattr(agent_routes, "agent_directory_service", None)
    if directory_service is not None:
        load_state = getattr(directory_service, "load_state", None)
        if callable(load_state):
            state = load_state()
            agents = state.get("agents") if isinstance(state, dict) else None
            for item in agents or []:
                if (
                    isinstance(item, dict)
                    and str(item.get("agentId") or "").strip() == agent_id
                ):
                    return item
            return None
        load_agent_record = getattr(directory_service, "load_agent_record", None)
        if callable(load_agent_record):
            record = load_agent_record(agent_id, include_archived=True)
            return record if isinstance(record, dict) else None
        get_agent = getattr(directory_service, "get_agent", None)
        if callable(get_agent):
            record = get_agent(agent_id, include_archived=True)
            return record if isinstance(record, dict) else None
    get_agent = getattr(agent_routes, "get_agent", None)
    if callable(get_agent):
        record = get_agent(agent_id, include_archived=True)
        return record if isinstance(record, dict) else None
    raise RuntimeError("agent directory reader unavailable")


def _classify_purge_detail(detail: Any) -> str:
    if isinstance(detail, dict):
        text = " ".join(
            str(detail.get(key) or "")
            for key in ("code", "message", "detail", "error")
        ).lower()
    else:
        text = str(detail or "").lower()
    if "protected" in text:
        return "protected"
    if "only archived" in text or "not archived" in text or "archived" in text:
        return "not_archived"
    if "symlink" in text or "junction" in text or "reparse" in text:
        return "unsafe_workspace"
    if "busy" in text:
        return "busy"
    if "workspace" in text:
        return "workspace_rejected"
    if "direct session" in text:
        return "agent_direct_session"
    return "purge_rejected"


def _map_agent_purge_exception(agent_routes: Any, exc: Exception) -> dict[str, Any]:
    from fastapi import HTTPException as FastAPIHTTPException
    from core.web.services import agent_directory_service, session_service

    try:
        from core.web.services.chat_room_service import (
            ChatRoomBusyError,
            ChatRoomValidationError,
        )
    except Exception:
        ChatRoomBusyError = None
        ChatRoomValidationError = None

    http_cls = getattr(agent_routes, "HTTPException", FastAPIHTTPException)
    if (isinstance(exc, FastAPIHTTPException)
            or (isinstance(http_cls, type) and isinstance(exc, http_cls))):
        status_code = getattr(exc, "status_code", None)
        reason = _classify_purge_detail(getattr(exc, "detail", ""))
        if status_code == 404:
            return _result(True, "not_found")
        if status_code == 409:
            return _result(True, "busy", reason="busy")
        if status_code == 422:
            return _result(True, "blocked", reason=reason)
        if isinstance(status_code, int) and 400 <= status_code < 500:
            return _result(True, "blocked", reason=reason)
        return _failed("agent_purge_failed")

    not_found_cls = getattr(
        agent_routes,
        "AgentNotFoundError",
        getattr(agent_directory_service, "AgentNotFoundError", None),
    )
    if isinstance(not_found_cls, type) and isinstance(exc, not_found_cls):
        return _result(True, "not_found")

    directory_cls = getattr(
        agent_routes,
        "AgentDirectoryError",
        getattr(agent_directory_service, "AgentDirectoryError", None),
    )
    if isinstance(directory_cls, type) and isinstance(exc, directory_cls):
        text = str(exc).lower()
        if "only archived" in text:
            return _result(True, "not_archived")
        if "protected" in text:
            return _result(True, "protected")
        return _result(True, "blocked", reason="agent_purge_rejected")

    session_service_ref = getattr(agent_routes, "session_service", session_service)
    busy_classes = tuple(
        cls
        for cls in (
            getattr(agent_routes, "SessionBusyError", None),
            getattr(agent_routes, "ChatRoomBusyError", ChatRoomBusyError),
            getattr(session_service_ref, "SessionBusyError", None),
        )
        if isinstance(cls, type)
    )
    if busy_classes and isinstance(exc, busy_classes):
        return _result(True, "busy", reason="busy")

    validation_classes = tuple(
        cls
        for cls in (
            getattr(agent_routes, "SessionValidationError", None),
            getattr(agent_routes, "ChatRoomValidationError", ChatRoomValidationError),
            getattr(session_service_ref, "SessionValidationError", None),
        )
        if isinstance(cls, type)
    )
    if validation_classes and isinstance(exc, validation_classes):
        return _result(True, "blocked", reason="validation_failed")
    return _failed("agent_purge_failed")


def purge_archived_agent(
    agent_id: Any,
    expected_config_revision: Any = None,
) -> dict[str, Any]:
    """Permanently purge one archived Agent through the existing route owner."""

    normalized = (
        agent_id
        if isinstance(agent_id, str) and _PLATFORM_CLEANUP_ID_RE.fullmatch(agent_id)
        else None
    )
    if normalized is None:
        return _result(True, "blocked", reason="validation_failed")
    if expected_config_revision is not None:
        if (
            isinstance(expected_config_revision, bool)
            or type(expected_config_revision) is not int
            or expected_config_revision < 1
        ):
            return _result(
                True, "blocked", reason="validation_failed", agentId=normalized
            )
    try:
        from core.web.routes import agents as agent_routes
    except Exception:
        return _failed("agent_purge_failed")
    try:
        record = _load_agent_record(agent_routes, normalized)
    except Exception:
        return _failed("agent_purge_failed")
    if record is None:
        return _result(True, "not_found", agentId=normalized)
    status = str(record.get("status") or "active").strip().lower()
    if status != "archived":
        return _result(True, "not_archived", agentId=normalized)
    try:
        ensure_allowed = getattr(agent_routes, "ensure_agent_purge_allowed", None)
        directory_service = getattr(agent_routes, "agent_directory_service", None)
        if not callable(ensure_allowed) and directory_service is not None:
            ensure_allowed = getattr(directory_service, "ensure_agent_purge_allowed", None)
        if callable(ensure_allowed):
            ensure_allowed(normalized)
        elif directory_service is not None:
            protected_check = getattr(
                directory_service, "_agent_archive_protected", None
            )
            if callable(protected_check) and protected_check(record):
                return _result(True, "protected", agentId=normalized)
    except Exception as exc:
        mapped = _map_agent_purge_exception(agent_routes, exc)
        if mapped.get("status") != "failed":
            mapped.setdefault("agentId", normalized)
        return mapped
    if expected_config_revision is not None:
        current_revision = record.get("configRevision")
        if (
            type(current_revision) is not int
            or current_revision != expected_config_revision
        ):
            return _result(
                True,
                "blocked",
                reason="config_revision_changed",
                agentId=normalized,
            )
    try:
        purge = getattr(agent_routes, "agent_purge")
        purge_result = purge(normalized)
    except Exception as exc:
        mapped = _map_agent_purge_exception(agent_routes, exc)
        if mapped.get("status") != "failed":
            mapped.setdefault("agentId", normalized)
        return mapped
    if not isinstance(purge_result, dict):
        return _failed("agent_purge_failed")
    extra: dict[str, Any] = {"agentId": normalized}
    if type(purge_result.get("workspaceDeleted")) is bool:
        extra["workspaceDeleted"] = purge_result["workspaceDeleted"]
    return _result(True, "purged", **extra)
