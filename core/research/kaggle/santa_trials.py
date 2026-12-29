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


def directions(history, *, long_programs=False, public=False, joint=False):
    """Blind briefs share measurements but no other author's live proposal."""
    from core.research.autonomy import experience, quality

    if joint:
        return {
            "method": "优先 joint。重排多个目标的依赖关系，选择扰动宽度以减少跨目标重复。",
            "engineer": "优先 bridge。用新的共享中间值连接不同目标的计算路径，尝试联合替换。",
        }
    if synthesizing(history):
        return {
            "method": "分支型。依次填左右子式和合并操作，格式 (x①x)③(x②x)。",
            "engineer": "链式。依次填三个操作，格式 ((x①x)②x)③x。也可提交完整链式后缀表达式改变结合顺序。",
        }
    methods = ["splice", "scale", "radix"]
    if public or long_programs:
        offered = (
            ["relink", "splice", "pool", "radix"]
            if public
            else ["pool", "radix", "splice", "scale"]
        )
        methods = quality.allocate_pair(
            offered,
            [
                (row["plan"].get("strategy", "radix"), row.get("unique", row["gain"]))
                for row in history
            ],
        )
    elif history and history[-1]["plan"].get("strategy") == "synthesize":
        methods = ["radix", "splice", "scale"]
    elif history:
        # A small positive gain must not permanently starve the third family.
        recent = history[-2:]
        measured = [
            {"candidate": row["plan"].get("strategy", "radix")} for row in recent
        ]
        gains = {
            item["candidate"]: row.get("unique", row["gain"])
            for item, row in zip(measured, recent, strict=True)
        }
        methods.sort(key=lambda name: -gains.get(name, 0))
        methods = quality.prefer_unseen(methods, measured, str)
    return {
        role: f"优先 {experience.alternatives(methods, i)[0]}。"
        + "寻找该方法能独有改进的题，注意未覆盖的长程序。"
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
