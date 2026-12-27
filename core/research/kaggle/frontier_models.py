"""Fold-local attrition models. Only outer training labels reach this module."""

from __future__ import annotations

import ctypes
import functools
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from scripts.windowless_subprocess import no_window_subprocess_kwargs

from .discovery_model import _prob

NATIVE = Path(__file__).with_name("frontier_hist.cpp")
PAIRS = (
    ("engagement_score", "performance_rating"),
    ("salary_hike_pct", "engagement_score"),
    ("overtime_hours_per_week", "department"),
    ("overtime_hours_per_week", "work_life_balance_score"),
    ("manager_support_score", "performance_rating"),
    ("manager_support_score", "engagement_score"),
    ("overtime_hours_per_week", "job_role"),
    ("work_life_balance_score", "work_mode"),
    ("salary_hike_pct", "department"),
    ("salary_hike_pct", "job_role"),
)
DECIMALS = (
    "salary_hike_pct",
    "years_at_company",
    "total_working_years",
    "years_since_promotion",
    "overtime_hours_per_week",
    "manager_support_score",
    "burnout_score",
    "engagement_score",
    "work_life_balance_score",
    "last_review_score",
    "perceived_ai_job_risk",
)
NAMES = (
    "tree",
    "value",
    "interactions",
    "additive",
    "joint_gam",
    "cold",
    "offset",
    "rich",
)
# Two views at identical depth, shrinkage and feature budget for the residual comparisons.
CONFIG = ((3, 335, 9, 0.12), (2, 240, 12, 0.075))


@functools.cache
def native():
    if sys.platform != "linux":
        raise ValueError("仅支持 Linux 离线研究")
    # No library from an experiment, CLI argument or network location is loaded.
    with tempfile.TemporaryDirectory(prefix="p9-hist-") as temp:
        out = Path(temp) / "hist.so"
        subprocess.run(
            [
                "g++",
                "-std=c++17",
                "-O3",
                "-fopenmp",
                "-ffp-contract=off",
                "-fPIC",
                "-shared",
                str(NATIVE),
                "-o",
                str(out),
            ],
            check=True,
            timeout=60,
            **no_window_subprocess_kwargs(),
        )
        fn = ctypes.CDLL(str(out)).grow

        def ptr(dtype, dim):
            return np.ctypeslib.ndpointer(
                dtype=dtype, ndim=dim, flags=("C_CONTIGUOUS", "ALIGNED")
            )

        fn.argtypes = [
            ptr(np.uint8, 2),
            ptr(np.int8, 1),
            ptr(np.float64, 1),
            *([ctypes.c_int] * 7),
            ctypes.c_double,
            ctypes.c_int,
        ]
        fn.restype = ctypes.c_int
        return fn


def tree(data, y, start, config, threads, seed):
    depth, rounds, sample, rate = config
    margin = np.array(start, dtype=np.float64, order="C", copy=True)
    num, rows = data.shape
    if rows != len(margin) or not 0 < len(y) < rows or max(num, rows) > 2_000_000:
        raise ValueError("无效的树模型输入")
    if native()(
        data, y, margin, len(y), rows, num, depth, rounds, sample, seed, rate, threads
    ):
        raise ValueError("树模型参数或资源异常")
    return margin


def _bins(v, n):
    # Ranks of distinct categories are stable. Quantiles, if needed, use fit rows only.
    levels, counts = np.unique(v[:n], return_counts=True)
    if len(levels) > 255:
        index = np.searchsorted(counts.cumsum(), np.arange(1, 256) * n / 256)
        levels = np.unique(levels[index])
    return np.searchsorted(levels, v).astype(np.uint8)


def _codes(v, n):
    levels = np.unique(v[:n])
    codes = np.searchsorted(levels, v)
    unseen = levels[np.minimum(codes, len(levels) - 1)] != v
    codes[unseen] = len(levels)
    return codes.astype(np.int32)


def encode(code, y, inner):
    """Smoothed log-odds lift. Withhold each inner group's counts *and* prior."""
    n = len(y)
    bins = int(code.max()) + 1
    fit = code[:n]
    counts = np.bincount(fit, minlength=bins)
    positives = np.bincount(fit, weights=y, minlength=bins)

    def level(pos, count):
        prior = (pos.sum() + 0.5) / (count.sum() + 1)
        rates = (pos + 20 * prior) / (count + 20)
        return np.log(rates / (1 - rates)) - np.log(prior / (1 - prior))

    result = np.empty(len(code), dtype=np.float32)
    result[n:] = level(positives, counts)[code[n:]]
    for fold in range(5):
        rows = np.flatnonzero(inner == fold)
        idx = fit[rows]
        other = counts - np.bincount(idx, minlength=bins)
        wins = positives - np.bincount(idx, weights=y[rows], minlength=bins)
        result[rows] = level(wins, other)[idx]
    return result, counts[code]


def logistic(features, y):
    """L2 logistic regression on cross-fitted columns using Newton steps."""
    n = len(y)
    x = np.column_stack([np.ones(len(features[0]), dtype=np.float32), *features])
    fit = x[:n]
    w = np.zeros(x.shape[1])
    w[0] = np.log((y.sum() + 0.5) / (n - y.sum() + 0.5))
    penalty = np.eye(len(w)) * 18
    penalty[0, 0] = 0
    for _ in range(7):
        p = _prob(fit @ w.astype("f")).astype("f")
        h = fit.T @ (fit * (p * (1 - p))[:, None])
        step = np.linalg.solve(h + penalty, fit.T @ (y - p) - penalty @ w)
        w += step
        if np.abs(step).max() < 1e-5:
            break
    return (x @ w.astype("f")).astype(float)


def _keys(raw, n, signals):
    for v in raw.values():
        yield _codes(v, n)
    if "digits" in signals:
        for key in DECIMALS:
            scaled = np.rint(raw[key] * 10).astype(np.int32)
            yield _codes(scaled % 10, n)
            yield _codes(scaled // 10, n)
        pay = raw["monthly_income"].astype(np.int32)
        for v in [pay // 100, pay % 100, pay // 1000]:
            yield _codes(v, n)


def _crosses(raw, n):
    for a, b in PAIRS:
        first = _codes(np.floor(raw[a]), n)
        second = _codes(np.floor(raw[b]), n)
        yield _codes(first.astype(np.int64) * (int(second.max()) + 1) + second, n)


def _additive(raw, y, start):
    """Per-value additive logit with a smoothed correction for fine structure."""
    z = start.copy()
    n = len(y)
    keys = [(_codes(v, n), 8) for name, v in raw.items() if name != "monthly_income"]
    pay = raw["monthly_income"]
    keys.extend([(_codes(pay // 100, n), 10), (_codes(pay, n), 28)])
    for _ in range(5):
        for c, ridge in keys:
            p = _prob(z[:n])
            g = np.bincount(c[:n], weights=y - p, minlength=int(c.max()) + 1)
            h = np.bincount(c[:n], weights=p * (1 - p), minlength=len(g))
            z += 0.62 * np.clip(g / (h + ridge), -1.5, 1.5)[c]
    return z


def fit(columns, x, y, groups, signals, threads=1, seed=0):
    n = len(y)
    if not np.isfinite(x).all() or len(groups) != n or x.shape[1] != len(columns):
        raise ValueError("训练矩阵异常")
    y = np.ascontiguousarray(y, dtype=np.int8)
    raw = dict(zip(columns, np.ascontiguousarray(x.T), strict=True))
    base = np.stack([_bins(v, n) for v in raw.values()])
    start = np.full(len(x), np.log((y.sum() + 0.5) / (n - y.sum() + 0.5)))
    initial = tree(base, y, start, CONFIG[0], threads, seed)
    add = _additive(raw, y, start)
    _, inverse = np.unique(groups, return_inverse=True)
    inner = np.random.default_rng(seed).integers(0, 5, int(inverse.max()) + 1)[inverse]
    enc = []
    extra = []

    def append(key):
        level, counts = encode(key, y, inner)
        enc.append(level)
        extra.append(_bins(level, n))
        if "frequency" in signals:
            extra.append(_bins(counts, n))

    for key in _keys(raw, n, signals):
        append(key)
    single = logistic(enc, y)
    interaction_gam = add.copy()
    if "joint" in signals:
        for key in _crosses(raw, n):
            append(key)
            p = _prob(interaction_gam[:n])
            g = np.bincount(key[:n], weights=y - p, minlength=int(key.max()) + 1)
            h = np.bincount(key[:n], weights=p * (1 - p), minlength=len(g))
            interaction_gam += 0.86 * np.clip(g / (h + 45), -1, 1)[key]
    joint = logistic(enc, y) if "joint" in signals else single
    margin = joint if "margin" in signals else start
    cold = tree(base, y, start, CONFIG[1], threads, seed)
    offset = tree(base, y, margin, CONFIG[1], threads, seed)
    full = np.vstack([base, *extra])
    rich = tree(full, y, margin, CONFIG[1], threads, seed)
    return _prob(
        np.stack(
            [
                v[n:]
                for v in (
                    initial,
                    single,
                    joint,
                    add,
                    interaction_gam,
                    cold,
                    offset,
                    rich,
                )
            ]
        )
    )
