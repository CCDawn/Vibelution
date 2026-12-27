"""Distill repeated development evidence without transferring confirmation results."""

from __future__ import annotations

from collections import defaultdict
from statistics import mean

from . import discovery_policy as features
from . import team_memory, team_policy
from .study_store import read


def distill(cards):
    """One vote per distinct intervention; multiple parent contexts share one vote."""
    buckets = defaultdict(lambda: defaultdict(dict))
    for card in cards:
        recipe = card["recipe"]
        for term in ["op:" + recipe[0], *("field:" + x for x in recipe[1:])]:
            buckets[term][features.identity(recipe)][card["ref"]] = card
    rules = []
    for term, groups in sorted(buckets.items()):
        if len(groups) < 2:
            continue
        effects = [
            mean(r["delta"] for r in records.values()) for records in groups.values()
        ]
        rows = [r for records in groups.values() for r in records.values()]
        positive = [r for r in rows if r["accepted"]]
        negative = [r for r in rows if not r["accepted"]]
        direction = (
            "mixed" if negative and positive else "extend" if positive else "challenge"
        )
        rules.append(
            {
                "term": term,
                "support": len(groups),
                "wins": sum(
                    any(r["accepted"] for r in records.values())
                    for records in groups.values()
                ),
                "shrunkGain": round(sum(effects) / (2 + len(effects)), 8),
                "direction": direction,
                "example": max(positive, key=lambda r: r["delta"])["ref"]
                if positive
                else None,
                "counterexample": min(negative, key=lambda r: r["delta"])["ref"]
                if negative
                else None,
            }
        )
    return rules


def roles(group):
    """Only independent panels carry role attribution. Ignore deterministic and shared copies."""
    evidence = {role: {} for role in team_policy.ROLES}
    for row in group["results"]:
        if row["arm"] not in ("team", "positive", "cold"):
            continue
        for i, event in enumerate(row["history"]):
            index = event["source"]
            if index == -1:
                continue
            if type(index) != int or not 0 <= index < len(team_policy.ROLES):
                raise ValueError("未知角色")
            role = team_policy.ROLES[index]
            if row["decisions"][index]["role"] != role:
                raise ValueError("角色归属不一致")
            key = tuple(features.identity(recipe) for recipe in event["path"])
            evidence[role].setdefault(
                key,
                {
                    "accepted": event["accepted"],
                    "delta": event["delta"],
                    "ref": f"{group['seed']}/{row['arm']}/{i}",
                },
            )
    return {role: list(records.values()) for role, records in evidence.items()}


def adapt(events):
    n = len(events)
    wins = sum(e["accepted"] for e in events)
    confidence = (wins + 1) / (n + 2)
    gain = sum(max(-0.0002, min(0.0002, e["delta"])) for e in events) / (n + 2)
    if n < 2:
        task = "probe"
    elif confidence <= 0.4:
        task = "repair"
    elif confidence >= 0.6 and gain > 0:
        task = "extend"
    else:
        task = "contrast"
    return {
        "task": task,
        "support": n,
        "wins": wins,
        "smoothedRate": round(confidence, 6),
        "shrunkGain": round(gain, 9),
    }


def prior(path, pin, base, splits):
    bank = team_memory.load(path, pin, base, splits)
    report = read(path)
    if report["protocol"]["version"] != "attrition-team-v1":
        raise ValueError("需要分角色的 P7 历史")
    result = {}
    for group in report["development"]:
        row = next(r for r in group["results"] if r["arm"] == "team")
        accepted = [r for r in row["history"] if r["accepted"]]
        winner = accepted[-1] if accepted else group["root"]
        if winner["path"] != row["selected"] or winner["auc"] != row["selectedOOF"]:
            raise ValueError("历史开发选择不一致")
        seed = group["seed"]
        result[seed] = {
            "parent": row["selected"],
            "baseline": winner["sha256"],
            "cards": bank[seed],
            "credits": roles(group),
        }
    return result
