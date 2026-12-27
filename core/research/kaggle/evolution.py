"""Offline continuation from a verified P7 team model. No competition writes."""

from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex
from core.infrastructure.file_lock import cross_process_file_lock

from . import (
    attrition,
    competition,
    discovery,
    discovery_analysis,
    discovery_model,
    team_memory,
    team_policy,
    team_study,
)
from . import evolution_memory as memory
from . import evolution_model as model
from . import evolution_policy as policy
from .study_store import read, write


def _protocol(base, pin):
    modules = (
        memory,
        model,
        policy,
        team_memory,
        team_policy,
        team_study,
        discovery_analysis,
        sys.modules[__name__],
    )
    return {
        "version": "attrition-evolution-v1",
        "base": base,
        "history": pin,
        "submissionLimit": 0,
        "primary": "evolved minus classic at matched requested recipes",
        "arms": list(policy.ARMS),
        "trials": policy.TRIALS,
        "callsPerPanel": len(policy.ROLES),
        "implementation": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (Path(m.__file__) for m in modules)
        },
    }


def _explore(
    journal, scope, source, arm, engine, diagnostics, root, p0, choose, shared
):
    runner = discovery.Budget(journal, {**scope, "arm": arm})
    version = sha256_hex({"run": journal.key, **runner.scope})
    mask = engine.split != 0
    y, folds = engine.frame.y[mask], engine.split[mask]
    panel = []
    history = []
    champion, p = root, p0
    learning = arm not in ("classic", "signal")

    def propose(role, ranking):
        blind = role != policy.ROLES[-1]
        facts = policy.context(
            version,
            arm,
            source,
            role,
            [] if blind else panel,
            [] if blind else history,
            ranking,
            champion,
        )
        raw = runner.step(
            f"{arm}-{role}-decision", {"context": facts["id"]}, lambda _: choose(facts)
        )
        panel.append(policy.validate(raw, facts))

    for i in range(policy.TRIALS):
        name = f"{arm}-{i}"
        if arm == "classic":
            recipe = shared["history"][i]["program"]["recipe"]
            action = {
                "role": "classic",
                "program": model.classic(recipe),
                "options": [],
            }
        else:
            ranking = team_study._signals(
                runner, name + "-signals", champion, diagnostics, p
            )
            if learning and i == 0:
                for role in policy.ROLES[:2]:
                    propose(role, ranking)
            if learning and i == 2:
                propose(policy.ROLES[2], ranking)
            action = policy.pick(source, arm, history, ranking, panel)
        path = [*champion["path"], action["program"]]
        candidate, digest = runner.predictions(
            name + "-fit",
            {"path": path, "action": action},
            lambda path=path: engine.predict(path),
            y,
        )
        trial = discovery._measure(y, folds, candidate, path, digest)
        trial.update(discovery.verdict(champion, trial))
        trial.update(action)
        history.append(trial)
        if trial["accepted"]:
            p, champion = candidate, trial
    return {
        **runner.scope,
        "panel": panel,
        "history": history,
        "selected": champion["path"],
        "selectedOOF": champion["auc"],
        "jobs": runner.jobs,
        "cost": runner.cost,
        "nextProfiles": {
            role: policy.profile(source, role, history, arm) for role in policy.ROLES
        }
        if learning
        else {},
    }


def _develop(folder, spec, frame, seed, split, source, choose, audit):
    scope = {"seed": seed, "split": team_memory.signature(split)}
    local = {**scope, "run": sha256_hex(spec), "source": sha256_hex(source)}

    def execute(journal):
        engine = model.Engine(frame, split, source["parent"])
        runner = discovery.Budget(journal, scope)
        y = frame.y[split != 0]
        p, digest = runner.predictions("p7", {}, lambda: engine.predict([]), y)
        if digest != source["baseline"]:
            raise ValueError("P7 折外预测无法复现")
        root = discovery._measure(y, split[split != 0], p, [], digest)
        diagnostics = discovery_model.Diagnostics(frame, split)
        rows = []
        for arm in policy.ARMS:
            shared = rows[0] if arm == "classic" else None
            rows.append(
                _explore(
                    journal,
                    scope,
                    source,
                    arm,
                    engine,
                    diagnostics,
                    root,
                    p,
                    choose,
                    shared,
                )
            )
        return {
            **scope,
            "root": root,
            "parent": source["parent"],
            "results": rows,
            "rules": memory.distill(source["cards"]),
            "observations": source["cards"],
            "credits": source["credits"],
            "jobs": runner.jobs,
            "cost": runner.cost,
            "seal": team_study._seal(journal, rows),
        }

    return team_study._checked(folder / str(seed), local, audit, execute)


def _confirm(journal, frame, split, group, seal):
    seed = group["seed"]
    labels = frame.y[split == 0]
    runner = discovery.Budget(journal, {"seed": seed, "split": group["split"]})
    paths = {"p7": [], **{r["arm"]: r["selected"] for r in group["results"]}}

    def predict():
        engine = model.Engine(frame, split, group["parent"], confirm=True)
        return np.stack([engine.predict(path) for path in paths.values()])

    p, digest = runner.predictions(
        f"confirm-{seed}", {"seal": seal, "paths": paths}, predict, labels
    )
    outputs = dict(zip(paths, p, strict=True))
    return {
        "seed": seed,
        "rows": len(labels),
        "scores": {k: attrition.auc(labels, v) for k, v in outputs.items()},
        "evolvedMinus": {
            k: discovery_analysis.paired(labels, outputs["evolved"], v)
            for k, v in outputs.items()
            if k != "evolved"
        },
        "sha256": digest,
        "jobs": runner.jobs,
        "cost": runner.cost,
    }


def run(
    frame, snapshot, prior, pin, folder, *, choose=policy.choose, workers=1, audit=False
):
    if not 1 <= workers <= 3:
        raise ValueError("最多同时研究三个分组")
    base = discovery.protocol(frame, snapshot)
    spec = _protocol(base, pin)
    splits = {s: attrition.partition(frame, s) for s in base["seeds"]}
    sources = memory.prior(prior, pin, base, splits)
    if audit and not (folder / "final/report.json").is_file():
        raise ValueError("复核需要已完成报告")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with cross_process_file_lock(folder / "evolution", timeout=0):
        lock = folder / "protocol.json"
        if lock.exists():
            if read(lock) != spec:
                raise ValueError("协议或预算变化，请另建实验")
        elif audit or any(p.is_dir() for p in folder.iterdir()):
            raise ValueError("缺少既有协议")
        else:
            write(lock, spec)
        args = [
            (folder, spec, frame, s, split, sources[s], choose, audit)
            for s, split in splits.items()
        ]
        if workers == 1:
            batches = [_develop(*a) for a in args]
        else:
            with ProcessPoolExecutor(
                max_workers=workers, mp_context=multiprocessing.get_context("spawn")
            ) as pool:
                jobs = [pool.submit(_develop, *a) for a in args]
                batches = [job.result() for job in jobs]
        groups = [pair[0] for pair in batches]

        def evaluate(journal):
            seal = team_study._seal(journal, groups)
            rows = [
                _confirm(journal, frame, splits[g["seed"]], g, seal) for g in groups
            ]
            return {
                "version": journal.key,
                "protocol": spec,
                "scope": "offline",
                "submissions": 0,
                "development": groups,
                "confirmation": rows,
                "seal": seal,
                "means": {
                    k: float(np.mean([r["scores"][k] for r in rows]))
                    for k in rows[0]["scores"]
                },
            }

        report, proof = team_study._checked(folder / "final", spec, audit, evaluate)
        if audit:
            from .evolution_audit import summarize

            return summarize(folder, report, [p[1] for p in batches], proof)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link")
    for field in ("snapshot", "train", "prior", "output"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--prior-sha256", required=True)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    snap = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    if competition.parse_link(args.link) != snap.slug:
        raise ValueError("比赛链接不匹配")
    frame = attrition.load(args.train, snap, "official")
    result = run(
        frame,
        snap,
        args.prior,
        args.prior_sha256,
        args.output,
        workers=args.workers,
        audit=args.audit,
    )
    print(
        json.dumps(
            result if args.audit else result["means"],
            ensure_ascii=False,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
