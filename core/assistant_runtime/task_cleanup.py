"""Cleanup of registered Launcher tasks.

Previews are bounded, short-lived and bound to the active assistant and exact
native identities. A partial deletion retains its local reference for retry.
"""
from __future__ import annotations

import json
import hashlib
import logging
import re
import secrets
import time
from collections import OrderedDict
from pathlib import Path
from typing import Annotated, Literal, Union

import anyio
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.external_agent.backend_client import BackendClientError
from core.external_agent.contracts import TASK_ACTIVE_STATUSES, TASK_TERMINAL_STATUSES
from core.infrastructure.atomic_io import atomic_write_json
from core.infrastructure.file_lock import cross_process_file_lock
from .dispatch import DispatchError, _bounded_native_request, _checked_task_receipt

_LOGGER = logging.getLogger(__name__)
_REQUEST_PROOF_BUDGET = 25.0
_TEAM_TERMINAL_STATUSES = {"completed", "failed", "stopped"}
# A source team receipt that can never be re-confirmed: the request record is
# gone or the management identity rotated away from this association.
_TEAM_UNOBSERVABLE_RECEIPT_CODES = {"REQUEST_UNAVAILABLE", "MANAGEMENT_IDENTITY_ROTATED",
                                   "ORIGINAL_MANAGEMENT_IDENTITY_UNAVAILABLE"}
# Tombstone identity keys: the compared subset that fences replay of one
# task's cleanup. `_marker_scope` additionally records entry metadata
# (`agentId`, `directSessionId`, `localOnly`) per target kind; those fields
# only say who performed the removal and never take part in the identity
# check, so recognizing the same marker from another assistant session or
# via the other removal mode is correct, not a bypass.
_MARKER_IDENTITY_KEYS = ("schemaVersion", "kind", "projectId", "projectBinding")


def _association_identity(path):
    _size(path)
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            getattr(info, "st_birthtime_ns", info.st_ctime_ns)]


def _association_fingerprint(record):
    return hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


_Id = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]


class DispatchTarget(_Closed):
    kind: Literal["dispatch"]
    projectId: _Id
    dispatchId: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    localOnly: bool = False


class TeamTarget(_Closed):
    kind: Literal["team_run"]
    projectId: _Id
    requestId: str = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    originAction: Literal["team_run", "flow_start"]
    teamId: _Id | None = None
    flowId: _Id | None = None
    runId: _Id | None = None
    localOnly: bool = False


Target = Annotated[Union[DispatchTarget, TeamTarget], Field(discriminator="kind")]


class CleanupPreview(_Closed):
    agentId: _Id
    directSessionId: _Id
    targets: list[Target] = Field(min_length=1, max_length=32)


class CleanupExecute(CleanupPreview):
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


def target_key(target):
    return json.dumps([target.kind, target.projectId,
                       target.dispatchId if target.kind == "dispatch" else target.originAction,
                       target.requestId if target.kind == "team_run" else None], separators=(",", ":"))


def _size(path: Path) -> int:
    stat = path.lstat()
    if path.is_symlink() or getattr(stat, "st_file_attributes", 0) & 0x400 or not path.is_file():
        raise ValueError("cleanup_path_invalid")
    return stat.st_size


def _absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def _dispatch_binding(row):
    return tuple(row.get(key) for key in ("dispatchId", "projectId", "projectBinding", "agentId", "nativeTaskId", "requestDigest"))


def _read_root(binding):
    """The stable half of a `_project_read_binding` result: the admitted root.

    The registry gate generation bumps on every registry event — suspend, any
    snapshot apply, revoke/re-admit at the same root — none of which moves the
    source or changes what cleanup can observe there. Cleanup therefore fences
    on the root only: the generation is not a replay fence on this path (the
    marker dedup uses the record's requestDigest and record re-checks use
    `_dispatch_binding`, both generation-free), so a generation-only bump at
    the same root must not reject cleanup, while a genuinely moved root still
    refuses with `cleanup_source_moved`.
    """
    return binding[1]


def _failure_reason(error):
    code = getattr(error, "code", "") or str(error)
    reasons = {
        "cleanup_task_active": "任务仍在运行或停止尚未确认，请结束任务后重试。",
        "TASK_NOT_TERMINAL": "任务仍在运行或停止尚未确认，请结束任务后重试。",
        "cleanup_source_unconfirmed": "尚未确认源任务的身份和状态，已保留任务关联。",
        "PROJECT_NOT_AUTHORIZED": "源项目已不在本机授权注册表，无法核验源资源，已保留任务关联。",
        "PROJECT_BINDING_CHANGED": "源项目路径或绑定已变化，无法核验源资源，已保留任务关联。",
        "TASK_CLEANUP_UNAVAILABLE": "此任务不属于当前 Launcher 的本地任务，无法清理源资源。",
        "TASK_CAPABILITY_UNAVAILABLE": "此任务的本地清理凭据已不可用，无法确认清理范围，已保留任务关联。",
        "LAUNCHER_AUTHORITY_REQUIRED": "当前 Launcher 的任务清理权限不可用，请恢复连接后重试。",
        "REQUEST_UNAVAILABLE": "源团队请求记录已缺失，无法确认任务已结束，已保留助理任务关联。",
        "OPERATION_UNAVAILABLE": "源运行记录已缺失，无法确认任务已结束，已保留助理任务关联。",
        "OPERATION_SOURCE_UNAVAILABLE": "源运行状态当前不可读取，已保留助理任务关联，请恢复连接后重试。",
        "TASK_NOT_FOUND": "源任务、访问凭据或权限不可用，无法确认清理范围，已保留任务关联。",
        "BACKEND_TIMEOUT": "源项目未及时响应，清理结果尚未确认，请稍后重试。",
        "BACKEND_UNAVAILABLE": "源项目当前无法连接，已保留任务关联，请恢复连接后重试。",
        "RUNTIME_IDENTITY_MISMATCH": "源项目运行版本与仓库不一致，或运行实例身份无法核对。已保留任务、会话和工作区，请通过 Launcher 更新运行时后重新预览。",
        "cleanup_reference_changed": "任务关联或项目绑定已变化，请刷新后重试。",
        "cleanup_source_moved": "源项目已换到别的路径，无法核验源资源，已保留任务关联。",
        "cleanup_run_changed": "团队任务身份与所选关联不一致，请刷新后重试。",
        "cleanup_path_invalid": "任务记录路径不安全，已保留记录。",
        "cleanup_request_unconfirmed": "无法确认原请求是否已受理或结束，已保留任务关联。",
        "cleanup_request_identity_unconfirmed": "原请求标识缺失或与任务不一致，无法核实受理状态，已保留任务关联。",
        "UNKNOWN_REQUEST": "原请求访问凭据不可用，无法核实受理状态，已保留任务关联。",
        "BACKEND_PROTOCOL_ERROR": "源项目返回的任务身份或状态无法核对，已保留任务关联。",
        "cleanup_bound_terminal_unconfirmed": "源任务仍有关联，尚未确认已结束。请确认结束状态后再移除记录。",
        "cleanup_completion_unconfirmed": "任务关联已不在，但缺少与当前身份匹配的清理凭据，无法确认此前清理结果。",
    }
    if isinstance(error, TimeoutError):
        return reasons["BACKEND_TIMEOUT"]
    if isinstance(error, PermissionError):
        return "任务记录或清理凭据暂时无法访问，清理未完成，请稍后重试。"
    return reasons.get(code, "当前无法确认任务身份、终态或删除范围，请刷新后重试。")



def _retire_cleaned_session_turn(dispatch, row, result):
    """Retire patrol metadata after the source confirms this exact Turn deletion."""
    session_id, turn_id = result.get("cleanedSessionId"), result.get("cleanedTurnId")
    if (result.get("status") != "deleted" or result.get("taskId") != row.get("nativeTaskId")
            or any(not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", value) is None
                   for value in (session_id, turn_id))
            or result.get("sessionId") not in (None, session_id)):
        return
    from .patrol import owner

    patrol = owner()
    if patrol is None or patrol.dispatch is not dispatch:
        return
    try:
        project_id = row["projectId"]
        _, project_root = dispatch._project_read_binding(project_id)
        if row.get("projectBinding") == dispatch._binding(project_root):
            patrol.forget_cleaned_session_turn(project_id, session_id, turn_id, project_binding=project_root)
    except (OSError, RuntimeError, ValueError):
        # Source cleanup already completed. Leave its result intact if patrol
        # cannot persist its local checkpoint.
        _LOGGER.warning("task_cleanup patrol_checkpoint_update_failed")


def _retained(rows):
    reasons = {
        "shared_project_source": "项目源码由其他任务共用。",
        "workspace_has_uncommitted_or_ignored_files": "工作区含未提交的改动或尚不能确认可丢弃的忽略文件；任务记录会保留，处理后可重试。",
        "workspace_has_unmerged_commits": "工作区含未合入的提交，已保留代码。",
        "workspace_shared_by_task": "工作区仍被其他任务引用，仅清理本项的独占记录。",
        "workspace_registration_changed": "工作区注册或锁定状态已变化；任务记录会保留，核对后可重试。",
        "workspace_preparation_active": "工作区仍在准备，请等待准备结束后重新预览；任务记录会保留。",
        "workspace_preparation_unconfirmed": "工作区准备失败，尚不能确认遗留目录的位置；请先核对分支工作区，任务记录会保留。",
        "shared_database_and_git_objects": "数据库和 Git 对象由其他任务共用。",
        "native_recovery_and_admission_guards": "仅保留原生删除标记和并发锁，不保存会话内容。",
        "prevent_request_replay": "仅保留防止重复执行的最小摘要，不保存任务内容。",
        "branch_delete_failed": "文件已清理，本地分支尚未移除。",
        "branch_changed": "本地分支已发生变化，已保留。",
        "session_family_shared": "会话有关联的父子会话，本次无法安全删除。",
        "session_shared_by_task": "会话仍被其他任务引用。",
        "session_directory_shared": "会话目录仍被其他会话使用。",
        "session_direct_binding": "会话是 Agent 的主会话，不能随这项任务删除。",
        "session_active": "会话仍有活动，请结束后重试。",
        "session_ownership_unproven": "尚不能确认会话由这项任务独占。",
        "task_session_missing": "没有可核实的任务专属会话。",
        "session_cleanup_keeps_task_receipt": "保留原派遣回执和结果。",
        "session_cleanup_keeps_workspace": "保留任务工作区、分支和补丁。",
        "session_workspace_intersects_task": "会话文件范围与 Git 工作区重叠，已保留相关文件。",
        "unsafe_resource_link": "资源路径包含链接，未执行删除。",
    }
    return [{"kind": str(row.get("kind", "resource"))[:100],
             "reason": reasons.get(row.get("reason"), "资源归属或清理条件尚未确认，已保留。")}
            for row in rows if isinstance(row, dict)][:128]


class TaskCleanup:
    def __init__(self, dispatch, identity, *, model_only=False):
        self.dispatch = dispatch
        self.identity = identity
        self._model_only = model_only
        self._previews = OrderedDict()
        self._lock = anyio.Lock()

    def _identity(self, payload):
        identity = self.identity()
        if not isinstance(identity, dict) or (identity.get("agentId"), identity.get("directSessionId")) != (payload.agentId, payload.directSessionId):
            raise HTTPException(409, detail={"code": "TASK_CLEANUP_IDENTITY_CHANGED"})

    def _marker_path(self, target):
        if target.kind == "dispatch":
            return self.dispatch._root / "deleted" / (target.dispatchId + ".json")
        adapter = self.dispatch.management
        key = adapter._key(target.projectId, target.originAction, target.requestId)
        return adapter._root / "cleanup_tombstones" / (key + ".json")

    def _marker_scope(self, target, payload, project_binding=None):
        """Full tombstone payload for one cleaned task.

        Identity keys (`_MARKER_IDENTITY_KEYS` plus the per-kind task
        identity: `dispatchId`, or `originAction` + `requestId`) are compared
        on every later read; `agentId`, `directSessionId` and `localOnly` are
        entry metadata — written for observability, never compared.
        """
        if project_binding is None:
            binding = self.dispatch._project_read_binding(target.projectId)
            project_binding = self.dispatch._binding(binding[1])
        scope = {"schemaVersion": 1, "kind": target.kind, "projectId": target.projectId,
                 "projectBinding": project_binding,
                 "agentId": payload.agentId, "directSessionId": payload.directSessionId, "localOnly": target.localOnly}
        if target.kind == "dispatch":
            scope["dispatchId"] = target.dispatchId
        else:
            scope.update(originAction=target.originAction, requestId=target.requestId)
        return scope

    def _row(self, dispatch_id):
        """Read a dispatch record, tolerating an unobservable source project.

        Registered reads still verify the registry binding; this fallback only
        unlocks the reference-only exits where the proof itself reports the
        unregistered or re-bound project. Local-only removal still re-checks
        the record's own binding against the registry before deleting anything.
        """
        try:
            return self.dispatch._read(dispatch_id)
        except DispatchError as error:
            if error.code not in {"PROJECT_NOT_AUTHORIZED", "PROJECT_BINDING_CHANGED"}:
                raise
        return self.dispatch._read(dispatch_id, require_authorized=False)

    def _check_dispatch_source(self, row, payload):
        if self._model_only and "sourceRef" in row:
            from .task_source import SourceReference

            try:
                source = SourceReference.model_validate(row["sourceRef"])
            except ValueError:
                raise ValueError("cleanup_source_unconfirmed") from None
            if (source.agentId, source.sessionId) != (payload.agentId, payload.directSessionId):
                raise ValueError("cleanup_source_unconfirmed")

    def _completed_plan(self, target, payload, path, *, pending_record=None):
        binding = self.dispatch._project_read_binding(target.projectId)
        marker = self._marker_path(target)
        try:
            if _size(marker) > 4096:
                raise ValueError("cleanup_completion_unconfirmed")
            data = json.loads(marker.read_text(encoding="utf-8"))
            scope = self._marker_scope(target, payload)
            identity_keys = ({*_MARKER_IDENTITY_KEYS, "dispatchId"} if target.kind == "dispatch"
                             else {*_MARKER_IDENTITY_KEYS, "originAction", "requestId"})
            if (not isinstance(data, dict) or type(data.get("schemaVersion")) is not int or type(data.get("localOnly")) is not bool
                    or any(data.get(key) != value for key, value in scope.items() if key in identity_keys)):
                raise ValueError("cleanup_completion_unconfirmed")
            if target.kind == "dispatch":
                if not re.fullmatch(r"[a-f0-9]{64}", str(data.get("requestDigest", ""))):
                    raise ValueError("cleanup_completion_unconfirmed")
            else:
                from .team_patrol import _ID
                for key in ("teamId", "flowId", "runId"):
                    value = data.get(key)
                    # An unresolved run identity is entry-mode data, not task
                    # identity: tolerate marker None against an unselected
                    # request regardless of the removal mode, but a selected
                    # identity still can never match an unresolved marker.
                    if value is None and getattr(target, key) is None:
                        continue
                    if (not isinstance(value, str) or not _ID.fullmatch(value)
                            or getattr(target, key) is not None and value != getattr(target, key)):
                        raise ValueError("cleanup_completion_unconfirmed")
        except (OSError, ValueError, TypeError):
            raise ValueError("cleanup_completion_unconfirmed") from None
        if not _absent(path) and pending_record is None:
            raise ValueError("cleanup_reference_changed")
        if pending_record is not None:
            if (target.kind != "team_run" or self.dispatch.management._read(path) != pending_record
                    or data.get("associationIdentity") != _association_identity(path)
                    or data.get("associationFingerprint") != _association_fingerprint(pending_record)
                    or pending_record.get("reference") != {"projectId": target.projectId,
                        "action": target.originAction, "requestId": target.requestId}):
                raise ValueError("cleanup_reference_changed")
            observation = pending_record.get("flowObservation")
            if isinstance(observation, dict) and any(observation.get(key) != data.get(key)
                    for key in ("teamId", "flowId", "runId")):
                raise ValueError("cleanup_run_changed")
        # A generation-only registry bump (revoke/re-admit at the same root)
        # leaves the source observable; only a moved root hides it.
        if self.dispatch._project_read_binding(target.projectId)[1] != _read_root(binding):
            raise ValueError("cleanup_source_moved")
        retained = [{"kind": "deduplication_marker", "reason": "仅保留任务与身份标识的清理凭据，不保存任务内容。"}]
        return {"path": path, "marker": marker, "markerData": data, "binding": binding,
                "alreadyDeleted": True, "pendingRecord": pending_record}, {
            "status": "ready", "estimatedBytes": 0, "resources": [], "retained": retained}

    async def _dispatch_terminal_proof(self, target, record):
        receipt = record.get("receipt") or {}
        if not isinstance(receipt, dict):
            raise ValueError("cleanup_source_unconfirmed")
        if any(status in TASK_ACTIVE_STATUSES for status in (record.get("status"), receipt.get("status"))):
            raise ValueError("cleanup_task_active")
        task_id = record.get("nativeTaskId")
        if task_id:
            if (not isinstance(task_id, str) or receipt.get("taskId") != task_id
                    or receipt.get("status") not in TASK_TERMINAL_STATUSES):
                raise ValueError("cleanup_bound_terminal_unconfirmed")
            return "task", task_id, receipt["status"]
        request_id = "launcher-assistant:" + target.dispatchId
        if record.get("clientRequestId") != request_id:
            raise ValueError("cleanup_request_identity_unconfirmed")

        absence = None

        async def query(client):
            nonlocal absence
            # A lost start response can still hide an admitted task whose lease
            # patrol recovers through this exact request. Absence is accepted
            # only from this lookup, after the source handshake and the durable
            # capability check already succeeded; a credential denial or a 404
            # on the recovered task itself stays unconfirmed below.
            try:
                found = await _bounded_native_request(client.get_task_for_request(client_request_id=request_id))
            except BackendClientError as error:
                if error.code == "TASK_NOT_FOUND":
                    # Control token and capability header were both accepted;
                    # the source explicitly answered that no task is bound to
                    # this exact request for this adapter's own credential.
                    absence = "task_absent"
                elif error.code == "UNKNOWN_REQUEST":
                    # The credential ledger holds no capability for this
                    # request, so no lease patrol or reconcile path can ever
                    # recover a hidden task through this ledger generation.
                    # The source reachability handshake still ran first.
                    absence = "credential_unavailable"
                raise
            recovered_id = found.get("taskId") if isinstance(found, dict) else None
            if (not isinstance(recovered_id, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", recovered_id)):
                raise ValueError("cleanup_source_unconfirmed")
            current = await _checked_task_receipt(client, recovered_id)
            # The current public task DTO omits agentId. The authenticated
            # original request binds its task; check optional identity if sent.
            if any(payload.get("agentId") is not None and payload["agentId"] != record.get("agentId")
                   for payload in (found, current)):
                raise ValueError("cleanup_reference_changed")
            if current.get("status") in TASK_ACTIVE_STATUSES:
                raise ValueError("cleanup_task_active")
            if current.get("status") not in TASK_TERMINAL_STATUSES:
                raise ValueError("cleanup_request_unconfirmed")
            return {"clientRequestId": request_id, "taskId": recovered_id, "status": current["status"]}

        try:
            with anyio.fail_after(_REQUEST_PROOF_BUDGET):
                proof = await self.dispatch._call(target.projectId, query)
        except (BackendClientError, DispatchError) as error:
            if error.code == "PROJECT_NOT_AUTHORIZED":
                # The registry lookup fails before any network I/O: the source
                # project is no longer admitted by this host, so the local
                # association cannot reference observable work there.
                return "request_absent", request_id, "project_unregistered"
            if absence is not None:
                return "request_absent", request_id, absence
            if error.code in {"UNKNOWN_REQUEST", "TASK_NOT_FOUND"}:
                raise ValueError("cleanup_request_unconfirmed") from None
            raise
        if (not isinstance(proof, dict) or proof.get("clientRequestId") != request_id
                or not isinstance(proof.get("taskId"), str) or proof.get("status") not in TASK_TERMINAL_STATUSES):
            raise ValueError("cleanup_source_unconfirmed")
        return "request", request_id, proof["taskId"], proof["status"]

    async def _local_only_plan(self, target, path):
        try:
            binding = self.dispatch._project_read_binding(target.projectId)
        except DispatchError as error:
            # An unregistered source project cannot host observable work; the
            # dispatch reference exits below carry their own proof instead.
            if error.code != "PROJECT_NOT_AUTHORIZED" or target.kind != "dispatch":
                raise
            binding = None
        if target.kind == "dispatch":
            record = self._row(target.dispatchId)
            if (record.get("projectId") != target.projectId
                    or not re.fullmatch(r"[a-f0-9]{64}", str(record.get("requestDigest", "")))):
                raise ValueError("cleanup_reference_changed")
            if binding is not None and record.get("projectBinding") != self.dispatch._binding(binding[1]):
                # The registry re-admitted the project at another root, so the
                # source behind this reference is no longer observable. Unlike
                # the reference exits, local-only removal carries no absence
                # proof and must not silently drop a possibly-running task.
                raise DispatchError("Project registry binding changed; native references were retained.",
                                    code="PROJECT_BINDING_CHANGED")
        else:
            record = self.dispatch.management._read(path)
            if record.get("reference") != {"projectId": target.projectId,
                    "action": target.originAction, "requestId": target.requestId}:
                raise ValueError("cleanup_reference_changed")
        receipt = record.get("receipt")
        receipt = {} if receipt is None else receipt
        if not isinstance(receipt, dict):
            raise ValueError("cleanup_source_unconfirmed")
        run = receipt.get("teamRun", record.get("teamRun", {}))
        if not isinstance(run, dict):
            raise ValueError("cleanup_source_unconfirmed")
        if target.kind == "team_run":
            # A local-only removal must observe the source once: an explicitly
            # active team run keeps its association, while an unknown or
            # unobservable receipt degrades exactly like the reference exits.
            from .team_patrol import TeamPatrolObserver
            observer = TeamPatrolObserver(self.dispatch)
            try:
                observed = await observer._read_receipt({"projectId": target.projectId,
                    "action": target.originAction, "requestId": target.requestId})
            except (BackendClientError, DispatchError) as error:
                if error.code not in _TEAM_UNOBSERVABLE_RECEIPT_CODES:
                    raise
                observed = {}
            observed_run = observed.get("teamRun") if isinstance(observed, dict) else None
            if observed.get("observationOnly") is True and isinstance(observed_run, dict):
                run = observed_run
            observed_statuses = [observed.get("status")] if isinstance(observed, dict) else []
            if isinstance(observed_run, dict):
                observed_statuses.append(observed_run.get("status"))
            for status in observed_statuses:
                if isinstance(status, str) and status != "unknown" and status not in _TEAM_TERMINAL_STATUSES:
                    raise ValueError("cleanup_task_active")
        statuses = record.get("status"), receipt.get("status"), run.get("status")
        active = {*TASK_ACTIVE_STATUSES, "dispatching", "waiting", "stopping", "preparing"}
        if any(status in active for status in statuses if isinstance(status, str)):
            raise ValueError("cleanup_task_active")
        source_status = statuses
        summary = {"status": "ready", "estimatedBytes": 0,
                   "resources": [{"kind": "launcher_task_record", "count": 1, "bytes": 0}],
                   "retained": [{"kind": "source_resources", "reason": "仅移除助理中的任务关联，源任务和共用资源均已保留。"}]}
        if target.kind == "dispatch":
            proof = await self._dispatch_terminal_proof(target, record)
            source_status = statuses, proof
            if proof[0] == "request_absent":
                summary["sourceConfirmed"] = proof[2]
        if target.kind == "team_run" and any(getattr(target, key) is not None
                and getattr(target, key) != run.get(key) for key in ("teamId", "flowId", "runId")):
            raise ValueError("cleanup_run_changed")
        if binding is not None and self.dispatch._project_read_binding(target.projectId)[1] != _read_root(binding):
            # A moved root would leave this reference pointing at an
            # unobservable source; a generation-only bump does not.
            raise ValueError("cleanup_source_moved")
        size = _size(path)
        plan = {"path": path, "bytes": size, "referenceOnly": True, "sourceStatus": source_status,
                "binding": _dispatch_binding(record) if target.kind == "dispatch" else binding,
                "record": record, "runBinding": tuple(run.get(key) for key in ("teamId", "flowId", "runId"))}
        summary["estimatedBytes"] = size
        summary["resources"] = [{"kind": "launcher_task_record", "count": 1, "bytes": size}]
        return plan, summary

    async def _team_plan(self, target):
        from .team_patrol import TeamPatrolObserver, _ID
        adapter = self.dispatch.management
        binding = self.dispatch._project_read_binding(target.projectId)
        key = adapter._key(target.projectId, target.originAction, target.requestId)
        path = adapter._root / (key + ".json")
        record = adapter._read(path)
        ref = {"projectId": target.projectId, "action": target.originAction, "requestId": target.requestId}
        if record.get("reference") != ref:
            raise ValueError("cleanup_reference_changed")
        observer = TeamPatrolObserver(self.dispatch)
        try:
            receipt = await observer._read_receipt(ref)
        except (BackendClientError, DispatchError) as error:
            # A missing source request record or a rotated management identity
            # can never re-confirm or resume this request; degrade to the
            # reference-only exit instead of orphaning the association.
            # Transport failures keep blocking so a retry can read real state.
            if error.code not in _TEAM_UNOBSERVABLE_RECEIPT_CODES:
                raise
            receipt = {}
        run = receipt.get("teamRun")
        run = run if isinstance(run, dict) else {}
        size = _size(path)
        if receipt.get("verified") is not True or receipt.get("status") != "completed":
            # An unverified receipt carries no authoritative run state: an
            # explicitly reported active status still blocks, and every other
            # permanently unconfirmable state degrades to removing only the
            # local association while the source team resources are retained.
            for status in (receipt.get("status"), run.get("status")):
                if isinstance(status, str) and status != "unknown" and status not in _TEAM_TERMINAL_STATUSES:
                    raise ValueError("cleanup_task_active")
            if any(getattr(target, name) is not None and isinstance(run.get(name), str)
                   and run[name] != getattr(target, name) for name in ("teamId", "flowId", "runId")):
                raise ValueError("cleanup_run_changed")
            if self.dispatch._project_read_binding(target.projectId)[1] != _read_root(binding):
                raise ValueError("cleanup_source_moved")
            run_binding = tuple(value if isinstance(value, str) and _ID.fullmatch(value) else None
                                for value in (run.get("teamId"), run.get("flowId"), run.get("runId")))
            return {"path": path, "record": record, "binding": binding, "runBinding": run_binding,
                    "revision": None, "status": receipt.get("status"), "bytes": size,
                    "referenceOnly": True}, {
                "status": "ready", "estimatedBytes": size,
                "resources": [{"kind": "launcher_task_record", "count": 1, "bytes": size}],
                "retained": [{"kind": "source_resources",
                              "reason": "源回执未确认，源团队、会话和成果均已保留；本次仅移除助理中的任务关联。"}],
                "sourceConfirmed": "receipt_unverified"}
        run = await observer._flow_run(ref, receipt) if target.originAction == "flow_start" else receipt.get("teamRun")
        if (not isinstance(run, dict) or any(not isinstance(run.get(name), str) or not _ID.fullmatch(run[name])
                for name in ("teamId", "flowId", "runId"))):
            raise ValueError("cleanup_source_unconfirmed")
        if any(getattr(target, name) is not None and run[name] != getattr(target, name)
               for name in ("teamId", "flowId", "runId")):
            raise ValueError("cleanup_run_changed")
        if run.get("status") not in _TEAM_TERMINAL_STATUSES:
            raise ValueError("cleanup_task_active")
        if self.dispatch._project_read_binding(target.projectId)[1] != _read_root(binding):
            raise ValueError("cleanup_source_moved")
        return {"path": path, "record": record, "binding": binding,
                "runBinding": tuple(run[name] for name in ("teamId", "flowId", "runId")),
                "revision": run.get("revision"), "status": run["status"], "bytes": size}, {
            "status": "ready", "estimatedBytes": size,
            "resources": [{"kind": "launcher_task_record", "count": 1, "bytes": size}],
            "retained": [{"kind": "shared_team_resources",
                          "reason": "团队、成员、运行历史和成果供其他功能共用，本次仅删除助理的任务关联记录。"}]}

    async def _reference_plan(self, target, row, path):
        receipt = row.get("receipt")
        if receipt is None:
            receipt = {}
        if not isinstance(receipt, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(row.get("requestDigest", ""))):
            raise ValueError("cleanup_source_unconfirmed")
        status = receipt.get("status") or row.get("status")
        if receipt.get("taskId"):
            raise ValueError("cleanup_reference_changed")
        proof = await self._dispatch_terminal_proof(target, row)
        size = _size(path)
        retained = [{"kind": "source_resources", "reason": "本次仅清理助理的任务关联，共用项目和其他源资源均已保留。"}]
        summary = {"status": "ready", "estimatedBytes": size,
                   "resources": [{"kind": "launcher_task_record", "count": 1, "bytes": size}], "retained": retained}
        if proof[0] == "request_absent":
            summary["sourceConfirmed"] = proof[2]
        return {"path": path, "binding": _dispatch_binding(row), "referenceOnly": True,
                "sourceStatus": (status, proof), "bytes": size}, summary

    async def _plan(self, target, payload):
        if self._model_only and target.localOnly:
            raise ValueError("cleanup_source_unconfirmed")
        if target.kind == "dispatch":
            path = self.dispatch._path(target.dispatchId)
        else:
            adapter = self.dispatch.management
            key = adapter._key(target.projectId, target.originAction, target.requestId)
            path = adapter._root / (key + ".json")
        if _absent(path):
            return self._completed_plan(target, payload, path)
        if target.kind == "team_run" and not _absent(self._marker_path(target)):
            # A prior atomic marker publication consumed this ID. Complete only
            # its interrupted local unlink; never re-contact native execution.
            return self._completed_plan(target, payload, path, pending_record=adapter._read(path))
        if target.localOnly:
            return await self._local_only_plan(target, path)
        if target.kind == "team_run":
            return await self._team_plan(target)
        row = self._row(target.dispatchId)
        self._check_dispatch_source(row, payload)
        if row.get("projectId") != target.projectId:
            raise ValueError("cleanup_reference_changed")
        path = self.dispatch._path(target.dispatchId)
        if not row.get("nativeTaskId"):
            return await self._reference_plan(target, row, path)
        receipt = row.get("receipt")
        receipt = {} if receipt is None else receipt
        if not isinstance(receipt, dict):
            raise ValueError("cleanup_source_unconfirmed")
        try:
            native = await self.dispatch._call(target.projectId,
                lambda client: client.preview_task_cleanup(task_id=row["nativeTaskId"]))
        except (BackendClientError, DispatchError) as error:
            # Mirror the unbound reference exits. An unregistered source
            # project, a re-bound project root and a source-confirmed task
            # absence can no longer observe the native task, so only the local
            # association is removed while every source resource is retained
            # and reported. Unconfirmed transport failures keep blocking so a
            # retry can still verify the real state.
            confirmed = {"PROJECT_NOT_AUTHORIZED": "project_unregistered",
                         "PROJECT_BINDING_CHANGED": "project_moved",
                         "TASK_NOT_FOUND": "task_absent"}.get(getattr(error, "code", None))
            if confirmed is None:
                raise
            # An absence exit must never remove a locally known active task's
            # last reference. A prior cleanup attempt still recovers through a
            # successful source read above, which never reaches this branch.
            if any(status in TASK_ACTIVE_STATUSES for status in (row.get("status"), receipt.get("status"))):
                raise ValueError("cleanup_task_active") from None
            size = _size(path)
            reason = {"project_unregistered": "源项目已不在授权注册表，源资源无法核验，已保留；本次仅移除助理中的任务关联。",
                      "project_moved": "源项目路径或绑定已变化，源资源可达性未验证，已保留；本次仅移除助理中的任务关联。",
                      "task_absent": "源任务已不存在，共用资源已保留；本次仅移除助理中的任务关联。"}[confirmed]
            return {"path": path, "binding": _dispatch_binding(row), "referenceOnly": True,
                    "sourceStatus": ("native_absent", confirmed), "bytes": size}, {
                "status": "ready", "estimatedBytes": size,
                "resources": [{"kind": "launcher_task_record", "count": 1, "bytes": size}],
                "retained": [{"kind": "source_resources", "reason": reason}],
                "sourceConfirmed": confirmed}
        if (not isinstance(native, dict) or native.get("taskId") != row["nativeTaskId"]
                or not isinstance(native.get("fingerprint"), str)):
            raise ValueError("cleanup_source_unconfirmed")
        if native.get("status", "ready") != "ready":
            # A successful preview that still reports retained sources (shared
            # sessions, unproven workspace ownership) can never turn "ready" by
            # operator action, so blocking here dead-ends the association.
            # Degrade to the reference-only exit: remove only the assistant-side
            # record and keep every source resource, exactly like _reference_plan.
            rows = [entry for entry in [*native.get("retained", []), *native.get("failures", [])]
                    if isinstance(entry, dict)]
            size = _size(path)
            return {"path": path, "binding": _dispatch_binding(row), "referenceOnly": True,
                    "nativeCleanup": "blocked",
                    "sourceStatus": ("native_blocked", tuple(sorted({str(entry.get("reason")) for entry in rows}))),
                    "bytes": size}, {
                "status": "ready", "nativeCleanup": "blocked", "estimatedBytes": size,
                "resources": [{"kind": "launcher_task_record", "count": 1, "bytes": size}],
                "retained": [{"kind": "source_resources",
                              "reason": "本次仅移除助理中的任务关联，源任务的共用或归属未确认资源均已保留。"},
                             *_retained(rows)]}
        return {"path": path, "binding": _dispatch_binding(row), "native": native, "bytes": _size(path)}, {
            "status": "ready", "estimatedBytes": _size(path) + max(0, int(native.get("estimatedBytes", 0))),
            "resources": [{"kind": "launcher_task_record", "count": 1, "bytes": _size(path)}, *native.get("resources", [])],
            "retained": _retained(native.get("retained", []))}

    async def _checked_plan(self, target, payload):
        plan, item = await self._plan(target, payload)
        # The Launcher card can explicitly remove an unobservable association.
        # Model cleanup requires terminal source proof, confirmed task absence,
        # or a durable marker for a previous cleanup.
        if self._model_only and plan.get("referenceOnly") and item.get("sourceConfirmed") != "task_absent":
            raise ValueError("cleanup_source_unconfirmed")
        return plan, item

    async def preview(self, payload):
        self._identity(payload)
        keys = [target_key(target) for target in payload.targets]
        if len(set(keys)) != len(keys):
            raise HTTPException(422, detail={"code": "TASK_CLEANUP_DUPLICATE"})
        items, plans = [], []
        for target, key in zip(payload.targets, keys):
            try:
                plan, item = await self._checked_plan(target, payload)
            except Exception as error:
                plan = None
                item = {"status": "blocked", "estimatedBytes": 0, "resources": [], "retained": [],
                        "reason": _failure_reason(error)}
            if self._model_only and plan and plan.get("alreadyDeleted") and plan.get("pendingRecord") is None:
                item["alreadyDeleted"] = True
                source = plan["markerData"].get("sourceCleanup")
                item["sourceCleanup"] = ("retained" if target.kind == "team_run" else
                                         source if source in ("deleted", "absent", "retained") else "unconfirmed")
            items.append({"key": key, "title": target.dispatchId if target.kind == "dispatch" else target.requestId, **item})
            plans.append(plan)
        self._identity(payload)
        token, now = secrets.token_hex(32), time.monotonic()
        async with self._lock:
            self._previews = OrderedDict((key, value) for key, value in self._previews.items() if now - value[0] < 300)
            while len(self._previews) >= 16:
                self._previews.popitem(last=False)
            self._previews[token] = (now, payload.model_dump(), plans)
        return {"schemaVersion": 1, "fingerprint": token, "estimatedBytes": sum(item["estimatedBytes"] for item in items), "items": items}

    async def execute(self, payload):
        self._identity(payload)
        async with self._lock:
            saved = self._previews.pop(payload.fingerprint, None)
        if saved is None or time.monotonic() - saved[0] >= 300 or saved[1] != payload.model_dump(exclude={"fingerprint"}):
            raise HTTPException(409, detail={"code": "TASK_CLEANUP_PREVIEW_EXPIRED"})
        items = []
        for target, plan in zip(payload.targets, saved[2]):
            self._identity(payload)
            item = {"key": target_key(target), "status": "blocked", "releasedBytes": 0, "retained": [], "failures": []}
            local_before = None
            local_paths = []
            native_delta = 0
            try:
                if plan is None:
                    raise ValueError("cleanup_preview_blocked")
                if plan.get("alreadyDeleted"):
                    if target.kind == "dispatch":
                        lock = self.dispatch._dispatch_lock(target.dispatchId)
                    else:
                        adapter = self.dispatch.management
                        key = adapter._key(target.projectId, target.originAction, target.requestId)
                        lock = adapter._locks.setdefault(key, anyio.Lock())
                    async with lock:
                        if plan.get("pendingRecord") is not None:
                            with cross_process_file_lock(plan["path"], timeout=0):
                                current, summary = self._completed_plan(target, payload, plan["path"],
                                    pending_record=plan["pendingRecord"])
                                if (current["markerData"] != plan["markerData"]
                                        or current["binding"][1] != _read_root(plan["binding"])):
                                    raise ValueError("cleanup_reference_changed")
                                self._identity(payload)
                                local_paths = [plan["path"]]
                                local_before = _size(plan["path"])
                                plan["path"].unlink()
                                item.update(status="deleted", alreadyDeleted=True, retained=summary["retained"])
                            items.append(item)
                            item["storageDeltaBytes"] = local_before
                            item["releasedBytes"] = local_before
                            continue
                        if not _absent(plan["path"]):
                            raise ValueError("cleanup_reference_changed")
                        current, summary = self._completed_plan(target, payload, plan["path"])
                        # Read bindings fence on the admitted root only (see
                        # `_read_root`); markerData is the same on-disk file.
                        if (current["markerData"] != plan["markerData"]
                                or current["binding"][1] != _read_root(plan["binding"])):
                            raise ValueError("cleanup_reference_changed")
                        self._identity(payload)
                        item.update(status="deleted", alreadyDeleted=True, retained=summary["retained"])
                elif target.kind == "dispatch":
                    async with self.dispatch._dispatch_lock(target.dispatchId):
                        row = self._row(target.dispatchId)
                        self._check_dispatch_source(row, payload)
                        if _dispatch_binding(row) != plan["binding"]:
                            raise ValueError("cleanup_reference_changed")
                        marker = self._marker_path(target)
                        local_paths = [plan["path"], marker]
                        local_before = sum(_size(path) for path in local_paths if path.exists())
                        if plan.get("referenceOnly"):
                            current, summary = await self._checked_plan(target, payload)
                            if (current is None or not current.get("referenceOnly") or any(current[key] != plan[key]
                                    for key in ("binding", "sourceStatus"))):
                                raise ValueError("cleanup_reference_changed")
                            if _dispatch_binding(self._row(target.dispatchId)) != plan["binding"]:
                                raise ValueError("cleanup_reference_changed")
                            item.update(status="deleted", retained=summary["retained"])
                            if summary.get("sourceConfirmed"):
                                item["sourceConfirmed"] = summary["sourceConfirmed"]
                            if summary.get("nativeCleanup"):
                                item["nativeCleanup"] = summary["nativeCleanup"]
                        if not plan.get("referenceOnly"):
                            # Persist recovery before an irreversible native request.
                            # Local-only removal must not become a native-cleanup retry.
                            self._identity(payload)
                            row["cleanupPending"] = True
                            self.dispatch._save(row)
                            native = plan["native"]
                            result = await self.dispatch._call(target.projectId, lambda client: client.cleanup_task(
                                task_id=row["nativeTaskId"], revision=native["revision"], fingerprint=native["fingerprint"]))
                            if not isinstance(result, dict) or result.get("taskId") != row["nativeTaskId"]:
                                raise ValueError("cleanup_receipt_invalid")
                            native_delta = result.get("storageDeltaBytes", result.get("releasedBytes", 0))
                            if type(native_delta) is not int:
                                raise ValueError("cleanup_accounting_invalid")
                            _retire_cleaned_session_turn(self.dispatch, row, result)
                            item.update(status=result.get("status", "partial"), releasedBytes=max(0, int(result.get("releasedBytes", 0))),
                                        retained=_retained(result.get("retained", [])), failures=[{
                                            "code": "TASK_RESOURCE_CLEANUP_FAILED", "message": "部分任务文件尚未删除，请重试清理。"
                                        } for failure in result.get("failures", []) if isinstance(failure, dict)])
                        if item["status"] == "deleted":
                            # This compact marker prevents a deleted dispatch ID
                            # from becoming a second execution after credential loss.
                            self._identity(payload)
                            if _dispatch_binding(self._row(target.dispatchId)) != plan["binding"]:
                                raise ValueError("cleanup_reference_changed")
                            # A reference-only plan is verified against the
                            # record's own binding digest, which equals the
                            # registry digest while the project stays admitted.
                            # Identity fields fence replay; agentId/
                            # directSessionId/localOnly are entry metadata
                            # only (never compared on later reads).
                            marker_data = {**self._marker_scope(target, payload,
                                plan["binding"][2] if plan.get("referenceOnly") else None),
                                "requestDigest": row["requestDigest"]}
                            source = ("deleted" if not plan.get("referenceOnly") else
                                      "absent" if item.get("sourceConfirmed") == "task_absent" else "retained")
                            marker_data["sourceCleanup"] = source
                            if self._model_only:
                                item["sourceCleanup"] = source
                            atomic_write_json(marker, marker_data, strict_replace=True)
                            _size(plan["path"])
                            plan["path"].unlink()
                            if self._model_only:
                                # Verify the exact marker and absent record before releasing the dispatch lock.
                                completed, _ = self._completed_plan(target, payload, plan["path"])
                                if completed["markerData"] != marker_data:
                                    raise ValueError("cleanup_completion_unconfirmed")
                                item["cleanupVerified"] = True
                            item["retained"].append({"kind": "deduplication_marker", "reason": "仅保留防止重复执行的最小摘要，不保存任务内容。"})
                else:
                    adapter = self.dispatch.management
                    key = adapter._key(target.projectId, target.originAction, target.requestId)
                    async with adapter._locks.setdefault(key, anyio.Lock()):
                        current, summary = await self._checked_plan(target, payload)
                        # Team plan bindings are `_project_read_binding`
                        # snapshots; fence on the admitted root only, the rest
                        # must still match exactly (see `_read_root`).
                        fields = ("record", "runBinding") if target.localOnly else (
                            "record", "runBinding", "revision", "status")
                        if (current is None or current["binding"][1] != _read_root(plan["binding"])
                                or any(current[key] != plan[key] for key in fields)):
                            raise ValueError("cleanup_reference_changed")
                        with cross_process_file_lock(current["path"], timeout=0):
                            if (not _absent(self._marker_path(target))
                                    or adapter._read(current["path"]) != current["record"]):
                                raise ValueError("cleanup_reference_changed")
                            self._identity(payload)
                            marker = self._marker_path(target)
                            local_paths = [current["path"], marker]
                            local_before = sum(_size(path) for path in local_paths if not _absent(path))
                            # Same split as the dispatch marker: identity keys
                            # fence replay, entry metadata is recorded only.
                            marker_data = {**self._marker_scope(target, payload),
                                           "associationIdentity": _association_identity(current["path"]),
                                           "associationFingerprint": _association_fingerprint(current["record"]),
                                           **dict(zip(("teamId", "flowId", "runId"), current["runBinding"]))}
                            atomic_write_json(marker, marker_data, strict_replace=True)
                            current["path"].unlink()
                            item.update(status="deleted", retained=[*summary["retained"],
                                {"kind": "deduplication_marker", "reason": "仅保留任务与身份标识的清理凭据，不保存任务内容。"}])
                            if summary.get("sourceConfirmed"):
                                item["sourceConfirmed"] = summary["sourceConfirmed"]
            except Exception as error:
                item["status"] = "partial" if item["releasedBytes"] else "blocked"
                item["failures"].append({"code": "TASK_CLEANUP_INCOMPLETE", "message": _failure_reason(error)})
            if local_before is not None:
                try:
                    delta = native_delta + local_before - sum(_size(path) for path in local_paths if path.exists())
                except (OSError, ValueError):
                    delta = 0
                    item["failures"].append({"code": "TASK_CLEANUP_ACCOUNTING_UNAVAILABLE", "message": "暂时无法核实已释放空间。"})
                item["storageDeltaBytes"] = delta
                item["releasedBytes"] = max(0, delta)
            items.append(item)
        delta = sum(item.get("storageDeltaBytes", item["releasedBytes"]) for item in items)
        return {"schemaVersion": 1, "releasedBytes": max(0, delta), "storageDeltaBytes": delta, "items": items}


def create_task_cleanup_router(dispatch, native, app):
    router = APIRouter()

    def identity():
        value = getattr(native, "assistant", None)
        if not isinstance(value, dict):
            value = getattr(app.state, "assistant", {}).get("assistant")
        return value

    service = TaskCleanup(dispatch, identity)
    dispatch.model_task_cleanup = TaskCleanup(dispatch, identity, model_only=True)

    @router.post("/api/assistant/task-cleanup/preview")
    async def preview(payload: CleanupPreview):
        return await service.preview(payload)

    @router.post("/api/assistant/task-cleanup/execute")
    async def execute(payload: CleanupExecute):
        return await service.execute(payload)

    return router
