"""Santa calculator experiments. Only aggregate statistics are shown to authors."""

from __future__ import annotations

import csv
import io
import json
import random
from collections import Counter

from . import santa

PROXY_VERSION = "synthetic-20261228-v1"


def proxy(*, seed=20261228) -> tuple[bytes, bytes]:
    """Deterministic, non-competition puzzles with a simple binary reference."""
    rng = random.Random(seed)
    inputs, outputs = io.StringIO(), io.StringIO()
    data, ref = csv.writer(inputs), csv.writer(outputs)
    data.writerow(["id", "starting_values", "targets", "value_limit", "registers"])
    ref.writerow(["id", "program"])
    for i in range(1, 1001):
        key = f"scored_{i:04d}"
        width = rng.randrange(18, 50)
        count = 2 + i % 4
        anchor = rng.randrange(1 << (width - 1), 1 << width)
        if i % 3 == 0:
            targets = {anchor + rng.randrange(1, 8192) for _ in range(count)}
        elif i % 3 == 1:
            targets = {anchor * rng.randint(2, 47) for _ in range(count)}
        else:
            targets = {rng.randrange(10, 1 << width) for _ in range(count)}
        data.writerow([key, "[3]", json.dumps(sorted(targets)), 10**18, 48])
        program = [["/", 0, 0, 1]]
        for n in sorted(targets):
            source = 1
            for bit in bin(n)[3:]:
                program.append(["+", source, source, 2])
                source = 2
                if bit == "1":
                    program.append(["+", 2, 1, 2])
        ref.writerow([key, json.dumps(program, separators=(",", ":"))])
    return inputs.getvalue().encode(), outputs.getvalue().encode()


def profile(puzzles, reference):
    parsed = santa._puzzles(puzzles, practice=False)
    counts = Counter(len(p.targets) for p in parsed.values())
    return {
        "rows": reference.rows,
        "steps": reference.score,
        "worstSteps": max(reference.lengths),
        "targetsPerPuzzle": sorted(counts.items())[:12],
        "largestTargetDigits": max(
            len(str(max(p.targets, default=1))) for p in parsed.values()
        ),
        "registers": 48,
    }


def signature(plan):
    if plan.get("strategy") == "synthesize":
        from .santa_synthesis import compile_rules

        return "synthesize", compile_rules(plan["rules"])
    method = (plan.get("strategy", "radix"), plan["order"] == "desc", plan["reuse"])
    return method, tuple(sorted(plan["radices"]))


def synthesizing(history):
    from core.research.autonomy.exploration import stalled

    if not history:
        return False
    generated = history[-1]["plan"].get("strategy") == "synthesize"
    return not generated if stalled(history) else generated


def directions(history):
    """Blind briefs share measurements but no other author's live proposal."""
    from core.research.autonomy import experience

    if synthesizing(history):
        return {
            "method": "分支型。每条严格按 xx?xx?? 组成，两边分别计算一次再合并。? 各自换成一个运算符。优先三至四条。避开历史规则。",
            "engineer": "链式。可用 xx?x?x? 或 xxx??x? 或 xxxx???，每个 ? 独立换成一个运算符。根节点须有一侧是 x。优先三至四条。避开历史规则。",
        }
    methods = ["splice", "scale", "radix"]
    if history and history[-1]["plan"].get("strategy") == "synthesize":
        methods = ["radix", "splice", "scale"]
    elif history and history[-1]["plan"].get("strategy") == "scale":
        methods = ["scale", "splice", "radix"]
    return {
        role: f"优先 {experience.alternatives(methods, i)[0]}。"
        + (
            "检验局部替换或共享因子是否节省指令。"
            if i == 0
            else "寻找另一机制能独有改进的题。"
        )
        + "历史 gain 为相对此前对照节省的步数，unique 为独有节省。避开历史等价方案及其基数子集或超集。"
        for i, role in enumerate(("method", "engineer"))
    }


def compare(puzzles, current, candidates):
    """Require complete replays before promotion; ties retain the incumbent."""
    before = santa.evaluate(puzzles, current)
    results = {k: santa.evaluate(puzzles, v) for k, v in candidates.items()}
    best = santa.merge(puzzles, [current, *candidates.values()])
    report = santa.evaluate(puzzles, best)
    unique = dict.fromkeys(results, 0)
    overlap = improved = 0
    for i, base in enumerate(before.lengths):
        lengths = {k: v.lengths[i] for k, v in results.items()}
        shortest = min([base, *lengths.values()])
        if report.lengths[i] != shortest:
            raise ValueError("Santa merge replay mismatch")
        improved += shortest < base
        overlap += sum(n < base for n in lengths.values()) > 1
        for key in lengths:
            without = min([base, *(n for k, n in lengths.items() if k != key)])
            unique[key] += without - shortest
    return best, {
        "a": results["A"].score if "A" in results else None,
        "b": results["B"].score if "B" in results else None,
        "before": before.score,
        "best": report.score,
        "improved": improved,
        "overlap": overlap,
        "unique": unique,
        "csvSha256": report.csvSha256,
    }
