"""Read-only paired analysis after replay. This code never selects a candidate."""

from __future__ import annotations

import argparse
import json
from itertools import combinations
from pathlib import Path
from statistics import NormalDist

import numpy as np

from core.infrastructure.canonical_json import sha256_hex

from . import attrition, competition, discovery, study
from . import discovery_model as model
from . import discovery_policy as policy
from .study_store import read


def _placements(labels, p):
    """Per-positive and per-negative concordance, with half credit for ties."""
    pos, neg = p[labels == 1], p[labels == 0]
    if min(len(pos), len(neg)) < 2:
        raise ValueError("配对估计要求每类至少两行")

    def below(values, reference):
        ordered = np.sort(reference)
        return (
            np.searchsorted(ordered, values, "left")
            + np.searchsorted(ordered, values, "right")
        ) / (2 * len(reference))

    return below(pos, neg), 1 - below(neg, pos)


def paired(labels, ai, control):
    """DeLong's paired large-sample interval, conditional on two fitted functions."""
    delta = attrition.auc(labels, ai) - attrition.auc(labels, control)
    variance = 0.0
    for a, b in zip(_placements(labels, ai), _placements(labels, control), strict=True):
        diff = a - b
        if abs(diff.mean() - delta) > 1e-12:
            raise ArithmeticError("配对差异复算失败")
        variance += float(diff.var(ddof=1)) / len(diff)
    radius = NormalDist().inv_cdf(0.975) * variance**0.5
    return {"delta": delta, "lower95": delta - radius, "upper95": delta + radius}


def _signal_space(recipe):
    return recipe[0] in ("grid", "detail")


def _trace(ai):
    rows = []
    for trial, decision in zip(ai["history"], ai["decisions"], strict=True):
        recipe = trial["recipe"]
        shown = [policy.identity(r["recipe"]) for r in decision["evidence"]["signals"]]
        rows.append(
            {
                "recipe": recipe,
                "accepted": trial["accepted"],
                "foldWins": trial["foldWins"],
                "oofDelta": trial["delta"],
                "parent": trial["parent"],
                "mode": decision["evidence"]["mode"],
                "option": decision["rank"],
                "outsideTopTen": policy.identity(recipe) not in shown,
                "outsideSignalSpace": not _signal_space(recipe),
                "inFinalPath": recipe in ai["selected"],
            }
        )
    return rows


def matched_recipe(op, ranking, used):
    """Mirror the operator, choose its fields by residual agreement alone."""
    options = []
    pairs = {}
    for item in ranking:
        key, *names = item["recipe"]
        if key == "grid":
            pairs[frozenset(names)] = item["signal"]
        if op == key or (
            op in {"gap", "product", "ratio"}
            and key == "grid"
            and set(names) <= attrition.NUMBERS
        ):
            options.append((item["signal"], [op, *names]))
    if op == "triple":
        for names in combinations(sorted(attrition.NUMBERS | attrition.CATEGORIES), 3):
            score = sum(pairs[frozenset(pair)] for pair in combinations(names, 2))
            options.append((score, [op, *names]))
    for _, recipe in sorted(options, key=lambda item: (-item[0], item[1])):
        if policy.identity(recipe) not in used:
            policy.check(recipe, [])
            return recipe
    raise ValueError("匹配对照缺少可用字段")


def matched_path(frame, split, ai):
    fitter = model.Predictor(frame, split)
    diagnostics = model.Diagnostics(frame, split)
    y, folds = frame.y[split != 0], split[split != 0]
    p = fitter.predict([])
    best = discovery._measure(y, folds, p, [], "")
    used = set()
    history = []
    for event in ai["history"]:
        recipe = matched_recipe(event["recipe"][0], diagnostics.rank(p), used)
        used.add(policy.identity(recipe))
        path = [] if event["parent"] == "root" else best["path"]
        trial_path = [*path, recipe]
        candidate = fitter.predict(trial_path)
        scores = discovery._measure(y, folds, candidate, trial_path, "")
        decision = discovery.verdict(best, scores)
        history.append(
            {
                "recipe": recipe,
                "parent": event["parent"],
                "auc": scores["auc"],
                **decision,
            }
        )
        if decision["accepted"]:
            best, p = scores, candidate
    return {"selected": best["path"], "oof": best["auc"], "history": history}


def _ai(group):
    return next(r for r in group["results"] if r["arm"] == "ai")


def analyze(folder, frame, snapshot):
    replay = discovery.run(frame, snapshot, folder, audit=True)
    report = read(folder / "report.json")
    if replay["report"] != sha256_hex(report):
        raise ValueError("复核后报告改变")
    # Freeze the conditional control for every seed before evaluating any of those paths.
    matched = {
        g["seed"]: matched_path(frame, attrition.partition(frame, g["seed"]), _ai(g))
        for g in report["development"]
    }
    pairs = []
    for group, row in zip(report["development"], report["confirmation"], strict=True):
        seed = group["seed"]
        split = attrition.partition(frame, seed)
        labels = frame.y[split == 0]
        p = study._restore(folder / f"confirm-{seed}", row)
        predictions = dict(zip(discovery.NAMES, p, strict=True))
        ai = _ai(group)
        fitter = model.Predictor(frame, split, confirm=True)
        rule = fitter.predict(matched[seed]["selected"])
        traces = _trace(ai)
        reduced = [r for r in ai["selected"] if _signal_space(r)]
        if reduced == ai["selected"]:
            ablated = predictions["ai"]
        elif not reduced:
            ablated = predictions["root"]
        else:
            ablated = fitter.predict(reduced)
        comparisons = {
            k: paired(labels, predictions["ai"], v)
            for k, v in predictions.items()
            if k != "ai"
        }
        pairs.append(
            {
                "seed": seed,
                "scores": row["scores"],
                "aiMinus": comparisons,
                "experiments": traces,
                "withoutExtraOperators": reduced,
                "ablatedScore": attrition.auc(labels, ablated),
                "matched": matched[seed],
                "matchedScore": attrition.auc(labels, rule),
                "aiMinusMatched": paired(labels, predictions["ai"], rule),
                "aiMinusAblated": paired(labels, predictions["ai"], ablated),
            }
        )
    traces = [t for r in pairs for t in r["experiments"]]
    return {
        "audit": replay,
        "means": report["means"],
        "pairs": pairs,
        "scope": "Repeated P5 holdouts. Conditional paired 95% DeLong intervals per split; no pooling or multiple comparison correction.",
        "innovation": {
            "attempts": len(traces),
            "uniqueRecipes": len({policy.identity(t["recipe"]) for t in traces}),
            "accepted": sum(t["accepted"] for t in traces),
            "outsideTopTen": sum(t["outsideTopTen"] for t in traces),
            "outsideSignalSpace": sum(t["outsideSignalSpace"] for t in traces),
            "retainedOutsideSignalSpace": sum(
                t["outsideSignalSpace"] and t["inFinalPath"] for t in traces
            ),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    snapshot = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    frame = attrition.load(args.train, snapshot, "official")
    print(
        json.dumps(
            analyze(args.folder, frame, snapshot),
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
