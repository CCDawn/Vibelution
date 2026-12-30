"""Replay untrusted graph patches, never the author's Python, in the workbench."""

from __future__ import annotations

import ast
import csv
import io
import json
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from . import algorithm_guard, cpu, santa, santa_joint, santa_rewrite
from .channels import digest

CONTROL = {"arm": "A", "radices": [2, 3, 5, 7], "order": "asc", "reuse": True}
# The appended adapter runs under the existing networkless I3 CPU service.
# No model output is trusted as a score, execution record or file name.
_ADAPTER = """
import json, signal
def _deadline(signum,frame):
    raise TimeoutError
def _run_solver():
    signal.signal(signal.SIGPROF,_deadline)
    with open('/layout.csv') as inputs, open('/submission.csv','w') as out:
        for i,line in enumerate(inputs):
            try:
                signal.setitimer(signal.ITIMER_PROF,0.040)
                layout=json.loads(line)
                seed=layout.pop("_row",i+1)
                counts=layout.get("counts")
                patches=solve(layout,seed)
                if not isinstance(patches,list) or len(patches)>16:
                    raise ValueError
                if counts is not None:
                    valid=len(counts)==3 and all(type(v) is int and 0<=v<=10000000 for v in counts)
                    patches={"patches":patches,"counts":counts if valid else None}
                text=json.dumps(patches,separators=(',',':'),allow_nan=False)
                if len(text)>16384:
                    raise ValueError
            except Exception as error:
                signal.setitimer(signal.ITIMER_PROF,0)
                tb=error.__traceback__
                while tb.tb_next: tb=tb.tb_next
                text=json.dumps([type(error).__name__,tb.tb_lineno])
            finally:
                signal.setitimer(signal.ITIMER_PROF,0)
            print(text,file=out)
_run_solver()
"""


def canonical(source, *, predicates=False):
    if not isinstance(source, str) or len(source.encode()) > 10000:
        raise ValueError("源码超过10000字节")
    normalized = algorithm_guard.validate(source)
    # Exclude cosmetic edits, names of locals and changes to numeric constants.
    tree = ast.parse(normalized)
    for item in ast.walk(tree):
        if isinstance(item, ast.Name) and item.id not in algorithm_guard._BUILTIN_CALLS:
            item.id = "v"
        if isinstance(item, ast.arg):
            item.arg = "v"
        if isinstance(item, ast.FunctionDef):
            item.name = "f"
        if isinstance(item, ast.Constant) and type(item.value) in (int, float):
            item.value = 0
    if predicates:
        for expr in ast.walk(tree):
            if isinstance(expr, ast.BoolOp) and all(
                isinstance(v, ast.Compare) for v in expr.values
            ):
                expr.values.sort(key=ast.dump)
    return normalized, digest(ast.dump(tree).encode())


def _execute(source, layouts, stopped, seconds):
    if stopped():
        raise InterruptedError
    with tempfile.TemporaryDirectory(prefix="santa-cpu-") as folder:
        path = Path(folder)
        (path / "solver.py").write_text(
            algorithm_guard.validate(source) + _ADAPTER, encoding="utf-8"
        )
        (path / "parameters.json").write_bytes(b"{}")
        with (path / "layout.csv").open("w", encoding="ascii") as stream:
            for item in layouts:
                print(json.dumps(item, separators=(",", ":")), file=stream)
        out = path / "submission.csv"
        out.touch(mode=0o600)
        unit = "vibe-kg-" + uuid4().hex + uuid4().hex[:8] + ".service"
        cpu.launch(unit, path, cpu.Limits(seconds=seconds, memoryMiB=384))
        try:
            end = time.monotonic() + seconds + 15
            while True:
                if stopped():
                    raise InterruptedError
                state = cpu.inspect_unit(unit)
                if state.status == "done":
                    break
                if state.status != "running" or time.monotonic() > end:
                    raise ValueError("隔离执行未完成 " + state.status)
                time.sleep(0.25)
            if out.is_symlink() or not out.is_file() or out.stat().st_size > 17 << 20:
                raise ValueError("结果超过限制")
            lines = out.read_bytes().splitlines()
            if len(lines) != len(layouts) or any(len(x) > 16384 for x in lines):
                raise ValueError("结果行数或长度异常")
            return lines, {
                "unit": unit,
                "invocation": state.invocation,
                "cpuNs": state.cpu_ns,
                "peakBytes": state.peak_bytes,
            }
        finally:
            cpu.stop(unit)


def _patch(puzzle, raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 64:
        raise ValueError("patchSize")
    patch = {}
    for edge in raw:
        if not isinstance(edge, list) or len(edge) != 4:
            raise ValueError("edge")
        v, op, x, y = edge
        if (
            any(type(i) is not int or not 1 <= i <= puzzle.limit for i in (v, x, y))
            or v in puzzle.starting
            or v in patch
            or not isinstance(op, str)
            or not (
                op == "+"
                and v == x + y
                or op == "-"
                and v == x - y
                or op == "*"
                and v == x * y
                or op == "/"
                and x == v * y
            )
        ):
            raise ValueError("equation")
        patch[v] = (op, x, y)
    return patch


def fixture(text):
    if not isinstance(text, str) or len(text) > 4096:
        raise ValueError("自测题过长")
    data = json.loads(text)
    if not isinstance(data, dict) or set(data) != {"start", "targets", "steps"}:
        raise ValueError("自测题字段错误")
    starts, targets = data["start"], data["targets"]
    if not (
        isinstance(starts, list)
        and 1 <= len(starts) <= 48
        and isinstance(targets, list)
        and 2 <= len(targets) <= 32
        and all(type(x) is int and 1 <= x <= 10**18 for x in starts + targets)
        and len(set(targets)) == len(targets)
    ):
        raise ValueError("自测题输入或目标错误")
    puzzle = santa._Puzzle(starts, frozenset(targets), 10**18)
    graph = _patch(puzzle, data["steps"])
    known = set(starts)
    for v, (_, x, y) in graph.items():
        if x not in known or y not in known:
            raise ValueError("自测题依赖顺序无效")
        known.add(v)
    if not puzzle.targets <= known or len(
        santa_rewrite._reachable(graph, targets, set(starts))
    ) != len(graph):
        raise ValueError("自测题目标未覆盖或存在无用步骤")
    cell = santa_joint._allocate(puzzle, graph, targets)
    if not cell or santa._replay("test", puzzle, cell) != len(graph):
        raise ValueError("自测题分配失败")
    return ("test", puzzle, graph, cell, len(graph))


def _shared(puzzle, old, live):
    # Count distinct output ancestries, never the number of references in one.
    new = live.keys() - old.keys() - puzzle.targets
    seen = set()
    for goal in sorted(puzzle.targets):
        used = santa_rewrite._reachable(live, [goal], set(puzzle.starting)).keys() & new
        if seen & used:
            return True
        seen.update(used)
    return False


def _measure(row, live):
    key, puzzle, graph, _, length = row
    if not _shared(puzzle, graph, live):
        return "unshared", None
    if len(live) >= length or len(graph.keys() - live.keys()) <= len(
        live.keys() - graph.keys()
    ):
        return "noGain", None
    alt = santa_joint._allocate(puzzle, live, sorted(puzzle.targets))
    if not alt:
        return "unallocated", None
    if santa._replay(key, puzzle, alt) != len(live):
        raise ValueError("回放长度与有效图不符")
    return "verified", alt


def _identity(live):
    # Ignore dead code, topological ordering and symmetric operand order only.
    edges = [
        (z, op, y, x) if op in ("+", "*") and y < x else (z, op, x, y)
        for z, (op, x, y) in sorted(live.items())
    ]
    return digest(json.dumps(edges, separators=(",", ":")).encode())


def _candidate(row, patches, report, memo=None):
    key, puzzle, graph, cell, length = row
    scope = (key, digest(cell.encode())) if patches and memo is not None else None
    best = length
    for raw in patches:
        report["patches"] += 1
        try:
            patch = _patch(puzzle, raw)
            variant = graph | patch
            live = santa_rewrite._reachable(
                variant, sorted(puzzle.targets), set(puzzle.starting)
            )
        except (KeyError, RecursionError, ValueError):
            report["invalid"] += 1
            continue
        if memo is None:
            outcome, alt = _measure(row, live)
        else:
            # Allocation failures can depend on scheduling. Never discard another order.
            (outcome, alt), hit = memo.once(
                scope,
                _identity(live),
                lambda live=live: _measure(row, live),
                reusable=lambda result: (
                    result[0] != "unallocated" and len(result[1] or "") <= 8192
                ),
            )
            report["duplicates"] = report.get("duplicates", 0) + int(hit)
        report[outcome] += 1
        if outcome == "noGain" and len(live) >= length:
            detail = "equalLength" if len(live) == length else "longer"
            report[detail] = report.get(detail, 0) + 1
        if alt and len(live) < best:
            best, cell = len(live), alt
    report["accepted"] += int(best < length)
    return cell, best


def experiment(rows, source, config, stopped, *, probe=False, memo=None, indices=None):
    layouts = [
        dict(
            config,
            start=p.starting,
            targets=sorted(p.targets),
            limit=p.limit,
            steps=[[v, *edge] for v, edge in graph.items()],
        )
        for _, p, graph, _, _ in rows
    ]
    if indices is not None:
        for layout, index in zip(layouts, indices, strict=True):
            layout.update(_row=index + 1, counts=[0, 0, 0])
    lines, execution = _execute(source, layouts, stopped, 12 if probe else 65)
    report = dict.fromkeys(
        (
            "patches",
            "invalid",
            "unshared",
            "noGain",
            "unallocated",
            "verified",
            "accepted",
            "errors",
        ),
        0,
    )
    result = []
    for row, line in zip(rows, lines, strict=True):
        if stopped():
            raise InterruptedError
        try:
            patches = json.loads(line)
            if indices is not None and isinstance(patches, dict):
                counts = patches.get("counts")
                if (
                    isinstance(counts, list)
                    and len(counts) == 3
                    and all(type(v) is int and 0 <= v <= 10_000_000 for v in counts)
                ):
                    report["instrumented"] = report.get("instrumented", 0) + 1
                    for name, count in zip(
                        ("matched", "constructed", "predicted"), counts, strict=True
                    ):
                        report[name] = report.get(name, 0) + count
                        report[name + "Rows"] = report.get(name + "Rows", 0) + int(
                            count > 0
                        )
                patches = patches.get("patches")
        except (ValueError, RecursionError):
            patches = None
        if (
            not isinstance(patches, list)
            or len(patches) > 16
            or (patches and isinstance(patches[0], str))
        ):
            report["errors"] += 1
            if (
                isinstance(patches, list)
                and len(patches) == 2
                and patches[0]
                in (
                    "TimeoutError",
                    "ValueError",
                    "IndexError",
                    "KeyError",
                    "TypeError",
                    "NameError",
                    "AttributeError",
                    "ZeroDivisionError",
                    "UnboundLocalError",
                    "RecursionError",
                    "OverflowError",
                    "MemoryError",
                    "AssertionError",
                )
                and type(patches[1]) is int
                and 0 < patches[1] < 10000
            ):
                report.setdefault("firstError", f"{patches[0]} line {patches[1]}")
            patches = []
        result.append(_candidate(row, patches, report, memo))
    return result, report, execution


def inputs(puzzles, current):
    parsed = santa._puzzles(puzzles, practice=False)
    rows = [
        (k, parsed[k], santa_rewrite._values(parsed[k], cell), cell, n)
        for k, cell, n in santa._programs(parsed, current, santa._SCORED_IDS)
    ]
    return rows


def encode(rows, result):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(santa._PROGRAM_HEADER)
    for row, (cell, _) in zip(rows, result, strict=True):
        writer.writerow((row[0], cell))
    return output.getvalue().encode()


def run(puzzles, current, source, config, stopped, evidence, memo=None):
    start = time.monotonic_ns()
    rows = inputs(puzzles, current)
    result, report, execution = experiment(rows, source, config, stopped, memo=memo)
    evidence.update(report, execution=execution)
    return encode(rows, result), [start, time.monotonic_ns()]
