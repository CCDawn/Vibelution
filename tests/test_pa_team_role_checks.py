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


def _assert_blocked(updates, codes, expected_code: str) -> dict:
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
    return issue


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


@pytest.mark.parametrize("codes,agent_id,purpose,responsibility", [
    (
        CODES,
        "member-21",
        "承担 Dawn 的记忆保留：按原文整理待入库结论为提案，提案经 A014 独立审批通过后由系统自动入库，"
        "核对回执与索引、不二次写入；维护可重查询的索引与版本，不做独立审批，不改写原文与基线。",
        "维护记忆条目的标签、版本与重查询索引",
    ),
    (
        {"custom-agent": "ROLE-42"},
        "custom-agent",
        "承担 Nimbus 的档案整理：按原文整理待入库结论为提案，提案经 Q-9 独立审批通过后由系统自动入库，"
        "核对回执与索引、不重复写入。",
        "更新知识条目的标签、版本与检索索引",
    ),
    (
        CODES,
        "member-21",
        "只负责整理待入库结论为提案，并核对回执与索引。",
        "负责直接维护知识条目的标签、版本与索引",
    ),
])
def test_restricted_member_cannot_be_assigned_direct_knowledge_metadata_duty(
    codes, agent_id, purpose, responsibility
) -> None:
    updates = {
        "members": [_member(agent_id, purpose, responsibilities=(responsibility,))],
    }

    issue = _assert_blocked(updates, codes, "TEAM_ROLE_KNOWLEDGE_METADATA_CONFLICT")
    assert "审批" in issue["message"]
    assert "不直接修改" in issue["message"]


@pytest.mark.parametrize("responsibility", [
    "不维护记忆条目的标签、版本与重查询索引",
    "不得直接修改知识条目的标签、版本与索引",
    "禁止更新知识条目的版本与索引",
    "仅核对知识条目的标签、版本与重查询索引",
    "只核验记忆条目的标签、版本与重查询索引",
    "通过提案维护记忆条目的标签、版本与重查询索引",
    "以提案方式更新知识条目的标签、版本与索引",
    "另提变更经审批后由系统更新知识条目的标签、版本与索引",
    "记忆条目的标签、版本与重查询索引由系统自动维护",
    "由其他成员负责维护知识条目的标签、版本与索引",
    "知识条目的标签、版本与重查询索引由知识管理员统一维护",
    "维护任务索引的版本",
    "维护任务的可重查询索引与版本",
    "更新知识库的缓存索引",
    "维护会话检索索引的版本",
])
def test_negated_verified_proposed_other_or_unrelated_metadata_work_is_allowed(
    responsibility: str,
) -> None:
    updates = {
        "members": [
            _member(
                "member-21",
                "只负责整理待入库结论为提案，核对回执与索引，不二次写入。",
                responsibilities=(responsibility,),
            )
        ],
    }

    assert team_role_issue(updates, CODES) is None


def test_restricted_member_purpose_alone_cannot_assign_direct_index_maintenance():
    updates = {"members": [_member(
        "member-21", "核对回执与索引、不二次写入；维护可重查询的索引与版本。"
    )]}
    _assert_blocked(updates, CODES, "TEAM_ROLE_KNOWLEDGE_METADATA_CONFLICT")
    assert team_role_issue(updates, CODES, members_changed=False) is None


def test_metadata_duty_of_another_member_is_not_attributed_to_restricted_member() -> None:
    updates = {
        "members": [
            _member(
                "member-21",
                "承担记忆保留提案整理：按原文整理待入库结论为提案，核对回执与索引、不二次写入。",
            ),
            _member(
                "member-20",
                responsibilities=("维护记忆条目的标签、版本与重查询索引",),
            ),
        ],
    }

    assert team_role_issue(updates, CODES) is None


def test_member_with_only_metadata_maintenance_duty_is_not_misclassified() -> None:
    updates = {
        "members": [
            _member(
                "member-21",
                responsibilities=("维护记忆条目的标签、版本与重查询索引",),
                role="知识管理员",
            )
        ],
    }

    assert team_role_issue(updates, CODES) is None


@pytest.mark.parametrize("purpose", [
    "负责知识维护，只读某份文件，不修改代码。",
    "只读指定的说明文件；不修改代码。",
    "负责整理待入库提案并核对回执，不改写原文与基线。",
])
def test_unrelated_restrictions_do_not_mark_member_as_proposal_or_verification_only(
    purpose: str,
) -> None:
    updates = {
        "members": [
            _member(
                "member-21",
                purpose,
                responsibilities=("维护记忆条目的标签、版本与重查询索引",),
            )
        ],
    }

    assert team_role_issue(updates, CODES) is None
