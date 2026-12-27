"""Verify comparisons and extract reusable programs only from sealed OOF choices."""

from __future__ import annotations

from core.infrastructure.canonical_json import sha256_hex

from . import discovery_policy as features
from . import evolution_policy as policy
from .study_store import read


def summarize(folder, report, proofs, final):
    sealed = read(folder / "final/seal/request.json")["started"]
    rows = []
    calls = 0
    for g in report["development"]:
        seed = g["seed"]
        if read(folder / str(seed) / "seal/settled.json")["at"] > sealed:
            raise ValueError("选择封存顺序错误")
        arms = {a["arm"]: a for a in g["results"]}
        if set(arms) != set(policy.ARMS):
            raise ValueError("缺少对照")
        summary = {}
        for name, a in arms.items():
            expected = 0 if name in ("signal", "classic") else 3
            if len(a["panel"]) != expected or a["cost"]["calls"] != expected:
                raise ValueError("预算不一致")
            calls += expected
            for i, decision in enumerate(a["panel"]):
                context = decision["context"]
                prior = g["observations"] if name == "raw" else g["rules"]
                if (
                    context["knowledge"] != prior
                    or context["role"] != policy.ROLES[i]
                    or (name == "static" and context["profile"]["task"] != "default")
                    or (len(context["peers"]), len(context["measured"]))
                    != ((0, 0) if i < 2 else (2, 2))
                ):
                    raise ValueError("蒸馏、分工或盲提案条件不符")
            programs = [t["program"] for t in a["history"]]
            if len(programs) != policy.TRIALS or len(
                {features.identity(p["recipe"]) for p in programs}
            ) != len(programs):
                raise ValueError("试验重复或缺失")
            summary[name] = {
                "accepted": len(a["selected"]),
                "synthesized": sum(bool(p["steps"]) for p in programs),
                "retainedPrograms": [p for p in a["selected"] if p["steps"]],
                "sources": [t["role"] for t in a["history"]],
            }
        for active, control in zip(
            arms["evolved"]["history"], arms["classic"]["history"], strict=True
        ):
            if (
                active["program"]["recipe"] != control["program"]["recipe"]
                or control["program"]["steps"]
            ):
                raise ValueError("旧算法对照必须匹配每轮字段")
        rows.append(
            {
                "seed": seed,
                "split": g["split"],
                "arms": summary,
                "profiles": {
                    r["role"]: r["context"]["profile"] for r in arms["evolved"]["panel"]
                },
                "nextProfiles": arms["evolved"]["nextProfiles"],
                "rules": len(g["rules"]),
                "records": len(g["observations"]),
                "libraryKey": sha256_hex(
                    {
                        "version": report["version"],
                        "seed": seed,
                        "path": arms["evolved"]["selected"],
                    }
                ),
            }
        )
    return {
        "version": report["version"],
        "refits": proofs,
        "final": final,
        "originalCalls": calls,
        "auditCalls": 0,
        "submissions": 0,
        "trace": rows,
        "means": report["means"],
        "confirmation": report["confirmation"],
    }


def _credit(seed, split, records):
    """Separate finding a useful feature from improving how it is learned."""
    from .evolution_memory import adapt

    attempts = {role: [] for role in policy.ROLES}
    notes = []
    for row, trial, plain, paired in records:
        if not row["program"]["steps"]:
            continue
        useful = trial["accepted"] and paired["accepted"]
        attempts[row["role"]].append(
            {"accepted": useful, "delta": min(trial["delta"], paired["delta"])}
        )
        notes.append(
            {
                "trial": row["trial"],
                "parent": row["parent"],
                "role": row["role"],
                "rule": row["rule"],
                "recipe": row["program"]["recipe"],
                "programVsParent": trial,
                "plainVsParent": plain,
                "programVsPlain": paired,
                "algorithmCredit": useful,
            }
        )
    return {
        "seed": seed,
        "split": split,
        "evidence": notes,
        "algorithmProfiles": {k: adapt(v) for k, v in attempts.items()},
    }


def matched_steps(frame, folder):
    """Swap only the last update at identical OOF parents. Never access holdout scores."""
    from . import attrition, discovery, team_memory
    from . import evolution_model as model
    from .study_audit import concordance

    spec = read(folder / "protocol.json")
    if frame.digest != spec["base"]["data"]:
        raise ValueError("训练数据不一致")
    groups = [
        read(folder / str(seed) / "report.json") for seed in spec["base"]["seeds"]
    ]
    seal = read(folder / "final/seal/request.json")
    if seal["scope"] != {"decisions": sha256_hex(groups)} or seal["job"] != sha256_hex(
        {"version": sha256_hex(spec), "scope": seal["scope"], "name": "seal"}
    ):
        raise ValueError("需要相同的封存路径")
    rows = []
    knowledge = []
    for group in groups:
        split = attrition.partition(frame, group["seed"])
        if group["split"] != team_memory.signature(split):
            raise ValueError("分组不匹配")
        arm = next(a for a in group["results"] if a["arm"] == "evolved")
        y = frame.y[split != 0]
        engine = model.Engine(frame, split, group["parent"])
        records = []
        champion = group["root"]
        path = []
        for i, event in enumerate(arm["history"]):
            program = event["program"]
            if event["path"] != [*path, program]:
                raise ValueError("先前路径不一致")
            alternative = model.classic(program["recipe"])
            p = engine.predict([*path, alternative])
            score = concordance(y, p)
            plain = discovery._measure(
                y, split[split != 0], p, [*path, alternative], None
            )
            if abs(plain["auc"] - score) > 1e-12:
                raise ValueError("对照计分不一致")
            definition = {k: v for k, v in program.items() if k != "recipe"}
            rows.append(
                {
                    "seed": group["seed"],
                    "trial": i + 1,
                    "role": event["role"],
                    "parent": sha256_hex(path),
                    "program": program,
                    "rule": sha256_hex(definition),
                    "oof": event["auc"],
                    "plainOOF": score,
                    "difference": event["auc"] - score,
                    "accepted": event["accepted"],
                }
            )
            trial = discovery.verdict(champion, event)
            if any(trial[k] != event[k] for k in trial):
                raise ValueError("开发证据不一致")
            records.append(
                (
                    rows[-1],
                    trial,
                    discovery.verdict(champion, plain),
                    discovery.verdict(plain, event),
                )
            )
            if trial["accepted"]:
                path.append(program)
                champion = event
        knowledge.append(_credit(group["seed"], group["split"], records))
    return {
        "version": sha256_hex(spec),
        "scope": "development only",
        "knowledge": knowledge,
        "rows": rows,
        "distinctRules": len({r["rule"] for r in rows if r["program"]["steps"]}),
        "wins": sum(r["difference"] > 1e-12 for r in rows),
        "losses": sum(r["difference"] < -1e-12 for r in rows),
        "meanDifference": sum(r["difference"] for r in rows) / len(rows),
    }
