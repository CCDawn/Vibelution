"""Two admitted programs per round; the reference always starts at the same checkpoint."""

from __future__ import annotations

import time

from core.research.kaggle import algorithm_driver

from . import algorithm, campaigns, council, native_run, results, trials


def initialize(state, previous, folder):
    from core.research.kaggle import evolution_memory

    state["council"].update(
        evolution=True,
        library=evolution_memory.library(state, previous, folder),
    )
    state["alternatives"] = []
    state["budget"]["maxSolverSeconds"] = state["budget"]["rounds"] * 3 * trials.SECONDS


def plan(state, folder):
    """Keep the lead's choice first only to break ties; never execute a veto."""
    preferred = state["pending"]
    row = state["council"]["rounds"][-1]
    lead = row["answers"]["lead"]
    first = lead["choice"]
    preferred["choice"] = first
    candidates = row["candidates"] = {}
    for choice, role in algorithm.CHOICE.items():
        verdict = row["answers"]["reviewer"]["verdict"]
        if verdict not in (choice, "both"):
            if choice == first:
                raise ValueError("负责人选择未通过评审")
            candidates[choice] = {"status": "rejected"}
            continue
        program = row["programs"][role]
        if choice == first:
            trial = preferred
        else:
            decision = algorithm.decision_for(preferred["evidence"], lead, choice)
            if (
                decision.targets != program["targets"]
                or results.digest(decision.solver.encode()) != program["sha256"]
            ):
                raise ValueError("另一候选程序与受审版本不符")
            code = trials.package(
                folder, algorithm_driver.prepare(decision.solver, decision.targets)
            )
            trial = state["peer"] = {
                **preferred,
                "choice": choice,
                "decision": decision.model_dump(exclude={"solver"}),
                "codeSha256": code,
            }
        candidates[choice] = {**council._result(trial), "status": "queued"}
    state["budget"]["reservedSeconds"] = (
        3 if state.get("peer") else 2
    ) * trials.SECONDS


def running(state, trial):
    row = state["council"]["rounds"][-1]
    row["candidates"][trial["choice"]].update(status="running", jobId=trial["jobId"])


def cancel(q, state, trial):
    if not trial["jobId"] and trial.get("dispatchStarted"):
        job = native_run.find_dispatched_job(q, {**state, "pending": trial})
        if job:
            trial.update(jobId=job["jobId"], experimentId=job["experimentId"])
    if not trial["jobId"]:
        return False
    job = q._job(trial["jobId"])
    if job["status"] in {"running", "queued"}:
        q.cancel(job["jobId"])
    else:
        q.poll(job["jobId"])
    if q._paths(job)[0].exists():
        raise campaigns.CampaignConflict("作业回收尚未确认，请重新核对")
    return True


def mark_cancelled(state):
    row = state["council"]["rounds"][-1]
    for item in row["candidates"].values():
        if item["status"] in {"running", "queued"}:
            item.update(
                status="failed",
                diagnostic="配对未完成，已停止",
                failure="cancelled",
                outcome="failed",
            )


def launch(run, state):
    """Persist both intents before staging. A lost ACK can only reattach the same job."""
    pair = [state["pending"], state["peer"]]
    b = state["budget"]
    if state["status"] == "paused":
        return state
    if (
        time.time() + trials.SECONDS > b["deadline"]
        or b["spentSeconds"] + b["reservedSeconds"] > b["maxSolverSeconds"]
    ):
        for trial in pair:
            if cancel(run.q, state, trial):
                b["spentSeconds"] += trials.SECONDS
                b["unknownCpuJobs"] += 1
        mark_cancelled(state)
        state.pop("peer")
        state["pending"] = None
        b["reservedSeconds"] = 0
        return run._halt(state, "budget_exhausted")
    if not pair[0].get("dispatchStarted"):
        for trial in pair:
            trial["dispatchStarted"] = True
        run._save(state, "parallel_dispatch_reserved")
    if not all(t.get("experimentId") for t in pair):
        plans = [trials.stage(run.q, run.folder, {**state, "pending": t}) for t in pair]
        for trial, (exp, _) in zip(pair, plans, strict=True):
            trial["experimentId"] = exp
        run._save(state, "parallel_approved")
    else:
        plans = []
        for trial in pair:
            code = (
                run.folder / "programs" / (trial["codeSha256"] + ".txt")
            ).read_bytes()
            if results.digest(code) != trial["codeSha256"]:
                raise ValueError("候选程序摘要不匹配")
            plans.append((trial["experimentId"], code))
    jobs = run.q.dispatch_group(plans)
    for trial, job in zip(pair, jobs, strict=True):
        trial.update(jobId=job["jobId"], started=time.time())
        running(state, trial)
    return run._save(state, "parallel_dispatched")


def collect(state, trial):
    row = state["council"]["rounds"][-1]
    choice = trial["choice"]
    result = council._result(trial)
    # Reuse the existing safe diagnostic formatting for either author.
    view = {
        "adaptive": result,
        "answers": {"lead": {"choice": choice}},
        "diagnostics": row["diagnostics"],
    }
    algorithm.feedback(view, trial)
    result["status"] = "failed" if trial["outcome"] == "failed" else "verified"
    row["candidates"][choice] = result
    if peer := state.pop("peer", None):
        state["measured"] = trial
        state["pending"] = peer
        return None
    first = state.pop("measured", None)
    competitors = [first, trial] if first else [trial]
    if any(
        (t["input"], t["seed"], t["before"], t["round"], t["evidence"]["id"])
        != (
            trial["input"],
            trial["seed"],
            trial["before"],
            trial["round"],
            trial["evidence"]["id"],
        )
        for t in competitors
    ):
        raise ValueError("候选实测输入不一致")
    valid = [
        t
        for t in competitors
        if t["outcome"] != "failed" and t.get("verificationRunId")
    ]
    if any(t["outcome"] != "failed" and t not in valid for t in competitors):
        raise ValueError("候选缺少独立复核")
    # Squares is a minimization task. Stable min preserves the lead's tie break.
    winner = min(valid, key=lambda t: t["score"]) if valid else competitors[0]
    if valid:
        row["winner"] = winner["choice"]
    row["route"] = winner["decision"]["mechanism"]
    state["alternatives"].extend(t for t in competitors if t is not winner)
    return winner
