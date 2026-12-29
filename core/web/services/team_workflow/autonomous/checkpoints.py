"""One team-scoped Workflow Ledger stream. GET never initializes a store."""

import json
import time
from contextlib import closing
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.contracts import Plan, RunView
from core.research.workflow.ledger import EventRecord, RunRecord, WorkflowLedgerStore
from core.research.workflow.ledger.repository import WorkflowLedgerRepository
from core.research.workflow.ledger.runtime import open_ledger_connection
from core.web.services.runtime_scene_service import record_runtime_scene_event_quietly

from ..generic import store

WORKFLOW = "autonomous-research"
VERSION = "1"
STAGES = ("plan", "propose", "execute", "review", "decide", "done")
STRUCTURE = sha256_hex([WORKFLOW, VERSION, STAGES])


def structure(version):
    if version == 1:
        return STRUCTURE
    return sha256_hex(
        [WORKFLOW, str(version), (*STAGES[:2], "challenge", "allocate", *STAGES[2:])]
    )


class Checkpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    view: RunView
    options: list[str] = Field(default_factory=list)
    pins: dict[str, str] = Field(default_factory=dict)
    turns: dict[str, dict] = Field(default_factory=dict)
    # None preserves the exact pre-upgrade prompts of in-flight requests.
    recall: list[dict] | None = Field(default=None, max_length=6)
    pivotEnabled: bool = False
    qualityEnabled: bool = False
    proposal: str = ""
    stageRevisions: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def upgrade_stop_intent(cls, data):
        # Early U1 checkpoints kept the stop intent outside the public view.
        if (
            isinstance(data, dict)
            and "cancelling" in data
            and isinstance(data.get("view"), dict)
        ):
            data = dict(data)
            flag = data.pop("cancelling")
            if "stopping" in data["view"] and data["view"]["stopping"] != flag:
                raise ValueError("conflicting stop intent")
            data["view"] = {**data["view"], "stopping": flag}
        return data


def database(team_id: str) -> Path:
    parent = store.root(team_id)
    folder = parent / WORKFLOW
    path = folder / "workflow.sqlite3"
    if (
        folder.is_symlink()
        or path.is_symlink()
        or (folder / "science.sqlite3").is_symlink()
    ):
        raise store.WorkflowError("研究目录无效。")
    return path


def _load(repo, team_id: str, run_id: str):
    row = repo.get_run(run_id)
    if not row or row.team_id != team_id or row.workflow_id != WORKFLOW:
        raise store.NotFound("找不到该团队的研究记录。")
    event = repo.get_event_by_id(f"{run_id}:{row.run_version}")
    if not event or event.run_id != run_id:
        raise store.Conflict("缺少匹配的科研流程版本或检查点。")
    state = Checkpoint.model_validate_json(event.payload_json)
    view = state.view
    if (
        view.runId != run_id
        or view.revision != row.run_version
        or view.plan.teamId != team_id
        or row.structure_hash != structure(view.plan.version)
        or row.workflow_version_id != str(view.plan.version)
        # Verify the original bytes as data before adding defaults to legacy plans.
        or sha256_hex(json.loads(row.input_snapshot_json)) != row.input_snapshot_hash
        or Plan.model_validate_json(row.input_snapshot_json) != view.plan
    ):
        raise store.Conflict("研究记录与已冻结任务书不一致。")
    return state


def read(team_id: str, run_id: str) -> Checkpoint:
    path = database(team_id)
    if not path.is_file():
        raise store.NotFound("找不到科研流程。")
    with closing(open_ledger_connection(str(path), read_only=True)) as db:
        return _load(WorkflowLedgerRepository(db), team_id, run_id)


def stage_digest(team_id: str, run_id: str, revision: int) -> str:
    """Read the immutable event, even if delivery of this action was retried."""
    path = database(team_id)
    with closing(open_ledger_connection(str(path), read_only=True)) as db:
        event = WorkflowLedgerRepository(db).get_event_by_id(f"{run_id}:{revision}")
        if not event or event.run_id != run_id or event.run_version != revision:
            raise store.Conflict("阶段回执缺失。")
        return sha256_hex(json.loads(event.payload_json))


def recent(team_id: str, *, active=False) -> list[RunView]:
    path = database(team_id)
    if not path.is_file():
        return []
    with closing(open_ledger_connection(str(path), read_only=True)) as db:
        repo = WorkflowLedgerRepository(db)
        ids = repo.execute(
            """SELECT run_id FROM workflow_runs WHERE team_id=? AND workflow_id=?
                AND (?=0 OR status='running')
                ORDER BY (status='running') DESC,updated_at_ms DESC,run_id DESC LIMIT 30""",
            (team_id, WORKFLOW, int(active)),
        ).fetchall()
        return [_load(repo, team_id, row[0]).view for row in ids]


def unsettled(team_id: str) -> bool:
    path = database(team_id)
    if not path.is_file():
        return False
    with closing(open_ledger_connection(str(path), read_only=True)) as db:
        return (
            WorkflowLedgerRepository(db)
            .execute(
                "SELECT 1 FROM workflow_runs WHERE team_id=? AND workflow_id=? AND status IN ('running','blocked') LIMIT 1",
                (team_id, WORKFLOW),
            )
            .fetchone()
            is not None
        )


def append(state: Checkpoint, *, new=False):
    view = state.view
    team_id, run_id = view.plan.teamId, view.runId
    path = database(team_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time_ns() // 1_000_000
    status = {"completed": "succeeded", "stopped": "cancelled"}.get(
        view.status, view.status
    )

    def commit(unit):
        repo = unit.repository
        if new:
            repo.insert_run(
                RunRecord(
                    run_id=run_id,
                    team_id=team_id,
                    workflow_id=WORKFLOW,
                    workflow_version_id=str(view.plan.version),
                    thread_id=run_id,
                    project_id=view.projectId,
                    question_id=run_id,
                    status="running",
                    run_version=1,
                    last_event_sequence=1,
                    input_snapshot_json=view.plan.model_dump_json(),
                    input_snapshot_hash=sha256_hex(view.plan.model_dump()),
                    safety_limits_json=view.plan.mission.model_dump_json(),
                    binding_snapshot_set_id=view.plan.planHash,
                    active_node_id=view.stage,
                    parent_run_id=None,
                    forked_from_checkpoint_id=None,
                    completion_kind=None,
                    terminal_reason=None,
                    blocked_problem_json=None,
                    created_at_ms=now,
                    updated_at_ms=now,
                    completed_at_ms=None,
                    structure_hash=structure(view.plan.version),
                )
            )
        else:
            if not repo.bump_run_version(run_id, team_id, view.revision - 1, 1, now):
                raise store.Conflict("研究状态已经变化，请刷新。")
            repo.update_run_status(
                run_id, team_id, status, now, active_node_id=view.stage
            )
        repo.insert_event(
            EventRecord(
                run_id=run_id,
                sequence=view.revision,
                event_id=f"{run_id}:{view.revision}",
                run_version=view.revision,
                event_type="research.checkpoint",
                actor_json='{"kind":"system"}',
                correlation_id=run_id,
                causation_id=None,
                payload_json=state.model_dump_json(),
                occurred_at_ms=now,
            )
        )

    ledger = WorkflowLedgerStore(path, read_pool_capacity=1)
    try:
        ledger.open()
        ledger.submit(commit, force_flush=True)
    finally:
        ledger.close()
    record_runtime_scene_event_quietly(
        "research_loop",
        "workflow",
        "autonomous_research.checkpoint",
        fields={
            "teamId": team_id,
            "runId": run_id,
            "stage": view.stage,
            "revision": view.revision,
            "status": view.status,
            "domain": view.plan.mission.domain,
            "mode": view.plan.mission.mode,
            "trialCount": len(view.trials),
        },
        refresh_package_if_due=False,
    )
    return view
