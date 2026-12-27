"""Development-only routing and additive AUC error attribution."""

import numpy as np

from . import deep_blend, discovery, discovery_analysis, frontier_blend, frontier_refine
from .discovery_model import _prob
from .mechanism_features import NEW

BASE = deep_blend.POOLS["plus_mlp"]
NAMES = (*BASE, *NEW)
ARMS = ("p10", "static", "adaptive")
SPREAD = [BASE.index(k) for k in ("tree", "joint_gam", "rich", "boost", "mlp")]


def _inputs(matrix):
    if (
        matrix.ndim != 2
        or len(matrix) != len(NAMES)
        or not np.isfinite(matrix).all()
        or matrix.min() < 0
        or matrix.max() > 1
    ):
        raise ValueError("基模型输出异常")
    z = frontier_refine._logits(matrix)
    return z, np.std(z[SPREAD], axis=0)


def regime(spread, conflicts, cut):
    return (spread > cut).astype(int) + 2 * conflicts.astype(int)


def learn(z, spread, conflicts, y):
    cut = float(np.quantile(spread, 0.75))
    group = regime(spread, conflicts, cut)
    global_weights = frontier_blend.weights(z, y)
    local = []
    for i in range(4):
        keep = group == i
        size = int(keep.sum())
        w = np.array(global_weights)
        if size >= 1000 and np.unique(y[keep]).size == 2:
            fit = np.array(frontier_blend.weights(z[:, keep], y[keep]))
            w += (fit - w) * size / (size + 50000)
        local.append({"rows": size, "weights": w.tolist()})
    return {
        "p10": frontier_blend.weights(z[: len(BASE)], y),
        "static": global_weights,
        "cut": cut,
        "local": local,
    }


def apply(z, spread, conflicts, rule):
    index = regime(spread, conflicts, rule["cut"])
    local = np.array([r["weights"] for r in rule["local"]])
    out = {
        "p10": _prob(rule["p10"] @ z[: len(BASE)]),
        "static": _prob(rule["static"] @ z),
        "adaptive": _prob((local[index].T * z).sum(axis=0)),
    }
    return out


def decide(matrix, conflicts, y, folds):
    if set(np.unique(folds)) != {1, 2, 3} or len(folds) != matrix.shape[1]:
        raise ValueError("开发折无效")
    z, spread = _inputs(matrix)
    oof = {name: np.empty(len(y)) for name in ARMS}
    for f in (1, 2, 3):
        train = folds != f
        rule = learn(z[:, train], spread[train], conflicts[train], y[train])
        out = apply(z[:, ~train], spread[~train], conflicts[~train], rule)
        for name, pred in out.items():
            oof[name][~train] = pred
    scores = {k: discovery._measure(y, folds, p, [], None) for k, p in oof.items()}
    verdict = {k: discovery.verdict(scores["p10"], scores[k]) for k in ARMS[1:]}
    incremental = discovery.verdict(scores["static"], scores["adaptive"])
    pick = "static" if verdict["static"]["accepted"] else "p10"
    if verdict["adaptive"]["accepted"] and incremental["accepted"]:
        pick = "adaptive"
    return {
        "pick": pick,
        "meta": scores,
        "verdict": verdict,
        "adaptiveOverStatic": incremental,
        "rule": learn(z, spread, conflicts, y),
    }


def predict(matrix, conflicts, decision):
    z, spread = _inputs(matrix)
    rule = decision["rule"]
    out = apply(z, spread, conflicts, rule)
    out.update(zip(NEW, matrix[len(BASE) :], strict=True))
    out["selected"] = out[decision["pick"]]
    return out, regime(spread, conflicts, rule["cut"])


def attribution(y, out, group):
    """Split each misordered pair equally across its endpoints, including ties."""

    def error(p):
        pos, neg = discovery_analysis._placements(y, p)
        part = np.empty(len(y))
        part[y == 1] = (1 - pos) / (2 * len(pos))
        part[y == 0] = (1 - neg) / (2 * len(neg))
        return part

    base, chosen = error(out["p10"]), error(out["selected"])
    rows = []
    for i in range(4):
        mask = group == i
        if not mask.any():
            continue
        rows.append(
            {
                "conflict": bool(i & 2),
                "highDisagreement": bool(i & 1),
                "rows": int(mask.sum()),
                "rate": float(y[mask].mean()),
                "meanPrediction": float(out["selected"][mask].mean()),
                "p10ErrorMass": float(base[mask].sum()),
                "selectedErrorMass": float(chosen[mask].sum()),
                "gain": float((base[mask] - chosen[mask]).sum()),
            }
        )
    return rows
