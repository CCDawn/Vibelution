"""Exploratory class-conditional Gaussian copula on the same sealed splits."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import NormalDist

import numpy as np

from core.infrastructure.canonical_json import sha256_hex

from . import (
    attrition,
    competition,
    deep,
    deep_blend,
    discovery,
    discovery_analysis,
    frontier,
    frontier_blend,
    frontier_refine,
    study,
    team_memory,
    team_study,
)
from .discovery_model import _prob
from .study_store import read


def correction(train, valid):
    """Log density relative to a product of marginals, using midpoints for ties."""
    x = np.empty_like(train, dtype=float)
    z = np.empty_like(valid, dtype=float)
    normal = NormalDist()
    for j, column in enumerate(train.T):
        levels, inv, counts = np.unique(column, return_counts=True, return_inverse=True)
        # Match sparse income grouping upstream. Training categories only.
        edges = np.cumsum(counts + 3) / (len(train) + 3 * len(counts))
        points = edges - 0.5 * (counts + 3) / (len(train) + 3 * len(counts))
        values = np.array([normal.inv_cdf(float(a)) for a in points])
        x[:, j] = values[inv]
        z[:, j] = np.interp(valid[:, j], levels, values)
    x -= x.mean(axis=0)
    x /= np.maximum(x.std(axis=0), 1e-8)
    r = x.T @ x / len(x)
    np.fill_diagonal(r, 1)
    eye = np.eye(len(r))
    r = 0.95 * r + 0.05 * eye
    delta = np.linalg.inv(r) - eye
    return -0.5 * (np.linalg.slogdet(r)[1] + np.sum((z @ delta) * z, axis=1))


def score(frame, split, fold, marginal):
    train = (split != 0) & (split != fold)
    valid = split == fold
    indices = [i for i, k in enumerate(frame.columns) if k in attrition.NUMBERS]
    x = frame.x[:, indices]
    x[:, indices.index(frame.columns.index("monthly_income"))] //= 50
    base = frontier_refine._logits(marginal)
    for c in (0, 1):
        base += (2 * c - 1) * correction(x[train][frame.y[train] == c], x[valid])
    return _prob(base)


def _anchor(matrix, d):
    return deep_blend._apply(deep_blend.logits(matrix), d["weights"][d["pick"]])


def _combine(old, new, w):
    return _prob(w @ frontier_refine._logits(np.stack([old, new])))


def run(frame, snapshot, prior, root, pin, folder, audit=False):
    path = root / "study/final/report.json"
    if frontier.digest(path) != pin:
        raise ValueError("主报告不匹配")
    report = read(path)
    spec = report["protocol"]
    base = discovery.protocol(frame, snapshot)
    if (
        base != spec["base"]
        or spec["version"] != "attrition-deep-v1"
        or report["version"] != sha256_hex(spec)
        or report["submissions"] != 0
        or report["scope"] != "offline"
        or read(path.parent / "seal/request.json")["scope"]
        != {"decisions": sha256_hex(report["development"])}
        or any(
            frontier.digest(Path(__file__).with_name(k)) != v
            for k, v in spec["implementation"].items()
        )
    ):
        raise ValueError("主报告协议不符")
    first, second = deep._history(prior, spec["prior"], base)
    splits = [attrition.partition(frame, seed) for seed in base["seeds"]]
    protocol = {
        "version": "attrition-copula-v1",
        "parent": pin,
        "source": frontier.digest(Path(__file__)),
        "submissionLimit": 0,
    }

    def execute(journal):
        choices = []
        for g, h, d, split in zip(
            first["development"],
            second["development"],
            report["development"],
            splits,
            strict=True,
        ):
            seed = d["seed"]
            if (
                g["seed"] != seed
                or h["seed"] != seed
                or d["split"] != team_memory.signature(split)
            ):
                raise ValueError("跨组选择")
            folds = split[split != 0]
            labels = frame.y[split != 0]
            old = study._restore(prior / "study" / str(seed) / "oof", g)
            extra = study._restore(prior / "refinement" / f"dev-{seed}", h["training"])
            new = study._restore(root / "study" / str(seed) / "oof", d)
            idx = np.argsort(np.argsort(folds, kind="stable"))
            parent = _anchor(np.vstack([old, extra[:, idx], new]), d)

            def predict(split=split, folds=folds, new=new):
                out = np.empty(len(folds))
                with ThreadPoolExecutor(3) as pool:
                    jobs = {
                        f: pool.submit(score, frame, split, f, new[0, folds == f])
                        for f in (1, 2, 3)
                    }
                    for f, job in jobs.items():
                        out[folds == f] = job.result()
                return out

            budget = discovery.Budget(journal, {"seed": seed})
            p, digest = budget.predictions(f"dev-{seed}", {}, predict, labels)
            w = frontier_blend.weights(
                frontier_refine._logits(np.stack([parent, p])), labels
            )
            candidate = _combine(parent, p, w)

            def measure(v, y=labels, f=folds):
                return discovery._measure(y, f, v, [], None)

            choices.append(
                {
                    "seed": seed,
                    "weights": w,
                    "sha256": digest,
                    "auc": attrition.auc(labels, p),
                    **discovery.verdict(measure(parent), measure(candidate)),
                }
            )
        seal = team_study._seal(journal, choices)
        old = study._restore(prior / "study/final/confirm-all", first)
        extra = study._restore(prior / "refinement/confirm-all", second["training"])
        new = study._restore(root / "study/final/confirm-all", report)
        ys = [frame.y[v == 0] for v in splits]
        div = np.cumsum([len(v) for v in ys])[:-1]

        def confirm():
            with ThreadPoolExecutor(3) as pool:
                jobs = [
                    pool.submit(score, frame, s, 0, m)
                    for s, m in zip(splits, np.split(new[0], div), strict=True)
                ]
                return np.concatenate([j.result() for j in jobs])

        runner = discovery.Budget(journal, {"seal": seal})
        probs, sha = runner.predictions("confirm-all", {}, confirm, np.concatenate(ys))
        rows = []
        matrices = np.split(np.vstack([old, extra, new]), div, axis=1)
        for g, d, y, m, p in zip(
            report["development"],
            choices,
            ys,
            matrices,
            np.split(probs, div),
            strict=True,
        ):
            parent = _anchor(m, g)
            mixed = _combine(parent, p, d["weights"])
            outputs = {
                "p10": parent,
                "independent": m[len(deep_blend.BASE)],
                "conditional": m[len(deep_blend.BASE) + 1],
                "copula": p,
                "mixed": mixed,
                "selected": mixed if d["accepted"] else parent,
            }
            rows.append(
                {
                    "seed": g["seed"],
                    "scores": {k: attrition.auc(y, v) for k, v in outputs.items()},
                    "copulaMinusIndependent": discovery_analysis.paired(
                        y, p, outputs["independent"]
                    ),
                }
            )
        return {
            "version": journal.key,
            "protocol": protocol,
            "scope": "offline",
            "submissions": 0,
            "seal": seal,
            "development": choices,
            "confirmation": rows,
            "sha256": sha,
            "means": {
                k: float(np.mean([r["scores"][k] for r in rows]))
                for k in rows[0]["scores"]
            },
        }

    if audit and not (folder / "report.json").is_file():
        raise ValueError("复核需要完整报告")
    report, proof = team_study._checked(folder, protocol, audit, execute)
    return proof if audit else report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("snapshot", "train", "prior", "root", "output"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    snap = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    frame = attrition.load(args.train, snap, "official")
    r = run(frame, snap, args.prior, args.root, args.pin, args.output, args.audit)
    print(json.dumps(r if args.audit else r["means"], allow_nan=False))


if __name__ == "__main__":
    main()
