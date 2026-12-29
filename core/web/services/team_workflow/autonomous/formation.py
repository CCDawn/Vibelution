"""Bind an autonomous research plan to the team's eligible Agent identities."""

from __future__ import annotations

import re

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.contracts import ROLES, Binding, Mission, Plan, RoleKey

_ROLE_NAMES: dict[RoleKey, tuple[str, ...]] = {
    "lead": (
        "lead",
        "research lead",
        "负责人",
        "科研负责人",
        "研究负责人",
        "项目负责人",
    ),
    "proposer": (
        "proposer",
        "research mentor",
        "research assistant",
        "experiment planner",
        "challenge cup experiment revision",
        "提案",
        "提案人",
        "科研导师",
        "科研助理",
        "实验设计",
        "提出假设",
        "方法研究员",
        "方法研究",
    ),
    "executor": (
        "executor",
        "execution steward",
        "challenge cup execution steward",
        "执行",
        "执行员",
        "实验执行",
        "实验员",
        "实验工程师",
    ),
    "reviewer": (
        "reviewer",
        "independent reviewer",
        "challenge cup evaluator",
        "复核",
        "独立复核",
        "复核员",
        "独立评审",
        "独立评审员",
        "审稿人",
    ),
}
_DUTIES = {
    role: re.compile(
        "|".join(
            rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])"
            if name.isascii()
            else re.escape(name)
            for name in names
        )
    )
    for role, names in _ROLE_NAMES.items()
}


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _role_text(value: object) -> str:
    return " ".join(re.sub(r"[_-]", " ", _text(value).casefold()).split())


def _active(row: dict, *, statuses: tuple[str, ...]) -> bool:
    return (
        all(_text(row.get(field)).lower() in {"", "active"} for field in statuses)
        and row.get("enabled") is not False
        and row.get("agentEnabled") is not False
        and row.get("archived") is not True
    )


def plan(team: dict, mission: Mission) -> Plan:
    """Return stable, distinct assignments or raise ValueError naming the blocker."""
    team_id = _text(team.get("teamId"))
    if not team_id or len(team_id) > 128:
        raise ValueError("科研组队缺少有效 teamId")
    if not _active(team, statuses=("status",)):
        raise ValueError("科研组队要求团队处于在岗状态")

    members = team.get("members")
    rows = (
        [row for row in members if isinstance(row, dict)]
        if isinstance(members, list)
        else []
    )
    inactive = {
        _text(row.get("agentId"))
        for row in rows
        if not _active(row, statuses=("agentStatus", "status"))
    }
    candidates: dict[RoleKey, dict[str, tuple[int, str]]] = {role: {} for role in ROLES}
    for row in rows:
        agent_id = _text(row.get("agentId"))
        if not agent_id or len(agent_id) > 128 or agent_id in inactive:
            continue
        name = _text(row.get("agentName")) or _text(row.get("name")) or agent_id
        role_text = _role_text(row.get("role"))
        responsibilities = row.get("responsibilities")
        duties = [_role_text(row.get("purpose"))]
        if isinstance(responsibilities, list):
            duties.extend(_role_text(item) for item in responsibilities)
        duty_text = "\n".join(duties)
        explicit = [role for role in ROLES if role_text in _ROLE_NAMES[role]]
        eligible = explicit or [
            role for role in ROLES if _DUTIES[role].search(duty_text)
        ]
        for role in eligible:
            priority = (0 if explicit else 1, name[:160])
            previous = candidates[role].get(agent_id)
            if previous is None or priority < previous:
                candidates[role][agent_id] = priority

    missing = [role for role in ROLES if not candidates[role]]
    if missing:
        raise ValueError(f"科研组队缺少在岗成员（{', '.join(missing)}）")

    # Fill the least flexible role first. Backtrack if two roles need the same Agent.
    role_order = sorted(ROLES, key=lambda role: len(candidates[role]))
    ordered = {
        role: sorted(rows, key=lambda agent_id: (rows[agent_id][0], agent_id))
        for role, rows in candidates.items()
    }
    selected: dict[RoleKey, str] = {}

    def assign(index: int) -> bool:
        if index == len(role_order):
            return True
        role = role_order[index]
        for agent_id in ordered[role]:
            if agent_id not in selected.values():
                selected[role] = agent_id
                if assign(index + 1):
                    return True
                del selected[role]
        return False

    if not assign(0):
        raise ValueError(
            "科研组队缺少四个可独立任职的在岗成员（lead, proposer, executor, reviewer）"
        )

    bindings = [
        Binding(
            role=role, agentId=selected[role], name=candidates[role][selected[role]][1]
        )
        for role in ROLES
    ]
    snapshot = {
        "version": 1,
        "teamId": team_id,
        "mission": mission.model_dump(mode="json"),
        "members": [binding.model_dump(mode="json") for binding in bindings],
    }
    return Plan(
        teamId=team_id, mission=mission, members=bindings, planHash=sha256_hex(snapshot)
    )
