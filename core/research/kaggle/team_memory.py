"""Retrieve bounded fold-specific observations from an explicitly pinned prior study."""

from __future__ import annotations

import hashlib
import math

from core.infrastructure.canonical_json import sha256_hex

from . import discovery, discovery_policy
from .study_store import read


def signature(split):
    return hashlib.sha256(split.tobytes()).hexdigest()


def card(event, origin):
    recipe = event["recipe"]
    parent = event["path"][:-1]
    if not event["path"] or event["path"][-1] != recipe:
        raise ValueError("记忆缺少实际执行路径")
    for step in [*parent, recipe]:
        discovery_policy.check(step, [])
    delta = event["delta"]
    wins = event["foldWins"]
    if (
        not math.isfinite(delta)
        or abs(delta) > 1
        or type(wins) != int
        or not 0 <= wins <= 3
        or event["accepted"] is not (delta > discovery.MIN_GAIN and wins >= 2)
    ):
        raise ValueError("开发折记忆的晋级证据不符")
    return {
        "recipe": recipe,
        "parent": parent,
        "delta": delta,
        "wins": wins,
        "accepted": event["accepted"],
        "ref": origin,
    }


def load(path, expected, base, splits):
    """The report pin is external. Only pre-seal development events enter the index."""
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError("历史报告摘要不符")
    report = read(path)
    spec = report["protocol"]
    is_p6 = spec["version"] == "attrition-discovery-v1"
    if not is_p6 and spec["version"] != "attrition-team-v1":
        raise ValueError("未知记忆来源")
    source = spec if is_p6 else spec["base"]
    seal = read(path.parent / "seal/request.json")
    groups = report["development"]
    if (
        source != base
        or sha256_hex(spec) != report["version"]
        or report["scope"] != "offline"
        or report["submissions"] != 0
        or report["seal"] != seal["job"]
        or seal["scope"] != {"decisions": sha256_hex(groups)}
        or [g["seed"] for g in groups] != list(splits)
    ):
        raise ValueError("历史来源、协议或封存记录不匹配")
    bank = {}
    for group in groups:
        seed = group["seed"]
        if group["split"] != signature(splits[seed]):
            raise ValueError("历史折分组不一致")
        cards = []
        seen = set()
        for row in group["results"]:
            if (
                row["seed"] != seed
                or row["split"] != group["split"]
                or row["arm"] not in spec["arms"]
            ):
                raise ValueError("记忆跨组")
            for i, event in enumerate(row["history"]):
                ref = f"{report['version'][:16]}/{seed}/{row['arm']}/{i}"
                item = card(event, ref)
                key = sha256_hex(
                    [item["parent"], discovery_policy.identity(item["recipe"])]
                )
                if key not in seen:
                    cards.append(item)
                    seen.add(key)
        bank[seed] = cards
    return bank


def retrieve(cards, arm, signals):
    """Keep positive examples and counterexamples separately. Do not transfer labels."""
    if arm == "cold":
        return []
    fields = {v for signal in signals[:6] for v in signal["recipe"][1:]}

    def relevance(item):
        return (len(fields.intersection(item["recipe"][1:])), abs(item["delta"]))

    ordered = sorted(cards, key=relevance, reverse=True)
    wins = [c for c in ordered if c["accepted"]][:6]
    misses = [c for c in ordered if not c["accepted"]][:6]
    return wins if arm == "positive" else wins + misses


def relation(cards, recipe, parent):
    same = [
        c
        for c in cards
        if discovery_policy.identity(c["recipe"]) == discovery_policy.identity(recipe)
    ]
    exact = [c for c in same if c["parent"] == parent]
    if exact:
        return "recheck-win" if exact[0]["accepted"] else "recheck-miss"
    return "changed-parent" if same else "unseen-in-context"
