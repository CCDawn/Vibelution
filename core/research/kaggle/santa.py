"""Local replay of Kaggle Santa 2026 calculator programs."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from typing import NamedTuple

SLUG = "santa-2026"
EVALUATOR = "santa-2026-local-1"

_REGISTERS = 48
_MAX_VALUE = 10**18
_MAX_INSTRUCTIONS = 4096
_MAX_CELL_BYTES = 128 * 1024
_SCORED_IDS = tuple(f"scored_{i:04d}" for i in range(1, 1001))
_PRACTICE_IDS = tuple(f"practice_{i:04d}" for i in range(1, 201))
_PROGRAM_HEADER = ["id", "program"]
_PUZZLE_HEADER = ["id", "starting_values", "targets", "value_limit", "registers"]
_PRACTICE_HEADER = [*_PUZZLE_HEADER, "family", "design_tier", "lower_bound"]
_DECIMAL = re.compile(r"[0-9]{1,19}")


@dataclass(frozen=True, slots=True)
class Evaluation:
    score: int
    rows: int
    csvSha256: str
    lengths: tuple[int, ...]


class _Puzzle(NamedTuple):
    starting: list[int]
    targets: frozenset[int]
    limit: int


def _bounded_lines(stream: io.TextIOWrapper, columns: int) -> Iterator[str]:
    # Allow CSV quote doubling while bounding even a malformed record with many columns.
    limit = 2 * columns * _MAX_CELL_BYTES + 32
    while line := stream.readline(limit + 1):
        if len(line) > limit:
            raise ValueError("CSV line too long")
        yield line


def _rows(
    data: bytes,
    header: list[str],
    ids: tuple[str, ...],
    label: str,
) -> Iterator[tuple[str, list[str]]]:
    missing = set(ids)
    try:
        with io.TextIOWrapper(
            io.BytesIO(data), encoding="utf-8-sig", newline=""
        ) as stream:
            reader = csv.reader(_bounded_lines(stream, len(header)), strict=True)
            if next(reader, None) != header:
                raise ValueError(f"{label}: expected columns {','.join(header)}")
            for row in reader:
                if len(row) != len(header):
                    raise ValueError(
                        f"{label}: wrong column count at line {reader.line_num}"
                    )
                puzzle_id, *cells = row
                if puzzle_id not in missing:
                    raise ValueError(
                        f"{label}: unknown or duplicate ID at line {reader.line_num}"
                    )
                missing.remove(puzzle_id)
                yield puzzle_id, cells
    except (UnicodeError, csv.Error) as exc:
        raise ValueError(f"{label}: invalid UTF-8 CSV ({exc})") from exc
    if missing:
        raise ValueError(
            f"{label}: missing {len(missing)} IDs, starting with {min(missing)}"
        )


def _json_integer(text: str) -> int:
    # Avoid unbounded integer conversion regardless of the interpreter's digit limit.
    if len(text.removeprefix("-")) > 19:
        raise ValueError("JSON integer too long")
    return int(text)


def _json_array(text: str, context: str) -> list:
    try:
        value = json.loads(text, parse_int=_json_integer)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{context}: invalid JSON") from exc
    if not isinstance(value, list):
        raise ValueError(f"{context}: expected a JSON array")  # noqa: TRY004 (invalid file)
    return value


def _decimal(text: str, context: str) -> int:
    if not _DECIMAL.fullmatch(text):
        raise ValueError(f"{context}: expected a decimal integer")
    return int(text)


def _puzzles(data: bytes, *, practice: bool) -> dict[str, _Puzzle]:
    ids = _PRACTICE_IDS if practice else _SCORED_IDS
    header = _PRACTICE_HEADER if practice else _PUZZLE_HEADER
    puzzles = {}
    for puzzle_id, cells in _rows(data, header, ids, "puzzles"):
        start, target, cap, registers, *metadata = cells
        limit = _decimal(cap, f"{puzzle_id} value_limit")
        if not 1 <= limit <= _MAX_VALUE:
            raise ValueError(f"{puzzle_id}: value_limit outside 1..10^18")
        if _decimal(registers, f"{puzzle_id} registers") != _REGISTERS:
            raise ValueError(f"{puzzle_id}: expected {_REGISTERS} registers")
        starting = _json_array(start, f"{puzzle_id} starting_values")
        targets = _json_array(target, f"{puzzle_id} targets")
        if len(starting) > _REGISTERS or any(
            type(v) is not int or not 1 <= v <= limit for v in starting
        ):
            raise ValueError(f"{puzzle_id}: invalid starting values")
        if any(type(v) is not int or not 1 <= v <= limit for v in targets):
            raise ValueError(f"{puzzle_id}: invalid targets")
        if any(a >= b for a, b in pairwise(targets)):
            raise ValueError(f"{puzzle_id}: targets must be strictly increasing")
        target_set = frozenset(targets)
        if practice:
            family, tier, lower_bound = metadata
            if family not in {
                "independent",
                "shared",
                "multiplicative",
                "mixed",
                "tiny",
            }:
                raise ValueError(f"{puzzle_id}: invalid family")
            if tier not in {"hard", "medium", "easy"}:
                raise ValueError(f"{puzzle_id}: invalid design_tier")
            if _decimal(lower_bound, f"{puzzle_id} lower_bound") != len(
                target_set.difference(starting)
            ):
                raise ValueError(f"{puzzle_id}: incorrect lower_bound")
        puzzles[puzzle_id] = _Puzzle(starting, target_set, limit)
    return puzzles


def _replay(puzzle_id: str, puzzle: _Puzzle, cell: str) -> int:
    if len(cell.encode("utf-8")) > _MAX_CELL_BYTES:
        raise ValueError(f"{puzzle_id}: program exceeds 128 KiB")
    program = _json_array(cell, f"{puzzle_id} program")
    if len(program) > _MAX_INSTRUCTIONS:
        raise ValueError(
            f"{puzzle_id}: program exceeds {_MAX_INSTRUCTIONS} instructions"
        )

    # Zero is a sentinel for an undefined register because all values are positive.
    registers = puzzle.starting + [0] * (_REGISTERS - len(puzzle.starting))
    missing = set(puzzle.targets)
    missing.difference_update(puzzle.starting)
    for step, instruction in enumerate(program, 1):
        if not isinstance(instruction, list) or len(instruction) != 4:
            raise ValueError(
                f"{puzzle_id} instruction {step}: expected a four-element array"
            )
        op, left, right, dest = instruction
        if (
            type(left) is not int
            or not 0 <= left < _REGISTERS
            or type(right) is not int
            or not 0 <= right < _REGISTERS
            or type(dest) is not int
            or not 0 <= dest < _REGISTERS
        ):
            raise ValueError(f"{puzzle_id} instruction {step}: invalid register index")
        a, b = registers[left], registers[right]
        if not a or not b:
            raise ValueError(
                f"{puzzle_id} instruction {step}: undefined source register"
            )
        if op == "+":
            value = a + b
        elif op == "-":
            value = a - b
        elif op == "*":
            value = a * b
        elif op == "/":
            value, remainder = divmod(a, b)
            if remainder:
                raise ValueError(
                    f"{puzzle_id} instruction {step}: division must be exact"
                )
        else:
            raise ValueError(f"{puzzle_id} instruction {step}: unknown operator")
        if not 1 <= value <= puzzle.limit:
            raise ValueError(
                f"{puzzle_id} instruction {step}: result outside 1..value_limit"
            )
        registers[dest] = value
        missing.discard(value)

    if missing:
        raise ValueError(f"{puzzle_id}: {len(missing)} targets not covered")
    return len(program)


def _programs(
    puzzles: dict[str, _Puzzle],
    data: bytes,
    ids: tuple[str, ...],
) -> Iterator[tuple[str, str, int]]:
    for puzzle_id, (cell,) in _rows(data, _PROGRAM_HEADER, ids, "submission"):
        yield puzzle_id, cell, _replay(puzzle_id, puzzles[puzzle_id], cell)


def _evaluate(puzzles: bytes, submission: bytes, *, practice: bool) -> Evaluation:
    ids = _PRACTICE_IDS if practice else _SCORED_IDS
    parsed = _puzzles(puzzles, practice=practice)
    by_id = {
        puzzle_id: length for puzzle_id, _, length in _programs(parsed, submission, ids)
    }
    lengths = tuple(by_id[puzzle_id] for puzzle_id in ids)
    return Evaluation(
        sum(lengths), len(lengths), hashlib.sha256(submission).hexdigest(), lengths
    )


def evaluate(puzzles: bytes, submission: bytes) -> Evaluation:
    """Replay all 1,000 scored puzzles and sum their instruction counts."""
    return _evaluate(puzzles, submission, practice=False)


def evaluate_practice(puzzles: bytes, submission: bytes) -> Evaluation:
    """Replay the separate 200-puzzle practice set with the same calculator rules."""
    return _evaluate(puzzles, submission, practice=True)


def merge(puzzles: bytes, candidates: Iterable[bytes]) -> bytes:
    """Validate each complete scored candidate and keep the first shortest program per ID."""
    parsed = _puzzles(puzzles, practice=False)
    best: dict[str, tuple[int, str]] = {}
    for index, candidate in enumerate(candidates, 1):
        try:
            for puzzle_id, cell, length in _programs(parsed, candidate, _SCORED_IDS):
                current = best.get(puzzle_id)
                if current is None or length < current[0]:
                    best[puzzle_id] = (length, cell)
        except ValueError as exc:
            raise ValueError(f"candidate {index}: {exc}") from exc

    if not best:
        raise ValueError("merge requires at least one candidate")
    output = io.BytesIO()
    with io.TextIOWrapper(output, encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(_PROGRAM_HEADER)
        writer.writerows((puzzle_id, best[puzzle_id][1]) for puzzle_id in _SCORED_IDS)
        stream.flush()
        return output.getvalue()
