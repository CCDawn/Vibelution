"""Compare generated feature experiments with fixed and residual-greedy controls."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy import decisions

from . import attrition, competition, proposals, strategies, study, study_store
from . import discovery_model as model
from . import discovery_policy as policy
from .discovery_audit import Replay
from .study_store import Journal, read, write

NAMES = ["p5", "root", *policy.ARMS]
MIN_GAIN = 0.00001


def protocol(frame, snapshot):
    if (
        set(frame.columns) != attrition.NUMBERS | attrition.CATEGORIES
        or snapshot.slug != competition.ATTRITION
        or snapshot.userHasEntered is not True
    ):
        raise ValueError("需要完整的已报名官方训练集")
    return {
        "version": "attrition-discovery-v1",
        "source": "official",
        "data": frame.digest,
        "snapshot": sha256_hex(snapshot.model_dump(mode="json")),
        "scoringKey": snapshot.scoring_key,
        "competition": snapshot.url,
        "metric": "ROC AUC",
        "direction": "maximize",
        "rows": len(frame.y),
        "split": "P5 stratified grouped 20% sealed, 3-fold development",
        "seeds": list(strategies.SEEDS),
        "arms": list(policy.ARMS),
        "trials": policy.TRIALS,
        "fixed": policy.FIXED,
        "controls": ["P5 curves+bins", "additive root"],
        "promotion": {"minGainExclusive": MIN_GAIN, "winningFolds": 2},
        "primary": "ai minus signal",
        "pairedAgainst": NAMES[:-1],
        "model": proposals.PROVIDER,
        "maxCallsPerSeed": policy.TRIALS,
        "wallPerArm": study.WALL,
        "cpuPerArm": study.CPU,
        "submissionLimit": 0,
        "numpy": np.__version__,
        "python": sys.version.split()[0],
        "implementation": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (
                Path(m.__file__)
                for m in (
                    attrition,
                    competition,
                    strategies,
                    study,
                    study_store,
                    proposals,
                    decisions,
                    model,
                    policy,
                    sys.modules[__name__],
                )
            )
        },
    }


class Budget:
    """Charge the same settled costs after recovery, including rejected proposals."""

    def __init__(self, journal, scope):
        self.journal = journal
        self.scope = scope
        self.cost = {
            "seconds": 0.0,
            "cpu": 0.0,
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
        }
        self.jobs = []

    def step(self, name, scope, execute):
        def bounded(folder):
            with study_store.limits(
                study.WALL - self.cost["seconds"], study.CPU - self.cost["cpu"]
            ):
                return execute(folder)

        rec = self.journal.step(name, {**self.scope, **scope}, bounded)
        self.jobs.append(rec["job"])
        value = rec["value"]
        self.cost["seconds"] += rec["elapsed"]
        self.cost["cpu"] += rec["cpu"]
        if name.endswith("-decision"):
            self.cost["calls"] += 1
            for k in ("input_tokens", "output_tokens"):
                count = value["usage"][k]
                if type(count) != int or count < 0:
                    raise ValueError("推理开销异常")
                self.cost[k] += count
        if (
            self.cost["seconds"] > study.WALL
            or self.cost["cpu"] > study.CPU
            or self.cost["calls"] > policy.TRIALS
        ):
            raise RuntimeError("预算已用尽")
        return value

    def predictions(self, name, scope, predict, labels):
        journal = self.journal
        artifact = self.step(
            name, scope, lambda folder: {"sha256": study._save(folder, predict())}
        )
        if isinstance(journal, Replay):
            journal.verify(name, artifact, predict, labels)
        return study._restore(journal.path / name, artifact), artifact["sha256"]


def _measure(y, folds, p, path, digest):
    return {
        "path": path,
        "sha256": digest,
        "auc": attrition.auc(y, p),
        "folds": [attrition.auc(y[folds == f], p[folds == f]) for f in (1, 2, 3)],
    }


def verdict(before, trial):
    wins = sum(a > b for a, b in zip(trial["folds"], before["folds"], strict=True))
    gain = trial["auc"] - before["auc"]
    return {"delta": gain, "foldWins": wins, "accepted": gain > MIN_GAIN and wins >= 2}


def _explore(journal, scope, arm, root, p0, fitter, diagnostics, choose):
    runner = Budget(journal, {**scope, "arm": arm})
    version = sha256_hex({"run": journal.key, **runner.scope})
    dev = fitter.split != 0
    y, folds = fitter.frame.y[dev], fitter.split[dev]
    history = []
    champion, p = root, p0
    decisions_log = []
    for i in range(policy.TRIALS):
        name = f"{scope['seed']}-{arm}-{i}"
        source = "champion"
        if arm == "fixed":
            recipe = policy.FIXED[i]
        else:
            ranking = runner.step(
                name + "-signals",
                {"champion": champion["sha256"]},
                lambda _, pred=p: {"ranking": diagnostics.rank(pred)},
            )["ranking"]
            if isinstance(journal, Replay) and ranking != diagnostics.rank(p):
                raise ValueError("误差信号复算失败")
            evidence = policy.facts(version, history, champion, ranking)
            if arm == "ai":
                raw = runner.step(
                    name + "-decision",
                    {"evidence": evidence["id"]},
                    lambda _, facts=evidence: choose(facts),
                )
                recipe, source, rank = policy.select(evidence, raw["plan"])
                decisions_log.append({**raw, "rank": rank, "evidence": evidence})
            else:
                recipe = evidence["signals"][0]["recipe"]
        policy.check(recipe, [h["recipe"] for h in history])
        path = [*(root if source == "root" else champion)["path"], recipe]
        probs, digest = runner.predictions(
            name + "-fit", {"path": path}, lambda path=path: fitter.predict(path), y
        )
        trial = _measure(y, folds, probs, path, digest)
        trial.update(verdict(champion, trial))
        trial.update(
            {
                "recipe": recipe,
                "parent": source,
                "outcome": decisions.compare(
                    champion["auc"], trial["auc"], "maximize", version, version
                ),
            }
        )
        if arm == "ai":
            proposal = raw["plan"]["first" if rank == 1 else "second"]
            trial["mechanism"] = proposal["mechanism"]
            trial["falsifier"] = proposal["falsifier"]
        history.append(trial)
        if trial["accepted"]:
            champion, p = trial, probs
    return {
        "arm": arm,
        **scope,
        "history": history,
        "decisions": decisions_log,
        "selected": champion["path"],
        "selectedOOF": champion["auc"],
        "jobs": runner.jobs,
        "cost": runner.cost,
    }


def _develop(journal, frame, split, index, seed, choose):
    scope = {"seed": seed, "split": hashlib.sha256(split.tobytes()).hexdigest()}
    runner = Budget(journal, scope)
    dev = split != 0
    fitter = model.Predictor(frame, split)
    p, digest = runner.predictions(
        f"root-{seed}", {}, lambda: fitter.predict([]), frame.y[dev]
    )
    root = _measure(frame.y[dev], split[dev], p, [], digest)
    diagnostics = model.Diagnostics(frame, split)
    order = policy.ARMS[index:] + policy.ARMS[:index]
    rows = [
        _explore(journal, scope, arm, root, p, fitter, diagnostics, choose)
        for arm in order
    ]
    return {
        **scope,
        "root": root,
        "cost": runner.cost,
        "jobs": runner.jobs,
        "results": rows,
    }


def _confirm(journal, frame, split, group, seal):
    seed = group["seed"]
    paths = {r["arm"]: r["selected"] for r in group["results"]}
    runner = Budget(journal, {"seed": seed, "split": group["split"]})
    labels = frame.y[split == 0]

    def refit():
        p5 = np.mean(
            [
                attrition.predict(frame, split, route, confirm=True)
                for route in ("curves", "bins")
            ],
            axis=0,
        )
        fitter = model.Predictor(frame, split, confirm=True)
        return np.stack(
            [p5, fitter.predict([]), *(fitter.predict(paths[a]) for a in policy.ARMS)]
        )

    p, digest = runner.predictions(
        f"confirm-{seed}", {"seal": seal, "paths": paths}, refit, labels
    )
    if p.shape != (len(NAMES), len(labels)):
        raise ValueError("确认集产物形状异常")
    scores = {k: attrition.auc(labels, row) for k, row in zip(NAMES, p, strict=True)}
    return {
        "seed": seed,
        "rows": len(labels),
        "scores": scores,
        "sha256": digest,
        "aiMinus": {k: scores["ai"] - scores[k] for k in NAMES[:-1]},
        "cost": runner.cost,
        "jobs": runner.jobs,
    }


def _experiment(journal, frame, choose):
    splits = {seed: attrition.partition(frame, seed) for seed in strategies.SEEDS}
    groups = [
        _develop(journal, frame, splits[seed], i, seed, choose)
        for i, seed in enumerate(splits)
    ]
    scope = {"decisions": sha256_hex(groups)}
    seal = journal.step("seal", scope, lambda _: scope)
    if seal["value"] != scope:
        raise ValueError("实验选择封存失效")
    confirmations = [
        _confirm(journal, frame, splits[g["seed"]], g, seal["job"]) for g in groups
    ]
    means = {
        key: float(np.mean([row["scores"][key] for row in confirmations]))
        for key in NAMES
    }
    return {
        "scope": "offline",
        "submissions": 0,
        "status": "sleeping",
        "version": journal.key,
        "protocol": journal.protocol,
        "development": groups,
        "seal": seal["job"],
        "confirmation": confirmations,
        "means": means,
    }


def run(frame, snapshot, folder, *, choose=policy.choose, audit=False):
    spec = protocol(frame, snapshot)
    if audit:
        replay = Replay(folder, spec)
        return replay.finish(_experiment(replay, frame, None))
    journal = Journal(folder, spec)
    with journal.open():
        journal.bind()
        path = folder / "report.json"
        if path.exists():
            # An already completed experiment is immutable. No new reservation on resume.
            replay = Replay(folder, spec)
            replay.finish(_experiment(replay, frame, None))
            return read(path)
        result = _experiment(journal, frame, choose)
        write(path, result)
        return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("link")
    ap.add_argument("--snapshot", type=Path, required=True)
    ap.add_argument("--train", type=Path, required=True)
    ap.add_argument("--sha256", required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--audit", action="store_true")
    args = ap.parse_args()
    snapshot = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    if competition.parse_link(args.link) != snapshot.slug:
        raise ValueError("比赛与快照不一致")
    frame = attrition.load(args.train, snapshot, "official")
    if frame.digest != args.sha256:
        raise ValueError("官方训练表摘要变化")
    result = run(frame, snapshot, args.output, audit=args.audit)
    print(json.dumps(result if args.audit else result["means"]))


if __name__ == "__main__":
    main()
