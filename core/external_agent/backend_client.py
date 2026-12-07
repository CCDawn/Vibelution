"""Bounded loopback client used by the stdio MCP adapter."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import ssl
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import anyio
import httpx

from core.external_agent.contracts import (
    API_PROTOCOL_VERSION,
    SERVER_VERSION,
    TASK_TERMINAL_STATUSES,
)
from core.infrastructure.atomic_io import atomic_write_json
from core.web.services.external_management.platform_actions import (
    PLATFORM_ACTIONS as _PLATFORM_ACTIONS, RESULT_FIELDS as _PLATFORM_RESULTS,
    public_receipt as _platform_receipt, verify_target as _platform_verify_target,
)
from vibelution_storage import resolve_project_runtime_home

CONTROL_TOKEN_HEADER = "X-Vibelution-Control-Token"
TASK_CAPABILITY_HEADER = "X-Vibelution-External-Agent-Task-Capability"
ADAPTER_CONNECTION_HEADER = "X-Vibelution-External-Agent-Connection"
_MANAGEMENT_PREFIX = "/api/v1/launcher-assistant-management"
_INITIAL_SESSION_CREATE_PATH = _MANAGEMENT_PREFIX + "/authorization/session-create-initial"
_SESSION_MESSAGE_PATH = _MANAGEMENT_PREFIX + "/actions/session_message"
_SESSION_MESSAGE_RECEIPT = re.compile(re.escape(_SESSION_MESSAGE_PATH) + r"/requests/([A-Za-z0-9][A-Za-z0-9_-]{0,95})")
_SESSION_MESSAGE_CANCELLED = ContextVar("native_session_message_cancelled", default=None)
# Approved management writes are durable (the server stores the receipt under
# the request_id before acknowledging), so their POST gets a wider read window
# than the 5s default. It must stay strictly below the assistant dispatch
# layer's 30s outer bound so a timeout is raised here - where the request_id
# is known and the receipt can be reconciled read-only - not by the outer layer.
_MANAGEMENT_WRITE_TIMEOUT_SECONDS = 25.0
_MANAGEMENT_ACTIONS = frozenset({"agent_create", "agent_update", "agent_avatar", "agent_archive", "agent_purge", "agent_purge_batch", "team_run", "session_pin", "session_create", "session_message", "authorization_upgrade", "authorization_reduce", "authorization_revoke"}) | _PLATFORM_ACTIONS
_MANAGEMENT_SCOPES = ["agents:archive", "agents:avatar", "agents:create", "agents:read", "agents:update", "legacy:receipts:read", "platform:describe", "platform:overview:read", "rooms:read", "sessions:parameters:read", "sessions:pin", "sessions:read", "teams:directory:read", "teams:read", "teams:run"]
# Base list for state files that predate persisted scopes. Their writes stay
# frozen; the server tops up default READ scopes on bind refresh (see
# DEFAULT_READ_SCOPES), so deriving request scopes from fresh lists is still
# unnecessary and remains forbidden here.
_LEGACY_MANAGEMENT_SCOPES = ["agents:avatar", "agents:create", "agents:read", "agents:update", "platform:describe", "sessions:read", "teams:read", "teams:run"]


def _supported_management_scopes():
    from core.web.services.external_management.contracts import SCOPES
    return SCOPES


def _default_read_scopes():
    from core.web.services.external_management.contracts import DEFAULT_READ_SCOPES
    return DEFAULT_READ_SCOPES


class BackendClientError(RuntimeError):
    """Fail-closed runtime discovery, identity, auth, or API error."""

    def __init__(self, message: str, *, code: str = "BACKEND_ERROR", reason: str = "",
                 detail: str = "") -> None:
        super().__init__(str(message or code))
        self.code = str(code or "BACKEND_ERROR")
        # Only local discovery sets this marker; backend response text is untrusted.
        self.reason = reason
        # Optional client-composed diagnostic values, already sanitized and
        # bounded before construction; never raw backend response text.
        self.detail = str(detail or "")


class NativeSessionPostDeferred(BackendClientError):
    """The subscription POST was cancelled locally or rejected before native delivery."""

    def __init__(self, code: str):
        super().__init__(code, code=code)


class NativeSessionReceiptNotAdmitted(BackendClientError):
    """An authenticated GET of the original Session receipt proved no admission."""

    def __init__(self, code: str, request_id: str):
        super().__init__(code, code=code)
        self.request_id = request_id


class _StaleControlTokenError(BackendClientError):
    """Internal marker: the backend control-token guard rejected our token."""


# Exact detail of the control-token guard rejection (core/web/control.py
# validate_control_request). Capability, management-subject, and source
# validation 403s carry different details and must never trigger a reconnect.
_CONTROL_TOKEN_REJECTION_DETAIL = "missing or invalid web control token"


def _is_control_token_rejection(message: str) -> bool:
    return _CONTROL_TOKEN_REJECTION_DETAIL in str(message or "").strip().lower()


def _default_state_path(project_root: Path) -> Path:
    app_data = Path(
        os.environ.get("LOCALAPPDATA")
        or os.environ.get("XDG_STATE_HOME")
        or (Path.home() / ".local" / "state")
    )
    project_key = hashlib.sha256(
        str(project_root.resolve()).casefold().encode("utf-8")
    ).hexdigest()[:20]
    return app_data / "Vibelution" / "mcp" / f"managed-agent-{project_key}.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    # The shared helper locks the target across processes and bounds
    # PermissionError retries; the previous bare os.replace could fail on a
    # concurrent reader/writer of the managed-agent state file. Strict replace
    # keeps the original all-or-nothing contract (no in-place fallback).
    atomic_write_json(path, payload, sort_keys=True, indent=2, strict_replace=True)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _checkout_revision(project_root: Path) -> str:
    git_entry = project_root / ".git"
    git_dir = git_entry
    if git_entry.is_file():
        text = git_entry.read_text(encoding="utf-8", errors="replace").strip()
        if not text.lower().startswith("gitdir:"):
            return ""
        git_dir = Path(text.split(":", 1)[1].strip())
        if not git_dir.is_absolute():
            git_dir = (project_root / git_dir).resolve()
    head_path = git_dir / "HEAD"
    if not head_path.is_file():
        return ""
    head = head_path.read_text(encoding="utf-8", errors="replace").strip()
    if not head.startswith("ref:"):
        return head
    ref = head.split(":", 1)[1].strip()
    candidates = [git_dir / ref]
    common_dir_path = git_dir / "commondir"
    if common_dir_path.is_file():
        common_dir = Path(common_dir_path.read_text(encoding="utf-8").strip())
        if not common_dir.is_absolute():
            common_dir = (git_dir / common_dir).resolve()
        candidates.append(common_dir / ref)
    for candidate in candidates:
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8", errors="replace").strip()
    return ""


def _short_revision(value) -> str:
    """Bounded path-safe revision fragment (12 chars) for drift diagnostics."""
    cleaned = re.sub(r"[^A-Za-z0-9._:/-]", "", str(value or "").strip())
    return cleaned[:12] or "(missing)"


def _running_code_fingerprint_payload(project_root: Path) -> dict[str, Any]:
    # Inlined instead of importing core.web.services.code_freshness so the
    # host-side client process keeps no web-service dependencies. Only a
    # fingerprint that declares schemaVersion 1 and this exact project root
    # counts; anything else falls back to an empty payload.
    try:
        path = resolve_project_runtime_home(project_root) / "running-code-fingerprint.json"
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict) or int(parsed.get("schemaVersion") or 0) != 1:
            return {}
        if os.path.normcase(str(parsed.get("projectRoot") or "")) != os.path.normcase(
            str(project_root.resolve())
        ):
            return {}
        return parsed
    except Exception:  # noqa: BLE001 - identity fallback is best effort
        return {}


def _running_head_from_fingerprint(project_root: Path) -> str:
    return str(
        _running_code_fingerprint_payload(project_root).get("runningHead") or ""
    ).strip()


class ManagedAgentBackendClient:
    """Official adapter's only bridge to backend-owned task writes."""

    def __init__(
        self,
        project_root: Path,
        *,
        state_path: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        adapter_connection_id: str = "",
        timeout_seconds: float = 5.0,
        heartbeat_seconds: float = 10.0,
    ) -> None:
        self.project_root = Path(project_root).expanduser().resolve()
        self.state_path = (
            Path(state_path or _default_state_path(self.project_root))
            .expanduser()
            .resolve()
        )
        self.transport = transport
        self.adapter_connection_id = (
            str(adapter_connection_id or "").strip() or f"mcp-{uuid.uuid4().hex}"
        )
        self.timeout_seconds = max(0.5, min(float(timeout_seconds), 30.0))
        self.heartbeat_seconds = max(1.0, min(float(heartbeat_seconds), 60.0))
        self._base_url = ""
        self._control_header = CONTROL_TOKEN_HEADER
        self._control_token = ""
        self._verified = False
        self._verified_checkout = ""
        self._runtime_info: dict[str, Any] = {}
        self._drift_verified = False
        self._drift_base_url = ""
        self._drift_control_header = CONTROL_TOKEN_HEADER
        self._drift_control_token = ""
        self._drift_runtime_info: dict[str, Any] = {}
        self._drift_snapshot: tuple[str, str, str] | None = None
        self._revision_drift: dict[str, str] | None = None
        self._state_lock = anyio.Lock()
        self._state = self._load_state()

    @property
    def revision_drift(self) -> dict[str, str] | None:
        """Bounded three-party short revisions when a drift-tolerated read observed lag."""
        return dict(self._revision_drift) if self._revision_drift is not None else None

    async def list_agents(self, *, limit: int = 50) -> dict[str, Any]:
        return await self._request_json(
            "GET", f"/api/v1/external-agent/agents?limit={max(1, min(int(limit), 200))}"
        )

    async def _management_grant(self, *, require_existing: bool) -> dict[str, Any]:
        """Private operator handshake, never a tool result or task capability."""
        async with self._state_lock:
            if self._management_state_invalid:
                raise BackendClientError("Management credentials are unreadable.", code="UNKNOWN_MANAGEMENT_SUBJECT")
            saved = self._state.get("management") or {}
            if saved.get("revoked") is True:
                raise BackendClientError("The original management subject was revoked.", code="SUBJECT_REVOKED")
            if require_existing and not saved.get("clientId"):
                raise BackendClientError("Original management subject is missing.", code="UNKNOWN_MANAGEMENT_SUBJECT")
            info = await self._request_json("GET", _MANAGEMENT_PREFIX + "/binding")
            binding = info.get("binding")
            if info.get("protocolVersion") != 1 or not isinstance(binding, dict) or set(binding) != {"projectId", "instanceId"} or any(
                not isinstance(value, str) or not value or len(value) > 160 for value in binding.values()
            ):
                raise BackendClientError("Invalid management binding.", code="BACKEND_PROTOCOL_ERROR")
            if saved.get("binding") and saved["binding"] != binding:
                # Same root, rotated logical identity (projectId from the tracked
                # project.json, or instance identity). Never silent: the saved
                # operator subject belongs to the previous identity, and the
                # server-side store still holds its old-binding grant (a rebind
                # with the same client_id would conflict). Recovery is explicit.
                raise BackendClientError(
                    "Management identity rotated: saved credentials belong to a previous project identity under this root. "
                    "Recover by calling management_reset_credentials() once, then retry the action.",
                    code="MANAGEMENT_IDENTITY_ROTATED",
                )
            client_id = str(saved.get("clientId") or "client-" + secrets.token_urlsafe(32))
            if not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", client_id):
                raise BackendClientError("Invalid management credential state.", code="UNKNOWN_MANAGEMENT_SUBJECT")
            # Old credentials did not persist scopes. Keep their original
            # grant; only a fresh client may explicitly request the new scope.
            requested_scopes = saved.get("scopes", _LEGACY_MANAGEMENT_SCOPES if saved.get("clientId") else _MANAGEMENT_SCOPES)
            if (not isinstance(requested_scopes, list) or not requested_scopes
                or any(not isinstance(scope, str) or scope not in _supported_management_scopes() for scope in requested_scopes)
                or requested_scopes != sorted(set(requested_scopes))):
                raise BackendClientError("Invalid management scopes.", code="UNKNOWN_MANAGEMENT_SUBJECT")
            self._state["management"] = {**saved, "clientId": client_id, "binding": binding, "scopes": requested_scopes}
            self._save_state_locked()  # A lost bind response must reuse the same operator subject.
            grant = await self._request_json("POST", _MANAGEMENT_PREFIX + "/subjects/bind", json_payload={
                "client_id": client_id, "expected_binding": binding, "scopes": requested_scopes})
            subject = grant.get("subject_id")
            capability = grant.get("subject_capability")
            scopes = grant.get("scopes")
            if (grant.get("protocolVersion") != 1 or grant.get("binding") != binding or not isinstance(scopes, list)
                or not all(isinstance(scope, str) for scope in scopes)
                or not (isinstance(subject, str) and re.fullmatch(r"ops-[A-Za-z0-9_-]{10,128}", subject)
                    and isinstance(capability, str) and re.fullmatch(r"[A-Za-z0-9_-]{32,256}", capability))
                or not set(requested_scopes) <= set(scopes)
                or (set(scopes) - set(requested_scopes)) - _default_read_scopes()):
                # The live binding was fetched above and sent as expected_binding;
                # a response contradicting it (or the requested scopes / subject
                # format) is a server integrity failure and stays fail-closed.
                # No reset can make a contradictory grant valid. The server may
                # top up exactly the default READ scopes (bind-refresh policy);
                # anything else beyond the request is a protocol violation.
                raise BackendClientError("Management grant response contradicts the current binding.", code="BACKEND_PROTOCOL_ERROR")
            if saved.get("subjectId") and saved["subjectId"] != subject:
                # The server store was rebuilt or migrated and re-minted the
                # subject for our client_id. Continuity is broken; keep the
                # original fail-closed decision but make it explicitly
                # recoverable instead of permanent.
                raise BackendClientError(
                    "Management subject was re-minted server-side for this client (runtime store rebuilt or migrated). "
                    "Recover by calling management_reset_credentials() once, then retry the action.",
                    code="MANAGEMENT_IDENTITY_ROTATED",
                )
            result = {"clientId": client_id, "binding": binding, "subjectId": subject, "capability": capability, "scopes": scopes}
            self._state["management"] = result
            self._save_state_locked()
            return result

    async def management_action(self, *, action: str, request_id: str, parameters: dict[str, Any],
                                require_existing_subject: bool = False, _initial_session_create: bool = False,
                                _subscription_cancelled=None) -> dict[str, Any]:
        if action not in _MANAGEMENT_ACTIONS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", request_id):
            raise BackendClientError("Unsupported management request.", code="INVALID_MANAGEMENT_REQUEST")
        if action in {"session_pin", "session_create", "session_message", "agent_archive", "agent_purge", "agent_purge_batch", "authorization_upgrade", "authorization_reduce", "authorization_revoke", *_PLATFORM_ACTIONS}:
            from pydantic import ValidationError
            from core.web.services.external_management.contracts import ACTION_MODELS
            try:
                parameters = ACTION_MODELS[action].model_validate(parameters).model_dump(
                    exclude_unset=action in {"team_update", "agent_tool_policy_update"})
            except ValidationError:
                raise BackendClientError("Invalid management parameters.", code="INVALID_MANAGEMENT_REQUEST") from None
        grant = (await self._original_management_grant(require_original=True) if action in {"authorization_upgrade", "authorization_reduce", "authorization_revoke"}
            else await self._management_grant(require_existing=require_existing_subject))
        path = f"{_MANAGEMENT_PREFIX}/actions/{action}"
        if _initial_session_create:
            if action != "authorization_upgrade" or parameters["add_scopes"] != ["sessions:create"]:
                raise BackendClientError("Invalid initial Session authorization.", code="INVALID_MANAGEMENT_REQUEST")
            path = _INITIAL_SESSION_CREATE_PATH
        cancellation = _SESSION_MESSAGE_CANCELLED.set(_subscription_cancelled) if action == "session_message" else None
        try:
            result = await self._request_json("POST", path,
                management_auth=(grant["subjectId"], grant["capability"]), json_payload={
                    "request_id": request_id, "expected_binding": grant["binding"], "parameters": parameters},
                timeout_seconds=_MANAGEMENT_WRITE_TIMEOUT_SECONDS)
        except BackendClientError as exc:
            # Once the POST was sent, a timeout leaves the outcome ambiguous:
            # the server may have executed the action and stored its receipt
            # under this request_id. Tag the error so the dispatch layer can
            # reconcile read-only (management_receipt) without replaying.
            if exc.code == "BACKEND_TIMEOUT":
                exc.management_action = action
                exc.management_request_id = request_id
            raise
        finally:
            if cancellation is not None:
                _SESSION_MESSAGE_CANCELLED.reset(cancellation)
        public = self._management_public_receipt(result, action=action, request_id=request_id)
        if action in _PLATFORM_ACTIONS and public["status"] == "completed":
            try:
                _platform_verify_target(action, public[_PLATFORM_RESULTS[action]], parameters)
            except (ValueError, KeyError, StopIteration):
                raise BackendClientError("Mismatched platform operation receipt.", code="BACKEND_PROTOCOL_ERROR") from None
        if action == "authorization_upgrade":
            if public["status"] == "completed" and (public["authorization"]["previousScopes"] != parameters["expected_scopes"]
                or public["authorization"]["addedScopes"] != parameters["add_scopes"]):
                raise BackendClientError("Authorization request binding changed.", code="BACKEND_PROTOCOL_ERROR")
            await self._sync_authorization_receipt(grant, public)
        if action in {"authorization_reduce", "authorization_revoke"}:
            if public["status"] == "completed":
                proof = public["authorization"]
                if (proof["previousScopes"] != parameters["expected_scopes"]
                        or proof["grantRevision"] != parameters["expected_grant_revision"] + 1
                        or proof["removedScopes"] != (parameters["remove_scopes"] if action == "authorization_reduce" else parameters["expected_scopes"])):
                    raise BackendClientError("Authorization reduction binding changed.", code="BACKEND_PROTOCOL_ERROR")
            await self._sync_authorization_receipt(grant, public)
        if action == "agent_archive" and public["status"] == "completed" and public["agent"]["agentId"] != parameters["agent_id"]:
            raise BackendClientError("Mismatched Agent archive receipt.", code="BACKEND_PROTOCOL_ERROR")
        if action == "agent_purge" and public["status"] == "completed" and public["purge"]["agentId"] != parameters["agent_id"]:
            raise BackendClientError("Mismatched Agent purge receipt.", code="BACKEND_PROTOCOL_ERROR")
        if action == "session_pin" and public["status"] == "completed" and (
            public["session"]["id"] != parameters["session_id"] or public["session"]["pinned"] is not parameters["pinned"]
        ):
            raise BackendClientError("Mismatched Session pin receipt.", code="BACKEND_PROTOCOL_ERROR")
        if action == "session_create" and public["status"] == "completed" and (
            public["session"]["agentId"] != parameters["agent_id"] or public["session"]["title"] != parameters["title"]
        ):
            raise BackendClientError("Mismatched Session creation receipt.", code="BACKEND_PROTOCOL_ERROR")
        if action == "session_message" and public["status"] == "completed" and (
            public["sessionMessage"]["sessionId"] != parameters["session_id"]
            or public["sessionMessage"]["agentId"] != parameters["agent_id"]
            or public["sessionMessage"]["targetProjectId"] != grant["binding"]["projectId"]
        ):
            raise BackendClientError("Mismatched Session message receipt.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_receipt(self, *, action: str, request_id: str) -> dict[str, Any]:
        if action not in _MANAGEMENT_ACTIONS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", request_id):
            raise BackendClientError("Unsupported management request.", code="INVALID_MANAGEMENT_REQUEST")
        if action == "session_message":
            if (self._state.get("management") or {}).get("revoked"):
                raise BackendClientError("Management authorization revoked.", code="SUBJECT_REVOKED")
            grant = await self._original_management_grant(require_original=True, require_complete=True)
        else:
            grant = (await self._original_management_grant(require_original=True)
                if action in {"authorization_upgrade", "authorization_reduce", "authorization_revoke"}
                else await self._management_grant(require_existing=True))
        result = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/actions/{action}/requests/{request_id}",
            management_auth=(grant["subjectId"], grant["capability"]))
        public = self._management_public_receipt(result, action=action, request_id=request_id)
        if action in {"authorization_upgrade", "authorization_reduce", "authorization_revoke"}:
            await self._sync_authorization_receipt(grant, public)
        if (action == "session_message" and public["status"] == "completed"
                and public["sessionMessage"]["targetProjectId"] != grant["binding"]["projectId"]):
            raise BackendClientError("Mismatched Session message receipt.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_reset_credentials(self) -> dict[str, Any]:
        """Explicit operator recovery after a confirmed same-root identity rotation.

        ``_management_grant`` fails closed with MANAGEMENT_IDENTITY_ROTATED when
        the saved binding no longer matches the server's current binding
        (project identity rotated under the same root) or when the server
        re-minted our subject (runtime store rebuilt or migrated). This method
        clears the saved management entry - client id, binding, subject,
        capability, scopes - so the next management call performs a fresh bind
        against the server's current binding, with scopes still explicitly
        requested and validated.

        Local-only: nothing is sent to the backend, and in-flight request
        receipts of the old subject stay unreadable (the server keys them by
        subject). An unreadable state file is a different, deliberate
        fail-closed case and still requires manual deletion.
        """
        async with self._state_lock:
            self._state["management"] = {}
            self._save_state_locked()
        return {"reset": True}

    async def _original_management_grant(
        self,
        *,
        require_original,
        require_complete=False,
        strict_binding_response=False,
        allow_revision_drift: bool = False,
    ):
        """Keep original credentials when an explicit upgrade changed server scopes.

        Rebinding an old scope list would conflict before its receipt could be
        read. This path verifies identity, never silently asks for more scopes.
        """
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import Binding
        if self._management_state_invalid:
            raise BackendClientError("Original credentials are unreadable.", code="UNKNOWN_MANAGEMENT_SUBJECT")
        saved = deepcopy(self._state.get("management") or {})
        if require_original and not saved.get("clientId"):
            raise BackendClientError("Original subject is missing.", code="UNKNOWN_MANAGEMENT_SUBJECT")
        if not saved.get("subjectId") or not saved.get("capability"):
            if require_complete:
                raise BackendClientError("Original credentials are incomplete.", code="UNKNOWN_MANAGEMENT_SUBJECT")
            return await self._management_grant(require_existing=bool(saved.get("clientId")))
        try:
            binding = Binding.model_validate(saved["binding"]).model_dump()
            if (not isinstance(saved["subjectId"], str) or not re.fullmatch(r"ops-[A-Za-z0-9_-]{10,128}", saved["subjectId"])
                or not isinstance(saved["capability"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", saved["capability"])):
                raise ValueError("Invalid credentials")
            extra = {"allow_revision_drift": True} if allow_revision_drift else {}
            info = await self._request_json("GET", _MANAGEMENT_PREFIX + "/binding", **extra)
            current_binding = info.get("binding")
            if strict_binding_response and (info.get("protocolVersion") != 1 or not isinstance(current_binding, dict)
                or set(current_binding) != {"projectId", "instanceId"} or any(
                    not isinstance(value, str) or not value or len(value) > 160 for value in current_binding.values())):
                raise BackendClientError("Invalid management binding.", code="BACKEND_PROTOCOL_ERROR")
            if info.get("protocolVersion") != 1 or Binding.model_validate(current_binding).model_dump() != binding:
                raise ValueError("Binding changed")
        except (ValidationError, ValueError, KeyError):
            raise BackendClientError(
                "Original subject binding changed: saved credentials belong to a previous project identity under this root. "
                "Recover by calling management_reset_credentials() once, then retry the action.",
                code="MANAGEMENT_IDENTITY_ROTATED",
            ) from None
        return saved

    async def _authorization_state(self, grant):
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import AuthorizationStateResponse
        result = await self._request_json("GET", _MANAGEMENT_PREFIX + "/authorization",
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            public = AuthorizationStateResponse.model_validate(result).model_dump()
            if public["subjectId"] != grant["subjectId"] or public["binding"] != grant["binding"]:
                raise ValueError("Wrong subject")
        except (ValidationError, ValueError):
            raise BackendClientError("Invalid authorization state.", code="BACKEND_PROTOCOL_ERROR") from None
        return public

    async def management_authorization_status(self):
        grant = await self._original_management_grant(require_original=False)
        return await self._authorization_state(grant)

    async def _sync_authorization_receipt(self, grant, receipt):
        if receipt["status"] != "completed":
            return
        proof = receipt["authorization"]
        if proof["subjectId"] != grant["subjectId"]:
            raise BackendClientError("Wrong upgrade subject.", code="BACKEND_PROTOCOL_ERROR")
        async with self._state_lock:
            saved = self._state.get("management") or {}
            if (saved.get("subjectId") != grant["subjectId"] or saved.get("clientId") != grant["clientId"]
                or saved.get("binding") != grant["binding"] or saved.get("capability") != grant["capability"]):
                raise BackendClientError("Upgrade reconciliation changed identity.", code="RUNTIME_IDENTITY_MISMATCH")
            if proof.get("revoked") is True:
                # Preserve sealed original credentials solely for this revoke
                # receipt; ordinary calls cannot bind a replacement subject.
                self._state["management"] = {**saved, "scopes": [], "revoked": True, "grantRevision": proof["grantRevision"]}
                self._save_state_locked()
                return
            current = await self._authorization_state(grant)
            if (current["grantRevision"] < proof["grantRevision"] or
                    current["grantRevision"] == proof["grantRevision"] and current["scopes"] != proof["scopes"]):
                raise BackendClientError("Authorization reconciliation changed revision.", code="RUNTIME_IDENTITY_MISMATCH")
            # Historical proofs never restore permissions. Reconcile against
            # the current authenticated authority, which may since be reduced.
            self._state["management"] = {**saved, "scopes": current["scopes"], "grantRevision": current["grantRevision"]}
            self._save_state_locked()

    async def management_agent(self, *, agent_id: str) -> dict[str, Any]:
        if not isinstance(agent_id, str) or not 1 <= len(agent_id) <= 128:
            raise BackendClientError("Invalid Agent identifier.", code="INVALID_MANAGEMENT_REQUEST")
        saved = self._state.get("management") or {}
        if all(saved.get(key) for key in ("clientId", "binding", "subjectId", "capability")):
            # Read with the original grant without persisting or rebinding it.
            # Keep the ordinary handshake's local credential fences; the
            # original-grant helper also serves revoked-receipt reconciliation.
            if saved.get("revoked") is True:
                raise BackendClientError("The original management subject was revoked.", code="SUBJECT_REVOKED")
            if not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", str(saved["clientId"])):
                raise BackendClientError("Invalid management credential state.", code="UNKNOWN_MANAGEMENT_SUBJECT")
            scopes = saved.get("scopes", _LEGACY_MANAGEMENT_SCOPES)
            if (not isinstance(scopes, list) or not scopes
                or any(not isinstance(scope, str) or scope not in _supported_management_scopes() for scope in scopes)
                or scopes != sorted(set(scopes))):
                raise BackendClientError("Invalid management scopes.", code="UNKNOWN_MANAGEMENT_SUBJECT")
            grant = await self._original_management_grant(require_original=False, require_complete=True, strict_binding_response=True)
        else:
            grant = await self._management_grant(require_existing=False)
        result = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/agents/{quote(agent_id, safe='')}",
            management_auth=(grant["subjectId"], grant["capability"]))
        agent = result.get("agent")
        if not isinstance(agent, dict) or agent.get("agentId") != agent_id:
            raise BackendClientError("Invalid Agent projection.", code="BACKEND_PROTOCOL_ERROR")
        public = {"agent": self._management_agent_view(agent)}
        if result.get("archiveEligibility") is not None:
            from pydantic import ValidationError
            from core.web.services.external_management.contracts import ArchiveEligibility
            try:
                public["archiveEligibility"] = ArchiveEligibility.model_validate(result["archiveEligibility"]).model_dump()
            except ValidationError as exc:
                raise BackendClientError("Invalid Agent archive eligibility.", code="BACKEND_PROTOCOL_ERROR") from exc
        return public

    async def management_agent_purge_preview(self, *, agent_id: str) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import AgentPurgePreviewResponse
        if not isinstance(agent_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", agent_id):
            raise BackendClientError("Invalid Agent identifier.", code="INVALID_MANAGEMENT_REQUEST")
        grant = await self._management_grant(require_existing=False)
        result = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/agents/{quote(agent_id, safe='')}/purge-preview",
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            public = AgentPurgePreviewResponse.model_validate(result).model_dump()
            if public["agent"]["agentId"] != agent_id:
                raise ValueError("Agent preview target changed")
        except (ValidationError, ValueError) as exc:
            raise BackendClientError("Invalid Agent purge preview.", code="BACKEND_PROTOCOL_ERROR") from exc
        return public

    async def management_avatar_options(self, *, offset: int = 0, limit: int = 20) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import AvatarOptionsQuery, AvatarOptionsResponse
        try:
            query = AvatarOptionsQuery.model_validate({"offset": offset, "limit": limit})
        except ValidationError:
            raise BackendClientError("Invalid avatar query.", code="INVALID_MANAGEMENT_REQUEST") from None
        grant = await self._management_grant(require_existing=False)
        result = await self._request_json("GET", _MANAGEMENT_PREFIX + "/avatar-options?" + urlencode(query.model_dump()),
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            public = AvatarOptionsResponse.model_validate(result).model_dump()
            if public["offset"] != query.offset or len(public["options"]) > query.limit:
                raise ValueError("Avatar query response changed")
        except (ValidationError, ValueError):
            raise BackendClientError("Invalid avatar projection.", code="BACKEND_PROTOCOL_ERROR") from None
        return public

    async def management_source(self, operation, **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import SourceReadQuery, SourceReadResponse, SourceSearchQuery, SourceSearchResponse
        if operation not in {"read", "search"}:
            raise BackendClientError("Invalid source operation.", code="INVALID_MANAGEMENT_REQUEST")
        query_model, response_model = (SourceReadQuery, SourceReadResponse) if operation == "read" else (SourceSearchQuery, SourceSearchResponse)
        try:
            query = query_model.model_validate(parameters)
        except ValidationError:
            raise BackendClientError("Invalid source query.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read("/source/" + operation + "?" + urlencode(query.model_dump(exclude_none=True)), response_model)
        if (operation == "read" and (result["path"] != query.path or result["line"] != query.line
                or result["charOffset"] != query.char_offset or query.expected_content_hash is not None and result["contentHash"] != query.expected_content_hash)
                or operation == "search" and (result["offset"] != query.offset
                    or query.path != "." and any(not item["path"].startswith(query.path + "/") for item in result["items"]))):
            raise BackendClientError("Source query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_active_tasks(self, **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import ActiveTasksQuery, ActiveTasksResponse
        try:
            query = ActiveTasksQuery.model_validate(parameters)
        except ValidationError:
            raise BackendClientError("Invalid task query.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read("/active-tasks?" + urlencode(query.model_dump()), ActiveTasksResponse)
        if result["offset"] != query.offset or len(result["tasks"]) > query.limit:
            raise BackendClientError("Task query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_runtime(
        self,
        operation: str,
        *,
        allow_revision_drift: bool = False,
        **parameters,
    ) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.runtime_contracts import (
            RuntimeOperationsQuery, RuntimeOperationsResponse, RuntimeOperationQuery, RuntimeOperationResponse)
        if operation not in {"list", "get"}:
            raise BackendClientError("Unknown runtime query.", code="INVALID_MANAGEMENT_REQUEST")
        query_type, response_type, suffix = {
            "list": (RuntimeOperationsQuery, RuntimeOperationsResponse, "inventory"),
            "get": (RuntimeOperationQuery, RuntimeOperationResponse, "item"),
        }[operation]
        try:
            query = query_type.model_validate(parameters).model_dump(exclude_none=True)
        except ValidationError:
            raise BackendClientError("Invalid runtime query.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read(
            "/runtime/" + suffix + "?" + urlencode(query),
            response_type,
            allow_revision_drift=bool(allow_revision_drift),
        )
        if operation == "list":
            if (result["offset"] != query["offset"] or len(result["operations"]) > query["limit"]
                or query.get("expected_snapshot") and result["snapshot"] != query["expected_snapshot"]
                or query.get("kind") and any(row["kind"] != query["kind"] for row in result["operations"])):
                raise BackendClientError("Runtime query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        elif (result["operation"]["kind"] != query["kind"] or result["operation"]["resourceId"] != query["resource_id"]
            or any(result["operation"].get(output, "") != query.get(key, "") for key, output in
                   (("session_id", "sessionId"), ("team_id", "teamId"), ("flow_id", "flowId")) if query.get(key))):
            raise BackendClientError("Native operation identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_knowledge_catalog(self, **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.knowledge_catalog_contracts import KnowledgeCatalogQuery, KnowledgeCatalogResponse
        try:
            query = KnowledgeCatalogQuery.model_validate(parameters).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid knowledge catalog query.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read("/knowledge-bases?" + urlencode(query), KnowledgeCatalogResponse)
        if (result["offset"] != query["offset"] or len(result["knowledgeBases"]) > query["limit"]
                or query["expected_digest"] and result["digest"] != query["expected_digest"]
                or any(query["owner_type"] and row["ownerType"] != query["owner_type"]
                    or query["owner_id"] and row["ownerId"] != query["owner_id"] for row in result["knowledgeBases"])):
            raise BackendClientError("Knowledge catalog binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_reconciliation(self, *, action: str, request_id: str) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.reconciliation_contracts import ReconciliationQuery, ReconciliationResponse
        try:
            query = ReconciliationQuery(action=action, request_id=request_id)
            if action not in _MANAGEMENT_ACTIONS:
                raise ValueError("Unknown managed action")
        except (ValidationError, ValueError):
            raise BackendClientError("Invalid reconciliation reference.", code="INVALID_MANAGEMENT_REQUEST") from None
        grant = await self._original_management_grant(require_original=True, require_complete=True)
        raw = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/actions/{query.action}/requests/{query.request_id}/reconciliation",
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            result = ReconciliationResponse.model_validate(raw).model_dump()
            if result["action"] != action or result["requestId"] != request_id:
                raise ValueError("Original reference changed")
        except (ValidationError, ValueError):
            raise BackendClientError("Invalid reconciliation metadata.", code="BACKEND_PROTOCOL_ERROR") from None
        return result

    async def management_research(self, **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.research_contracts import ResearchReadQuery, ResearchReadResponse
        try:
            query = ResearchReadQuery.model_validate(parameters).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid research query.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read("/research/operation?" + urlencode(
            {key: value for key, value in query.items() if value is not None}), ResearchReadResponse)
        operation = result["operation"]
        if ((operation["resourceId"], operation["teamId"], operation["flowId"])
                != (query["run_id"], query["team_id"], query["flow_id"])
                or query["expected_revision"] and operation["revision"] != query["expected_revision"]
                or query["expected_snapshot"] and result["snapshot"] != query["expected_snapshot"]
                or result["nodeOffset"] != query["node_offset"] or result["humanTaskOffset"] != query["human_task_offset"]
                or len(result["nodes"]) > query["limit"] or len(result["humanTasks"]) > query["limit"]):
            raise BackendClientError("Research query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_asset(self, operation: str, **parameters) -> dict[str, Any]:
        from core.web.services.external_management.agent_configuration_contracts import AgentConfigurationQuery, AgentConfigurationResponse
        from core.web.services.external_management.configuration_discovery_contracts import (AgentPromptQuery, AgentPromptResponse,
            ToolPolicyInspectQuery, ToolPolicyInspectResponse)
        from pydantic import ValidationError
        from core.web.services.external_management.asset_contracts import (
            TeamAssetQuery, TeamAssetResponse, ToolPolicyQuery, ToolPolicyResponse, KnowledgeACLQuery, KnowledgeACLResponse,
            DispatchAccessQuery, DispatchAccessResponse)
        from core.web.services.external_management.team_lifecycle_contracts import TeamArchivePreviewResponse
        choices = {"team": (TeamAssetQuery, TeamAssetResponse, "team_id", "teamId"),
            "agent-config": (AgentConfigurationQuery, AgentConfigurationResponse, "agent_id", "agentId"),
            "agent-prompt": (AgentPromptQuery, AgentPromptResponse, "agent_id", "agentId"),
            "tool-policy-inspect": (ToolPolicyInspectQuery, ToolPolicyInspectResponse, "agent_id", "agentId"),
            "team-archive": (TeamAssetQuery, TeamArchivePreviewResponse, "team_id", "teamId"),
            "tool-policy": (ToolPolicyQuery, ToolPolicyResponse, "agent_id", "agentId"),
            "knowledge-acl": (KnowledgeACLQuery, KnowledgeACLResponse, "knowledge_base_id", "knowledgeBaseId"),
            "dispatch-access": (DispatchAccessQuery, DispatchAccessResponse, "agent_id", "agentId")}
        if operation not in choices:
            raise BackendClientError("Unknown managed asset query.", code="INVALID_MANAGEMENT_REQUEST")
        query_type, response_type, input_id, output_id = choices[operation]
        try:
            query = query_type.model_validate(parameters).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid managed asset query.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read("/assets/" + operation + "?" + urlencode(query), response_type)
        if (result[output_id] != query[input_id]
            and not (operation == "knowledge-acl" and result["scopedKnowledgeBaseId"] == query[input_id])):
            raise BackendClientError("Managed asset query identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_flow(self, operation: str, **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.flow_contracts import FlowListQuery, FlowListResponse, FlowReadQuery, FlowReadResponse
        if operation not in {"list", "get"}:
            raise BackendClientError("Unknown flow query.", code="INVALID_MANAGEMENT_REQUEST")
        query_type, response_type, suffix = {
            "list": (FlowListQuery, FlowListResponse, "team-flows"),
            "get": (FlowReadQuery, FlowReadResponse, "team-flow"),
        }[operation]
        try:
            query = query_type.model_validate(parameters).model_dump(exclude_none=True)
        except ValidationError:
            raise BackendClientError("Invalid flow query.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read("/" + suffix + "?" + urlencode(query), response_type)
        if (result["teamId"] != query["team_id"] or result["offset"] != query["offset"]
            or result["limit"] > query["limit"]
            or len(result["flows"] if operation == "list" else result["items"]) > query["limit"]
            or operation == "get" and (result["flowId"] != query["flow_id"] or result["pointer"] != query["pointer"])
            or query.get("expected_digest") is not None and result["digest"] != query["expected_digest"]):
            raise BackendClientError("Flow query identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_session_list(self, **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import SessionListQuery, SessionListResponse

        try:
            query = SessionListQuery.model_validate(parameters)
        except ValidationError:
            raise BackendClientError("Invalid Session list query.", code="INVALID_MANAGEMENT_REQUEST") from None
        grant = await self._management_grant(require_existing=False)
        result = await self._request_json("GET", _MANAGEMENT_PREFIX + "/sessions?" + urlencode(query.model_dump()),
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            public = SessionListResponse.model_validate(result).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid Session list projection.", code="BACKEND_PROTOCOL_ERROR") from None
        if (public["offset"] != query.offset or public["limit"] > query.limit
            or query.agent_id and any(row["agentId"] != query.agent_id for row in public["sessions"])):
            raise BackendClientError("Session list query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    @staticmethod
    def _legacy_observer_identity(grant, view):
        key = [grant["subjectId"], "legacy_observer", view["requestId"]]
        expected = "lob-" + hashlib.sha256(json.dumps(key, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        if view["observerId"] != expected:
            raise BackendClientError("Observation subject binding changed.", code="BACKEND_PROTOCOL_ERROR")

    async def management_legacy_observer_create(self, *, request_id: str, source_agent_id: str,
                                               legacy_message_ids: list[str], expected_registry_sha256: str,
                                               expected_source_authority: str) -> dict[str, Any]:
        """Trusted migration caller only; deliberately absent from model actions."""
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import LegacyObserverCreate, LegacyObserverView
        grant = await self._original_management_grant(require_original=False)
        try:
            request = LegacyObserverCreate.model_validate({"request_id": request_id, "expected_binding": grant["binding"],
                "source_agent_id": source_agent_id, "legacy_message_ids": legacy_message_ids,
                "expected_registry_sha256": expected_registry_sha256,
                "expected_source_authority": expected_source_authority}).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid legacy observation request.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._request_json("POST", _MANAGEMENT_PREFIX + "/legacy-observers",
            management_auth=(grant["subjectId"], grant["capability"]), json_payload=request)
        try:
            public = LegacyObserverView.model_validate(result).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid observation proof.", code="BACKEND_PROTOCOL_ERROR") from None
        self._legacy_observer_identity(grant, public)
        if (public["requestId"] != request_id or public["sourceAgentId"] != source_agent_id
                or public["legacyMessageIds"] != legacy_message_ids):
            raise BackendClientError("Observation references changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_legacy_observers(self) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import LegacyObserversResponse
        grant = await self._original_management_grant(require_original=False)
        result = await self._request_json("GET", _MANAGEMENT_PREFIX + "/legacy-observers",
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            public = LegacyObserversResponse.model_validate(result).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid observation directory.", code="BACKEND_PROTOCOL_ERROR") from None
        for view in public["observers"]:
            self._legacy_observer_identity(grant, view)
        return public

    async def management_legacy_receipts(self, observer_id: str) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import LegacyReceiptsResponse
        if not isinstance(observer_id, str) or not re.fullmatch(r"lob-[a-f0-9]{64}", observer_id):
            raise BackendClientError("Invalid observation identifier.", code="INVALID_MANAGEMENT_REQUEST")
        grant = await self._original_management_grant(require_original=False)
        result = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/legacy-observers/{observer_id}/receipts",
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            public = LegacyReceiptsResponse.model_validate(result).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid legacy receipt projection.", code="BACKEND_PROTOCOL_ERROR") from None
        self._legacy_observer_identity(grant, public["observer"])
        if public["observer"]["observerId"] != observer_id:
            raise BackendClientError("Observation identifier changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def _drift_read_management_grant(self) -> dict[str, Any]:
        """Read-only management grant verification for drift-tolerated patrol reads.

        Reuses already-bound operator credentials via GET /binding (never POST
        /subjects/bind under revision drift). When no credentials exist yet,
        falls back to the strict bind path so healthy first-run profiles bind
        normally while drifted unbound profiles fail closed.
        """
        if self._management_state_invalid:
            raise BackendClientError("Management credentials are unreadable.", code="UNKNOWN_MANAGEMENT_SUBJECT")
        saved = self._state.get("management") or {}
        if all(saved.get(key) for key in ("clientId", "binding", "subjectId", "capability")):
            if saved.get("revoked") is True:
                raise BackendClientError("The original management subject was revoked.", code="SUBJECT_REVOKED")
            if not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", str(saved["clientId"])):
                raise BackendClientError("Invalid management credential state.", code="UNKNOWN_MANAGEMENT_SUBJECT")
            scopes = saved.get("scopes", _LEGACY_MANAGEMENT_SCOPES)
            if (
                not isinstance(scopes, list)
                or not scopes
                or any(not isinstance(scope, str) or scope not in _supported_management_scopes() for scope in scopes)
                or scopes != sorted(set(scopes))
            ):
                raise BackendClientError("Invalid management scopes.", code="UNKNOWN_MANAGEMENT_SUBJECT")
            return await self._original_management_grant(
                require_original=True,
                require_complete=True,
                strict_binding_response=True,
                allow_revision_drift=True,
            )
        return await self._management_grant(require_existing=False)

    async def _management_directory_read(
        self,
        suffix,
        response_model,
        *,
        allow_revision_drift: bool = False,
    ):
        from pydantic import ValidationError
        if allow_revision_drift:
            grant = await self._drift_read_management_grant()
        else:
            grant = await self._management_grant(require_existing=False)
        extra = {"allow_revision_drift": True} if allow_revision_drift else {}
        result = await self._request_json(
            "GET",
            _MANAGEMENT_PREFIX + suffix,
            management_auth=(grant["subjectId"], grant["capability"]),
            **extra,
        )
        if "untrustedContent" in response_model.model_fields and result.get("untrustedContent") is not True:
            raise BackendClientError("Missing untrusted source marker.", code="BACKEND_PROTOCOL_ERROR")
        try:
            return response_model.model_validate(result).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid directory projection.", code="BACKEND_PROTOCOL_ERROR") from None

    async def _management_directory_list(self, kind, parameters):
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import DirectoryQuery, TeamListResponse, RoomListResponse
        try:
            query = DirectoryQuery.model_validate(parameters)
        except ValidationError:
            raise BackendClientError("Invalid directory query.", code="INVALID_MANAGEMENT_REQUEST") from None
        public = await self._management_directory_read("/directory/" + kind + "?" + urlencode(query.model_dump()),
            TeamListResponse if kind == "teams" else RoomListResponse)
        if (public["offset"] != query.offset or len(public[kind]) > query.limit
            or not query.archived and any(row["status"] == "archived" for row in public[kind])):
            raise BackendClientError("Directory query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_team_list(self, **parameters):
        return await self._management_directory_list("teams", parameters)

    async def management_agent_list(self, *, dispatch_context="external", **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import AgentDirectoryReadQuery, AgentDirectoryResponse

        try:
            query = AgentDirectoryReadQuery.model_validate({**parameters, "dispatch_context": dispatch_context})
        except ValidationError:
            raise BackendClientError("Invalid Agent directory query.", code="INVALID_MANAGEMENT_REQUEST") from None
        values = query.model_dump(exclude_none=True)
        if query.dispatch_context == "external":
            values.pop("dispatch_context")  # Preserve the legacy default request and response contract.
        public = await self._management_directory_read("/directory/agents?" + urlencode(values), AgentDirectoryResponse)
        end = public["offset"] + len(public["agents"])
        if (public["dispatchContext"] != query.dispatch_context
                or public["offset"] != query.offset or len(public["agents"]) > query.limit
                or public["nextOffset"] != (end if end < public["total"] else None)
                or query.expected_revision and public["revision"] != query.expected_revision):
            raise BackendClientError("Agent directory query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        if query.dispatch_context == "external":
            public.pop("dispatchContext")
        return public

    async def management_team_result(self, *, request_id: str):
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import TeamResultResponse

        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", request_id):
            raise BackendClientError("Invalid Team request identity.", code="INVALID_MANAGEMENT_REQUEST")
        grant = await self._original_management_grant(require_original=True, require_complete=True)
        result = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/team-runs/requests/{quote(request_id, safe='')}/result",
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            return TeamResultResponse.model_validate(result).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid Team result.", code="BACKEND_PROTOCOL_ERROR") from None

    async def management_flow_result(self, *, request_id: str, team_id: str, flow_id: str, run_id: str):
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import FlowResultQuery, FlowResultResponse
        try:
            if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", request_id):
                raise ValueError("Invalid original request")
            query = FlowResultQuery.model_validate({"team_id": team_id, "flow_id": flow_id, "run_id": run_id})
        except (ValidationError, ValueError):
            raise BackendClientError("Invalid Flow result reference.", code="INVALID_MANAGEMENT_REQUEST") from None
        grant = await self._original_management_grant(require_original=True, require_complete=True)
        payload = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/flow-runs/requests/{quote(request_id, safe='')}/result?" +
            urlencode(query.model_dump()), management_auth=(grant["subjectId"], grant["capability"]))
        try:
            result = FlowResultResponse.model_validate(payload).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid Flow result.", code="BACKEND_PROTOCOL_ERROR") from None
        if (result["requestId"], result["teamId"], result["flowId"], result["runId"]) != (request_id, team_id, flow_id, run_id):
            raise BackendClientError("Flow result identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_platform_overview(self, **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.platform_overview_contracts import (
            PlatformOverviewQuery,
            PlatformOverviewResponse,
        )
        try:
            query = PlatformOverviewQuery.model_validate(parameters)
        except ValidationError:
            raise BackendClientError("Invalid platform overview query.", code="INVALID_MANAGEMENT_REQUEST") from None
        encoded: dict[str, Any] = {"error_window_hours": query.error_window_hours}
        if query.sections is not None:
            encoded["sections"] = ",".join(query.sections)
        suffix = "/platform/overview?" + urlencode(encoded)
        result = await self._management_directory_read(suffix, PlatformOverviewResponse)
        if query.sections is not None and result["sections"] != list(query.sections):
            raise BackendClientError("Platform overview query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_session_content_summary(self, **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.session_content_contracts import (
            SessionContentSummaryQuery,
            SessionContentSummaryResponse,
        )
        try:
            query = SessionContentSummaryQuery.model_validate(parameters)
        except ValidationError:
            raise BackendClientError("Invalid Session content query.", code="INVALID_MANAGEMENT_REQUEST") from None
        encoded = {
            "max_turns": query.max_turns,
            "max_message_chars": query.max_message_chars,
            "max_total_chars": query.max_total_chars,
        }
        if query.include_activity:
            encoded["include_activity"] = "true"
        result = await self._management_directory_read(
            "/sessions/" + quote(query.session_id, safe="") + "/content-summary?" + urlencode(encoded),
            SessionContentSummaryResponse,
        )
        if result["sessionId"] != query.session_id or (result.get("activity") is not None) != query.include_activity:
            raise BackendClientError("Session content query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        if not query.include_activity:
            result.pop("activity", None)
        return result

    async def management_cli_terminal_read(self, **parameters) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.cli_terminal_contracts import CliTerminalReadQuery, CliTerminalReadResponse
        try:
            query = CliTerminalReadQuery.model_validate(parameters)
        except ValidationError:
            raise BackendClientError("Invalid CLI terminal query.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read(
            "/cli-terminal?" + urlencode(query.model_dump()), CliTerminalReadResponse,
        )
        task = result["task"]
        if ((result["sourceSessionId"], result["terminalSessionId"]) != (query.source_session_id, query.terminal_session_id)
                or task is not None and task["sourceRequestId"] is not None and task["sourceRequestId"] != query.task_request_id
                or len(result["output"]) > query.limit):
            raise BackendClientError("CLI terminal read identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_team_recovery(self, **parameters):
        from pydantic import ValidationError
        from core.web.services.external_management.team_recovery_contracts import TeamRecoveryQuery, TeamRecoveryResponse
        try:
            query = TeamRecoveryQuery.model_validate(parameters)
        except ValidationError:
            raise BackendClientError("Invalid Team recovery reference.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read("/team-runs/recovery?" + urlencode(query.model_dump()), TeamRecoveryResponse)
        if (result["teamId"], result["flowId"], result["runId"]) != (query.team_id, query.flow_id, query.run_id):
            raise BackendClientError("Team recovery identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_room_list(self, **parameters):
        return await self._management_directory_list("rooms", parameters)

    async def management_team(self, *, team_id, member_offset=0, limit=6):
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import TeamReadQuery, TeamReadResponse
        try:
            query = TeamReadQuery.model_validate({"team_id": team_id, "member_offset": member_offset, "limit": limit})
        except ValidationError:
            raise BackendClientError("Invalid Team query.", code="INVALID_MANAGEMENT_REQUEST") from None
        public = await self._management_directory_read("/directory/teams/" + quote(query.team_id, safe="") + "?" +
            urlencode(query.model_dump(exclude={"team_id"})), TeamReadResponse)
        if (public["team"]["id"] != query.team_id or public["team"]["memberOffset"] != query.member_offset
            or len(public["team"]["members"]) > query.limit):
            raise BackendClientError("Team query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_team_knowledge(self, *, team_id, offset=0, limit=6):
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import TeamKnowledgeQuery, TeamKnowledgeResponse
        try:
            query = TeamKnowledgeQuery.model_validate({"team_id": team_id, "offset": offset, "limit": limit})
        except ValidationError:
            raise BackendClientError("Invalid Team knowledge query.", code="INVALID_MANAGEMENT_REQUEST") from None
        result = await self._management_directory_read("/directory/teams/" + quote(query.team_id, safe="") +
            "/knowledge-bases?" + urlencode(query.model_dump(exclude={"team_id"})), TeamKnowledgeResponse)
        if result["teamId"] != query.team_id or result["offset"] != query.offset or len(result["knowledgeBases"]) > query.limit:
            raise BackendClientError("Team knowledge query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return result

    async def management_room(self, *, room_id):
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import RoomReadQuery, RoomReadResponse
        try:
            query = RoomReadQuery.model_validate({"room_id": room_id})
        except ValidationError:
            raise BackendClientError("Invalid room query.", code="INVALID_MANAGEMENT_REQUEST") from None
        public = await self._management_directory_read("/directory/rooms/" + quote(query.room_id, safe=""), RoomReadResponse)
        if public["room"]["id"] != query.room_id:
            raise BackendClientError("Room query binding changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_session_parameters(self, *, session_id):
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import SessionMetadataQuery, SessionParametersResponse
        try:
            query = SessionMetadataQuery.model_validate({"session_id": session_id})
        except ValidationError:
            raise BackendClientError("Invalid Session identifier.", code="INVALID_MANAGEMENT_REQUEST") from None
        session = await self.management_session(session_id=query.session_id)
        public = await self._management_directory_read("/sessions/" + quote(query.session_id, safe="") + "/parameters", SessionParametersResponse)
        if (public["parameters"]["sessionId"] != query.session_id
            or public["parameters"]["agentId"] != session["session"]["agentId"]):
            raise BackendClientError("Session parameter identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_session(self, *, session_id: str) -> dict[str, Any]:
        from pydantic import ValidationError

        from core.web.services.external_management.contracts import SessionMetadataQuery, SessionReadResponse

        try:
            query = SessionMetadataQuery.model_validate({"session_id": session_id})
        except ValidationError:
            raise BackendClientError("Invalid Session identifier.", code="INVALID_MANAGEMENT_REQUEST") from None
        grant = await self._management_grant(require_existing=False)
        result = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/sessions/{quote(query.session_id, safe='')}",
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            public = SessionReadResponse.model_validate(result).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid Session projection.", code="BACKEND_PROTOCOL_ERROR") from None
        if public["session"]["id"] != query.session_id:
            raise BackendClientError("Session identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_session_config(self, *, session_id: str) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import SessionMetadataQuery, SessionConfigResponse

        try:
            query = SessionMetadataQuery.model_validate({"session_id": session_id})
        except ValidationError:
            raise BackendClientError("Invalid Session identifier.", code="INVALID_MANAGEMENT_REQUEST") from None
        # The caller names a Session, not an Agent. Independently bind the DTO
        # to that Session's public owner before accepting the compiled snapshot.
        session = await self.management_session(session_id=query.session_id)
        grant = await self._management_grant(require_existing=False)
        result = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/sessions/{quote(query.session_id, safe='')}/config",
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            public = SessionConfigResponse.model_validate(result).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid Session config projection.", code="BACKEND_PROTOCOL_ERROR") from None
        if public["config"]["sessionId"] != query.session_id or public["config"]["agentId"] != session["session"]["agentId"]:
            raise BackendClientError("Session config identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_session_config_compare(self, *, session_id: str) -> dict[str, Any]:
        from pydantic import ValidationError
        from core.web.services.external_management.contracts import SessionMetadataQuery, SessionConfigComparisonResponse

        try:
            query = SessionMetadataQuery.model_validate({"session_id": session_id})
        except ValidationError:
            raise BackendClientError("Invalid Session identifier.", code="INVALID_MANAGEMENT_REQUEST") from None
        session = await self.management_session(session_id=query.session_id)
        grant = await self._management_grant(require_existing=False)
        result = await self._request_json("GET", f"{_MANAGEMENT_PREFIX}/sessions/{quote(query.session_id, safe='')}/config-comparison",
            management_auth=(grant["subjectId"], grant["capability"]))
        try:
            public = SessionConfigComparisonResponse.model_validate(result).model_dump()
        except ValidationError:
            raise BackendClientError("Invalid Session config comparison.", code="BACKEND_PROTOCOL_ERROR") from None
        pinned, current = public["pinned"], public["current"]
        changed = [key for key in ("modelId", "contextWindow", "reasoningEffort") if pinned[key] != current[key]]
        if (public["sessionId"] != query.session_id or public["agentId"] != session["session"]["agentId"]
            or not all(re.fullmatch(re.escape(public["agentId"]) + r":[0-9a-f]{64}", item["agentConfigRevisionId"])
                       for item in (pinned, current))
            or public["sameRevision"] != (pinned["agentConfigRevisionId"] == current["agentConfigRevisionId"])
            or public["changedFields"] != changed or (public["sameRevision"] and changed)):
            raise BackendClientError("Session config comparison identity or values changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    async def management_documentation(self, *, operation_id: str | None = None, **query) -> dict[str, Any]:
        from pydantic import ValidationError

        from core.web.services.external_management.contracts import (
            DocumentationCatalogQuery,
            DocumentationDescribeQuery,
            DocumentationResponse,
        )
        try:
            if operation_id is None:
                parameters = DocumentationCatalogQuery.model_validate(query).model_dump()
                suffix = "/api-documentation/catalog?" + urlencode(parameters)
            else:
                if query:
                    raise ValueError("Unexpected documentation query")
                parameters = DocumentationDescribeQuery.model_validate({"operation_id": operation_id})
                suffix = "/api-documentation/operations/" + quote(parameters.operation_id, safe="")
        except (ValidationError, ValueError):
            raise BackendClientError("Invalid documentation query.", code="INVALID_MANAGEMENT_REQUEST") from None
        grant = await self._management_grant(require_existing=False)
        result = await self._request_json("GET", _MANAGEMENT_PREFIX + suffix,
            management_auth=(grant["subjectId"], grant["capability"]), timeout_seconds=20.0)
        try:
            public = DocumentationResponse.model_validate(result).model_dump(exclude_none=True)
        except ValidationError:
            raise BackendClientError("Invalid API documentation.", code="BACKEND_PROTOCOL_ERROR") from None
        if operation_id is not None and public.get("ok") and (public.get("operation") or {}).get("operationId") != operation_id:
            raise BackendClientError("API operation identity changed.", code="BACKEND_PROTOCOL_ERROR")
        return public

    @staticmethod
    def _management_agent_view(agent: dict[str, Any]) -> dict[str, Any]:
        return {key: deepcopy(agent[key]) for key in (
            "agentId", "directSessionId", "displayName", "configRevision", "updatedAt", "modelId", "avatarImagePath") if key in agent}

    @staticmethod
    def _management_public_receipt(payload: dict[str, Any], *, action: str, request_id: str) -> dict[str, Any]:
        if payload.get("action") != action or payload.get("requestId") != request_id or payload.get("status") not in {"completed", "unknown"}:
            raise BackendClientError("Invalid management receipt.", code="BACKEND_PROTOCOL_ERROR")
        if action != "agent_purge" and payload.get("purge") is not None:
            raise BackendClientError("Unexpected Agent purge result.", code="BACKEND_PROTOCOL_ERROR")
        if action in _PLATFORM_ACTIONS:
            from pydantic import ValidationError
            try:
                return _platform_receipt(payload, action, request_id)
            except (ValidationError, ValueError, TypeError, KeyError):
                raise BackendClientError("Invalid platform management receipt.", code="BACKEND_PROTOCOL_ERROR") from None
        if any(payload.get(key) is not None for key in ("operation", "asset", "flow", "research", "recovery", "cliTerminal")):
            raise BackendClientError("Unexpected platform management result.", code="BACKEND_PROTOCOL_ERROR")
        if action in {"authorization_reduce", "authorization_revoke"}:
            from core.web.services.external_management.authorization_reduction_contracts import AuthorizationReductionResponse
            try:
                return AuthorizationReductionResponse.model_validate(payload).model_dump(exclude_none=True)
            except ValueError:
                raise BackendClientError("Invalid authorization reduction receipt.", code="BACKEND_PROTOCOL_ERROR") from None
        result = {key: deepcopy(payload[key]) for key in ("status", "action", "requestId", "verified", "reused", "code") if key in payload}
        if action == "agent_purge":
            from pydantic import ValidationError
            from core.web.services.external_management.contracts import ReceiptResponse
            try:
                receipt = ReceiptResponse.model_validate(payload)
                if (receipt.status == "completed" and (receipt.purge is None or receipt.verified is not True or receipt.code is not None)
                    or receipt.status == "unknown" and (receipt.purge is not None or receipt.verified is not False or receipt.code != "OPERATION_UNCONFIRMED")
                    or any(getattr(receipt, key) is not None for key in ("agent", "session", "authorization", "teamRun", "phase", "resumeAllowed"))):
                    raise ValueError("Invalid purge receipt state")
                return receipt.model_dump(exclude_none=True)
            except (ValidationError, ValueError) as exc:
                raise BackendClientError("Invalid Agent purge receipt.", code="BACKEND_PROTOCOL_ERROR") from exc
        if action == "agent_purge_batch":
            from pydantic import ValidationError
            from core.web.services.external_management.contracts import ReceiptResponse
            try:
                receipt = ReceiptResponse.model_validate(payload)
                if (receipt.status == "completed" and (receipt.purgeBatch is None or receipt.verified is not True or receipt.code is not None)
                    or receipt.status == "unknown" and (receipt.verified is not False or receipt.code != "OPERATION_UNCONFIRMED")
                    or any(getattr(receipt, key) is not None for key in ("agent", "session", "authorization", "purge", "teamRun", "phase", "resumeAllowed"))):
                    raise ValueError("Invalid purge batch receipt state")
                return receipt.model_dump(exclude_none=True)
            except (ValidationError, ValueError) as exc:
                raise BackendClientError("Invalid Agent purge batch receipt.", code="BACKEND_PROTOCOL_ERROR") from exc
        if action == "authorization_upgrade":
            from pydantic import ValidationError
            from core.web.services.external_management.contracts import ReceiptResponse
            try:
                receipt = ReceiptResponse.model_validate(payload)
                if (receipt.status == "completed" and (receipt.authorization is None or receipt.verified is not True or receipt.code is not None)
                    or receipt.status == "unknown" and (receipt.authorization is not None or receipt.verified is not False)
                    or any(getattr(receipt, field) is not None for field in ("agent", "session", "teamRun", "phase", "resumeAllowed"))):
                    raise ValueError("Invalid authorization receipt")
                return receipt.model_dump(exclude_none=True)
            except (ValidationError, ValueError):
                raise BackendClientError("Invalid authorization receipt.", code="BACKEND_PROTOCOL_ERROR") from None
        if action == "agent_archive":
            from pydantic import ValidationError
            from core.web.services.external_management.contracts import ReceiptResponse
            try:
                receipt = ReceiptResponse.model_validate(payload)
                if (receipt.status == "completed" and (receipt.agent is None or receipt.verified is not True or receipt.code is not None)
                    or receipt.status == "unknown" and (receipt.agent is not None or receipt.verified is not False)
                    or any(getattr(receipt, key) is not None for key in ("session", "authorization", "teamRun", "phase", "resumeAllowed"))):
                    raise ValueError("Invalid archive receipt state")
                return receipt.model_dump(exclude_none=True)
            except (ValidationError, ValueError) as exc:
                raise BackendClientError("Invalid Agent archive receipt.", code="BACKEND_PROTOCOL_ERROR") from exc
        if action == "session_message":
            from pydantic import ValidationError
            from core.web.services.external_management.contracts import ReceiptResponse
            try:
                receipt = ReceiptResponse.model_validate(payload)
                public = receipt.model_dump(exclude_none=True)
                expected_fields = {"status", "action", "requestId", "verified", "reused"}
                completed = receipt.status == "completed"
                expected_fields.add("sessionMessage" if completed else "code")
                if (set(public) != expected_fields or receipt.verified is not completed
                        or not completed and receipt.code != "OPERATION_UNCONFIRMED"):
                    raise ValueError("Invalid Session message receipt state")
                return public
            except (ValidationError, ValueError):
                raise BackendClientError("Invalid Session message receipt.", code="BACKEND_PROTOCOL_ERROR") from None
        if action in {"session_pin", "session_create"}:
            from pydantic import ValidationError
            from core.web.services.external_management.contracts import ReceiptResponse
            try:
                if action == "session_create" and isinstance(payload.get("session"), dict):
                    # The receipt route omits null fields, including an unset pin timestamp.
                    payload = {**payload, "session": {"pinnedAtMs": None, **payload["session"]}}
                receipt = ReceiptResponse.model_validate(payload)
                if (receipt.status == "completed" and (receipt.session is None or receipt.verified is not True)
                    or receipt.status == "unknown" and (receipt.session is not None or receipt.verified is not False)
                    or any(getattr(receipt, key) is not None for key in ("agent", "authorization", "teamRun", "phase", "resumeAllowed"))):
                    raise ValueError("Invalid Session receipt state")
                if action == "session_create" and (receipt.purgeBatch is not None
                    or receipt.status == "unknown" and receipt.code != "OPERATION_UNCONFIRMED"
                    or receipt.status == "completed" and (
                        receipt.code is not None or receipt.session.archived
                        or receipt.session.pinned is not (receipt.session.pinnedAtMs is not None)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", receipt.session.id)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", receipt.session.agentId))):
                    raise ValueError("Invalid Session creation receipt")
                return receipt.model_dump(exclude_none=True)
            except (ValidationError, ValueError) as exc:
                raise BackendClientError("Invalid Session receipt.", code="BACKEND_PROTOCOL_ERROR") from exc
        if isinstance(payload.get("agent"), dict):
            result["agent"] = ManagedAgentBackendClient._management_agent_view(payload["agent"])
        if action == "team_run":
            from pydantic import ValidationError

            from core.web.services.external_management.contracts import TeamRunView

            phase, resume = payload.get("phase"), payload.get("resumeAllowed")
            if phase not in {None, "materialization_pending", "materialized", "flow_saved", "started"} or (resume is not None and not isinstance(resume, bool)):
                raise BackendClientError("Invalid team receipt.", code="BACKEND_PROTOCOL_ERROR")
            if phase is not None:
                result["phase"] = phase
            if resume is not None:
                result["resumeAllowed"] = resume
            team = payload.get("teamRun")
            if team is not None:
                if not isinstance(team, dict):
                    raise BackendClientError("Invalid team projection.", code="BACKEND_PROTOCOL_ERROR")
                fields = TeamRunView.model_fields
                try:
                    # Drop private additions while validating all public DTO
                    # fields; nested rows have their own positive field lists.
                    public = {key: deepcopy(value) for key, value in team.items() if key in fields}
                    for key, allowed in (("attempts", {"nodeId", "number", "agentId", "sessionId", "turnId", "status"}),
                                         ("artifactRefs", {"nodeId", "sessionId", "turnId"})):
                        if isinstance(public.get(key), list):
                            public[key] = [{field: value for field, value in row.items() if field in allowed}
                                           if isinstance(row, dict) else row for row in public[key]]
                    result["teamRun"] = TeamRunView.model_validate(public).model_dump(exclude_none=True)
                except ValidationError as exc:
                    raise BackendClientError("Invalid team projection.", code="BACKEND_PROTOCOL_ERROR") from exc
        return result

    async def diagnostics(self, *, allow_revision_drift: bool = False) -> dict[str, Any]:
        conn = (
            await self._ensure_connected(allow_revision_drift=True)
            if allow_revision_drift
            else await self._ensure_connected()
        )
        base_url = conn[0] if conn is not None else self._base_url
        info = (
            self._drift_runtime_info
            if allow_revision_drift and self._drift_verified and not self._verified
            else self._runtime_info
        )
        result = {
            "status": "healthy",
            "baseUrl": base_url,
            **deepcopy(info),
        }
        if allow_revision_drift and self._revision_drift is not None:
            result["revisionDrift"] = dict(self._revision_drift)
        return result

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
        async with self._state_lock:
            requests = self._state.setdefault("requests", {})
            request_state = (
                requests.get(request_id)
                if request_id and isinstance(requests.get(request_id), dict)
                else None
            )
            capability = str((request_state or {}).get("taskCapability") or "").strip()
            if not capability:
                if require_existing_capability:
                    raise BackendClientError("no durable credential for this request", code="UNKNOWN_REQUEST")
                capability = secrets.token_urlsafe(32)
                if request_id:
                    requests[request_id] = {"taskCapability": capability}
                    self._save_state_locked()
        payload = await self._request_json(
            "POST",
            "/api/v1/external-agent/tasks",
            task_capability=capability,
            json_payload={
                "agent_id": agent_id,
                "task": task,
                "permission_profile": permission_profile,
                "client_request_id": request_id,
                "title": title,
            },
        )
        return await self._record_acceptance(request_id, capability, payload)

    async def get_task_for_request(self, *, client_request_id: str) -> dict[str, Any]:
        """Recover a native ref after a lost start response, without its prompt."""
        request_id = str(client_request_id or "").strip()
        async with self._state_lock:
            request_state = self._state.get("requests", {}).get(request_id) or {}
            capability = str(request_state.get("taskCapability") or "").strip()
        if not capability:
            raise BackendClientError("no durable credential for this request", code="UNKNOWN_REQUEST")
        payload = await self._request_json("GET",
            "/api/v1/external-agent/task-request?" + urlencode({"client_request_id": request_id}),
            task_capability=capability)
        return await self._record_acceptance(request_id, capability, payload)

    async def task_capability_present(self, *, client_request_id: str) -> bool:
        """Read-only ledger probe: does this request hold a durable credential?

        Answers presence only and never returns the credential itself, and it
        writes nothing (no state save, no network). Dispatch records use it to
        mark whether a start attempt reached the persistence-before-POST
        stage, so a retry of a never-submitted request may mint the first
        capability while a submitted one keeps requiring the existing one.
        """
        request_id = str(client_request_id or "").strip()
        async with self._state_lock:
            request_state = self._state.get("requests", {}).get(request_id) or {}
            return bool(str(request_state.get("taskCapability") or "").strip())

    async def _record_acceptance(self, request_id: str, capability: str,
                                 payload: dict[str, Any]) -> dict[str, Any]:
        task_id = str(payload.get("taskId") or "").strip()
        lease_id = str(payload.get("_leaseId") or "").strip()
        if not task_id or not lease_id:
            raise BackendClientError(
                "backend task creation omitted private task or lease identity",
                code="BACKEND_PROTOCOL_ERROR",
            )
        async with self._state_lock:
            self._state.setdefault("tasks", {})[task_id] = {
                "taskCapability": capability,
                "leaseId": lease_id,
                "status": str(payload.get("status") or "queued"),
            }
            if request_id:
                self._state.setdefault("requests", {})[request_id] = {
                    "taskCapability": capability,
                    "taskId": task_id,
                }
            self._save_state_locked()
        return self._public_payload(payload)

    async def get_task(self, *, task_id: str) -> dict[str, Any]:
        task_state = await self._task_state(task_id)
        payload = await self._request_json(
            "GET",
            f"/api/v1/external-agent/tasks/{task_id}",
            task_capability=str(task_state["taskCapability"]),
        )
        await self._record_task_status(task_id, payload)
        return self._public_payload(payload)

    async def resolve_approval(
        self,
        *,
        task_id: str,
        approval_id: str,
        decision: str,
        expected_revision: str,
        reason: str,
    ) -> dict[str, Any]:
        task_state = await self._task_state(task_id)
        return self._public_payload(
            await self._request_json(
                "POST",
                f"/api/v1/external-agent/tasks/{task_id}/approvals/{approval_id}/resolve",
                task_capability=str(task_state["taskCapability"]),
                json_payload={
                    "decision": decision,
                    "expected_revision": expected_revision,
                    "reason": reason,
                },
            )
        )

    async def preview_bound_approval(self, *, task_id: str, approval_id: str) -> dict[str, Any]:
        task_state = await self._task_state(task_id)
        return await self._request_json("GET", f"/api/v1/external-agent/tasks/{quote(task_id, safe='')}/approvals/{quote(approval_id, safe='')}/preview",
            task_capability=str(task_state["taskCapability"]), max_response_bytes=4 * 1024 * 1024)

    async def resolve_bound_approval(self, *, task_id: str, approval_id: str, decision: str, expected_revision: str) -> dict[str, Any]:
        task_state = await self._task_state(task_id)
        return await self._request_json("POST", f"/api/v1/external-agent/tasks/{quote(task_id, safe='')}/approvals/{quote(approval_id, safe='')}/resolve-bound",
            task_capability=str(task_state["taskCapability"]), json_payload={"decision": decision, "expected_revision": expected_revision})

    async def cancel_task(self, *, task_id: str) -> dict[str, Any]:
        task_state = await self._task_state(task_id)
        payload = await self._request_json(
            "POST",
            f"/api/v1/external-agent/tasks/{task_id}/cancel",
            task_capability=str(task_state["taskCapability"]),
            json_payload={},
        )
        await self._record_task_status(task_id, payload)
        return self._public_payload(payload)

    async def heartbeat_once(self) -> None:
        async with self._state_lock:
            tasks = deepcopy(self._state.get("tasks") or {})
        for task_id, task_state in tasks.items():
            if not isinstance(task_state, dict):
                continue
            status = str(task_state.get("status") or "")
            if status in TASK_TERMINAL_STATUSES:
                continue
            capability = str(task_state.get("taskCapability") or "")
            lease_id = str(task_state.get("leaseId") or "")
            if not capability or not lease_id:
                continue
            try:
                payload = await self._request_json(
                    "POST",
                    f"/api/v1/external-agent/tasks/{task_id}/heartbeat",
                    task_capability=capability,
                    json_payload={"lease_id": lease_id},
                )
            except BackendClientError:
                continue
            await self._record_task_status(task_id, payload)

    async def heartbeat_task(self, *, task_id: str) -> dict[str, Any]:
        """Renew only one already-owned task; never construct a new capability."""
        task_state = await self._task_state(task_id)
        if str(task_state.get("status") or "") in TASK_TERMINAL_STATUSES:
            return {"taskId": task_id, "status": task_state["status"]}
        payload = await self._request_json(
            "POST", f"/api/v1/external-agent/tasks/{task_id}/heartbeat",
            task_capability=str(task_state["taskCapability"]),
            json_payload={"lease_id": str(task_state["leaseId"])},
        )
        await self._record_task_status(task_id, payload)
        return self._public_payload(payload)

    async def shutdown(self) -> None:
        async with self._state_lock:
            tasks = deepcopy(self._state.get("tasks") or {})
        for task_id, task_state in tasks.items():
            if not isinstance(task_state, dict):
                continue
            if str(task_state.get("status") or "") in TASK_TERMINAL_STATUSES:
                await self._forget_task(task_id)
                continue
            capability = str(task_state.get("taskCapability") or "")
            if not capability:
                await self._forget_task(task_id)
                continue
            try:
                await self._request_json(
                    "POST",
                    f"/api/v1/external-agent/tasks/{task_id}/cancel",
                    task_capability=capability,
                    json_payload={},
                )
            except BackendClientError:
                # The backend lease remains the fail-closed recovery path.
                continue
            await self._forget_task(task_id)
        try:
            await self._request_json(
                "POST",
                "/api/v1/external-agent/connections/shutdown",
                json_payload={},
            )
        except BackendClientError:
            pass

    @asynccontextmanager
    async def lifecycle(self) -> AsyncIterator[ManagedAgentBackendClient]:
        async with anyio.create_task_group() as task_group:
            task_group.start_soon(self._heartbeat_loop)
            try:
                yield self
            finally:
                await self.shutdown()
                task_group.cancel_scope.cancel()

    async def _heartbeat_loop(self) -> None:
        while True:
            await anyio.sleep(self.heartbeat_seconds)
            await self.heartbeat_once()

    async def _task_state(self, task_id: str) -> dict[str, Any]:
        async with self._state_lock:
            task_state = (self._state.get("tasks") or {}).get(
                str(task_id or "").strip()
            )
            if not isinstance(task_state, dict) or not str(
                task_state.get("taskCapability") or ""
            ):
                raise BackendClientError(
                    "task capability is unavailable for this adapter",
                    code="TASK_NOT_FOUND",
                )
            return deepcopy(task_state)

    async def _record_task_status(self, task_id: str, payload: dict[str, Any]) -> None:
        status = str(payload.get("status") or "")
        async with self._state_lock:
            task_state = (self._state.get("tasks") or {}).get(task_id)
            if not isinstance(task_state, dict):
                return
            task_state["status"] = status or task_state.get("status") or ""
            private_lease = str(payload.get("_leaseId") or "").strip()
            if private_lease:
                task_state["leaseId"] = private_lease
            self._save_state_locked()

    async def _forget_task(self, task_id: str) -> None:
        async with self._state_lock:
            self._state.setdefault("tasks", {}).pop(task_id, None)
            self._save_state_locked()

    def _http_client(
        self,
        *,
        timeout_seconds: float | None = None,
        base_url: str | None = None,
    ) -> httpx.AsyncClient:
        target_url = self._base_url if base_url is None else base_url
        parsed = urlparse(target_url)
        verify: ssl.SSLContext | bool = True
        if parsed.scheme == "http" and str(parsed.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}:
            # The admitted HTTP origin never uses TLS, and redirects stay off.
            # Avoid loading unused CAs while retaining fail-closed certificate
            # and hostname checks. HTTPS keeps HTTPX's complete default trust.
            verify = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        return httpx.AsyncClient(
            base_url=target_url,
            transport=self.transport,
            timeout=self.timeout_seconds if timeout_seconds is None else max(0.5, min(float(timeout_seconds), 30.0)),
            trust_env=False,
            follow_redirects=False,
            verify=verify,
        )

    def _clear_strict_connection(self) -> None:
        self._verified = False
        self._verified_checkout = ""
        self._base_url = ""
        self._control_header = CONTROL_TOKEN_HEADER
        self._control_token = ""
        self._runtime_info = {}

    def _clear_drift_connection(self) -> None:
        self._drift_verified = False
        self._drift_base_url = ""
        self._drift_control_header = CONTROL_TOKEN_HEADER
        self._drift_control_token = ""
        self._drift_runtime_info = {}
        self._drift_snapshot = None
        self._revision_drift = None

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
        async def attempt() -> dict[str, Any]:
            return await self._request_json_attempt(
                method,
                path,
                task_capability=task_capability,
                management_auth=management_auth,
                json_payload=json_payload,
                timeout_seconds=timeout_seconds,
                max_response_bytes=max_response_bytes,
                allow_revision_drift=allow_revision_drift,
            )
        try:
            return await attempt()
        except _StaleControlTokenError:
            # A backend restart rotates the control token, and a long-lived
            # stdio MCP session keeps this client (and its cached token)
            # across the rotation. Drop the cached identity, reconnect once
            # (fresh GET /api/control-token + handshake; _ensure_connected
            # uses raw httpx, so this cannot recurse), and replay the
            # original request a single time. A second rejection propagates
            # as the ordinary error below.
            self._clear_strict_connection()
            self._clear_drift_connection()
            return await attempt()

    def _session_create_launcher_authority(self) -> str:
        """Only a Launcher-hosted adapter supplies this extra write credential."""
        return ""

    async def _request_json_attempt(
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
        # Revision drift tolerance is strictly read-only: non-GET requests or
        # requests carrying a JSON body always require strict revision identity.
        effective_allow_drift = (
            bool(allow_revision_drift)
            and str(method or "").upper() == "GET"
            and json_payload is None
        )
        conn = (
            await self._ensure_connected(allow_revision_drift=True)
            if effective_allow_drift
            else await self._ensure_connected()
        )
        if conn is None:
            base_url, control_header, control_token = (
                self._base_url,
                self._control_header,
                self._control_token,
            )
        else:
            base_url, control_header, control_token = conn
        headers = {
            control_header: control_token,
            ADAPTER_CONNECTION_HEADER: self.adapter_connection_id,
        }
        if task_capability:
            headers[TASK_CAPABILITY_HEADER] = task_capability
        if management_auth is not None:
            headers["X-Vibelution-Management-Subject"], headers["X-Vibelution-Management-Capability"] = management_auth
        if method == "POST" and path in {f"{_MANAGEMENT_PREFIX}/actions/session_create", _SESSION_MESSAGE_PATH, _INITIAL_SESSION_CREATE_PATH}:
            from core.web.services.external_management.contracts import LAUNCHER_AUTHORITY_HEADER
            authority = self._session_create_launcher_authority()
            if authority:
                headers[LAUNCHER_AUTHORITY_HEADER] = authority
        async with self._http_client(timeout_seconds=timeout_seconds, base_url=base_url) as client:
            if method == "POST" and path == _SESSION_MESSAGE_PATH:
                cancelled = _SESSION_MESSAGE_CANCELLED.get()
                if cancelled is not None and cancelled():
                    raise NativeSessionPostDeferred("CONVERSATION_SEND_CANCELLED")
            try:
                if max_response_bytes is None:
                    response = await client.request(method, path, headers=headers, json=json_payload)
                else:
                    async with client.stream(method, path, headers=headers, json=json_payload) as stream:
                        chunks = bytearray()
                        async for chunk in stream.aiter_bytes():
                            chunks.extend(chunk)
                            if len(chunks) > max_response_bytes:
                                raise BackendClientError("managed backend response exceeds preview limit", code="BACKEND_RESPONSE_TOO_LARGE")
                        response = httpx.Response(stream.status_code, headers=stream.headers, content=bytes(chunks), request=stream.request)
            except httpx.TimeoutException as exc:
                if isinstance(exc, httpx.ConnectTimeout):
                    # The connection was never established: nothing was sent,
                    # so this is plain unreachability, not an ambiguous write.
                    raise BackendClientError(
                        f"managed backend is unreachable: {type(exc).__name__}",
                        code="BACKEND_UNAVAILABLE",
                    ) from exc
                # ReadTimeout/WriteTimeout/PoolTimeout mean the request was
                # already sent (or the pool it waits on holds such requests);
                # the backend may still execute it. Callers must reconcile by
                # request_id instead of assuming failure.
                raise BackendClientError(
                    f"managed backend did not answer in time; the request may have been executed: {type(exc).__name__}",
                    code="BACKEND_TIMEOUT",
                ) from exc
            except httpx.HTTPError as exc:
                raise BackendClientError(
                    f"managed backend is unreachable: {type(exc).__name__}",
                    code="BACKEND_UNAVAILABLE",
                ) from exc
        if (response.status_code == 404 and method == "GET"
                and path.split("?", 1)[0] == _MANAGEMENT_PREFIX + "/directory/agents"):
            raise BackendClientError("Target backend does not support the Agent directory.", code="AGENT_DIRECTORY_UNAVAILABLE")
        try:
            payload = response.json()
        except ValueError as exc:
            raise BackendClientError(
                f"managed backend returned non-JSON status {response.status_code}",
                code="BACKEND_PROTOCOL_ERROR",
            ) from exc
        if response.status_code >= 400:
            detail = payload.get("detail") if isinstance(payload, dict) else None
            if isinstance(detail, dict):
                code = str(detail.get("code") or "BACKEND_ERROR")
                message = str(detail.get("message") or code)
            else:
                code = "BACKEND_ERROR"
                message = str(detail or response.reason_phrase or code)
            if (method == "POST" and path == _SESSION_MESSAGE_PATH
                    and response.status_code == 409 and code == "SESSION_WAITING_FOR_PERSON"):
                raise NativeSessionPostDeferred(code)
            if (method == "GET" and management_auth is not None
                    and (response.status_code, code) in {(404, "REQUEST_UNAVAILABLE"), (409, "SESSION_WAITING_FOR_PERSON")}):
                receipt = _SESSION_MESSAGE_RECEIPT.fullmatch(path)
                if receipt is not None:
                    raise NativeSessionReceiptNotAdmitted(code, receipt[1])
            if response.status_code == 403 and _is_control_token_rejection(message):
                raise _StaleControlTokenError(message, code=code)
            raise BackendClientError(message, code=code)
        if not isinstance(payload, dict):
            raise BackendClientError(
                "managed backend response must be an object",
                code="BACKEND_PROTOCOL_ERROR",
            )
        return payload

    async def _ensure_connected(
        self, *, allow_revision_drift: bool = False
    ) -> tuple[str, str, str]:
        if not allow_revision_drift:
            if self._verified:
                return (self._base_url, self._control_header, self._control_token)
            descriptor = self._runtime_descriptor()
        else:
            descriptor = self._runtime_descriptor()
            checkout_revision = _checkout_revision(self.project_root)
            snapshot = (
                descriptor["baseUrl"],
                descriptor["runtimeSourceRevision"],
                checkout_revision,
            )
            if self._verified:
                if (
                    descriptor["baseUrl"] == self._base_url
                    and descriptor["runtimeSourceRevision"]
                    == str(self._runtime_info.get("runtimeSourceRevision") or "").strip()
                    and checkout_revision
                    and checkout_revision == self._verified_checkout
                ):
                    self._revision_drift = None
                    return (self._base_url, self._control_header, self._control_token)
            elif self._drift_verified and self._drift_snapshot == snapshot:
                return (
                    self._drift_base_url,
                    self._drift_control_header,
                    self._drift_control_token,
                )
        base_url = descriptor["baseUrl"]
        async with self._http_client(base_url=base_url) as client:
            try:
                token_response = await client.get("/api/control-token")
                token_payload = token_response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise BackendClientError(
                    "managed backend control token is unavailable",
                    code="BACKEND_UNAVAILABLE",
                ) from exc
            if token_response.status_code >= 400 or not isinstance(token_payload, dict):
                raise BackendClientError(
                    "managed backend control token is unavailable",
                    code="BACKEND_UNAVAILABLE",
                )
            control_header = str(
                token_payload.get("header") or CONTROL_TOKEN_HEADER
            ).strip()
            control_token = str(token_payload.get("controlToken") or "").strip()
            if not control_token:
                raise BackendClientError(
                    "managed backend control token is unavailable",
                    code="BACKEND_UNAVAILABLE",
                )
            try:
                info_response = await client.get(
                    "/api/v1/external-agent/info",
                    headers={
                        control_header: control_token,
                        ADAPTER_CONNECTION_HEADER: self.adapter_connection_id,
                    },
                )
                info = info_response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise BackendClientError(
                    "managed backend identity is unavailable",
                    code="BACKEND_UNAVAILABLE",
                ) from exc
        if info_response.status_code >= 400 or not isinstance(info, dict):
            raise BackendClientError(
                "managed backend identity is unavailable",
                code="BACKEND_UNAVAILABLE",
            )
        actual_protocol = str(info.get("apiProtocolVersion") or "")
        if actual_protocol != API_PROTOCOL_VERSION:
            if allow_revision_drift:
                self._clear_drift_connection()
            raise BackendClientError(
                "managed backend API protocol version mismatch: expected "
                f"{API_PROTOCOL_VERSION}, got {actual_protocol}; one side is "
                "outdated, update this checkout (repo) or the installed desktop app and retry",
                code="RUNTIME_IDENTITY_MISMATCH",
            )
        actual_version = str(info.get("serverVersion") or "")
        if actual_version != SERVER_VERSION:
            if allow_revision_drift:
                self._clear_drift_connection()
            raise BackendClientError(
                "managed backend server version mismatch: expected "
                f"{SERVER_VERSION}, got {actual_version}; one side is "
                "outdated, update this checkout (repo) or the installed desktop app and retry",
                code="RUNTIME_IDENTITY_MISMATCH",
            )
        actual_root = Path(str(info.get("projectRoot") or "")).expanduser().resolve()
        if os.path.normcase(str(actual_root)) != os.path.normcase(
            str(self.project_root)
        ):
            if allow_revision_drift:
                self._clear_drift_connection()
            raise BackendClientError(
                "managed backend project root mismatch",
                code="RUNTIME_IDENTITY_MISMATCH",
            )
        expected_revision = descriptor["runtimeSourceRevision"]
        actual_revision = str(info.get("runtimeSourceRevision") or "").strip()
        checkout_revision = _checkout_revision(self.project_root)
        equivalent_runtime = False
        if actual_revision and expected_revision == actual_revision and checkout_revision and actual_revision != checkout_revision:
            from .runtime_source_identity import runtime_sources_match

            proof = info.get("runtimeSourceIdentity")
            equivalent_runtime = (
                isinstance(proof, dict)
                and set(proof) == {"schemaVersion", "revision", "clean", "pid", "createTime"}
                and type(proof.get("schemaVersion")) is int and proof["schemaVersion"] == 1
                and proof.get("revision") == actual_revision and proof.get("clean") is True
                and type(proof.get("pid")) is int and proof["pid"] > 0
                and type(proof.get("createTime")) in {int, float}
                and math.isfinite(proof["createTime"]) and proof["createTime"] > 0
                and await anyio.to_thread.run_sync(runtime_sources_match, self.project_root, actual_revision, checkout_revision)
                and _checkout_revision(self.project_root) == checkout_revision
            )
        hard_revision_mismatch = (
            not checkout_revision
            or not expected_revision
            or not actual_revision
            or actual_revision != expected_revision
        )
        lagging_checkout = (
            not hard_revision_mismatch
            and actual_revision != checkout_revision
            and not equivalent_runtime
        )
        if hard_revision_mismatch or (lagging_checkout and not allow_revision_drift):
            if allow_revision_drift:
                self._clear_drift_connection()
            # Three-party values make the drift self-diagnosing: which checkout
            # the client read, which revision the backend reports, and which
            # revision the Launcher descriptor pins. All are truncated and
            # character-filtered before they reach any message.
            values = (f"checkout={_short_revision(checkout_revision)} "
                      f"info={_short_revision(actual_revision)} "
                      f"launcher={_short_revision(expected_revision)}")
            raise BackendClientError(
                "managed backend runtime source revision mismatch: " + values,
                code="RUNTIME_IDENTITY_MISMATCH",
                reason="runtime_revision_mismatch",
                detail=values,
            )
        if lagging_checkout:
            # Strict callers must never observe a drifted connection as verified.
            self._clear_strict_connection()
            self._drift_base_url = base_url
            self._drift_control_header = control_header
            self._drift_control_token = control_token
            self._drift_runtime_info = dict(info)
            self._drift_snapshot = (base_url, expected_revision, checkout_revision)
            self._revision_drift = {
                "checkout": _short_revision(checkout_revision),
                "info": _short_revision(actual_revision),
                "launcher": _short_revision(expected_revision),
            }
            self._drift_verified = True
            return (base_url, control_header, control_token)
        self._clear_drift_connection()
        self._base_url = base_url
        self._control_header = control_header
        self._control_token = control_token
        self._runtime_info = dict(info)
        self._verified_checkout = checkout_revision
        self._verified = True
        return (base_url, control_header, control_token)

    def _runtime_descriptor(self) -> dict[str, str]:
        launcher_state = _read_json(
            resolve_project_runtime_home(self.project_root) / "launcher" / "state.json"
        )
        url = str(launcher_state.get("url") or "").strip().rstrip("/")
        if not url:
            raise BackendClientError(
                "managed Launcher runtime descriptor is missing",
                code="BACKEND_UNAVAILABLE",
                reason="runtime_descriptor_missing",
            )
        parsed = urlparse(url)
        hostname = str(parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or hostname not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise BackendClientError(
                "managed backend URL must use loopback",
                code="RUNTIME_IDENTITY_MISMATCH",
            )
        declared_raw = str(
            launcher_state.get("runtimeProjectRoot")
            or launcher_state.get("projectRoot")
            or ""
        ).strip()
        if not declared_raw:
            # An electron-main relaunch rebuilds launcher state with lifecycle
            # fields only; the backend-owned running-code fingerprint is the
            # one surviving record of which checkout is being served. It only
            # feeds the declaration below - the normcase equality check that
            # follows still runs on whatever root is declared here.
            declared_raw = str(
                _running_code_fingerprint_payload(self.project_root).get(
                    "projectRoot"
                )
                or ""
            ).strip()
        declared_root = Path(declared_raw).expanduser().resolve()
        if os.path.normcase(str(declared_root)) != os.path.normcase(
            str(self.project_root)
        ):
            raise BackendClientError(
                "Launcher runtime project root mismatch",
                code="RUNTIME_IDENTITY_MISMATCH",
            )
        revision = str(
            launcher_state.get("runtimeSourceCommit")
            or launcher_state.get("sourceCommit")
            or ""
        ).strip()
        if not revision:
            revision = _running_head_from_fingerprint(self.project_root)
        return {
            "baseUrl": url,
            "runtimeSourceRevision": revision,
        }

    def _load_state(self) -> dict[str, Any]:
        payload = _read_json(self.state_path)
        self._management_state_invalid = self.state_path.exists() and (
            payload.get("projectRoot") != str(self.project_root)
            or ("management" in payload and not isinstance(payload["management"], dict)))
        if str(payload.get("projectRoot") or "") != str(self.project_root):
            payload = {}
        return {
            "schemaVersion": 1,
            "projectRoot": str(self.project_root),
            "tasks": payload.get("tasks")
            if isinstance(payload.get("tasks"), dict)
            else {},
            "requests": payload.get("requests")
            if isinstance(payload.get("requests"), dict)
            else {},
            "management": deepcopy(payload.get("management")) if isinstance(payload.get("management"), dict) else {},
        }

    def _save_state_locked(self) -> None:
        _atomic_write_json(self.state_path, self._state)

    @staticmethod
    def _public_payload(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            key: deepcopy(value)
            for key, value in payload.items()
            if not str(key).startswith("_")
        }


__all__ = ["BackendClientError", "ManagedAgentBackendClient"]
