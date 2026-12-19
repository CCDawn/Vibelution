"""Session-level bound approval preview/decision for external-task sessions.

The workbench already owns the external task session identity. These helpers
locate the backend-owned task record from that session plus the approval
request, then delegate policy, binding, configuration, Team and idempotency
checks to the existing task-service bound approval chain. Task capabilities
and owner hashes never cross into the renderer.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.web.services import session_service
from core.web.services.external_agent.service import (
    ExternalAgentAccessError,
    ExternalAgentConflictError,
    get_default_service,
)
from core.web.services.external_agent.store import (
    ExternalAgentTaskNotFoundError,
    ExternalAgentTaskStore,
)
from core.web.services.session import tool_approvals
from core.web.services.session.tool_approvals import ToolApprovalConflictError

_REVISION_PATTERN = re.compile(r"\A[0-9a-f]{64}\Z")
_LOCAL_PROOF_KEYS = ("localAuthorityFingerprint", "localCleanupAuthorityFingerprint")
_DECISION_STATUS = {"accept": "accepted", "decline": "declined", "cancel": "cancelled"}


def _load_session_metadata(project_root: Path, identity: dict[str, str]) -> dict[str, Any]:
    raw = session_service.load_session_chat_state(project_root, identity["session_id"])
    if not isinstance(raw, dict):
        raise ToolApprovalConflictError("external task session is unavailable")
    row_session = (
        raw.get("conversation_id")
        or raw.get("conversationId")
        or raw.get("sessionId")
        or raw.get("id")
    )
    row_agent = raw.get("agent_id") or raw.get("agentId")
    row_kind = raw.get("conversation_index_kind") or raw.get("conversationIndexKind")
    metadata = raw.get("metadata")
    if (
        row_session != identity["session_id"]
        or row_agent != identity["agent_id"]
        or (row_kind is not None and row_kind != "hidden")
        or not isinstance(metadata, dict)
        or metadata.get("source") != "external_agent_task"
        or metadata.get("externalTaskId") != identity["task_id"]
    ):
        raise ToolApprovalConflictError("external task session identity changed")
    return metadata


def _is_local_record(record: dict[str, Any]) -> bool:
    return any(bool(record.get(key)) for key in _LOCAL_PROOF_KEYS)


def _find_task_record(
    project_root: Path, task_id: str
) -> tuple[str, ExternalAgentTaskStore, dict[str, Any]]:
    from core.web.services.local_assistant import service as local_assistant_service
    from vibelution_storage import resolve_project_runtime_home

    runtime_home = resolve_project_runtime_home(project_root)
    local_store = local_assistant_service.task_store(project_root)
    external_store = ExternalAgentTaskStore(runtime_home / "external_agents")
    matches: list[tuple[str, ExternalAgentTaskStore, dict[str, Any]]] = []
    for lane, store in (("local", local_store), ("external", external_store)):
        try:
            record = store.get_task(task_id)
        except ExternalAgentTaskNotFoundError:
            continue
        except Exception as exc:
            raise ToolApprovalConflictError("external task record is unavailable") from exc
        if not isinstance(record, dict):
            raise ToolApprovalConflictError("external task record is unavailable")
        matches.append((lane, store, record))
    if not matches:
        raise ToolApprovalConflictError("external task record is unavailable")
    if len(matches) != 1:
        raise ToolApprovalConflictError("external task record is ambiguous")
    lane, store, record = matches[0]
    if lane == "local" or _is_local_record(record):
        return "local", store, record
    return "external", store, record


def _validate_record_binding(
    record: dict[str, Any], metadata: dict[str, Any], identity: dict[str, str]
) -> None:
    if (
        not isinstance(record, dict)
        or record.get("taskId") != identity["task_id"]
        or record.get("sessionId") != identity["session_id"]
        or record.get("agentId") != identity["agent_id"]
        or record.get("turnId") != identity["turn_id"]
    ):
        raise ToolApprovalConflictError("external task identity changed")
    profile = metadata.get("effectivePermissionProfile")
    if profile is not None and profile != record.get("effectivePermissionProfile"):
        raise ToolApprovalConflictError("external task identity changed")
    runtime_revision = metadata.get("runtimeRevision")
    if runtime_revision is not None and runtime_revision != record.get("runtimeRevision"):
        raise ToolApprovalConflictError("external task identity changed")


def _lane_service(project_root: Path, lane: str, store: ExternalAgentTaskStore):
    if lane == "local":
        from config.settings import get_config
        from core.web.services.local_assistant import service as local_assistant_service

        default_store = local_assistant_service.task_store(project_root)
        if Path(store.root).resolve() == Path(default_store.root).resolve():
            return local_assistant_service.build_local_service(project_root)
        gateway = get_config().external_agent_gateway
        # Legacy Launcher records live in the external store and lack the
        # current workspace marker. They still require the current Launcher
        # authority fingerprint (checked by LocalAssistantTaskService).
        return local_assistant_service.LocalAssistantTaskService(
            store,
            project_root=project_root,
            denied_agent_ids=gateway.denied_agent_ids,
            max_task_seconds=7200,
            lease_seconds=gateway.lease_seconds,
            max_concurrent_tasks_per_owner=gateway.max_concurrent_tasks_per_owner,
            max_concurrent_tasks_per_agent=gateway.max_concurrent_tasks_per_agent,
        )
    return get_default_service(project_root)


def _locate(
    project_root: Path, identity: dict[str, str]
) -> tuple[Any, str, ExternalAgentTaskStore, dict[str, Any]]:
    metadata = _load_session_metadata(project_root, identity)
    lane, store, record = _find_task_record(project_root, identity["task_id"])
    _validate_record_binding(record, metadata, identity)
    return _lane_service(project_root, lane, store), lane, store, record


def preview_session_external_task_approval(
    *, session_id: str, request_id: str
) -> dict[str, Any]:
    identity = tool_approvals.get_external_task_approval_identity(session_id, request_id)
    project_root = Path(session_service.PROJECT_ROOT).resolve()
    service, _, _, _ = _locate(project_root, identity)
    try:
        return service.preview_session_task_approval(
            task_id=identity["task_id"],
            session_id=identity["session_id"],
            agent_id=identity["agent_id"],
            turn_id=identity["turn_id"],
            approval_id=identity["request_id"],
        )
    except ToolApprovalConflictError:
        raise
    except (ExternalAgentAccessError, ExternalAgentConflictError, ValueError) as exc:
        raise ToolApprovalConflictError("external task approval is unavailable") from exc


def resolve_session_external_task_approval(
    *,
    session_id: str,
    request_id: str,
    decision: str,
    expected_revision: str,
) -> dict[str, Any]:
    normalized_decision = str(decision or "").strip()
    if normalized_decision not in _DECISION_STATUS:
        raise ToolApprovalConflictError("external task approval decision is invalid")
    if not isinstance(expected_revision, str) or not _REVISION_PATTERN.fullmatch(
        expected_revision
    ):
        raise ToolApprovalConflictError("external task approval revision is invalid")
    identity = tool_approvals.get_external_task_approval_identity(session_id, request_id)
    project_root = Path(session_service.PROJECT_ROOT).resolve()
    service, _, _, _ = _locate(project_root, identity)
    try:
        service.resolve_session_task_approval_bound(
            task_id=identity["task_id"],
            session_id=identity["session_id"],
            agent_id=identity["agent_id"],
            turn_id=identity["turn_id"],
            approval_id=identity["request_id"],
            decision=normalized_decision,
            expected_revision=expected_revision,
        )
    except ToolApprovalConflictError:
        raise
    except (ExternalAgentAccessError, ExternalAgentConflictError, ValueError) as exc:
        raise ToolApprovalConflictError("external task approval is unavailable") from exc
    try:
        projection = tool_approvals.get_tool_approval_request(
            identity["session_id"], identity["request_id"]
        )
    except tool_approvals.ToolApprovalError as exc:
        raise ToolApprovalConflictError(
            "external task approval outcome is unconfirmed"
        ) from exc
    if (
        projection.get("status") != _DECISION_STATUS[normalized_decision]
        or projection.get("decision") != normalized_decision
        or projection.get("externalTaskApproval") is not True
    ):
        raise ToolApprovalConflictError("external task approval outcome is unconfirmed")
    return projection
