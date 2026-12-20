"""Focused checks for conservative team role contradiction guards."""

from __future__ import annotations

from copy import deepcopy

import pytest

from core.assistant_runtime.team_role_checks import team_role_issue


CODES = {"member-20": "A020", "member-19": "A019", "member-21": "A021"}


def _member(agent_id: str, purpose: str = "", responsibilities: tuple[str, ...] = (), role: str = ""):
    return {
        "agentId": agent_id,
        "role": role,
        "purpose": purpose,
        "responsibilities": list(responsibilities),
    }


def _assert_blocked(updates, codes, expected_code: str) -> None:
    before = deepcopy(updates)
    issue = team_role_issue(updates, codes)
    assert set(issue) == {"ok", "status", "correctable", "action", "code", "message"}
    assert issue["ok"] is False
    assert issue["status"] == "blocked"
    assert issue["correctable"] is True
    assert issue["action"] == "team_update"
    assert issue["code"] == expected_code
    assert 20 < len(issue["message"]) < 160
    assert updates == before


def test_team_assigns_research_judgment_but_member_excludes_it() -> None:
    updates = {
        "description": "科研判断（议题选择、假设取舍、实验设计、结论解释）归 A020/A019/A021",
        "members": [
            _member("member-20", "承担科研判断"),
            _member("member-19", "承担科研判断"),
            _member("member-21", "只做提案与入库，不做独立审批；科研判断归研究者"),
        ],
    }

    _assert_blocked(updates, CODES, "TEAM_ROLE_RESEARCH_JUDGMENT_CONFLICT")


def test_research_assignment_uses_supplied_codes_without_fixed_examples() -> None:
    codes = {"x-1": "ROLE-17", "x-2": "ROLE-29"}
    updates = {
        "purpose": "由 ROLE-17/ROLE-29 负责研究决策",
        "members": [
            _member("x-1", "处理常规事务"),
            _member("x-2", "不参与科研判断，只做提案与入库"),
        ],
    }

    _assert_blocked(updates, codes, "TEAM_ROLE_RESEARCH_JUDGMENT_CONFLICT")


@pytest.mark.parametrize("members,expected", [
    ([
        _member("member-20", "承担科研判断"),
        _member("member-19", "承担科研判断"),
        _member("member-21", "只做提案与入库；科研判断归研究者"),
    ], None),
    ([
        _member("member-20", "承担科研判断"),
        _member("member-19", "由 A019 负责科研判断"),
        _member("member-21", "承担科研判断"),
    ], None),
])
def test_research_roles_not_listed_or_explicitly_consistent_are_allowed(members, expected) -> None:
    updates = {"description": "科研判断归 A020/A019", "members": members}

    assert team_role_issue(updates, CODES) is expected


def test_member_target_matching_its_own_role_is_consistent() -> None:
    updates = {
        "description": "科研判断归 A021",
        "members": [_member("member-21", "科研判断归研究者", role="研究者")],
    }

    assert team_role_issue(updates, CODES) is None


@pytest.mark.parametrize("description", [
    "科研判断不归 A021，A021 只做提案与入库",
    "科研判断归研究者，A021 只做提案与入库",
])
def test_negated_or_non_code_team_assignment_is_not_misread(description: str) -> None:
    updates = {
        "description": description,
        "members": [_member("member-21", "科研判断归研究者")],
    }

    assert team_role_issue(updates, CODES) is None


@pytest.mark.parametrize("responsibility", [
    "把经 A014 审批通过的结论写入知识库",
    "将经 A014 审批通过的结论与证据入库",
    "将经 Q-7 评审通过的结论写入项目知识库",
    "不得独立审批，但负责把经 A014 审批通过的结论写入知识库",
])
def test_approved_content_manual_writeback_is_blocked(responsibility: str) -> None:
    updates = {"members": [_member("member-21", responsibilities=(responsibility,))]}

    _assert_blocked(updates, CODES, "TEAM_ROLE_APPROVED_KNOWLEDGE_WRITEBACK")


@pytest.mark.parametrize("responsibility", [
    "经 A014 审批通过的结论由系统自动入库，随后核对入库回执",
    "经 A014 审批通过的结论自动入库",
    "经 A014 审批通过的结论由系统负责入库",
    "经 A014 审批通过后入库",
    "只核验经 A014 审批通过的结论与证据入库结果",
    "提交提案并核对经 A014 审批通过的结论写入知识库的结果",
    "不得把经 A014 审批通过的结论写入知识库，只提交提案并核对入库回执",
    "经 A014 审批通过的结论无需写入知识库",
    "不由本成员把经 A014 审批通过的结论写入知识库",
    "将经 A014 审批通过的结论不是由我写入知识库",
    "未安排将经 A014 审批通过的结论写入知识库",
    "将未经 A014 审批通过的结论写入知识库",
    "将实验记录写入知识库",
    "将经采购审批通过的办公耗材入库",
    "审批通过后核对入库回执",
    "只做提案与入库，不做独立审批",
])
def test_automatic_verification_negated_or_unrelated_knowledge_work_is_allowed(
    responsibility: str,
) -> None:
    updates = {"members": [_member("member-21", responsibilities=(responsibility,))]}

    assert team_role_issue(updates, CODES) is None


@pytest.mark.parametrize("updates,codes", [
    (None, CODES),
    ({}, None),
    ({"description": "科研判断归 A021", "members": "invalid"}, CODES),
    ({"members": ["invalid"]}, CODES),
])
def test_malformed_or_partial_inputs_are_conservatively_ignored(updates, codes) -> None:
    assert team_role_issue(updates, codes) is None
