"""Fold-local additive logistic booster and composable residual corrections."""

from __future__ import annotations

from itertools import combinations

import numpy as np

from .attrition import CATEGORIES


def _bucket(values, n, bins, categorical=False):
    """Learn cuts on the first n observations. Reserve zero for missing / unseen levels."""
    known = values[:n][np.isfinite(values[:n])]
    ok = np.isfinite(values)
    codes = np.zeros(len(values), dtype=np.int32)
    if not len(known):
        return codes
    if categorical:
        levels = np.unique(known)
        pos = np.searchsorted(levels, values)
        ok &= levels[np.minimum(pos, len(levels) - 1)] == values
        codes[ok] = pos[ok] + 1
    else:
        cuts = np.unique(np.quantile(known, np.arange(1, bins) / bins))
        codes[ok] = 1 + np.searchsorted(cuts, values[ok])
    return codes


def _encode(x, fields, n, recipe):
    op, *names = recipe
    a, *others = [x[fields.index(name)] for name in names]
    if op in ("grid", "triple"):
        codes = np.zeros(len(a), dtype=np.int32)
        for name in sorted(names):
            v = _bucket(
                x[fields.index(name)], n, 12 if op == "grid" else 5, name in CATEGORIES
            )
            codes = codes * (int(v[:n].max()) + 1) + v
        return codes
    if op == "detail":
        return _bucket(a, n, 384)
    b = others[0]
    if op == "ratio":
        value = a / (1 + np.abs(b))
    elif op == "gap":
        value = a - b
    elif op == "product":
        value = a * b
    else:
        raise ValueError("不支持的组合")
    return _bucket(value, n, 96)


def _prob(logits):
    return 1 / (1 + np.exp(-np.clip(logits, -20, 20)))


def _update(logits, y, codes, rate, penalty):
    """One penalized Newton step per cell with a bounded log-odds adjustment."""
    n = len(y)
    p = _prob(logits[:n])
    train = codes[:n]
    count = int(codes.max()) + 1
    grad = np.bincount(train, weights=y - p, minlength=count)
    hess = np.bincount(train, weights=p * (1 - p), minlength=count)
    logits += (rate * np.clip(grad / (hess + penalty), -1.5, 1.5))[codes]


class _Fold:
    def __init__(self, frame, train, valid):
        self.fields = frame.columns
        self.x = np.ascontiguousarray(frame.x[np.r_[train, valid]].T, dtype=np.float64)
        self.y = frame.y[train]
        rate = self.y.mean()
        self.root = np.full(self.x.shape[1], np.log(rate / (1 - rate)))
        codes = [
            _bucket(v, len(train), 32, name in CATEGORIES)
            for name, v in zip(self.fields, self.x, strict=True)
        ]
        for _ in range(6):
            for code in codes:
                _update(self.root, self.y, code, 0.55, 12)

    def predict(self, path):
        logits = self.root.copy()
        for action in path:
            codes = _encode(self.x, self.fields, len(self.y), action)
            _update(logits, self.y, codes, 0.75, 24)
        return _prob(logits[len(self.y) :])


class Predictor:
    """Cache only the shared, training-only initial state for a particular split."""

    def __init__(self, frame, split, *, confirm=False):
        self.frame = frame
        self.split = split
        self.confirm = confirm
        self.cache = {}

    def predict(self, path):
        mask = (self.split == 0) if self.confirm else (self.split != 0)
        result = np.empty(mask.sum())
        for fold in (0,) if self.confirm else (1, 2, 3):
            if fold not in self.cache:
                train = np.flatnonzero((self.split != 0) & (self.split != fold))
                valid = np.flatnonzero(self.split == fold)
                self.cache[fold] = _Fold(self.frame, train, valid)
            result[self.split[mask] == fold] = self.cache[fold].predict(path)
        return result


class Diagnostics:
    """Cross-fold agreement of residual sums. This ranks ideas, never scores a fit."""

    def __init__(self, frame, split):
        folds = split[split != 0]
        rng = np.random.default_rng(53)
        sample = np.concatenate(
            [rng.permutation(np.flatnonzero(folds == f))[:24000] for f in (1, 2, 3)]
        )
        self.sample = sample
        self.offset = folds[sample].astype(np.int32) - 1
        self.y = frame.y[split != 0][sample]
        x = frame.x[np.flatnonzero(split != 0)[sample]].T
        self.coarse = {}
        self.fine = {}
        for name, v in zip(frame.columns, x, strict=True):
            self.coarse[name] = _bucket(v, len(v), 6, name in CATEGORIES)
            if name not in CATEGORIES:
                self.fine[name] = _bucket(v, len(v), 128)

    def rank(self, p):
        residual = self.y - p[self.sample]

        def agreement(codes):
            size = int(codes.max()) + 1
            ids = codes + self.offset * size
            sums = np.bincount(ids, weights=residual, minlength=3 * size).reshape(
                3, size
            )
            means = sums / np.sqrt(
                25 + np.bincount(ids, minlength=3 * size).reshape(3, size)
            )
            # Off-diagonal terms remove within-fold noise energy.
            a, b, c = means
            return round(float((a @ b + a @ c + b @ c) / 3), 6)

        main = {k: agreement(v) for k, v in self.coarse.items()}
        signals = []
        for a, b in combinations(self.coarse, 2):
            group = self.coarse[a] * (int(self.coarse[b].max()) + 1) + self.coarse[b]
            score = agreement(group) - main[a] - main[b]
            signals.append((round(score, 6), ["grid", a, b]))
        for name, v in self.fine.items():
            signals.append((round(agreement(v) - main[name], 6), ["detail", name]))
        return [
            {"signal": s, "recipe": key} for s, key in sorted(signals, reverse=True)
        ]
