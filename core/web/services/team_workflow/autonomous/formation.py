"""Bind an autonomous research plan to the team's eligible Agent identities."""

from __future__ import annotations

import re
from collections import Counter

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.contracts import (
    ROLES,
    Binding,
    Mission,
    Plan,
    Proposal,
    RoleKey,
    RoundView,
)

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
_V2_NAMES = {
    **_ROLE_NAMES,
    "proposer": (*_ROLE_NAMES["proposer"], "challenge cup experiment planner"),
    "critic": (
        "critic",
        "research critic",
        "质疑",
        "质疑者",
        "独立质疑",
        "反例审查",
        "反例评审",
        "反证审查",
    ),
}
_POOL_LIMIT = 3


def _duty_pattern(names: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(
        "|".join(
            rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])"
            if name.isascii()
            else re.escape(name)
            for name in names
        )
    )


_DUTIES = {role: _duty_pattern(names) for role, names in _ROLE_NAMES.items()}
# Short or generic duties are signals only when declared on their own.
_V2_DUTIES = {
    role: _duty_pattern(
        tuple(
            name
            for name in names
            if name not in {"提案", "实验设计", "执行", "复核", "质疑"}
        )
    )
    for role, names in _V2_NAMES.items()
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
    multi_round = mission.mode == "native" and mission.maxRounds > 1
    names = _V2_NAMES if multi_round else _ROLE_NAMES
    candidates: dict[RoleKey, dict[str, tuple[int, str]]] = {role: {} for role in names}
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
        explicit = [role for role in names if role_text in names[role]]
        if explicit:
            matches = [(role, 0) for role in explicit]
        elif multi_round:
            matches = []
            for role, aliases in names.items():
                if any(duty in aliases for duty in duties):
                    matches.append((role, 1))
                elif _V2_DUTIES[role].search(duty_text):
                    matches.append((role, 2))
        else:
            matches = [(role, 1) for role in ROLES if _DUTIES[role].search(duty_text)]
        for role, rank in matches:
            priority = (rank, name[:160])
            previous = candidates[role].get(agent_id)
            if previous is None or priority < previous:
                candidates[role][agent_id] = priority

    missing = [role for role in ROLES if not candidates[role]]
    if missing:
        raise ValueError(f"科研组队缺少在岗成员（{', '.join(missing)}）")
    if multi_round:
        missing_pool = [
            label
            for role, minimum, label in (
                ("proposer", 2, "第二提案人（proposer）"),
                ("critic", 1, "质疑者（critic）"),
            )
            if len(candidates[role]) < minimum
        ]
        if missing_pool:
            raise ValueError(f"多轮科研组队缺少在岗成员：{'、'.join(missing_pool)}")

    # Fill the least flexible role first. Backtrack if two roles need the same Agent.
    primary_slots = [(role, 0) for role in ROLES]
    required_slots = primary_slots + (
        [("proposer", 1), ("critic", 0)] if multi_round else []
    )
    role_order = sorted(required_slots, key=lambda slot: len(candidates[slot[0]]))
    ordered = {
        role: sorted(rows, key=lambda agent_id: (rows[agent_id][0], agent_id))
        for role, rows in candidates.items()
    }
    selected: dict[tuple[RoleKey, int], str] = {}
    used: set[str] = set()

    def assign(index: int) -> bool:
        if index == len(role_order):
            return True
        slot = role_order[index]
        for agent_id in ordered[slot[0]]:
            if agent_id not in used:
                selected[slot] = agent_id
                used.add(agent_id)
                if assign(index + 1):
                    return True
                del selected[slot]
                used.remove(agent_id)
        return False

    if not assign(0):
        if multi_round:
            raise ValueError(
                "多轮科研组队缺少六个可独立任职的在岗成员（原四人、第二提案人、质疑者）"
            )
        raise ValueError(
            "科研组队缺少四个可独立任职的在岗成员（lead, proposer, executor, reviewer）"
        )

    def binding(role: RoleKey, agent_id: str) -> Binding:
        return Binding(role=role, agentId=agent_id, name=candidates[role][agent_id][1])

    bindings = [binding(role, selected[role, 0]) for role in ROLES]
    version = 2 if multi_round else 1
    snapshot = {
        "version": version,
        "teamId": team_id,
        "mission": mission.model_dump(
            mode="json", exclude=None if multi_round else {"maxRounds"}
        ),
        "members": [binding.model_dump(mode="json") for binding in bindings],
    }
    pool: list[Binding] = []
    if multi_round:
        for role, first_slot, other_role in (
            ("proposer", 1, "critic"),
            ("critic", 0, "proposer"),
        ):
            remaining = [agent_id for agent_id in ordered[role] if agent_id not in used]
            # Reserve flexible spare Agents for the other role where possible.
            remaining.sort(key=lambda agent_id: agent_id in candidates[other_role])
            extra = remaining[: _POOL_LIMIT - 1]
            used.update(extra)
            included = {selected[role, first_slot], *extra}
            pool.extend(
                binding(role, agent_id)
                for agent_id in ordered[role]
                if agent_id in included
            )
        snapshot["pool"] = [item.model_dump(mode="json") for item in pool]
    return Plan(
        version=version,
        teamId=team_id,
        mission=mission,
        members=bindings,
        pool=pool,
        planHash=sha256_hex(snapshot),
    )


def assign_round(plan: Plan, previous: list[RoundView], *, pins=None) -> RoundView:
    """Lock the next round's identities using only the plan and projected history."""
    if plan.version != 2 or len(previous) >= plan.mission.maxRounds:
        raise ValueError("计划没有剩余的多轮组队名额")

    proposers = [item for item in plan.members + plan.pool if item.role == "proposer"]
    critics = [item for item in plan.pool if item.role == "critic"]
    proposer_turns: Counter[str] = Counter()
    failures: Counter[str] = Counter()
    contributions: Counter[str] = Counter()
    tested: Counter[str] = Counter()
    critic_turns: Counter[str] = Counter()
    challenges: Counter[str] = Counter()
    for past in previous:
        observed = {trial.candidate for trial in past.trials}
        for proposal in past.proposals:
            proposer_turns[proposal.agentId] += 1
            if proposal.error:
                failures[proposal.agentId] += 1
            elif proposal.candidate:
                contributions[proposal.agentId] += 1
                tested[proposal.agentId] += proposal.candidate in observed
        critic_turns[past.critic.agentId] += 1
        challenges[past.critic.agentId] += bool(past.challenge)

    primary = min(
        proposers,
        key=lambda item: (
            failures[item.agentId],
            -tested[item.agentId],
            -contributions[item.agentId],
        ),
    )
    alternate = min(
        (item for item in proposers if item.agentId != primary.agentId),
        key=lambda item: (
            proposer_turns[item.agentId],
            failures[item.agentId],
            -tested[item.agentId],
        ),
    )
    models = pins or {}
    authors = {models.get(m.agentId + "-model") for m in (primary, alternate)}
    critic = min(
        critics,
        key=lambda item: (
            not models.get(item.agentId + "-model")
            or models[item.agentId + "-model"] in authors,
            critic_turns[item.agentId] > 0,
            critic_turns[item.agentId] - challenges[item.agentId],
            critic_turns[item.agentId],
        ),
    )
    return RoundView(
        number=len(previous) + 1,
        proposals=[
            Proposal(agentId=item.agentId, name=item.name)
            for item in (primary, alternate)
        ],
        critic=critic,
        reason=(
            f"{primary.name} 按提案失败、实测和有效提案记录排序；"
            f"{alternate.name} 按较少出场优先补位；"
            f"{critic.name} 按未出场、已提交质疑和出场记录轮换。"
        ),
    )
