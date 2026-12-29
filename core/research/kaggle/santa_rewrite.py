"""Bounded local rewrites of already replayed calculator programs."""

import json
import math
from operator import add, floordiv, mul, sub

from . import santa
from .santa_solver import _best_recipe, _direct, _Program


def _values(puzzle, cell):
    registers = puzzle.starting + [0] * (santa._REGISTERS - len(puzzle.starting))
    graph = {}
    operators = {"+": add, "-": sub, "*": mul, "/": floordiv}
    for op, i, j, k in json.loads(cell):
        a, b = registers[i], registers[j]
        value = registers[k] = operators[op](a, b)
        if value not in puzzle.starting:
            graph.setdefault(value, (op, a, b))
    return graph


def _reachable(graph, goals, starting):
    # Insertion order may change when a later, independent constant is reused.
    ordered = {}

    def visit(n):
        if n in starting or n in ordered:
            return
        op, a, b = graph[n]
        visit(a)
        visit(b)
        ordered[n] = (op, a, b)

    for goal in goals:
        visit(goal)
    return ordered


def _shortcut(n, known, bases, limit):
    # Reverse the final instruction, then solve the intermediate in one step.
    for a in sorted(known, key=lambda x: (x not in bases, x)):
        for v, op in ((n - a, "+"), (n + a, "-"), (n * a, "/"), (n // a, "*")):
            if v <= 0 or v > limit or v == n or (op == "*" and v * a != n):
                continue
            step = _direct(v, known)
            if step:
                return {**step, n: (op, v, a)}
    return None


def splice(puzzle, cell, bases, order, reuse, *, trees=()):
    """Try a shorter replacement using only values independent of the cut."""
    from . import santa_synthesis

    if cell.count("[") > 129:
        return None
    start = set(puzzle.starting)
    goals = sorted(puzzle.targets, reverse=order == "desc")
    graph = _reachable(_values(puzzle, cell), goals, start)
    for n in list(graph)[:: -1 if order == "desc" else 1]:
        if n not in graph:
            continue
        # All ancestors with consumers outside this cut remain required.
        kept = _reachable(graph, goals, start | {n})
        if len(graph) - len(kept) < (4 if trees else 2):
            continue
        known = start.copy()
        for value, (_, a, b) in graph.items():
            if not reuse and value == n:
                break
            if value in kept and a in known and b in known:
                known.add(value)
        if trees:
            alt = santa_synthesis.search(n, known, puzzle.limit, trees)
        else:
            alt = _direct(n, known)
            if not alt and len(graph) - len(kept) >= 3:
                alt = _shortcut(n, known, bases, puzzle.limit)
        if alt:
            if trees:
                # Do not redefine a live operand in terms of itself. A descendant
                # of the cut, however, must be replaced by the independent edge.
                alt = {v: edge for v, edge in alt.items() if v not in known}
            graph = _reachable({**kept, **alt}, goals, start)
    program = _Program(puzzle.starting)
    if program.emit(graph, set(goals)):
        return json.dumps(program.instructions, separators=(",", ":"))
    return None


def scale(puzzle, bases, order, reuse, length):
    """Build a common factor once and express related targets as small multiples."""
    goals = sorted(set(puzzle.targets) - set(puzzle.starting), reverse=order == "desc")
    if not 2 <= len(goals) <= 16 or not puzzle.starting:
        return None
    g = math.gcd(*goals)
    if g < 2 or max(goals) // g > 1024:
        return None
    program = _Program(puzzle.starting)
    missing = set(goals)
    for n in [g, *goals]:
        if n in program.live or (n != g and n not in missing):
            continue
        known = set(program.live)
        recipe = _direct(n, known) if reuse else {}
        if not recipe and n == g:
            recipe = _best_recipe(g, known, puzzle.limit, bases)
        elif not recipe:
            if g not in known:
                return None
            k = n // g
            if k not in known:
                recipe = _best_recipe(k, known, puzzle.limit, bases)
            recipe.setdefault(n, ("*", g, k))
        if not program.emit(recipe, missing) or len(program.instructions) >= length:
            return None
    if not missing:
        return json.dumps(program.instructions, separators=(",", ":"))
    return None
