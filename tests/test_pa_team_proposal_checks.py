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


@pytest.mark.parametrize("updates", [
    {"purpose": "A021 只提案（提案须引用已登记或随提案登记的中央来源记录 ID）"},
    {"members": [{"purpose": "按原文整理待入库结论为提案（引用中央来源记录 ID）"}]},
    {"members": [{"responsibilities": [
        "独立审批 A021 提案：仅依据可追溯引用与中央来源记录 ID 重查复现"
    ]}]},
    {"description": "正式知识提案引用 centralSourceId 提交"},
    {"description": "正式知识提案须填写中央来源记录 ID"},
    {"description": "知识提案把 centralSourceId 作为来源"},
    {"description": "知识提案引用本库来源记录 ID 与中央来源记录 ID"},
    {"description": "知识提案引用 sourceArtifactId 和 centralSourceId"},
    {"members": [{"responsibilities": ["审批知识提案时直接依据 centralSourceId 重查复现"]}]},
])
def test_misused_or_ambiguous_central_source_id_is_correctively_blocked(updates):
    issue = proposal_source_issue(updates)

    assert issue is not None
    assert set(issue) == {"ok", "status", "correctable", "action", "code", "message"}
    assert issue["ok"] is False and issue["status"] == "blocked"
    assert issue["correctable"] is True and issue["action"] == "team_update"
    assert issue["code"] == "TEAM_PROPOSAL_SOURCE_ID_AMBIGUOUS"
    assert "sourceArtifactId" in issue["message"]
    assert "centralSourceId" in issue["message"] and "关联" in issue["message"]


@pytest.mark.parametrize("text", [
    "原文先登记中央来源并取得 centralSourceId，正式知识提案再引用本库来源记录",
    "将原文登记为中央来源记录（centralSourceId），不直接用于知识提案",
    "用 centralSourceId 登记本库来源记录，再提交知识提案",
    "登记来源记录时填写 centralSourceId，知识提案引用 sourceArtifactId",
    "先完成中央来源登记，取得 centralSourceId，正式知识提案须引用 sourceArtifactId",
    "中央来源记录 ID 仅用于中央来源登记，不作为知识提案引用",
    "正式知识提案引用本库来源记录 ID（sourceArtifactId），该来源记录关联中央来源记录 ID（centralSourceId）",
    "正式知识提案须引用 sourceArtifactId（其关联 centralSourceId）",
    "正式知识提案引用 sourceArtifactId 与 centralSourceId 的对应关系",
    "正式知识提案引用来源记录，并注明其关联的中央来源记录 ID",
    "先按 centralSourceId 登记本库来源记录，正式知识提案再引用 sourceArtifactId",
    "正式知识提案引用 sourceArtifactId，其关联的 centralSourceId 一并注明",
    "正式知识提案不得引用中央来源记录 ID，只能引用本库来源记录 sourceArtifactId",
    "中央来源记录 ID 不能作为知识提案来源，提案引用 sourceArtifactId",
    "正式知识提案引用 sourceArtifactId，而非 centralSourceId",
    "正式知识提案不引用 centralSourceId，只引用 sourceArtifactId",
    "提案引用本库来源记录 ID，不是中央来源记录 ID",
    "产品提案引用 centralSourceId 作为竞品字段",
    "论文提案可直接引用原始资料，无需中央来源登记",
    "普通提案记录 centralSourceId 字段名用于接口说明，不是知识提案",
])
def test_central_registration_dual_ids_negation_and_non_knowledge_are_allowed(text):
    assert proposal_source_issue({"description": text}) is None
    assert proposal_source_issue({"members": [{"responsibilities": [text]}]}) is None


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
