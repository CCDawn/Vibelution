"""Run a versioned offline paired comparison, with a sealed final evaluation."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import os
import sys
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.decisions import compare

from . import attrition, competition, proposals, strategies, study_store
from .study_store import Journal, read, write

# Per arm, including fitting the baseline, decisions and independent confirmation.
WALL = 900
CPU = 420
TARGET = 0.001


def protocol(frame, snapshot, source, model):
    return {
        "version": "attrition-paired-v1",
        "source": source,
        "data": frame.digest,
        "snapshot": sha256_hex(snapshot.model_dump(mode="json")),
        "scoringKey": snapshot.scoring_key,
        "competition": snapshot.url,
        "metric": "ROC AUC",
        "direction": "maximize",
        "rows": len(frame.y),
        "groups": len(np.unique(frame.groups)),
        "split": "group-identical-rows-stratified-20%-sealed-3-fold-oof",
        "seeds": list(strategies.SEEDS),
        "arms": list(strategies.ARMS),
        "variants": strategies.ROUNDS,
        "modelCalls": strategies.ROUNDS - 1,
        "model": model,
        "wallSeconds": WALL,
        "cpuSeconds": CPU,
        "targetGain": TARGET,
        "numpy": np.__version__,
        "python": sys.version.split()[0],
        "submissionLimit": 0,
        "implementation": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (
                Path(m.__file__)
                for m in (
                    attrition,
                    strategies,
                    proposals,
                    study_store,
                    sys.modules[__name__],
                )
            )
        },
    }


def _save(folder, p):
    path = folder / "predictions.npy"
    with path.open("xb") as f:
        np.save(f, p, allow_pickle=False)
        f.flush()
        os.fsync(f.fileno())
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _restore(folder, row):
    path = folder / "predictions.npy"
    if hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
        raise ValueError("预测产物内容已改变")
    return np.load(path, allow_pickle=False)


def _score(labels, split, route, p):
    return {
        "route": route,
        "auc": attrition.auc(labels, p),
        "folds": [attrition.auc(labels[split == k], p[split == k]) for k in (1, 2, 3)],
    }


class Arm:
    def __init__(self, journal, seed, arm, split):
        self.journal = journal
        self.name = f"{seed}-{arm}"
        self.scope = {
            "seed": seed,
            "arm": arm,
            "split": hashlib.sha256(split.tobytes()).hexdigest(),
        }
        self.cost = {
            "seconds": 0.0,
            "cpu": 0.0,
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
        }
        self.jobs = []

    def step(self, suffix, params, call):
        name = self.name + "-" + suffix

        def bounded(folder):
            if (
                suffix.startswith("decision")
                and self.cost["calls"] >= strategies.ROUNDS - 1
            ):
                raise RuntimeError("模型调用已用尽")
            with study_store.limits(
                WALL - self.cost["seconds"], CPU - self.cost["cpu"]
            ):
                return call(folder)

        rec = self.journal.step(name, {**self.scope, **params}, bounded)
        self.jobs.append(rec["job"])
        self.cost["seconds"] += rec["elapsed"]
        self.cost["cpu"] += rec["cpu"]
        usage = rec["value"].get("usage")
        if usage is not None:
            self.cost["calls"] += 1
            for k in ("input_tokens", "output_tokens"):
                self.cost[k] += usage[k]
        if (
            self.cost["seconds"] > WALL
            or self.cost["cpu"] > CPU
            or self.cost["calls"] > strategies.ROUNDS - 1
        ):
            raise RuntimeError("达到本组成本上限，停止并保留此次消耗")
        return rec["value"]

    def fit(self, index, frame, split, route):
        def execute(folder):
            p = attrition.predict(frame, split, route, confirm=False)
            dev = split != 0
            return {
                "route": route,
                "sha256": _save(folder, p),
                "scores": _score(frame.y[dev], split[dev], route, p),
            }

        name = f"fit-{index}"
        row = self.step(name, {"route": route}, execute)
        return _restore(self.journal.path / (self.name + "-" + name), row), row[
            "scores"
        ]

    def explore(self, frame, split, choose):
        dev = split != 0
        labels, folds = frame.y[dev], split[dev]
        history = []
        decisions = []
        predictions = {}
        scores = []
        version = sha256_hex({"run": self.journal.key, **self.scope})
        for index in range(strategies.ROUNDS + 1):
            if index < 2:
                route = ("base", "linear")[index]
            else:
                facts = strategies.evidence(
                    version, self.scope["arm"], history[1:], scores[0]
                )

                def propose(_folder, facts=facts):
                    choice, usage = choose(facts)
                    return {"choice": choice.model_dump(), "usage": usage}

                row = self.step(f"decision-{index}", {"evidence": facts["id"]}, propose)
                choice = strategies.validate(
                    facts, strategies.Choice.model_validate(row["choice"])
                )
                route = choice.route
                decisions.append({**row, "allowed": facts["allowed"]})
            p, measured = self.fit(index, frame, split, route)
            stat = _score(labels, folds, route, p)
            if stat != measured:
                raise ValueError("折外复算不一致")
            previous = max(scores, default=stat["auc"])
            stat["outcome"] = compare(
                previous, stat["auc"], "maximize", version, version
            )
            stat["seconds"] = self.cost["seconds"]
            history.append(stat)
            scores.append(stat["auc"])
            predictions[route] = p

        def blends(_folder):
            return {
                "scores": [
                    _score(
                        labels,
                        folds,
                        a + "+" + b,
                        (predictions[a] + predictions[b]) * 0.5,
                    )
                    for a, b in itertools.combinations(predictions, 2)
                ]
            }

        history.extend(
            self.step("blend", {"routes": list(predictions)}, blends)["scores"]
        )
        for item in history:
            item.setdefault("seconds", self.cost["seconds"])
        best = max(history, key=lambda item: item["auc"])
        return {
            **self.scope,
            "history": history,
            "decisions": decisions,
            "selected": best["route"],
            "baseOOF": scores[0],
            "selectedOOF": best["auc"],
            "timeToOOFGain": next(
                (e["seconds"] for e in history if e["auc"] >= scores[0] + TARGET), None
            ),
        }

    def confirm(self, frame, split, selection, seal):
        routes = selection["selected"].split("+")

        def execute(folder):
            outputs = {
                r: attrition.predict(frame, split, r, confirm=True)
                for r in dict.fromkeys(["base", *routes])
            }
            p = np.stack(
                [outputs["base"], np.mean([outputs[r] for r in routes], axis=0)]
            )
            return {
                "sha256": _save(folder, p),
                "scores": [attrition.auc(frame.y[split == 0], row) for row in p],
            }

        artifact = self.step("confirm", {"seal": seal, "routes": routes}, execute)
        p = _restore(self.journal.path / (self.name + "-confirm"), artifact)
        y = frame.y[split == 0]
        before, after = [attrition.auc(y, row) for row in p]
        if [before, after] != artifact["scores"]:
            raise ValueError("确认集复算不一致")
        return {
            **selection,
            "jobs": self.jobs,
            "cost": self.cost,
            "base": before,
            "final": after,
            "gain": after - before,
            "strictGain": after > before + 1e-12,
            "confirmationRows": len(y),
            "predictionSha256": artifact["sha256"],
        }


def summarize(rows):
    pairs = []
    for seed in strategies.SEEDS:
        group = {r["arm"]: r for r in rows if r["seed"] == seed}
        if len({(r["split"], r["base"], r["baseOOF"]) for r in group.values()}) != 1:
            raise ValueError("配对基线不一致")
        pairs.append(
            {
                "seed": seed,
                **{
                    arm: group["adaptive"]["final"] - group[arm]["final"]
                    for arm in ("single", "fixed")
                },
            }
        )
    return {
        "pairedAdaptiveMinus": pairs,
        "arms": {
            arm: {
                "mean": float(np.mean([r["final"] for r in rows if r["arm"] == arm])),
                "sd": float(
                    np.std([r["final"] for r in rows if r["arm"] == arm], ddof=1)
                ),
                "strictGains": sum(r["strictGain"] for r in rows if r["arm"] == arm),
            }
            for arm in strategies.ARMS
        },
    }


def run(
    frame,
    snapshot,
    source,
    folder,
    *,
    choose=strategies.decide,
    model=proposals.PROVIDER,
):
    spec = protocol(frame, snapshot, source, model)
    journal = Journal(folder, spec)
    with journal.open():
        journal.bind()
        selections = {}
        runs = []
        for index, seed in enumerate(strategies.SEEDS):
            split = attrition.partition(frame, seed)
            order = strategies.ARMS[index:] + strategies.ARMS[:index]
            for arm in order:
                runner = Arm(journal, seed, arm, split)
                selection = runner.explore(frame, split, choose)
                runs.append((runner, split, selection))
                selections[runner.name] = selection["selected"]
        # Freeze all nine choices before reading a single confirmation metric.
        seal = journal.step(
            "seal",
            selections,
            lambda _folder: {"version": journal.key, "routes": selections},
        )
        rows = [
            runner.confirm(frame, split, selection, seal["job"])
            for runner, split, selection in runs
        ]
        result = {
            "status": "sleeping",
            "scope": "offline",
            "protocol": spec,
            "version": journal.key,
            "results": rows,
            "submissions": 0,
            **summarize(rows),
        }
        path = folder / "report.json"
        if path.exists():
            prior = read(path)
            if prior != result:
                raise ValueError("独立复核与历史不一致")
            return prior
        write(path, result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--train", required=True, type=Path)
    parser.add_argument("--source", required=True, choices=["official", "reference"])
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    snapshot = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    frame = attrition.load(args.train, snapshot, args.source)
    print(run(frame, snapshot, args.source, args.output)["arms"])


if __name__ == "__main__":
    main()
