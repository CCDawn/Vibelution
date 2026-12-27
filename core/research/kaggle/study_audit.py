"""Independently refit and score sealed offline studies without advancing them."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex

from . import attrition, competition, strategies, study, study_watch
from .study_store import read


def concordance(y, probabilities):
    """Count ordered positive-negative pairs per distinct score, with half credit for ties."""
    if (
        y.shape != probabilities.shape
        or y.ndim != 1
        or not np.isin(y, [0, 1]).all()
        or not ((0 <= probabilities) & (probabilities <= 1)).all()
    ):
        raise ValueError("复核需要相同长度的二分类标签和有效概率")
    levels, code = np.unique(probabilities, return_inverse=True)
    pos = np.bincount(code[y == 1], minlength=len(levels)).astype(np.int64)
    neg = np.bincount(code[y == 0], minlength=len(levels)).astype(np.int64)
    pairs = int(pos.sum()) * int(neg.sum())
    if not pairs:
        raise ValueError("复核需要两个类别")
    twice_wins = pos @ (2 * np.cumsum(neg) - neg)
    return int(twice_wins) / (2 * pairs)


def _saved(folder, expected):
    values = np.load(folder / "predictions.npy", allow_pickle=False)
    if not np.array_equal(values, expected):
        raise ValueError(f"{folder.name} 逐行预测与重训不一致")


def _check_actions(folder, row, version):
    scope = {k: row[k] for k in ("arm", "seed", "split")}
    key = sha256_hex({"run": version, **scope})
    prefix = f"{row['seed']}-{row['arm']}"
    cost = {
        "cpu": 0.0,
        "seconds": 0.0,
        "calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
    }
    actions = ["fit-0", "fit-1"]
    for index in range(2, strategies.ROUNDS + 1):
        actions.extend([f"decision-{index}", f"fit-{index}"])
    actions.extend(["blend", "confirm"])
    if len(row["decisions"]) != strategies.ROUNDS - 1:
        raise ValueError("决策轮数异常")
    for name, job in zip(actions, row["jobs"], strict=True):
        path = folder / f"{prefix}-{name}"
        request = read(path / "request.json")["scope"]
        receipt = read(path / "receipt.json")
        if any(request[k] != v for k, v in scope.items()) or receipt["job"] != job:
            raise ValueError("请求归属或顺序不一致")
        cost["seconds"] += receipt["elapsed"]
        cost["cpu"] += receipt["cpu"]
        if not name.startswith("decision-"):
            continue
        i = int(name.split("-")[1])
        facts = strategies.evidence(
            key, row["arm"], row["history"][1:i], row["baseOOF"]
        )
        value = receipt["value"]
        if request["evidence"] != facts["id"] or row["decisions"][i - 2] != {
            **value,
            "allowed": facts["allowed"],
        }:
            raise ValueError("决策证据与原始回执不符")
        choice = strategies.validate(
            facts, strategies.Choice.model_validate(value["choice"])
        )
        if choice.route != row["history"][i]["route"]:
            raise ValueError("决策与实际路线不一致")
        cost["calls"] += 1
        for field in ("input_tokens", "output_tokens"):
            cost[field] += value["usage"][field]
    if cost != row["cost"]:
        raise ValueError("成本和原始作业回执不一致")


def _selection(frame, split, folder, row, predict, seal):
    prefix = f"{row['seed']}-{row['arm']}"
    dev = split != 0
    labels = frame.y[dev]
    folds = split[dev]
    scores = {}
    history = row["history"]
    count = strategies.ROUNDS + 1
    trials = history[:count]
    routes = [r["route"] for r in trials]
    if routes[:2] != ["base", "linear"] or len(set(routes)) != count:
        raise ValueError("候选路线异常")
    plan = routes + [a + "+" + b for a, b in itertools.combinations(routes, 2)]
    if [h["route"] for h in history] != plan:
        raise ValueError("缺少候选或组合")
    for index, h in enumerate(history):
        route = h["route"]
        if index < count:
            path = folder / f"{prefix}-fit-{index}"
            measured = read(path / "receipt.json")
            if (
                measured["finished"] > seal["finished"]
                or measured["value"]["route"] != route
            ):
                raise ValueError("拟合时序或路线异常")
            p = predict(route, False)
            _saved(path, p)
        else:
            a, b = route.split("+")
            p = (predict(a, False) + predict(b, False)) * 0.5
        scores[route] = concordance(labels, p)
        fold_scores = [
            concordance(labels[folds == i], p[folds == i]) for i in (1, 2, 3)
        ]
        if scores[route] != h["auc"] or fold_scores != h["folds"]:
            raise ValueError("折外得分复核不一致")
    selected = max(scores, key=scores.get)
    if (
        selected != row["selected"]
        or selected != seal["value"]["routes"][prefix]
        or scores[selected] != row["selectedOOF"]
        or scores["base"] != row["baseOOF"]
        or read(folder / f"{prefix}-blend" / "receipt.json")["finished"]
        > seal["finished"]
    ):
        raise ValueError("入选模型与封存时的折外结果不一致")
    target = folder / f"{prefix}-confirm"
    request = read(target / "request.json")
    if (
        request["started"] < seal["finished"]
        or request["scope"]["seal"] != seal["job"]
        or request["scope"]["routes"] != selected.split("+")
    ):
        raise ValueError("确认集检查未绑定本次封存")
    final = np.mean([predict(route, True) for route in selected.split("+")], axis=0)
    base = predict("base", True)
    _saved(target, np.stack([base, final]))
    before = concordance(frame.y[~dev], base)
    after = concordance(frame.y[~dev], final)
    if (
        row["base"] != before
        or row["final"] != after
        or row["gain"] != after - before
        or row["strictGain"] != (after > before + 1e-12)
        or row["confirmationRows"] != len(final)
    ):
        raise ValueError("确认集得分或增益不一致")
    return {
        "seed": row["seed"],
        "arm": row["arm"],
        "selected": selected,
        "base": before,
        "final": after,
        "gain": after - before,
    }


def audit(folder, frame, snapshot, workers=1):
    if not 1 <= workers <= 3:
        raise ValueError("只能同时复算一到三个种子")
    frozen = study_watch.inspect(folder)
    report = read(folder / "report.json")
    spec = report["protocol"]
    if study.protocol(frame, snapshot, spec["source"], spec["model"]) != spec:
        raise ValueError("冻结协议与当前数据、代码或环境不一致")
    seal = read(folder / "seal" / "receipt.json")
    if seal["value"]["version"] != report["version"]:
        raise ValueError("封存版本不匹配")
    start = time.monotonic()
    cpu = time.process_time()

    def replay(seed):
        split = attrition.partition(frame, seed)
        fingerprint = hashlib.sha256(split.tobytes()).hexdigest()
        # Share only deterministic refits within a seed, after all choices are sealed.
        cache = {}

        def predict(route, confirm):
            key = (route, confirm)
            if key not in cache:
                cache[key] = attrition.predict(frame, split, route, confirm=confirm)
            return cache[key]

        verified = []
        for row in report["results"]:
            if row["seed"] != seed:
                continue
            if row["split"] != fingerprint:
                raise ValueError("复核划分已变更")
            _check_actions(folder, row, frozen["version"])
            verified.append(_selection(frame, split, folder, row, predict, seal))
        return verified

    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(itertools.chain.from_iterable(pool.map(replay, spec["seeds"])))
    if (
        any(
            report[k] != value
            for k, value in study.summarize(report["results"]).items()
        )
        or study_watch.inspect(folder) != frozen
    ):
        raise ValueError("研究汇总不一致或复核期间记录发生变化")
    return {
        "rows": rows,
        "frozen": frozen,
        "source": spec["source"],
        "modelCalls": 0,
        "seconds": time.monotonic() - start,
        "cpu": time.process_time() - cpu,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    spec = read(args.folder / "protocol.json")
    snapshot = competition.Snapshot.model_validate_json(args.snapshot.read_bytes())
    frame = attrition.load(args.train, snapshot, spec["source"])
    print(
        json.dumps(
            audit(args.folder, frame, snapshot, args.workers),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
