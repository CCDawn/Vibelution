"""Durable associations for closed target operations; target owns execution."""
from __future__ import annotations

import hashlib
import inspect
import json
import re
import stat
from copy import deepcopy
from pathlib import Path

import anyio

from core.external_agent.backend_client import (
    BackendClientError,
    NativeSessionPostDeferred,
    NativeSessionReceiptNotAdmitted,
)
from core.infrastructure.atomic_io import atomic_write_json

from .dispatch import DispatchError, can_retry_on_backend_recovery


def _management_fingerprint(parameters: dict) -> str:
    encoded = json.dumps(parameters, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _legacy_page(rows, project_id, *, offset, limit, field, observer_id=None):
    result = {"projectId": project_id, field: [], "total": len(rows), "offset": offset,
              "nextOffset": None, "untrustedContent": True, "readOnly": True,
              "readyForCutover": False}
    if observer_id is not None:
        result["observerId"] = observer_id
    for row in rows[offset:offset + limit]:
        candidate = {**result, field: result[field] + [row]}
        if len(json.dumps(candidate, ensure_ascii=False)) > 3200:
            if not result[field]:
                return {"ok": False, "status": "unavailable", "error": "legacy_navigation_budget",
                        "projectId": project_id, "untrustedContent": True}
            break
        result[field].append(row)
    end = offset + len(result[field])
    result["nextOffset"] = end if end < len(rows) else None
    return result


# Keep catalog navigation comfortably inside the native tool-result cap after
# the action tool adds its source/untrusted wrapper and the model-result header.
_DOCUMENTATION_NAVIGATION_TARGET_CHARS = 3400
_DOCUMENTATION_SUMMARY_CHARS = 120
_DOCUMENTATION_NAVIGATION = (
    "本页用于 API 目录导航；summary 是不超过 120 字符的摘要，完整说明请用 api_describe 并传入原样 operationId。"
    "limit 是本次实际返回条数；若 nextOffset 非空，保持原 query/tag，"
    "用 nextOffset 作为下一次 api_catalog 的 offset 继续读取。"
)
_DOCUMENTATION_READ_ERROR = "API 目录读取失败；原始错误详情未透传，请检查文档服务状态。"
_DOCUMENTATION_ENTRY_ERROR = (
    "目录项完整元数据超过单页预算，未返回部分条目；请使用完整 operationId 调用 api_describe。"
)


def _documentation_wrapper_size(project_id: str, result: dict) -> int:
    """Measure the exact JSON shape emitted by personal_assistant_action_tool."""
    wrapped = {
        "source": "launcher-assistant",
        "untrustedContent": True,
        **result,
        "projectId": project_id,
    }
    return len(json.dumps(wrapped, ensure_ascii=False))


def _source_model_page(project_id: str, operation: str, result: dict) -> dict:
    """Budget the actual model wrapper without losing cursors or search hits."""
    page = deepcopy(result)
    if operation == "read" and _documentation_wrapper_size(project_id, page) > 3400:
        original = page["text"]
        low, high = 0, len(original)
        while low < high:
            middle = (low + high + 1) // 2
            candidate = {**page, "text": original[:middle], "nextCharOffset": page["charOffset"] + middle,
                         "nextLine": None, "truncated": True}
            if _documentation_wrapper_size(project_id, candidate) <= 3400:
                low = middle
            else:
                high = middle - 1
        if low == 0:
            raise DispatchError("Source page exceeds the model budget.", code="SOURCE_PAGE_UNAVAILABLE")
        page.update(text=original[:low], nextCharOffset=page["charOffset"] + low, nextLine=None, truncated=True)
    elif operation == "search":
        while _documentation_wrapper_size(project_id, page) > 3400:
            candidates = [row for row in page["items"] if row["text"]]
            if not candidates:
                raise DispatchError("Source page exceeds the model budget.", code="SOURCE_PAGE_UNAVAILABLE")
            row = max(candidates, key=lambda item: len(json.dumps(item["text"], ensure_ascii=False)))
            row["text"] = row["text"][:-1]
            row["snippetTruncated"] = True
    return {**page, "projectId": project_id}


def _documentation_navigation_entry(entry: dict) -> dict:
    projected = deepcopy(entry)
    summary = entry.get("summary")
    if isinstance(summary, str) and len(summary) > _DOCUMENTATION_SUMMARY_CHARS:
        projected["summary"] = summary[: _DOCUMENTATION_SUMMARY_CHARS - 3] + "..."
    return projected


def _documentation_catalog_response(result: dict, project_id: str, *, offset: int,
                                    total: int, operations: list[dict], truncated: bool,
                                    code: str | None = None, message: str | None = None,
                                    operation_id_hint: str | None = None) -> dict:
    # Catalog responses carry only these top-level protocol facts. In particular,
    # free-form target errors are never copied into the native model result.
    response = {
        key: deepcopy(result[key])
        for key in ("observedAt", "source", "untrustedContent")
        if key in result
    }
    response.update(
        ok=code is None,
        status="ok" if code is None else "error",
        operations=operations,
        offset=offset,
        limit=len(operations),
        total=total,
        truncated=truncated,
        nextOffset=(offset + len(operations)) if truncated and code is None else None,
        navigation=_DOCUMENTATION_NAVIGATION,
        projectId=project_id,
    )
    if code is not None:
        response.update(code=code, message=message or _DOCUMENTATION_READ_ERROR)
        if operation_id_hint is not None:
            response["operationIdHint"] = operation_id_hint
    return response


def _documentation_catalog_navigation(result: dict, project_id: str, parameters: dict) -> dict:
    """Return a complete, budget-safe navigation page from the closed SDK DTO."""
    requested_offset = parameters.get("offset", 0)
    offset = result.get("offset", requested_offset)
    if type(offset) is not int or offset < 0:
        offset = requested_offset if type(requested_offset) is int and requested_offset >= 0 else 0
    source_operations = result.get("operations")
    source_operations = source_operations if isinstance(source_operations, list) else []
    raw_total = result.get("total", offset + len(source_operations))
    total = raw_total if type(raw_total) is int and raw_total >= 0 else offset + len(source_operations)

    if result.get("ok") is False or result.get("status") == "error":
        return _documentation_catalog_response(
            result, project_id, offset=offset, total=total, operations=[], truncated=False,
            code="DOCUMENTATION_READ_FAILED", message=_DOCUMENTATION_READ_ERROR,
        )

    if (any(not isinstance(row, dict) for row in source_operations)
            or offset < total and not source_operations
            or source_operations and (offset >= total or offset + len(source_operations) > total)):
        return _documentation_catalog_response(
            result, project_id, offset=offset, total=total, operations=[], truncated=False,
            code="DOCUMENTATION_PAGE_INVALID",
            message="API 目录分页响应不完整，未返回条目；请重新从当前 offset 查询。",
        )

    selected: list[dict] = []
    for source_entry in source_operations:
        entry = _documentation_navigation_entry(source_entry)
        candidate_rows = [*selected, entry]
        more = offset + len(candidate_rows) < total
        candidate = _documentation_catalog_response(
            result, project_id, offset=offset, total=total,
            operations=candidate_rows, truncated=more,
        )
        if _documentation_wrapper_size(project_id, candidate) > _DOCUMENTATION_NAVIGATION_TARGET_CHARS:
            if selected:
                break
            operation_id = source_entry.get("operationId")
            hint = operation_id if isinstance(operation_id, str) and 0 < len(operation_id) <= 128 else None
            failed = _documentation_catalog_response(
                result, project_id, offset=offset, total=total, operations=[], truncated=True,
                code="DOCUMENTATION_ENTRY_TOO_LARGE", message=_DOCUMENTATION_ENTRY_ERROR,
                operation_id_hint=hint,
            )
            return failed
        selected = candidate_rows

    more = offset + len(selected) < total
    return _documentation_catalog_response(
        result, project_id, offset=offset, total=total,
        operations=selected, truncated=more,
    )


def _accepts_allow_revision_drift(fn) -> bool:
    try:
        param = inspect.signature(fn).parameters.get("allow_revision_drift")
    except (TypeError, ValueError):
        return False
    return param is not None and param.kind in (
        inspect.Parameter.KEYWORD_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    )


class ManagementAdapter:
    def __init__(self, profile_root: Path, projects, call, *, read_binding=None, read_authorization=None):
        self._root = Path(profile_root) / "assistant_management"
        self._project_provider = projects if callable(projects) else lambda: projects
        self._call = call
        self._read_binding = read_binding
        self._read_authorization = read_authorization
        self._locks: dict[str, anyio.Lock] = {}
        self._recovery_plans: dict[tuple[str, str], tuple[list[str], str]] = {}
        self._runtime_revision_drift: dict[str, dict[str, str]] = {}
        try:
            call_params = inspect.signature(call).parameters
        except (TypeError, ValueError):
            call_params = {}
        has_var_kw = any(param.kind is inspect.Parameter.VAR_KEYWORD for param in call_params.values())
        retry_param = call_params.get("retry_on_backend_recovery")
        op_param = call_params.get("operation")
        drift_param = call_params.get("allow_revision_drift")
        self._call_accepts_retry = has_var_kw or (
            retry_param is not None
            and retry_param.kind is inspect.Parameter.KEYWORD_ONLY
        )
        self._call_accepts_operation = self._call_accepts_retry and (
            has_var_kw
            or (op_param is not None and op_param.kind is inspect.Parameter.KEYWORD_ONLY)
        )
        self._call_accepts_revision_drift = self._call_accepts_operation and (
            has_var_kw
            or (drift_param is not None and drift_param.kind is inspect.Parameter.KEYWORD_ONLY)
        )

    async def _invoke_call(
        self,
        project_id: str,
        action,
        *,
        operation: str,
        allow_revision_drift: bool = False,
    ):
        """Route every management backend call through the centralized retry allowlist."""
        retry = can_retry_on_backend_recovery(operation)
        if allow_revision_drift and self._call_accepts_revision_drift:
            return await self._call(
                project_id,
                action,
                retry_on_backend_recovery=retry,
                operation=operation,
                allow_revision_drift=True,
            )
        if self._call_accepts_operation:
            return await self._call(
                project_id,
                action,
                retry_on_backend_recovery=retry,
                operation=operation,
            )
        if self._call_accepts_retry:
            return await self._call(
                project_id,
                action,
                retry_on_backend_recovery=retry,
            )
        return await self._call(project_id, action)

    @property
    def _projects(self):
        return self._project_provider()

    def _key(self, project_id, action, request_id):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        from core.web.services.external_management.contracts import ACTION_MODELS
        if action not in ACTION_MODELS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", request_id):
            raise DispatchError("Invalid management request.", code="INVALID_MANAGEMENT_REQUEST")
        return hashlib.sha256(json.dumps([project_id, str(self._projects[project_id]).casefold(), action, request_id]).encode()).hexdigest()

    def _read(self, path):
        try:
            with path.open("rb") as handle:
                content = handle.read(64 * 1024 + 1)
            if len(content) > 64 * 1024:
                raise ValueError("Management association exceeds limit")
            value = json.loads(content)
            if (isinstance(value, dict) and type(value.get("schemaVersion")) is int
                    and value["schemaVersion"] == 1 and re.fullmatch(r"[a-f0-9]{64}", value.get("fingerprint", ""))):
                return value
        except (OSError, ValueError, TypeError):
            pass
        raise DispatchError("Existing management association is unreadable; preserved without replay.", code="MANAGEMENT_STATE_INVALID")

    def list_requests(self, *, project_id=None, action="", offset=0, limit=10):
        from .management_discovery import list_requests
        return list_requests(self, project_id=project_id, action=action, offset=offset, limit=limit)

    def observation_only(self, project_id, action, request_id):
        """Local classification survives revocation and temporary source failure."""
        if action != "flow_start":
            return False
        key = self._key(project_id, action, request_id)
        return "flowObservation" in self._read(self._root / (key + ".json"))

    def runtime_observation_only(self, project_id, kind, resource_id, team_id, flow_id):
        """Exact denial-only marker survives source outages and task cleanup."""
        if kind != "team_run":
            return False
        from .migration_io import check_path
        path, identity = self._runtime_observation_path(project_id, resource_id, team_id, flow_id)
        check_path(path, missing_ok=True)
        try:
            path.lstat()
            matched = True  # Even a corrupt exact marker cannot authorize a wake.
        except FileNotFoundError:
            matched = False
        if self._runtime_observation_path(project_id, resource_id, team_id, flow_id) != (path, identity):
            raise DispatchError("Project authorization changed.", code="PROJECT_REGISTRY_RECONCILE_REQUIRED")
        return matched

    def _runtime_observation_path(self, project_id, run_id, team_id, flow_id):
        root = self._projects.get(project_id)
        if root is None:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        identity = {"schemaVersion": 1, "projectId": project_id, "projectRoot": str(root).casefold(),
                    "kind": "team_run", "runId": run_id, "teamId": team_id, "flowId": flow_id}
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return self._root / "runtime_observations" / (key + ".json"), identity

    def retain_runtime_observation(self, project_id, run_id, team_id, flow_id):
        """Operator repair only; no results, authority, or execution state."""
        from .migration_io import check_path, pinned_target_directory, strict_json
        if (not re.fullmatch(r"run-[a-f0-9]{40}", run_id)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", team_id)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", flow_id)):
            raise ValueError("invalid_runtime_observation")
        path, identity = self._runtime_observation_path(project_id, run_id, team_id, flow_id)
        with pinned_target_directory(path.parent, create=True):
            check_path(path, missing_ok=True)
            if path.exists():
                if path.stat().st_size > 4096 or strict_json(path.read_bytes()) != identity:
                    raise ValueError("runtime_observation_conflict")
            else:
                atomic_write_json(path, identity, strict_replace=True)
            if self._runtime_observation_path(project_id, run_id, team_id, flow_id) != (path, identity):
                raise ValueError("runtime_observation_project_changed")

    def association_lock(self, key):
        from core.infrastructure.file_lock import cross_process_file_lock
        # No awaits while held. Contention fails closed without blocking the host.
        return cross_process_file_lock(self._root / (key + ".json"), timeout=0)

    def _check_cleanup_fence(self, key):
        marker = self._root / "cleanup_tombstones" / (key + ".json")
        try:
            for parent in reversed(marker.parents):
                try:
                    info = parent.lstat()
                except FileNotFoundError:
                    return
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise OSError("Unsafe management cleanup path")
            try:
                marker.lstat()
            except FileNotFoundError:
                return
        except OSError:
            raise DispatchError("Management cleanup state cannot be checked; preserved without replay.",
                                code="MANAGEMENT_STATE_INVALID") from None
        # The scoped filename consumes the request even for legacy, unreadable
        # or differently owned markers. Never mint a new subject for that ID.
        raise DispatchError("This request was permanently cleaned; use a new request identity for new work.",
                            code="MANAGEMENT_ALREADY_CLEANED")

    @staticmethod
    def _check_epoch(client, record):
        if record.get("authorizationEpoch", "") != getattr(client, "management_epoch", ""):
            raise DispatchError("原请求属于已失效的管理身份，执行结果待确认。保留原编号，不重新提交。",
                                code="ORIGINAL_MANAGEMENT_IDENTITY_UNAVAILABLE")

    async def _call_original(self, project_id, record, action, *, operation: str = "management.original"):
        async def run(client):
            self._check_epoch(client, record)
            return await action(client)
        return await self._invoke_call(project_id, run, operation=operation)

    async def recover(self, project_id: str, *, turn_id: str, request_id: str, scopes: list[str]):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        plan_key = (project_id, turn_id)
        plan = self._recovery_plans.get(plan_key)
        if plan is None or plan[0] != scopes:
            raise DispatchError("本轮缺少匹配的授权核对结果，请一次核对本次任务的权限。",
                                code="RECOVERY_PLAN_UNAVAILABLE")
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_recover(
                request_id=request_id, scopes=scopes, challenge=plan[1]),
            operation="management.recover",
        )
        self._recovery_plans.pop(plan_key, None)
        return {**result, "projectId": project_id}

    async def project_authorization(self, project_id):
        """Inspect an existing grant without binding or resuming recovery."""
        return await self._bound_read(project_id, lambda client: client.project_authorization())

    async def invoke(self, project_id: str, *, action: str, request_id: str, parameters: dict,
                     cancelled=None, expected_authorization=None):
        from core.web.services.external_management.platform_actions import PLATFORM_ACTIONS
        never_replay = action in PLATFORM_ACTIONS or action in {"agent_archive", "agent_purge", "agent_purge_batch", "session_create", "session_message"}
        key = self._key(project_id, action, request_id)
        fingerprint = _management_fingerprint(parameters)
        path = self._root / (key + ".json")
        async with self._locks.setdefault(key, anyio.Lock()):
            # A request may have waited while main suspended project admission.
            # Reuse the provider gate before reading/replaying or writing intent.
            self._key(project_id, action, request_id)
            self._check_cleanup_fence(key)
            retrying = path.exists()
            if retrying:
                record = self._read(path)
                if record["fingerprint"] != fingerprint:
                    raise DispatchError("Request ID belongs to different parameters.", code="MANAGEMENT_CONFLICT")
            native_deferred = retrying and action == "session_message" and record.get("nativePreDispatchDeferred") in {
                "CONVERSATION_SEND_CANCELLED", "SESSION_WAITING_FOR_PERSON",
            }
            if retrying and not native_deferred:
                try:
                    result = await self._call_original(project_id, record,
                        lambda client: client.management_receipt(action=action, request_id=request_id),
                        operation="management.invoke_receipt_check")
                    team = result.get("teamRun")
                    resumable = (action == "team_run" and result.get("status") == "unknown"
                        and result.get("resumeAllowed") is True
                        and result.get("phase") in {"materialized", "flow_saved"}
                        and isinstance(team, dict) and bool(team.get("teamId")) and bool(team.get("flowId"))
                        and not team.get("runId"))
                    if not resumable:
                        return {**result, "projectId": project_id}
                    # Only the target can prove a frozen, fully materialized
                    # team is safe to continue. Replay the identical envelope
                    # through that same durable gate, never create a new key.
                except DispatchError as exc:
                    creation_denied = action == "session_create" and record.get("admissionDenied") == "SCOPE_DENIED"
                    if exc.code != "REQUEST_UNAVAILABLE" and not (creation_denied and exc.code == "SCOPE_DENIED"):
                        raise
                    if never_replay and (action == "session_message" or record.get("admissionDenied") != "SCOPE_DENIED"):
                        raise DispatchError("Original request receipt is unavailable; outcome remains unconfirmed.",
                                            code="OPERATION_UNCONFIRMED") from None
                    # Only an authenticated not-admitted result permits the
                    # original envelope to reach the target's durable gate.
            if not retrying:
                record = {"schemaVersion": 1, "fingerprint": fingerprint,
                          "reference": {"projectId": project_id, "action": action, "requestId": request_id}}
            # A missing target receipt cannot prove that an earlier control did
            # not run. Only this attempt's authenticated, pre-admission scope
            # denial permits the same key after its scope upgrade.
            async def execute(client):
                if expected_authorization is not None:
                    # Recheck on the actual writer after acquiring the project lock.
                    if {**await client.project_authorization(), "projectId": project_id} != expected_authorization:
                        raise DispatchError("Project permissions changed.", code="AUTHORIZATION_CONFLICT")
                if retrying:
                    self._check_epoch(client, record)
                else:
                    record["authorizationEpoch"] = getattr(client, "management_epoch", "")

                async def submit(*, require_existing):
                    if cancelled is not None and cancelled():
                        if action == "session_message":
                            raise NativeSessionPostDeferred("CONVERSATION_SEND_CANCELLED")
                        raise DispatchError("Subscription send was cancelled.", code="CONVERSATION_SEND_CANCELLED")
                    record.pop("admissionDenied", None)
                    record.pop("nativePreDispatchDeferred", None)
                    if never_replay or not retrying:
                        atomic_write_json(path, record)
                    return await client.management_action(action=action, request_id=request_id,
                        parameters=parameters, require_existing_subject=require_existing or action == "session_message",
                        **({"_subscription_cancelled": cancelled} if action == "session_message" else {}))

                try:
                    return await submit(require_existing=retrying)
                except NativeSessionPostDeferred as deferred:
                    from .conversations.native_adapter import NativeSubscriptionDeferred
                    if action != "session_message":
                        raise
                    record["nativePreDispatchDeferred"] = deferred.code
                    atomic_write_json(path, record)
                    raise NativeSubscriptionDeferred(deferred.code) from None
                except BackendClientError as denied:
                    initialize = getattr(client, "initialize_session_create_scope", None)
                    if action != "session_create" or denied.code != "SCOPE_DENIED" or initialize is None:
                        raise
                    # A cancellation or failure during scope initialization still
                    # leaves a definitively denied Session request safe to retry.
                    record["admissionDenied"] = "SCOPE_DENIED"
                    atomic_write_json(path, record)
                    self._key(project_id, action, request_id)
                    try:
                        initialized = await initialize(request_id)
                    except (BackendClientError, OSError) as exc:
                        raise denied from exc
                    if not initialized:
                        raise
                self._key(project_id, action, request_id)
                self._check_epoch(client, record)
                return await submit(require_existing=True)
            try:
                result = await self._invoke_call(project_id, execute, operation="management.invoke")
            except DispatchError as exc:
                if never_replay and exc.code == "SCOPE_DENIED":
                    record["admissionDenied"] = "SCOPE_DENIED"
                    atomic_write_json(path, record)
                raise
            return {**result, "projectId": project_id}

    async def native_subscription_receipt(self, project_id: str, *, request_id: str, parameters: dict):
        from .conversations.native_adapter import NativeSubscriptionDeferred, NATIVE_PRE_DISPATCH_REASONS

        action = "session_message"
        key = self._key(project_id, action, request_id)
        async with self._locks.setdefault(key, anyio.Lock()):
            self._key(project_id, action, request_id)
            self._check_cleanup_fence(key)
            record = self._read(self._root / (key + ".json"))
            reference = {"projectId": project_id, "action": action, "requestId": request_id}
            proof = record.get("nativePreDispatchDeferred")

            async def read_original(client):
                try:
                    return await client.management_receipt(action=action, request_id=request_id)
                except NativeSessionReceiptNotAdmitted as exc:
                    # The target's original, authorized GET must agree that no
                    # native write was admitted before reusing the local proof.
                    if (proof in NATIVE_PRE_DISPATCH_REASONS and record.get("reference") == reference
                            and record["fingerprint"] == _management_fingerprint(parameters)
                            and exc.request_id == request_id):
                        raise NativeSubscriptionDeferred(proof) from None
                    raise

            result = await self._call_original(project_id, record, read_original, operation="management.receipt")
            return {**result, "projectId": project_id}

    async def receipt(self, project_id: str, *, action: str, request_id: str):
        key = self._key(project_id, action, request_id)
        record = self._read(self._root / (key + ".json"))
        if action == "flow_start" and "flowObservation" in record:
            run = await self.observed_flow_run(project_id, request_id=request_id)
            return {"status": "completed", "action": action, "requestId": request_id,
                    "verified": True, "reused": True, "projectId": project_id, "observationOnly": True,
                    "flow": {"source": "native-flow-definition", "untrustedContent": True,
                             "action": action, "verified": True, **{key: run[key] for key in
                             ("teamId", "flowId", "runId", "status", "revision")}}}
        result = await self._call_original(project_id, record,
            lambda client: client.management_receipt(action=action, request_id=request_id),
            operation="management.receipt")
        return {**result, "projectId": project_id}

    async def observed_flow_run(self, project_id: str, *, request_id: str):
        from .receipt_recovery import observe
        return await observe(self, project_id, request_id)

    async def flow_result(self, project_id: str, *, request_id: str, team_id: str, flow_id: str,
                          run_id: str, offset: int = 0, expected_hash: str | None = None):
        from .management_projection import project_flow_result
        if self._read_binding is None:
            raise DispatchError("Project authorization cannot be checked.", code="FLOW_RESULT_UNAVAILABLE")
        binding = self._read_binding(project_id)
        key = self._key(project_id, "flow_start", request_id)
        self._check_cleanup_fence(key)
        path = self._root / (key + ".json")
        record = self._read(path)
        if record.get("reference") != {"projectId": project_id, "action": "flow_start", "requestId": request_id}:
            raise DispatchError("Original flow association is unavailable.", code="MANAGEMENT_STATE_INVALID")
        if "flowObservation" in record:
            from .receipt_recovery import observe
            result = await observe(self, project_id, request_id, metadata_only=False)
        else:
            result = await self._call_original(project_id, record, lambda client: client.management_flow_result(
                request_id=request_id, team_id=team_id, flow_id=flow_id, run_id=run_id),
                operation="management.flow_result")
        if any(result.get(field) != expected for field, expected in (
                ("requestId", request_id), ("teamId", team_id), ("flowId", flow_id), ("runId", run_id))):
            raise DispatchError("Flow result identity changed.", code="FLOW_RESULT_UNAVAILABLE")
        page = project_flow_result(result, project_id, offset=offset, expected_hash=expected_hash)
        if self._read_binding(project_id) != binding:
            raise DispatchError("Project authorization changed during the result read.", code="PROJECT_REGISTRY_RECONCILE_REQUIRED")
        self._check_cleanup_fence(key)
        if self._read(path) != record:
            raise DispatchError("Original flow association changed during the result read.", code="MANAGEMENT_STATE_INVALID")
        return page

    async def team_result(self, project_id: str, *, request_id: str, offset: int = 0, expected_hash: str | None = None):
        # Reuse the original local association and target subject; reading a
        # result never admits or resumes a team run.
        if self._read_binding is None:
            raise DispatchError("Project authorization cannot be checked.", code="TEAM_RESULT_UNAVAILABLE")
        binding = self._read_binding(project_id)
        record = self._read(self._root / (self._key(project_id, "team_run", request_id) + ".json"))
        result = await self._call_original(project_id, record,
            lambda client: client.management_team_result(request_id=request_id),
            operation="management.team_result")
        identity = {key: result[key] for key in ("status", "text", "truncated")}
        digest = hashlib.sha256(json.dumps(identity, ensure_ascii=True, sort_keys=True).encode("ascii")).hexdigest()
        if expected_hash is not None and expected_hash != digest:
            raise DispatchError("Team result changed; restart the result read.", code="TEAM_RESULT_CHANGED")
        text = result["text"]
        if offset > len(text):
            raise DispatchError("Team result offset is invalid.", code="TEAM_RESULT_UNAVAILABLE")
        page = {"projectId": project_id, "requestId": request_id, "status": result["status"],
                "text": "", "offset": offset, "nextOffset": None, "resultHash": digest,
                "sourceTruncated": result["truncated"], "untrustedContent": True}
        low, high = 0, len(text) - offset
        while low < high:
            middle = (low + high + 1) // 2
            end = offset + middle
            candidate = {**page, "text": text[offset:end], "nextOffset": end if end < len(text) else None}
            if _documentation_wrapper_size(project_id, candidate) <= 3400:
                low = middle
            else:
                high = middle - 1
        if low == 0 and offset < len(text):
            raise DispatchError("Team result page exceeds the model budget.", code="TEAM_RESULT_UNAVAILABLE")
        end = offset + low
        if self._read_binding(project_id) != binding:
            raise DispatchError("Project authorization changed during the result read.", code="PROJECT_REGISTRY_RECONCILE_REQUIRED")
        return {**page, "text": text[offset:end], "nextOffset": end if end < len(text) else None}

    async def agent(self, project_id: str, *, agent_id: str):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_agent(agent_id=agent_id), operation="management.agent"
        )
        return {**result, "projectId": project_id}

    async def agent_purge_preview(self, project_id: str, *, agent_id: str):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_agent_purge_preview(agent_id=agent_id),
            operation="management.agent_purge_preview",
        )
        return {**result, "projectId": project_id}

    async def avatar_options(self, project_id: str, **query):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_avatar_options(**query), operation="management.avatar_options"
        )
        return {**result, "projectId": project_id}

    async def agent_list(self, project_id: str, **parameters):
        if self._read_binding is None:
            raise DispatchError("Project authorization cannot be checked.", code="AGENT_DIRECTORY_UNAVAILABLE")
        binding = self._read_binding(project_id)
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_agent_list(**parameters), operation="management.agent_list"
        )
        page = {**result, "projectId": project_id, "agents": []}
        for row in result["agents"]:
            candidate = {**page, "agents": [*page["agents"], row]}
            end = result["offset"] + len(candidate["agents"])
            candidate["nextOffset"] = end if end < result["total"] else None
            if _documentation_wrapper_size(project_id, {**candidate, "directoryVersion": 1}) > 3400:
                if not page["agents"]:
                    raise DispatchError("Agent directory row exceeds the model budget.", code="AGENT_DIRECTORY_UNAVAILABLE")
                break
            page = candidate
        if self._read_binding(project_id) != binding:
            raise DispatchError("Project authorization changed during the directory read.", code="PROJECT_REGISTRY_RECONCILE_REQUIRED")
        return page

    async def session_list(self, project_id: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_session_list(**parameters), operation="management.session_list"
        )
        return {**result, "projectId": project_id}

    async def active_tasks(self, project_id: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_active_tasks(**parameters), operation="management.active_tasks"
        )
        return {**result, "projectId": project_id}

    def runtime_revision_drift(self, project_id: str) -> dict[str, str] | None:
        """Return bounded short-revision lag observed by the latest patrol runtime read."""
        drift = self._runtime_revision_drift.get(project_id)
        return dict(drift) if drift is not None else None

    async def runtime(
        self,
        project_id: str,
        operation: str,
        *,
        allow_revision_drift: bool = False,
        **parameters,
    ):
        patrol_drift = bool(allow_revision_drift) and operation in {"list", "get"}
        observed_drift: dict[str, dict[str, str] | None] = {}

        async def reader(client):
            if patrol_drift and _accepts_allow_revision_drift(client.management_runtime):
                result = await client.management_runtime(
                    operation, allow_revision_drift=True, **parameters
                )
            else:
                result = await client.management_runtime(operation, **parameters)
            if patrol_drift:
                drift = getattr(client, "revision_drift", None)
                observed_drift["value"] = dict(drift) if isinstance(drift, dict) else None
            return result

        try:
            bound = await self._bound_read(
                project_id,
                reader,
                operation="management.runtime.patrol_read" if patrol_drift else "management.runtime",
                allow_revision_drift=patrol_drift,
            )
        except Exception:
            if patrol_drift:
                self._runtime_revision_drift.pop(project_id, None)
            raise
        if patrol_drift:
            drift_value = observed_drift.get("value")
            if isinstance(drift_value, dict):
                self._runtime_revision_drift[project_id] = drift_value
            else:
                self._runtime_revision_drift.pop(project_id, None)
        return bound

    async def platform_overview(self, project_id: str, **parameters):
        return await self._bound_read(
            project_id,
            lambda client: client.management_platform_overview(**parameters),
            operation="management.platform_overview",
        )

    async def team_recovery(self, project_id: str, **parameters):
        return await self._bound_read(
            project_id,
            lambda client: client.management_team_recovery(**parameters),
            operation="management.team_recovery",
        )

    async def _bound_read(
        self,
        project_id,
        reader,
        *,
        operation: str = "management.bound_read",
        allow_revision_drift: bool = False,
    ):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        before = self._read_binding(project_id) if self._read_binding else self._projects[project_id]
        result = await self._invoke_call(
            project_id,
            reader,
            operation=operation,
            allow_revision_drift=allow_revision_drift,
        )
        after = self._read_binding(project_id) if self._read_binding else self._projects.get(project_id)
        if project_id not in self._projects or before != after:
            raise DispatchError("Project authorization changed.", code="PROJECT_BINDING_CHANGED")
        return {**result, "projectId": project_id}

    async def knowledge_catalog(self, project_id: str, **parameters):
        return await self._bound_read(
            project_id,
            lambda client: client.management_knowledge_catalog(**parameters),
            operation="management.knowledge_catalog",
        )

    async def reconciliation(self, project_id: str, **parameters):
        async def read(client):
            key = self._key(project_id, parameters["action"], parameters["request_id"])
            path = self._root / (key + ".json")
            if path.exists():
                self._check_epoch(client, self._read(path))
            return await client.management_reconciliation(**parameters)

        return await self._bound_read(project_id, read, operation="management.reconciliation")

    async def research(self, project_id: str, **parameters):
        return await self._bound_read(
            project_id, lambda client: client.management_research(**parameters), operation="management.research"
        )

    async def asset(self, project_id: str, operation: str, **parameters):
        if operation == "dispatch-access":
            return await self._bound_read(
                project_id, lambda client: client.management_asset(operation, **parameters), operation="management.asset"
            )
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        from .management_projection import ManagementAssetView, project_management_asset
        view = ManagementAssetView.model_validate({key: parameters.pop(key) for key in tuple(parameters)
            if key in ManagementAssetView.model_fields})
        result = await self._bound_read(
            project_id, lambda client: client.management_asset(operation, **parameters), operation="management.asset"
        )
        result = {key: value for key, value in result.items() if key != "projectId"}
        action = {"team": "team_asset_get", "team-archive": "team_archive_preview", "tool-policy": "agent_tool_policy_get", "knowledge-acl": "knowledge_acl_get",
                  "agent-config": "agent_config_get", "agent-prompt": "agent_prompt_get", "tool-policy-inspect": "agent_tool_policy_inspect"}[operation]
        return project_management_asset(action, result, project_id, view.model_dump())

    async def flow(self, project_id: str, operation: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_flow(operation, **parameters), operation="management.flow"
        )
        return {**result, "projectId": project_id}

    async def source(self, project_id: str, operation: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_source(operation, **parameters), operation="management.source"
        )
        return _source_model_page(project_id, operation, result)

    async def team_list(self, project_id: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_team_list(**parameters), operation="management.team_list"
        )
        return {**result, "projectId": project_id}

    async def authorization_status(self, project_id: str, *, planned_scopes: list[str] | None = None, turn_id: str = ""):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        parameters = {"planned_scopes": planned_scopes} if planned_scopes else {}
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_authorization_status(**parameters),
            operation="management.authorization_status_read_only",
        )
        challenge = result.pop("recovery_challenge", None)
        if turn_id and planned_scopes:
            key = (project_id, turn_id)
            self._recovery_plans.pop(key, None)
            if challenge:
                self._recovery_plans[key] = (planned_scopes, challenge)
                if len(self._recovery_plans) > 64:
                    self._recovery_plans.pop(next(iter(self._recovery_plans)))
                result["recoveryPlanAvailable"] = True
        return {**result, "projectId": project_id}

    async def legacy_observers(self, project_id: str, *, offset=0, limit=3):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_legacy_observers(),
            operation="management.legacy_observers",
        )
        rows = [{key: row[key] for key in ("observerId", "status", "sourceAgentId", "sourceSessionId")}
                | {"whitelistedMessageCount": len(row["legacyMessageIds"]), "actions": ["read_receipt"]}
                for row in result["observers"]]
        return _legacy_page(rows, project_id, offset=offset, limit=limit, field="observers")

    async def legacy_receipts(self, project_id: str, *, observer_id: str, offset=0, limit=3):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_legacy_receipts(observer_id),
            operation="management.legacy_receipts",
        )
        rows = [{key: value for key, value in row.items() if key != "receipts"} for row in result["dispatches"]]
        return _legacy_page(rows, project_id, offset=offset, limit=limit,
                            field="dispatches", observer_id=observer_id)

    async def team(self, project_id: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_team(**parameters), operation="management.team"
        )
        return {**result, "projectId": project_id}

    async def team_knowledge(self, project_id: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_team_knowledge(**parameters),
            operation="management.team_knowledge",
        )
        return {**result, "projectId": project_id}

    async def room_list(self, project_id: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_room_list(**parameters), operation="management.room_list"
        )
        return {**result, "projectId": project_id}

    async def room(self, project_id: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_room(**parameters), operation="management.room"
        )
        return {**result, "projectId": project_id}

    async def session_parameters(self, project_id: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_session_parameters(**parameters),
            operation="management.session_parameters",
        )
        return {**result, "projectId": project_id}

    async def session(self, project_id: str, *, session_id: str):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id, lambda client: client.management_session(session_id=session_id), operation="management.session"
        )
        return {**result, "projectId": project_id}

    async def observe_native_subscription(self, project_id: str, *, session_id: str):
        async def observe(client):
            summary = await client.management_session_content_summary(
                session_id=session_id, max_turns=8, max_message_chars=420, max_total_chars=3000, include_activity=True,
            )
            activity = await client.management_session(session_id=session_id)
            return {"summary": summary, "session": activity["session"]}

        return await self._bound_read(project_id, observe, operation="management.subscription_observe")

    async def native_subscription_authorization(self, project_id: str):
        return await self._bound_read(
            project_id, lambda client: client.management_authorization_status(),
            operation="management.subscription_authorization",
        )

    async def cli_terminal_read(self, project_id: str, **parameters):
        async def observe(client):
            result = await client.management_cli_terminal_read(**parameters)
            if result["projectId"] != project_id:
                raise DispatchError("CLI terminal project changed.", code="PROJECT_BINDING_CHANGED")
            return result

        return await self._bound_read(project_id, observe, operation="management.cli_terminal_read")

    async def session_content_summary(self, project_id: str, **parameters):
        return await self._bound_read(
            project_id,
            lambda client: client.management_session_content_summary(**parameters),
            operation="management.session_content_summary",
        )

    async def session_config(self, project_id: str, *, session_id: str):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_session_config(session_id=session_id),
            operation="management.session_config",
        )
        return {**result, "projectId": project_id}

    async def session_config_compare(self, project_id: str, *, session_id: str):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_session_config_compare(session_id=session_id),
            operation="management.session_config_compare",
        )
        return {**result, "projectId": project_id}

    async def documentation(self, project_id: str, **parameters):
        if project_id not in self._projects:
            raise DispatchError("Project is not authorized.", code="PROJECT_NOT_AUTHORIZED")
        if parameters.get("operation_id") is not None:
            from .documentation_projection import DocumentationNodeQuery, project_documentation_node

            # Local view fields never become HTTP/SDK parameters or permissions.
            query = DocumentationNodeQuery.model_validate(parameters)
            result = await self._invoke_call(
                project_id,
                lambda client: client.management_documentation(operation_id=query.operation_id),
                operation="management.documentation",
            )
            return project_documentation_node(result, project_id, query)
        result = await self._invoke_call(
            project_id,
            lambda client: client.management_documentation(**parameters),
            operation="management.documentation",
        )
        return _documentation_catalog_navigation(result, project_id, parameters)
