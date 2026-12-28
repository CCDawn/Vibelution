"""Bounded code proposals for the existing Squares council and CPU pipeline."""

from __future__ import annotations

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.decisions import Decision
from core.research.kaggle import algorithm_guard, evolution_memory

from . import native_run, results

AUTHORS = ("method", "engineer")
CHOICE = dict(zip(("A", "B"), AUTHORS, strict=True))


def initialize(state):
    state["council"].update(mode="code", startScore=state["best"]["score"])


def _previous(row):
    chosen = CHOICE[row["answers"]["lead"]["choice"]]
    program = row["programs"][chosen]
    result = row["adaptive"]
    return {
        "round": row["round"],
        "route": row["route"],
        "source": program["source"],
        "sha256": program["sha256"],
        "targets": program["targets"],
        "jobId": result["jobId"],
        "outcome": result["outcome"],
        "score": result["score"],
        "delta": result["delta"],
        "controlScore": row["fixed"]["score"],
        "changed": result.get("changed", []),
        "diagnostic": result.get("diagnostic") or result["failure"],
        "hint": row["lesson"],
    }


def evidence(state, measured):
    panel = state["council"]
    evolution = panel.get("evolution") is True
    rounds = panel["rounds"]
    n = measured["round"]
    if len(rounds) < n:
        row = {
            "round": n,
            "answers": {},
            "programs": {},
            "diagnostics": [],
            "fixedRoute": "portfolio",
        }
        if evolution:
            row["strategy"] = evolution_memory.strategy(
                panel["library"], rounds, measured["profile"]
            )
        rounds.append(row)
    row = rounds[-1]
    role = panel["phase"]
    visible = {}
    if role not in AUTHORS:
        for key in AUTHORS:
            visible[key] = {
                **row["answers"][key],
                "solver": row["programs"][key]["source"],
            }
    if role == "lead":
        for key in ("critic", "reviewer"):
            visible[key] = row["answers"][key]
    facts = {
        "mode": "code",
        "role": role,
        "round": n,
        "profile": measured["profile"],
        "bestScore": measured["bestScore"],
        "answers": visible,
    }
    if evolution:
        facts["evolution"] = True
        facts["history"] = (
            evolution_memory.context(panel["library"], rounds[:-1], role)
            if role in (*AUTHORS, "lead")
            else []
        )
        if role in AUTHORS:
            facts["strategy"] = row["strategy"][role]
    else:
        facts["history"] = [_previous(r) for r in rounds[:-1]]
    if row.get("retry"):
        facts["retry"] = row["retry"]
        if role in AUTHORS and row.get("draft"):
            facts["draft"] = row["draft"]
    return {"id": sha256_hex([state["runId"], facts]), **facts}


def _program(panel, row, facts, answer):
    source = algorithm_guard.validate(answer["solver"])
    if len(source.encode()) > 10_000:
        raise ValueError("规范化程序超过 10000 字节，请精简后重新提交代码。")
    digest = results.digest(source.encode())
    history = facts["history"]
    if facts.get("evolution") is True:
        known = [
            *panel["library"],
            *(p for past in panel["rounds"] for p in past["programs"].values()),
        ]
        parent = next((p for p in history if p.get("source")), None)
    else:
        known = [*row["programs"].values(), *history]
        parent = history[-1] if history else None
    if any(p["sha256"] == digest for p in known):
        raise ValueError("算法与已选版本或本轮另一版完全相同，请改变计算逻辑。")
    program = {"source": source, "sha256": digest, "targets": answer["targets"]}
    if parent is not None:
        program["parent"] = parent["sha256"]
    return program


def _decision(facts, lead):
    a = facts["answers"]
    choice = lead["choice"]
    stop = choice == "stop"
    if not stop and (
        choice not in CHOICE or a["reviewer"]["verdict"] not in (choice, "both")
    ):
        raise ValueError("负责人只能选独立评审准入的程序，均被否决时请选择 stop。")
    proposal = None if stop else a[CHOICE[choice]]
    return Decision(
        evidence=facts["id"],
        question="新程序能否在相同输入与资源下改善已复核布局？",
        observation=f"独立质疑 {a['critic']['challenge']}，评审准入 {a['reviewer']['verdict']}。",
        alternatives=[f"{k} · {a[role]['route']}" for k, role in CHOICE.items()],
        mechanism=proposal["route"] if proposal else "停止搜索",
        change="独立编写的求解程序" if proposal else "不分配求解预算",
        prediction=proposal["hypothesis"] if proposal else "没有可执行方案",
        falsifier=proposal["falsifier"] if proposal else "有新的可验证提案时再议",
        nextIfWin=lead["nextIfWin"],
        nextIfLoss=lead["nextIfLoss"],
        purpose="stop" if stop else "explore",
        reason=lead["reason"],
        targets=proposal["targets"] if proposal else [],
        validation="paired",
        solver=proposal["solver"] if proposal else "",
    )


def decision_for(facts, lead, choice):
    """Bind an admitted A/B program to the reviewed evidence."""
    if choice not in CHOICE or lead["choice"] == "stop":
        raise ValueError("停止决策不可执行，候选必须为 A 或 B。")
    preferred = _decision(facts, lead)
    if choice == lead["choice"]:
        return preferred
    return _decision(facts, {**lead, "choice": choice})


def accept(state, answer):
    panel, facts = state["council"], state["reservation"]
    role, row = panel["phase"], panel["rounds"][-1]
    if role != facts["role"] or role in row["answers"]:
        raise ValueError("角色或阶段不一致")
    decision = None
    if role in AUTHORS:
        try:
            program = _program(panel, row, facts, answer)
        except ValueError as exc:
            row["draft"] = answer["solver"]
            row["repair"] = str(exc)[:200]
            raise
        row["programs"][role] = program
        answer = {k: answer[k] for k in ("route", "hypothesis", "falsifier", "targets")}
    if role == "lead":
        decision = _decision(facts, answer)
        if decision.purpose == "stop":
            panel["phase"] = "done"
        else:
            if facts.get("evolution") is True:
                verdict = facts["answers"]["reviewer"]["verdict"]
                for choice, author in CHOICE.items():
                    if verdict in (choice, "both") and (
                        results.digest(facts["answers"][author]["solver"].encode())
                        != row["programs"][author]["sha256"]
                    ):
                        raise ValueError("受审程序已改变")
            else:
                winner = CHOICE[answer["choice"]]
                if (
                    results.digest(decision.solver.encode())
                    != row["programs"][winner]["sha256"]
                ):
                    raise ValueError("受审程序已改变")
                row["route"] = decision.mechanism
            panel["phase"] = "adaptive"
    else:
        roles = list(native_run.ROLES)
        panel["phase"] = roles[roles.index(role) + 1]
    row["answers"][role] = answer
    for k in ("retry", "draft", "repair"):
        row.pop(k, None)
    return decision


def repair(row, role):
    hint = row.pop("repair", None)
    if not hint:
        hint = {
            "lead": "请选择评审已准入的 A 或 B，均被否决必须 stop。两个后续分支须不同。",
            "critic": "请给出 challenge、counterexample、test 三个字段。",
            "reviewer": "请给出 verdict、reason、test 三个字段。",
        }.get(role, "上次回复未通过程序协议，请核对必填字段、目标题号和源码格式。")
    hint += " 只按约定格式输出，文字字段保持单行且不超过 200 字。"
    row.setdefault("diagnostics", []).append({"role": role, "message": hint})
    row["retry"] = hint


def feedback(row, trial):
    result = row["adaptive"]
    result["changed"] = trial.get("changed", [])
    reason = trial.get("debug") or trial.get("failure")
    if not reason and trial["outcome"] != "gain":
        reason = f"本轮没有改善，变化 {trial['changedCount']} 题，目标分差 {trial['targetDelta']:.8g}。请检查未覆盖题及算法适用条件。"
    if reason:
        result["diagnostic"] = reason
        row["diagnostics"].append(
            {"role": CHOICE[row["answers"]["lead"]["choice"]], "message": reason}
        )
