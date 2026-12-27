"""Check team evidence boundaries and summarize matched comparisons after refitting."""

from __future__ import annotations

from . import team_policy as policy
from .study_store import read


def summarize(folder, report, proofs, final):
    rows = []
    calls = 0
    start = read(folder / "final/seal/request.json")["started"]
    for group in report["development"]:
        seed = group["seed"]
        if read(folder / str(seed) / "seal/settled.json")["at"] > start:
            raise ValueError("全局封存早于分组选择")
        arms = {a["arm"]: a for a in group["results"]}
        team = arms["team"]
        control = arms["fixed"]
        if (
            set(arms) != set(policy.ARMS)
            or team["decisions"] != control["decisions"]
            or team["history"][:3] != control["history"][:3]
        ):
            raise ValueError("固定与自适应的前置条件不同")
        summary = {}
        for name, arm in arms.items():
            panel = arm["decisions"]
            trials = arm["history"]
            expected = 0 if name in ("signal", "fixed") else 3
            if arm["cost"]["calls"] != expected or len(trials) != policy.TRIALS:
                raise ValueError("预算或试验数不符")
            calls += expected
            for item in panel:
                c = item["context"]
                if c["role"] in policy.ROLES[:2] and (c["peers"] or c["pilots"]):
                    raise ValueError("角色未独立")
                if c["role"] == "reviewer" and (
                    len(c["peers"]) != 2 or len(c["pilots"]) != 2
                ):
                    raise ValueError("复核角色缺少证据")
                if name == "cold" and c["memory"]:
                    raise ValueError("无记忆对照越界")
                for m in c["memory"]:
                    if int(m["ref"].split("/")[1]) != seed or (
                        name == "positive" and not m["accepted"]
                    ):
                        raise ValueError("记忆对照越界")
            summary[name] = {
                "accepted": sum(t["accepted"] for t in trials),
                "memoryRecords": len(panel[0]["context"]["memory"]) if panel else 0,
                "recheck": sum(t["memoryUse"].startswith("recheck") for t in trials),
                "sources": [t["source"] for t in trials],
                "switched": sum(
                    t["rule"] == "adaptive" and t["source"] != t["scheduled"]
                    for t in trials
                ),
                "fallbacks": sum(t["rule"] == "signal-fallback" for t in trials),
            }
        rows.append({"seed": seed, "arms": summary})
    return {
        "version": report["version"],
        "scope": "offline",
        "submissions": 0,
        "refits": proofs,
        "final": final,
        "originalCalls": calls,
        "auditCalls": 0,
        "means": report["means"],
        "confirmation": report["confirmation"],
        "trace": rows,
    }
