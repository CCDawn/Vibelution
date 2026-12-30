"""Small read-only excerpts from the authorized native run inventories."""
from typing import Literal

import anyio
from pydantic import BaseModel, ConfigDict, Field

from core.web.services.external_management.research_contracts import ResearchReadResponse
from core.web.services.external_management.runtime_contracts import RuntimeOperationsResponse

KINDS = ("team_run", "research_run")


class RunActivity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    runId: str
    teamId: str
    flowId: str
    status: Literal["created", "running", "waiting", "waiting_human", "blocked", "paused", "reconciliation_required"]
    progressFingerprint: str | None = None
    nodeId: str = ""
    attempt: int | None = None
    pending: int | None = None


class RunFeed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["team_run", "research_run"]
    state: Literal["ready", "partial", "unavailable", "not_authorized"] = "unavailable"
    total: int = 0
    items: list[RunActivity] = Field(default_factory=list, max_length=3)


def _payload(raw, project):
    if raw.get("projectId") != project:
        raise ValueError("project_changed")
    return {k: v for k, v in raw.items() if k != "projectId"}


async def _node(management, project, op, item):
    # A missing, slow or superseded detail read must not hide the inventory.
    try:
        with anyio.move_on_after(0.45):
            raw = await management.research(project, team_id=op.teamId, flow_id=op.flowId,
                                            run_id=op.resourceId, expected_revision=op.revision)
            detail = ResearchReadResponse.model_validate(_payload(raw, project))
            ref = detail.operation
            if (ref.teamId, ref.flowId, ref.resourceId, ref.revision, ref.status) != (
                    op.teamId, op.flowId, op.resourceId, op.revision, op.status):
                return
            item.pending = detail.humanTaskTotal
            for node in detail.nodes:
                if node.status in {"starting", "dispatching", "running", "waiting_human", "blocked"}:
                    item.nodeId, item.attempt = node.nodeId, node.attempt
                    break
    except Exception:
        return


async def read_run_feed(management, project, kind):
    raw = await management.runtime(project, "list", kind=kind, state="active", offset=0, limit=3)
    page = RuntimeOperationsResponse.model_validate(_payload(raw, project))
    feed = RunFeed(kind=kind)
    if (page.offset or len(page.coverage) != 1 or page.coverage[0].source != kind
            or page.coverage[0].state == "unavailable"):
        return feed
    feed.total = page.total
    feed.state = "ready" if page.complete and page.nextOffset is None else "partial"
    for op in page.operations:
        if (op.kind != kind or not op.teamId or op.sessionId
                or kind == "team_run" and op.status not in {"running", "waiting"}
                or kind == "research_run" and (not op.flowId or op.status == "waiting")):
            return RunFeed(kind=kind)
        feed.items.append(RunActivity(runId=op.resourceId, teamId=op.teamId, flowId=op.flowId, status=op.status,
                                      progressFingerprint=op.progressFingerprint))
    if kind == "research_run":
        async with anyio.create_task_group() as group:
            for op, item in zip(page.operations, feed.items):
                if op.revision:
                    group.start_soon(_node, management, project, op, item)
    return feed
