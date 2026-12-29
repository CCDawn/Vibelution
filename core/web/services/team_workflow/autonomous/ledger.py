"""Replay autonomous research rounds into the caller's R1 ledger."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.contracts import Plan, RoundView, RunView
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
    key = f"u1:v1:{number}"
    if run.plan.version == 2:
        key = f"u2:v2:{number}"
        if operation != "create-project":
            key += f":round:{run.rounds[-1].number}"
    return {
        "team_id": run.plan.teamId,
        "actor": actor,
        "idempotency_key": f"{key}:{operation}",
        "expected_revision": revision,
    }


def _current_round(run: RunView) -> RoundView | None:
    if run.plan.version == 1:
        return None
    if not run.rounds:
        raise ValueError("科研账本缺少当前轮次")
    return run.rounds[-1]


def _actors(run: RunView, current: RoundView | None = None) -> dict[Role, Actor]:
    # A frozen Pydantic model can still contain a mutable members list.
    plan = Plan.model_validate(run.plan.model_dump())
    actors = {
        _ACTOR_ROLES[member.role]: Actor(member.agentId, _ACTOR_ROLES[member.role])
        for member in plan.members
    }
    if current is not None:
        proposer_ids = {
            member.agentId
            for member in [*plan.members, *plan.pool]
            if member.role == "proposer"
        }
        proposer = next(
            (
                proposal
                for option in current.options
                for proposal in current.proposals
                if option and proposal.candidate == option
            ),
            None,
        )
        if proposer is None or proposer.agentId not in proposer_ids:
            raise ValueError("科研账本缺少已分配候选对应的提案人")
        actors[Role.RESEARCH_MENTOR] = Actor(proposer.agentId, Role.RESEARCH_MENTOR)
    return actors


def _begin(
    ledger: ResearchLedgerService, run: RunView, actors: dict[Role, Actor]
) -> tuple[str, str, str]:
    lead = actors[Role.RESEARCH_LEAD]
    proposer = actors[Role.RESEARCH_MENTOR]
    executor = actors[Role.EXECUTOR]
    mission = run.plan.mission
    current = _current_round(run)
    round_number = current.number if current is not None else 1
    number = sha256_hex({"runId": run.runId})[:12]
    prefix = f"U{run.plan.version} {number}"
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
        title=f"{prefix} · 轮次 {round_number}",
        objective=mission.goal,
    )["aggregateId"]
    ledger.approve_round(**_command(run, "approve-round", lead, 1), round_id=round_id)

    spec = {
        "runId": run.runId,
        "planHash": run.plan.planHash,
        # Preserve the original R1 request digest for existing U1 receipts.
        "mission": mission.model_dump(
            mode="json", exclude={"maxRounds"} if current is None else None
        ),
    }
    if mission.mode == "local":
        spec.update(executionMethod=_LOCAL_EXECUTION, reviewMethod=_LOCAL_REVIEW)
    experiment_id = ledger.propose_experiment(
        **_command(run, "propose-experiment", proposer, 0),
        round_id=round_id,
        title=f"{prefix} · 实验 {round_number}",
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
    actors = _actors(run, _current_round(run))
    return _begin(ResearchLedgerService(db), run, actors)


def record(db: Path, run: RunView) -> tuple[str, str, str]:
    """Replay the start, then persist independent review and the final decision."""
    current = _current_round(run)
    result = current if current is not None else run
    if run.stage != "decide" or not result.trials or not result.review.strip():
        raise ValueError("科研账本要求决定阶段且已有试验观测与独立复核")
    if result.decision not in _DECISIONS:
        raise ValueError("科研账本决定必须是 promote、retain 或 reject")

    actors = _actors(run, current)
    lead = actors[Role.RESEARCH_LEAD]
    executor = actors[Role.EXECUTOR]
    reviewer = actors[Role.INDEPENDENT_REVIEWER]
    ledger = ResearchLedgerService(db)
    project_id, round_id, experiment_id = _begin(ledger, run, actors)
    review_verdict, decision = _DECISIONS[result.decision]
    references = "\n".join(
        f"{trial.candidate} · {trial.evidence.scope} · {trial.evidence.digest}"
        for trial in result.trials
    )
    summary = f"U{run.plan.version} 决定：{result.decision}\n试验观测：\n{references}\n"
    if run.plan.mission.mode == "local":
        summary = f"复核方式：{_LOCAL_REVIEW}（{_LOCAL_EXECUTION}）\n{summary}"
    # R1 review summaries are limited to 4,000 characters. Preserve provenance first.
    summary = (summary + result.review)[:4000]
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


def _unfinished_round(db: Path, run: RunView) -> tuple[str, str] | None:
    # The science store may have committed just before a lost workflow ACK.
    # A stop must never create or start a new round to recover its identity.
    current = _current_round(run)
    round_id = current.roundId if current else run.roundId
    if round_id:
        return run.projectId, round_id
    if run.stage != "execute" or not db.is_file():
        return None
    lead = _actors(run)[Role.RESEARCH_LEAD]
    keys = [
        _command(run, op, lead, 0)["idempotency_key"]
        for op in ("create-project", "create-round")
    ]
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as cx:
        found = dict(
            cx.execute(
                "SELECT idempotency_key, aggregate_id FROM idempotency_records "
                "WHERE team_id=? AND actor_id=? AND idempotency_key IN (?,?)",
                (run.plan.teamId, lead.actor_id, *keys),
            )
        )
    if keys[1] not in found:
        return None
    return found[keys[0]], found[keys[1]]


def close(db: Path, run: RunView) -> None:
    """Close the parent round without claiming a completed review or a decision."""
    from ..generic.store import Conflict

    ids = _unfinished_round(db, run)
    if not ids:
        return
    project_id, round_id = ids
    ledger = ResearchLedgerService(db)
    snapshot = ledger.get_round(team_id=run.plan.teamId, round_id=round_id)
    if snapshot["projectId"] != project_id or snapshot["status"] == "completed":
        raise Conflict("科研账本已变化，请先恢复并对账。")
    if snapshot["status"] != "closed":
        lead = _actors(run)[Role.RESEARCH_LEAD]
        ledger.close_round(
            **_command(run, "close-round", lead, snapshot["revision"]),
            round_id=round_id,
        )
