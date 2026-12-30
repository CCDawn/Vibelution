"""Reconstruct a whole multi-output DAG. Only the bundled source is compiled."""

from __future__ import annotations

import ctypes as ct
import functools
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from random import Random

from scripts.windowless_subprocess import no_window_subprocess_kwargs

from . import santa, santa_rewrite
from .santa_solver import _Program

NET = {
    "exchange": "单值替换",
    "linked": "串联双值",
    "split": "独立双值",
    "schedule": "去重重排",
    "cut": "可替代性筛选",
    "frontier": "多路径排程",
    "complement": "互补双值",
    "pressure": "峰值修复",
    "cone": "固定出口逆推",
}
METRICS = {
    "cone": (
        "regions",
        "single",
        "balanced",
        "serial",
        "matched",
        "blocked",
        "oneNew",
        "feasible",
    ),
    "complement": (
        "pairPool",
        "screened",
        "passed",
        "witnesses",
        "unreachable",
        "unused",
        "noGain",
        "feasible",
    ),
    "pressure": (
        "initialPeak",
        "firstOverflow",
        "initialBlocked",
        "bestPeak",
        "bestBlocked",
        "moves",
        "edgeChanges",
        "bestFirstOverflow",
    ),
}
BANDS = {"long": "长程序", "short": "短程序"}
ORDERS = {"forward": "正向", "backward": "逆向"}


SCHEDULERS = {
    "schedule": ORDERS,
    "pressure": {"move": "移动指令", "rewire": "移动并改写"},
    "frontier": {"local": "靠近原序", "pressure": "低占用"},
}


def scheduling(strategy):
    return strategy.partition("_")[0] in SCHEDULERS


def bands(name):
    return SCHEDULERS.get(name, BANDS)


EXCHANGES = tuple(f"{name}_{band}" for name in NET for band in bands(name))
FAMILIES = ("joint", "bridge", *EXCHANGES)


def selected(length, strategy):
    if strategy in EXCHANGES and scheduling(strategy):
        return 1 <= length <= 320
    if strategy in EXCHANGES and strategy.endswith("_short"):
        return 1 <= length <= 128
    return eligible(length)


def available():
    return (
        sys.platform == "linux"
        and Path("/usr/bin/g++").is_file()
        and Path(__file__).with_suffix(".cpp").is_file()
        and Path(__file__).with_name("santa_exchange.hpp").is_file()
        and Path(__file__).with_name("santa_pressure.hpp").is_file()
        and Path(__file__).with_name("santa_cones.hpp").is_file()
    )


def active(history, profile):
    """After four unproductive trials let the existing planner change direction."""
    return bool(profile.get("jointRows")) and not (
        len(history) >= 4
        and all(
            row["plan"].get("strategy") in FAMILIES and not row["gain"]
            for row in history[-4:]
        )
    )


def eligible(length):
    return 128 < length <= 320


def validate_bank(puzzles, rows):
    if not isinstance(rows, dict) or not rows or not rows.keys() <= puzzles.keys():
        raise ValueError("未知的联合重构题目")
    for key, values in rows.items():
        if (
            not isinstance(values, list)
            or len(values) > 256
            or any(
                type(v) is not int or not 1 <= v <= puzzles[key].limit for v in values
            )
            or values != sorted(set(values))
        ):
            raise ValueError("联合重构值超出范围")


def repeated(puzzle, cell, length):
    return 1 <= length <= 320 and len(santa_rewrite._values(puzzle, cell)) < length


def repeats(puzzles, raw):
    parsed = santa._puzzles(puzzles, practice=False)
    return {
        key
        for key, cell, n in santa._programs(parsed, raw, santa._SCORED_IDS)
        if repeated(parsed[key], cell, n)
    }


def coverage(before, after, strategy="joint", *, repeat_ids=None):
    """Both arms have already passed full replay. Never count a fallback as a rewrite."""

    def rows(raw):
        return {
            key: cell
            for key, (cell,) in santa._rows(
                raw, santa._PROGRAM_HEADER, santa._SCORED_IDS, "submission"
            )
        }

    prior = rows(before)
    changed = shorter = scoped = 0
    for key, cell in rows(after).items():
        if cell == prior[key] and strategy not in EXCHANGES:
            continue
        length = len(json.loads(prior[key]))
        allowed = selected(length, strategy)
        if scheduling(strategy):
            allowed = allowed and key in repeat_ids
        scoped += allowed
        if cell == prior[key]:
            continue
        new = len(json.loads(cell))
        if not allowed or new > length or (strategy in EXCHANGES and new == length):
            raise ValueError("联合重写超出范围")
        changed += 1
        shorter += new < length
    result = {"validRewrites": changed, "shorter": shorter}
    if strategy in EXCHANGES:
        result["eligibleRows"] = scoped
    return result


@functools.cache
def _native():
    if not available():
        raise ValueError("长程序联合重写需要 Linux 工作进程和本机编译器")
    with tempfile.TemporaryDirectory(prefix="santa-joint-") as directory:
        target = Path(directory) / "joint.so"
        subprocess.run(
            [
                "/usr/bin/g++",
                "-std=c++17",
                "-O3",
                "-fPIC",
                "-shared",
                str(Path(__file__).with_suffix(".cpp")),
                "-o",
                str(target),
            ],
            check=True,
            env={"PATH": "/usr/bin:/bin"},
            timeout=25,
            **no_window_subprocess_kwargs(),
        )
        rebuild = ct.CDLL(str(target)).rebuild
        ptr = ct.POINTER(ct.c_int64)
        rebuild.argtypes = [
            ptr,
            ct.c_int,
            ct.c_int,
            ct.c_int64,
            ct.POINTER(ct.c_int),
            ct.c_int,
            ct.c_int,
            ct.c_int,
            ptr,
            ct.c_int,
            ptr,
            ptr,
        ]
        rebuild.restype = ct.c_int
        return rebuild


def _allocate(puzzle, graph, goals):
    for steps in (santa_rewrite._reachable(graph, goals, set(puzzle.starting)), graph):
        program = _Program(puzzle.starting)
        if program.emit(steps, set(goals)):
            return json.dumps(program.instructions, separators=(",", ":"))
    return None


def _frontier(puzzle, graph, plan, trials):
    """Beam over completed subsets. Equal subsets have identical future liveness."""
    nodes = list(graph)
    bits = {v: 1 << i for i, v in enumerate(nodes)}
    parents = [set(graph[v][1:]) for v in nodes]
    needs = [sum(bits.get(src, 0) for src in pair) for pair in parents]
    users = {v: 0 for v in set(nodes) | set(puzzle.starting)}
    for i, pair in enumerate(parents):
        for src in pair:
            users[src] |= 1 << i
    consumers = [tuple(users[src] for src in pair) for pair in parents]
    ready = sum(1 << i for i, m in enumerate(needs) if not m)
    peak = sum(bool(users[src]) for src in set(puzzle.starting))
    width = min(trials, 128 + min(sum(plan["radices"]), 128))
    local = plan["strategy"] == "frontier_local"
    descending = plan["order"] == "desc"
    beam = {0: (peak, ready, ())}
    for step in range(len(nodes)):
        options = {}
        for done, (used, available, path) in beam.items():
            while available:
                bit = available & -available
                available ^= bit
                updated = done | bit
                if updated in options:
                    continue
                i = bit.bit_length() - 1
                retired = sum(not (mask & ~updated) for mask in consumers[i])
                # Even a final target requires a destination for this instruction.
                if used - retired >= santa._REGISTERS:
                    continue
                count = used - retired + bool(users[nodes[i]])
                drift = updated.bit_length() - step - 1
                cost = (drift, count) if local else (count, drift)
                if plan["reuse"]:
                    cost += (-retired,)
                options[updated] = (cost, count, done, bit)
        if not options:
            return None
        advanced = {}
        # Only compute new ready sets and save paths for retained states.
        for mask in sorted(
            options, key=lambda m: (options[m][0], -m if descending else m)
        )[:width]:
            _, count, done, bit = options[mask]
            _, ready, path = beam[done]
            i = bit.bit_length() - 1
            ready ^= bit
            extra = users[nodes[i]]
            while extra:
                nxt = extra & -extra
                extra ^= nxt
                if not needs[nxt.bit_length() - 1] & ~mask:
                    ready |= nxt
            advanced[mask] = (count, ready, (*path, i))
        beam = advanced
    steps = {nodes[i]: graph[nodes[i]] for i in beam[(1 << len(nodes)) - 1][2]}
    program = _Program(puzzle.starting)
    if program.emit(steps, set(puzzle.targets)):
        return json.dumps(program.instructions, separators=(",", ":"))
    return None


def _schedule(puzzle, graph, plan, trials):
    """List scheduling on the deduplicated DAG. Backward builds from its sinks."""
    backward = plan["strategy"] == "schedule_backward"
    parents = {v: set(edge[1:]) for v, edge in graph.items()}
    children = {v: set() for v in graph.keys() | set(puzzle.starting)}
    for v, sources in parents.items():
        for src in sources:
            children[src].add(v)
    deps, next_nodes = (children, parents) if backward else (parents, children)
    rank = {v: i for i, v in enumerate(graph)}
    rng = Random(str(sorted(plan["radices"])))
    for attempt in range(min(128, trials)):
        pending = {v: len(deps[v] & graph.keys()) for v in graph}
        ready = {v for v in graph if not pending[v]}
        uses = {v: len(cs) for v, cs in children.items()}
        live = set() if backward else set(puzzle.starting)
        order = []
        weight = (2 if plan["reuse"] else 1) * (attempt % 5)
        noise = attempt // 5

        def priority(
            v, live=live, uses=uses, weight=weight, noise=noise, width=1 + attempt % 8
        ):
            if backward:
                delta = len(parents[v] - live) - int(v in live)
            else:
                delta = int(bool(uses[v])) - sum(uses[x] == 1 for x in parents[v])
            return (
                weight * delta + noise * rng.random(),
                (-rank[v] if backward else rank[v]) // width,
                -v if plan["order"] == "desc" else v,
            )

        while ready:
            v = min(ready, key=priority)
            ready.remove(v)
            order.append(v)
            if backward:
                live.discard(v)
                live.update(parents[v])
            else:
                for src in parents[v]:
                    uses[src] -= 1
            for node in next_nodes[v]:
                if node in pending:
                    pending[node] -= 1
                    if not pending[node]:
                        ready.add(node)
        if backward:
            order.reverse()
        program = _Program(puzzle.starting)
        if len(order) == len(graph) and program.emit(
            {v: graph[v] for v in order}, set(puzzle.targets)
        ):
            return json.dumps(program.instructions, separators=(",", ":"))
    return None


def _collect(report, family, counters, found):
    for key, value in zip(METRICS[family], counters, strict=True):
        if key in ("initialPeak", "bestPeak"):
            report[key] = max(report[key], value)
        elif key in ("firstOverflow", "bestFirstOverflow"):
            report[key] = report[key] or value
        else:
            report[key] += value
    if family == "pressure":
        report["feasible"] += int(found)


def candidate(puzzle, cell, plan, *, trials=128, values=(), evidence=None):
    """Input has passed replay. Shared values are interned before constructing edges."""
    if values:
        validate_bank({0: puzzle}, {0: values})
    family = plan["strategy"].partition("_")[0]
    if evidence is not None:
        if not evidence:
            evidence.update(
                dict.fromkeys(
                    (
                        *METRICS[family],
                        "rows",
                        "feasible",
                        "allocated",
                        "unallocated",
                        "accepted",
                    ),
                    0,
                )
            )
        evidence["rows"] += 1
    starts = list(dict.fromkeys(puzzle.starting))
    descending = plan["order"] == "desc"
    goals = sorted(puzzle.targets, reverse=descending)
    graph = santa_rewrite._values(puzzle, cell)
    if not starts or not 1 <= len(graph) <= 320:
        return None
    live = santa_rewrite._reachable(graph, goals, set(starts))
    if scheduling(plan["strategy"]):
        if values or len(graph) >= len(json.loads(cell)):
            return None
        live = {v: graph[v] for v in graph if v in live}
        if family != "pressure":
            search = _frontier if family == "frontier" else _schedule
            return search(puzzle, live, plan, trials)
        if not live:
            return None
    if len(live) < len(graph) and plan["strategy"] not in EXCHANGES:
        return _allocate(puzzle, live, goals)
    index = {n: i for i, n in enumerate(starts)}
    rows = [field for value in starts for field in (value, 0, 0, 0, 0)]
    for n, (op, a, b) in live.items():
        rows.extend((n, int(n in puzzle.targets), index[a], index[b], ord(op)))
        index[n] = len(index)
    widths = sorted(plan["radices"])
    flags = int(plan["reuse"]) | (2 if plan["strategy"] == "bridge" else 0)
    if plan["strategy"] in EXCHANGES:
        if values:
            raise ValueError("净节步替换使用当前程序自有值")
        if family == "pressure":
            flags |= (24 if plan["strategy"] == "pressure_move" else 28) | (
                2 if descending else 0
            )
        else:
            flags |= {
                "exchange": 4,
                "linked": 8,
                "split": 12,
                "cut": 16,
                "complement": 20,
                "cone": 32,
            }[family]
    counters = (ct.c_int64 * 8)()
    result = (ct.c_int64 * (4 * len(live)))()
    count = _native()(
        (ct.c_int64 * len(rows))(*rows),
        len(index),
        len(starts),
        puzzle.limit,
        (ct.c_int * len(widths))(*widths),
        len(widths),
        flags,
        trials,
        (ct.c_int64 * len(values))(*values),
        len(values),
        result,
        counters,
    )
    if not 0 <= count <= len(live):
        raise ValueError("联合重构结果超出范围")
    if evidence is not None:
        _collect(evidence, family, counters, count > 0)
    if not count:
        return None
    variant = {}
    for i in range(count):
        value, op, a, b = result[4 * i : 4 * i + 4]
        variant[value] = (chr(op), a, b)
    if family == "pressure":
        program = _Program(puzzle.starting)
        alt = (
            json.dumps(program.instructions, separators=(",", ":"))
            if program.emit(variant, set(goals))
            else None
        )
    else:
        alt = _allocate(puzzle, variant, goals)
    if evidence is not None:
        evidence["allocated" if alt else "unallocated"] += 1
    return alt
