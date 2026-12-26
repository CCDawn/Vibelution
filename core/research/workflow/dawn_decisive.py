"""Recount the two independent diagnostics. A tie never counts as solved."""

import math

from .dawn_continuation import require
from .dawn_diagnostic import truth

ARMS = (
    "full",
    "first",
    "before",
    "after",
    "empty",
    "right",
    "wrong",
    "explicit",
    "swapped",
)
LETTERS = "甲乙丙丁"


def prediction(values):
    require(
        len(values) == 4 and all(math.isfinite(v) for v in values), "invalid scores"
    )
    best = max(values)
    return LETTERS[values.index(best)] if values.count(best) == 1 else "-"


def paired(a, b):
    won = sum(x and not y for x, y in zip(a, b, strict=True))
    lost = sum(y and not x for x, y in zip(a, b, strict=True))
    n = won + lost
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(min(won, lost) + 1)) / 2**n)
    return {"wins": won, "losses": lost, "net": won - lost, "p": p}


def summarize(cases, result):
    test, fit = cases["test"], cases["fit"]
    require(
        len(test) == 32 and len(fit) == 8 and result["unchanged"] == 115,
        "incomplete or drifted",
    )
    require(result["fit"] == [r["id"] for r in fit], "wrong training ids")
    seen = set()
    for r in test + fit:
        key, gold, _ = truth(r["target"])
        require(
            key not in seen and gold == r["gold"] and r["foil"] != gold,
            "invalid controls",
        )
        seen.add(key)
    hit = {k: [] for k in ARMS}
    follow = {"wrong": 0, "swapped": 0}
    flips = {"right": 0, "explicit": 0}
    margins = {"right": [], "explicit": []}
    for row, ob in zip(test, result["test"], strict=True):
        require(
            ob["id"] == row["id"] and math.isfinite(ob["delta"]) and ob["delta"] > 0,
            "wrong or identical state",
        )
        for arm in ARMS:
            hit[arm].append(prediction(ob[arm]) == row["gold"])
        g = LETTERS.index(row["gold"])
        f = LETTERS.index(row["foil"])
        for a, b in (("right", "wrong"), ("explicit", "swapped")):
            responds = prediction(ob[b]) == row["foil"]
            follow[b] += responds
            flips[a] += responds and hit[a][-1]
            margins[a].append((ob[a][g] - ob[a][f]) - (ob[b][g] - ob[b][f]))
    effects = {
        a: paired(hit[a], hit[b])
        for a, b in (("right", "wrong"), ("explicit", "swapped"), ("after", "before"))
    }
    checks = []
    for i, item in enumerate(result["history"]):
        require(
            item["step"] == 16 * i and len(item["scores"]) == 8, "missing full check"
        )
        record = {"step": 16 * i}
        for name, rows in zip(
            ("ctm", "free"), zip(*item["scores"], strict=True), strict=True
        ):
            correct = 0
            losses = []
            for row, scores in zip(fit, rows, strict=True):
                correct += prediction(scores) == row["gold"]
                top = max(scores)
                losses.append(
                    top
                    - scores[LETTERS.index(row["gold"])]
                    + math.log(sum(math.exp(s - top) for s in scores))
                )
            record[name] = correct
            record[name + "CE"] = sum(losses) / 8
        checks.append(record)
    steps = result["updates"]
    require(
        32 <= steps <= 384
        and checks[-1]["step"] == steps
        and len(result["gradients"]) == steps
        and math.isfinite(result["change"])
        and result["change"] > 0,
        "bad update trace",
    )
    require(
        all(
            len(pair) == 2 and all(math.isfinite(x) and x >= 0 for x in pair)
            for pair in result["gradients"]
        )
        and min(result["gradients"][0]) > 0,
        "gradient missing",
    )
    stable = {k: min(item[k] for item in checks[-2:]) == 8 for k in ("ctm", "free")}
    require(steps == 384 or all(stable.values()), "premature stop")
    return {
        "correct": {k: sum(v) for k, v in hit.items()},
        "paired": effects,
        "foil": follow,
        "both": flips,
        "marginShift": {k: sum(v) / 32 for k, v in margins.items()},
        "stable": stable,
        "curve": checks,
        "supported": {
            k: v["net"] > 0 and v["p"] < 0.025
            for k, v in effects.items()
            if k != "after"
        },
    }
