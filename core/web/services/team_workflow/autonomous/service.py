"""Opt-in, bounded research runs. The existing Team lifecycle wakes one step at a time."""

from datetime import UTC, datetime

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy import benchmarks
from core.research.autonomy.contracts import Mission, RunView
from core.web.services.team import team_admission

from ..generic import native, runtime, store
from . import advice, checkpoints, formal, formation, ledger, rounds
from .checkpoints import Checkpoint


def _plan(team_id, mission, *, quality_enabled=True):
    try:
        plan = formation.plan(store.team(team_id), mission)
    except ValueError as exc:
        raise store.WorkflowError(str(exc)) from exc
    for member in plan.members + plan.pool:
        native.validate_owner(team_id, member.agentId)
    pins = advice.pins(plan)
    # Each route already pins its model. Derived comparisons must not hide earlier observations.
    derived = {m.agentId + "-model" for m in plan.members + plan.pool}
    original = {k: v for k, v in pins.items() if k not in derived}
    if not quality_enabled:
        pins = original
    identity = sha256_hex(
        [
            plan.planHash,
            original,
            checkpoints.structure(plan.version),
            benchmarks.protocol_digest(mission.domain),
            benchmarks.candidates(mission.domain),
        ]
    )
    return plan.model_copy(update={"planHash": identity}), pins


def preview(team_id: str, mission: Mission):
    return _plan(team_id, mission)[0]


def start(team_id: str, mission: Mission, plan_hash: str, request_id: str):
    runtime.ensure_admission()
    run_id = "ar-" + sha256_hex([team_id, request_id])[:40]
    path = checkpoints.database(team_id)
    with store.locked(path):
        try:
            old = checkpoints.read(team_id, run_id).view
        except store.NotFound:
            pass
        else:
            if old.plan.mission != mission or old.plan.planHash != plan_hash:
                raise store.Conflict("请求编号已用于其他计划。")
            return old
        if checkpoints.unsettled(team_id):
            raise store.Conflict("团队已有自主实验在执行。")
        plan, pins = _plan(team_id, mission)
        if plan.planHash != plan_hash:
            raise store.Conflict("成员或计划已变化，请重新预览。")
        view = RunView(
            runId=run_id,
            engine="formal" if plan.version == 2 else "legacy",
            workflowRunId=formal.workflow_id(plan, run_id, 1)
            if plan.version == 2
            else "",
            plan=plan,
            status="running",
            stage="plan",
            modelLimit=mission.maxRounds * 6 if plan.version == 2 else 0,
            revision=1,
            createdAt=datetime.now(UTC).isoformat(),
        )
        with team_admission.workflow_commit_admission(team_id):
            fresh = formation.plan(store.team(team_id), mission)
            if fresh.members != plan.members or fresh.pool != plan.pool:
                raise store.Conflict("团队分工已变化。")
            recall = None
            if plan.version == 2:
                recall = rounds.summaries(
                    previous
                    for previous in reversed(checkpoints.recent(team_id))
                    if previous.status == "completed" and previous.plan == plan
                )
            checkpoints.append(
                Checkpoint(
                    view=view,
                    pins=pins,
                    recall=recall,
                    pivotEnabled=plan.version == 2,
                    qualityEnabled=plan.version == 2,
                ),
                new=True,
            )
    runtime.wake()
    return view


def _save(state, **updates):
    if state.view.plan.version == 2:
        updates["modelCalls"] = sum(bool(a["turnId"]) for a in state.turns.values())
    state.view = state.view.model_copy(
        update={**updates, "revision": state.view.revision + 1}
    )
    return checkpoints.append(state)


def _check(state):
    plan = state.view.plan
    current, pins = _plan(
        plan.teamId, plan.mission, quality_enabled=state.qualityEnabled
    )
    if current != plan or pins != state.pins:
        raise store.Conflict("成员或执行配置已变化，已停止派发。")


def command(team_id: str, run_id: str, revision: int, *, stop: bool):
    path = checkpoints.database(team_id)
    with store.locked(path):
        state = checkpoints.read(team_id, run_id)
        view = state.view
        if view.revision != revision:
            raise store.Conflict("状态已更新，请刷新后操作。")
        if stop:
            if view.status not in {"running", "blocked"}:
                raise store.Conflict("该实验已经结束。")
            # Persist the stop intent before contacting any external model owner.
            if (state.turns or view.engine == "formal") and not view.stopping:
                view = _save(
                    state,
                    status="blocked",
                    stopping=True,
                    reason="正在确认原生会话是否已停止。",
                )
            if view.engine == "formal":
                formal.control(view, stop=True)
            if not advice.cancel(state):
                return _save(
                    state,
                    status="blocked",
                    stopping=True,
                    reason="已请求停止，请等待模型结束后再次确认停止。",
                )
            if view.stage != "done" and (view.roundId or view.stage == "execute"):
                ledger.close(path.with_name("science.sqlite3"), view)
            return _save(
                state, status="stopped", stopping=False, reason="已停止，保留已有结果。"
            )
        runtime.ensure_admission()
        if (
            view.stopping
            or view.status != "blocked"
            or checkpoints.recent(team_id, active=True)
        ):
            raise store.Conflict("当前状态不允许恢复。")
        _check(state)
        with team_admission.workflow_commit_admission(team_id):
            if view.engine == "formal":
                formal.control(view, stop=False)
            result = _save(state, status="running", reason="")
    runtime.wake()
    return result


def _step(state, db):
    view = state.view
    if view.plan.version == 2:
        return rounds.step(state, db)
    mission = view.plan.mission
    use_model = mission.mode == "native"
    if view.stage == "plan":
        return {"stage": "propose"}
    if view.stage == "propose":
        if use_model:
            reply = advice.ask(state, "proposer")
            if reply is None:
                return {}
            state.options, state.proposal = reply["options"], reply["reason"]
        else:
            state.options = benchmarks.candidates(mission.domain)[: mission.maxTrials]
        return {"stage": "execute"}
    if view.stage == "execute":
        if not view.experimentId:
            project, rnd, experiment = ledger.begin(db, view)
            return {"projectId": project, "roundId": rnd, "experimentId": experiment}
        trial = benchmarks.evaluate(mission.domain, state.options[len(view.trials)])
        trials = [*view.trials, trial]
        return {
            "trials": trials,
            "stage": "review" if len(trials) == len(state.options) else "execute",
        }
    if view.stage == "review":
        decision, review = benchmarks.review(mission.domain, view.trials)
        if use_model:
            reply = advice.ask(state, "reviewer")
            if reply is None:
                return {}
            if reply["vote"] == "reject":
                decision = "reject"
            review += " 评审意见 · " + reply["reason"]
        return {"review": review, "decision": decision, "stage": "decide"}
    if view.stage != "decide":
        raise store.Conflict("未知研究阶段。")
    if use_model:
        reply = advice.ask(state, "lead")
        if reply is None:
            return {}
        votes = (view.decision, reply["vote"])
        choice = min(votes, key=("reject", "retain", "promote").index)
        reason = reply["reason"]
    else:
        choice = view.decision
        reason = {
            "promote": "下一步用独立样本复验，暂不替换基线。",
            "retain": "沿用基线，下一轮调整候选。",
            "reject": "保留原基线，先核对反例与回执。",
        }[choice]
    resolved = view.model_copy(update={"decision": choice, "reason": reason})
    if ledger.record(db, resolved) != (view.projectId, view.roundId, view.experimentId):
        raise store.Conflict("科研账本回执不匹配。")
    return {
        "decision": choice,
        "reason": reason,
        "stage": "done",
        "status": "completed",
    }


def reconcile(team_id: str) -> None:
    """Never invoked from reads. One checkpoint, not a model polling loop."""
    path = checkpoints.database(team_id)
    if not path.is_file():
        return
    for view in checkpoints.recent(team_id, active=True):
        with store.locked(path):
            state = checkpoints.read(team_id, view.runId)
            if (
                state.view.status != "running"
                or state.view.revision != view.revision
                or runtime.stopping()
            ):
                return
            before = state.model_dump_json()
            try:
                if view.engine == "formal":
                    # Only deliver round boundaries. Stages belong to the graph worker.
                    changes = formal.sync(state)
                else:
                    _check(state)
                    changes = _step(state, path.with_name("science.sqlite3"))
            except store.WorkflowError as exc:
                changes = {"status": "blocked", "reason": str(exc)[:200]}
            except Exception as exc:  # noqa: BLE001 - isolate one run and redact provider errors.
                changes = {
                    "status": "blocked",
                    "reason": f"执行或回执校验未完成（{type(exc).__name__}），请核对后恢复。",
                }
            if changes or state.model_dump_json() != before:
                _save(state, **changes)
