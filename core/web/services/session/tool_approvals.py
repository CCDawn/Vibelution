"""Codex-style per-call tool approval coordination for live session turns.

Session grants (`acceptForSession`) stay process-local and scoped by sessionId.
Durable grants (`acceptAlways`) live inside the owning Agent's ToolPolicy so the
Agent configuration remains the sole authority across processes and sessions.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from threading import Event, RLock
import time
from typing import Any, Callable, Literal, Mapping
from unicodedata import category
from urllib.parse import urlsplit
from uuid import uuid4


ToolApprovalDecision = Literal[
    "accept",
    "acceptForSession",
    "acceptForSessionTool",
    "acceptAlways",
    "acceptWithActionWindow",
    "decline",
    "cancel",
]

DEFAULT_APPROVAL_TIMEOUT_SECONDS = 300.0
MAX_RETAINED_REQUESTS = 256
MAX_DURABLE_GRANTS_PER_TOOL = 64
_VALID_PERMISSION_PRESETS = {"request_approval", "auto_review", "full_access"}
_VALID_DECISIONS = {
    "accept",
    "acceptForSession",
    "acceptForSessionTool",
    "acceptAlways",
    "acceptWithActionWindow",
    "decline",
    "cancel",
}
_PATCH_TARGET_PATTERN = re.compile(
    r"^\*\*\* (?:Add|Update|Delete) File: (?P<path>.+?)\s*$",
    re.MULTILINE,
)
_SANDBOX_CONTAINED_TOOLS = {"cli_tool", "exec_command", "write_stdin"}
_WORKSPACE_PATH_TOOLS = {"apply_diff_edit_tool", "apply_patch_tool", "write_file_tool"}
# URL tools where one explicit acceptAlways may authorize the whole host: a
# research-stage fetch of many pages on one site must not re-prompt (and then
# fail-closed after the approval timeout) for every new URL path.
_HOST_SCOPED_URL_TOOLS = {"web_fetch_tool"}
# Irreversible / destructive / external-facing risk classes never receive the
# tool-level session grant; they keep per-call approval. Network covers
# outbound publish; destructive covers irreversible cleanup.
_TOOL_GRANT_BLOCKED_RISKS = frozenset({"destructive", "network"})


class ToolApprovalError(ValueError):
    """Base error for invalid or stale approval operations."""


class ToolApprovalNotFoundError(ToolApprovalError):
    """Raised when an approval request does not exist in the named session."""


class ToolApprovalConflictError(ToolApprovalError):
    """Raised when a request has already resolved or its identity is stale."""


@dataclass(slots=True)
class _ApprovalRequest:
    request_id: str
    session_id: str
    turn_id: str
    agent_id: str
    call_id: str
    tool_name: str
    approval: str
    risk: str
    arguments_hash: str
    argument_summary: dict[str, Any]
    session_grant_scope: dict[str, Any]
    session_grant_key: str
    host_grant_scope: dict[str, Any]
    decision_fingerprint: str
    config_revision: int
    config_hash: str
    permission_preset: str
    created_at: str
    expires_at: float
    external_task_id: str = ""
    external_arguments_json: str = field(default="", repr=False)
    external_execution_arguments_json: str = field(default="", repr=False)
    # 「审批即证据」：沙箱受控 shell 命令的执行哈希（sha256 of normalized
    # command text）。仅服务端持有，用于批准时签发一次性执行证据；空串表示
    # 本请求不涉及可执行命令（如 write_stdin）或宿主沙箱自身即边界。
    command_execution_hash: str = field(default="", repr=False)
    status: str = "pending"
    decision: str = ""
    resolved_at: str = ""
    event: Event = field(default_factory=Event, repr=False)

    def public_projection(self) -> dict[str, Any]:
        projection = {
            "requestId": self.request_id,
            "sessionId": self.session_id,
            "turnId": self.turn_id,
            "agentId": self.agent_id,
            "callId": self.call_id,
            "toolName": self.tool_name,
            "approval": self.approval,
            "risk": self.risk,
            "argumentsHash": self.arguments_hash,
            "argumentSummary": deepcopy(self.argument_summary),
            "sessionGrantScope": dict(self.session_grant_scope),
            "decisionFingerprint": self.decision_fingerprint,
            "configRevision": self.config_revision,
            "configHash": self.config_hash,
            "permissionPreset": self.permission_preset,
            "availableDecisions": _available_decisions(self),
            "createdAt": self.created_at,
            "status": self.status,
            "decision": self.decision or None,
            "resolvedAt": self.resolved_at or None,
        }
        action_window = _assistant_action_window_projection(self)
        if action_window is not None:
            projection["assistantActionWindow"] = action_window
        if self.external_task_id:
            projection["externalTaskApproval"] = True
        return projection


@dataclass(frozen=True, slots=True)
class ToolApprovalOutcome:
    allowed: bool
    code: str
    message: str = ""
    request_id: str = ""


_LOCK = RLock()
_REQUESTS: dict[str, _ApprovalRequest] = {}
_REQUEST_IDS_BY_CALL: dict[tuple[str, str, str], str] = {}
# (session_id, agent_id, config_revision, config_hash, tool_name, grant_key)
_SESSION_GRANTS: set[tuple[str, str, int, str, str, str]] = set()


def list_pending_approval_session_ids() -> list[str]:
    """Return the sessions that currently hold at least one pending tool approval."""

    with _LOCK:
        session_ids = {
            request.session_id
            for request in _REQUESTS.values()
            if request.status == "pending"
        }
    return sorted(session_ids)


def list_tool_approval_requests(session_id: str, *, status: str = "") -> list[dict[str, Any]]:
    normalized_session = _required_identity(session_id, "sessionId")
    normalized_status = str(status or "").strip()
    with _LOCK:
        requests = [
            request
            for request in _REQUESTS.values()
            if request.session_id == normalized_session
            and (not normalized_status or request.status == normalized_status)
        ]
    requests.sort(key=lambda item: (item.created_at, item.request_id))
    return [item.public_projection() for item in requests]


def get_tool_approval_request(session_id: str, request_id: str) -> dict[str, Any]:
    request = _get_request(session_id, request_id)
    return request.public_projection()


def get_external_task_approval_identity(session_id: str, request_id: str) -> dict[str, str]:
    """Resolve the frozen owner/task identity of an external-task approval.

    The session-level workbench endpoints use this only to locate the trusted
    task record; task/lease/config/Team validation stays with the existing
    bound preview and resolution chain.
    """
    with _LOCK:
        request = _get_request(session_id, request_id)
        if not request.external_task_id:
            raise ToolApprovalConflictError(
                "tool approval is not an external task approval"
            )
        return {
            "task_id": request.external_task_id,
            "session_id": request.session_id,
            "agent_id": request.agent_id,
            "turn_id": request.turn_id,
            "request_id": request.request_id,
        }


def resolve_tool_approval_request(
    session_id: str,
    request_id: str,
    *,
    decision: str,
) -> dict[str, Any]:
    normalized_decision = str(decision or "").strip()
    if normalized_decision not in _VALID_DECISIONS:
        raise ToolApprovalError(f"unsupported tool approval decision: {normalized_decision or '<empty>'}")
    request = _get_request(session_id, request_id)
    with _LOCK:
        if request.status != "pending":
            raise ToolApprovalConflictError(
                f"tool approval request is already {request.status}: {request.request_id}"
            )
        if request.external_task_id and normalized_decision not in {"decline", "cancel"}:
            raise ToolApprovalConflictError("external task approvals require a bound preview")
        if (request.tool_name == "personal_assistant_manage_tool"
                and request.argument_summary.get("assistantArgumentsInvalid") is True
                and normalized_decision not in {"decline", "cancel"}):
            raise ToolApprovalConflictError("approval arguments cannot be verified")
        if (
            normalized_decision in {"acceptForSession", "acceptAlways"}
            and request.approval == "always"
        ):
            raise ToolApprovalConflictError(
                "always-approval tools cannot receive session or durable grants"
            )
        if normalized_decision == "acceptForSessionTool":
            ineligibility = _tool_level_session_grant_ineligibility(request)
            if ineligibility:
                raise ToolApprovalConflictError(
                    f"tool-level session grant is not allowed for this request: {ineligibility}"
                )
        if normalized_decision == "acceptWithActionWindow":
            if _assistant_manage_action_for_request(request) is None:
                raise ToolApprovalConflictError(
                    "action-window delegation is only available for low-risk assistant manage actions"
                )
        _resolve_request_locked(request, normalized_decision)
    return request.public_projection()


def _external_binding_locked(*, task_id: str, session_id: str, agent_id: str,
                             turn_id: str, request_id: str):
    from core.web.services.external_agent.approval_binding import (
        ApprovalBindingError, external_session_task, freeze_approval,
    )
    request = _REQUESTS.get(request_id)
    if (request is None or not request.external_task_id or request.external_task_id != task_id
            or request.session_id != session_id or request.agent_id != agent_id or request.turn_id != turn_id
            or request.status != "pending" or time.monotonic() >= request.expires_at):
        raise ToolApprovalConflictError("external task approval changed or is unavailable")
    try:
        if external_session_task(session_id=session_id, agent_id=agent_id) != task_id:
            raise ApprovalBindingError("external task identity changed")
        binding = freeze_approval(
            task_id=task_id, session_id=session_id, agent_id=agent_id, request_id=request_id,
            turn_id=turn_id, call_id=request.call_id, tool_name=request.tool_name,
            decision_fingerprint=request.decision_fingerprint, config_revision=request.config_revision,
            config_hash=request.config_hash, approval=request.approval, risk=request.risk,
            permission_preset=request.permission_preset, arguments=json.loads(request.external_arguments_json),
            execution_arguments=json.loads(request.external_execution_arguments_json),
        )
    except (ApprovalBindingError, ValueError, TypeError) as exc:
        raise ToolApprovalConflictError("external task approval cannot be verified") from exc
    return request, binding


def preview_external_task_approval(*, task_id: str, session_id: str, agent_id: str,
                                   turn_id: str, request_id: str) -> dict[str, Any]:
    with _LOCK:
        _, binding = _external_binding_locked(task_id=task_id, session_id=session_id, agent_id=agent_id,
                                              turn_id=turn_id, request_id=request_id)
        return binding.preview()


def resolve_external_task_approval(*, task_id: str, session_id: str, agent_id: str, turn_id: str,
                                   request_id: str, decision: str, expected_revision: str,
                                   task_lease_expires_at: str, task_deadline_at: str) -> dict[str, Any]:
    from core.web.services.external_agent.approval_binding import ApprovalBindingError, validate_approval
    from core.web.services import agent_directory_service, team_service
    from core.web.services.agent_config_authority import agent_config_hash
    from core.web.services.external_agent.policy import _team_dedicated
    from core.web.services.team import team_membership, team_store
    if decision not in {"accept", "decline", "cancel"}:
        raise ToolApprovalConflictError("external task approval decision is invalid")
    with _LOCK:
        try:
            deadlines = [datetime.fromisoformat(value.replace("Z", "+00:00"))
                         for value in (task_lease_expires_at, task_deadline_at)]
            now = datetime.now(timezone.utc)
            if any(value.tzinfo is None or value <= now for value in deadlines):
                raise ValueError("task deadline expired")
        except (AttributeError, TypeError, ValueError) as exc:
            raise ToolApprovalConflictError("external task deadline expired or unavailable") from exc
        request, binding = _external_binding_locked(task_id=task_id, session_id=session_id, agent_id=agent_id,
                                                    turn_id=turn_id, request_id=request_id)
        # Team writes acquire TEAM before STATE when resolving Agent members;
        # native approval already acquires _LOCK before STATE. Both waits are
        # bounded and these locks only coordinate writers in this process.
        team_lock = team_service._TEAM_LOCK
        if not team_lock.acquire(timeout=2.0):
            raise ToolApprovalConflictError("Team roster is busy")
        try:
            state_lock = agent_directory_service._STATE_LOCK
            if not state_lock.acquire(timeout=2.0):
                raise ToolApprovalConflictError("Agent configuration is busy")
            try:
                try:
                    project_root = Path(agent_directory_service._active_project_root()).resolve()
                    if (Path(team_service.PROJECT_ROOT).resolve() != project_root
                            or team_service._project_root().resolve() != project_root):
                        raise ValueError("Team index project binding changed")
                    index_path = team_service._teams_index_path(seed=False)
                    try:
                        # Absence is the Team service's empty-new-project
                        # state. A present dangling link is not absence.
                        index_path.lstat()
                    except FileNotFoundError:
                        roster = {"teams": []}
                    else:
                        roster = team_store.read_index_snapshot(project_root=project_root)
                    team_ids: set[str] = set()
                    for team in roster["teams"]:
                        team_id = team.get("teamId")
                        status = team.get("status")
                        if (not isinstance(team_id, str) or not team_id
                                or team_service._safe_token(team_id, default="", max_length=96) != team_id
                                or team_id.casefold() in team_ids
                                or not isinstance(status, str) or status not in team_service.TEAM_STATUSES):
                            raise ValueError("invalid Team identity or status authority")
                        team_ids.add(team_id.casefold())
                        members = team.get("members")
                        if (not isinstance(members, list) or len(members) > 120
                                or any(not isinstance(member, dict) or "agent_id" in member
                                       or not isinstance(member.get("agentId"), str)
                                       or not member["agentId"].strip() for member in members)):
                            raise ValueError("invalid Team membership authority")
                    if team_membership._find_active_team_for_agent_in_state(roster, agent_id):
                        raise ToolApprovalConflictError("Agent is a Team member")
                except ToolApprovalConflictError:
                    raise
                except Exception as exc:
                    raise ToolApprovalConflictError("Team roster is unavailable") from exc
                try:
                    agent = agent_directory_service.load_agent_record(agent_id, include_archived=False)
                except Exception as exc:
                    raise ToolApprovalConflictError("Agent configuration is unavailable") from exc
                if (not isinstance(agent, dict) or type(agent.get("configRevision")) is not int
                        or not isinstance(agent.get("configHash"), str) or not agent.get("configHash")
                        or agent["configRevision"] != request.config_revision
                        or agent["configHash"] != request.config_hash
                        or str(agent.get("status") or "active").strip().lower() != "active"
                        or _team_dedicated(agent)):
                    raise ToolApprovalConflictError("Agent configuration changed or is unavailable")
                try:
                    if agent_config_hash(agent) != request.config_hash:
                        raise ToolApprovalConflictError("Agent configuration changed or is unavailable")
                except ToolApprovalConflictError:
                    raise
                except Exception as exc:
                    raise ToolApprovalConflictError("Agent configuration is unavailable") from exc
                try:
                    validate_approval(presented=binding, current=binding, expected_revision=expected_revision,
                                      status=request.status, expired=time.monotonic() >= request.expires_at)
                except ApprovalBindingError as exc:
                    raise ToolApprovalConflictError("external task approval changed or is unavailable") from exc
                if any(value <= datetime.now(timezone.utc) for value in deadlines):
                    raise ToolApprovalConflictError("external task deadline expired or unavailable")
                _resolve_request_locked(request, decision, record_event=False)
                result = {"requestId": request.request_id, "status": request.status, "decision": request.decision}
            finally:
                state_lock.release()
        finally:
            team_lock.release()
    _record_approval_event("tool.approval.resolved", request, outcome=request.status)
    return result


def authorize_or_wait(
    *,
    session_id: str,
    turn_id: str,
    agent_id: str,
    call_id: str,
    tool_name: str,
    tool_args: Mapping[str, Any],
    approval: str,
    risk: str,
    decision_fingerprint: str,
    config_revision: int,
    config_hash: str,
    permission_preset: str,
    cancel_checker: Callable[[], str] | None = None,
    timeout_seconds: float = DEFAULT_APPROVAL_TIMEOUT_SECONDS,
    external_task_id: str = "",
    external_arguments_json: str | None = None,
    external_execution_arguments_json: str | None = None,
) -> ToolApprovalOutcome:
    normalized_session = _required_identity(session_id, "sessionId")
    normalized_turn = _required_identity(turn_id, "turnId")
    normalized_agent = _required_identity(agent_id, "agentId")
    normalized_call = _required_identity(call_id, "callId")
    normalized_tool = _required_identity(tool_name, "toolName")
    if external_task_id:
        from core.web.services.external_agent.approval_binding import (
            ApprovalBindingError, external_session_task, freeze_arguments,
        )
        try:
            if (external_session_task(session_id=normalized_session, agent_id=normalized_agent) != external_task_id
                    or external_arguments_json is None or freeze_arguments(tool_args) != external_arguments_json
                    or external_execution_arguments_json is None
                    or freeze_arguments(json.loads(external_execution_arguments_json)) != external_execution_arguments_json):
                raise ApprovalBindingError("external approval context changed")
        except (ApprovalBindingError, ValueError, TypeError) as exc:
            raise ToolApprovalConflictError("external approval context is invalid") from exc
    normalized_approval = str(approval or "never").strip()
    normalized_risk = str(risk or "read").strip()
    # This native-only source reauthorization requires an actual per-call
    # operator decision. Other sessions and management actions retain policy.
    recovery_action = tool_args.get("action")
    exact_recovery_consent = False
    if normalized_tool == "personal_assistant_manage_tool" and recovery_action in ("reminder_handoff_recover", "authorization_recover"):
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        exact_recovery_consent = is_launcher_assistant_process()
    reminder_recovery = exact_recovery_consent and recovery_action == "reminder_handoff_recover"
    if reminder_recovery:
        from core.assistant_runtime.actions import reset_reminder_recovery_call
        reset_reminder_recovery_call()
    if exact_recovery_consent:
        normalized_approval = "always"
    if normalized_approval == "never":
        return ToolApprovalOutcome(True, "approval_not_required")
    normalized_permission_preset = str(permission_preset or "").strip()
    if normalized_permission_preset not in _VALID_PERMISSION_PRESETS:
        raise ToolApprovalError(
            f"unsupported Agent permission preset: {normalized_permission_preset or '<empty>'}"
        )
    try:
        normalized_config_revision = int(config_revision)
    except (TypeError, ValueError) as exc:
        raise ToolApprovalError("Agent configRevision is required") from exc
    normalized_config_hash = _required_identity(config_hash, "configHash")
    if normalized_config_revision < 1:
        raise ToolApprovalError("Agent configRevision is required")
    command_execution_hash = _command_execution_evidence_hash(normalized_tool, tool_args)
    if normalized_permission_preset == "full_access" and not exact_recovery_consent:
        # full_access 短路放行与 grant/auto_approved 同处一条 Windows 未验证
        # 沙箱链路：无一次性执行证据时沙箱门 fail-closed，短路会变成无出口
        # 死路。与既有两路径同口径签发；非沙箱受控命令在 _mint 内部无副作用。
        _mint_command_execution_evidence(
            session_id=normalized_session,
            turn_id=normalized_turn,
            call_id=normalized_call,
            tool_name=normalized_tool,
            command_execution_hash=command_execution_hash,
        )
        return ToolApprovalOutcome(True, "full_access_auto_approved")

    args_hash = _arguments_hash(tool_args)
    session_grant_scope = _session_grant_scope(
        normalized_tool, tool_args, args_hash, risk=normalized_risk
    )
    host_grant_scope = _url_host_scope(normalized_tool, tool_args)
    host_grant_key = _session_grant_key(host_grant_scope) if host_grant_scope else ""
    grant_key = (
        normalized_session,
        normalized_agent,
        normalized_config_revision,
        normalized_config_hash,
        normalized_tool,
        _session_grant_key(session_grant_scope),
    )
    native_management = False
    if normalized_tool == "personal_assistant_manage_tool":
        from core.web.services.local_assistant.consent import _native_launcher
        native_management = _native_launcher({"agentId": normalized_agent, "sessionId": normalized_session})
    grant_short_circuit = ""
    with _LOCK:
        # Assistant manage low-risk actions with an active delegation window
        # are executed directly; the tier table stays server-owned.
        if not exact_recovery_consent and not native_management and _assistant_action_window_remaining_seconds(normalized_agent, normalized_tool, tool_args) > 0:
            return ToolApprovalOutcome(True, "approved_for_action_window")
        if normalized_approval != "always":
            if grant_key in _SESSION_GRANTS:
                grant_short_circuit = "approved_for_session"
            elif (
                host_grant_key
                and (
                    normalized_session,
                    normalized_agent,
                    normalized_config_revision,
                    normalized_config_hash,
                    normalized_tool,
                    host_grant_key,
                )
                in _SESSION_GRANTS
            ):
                grant_short_circuit = "approved_for_session"
            elif (
                normalized_session,
                normalized_agent,
                normalized_config_revision,
                normalized_config_hash,
                normalized_tool,
                TOOL_LEVEL_SESSION_GRANT_KEY,
            ) in _SESSION_GRANTS:
                grant_short_circuit = "approved_for_session"
            elif _has_durable_grant(
                agent_id=normalized_agent,
                tool_name=normalized_tool,
                grant_key=_session_grant_key(session_grant_scope),
            ):
                grant_short_circuit = "approved_for_agent"
            elif host_grant_key and _has_durable_grant(
                agent_id=normalized_agent,
                tool_name=normalized_tool,
                grant_key=host_grant_key,
            ):
                grant_short_circuit = "approved_for_agent"

    if grant_short_circuit:
        # 会话/持久授权源自用户更早的显式批准：Windows 未验证沙箱下，被授权的
        # 本次执行同样需要一次性执行证据，否则「批准过」也会撞沙箱死路。
        _mint_command_execution_evidence(
            session_id=normalized_session,
            turn_id=normalized_turn,
            call_id=normalized_call,
            tool_name=normalized_tool,
            command_execution_hash=command_execution_hash,
        )
        return ToolApprovalOutcome(True, grant_short_circuit)

    if not exact_recovery_consent and _can_auto_approve(
        permission_preset=normalized_permission_preset,
        tool_name=normalized_tool,
        tool_args=tool_args,
        approval=normalized_approval,
        risk=normalized_risk,
    ):
        # 自动批（request_approval 档只读 git 观察是唯一放行面）与显式批准、
        # 授权短路同处一条 Windows 沙箱死路：无一次性证据时沙箱门 fail-closed
        # 拦截，自动批会无限重试、永无出口。签发与消费语义完全一致；_mint
        # 内部含 windows_offline_shell_unverified() 门，非 Windows 或非沙箱
        # 受控命令无副作用。白名单判定本身保持原样，不在此放松。
        _mint_command_execution_evidence(
            session_id=normalized_session,
            turn_id=normalized_turn,
            call_id=normalized_call,
            tool_name=normalized_tool,
            command_execution_hash=command_execution_hash,
        )
        return ToolApprovalOutcome(True, "auto_approved")
    request = _get_or_create_request(
        session_id=normalized_session,
        turn_id=normalized_turn,
        agent_id=normalized_agent,
        call_id=normalized_call,
        tool_name=normalized_tool,
        approval=normalized_approval,
        risk=normalized_risk,
        arguments_hash=args_hash,
        argument_summary=_argument_summary(normalized_tool, tool_args),
        session_grant_scope=session_grant_scope,
        session_grant_key=_session_grant_key(session_grant_scope),
        host_grant_scope=host_grant_scope or {},
        decision_fingerprint=str(decision_fingerprint or "").strip(),
        config_revision=normalized_config_revision,
        config_hash=normalized_config_hash,
        permission_preset=normalized_permission_preset,
        timeout_seconds=timeout_seconds,
        external_task_id=external_task_id,
        external_arguments_json=external_arguments_json or "",
        external_execution_arguments_json=external_execution_arguments_json or "",
        command_execution_hash=command_execution_hash,
    )
    if reminder_recovery:
        from core.assistant_runtime.actions import bind_reminder_recovery_request
        try:
            bind_reminder_recovery_request(request.public_projection(), dict(tool_args))
        except (ValueError, TypeError, KeyError, RuntimeError):
            with _LOCK:
                if request.status == "pending":
                    _resolve_request_locked(request, "cancel")
            raise ToolApprovalConflictError("Reminder recovery approval binding unavailable") from None
    while not request.event.wait(0.05):
        if callable(cancel_checker):
            try:
                cancel_reason = str(cancel_checker() or "").strip()
            except Exception:
                cancel_reason = ""
            if cancel_reason:
                cancelled_now = False
                with _LOCK:
                    if request.status == "pending":
                        _resolve_request_locked(request, "cancel")
                        cancelled_now = True
                if not cancelled_now:
                    # 请求在本分支与决议竞态窗口内已被外部终态化（例如用户
                    # 恰在取消判定时点了批准）：不得把已落账的决议吞成本分支
                    # 的取消文案，落到下方终态分发按真实状态返回。
                    break
                return ToolApprovalOutcome(
                    False,
                    "approval_cancelled",
                    f"[工具审批] 等待用户授权时已取消：{cancel_reason}",
                    request.request_id,
                )
        if time.monotonic() >= request.expires_at:
            expired_now = False
            with _LOCK:
                if request.status == "pending":
                    request.status = "expired"
                    request.decision = "cancel"
                    request.resolved_at = _utc_now()
                    if request.external_task_id:
                        request.external_arguments_json = ""
                        request.external_execution_arguments_json = ""
                    request.event.set()
                    expired_now = True
            if not expired_now:
                # 过期边界竞态（E3）：决议恰在过期判定的窗口内到达（如 accept
                # 先一步落账）。journal 已记 accepted 时按 timeout 拒绝并把
                # 「禁止以相同参数重试」文案发给用户，等于把用户刚做的批准
                # 吞掉；此处让位给下方终态分发按真实决议返回。
                break
            return ToolApprovalOutcome(
                False,
                "approval_timeout",
                (
                    "[工具审批] 等待用户授权超时，本次调用已按 fail-closed 拒绝执行"
                    "（审批等待超时，非用户拒绝）。允许以相同参数原样重发本调用，"
                    "重发会重新进入审批等待、再次逐次请求用户授权；"
                    "建议确认用户在场后再重发，或改用其他来源，"
                    "并以文本说明阻塞原因结束回合。"
                ),
                request.request_id,
            )

    if request.status == "accepted":
        if reminder_recovery:
            try:
                bind_reminder_recovery_request(request.public_projection(), dict(tool_args), accepted=True)
            except (ValueError, TypeError, KeyError, RuntimeError):
                raise ToolApprovalConflictError("Reminder recovery accepted preview changed") from None
        return ToolApprovalOutcome(True, "approved", request_id=request.request_id)
    if request.status == "accepted_for_session":
        return ToolApprovalOutcome(True, "approved_for_session", request_id=request.request_id)
    if request.status == "accepted_for_session_tool":
        return ToolApprovalOutcome(True, "approved_for_session", request_id=request.request_id)
    if request.status == "accepted_with_action_window":
        return ToolApprovalOutcome(True, "approved", request_id=request.request_id)
    if request.status == "accepted_always":
        return ToolApprovalOutcome(True, "approved_for_agent", request_id=request.request_id)
    if request.status == "declined":
        return ToolApprovalOutcome(
            False,
            "approval_declined",
            "[工具审批] 用户拒绝了本次工具调用。",
            request.request_id,
        )
    return ToolApprovalOutcome(
        False,
        "approval_cancelled",
        "[工具审批] 本次工具调用已取消。",
        request.request_id,
    )


def reset_tool_approval_state(*, clear_durable: bool = False) -> None:
    """Cancel live waiters and clear ephemeral session approvals.

    Durable agent grants are kept by default so process restarts and tests that
    only reset in-memory session state do not wipe permanent approvals.
    """

    from core.web.services.session.assistant_manage_policy import (
        reset_assistant_manage_action_windows,
    )

    with _LOCK:
        for request in _REQUESTS.values():
            if request.status == "pending":
                _resolve_request_locked(request, "cancel")
        _REQUESTS.clear()
        _REQUEST_IDS_BY_CALL.clear()
        _SESSION_GRANTS.clear()
    reset_assistant_manage_action_windows()
    if clear_durable:
        clear_durable_tool_approval_grants()


def clear_durable_tool_approval_grants(*, agent_id: str = "") -> int:
    """Remove durable grants for one agent or all agents. Returns removed count."""

    normalized_agent = str(agent_id or "").strip()
    agents = _agent_directory_agents(normalized_agent)
    removed = 0
    for agent in agents:
        policy = _agent_tool_policy(agent)
        grants = _approval_grant_records(policy, agent_id=str(agent.get("agentId") or ""))
        if not grants:
            continue
        updated_policy = _policy_without_approval_grants(policy)
        _update_agent_tool_policy(agent, updated_policy)
        removed += len(grants)
    return removed


def list_durable_tool_approval_grants(*, agent_id: str = "") -> list[dict[str, Any]]:
    """Return durable grant projections (for diagnostics / future settings UI)."""

    normalized_agent = str(agent_id or "").strip()
    records: list[dict[str, Any]] = []
    for agent in _agent_directory_agents(normalized_agent):
        records.extend(
            _approval_grant_records(
                _agent_tool_policy(agent),
                agent_id=str(agent.get("agentId") or ""),
            )
        )
    records.sort(
        key=lambda item: (
            str(item.get("createdAt") or ""),
            str(item.get("agentId") or ""),
            str(item.get("toolName") or ""),
        )
    )
    return [dict(item) for item in records]


# b3 一键「本会话信任开发操作」的工具面：execute/write 类非阻断风险开发工具
# （沙箱受控 shell 族 + 工作区文件写入族）。CUA、network/destructive 红线
# 工具永不入包；包内授权与单工具 acceptForSessionTool 完全同键同失效语义。
_SESSION_DEV_TOOL_BUNDLE_TOOLS = frozenset(_SANDBOX_CONTAINED_TOOLS | _WORKSPACE_PATH_TOOLS)


def grant_session_development_tool_bundle(session_id: str, request_id: str) -> dict[str, Any]:
    """One click trusts the execute/write development tools for this session.

    以当前 pending 请求冻结的 session/agent/config 身份为唯一边界：先按单工具
    ``acceptForSessionTool`` 终态化本请求（同键授权 + 一次性执行证据签发 +
    唤醒等待方），再对包内其余工具逐个落 ``TOOL_LEVEL_SESSION_GRANT_KEY``。
    不新增任何授权机制、存储或失效语义；CUA/network/destructive 请求与
    always 钉死的请求在这里同样被拒，红线原样生效。
    """

    normalized_session = _required_identity(session_id, "sessionId")
    normalized_request = _required_identity(request_id, "requestId")
    with _LOCK:
        request = _REQUESTS.get(normalized_request)
        if request is None or request.session_id != normalized_session:
            raise ToolApprovalNotFoundError(
                f"tool approval request does not exist in the named session: {normalized_request}"
            )
        if request.status != "pending":
            raise ToolApprovalConflictError(
                f"tool approval request is already {request.status}: {request.request_id}"
            )
        if request.tool_name not in _SESSION_DEV_TOOL_BUNDLE_TOOLS:
            raise ToolApprovalConflictError(
                "development tool bundle is only available for execute/write development tools"
            )
        ineligibility = _tool_level_session_grant_ineligibility(request)
        if ineligibility:
            raise ToolApprovalConflictError(
                f"tool-level session grant is not allowed for this request: {ineligibility}"
            )
        _resolve_request_locked(request, "acceptForSessionTool")
        granted_tools = [request.tool_name]
        for tool_name in sorted(_SESSION_DEV_TOOL_BUNDLE_TOOLS - {request.tool_name}):
            _SESSION_GRANTS.add(
                (
                    request.session_id,
                    request.agent_id,
                    request.config_revision,
                    request.config_hash,
                    tool_name,
                    TOOL_LEVEL_SESSION_GRANT_KEY,
                )
            )
            granted_tools.append(tool_name)
    return {
        "sessionId": normalized_session,
        "requestId": request.request_id,
        "grantedTools": granted_tools,
        "request": request.public_projection(),
    }


def _get_or_create_request(
    *,
    session_id: str,
    turn_id: str,
    agent_id: str,
    call_id: str,
    tool_name: str,
    approval: str,
    risk: str,
    arguments_hash: str,
    argument_summary: dict[str, Any],
    session_grant_scope: dict[str, Any],
    session_grant_key: str,
    host_grant_scope: dict[str, Any],
    decision_fingerprint: str,
    config_revision: int,
    config_hash: str,
    permission_preset: str,
    timeout_seconds: float,
    external_task_id: str = "",
    external_arguments_json: str = "",
    external_execution_arguments_json: str = "",
    command_execution_hash: str = "",
) -> _ApprovalRequest:
    key = (session_id, turn_id, call_id)
    with _LOCK:
        existing_id = _REQUEST_IDS_BY_CALL.get(key)
        if existing_id:
            existing = _REQUESTS.get(existing_id)
            if existing is None:
                raise ToolApprovalConflictError("tool approval request index is stale")
            if (
                existing.agent_id != agent_id
                or existing.tool_name != tool_name
                or existing.arguments_hash != arguments_hash
                or existing.decision_fingerprint != decision_fingerprint
                or existing.config_revision != config_revision
                or existing.config_hash != config_hash
                or existing.permission_preset != permission_preset
                or existing.external_task_id != external_task_id
                or existing.external_arguments_json != external_arguments_json
                or existing.external_execution_arguments_json != external_execution_arguments_json
            ):
                raise ToolApprovalConflictError("callId was reused with different approval facts")
            if existing.status == "expired":
                # 审批超时（timeout_rejected 类别）≠ 用户主动拒绝（user_denied）。
                # 超时只否决当次调用：同参原样重发允许重新进入逐次审批等待。
                # 重开不绕过任何授权检查——本函数只在全部冻结事实（tool、参数
                # 哈希、指纹、config 身份）完全一致时才触达此分支，自动批准链
                # 与授权守卫在调用方依旧先行；user_denied（declined）及取消等
                # 其余终态维持禁同参重试。
                existing.status = "pending"
                existing.decision = ""
                existing.resolved_at = ""
                existing.expires_at = time.monotonic() + max(0.1, float(timeout_seconds))
                existing.event.clear()
                _record_approval_event("tool.approval.rerequested", existing, outcome="pending")
            return existing
        request = _ApprovalRequest(
            request_id=f"approval-{uuid4().hex}",
            session_id=session_id,
            turn_id=turn_id,
            agent_id=agent_id,
            call_id=call_id,
            tool_name=tool_name,
            approval=approval,
            risk=risk,
            arguments_hash=arguments_hash,
            argument_summary=argument_summary,
            session_grant_scope=session_grant_scope,
            session_grant_key=session_grant_key,
            host_grant_scope=host_grant_scope or {},
            decision_fingerprint=decision_fingerprint,
            config_revision=config_revision,
            config_hash=config_hash,
            permission_preset=permission_preset,
            created_at=_utc_now(),
            expires_at=time.monotonic() + max(0.1, float(timeout_seconds)),
            external_task_id=external_task_id,
            external_arguments_json=external_arguments_json,
            external_execution_arguments_json=external_execution_arguments_json,
            command_execution_hash=command_execution_hash,
        )
        _REQUESTS[request.request_id] = request
        _REQUEST_IDS_BY_CALL[key] = request.request_id
        _prune_requests_locked()
        _record_approval_event("tool.approval.requested", request, outcome="pending")
        return request


def _get_request(session_id: str, request_id: str) -> _ApprovalRequest:
    normalized_session = _required_identity(session_id, "sessionId")
    normalized_request = _required_identity(request_id, "requestId")
    with _LOCK:
        request = _REQUESTS.get(normalized_request)
        if request is None or request.session_id != normalized_session:
            raise ToolApprovalNotFoundError(f"tool approval request not found: {normalized_request}")
        return request


def _resolve_request_locked(request: _ApprovalRequest, decision: str, *, record_event: bool = True) -> None:
    if decision == "acceptAlways":
        _add_durable_grant(
            agent_id=request.agent_id,
            tool_name=request.tool_name,
            grant_key=request.session_grant_key,
            scope=dict(request.session_grant_scope),
            source_session_id=request.session_id,
            source_request_id=request.request_id,
            expected_config_revision=request.config_revision,
        )
        if request.host_grant_scope:
            # One explicit always-approval on a URL tool authorizes its host.
            _add_durable_grant(
                agent_id=request.agent_id,
                tool_name=request.tool_name,
                grant_key=_session_grant_key(request.host_grant_scope),
                scope=dict(request.host_grant_scope),
                source_session_id=request.session_id,
                source_request_id=request.request_id,
                expected_config_revision=request.config_revision,
            )
    request.decision = decision
    request.resolved_at = _utc_now()
    if decision == "accept":
        request.status = "accepted"
    elif decision == "acceptForSession":
        request.status = "accepted_for_session"
        _SESSION_GRANTS.add(
            (
                request.session_id,
                request.agent_id,
                request.config_revision,
                request.config_hash,
                request.tool_name,
                request.session_grant_key,
            )
        )
    elif decision == "acceptForSessionTool":
        # One approval, every call of this tool for the rest of the session
        # (still bound to session + agent + frozen config identity).
        request.status = "accepted_for_session_tool"
        _SESSION_GRANTS.add(
            (
                request.session_id,
                request.agent_id,
                request.config_revision,
                request.config_hash,
                request.tool_name,
                TOOL_LEVEL_SESSION_GRANT_KEY,
            )
        )
    elif decision == "acceptWithActionWindow":
        # Low-risk assistant manage action: approve this call and open the
        # time-boxed delegation window for the same action class.
        request.status = "accepted_with_action_window"
        action = _assistant_manage_action_for_request(request)
        if action is not None:
            grant_assistant_action_window(agent_id=request.agent_id, action=action)
    elif decision == "acceptAlways":
        request.status = "accepted_always"
        # Also warm the current-process session cache for immediate reuse.
        _SESSION_GRANTS.add(
            (
                request.session_id,
                request.agent_id,
                request.config_revision,
                request.config_hash,
                request.tool_name,
                request.session_grant_key,
            )
        )
        if request.host_grant_scope:
            _SESSION_GRANTS.add(
                (
                    request.session_id,
                    request.agent_id,
                    request.config_revision,
                    request.config_hash,
                    request.tool_name,
                    _session_grant_key(request.host_grant_scope),
                )
            )
    elif decision == "decline":
        request.status = "declined"
    else:
        request.status = "cancelled"
    if (
        decision in {"accept", "acceptForSession", "acceptForSessionTool", "acceptAlways"}
        and not request.external_task_id
    ):
        # 「审批即证据」：操作者显式批准的沙箱受控命令在批准落账时签发一次性
        # 执行证据；拒绝/取消/过期路径绝不签发。外部任务批准的执行不在本进程
        # 沙箱链路，不签发。
        _mint_command_execution_evidence(
            session_id=request.session_id,
            turn_id=request.turn_id,
            call_id=request.call_id,
            tool_name=request.tool_name,
            command_execution_hash=request.command_execution_hash,
        )
    if request.external_task_id:
        request.external_arguments_json = ""
        request.external_execution_arguments_json = ""
    request.event.set()
    if record_event:
        _record_approval_event("tool.approval.resolved", request, outcome=request.status)


def _has_durable_grant(*, agent_id: str, tool_name: str, grant_key: str) -> bool:
    try:
        agents = _canonical_agent_configs(agent_id)
        if not agents:
            return False
        return any(
            record["toolName"] == tool_name and record["grantKey"] == grant_key
            for record in _approval_grant_records(
                _agent_tool_policy(agents[0]),
                agent_id=agent_id,
            )
        )
    except Exception:
        # A storage/read failure never upgrades a call; it falls back to asking.
        return False


def _add_durable_grant(
    *,
    agent_id: str,
    tool_name: str,
    grant_key: str,
    scope: Mapping[str, Any],
    source_session_id: str,
    source_request_id: str,
    expected_config_revision: int,
) -> None:
    """Persist a durable tool grant on the Agent ToolPolicy.

    Approval requests freeze the turn's configRevision. The first ``acceptAlways``
    in a turn already bumps the Agent revision, so later always-grants must merge
    onto the live Agent and retry once on optimistic-lock conflicts instead of
    failing closed with a stale request revision.
    """

    from core.web.services import agent_directory_service

    last_conflict: Exception | None = None
    # Attempt 1 uses live Agent state (not the frozen request revision).
    # Attempt 2 re-reads after a concurrent config bump (common mid-turn always chain).
    for attempt in range(2):
        agents = _canonical_agent_configs(agent_id)
        if not agents:
            raise ToolApprovalConflictError(f"Agent configuration not found: {agent_id}")
        agent = agents[0]
        try:
            live_revision = max(0, int(agent.get("configRevision") or 0))
        except (TypeError, ValueError):
            live_revision = 0
        # Prefer live revision; fall back to the request hint only when live is missing.
        write_revision = live_revision if live_revision > 0 else int(expected_config_revision)
        policy = _agent_tool_policy(agent)
        records = _approval_grant_records(
            policy,
            agent_id=agent_id,
            tool_name=tool_name,
        )
        existing = next(
            (
                item
                for item in records
                if item["grantKey"] == grant_key
            ),
            None,
        )
        record = {
            "agentId": agent_id,
            "toolName": tool_name,
            "grantKey": grant_key,
            "scope": dict(scope or {}),
            "createdAt": str((existing or {}).get("createdAt") or "").strip() or _utc_now(),
            "updatedAt": _utc_now(),
            "sourceSessionId": source_session_id,
            "sourceRequestId": source_request_id,
        }
        records = [
            item
            for item in records
            if item["grantKey"] != grant_key
        ]
        records.append(record)
        records.sort(
            key=lambda item: (
                str(item.get("updatedAt") or item.get("createdAt") or ""),
                str(item.get("grantKey") or ""),
            )
        )
        records = records[-MAX_DURABLE_GRANTS_PER_TOOL:]
        updated_policy = _policy_with_tool_approval_grants(
            policy,
            tool_name=tool_name,
            records=records,
        )
        try:
            _update_agent_tool_policy(
                agent,
                updated_policy,
                expected_config_revision=write_revision,
            )
            return
        except ToolApprovalError:
            raise
        except Exception as exc:
            if isinstance(exc, agent_directory_service.AgentNotFoundError):
                raise ToolApprovalConflictError(str(exc)) from exc
            if isinstance(exc, agent_directory_service.AgentStateConflictError):
                last_conflict = exc
                if attempt == 0:
                    continue
                raise ToolApprovalConflictError(str(exc)) from exc
            raise ToolApprovalError(
                "Unable to persist durable approval in Agent ToolPolicy."
            ) from exc
    if last_conflict is not None:
        raise ToolApprovalConflictError(str(last_conflict)) from last_conflict
    raise ToolApprovalConflictError(
        f"Unable to persist durable approval for agent: {agent_id}"
    )


def _agent_directory_agents(agent_id: str = "") -> list[dict[str, Any]]:
    return _canonical_agent_configs(agent_id)


def _canonical_agent_configs(agent_id: str = "") -> list[dict[str, Any]]:
    """Read canonical Agent config without runtime/effective-policy projection."""

    from core.web.services import agent_directory_service

    normalized_agent = str(agent_id or "").strip()
    with agent_directory_service._STATE_LOCK:
        state = agent_directory_service.load_state()
        raw_agents = [
            item
            for item in list(state.get("agents") or [])
            if isinstance(item, dict)
            and (
                not normalized_agent
                or str(item.get("agentId") or "").strip() == normalized_agent
            )
        ]
        policies = agent_directory_service._tool_policies(state)
        snapshots: list[dict[str, Any]] = []
        for raw_agent in raw_agents:
            policy_id = (
                str(
                    raw_agent.get("toolPolicyId")
                    or agent_directory_service.DEFAULT_TOOL_POLICY_ID
                ).strip()
                or agent_directory_service.DEFAULT_TOOL_POLICY_ID
            )
            raw_policy = raw_agent.get("toolPolicy")
            if not isinstance(raw_policy, dict):
                raw_policy = policies.get(policy_id)
            snapshots.append(
                {
                    "agentId": str(raw_agent.get("agentId") or "").strip(),
                    "configRevision": int(raw_agent.get("configRevision") or 0),
                    "configHash": str(raw_agent.get("configHash") or "").strip(),
                    "toolPolicyId": policy_id,
                    "toolPolicy": deepcopy(
                        agent_directory_service.normalize_tool_policy(
                            raw_policy if isinstance(raw_policy, dict) else {},
                            policy_id,
                        )
                    ),
                }
            )
    return snapshots


def _agent_tool_policy(agent: Mapping[str, Any]) -> dict[str, Any]:
    policy = agent.get("toolPolicy")
    return dict(policy) if isinstance(policy, dict) else {}


def _approval_grant_records(
    policy: Mapping[str, Any],
    *,
    agent_id: str,
    tool_name: str = "",
) -> list[dict[str, Any]]:
    rules = policy.get("perToolRules")
    if not isinstance(rules, dict):
        return []
    records: list[dict[str, Any]] = []
    normalized_filter = str(tool_name or "").strip()
    for rule_tool_name, raw_rule in rules.items():
        normalized_tool = str(rule_tool_name or "").strip()
        if normalized_filter and normalized_tool != normalized_filter:
            continue
        if not normalized_tool or not isinstance(raw_rule, dict):
            continue
        raw_grants = raw_rule.get("approvalGrants")
        if not isinstance(raw_grants, list):
            continue
        for item in raw_grants:
            if not isinstance(item, dict):
                continue
            grant_key = str(item.get("grantKey") or "").strip()
            if not grant_key:
                continue
            records.append(
                {
                    "agentId": agent_id,
                    "toolName": normalized_tool,
                    "grantKey": grant_key,
                    "scope": (
                        dict(item.get("scope"))
                        if isinstance(item.get("scope"), dict)
                        else {}
                    ),
                    "createdAt": str(item.get("createdAt") or "").strip(),
                    "updatedAt": str(item.get("updatedAt") or "").strip(),
                    "sourceSessionId": str(item.get("sourceSessionId") or "").strip(),
                    "sourceRequestId": str(item.get("sourceRequestId") or "").strip(),
                }
            )
    return records


def _policy_with_tool_approval_grants(
    policy: Mapping[str, Any],
    *,
    tool_name: str,
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    updated_policy = dict(policy)
    updated_rules = {
        str(tool_name): dict(rule) if isinstance(rule, dict) else {}
        for tool_name, rule in dict(policy.get("perToolRules") or {}).items()
    }
    rule = updated_rules.setdefault(tool_name, {})
    rule["approvalGrants"] = [
        {
            key: item[key]
            for key in (
                "grantKey",
                "scope",
                "createdAt",
                "updatedAt",
                "sourceSessionId",
                "sourceRequestId",
            )
        }
        for item in records
    ]
    updated_policy["perToolRules"] = updated_rules
    return updated_policy


def _policy_without_approval_grants(policy: Mapping[str, Any]) -> dict[str, Any]:
    updated_policy = dict(policy)
    updated_rules = {
        str(tool_name): dict(rule) if isinstance(rule, dict) else {}
        for tool_name, rule in dict(policy.get("perToolRules") or {}).items()
    }
    for rule in updated_rules.values():
        rule.pop("approvalGrants", None)
    updated_policy["perToolRules"] = updated_rules
    return updated_policy


def _update_agent_tool_policy(
    agent: Mapping[str, Any],
    policy: dict[str, Any],
    *,
    expected_config_revision: int | None = None,
) -> dict[str, Any]:
    from core.web.services import agent_directory_service

    current_policy = _agent_tool_policy(agent)
    policy_id = (
        str(
            agent.get("toolPolicyId")
            or current_policy.get("policyId")
            or agent_directory_service.DEFAULT_TOOL_POLICY_ID
        ).strip()
        or agent_directory_service.DEFAULT_TOOL_POLICY_ID
    )
    if policy_id == agent_directory_service.DEFAULT_TOOL_POLICY_ID:
        policy_id = f"tool-{str(agent.get('agentId') or '').strip()}"
        current_policy = agent_directory_service.normalize_tool_policy(
            {**current_policy, "policyId": policy_id},
            policy_id,
        )
        policy = agent_directory_service.normalize_tool_policy(
            {**policy, "policyId": policy_id},
            policy_id,
        )
    revision = (
        int(expected_config_revision)
        if expected_config_revision is not None
        else int(agent.get("configRevision") or 0)
    )
    return agent_directory_service.update_agent_instance(
        str(agent.get("agentId") or ""),
        tool_policy=policy,
        expected_config_revision=revision,
        expected_tool_policy_fingerprint=agent_directory_service.tool_policy_fingerprint(
            current_policy
        ),
    )


# Read-only git subcommands that observe the workspace without mutating it.
# Used under request_approval so shell-backed `git status|branch|log|…` does not
# force a user prompt when dedicated git tools would not.
_SAFE_READONLY_GIT_SUBCOMMANDS = frozenset(
    {
        "status",
        "branch",
        "log",
        "show",
        "diff",
        "rev-parse",
        "rev-list",
        "ls-files",
        "ls-tree",
        "describe",
        "tag",
        "remote",
        "stash",
        "blame",
        "shortlog",
        "whatchanged",
        "name-rev",
        "cat-file",
        "config",
        "version",
        "help",
    }
)
_SAFE_READONLY_GIT_STASH_ACTIONS = frozenset({"list", "show"})
_SAFE_READONLY_GIT_REMOTE_ACTIONS = frozenset({"", "-v", "--verbose", "show", "get-url"})
_SAFE_READONLY_GIT_CONFIG_ACTIONS = frozenset({"--get", "--get-all", "--list", "-l", "--get-regexp"})
_UNSAFE_GIT_FLAG_TOKENS = frozenset(
    {
        "--exec",
        "--upload-pack",
        "--receive-pack",
        "-c",
    }
)


def _cli_command_text(tool_args: Mapping[str, Any]) -> str:
    return str(tool_args.get("cmd") or tool_args.get("command") or "").strip()


def _is_safe_readonly_git_cli(tool_args: Mapping[str, Any]) -> bool:
    """True for single-shot read-only git observation commands (no shell chaining)."""

    command = _cli_command_text(tool_args)
    if not command:
        return False
    # Reject shell metacharacters that can chain/write beyond a pure git read.
    if re.search(r"[|;&><`$]|&&|\|\|", command):
        return False
    try:
        parts = [part for part in re.split(r"\s+", command) if part]
    except Exception:
        return False
    if len(parts) < 2:
        return False
    head = parts[0].strip().lower().replace("\\", "/")
    executable = head.rsplit("/", 1)[-1]
    if executable not in {"git", "git.exe"}:
        return False
    # Drop global git options before the subcommand: git -C . status
    index = 1
    while index < len(parts):
        token = parts[index]
        lowered = token.lower()
        if lowered in _UNSAFE_GIT_FLAG_TOKENS:
            return False
        if lowered in {"-c", "-C"}:
            index += 2
            continue
        if lowered.startswith("-"):
            # Other global flags (e.g. --no-pager) are observational.
            index += 1
            continue
        break
    if index >= len(parts):
        return False
    subcommand = parts[index].strip().lower()
    if subcommand not in _SAFE_READONLY_GIT_SUBCOMMANDS:
        return False
    rest = [part.lower() for part in parts[index + 1 :]]
    if subcommand == "stash":
        action = rest[0] if rest else "list"
        return action in _SAFE_READONLY_GIT_STASH_ACTIONS
    if subcommand == "remote":
        action = rest[0] if rest else ""
        return action in _SAFE_READONLY_GIT_REMOTE_ACTIONS
    if subcommand == "config":
        if not rest:
            return False
        return rest[0] in _SAFE_READONLY_GIT_CONFIG_ACTIONS
    if subcommand == "tag" and any(token in {"-d", "--delete", "-a", "-m", "-f", "--force"} for token in rest):
        return False
    return True


def _command_execution_evidence_hash(tool_name: str, tool_args: Mapping[str, Any]) -> str:
    """Server-side execution hash for sandbox-contained shell commands, else ""."""

    if tool_name not in _SANDBOX_CONTAINED_TOOLS:
        return ""
    command = _cli_command_text(tool_args)
    if not command:
        return ""
    from core.web.services.session.execution_evidence import command_execution_hash

    return command_execution_hash(command)


def _mint_command_execution_evidence(
    *,
    session_id: str,
    turn_id: str,
    call_id: str,
    tool_name: str,
    command_execution_hash: str,
) -> None:
    """Mint one-shot execution evidence for an operator-approved shell command.

    只有当前宿主的沙箱门确实会拦截（Windows 原生离线隔离未验证）时才需要证据：
    其他平台沙箱自身就是执行边界，签发无意义。任何签发失败都不升级授权——
    缺证据时沙箱门维持 fail-closed 拦截。
    """

    if not command_execution_hash or tool_name not in _SANDBOX_CONTAINED_TOOLS:
        return
    try:
        from core.infrastructure.codex_cli_sandbox import windows_offline_shell_unverified

        if not windows_offline_shell_unverified():
            return
        from core.web.services.session.execution_evidence import record_execution_evidence

        record_execution_evidence(
            session_id=session_id,
            turn_id=turn_id,
            call_id=call_id,
            command_hash=command_execution_hash,
        )
    except Exception:
        return


def _sandbox_containment_unverified_for_current_runtime() -> bool:
    """True when the live host cannot prove sandboxed shell containment.

    MXC 后端成立时（executor 1.0.x 在位、probe 通过、运行时自验证
    workspace 写 + 出站必拒通过），``workspace_write`` 的沙箱包含前提
    真实成立，auto_review 档 ``_SANDBOX_CONTAINED_TOOLS`` 的静默自动批
    随之恢复；MXC 不可用/被禁用/自验证失败时维持 Windows 原状（弹卡 +
    证据链）。``windows_offline_shell_unverified`` 内部即含该 MXC 判定；
    探测失败从不静默自动批准执行，宁可多问一次。
    """

    try:
        from core.infrastructure.codex_cli_sandbox import windows_offline_shell_unverified

        return bool(windows_offline_shell_unverified())
    except Exception:
        # 探测失败从不静默自动批准执行；宁可多问一次。
        return True


def _can_auto_approve(
    *,
    permission_preset: str,
    tool_name: str,
    tool_args: Mapping[str, Any],
    approval: str,
    risk: str,
) -> bool:
    if permission_preset == "full_access":
        return True
    if approval == "always" or risk in {"network", "destructive"}:
        return False
    # request_approval still prompts for general shell/execute work, but pure
    # read-only git observation matches the preset copy ("ask for high-risk")
    # and avoids regressing dedicated git-tool workflows when models use cli_tool.
    if permission_preset == "request_approval":
        return tool_name in {"cli_tool", "exec_command"} and _is_safe_readonly_git_cli(tool_args)
    if tool_name in _SANDBOX_CONTAINED_TOOLS:
        # Silent auto-approval is premised on the call being sandbox-contained.
        # On a host where native offline containment is unverified (Windows),
        # that premise is false: the call must reach a real operator decision
        # instead of silently passing into an executor that will fail closed.
        return not _sandbox_containment_unverified_for_current_runtime()
    if tool_name in _WORKSPACE_PATH_TOOLS:
        return _workspace_path_call_is_contained(tool_name, tool_args)
    return False


def _workspace_path_call_is_contained(tool_name: str, tool_args: Mapping[str, Any]) -> bool:
    try:
        from tools.shell_tools import _get_workspace_root

        workspace_root = _get_workspace_root().resolve()
        if tool_name == "apply_patch_tool":
            cwd = Path(str(tool_args.get("cwd") or ".").strip() or ".")
            base = cwd.resolve() if cwd.is_absolute() else (workspace_root / cwd).resolve()
            targets = [
                (base / str(match.group("path") or "").strip()).resolve()
                for match in _PATCH_TARGET_PATTERN.finditer(str(tool_args.get("patch_text") or ""))
                if str(match.group("path") or "").strip()
            ]
            return bool(targets) and base.is_relative_to(workspace_root) and all(
                target.is_relative_to(workspace_root) for target in targets
            )
        raw_path = str(tool_args.get("file_path") or "").strip()
        if not raw_path:
            return False
        candidate = Path(raw_path)
        if candidate.is_absolute():
            return False
        parts = candidate.parts
        if parts and parts[0].lower() == "workspace":
            candidate = Path(*parts[1:])
        return (workspace_root / candidate).resolve().is_relative_to(workspace_root)
    except Exception:
        return False


def _arguments_hash(tool_args: Mapping[str, Any]) -> str:
    payload = {
        str(key): value
        for key, value in dict(tool_args or {}).items()
        if str(key) != "_cancel_checker"
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _argument_summary(tool_name: str, tool_args: Mapping[str, Any]) -> dict[str, Any]:
    args = dict(tool_args or {})
    summary: dict[str, Any] = {
        "argumentKeys": sorted(str(key) for key in args if str(key) != "_cancel_checker")[:24],
    }
    if tool_name == "desktop_control_tool":
        from core.web.services.desktop_control_access import approval_preview
        return {**summary, "desktop": approval_preview(args)}
    if tool_name == "personal_assistant_manage_tool":
        return {**summary, **_assistant_management_summary(args)}
    if tool_name in {"cli_tool", "exec_command"}:
        command = str(args.get("cmd") or args.get("command") or "").strip()
        if command:
            summary["commandPreview"] = command[:500]
            summary["commandTruncated"] = len(command) > 500
        cwd = str(args.get("cwd") or "").strip()
        if cwd:
            summary["cwdPreview"] = cwd[:300]
            summary["cwdTruncated"] = len(cwd) > 300
    if tool_name == "write_stdin":
        terminal_session_id = str(
            args.get("session_id") or args.get("terminal_session_id") or ""
        ).strip()
        chars = str(args.get("chars") or "")
        if terminal_session_id:
            summary["terminalSessionId"] = terminal_session_id[:160]
        summary["stdinPreview"] = chars[:500]
        summary["stdinTruncated"] = len(chars) > 500
        summary["stdinChars"] = len(chars)
    path = str(args.get("file_path") or "").strip()
    if path:
        summary["pathPreview"] = path[:300]
        summary["pathTruncated"] = len(path) > 300
    return summary


def _team_run_approval_summary(args: Mapping[str, Any]) -> dict[str, Any]:
    from core.infrastructure.native_runtime import is_launcher_assistant_process
    from core.web.services.local_assistant.management_approval import parse_arguments

    action = {"assistantAction": "team_run"}
    try:
        if set(args) - {"action", "arguments_json", "_cancel_checker"}:
            raise ValueError("Invalid team run call")
        values = parse_arguments(args.get("arguments_json"))
        launcher = is_launcher_assistant_process()
        project_id = None
        if launcher:
            from core.web.services.external_management.contracts import TeamRun

            project_id = values.pop("project_id")
            request_id = values.pop("request_id")
            if (not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", project_id)
                    or not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", request_id)):
                raise ValueError("Invalid team run identity")
            spec = TeamRun.model_validate(values)
            blueprint = spec.blueprint
        else:
            from core.web.services.team_workflow.one_shot import TeamRunArguments

            spec = TeamRunArguments.model_validate(values)
            request_id, blueprint = spec.request_id, None
        goal = " ".join(spec.goal.split())
        if not spec.name.strip() or not goal:
            raise ValueError("Missing team name or goal")
        targets = {"request_id": request_id}
        if project_id is not None:
            targets["project_id"] = project_id
        plan: dict[str, Any] = {"goalPreview": goal[:160].rstrip(), "startsImmediately": True,
                               "automaticRecovery": False, "localIntegration": False}
        if blueprint is None:
            targets.update(name=" ".join(spec.name.split())[:120], template_id=spec.template_id)
            plan.update(memberCount=4, workflow="planner, developer_a, developer_b, reviewer")
        else:
            from core.web.services.external_management.team_blueprint_contracts import member_configuration

            targets["name"] = spec.name.strip()
            members = []
            for member in blueprint.members:
                config = member_configuration(member.model_dump())
                policy = config["tool_policy"]
                members.append({
                    "memberKey": member.member_key, "displayName": config["display_name"], "role": member.role,
                    "modelId": config["llm_bindings"]["dialogue"]["modelId"], "capabilityPreset": member.capability_preset,
                    "tools": policy["allowedTools"], "permissionPreset": config["permission_preset"],
                    "maxCallsPerTurn": policy["maxCallsPerTurn"], "approvalOverrides": policy.get("approvalOverrides", {}),
                })
            visible_texts = [spec.name, goal, *(item[key] for item in members for key in ("displayName", "role", "modelId"))]
            if any(category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for value in visible_texts for char in value):
                raise ValueError("Team run preview contains undisplayable text")
            plan.update(blueprintVersion=blueprint.version, memberCount=len(members), members=members,
                        workflow=" → ".join(item["role"] for item in members))
        return {**action, "assistantTargets": targets, "assistantPlan": plan, "assistantDetailsOmitted": True}
    except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
        return {**action, "assistantArgumentsInvalid": True}


def _assistant_management_summary(args: Mapping[str, Any]) -> dict[str, Any]:
    """Approval-only projection; never expose nested prompt/policy values."""
    action = args.get("action")
    if isinstance(args.get("arguments_json"), Mapping):
        from core.web.services.local_assistant.management_approval import management_arguments_json
        try:
            args = {**args, "arguments_json": management_arguments_json(args["arguments_json"])}
        except ValueError:
            return {"assistantArgumentsInvalid": True}
    from core.assistant_runtime.conversations.actions import contracts as conversation_contracts
    if isinstance(action, str) and action in conversation_contracts():
        try:
            if set(args) - {"action", "arguments_json", "_cancel_checker"}:
                raise ValueError("Invalid conversation management call")
            from core.web.services.local_assistant.management_approval import parse_arguments
            from core.assistant_runtime.conversations.actions import approval_summary
            return approval_summary(action, parse_arguments(args.get("arguments_json")))
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if action == "team_run":
        return _team_run_approval_summary(args)
    from core.assistant_runtime.provider_approval import PROVIDER_APPROVAL_ACTIONS
    if isinstance(action, str) and action in PROVIDER_APPROVAL_ACTIONS:
        try:
            if set(args) - {"action", "arguments_json", "_cancel_checker"}:
                raise ValueError("Invalid provider management call")
            from core.web.services.local_assistant.management_approval import parse_arguments
            from core.assistant_runtime.provider_approval import provider_approval_summary
            return provider_approval_summary(action, parse_arguments(args.get("arguments_json")))
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    from core.assistant_runtime.autonomy_approval import AUTONOMY_ACTIONS
    if isinstance(action, str) and action in AUTONOMY_ACTIONS:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
        try:
            def unique_goal_arguments(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("Duplicate delegation argument")
                    result[key] = value
                return result
            raw = args.get("arguments_json")
            values = json.loads(raw, object_pairs_hook=unique_goal_arguments) if isinstance(raw, str) and len(raw) <= 16000 else None
            if not isinstance(values, dict):
                raise ValueError("Invalid delegation arguments")
            from core.assistant_runtime.autonomy_approval import approval_summary
            return approval_summary(action, values)
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    from core.assistant_runtime.platform_approval import PLATFORM_MANAGEMENT_ACTIONS
    if isinstance(action, str) and action in PLATFORM_MANAGEMENT_ACTIONS:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if is_launcher_assistant_process():
            try:
                raw = args.get("arguments_json")
                def unique(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise ValueError("Duplicate platform argument")
                        result[key] = value
                    return result
                values = json.loads(raw, object_pairs_hook=unique) if isinstance(raw, str) and len(raw) <= 2 * 1024 * 1024 else None
                if not isinstance(values, dict):
                    raise ValueError("Invalid platform management arguments")
                from core.assistant_runtime.platform_approval import platform_management_approval_summary
                return platform_management_approval_summary(action, values)
            except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
                return {"assistantAction": action, "assistantArgumentsInvalid": True}
    from core.infrastructure.native_runtime import is_launcher_assistant_process
    if action in {"agent_purge", "agent_purge_batch"} or action == "agent_archive" and is_launcher_assistant_process():
        if not is_launcher_assistant_process():
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
        try:
            raw = args.get("arguments_json")
            from core.web.services.local_assistant.management_approval import parse_arguments
            values = parse_arguments(raw)
            if not isinstance(values, dict):
                raise ValueError("Invalid Agent cleanup arguments")
            from core.assistant_runtime.actions import (agent_archive_approval_summary, agent_purge_approval_summary,
                agent_purge_batch_approval_summary)
            summary = {"agent_archive": agent_archive_approval_summary, "agent_purge": agent_purge_approval_summary,
                "agent_purge_batch": agent_purge_batch_approval_summary}[action]
            return summary(values)
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if isinstance(action, str) and action in {"preference_proposal_accept", "preference_proposal_reject"}:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if is_launcher_assistant_process():
            try:
                raw = args.get("arguments_json")
                values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
                if not isinstance(values, dict):
                    raise ValueError("Invalid preference decision arguments")
                from core.assistant_runtime.discovery_actions import preference_approval_summary
                return preference_approval_summary(action, values)
            except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
                return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if action == "browser_interact":
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if is_launcher_assistant_process():
            try:
                raw = args.get("arguments_json")
                values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
                if not isinstance(values, dict):
                    raise ValueError("Invalid browser interaction arguments")
                from core.assistant_runtime.actions import browser_interact_approval_summary
                return browser_interact_approval_summary(values)
            except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
                return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if action == "agent_create":
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if is_launcher_assistant_process():
            try:
                raw = args.get("arguments_json")
                values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
                if not isinstance(values, dict):
                    raise ValueError("Invalid agent creation arguments")
                from core.assistant_runtime.actions import _management_contracts
                validated = _management_contracts()["agent_create"][0].model_validate(values)
                project = validated.project_id
                name, model = validated.display_name, validated.model_id
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", project) is None:
                    raise ValueError("Invalid project identity")
                import unicodedata
                if any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for value in (name, model) for char in value):
                    raise ValueError("Invalid display name or model")
                if validated.capability_preset == "project_files_v1":
                    from core.web.services.external_management.contracts import agent_create_tool_policy
                    return {"assistantAction": action, "assistantTargets": {"project_id": project, "display_name": name, "model_id": model},
                        "assistantCreatePreset": validated.capability_preset,
                        "assistantCreateTools": agent_create_tool_policy(validated.capability_preset)["allowedTools"],
                        "assistantOperationDescription": "固定文件工具权限持续生效；写入按当前权限和协作模式审批，edit/yolo 等模式可能自动批准。目标派遣任务的审批只有在完整预览、版本和执行参数均可验证时才能批准。平台允许的动态目录包括项目、Agent 工作区、项目存储、工具目录、系统临时目录和用户配置允许目录，未来可能变化。不能执行命令或测试。"}
                return {"assistantAction": action, "assistantTargets": {"project_id": project, "display_name": name, "model_id": model},
                    "assistantOperationDescription": "新 Agent 默认没有工具和读写范围，不能保证读取或修改项目；派遣写任务不会自动增加工具权限。"}
            except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
                return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if isinstance(action, str) and action in {"settings_update", "model_add", "operator_image_select", "launcher_theme_set"}:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
        try:
            if set(args) - {"action", "arguments_json", "_cancel_checker"}:
                raise ValueError("Invalid settings management call")
            from core.web.services.local_assistant.management_approval import parse_arguments, settings_update_fields
            values = parse_arguments(args.get("arguments_json"))
            if action == "settings_update":
                fields = sorted(settings_update_fields(values))[:20]
                return {"assistantAction": action, "assistantChangedFields": fields,
                        "assistantOperationDescription": "更新个人助理公开设置；仅显示字段名称，不展示配置值。",
                        "assistantDetailsOmitted": True}
            if action == "model_add":
                from tools.pa_platform_actions import ModelAdd
                validated = ModelAdd.model_validate(values, strict=True)
                import unicodedata
                for field_value in (validated.provider_id, validated.upstream_id, validated.model_key):
                    if any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in field_value):
                        raise ValueError("Invalid model target")
                targets = {"provider_id": " ".join(validated.provider_id.split())[:160],
                           "upstream_id": " ".join(validated.upstream_id.split())[:160]}
                if validated.model_key:
                    targets["model_key"] = " ".join(validated.model_key.split())[:160]
                return {"assistantAction": action, "assistantTargets": targets,
                        "assistantOperationDescription": "在已有 Provider 下添加模型；不接收凭据或网络地址。",
                        "assistantDetailsOmitted": True}
            if action == "operator_image_select":
                from core.assistant_runtime.operator_image_actions import ImageSelect
                validated = ImageSelect.model_validate(values, strict=True)
                return {"assistantAction": action,
                        "assistantTargets": {"kind": validated.kind,
                                             "selection": "clear" if validated.path == "" else "existing"},
                        "assistantOperationDescription": "选择当前 operator 已有头像或背景图片；不展示文件路径。",
                        "assistantDetailsOmitted": True}
            from core.assistant_runtime.actions import LauncherTheme
            validated = LauncherTheme.model_validate(values, strict=True)
            return {"assistantAction": action, "assistantTargets": {"theme": validated.theme},
                    "assistantOperationDescription": "设置 Launcher 明暗主题；其他项目不变。"}
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if action == "operator_image_upload":
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantArgumentsInvalid": True}
        try:
            raw = args.get("arguments_json")
            values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
            if not isinstance(values, dict):
                raise ValueError("Invalid image upload arguments")
            from core.assistant_runtime.actions import OperatorImageImport
            validated = OperatorImageImport.model_validate(values)
            return {"assistantAction": action, "assistantTargets": {"kind": validated.kind}}
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if action == "project_lifecycle":
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantArgumentsInvalid": True}
        try:
            raw = args.get("arguments_json")
            values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
            if not isinstance(values, dict):
                raise ValueError("Invalid lifecycle arguments")
            from core.assistant_runtime.actions import ProjectLifecycle
            validated = ProjectLifecycle.model_validate(values)
            return {"assistantAction": action, "assistantTargets": validated.model_dump()}
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if isinstance(action, str) and action in {"branch_cleanup_plan", "platform_cleanup_overview", "platform_cleanup_plan"}:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
        try:
            if set(args) - {"action", "arguments_json", "_cancel_checker"}:
                raise ValueError("Invalid cleanup plan arguments")
            raw = args.get("arguments_json")
            values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
            if not isinstance(values, dict):
                raise ValueError("Invalid cleanup plan arguments")
            if action == "branch_cleanup_plan":
                from core.web.services.local_assistant.branch_cleanup_actions import BranchCleanupPlan
                BranchCleanupPlan.model_validate(values)
                description = "只读查看分支实例清理计划，不删除或修改任何数据。"
            else:
                from core.web.services.local_assistant import platform_cleanup_actions as cleanup
                model = cleanup.PlatformCleanupOverview if action == "platform_cleanup_overview" else cleanup.PlatformCleanupPlan
                model.model_validate(values)
                description = ("只读查看平台清理总览，不删除或修改任何数据。" if action == "platform_cleanup_overview"
                               else "只读制定一次性平台清理计划，不删除或修改任何数据；计划 30 分钟内有效。")
            return {"assistantAction": action, "assistantOperationDescription": description}
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if action == "branch_cleanup_execute":
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
        try:
            if set(args) - {"action", "arguments_json", "_cancel_checker"}:
                raise ValueError("Invalid branch cleanup arguments")
            raw = args.get("arguments_json")
            values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
            if not isinstance(values, dict):
                raise ValueError("Invalid branch cleanup arguments")
            from core.web.services.local_assistant.branch_cleanup_actions import BranchCleanupExecute
            validated = BranchCleanupExecute.model_validate(values)
            projected = validated.model_dump()
            return {"assistantAction": action,
                    "assistantTargets": {"instanceIds": projected["instance_ids"],
                                         "allowUnmerged": projected["allow_unmerged"],
                                         "allowDirty": projected["allow_dirty"]},
                    "assistantOperationDescription": "删除选中的分支实例：停止实例、删除 worktree 目录和本地分支；主项目与当前工作区不可删，活跃 claim 一律拒绝。执行前应已把 branch_cleanup_plan 结果给用户确认。"}
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if action == "platform_cleanup_execute":
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
        try:
            if set(args) - {"action", "arguments_json", "_cancel_checker"}:
                raise ValueError("Invalid platform cleanup arguments")
            raw = args.get("arguments_json")
            values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
            if not isinstance(values, dict):
                raise ValueError("Invalid platform cleanup arguments")
            from core.web.services.local_assistant.platform_cleanup_actions import PlatformCleanupExecute
            validated = PlatformCleanupExecute.model_validate(values)
            return {"assistantAction": action,
                    "assistantTargets": {"planId": validated.plan_id, "fingerprint": validated.fingerprint},
                    "assistantOperationDescription": "执行个人助理制定的一次性平台清理计划：重验计划未过期、指纹一致，并重扫确认条目仍可清理且未受保护后逐项删除或移入隔离区；不清活跃或受绑定/任务引用/有子会话的会话、受保护或 active Agent、正在写入的活动日志、当前活跃构建/运行现场、存活实例或隔离期内条目；已归档会话工作区隔离 7 天，已归档 Agent 经原生 purge 不可恢复。"}
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if action == "dispatch_write":
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantArgumentsInvalid": True}
        try:
            raw = args.get("arguments_json")
            values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
            if not isinstance(values, dict):
                raise ValueError("Invalid dispatch arguments")
            from core.assistant_runtime.dispatch_approval import dispatch_write_approval_summary
            return dispatch_write_approval_summary(values)
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if action in ("authorization_upgrade", "authorization_recover"):
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantArgumentsInvalid": True}
        try:
            raw = args.get("arguments_json")
            values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
            if not isinstance(values, dict):
                raise ValueError("Invalid authorization upgrade arguments")
            from core.assistant_runtime.actions import authorization_recover_approval_summary, authorization_upgrade_approval_summary
            summary = authorization_recover_approval_summary if action == "authorization_recover" else authorization_upgrade_approval_summary
            return summary(values)
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    if isinstance(action, str) and action in {"history_import", "affairs_sync", "episodic_sync", "initial_migration_queue", "knowledge_sync_queue", "knowledge_sync_recover", "reminder_handoff_queue", "reminder_handoff_recover"}:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return {"assistantArgumentsInvalid": True}
        try:
            raw = args.get("arguments_json")
            values = json.loads(raw) if isinstance(raw, str) and len(raw) <= 16000 else None
            required = {"project_id", "preview_id"}
            optional = {"recover_sync_id"} if action in {"affairs_sync", "episodic_sync"} else set()
            if action == "episodic_sync":
                optional |= {"resolve_sync_id", "review_token"}
            if action == "initial_migration_queue":
                required.add("category")
            if action == "knowledge_sync_recover":
                required.add("operation_id")
            if (not isinstance(values, dict) or not required <= set(values) or set(values) - required - optional
                    or action == "initial_migration_queue" and values.get("category") not in ("personal", "knowledge")
                    or action == "knowledge_sync_recover" and (type(values.get("operation_id")) is not str
                        or re.fullmatch(r"ksync-[0-9a-f]{40}", values["operation_id"]) is None)
                    or values.get("recover_sync_id") is not None and (not isinstance(values["recover_sync_id"], str)
                        or re.fullmatch((r"episodic-" if action == "episodic_sync" else r"affairs-") + r"[0-9a-f]{40}", values["recover_sync_id"]) is None)
                    or (values.get("resolve_sync_id") is None) != (values.get("review_token") is None)
                    or values.get("resolve_sync_id") is not None and (values.get("recover_sync_id") is not None
                        or not isinstance(values["resolve_sync_id"], str)
                        or re.fullmatch(r"episodic-[0-9a-f]{40}", values["resolve_sync_id"]) is None
                        or not isinstance(values["review_token"], str)
                        or re.fullmatch(r"[0-9a-f]{64}", values["review_token"]) is None)):
                raise ValueError("invalid history import parameters")
            from core.assistant_runtime.actions import history_import_approval_summary
            if action == "reminder_handoff_recover":
                from core.assistant_runtime.actions import reminder_recovery_approval_summary
                target = reminder_recovery_approval_summary(values["project_id"], values["preview_id"])
            else:
                target = history_import_approval_summary(values["project_id"], values["preview_id"])
            if action == "initial_migration_queue":
                target["category"] = values["category"]
            if action == "knowledge_sync_recover":
                target["syncId"] = values["operation_id"]
            if values.get("recover_sync_id") is not None:
                target["syncId"] = values["recover_sync_id"]
            if values.get("resolve_sync_id") is not None:
                target["syncId"] = values["resolve_sync_id"]
            return {"assistantAction": action, "assistantTargets": target,
                    "assistantOperationDescription": ("重新审批当前来源快照并继续原编号交接；原记录保留。旧进程实际权限与发送者停止尚未证明；不重放已开始或未知的写入。" if action == "reminder_handoff_recover"
                        else "登记所选旧助理的提醒交接请求；等待来源、窗口和发送者安全证明，不会立即停止旧工作台或切换提醒。" if action == "reminder_handoff_queue"
                        else "排队恢复原知识同步；只续做可证明未开始的项，不重放未知写入。" if action == "knowledge_sync_recover"
                        else "排队在下次启动时同步所选旧助理的私有知识；保留目标编辑，不冻结旧来源。" if action == "knowledge_sync_queue"
                        else "排队首次导入所选旧助理的事务和情景记忆。" if action == "initial_migration_queue" and values["category"] == "personal"
                        else "排队首次导入所选旧助理可验证的私有知识。" if action == "initial_migration_queue"
                        else "只读导入所选旧助理的历史会话和附件；不会恢复旧任务或退役旧助理。"
                        if action == "history_import" else "核对原情景记忆同步回执，不会重新写入。" if action == "episodic_sync" and values.get("recover_sync_id") is not None
                        else "保留当前情景记忆，接受本批全部来源差异（可能包含尚未查看的条目）；若来源或目标变化则拒绝。" if action == "episodic_sync" and values.get("resolve_sync_id") is not None
                        else "同步所选旧助理的情景记忆，保留目标编辑和删除；不会冻结旧来源。" if action == "episodic_sync"
                        else "核对原事务同步回执，不会重新写入事务。" if values.get("recover_sync_id") is not None
                        else "同步所选旧助理的个人事务，保留未决冲突；不会冻结旧来源或退役旧助理。")}
        except (ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            return {"assistantAction": action, "assistantArgumentsInvalid": True}
    actions = {
        "agent_create", "agent_update", "agent_archive", "session_create",
        "session_update", "session_stop", "session_delete", "knowledge_acl_grant",
        "restart", "workflow_recovery_bind", "workflow_recovery_revoke", "workflow_start",
        "team_create", "knowledge_ingest", "config_update",
    }
    from tools.pa_platform_actions import extension_contracts
    extended = extension_contracts()
    actions.update(extended)
    action = args.get("action")
    if not isinstance(action, str) or action not in actions:
        return {"assistantArgumentsInvalid": True}
    result: dict[str, Any] = {"assistantAction": action}
    raw = args.get("arguments_json")
    try:
        if not isinstance(raw, str) or len(raw) > 16000:
            raise ValueError("invalid management arguments")
        values = json.loads(raw)
        if not isinstance(values, dict):
            raise ValueError("management arguments must be an object")
    except (ValueError, TypeError, RecursionError):
        return {**result, "assistantArgumentsInvalid": True}
    targets = {}
    for key in ("agent_id", "session_id", "turn_id", "team_id", "flow_id", "binding_id",
                "director_agent_id", "developer_agent_id", "reviewer_agent_id", "repair_flow_id",
                "knowledge_base_id", "target_agent_id"):
        value = values.get(key)
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", value):
            targets[key] = value
    for key in ("title", "display_name"):
        value = values.get(key)
        if isinstance(value, str):
            targets[key] = " ".join(value.split())[:120]
    result["assistantTargets"] = targets
    if action in extended:
        contract = extended[action]
        schema = contract["parameters"]
        properties = schema.get("properties", {})
        if (set(values) - set(properties) or set(schema.get("required", [])) - set(values)):
            return {**result, "assistantArgumentsInvalid": True}
        for key in ("provider_id", "source_provider_id", "model_id", "target", "profile_id", "room_id",
                    "expected_agent_id", "expected_model_ref", "name", "title"):
            value = values.get(key)
            if isinstance(value, str) and value.strip():
                targets[key] = " ".join(value.split())[:160]
        if "base_url" in values and values["base_url"]:
            from urllib.parse import urlsplit
            try:
                parsed = urlsplit(values["base_url"])
                if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                        or parsed.username is not None or parsed.password is not None
                        or parsed.query or parsed.fragment or len(values["base_url"]) > 512):
                    raise ValueError("invalid endpoint preview")
                targets["base_url"] = values["base_url"]
            except (ValueError, TypeError, AttributeError):
                return {**result, "assistantArgumentsInvalid": True}
        # Field names and explicit public targets are enough for the preview;
        # provider secrets, full config and user content never enter it.
        changes = values.get("updates")
        result["assistantChangedFields"] = sorted(changes if isinstance(changes, dict) else values)[:20]
        result["assistantOperationDescription"] = contract["description"][:300]
        result["assistantDetailsOmitted"] = True
        return result
    if action.startswith("workflow_"):
        payload = values.get("payload")
        if not isinstance(payload, dict):
            result["assistantArgumentsInvalid"] = True
        else:
            for key in ("directorAgentId", "developerAgentId", "reviewerAgentId", "repairFlowId"):
                value = payload.get(key)
                if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", value):
                    targets[f"payload.{key}"] = value
            for key in ("expectedRevision", "maxAttempts", "maxRepairAttempts", "repairTimeoutSeconds", "validForSeconds"):
                value = payload.get(key)
                if type(value) is int and 0 < value <= 604800:
                    targets[f"payload.{key}"] = str(value)
            if payload.get("replaySafety") in ("read_only", "idempotent", "unknown"):
                targets["payload.replaySafety"] = payload["replaySafety"]
            if type(payload.get("acknowledgeAutomaticRecovery")) is bool:
                targets["payload.acknowledgeAutomaticRecovery"] = str(payload["acknowledgeAutomaticRecovery"]).lower()
    if action == "knowledge_acl_grant":
        try:
            permissions = json.loads(values.get("permissions_json", '["read", "propose"]'))
            if (not isinstance(permissions, list) or not permissions or len(permissions) > 3
                    or any(not isinstance(value, str) or value not in {"read", "propose", "review"} for value in permissions)):
                raise ValueError("invalid knowledge permissions")
            result["assistantPermissions"] = sorted(set(permissions))
        except (ValueError, TypeError, RecursionError):
            result["assistantArgumentsInvalid"] = True
    if action == "agent_update":
        # A curated display allowlist, not a second update validator.
        display_fields = {
            "displayName", "llmBindings", "primaryMode", "roleKey", "promptTemplateId",
            "toolPolicyId", "memoryPolicyId", "toolPolicy", "memoryPolicy", "contextCompressionPolicy",
            "delegationPolicy", "supervisionPolicy", "reasoningEffortBySlot", "permissionPreset",
            "personaProfile", "taskProfile", "metadata",
        }
        try:
            updates = json.loads(values.get("updates_json", ""))
            if not isinstance(updates, dict):
                raise ValueError("invalid updates")
            result["assistantChangedFields"] = sorted(display_fields.intersection(updates))
        except (ValueError, TypeError, RecursionError):
            result["assistantArgumentsInvalid"] = True
    if action == "team_create":
        name = values.get("name")
        if not isinstance(name, str) or not name.strip():
            result["assistantArgumentsInvalid"] = True
        else:
            targets["name"] = " ".join(name.split())[:120]
        for key in ("description", "templateId"):
            value = values.get(key)
            if isinstance(value, str) and value.strip():
                targets[key] = " ".join(value.split())[:160]
    if action == "knowledge_ingest":
        for key in ("inboxSourceId", "ownerType", "ownerId", "knowledgeBaseId"):
            value = values.get(key)
            if isinstance(value, str) and value.strip():
                targets[key] = " ".join(value.split())[:160]
        if not all(str(values.get(key) or "").strip() for key in ("inboxSourceId", "ownerType", "ownerId")):
            result["assistantArgumentsInvalid"] = True
    if action == "config_update":
        updates = values.get("updates")
        if not isinstance(updates, list) or not updates or len(updates) > 20:
            result["assistantArgumentsInvalid"] = True
        else:
            labels: list[str] = []
            for item in updates:
                if not isinstance(item, dict) or not {"section", "key", "value"} <= set(item):
                    result["assistantArgumentsInvalid"] = True
                    labels = []
                    break
                labels.append(f"{item.get('section')}.{item.get('key')}")
            if labels:
                # Values are never projected; only which keys are touched.
                result["assistantChangedFields"] = sorted(labels)[:20]
    result["assistantDetailsOmitted"] = bool(set(values).difference(targets)) or any(
        targets.get(key) != values[key] for key in ("title", "display_name") if key in targets
    )
    return result


def _session_grant_scope(
    tool_name: str,
    tool_args: Mapping[str, Any],
    arguments_hash: str,
    *,
    risk: str = "",
) -> dict[str, Any]:
    """Server-derived grant scope; the model can never construct these keys.

    - ``write_stdin`` stays scoped to one terminal session.
    - ``cli_tool``/``exec_command`` widen to a command-family scope (executable
      + first subcommand-like word) so a session grant actually hits again:
      exact-args hashes never repeat for shell commands. Chained/quoted or
      unparseable commands fall back to the exact scope (never widen).
    - Workspace file tools widen to a path-family scope (parent directory).
    - Destructive/network-risk calls and CUA tools keep the exact scope: the
      family tiers only apply to execute/write-class non-blocked-risk tools.
    """

    if tool_name == "write_stdin":
        terminal_session_id = str(
            tool_args.get("session_id")
            or tool_args.get("terminal_session_id")
            or ""
        ).strip()
        if terminal_session_id:
            return {
                "kind": "terminal_session",
                "terminalSessionId": terminal_session_id,
            }
    if risk not in _TOOL_GRANT_BLOCKED_RISKS:
        if tool_name in _SHELL_FAMILY_SCOPE_TOOLS:
            family = _shell_command_family_scope(tool_args)
            if family is not None:
                return family
        elif tool_name in _WORKSPACE_PATH_TOOLS:
            family = _file_path_family_scope(tool_name, tool_args)
            if family is not None:
                return family
    return {
        "kind": "exact_arguments",
        "argumentsHash": arguments_hash,
    }


# 命令族/路径族只放宽 execute/write 类开发工具；任何其他工具（含 CUA、
# network/destructive 风险档）保持 exact-args 最窄授权。
_SHELL_FAMILY_SCOPE_TOOLS = {"cli_tool", "exec_command"}
_SHELL_FAMILY_METACHAR_PATTERN = re.compile(r"[|;&><`$\"]|&&|\|\|")
# 子命令样 token：纯词（字母/数字/_/- 开头不为连字符），不含路径分隔、点号、
# 引号或等号；这是族键的取词边界，不是安全边界（沙箱内容门逐命令仍在）。
_SHELL_FAMILY_WORD_PATTERN = re.compile(r"^[a-z0-9_][a-z0-9_-]{0,63}$")


def _shell_command_family_scope(tool_args: Mapping[str, Any]) -> dict[str, Any] | None:
    """命令族 scope：可执行名 + 第一个子命令样位置参数；不可解析返回 None。"""

    command = _cli_command_text(tool_args)
    if not command or _SHELL_FAMILY_METACHAR_PATTERN.search(command):
        return None
    tokens = command.split()
    if not tokens:
        return None
    head = tokens[0].strip().lower().replace("\\", "/")
    executable = head.rsplit("/", 1)[-1]
    if not executable:
        return None
    if executable.endswith(".exe"):
        executable = executable[: -len(".exe")]
    if not _SHELL_FAMILY_WORD_PATTERN.match(executable):
        return None
    family = executable
    for token in tokens[1:]:
        lowered = token.lower()
        if lowered.startswith("-") or lowered in {".", ".."}:
            continue
        if _SHELL_FAMILY_WORD_PATTERN.match(lowered):
            family = f"{executable} {lowered}"
        break
    return {"kind": "shell_command_family", "family": family}


def _normalized_relative_path_parts(raw_path: str) -> list[str] | None:
    """Workspace-relative path parts; None stays exact-scoped (never widens).

    纯字符串归一化，不触盘：绝对路径、含 ``..``、空路径一律不入族（保守）。
    ``workspace/`` 前缀约定与 ``_workspace_path_call_is_contained`` 一致。
    """

    text = str(raw_path or "").strip().replace("\\", "/")
    if not text or text.startswith("/"):
        return None
    raw_parts = [part for part in text.split("/") if part and part != "."]
    if not raw_parts or any(part == ".." for part in raw_parts):
        return None
    if len(raw_parts[0]) == 2 and raw_parts[0][1] == ":":
        return None
    if raw_parts[0].lower() == "workspace":
        raw_parts = raw_parts[1:]
    if not raw_parts:
        return None
    return raw_parts


def _path_family_key(parent_parts: list[str]) -> str:
    joined = "/".join(parent_parts) or "."
    try:
        import os

        if os.name == "nt":
            # Windows 路径大小写不敏感：族键大小写归一，避免同目录大小写
            # 变体永不命中；族键不是执行边界，执行器仍按真实路径校验。
            return joined.lower()
    except Exception:
        pass
    return joined


def _file_path_family_scope(tool_name: str, tool_args: Mapping[str, Any]) -> dict[str, Any] | None:
    """路径族 scope：目标文件的父目录（多目标取公共祖先）；解析不了返回 None。"""

    parent_lists: list[list[str]]
    if tool_name == "apply_patch_tool":
        cwd_parts: list[str] = []
        cwd_text = str(tool_args.get("cwd") or "").strip()
        if cwd_text:
            normalized_cwd = _normalized_relative_path_parts(cwd_text)
            if normalized_cwd is None:
                return None
            cwd_parts = normalized_cwd
        targets = [
            str(match.group("path") or "").strip()
            for match in _PATCH_TARGET_PATTERN.finditer(str(tool_args.get("patch_text") or ""))
            if str(match.group("path") or "").strip()
        ]
        if not targets:
            return None
        parent_lists = []
        for target in targets:
            parts = _normalized_relative_path_parts(target)
            if parts is None or len(parts) < 1:
                return None
            parent_lists.append([*cwd_parts, *parts[:-1]])
    else:
        raw_path = str(tool_args.get("file_path") or "").strip()
        if not raw_path:
            return None
        parts = _normalized_relative_path_parts(raw_path)
        if parts is None or len(parts) < 1:
            return None
        parent_lists = [parts[:-1]]
    if not parent_lists:
        return None
    prefix = parent_lists[0]
    for candidate in parent_lists[1:]:
        common_length = 0
        while (
            common_length < min(len(prefix), len(candidate))
            and prefix[common_length] == candidate[common_length]
        ):
            common_length += 1
        prefix = prefix[:common_length]
        if not prefix:
            break
    return {"kind": "path_family", "path": _path_family_key(prefix)}


def _url_host_scope(
    tool_name: str,
    tool_args: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Origin-level (scheme+host+port) grant scope for URL tools; None falls back to exact arguments.

    Only explicit ``acceptAlways`` decisions consume this scope: an origin grant
    is created solely as an additional hit path next to the unchanged exact
    grant. One approval authorizes the exact origin the user saw — never a
    bare host across schemes or ports.
    """

    if tool_name not in _HOST_SCOPED_URL_TOOLS:
        return None
    raw_url = str(tool_args.get("url") or "").strip()
    if not raw_url:
        return None
    try:
        parts = urlsplit(raw_url)
        host = (parts.hostname or "").strip().lower()
        scheme = (parts.scheme or "").strip().lower()
    except ValueError:
        return None
    if not host or scheme not in ("http", "https"):
        return None
    port = parts.port
    default_port = 443 if scheme == "https" else 80
    # Origin-level (scheme+host+port), not bare host: an approval for one page
    # must not silently authorize other schemes or non-default ports on the
    # same public host (e.g. open admin panels). Default ports are omitted so
    # the canonical origin matches what the user saw.
    origin = f"{scheme}://{host}" if port in (None, default_port) else f"{scheme}://{host}:{port}"
    return {"kind": "url_origin", "origin": origin}


def _session_grant_key(scope: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        dict(scope or {}),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(encoded.encode("utf-8")).hexdigest()


# Tool-level session grant scope: one approval authorizes every call of the
# same tool for the remainder of the session. The exact-arguments grant stays
# the default narrower tier; this is the explicit coarser option.
_TOOL_LEVEL_SESSION_GRANT_SCOPE = {"kind": "tool_level"}
TOOL_LEVEL_SESSION_GRANT_KEY = _session_grant_key(_TOOL_LEVEL_SESSION_GRANT_SCOPE)


def _tool_level_session_grant_ineligibility(request: _ApprovalRequest) -> str:
    """Empty string when the tool-level session grant may be offered, else the reason.

    Destructive or network-risk tools keep per-call approval regardless of
    policy drift; always-approval catalog modes stay per-call too.
    """

    if request.approval == "always":
        return "always_approval_pin"
    if request.risk in _TOOL_GRANT_BLOCKED_RISKS:
        return f"risk_{request.risk}"
    return ""


def _assistant_manage_action_for_request(request: _ApprovalRequest) -> str | None:
    """Low-risk manage action frozen on the request, or None when unavailable."""

    from core.web.services.session.assistant_manage_policy import (
        ASSISTANT_MANAGE_LOW_RISK_ACTIONS,
        ASSISTANT_MANAGE_TOOL_NAME,
    )

    if request.tool_name != ASSISTANT_MANAGE_TOOL_NAME:
        return None
    action = str((request.argument_summary or {}).get("assistantAction") or "").strip()
    if action not in ASSISTANT_MANAGE_LOW_RISK_ACTIONS:
        return None
    return action


def _assistant_action_window_remaining_seconds(
    agent_id: str,
    tool_name: str,
    tool_args: Mapping[str, Any],
) -> float:
    from core.web.services.session.assistant_manage_policy import (
        assistant_action_window_remaining,
    )

    try:
        return assistant_action_window_remaining(
            agent_id=agent_id,
            tool_name=tool_name,
            tool_args=tool_args,
        )
    except Exception:
        # A projection/store failure never upgrades a call; it asks instead.
        return 0.0


def _assistant_action_window_projection(request: _ApprovalRequest) -> dict[str, Any] | None:
    from core.web.services.session.assistant_manage_policy import (
        assistant_action_window_projection,
    )

    try:
        return assistant_action_window_projection(
            agent_id=request.agent_id,
            tool_name=request.tool_name,
            argument_summary=request.argument_summary,
        )
    except Exception:
        return None


def grant_assistant_action_window(*, agent_id: str, action: str) -> float:
    """Open the low-risk manage action window; returns remaining seconds."""

    from core.web.services.session.assistant_manage_policy import (
        grant_assistant_action_window as _grant_assistant_action_window,
    )

    return _grant_assistant_action_window(agent_id=agent_id, action=action)


def _available_decisions(request: _ApprovalRequest) -> list[str]:
    if request.tool_name == "desktop_control_tool":
        return ["accept", "decline", "cancel"]
    if (request.tool_name == "personal_assistant_manage_tool"
            and request.argument_summary.get("assistantAction") in ("reminder_handoff_recover", "authorization_recover")):
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if is_launcher_assistant_process():
            return ["accept", "decline", "cancel"]
    decisions = ["accept", "acceptForSession"]
    if not _tool_level_session_grant_ineligibility(request):
        decisions.append("acceptForSessionTool")
    if _assistant_manage_action_for_request(request) is not None:
        decisions.append("acceptWithActionWindow")
    decisions.extend(["acceptAlways", "decline", "cancel"])
    return decisions


def _prune_requests_locked() -> None:
    if len(_REQUESTS) <= MAX_RETAINED_REQUESTS:
        return
    resolved = sorted(
        (item for item in _REQUESTS.values() if item.status != "pending"),
        key=lambda item: (item.resolved_at or item.created_at, item.request_id),
    )
    for request in resolved[: max(0, len(_REQUESTS) - MAX_RETAINED_REQUESTS)]:
        _REQUESTS.pop(request.request_id, None)
        _REQUEST_IDS_BY_CALL.pop((request.session_id, request.turn_id, request.call_id), None)


def _record_approval_event(
    event_code: str,
    request: _ApprovalRequest,
    *,
    outcome: str,
) -> None:
    try:
        from core.web.services.runtime_scene_service import record_runtime_scene_event

        record_runtime_scene_event(
            "tool_authorization",
            "approval",
            event_code,
            message=event_code,
            level="warning" if request.status in {"pending", "declined", "cancelled", "expired"} else "info",
            outcome=str(outcome or "").strip() or "observed",
            fields={
                "requestId": request.request_id,
                "sessionId": request.session_id,
                "turnId": request.turn_id,
                "agentId": request.agent_id,
                "callId": request.call_id,
                "toolName": request.tool_name,
                "approval": request.approval,
                "risk": request.risk,
                "status": request.status,
                "decision": request.decision,
                "argumentsHash": request.arguments_hash,
                "decisionFingerprintPresent": bool(request.decision_fingerprint),
                "configRevision": request.config_revision,
                "configHash": request.config_hash,
                "permissionPreset": request.permission_preset,
            },
            lifecycle=True,
        )
    except Exception:
        return


def _required_identity(value: str, field_name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ToolApprovalError(f"{field_name} is required")
    return normalized


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
