"""Low-rank quadratic residuals with fold-local frequency features."""

import numpy as np

from . import attrition, deep_models, frontier_models
from .discovery_model import _prob

NAMES = ("linear", "quadratic", "density")


def spikes(code, n):
    """Log count relative to the adjacent two observed levels on each side."""
    counts = np.bincount(code[:n]).astype(float)
    padded = np.pad(counts, 2, mode="edge")
    nearby = (padded[:-4] + padded[1:-3] + padded[3:-1] + padded[4:]) / 4
    lift = np.log((counts + 10) / (nearby + 10))
    return np.r_[lift, 0.0][code].astype("f")


def _inputs(columns, x, groups, y, seed):
    n = len(y)
    _, index = np.unique(groups, return_inverse=True)
    inner = np.random.default_rng(seed).integers(0, 5, int(index.max()) + 1)[index]
    raw = dict(zip(columns, np.ascontiguousarray(x.T), strict=True))
    fields, extra, levels, trace = [], [], [], {}
    for key, v in raw.items():
        if key in attrition.CATEGORIES:
            fields.extend((v == level).astype("f") for level in np.unique(v[:n]))
        else:
            fields.append(v)
        code = frontier_models._codes(v, n)
        levels.append(frontier_models.encode(code, y, inner)[0])
        if key in frontier_models.DECIMALS or key == "monthly_income":
            lift = spikes(code, n)
            extra.append(lift)
            trace[key] = float(np.mean(lift[:n] > np.log(2)))
            if key != "monthly_income":
                q = np.rint(10 * v).astype(np.int32)
                extra.append((q % 10 == 0).astype("f"))
                for digit in (q % 10, q // 10):
                    levels.append(
                        frontier_models.encode(
                            frontier_models._codes(digit, n), y, inner
                        )[0]
                    )
    # Keep the same width and initialization in both arms, masking only the new signals.
    extra.extend((np.max(extra, axis=0), np.mean(extra, axis=0)))
    dense = np.column_stack([*fields, *levels, *extra]).astype("f", copy=False)
    return (
        deep_models._scale(dense, n),
        len(extra),
        frontier_models.logistic(levels, y),
        trace,
    )


def _margin(x, w, start):
    u, v = np.split(x @ w, 2, axis=1)
    return start + (u * v).sum(axis=1), u, v


def gradient(x, w, start, y):
    margin, u, v = _margin(x, w, start)
    error = (_prob(margin) - y)[:, None]
    return x.T @ (np.hstack([v, u]) * error) / len(x)


def quadratic(x, y, start, seed):
    """Fit a rank-12 bilinear correction to cross-fitted field log-odds."""
    n = len(y)
    rng = np.random.default_rng(seed)
    w = rng.normal(0, 0.012, (x.shape[1], 24)).astype("f")
    start = start.astype("f")
    avg, var = np.zeros_like(w), np.zeros_like(w)
    step = 0
    checkpoints = []
    for epoch in range(6):
        order = rng.permutation(n)
        for i in range(0, n, 4096):
            row = order[i : i + 4096]
            g = gradient(x[row], w, start[row], y[row]) + 0.003 * w
            step += 1
            avg = 0.9 * avg + 0.1 * g
            var = 0.999 * var + 0.001 * g * g
            lr = 0.002 if epoch < 3 else 0.00065
            w -= (
                lr
                * np.sqrt(1 - 0.999**step)
                / (1 - 0.9**step)
                * avg
                / (np.sqrt(var) + 1e-8)
            )
        if epoch >= 3:
            checkpoints.append(_margin(x[n:], w, start[n:])[0])
    return np.mean(checkpoints, axis=0)


def fit(frame, split, fold, seed):
    train = np.flatnonzero((split != 0) & (split != fold))
    valid = np.flatnonzero(split == fold)
    x = frame.x[np.r_[train, valid]]
    y = frame.y[train]
    z, width, base, trace = _inputs(frame.columns, x, frame.groups[train], y, seed)
    density = quadratic(z, y, base, seed)
    z[:, -width:] = 0
    plain = quadratic(z, y, base, seed)
    return _prob(np.vstack([base[len(train) :], plain, density]).astype(float)), trace
