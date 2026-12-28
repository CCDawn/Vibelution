"""P12. Seal a new-cohort AUC experiment before running historical checks."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex

from . import (
    attrition,
    competition,
    discovery,
    discovery_analysis,
    frontier,
    mechanism,
    mechanism_risk,
    study,
    study_audit,
    study_store,
    team_memory,
    team_study,
)
from . import ranking_blend as blend
from . import ranking_models as models
from .discovery_audit import Replay
from .study_store import read

SEED = 61230


def partitions(frame):
    first = mechanism.partition(frame)
    second = mechanism_risk.partition(frame, first)
    fresh = (first > 0) & (second > 0)
    for seed in mechanism.OLD:
        fresh &= attrition.partition(frame, seed) != 0
    rng = np.random.default_rng(SEED)
    mapping = np.zeros(int(frame.groups.max()) + 1, dtype=np.int8)
    for mask, sign in ((fresh, -1), (~fresh, 1)):
        groups = rng.permutation(np.unique(frame.groups[mask]))
        mapping[groups] = sign * (1 + np.arange(len(groups)) % 3)
    new = mapping[frame.groups]
    if not np.array_equal(new < 0, fresh) or set(new) != {-3, -2, -1, 1, 2, 3}:
        raise ValueError("新留出组不足或分组交叉")
    return {"fresh": new, "study": first, "risk": second}


def history(root, pin, frame, splits):
    second = root / "risk/report.json"
    first = root / "study/report.json"
    if frontier.digest(second) != pin:
        raise ValueError("P11 摘要不符")
    b = read(second)
    if (
        b["protocol"]["parent"] != frontier.digest(first)
        or b["development"]["pick"] != "risk"
    ):
        raise ValueError("P11 基线不匹配")
    reports = {"study": read(first), "risk": b}
    for name, r in reports.items():
        spec = r["protocol"]
        seal = read(root / name / "seal/request.json")
        if (
            r["scope"] != "offline"
            or r["submissions"] != 0
            or spec["submissionLimit"] != 0
            or spec["version"]
            != ("attrition-risk-v1" if name == "risk" else "attrition-mechanism-v1")
            or sha256_hex(spec) != r["version"]
            or spec["data"] != frame.digest
            or spec["split"] != team_memory.signature(splits[name])
            or spec["models"] != list(blend.NAMES[: blend.BASE])
            or seal["job"] != r["seal"]
            or seal["scope"]
            != {
                "decision": sha256_hex(r["development"]),
                "oof": r["training"]["sha256"],
            }
        ):
            raise ValueError("历史预测或分组封存异常")
    return reports


def protocol(frame, snap, pin, splits, reports):
    base = discovery.protocol(frame, snap)
    folder = Path(__file__).parent
    source = {
        p.name: frontier.digest(p)
        for p in [
            *folder.glob("mechanism*.py"),
            *folder.glob("ranking*.py"),
            *folder.glob("frontier*.py"),
            folder / "frontier_hist.cpp",
            folder / "deep_models.py",
            folder / "deep_blend.py",
            folder / "deep.py",
            folder / "team_study.py",
            folder / "team_memory.py",
            folder / "study_audit.py",
            folder / "discovery_analysis.py",
            folder / "discovery_audit.py",
        ]
    }
    for r in reports.values():
        if any(source.get(k) != v for k, v in r["protocol"]["implementation"].items()):
            raise ValueError("P11 源码有变化")
    if source["mechanism_risk.py"] != reports["risk"]["protocol"]["source"]:
        raise ValueError("P11 风险校正版本不符")
    return {
        "version": "attrition-ranking-v1",
        "data": frame.digest,
        "competition": snap.url,
        "snapshot": base["snapshot"],
        "prior": pin,
        "implementation": {**base["implementation"], **source},
        "models": list(blend.NAMES),
        "python": base["python"],
        "numpy": base["numpy"],
        "splits": {k: team_memory.signature(v) for k, v in splits.items()},
        "seed": SEED,
        "selection": base["promotion"],
        "band": blend.BAND,
        "submissionLimit": 0,
        "primary": "selected vs refitted P11 risk on remaining groups",
        "confirmation": "two block wins, positive paired lower bound, positive on both historical splits",
    }


def _additional(journal, name, frame, split, confirm, workers):
    folds = (0,) if confirm else (1, 2, 3)
    mask = (split == 0) if confirm else (split != 0)

    def train():
        p = np.empty((len(models.NAMES), int(mask.sum())))
        trace = []
        with ThreadPoolExecutor(min(3, workers)) as pool:
            jobs = {
                f: pool.submit(models.fit, frame, split, f, SEED * 10 + f)
                for f in folds
            }
            for f, job in jobs.items():
                pred, stat = job.result()
                p[:, split[mask] == f] = pred
                trace.append(stat)
        return p, trace

    def save(path):
        with study_store.limits(study.WALL, study.CPU):
            p, trace = train()
            return {"sha256": study._save(path, p), "spikes": trace}

    record = journal.step(
        name, {"split": team_memory.signature(split), "folds": list(folds)}, save
    )["value"]
    if isinstance(journal, Replay):
        p, stats = train()
        journal.verify(name, record, lambda: p, frame.y[mask])
        if stats != record["spikes"]:
            raise ValueError("生成特征重放失败")
    return study._restore(journal.path / name, record), record


def _evaluate(matrix, rule, pick, y, blocks):
    out = blend.apply(blend.logits(matrix), rule)
    out.update(zip(models.NAMES, matrix[blend.BASE :], strict=True))
    out["selected"] = out[pick]
    scores = {k: study_audit.concordance(y, p) for k, p in out.items()}
    pairs = {
        a + "-" + b: discovery_analysis.paired(y, out[a], out[b])
        for a, b in (
            ("selected", "p11"),
            ("mixed", "p11"),
            ("rank", "p11"),
            ("mixed_rank", "p11"),
            ("mixed_rank", "mixed"),
            ("quadratic", "linear"),
            ("density", "quadratic"),
        )
    }
    checks = []
    for b in (1, 2, 3):
        subset = blocks == -b
        checks.append(
            {
                "rows": int(subset.sum()),
                **{
                    k: attrition.auc(y[subset], out[k][subset])
                    for k in ("selected", "p11")
                },
            }
        )
    return {"rows": len(y), "scores": scores, "paired": pairs, "blocks": checks}


def _historical(journal, frame, blocks, folder, report, pick, workers):
    split = np.maximum(blocks, 0)
    dev = split > 0
    matrices = []
    records = []
    for confirm, key, job in (
        (False, "training", "oof"),
        (True, "artifact", "confirm-models"),
    ):
        old = study._restore(folder / job, report[key])
        extra, record = _additional(
            journal,
            "confirm-" + folder.name + "-" + job,
            frame,
            split,
            confirm,
            workers,
        )
        matrices.append(np.vstack([old, extra]))
        records.append(record)
    rule = blend.learn(blend.logits(matrices[0]), frame.y[dev])
    result = _evaluate(matrices[1], rule, pick, frame.y[~dev], blocks[~dev])
    if (
        folder.name == "risk"
        and abs(result["scores"]["p11"] - report["confirmation"]["scores"]["risk"])
        > 1e-12
    ):
        raise ValueError("P11 历史分数复现失败")
    return {"result": result, "rules": rule, "artifacts": records}


def run(frame, snap, root, pin, folder, workers=1, audit=False):
    if workers not in range(1, 10) or not np.isfinite(frame.x).all():
        raise ValueError("资源或训练矩阵无效")
    splits = partitions(frame)
    reports = history(root, pin, frame, splits)
    spec = protocol(frame, snap, pin, splits, reports)
    split = np.maximum(0, splits["fresh"])
    dev = split > 0

    def execute(journal):
        old, base = mechanism._batch(journal, frame, split, False, workers)
        extra, addon = _additional(journal, "additional", frame, split, False, workers)
        decision = blend.decide(np.vstack([old, extra]), frame.y[dev], split[dev])
        seal = journal.step(
            "seal",
            {
                "decision": sha256_hex(decision),
                "base": base["sha256"],
                "extra": addon["sha256"],
            },
            lambda _: {},
        )
        a, held = mechanism._batch(journal, frame, split, True, workers)
        b, more = _additional(
            journal, "confirm-additional", frame, split, True, workers
        )
        pick = decision["pick"]
        fresh = _evaluate(
            np.vstack([a, b]),
            decision["rules"],
            pick,
            frame.y[~dev],
            splits["fresh"][~dev],
        )
        history_checks = {
            k: _historical(journal, frame, splits[k], root / k, r, pick, workers)
            for k, r in reports.items()
        }
        supported = (
            fresh["paired"]["selected-p11"]["lower95"] > 0
            and sum(x["selected"] > x["p11"] for x in fresh["blocks"]) >= 2
            and all(
                x["result"]["paired"]["selected-p11"]["delta"] > 0
                for x in history_checks.values()
            )
        )
        return {
            "version": journal.key,
            "protocol": spec,
            "scope": "offline",
            "submissions": 0,
            "training": [base, addon],
            "development": decision,
            "seal": seal["job"],
            "artifacts": [held, more],
            "fresh": fresh,
            "historical": history_checks,
            "supported": bool(supported),
            "retain": pick if supported else "p11",
        }

    report, proof = team_study._checked(folder, spec, audit, execute)
    return proof if audit else report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("link")
    for name in ("train", "snapshot", "prior", "output"):
        cli.add_argument("--" + name, type=Path, required=True)
    cli.add_argument("--prior-sha256", required=True)
    cli.add_argument("--workers", type=int, default=1)
    cli.add_argument("--audit", action="store_true")
    args = cli.parse_args()
    snap = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    if competition.parse_link(args.link) != snap.slug:
        raise ValueError("比赛不一致")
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
    print(json.dumps(report if args.audit else report["fresh"], allow_nan=False))


if __name__ == "__main__":
    main()
