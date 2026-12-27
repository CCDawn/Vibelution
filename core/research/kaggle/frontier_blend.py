"""Constrained stacking learned on development predictions only."""

import numpy as np

from .attrition import auc
from .discovery_model import _prob
from .frontier_models import NAMES


def _logits(p):
    if (
        p.ndim != 2
        or len(p) != len(NAMES)
        or not np.isfinite(p).all()
        or p.min() < 0
        or p.max() > 1
    ):
        raise ValueError("基模型输出无效")
    q = np.clip(p, 1e-7, 1 - 1e-7)
    return np.log(q / (1 - q))


def weights(logits, y):
    """Pairwise coordinate descent on log loss with ridge, mass stays on simplex."""
    k = len(logits)
    w = np.full(k, 1 / k)
    z = w @ logits
    for _ in range(75):
        prob = _prob(z)
        grad = logits @ (prob - y) + 2 * w
        src = int(np.argmax(np.where(w > 1e-10, grad, -np.inf)))
        dest = int(np.argmin(grad))
        if grad[src] - grad[dest] < 1e-6:
            break
        x = logits[dest] - logits[src]
        h = np.dot(x * x, prob * (1 - prob)) + 4
        step = min(w[src], (grad[src] - grad[dest]) / h)
        w[src] -= step
        w[dest] += step
        z += step * x
    return w.tolist()


def combine(p, w):
    v = np.asarray(w, dtype=float)
    if (
        v.shape != (len(NAMES),)
        or v.min() < 0
        or not np.isclose(v.sum(), 1, rtol=0, atol=1e-9)
    ):
        raise ValueError("融合权重无效")
    z = _logits(p)
    return {
        **dict(zip(NAMES, p, strict=True)),
        "equal": _prob(z.mean(axis=0)),
        "stack": _prob(v @ z),
    }


def decide(p, y, folds):
    w = weights(_logits(p), y)
    outputs = combine(p, w)
    scores = {k: auc(y, v) for k, v in outputs.items()}
    best = max(NAMES, key=scores.get)
    score = max(scores, key=scores.get)
    # Prefer the regularized stack when OOF differences are within the P6 tolerance.
    pick = "stack" if scores["stack"] + 1e-5 >= scores[score] else score
    return {
        "weights": dict(zip(NAMES, w, strict=True)),
        "bestSingle": best,
        "pick": pick,
        "oof": scores,
        "folds": {
            k: [auc(y[folds == f], v[folds == f]) for f in (1, 2, 3)]
            for k, v in outputs.items()
        },
    }
