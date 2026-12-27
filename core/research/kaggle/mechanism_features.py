"""Fold-local diagnostics and candidates for the employee attrition simulator."""

from itertools import combinations

import numpy as np

from . import frontier_models as trees
from .discovery_model import _prob

NEW = ("shrink", "raw_tree", "structure", "pairs", "triples")
SIGNALS = ("digits", "encoding", "frequency", "hist", "joint", "margin", "stack")


def conflicts(raw):
    """Observable order violations, not ground-truth generation errors."""
    total = raw["total_working_years"]
    tenure = raw["years_at_company"]
    return {
        "tenureOverExperience": tenure > total,
        "promotionOverTenure": raw["years_since_promotion"] > tenure,
        "startBefore16": raw["age"] - total < 16,
    }


def _coarse(raw, n):
    out = {}
    for name, v in raw.items():
        levels = np.unique(v[:n])
        if len(levels) < 31:
            out[name] = trees._codes(v, n)
        else:
            cuts = np.unique(np.quantile(v[:n], np.arange(1, 9) / 9))
            out[name] = np.searchsorted(cuts, v).astype(np.int32)
    return out


def _joint(a, b, n):
    table = np.bincount((a * 32 + b)[:n], minlength=1024).reshape(32, 32)
    expected = np.outer(table.sum(1), table.sum(0)) / n
    lift = np.log((table + 2) / (expected + 2))
    return float((table * lift).sum() / n), lift


def structure(raw, coarse, n):
    """Measure departure from independent recombination at training frequencies."""
    ranks = []
    for a, b in combinations(sorted(coarse), 2):
        score, _ = _joint(coarse[a], coarse[b], n)
        ranks.append((score, a, b))
    features = []
    edges = []
    for score, a, b in sorted(ranks, reverse=True)[:16]:
        _, lift = _joint(coarse[a], coarse[b], n)
        features.append(lift[coarse[a], coarse[b]].astype("f"))
        edges.append({"pair": [a, b], "meanLogLift": score})
    flags = conflicts(raw)
    tenure = raw["years_at_company"]
    total = raw["total_working_years"]
    pay = raw["monthly_income"]
    engineering = [
        np.minimum.reduce(features),
        np.sum(features, axis=0),
        total - tenure,
        tenure - raw["years_since_promotion"],
        raw["age"] - total,
        pay / (1 + raw["job_level"]),
        pay / (1 + total),
        raw["overtime_hours_per_week"] + raw["commute_minutes"] / 6,
        raw["engagement_score"] - raw["burnout_score"],
        raw["last_review_score"] - 2 * raw["performance_rating"],
        *flags.values(),
    ]
    return [*features, *engineering], {
        "edges": edges,
        "rates": {k: float(np.mean(v[:n])) for k, v in flags.items()},
        "wholeNumber": {
            k: float(np.mean(raw[k][:n] == np.floor(raw[k][:n])))
            for k in trees.DECIMALS
        },
    }


def _shrink(raw, y):
    """Backfit logit effects at several resolutions with separate prior precision."""
    n = len(y)
    keys = []
    for name, v in raw.items():
        if name in trees.DECIMALS:
            q = np.rint(v * 10).astype(np.int32)
            keys.extend(
                [(trees._codes(q // 10, n), 10), (trees._codes(q % 10, n), 130)]
            )
        if name == "monthly_income":
            for scale in (1000, 100):
                keys.append((trees._codes(v // scale, n), 70))
        keys.append((trees._codes(v, n), 150 if name == "monthly_income" else 65))
    model = [(c, ridge, np.zeros(int(c.max()) + 1)) for c, ridge in keys]
    z = np.full(len(keys[0][0]), np.log((y.sum() + 0.5) / (n - y.sum() + 0.5)))
    for turn in range(8):
        p = _prob(z[:n])
        h, r = p * (1 - p), y - p
        bias = r.sum() / (h.sum() + 1)
        z += bias
        r -= bias * h
        for code, precision, w in model if turn % 2 == 0 else reversed(model):
            g = np.bincount(code[:n], weights=r, minlength=len(w))
            mass = np.bincount(code[:n], weights=h, minlength=len(w))
            step = (g - precision * w) / (mass + precision)
            w += step
            update = step[code]
            z += update
            r -= update[:n] * h
    return z


def _cell(coarse, names):
    a, *rest = names
    code = coarse[a]
    for name in rest:
        code = 32 * code + coarse[name]
    return code


def mine(coarse, groups, y, z, seed):
    """Expand stable two-way residuals into triples. Rank by cross-half agreement."""
    n = len(y)
    _, idx = np.unique(groups, return_inverse=True)
    side = np.random.default_rng(seed).integers(0, 2, int(idx.max()) + 1)[idx]
    p = _prob(z[:n])
    left, right = (y - p) * side, (y - p) * (1 - side)
    mass = p * (1 - p)
    inputs = {k: v[:n] for k, v in coarse.items()}

    def rank(recipes, count):
        scored = []
        for names in recipes:
            cell = _cell(inputs, names)
            g = np.bincount(cell, weights=left) * np.bincount(cell, weights=right)
            score = float(np.sum(g / (np.bincount(cell, weights=mass) + 60)))
            if score > 0:
                scored.append((score, names))
        return sorted(scored, reverse=True)[:count]

    pairs = rank(combinations(sorted(inputs), 2), 12)
    candidates = {
        tuple(sorted((*pair, k))) for _, pair in pairs for k in inputs if k not in pair
    }
    triples = rank(candidates, 16)
    output = z.copy()
    trace = []
    pair_only = z
    for index, (score, names) in enumerate(pairs + triples, 1):
        code = _cell(coarse, names)
        p = _prob(output[:n])
        g = np.bincount(code[:n], weights=y - p, minlength=int(code.max()) + 1)
        h = np.bincount(code[:n], weights=p * (1 - p), minlength=len(g))
        output += (0.65 * g / (h + (95 if len(names) == 3 else 55)))[code]
        if index == len(pairs):
            pair_only = output.copy()
        trace.append({"fields": list(names), "agreement": score})
    return pair_only, output, trace


def fit(columns, x, y, groups, seed, threads):
    n = len(y)
    raw = dict(zip(columns, np.ascontiguousarray(x.T), strict=True))
    coarse = _coarse(raw, n)
    derived, info = structure(raw, coarse, n)
    z = _shrink(raw, y)
    pairs, expanded, info["search"] = mine(coarse, groups, y, z, seed)
    # Same tree budget and random seed for the paired feature controls.
    bins = np.stack([trees._bins(v, n) for v in (*raw.values(), *derived)])
    outputs = [z[n:]]
    for data, margin in (
        (bins[: len(raw)], z),
        (bins, z),
        (bins, pairs),
        (bins, expanded),
    ):
        pred = trees.tree(data, y, margin, (3, 330, 18, 0.085), threads, seed)
        outputs.append(pred[n:])
    return _prob(np.stack(outputs)), info
