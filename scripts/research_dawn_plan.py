"""Compile a paired evaluation design within one operator-pinned review budget."""

import re

from core.research.workflow.dawn_continuation import canonical, digest, read, require
from scripts import research_dawn_feedback as feedback

# The author selects IDs, never writes the scope, price of a condition, or a second
# free-form copy of the allocation. Each condition includes one run on every item.
FIELDS = {"conditions", "questionsPerStream", "primary", "total"}


def validate_budget(limits):
    require(
        isinstance(limits, dict)
        and set(limits)
        == {"streams", "poolPerStream", "maxPerStream", "conditions", "metrics"}
        and all(
            type(limits[k]) is int and limits[k] > 0
            for k in ("streams", "poolPerStream", "maxPerStream")
        ),
        "invalid review budget",
    )
    for key in ("conditions", "metrics"):
        choices = limits[key]
        require(
            isinstance(choices, dict)
            and choices
            and all(
                re.fullmatch(r"[a-z][a-z0-9_]{0,39}", k) and feedback._text(v)
                for k, v in choices.items()
            )
            and len({v.strip() for v in choices.values()}) == len(choices),
            "invalid design choices",
        )
    require(
        "original" in limits["conditions"]
        and len(limits["conditions"]) >= 2
        and limits["maxPerStream"] >= 2,
        "missing paired control",
    )


def compile_design(base, edits, design, limits):
    """Use the original policy on every revision. Never accumulate previous edits."""
    require(
        isinstance(design, dict) and set(design) == FIELDS,
        "design 只允许 conditions、questionsPerStream、primary、total 四项",
    )
    arms, n, primary = (
        design["conditions"],
        design["questionsPerStream"],
        design["primary"],
    )
    require(
        isinstance(arms, list)
        and len(arms) >= 2
        and "original" in arms
        and all(isinstance(k, str) and k in limits["conditions"] for k in arms)
        and len(set(arms)) == len(arms),
        "从条件表选择不重复的条件 ID，含 original 与至少一个对照",
    )
    require(
        type(n) is int and 0 < n <= limits["poolPerStream"],
        "每流题数须为正整数且不超过样本池",
    )
    require(
        isinstance(primary, str) and primary in limits["metrics"],
        "主指标须取自 metrics 的键",
    )
    per = n * len(arms)
    total = per * limits["streams"]
    require(
        per <= limits["maxPerStream"], "每流题数乘条件数超出每流上限，须缩减题数或条件"
    )
    require(
        type(design["total"]) is int and design["total"] == total,
        f"包含原始条件的配对总量应为 {total}",
    )
    for text in edits.values():
        require(
            not re.search(
                r"(?<![\d.．])\d+\s*(?:种(?:排版)?条件|格|题(?:号)?|问|条(?:记录)?|次评测|个条件)|(?:修改|删去|改写|覆盖|重写)\s*(?:预算|budget|sample|metrics)",
                text,
                re.IGNORECASE,
            ),
            "正文不得重复填写题数、条件数、总量或重写冻结字段，数量仅填在 design 中",
        )
    ordered = ["original", *sorted(set(arms) - {"original"})]
    methods = "；".join(f"{k}={limits['conditions'][k]}" for k in ordered)
    plan = {
        **base,
        **edits,
        "method": f"同题配对，每个条件每题一次，不增补。{methods}。{edits['method']}",
        "sample": f"{base['sample']}。每流按原序取前 {n} 题，所有条件同题同序。",
        "metrics": f"主指标 {primary}={limits['metrics'][primary]}。{base['metrics']}",
        "budget": f"{base['budget']}。{limits['streams']} 流各 {len(arms)} 条件 × {n} 题，每流 {per} 次，总计 {total} 次（含原始对照）。",
    }
    return plan, {
        "perStream": per,
        "total": total,
        "remainingPerStream": limits["maxPerStream"] - per,
    }


def prior_holds(root, ref, action, agents):
    """Carry objections, never approval, from the pinned terminal revision."""
    ticket = ref["ticket"]
    require(feedback.HEX.fullmatch(ticket), "invalid prior ticket")
    folder = root / "dispatch/loop" / ticket
    require(folder.resolve() == folder, "indirect prior review")
    for pin in ("final", "revision"):
        require(feedback.HEX.fullmatch(ref[pin]), "missing prior digest")
    final = read(folder / "final.json", ref["final"])
    require(
        final["ticket"] == ticket
        and final["state"] == "revision_limit"
        and final["child"] == action["child"]
        and final["execution"] is False
        and type(final["attempt"]) is int
        and final["attempt"] > 0,
        "not an exhausted review",
    )
    last = read(folder / f"revision-{final['attempt']}.json", ref["revision"])
    task = last["subject"]["task"]
    require(
        task["attempt"] == final["attempt"]
        and task["source"]
        == {**action, "round": action["child"], "batch": final["batch"]},
        "foreign prior draft",
    )
    votes = last["votes"]
    feedback._distinct([v["identity"] for v in votes])
    require(
        [v["identity"]["agent"] for v in votes] == [agents["lead"], agents["review"]],
        "foreign prior reviewers",
    )
    require(
        all(v["answer"]["verdict"] in ("accept", "hold") for v in votes)
        and any(v["answer"]["verdict"] == "hold" for v in votes),
        "no transferable hold",
    )
    subject = digest(canonical({"ticket": ticket, "data": last["subject"]}))
    require(all(v["answer"]["subject"] == subject for v in votes), "foreign prior vote")
    return votes
