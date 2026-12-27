"""Follow-up experiment. Keep the first study immutable and reuse its base OOF columns."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex

from . import (
    attrition,
    competition,
    discovery,
    discovery_analysis,
    frontier,
    study,
    team_memory,
    team_study,
)
from . import frontier_blend as blend
from . import frontier_models as models
from .discovery_audit import Replay
from .discovery_model import _prob
from .study_store import read

EXTRA = ("ridge", "mined", "boost")
NAMES = (*models.NAMES, *EXTRA)


def staircase(raw, y, signals):
    """Sparse one-hot ridge logit. Cyclic coordinate updates within each IRLS iteration."""
    n = len(y)
    keys = [*models._keys(raw, n, signals), *models._crosses(raw, n)]
    for name, v in raw.items():
        if name in attrition.NUMBERS and np.unique(v[:n]).size > 30:
            cuts = np.unique(np.quantile(v[:n], np.arange(1, 20) / 20))
            keys.append(np.searchsorted(cuts, v).astype(np.int32))
    params = [np.zeros(int(c.max()) + 1) for c in keys]
    z = np.full(
        len(next(iter(raw.values()))), np.log((y.sum() + 0.5) / (n - y.sum() + 0.5))
    )
    for turn in range(10):
        p = _prob(z[:n])
        h = p * (1 - p)
        r = y - p
        intercept = r.sum() / (h.sum() + 1)
        z += intercept
        r -= intercept * h
        order = range(len(keys)) if turn % 2 == 0 else reversed(range(len(keys)))
        for j in order:
            c, w = keys[j], params[j]
            g = np.bincount(c[:n], weights=r, minlength=len(w))
            mass = np.bincount(c[:n], weights=h, minlength=len(w))
            step = (g - 320 * w) / (mass + 320)
            w += step
            change = step[c]
            z += change
            r -= h * change[:n]
    return z


def _bucket(v, n):
    levels = np.unique(v[:n])
    if len(levels) <= 14:
        return models._codes(v, n)
    return np.searchsorted(
        np.unique(np.quantile(v[:n], np.arange(1, 11) / 11)), v
    ).astype(np.int32)


def mine(raw, y, groups, z, seed):
    """Search residual interactions whose two training halves agree, never use validation labels."""
    n = len(y)
    coarse = {k: _bucket(v, n) for k, v in raw.items()}
    p = _prob(z[:n])
    h = p * (1 - p)
    _, index = np.unique(groups, return_inverse=True)
    side = np.random.default_rng(seed).integers(0, 2, int(index.max()) + 1)[index]
    left = (y - p) * side
    right = (y - p) * (1 - side)
    scores = []
    for a, b in combinations(sorted(raw), 2):
        c = coarse[a][:n] * 16 + coarse[b][:n]
        g0 = np.bincount(c, weights=left)
        g1 = np.bincount(c, weights=right)
        mass = np.bincount(c, weights=h)
        score = float(np.sum(g0 * g1 / (mass + 90)))
        if score > 0:
            scores.append((score, a, b))
    result = z.copy()
    trace = []
    for score, a, b in sorted(scores, reverse=True)[:20]:
        c = coarse[a] * 16 + coarse[b]
        p = _prob(result[:n])
        g = np.bincount(c[:n], weights=y - p, minlength=256)
        mass = np.bincount(c[:n], weights=p * (1 - p), minlength=256)
        result += 0.75 * (g / (mass + 90))[c]
        trace.append({"pair": [a, b], "agreement": score})
    return result, trace


def fit(frame, split, fold, seed, signals, threads):
    ix = np.flatnonzero((split != 0) & (split != fold))
    valid = np.flatnonzero(split == fold)
    y = frame.y[ix]
    x = np.ascontiguousarray(frame.x[np.r_[ix, valid]].T)
    raw = dict(zip(frame.columns, x, strict=True))
    z = staircase(raw, y, signals)
    mined, pairs = mine(raw, y, frame.groups[ix], z, seed)
    bins = [models._bins(v, len(ix)) for v in x]
    for key in models.DECIMALS:
        bins.append((np.rint(raw[key] * 10).astype(np.int32) % 10).astype(np.uint8))
    booster = models.tree(np.stack(bins), y, mined, (3, 205, 14, 0.055), threads, seed)
    return _prob(np.stack([v[len(y) :] for v in (z, mined, booster)])), pairs


def batch(journal, name, scope, labels, items, frame, signals, workers):
    def predict():
        models.native()
        with ThreadPoolExecutor(workers) as pool:
            jobs = [
                pool.submit(
                    fit, frame, split, fold, seed * 10 + fold, signals, workers * 3
                )
                for seed, split, fold in items
            ]
            results = [job.result() for job in jobs]
        return np.hstack([r[0] for r in results]), [r[1] for r in results]

    def save(path):
        p, pairs = predict()
        return {"sha256": study._save(path, p), "pairs": pairs}

    runner = discovery.Budget(journal, scope)
    record = runner.step(name, {}, save)
    if isinstance(journal, Replay):
        expected, pairs = predict()
        journal.verify(name, record, lambda: expected, labels)
        if pairs != record["pairs"]:
            raise ValueError("重放筛选不一致")
    return study._restore(journal.path / name, record), record


def _logits(matrix):
    q = np.clip(matrix, 1e-7, 1 - 1e-7)
    return np.log(q / (1 - q))


def run(frame, snapshot, prior, pin, folder, workers=1, audit=False):
    if not 1 <= workers <= 3 or frontier.digest(prior) != pin:
        raise ValueError("前序报告或并行参数不符")
    prev = read(prior)
    spec = prev["protocol"]
    if (
        spec["version"] != "attrition-frontier-v1"
        or spec["base"] != discovery.protocol(frame, snapshot)
        or sha256_hex(spec) != prev["version"]
        or prev["submissions"] != 0
        or spec["models"] != list(models.NAMES)
        or any(
            frontier.digest(Path(__file__).with_name(k)) != v
            for k, v in spec["implementation"].items()
        )
    ):
        raise ValueError("前序版本不一致")
    root = prior.parent.parent
    protocol = {
        "version": "attrition-refinement-v1",
        "prior": pin,
        "models": list(NAMES),
        "source": frontier.digest(Path(__file__)),
        "submissionLimit": 0,
    }
    splits = {s: attrition.partition(frame, s) for s in spec["base"]["seeds"]}
    if audit and not (folder / "report.json").is_file():
        raise ValueError("重放需要完整报告")

    def execute(journal):
        decisions = []
        for (seed, split), g in zip(splits.items(), prev["development"], strict=True):
            if seed != g["seed"] or g["split"] != team_memory.signature(split):
                raise ValueError("折不一致")
            folds = split[split != 0]
            labels = frame.y[split != 0]
            order = np.argsort(folds, kind="stable")
            old = study._restore(root / str(seed) / "oof", g)
            fresh, record = batch(
                journal,
                f"dev-{seed}",
                {"split": g["split"]},
                labels[order],
                [(seed, split, k) for k in (1, 2, 3)],
                frame,
                spec["signals"],
                workers,
            )
            m = np.vstack([old, fresh[:, np.argsort(order)]])
            base = blend.combine(old, [g["weights"][k] for k in models.NAMES])[
                g["pick"]
            ]
            z = _logits(m)
            weights = blend.weights(z, labels)
            fused = _prob(weights @ z)
            accepted = discovery.verdict(
                discovery._measure(labels, folds, base, [], None),
                discovery._measure(labels, folds, fused, [], None),
            )
            decisions.append(
                {
                    "seed": seed,
                    "weights": dict(zip(NAMES, weights, strict=True)),
                    "training": record,
                    "oof": {
                        k: attrition.auc(labels, p)
                        for k, p in zip(
                            (*NAMES, "original", "expanded"),
                            [*m, base, fused],
                            strict=True,
                        )
                    },
                    **accepted,
                }
            )
        seal = team_study._seal(journal, decisions)
        labels = [frame.y[s == 0] for s in splits.values()]
        fresh, record = batch(
            journal,
            "confirm-all",
            {"seal": seal},
            np.concatenate(labels),
            [(seed, split, 0) for seed, split in splits.items()],
            frame,
            spec["signals"],
            workers,
        )
        old = study._restore(root / "final/confirm-all", prev)
        if old.shape[1] != fresh.shape[1]:
            raise ValueError("确认集大小不符")
        rows = []
        start = 0
        for g, d, y in zip(prev["development"], decisions, labels, strict=True):
            ix = slice(start, start + len(y))
            start += len(y)
            base = blend.combine(old[:, ix], [g["weights"][k] for k in models.NAMES])[
                g["pick"]
            ]
            more = fresh[:, ix]
            fused = _prob(
                [d["weights"][k] for k in NAMES]
                @ _logits(np.vstack([old[:, ix], more]))
            )
            selected = fused if d["accepted"] else base
            outputs = {
                **dict(zip(EXTRA, more, strict=True)),
                "original": base,
                "expanded": fused,
                "selected": selected,
            }
            rows.append(
                {
                    "seed": d["seed"],
                    "scores": {k: attrition.auc(y, v) for k, v in outputs.items()},
                    "paired": {
                        a + "-" + b: discovery_analysis.paired(
                            y, outputs[a], outputs[b]
                        )
                        for a, b in [
                            ("selected", "original"),
                            ("mined", "ridge"),
                            ("boost", "mined"),
                        ]
                    },
                }
            )
        return {
            "version": journal.key,
            "protocol": protocol,
            "scope": "offline",
            "submissions": 0,
            "development": decisions,
            "seal": seal,
            "training": record,
            "confirmation": rows,
            "means": {
                k: float(np.mean([r["scores"][k] for r in rows]))
                for k in rows[0]["scores"]
            },
        }

    report, proof = team_study._checked(folder, protocol, audit, execute)
    return proof if audit else report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("train", "snapshot", "prior", "output"):
        parser.add_argument("--" + k, type=Path, required=True)
    parser.add_argument("--prior-sha256", required=True)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    snapshot = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    frame = attrition.load(args.train, snapshot, "official")
    r = run(
        frame,
        snapshot,
        args.prior,
        args.prior_sha256,
        args.output,
        args.workers,
        args.audit,
    )
    print(json.dumps(r if args.audit else r["means"], allow_nan=False))


if __name__ == "__main__":
    main()
