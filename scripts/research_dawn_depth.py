"""Recount two frozen depth diagnostics from data only. Never load package code."""

from __future__ import annotations

import re
from collections import Counter

from core.research.workflow.dawn_continuation import canonical, digest, read, require

DEPTH = "paired-recurrent-depth"
ORDER = "paired-order-control"
SCORERS = {
    DEPTH: "da9e23f64d78838bef3631ce6fadda8a8927ee062bf5fd4cfbaa860299a2886f",
    ORDER: "a9eb0e6e9c85cb3bcb54d90c4cd6f0b3ff30511c30ba9facb9a3d38b76fb1c4e",
}
COMMON = ("base", "natural", "more")
ALL = (*COMMON, "first", "attention")
FIELDS = ("eos", "first", "last", "stable", "spoiled", "unparsed")


def _parse(text, color):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None, None
    who = r"([甲乙丙丁])"
    item = re.escape(color) + r"色?(?:文件)?夹"
    direct = who + "持有" + item + "|" + item + "在" + who + "手中"
    first = re.fullmatch("(?:" + direct + ")。", lines[0])
    tail = lines[-1].rstrip("。.!！")
    last = None
    if not re.search(r"并非|不是|不在|不持有|没有|错误|有误|否认|[？?]", tail):
        # Preserve the published regex exactly, including literal boxed answers.
        last = re.search(
            "(?:"
            + direct
            + "|持有"
            + item
            + "的是"
            + who
            + "|最终由"
            + who
            + r"持有|\\boxed\{"
            + who
            + r"\})$",
            tail,
        )

    def holder(match):
        return next((x for x in match.groups() if x), None) if match else None

    return holder(first), holder(last)


def _grade(q, answer):
    n = answer["tokens"]
    eos = answer["stop"] == "eos"
    require(
        type(n) is int
        and isinstance(answer["ids"], list)
        and n == len(answer["ids"])
        and 2 not in answer["ids"]
        and ((eos and 0 <= n < 256) or (answer["stop"] == "limit" and n == 256)),
        "invalid decoding boundary",
    )
    start, end = _parse(answer["text"], q["color"])
    end = end if eos else None
    first = start == q["gold"]
    last = end == q["gold"]
    return {
        "start": start,
        "end": end,
        "eos": eos,
        "first": first,
        "last": last,
        "stable": first and last,
        "conflict": bool(start and end and start != end),
        "spoiled": bool(first and end and not last),
        "unparsed": eos and not end,
    }


def _dual(q, answer):
    _grade(q, answer)
    lines = [x.strip() for x in answer["text"].splitlines() if x.strip()]
    return (
        answer["stop"] == "eos"
        and len(lines) == 2
        and bool(re.fullmatch("(?:二加三等于)?[五5]。", lines[0]))
        and _parse(lines[1], q["color"])[0] == q["gold"]
    )


def _delta(before, after):
    wins = sum(bool(b and not a) for a, b in zip(before, after, strict=True))
    losses = sum(bool(a and not b) for a, b in zip(before, after, strict=True))
    return [wins, losses, wins - losses]


def _track(track, n):
    require(
        type(n) is int
        and 1 <= n <= 8
        and all(0 <= p["halt"] <= 1 for p in track)
        and all(p["halt"] < 0.5 for p in track[: n - 1])
        and (n == 8 or track[n - 1]["halt"] >= 0.5),
        "invalid trajectory",
    )


def _paired_order(labels, internal, old):
    counts = {}
    for arm in COMMON:
        current = labels[arm]
        prior = [q["labels"][arm] for q in old]
        pairs = list(zip(prior, current, strict=True))
        joint = [int(a["stable"] and b["stable"]) for a, b in pairs]
        counts[arm] = {
            "new": {field: sum(c[field] for c in current) for field in FIELDS},
            "oldStable": sum(c["stable"] for c in prior),
            "paired": sum(joint),
            "joint": joint,
            "pure": sum(j for j, q in zip(joint, old, strict=True) if q["permuted"]),
            "bothFirst": sum(a["first"] and b["first"] for a, b in pairs),
            "sameFirst": sum(
                a["start"] is not None and a["start"] == b["start"] for a, b in pairs
            ),
        }
    return {
        "counts": counts,
        "primary": _delta(counts["natural"]["joint"], counts["more"]["joint"]),
        "internal": {
            arm: [
                sum(values),
                sum(p and q[arm] for p, q in zip(values, old, strict=True)),
            ]
            for arm, values in internal.items()
        },
    }


def recount(operation, rows, cases, refs):
    require(
        operation in SCORERS
        and len(rows) == len(cases) == 16
        and len({q["id"] for q in cases}) == len({q["cluster"] for q in cases}) == 16,
        "invalid sample",
    )
    depth = operation == DEPTH
    arms = ALL if depth else COMMON
    labels = {k: [] for k in arms}
    internal = {k: [] for k in arms if k != "base"}
    interrupted = set(refs["interrupt"]) if depth else set()
    if depth:
        require(
            len(interrupted) == len(refs["interrupt"]) == 8
            and interrupted <= {q["id"] for q in cases},
            "invalid interruption controls",
        )
    else:
        require(len(refs["old"]) == 16, "incomplete prior sample")
    dual = [0, 0]
    cap = 0
    for i, (q, row) in enumerate(zip(cases, rows, strict=True)):
        require(
            q["id"] == row["id"]
            and q["gold"] in ("甲", "乙", "丙", "丁")
            and q["gold"] == q["trajectory"][-1],
            "wrong sample",
        )
        steps, track, out = row["steps"], row["trajectory"], row["out"]
        require(type(steps) is int and len(track) == steps + 2, "missing steps")
        _track(track, steps)
        cap += track[steps - 1]["halt"] < 0.5
        expected = set(arms)
        if i < 2:
            expected.add("zero")
            require(
                out.get("base") is not None and out.get("zero") == out["base"],
                "zero control changed",
            )
        if q["id"] in interrupted:
            expected.update(("int-base", "int-on"))
        require(set(out) == expected, "wrong arms")
        if q["id"] in interrupted:
            for idx, arm in enumerate(("int-base", "int-on")):
                dual[idx] += _dual(q, out[arm])
        if depth:
            attention = row["attention"]
            _track(attention, len(attention))
            require(steps != 1 or out["first"] == out["natural"], "first step changed")
            internal["first"].append(track[0]["holder"] == q["gold"])
            internal["attention"].append(attention[-1]["holder"] == q["gold"])
        else:
            old = refs["old"][i]
            require(
                q["cluster"] == old["cluster"] and q["gold"] != old["gold"],
                "wrong counterfactual",
            )
        internal["natural"].append(track[steps - 1]["holder"] == q["gold"])
        internal["more"].append(track[-1]["holder"] == q["gold"])
        for arm in arms:
            labels[arm].append(_grade(q, out[arm]))
    common = {
        "cap": cap,
        "generations": sum(len(x["out"]) for x in rows),
        "controls": 2,
    }
    if not depth:
        return {**common, **_paired_order(labels, internal, refs["old"])}
    pairs = (
        ("first", "natural"),
        ("natural", "more"),
        ("base", "natural"),
        ("attention", "natural"),
    )
    delta = {
        a + "_" + b: {
            k: _delta([v[k] for v in labels[a]], [v[k] for v in labels[b]])
            for k in ("first", "last", "stable")
        }
        for a, b in pairs
    }
    return {
        **common,
        "delta": delta,
        "primary": delta["natural_more"]["stable"],
        "counts": {
            arm: {k: sum(v[k] for v in values) for k in (*FIELDS, "conflict")}
            for arm, values in labels.items()
        },
        "steps": [row["steps"] for row in rows],
        "internal": {k: sum(v) for k, v in internal.items()},
        "internal_extra": _delta(internal["natural"], internal["more"]),
        "interrupt": dual,
    }


def validate_pairs(previous, prior_cases, cases, refs):
    """Rebuild the old half of each pair. A supplied label alone is insufficient."""
    for p, row, q, saved in zip(prior_cases, previous, cases, refs["old"], strict=True):
        before, after = p["prompt"].splitlines(), q["prompt"].splitlines()
        require(
            p["id"] == row["id"] == saved["id"]
            and p["cluster"] == q["cluster"] == saved["cluster"]
            and p["gold"] == saved["gold"] != q["gold"]
            and p["color"] == q["color"]
            and p["old"] == q["old"]
            and len(before) == len(after)
            and before[:4] == after[:4]
            and before[-3:] == after[-3:]
            and saved["permuted"] is (Counter(before) == Counter(after)),
            "invalid order pair",
        )
        tr = row["trajectory"]
        require(
            saved["natural"] is (tr[row["steps"] - 1]["holder"] == p["gold"])
            and saved["more"] is (tr[-1]["holder"] == p["gold"])
            and canonical(saved["labels"])
            == canonical({k: _grade(p, row["out"][k]) for k in ALL}),
            "prior baseline changed",
        )


def verified(batch, hashes, spec, child, parent_batch=None):
    """The release and full file index have already been checked by the collector."""

    def bound(name):
        return read(batch / name, hashes[name])

    protocol = bound("protocol.json")
    operation = spec["operation"]
    require(
        protocol["batch"] == batch.name
        and digest(protocol["scorer"].encode()) == SCORERS[operation]
        and hashes["program.json"] == spec["source"],
        "unsupported frozen scorer",
    )
    result = bound("result.json")
    require(
        result["round"] == child
        and result["release"] == spec["release"]
        and type(result["updates"]) is int
        and result["updates"] == 0,
        "wrong frozen result",
    )
    cases = bound("questions.json")["cases"]
    refs = bound("references.json")
    if operation == ORDER:
        require(parent_batch is not None, "missing depth baseline")
        prior = read(parent_batch / "result.json", refs["origin"])
        release = read(parent_batch / "release.json", prior["release"])
        previous = read(
            parent_batch / "questions.json", release["files"]["questions.json"]
        )["cases"]
        require(
            prior["round"] == spec["parent"] == release["round"]
            and release["operation"] == DEPTH
            and read(parent_batch / "protocol.json", release["files"]["protocol.json"])[
                "weights"
            ]
            == protocol["weights"],
            "foreign depth baseline",
        )
        validate_pairs(prior["rows"], previous, cases, refs)
    summary = recount(operation, result["rows"], cases, refs)
    require(
        canonical(summary)
        == canonical(result["measurement"])
        == canonical(read(batch / "measurement.json")),
        "frozen recount disagreement",
    )
    return summary
