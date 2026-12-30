"""Launcher-only transport adapter over the unchanged external Agent SDK."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from core.external_agent.backend_client import BackendClientError, ManagedAgentBackendClient, _read_json
from core.infrastructure.launcher_assistant_authority import current_launcher_authority

_EXTERNAL_PREFIX = "/api/v1/external-agent/"
_LOCAL_PREFIX = "/api/local-assistant/v1/external-agent/"
_PLATFORM_CLEANUP_PREFIX = "/api/local-assistant/v1/platform-cleanup/"
_PLATFORM_CLEANUP_PATHS = {
    "delete_archived_session": _PLATFORM_CLEANUP_PREFIX + "sessions/archived/delete",
    "purge_retired_session_record": _PLATFORM_CLEANUP_PREFIX + "sessions/retired/purge",
    "purge_archived_agent": _PLATFORM_CLEANUP_PREFIX + "agents/archived/purge",
}
_RECOVERY_PREFIX = "/api/v1/launcher-assistant-management/subjects/recovery/"


class LocalAssistantBackendClient(ManagedAgentBackendClient):
    """Route task traffic only when the host explicitly supplied local authority."""

    def _runtime_descriptor(self) -> dict[str, str]:
        from core.infrastructure.server_workbench import server_workbench
        server = server_workbench(self.project_root)
        if server:
            return {"baseUrl": f"http://127.0.0.1:{server.port}",
                    "runtimeSourceRevision": server.revision}
        return super()._runtime_descriptor()

    def __init__(self, project_root: Path, *, capability: str | None = None, **kwargs: Any) -> None:
        credential = current_launcher_authority() if capability is None else capability
        if credential is not None and (not isinstance(credential, str)
                or (credential != "" and re.fullmatch(r"[A-Za-z0-9_-]{32,128}", credential, re.ASCII) is None)):
            raise ValueError("Invalid Launcher authority credential.")
        # Keep this out of the inherited SDK state/ledger. File access belongs
        # exclusively to host bootstrap and the backend verifier.
        self._launcher_capability = credential or ""
        super().__init__(project_root, **kwargs)

    async def initialize_project_access(self):
        """Provision this Launcher's own project subject once, under the project lock."""
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        from core.web.services.external_management.contracts import SCOPES

        saved = self._state.get("management") or {}
        if (not self._launcher_capability or not is_launcher_assistant_process()
                or saved.get("launcherDefaultsApplied") or saved.get("pendingRecovery") or saved.get("revoked")):
            return
        grant = await self._management_grant(require_existing=False)
        try:
            current = await self._authorization_state(grant)
        except BackendClientError as exc:
            # Only the original recovery flow may replace a lost server subject.
            if exc.code == "SUBJECT_DENIED":
                return
            raise
        missing = sorted(set(SCOPES).difference(current["scopes"]))
        if missing:
            # Reconcile a lost response from the server state on the next connection.
            # Never return the provisioning receipt as the result of a user's operation.
            key = f'{current["subjectId"]}:{current["grantRevision"]}'
            try:
                receipt = await super().management_action(
                    action="authorization_upgrade", request_id="launcher-defaults-" + hashlib.sha256(key.encode()).hexdigest(),
                    parameters={"expected_scopes": current["scopes"], "add_scopes": missing})
            except BackendClientError as exc:
                raise BackendClientError("Could not initialize Launcher project access.", code=exc.code) from exc
            if receipt["status"] != "completed" or not receipt.get("verified"):
                raise BackendClientError("Unconfirmed Launcher project access.", code="OPERATION_UNCONFIRMED")
        # Explicit reductions after setup survive reconnection. The marker lives
        # with the credential, never in another registry or in a global preference.
        async with self._state_lock:
            saved = self._state["management"]
            if saved.get("subjectId") != current["subjectId"] or saved.get("binding") != current["binding"]:
                raise BackendClientError("Launcher binding changed.", code="RUNTIME_IDENTITY_MISMATCH")
            if not missing:
                saved.update(scopes=current["scopes"], grantRevision=current["grantRevision"])
            saved["launcherDefaultsApplied"] = True
            self._save_state_locked()

    def _session_create_launcher_authority(self) -> str:
        return self._launcher_capability

    def _can_initialize_session_create_scope(self) -> bool:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        from core.assistant_runtime import native
        from core.web.services.local_assistant.management_permissions import ManagementPermissionError, read

        if not self._launcher_capability or not is_launcher_assistant_process():
            return False
        try:
            return read(native._AGENT_ID)["preset"] == "full_access"
        except ManagementPermissionError:
            return False

    async def initialize_session_create_scope(self, request_id: str) -> bool:
        if not self._can_initialize_session_create_scope():
            return False
        grant = await self._original_management_grant(require_original=True, require_complete=True)
        current = await self._authorization_state(grant)
        if "sessions:create" in current["scopes"]:
            return True
        scope_request = "session-create-scope-" + hashlib.sha256(request_id.encode("ascii")).hexdigest()
        try:
            receipt = await super().management_action(action="authorization_upgrade", request_id=scope_request,
                parameters={"expected_scopes": current["scopes"], "add_scopes": ["sessions:create"]},
                _initial_session_create=True)
        except BackendClientError as exc:
            if exc.code not in {"AUTHORIZATION_CONFLICT", "IDEMPOTENCY_CONFLICT", "BACKEND_TIMEOUT"}:
                raise
            receipt = None  # The current grant can resolve a competing or timed-out upgrade.
        if receipt is not None and receipt["status"] == "completed":
            return True
        return "sessions:create" in (await self._authorization_state(grant))["scopes"]

    async def management_agent_list(self, **parameters) -> dict[str, Any]:
        return await super().management_agent_list(**{**parameters,
            "dispatch_context": "launcher_local" if self._launcher_capability else "external"})

    async def execution_profile(self, *, agent_id: str, permission_profile: str, required_tools: list[str]) -> dict:
        from pydantic import ValidationError
        from .task_preflight import ExecutionProfile, RequiredTools

        if not self._launcher_capability:
            raise BackendClientError("Launcher authority required.", code="LAUNCHER_AUTHORITY_REQUIRED")
        required = RequiredTools(required_tools=required_tools).required_tools
        if permission_profile not in {"read_only", "workspace_write"}:
            raise BackendClientError("Unsupported task profile.", code="INVALID_DISPATCH")
        query = urlencode([("permission_profile", permission_profile), *[("required_tools", name) for name in required]])
        value = await self._request_json("GET", _LOCAL_PREFIX + "agents/" + quote(agent_id, safe="")
            + "/execution-profile?" + query, management_auth=("launcher-local", self._launcher_capability))
        try:
            profile = ExecutionProfile.model_validate(value)
            if (profile.agentId != agent_id or profile.permissionProfile != permission_profile
                    or profile.requiredTools != required):
                raise ValueError("Execution profile changed request identity")
        except (ValidationError, ValueError):
            raise BackendClientError("Task execution capabilities could not be verified.",
                                     code="BACKEND_PROTOCOL_ERROR") from None
        return profile.model_dump()

    @property
    def management_epoch(self) -> str:
        return (self._state.get("management") or {}).get("recoveryEpoch", "")

    async def _management_grant(self, *, require_existing: bool):
        saved = self._state.get("management") or {}
        if self._launcher_capability and saved.get("subjectId") and saved.get("capability"):
            if saved.get("revoked"):
                raise BackendClientError("Management authorization revoked.", code="SUBJECT_REVOKED")
            # A normal read/write must never mint a subject after store loss.
            return await self._original_management_grant(require_original=True, require_complete=True)
        return await super()._management_grant(require_existing=require_existing)

    async def _recovery_source(self):
        from core.web.services.external_management.recovery import RecoveryIdentity

        if not self._launcher_capability:
            raise BackendClientError("Launcher authority required.", code="LAUNCHER_AUTHORITY_REQUIRED")
        old = await self._original_management_grant(require_original=True, require_complete=True)
        if old.get("revoked"):
            raise BackendClientError("Management authorization revoked.", code="SUBJECT_REVOKED")
        try:
            return RecoveryIdentity.model_validate({"client_id": old.get("clientId"),
                "subject_id": old["subjectId"], "expected_binding": old["binding"]}).model_dump()
        except ValueError:
            raise BackendClientError("Original credentials are invalid.", code="UNKNOWN_MANAGEMENT_SUBJECT") from None

    def _recovery_challenge(self, payload: dict, scopes: list[str]) -> str:
        from core.web.services.external_management.store import digest
        return hmac.digest(self._launcher_capability.encode(), digest([payload, scopes]).encode(), "sha256").hex()

    def _save_recovery_state_locked(self, management: dict) -> None:
        previous = self._state["management"]
        self._state["management"] = management
        try:
            self._save_state_locked()
        except OSError:
            self._state["management"] = previous
            raise BackendClientError("Unable to persist management recovery state.", code="RECOVERY_STATE_UNAVAILABLE") from None

    async def management_authorization_status(self, *, planned_scopes: list[str] | None = None):
        pending = (self._state.get("management") or {}).get("pendingRecovery")
        if pending:
            await self.management_recover(**pending)
        try:
            return await super().management_authorization_status()
        except BackendClientError as exc:
            if exc.code != "SUBJECT_DENIED" or not self._launcher_capability:
                raise
            original = exc
        payload = await self._recovery_source()
        try:
            plan = await self._request_json("POST", _RECOVERY_PREFIX + "check",
                management_auth=("launcher-local", self._launcher_capability), json_payload=payload)
        except BackendClientError as exc:
            if exc.code in {"ORIGINAL_GRANT_PRESENT", "BACKEND_ERROR"}:
                raise original from None
            raise
        if plan.get("available") is not True:
            raise original
        result = {"status": "recovery_required", "scopes": []}
        if planned_scopes:
            result["recovery_challenge"] = self._recovery_challenge(payload, planned_scopes)
        return result

    async def management_recover(self, *, request_id: str, scopes: list[str], challenge: str) -> dict:
        from core.web.services.external_management.contracts import BoundSubjectResponse
        from core.web.services.external_management.recovery import RecoverSubject, recovery_key

        async with self._state_lock:
            payload = await self._recovery_source()
            if not secrets.compare_digest(challenge, self._recovery_challenge(payload, scopes)):
                raise BackendClientError("Recovery approval is stale.", code="RECOVERY_CONFLICT")
            binding = payload["expected_binding"]
            key = recovery_key(binding, payload["client_id"], payload["subject_id"])
            expected_client = "recovered-" + key
            expected_subject = "ops-" + key[:32]
            payload = RecoverSubject.model_validate({**payload, "request_id": request_id, "scopes": scopes}).model_dump()
            scopes = payload["scopes"]
            old = self._state["management"]
            approved = {"request_id": request_id, "scopes": scopes, "challenge": challenge}
            pending = old.get("pendingRecovery")
            if pending is not None and pending != approved:
                raise BackendClientError("An earlier recovery is unresolved.", code="RECOVERY_CONFLICT")
            if pending is None:
                self._save_recovery_state_locked({**old, "pendingRecovery": approved})
            for attempt in range(2):
                try:
                    response = await self._request_json("POST", _RECOVERY_PREFIX + "enroll",
                        management_auth=("launcher-local", self._launcher_capability), json_payload=payload)
                    break
                except BackendClientError as exc:
                    ambiguous = exc.code in {"BACKEND_TIMEOUT", "BACKEND_UNAVAILABLE", "MANAGEMENT_UNAVAILABLE",
                                             "MANAGEMENT_BUSY", "BACKEND_PROTOCOL_ERROR"}
                    # An authority or control rejection covers just this
                    # delivery. An earlier POST may already have enrolled the
                    # subject, so retain its approved request for recovery.
                    if exc.code in {"ORIGINAL_GRANT_PRESENT", "SUBJECT_REVOKED", "TARGET_BINDING_CHANGED",
                                    "RECOVERY_CONFLICT", "INVALID_INPUT"}:
                        self._save_recovery_state_locked({name: value for name, value in old.items()
                                                          if name != "pendingRecovery"})
                    if attempt or not ambiguous:
                        raise
            client_id = response.pop("client_id", None)
            try:
                grant = BoundSubjectResponse.model_validate(response)
                if (client_id != expected_client or grant.subject_id != expected_subject or grant.scopes != scopes
                        or grant.binding.model_dump() != binding
                        or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", grant.subject_capability)):
                    raise ValueError("Recovery identity disagrees")
            except ValueError:
                raise BackendClientError("Invalid recovery response.", code="BACKEND_PROTOCOL_ERROR") from None
            saved = {"clientId": client_id, "subjectId": grant.subject_id, "capability": grant.subject_capability,
                     "binding": binding, "scopes": scopes, "recoveryEpoch": key}
            current = await self._authorization_state(saved)
            if current["scopes"] != scopes or current["grantRevision"] != 0:
                raise BackendClientError("Recovery authorization changed.", code="RECOVERY_CONFLICT")
            self._save_recovery_state_locked(saved)
            return {"status": "completed", "scopes": scopes, "grantRevision": 0}

    def _load_state(self) -> dict[str, Any]:
        state = super()._load_state()
        payload = _read_json(self.state_path)
        namespaces = payload.get("transportNamespaces")
        state["transportNamespaces"] = {
            digest: namespace for digest, namespace in namespaces.items()
            if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)
            and isinstance(namespace, str) and namespace in {"local", "external"}
        } if payload.get("projectRoot") == str(self.project_root) and isinstance(namespaces, dict) else {}
        return state

    async def start_task(
        self,
        *,
        agent_id: str,
        task: str,
        permission_profile: str,
        client_request_id: str,
        title: str,
        require_existing_capability: bool = False,
    ) -> dict[str, Any]:
        request_id = str(client_request_id or "").strip()
        if not request_id:
            raise BackendClientError("A stable request identity is required.", code="INVALID_REQUEST")
        async with self._state_lock:
            requests = self._state.setdefault("requests", {})
            saved = requests.get(request_id)
            capability = str(saved.get("taskCapability") or "").strip() if isinstance(saved, dict) else ""
            namespaces = self._state.setdefault("transportNamespaces", {})
            if capability:
                # A pre-upgrade request can already have been accepted after a
                # lost response. Absence of metadata always means external.
                namespaces.setdefault(hashlib.sha256(capability.encode()).hexdigest(), "external")
            else:
                if require_existing_capability:
                    raise BackendClientError("no durable credential for this request", code="UNKNOWN_REQUEST")
                capability = secrets.token_urlsafe(32)
                requests[request_id] = {"taskCapability": capability}
                namespaces[hashlib.sha256(capability.encode()).hexdigest()] = (
                    "local" if self._launcher_capability else "external")
            # Persist the capability and its immutable transport together before
            # the base implementation can send the first idempotent POST.
            self._save_state_locked()
            local_request = namespaces.get(hashlib.sha256(capability.encode()).hexdigest()) == "local"
        try:
            return await super().start_task(
                agent_id=agent_id, task=task, permission_profile=permission_profile,
                client_request_id=request_id, title=title, require_existing_capability=True,
            )
        except BackendClientError as start_error:
            if (not local_request or not self._launcher_capability
                    or start_error.code not in {"BACKEND_TIMEOUT", "BACKEND_UNAVAILABLE"}):
                raise
            # A slow checkout or lost acknowledgement can leave an accepted
            # queued task behind. Recover that exact authenticated request once;
            # never replay the POST or mint another capability/task identity.
            try:
                return await self.get_task_for_request(client_request_id=request_id)
            except BackendClientError:
                pass
            raise

    async def _cleanup_capability(self, task_id: str) -> tuple[str, str]:
        try:
            state = await self._task_state(task_id)
        except BackendClientError as error:
            if error.code == "TASK_NOT_FOUND":
                # Keep the local ledger stage distinguishable from the source's
                # own authenticated 404: a lost local capability record never
                # proves that the source task is gone.
                raise BackendClientError("local cleanup capability record is unavailable",
                                         code="TASK_CAPABILITY_UNAVAILABLE") from None
            raise
        capability = state["taskCapability"]
        async with self._state_lock:
            namespace = self._state.get("transportNamespaces", {}).get(
                hashlib.sha256(capability.encode()).hexdigest(), "external")
        if not self._launcher_capability:
            raise BackendClientError("Launcher authority is unavailable.", code="LAUNCHER_AUTHORITY_REQUIRED")
        return capability, namespace

    async def _request_cleanup(self, task_id: str, suffix: str, payload: dict[str, Any]) -> dict[str, Any]:
        capability, namespace = await self._cleanup_capability(task_id)
        if suffix.startswith("session-cleanup") and namespace != "local":
            raise BackendClientError("Task session cleanup requires a Launcher-owned task.", code="TASK_CLEANUP_UNAVAILABLE")
        # Old capabilities keep their original external transport for every
        # ordinary task operation. Only operator cleanup uses this explicit,
        # authenticated compatibility endpoint; no namespace migration occurs.
        prefix = _EXTERNAL_PREFIX + "tasks" if namespace == "local" else _LOCAL_PREFIX + "legacy-tasks"
        return await self._request_json("POST", f"{prefix}/{quote(task_id, safe='')}/{suffix}",
            task_capability=capability, management_auth=("launcher-local", self._launcher_capability),
            json_payload=payload)

    async def preview_task_cleanup(self, task_id: str) -> dict[str, Any]:
        return await self._request_cleanup(task_id, "cleanup/preview", {})

    async def task_contacts(self, task_id: str, *, request_id: str = "", operation: str = "list",
                            content: str = "") -> dict[str, Any]:
        capability, namespace = await self._cleanup_capability(task_id)
        if namespace != "local":
            raise BackendClientError("Contact requires the original Launcher task.", code="CONTACT_NOT_AUTHORIZED")
        path = _EXTERNAL_PREFIX + "tasks/" + quote(task_id, safe="") + "/contacts"
        payload = None
        if operation != "list":
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", request_id) is None:
                raise ValueError("Invalid contact request ID")
            if operation not in {"delivery_unknown", "received", "reply"}:
                raise ValueError("Invalid contact operation")
            path += "/" + quote(request_id, safe="") + ("/reply" if operation == "reply" else "/delivery")
            payload = {"content": content} if operation == "reply" else {"state": operation}
        return await self._request_json("GET" if operation == "list" else "POST", path,
            task_capability=capability, json_payload=payload, max_response_bytes=96 * 1024)

    async def cleanup_task(self, task_id: str, revision: int, fingerprint: str) -> dict[str, Any]:
        return await self._request_cleanup(task_id, "cleanup", {"revision": revision, "fingerprint": fingerprint})

    async def preview_task_session_cleanup(self, task_id: str) -> dict[str, Any]:
        return await self._request_cleanup(task_id, "session-cleanup/preview", {})

    async def cleanup_task_session(self, task_id: str, session_id: str, revision: int, fingerprint: str) -> dict[str, Any]:
        return await self._request_cleanup(task_id, "session-cleanup",
            {"sessionId": session_id, "revision": revision, "fingerprint": fingerprint})

    async def platform_cleanup_operation(
        self, operation: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if not self._launcher_capability:
            raise BackendClientError("Launcher authority required.", code="LAUNCHER_AUTHORITY_REQUIRED")
        path = _PLATFORM_CLEANUP_PATHS.get(operation) if isinstance(operation, str) else None
        if path is None:
            raise ValueError("Invalid platform cleanup operation.")
        if not isinstance(arguments, dict):
            raise ValueError("Platform cleanup arguments must be an object.")
        value = await self._request_json(
            "POST",
            path,
            management_auth=("launcher-local", self._launcher_capability),
            json_payload=arguments,
            max_response_bytes=64 * 1024,
        )
        if (
            not isinstance(value, dict)
            or type(value.get("schemaVersion")) is not int
            or value.get("schemaVersion") != 1
            or type(value.get("ok")) is not bool
            or type(value.get("status")) is not str
        ):
            raise BackendClientError(
                "Invalid platform cleanup response.", code="BACKEND_PROTOCOL_ERROR"
            )
        return value

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        task_capability: str = "",
        management_auth: tuple[str, str] | None = None,
        json_payload: dict[str, Any] | None = None,
        timeout_seconds: float | None = None,
        max_response_bytes: int | None = None,
        allow_revision_drift: bool = False,
    ) -> dict[str, Any]:
        namespace = "external"
        if task_capability:
            async with self._state_lock:
                namespace = self._state.get("transportNamespaces", {}).get(
                    hashlib.sha256(task_capability.encode()).hexdigest(), "external")
        discovery = (not task_capability and method == "GET"
                     and path.split("?", 1)[0] == _EXTERNAL_PREFIX + "agents")
        if namespace == "local" and not self._launcher_capability:
            raise BackendClientError("Launcher authority is unavailable.", code="LAUNCHER_AUTHORITY_REQUIRED")
        if self._launcher_capability and (namespace == "local" or discovery) and path.startswith(_EXTERNAL_PREFIX):
            path = _LOCAL_PREFIX + path[len(_EXTERNAL_PREFIX):]
            management_auth = ("launcher-local", self._launcher_capability)
        # The base SDK retains its raw external /info identity handshake,
        # capability isolation, payload/timeout limits and single reconnect.
        return await super()._request_json(
            method, path, task_capability=task_capability, management_auth=management_auth,
            json_payload=json_payload, timeout_seconds=timeout_seconds, max_response_bytes=max_response_bytes,
            allow_revision_drift=allow_revision_drift,
        )
