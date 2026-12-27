"""Fold-held meta-validation. No fitting on confirmation predictions."""

from __future__ import annotations

import numpy as np

from . import attrition, deep_models, discovery, frontier_blend, frontier_refine
from .discovery_model import _prob

BASE = frontier_refine.NAMES
ALL = (*BASE, *deep_models.NAMES)
# The residual net consumes generative inputs. Exclude it from both ablations.
POOLS = {
    "plus_mlp": (*BASE, "mlp"),
    "plus_density": (*BASE, *deep_models.GEN),
    "all": ALL,
}


def logits(matrix):
    if (
        matrix.ndim != 2
        or len(matrix) != len(ALL)
        or not np.isfinite(matrix).all()
        or matrix.min() < 0
        or matrix.max() > 1
    ):
        raise ValueError("基模型输出异常")
    return frontier_refine._logits(matrix)


def _learn(z, y, names):
    w = frontier_blend.weights(z[[ALL.index(k) for k in names]], y)
    return dict(zip(names, w, strict=True))


def _apply(z, weights):
    names = BASE if len(z) == len(BASE) else ALL
    if len(z) != len(names) or not set(weights) <= set(names):
        raise ValueError("未知成员")
    vector = np.asarray([weights.get(k, 0) for k in names])
    if vector.min() < 0 or not np.isclose(vector.sum(), 1, atol=1e-9, rtol=0):
        raise ValueError("非法权重")
    return _prob(vector @ z)


def predict(matrix, decision):
    z = logits(matrix)
    out = {key: matrix[ALL.index(key)] for key in deep_models.NAMES}
    out.update({arm: _apply(z, w) for arm, w in decision["weights"].items()})
    out["selected"] = out[decision["pick"]]
    return out


def decide(matrix, y, folds, anchor):
    if set(anchor) != set(BASE) or set(np.unique(folds)) != {1, 2, 3}:
        raise ValueError("缺少开发折或原始模型")
    z = logits(matrix)
    # Compare against a newly fit P9-only stack at exactly the same meta budget.
    pools = {"refit": BASE, **POOLS}
    held = {k: np.empty(len(y)) for k in pools}
    for f in (1, 2, 3):
        valid = folds == f
        fit = z[:, ~valid]
        for k, names in pools.items():
            held[k][valid] = _apply(z[:, valid], _learn(fit, y[~valid], names))
    scores = {k: discovery._measure(y, folds, p, [], None) for k, p in held.items()}
    verdict = {k: discovery.verdict(scores["refit"], scores[k]) for k in POOLS}
    choices = [k for k in POOLS if verdict[k]["accepted"]]
    pick = max(choices, key=lambda k: scores[k]["auc"]) if choices else "p9"
    weights = {"p9": anchor, **{k: _learn(z, y, v) for k, v in pools.items()}}
    old = _apply(z, anchor)
    return {
        "weights": weights,
        "pick": pick,
        "meta": scores,
        "verdict": verdict,
        "diversity": {
            k: {
                "auc": attrition.auc(y, matrix[ALL.index(k)]),
                "rmsChange": float(np.sqrt(np.mean((matrix[ALL.index(k)] - old) ** 2))),
            }
            for k in deep_models.NAMES
        },
    }
