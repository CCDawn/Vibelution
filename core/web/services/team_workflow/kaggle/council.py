"""Bounded five-session Squares decisions. The existing Research owner persists every step."""

from __future__ import annotations

import time

from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import proposals, team_memory

from . import native_run, trials


def initialize(state, previous):
    team = state["teamId"]
    bindings = {
        role: native_run.bind(team, native_run.role_agent(team, role), role)
        for role in native_run.ROLES
    }
    if (
        len({value["agentId"] for value in bindings.values()}) != len(bindings)
        or bindings["lead"] != state["nativeBinding"]
        or len({value["modelId"] for value in bindings.values()}) != 1
    ):
        raise native_run.NativeDecisionError("native_team_mismatch")
    budget = state["budget"]
    count = budget["rounds"]
    calls = count * len(bindings) + 5
    budget.update(
        maxCalls=calls,
        maxSolverSeconds=count * 2 * trials.SECONDS,
        deadline=time.time()
        + calls * proposals.TIMEOUT
        + count * 2 * (60 + trials.SECONDS),
    )
    state["roleBindings"] = bindings
    state["council"] = {"phase": "method", "rounds": []}
    state["memory"] = []
    if (
        previous.get("snapshotId") == state["snapshotId"]
        and previous.get("scoringKey") == state["scoringKey"]
        and previous.get("authorizedBy") == state["authorizedBy"]
        and previous.get("baseline") == state["baseline"]
    ):
        state["memory"] = (previous.get("memory", []) + _observations(previous))[-12:]


def _observations(state):
    facts = []
    for row in state.get("council", {}).get("rounds", []):
        if "lesson" not in row:
            continue
        result = row["adaptive"]
        facts.append(
            {
                "round": row["round"],
                "route": row["route"],
                "outcome": result["outcome"],
                "score": result["score"],
                "delta": result["delta"],
                "lesson": row["lesson"],
                "jobId": result["jobId"],
                "input": result["input"],
            }
        )
    return facts


def evidence(state, measured):
    if state["council"].get("mode") == "code":
        from . import algorithm

        return algorithm.evidence(state, measured)

    from core.research.kaggle import squares_recipes

    panel = state["council"]
    number = measured["round"]
    if len(panel["rounds"]) < number:
        panel["rounds"].append(
            {
                "round": number,
                "answers": {},
                "fixedRoute": squares_recipes.fixed(number),
            }
        )
    row = panel["rounds"][-1]
    role = panel["phase"]
    # Enforce blindness before prompt construction, including after an interrupted call.
    answers = row["answers"]
    visible = (
        ()
        if role in ("method", "engineer")
        else (
            ("method", "engineer") if role in ("reviewer", "critic") else tuple(answers)
        )
    )
    catalog = squares_recipes.catalog()
    recent = _observations(state)
    exclude = {r["route"] for r in recent}
    # With only the n=1 grid entry, local moves and transfers cannot change a layout.
    if (
        measured["profile"]["covered"] <= 1
        and 1 not in measured["profile"]["missingThrough36"]
    ):
        exclude.update(("compress", "align", "reinsert", "sibling"))
    collision = role == "engineer" and row.get("collision")
    if collision:
        exclude.add(answers["method"]["route"])
    allowed = {k: v for k, v in catalog.items() if k not in exclude}
    if len(allowed) < 2:
        allowed = {
            k: v
            for k, v in catalog.items()
            if k not in {r["route"] for r in recent}
            and (not collision or k != answers["method"]["route"])
        }
    # P7 retrieval keeps wins and counterexamples, projected strictly within this campaign.
    cards = [
        dict(
            obs,
            accepted=obs["outcome"] == "gain",
            recipe=["squares", obs["route"]],
            delta=obs["delta"] or 0,
            measuredDelta=obs["delta"],
        )
        for obs in state["memory"]
    ]
    recalled = team_memory.retrieve(
        cards, "adaptive", [{"recipe": ["squares", r]} for r in allowed]
    )
    balanced = [c for c in recalled if c["accepted"]][:2] + [
        c for c in recalled if not c["accepted"]
    ][:2]
    recalled = balanced + [c for c in recalled if c not in balanced]
    history = [
        {
            **{
                k: v
                for k, v in card.items()
                if k not in ("accepted", "recipe", "measuredDelta", "delta")
            },
            "delta": card["measuredDelta"],
            "priorRun": True,
        }
        for card in recalled[:4]
    ]
    facts = {
        k: measured[k] for k in ("round", "bestScore", "profile", "uncommittedShares")
    }
    facts.update(
        allowed=allowed,
        history=history + recent,
        role=role,
        answers={key: answers[key] for key in visible},
    )
    if row.get("retry"):
        facts["retry"] = row["retry"]
    return {"id": sha256_hex([state["runId"], facts]), **facts}


def accept(state, answer):
    """Accept just the reserved role's result. No role can change the plan or budget."""
    from core.research.kaggle import squares_council

    panel = state["council"]
    if panel.get("mode") == "code":
        from . import algorithm

        return algorithm.accept(state, answer)
    row = panel["rounds"][-1]
    facts = state["reservation"]
    role = panel["phase"]
    if role != facts["role"] or role in row["answers"]:
        raise ValueError("stale role")
    if role in ("method", "engineer"):
        if answer["route"] not in facts["allowed"]:
            raise ValueError("unknown route")
        if role == "engineer" and answer["route"] == row["answers"]["method"]["route"]:
            row["collision"] = True
            raise ValueError("duplicate route")
    decision = None
    if role == "lead":
        combined = {**facts, "answers": {**facts["answers"], "lead": answer}}
        decision = squares_council.choose(combined)
        if decision.purpose != "stop":
            winner = {"A": "method", "B": "engineer"}[answer["choice"]]
            row["route"] = row["answers"][winner]["route"]
            panel["phase"] = "adaptive"
        else:
            panel["phase"] = "done"
    else:
        roles = list(native_run.ROLES)
        panel["phase"] = roles[roles.index(role) + 1]
    row["answers"][role] = answer
    row.pop("retry", None)
    return decision


def retry(state, receipt):
    """Bound repairs per role and round, charged to the original grant."""
    row = state["council"]["rounds"][-1]
    role = state["council"]["phase"]
    code_mode = state["council"].get("mode") == "code"
    if code_mode:
        from . import algorithm

        algorithm.repair(row, role)
    used = row.setdefault("retried", [])
    limit = 2 if code_mode else 1
    if (
        used.count(role) >= limit
        or state["budget"]["calls"] >= state["budget"]["maxCalls"]
    ):
        return False
    used.append(role)
    if not code_mode:
        row["retry"] = "请严格按本轮可选范围、复核约束和字段要求重新输出一份 JSON。"
    state["declined"].append(
        {"taskId": receipt["taskId"], "reason": receipt["failure"]}
    )
    return True


def _result(trial):
    return {
        key: trial.get(key)
        for key in (
            "score",
            "delta",
            "outcome",
            "verificationRunId",
            "jobId",
            "cpuNs",
            "input",
            "seed",
            "codeSha256",
            "failure",
        )
    }


def pair(state, trial, folder):
    """Keep promotion pending until the paired control has seen the very same input."""
    from core.research.kaggle import squares_recipes

    panel = state["council"]
    row = panel["rounds"][-1]
    if trial.get("arm") != "fixed":
        row["adaptive"] = _result(trial)
        if panel.get("evolution"):
            row["adaptive"] = row["candidates"][trial["choice"]]
        elif panel.get("mode") == "code":
            from . import algorithm

            algorithm.feedback(row, trial)
        state["pairedCandidate"] = trial
        panel["phase"] = "fixed"
        route = row["fixedRoute"]
        state["pending"] = {
            **{
                key: trial[key]
                for key in ("input", "before", "seed", "round", "plannedAt")
            },
            "codeSha256": trials.package(folder, squares_recipes.solver(route)),
            "arm": "fixed",
            "jobId": None,
            "decision": {
                "question": "预先指定的固定路线 " + route,
                "mechanism": route,
                "alternatives": [],
                "targets": squares_recipes.targets(route),
                "validation": "paired",
            },
            "evidence": {"id": trial["evidence"]["id"]},
        }
        state["budget"]["reservedSeconds"] = trials.SECONDS
        return None
    candidate = state.pop("pairedCandidate")
    if any(candidate[k] != trial[k] for k in ("round", "input", "seed", "before")):
        raise ValueError("unmatched pair")
    row["fixed"] = _result(trial)
    state.setdefault("controls", []).append(trial)
    verdict = {"gain": "改善", "flat": "持平", "loss": "退化", "failed": "失败"}[
        candidate["outcome"]
    ]
    branch = "nextIfWin" if candidate["outcome"] == "gain" else "nextIfLoss"
    row["lesson"] = (
        f"{row['route']} 实测{verdict}。下一步建议 {candidate['decision'][branch]}"
    )
    if (
        panel.get("evolution")
        and candidate["choice"] != row["answers"]["lead"]["choice"]
    ):
        row["lesson"] = (
            f"{row['route']} 实测{verdict}。实际选优与原偏好不同，结合两路实测调整。"
        )
    panel["phase"] = "done" if row["round"] >= state["budget"]["rounds"] else "method"
    return candidate


def _metrics(rows, arm, state):
    parallel = arm == "adaptive" and state["council"].get("evolution")
    if parallel:
        runs = [
            r
            for row in rows
            for r in row.get("candidates", {}).values()
            if r.get("status") in {"verified", "failed"} and r.get("jobId")
        ]
    else:
        runs = [r[arm] for r in rows if arm in r]
    valid = [r for r in runs if r["verificationRunId"] and r["outcome"] != "failed"]
    # Charge both programs' CPU but count only actual checkpoint gains.
    gain = (
        state["council"]["startScore"] - state["best"]["score"]
        if parallel
        else -sum(r["delta"] for r in valid)
    )
    seconds = sum((r["cpuNs"] or 0) for r in runs) / 1e9
    timed = seconds > 0 and all(r["cpuNs"] is not None for r in runs)
    return {
        "trials": len(runs),
        "verified": len(valid),
        "repeats": len(runs) - len({(r["input"], r["codeSha256"]) for r in runs}),
        "validHypotheses": len({r["codeSha256"] for r in valid}),
        "gain": gain,
        "cpuSeconds": seconds,
        "gainPerCpuSecond": gain / seconds if timed else None,
    }


def project(state):
    panel = state["council"]
    return {
        **{
            k: panel[k]
            for k in ("mode", "startScore", "evolution", "library")
            if k in panel
        },
        "phase": panel["phase"],
        "rounds": [
            {
                k: v
                for k, v in row.items()
                if k not in ("retried", "collision", "retry", "draft", "repair")
            }
            for row in panel["rounds"]
        ],
        "metrics": {
            arm: _metrics(panel["rounds"], arm, state) for arm in ("adaptive", "fixed")
        },
    }
