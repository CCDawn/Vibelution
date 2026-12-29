"""Two blind authors, independent reviews, local replays and a measured decision."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy import experience, exploration, quality
from core.research.kaggle import (
    santa,
    santa_joint,
    santa_synthesis,
    santa_trials,
    santa_worker,
)
from core.research.kaggle.channels import digest

from . import santa_director, santa_native, santa_recall, santa_validation
from .santa_research import Round

_AUTHORS = {"A": "method", "B": "engineer"}


def _dispatch(run, role, context, call_no):
    if role == "lead" and (settings := run.record.get("director")):
        return santa_director.ask(settings, context, run.stopped, call_no)
    return santa_native.ask(
        team_id=run.scope.teamId,
        bindings=run.bindings,
        run_id=run.view.runId,
        role=role,
        round_no=run.view.round,
        call_no=call_no,
        context=context,
        stopped=run.stopped,
    )


def _ask(run, contexts):
    """Reserve each call before admission. Persist completions in finish order."""
    view = run.view
    agents = {a.role: a for a in view.agents}
    answers = {}
    pending = contexts
    jobs_before_retry = {}
    for attempt in range(2):
        run.check()
        if view.calls + len(pending) > view.callLimit:
            view.reason = "调用预算已用尽"
            raise ValueError
        jobs = {}
        for role, context in pending.items():
            view.calls += 1
            agents[role].status = "running"
            choice = santa_native.selection(run.bindings.get(role, {}), context)
            if choice:
                agents[role].modelId = choice["modelSelection"]["modelId"]
                agents[role].escalationReason = choice["escalationReason"]
                view.model = ", ".join(dict.fromkeys(a.modelId for a in view.agents))
            task = {
                "callNo": view.calls,
                "role": role,
                "round": view.round,
                "contextHash": sha256_hex(context),
                "status": "reserved",
                "reservedAt": time.time(),
            }
            if choice:
                task.update(choice)
            if attempt:
                task["retryOf"] = jobs_before_retry[role]["callNo"]
            run.record["calls"].append(task)
            jobs[role] = task
        run.save()
        retries = {}
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = {
                pool.submit(
                    copy_context().run,
                    _dispatch,
                    run,
                    role,
                    context,
                    jobs[role]["callNo"],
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
                    if not attempt and (
                        reason == "native_output_truncated"
                        or (
                            reason == "native_invalid_decision"
                            and receipt.get("usageKnown")
                        )
                    ):
                        retries[role] = {
                            **pending[role],
                            "repair": quality.REPAIR,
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
        jobs_before_retry = jobs
        pending = retries
    return answers


def _directions(history, profile):
    return santa_trials.directions(
        history,
        long_programs=profile.get("worstSteps", 0) > 128,
        public="publicSteps" in profile,
        joint=santa_joint.active(history, profile),
    )


def _propose(run, common, design=None):
    directions = _directions(common["history"], common["profile"])
    if design:
        directions = {
            role: (
                "负责人指定的研究方向："
                + design[role]
                + (" " + hint if common["profile"].get("synthesis") else "")
            )
            for role, hint in directions.items()
        }
    fixed = {role: santa_director.paired_plan(design, role) for role in directions}
    for role, config in fixed.items():
        if config:
            directions[role] += (
                "。逐项沿用以下固定配方，只补充 note 说明可证伪预测。"
                + json.dumps(config)
            )
    contexts = {
        role: {**common, "direction": direction}
        for role, direction in directions.items()
    }
    answers = _ask(run, contexts)
    plans = {}
    known = [row["plan"] for row in run.record["recall"]]
    known.extend(p for row in run.record["history"] for p in row["plans"].values())

    synthesis = common["profile"].get("synthesis")
    for key, role in _AUTHORS.items():
        proposal = answers[role]
        family = "fork" if key == "A" else "chain"
        for attempt in range(2):
            method, features = santa_trials.signature(proposal)
            if fixed[role] and any(
                proposal.get(k) != v for k, v in fixed[role].items()
            ):
                reason = "配对对照必须严格复制 direction 中的参数和策略，只补充 note。"
            elif synthesis:
                used = {
                    t
                    for p in known
                    if p.get("strategy") == "synthesize"
                    for t in santa_trials.signature(p)[1]
                }
                if method == "synthesize":
                    novel = exploration.novel_rules(
                        proposal["rules"],
                        features,
                        used,
                        lambda t, shape=family: santa_synthesis.shape(t) == shape,
                    )
                    if novel:
                        proposal = {**proposal, "rules": novel}
                        break
                reason = "未提供本方向的全新结构。请对照给定形状和历史避开等价规则。"
            else:
                allowed = bool(common["profile"].get("jointSearch")) == (
                    proposal.get("strategy") in santa_joint.FAMILIES
                )
                if (
                    allowed
                    and method != "synthesize"
                    and not any(
                        experience.redundant(
                            (method, features), santa_trials.signature(p)
                        )
                        for p in known
                    )
                ):
                    break
                reason = "仅使用指定的方法。避开历史等价方案及高度重合的基数。"
            if attempt:
                run.view.reason = "无有效新方案，已阻止重复计算"
                raise ValueError
            proposal = _ask(run, {role: {**contexts[role], "repair": reason}})[role]
        plans[key] = proposal
        known.append(proposal)
    return plans


def _store(run, name, data):
    with (run.folder / name).open("xb") as stream:
        stream.write(data)
    run.record["artifacts"][name] = digest(data)


def _label(plan):
    if plan.get("strategy") == "synthesize":
        return "生成规则 · " + "、".join(plan["rules"])
    name = plan.get("strategy", "radix")
    name = {"joint": "联合重连", "bridge": "新值桥接"}.get(name, name)
    return f"{name} · {','.join(map(str, plan['radices']))} · {plan['order']} · " + (
        "复用" if plan["reuse"] else "独立"
    )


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
                    **(
                        {"value_digest": run.record["valueBank"]}
                        if "valueBank" in run.record
                        else {}
                    ),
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
    for key, raw in candidates.items():
        if plans[key].get("strategy") in santa_joint.FAMILIES:
            stats.setdefault("rebuild", {})[key] = santa_joint.coverage(current, raw)
    facts = quality.facts(
        candidates,
        santa.evaluate(puzzles, current).lengths,
        santa.evaluate(puzzles, best).lengths,
    )
    if (
        facts["samples"] != view.rows
        or facts["worse"]
        or facts["improved"] != stats["improved"]
    ):
        raise ValueError("逐题复核不一致")
    _store(run, f"best-{n}.csv", best)
    recipes = {
        key: {k: v for k, v in plan.items() if k != "note"}
        for key, plan in plans.items()
    }
    run.record["history"].append(dict(round=n, plans=recipes, verdict=verdict, **stats))
    run.record["timing"].append(clocks)
    view.best = stats["best"]
    labels = [
        f"{key} · {_label(plan)}"
        + (" · 多解重组" if "valueBank" in run.record else "")
        + (" · 未准入" if key not in candidates else "")
        + (
            f" · 合法改写 {stats['rebuild'][key]['validRewrites']} · 缩短 {stats['rebuild'][key]['shorter']}"
            if key in stats.get("rebuild", {})
            else ""
        )
        for key, plan in plans.items()
    ]
    view.rounds.append(Round(round=n, plans=labels, verdict=verdict, **stats))
    return best, stats, facts


def execute(run, puzzles, initial):
    view = run.view
    reference = santa.evaluate(puzzles, initial)
    bank = santa_recall.value_bank(run, puzzles)
    if bank:
        payload = json.dumps(
            bank, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        run.record["valueBank"] = digest(payload)
    previous = santa_recall.recall(run, puzzles, initial, reference.score)
    if previous is not initial:
        initial = previous
        reference = santa.evaluate(puzzles, initial)
    profile = santa_trials.profile(puzzles, reference)
    profile["source"] = view.source
    if run.record.get("publicReference"):
        profile["publicSteps"] = view.publicSteps
        if santa_joint.available():
            profile["jointRows"] = sum(
                santa_joint.eligible(n)
                for k, n in zip(santa._SCORED_IDS, reference.lengths, strict=True)
                if not bank or k in bank["rows"]
            )
    run.record.update(artifacts={}, profile=profile, timing=[])
    if bank:
        rows = bank["rows"]
        profile.update(
            donorRows=sum(map(bool, rows.values())),
            donorValues=sum(map(len, rows.values())),
            donorSources=len(bank["sources"]),
        )
        _store(run, "values.json", payload)
        if not santa_joint.active(santa_recall.brief(run), profile):
            view.reason = "当前多解范围已用尽，请更换题目或中间值集合"
            raise ValueError(view.reason)
    _store(run, "puzzles.csv", puzzles)
    _store(run, "best-0.csv", initial)
    view.rows = reference.rows
    view.baseline = view.best = reference.score
    current = initial
    for n in range(1, view.roundLimit + 1):
        run.check()
        director = run.record.get("director")
        if view.callLimit - view.calls < (6 if director else 5):
            view.reason = "剩余额度不足以完成下一轮"
            break
        view.round = n
        view.phase = "design"
        for agent in view.agents:
            agent.status = "waiting"
            agent.note = ""
        common = {
            "history": santa_recall.brief(run),
            "profile": {
                **profile,
                "steps": view.best,
                "remaining": view.roundLimit - n,
            },
        }
        joint = santa_joint.active(common["history"], profile)
        design = None
        if director:
            families = ["stop"]
            if joint:
                families.extend(("joint", "paired"))
            if not bank:
                families.extend(("classic", "synthesis"))
            context = {
                **common,
                "families": families,
                "prior": director["brief"],
                "previousDecision": view.rounds[-1].decision if view.rounds else "",
                "remainingCalls": view.callLimit - view.calls,
            }
            design = _ask(run, {"lead": context})["lead"]
            if design["family"] == "stop":
                view.round = n - 1
                view.reason = "科研负责人结束设计 · " + design["note"]
                break
            common["profile"]["researchDesign"] = {
                "family": design["family"],
                "hypothesis": design["note"],
                "falsifier": design["falsifier"],
            }
            joint = design["family"] in ("joint", "paired")
        if joint:
            common["profile"]["jointSearch"] = True
        elif (
            design["family"] == "synthesis"
            if design
            else santa_trials.synthesizing(common["history"])
        ):
            common["profile"]["synthesis"] = True
        plans = _propose(run, common, design)
        view.phase = "review"
        review = _ask(
            run, {role: {**common, "plans": plans} for role in ("critic", "reviewer")}
        )
        run.check()
        current, stats, facts = _evaluate(
            run, puzzles, current, plans, review["reviewer"]["verdict"]
        )
        view.phase = "decide"
        if design:
            run.record["history"][-1]["design"] = design
            view.rounds[-1].plans.insert(
                0,
                "研究设计 · " + design["note"] + " · 停止条件：" + design["falsifier"],
            )
        decision = {
            **common,
            "plans": run.record["history"][-1]["plans"],
            "results": stats,
            "facts": facts,
        }
        exhausted = bool(bank) and not santa_joint.active(
            santa_recall.brief(run), profile
        )
        if not exhausted and n < view.roundLimit and view.callLimit - view.calls >= 6:
            if director:
                if (
                    view.best >= director["goalBelow"]
                    and view.callLimit - view.calls >= 7
                ):
                    decision["nextDirections"] = families[1:]
            else:
                decision["nextDirections"] = _directions(
                    santa_recall.brief(run), profile
                )
        if director:
            decision["costSeconds"] = {
                key: round((end - start) / 1e9, 2)
                for key, (start, end) in run.record["timing"][-1].items()
            }
            decision["reviews"] = {key: item["note"] for key, item in review.items()}
        critique = quality.challenge_status(review["critic"]["challenge"], facts)
        lead = _ask(run, {"lead": {**decision, "critique": critique}})["lead"]
        if not quality.grounded(lead, facts):
            if director:
                raise ValueError("负责人决策与复算结果矛盾")
            checked = _ask(run, {"reviewer": {**decision, "disputed": lead}})[
                "reviewer"
            ]
            if not quality.grounded(checked, facts):
                view.reason = "独立复核与逐题实测仍有矛盾，已停止"
                raise ValueError(view.reason)
            if lead["choice"] == "stop" and checked["choice"] != "stop":
                view.reason = "复核不得覆盖停止决定"
                raise ValueError(view.reason)
            lead = checked
        run.record["history"][-1].update(facts=facts, falsifier=lead["falsifier"])
        view.rounds[-1].choice = lead["choice"]
        view.rounds[-1].decision = lead["note"] + " · 推翻条件：" + lead["falsifier"]
        if lead["choice"] == "stop":
            view.reason = "负责人根据实测结果结束本批"
            break
        if exhausted:
            view.reason = "多解重组连续四组未缩短，结束本批"
            break
    try:
        santa_validation.validate(run, puzzles)
    except (ValueError, OSError, TimeoutError) as exc:
        run.view.reason = "独立题集复算失败，不能判断泛化"
        raise ValueError(run.view.reason) from exc
