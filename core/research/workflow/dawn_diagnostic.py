"""Recount the frozen binding study from raw observations, independently of prose."""

import json
import math
import re
from collections import Counter

from .dawn_binding import ARMS, COLORS, PEOPLE, fingerprint, generate
from .dawn_continuation import canonical, digest, read, require

LABEL = re.compile(r"[* ]*最终答案[ *]*[：:][ *]*([甲乙丙丁])[ *。．]*")


def truth(text):
    """Independent oracle: follow just the queried folder through each swap."""
    task = "\n".join(text.splitlines()[:3])
    key = fingerprint(task)
    first = task.split("分别")[0][3:].split("、")
    holder = first[COLORS.index(task[-3])]
    for a, b in re.findall("([甲乙丙丁])和([甲乙丙丁])", task):
        holder = {a: b, b: a}.get(holder, holder)
    return key, holder, dict(zip(first, COLORS, strict=True))


def index(rows):
    result = {x["id"]: x for x in rows}
    require(len(rows) == len(result) == 48, "duplicate or missing observations")
    return result


def recount(questions, observations, measurement, trace):
    q = index(questions)
    raw = index(observations)
    data = index(measurement["details"])
    require(
        q.keys() == raw.keys() == data.keys() == trace.keys(), "unaligned observations"
    )
    counts = {
        k: {
            "parsed": 0,
            "wrong": 0,
            "wrongButCorrect": 0,
            "correctInitial": 0,
            "correctBoth": 0,
        }
        for k in ("early", "keep")
    }
    totals = dict.fromkeys(measurement["full"], 0)
    require(
        set(totals) == {"base", "early", "frozen", "one", "keep", "plain", "swapped"},
        "missing arms",
    )
    for name, question in q.items():
        _, gold, initial = truth(question["target"])
        row = data[name]
        require(
            all(question[k] == row[k] for k in ("parent", "version", "gold"))
            and row["gold"] == gold,
            "wrong question binding",
        )
        cells = raw[name]["rows"]
        require(
            cells.keys() == totals.keys() == row["answers"].keys(),
            "incomplete raw arms",
        )
        for arm, cell in cells.items():
            s = cell["text"].strip()
            match = (
                LABEL.fullmatch(s.splitlines()[-1].strip())
                if s.count("最终答案") == 1
                else None
            )
            answer = match[1] if match else None
            require(
                answer == row["answers"][arm]
                and cell["eos"] is (arm not in row["cut"]),
                "raw answer mismatch",
            )
            totals[arm] += int(answer == gold and cell["eos"])
            if arm not in counts:
                continue
            first = re.split("[。；\n]", s, 1)[0]
            pairs = re.findall("([甲乙丙丁])([蓝红黄绿])夹", first)
            valid = s.startswith("初始") and len(pairs) == len(dict(pairs)) == 4
            ok = dict(pairs) == initial if valid else None
            require(trace[name][arm]["init"] is ok, "initial trace mismatch")
            if valid:
                c = counts[arm]
                c["parsed"] += 1
                c["correctInitial" if ok else "wrong"] += 1
                c["correctBoth" if ok else "wrongButCorrect"] += int(answer == gold)
    require(totals == measurement["full"], "aggregate mismatch")
    return counts


def verify(folder, ticket, evaluation):
    pins = ticket["files"]

    def pinned(name):
        return read(folder / name, pins[name])

    def dataset(name):
        p = folder / name
        require(
            not p.is_symlink() and p.is_file() and p.stat().st_size < 2_000_000,
            "unsafe dataset",
        )
        raw = p.read_bytes()
        require(digest(raw) == pins[name], "data drift")
        return json.loads(raw)

    questions = dataset("questions.json")
    training = dataset("train-data.json")
    require(len(training) == 96, "training exclusions incomplete")
    raw = []
    for g in (0, 1):
        run = pinned(f"eval{g}.json")
        require(
            run["gpu"] == g
            and run["round"] == ticket["round"]
            and run["stage"] == "eval"
            and run["updates"] == 0,
            "wrong evaluation",
        )
        raw.extend(run["rows"])
    measurement = pinned("measurement.json")
    trace = pinned("trace-check.json")
    require(trace["measurement"] == pins["measurement.json"], "stale trace")
    counts = recount(questions, raw, measurement, trace["trace"])
    kb = read(folder / "counts-kb.json")
    require(
        kb["retrieved"] is True and kb["round"] == ticket["round"],
        "unrecorded correction",
    )
    ruling = read(folder / "binding-ruling.json", kb["knowledge"])
    require(
        ruling["diagnose"] is True
        and ruling["training"] is False
        and ruling["autoLaunch"] is False,
        "unreviewed correction",
    )
    record = read(folder / "denominators.json", ruling["record"])
    require(
        record
        == {
            "counts": counts,
            "measurement": pins["measurement.json"],
            "trace": pins["trace-check.json"],
            "review": digest(canonical(evaluation)),
        },
        "correction not bound to current review",
    )
    roles = []
    for role in ("lead", "review"):
        msg = read(folder / f"binding-{role}.json", ruling[role])
        answer = json.loads(
            msg["answer"]
            .strip()
            .removeprefix("\x60\x60\x60json")
            .removesuffix("\x60\x60\x60")
            .strip()
        )
        require(
            msg["usage"]["source"] == "provider_usage"
            and answer["verdict"] == "accept"
            and answer["keepParsed"] == counts["keep"]["parsed"]
            and answer["keepWrong"] == counts["keep"]["wrong"]
            and answer["keepWrongButCorrect"] == counts["keep"]["wrongButCorrect"]
            and answer["earlyWrongButCorrect"] == counts["early"]["wrongButCorrect"],
            "review count mismatch",
        )
        roles.append(msg)
    require(
        all(
            roles[0][k] and roles[1][k] and roles[0][k] != roles[1][k]
            for k in ("session", "agent")
        ),
        "non-independent count review",
    )
    excluded = {truth(x["target"])[0] for x in questions + training}
    return {
        "counts": counts,
        "correction": kb["knowledge"],
        "item": kb["item"],
        "review": record["review"],
        "measurement": record["measurement"],
    }, excluded


def design(audit, excluded):
    cases = generate(digest(canonical(audit)), excluded)
    for row in cases:
        for arm in row["arms"].values():
            key, gold, _ = truth(arm["target"])
            require(gold == arm["gold"] and key not in excluded, "invalid intervention")
    return cases


def summarize(cases, result):
    """Exact two-sided sign flip on clusters, keeping both renamings together."""
    require(
        result["updates"] == 0
        and result["unchanged"] == 115
        and result["wire"] is True,
        "unsafe result",
    )
    values = result["values"]
    require(len(cases) == 48 and len(values) == 144, "missing output")
    totals = {model: Counter() for model in ("base", "early")}
    deltas = Counter()
    for i, case in enumerate(cases):
        hit = {}
        for j, arm in enumerate(ARMS):
            item = case["arms"][arm]
            _, gold, _ = truth(item["target"])
            row = values[3 * i + j]
            require(
                gold == item["gold"]
                and row["input"] == digest(item["target"].encode()),
                "wrong input or label",
            )
            hit[arm] = {}
            for model, scores_by_arm in totals.items():
                scores = row[model]
                require(
                    len(scores) == 4 and all(math.isfinite(x) for x in scores),
                    "invalid logits",
                )
                correct = PEOPLE[scores.index(max(scores))] == gold
                scores_by_arm[arm] += int(correct)
                hit[arm][model] = int(correct)

        def gain(arm, hit=hit):
            return hit[arm]["early"] - hit[arm]["base"]

        deltas[case["parent"]] += gain("critical") - gain("irrelevant")
    require(len(deltas) == 24, "unpaired results")
    null = Counter({0: 1})
    for delta in deltas.values():
        updated = Counter()
        for k, n in null.items():
            updated[k + delta] += n
            updated[k - delta] += n
        null = updated
    net = sum(deltas.values())
    p = sum(n for x, n in null.items() if abs(x) >= abs(net)) / sum(null.values())
    return {
        "correct": totals,
        "net": net,
        "clusters": len(deltas),
        "p": p,
        "supported": net > 0
        and p < 0.05
        and totals["early"]["critical"] > totals["base"]["critical"],
    }
