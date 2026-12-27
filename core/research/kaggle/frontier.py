"""P9. Pinned method evidence, grouped OOF stack and blind-to-selection replay."""

from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex
from core.infrastructure.file_lock import cross_process_file_lock
from scripts.windowless_subprocess import no_window_subprocess_kwargs

from . import (
    attrition,
    competition,
    discovery,
    discovery_analysis,
    study,
    team_memory,
    team_study,
)
from . import frontier_blend as blend
from . import frontier_models as models
from . import frontier_search as search
from .study_store import read, write


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def protocol(frame, snapshot, catalog, pin):
    records = catalog["records"]
    flags = search.support(records)
    if (
        catalog["competition"] != competition.ATTRITION
        or catalog["support"] != flags
        or not {"hist", "encoding", "margin", "stack"}.issubset(flags)
        or len(records) > 14
        or any(not search.REF.fullmatch(i["ref"]) for i in records)
    ):
        raise ValueError("缺少足够的同场方法依据")
    paths = [
        Path(m.__file__)
        for m in (
            sys.modules[__name__],
            models,
            blend,
            search,
            team_memory,
            team_study,
            discovery_analysis,
        )
    ]
    compiler = subprocess.check_output(
        ["g++", "-dumpfullversion"],
        text=True,
        timeout=15,
        **no_window_subprocess_kwargs(),
    ).strip()
    return {
        "version": "attrition-frontier-v1",
        "base": discovery.protocol(frame, snapshot),
        "prior": pin,
        "catalog": sha256_hex(catalog),
        "signals": sorted(flags),
        "models": list(models.NAMES),
        "nativeCompiler": compiler,
        "primary": "selected minus p8classic",
        "submissionLimit": 0,
        "implementation": {p.name: digest(p) for p in [*paths, models.NATIVE]},
    }


def _fit(frame, split, fold, signals, seed, threads):
    train = np.flatnonzero((split != 0) & (split != fold))
    valid = np.flatnonzero(split == fold)
    return models.fit(
        frame.columns,
        frame.x[np.r_[train, valid]],
        frame.y[train],
        frame.groups[train],
        signals,
        threads,
        seed * 10 + fold,
    )


def _develop(folder, spec, frame, seed, split, workers, audit):
    scope = {"seed": seed, "split": team_memory.signature(split)}
    local = {**scope, "run": sha256_hex(spec)}
    dev = split != 0
    folds = split[dev]
    labels = frame.y[dev]

    def predict():
        models.native()
        result = np.empty((len(models.NAMES), len(folds)))
        with ThreadPoolExecutor(workers) as pool:
            jobs = {
                f: pool.submit(_fit, frame, split, f, spec["signals"], seed, workers)
                for f in (1, 2, 3)
            }
            for f, job in jobs.items():
                result[:, folds == f] = job.result()
        return result

    def execute(journal):
        runner = discovery.Budget(journal, scope)
        p, sha = runner.predictions("oof", {}, predict, labels)
        decision = blend.decide(p, labels, folds)
        return {
            **scope,
            **decision,
            "sha256": sha,
            "cost": runner.cost,
            "seal": team_study._seal(journal, decision),
        }

    return team_study._checked(folder / str(seed), local, audit, execute)


def _baseline(prior, spec, groups):
    if digest(prior) != spec["prior"]:
        raise ValueError("P8 报告摘要不符")
    old = read(prior)
    past = old["protocol"]
    if (
        old["version"] != sha256_hex(past)
        or past["version"] != "attrition-evolution-v1"
        or past["base"] != spec["base"]
        or old["submissions"] != 0
        or old["scope"] != "offline"
        or read(prior.parent / "seal/request.json")["scope"]
        != {"decisions": sha256_hex(old["development"])}
    ):
        raise ValueError("P8 来源不符")
    anchors = {}
    order = ["p7", *past["arms"]]
    for g, old_g, row in zip(
        groups, old["development"], old["confirmation"], strict=True
    ):
        seed = g["seed"]
        if seed != old_g["seed"] or row["seed"] != seed or g["split"] != old_g["split"]:
            raise ValueError("P8 分组不符")
        p = study._restore(prior.parent / f"confirm-{seed}", row)
        anchors[seed] = {f"p8{k}": p[order.index(k)] for k in ("classic", "evolved")}
    return anchors


def _score(group, p, labels, anchor):
    seed = group["seed"]
    outputs = blend.combine(p, [group["weights"][k] for k in models.NAMES])
    outputs["selected"] = outputs[group["pick"]]
    outputs["single"] = outputs[group["bestSingle"]]
    outputs.update(anchor)
    pairs = [
        ("selected", "p8classic"),
        ("selected", "p8evolved"),
        ("selected", "tree"),
        ("interactions", "value"),
        ("joint_gam", "additive"),
        ("offset", "cold"),
        ("rich", "offset"),
        ("stack", "single"),
    ]
    return {
        "seed": seed,
        "rows": len(labels),
        "scores": {k: attrition.auc(labels, v) for k, v in outputs.items()},
        "paired": {
            a + "-" + b: discovery_analysis.paired(labels, outputs[a], outputs[b])
            for a, b in pairs
        },
    }


def _confirm(journal, spec, groups, frame, splits, prior, workers):
    seal = team_study._seal(journal, groups)
    anchors = _baseline(prior, spec, groups)
    labels = [frame.y[s == 0] for s in splits.values()]

    def predict():
        models.native()
        with ThreadPoolExecutor(workers) as pool:
            jobs = [
                pool.submit(_fit, frame, s, 0, spec["signals"], seed, workers**2)
                for seed, s in splits.items()
            ]
            return np.hstack([x.result() for x in jobs])

    runner = discovery.Budget(journal, {"seal": seal})
    predictions, sha = runner.predictions(
        "confirm-all", {}, predict, np.concatenate(labels)
    )
    partitions = np.split(predictions, np.cumsum([len(x) for x in labels])[:-1], axis=1)
    rows = [
        _score(g, p, y, anchors[g["seed"]])
        for g, p, y in zip(groups, partitions, labels, strict=True)
    ]
    return {
        "version": journal.key,
        "protocol": spec,
        "scope": "offline",
        "submissions": 0,
        "development": groups,
        "seal": seal,
        "confirmation": rows,
        "sha256": sha,
        "cost": runner.cost,
        "means": {
            k: float(np.mean([r["scores"][k] for r in rows])) for k in rows[0]["scores"]
        },
    }


def run(frame, snapshot, catalog, prior, pin, folder, *, workers=1, audit=False):
    if not 1 <= workers <= 3 or digest(prior) != pin:
        raise ValueError("并行数或历史摘要不符")
    spec = protocol(frame, snapshot, catalog, pin)
    splits = {s: attrition.partition(frame, s) for s in spec["base"]["seeds"]}
    if audit and not (folder / "final/report.json").is_file():
        raise ValueError("无完整报告")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with cross_process_file_lock(folder / "frontier", timeout=0):
        path = folder / "protocol.json"
        if path.exists():
            if read(path) != spec:
                raise ValueError("来源、代码或训练协议发生变化")
        elif audit or any(p.is_dir() for p in folder.iterdir()):
            raise ValueError("缺失协议")
        else:
            write(path, spec)
        args = [(folder, spec, frame, k, v, workers, audit) for k, v in splits.items()]
        if workers == 1:
            trials = [_develop(*a) for a in args]
        else:
            with ProcessPoolExecutor(
                workers, mp_context=multiprocessing.get_context("spawn")
            ) as pool:
                jobs = [pool.submit(_develop, *a) for a in args]
                trials = [j.result() for j in jobs]
        groups = [t[0] for t in trials]

        def evaluate(journal):
            return _confirm(journal, spec, groups, frame, splits, prior, workers)

        report, proof = team_study._checked(folder / "final", spec, audit, evaluate)
        if audit:
            start = read(folder / "final/seal/request.json")["started"]
            if any(
                read(folder / str(s) / "seal/settled.json")["at"] > start
                for s in splits
            ):
                raise ValueError("P9 封存次序错误")
            return {
                "version": report["version"],
                "means": report["means"],
                "development": [t[1] for t in trials],
                "confirmation": proof,
                "submissions": 0,
            }
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link")
    for field in ("train", "snapshot", "catalog", "prior", "output"):
        parser.add_argument("--" + field, required=True, type=Path)
    parser.add_argument("--prior-sha256", required=True)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    snap = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    if competition.parse_link(args.link) != snap.slug:
        raise ValueError("比赛不一致")
    frame = attrition.load(args.train, snap, "official")
    result = run(
        frame,
        snap,
        read(args.catalog),
        args.prior,
        args.prior_sha256,
        args.output,
        workers=args.workers,
        audit=args.audit,
    )
    print(json.dumps(result if args.audit else result["means"], allow_nan=False))


if __name__ == "__main__":
    main()
