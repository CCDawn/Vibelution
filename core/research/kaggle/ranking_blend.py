"""A single regularized pairwise AUC update on each risk-conditioned stack."""

import numpy as np

from . import (
    discovery,
    frontier_blend,
    frontier_refine,
    mechanism_blend,
    mechanism_risk,
    ranking_models,
)
from .discovery_model import _prob

BASE = len(mechanism_blend.NAMES)
NAMES = (*mechanism_blend.NAMES, *ranking_models.NAMES)
ARMS = ("p11", "rank", "mixed", "mixed_rank")
BAND = 0.35


def pair_gradient(margin, y, width=BAND):
    """Gradient of mean clip(.5 + (positive-negative)/(2*width), 0, 1)."""
    positive = y == 1
    a, b = positive.sum(), (~positive).sum()
    if min(a, b) == 0 or width <= 0 or not np.isin(y, [0, 1]).all():
        raise ValueError("排序要求正负两类和正带宽")
    grad = np.empty(len(y))
    for mask, sign in ((positive, 1), (~positive, -1)):
        other = np.sort(margin[~mask])
        m = margin[mask]
        near = np.searchsorted(other, m + width) - np.searchsorted(
            other, m - width, side="right"
        )
        grad[mask] = sign * near / (2 * width * a * b)
    return grad


def _design(z, risk):
    base, x = mechanism_risk._design(z, risk["anchor"])
    return base + np.asarray(risk["coefficients"]) @ x, x


def _fit(z, y):
    risk = mechanism_risk._learn(z, y, frontier_blend.weights(z, y))
    margin, x = _design(z, risk)
    # One preconditioned ascent step. Limit its RMS on development rows.
    prob = _prob(margin)
    h = (x * (prob * (1 - prob))) @ x.T
    g = x @ pair_gradient(margin, y)
    step = np.linalg.solve(h + 200 * np.eye(len(g)), len(y) * g)
    step *= min(1.0, 0.04 / max(float(np.sqrt(np.mean((step @ x) ** 2))), 1e-12))
    return {"risk": risk, "step": step.tolist()}


def _apply(z, model):
    margin, x = _design(z, model["risk"])
    ranked = margin + np.asarray(model["step"]) @ x
    return _prob(margin), _prob(ranked)


def logits(matrix):
    if (
        matrix.ndim != 2
        or len(matrix) != len(NAMES)
        or not np.isfinite(matrix).all()
        or matrix.min() < 0
        or matrix.max() > 1
    ):
        raise ValueError("预测矩阵不合法")
    return frontier_refine._logits(matrix)


def learn(z, y):
    return {"p11": _fit(z[:BASE], y), "mixed": _fit(z, y)}


def apply(z, rules):
    base, rank = _apply(z[:BASE], rules["p11"])
    mixed, combo = _apply(z, rules["mixed"])
    return dict(zip(ARMS, (base, rank, mixed, combo), strict=True))


def decide(matrix, y, folds):
    z = logits(matrix)
    if (
        set(np.unique(folds)) != {1, 2, 3}
        or len(folds) != len(y)
        or len(y) != matrix.shape[1]
    ):
        raise ValueError("开发折无效")
    held = {k: np.empty(len(y)) for k in ARMS}
    for f in (1, 2, 3):
        train = folds != f
        rule = learn(z[:, train], y[train])
        for k, v in apply(z[:, ~train], rule).items():
            held[k][~train] = v
    scores = {k: discovery._measure(y, folds, v, [], None) for k, v in held.items()}
    verdict = {k: discovery.verdict(scores["p11"], scores[k]) for k in ARMS[1:]}
    extra = discovery.verdict(scores["mixed"], scores["mixed_rank"])
    options = [
        k
        for k in verdict
        if verdict[k]["accepted"] and (k != "mixed_rank" or extra["accepted"])
    ]
    pick = max(options, key=lambda k: scores[k]["auc"]) if options else "p11"
    return {
        "meta": scores,
        "verdict": verdict,
        "rankOverMixed": extra,
        "pick": pick,
        "rules": learn(z, y),
    }
