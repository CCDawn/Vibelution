"""Bind one existing autonomous checkpoint stream to successive formal runs."""

from ..generic import runtime, store
from . import checkpoints, rounds


def _scope(plan, project, number):
    return {
        "team_id": plan.teamId,
        "project_id": project,
        "round_number": number,
        "plan_hash": plan.planHash,
    }


def workflow_id(plan, project, number):
    from ..research_runtime import autonomous_round

    return autonomous_round.round_id(**_scope(plan, project, number))


def sync(state):
    """Deliver initial/next round once. Never execute domain steps on this path."""
    from ..research_runtime import autonomous_round
    from ..research_runtime.formal_read_runtime import FormalReadRuntimeUnavailable
    from .service import _check

    view = state.view
    plan, project = view.plan, view.runId
    try:
        status = autonomous_round.round_status(plan.teamId, view.workflowRunId)
    except FormalReadRuntimeUnavailable:
        # Session recovery can start before the formal ledger has opened.
        return {}
    if status == "succeeded":
        if f"{len(view.rounds)}:decide" not in state.stageRevisions:
            raise store.Conflict("正式运行缺少决策回执。")
        if view.stage == "done":
            return {"status": "completed"}
        if view.stage != "plan" or len(view.rounds) >= plan.mission.maxRounds:
            raise store.Conflict("正式运行与科研轮次不一致。")
        # Commit identity first, so a restart can redeliver the same command.
        return {"workflowRunId": workflow_id(plan, project, len(view.rounds) + 1)}
    if status in ("", "created"):
        number = len(view.rounds) + 1
        if (
            view.stage != "plan"
            or workflow_id(plan, project, number) != view.workflowRunId
        ):
            raise store.Conflict("缺少原正式运行，请核对运行记录。")
        _check(state)
        if (
            autonomous_round.start_round(**_scope(plan, project, number))
            != view.workflowRunId
        ):
            raise store.Conflict("正式运行编号不匹配。")
    elif status not in ("running", "waiting_human"):
        return {
            "status": "blocked",
            "reason": view.reason or "正式运行已暂停或阻塞，请核对后恢复。",
        }
    return {}


def control(view, *, stop):
    from ..research_runtime import autonomous_round

    team, run = view.plan.teamId, view.workflowRunId
    try:
        status = autonomous_round.round_status(team, run)
        if stop and status not in ("", "cancelled", "succeeded", "failed"):
            autonomous_round.cancel_round(team, run)
        elif not stop and status in ("blocked", "paused"):
            autonomous_round.retry_round(team, run)
        elif not stop and status in ("cancelled", "failed"):
            raise store.Conflict("正式运行已终止。")
    except Exception as exc:
        raise store.Conflict("正式运行未确认操作，请核对状态。") from exc


def _owned(team_id, project_id, round_number, plan_hash, stage, run_id):
    state = checkpoints.read(team_id, project_id)
    view = state.view
    if (
        view.engine != "formal"
        or view.plan.version != 2
        or view.plan.planHash != plan_hash
        or not 1 <= round_number <= view.plan.mission.maxRounds
        or view.workflowRunId != run_id
        or workflow_id(view.plan, project_id, round_number) != run_id
    ):
        raise store.Conflict("正式运行与团队或任务书不匹配。")
    return state, f"{round_number}:{stage}"


def stage_receipt(**scope) -> str:
    state, key = _owned(**scope)
    revision = state.stageRevisions.get(key)
    if not revision or revision > state.view.revision:
        raise store.Conflict("正式阶段尚未产出回执。")
    return checkpoints.stage_digest(scope["team_id"], scope["project_id"], revision)


def advance_stage(**scope) -> str | None:
    """Run one micro-step under the same fence as stop and recovery."""
    from .service import _check, _save

    path = checkpoints.database(scope["team_id"])
    with store.locked(path):
        state, key = _owned(**scope)
        view = state.view
        if key in state.stageRevisions:
            return stage_receipt(**scope)
        if (
            view.status != "running"
            or view.stopping
            or view.stage != scope["stage"]
            or len(view.rounds) + int(view.stage == "plan") != scope["round_number"]
        ):
            raise store.Conflict("科研阶段已变化，未派发。")
        if runtime.stopping():
            return None
        before = state.model_dump_json()
        try:
            _check(state)
            changes = rounds.step(state, path.with_name("science.sqlite3"))
            if changes.get("status") == "failed":
                raise store.Conflict(changes["reason"])
        except Exception as exc:  # noqa: BLE001 - redact provider errors at this boundary.
            # Keep submitted Turn identities across failed actions and retries.
            reason = (
                str(exc)[:200]
                if isinstance(exc, store.WorkflowError)
                else "执行或回执校验未完成。"
            )
            _save(state, reason=reason)
            raise store.Conflict(reason) from None
        finished = changes.get("stage", view.stage) != view.stage
        if finished:
            # Do not publish completion before the graph verifies the last receipt.
            changes.pop("status", None)
            state.stageRevisions[key] = view.revision + 1
        if changes or state.model_dump_json() != before:
            _save(state, **changes)
        return stage_receipt(**scope) if finished else None
