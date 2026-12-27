"""CPU tabular learners. Rows are fit then evaluation, only fit labels are supplied."""

from __future__ import annotations

import itertools

import numpy as np

from . import attrition
from . import frontier_models as features
from .discovery_model import _prob

GEN = ("independent", "conditional", "field")
NET = ("mlp", "residual")
NAMES = (*GEN, *NET)
# A directed forest. Root probabilities are exact-value distributions. A child
# is conditioned on a coarsened parent, e.g. a salary band within a job level.
PARENTS = {
    "engagement_score": "performance_rating",
    "salary_hike_pct": "engagement_score",
    "manager_support_score": "engagement_score",
    "burnout_score": "manager_support_score",
    "overtime_hours_per_week": "work_life_balance_score",
    "work_life_balance_score": "work_mode",
    "commute_minutes": "work_mode",
    "monthly_income": "job_level",
    "job_level": "total_working_years",
    "years_at_company": "total_working_years",
    "total_working_years": "age",
    "years_since_promotion": "years_at_company",
    "job_role": "department",
    "last_review_score": "performance_rating",
    "perceived_ai_job_risk": "uses_ai_tools_at_work",
}


def distributions(counts):
    """Dirichlet smoothing, then hierarchical backoff for each context."""
    total = counts.sum(axis=1)
    k = total.shape[1]
    marg = (total + 3) / (total.sum(axis=1, keepdims=True) + 3 * k)
    strength = 120 + 4 * k
    cond = (counts + strength * marg[:, None, :]) / (
        counts.sum(axis=2, keepdims=True) + strength
    )
    return marg, cond


def likelihood(code, parent, y, inner):
    """Inner cross-fitted field log likelihood ratios plus a full-fit evaluation."""
    n = len(y)
    k = int(code[:n].max()) + 2
    width = int(parent.max()) + 1
    if width * k > 500000:
        raise ValueError("类别组合超出限制")
    ids = (y.astype(np.int64) * width + parent[:n]) * k + code[:n]
    table = np.bincount(ids, minlength=2 * width * k).reshape(2, width, k)
    output = np.empty((2, len(code)), dtype="f")
    for f in range(6):
        if f == 5:
            ix = slice(n, None)
            count = table
        else:
            ix = np.flatnonzero(inner == f)
            count = table - np.bincount(ids[ix], minlength=table.size).reshape(
                table.shape
            )
        marg, cond = distributions(count)
        output[0, ix] = np.log(marg[1] / marg[0])[code[ix]]
        output[1, ix] = np.log(cond[1] / cond[0])[parent[ix], code[ix]]
    return output


def _scale(matrix, n):
    mean = matrix[:n].mean(axis=0, dtype=float).astype("f")
    matrix -= mean
    ss = np.einsum("ij,ij->j", matrix[:n], matrix[:n], dtype=float)
    matrix /= np.maximum(np.sqrt(ss / n), 0.035).astype("f")
    return np.clip(matrix, -5, 5, out=matrix)


def _forward(x, params, base, residual):
    w, b, u, c, v, d = params
    a = x @ w + b
    h = np.tanh(a) if residual else np.maximum(a, 0)
    a = h @ u + c
    t = np.tanh(a) if residual else np.maximum(a, 0)
    return h, t, (t @ v).ravel() + d[0] + base


def _gradient(x, y, params, base, residual):
    h, t, z = _forward(x, params, base, residual)
    error = ((_prob(z) - y) / len(y))[:, None]
    dt = (error @ params[4].T) * (1 - t * t if residual else t > 0)
    dh = (dt @ params[2].T) * (1 - h * h if residual else h > 0)
    return (x.T @ dh, dh.sum(0), h.T @ dt, dt.sum(0), t.T @ error, error.sum(0))


def net(x, y, base, seed, residual):
    """Two trainable hidden layers, AdamW, average the last three checkpoints."""
    rng = np.random.default_rng(seed)
    n = len(y)
    widths = (x.shape[1], 48, 24, 1) if residual else (x.shape[1], 64, 32, 1)
    params = []
    for a, b in itertools.pairwise(widths):
        weight = rng.standard_normal((a, b), dtype="f") * np.float32((1 / a) ** 0.5)
        params.extend([weight, np.zeros(b, dtype="f")])
    if residual:
        params[-2] *= 0.05
    m = [np.zeros_like(p) for p in params]
    s = [np.zeros_like(p) for p in params]
    checkpoints = []
    step = 0
    for epoch in range(8):
        order = rng.permutation(n)
        lr = 0.003 if epoch < 4 else 0.0012 if epoch < 6 else 0.0004
        for start in range(0, n, 2048):
            ix = order[start : start + 2048]
            grad = _gradient(x[ix], y[ix], params, base[ix], residual)
            step += 1
            rate = lr * (1 - 0.999**step) ** 0.5 / (1 - 0.9**step)
            for p, g, a, b in zip(params, grad, m, s, strict=True):
                a *= 0.9
                a += 0.1 * g
                b *= 0.999
                b += 0.001 * g * g
                if p.ndim == 2:
                    p *= 1 - lr * 0.02
                p -= rate * a / (np.sqrt(b) + 1e-8)
        if epoch >= 5:
            checkpoints.append(
                np.concatenate(
                    [
                        _forward(x[i : i + 8192], params, base[i : i + 8192], residual)[
                            2
                        ]
                        for i in range(n, len(x), 8192)
                    ]
                )
            )
    return np.mean(checkpoints, axis=0)


def fit(columns, x, y, groups, seed):
    n = len(y)
    if (
        not 0 < n < len(x)
        or len(groups) != n
        or not np.isfinite(x).all()
        or set(columns) != attrition.NUMBERS | attrition.CATEGORIES
        or not np.isin(y, [0, 1]).all()
    ):
        raise ValueError("训练数据不完整")
    raw = dict(zip(columns, np.ascontiguousarray(x.T, dtype="f"), strict=True))
    _, ids = np.unique(groups, return_inverse=True)
    inner = np.random.default_rng(seed).integers(0, 5, int(ids.max()) + 1)[ids]
    prior = np.log((y.sum() + 0.5) / (n - y.sum() + 0.5))
    coarse = {}
    dense = []
    for key, v in raw.items():
        if key in attrition.CATEGORIES:
            coarse[key] = features._codes(v, n)
            dense.extend((v == level).astype("f") for level in np.unique(v[:n]))
        else:
            cuts = np.unique(np.quantile(v[:n], np.arange(1, 10) / 10))
            coarse[key] = np.searchsorted(cuts, v).astype(np.int32)
            dense.append(v)
    independent = []
    increments = []
    zeros = np.zeros(len(x), dtype=np.int32)
    for key, v in raw.items():
        # Sparse exact income is backed off to groups of 50 units.
        code = features._codes(v // 50 if key == "monthly_income" else v, n)
        parent = coarse[PARENTS[key]] if key in PARENTS else zeros
        a, b = likelihood(code, parent, y, inner)
        independent.append(a)
        if key in PARENTS:
            increments.append(b - a)
    marginal = prior + np.sum(independent, axis=0)
    conditional = marginal + np.sum(increments, axis=0)
    calibrated = features.logistic(independent + increments, y)
    # The stand-alone network uses cross-fitted posterior features, not the
    # generative classifier. Its residual peer uses the calibrated logits.
    levels = []
    for code in itertools.chain(
        features._keys(raw, n, {"digits"}), features._crosses(raw, n)
    ):
        levels.append(features.encode(code, y, inner)[0])
    z = _scale(np.column_stack([*dense, *levels]), n)
    start = np.full(len(x), prior, dtype="f")
    mlp = np.mean([net(z, y, start, seed + i, False) for i in (0, 997)], axis=0)
    del z
    z = _scale(np.column_stack([*independent, *increments, *levels]), n)
    residual = np.mean(
        [net(z, y, calibrated.astype("f"), seed + i, True) for i in (177, 1174)], axis=0
    )
    return _prob(
        np.vstack(
            [marginal[n:], conditional[n:], calibrated[n:], mlp, residual]
        ).astype(float)
    )
