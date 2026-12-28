"""Bounded, deterministic Squares experiments for the isolated CPU solver."""

from __future__ import annotations

import inspect
import math
import random
from itertools import product

from .squares import _gap

EPS = 2e-8
_ROUTES = {
    "corner": "四角围绕菱形，再用轴对齐条带扩展。检验角部插入能否压缩平方数加一。",
    "diagonal": "沿主对角线错开两个网格三角区，在缝内铺一列或多列旋转方块。",
    "oblique": "用斜率 1:2 的贯通斜带调整接触序列，比较带宽、相位和两侧平移量。",
    "compress": "保持角度和邻接关系，交替沿两条轴做整体压缩，寻找可消除的空隙。",
    "align": "刚性旋转已有拼图，搜索使最大投影最短的容器方向。",
    "reinsert": "移除撑开最长边的一个方块，在余下拼图的空隙重新选择位置和朝向。",
    "sibling": "从接近题号的紧凑布局逐个去掉限制边长的方块，探索已有解在邻题的迁移。",
    "portfolio": "合并角部和两种斜带构造，逐题选最短边，再尝试旋转、压缩及邻题迁移。",
}
_FIXED = ("diagonal", "oblique", "portfolio")
_LOCAL_MAX = 128


def catalog() -> dict[str, str]:
    return dict(_ROUTES)


def targets(route: str) -> list[int]:
    if route not in _ROUTES:
        raise ValueError("未知 Squares 配方")
    if route == "corner":
        return [k * k + 1 for k in range(2, 32)]
    if route in {"diagonal", "oblique"}:
        return [
            n
            for n in range(6, 1001)
            if 1 <= n - math.isqrt(n - 1) ** 2 <= math.isqrt(n - 1)
        ]
    if route == "reinsert":
        return list(range(2, 101))
    if route == "sibling":
        return list(range(2, 1000))
    if route == "portfolio":
        return sorted(set(targets("diagonal")) | set(range(1, _LOCAL_MAX + 1)))
    return list(range(1, _LOCAL_MAX + 1))


def fixed(round_number: int) -> str:
    if not 1 <= round_number <= len(_FIXED):
        raise ValueError("固定对照轮次应为 1 至 3")
    return _FIXED[round_number - 1]


def _shape(x, y, angle):
    c, s = math.cos(angle), math.sin(angle)
    return x, y, c, s, (abs(c) + abs(s)) / 2


def _bounds(shapes):
    return (
        min(x - r for x, y, c, s, r in shapes),
        max(x + r for x, y, c, s, r in shapes),
        min(y - r for x, y, c, s, r in shapes),
        max(y + r for x, y, c, s, r in shapes),
    )


def _side(shapes):
    left, right, bottom, top = _bounds(shapes)
    return max(right - left, top - bottom)


def _clear(shapes):
    cells = {}
    for x, y, c, s, _ in shapes:
        i, j = math.floor(x / 2), math.floor(y / 2)
        for col in range(i - 1, i + 2):
            for row in range(j - 1, j + 2):
                for xx, yy, cc, ss in cells.get((col, row), ()):
                    dx, dy = x - xx, y - yy
                    if (
                        abs(dx) <= 1.415
                        and abs(dy) <= 1.415
                        and _gap(dx, dy, c, s, cc, ss) <= 1e-9
                    ):
                        return False
        cells.setdefault((i, j), []).append((x, y, c, s))
    return True


def _center(poses):
    left, right, bottom, top = _bounds([_shape(*p) for p in poses])
    cx, cy = (left + right) / 2, (bottom + top) / 2
    return [(x - cx, y - cy, a) for x, y, a in poses]


def _corner(k):
    width = 2 + math.sqrt(0.5) + 4 * EPS
    pitch = 1 + EPS
    outer = (0.5, width - 0.5)
    poses = [(x, y, 0) for x, y in product(outer, repeat=2)]
    poses.append((width / 2, width / 2, math.pi / 4))
    for i, j in product(range(k), range(k - 2)):
        poses.append((0.5 + i * pitch, width + 0.5 + EPS + j * pitch, 0))
    for i, j in product(range(k - 2), range(2)):
        poses.append((width + 0.5 + EPS + i * pitch, 0.5 + j * pitch, 0))
    return poses


def _band(k, c, s, lanes, extra, phase):
    """Place oriented rows in a strip between two displaced parts of a grid."""
    shift = extra / (2 * max(c, s))
    pitch = 1 + EPS
    half = ((k - 1) * pitch + 1 + extra) / 2
    rotated_radius = (c + s) / 2
    strip_radius = lanes * pitch / 2
    offsets = [(i - (k - 1) / 2) * pitch for i in range(k)]
    poses = []
    for x, y in product(offsets, repeat=2):
        normal = c * y - s * x - phase
        if abs(normal) + shift >= strip_radius + rotated_radius + EPS:
            direction = math.copysign(shift, normal)
            poses.append((x - s * direction, y + c * direction, 0))
    reach = half - rotated_radius - EPS
    for lane in range(lanes):
        v = phase + (lane - (lanes - 1) / 2) * pitch
        low = max((-reach + s * v) / c, (-reach - c * v) / s)
        high = min((reach + s * v) / c, (reach - c * v) / s)
        count = math.floor((high - low) / pitch) + 1
        for i in range(count):
            u = (low + high) / 2 + (i - (count - 1) / 2) * pitch
            poses.append((c * u - s * v, s * u + c * v, math.atan2(s, c)))
    return poses


def _bands(k, mode):
    if mode == "diagonal":
        c = s = math.sqrt(0.5)
        # Pick the minimum shift that retains the given grid diagonal.
        for cut, lanes in ((1, 1), (2, 2), (3, 3), (3, 4), (4, 5), (5, 7)):
            extra = lanes * c + 1 - cut + 12 * EPS
            if 0 < extra < 1:
                yield _band(k, c, s, lanes, extra, 0)
    else:
        c, s = 2 / math.sqrt(5), 1 / math.sqrt(5)
        for lanes, phase in product(range(1, 9), (0, s / 2)):
            # Shift until the next grid diagonal just clears the strip.
            clearance = lanes * (1 + EPS) / 2 + (c + s) / 2
            step = s * (1 + EPS)
            parity = ((k - 1) / 2 + phase / step) % 1
            first = math.floor(clearance / step - parity)
            for level in (first, first - 1):
                extra = 2 * c * (clearance - (level + parity) * step + 4 * EPS)
                if 0 < extra < 1:
                    yield _band(k, c, s, lanes, extra, phase)


def _reshape(poses, fx, fy, rotation=0):
    c, s = math.cos(rotation), math.sin(rotation)
    return [
        (
            fx * (c * x - s * y),
            fy * (s * x + c * y),
            (a + rotation + math.pi / 4) % (math.pi / 2) - math.pi / 4,
        )
        for x, y, a in poses
    ]


def _compress(poses):
    poses = _reshape(poses, 1 + EPS, 1 + EPS)
    shapes = [_shape(*p) for p in poses]
    if not _clear(shapes):
        return poses
    left, right, bottom, top = _bounds(shapes)
    order = (0, 1) if right - left >= top - bottom else (1, 0)
    for axis in order:
        low, high = 0.5, 1
        for _ in range(16):
            factor = (low + high) / 2
            trial = _reshape(
                poses, factor if axis == 0 else 1, factor if axis == 1 else 1
            )
            if _clear([_shape(*p) for p in trial]):
                high = factor
            else:
                low = factor
        poses = _reshape(poses, high if axis == 0 else 1, high if axis == 1 else 1)
    return poses


def _align(poses):
    def rotated(rotation):
        return _reshape(poses, 1 + EPS, 1 + EPS, rotation)

    def side(rotation):
        return _side([_shape(*p) for p in rotated(rotation)])

    step = math.pi / 32
    angle = min((i * step for i in range(-8, 9)), key=side)
    for _ in range(16):
        step /= 2
        angle = min((angle, angle - step, angle + step), key=side)
    return rotated(angle)


def _contacts(shapes, radius, low, high, axis, center):
    values = {low, high, center}
    for shape in shapes:
        value, r = shape[axis], shape[4]
        values.update((value, value - r - radius - EPS, value + r + radius + EPS))
    inside = sorted(v for v in values if low <= v <= high)
    if len(inside) <= 13:
        return inside
    return [inside[i * (len(inside) - 1) // 12] for i in range(13)]


def _reinsert(poses, rng):
    # Dilation allows exact contacts in the starting grid to survive serialization.
    poses = _reshape(poses, 1 + EPS, 1 + EPS)
    shapes = [_shape(*p) for p in poses]
    left, right, bottom, top = _bounds(shapes)
    width, height = right - left, top - bottom
    best = max(width, height)
    if width >= height:
        edges = [min(x - r - left, right - x - r) for x, y, c, s, r in shapes]
    else:
        edges = [min(y - r - bottom, top - y - r) for x, y, c, s, r in shapes]
    boundary = list(range(len(poses)))
    rng.shuffle(boundary)
    boundary.sort(key=edges.__getitem__)
    result = poses
    for index in boundary[:4]:
        rest = shapes[:index] + shapes[index + 1 :]
        xmin, xmax, ymin, ymax = _bounds(rest)
        if max(xmax - xmin, ymax - ymin) >= best - EPS:
            continue
        old_x, old_y, old_angle = poses[index]
        for angle in dict.fromkeys(
            (0, old_angle, math.pi / 4, math.pi / 8, -math.pi / 8)
        ):
            _, _, c, s, radius = _shape(0, 0, angle)
            xlow, xhigh = xmax - best + radius + EPS, xmin + best - radius - EPS
            ylow, yhigh = ymax - best + radius + EPS, ymin + best - radius - EPS

            xs = _contacts(rest, radius, xlow, xhigh, 0, old_x)
            ys = _contacts(rest, radius, ylow, yhigh, 1, old_y)
            for x, y in product(xs, ys):
                side = max(
                    max(x + radius, xmax) - min(x - radius, xmin),
                    max(y + radius, ymax) - min(y - radius, ymin),
                )
                if side + EPS >= best:
                    continue
                if all(
                    abs(x - xx) > 1.415
                    or abs(y - yy) > 1.415
                    or _gap(x - xx, y - yy, c, s, cc, ss) > 1e-9
                    for xx, yy, cc, ss, _ in rest
                ):
                    best = side
                    result = poses[:index] + [(x, y, angle)] + poses[index + 1 :]
    return result


def _sibling(poses, n):
    # Only a square on an extremal edge can shrink the current bounding box.
    poses = list(poses)
    shapes = [_shape(*p) for p in poses]
    while len(poses) > n:
        edges = (
            lambda i: shapes[i][0] - shapes[i][4],
            lambda i: -shapes[i][0] - shapes[i][4],
            lambda i: shapes[i][1] - shapes[i][4],
            lambda i: -shapes[i][1] - shapes[i][4],
        )
        indices = range(len(shapes))
        extremes = sorted({min(indices, key=edge) for edge in edges})
        removed = min(extremes, key=lambda i: _side(shapes[:i] + shapes[i + 1 :]))
        del poses[removed]
        del shapes[removed]
    return _reshape(_center(poses), 1 + EPS, 1 + EPS)


def _solve(layout, seed, route, puzzle_numbers):
    updates = {}
    rng = random.Random(seed)
    k_previous = None
    bands = []
    for n in puzzle_numbers:
        k = math.isqrt(n - 1)
        original = layout.get(n)
        best = (
            _side([_shape(*p) for p in original]) if original else math.isqrt(n - 1) + 1
        )
        candidates = []
        if route in {"corner", "portfolio"} and k >= 2 and n == k * k + 1:
            candidates.append(_corner(k))
        if route in {"diagonal", "oblique", "portfolio"} and k >= 2 and n - k * k <= k:
            if k != k_previous:
                modes = ("diagonal", "oblique") if route == "portfolio" else (route,)
                bands = [p for mode in modes for p in _bands(k, mode) if len(p) > k * k]
                k_previous = k
            candidates.extend(poses[:n] for poses in bands if len(poses) >= n)
        if original and n <= _LOCAL_MAX and best > math.sqrt(n) + EPS:
            centered = _center(original)
            if route in {"align", "portfolio"}:
                candidates.append(_align(centered))
            if route in {"compress", "portfolio"}:
                candidates.append(
                    _compress(candidates[-1] if route == "portfolio" else centered)
                )
            if route == "reinsert":
                candidates.append(_reinsert(centered, rng))
        if route in {"sibling", "portfolio"}:
            candidates.extend(
                _sibling(layout[m], n) for m in (n + 1, n + 2) if m in layout
            )
        for poses in candidates:
            centered = _center(poses)
            shapes = [_shape(*p) for p in centered]
            side = _side(shapes)
            if side < best - EPS and _clear(shapes):
                updates[n] = centered
                best = side
    return updates


def solver(route: str) -> str:
    puzzle_numbers = targets(route)
    functions = (
        _gap,
        _shape,
        _bounds,
        _side,
        _clear,
        _center,
        _corner,
        _band,
        _bands,
        _reshape,
        _compress,
        _align,
        _contacts,
        _reinsert,
        _sibling,
        _solve,
    )
    header = (
        "from __future__ import annotations\n"
        "import math, random\nfrom itertools import product\n\n"
        f"EPS = {EPS!r}\n_LOCAL_MAX = {_LOCAL_MAX}\n\n"
    )
    body = "\n\n".join(inspect.getsource(fn) for fn in functions)
    entry = f"\n\ndef solve(layout, seed):\n    return _solve(layout, seed, {route!r}, {puzzle_numbers!r})\n"
    return header + body + entry
