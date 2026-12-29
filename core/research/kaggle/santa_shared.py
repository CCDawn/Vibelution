"""Bounded, exact search with a common dictionary across targets in one puzzle."""

import json
from math import log2

from .santa import _REGISTERS
from .santa_solver import _Program, _small


def _dictionary(live, limit):
    """Index values requiring a single step. Live values always win."""
    atoms = dict.fromkeys(live)
    values = sorted(live)
    for i, a in enumerate(values):
        for b in values[: i + 1]:
            if a + b <= limit:
                atoms.setdefault(a + b, ("+", a, b))
            if a != b:
                atoms.setdefault(a - b, ("-", a, b))
            if a * b <= limit:
                atoms.setdefault(a * b, ("*", a, b))
            if a % b == 0:
                atoms.setdefault(a // b, ("/", a, b))
    return atoms


def _reduce(n, live, atoms, limit):
    """Choose a smaller subgoal by bits removed per extra instruction."""
    best = 0
    move = None
    for a in sorted(live, reverse=True):
        gap = abs(n - a)
        if gap and gap < n:
            if gap in atoms:
                return gap, 1, a if n > a else -a
            rate = log2(n / gap) if 2 * gap <= n else 0
            if rate > best:
                best, move = rate, (gap, 1, a if n > a else -a)
        if a < 2 or a >= n:
            continue
        q, r = divmod(n, a)
        if not r and q in atoms:
            return q, a, 0
        for child, digit in ((q, r), (q + 1, r - a)):
            if digit and (abs(digit) not in atoms or n - digit > limit):
                continue
            cost = 1 + bool(digit) + (digit != 0 and abs(digit) not in live)
            if child in atoms and cost <= 2:
                return child, a, digit
            rate = log2(n / child) / cost
            if rate > best:
                best, move = rate, (child, a, digit)
    return move


def _recipe(target, live, limit):
    atoms = _dictionary(live, limit)
    path = []
    n = target
    while n not in atoms:
        link = _reduce(n, live, atoms, limit)
        if not link:
            return None
        child, base, digit = link
        path.append((n, child, base, digit))
        n = child
    steps = {}
    if atoms[n]:
        steps[n] = atoms[n]
    for result, child, base, digit in reversed(path):
        product = child * base
        if base != 1 and product not in live:
            steps.setdefault(product, ("*", child, base))
        if digit:
            if atoms[abs(digit)]:
                steps.setdefault(abs(digit), atoms[abs(digit)])
            op = "+" if digit > 0 else "-"
            args = (
                (abs(digit), product)
                if base == 1 and digit < 0
                else (product, abs(digit))
            )
            steps.setdefault(result, (op, *args))
    return steps


def candidate(puzzle, bases, order, reuse, bound):
    program = _Program(puzzle.starting)
    missing = set(puzzle.targets) - program.starting
    if not missing or not program.live or len(missing) >= bound:
        return None
    kit = tuple(dict.fromkeys(x for x in (1, 2, *bases) if x <= puzzle.limit))
    for goal in sorted(missing, reverse=order == "desc"):
        if goal not in missing:
            continue
        seeds = {}
        for x in kit:
            _small(x, program.live, seeds)
        if not program.emit(seeds, missing):
            return None
        if goal in missing:
            live = set(program.live)
            if not reuse:
                live.intersection_update((*kit, *puzzle.targets, *puzzle.starting))
            recipe = _recipe(goal, live, puzzle.limit)
            if not recipe or not program.emit(recipe, missing):
                return None
        if len(program.instructions) + len(missing) >= bound:
            return None
    return json.dumps(_trim(program.instructions, puzzle), separators=(",", ":"))


def _trim(instructions, puzzle):
    """Keep first hits and their register dependencies, even across overwrites."""
    from operator import add, floordiv, mul, sub

    ops = {"+": add, "-": sub, "*": mul, "/": floordiv}
    registers = list(puzzle.starting) + [None] * (_REGISTERS - len(puzzle.starting))
    goals = set(puzzle.targets).difference(puzzle.starting)
    required = set()
    for i, (op, a, b, dest) in enumerate(instructions):
        value = registers[dest] = ops[op](registers[a], registers[b])
        if value in goals:
            required.add(i)
            goals.remove(value)
    keep = []
    live = set()
    for i in reversed(range(len(instructions))):
        _, a, b, dest = instructions[i]
        if dest in live or i in required:
            keep.append(instructions[i])
            live.discard(dest)
            live.update((a, b))
    return keep[::-1]
