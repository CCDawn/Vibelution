"""Two blind authors, independent reviews, local replays and a measured decision."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy import experience, exploration, novelty, quality
from core.research.kaggle import (
    santa,
    santa_authored,
    santa_joint,
    santa_synthesis,
    santa_trials,
    santa_variants,
    santa_worker,
)
from core.research.kaggle.channels import digest

from . import (
    santa_cpp_lab,
    santa_director,
    santa_lab,
    santa_native,
    santa_recall,
    santa_scout,
    santa_validation,
)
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
            if context.get("researchTask"):
                task["researchTask"] = context["researchTask"]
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
    if design and design["family"] == "authored":
        answers = _ask(
            run,
            {role: {**common, "direction": design[role]} for role in _AUTHORS.values()},
        )
        if any(
            a.get("strategy") != "authored" or a.get("order") not in ("asc", "desc")
            for a in answers.values()
        ):
            raise ValueError("自编实验参数不符")
        return {key: answers[role] for key, role in _AUTHORS.items()}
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
    required = {}
    if design and design["family"] in santa_joint.NET:
        for role, band in zip(
            ("method", "engineer"), santa_joint.bands(design["family"]), strict=True
        ):
            required[role] = f"{design['family']}_{band}"
            directions[role] += f"。strategy 必须为 {required[role]}。"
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
            if role in required:
                if proposal.get("strategy") != required[role]:
                    reason = f"仅接受本方向指定的策略 {required[role]}。"
                elif proposal.get("order") not in ("asc", "desc"):
                    reason = "仅接受 asc 或 desc。"
                elif any(
                    santa_trials.signature(p) == (method, features) for p in known
                ):
                    reason = "已测试完全相同的配方，请改变候选优先因子。"
                else:
                    break
            elif proposal.get("strategy") in (*santa_joint.EXCHANGES, "authored"):
                reason = "未指定净节步实验，不得选择该策略。"
            elif fixed[role] and any(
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
    if plan.get("strategy") == "authored":
        return santa_lab.label(plan)
    if plan.get("strategy") == "synthesize":
        return "生成规则 · " + "、".join(plan["rules"])
    name = plan.get("strategy", "radix")
    if name in santa_joint.EXCHANGES:
        family, band = name.split("_")
        name = santa_joint.NET[family] + " · " + santa_joint.bands(family)[band]
    name = {"joint": "联合重连", "bridge": "新值桥接"}.get(name, name)
    if plan.get("strategy") in santa_joint.EXCHANGES:
        rank = "多关系优先" if plan["reuse"] else "常规排序"
        if family == "cone":
            rank = "偏并联" if plan["reuse"] else "偏串联"
        if family == "complement":
            rank = "覆盖优先" if plan["reuse"] else "连接优先"
        if family == "pressure":
            rank = "超限附近优先" if plan["reuse"] else "全局移动"
            name += " · 种子"
        return (
            f"{name} · {','.join(map(str, plan['radices']))} · {plan['order']} · {rank}"
        )
    return f"{name} · {','.join(map(str, plan['radices']))} · {plan['order']} · " + (
        "复用" if plan["reuse"] else "独立"
    )


def _search(row, family, report):
    if not row["eligibleRows"] and not report:
        return
    required = {
        *santa_joint.METRICS[family],
        "rows",
        "feasible",
        "allocated",
        "unallocated",
        "accepted",
    }
    if (
        report.keys() != required
        or report["rows"] != row["eligibleRows"]
        or report["accepted"] != row["shorter"]
        or report["allocated"] != report["accepted"]
        or report["feasible"] != report["allocated"] + report["unallocated"]
        or report["feasible"] > report["rows"]
    ):
        raise ValueError("搜索回执与逐题回放不符")
    if family == "complement" and (
        not report["passed"] <= report["screened"] <= report["pairPool"]
        or report["passed"] > report["witnesses"]
        or report["witnesses"]
        != sum(report[x] for x in ("unreachable", "unused", "noGain", "feasible"))
    ):
        raise ValueError("联合删除计数不符")
    if family == "pressure" and report["edgeChanges"] > report["moves"]:
        raise ValueError("移动计数不符")
    if family == "cone" and (
        report["matched"] != report["blocked"] + report["feasible"]
        or report["oneNew"] > report["feasible"]
    ):
        raise ValueError("独占子图逆推计数不符")
    row["search"] = report


def _diagnosis(row):
    item = row.get("search")
    if not item:
        return ""
    if "regions" in item:
        return (
            f" · 子图 {item['regions']:,} · 单值 {item['single']:,} · 并联 {item['balanced']:,} · 串联 {item['serial']:,}"
            f" · 算式命中 {item['matched']:,} · 依赖冲突 {item['blocked']:,} · 分配失败 {item['unallocated']}"
        )
    if "pairPool" in item:
        return (
            f" · 筛选 {item['screened']:,}/{item['pairPool']:,} · 通过 {item['passed']:,}"
            f" · 联删 {item['witnesses']:,} · 目标未达 {item['unreachable']:,} · 新值未用 {item['unused']:,}"
            f" · 未缩短 {item['noGain']} · 分配失败 {item['unallocated']}"
        )
    return (
        f" · 峰值 {item['initialPeak']} → {item['bestPeak']} · 超限步数 {item['initialBlocked']} → {item['bestBlocked']}"
        f" · 尝试 {item['moves']:,} · 其中改写 {item['edgeChanges']:,} · 分配失败 {item['unallocated']}"
    )


def _standard(run, puzzles, current, plans, verdict, source, memo):
    n = run.view.round
    candidates = {}
    clocks = {}
    reports = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = {}
        for key, plan in plans.items():
            if verdict in ("both", key):
                recipe = {k: v for k, v in plan.items() if k != "note"}
                if source is not None:
                    reports[key] = {}
                    job = pool.submit(
                        santa_authored.run,
                        puzzles,
                        current,
                        source,
                        {**recipe, "arm": key},
                        run.stopped,
                        reports[key],
                        memo,
                    )
                    tasks[job] = key
                    continue
                extra = {}
                if recipe.get("strategy", "").partition("_")[0] in santa_joint.METRICS:
                    extra["evidence"] = reports[key] = {}
                job = pool.submit(
                    santa_worker.run,
                    run.folder,
                    f"best-{n - 1}.csv",
                    recipe,
                    run.stopped,
                    **extra,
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
    return candidates, clocks, reports


def _evaluate(
    run, puzzles, current, plans, verdict, source=None, memo=None, rows=None, peer=None
):
    view = run.view
    n = view.round
    view.phase = "evaluate"
    run.save()
    cpp = bool((run.record.get("director") or {}).get("cpp"))
    if cpp:
        candidates, clocks, reports = santa_cpp_lab.evaluate(
            run, puzzles, current, source, peer, plans, verdict, _store
        )
    elif source is not None and (run.record.get("director") or {}).get("variants"):
        candidates, clocks, reports = santa_variants.evaluate(
            puzzles,
            rows,
            source,
            plans,
            verdict,
            run.stopped,
            memo,
            lambda name, data: _store(run, f"{name}-{n}.csv", data),
        )
    else:
        candidates, clocks, reports = _standard(
            run, puzzles, current, plans, verdict, source, memo
        )
    for key, candidate in candidates.items():
        _store(run, f"{key}-{n}.csv", candidate)
    run.check()
    best, stats = santa_trials.compare(
        puzzles, current, dict(sorted(candidates.items()))
    )
    stats["stepsSaved"] = stats["before"] - stats["best"]
    repeat_ids = (
        santa_joint.repeats(puzzles, current)
        if any(santa_joint.scheduling(plans[k].get("strategy", "")) for k in candidates)
        else None
    )
    if cpp:
        stats["native"] = reports
    for key, raw in candidates.items():
        if source is not None and not cpp:
            report = reports[key]
            actual = sum(
                a < b
                for a, b in zip(
                    santa.evaluate(puzzles, raw).lengths,
                    santa.evaluate(puzzles, current).lengths,
                    strict=True,
                )
            )
            if report["accepted"] != actual or report["patches"] != sum(
                report[k]
                for k in ("invalid", "unshared", "noGain", "unallocated", "verified")
            ):
                raise ValueError("自编算法计数与回放不一致")
            run.record.setdefault("executions", []).append(
                {"round": n, "arm": key, **report.pop("execution")}
            )
            stats.setdefault("program", {})[key] = report
        if plans[key].get("strategy") in santa_joint.FAMILIES:
            stats.setdefault("rebuild", {})[key] = santa_joint.coverage(
                current, raw, plans[key]["strategy"], repeat_ids=repeat_ids
            )
            if key in reports:
                _search(
                    stats["rebuild"][key],
                    plans[key]["strategy"].partition("_")[0],
                    reports[key],
                )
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

    def measured(key):
        if cpp and key in reports:
            m = reports[key]
            return f" · 搜索 {m['searched']} 题 · 净省 {m['saved']} 步 · 收到等长 {m['receivedTies']} 题 · 保留 {m['ties']} 题"
        if source is not None and key in reports:
            return santa_lab.summary(reports[key])
        row = stats.get("rebuild", {}).get(key)
        if not row:
            return ""
        if "eligibleRows" in row:
            return (
                f" · 范围 {row['eligibleRows']} 题 · 缩短 {row['shorter']} 题"
                + _diagnosis(row)
            )
        return f" · 合法改写 {row['validRewrites']} · 缩短 {row['shorter']}"

    engine = (run.record.get("director") or {}).get("engine")
    labels = [
        f"{key} · "
        + (
            engine + (" 公开原版" if key == "A" else " Astra 改版")
            if engine
            else _label(plan)
        )
        + (" · 多解重组" if "valueBank" in run.record else "")
        + (" · 未准入" if key not in candidates else "")
        + measured(key)
        for key, plan in plans.items()
    ]
    view.rounds.append(Round(round=n, plans=labels, verdict=verdict, **stats))
    return best, stats, facts


def execute(run, puzzles, initial):
    view = run.view
    reference = santa.evaluate(puzzles, initial)
    settings = run.record.get("director") or {}
    focus = santa_director.blind_ids(settings)
    if focus and digest(initial) != settings["blind"]["sha256"]:
        raise ValueError("盲测起点摘要不符")
    bank = None if focus else santa_recall.value_bank(run, puzzles)
    if bank:
        payload = json.dumps(
            bank, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        run.record["valueBank"] = digest(payload)
    original = initial
    if focus:
        run.record.update(recall=[], priorLessons=[], resumedFrom=None)
        previous = initial
    else:
        previous = santa_recall.recall(run, puzzles, initial, reference.score)
    if previous is not initial:
        initial = previous
        reference = santa.evaluate(puzzles, initial)
    run.record["artifacts"] = {}
    cpp = bool((run.record.get("director") or {}).get("cpp"))
    peer = santa_cpp_lab.load_peer(run, puzzles, _store) if cpp and not focus else None
    if peer:
        _store(run, "example-base.csv", original)
        initial = santa.merge(puzzles, [initial, peer])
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
    if (run.record.get("director") or {}).get("netSearch"):
        profile["repeatRows"] = len(santa_joint.repeats(puzzles, initial))
    run.record.update(profile=profile, timing=[])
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
    retired = set()
    memo = novelty.Evaluations()
    for n in range(1, view.roundLimit + 1):
        run.check()
        director = run.record.get("director")
        net = bool(director and director.get("netSearch"))
        authoring = bool(director and director.get("authoring"))
        if net and (bank or (not authoring and not santa_joint.available())):
            raise ValueError("净节步搜索需要原生求解器和不带额外值的起点")
        if net and view.best < director["goalBelow"]:
            view.reason = "已达到负责人设定的目标"
            break
        scouting = bool(authoring and director.get("scouting"))
        minimum = (
            6
            if cpp
            else (
                (4 + 2 * santa_scout.needed(run.record))
                if scouting
                else (6 if director else 5)
            )
        )
        if view.callLimit - view.calls < minimum:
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
        source = None
        rows = None
        if scouting and director.get("variants"):
            rows = santa_authored.inputs(puzzles, current)
            common["profile"]["variantScreen"] = santa_variants.opportunity(rows)
        if authoring:
            context = {
                **common,
                "prior": director["brief"],
                "goalBelow": director["goalBelow"],
                "remainingCalls": view.callLimit - view.calls,
                "previousDecision": view.rounds[-1].decision if view.rounds else "",
            }
            if cpp:
                data = santa_cpp_lab.cpp.dataset(puzzles, original, peer)
                if focus:
                    data = {i: data[i] for i in focus}
                    common["profile"].update(blind=True, pairedStart=n > 1)
                design, source = santa_cpp_lab.design(
                    run, context, data, current, _ask, _store
                )
                common["profile"].update(
                    cpp=True,
                    focusRows=director.get("focusRows", len(data)),
                    peerSteps=run.record.get("peer", {}).get("steps"),
                    researchDesign={
                        k: v for k, v in design.items() if k not in ("sha256", "shape")
                    },
                )
            elif scouting:
                santa_scout.prepare(run, context, _ask, _store)
                context["remainingCalls"] = view.callLimit - view.calls
            if not cpp:
                design, source = santa_lab.design(
                    run, context, puzzles, current, _ask, _store
                )
                common["profile"].update(
                    authoring=True,
                    researchDesign={
                        "algorithm": design["mechanism"],
                        "subject": design["subject"],
                        "transform": design["transform"],
                        "comparedTo": design["comparison"],
                        "priorMethods": design["priorMethods"],
                        "difference": design["difference"],
                        "hypothesis": design["note"],
                        "falsifier": design["falsifier"],
                        "A": design["method"],
                        "B": design["engineer"],
                        "syntheticOnly": design["test"],
                    },
                )
            if scouting and not cpp:
                common["profile"]["researchDesign"]["adaptation"] = design["adaptation"]
                design["researchRound"] = run.record["reviews"][-1]["round"]
            common["history"] = [
                {
                    **row,
                    "algorithm": {
                        k: v
                        for k, v in row["algorithm"].items()
                        if k in ("mechanism", "saved")
                    },
                }
                for row in common["history"]
                if "algorithm" in row
            ][-6:]
            joint = False
            families = ["stop", "new_algorithm"]
        elif director:
            families = ["stop"]
            if joint and not net:
                families.extend(("joint", "paired"))
            if not bank and not net:
                families.extend(("classic", "synthesis"))
            if net:
                families = [
                    "stop",
                    *santa_director.directions(
                        common["history"], retired, repeat=bool(profile["repeatRows"])
                    ),
                ]
                if len(families) == 1:
                    view.round = n - 1
                    view.reason = "已测净节步方向均无收益，请引入新机制"
                    break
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
            if net:
                common["profile"]["netSearch"] = design["family"]
            joint = design["family"] in ("joint", "paired")
        if joint:
            common["profile"]["jointSearch"] = True
        elif (
            design["family"] == "synthesis"
            if design
            else santa_trials.synthesizing(common["history"])
        ):
            common["profile"]["synthesis"] = True
        if scouting:
            plans, review, verdict = santa_scout.experiment(run, common, design, _ask)
        else:
            plans = _propose(run, common, design)
            view.phase = "review"
            review = _ask(
                run,
                {role: {**common, "plans": plans} for role in ("critic", "reviewer")},
            )
            verdict = review["reviewer"]["verdict"]
        run.check()
        current, stats, facts = _evaluate(
            run, puzzles, current, plans, verdict, source, memo, rows, peer
        )
        view.phase = "decide"
        if design:
            run.record["history"][-1]["design"] = design
            view.rounds[-1].plans.insert(
                0,
                "研究设计 · " + design["note"] + " · 停止条件：" + design["falsifier"],
            )
            if cpp:
                view.rounds[-1].plans.insert(
                    0,
                    (f"隔离盲测 {len(focus)} 题 · " if focus else "")
                    + f"Astra C++20 · {design['mechanism']} · 真题 {design['sampleIds']} · 修复 {design['repairs']} 次 · {'增量修改' if design['incremental'] else '完整编写'} · 公开对照 {run.record.get('peer', {}).get('steps', '无')}",
                )
            elif authoring:
                view.rounds[-1].plans.insert(
                    0,
                    f"Astra 自编 · {design['mechanism']} · {design['sha256'][:10]} · 修复 {design['repairs']} 次 · "
                    f"合成自测 {design['test'][0]} → {design['test'][1]} · 对照 {(design.get('comparison') or {}).get('mechanism', '首次')} · {design['difference']}",
                )
        if scouting:
            view.rounds[-1].plans[:0] = [
                santa_scout.label(run.record["reviews"][-1]),
                "Astra 综合 · " + design["basis"] + " · " + design["adaptation"],
                "独立质疑 · " + review["critic"]["note"],
            ]
        decision = {
            **common,
            "plans": run.record["history"][-1]["plans"],
            "results": santa_variants.decision_stats(stats)
            if rows is not None
            else stats,
            "facts": facts,
        }
        exhausted = bool(bank) and not santa_joint.active(
            santa_recall.brief(run), profile
        )
        next_minimum = (
            4 + 2 * santa_scout.needed(run.record) if scouting and not cpp else 6
        )
        if (
            not exhausted
            and n < view.roundLimit
            and view.callLimit - view.calls >= next_minimum
        ):
            if director:
                if (
                    view.best >= director["goalBelow"]
                    and view.callLimit - view.calls > next_minimum
                ):
                    available = families[1:]
                    if net and not authoring:
                        if stats["stepsSaved"]:
                            profile["repeatRows"] = len(
                                santa_joint.repeats(puzzles, current)
                            )
                        if (
                            not stats["stepsSaved"]
                            or design["family"] in santa_joint.SCHEDULERS
                        ):
                            retired.add(design["family"])
                        available = santa_director.directions(
                            santa_recall.brief(run),
                            retired,
                            repeat=bool(profile["repeatRows"]),
                        )
                    if available:
                        decision["nextDirections"] = available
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
