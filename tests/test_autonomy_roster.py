"""Verify U1 hash compatibility and U2 roster formation and rotation."""

import pytest

from core.research.autonomy.contracts import ROLES, Evidence, Mission, Observation
from core.web.services.team_workflow.autonomous import formation


@pytest.fixture
def team():
    return {
        "teamId": "roster-test",
        "members": [{"agentId": role, "role": role} for role in ROLES],
    }


@pytest.fixture
def mission():
    return Mission(goal="验证检索指标", domain="retrieval", mode="native", maxRounds=3)


@pytest.mark.parametrize(
    ("mode", "old_hash"),
    [
        ("local", "02bc7621a27e6efc796059da387382322a37915e1c2bcd0612ac81237fc72b13"),
        ("native", "a8a2fa9cfd86a3ddbb88153b0b66cb09076adefcb6ddc2942d58c26694368539"),
    ],
)
def test_single_round_keeps_original_plan_hash(team, mode, old_hash):
    team["members"].append({"agentId": "critic", "role": "critic"})
    mission = Mission(goal="验证检索指标", domain="retrieval", mode=mode)
    plan = formation.plan(team, mission)
    assert plan.version == 1
    assert plan.pool == []
    assert plan.planHash == old_hash


def test_pool_is_active_distinct_capped_and_order_independent(team, mission):
    team["members"].extend(
        {"agentId": f"z-{role}-{index}", "role": role}
        for role in ("proposer", "critic")
        for index in range(4)
    )
    team["members"].extend(
        [
            {"agentId": "aa-inactive", "role": "critic"},
            {"agentId": "aa-inactive", "agentStatus": "archived"},
            {"agentId": "ab-disabled", "role": "proposer", "enabled": False},
        ]
    )
    plan = formation.plan(team, mission)
    assert plan.version == 2
    assert [item.role for item in plan.members] == list(ROLES)
    assert [item.agentId for item in plan.pool] == [
        "z-proposer-0",
        "z-proposer-1",
        "z-proposer-2",
        "z-critic-0",
        "z-critic-1",
        "z-critic-2",
    ]
    assert len({item.agentId for item in plan.members + plan.pool}) == 10
    team["members"].reverse()
    assert formation.plan(team, mission) == plan
    next(row for row in team["members"] if row["agentId"] == "z-critic-0")["enabled"] = False
    assert formation.plan(team, mission).planHash != plan.planHash


def test_precise_duty_and_role_matching(team, mission):
    team["members"].extend(
        [
            {"agentId": "aa-coordinator", "purpose": "收集提案并跟踪执行和复核进度"},
            {"agentId": "ab-broad", "purpose": "负责实验设计文档归档"},
            {"agentId": "ac-formulate", "purpose": "负责提出假设与修订协议"},
            {"agentId": "spare", "responsibilities": ["提出假设"]},
            {"agentId": "z-planner", "role": "challenge_cup_experiment_planner"},
            {"agentId": "critic", "role": "research_critic"},
        ]
    )
    plan = formation.plan(team, mission)
    assert [item.agentId for item in plan.pool] == [
        "z-planner",
        "spare",
        "ac-formulate",
        "critic",
    ]


def test_pool_requires_separate_proposer_and_critic(team, mission):
    with pytest.raises(ValueError, match=r"第二提案人.*质疑者"):
        formation.plan(team, mission)
    team["members"].append(
        {"agentId": "shared", "responsibilities": ["提出假设", "反例审查"]}
    )
    with pytest.raises(ValueError, match="六个可独立任职"):
        formation.plan(team, mission)
    team["members"].append({"agentId": "z-proposer", "role": "proposer"})
    plan = formation.plan(team, mission)
    assert [(item.role, item.agentId) for item in plan.pool] == [
        ("proposer", "z-proposer"),
        ("critic", "shared"),
    ]


def test_round_assignments_use_history_and_explore(team, mission):
    team["members"].extend(
        {"agentId": agent_id, "role": role}
        for agent_id, role in (
            ("p1", "proposer"),
            ("p2", "proposer"),
            ("c0", "critic"),
            ("c1", "critic"),
        )
    )
    plan = formation.plan(team, mission)
    first = formation.assign_round(plan, [])
    assert first.number == 1
    assert [item.agentId for item in first.proposals] == ["p1", "p2"]
    assert all(not (item.candidate or item.reason or item.error) for item in first.proposals)
    assert first.critic.agentId == "c0"
    trial = Observation(
        candidate="tested",
        evidence=Evidence(
            source="fixture", scope="synthetic", digest="a" * 64, metrics=[]
        ),
    )
    first = first.model_copy(
        update={
            "proposals": [
                first.proposals[0].model_copy(update={"candidate": "untested"}),
                first.proposals[1].model_copy(update={"candidate": "tested"}),
            ],
            "trials": [trial],
        }
    )
    second = formation.assign_round(plan, [first])
    assert second == formation.assign_round(plan, [first])
    assert second.number == 2
    assert [item.agentId for item in second.proposals] == ["p2", "proposer"]
    assert second.critic.agentId == "c1"
    assert "较少出场" in second.reason
    second = second.model_copy(
        update={
            "proposals": [
                second.proposals[0].model_copy(update={"error": "timeout"}),
                second.proposals[1],
            ],
            "challenge": "反例已经检查",
        }
    )
    third = formation.assign_round(plan, [first, second])
    assert third.number == 3
    assert third.proposals[0].agentId == "p1"
    assert third.critic.agentId == "c1"
    with pytest.raises(ValueError, match="没有剩余"):
        formation.assign_round(plan, [first, second, third])
