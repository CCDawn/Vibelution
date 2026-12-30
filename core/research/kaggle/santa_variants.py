"""Apply a single authored program to admitted settings and screened siblings."""

import ast
import time
from collections import Counter

from core.research.autonomy import variants

from . import santa
from . import santa_authored as lab
from .channels import digest


def opportunity(rows):
    """Cheap necessary structure for removing two intermediates, not a score."""
    eligible = leaves = direct = 0
    for _, p, graph, _, _ in rows:
        if len(p.targets) < 2:
            continue
        internal = graph.keys() - p.targets
        uses = Counter(v for _, x, y in graph.values() for v in {x, y})
        eligible += len(internal) >= 2
        leaves += sum(uses[v] == 1 for v in internal) >= 2
        direct += (
            sum(
                any(x in internal and uses[x] == 1 for x in graph[t][1:])
                for t in p.targets
                if t in graph
            )
            >= 2
        )
    return {
        "rows": len(rows),
        "twoTargetsWithPrivateParent": direct,
        "twoInternal": eligible,
        "twoSingleUse": leaves,
    }


def failure(report):
    if report["verified"]:
        return "回放通过"
    if report["errors"]:
        return "执行异常"
    if not report["patches"]:
        return (
            variants.diagnose(
                {
                    "结构未命中": report.get("matched"),
                    "未构造共享值": report.get("constructed"),
                    "预计无净省": report.get("predicted"),
                }
            )
            or "未输出补丁"
        )
    return (
        variants.diagnose(
            {
                "图无效": report["patches"] - report["invalid"],
                "未跨目标共享": report["noGain"] + report["unallocated"],
                "无净省": report["unallocated"],
            }
        )
        or "分配失败"
    )


def evaluate(puzzles, rows, source, plans, verdict, stopped, memo, store):
    parent = digest(source.encode())
    controls = {
        k: {**{field: v[field] for field in lab.CONTROL if field != "arm"}, "arm": k}
        for k, v in plans.items()
        if verdict in ("both", k)
    }
    fields = {
        x.value
        for x in ast.walk(ast.parse(source))
        if isinstance(x, ast.Constant) and isinstance(x.value, str)
    }

    def alternatives(plan):
        for key in (
            ("radices", "reuse", "order")
            if plan["arm"] == "A"
            else ("reuse", "order", "radices")
        ):
            if key not in fields:
                continue
            if key == "radices":
                values = plan[key]
                yield (
                    key,
                    values[:-1]
                    if len(values) > 1
                    else values + [3 if values == [2] else 2],
                )
            elif key == "reuse":
                yield key, not plan[key]
            else:
                yield key, "desc" if plan[key] == "asc" else "asc"

    def measure(indices, plan, probe):
        start = time.monotonic_ns()
        sample = [rows[i] for i in indices]
        result, counts, execution = lab.experiment(
            sample, source, plan, stopped, probe=probe, memo=memo, indices=indices
        )
        end = time.monotonic_ns()
        return result, counts, dict(execution, timing=[start, end], rows=len(sample))

    def screen(plan):
        n = min(64, len(rows))
        _, counts, receipt = measure([i * len(rows) // n for i in range(n)], plan, True)
        signal = counts["verified"] + counts["unallocated"] + counts["noGain"]
        return signal > 0, dict(counts, stage=failure(counts), execution=receipt)

    results = variants.batch(
        controls,
        alternatives,
        screen=screen,
        evaluate=lambda plan: measure(range(len(rows)), plan, False),
        stopped=stopped,
    )
    candidates, clocks, reports = {}, {}, {}
    for key in controls:
        runs, timings, observations = [], [], []
        total = Counter()
        for (arm, axis), (plan, pilot, full) in results.items():
            if key != arm:
                continue
            item = {"axis": axis, "value": plan.get(axis)}
            if pilot:
                timings.append(pilot["execution"]["timing"])
                runs.append(dict(pilot.pop("execution"), axis=axis, phase="screen"))
                item["screen"] = pilot
            if full:
                cells, counts, execution = full
                timings.append(execution["timing"])
                runs.append(dict(execution, axis=axis, phase="full"))
                raw = lab.encode(rows, cells)
                score = santa.evaluate(puzzles, raw)
                observations.append(raw)
                total.update({k: v for k, v in counts.items() if type(v) is int})
                item.update(stage=failure(counts), counts=counts, score=score.score)
                store(f"{key}-{'child' if axis else 'control'}", raw)
            reports.setdefault(key, {"variants": []})["variants"].append(item)
        merged = santa.merge(puzzles, observations)
        replay = santa.evaluate(puzzles, merged)
        baseline = {row[0]: row[-1] for row in rows}
        total["accepted"] = sum(
            n < baseline[k]
            for k, n in zip(santa._SCORED_IDS, replay.lengths, strict=True)
        )
        reports[key].update(total, execution={"parent": parent, "jobs": runs})
        clocks[key] = [min(t[0] for t in timings), max(t[1] for t in timings)]
        candidates[key] = merged
    return candidates, clocks, reports


def decision_stats(stats):
    """Keep the decision prompt small, keeping detailed rows in the run only."""
    summaries = {}
    for arm, item in stats.get("program", {}).items():
        results = []
        for v in item["variants"]:
            counts = v.get("counts") or v["screen"]
            results.append(
                {
                    "axis": v["axis"] or "control",
                    "value": v["value"],
                    "fullScore": v.get("score"),
                    "stage": v.get("stage") or counts["stage"],
                    "reportedRows": [
                        counts.get(k)
                        for k in ("matchedRows", "constructedRows", "predictedRows")
                    ],
                }
            )
        summaries[arm] = {
            k: item.get(k, 0)
            for k in (
                "patches",
                "duplicates",
                "invalid",
                "unshared",
                "equalLength",
                "longer",
                "noGain",
                "unallocated",
                "errors",
                "accepted",
            )
        }
        summaries[arm]["variants"] = results
    return {
        **stats,
        "program": summaries,
        "interpretation": "fullScore为空仅抽样64题，reportedRows为程序自报结构/构造/预省题数，仅供诊断。仅以逐题复算为准。",
    }
