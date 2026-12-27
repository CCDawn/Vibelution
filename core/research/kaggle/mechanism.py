"""P11 offline mechanism tests on new confirmation rows for employee attrition."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex

from . import (
    attrition,
    competition,
    deep,
    deep_blend,
    deep_models,
    discovery,
    discovery_analysis,
    frontier,
    frontier_models,
    frontier_refine,
    study,
    study_audit,
    study_store,
    team_memory,
    team_study,
)
from . import mechanism_blend as blend
from . import mechanism_features as features
from .discovery_audit import Replay
from .study_store import read

SEED = 61228
OLD = (137, 139, 149)


def partition(frame):
    """Sample groups outside all old holdouts. No label balancing of new blocks."""
    rng = np.random.default_rng(SEED)
    old = np.logical_or.reduce([attrition.partition(frame, s) == 0 for s in OLD])
    groups = frame.groups
    eligible = rng.permutation(np.unique(groups[~old]))
    count = len(np.unique(groups)) // 5
    if count < 3 or count > len(eligible):
        raise ValueError("未入旧留出集的分组不足")
    registry = np.zeros(int(groups.max()) + 1, dtype=np.int8)
    # Negative indices are non-overlapping blocks of the same primary holdout.
    registry[eligible[:count]] = -(1 + np.arange(count) % 3)
    dev = rng.permutation(np.unique(groups[registry[groups] == 0]))
    registry[dev] = 1 + np.arange(len(dev)) % 3
    blocks = registry[groups]
    if (old & (blocks < 0)).any() or not (blocks != 0).all():
        raise ValueError("留出集交叠")
    return blocks


def _protocol(frame, snapshot, prior, pin, blocks):
    if frontier.digest(prior) != pin:
        raise ValueError("P10 报告摘要不符")
    parent = read(prior)
    plan = parent["protocol"]
    base = discovery.protocol(frame, snapshot)
    if (
        plan["version"] != "attrition-deep-v1"
        or plan["base"] != base
        or parent["version"] != sha256_hex(plan)
        or parent["scope"] != "offline"
        or parent["submissions"] != 0
        or plan["models"] != list(deep_blend.ALL)
        or [g["seed"] for g in parent["development"]] != list(OLD)
        or any(g["pick"] != "plus_mlp" for g in parent["development"])
        or read(prior.parent / "seal/request.json")["scope"]
        != {"decisions": sha256_hex(parent["development"])}
    ):
        raise ValueError("P10 方案或训练数据不匹配")
    folder = Path(__file__).parent
    paths = [
        folder / k
        for k in (
            "deep_models.py",
            "deep_blend.py",
            "frontier.py",
            "frontier_refine.py",
            "frontier_blend.py",
            "discovery_analysis.py",
            "team_study.py",
            "team_memory.py",
            "deep.py",
        )
    ]
    if set(plan["implementation"]) != {p.name for p in paths}:
        raise ValueError("P10 源码清单异常")
    paths.extend(
        [
            frontier_models.NATIVE,
            Path(__file__),
            *(
                Path(m.__file__)
                for m in (blend, features, frontier_models, study_audit)
            ),
        ]
    )
    source = {p.name: frontier.digest(p) for p in paths}
    if any(source.get(k) != v for k, v in plan["implementation"].items()):
        raise ValueError("对照实现变化")
    return {
        "version": "attrition-mechanism-v1",
        "prior": pin,
        "data": frame.digest,
        "competition": snapshot.url,
        "implementation": source,
        "seed": SEED,
        "split": team_memory.signature(blocks),
        "excludedHoldouts": list(OLD),
        "models": list(blend.NAMES),
        "signals": list(features.SIGNALS),
        "splitRule": "20% groups outside P9/P10 confirmations, 3 development folds",
        "primary": "paired pooled holdout AUC selected minus refitted P10",
        "selection": base["promotion"],
        "submissionLimit": 0,
    }


def _fit(frame, split, fold, kind, threads):
    seed = SEED * 10 + fold
    if kind == "base":
        return frontier._fit(frame, split, fold, features.SIGNALS, SEED, threads), {}
    if kind == "refine":
        p, _ = frontier_refine.fit(frame, split, fold, seed, features.SIGNALS, threads)
        return p, {}
    if kind == "mlp":
        return deep._fit(frame, split, fold, SEED)[[deep_models.NAMES.index("mlp")]], {}
    train = np.flatnonzero((split != 0) & (split != fold))
    valid = np.flatnonzero(split == fold)
    return features.fit(
        frame.columns,
        frame.x[np.r_[train, valid]],
        frame.y[train],
        frame.groups[train],
        seed,
        threads,
    )


def _batch(journal, frame, split, confirm, workers):
    name = "confirm-models" if confirm else "oof"
    mask = (split == 0) if confirm else (split != 0)
    folds = (0,) if confirm else (1, 2, 3)
    kinds = ("base", "refine", "mlp", "mechanism")
    threads = 3 if len(folds) > 1 else 6

    def train():
        frontier_models.native()
        matrix = np.empty((len(blend.NAMES), int(mask.sum())))
        traces = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = {
                (f, k): pool.submit(_fit, frame, split, f, k, threads)
                for k in kinds
                for f in folds
            }
            for fold in folds:
                results = [jobs[fold, k].result() for k in kinds]
                matrix[:, split[mask] == fold] = np.vstack([p for p, _ in results])
                traces.append(results[-1][1])
        return matrix, traces

    def save(path):
        with study_store.limits(1200, 1800):
            p, traces = train()
            return {"sha256": study._save(path, p), "diagnostics": traces}

    record = journal.step(name, {"folds": list(folds)}, save)["value"]
    if isinstance(journal, Replay):
        matrix, traces = train()
        journal.verify(name, record, lambda: matrix, frame.y[mask])
        if traces != record["diagnostics"]:
            raise ValueError("特征诊断无法复现")
    return study._restore(journal.path / name, record), record


def _score(y, out, group):
    scores = {k: attrition.auc(y, p) for k, p in out.items()}
    if any(
        abs(study_audit.concordance(y, out[k]) - v) > 1e-12 for k, v in scores.items()
    ):
        raise ValueError("计分复核未通过")
    paired = {
        a + "-" + b: discovery_analysis.paired(y, out[a], out[b])
        for a, b in (
            ("selected", "p10"),
            ("adaptive", "static"),
            ("static", "p10"),
            ("structure", "raw_tree"),
            ("pairs", "structure"),
            ("triples", "pairs"),
        )
    }
    slices = blend.attribution(y, out, group)
    if abs(sum(r["gain"] for r in slices) - paired["selected-p10"]["delta"]) > 1e-12:
        raise ValueError("误差分解不守恒")
    return {"scores": scores, "paired": paired, "attribution": slices, "rows": len(y)}


def run(frame, snapshot, prior, pin, folder, workers=1, audit=False):
    if workers not in range(1, 10) or not np.isfinite(frame.x).all():
        raise ValueError("并发或训练字段无效")
    blocks = partition(frame)
    spec = _protocol(frame, snapshot, prior, pin, blocks)
    split = np.maximum(0, blocks)
    dev = split > 0
    raw = dict(zip(frame.columns, frame.x.T, strict=True))
    flags = np.logical_or.reduce(list(features.conflicts(raw).values()))

    def execute(journal):
        oof, training = _batch(journal, frame, split, False, workers)
        decision = blend.decide(oof, flags[dev], frame.y[dev], split[dev])
        seal = journal.step(
            "seal",
            {"decision": sha256_hex(decision), "oof": training["sha256"]},
            lambda _: {},
        )
        confirm, artifact = _batch(journal, frame, split, True, workers)
        out, group = blend.predict(confirm, flags[~dev], decision)
        labels = frame.y[~dev]
        result = _score(labels, out, group)
        checks = []
        for block in (1, 2, 3):
            mask = blocks[~dev] == -block
            checks.append(
                {
                    "block": block,
                    "rows": int(mask.sum()),
                    **{
                        k: attrition.auc(labels[mask], out[k][mask])
                        for k in ("p10", "selected")
                    },
                }
            )
        return {
            "version": journal.key,
            "protocol": spec,
            "scope": "offline",
            "submissions": 0,
            "training": training,
            "development": decision,
            "seal": seal["job"],
            "confirmation": result,
            "blocks": checks,
            "artifact": artifact,
        }

    report, proof = team_study._checked(folder, spec, audit, execute)
    return proof if audit else report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("link")
    for field in ("snapshot", "train", "prior", "output"):
        cli.add_argument("--" + field, type=Path, required=True)
    cli.add_argument("--prior-sha256", required=True)
    cli.add_argument("--workers", type=int, default=1)
    cli.add_argument("--audit", action="store_true")
    args = cli.parse_args()
    snap = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    if competition.parse_link(args.link) != snap.slug:
        raise ValueError("比赛不一致")
    data = attrition.load(args.train, snap, "official")
    result = run(
        data, snap, args.prior, args.prior_sha256, args.output, args.workers, args.audit
    )
    print(json.dumps(result if args.audit else result["confirmation"], allow_nan=False))


if __name__ == "__main__":
    main()
