"""Independent local check of the Squares in Squares v20 CSV and objective.

The solver supplies only CSV bytes. Never run notebook code or use a score
from the solver. A missing whole puzzle gets the grid penalty. Refuse to
promote malformed or uncertain puzzles, even if Kaggle would penalize them.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import re
from collections import defaultdict
from decimal import Context, Decimal, localcontext
from fractions import Fraction
from functools import lru_cache
from typing import Literal, TypeVar

from pydantic import BaseModel, ConfigDict

SLUG = "squares-in-squares"
METRIC_VERSION = 20
SOURCE_SHA256 = "d269f24b02d5f33fbd2149f76b83414b3b446be4d02776560e04631af3365ccf"
EVALUATOR = "squares-v20-local-1"
PUZZLES = range(1, 1001)
MAX_ROWS = sum(PUZZLES)
MAX_BYTES = 64 * 1024 * 1024
_HEADER = ["id", "n", "square_id", "x", "y", "angle"]
_LITERAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
_MARGIN = 1e-10
_Scalar = TypeVar("_Scalar", float, Decimal)


class CandidateError(ValueError):
    """The file cannot become a local baseline."""


class Evaluation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    csvSha256: str
    evaluator: str = EVALUATOR
    source: Literal["local"] = "local"
    direction: Literal["minimize"] = "minimize"
    score: float
    rows: int
    accepted: int
    missing: int
    invalid: Literal[0] = 0
    # Position n - 1. None means that the grid penalty was used.
    sides: tuple[float | None, ...]


def _number(text: str, limit: int, line: int) -> float:
    if len(text) > 100 or not _LITERAL.fullmatch(text):
        raise CandidateError(f"第 {line} 行数值格式无效")
    value = float(text)
    if not math.isfinite(value) or abs(value) > limit:
        raise CandidateError(f"第 {line} 行数值超出范围")
    # Bound exact rational work on decimal coordinates close to contact.
    if "e" in text.lower() and abs(int(text.lower().split("e")[1])) > 300:
        raise CandidateError(f"第 {line} 行超出本地可复核精度")
    return value


class _Square:
    __slots__ = ("cos", "raw", "sin", "x", "y")

    def __init__(self, row: list[str], line: int):
        self.raw = row
        self.x = _number(row[0], 10000, line)
        self.y = _number(row[1], 10000, line)
        angle = _number(row[2], 100, line)
        self.cos = math.cos(angle)
        self.sin = math.sin(angle)


def _gap(
    dx: _Scalar,
    dy: _Scalar,
    ca: _Scalar,
    sa: _Scalar,
    cb: _Scalar,
    sb: _Scalar,
) -> _Scalar:
    # Separating axis test along both local axes of each unit square.
    # Their combined projected half-width is identical on all four axes.
    radius = (1 + abs(ca * cb + sa * sb) + abs(sa * cb - ca * sb)) / 2
    return (
        max(
            abs(dx * ca + dy * sa),
            abs(dx * sa - dy * ca),
            abs(dx * cb + dy * sb),
            abs(dx * sb - dy * cb),
        )
        - radius
    )


@lru_cache(maxsize=128)
def _rotation(angle: str) -> tuple[Decimal, Decimal]:
    # Only called in the 100-digit context below. Reduce |angle| <= 100
    # to < 1 so alternating series remainders are bounded by the next term.
    x = Decimal(angle) / 128
    factor = -x * x
    c = dc = Decimal(1)
    s = ds = x
    for k in range(2, 102, 2):
        dc *= factor / (k * (k - 1))
        ds *= factor / (k * (k + 1))
        c, s = c + dc, s + ds
        if max(abs(dc), abs(ds)) < Decimal("1e-100"):
            break
    for _ in range(7):
        c, s = c * c - s * s, 2 * c * s
    return c, s


def _check_pair(n: int, a: _Square, b: _Square) -> None:
    gap = _gap(a.x - b.x, a.y - b.y, a.cos, a.sin, b.cos, b.sin)
    if gap > _MARGIN:
        return
    if gap >= -_MARGIN:
        if a.sin or b.sin or Decimal(a.raw[2]) or Decimal(b.raw[2]):
            with localcontext(Context(prec=100)):
                dx, dy = (Decimal(a.raw[i]) - Decimal(b.raw[i]) for i in (0, 1))
                refined = _gap(dx, dy, *_rotation(a.raw[2]), *_rotation(b.raw[2]))
                # Leave guard digits for rotation, cancellation and projection.
                if abs(refined) < Decimal("1e-70"):
                    raise CandidateError(f"第 {n} 题旋转接触无法确认，需要独立复核")
                if refined > 0:
                    return
        # Exact contact on a grid is valid. Do not round a small overlap away.
        elif any(abs(Fraction(a.raw[i]) - Fraction(b.raw[i])) >= 1 for i in (0, 1)):
            return
    raise CandidateError(f"第 {n} 题存在方块重叠")


def _side(n: int, squares: dict[int, _Square]) -> float:
    if len(squares) != n:
        raise CandidateError(f"第 {n} 题应有 {n} 行，实际 {len(squares)} 行")
    cells: dict[tuple[int, int], list[_Square]] = defaultdict(list)
    xmin = ymin = math.inf
    xmax = ymax = -math.inf
    for a in squares.values():
        r = (abs(a.cos) + abs(a.sin)) / 2
        xmin, xmax = min(xmin, a.x - r), max(xmax, a.x + r)
        ymin, ymax = min(ymin, a.y - r), max(ymax, a.y + r)
        # Centers of intersecting squares are at most sqrt(2) apart.
        i, j = math.floor(a.x / 2), math.floor(a.y / 2)
        for col in range(i - 1, i + 2):
            for row in range(j - 1, j + 2):
                for b in cells.get((col, row), ()):
                    if abs(a.x - b.x) <= 1.415 and abs(a.y - b.y) <= 1.415:
                        _check_pair(n, a, b)
        cells[i, j].append(a)
    return max(xmax - xmin, ymax - ymin)


def evaluate(data: bytes) -> Evaluation:
    if len(data) > MAX_BYTES:
        raise CandidateError("候选超过本地评分大小限制")
    groups: dict[int, dict[int, _Square]] = defaultdict(dict)
    ids = set()
    try:
        reader = csv.reader(
            io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline=""),
            strict=True,
        )
        if next(reader, None) != _HEADER:
            raise CandidateError("候选列应为 id,n,square_id,x,y,angle")
        for line, row in enumerate(reader, 2):
            if len(row) != 6 or not all(re.fullmatch("[0-9]{1,6}", v) for v in row[:3]):
                raise CandidateError(f"第 {line} 行列数或编号无效")
            index, n, sid = map(int, row[:3])
            if index >= MAX_ROWS or index in ids or n not in PUZZLES:
                raise CandidateError(f"第 {line} 行 id 重复或题号、编号越界")
            if sid >= n or sid in groups[n]:
                raise CandidateError(f"第 {n} 题 square_id 重复或越界")
            ids.add(index)
            groups[n][sid] = _Square([v.strip() for v in row[3:]], line)
    except (UnicodeError, csv.Error) as exc:
        raise CandidateError("候选文件应为 UTF-8 CSV") from exc
    if not ids or max(ids) != len(ids) - 1:
        raise CandidateError("候选不能为空，id 必须从 0 连续编号")
    sides = tuple(_side(n, groups[n]) if n in groups else None for n in PUZZLES)
    score = sum(
        (side if side is not None else math.ceil(math.sqrt(n))) / math.sqrt(n) - 1
        for n, side in enumerate(sides, 1)
    )
    return Evaluation(
        csvSha256=hashlib.sha256(data).hexdigest(),
        score=score,
        rows=len(ids),
        accepted=len(groups),
        missing=len(PUZZLES) - len(groups),
        sides=sides,
    )
