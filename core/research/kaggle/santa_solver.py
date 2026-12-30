"""Deterministic calculator-program search for Santa scored puzzles."""

from __future__ import annotations

import csv
import io
import json
from collections import Counter, OrderedDict

from . import santa

_Recipe = dict[int, tuple[str, int, int]]


def _direct(value: int, known: set[int]) -> _Recipe:
    for a in sorted(known):
        b = value - a
        if b in known:
            return {value: ("+", a, b)}
        b = value + a
        if b in known:
            return {value: ("-", b, a)}
        b, remainder = divmod(value, a)
        if not remainder and b in known:
            return {value: ("*", a, b)}
        b = value * a
        if b in known:
            return {value: ("/", b, a)}
    return {}


def _small(value: int, known: set[int], steps: _Recipe) -> None:
    """Build a radix or digit from available constants and binary steps."""
    if value in known or value in steps:
        return
    if value == 1:
        seed = min(known)
        steps[1] = ("/", seed, seed)
        return

    half, odd = divmod(value, 2)
    # Nearby constants can shorten a digit without setting up a new binary chain.
    if odd and value + 1 in known:
        _small(1, known, steps)
        steps[value] = ("-", value + 1, 1)
    elif value - 1 in known or value - 1 in steps:
        _small(1, known, steps)
        steps[value] = ("+", value - 1, 1)
    else:
        _small(half, known, steps)
        if odd:
            if value - 1 not in steps:
                steps[value - 1] = ("+", half, half)
            _small(1, known, steps)
            steps[value] = ("+", value - 1, 1)
        else:
            steps[value] = ("+", half, half)


def _radix(value: int, base: int, signed: bool, known: set[int], limit: int) -> _Recipe:
    digits: list[tuple[int, int]] = []
    prefix = value
    while prefix >= base and prefix not in known:
        quotient, digit = divmod(prefix, base)
        if (
            signed
            and digit
            and (quotient + 1) * base <= limit
            and (digit * 2 > base or quotient + 1 in known)
        ):
            quotient += 1
            digit -= base
        digits.append((quotient, digit))
        prefix = quotient

    steps: _Recipe = {}
    _small(prefix, known, steps)
    for prefix, digit in reversed(digits):
        product = prefix * base
        result = product + digit
        if result in known or result in steps:
            continue
        if product not in known and product not in steps:
            if base == 2:
                steps[product] = ("+", prefix, prefix)
            elif prefix == 1:
                _small(base, known, steps)
            else:
                _small(base, known, steps)
                steps[product] = ("*", prefix, base)
        if digit:
            _small(abs(digit), known, steps)
            steps[result] = ("+" if digit > 0 else "-", product, abs(digit))
    return steps


def _best_recipe(
    value: int, known: set[int], limit: int, radices: tuple[int, ...]
) -> _Recipe:
    if direct := _direct(value, known):
        return direct

    # Try the nearest available value on either side, including previous targets.
    lower = max((n for n in known if n < value), default=0)
    upper = min((n for n in known if n > value), default=0)
    choices = [(value, None)]
    for anchor in (lower, upper):
        if anchor and (gap := abs(value - anchor)) < value:
            direct = _direct(gap, known)
            if direct:
                direct[value] = (
                    ("+", anchor, gap) if anchor < value else ("-", anchor, gap)
                )
                return direct
            choices.append((gap, anchor))

    best: _Recipe | None = None
    for goal, anchor in choices:
        for base in radices:
            for signed in (False, True):
                steps = _radix(goal, base, signed, known, limit)
                if anchor and value not in steps:
                    steps[value] = (
                        ("+", anchor, goal) if anchor < value else ("-", anchor, goal)
                    )
                if best is None or len(steps) < len(best):
                    best = steps
                    if len(best) == 2:  # The one-instruction search was exhaustive.
                        return best
    assert best is not None
    return best


class _Program:
    def __init__(self, starting: list[int]) -> None:
        self.starting = set(starting)
        self.live: OrderedDict[int, int] = OrderedDict()
        for index, value in enumerate(starting):
            self.live.setdefault(value, index)
        self.free = sorted(set(range(santa._REGISTERS)) - set(self.live.values()))
        self.instructions: list[tuple[str, int, int, int]] = []

    def clear_temporaries(self) -> None:
        for value in tuple(self.live):
            if value not in self.starting:
                self.free.append(self.live.pop(value))

    def emit(self, steps: _Recipe, missing: set[int]) -> bool:
        uses = Counter(source for _, a, b in steps.values() for source in (a, b))
        for value, (op, a, b) in steps.items():
            uses[a] -= 1
            uses[b] -= 1
            if value in self.live:
                self.live.move_to_end(value)
                missing.discard(value)
                continue
            left, right = self.live[a], self.live[b]
            self.live.move_to_end(a)
            self.live.move_to_end(b)
            if self.free:
                dest = self.free.pop()
            else:
                evict = next((n for n in self.live if not uses[n]), None)
                if evict is None:
                    return False
                dest = self.live.pop(evict)
            self.live[value] = dest
            self.instructions.append((op, left, right, dest))
            missing.discard(value)
        return True


def _candidate(
    puzzle: santa._Puzzle,
    radices: tuple[int, ...],
    order: str,
    reuse: bool,
    sample_length: int,
) -> str | None:
    program = _Program(puzzle.starting)
    missing = set(puzzle.targets) - program.starting
    if len(missing) >= sample_length or (missing and not program.live):
        return None

    # The evaluator requires the targets' original order to be strictly increasing.
    for value in sorted(missing, reverse=order == "desc"):
        if value not in missing:
            continue
        if not reuse:
            program.clear_temporaries()
        steps = _best_recipe(value, set(program.live), puzzle.limit, radices)
        if not program.emit(steps, missing):
            return None
        if len(program.instructions) + len(missing) >= sample_length:
            return None
    return json.dumps(program.instructions, separators=(",", ":"))


def solve(
    puzzles: bytes, sample: bytes, plan: dict, *, bank=None, evidence=None
) -> bytes:
    """Produce one fully replayable arm. Joint trials also expose legal ties."""
    from . import (
        santa_joint,
        santa_relink,
        santa_rewrite,
        santa_shared,
        santa_synthesis,
    )

    trees = ()
    if plan.get("strategy") == "synthesize":
        if set(plan) != {"strategy", "rules"}:
            raise ValueError("unexpected synthesis controls")
        trees = santa_synthesis.compile_rules(plan["rules"])
        radices, order, reuse = (), "desc", True
    else:
        radices = plan.get("radices")
        order = plan.get("order")
        reuse = plan.get("reuse")
        if (
            not isinstance(radices, (list, tuple))
            or not 1 <= len(radices) <= 6
            or any(type(base) is not int or not 2 <= base <= 32 for base in radices)
            or len(set(radices)) != len(radices)
            or order not in ("asc", "desc", "given")
            or type(reuse) is not bool
        ):
            raise ValueError(
                "expected 1..6 distinct radices in 2..32, a target order, and boolean reuse"
            )

    strategy = plan.get("strategy", "radix")
    if strategy not in (
        "radix",
        "splice",
        "scale",
        "synthesize",
        "pool",
        "relink",
        *santa_joint.FAMILIES,
    ):
        raise ValueError("unknown search strategy")
    bases = tuple(radices)
    parsed = santa._puzzles(puzzles, practice=False)
    baseline = {
        puzzle_id: (cell, length)
        for puzzle_id, cell, length in santa._programs(
            parsed, sample, santa._SCORED_IDS
        )
    }
    # Deterministic work across the full set, independent of machine load.
    if bank is not None:
        santa_joint.validate_bank(parsed, bank)
        if strategy not in ("joint", "bridge"):
            raise ValueError("多解实验仅支持长程序重构")
    selected = {
        k
        for k, (cell, n) in baseline.items()
        if santa_joint.selected(n, strategy)
        and (bank is None or k in bank)
        and (
            not santa_joint.scheduling(strategy)
            or santa_joint.repeated(parsed[k], cell, n)
        )
    }
    long_count = len(selected)
    trials = min(1200, 400_000 // max(1, long_count))
    if santa_joint.scheduling(strategy):
        trials = max(1, 1024 // max(1, long_count))
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(santa._PROGRAM_HEADER)
    for puzzle_id in santa._SCORED_IDS:
        puzzle = parsed[puzzle_id]
        cell, length = baseline[puzzle_id]
        if strategy in santa_joint.FAMILIES:
            # Expose equal-length alternatives to the paired trial. The merge
            # always keeps the incumbent on ties. Never publish an invalid row.
            if puzzle_id in selected:
                extra = {"values": bank[puzzle_id]} if bank is not None else {}
                if evidence is not None:
                    extra["evidence"] = evidence
                alt = santa_joint.candidate(puzzle, cell, plan, trials=trials, **extra)
                if alt and santa._replay(puzzle_id, puzzle, alt) <= length - (
                    strategy in santa_joint.EXCHANGES
                ):
                    cell = alt
                    if evidence is not None:
                        evidence["accepted"] += 1
            writer.writerow((puzzle_id, cell))
            continue
        if strategy in ("splice", "synthesize"):
            candidate = santa_rewrite.splice(
                puzzle, cell, bases, order, reuse, trees=trees
            )
        elif strategy == "relink":
            candidate = santa_relink.candidate(
                puzzle, cell, bases, order, reuse, length
            )
        elif strategy == "pool":
            candidate = santa_shared.candidate(puzzle, bases, order, reuse, length)
        elif strategy == "scale":
            candidate = santa_rewrite.scale(puzzle, bases, order, reuse, length)
        else:
            candidate = _candidate(puzzle, bases, order, reuse, length)
        if candidate is not None:
            try:
                if santa._replay(puzzle_id, puzzle, candidate) < length:
                    cell = candidate
            except ValueError:
                # The sample has already passed the same replay for this row.
                pass
        writer.writerow((puzzle_id, cell))
    return output.getvalue().encode("utf-8")
