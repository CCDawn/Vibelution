"""Approved experiment bridge. All roles, job keys and measurements are server-owned."""

from __future__ import annotations

import math
from pathlib import Path

from core.infrastructure.atomic_io import atomic_write_text
from core.research.autonomy.decisions import compare
from core.research.kaggle import cpu, solver_io, squares
from core.web.services.research_ledger_service import Actor, Role

from . import results
from .jobs import EXECUTOR

_LEAD = Actor("kaggle-policy", Role.RESEARCH_LEAD)
_MENTOR = Actor("kaggle-proposer", Role.RESEARCH_MENTOR)
_REVIEW = Actor("kaggle-evaluator", Role.INDEPENDENT_REVIEWER)
SECONDS = 30


def package(folder: Path, solver: str) -> str:
    code = (
        solver.rstrip() + "\n\n" + Path(solver_io.__file__).read_text(encoding="utf-8")
    )
    digest = results.digest(code.encode())
    atomic_write_text(
        folder / "programs" / (digest + ".txt"), code, strict_replace=True
    )
    return digest


def trial_key(state, trial):
    suffix = "-fixed" if trial.get("arm") == "fixed" else ""
    if trial.get("choice"):
        suffix = "-" + trial["choice"]
    return f"{state['runId']}-{trial['round']}{suffix}"


def dispatch(q, folder, state):
    return q.dispatch(*stage(q, folder, state))


def stage(q, folder, state):
    trial = state["pending"]
    code = (folder / "programs" / (trial["codeSha256"] + ".txt")).read_bytes()
    if results.digest(code) != trial["codeSha256"]:
        raise ValueError("计划程序摘要不匹配")
    spec = q.plan(
        code,
        seed=trial["seed"],
        limits=cpu.Limits(seconds=SECONDS, memoryMiB=512),
        checkpoint_job=state["best"]["jobId"],
    )
    if (
        spec["initialLayoutSha256"] != state["best"]["csvSha256"]
        or spec["snapshotId"] != state["snapshotId"]
    ):
        raise ValueError("初始解或比赛已变更")
    scope = {"team_id": q.team}
    key = trial_key(state, trial)
    ledger = q.ledger
    project = ledger.create_project(
        **scope,
        actor=_LEAD,
        idempotency_key=state["runId"],
        title="Squares",
        research_direction="Local packing",
        expected_revision=0,
    )
    rnd = ledger.create_round(
        **scope,
        actor=_LEAD,
        project_id=project["aggregateId"],
        idempotency_key=key + "-round",
        title=key,
        objective=trial["decision"]["question"],
        expected_revision=0,
    )
    scope["round_id"] = rnd["aggregateId"]
    ledger.approve_round(
        **scope, actor=_LEAD, idempotency_key=key + "-allow", expected_revision=1
    )
    experiment = ledger.propose_experiment(
        **scope,
        actor=_MENTOR,
        idempotency_key=key + "-proposal",
        title=key,
        spec=spec,
        expected_revision=0,
    )
    exp = experiment["aggregateId"]
    ledger.approve_experiment(
        team_id=q.team,
        experiment_id=exp,
        actor=_LEAD,
        idempotency_key=key + "-approve",
        expected_revision=1,
    )
    ledger.start_round(
        **scope, actor=EXECUTOR, idempotency_key=key + "-start", expected_revision=2
    )
    return exp, code


def report(q, best):
    if best["jobId"]:
        _, evaluation = results.review(q.batch, q.ledger, q._job(best["jobId"]))
    else:
        evaluation = q._view().latest
    if (
        not evaluation
        or evaluation.csvSha256 != best["csvSha256"]
        or evaluation.score != best["score"]
    ):
        raise ValueError("基准记录不匹配")
    return evaluation


def _close(q, job):
    ledger = q.ledger
    scope = {"team_id": q.team, "experiment_id": job["experimentId"]}
    key = job["jobId"]
    exp = q._experiment(job["experimentId"])
    # A valid measurement may refute the prediction. Acceptance records the
    # measurement, while only a strict improvement becomes the next checkpoint.
    ledger.review_experiment(
        **scope,
        actor=_REVIEW,
        idempotency_key=key + "-review",
        expected_revision=4,
        verdict="passed",
        summary=job["artifactManifestHash"],
    )
    ledger.decide_experiment(
        **scope,
        actor=_LEAD,
        idempotency_key=key + "-decide",
        expected_revision=5,
        decision="accepted",
    )
    rnd = {"team_id": q.team, "round_id": exp["roundId"]}
    ledger.submit_round_for_review(
        **rnd, actor=EXECUTOR, idempotency_key=key + "-submit", expected_revision=3
    )
    ledger.complete_round(
        **rnd, actor=_LEAD, idempotency_key=key + "-done", expected_revision=4
    )


def _side(report, n):
    return report.sides[n - 1] or math.ceil(math.sqrt(n))


def assess(q, state, job):
    if job["status"] != "succeeded":
        return {
            "outcome": "failed",
            "failure": job["failureCode"],
            **(
                {"debug": job.get("failureReason")}
                if state.get("council", {}).get("mode") == "code"
                else {}
            ),
            "score": None,
            "cpuNs": None,
        }
    receipt, candidate = results.review(q.batch, q.ledger, job)
    before = report(q, state["best"])
    if (
        receipt["snapshotId"] != state["snapshotId"]
        or receipt["initialLayoutSha256"] != before.csvSha256
        or candidate.direction != state["direction"]
        or receipt["codeSha256"] != state["pending"]["codeSha256"]
    ):
        raise ValueError("评测来源不符")
    data = q.batch.read_artifact(
        team_id=q.team, job_id=job["jobId"], artifact_id=receipt["csvArtifactId"]
    )
    if squares.evaluate(data) != candidate:
        raise ValueError("独立复算不一致")
    outcome = compare(
        before.score,
        candidate.score,
        before.direction,
        state["scoringKey"],
        receipt["scoringKey"],
    )
    if outcome == "incomparable":
        raise ValueError("禁止跨版本比较")
    targets = set(state["pending"]["decision"]["targets"])
    changed = [
        n for n in squares.PUZZLES if before.sides[n - 1] != candidate.sides[n - 1]
    ]

    # Both sides of a protocol switch are measured on the identical target set.
    def paired_score(item):
        return math.fsum(_side(item, n) / math.sqrt(n) - 1 for n in sorted(targets))

    left, right = paired_score(before), paired_score(candidate)
    protocol = state["pending"]["decision"]["validation"]
    change = None
    if protocol != state["validation"]:
        change = {
            "from": state["validation"],
            "to": protocol,
            "baseline": before.csvSha256,
        }
    diagnostic = (
        compare(left, right, before.direction, protocol, protocol)
        if protocol == "paired"
        else outcome
    )
    view = q._view()
    if (
        view.snapshotId != state["snapshotId"]
        or not view.latest
        or view.latest.csvSha256 != state["baseline"]["csvSha256"]
        or view.snapshot.scoring_key != state["scoringKey"]
    ):
        raise ValueError("复算期间比赛或初始解发生变化")
    _close(q, job)
    return {
        **receipt,
        "reviewStatus": "accepted",
        "outcome": outcome,
        "delta": candidate.score - before.score,
        "diagnostic": diagnostic,
        "validationChange": change,
        "pairedBefore": left,
        "pairedAfter": right,
        "targetDelta": right - left,
        "changed": changed[:32],
        "changedCount": len(changed),
        "unexpected": sorted(set(changed) - targets)[:16],
    }


def profile(report):
    sizes = {n: round(_side(report, n), 10) for n in squares.PUZZLES}
    pairs = [
        n
        for n in range(2, 1001)
        if report.sides[n - 1] and report.sides[n - 2] and sizes[n] == sizes[n - 1]
    ]
    return {
        "covered": report.accepted,
        "missing": report.missing,
        "sideOrGridThrough36": {n: sizes[n] for n in range(1, 37)},
        "missingThrough36": [n for n in range(1, 37) if not report.sides[n - 1]],
        "sameSideAdjacentCount": len(pairs),
        "sampleUpperIndices": pairs[:30],
        "historicalQuestions": {
            n: {"side": sizes[n], "hasLayout": bool(report.sides[n - 1])}
            for n in (29, 66, 67, 83, 84, 172, 173, 174)
        },
    }
