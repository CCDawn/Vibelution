"""Read the bounded, non-authoritative active index of registered projects."""
from datetime import datetime, timezone
from typing import Literal

import anyio
from pydantic import BaseModel, ConfigDict, Field

from core.web.services.external_management.contracts import ActiveTasksResponse
from .project_run_activity import KINDS, RunFeed, read_run_feed
from .task_card_metadata import project_display_name


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Project(_Strict):
    projectId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
    projectName: str = Field(default="", max_length=160)
    state: Literal["ready", "unavailable", "not_authorized"]
    index: ActiveTasksResponse | None = None
    runs: list[RunFeed] | None = None


class _Owner(_Strict):
    agentId: str
    directSessionId: str


class ProjectIndexPage(_Strict):
    assistant: _Owner
    projects: list[_Project] = Field(max_length=12)
    totalProjects: int
    offset: int
    observedAt: str


async def read_project_index(dispatch, identity, offset=0):
    """Never enroll a project, replay work or fall back to local session files."""
    ids = dispatch.project_ids()
    selected = ids[offset:offset + 12]
    rows = [_Project(projectId=key, state="unavailable") for key in selected]
    gate = anyio.Semaphore(4)
    bindings = []
    supports_runs = callable(getattr(dispatch.management, "runtime", None))

    def authorize(key, scope):
        binding = dispatch._project_read_binding(key)
        grant = dispatch._authorize_receipt_observation(key, scope)
        return binding, grant

    async def read(i, key, slot=None):
        row = rows[i]
        target = row if slot is None else row.runs[slot]
        scope = "tasks:read" if slot is None else "operations:read"
        async with gate:
            try:
                with anyio.move_on_after(1.2 if slot is None else 1.8):
                    before = await anyio.to_thread.run_sync(authorize, key, scope, abandon_on_cancel=True)
                    if slot is None:
                        raw = await dispatch.management.active_tasks(key, offset=0, limit=6)
                        if raw.get("projectId") != key or raw.get("offset") != 0:
                            return
                        data = ActiveTasksResponse.model_validate({k: v for k, v in raw.items() if k != "projectId"})
                    else:
                        feed = await read_run_feed(dispatch.management, key, target.kind)
                    if await anyio.to_thread.run_sync(authorize, key, scope, abandon_on_cancel=True) != before:
                        return
                    bindings.append((key, before[0]))
                    if slot is None:
                        row.projectName = project_display_name(before[0])
                        row.index, row.state = data, "ready"
                    else:
                        row.runs[slot] = feed
            except Exception as exc:
                # Fail independently. Never copy backend errors or credentials.
                if getattr(exc, "code", "") in {"SUBJECT_DENIED", "SUBJECT_REVOKED", "SCOPE_REQUIRED",
                                                "SCOPE_DENIED", "MANAGEMENT_SCOPE_DENIED"}:
                    target.state = "not_authorized"

    with anyio.move_on_after(4):
        async with anyio.create_task_group() as group:
            for i, key in enumerate(selected):
                group.start_soon(read, i, key)
            if supports_runs:
                for i, key in enumerate(selected):
                    rows[i].runs = [RunFeed(kind=k) for k in KINDS]
                    for slot in range(len(KINDS)):
                        group.start_soon(read, i, key, slot)
    if ids != dispatch.project_ids() or any(dispatch._project_read_binding(k) != b for k, b in bindings):
        raise ValueError("project_index_changed")
    return ProjectIndexPage(assistant=_Owner(agentId=identity["agentId"], directSessionId=identity["directSessionId"]),
                            projects=rows, totalProjects=len(ids), offset=offset,
                            observedAt=datetime.now(timezone.utc).isoformat())


class _Role(_Strict):
    role: int = Field(ge=1, le=20)
    status: Literal["running", "waiting", "completed", "failed", "stopped", "queued", "unknown"]
    sessionId: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")


class TeamSnapshot(_Strict):
    assistant: _Owner
    projectId: str
    requestId: str
    runId: str
    generatedAt: str
    status: Literal["running", "waiting", "completed", "failed", "stopped"]
    attemptCount: int = Field(ge=0)
    attemptsTruncated: bool
    roles: list[_Role] = Field(max_length=20)


async def read_team_snapshot(dispatch, identity, project_id, request_id, run_id):
    """Explicit preview only. Never read native sessions or unregistered runs."""
    from .team_patrol import TeamPatrolObserver, _ID, _REQUEST

    if not (_ID.fullmatch(project_id) and _REQUEST.fullmatch(request_id) and _ID.fullmatch(run_id)):
        raise ValueError("invalid_reference")
    observer = TeamPatrolObserver(dispatch)
    row = dict(projectId=project_id, action="team_run", requestId=request_id)

    def binding():
        before = observer._binding(project_id)
        references, _ = observer._requests(project_id, "team_run")
        if row not in references:
            raise ValueError("unknown_reference")
        return before

    with anyio.fail_after(4):
        before = await anyio.to_thread.run_sync(binding, abandon_on_cancel=True)
        receipt = await observer._read_receipt(row)
        if (receipt.get("verified") is not True or receipt.get("status") != "completed"
                or before != await anyio.to_thread.run_sync(binding, abandon_on_cancel=True)):
            raise ValueError("unknown_receipt")

    run = receipt["teamRun"]
    attempts = run["attempts"]
    total = run["attemptCount"]
    if (run["runId"] != run_id or type(total) is not int or not isinstance(attempts, list)
            or len(attempts) != min(total, 20) or run["attemptsTruncated"] is not (total > len(attempts))):
        raise ValueError("invalid_attempts")
    latest = {}
    for item in attempts:
        key = item.get("agentId") or item["nodeId"]
        if not _ID.fullmatch(key):
            raise ValueError("invalid_role")
        state = item.get("status")
        if state not in {"running", "waiting", "completed", "failed", "stopped", "queued"}:
            state = "unknown"
        session = item.get("sessionId") if state == "waiting" and run["status"] == "waiting" else None
        latest[key] = _Role(role=list(latest).index(key) + 1 if key in latest else len(latest) + 1,
                            status=state, sessionId=session or None)
    return TeamSnapshot(assistant=_Owner(agentId=identity["agentId"], directSessionId=identity["directSessionId"]),
                        projectId=project_id, requestId=request_id, runId=run_id, status=run["status"],
                        generatedAt=datetime.now(timezone.utc).isoformat(), attemptCount=total,
                        attemptsTruncated=run["attemptsTruncated"], roles=list(latest.values()))
