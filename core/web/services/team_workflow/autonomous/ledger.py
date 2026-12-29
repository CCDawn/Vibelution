"""Replay a U1 run into the R1 ledger supplied by the caller."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.contracts import Plan, RunView
from core.web.services.research_ledger_service import Actor, ResearchLedgerService, Role

_ACTOR_ROLES = {
    "lead": Role.RESEARCH_LEAD,
    "proposer": Role.RESEARCH_MENTOR,
    "executor": Role.EXECUTOR,
    "reviewer": Role.INDEPENDENT_REVIEWER,
}
_DECISIONS = {
    "promote": ("passed", "accepted"),
    "retain": ("passed", "rejected"),
    "reject": ("rejected", "rejected"),
}
_LOCAL_EXECUTION = "确定性策略自动运行"
_LOCAL_REVIEW = "规则复算"


def _command(
    run: RunView, operation: str, actor: Actor, revision: int
) -> dict[str, Any]:
    # R1 allocates the aggregate IDs once and returns the original receipt on replay.
    number = sha256_hex({"runId": run.runId})
    return {
        "team_id": run.plan.teamId,
        "actor": actor,
        "idempotency_key": f"u1:v1:{number}:{operation}",
        "expected_revision": revision,
    }


def _actors(run: RunView) -> dict[Role, Actor]:
    # A frozen Pydantic model can still contain a mutable members list.
    plan = Plan.model_validate(run.plan.model_dump())
    return {
        _ACTOR_ROLES[member.role]: Actor(member.agentId, _ACTOR_ROLES[member.role])
        for member in plan.members
    }


def _begin(
    ledger: ResearchLedgerService, run: RunView, actors: dict[Role, Actor]
) -> tuple[str, str, str]:
    lead = actors[Role.RESEARCH_LEAD]
    proposer = actors[Role.RESEARCH_MENTOR]
    executor = actors[Role.EXECUTOR]
    mission = run.plan.mission
    number = sha256_hex({"runId": run.runId})[:12]
    prefix = f"U1 {number}"
    if mission.mode == "local":
        prefix += f" · {_LOCAL_EXECUTION}"
    project_id = ledger.create_project(
        **_command(run, "create-project", lead, 0),
        title=f"{prefix} · {mission.goal}"[:300],
        research_direction=mission.goal,
    )["aggregateId"]
    round_id = ledger.create_round(
        **_command(run, "create-round", lead, 0),
        project_id=project_id,
        title=f"{prefix} · 轮次 1",
        objective=mission.goal,
    )["aggregateId"]
    ledger.approve_round(**_command(run, "approve-round", lead, 1), round_id=round_id)

    spec = {
        "runId": run.runId,
        "planHash": run.plan.planHash,
        "mission": mission.model_dump(mode="json"),
    }
    if mission.mode == "local":
        spec.update(executionMethod=_LOCAL_EXECUTION, reviewMethod=_LOCAL_REVIEW)
    experiment_id = ledger.propose_experiment(
        **_command(run, "propose-experiment", proposer, 0),
        round_id=round_id,
        title=f"{prefix} · 实验 1",
        spec=spec,
    )["aggregateId"]
    ledger.approve_experiment(
        **_command(run, "approve-experiment", lead, 1), experiment_id=experiment_id
    )
    ledger.start_round(**_command(run, "start-round", executor, 2), round_id=round_id)
    ledger.start_experiment(
        **_command(run, "start-experiment", executor, 2), experiment_id=experiment_id
    )
    return project_id, round_id, experiment_id


def begin(db: Path, run: RunView) -> tuple[str, str, str]:
    """Create, approve and start the planned experiment at the execute stage."""
    if run.stage != "execute":
        raise ValueError("科研账本仅在 execute 阶段开始实验")
    actors = _actors(run)
    return _begin(ResearchLedgerService(db), run, actors)


def record(db: Path, run: RunView) -> tuple[str, str, str]:
    """Replay the start, then persist independent review and the final decision."""
    if run.stage != "decide" or not run.trials or not run.review.strip():
        raise ValueError("科研账本要求决定阶段且已有试验观测与独立复核")
    if run.decision not in _DECISIONS:
        raise ValueError("科研账本决定必须是 promote、retain 或 reject")

    actors = _actors(run)
    lead = actors[Role.RESEARCH_LEAD]
    executor = actors[Role.EXECUTOR]
    reviewer = actors[Role.INDEPENDENT_REVIEWER]
    ledger = ResearchLedgerService(db)
    project_id, round_id, experiment_id = _begin(ledger, run, actors)
    review_verdict, decision = _DECISIONS[run.decision]
    references = "\n".join(
        f"{trial.candidate} · {trial.evidence.scope} · {trial.evidence.digest}"
        for trial in run.trials
    )
    summary = f"U1 决定：{run.decision}\n试验观测：\n{references}\n"
    if run.plan.mission.mode == "local":
        summary = f"复核方式：{_LOCAL_REVIEW}（{_LOCAL_EXECUTION}）\n{summary}"
    # R1 review summaries are limited to 4,000 characters. Preserve provenance first.
    summary = (summary + run.review)[:4000]
    ledger.submit_experiment_for_review(
        **_command(run, "submit-experiment", executor, 3), experiment_id=experiment_id
    )
    ledger.review_experiment(
        **_command(run, "review-experiment", reviewer, 4),
        experiment_id=experiment_id,
        verdict=review_verdict,
        summary=summary,
    )
    ledger.decide_experiment(
        **_command(run, "decide-experiment", lead, 5),
        experiment_id=experiment_id,
        decision=decision,
    )
    ledger.submit_round_for_review(
        **_command(run, "submit-round", executor, 3), round_id=round_id
    )
    ledger.complete_round(**_command(run, "complete-round", lead, 4), round_id=round_id)
    return project_id, round_id, experiment_id


def close(db: Path, run: RunView) -> None:
    """Close the parent round without claiming a completed review or a decision."""
    from ..generic.store import Conflict

    ledger = ResearchLedgerService(db)
    snapshot = ledger.get_round(team_id=run.plan.teamId, round_id=run.roundId)
    if snapshot["projectId"] != run.projectId or snapshot["status"] == "completed":
        raise Conflict("科研账本已变化，请先恢复并对账。")
    if snapshot["status"] != "closed":
        lead = _actors(run)[Role.RESEARCH_LEAD]
        ledger.close_round(
            **_command(run, "close-round", lead, snapshot["revision"]),
            round_id=run.roundId,
        )
