"""Try replacing two private intermediates with one shared arithmetic result."""

import json

from .santa_rewrite import _reachable, _values
from .santa_solver import _direct, _Program


def _needs(value, pivot, limit):
    """Enumerate one missing operand in a final instruction."""
    if value > pivot:
        yield value - pivot, "+"
    elif pivot > value:
        yield pivot - value, "reverse"
    if value + pivot <= limit:
        yield value + pivot, "-"
    if value % pivot == 0:
        yield value // pivot, "*"
    if value * pivot <= limit:
        yield value * pivot, "/"


def _render(graph, goals, start, limit):
    program = _Program(start)
    ordered = _reachable(graph, goals, set(start))
    if len(ordered) < limit and program.emit(ordered, set(goals)):
        return json.dumps(program.instructions, separators=(",", ":"))
    return None


def candidate(puzzle, cell, bases, order, reuse, bound):
    """Only consider donors outside both cuts, so the rebuild stays acyclic."""
    if not 3 <= bound <= 320:
        return None
    start = set(puzzle.starting)
    goals = sorted(puzzle.targets, reverse=order == "desc")
    graph = _reachable(_values(puzzle, cell), goals, start)
    if len(graph) < bound:
        trimmed = _render(graph, goals, puzzle.starting, bound)
        if trimmed:
            return trimmed
    users = {v: set() for v in graph}
    ancestors = dict.fromkeys(start, 0)
    flags = {v: 1 << i for i, v in enumerate(graph)}
    for n, (_, a, b) in graph.items():
        ancestors[n] = flags[n] | ancestors[a] | ancestors[b]
        for x in (a, b):
            if x in users:
                users[x].add(n)
    values = sorted(ancestors, key=lambda v: (v not in bases, v))
    alternatives = {}
    tried = 0
    for cut, children in users.items():
        if cut in puzzle.targets or len(children) != 1:
            continue
        child = next(iter(children))
        mask = flags[cut]
        for a in values:
            if ancestors[a] & mask or (not reuse and a not in start and a not in bases):
                continue
            for v, op in _needs(child, a, puzzle.limit):
                if v in ancestors:
                    continue
                edge = ("-", a, v) if op == "reverse" else (op, v, a)
                if v not in alternatives:
                    alternatives[v] = (mask, a, child, edge)
                    continue
                other, donor, target, recipe = alternatives[v]
                banned = mask | other
                if child == target or (ancestors[donor] | ancestors[a]) & banned:
                    continue
                if (ancestors[child] & other) or (ancestors[target] & mask):
                    continue
                allowed = {x for x in values if not ancestors[x] & banned}
                step = _direct(v, allowed)
                if step:
                    candidate_graph = {**graph, **step, child: edge, target: recipe}
                    result = _render(candidate_graph, goals, puzzle.starting, bound)
                    if result:
                        return result
                tried += 1
                if tried >= 64:
                    return None
    return None
