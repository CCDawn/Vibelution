"""Explicit, read-only links from consumed requests to frozen native flows.

Only the operator repair command writes links. Progress and result bodies stay
in their original native authorities; no execution grant is restored here.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

from pydantic import BaseModel, ConfigDict, Field

from core.web.services.external_management.flow_contracts import FlowStart
from core.web.services.external_management.store import digest


class FlowObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schemaVersion: int = Field(ge=1, le=1)
    subjectId: str = Field(pattern=r"^ops-[a-f0-9]{32}$")
    runId: str = Field(pattern=r"^run-[a-f0-9]{40}$")
    teamId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$")
    flowId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    expectedRevision: int = Field(ge=1)
    sourceSessionId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,159}$")
    sourceEventId: str = Field(min_length=1, max_length=160)
    attemptsFingerprint: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def parameter_fingerprint(parameters):
    return hashlib.sha256(json.dumps(parameters, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def authorize_read(project_root, credential_path, scope):
    """Recheck the current subject at the native owner; never enroll or upgrade."""
    from core.external_agent.backend_client import _read_json
    from core.web.services.external_management.service import build_default_service
    from .dispatch import DispatchError

    root = Path(project_root).resolve()
    state = _read_json(credential_path)
    if (not isinstance(state, dict) or not isinstance(state.get("projectRoot"), str)
            or Path(state["projectRoot"]).resolve() != root):
        raise DispatchError("原始项目授权不可核验。", code="SUBJECT_DENIED")
    saved = state.get("management") or {}
    if saved.get("revoked"):
        raise DispatchError("项目授权已撤销。", code="SUBJECT_REVOKED")
    try:
        grant = build_default_service(root)._authorize(saved.get("subjectId", ""),
            saved.get("capability", ""), scope, saved.get("binding"))
    except Exception as error:
        raise DispatchError("当前授权不允许读取该历史记录。",
                            code=getattr(error, "code", "SUBJECT_DENIED")) from None
    return digest([saved, grant])


def read_flow_observation(project_root, request_id, association, *, verify, metadata_only=True):
    """Read existing native facts after the caller pins its registry and link."""
    from config.public_config import CONFIG_PATH
    from core.web.services.external_management.contracts import FlowResultQuery
    from core.web.services.external_management.flow_result import _read
    from core.web.services.external_management.state_snapshot import ExistingStateSnapshot

    proof = FlowObservation.model_validate(association["flowObservation"])
    root = Path(project_root).resolve()
    state = ExistingStateSnapshot(root, SimpleNamespace(CONFIG_PATH=CONFIG_PATH), pin_workspace=True)
    run_path = state.path("teams", proof.teamId, "generic-workflows", "runs", proof.runId + ".json")
    from .migration_io import check_path
    check_path(run_path)
    raw = state.read_json(run_path, strict=True, max_bytes=2 * 1024 * 1024)
    parameters = FlowStart(team_id=proof.teamId, flow_id=proof.flowId,
                           expectedRevision=proof.expectedRevision, values=raw["values"]).model_dump()
    if parameter_fingerprint(parameters) != association["fingerprint"]:
        raise ValueError("recovery_parameters_changed")
    key = digest([proof.subjectId, "flow_start", request_id])
    record = {"action": "flow_start", "requestId": request_id, "parameters": parameters,
              "fingerprint": digest(parameters), "binding": {},
              "marker": {"subjectType": "operator", "subjectId": proof.subjectId,
                         "requestKey": key, "requestFingerprint": digest(parameters)}}
    query = FlowResultQuery(team_id=parameters["team_id"], flow_id=parameters["flow_id"], run_id=proof.runId)
    verify()
    return _read(SimpleNamespace(project_root=root), None,
                 {"subject_id": proof.subjectId, "binding": {}}, request_id, query,
                 observation=(state, record, verify, proof.attemptsFingerprint), metadata_only=metadata_only)


async def observe(adapter, project_id, request_id, *, metadata_only=True):
    """No SDK call, subject enrollment, workflow admission, or model request."""
    import anyio
    from .dispatch import DispatchError

    key = adapter._key(project_id, "flow_start", request_id)
    path = adapter._root / (key + ".json")
    record = adapter._read(path)
    if "flowObservation" not in record:
        return None
    if adapter._read_binding is None or record.get("reference") != {
            "projectId": project_id, "action": "flow_start", "requestId": request_id}:
        raise DispatchError("Historical source cannot be checked.", code="MANAGEMENT_STATE_INVALID")
    binding = adapter._read_binding(project_id)
    if adapter._read_authorization is None:
        raise DispatchError("Historical read authorization is unavailable.", code="SUBJECT_DENIED")
    scope = "teams:read" if metadata_only else "teams:results:read"
    authorization = await anyio.to_thread.run_sync(lambda: adapter._read_authorization(project_id, scope))

    def verify():
        adapter._check_cleanup_fence(key)
        if (adapter._read_binding(project_id) != binding or adapter._read(path) != record
                or adapter._read_authorization(project_id, scope) != authorization):
            raise ValueError("recovery_source_changed")

    try:
        return await anyio.to_thread.run_sync(lambda: read_flow_observation(
            binding[1], request_id, record, verify=verify, metadata_only=metadata_only), abandon_on_cancel=True)
    except Exception:
        raise DispatchError("原始运行证据暂不可核验，保留原编号且不重试派单。",
                            code="FLOW_OBSERVATION_UNAVAILABLE") from None
