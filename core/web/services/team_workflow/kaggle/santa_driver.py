"""Two blind authors, independent reviews, local replays and a measured decision."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context

from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import santa, santa_trials, santa_worker
from core.research.kaggle.channels import digest

from . import santa_native
from .santa_research import Round

_AUTHORS = {"A": "method", "B": "engineer"}


def _ask(run, contexts):
    """Reserve each call before admission. Persist completions in finish order."""
    view = run.view
    agents = {a.role: a for a in view.agents}
    answers = {}
    pending = contexts
    for attempt in range(2):
        run.check()
        if view.calls + len(pending) > view.callLimit:
            view.reason = "调用预算已用尽"
            raise ValueError
        jobs = {}
        for role, context in pending.items():
            view.calls += 1
            agents[role].status = "running"
            task = {
                "callNo": view.calls,
                "role": role,
                "round": view.round,
                "contextHash": sha256_hex(context),
                "status": "reserved",
                "reservedAt": time.time(),
            }
            run.record["calls"].append(task)
            jobs[role] = task
        run.save()
        retries = {}
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = {
                pool.submit(
                    copy_context().run,
                    santa_native.ask,
                    team_id=run.scope.teamId,
                    bindings=run.bindings,
                    run_id=view.runId,
                    role=role,
                    round_no=view.round,
                    call_no=jobs[role]["callNo"],
                    context=context,
                    stopped=run.stopped,
                ): role
                for role, context in pending.items()
            }
            for future in as_completed(tasks):
                role = tasks[future]
                answer, receipt, reason = future.result()
                jobs[role].update(
                    receipt=receipt,
                    finishedAt=time.time(),
                    status="failed" if reason else "done",
                )
                agent = agents[role]
                if reason:
                    agent.status = "failed"
                    agent.note = reason
                    if (
                        reason == "native_invalid_decision"
                        and not attempt
                        and receipt.get("usageKnown")
                    ):
                        retries[role] = {
                            **pending[role],
                            "repair": "上一版未通过校验。严格按指定的 JSON 字段、类型、长度输出。",
                        }
                    else:
                        view.reason = reason
                else:
                    answers[role] = answer
                    jobs[role]["decision"] = answer
                    agent.status = "done"
                    agent.note = answer["note"]
                run.save()
        run.check()
        if view.reason:
            raise ValueError("角色任务失败")
        if not retries:
            break
        pending = retries
    return answers


def _propose(run, common):
    history = run.record["history"]
    directions = santa_trials.directions(history)
    contexts = {
        role: {**common, "direction": direction}
        for role, direction in directions.items()
    }
    answers = _ask(run, contexts)
    plans = {}
    known = [santa_trials.signature(p) for r in history for p in r["plans"].values()]
    for key, role in _AUTHORS.items():
        proposal = answers[role]
        if santa_trials.signature(proposal) in known:
            request = {
                **contexts[role],
                "repair": f"此实验已重复。请换一组不同的基数；避免 {known}。",
            }
            proposal = _ask(run, {role: request})[role]
        if santa_trials.signature(proposal) in known:
            run.view.reason = "重复方案，已阻止重复计算"
            raise ValueError
        plans[key] = proposal
        known.append(santa_trials.signature(proposal))
    return plans


def _store(run, name, data):
    with (run.folder / name).open("xb") as stream:
        stream.write(data)
    run.record["artifacts"][name] = digest(data)


def _evaluate(run, puzzles, current, plans, verdict):
    view = run.view
    n = view.round
    view.phase = "evaluate"
    run.save()
    candidates = {}
    clocks = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = {}
        for key, plan in plans.items():
            if verdict in ("both", key):
                recipe = {k: v for k, v in plan.items() if k != "note"}
                job = pool.submit(
                    santa_worker.run,
                    run.folder,
                    f"best-{n - 1}.csv",
                    recipe,
                    run.stopped,
                )
                tasks[job] = key
        for job in as_completed(tasks):
            key = tasks[job]
            candidate, clocks[key] = job.result()
            candidates[key] = candidate
            _store(run, f"{key}-{n}.csv", candidate)
    run.check()
    best, stats = santa_trials.compare(
        puzzles, current, dict(sorted(candidates.items()))
    )
    stats["stepsSaved"] = stats["before"] - stats["best"]
    _store(run, f"best-{n}.csv", best)
    recipes = {
        key: {k: v for k, v in plan.items() if k != "note"}
        for key, plan in plans.items()
    }
    run.record["history"].append(dict(round=n, plans=recipes, verdict=verdict, **stats))
    run.record["timing"].append(clocks)
    view.best = stats["best"]
    labels = [
        f"{key} · {','.join(map(str, plan['radices']))} · {plan['order']} · "
        + ("复用" if plan["reuse"] else "独立")
        + (" · 未准入" if key not in candidates else "")
        for key, plan in plans.items()
    ]
    view.rounds.append(Round(round=n, plans=labels, verdict=verdict, **stats))
    return best, stats


def execute(run, puzzles, initial):
    view = run.view
    reference = santa.evaluate(puzzles, initial)
    profile = santa_trials.profile(puzzles, reference)
    profile["source"] = view.source
    run.record.update(artifacts={}, profile=profile, timing=[])
    _store(run, "puzzles.csv", puzzles)
    _store(run, "best-0.csv", initial)
    view.rows = reference.rows
    view.baseline = view.best = reference.score
    current = initial
    for n in range(1, view.roundLimit + 1):
        run.check()
        view.round = n
        view.phase = "design"
        for agent in view.agents:
            agent.status = "waiting"
            agent.note = ""
        common = {
            "history": list(run.record["history"]),
            "profile": {**profile, "steps": view.best},
        }
        plans = _propose(run, common)
        view.phase = "review"
        review = _ask(
            run, {role: {**common, "plans": plans} for role in ("critic", "reviewer")}
        )
        run.check()
        current, stats = _evaluate(
            run, puzzles, current, plans, review["reviewer"]["verdict"]
        )
        view.phase = "decide"
        lead = _ask(
            run,
            {"lead": {**common, "plans": plans, "results": stats, "critique": review}},
        )["lead"]
        view.rounds[-1].choice = lead["choice"]
        view.rounds[-1].decision = lead["note"]
        if lead["choice"] == "stop":
            view.reason = "负责人根据实测结果结束本批"
            break
