"""P11 follow-up. Continuous risk-conditioned stack on a disjoint holdout."""

import argparse
import json
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex

from . import (
    attrition,
    competition,
    discovery,
    discovery_analysis,
    frontier,
    frontier_blend,
    mechanism,
    study_audit,
    team_memory,
    team_study,
)
from . import mechanism_blend as blend
from . import mechanism_features as features
from .discovery_model import _prob
from .study_store import read

SEED = 61229


def partition(frame, first):
    """No overlap with P9/P10 or the first P11 confirmation."""
    keep = first > 0
    for s in mechanism.OLD:
        keep &= attrition.partition(frame, s) != 0
    rng = np.random.default_rng(SEED)
    pool = rng.permutation(np.unique(frame.groups[keep]))
    size = len(np.unique(frame.groups)) // 5
    if size < 3 or size > len(pool):
        raise ValueError("新确认集可用分组不足")
    mapping = np.zeros(int(frame.groups.max()) + 1, dtype=np.int8)
    mapping[pool[:size]] = -(np.arange(size) % 3 + 1)
    other = rng.permutation(np.flatnonzero(mapping == 0))
    mapping[other] = np.arange(len(other)) % 3 + 1
    blocks = mapping[frame.groups]
    if np.any((blocks < 0) & ~keep):
        raise ValueError("新确认集重复")
    return blocks


def _design(z, w):
    """Vary model contrasts with continuous risk. No row labels or fitted bins."""
    margin = np.asarray(w) @ z
    centered = z - margin
    risk = 2 * _prob(margin) - 1
    terms = np.vstack([centered, centered * risk, centered * (risk**2 - 0.5)])
    return margin, terms


def _learn(z, y, w):
    margin, x = _design(z, w)
    beta = np.zeros(len(x))
    ridge = np.repeat([180.0, 100.0, 160.0], len(z))
    for _ in range(5):
        p = _prob(margin + beta @ x)
        h = (x * (p * (1 - p))) @ x.T
        beta += np.linalg.solve(h + np.diag(ridge), x @ (y - p) - ridge * beta)
    return {"anchor": w, "coefficients": beta.tolist()}


def _predict(z, rule):
    margin, x = _design(z, rule["anchor"])
    return _prob(margin + np.asarray(rule["coefficients"]) @ x)


def decide(matrix, flags, y, folds):
    base = blend.decide(matrix, flags, y, folds)
    z, _ = blend._inputs(matrix)
    p = np.empty(len(y))
    for f in (1, 2, 3):
        train = folds != f
        w = frontier_blend.weights(z[:, train], y[train])
        fitted = _learn(z[:, train], y[train], w)
        p[~train] = _predict(z[:, ~train], fitted)
    score = discovery._measure(y, folds, p, [], None)
    verdict = {k: discovery.verdict(s, score) for k, s in base["meta"].items()}
    return {
        "base": base,
        "meta": score,
        "verdict": verdict,
        "pick": "risk" if all(v["accepted"] for v in verdict.values()) else "p10",
        "risk": _learn(z, y, base["rule"]["static"]),
    }


def evaluate(matrix, flags, decision, labels, blocks):
    out, group = blend.predict(matrix, flags, decision["base"])
    out["p11"] = out["selected"]
    out["risk"] = _predict(blend._inputs(matrix)[0], decision["risk"])
    out["selected"] = out[decision["pick"]]
    result = mechanism._score(labels, out, group)
    for ref in ("p10", "p11", "static"):
        result["paired"]["risk-" + ref] = discovery_analysis.paired(
            labels, out["risk"], out[ref]
        )
    result["riskAttribution"] = blend.attribution(
        labels, {**out, "selected": out["risk"]}, group
    )
    checks = []
    for b in (1, 2, 3):
        rows = blocks == -b
        checks.append(
            {
                "block": b,
                "rows": int(rows.sum()),
                **{
                    k: study_audit.concordance(labels[rows], out[k][rows])
                    for k in ("p10", "p11", "risk", "selected")
                },
            }
        )
    return result, checks


def run(frame, snap, prior, pin, first, first_pin, folder, workers=1, audit=False):
    if workers not in range(1, 10) or frontier.digest(first) != first_pin:
        raise ValueError("补充实验参数或主报告摘要不符")
    original = mechanism.partition(frame)
    spec = mechanism._protocol(frame, snap, prior, pin, original)
    parent = read(first)
    if (
        parent["protocol"] != spec
        or parent["version"] != sha256_hex(spec)
        or parent["submissions"] != 0
        or parent["scope"] != "offline"
        or read(first.parent / "seal/request.json")["scope"]
        != {
            "decision": sha256_hex(parent["development"]),
            "oof": parent["training"]["sha256"],
        }
    ):
        raise ValueError("主实验协议不匹配")
    blocks = partition(frame, original)
    spec = {
        **spec,
        "version": "attrition-risk-v1",
        "parent": first_pin,
        "source": frontier.digest(Path(__file__)),
        "split": team_memory.signature(blocks),
        "modelSeed": mechanism.SEED,
        "seed": SEED,
        "splitRule": "20% groups outside P9/P10 and first P11 confirmations",
        "primary": "risk vs refit P10, exploratory follow-up",
    }
    split = np.maximum(blocks, 0)
    dev = split > 0
    flags = np.logical_or.reduce(
        list(
            features.conflicts(
                dict(zip(frame.columns, frame.x.T, strict=True))
            ).values()
        )
    )

    def execute(journal):
        oof, training = mechanism._batch(journal, frame, split, False, workers)
        decision = decide(oof, flags[dev], frame.y[dev], split[dev])
        seal = journal.step(
            "seal",
            {"decision": sha256_hex(decision), "oof": training["sha256"]},
            lambda _: {},
        )
        held, artifact = mechanism._batch(journal, frame, split, True, workers)
        result, checks = evaluate(
            held, flags[~dev], decision, frame.y[~dev], blocks[~dev]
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

    result, proof = team_study._checked(folder, spec, audit, execute)
    return proof if audit else result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for field in ("snapshot", "train", "prior", "first", "output"):
        cli.add_argument("--" + field, type=Path, required=True)
    cli.add_argument("--prior-sha256", required=True)
    cli.add_argument("--first-sha256", required=True)
    cli.add_argument("--workers", type=int, default=1)
    cli.add_argument("--audit", action="store_true")
    args = cli.parse_args()
    snap = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    data = attrition.load(args.train, snap, "official")
    result = run(
        data,
        snap,
        args.prior,
        args.prior_sha256,
        args.first,
        args.first_sha256,
        args.output,
        args.workers,
        args.audit,
    )
    print(
        json.dumps(
            result if args.audit else result["confirmation"]["scores"], allow_nan=False
        )
    )


if __name__ == "__main__":
    main()
