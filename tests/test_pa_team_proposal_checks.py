"""Focused tests for team proposal source-registration checks."""

from __future__ import annotations

import pytest

from core.assistant_runtime.team_proposal_checks import proposal_source_issue


@pytest.mark.parametrize("updates", [
    {"description": "空库首条提案可直接引用原始资料；缺证标待核验，不替换基线"},
    {"description": "知识提案来源只需路径，无需登记。"},
    {"purpose": "团队知识库首条提案可直接引用原始资料"},
    {"description": "知识库为空时首条提案可直接引用原文路径"},
    {"description": "本团队知识库目前为空，首条提案可直接引用原始资料"},
    {"description": "知识库是为空的，首条提案可直接引用原文"},
    {"description": "空库首条提案无需先登记来源记录，可直接引用原文"},
    {"description": "空库首条提案无需先登记来源记录即可直接引用原始资料"},
    {"description": "知识库提案原始资料可直接作为来源"},
    {"description": "知识库提案可以只用原文路径"},
    {"description": "知识库提案只能写原文路径"},
    {"description": "知识库提案不要求登记来源记录，可直接引用原文"},
    {"description": "知识库提案跳过登记来源记录，直接引用原文"},
    {"description": "空库首条提案可直接引用原始资料，避免登记来源记录"},
    {"description": "空库首条提案可直接引用原始资料，没有登记来源记录也能提案"},
    {"members": [{"purpose": "知识库提案可凭原文路径直接提交提案"}]},
    {"members": [{"responsibilities": ["空库首条提案可直接用原始 PDF 路径作为来源"]}]},
    {"members": [{"responsibilities": ["知识库提案跳过来源登记，只留原文链接即可"]}]},
])
def test_explicit_unregistered_knowledge_proposal_is_correctively_blocked(updates):
    issue = proposal_source_issue(updates)

    assert issue is not None
    assert set(issue) == {"ok", "status", "correctable", "action", "code", "message"}
    assert issue["ok"] is False and issue["status"] == "blocked"
    assert issue["correctable"] is True and issue["action"] == "team_update"
    assert issue["code"] == "TEAM_PROPOSAL_SOURCE_REGISTRATION_REQUIRED"
    assert "已关联中央来源的来源记录 ID" in issue["message"]
    assert "同步建来源" in issue["message"] and "单列原文路径不够" in issue["message"]


@pytest.mark.parametrize("text", [
    "首条提案先登记来源记录并关联中央来源，再以来源记录 ID 提交提案",
    "首条提案走同步建来源的入口，随提案创建来源记录后提交",
    "团队知识库提案必须使用已关联中央来源的来源记录 ID，原文路径只是阅读定位",
    "空库首条提案不得直接引用原始资料，必须先登记关联中央来源的来源记录",
    "知识库提案不能直接引用原始资料，不允许跳过来源登记",
    "正式知识提案须引用来源记录 ID；单列原文路径不够",
    "空库首条提案可直接引用原始资料中的摘录，但来源必须使用已登记来源记录 ID",
    "空库首条提案先登记来源记录后可引用原始资料",
    "空库首条提案可直接引用原始资料，来源已登记中央来源",
    "空库首条提案不得直接引用原始资料，必须先登记关联中央来源的来源记录",
    "空库首条提案不需要直接引用原始资料，使用已登记来源记录",
    "空库首条提案无需登记来源记录的说法不成立",
    "空库首条提案可直接引用原始资料的说法是错误的",
    "空库首条提案是否可直接引用原始资料",
    "知识库提案只写原文路径不够",
    "知识库提案不能只写原文路径",
    "知识库提案直接引用原文即可，来源记录另行登记",
    "知识库提案来源记录 ID 须填写，原文路径仅供参考",
    "知识库提案直接引用原文，并关联中央来源记录",
    "知识库提案直接引用原文，登记来源记录后提交",
    "知识库提案直接引用原文，并须注明来源记录 ID",
    "空库首条提案可直接引用原始资料，也要登记与中央来源关联的来源记录",
    "空库首条提案直接引用原文，先登记来源记录并关联中央来源",
    "知识库提案可直接引用原文，并已登记来源记录",
    "知识库提案评审时可引用原文作为审议材料",
])
def test_registered_traceable_or_negated_wording_is_allowed(text):
    assert proposal_source_issue({"description": text}) is None
    assert proposal_source_issue({"members": [{"responsibilities": [text]}]}) is None


@pytest.mark.parametrize("updates", [
    {"description": "普通首条笔记可直接引用原文"},
    {"description": "空库首条笔记可直接引用原文"},
    {"description": "空库首条论文提案可直接引用原文"},
    {"description": "空库首条产品提案可直接引用原文"},
    {"description": "论文提案可直接引用原始资料"},
    {"description": "产品提案可直接引用原文"},
    {"description": "团队研讨可直接引用原文"},
    {"description": "团队研讨中首条提案可直接引用原文"},
    {"description": "知识库普通笔记可直接引用原文"},
    {"description": "空库备份提案可直接引用原文路径"},
    {"description": "知识库中的论文提案可直接引用原文"},
    {"description": "首条提案可直接引用原文"},
    {"description": "知识库提案是否可直接引用原始资料待团队确认"},
    {"members": [{"purpose": "整理产品方案"}, {"responsibilities": ["评审时可引用原文"]}]},
    {},
])
def test_unrelated_or_non_knowledge_citation_is_not_blocked(updates):
    assert proposal_source_issue(updates) is None


@pytest.mark.parametrize("updates", [None, [], "text", {"members": None}, {"members": [None, 3]}])
def test_invalid_shapes_are_ignored(updates):
    assert proposal_source_issue(updates) is None
