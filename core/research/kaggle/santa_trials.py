"""Santa calculator experiments. Only aggregate statistics are shown to authors."""

from __future__ import annotations

import csv
import io
import json
import random
from collections import Counter

from . import santa

PROXY_VERSION = "synthetic-20261228-v1"


def proxy() -> tuple[bytes, bytes]:
    """Deterministic, non-competition puzzles with a simple binary reference."""
    rng = random.Random(20261228)
    inputs, outputs = io.StringIO(), io.StringIO()
    data, ref = csv.writer(inputs), csv.writer(outputs)
    data.writerow(["id", "starting_values", "targets", "value_limit", "registers"])
    ref.writerow(["id", "program"])
    for i in range(1, 1001):
        key = f"scored_{i:04d}"
        width = rng.randrange(18, 50)
        count = 2 + i % 4
        seed = rng.randrange(1 << (width - 1), 1 << width)
        if i % 3 == 0:
            targets = {seed + rng.randrange(1, 8192) for _ in range(count)}
        elif i % 3 == 1:
            targets = {seed * rng.randint(2, 47) for _ in range(count)}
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
    return sorted(plan["radices"]), plan["order"] == "desc", plan["reuse"]


def directions(history):
    """Give authors complementary aims, including marginal wins after merging."""
    tried = {v for row in history for p in row["plans"].values() for v in p["radices"]}
    untried = sorted(set(range(2, 33)) - tried)
    gains = [
        (row["unique"][key], row["plans"][key])
        for row in history
        for key in row["unique"]
    ]
    best = max(gains, key=lambda pair: pair[0]) if gains else None
    method = "优先尝试小基数和低成本常量，关注长目标的平均指令数。"
    if best and best[0]:
        method = f"沿独立节省 {best[0]} 步的方案 {best[1]} 改变一项参数。"
    if history and history[-1]["improved"] == 0:
        method = "上轮组合停滞，改换目标顺序和中间值复用策略。"
    return {
        "method": method,
        "engineer": (
            "探索不同的基数集合和已存中间值，优先补足另一条路线未改善的题。"
            f"未测试的基数有 {untried}。"
        ),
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
