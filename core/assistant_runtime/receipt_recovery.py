"""Explicit, read-only links from consumed requests to frozen native flows.

Only the operator repair command writes links. Progress and result bodies stay
in their original native authorities; no execution grant is restored here.
"""
from __future__ import annotations

import hashlib
import json
import tomllib
from contextlib import contextmanager
from dataclasses import replace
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


@contextmanager
def _source_read_context(project_root):
    """Keep the dedicated host's own data override out of source reads."""
    from core.infrastructure.native_runtime import assistant_native_root, is_launcher_assistant_process
    if not is_launcher_assistant_process():
        yield None
        return

    from config.paths import _resolve_operator_path, default_data_home
    from config.public_config import CONFIG_PATH
    from core.infrastructure import developer_sandbox
    from .history_preview import _project_source_paths
    from .migration_io import check_path, read_stable_file, verify_snapshot

    root = Path(project_root).resolve()
    if developer_sandbox._project_root(root) != root:
        raise ValueError("Source project root is ambiguous")
    from core.infrastructure.server_workbench import server_workbench
    server = server_workbench(root)
    config_path = server.config if server else Path(CONFIG_PATH)
    config = read_stable_file(config_path, 16 * 1024 * 1024)
    own = (assistant_native_root() / "data").resolve()
    public = tomllib.loads(config.raw.decode("utf-8"))
    storage = public.get("storage", {})
    if not isinstance(storage, dict) or not isinstance(storage.get("data_home", ""), str):
        raise ValueError("Source storage configuration is invalid")
    raw = storage.get("data_home", "").strip()
    configured = _resolve_operator_path(raw, base_dir=config.path.parent) if raw else None
    legacy_home = configured or default_data_home().resolve()

    def selected():
        if server:
            from vibelution_storage import resolve_project_storage_paths
            paths = resolve_project_storage_paths(root, projects_home=server.home / "projects")
            data = (server.home / "state/data").resolve()
        else:
            paths = _project_source_paths(root, config.path, legacy_home=legacy_home)
            data = (configured or paths.data).resolve()
        if data == own or data.is_relative_to(own) or own.is_relative_to(data):
            raise ValueError("Source and assistant storage overlap")
        check_path(data / "workspace", missing_ok=True)
        return replace(paths, data=data)

    paths = selected()
    developer_mode = public.get("launcher", {}).get("developer_mode", {}).get("enabled", False)

    def resolve_storage(target):
        verify_snapshot(config)
        if Path(target).resolve() != root or selected() != paths:
            raise ValueError("Source storage route changed")
        if developer_mode and developer_sandbox._formal_runtime_root(root) != paths.runtime:
            raise ValueError("Source sandbox runtime is ambiguous")
        return paths

    resolve_storage(root)
    # This existing ContextVar is a per-read cache, not an authorization grant.
    # Native grant checks and source/config fences remain independent.
    with developer_sandbox.snapshot_formal_workspace_paths():
        developer_sandbox._FORMAL_WORKSPACE_SNAPSHOT.get()[root] = paths.data / "workspace"

        def bound_storage(target):
            result = resolve_storage(target)
            if developer_mode:
                check_path(developer_sandbox._active_state_path(root), missing_ok=True)
            lexical = developer_sandbox.existing_sandboxed_workspace_path(root, public_config=public)
            check_path(lexical, missing_ok=True)
            workspace = lexical.resolve()
            if workspace == own or workspace.is_relative_to(own) or own.is_relative_to(workspace):
                raise ValueError("Source and assistant workspace overlap")
            return result

        bound_storage(root)
        yield bound_storage
        bound_storage(root)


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
        with _source_read_context(root) as resolver:
            service = (build_default_service(root, storage_resolver=resolver) if resolver is not None
                       else build_default_service(root))
            grant = service._authorize(saved.get("subjectId", ""),
                saved.get("capability", ""), scope, saved.get("binding"))
    except Exception as error:
        raise DispatchError("当前授权不允许读取该历史记录。",
                            code=getattr(error, "code", "SUBJECT_DENIED")) from None
    return digest([saved, grant])


def read_flow_observation(project_root, request_id, association, *, verify, metadata_only=True):
    """Read existing native facts after the caller pins its registry and link."""
    with _source_read_context(project_root):
        return _read_flow_observation(project_root, request_id, association,
                                      verify=verify, metadata_only=metadata_only)


def _read_flow_observation(project_root, request_id, association, *, verify, metadata_only):
    from config.public_config import CONFIG_PATH
    from core.web.services.external_management.contracts import FlowResultQuery
    from core.web.services.external_management.flow_result import _read
    from core.web.services.external_management.state_snapshot import ExistingStateSnapshot

    from core.infrastructure.server_workbench import server_workbench
    proof = FlowObservation.model_validate(association["flowObservation"])
    root = Path(project_root).resolve()
    server = server_workbench(root)
    source = SimpleNamespace(CONFIG_PATH=server.config if server else CONFIG_PATH)
    state = ExistingStateSnapshot(root, source, pin_workspace=True)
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
