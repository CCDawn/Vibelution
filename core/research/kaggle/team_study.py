"""P7: offline, split-local agent experiments with shared blinded confirmation."""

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
    discovery_audit,
    discovery_model,
)
from . import discovery_policy as features
from . import team_memory as memory
from . import team_policy as policy
from .study_store import Journal, read, write

Replay = discovery_audit.Replay


def protocol(base, prior):
    modules = (
        memory,
        policy,
        discovery_analysis,
        discovery_audit,
        sys.modules[__name__],
    )
    return {
        "version": "attrition-team-v1",
        "base": base,
        "history": prior,
        "arms": list(policy.ARMS),
        "trials": policy.TRIALS,
        "callsPerPanel": 3,
        "primary": "team minus signal",
        "submissionLimit": 0,
        "implementation": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (Path(m.__file__) for m in modules)
        },
    }


def _signals(runner, name, champion, diagnostics, p):
    row = runner.step(
        name,
        {"champion": champion["sha256"]},
        lambda _: {"ranking": diagnostics.rank(p)},
    )
    if isinstance(runner.journal, Replay) and row["ranking"] != diagnostics.rank(p):
        raise ValueError("候选信号复算失败")
    return row["ranking"]


def _explore(journal, scope, arm, root, p0, fitter, diagnostics, bank, choose, shared):
    runner = discovery.Budget(journal, {**scope, "arm": arm})
    version = sha256_hex(
        {**scope, "arm": "team" if arm == "fixed" else arm, "run": journal.key}
    )
    dev = fitter.split != 0
    labels, folds = fitter.frame.y[dev], fitter.split[dev]
    champion, p = root, p0
    history = []
    decisions = []
    cards = []

    def propose(index, ranking):
        blind = index < 2 and arm != "solo"
        role = policy.ROLES[index] if arm != "solo" else "solo"
        facts = policy.context(
            version,
            role,
            cards,
            ranking,
            champion,
            [] if blind else decisions,
            [] if blind else history,
        )
        if arm == "fixed":
            raw = shared[index]
            if facts != raw["context"]:
                raise ValueError("固定配额对照的早期证据与团队不一致")
            raw = {"plan": raw["plan"], "usage": raw["usage"]}
        else:
            raw = runner.step(
                f"{arm}-{index}-decision",
                {"evidence": facts["id"]},
                lambda _: choose(facts),
            )
        decisions.append(policy.validate(raw, facts))

    for i in range(policy.TRIALS):
        name = f"{arm}-{i}"
        ranking = _signals(runner, name + "-signals", champion, diagnostics, p)
        if arm == "signal":
            used = {features.identity(t["recipe"]) for t in history}
            key = next(
                r["recipe"]
                for r in ranking
                if features.identity(r["recipe"]) not in used
            )
            action = {"recipe": key, "rule": "signal", "source": -1}
        else:
            if i == 0:
                cards = memory.retrieve(bank, arm, ranking)
                propose(0, ranking)
                if arm != "solo":
                    propose(1, ranking)
            if (arm == "solo" and i == 1) or i == 2:
                propose(i, ranking)
            queue = {n: d["recipes"] for n, d in enumerate(decisions)}
            action = policy.allocate(
                queue, history, cards, ranking, fixed=arm == "fixed"
            )
        recipe = action["recipe"]
        features.check(recipe, [h["recipe"] for h in history])
        path = [*champion["path"], recipe]
        probs, digest = runner.predictions(
            name + "-fit",
            {"path": path, "allocation": action},
            lambda path=path: fitter.predict(path),
            labels,
        )
        trial = discovery._measure(labels, folds, probs, path, digest)
        trial.update(discovery.verdict(champion, trial))
        trial.update(
            {**action, "memoryUse": memory.relation(cards, recipe, champion["path"])}
        )
        history.append(trial)
        if trial["accepted"]:
            champion, p = trial, probs
    return {
        **scope,
        "arm": arm,
        "selected": champion["path"],
        "selectedOOF": champion["auc"],
        "history": history,
        "decisions": decisions,
        "jobs": runner.jobs,
        "cost": runner.cost,
        "sharedPanel": "team" if arm == "fixed" else None,
    }


def _seal(journal, value):
    scope = {"decisions": sha256_hex(value)}
    rec = journal.step("seal", scope, lambda _: scope)
    if rec["value"] != scope:
        raise ValueError("封存失效")
    return rec["job"]


def _checked(folder, spec, audit, execute):
    if audit or (folder / "report.json").exists():
        replay = Replay(folder, spec)
        report = execute(replay)
        proof = replay.finish(report)
        return report, proof
    journal = Journal(folder, spec)
    with journal.open():
        journal.bind()
        result = execute(journal)
        write(folder / "report.json", result)
        return result, None


def _develop(folder, spec, frame, seed, split, bank, choose, audit):
    scope = {"seed": seed, "split": memory.signature(split)}
    local = {"run": sha256_hex(spec), **scope, "bank": sha256_hex(bank)}

    def execute(journal):
        runner = discovery.Budget(journal, scope)
        dev = split != 0
        fitter = discovery_model.Predictor(frame, split)
        p, digest = runner.predictions(
            "root", {}, lambda: fitter.predict([]), frame.y[dev]
        )
        root = discovery._measure(frame.y[dev], split[dev], p, [], digest)
        diagnostics = discovery_model.Diagnostics(frame, split)
        rows = []
        for arm in policy.ARMS:
            shared = rows[0]["decisions"] if arm == "fixed" else None
            rows.append(
                _explore(
                    journal,
                    scope,
                    arm,
                    root,
                    p,
                    fitter,
                    diagnostics,
                    bank,
                    choose,
                    shared,
                )
            )
        return {
            **scope,
            "root": root,
            "results": rows,
            "jobs": runner.jobs,
            "cost": runner.cost,
            "seal": _seal(journal, rows),
            "bank": local["bank"],
        }

    return _checked(folder / str(seed), local, audit, execute)


def _confirm(journal, frame, split, group, seal):
    seed = group["seed"]
    labels = frame.y[split == 0]
    runner = discovery.Budget(journal, {"seed": seed, "split": group["split"]})
    paths = {"root": [], **{r["arm"]: r["selected"] for r in group["results"]}}

    def predict():
        model = discovery_model.Predictor(frame, split, confirm=True)
        return np.stack([model.predict(path) for path in paths.values()])

    p, digest = runner.predictions(
        f"confirm-{seed}", {"seal": seal, "paths": paths}, predict, labels
    )
    outputs = dict(zip(paths, p, strict=True))
    scores = {k: attrition.auc(labels, v) for k, v in outputs.items()}
    comparisons = {
        k: discovery_analysis.paired(labels, outputs["team"], v)
        for k, v in outputs.items()
        if k != "team"
    }
    return {
        "seed": seed,
        "scores": scores,
        "teamMinus": comparisons,
        "rows": len(labels),
        "sha256": digest,
        "jobs": runner.jobs,
        "cost": runner.cost,
    }


def run(
    frame,
    snapshot,
    prior,
    digest,
    folder,
    *,
    audit=False,
    workers=1,
    choose=policy.choose,
):
    if not 1 <= workers <= 3:
        raise ValueError("仅允许一至三个并行分组")
    base = discovery.protocol(frame, snapshot)
    spec = protocol(base, digest)
    splits = {s: attrition.partition(frame, s) for s in base["seeds"]}
    bank = memory.load(prior, digest, base, splits)
    if audit and not (folder / "final/report.json").is_file():
        raise ValueError("复核需要已完成实验")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with cross_process_file_lock(folder / "team", timeout=0):
        lock = folder / "protocol.json"
        if lock.exists():
            if read(lock) != spec:
                raise ValueError("研究协议变化，请另建目录")
        elif audit or any(p.is_dir() for p in folder.iterdir()):
            raise ValueError("原协议缺失")
        else:
            write(lock, spec)
        args = [
            (folder, spec, frame, s, split, bank[s], choose, audit)
            for s, split in splits.items()
        ]
        if workers == 1:
            batches = [_develop(*a) for a in args]
        else:
            with ProcessPoolExecutor(
                max_workers=workers, mp_context=multiprocessing.get_context("spawn")
            ) as pool:
                pending = [pool.submit(_develop, *a) for a in args]
                batches = [job.result() for job in pending]
        groups = [pair[0] for pair in batches]

        def evaluate(journal):
            seal = _seal(journal, groups)
            rows = [
                _confirm(journal, frame, splits[g["seed"]], g, seal) for g in groups
            ]
            means = {
                name: float(np.mean([r["scores"][name] for r in rows]))
                for name in rows[0]["scores"]
            }
            return {
                "version": journal.key,
                "protocol": spec,
                "scope": "offline",
                "submissions": 0,
                "development": groups,
                "seal": seal,
                "confirmation": rows,
                "means": means,
            }

        report, proof = _checked(folder / "final", spec, audit, evaluate)
        if audit:
            from .team_replay import summarize

            return summarize(folder, report, [b[1] for b in batches], proof)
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
    report = run(
        frame,
        snap,
        args.prior,
        args.prior_sha256,
        args.output,
        audit=args.audit,
        workers=args.workers,
    )
    print(
        json.dumps(
            report if args.audit else report["means"],
            ensure_ascii=False,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
