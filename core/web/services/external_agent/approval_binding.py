"""Pure binding primitives for a managed task's native approval preview.

These helpers neither authorize a caller nor perform a resolution. The owner
must verify task ownership and live execution arguments, and perform the final
comparison and decision atomically under the native approval lock.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
import json
import inspect
import math
import re
import threading
from typing import Any


class ApprovalBindingError(ValueError):
    """An approval cannot be represented or no longer matches its preview."""


_TASKS_LOCK = threading.RLock()
@dataclass(frozen=True)
class _SessionTask:
    task_id: str
    agent_id: str
    launcher_local: bool


_TASKS: dict[str, _SessionTask] = {}


def _is_safe_native_correlation_id(value: str) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 256
        and all(
            ch.isprintable() and not ch.isspace() and ch not in "/\\"
            for ch in value
        )
    )


def is_external_session(conversation: Any) -> bool:
    if not isinstance(conversation, dict):
        return False
    session_id = str(conversation.get("conversation_id") or conversation.get("conversationId")
                     or conversation.get("sessionId") or conversation.get("id") or "").strip()
    with _TASKS_LOCK:
        if session_id and session_id in _TASKS:
            return True
    metadata = conversation.get("metadata")
    if isinstance(metadata, dict):
        task_id = metadata.get("externalTaskId")
        source = metadata.get("source")
        if (source == "external_agent_task" or "effectivePermissionProfile" in metadata
                or (isinstance(task_id, str) and task_id.casefold().startswith("eat-"))):
            return True
        # These native owners use externalTaskId for their own correlation,
        # not for the external-agent task. The field is not an auth token.
        if session_id and isinstance(source, str) and isinstance(task_id, str) and task_id.strip() == task_id and task_id:
            keys = set(metadata)
            if keys == {"source", "externalTaskId"}:
                if source == "generic_team_workflow" and re.fullmatch(r"gw-[0-9a-f]{48}", task_id):
                    return False
                if source == "external_operator_management" and re.fullmatch(r"[0-9a-f]{64}", task_id):
                    return False
                if source in {"virtual_human_self_wake", "virtual_human_life_steward"}:
                    return False
                if source == "external_team_blueprint" and re.fullmatch(r"[0-9a-f]{64}", task_id):
                    return False
                if source == "financial_team_synthesis" and _is_safe_native_correlation_id(task_id):
                    return False
            revision = metadata.get("runtimeRevision")
            if (source == "self_evolution_candidate_review"
                    and keys == {"source", "externalTaskId", "runtimeRevision"}
                    and isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", revision)):
                return False
    return isinstance(metadata, dict) and (
        metadata.get("source") == "external_agent_task" or "externalTaskId" in metadata
        or "effectivePermissionProfile" in metadata or "runtimeRevision" in metadata
    )


def validate_external_session_submit(*, conversation: Any, session_id: str,
                                     message_source: str, message_metadata: Any) -> None:
    """Bind external-task turns; ordinary workbench turns submit freely."""
    message = message_metadata if isinstance(message_metadata, dict) else {}
    if message_source != "external_agent_task" and message.get("source") != "external_agent_task":
        return
    marked = is_external_session(conversation)
    metadata = conversation.get("metadata") if isinstance(conversation, dict) else None
    if not marked or not isinstance(metadata, dict) or metadata.get("source") != "external_agent_task":
        raise ApprovalBindingError("external session identity unavailable")
    task_id = metadata.get("externalTaskId")
    agent_id = conversation.get("agent_id") or conversation.get("agentId")
    profile = metadata.get("effectivePermissionProfile")
    if (message_source != "external_agent_task" or message.get("source") != "external_agent_task"
            or not isinstance(profile, str) or profile not in {"read_only", "workspace_write", "full_access"}
            or message.get("effectivePermissionProfile") != profile or message.get("taskId") != task_id
            or external_session_task(session_id=session_id, agent_id=agent_id) != task_id):
        raise ApprovalBindingError("external session identity unavailable")


def register_external_session(*, task_id: str, session_id: str, agent_id: str, launcher_local: bool = False) -> None:
    """Register before submit starts; never overwrite a different task identity."""
    task_id, session_id, agent_id = map(_identity, (task_id, session_id, agent_id))
    with _TASKS_LOCK:
        identity = _SessionTask(task_id, agent_id, launcher_local)
        previous = _TASKS.get(session_id)
        if previous is not None and previous != identity:
            raise ApprovalBindingError("external session identity conflict")
        _TASKS[session_id] = identity


def external_session_task(*, session_id: str, agent_id: str) -> str:
    with _TASKS_LOCK:
        entry = _TASKS.get(session_id)
        if entry is None or entry.agent_id != agent_id:
            raise ApprovalBindingError("external session identity unavailable")
        return entry.task_id


def registered_external_task(*, session_id: str, agent_id: str) -> str:
    """Recognize a registered session even when its current turn lacks a source tag."""
    with _TASKS_LOCK:
        entry = _TASKS.get(session_id)
        if entry is None:
            return ""
        if entry.agent_id != agent_id:
            raise ApprovalBindingError("external session agent changed")
        return entry.task_id


def registered_launcher_session(*, session_id: str, agent_id: str) -> bool:
    with _TASKS_LOCK:
        entry = _TASKS.get(session_id)
        return bool(entry and entry.agent_id == agent_id and entry.launcher_local)


def unregister_external_session(*, task_id: str, session_id: str, agent_id: str) -> None:
    with _TASKS_LOCK:
        entry = _TASKS.get(session_id)
        if entry is not None and entry.task_id == task_id and entry.agent_id == agent_id:
            del _TASKS[session_id]


def freeze_arguments(arguments: dict[str, Any]) -> str:
    if type(arguments) is not dict or "_cancel_checker" in arguments:
        raise ApprovalBindingError("external tool arguments are invalid")
    return _encode(arguments)


def freeze_execution_arguments(func: Any, arguments: dict[str, Any]) -> str:
    """Freeze actual tool keyword arguments, including representable defaults."""
    payload = json.loads(freeze_arguments(arguments))
    payload.pop("_internal_delegate", None)
    payload.pop("force", None)
    try:
        signature = inspect.signature(func)
        signature.bind(**payload)
        for name, parameter in signature.parameters.items():
            if parameter.kind is inspect.Parameter.POSITIONAL_ONLY:
                raise ApprovalBindingError("positional-only tool defaults cannot be frozen")
            if (name != "_cancel_checker" and name not in payload
                    and parameter.default is not inspect.Parameter.empty):
                payload[name] = parameter.default
        return _encode(payload)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, ApprovalBindingError):
            raise
        raise ApprovalBindingError("tool call cannot be frozen") from exc


def _json_value(value: Any, ancestors: set[int]) -> None:
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float:
        if math.isfinite(value):
            return
        raise ApprovalBindingError("non-finite approval argument")
    if type(value) not in (dict, list):
        raise ApprovalBindingError("approval arguments must be plain JSON values")
    marker = id(value)
    if marker in ancestors:
        raise ApprovalBindingError("cyclic approval arguments")
    ancestors.add(marker)
    try:
        if type(value) is dict:
            if any(type(key) is not str for key in value):
                raise ApprovalBindingError("approval argument keys must be strings")
            for item in value.values():
                _json_value(item, ancestors)
        else:
            for item in value:
                _json_value(item, ancestors)
    finally:
        ancestors.remove(marker)


def _encode(value: Any) -> str:
    try:
        _json_value(value, set())
        # Preserve mapping order: Python tools receiving nested dicts or **kwargs
        # may observe iteration order, so sorting here can change execution.
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    except (OverflowError, RecursionError, TypeError, ValueError) as exc:
        if isinstance(exc, ApprovalBindingError):
            raise
        raise ApprovalBindingError("approval arguments cannot be frozen") from exc


def _identity(value: Any) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise ApprovalBindingError("approval identity is missing or invalid")
    return value


@dataclass(frozen=True, slots=True)
class ApprovalBinding:
    task_id: str
    session_id: str
    agent_id: str
    request_id: str
    turn_id: str
    call_id: str
    tool_name: str
    decision_fingerprint: str
    config_revision: int
    config_hash: str
    approval: str
    risk: str
    permission_preset: str
    arguments_json: str = field(repr=False)
    execution_arguments_json: str = field(repr=False)

    @property
    def revision(self) -> str:
        # Includes all facts, not merely the Agent's configuration version.
        payload = {name: getattr(self, name) for name in self.__dataclass_fields__}
        return sha256(_encode(payload).encode("ascii")).hexdigest()

    def preview(self) -> dict[str, Any]:
        # Keep arguments as JSON text: JavaScript must not round large integers.
        return {
            "taskId": self.task_id, "sessionId": self.session_id, "agentId": self.agent_id,
            "requestId": self.request_id, "turnId": self.turn_id, "callId": self.call_id,
            "toolName": self.tool_name, "revision": self.revision,
            "approval": self.approval, "risk": self.risk, "permissionPreset": self.permission_preset,
            "decisionFingerprint": self.decision_fingerprint,
            "configRevision": self.config_revision, "configHash": self.config_hash,
            "argumentsJson": self.arguments_json,
            "executionArgumentsJson": self.execution_arguments_json,
        }


def freeze_approval(*, task_id: str, session_id: str, agent_id: str, request_id: str,
                    turn_id: str, call_id: str, tool_name: str, decision_fingerprint: str,
                    config_revision: int, config_hash: str, approval: str, risk: str,
                    permission_preset: str, arguments: dict[str, Any],
                    execution_arguments: dict[str, Any] | None = None) -> ApprovalBinding:
    if type(arguments) is not dict:
        raise ApprovalBindingError("approval arguments must be an object")
    if type(config_revision) is not int or config_revision < 1:
        raise ApprovalBindingError("approval config revision is invalid")
    values = [task_id, session_id, agent_id, request_id, turn_id, call_id, tool_name,
              decision_fingerprint, config_hash, approval, risk, permission_preset]
    values = [_identity(value) for value in values]
    if execution_arguments is None:
        execution_arguments = dict(arguments)
        execution_arguments.pop("_internal_delegate", None)
        execution_arguments.pop("force", None)
    if type(execution_arguments) is not dict:
        raise ApprovalBindingError("execution arguments must be an object")
    return ApprovalBinding(*values[:8], config_revision, *values[8:], _encode(arguments), _encode(execution_arguments))


def validate_approval(*, presented: ApprovalBinding, current: ApprovalBinding,
                      expected_revision: str, status: str, expired: bool) -> None:
    """Compare trusted snapshots; caller must also hold the lock through resolve.

    The revision is an integrity comparison, not a credential. Both snapshots
    must come from trusted server state, never from a client-provided preview.
    """
    if (type(presented) is not ApprovalBinding or type(current) is not ApprovalBinding
            or type(expected_revision) is not str or not re.fullmatch(r"[0-9a-f]{64}", expected_revision)
            or type(expired) is not bool
            or status != "pending" or expired):
        raise ApprovalBindingError("approval changed or is unavailable")
    revision = presented.revision
    if not compare_digest(revision, expected_revision) or not compare_digest(revision, current.revision):
        raise ApprovalBindingError("approval changed or is unavailable")
