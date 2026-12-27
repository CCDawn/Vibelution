"""P10. Offline neural and class-conditional learners on the locked P9 cohorts."""

from __future__ import annotations

import argparse
import json
import multiprocessing
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex
from core.infrastructure.file_lock import cross_process_file_lock

from . import (
    attrition,
    competition,
    deep_blend,
    deep_models,
    discovery,
    discovery_analysis,
    frontier,
    frontier_blend,
    frontier_refine,
    study,
    team_memory,
    team_study,
)
from .study_store import read, write


def _history(root, pin, base):
    second = root / "refinement/report.json"
    first = root / "study/final/report.json"
    if frontier.digest(second) != pin:
        raise ValueError("P9 摘要不符")
    b = read(second)
    if frontier.digest(first) != b["protocol"]["prior"]:
        raise ValueError("首轮报告不符")
    a = read(first)
    for path, report, version in (
        (first, a, "attrition-frontier-v1"),
        (second, b, "attrition-refinement-v1"),
    ):
        seal = read(path.parent / "seal/request.json")
        spec = report["protocol"]
        if (
            report["version"] != sha256_hex(spec)
            or spec["version"] != version
            or report["submissions"] != 0
            or report["scope"] != "offline"
            or spec["submissionLimit"] != 0
            or seal["job"] != report["seal"]
            or seal["scope"] != {"decisions": sha256_hex(report["development"])}
        ):
            raise ValueError("历史封存失效")
    if (
        base != a["protocol"]["base"]
        or list(deep_blend.BASE) != b["protocol"]["models"]
        or b["protocol"]["source"] != frontier.digest(Path(frontier_refine.__file__))
    ):
        raise ValueError("实验版本或分组协议不一致")
    return a, b


def _fit(frame, split, fold, seed):
    fit = np.flatnonzero((split != 0) & (split != fold))
    valid = np.flatnonzero(split == fold)
    return deep_models.fit(
        frame.columns,
        frame.x[np.r_[fit, valid]],
        frame.y[fit],
        frame.groups[fit],
        10 * seed + fold,
    )


def _develop(folder, spec, frame, split, root, first, second, workers, audit):
    seed = first["seed"]
    scope = {"seed": seed, "split": team_memory.signature(split)}
    if second["seed"] != seed or first["split"] != scope["split"]:
        raise ValueError("跨组历史")
    folds = split[split != 0]
    labels = frame.y[split != 0]

    def train():
        out = np.empty((len(deep_models.NAMES), len(folds)))
        with ThreadPoolExecutor(workers) as pool:
            jobs = {f: pool.submit(_fit, frame, split, f, seed) for f in (1, 2, 3)}
            for f, job in jobs.items():
                out[:, folds == f] = job.result()
        return out

    def execute(journal):
        base = study._restore(root / "study" / str(seed) / "oof", first)
        more = study._restore(root / "refinement" / f"dev-{seed}", second["training"])
        # P9 supplementary OOF files concatenate folds 1..3 rather than row order.
        order = np.argsort(folds, kind="stable")
        old = np.vstack([base, more[:, np.argsort(order)]])
        weights = second["weights"]
        if not second["accepted"]:
            if first["pick"] == "stack":
                weights = {k: first["weights"].get(k, 0) for k in deep_blend.BASE}
            elif first["pick"] == "equal":
                weights = {
                    k: float(k in first["weights"]) / len(first["weights"])
                    for k in deep_blend.BASE
                }
            else:
                weights = {k: float(k == first["pick"]) for k in deep_blend.BASE}
        score = attrition.auc(
            labels, deep_blend._apply(frontier_refine._logits(old), weights)
        )
        if (
            abs(score - second["oof"]["expanded" if second["accepted"] else "original"])
            > 1e-12
        ):
            raise ValueError("P9 折外预测无法对齐")
        runner = discovery.Budget(journal, scope)
        p, digest = runner.predictions("oof", {}, train, labels)
        decision = deep_blend.decide(np.vstack([old, p]), labels, folds, weights)
        return {
            **scope,
            **decision,
            "sha256": digest,
            "priorOOF": score,
            "cost": runner.cost,
            "seal": team_study._seal(journal, decision),
        }

    return team_study._checked(
        folder / str(seed), {**scope, "run": sha256_hex(spec)}, audit, execute
    )


def _confirm(journal, groups, spec, splits, frame, root, reports, workers):
    seal = team_study._seal(journal, groups)
    first, second = reports
    prior = study._restore(root / "study/final/confirm-all", first)
    more = study._restore(root / "refinement/confirm-all", second["training"])
    labels = [frame.y[v == 0] for v in splits.values()]

    def train():
        with ThreadPoolExecutor(workers) as pool:
            jobs = [
                pool.submit(_fit, frame, split, 0, seed)
                for seed, split in splits.items()
            ]
            return np.hstack([job.result() for job in jobs])

    runner = discovery.Budget(journal, {"seal": seal})
    p, digest = runner.predictions("confirm-all", {}, train, np.concatenate(labels))
    data = np.vstack([prior, more, p])
    if data.shape[1] != sum(map(len, labels)):
        raise ValueError("确认集行数不符")
    rows = []
    start = 0
    for g, y, ref in zip(groups, labels, second["confirmation"], strict=True):
        scores = deep_blend.predict(data[:, start : start + len(y)], g)
        start += len(y)
        auc = {k: attrition.auc(y, v) for k, v in scores.items()}
        if (
            g["seed"] != ref["seed"]
            or abs(auc["p9"] - ref["scores"]["selected"]) > 1e-12
        ):
            raise ValueError("P9 确认分无法复现")
        pairs = [
            ("selected", "p9"),
            ("conditional", "independent"),
            ("all", "plus_density"),
            ("all", "plus_mlp"),
            ("plus_mlp", "refit"),
            ("plus_density", "refit"),
        ]
        rows.append(
            {
                "seed": g["seed"],
                "scores": auc,
                "rows": len(y),
                "paired": {
                    a + "-" + b: discovery_analysis.paired(y, scores[a], scores[b])
                    for a, b in pairs
                },
            }
        )
    return {
        "version": journal.key,
        "scope": "offline",
        "submissions": 0,
        "protocol": spec,
        "development": groups,
        "seal": seal,
        "confirmation": rows,
        "sha256": digest,
        "cost": runner.cost,
        "means": {
            k: float(np.mean([r["scores"][k] for r in rows])) for k in rows[0]["scores"]
        },
    }


def run(frame, snapshot, root, pin, folder, workers=1, audit=False):
    if not 1 <= workers <= 3:
        raise ValueError("仅允许并行 1 至 3 组")
    base = discovery.protocol(frame, snapshot)
    first, second = _history(root, pin, base)
    modules = (
        deep_models,
        deep_blend,
        frontier,
        frontier_refine,
        frontier_blend,
        discovery_analysis,
        team_study,
        team_memory,
        sys.modules[__name__],
    )
    spec = {
        "version": "attrition-deep-v1",
        "base": base,
        "prior": pin,
        "models": list(deep_blend.ALL),
        "primary": "selected minus p9",
        "submissionLimit": 0,
        "implementation": {
            p.name: frontier.digest(p) for p in (Path(m.__file__) for m in modules)
        },
    }
    splits = {s: attrition.partition(frame, s) for s in base["seeds"]}
    if [g["seed"] for g in first["development"]] != list(splits):
        raise ValueError("历史顺序异常")
    if audit and not (folder / "final/report.json").is_file():
        raise ValueError("缺少完整报告")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with cross_process_file_lock(folder / "deep", timeout=0):
        path = folder / "protocol.json"
        if path.exists():
            if read(path) != spec:
                raise ValueError("实验协议变化")
        elif audit or any(p.is_dir() for p in folder.iterdir()):
            raise ValueError("已有记录缺失协议")
        else:
            write(path, spec)
        args = [
            (folder, spec, frame, s, root, a, b, workers, audit)
            for s, a, b in zip(
                splits.values(),
                first["development"],
                second["development"],
                strict=True,
            )
        ]
        if workers == 1:
            studies = [_develop(*a) for a in args]
        else:
            with ProcessPoolExecutor(
                workers, mp_context=multiprocessing.get_context("spawn")
            ) as pool:
                pending = [pool.submit(_develop, *a) for a in args]
                studies = [j.result() for j in pending]
        groups = [a for a, _ in studies]

        def evaluate(journal):
            return _confirm(
                journal, groups, spec, splits, frame, root, (first, second), workers
            )

        report, proof = team_study._checked(folder / "final", spec, audit, evaluate)
        if audit:
            start = read(folder / "final/seal/request.json")["started"]
            if any(
                read(folder / str(s) / "seal/settled.json")["at"] > start
                for s in splits
            ):
                raise ValueError("封存顺序异常")
            return {
                "version": report["version"],
                "development": [b for _, b in studies],
                "confirmation": proof,
                "means": report["means"],
                "submissions": 0,
            }
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link")
    for name in ("train", "snapshot", "prior", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--prior-sha256", required=True)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    snap = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    if competition.parse_link(args.link) != snap.slug:
        raise ValueError("比赛不匹配")
    frame = attrition.load(args.train, snap, "official")
    report = run(
        frame,
        snap,
        args.prior,
        args.prior_sha256,
        args.output,
        args.workers,
        args.audit,
    )
    print(json.dumps(report if args.audit else report["means"], allow_nan=False))


if __name__ == "__main__":
    main()
