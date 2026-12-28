"""Read-only attribution of mixed minus P11 using fixed, already scored margins."""

import argparse
import json
import math
from pathlib import Path

import numpy as np

from . import (
    attrition,
    competition,
    frontier,
    ranking,
    ranking_blend,
    ranking_models,
    study,
    study_audit,
)
from .discovery_model import _prob
from .study_store import read


def components(z, rules):
    """Expand the risk correction into per-row coefficients summing to one."""
    base, _ = ranking_blend._design(z[: ranking_blend.BASE], rules["p11"]["risk"])
    mixed = rules["mixed"]["risk"]
    anchor = np.asarray(mixed["anchor"])
    risk = 2 * _prob(anchor @ z) - 1
    a, b, c = np.reshape(mixed["coefficients"], (3, len(z), 1))
    beta = a + b * risk + c * (risk * risk - 0.5)
    weights = beta + anchor[:, None] * (1 - beta.sum(axis=0))
    change = weights * (z - base)
    pieces = {"oldReweight": change[: ranking_blend.BASE].sum(axis=0)}
    pieces.update(zip(ranking_models.NAMES, change[ranking_blend.BASE :], strict=True))
    full, _ = ranking_blend._design(z, mixed)
    if not np.allclose(base + sum(pieces.values()), full, atol=1e-11, rtol=0):
        raise ValueError("融合差异无法还原")
    return base, pieces


def explain(y, base, pieces):
    """Exact Shapley values of the four frozen shifts. No subset is refit."""
    count = len(pieces)
    if not 1 <= count <= 4:
        raise ValueError("仅允许拆解一到四项变化")
    values = []
    for mask in range(1 << count):
        margin = base.copy()
        for i, part in enumerate(pieces.values()):
            if mask & (1 << i):
                margin += part
        values.append(study_audit.concordance(y, _prob(margin)))
    parts = {}
    for i, key in enumerate(pieces):
        bit = 1 << i
        parts[key] = sum(
            (values[m | bit] - v) / (count * math.comb(count - 1, m.bit_count()))
            for m, v in enumerate(values)
            if not m & bit
        )
    if abs(sum(parts.values()) - values[-1] + values[0]) > 1e-12:
        raise ValueError("排序归因不守恒")
    return {"p11": values[0], "mixed": values[-1], "contributions": parts}


def analyze(frame, snap, prior, folder, pin):
    report = folder / "report.json"
    if frontier.digest(report) != pin:
        raise ValueError("P12 报告摘要不符")
    r = read(report)
    spec = r["protocol"]
    splits = ranking.partitions(frame)
    history = ranking.history(prior, spec["prior"], frame, splits)
    if (
        ranking.protocol(frame, snap, spec["prior"], splits, history) != spec
        or r["submissions"] != 0
        or r["scope"] != "offline"
    ):
        raise ValueError("P12 协议不一致")
    results = {}
    for key, blocks in splits.items():
        if key == "fresh":
            rules = r["development"]["rules"]
            scores = r["fresh"]["scores"]
            a = study._restore(folder / "confirm-models", r["artifacts"][0])
            b = study._restore(folder / "confirm-additional", r["artifacts"][1])
        else:
            old = r["historical"][key]
            scores = old["result"]["scores"]
            rules = old["rules"]
            a = study._restore(prior / key / "confirm-models", history[key]["artifact"])
            b = study._restore(
                folder / f"confirm-{key}-confirm-models", old["artifacts"][1]
            )
        z = ranking_blend.logits(np.vstack([a, b]))
        result = explain(frame.y[blocks < 0], *components(z, rules))
        if any(abs(result[name] - scores[name]) > 1e-12 for name in ("p11", "mixed")):
            raise ValueError("端点 AUC 与封存结果不同")
        results[key] = result
    return {
        "source": frontier.digest(Path(__file__)),
        "report": pin,
        "postHoc": True,
        "cohorts": results,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("train", "snapshot", "prior", "study"):
        cli.add_argument("--" + key, type=Path, required=True)
    cli.add_argument("--report-sha256", required=True)
    args = cli.parse_args()
    snap = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    frame = attrition.load(args.train, snap, "official")
    result = analyze(frame, snap, args.prior, args.study, args.report_sha256)
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
