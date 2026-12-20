"""Regression checks for personal-assistant team_update pre-write guards."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core.assistant_runtime import action_tiers, actions
from core.assistant_runtime.team_update_checks import (
    check_team_update_write,
    required_reread_paths,
)
from core.chat import turn_journal as journal
from core.infrastructure import native_runtime


PROJECT_ID = "project-a"
TEAM_ID = "team-a"
SESSION_ID = "session-a"
TURN_ID = "turn-a"


class _FakeManagement:
    def __init__(self, root):
        self._root = root
        self._root.mkdir(parents=True, exist_ok=True)
        self.calls = []

    def _key(self, project_id, action, request_id):
        return f"{project_id}-{action}-{request_id}"

    async def invoke(self, project_id, *, action, request_id, parameters):
        self.calls.append({
            "projectId": project_id,
            "action": action,
            "requestId": request_id,
            "parameters": parameters,
        })
        return {"action": action, "resourceId": parameters.get("team_id"),
                "fingerprint": "b" * 64, "verified": True}


class _FakeService:
    def __init__(self, root):
        self.management = _FakeManagement(root)

    def project_ids(self):
        return (PROJECT_ID,)


@pytest.fixture
def journal_env(tmp_path, monkeypatch):
    root = tmp_path / "assistant-root"
    root.mkdir()
    monkeypatch.setattr(action_tiers, "operator_tier_enabled", lambda: True)
    monkeypatch.setattr(journal, "turn_journal_workspace_root", lambda project_root: root / "workspace")
    monkeypatch.setattr(native_runtime, "assistant_native_root", lambda: root)
    runtime = {"agentId": "assistant", "sessionId": SESSION_ID, "turnId": TURN_ID}

    def append_person_message(content, *, turn_id=TURN_ID):
        journal.append_turn_events(root, SESSION_ID, turn_id, [
            {
                "event_type": journal.EVENT_TURN_STARTED,
                "status": "running",
                "source": "submit_session_message",
                "correlation_id": f"submit-{turn_id}",
                "source_kind": "operator",
                "visible_in_model": False,
                "payload": {"agentId": "assistant", "source": "raw"},
            },
            {
                "event_type": journal.EVENT_USER_MESSAGE,
                "source": "submit_session_message",
                "provider_role": "user",
                "correlation_id": f"submit-{turn_id}",
                "source_kind": "operator",
                "payload": {
                    "content": content,
                    "source": "raw",
                    "metadata": {"clientSubmissionId": f"submit-{turn_id}", "turnId": turn_id},
                },
            },
        ])

    def append_read_receipt(file_path, *, turn_id=TURN_ID, semantic_status="succeeded", result="",
                            tool_name="read_file_tool"):
        journal.append_turn_event(
            root,
            SESSION_ID,
            turn_id,
            journal.EVENT_TOOL_RESULT,
            status="completed",
            payload={"toolCall": {
                "name": tool_name, "result": result,
                "arguments": {"file_path": str(file_path)},
                "semanticStatus": semantic_status,
            }},
            source="session_ui_capture",
            tool_call_id="call-1",
            correlation_id="call-1",
        )

    yield SimpleNamespace(root=root, runtime=runtime, append_person_message=append_person_message,
                          append_read_receipt=append_read_receipt)


def _member(agent_id="agent-1", member_id="member-1", *, role="reviewer", purpose="", responsibilities=()):
    return {
        "memberId": member_id,
        "agentId": agent_id,
        "role": role,
        "purpose": purpose,
        "responsibilities": list(responsibilities),
    }


def _update_args(**overrides):
    args = {
        "project_id": PROJECT_ID,
        "request_id": "req-1",
        "team_id": TEAM_ID,
        "expected_team_fingerprint": "a" * 64,
        "updates": {"name": "Renamed Team"},
    }
    args.update(overrides)
    return args


def _run(service, action, parameters, *, runtime=None, governed=True):
    async def run():
        actions.bind_actions(service, asyncio.get_running_loop())
        try:
            return await asyncio.to_thread(
                actions.execute_action, action, parameters, runtime=runtime, governed=governed,
            )
        finally:
            actions.unbind_actions(service)

    return asyncio.run(run())


def test_required_reread_paths_need_explicit_positive_instruction_and_local_file():
    assert required_reread_paths("请先重读 C:\\work\\evidence\\notes.md 再更新团队") == [
        "C:\\work\\evidence\\notes.md"
    ]
    assert required_reread_paths("重新读取 `core/foo.py` 后修改职责") == ["core/foo.py"]
    assert required_reread_paths('请重新读取 "C:\\work\\my notes\\plan.md" 后继续') == [
        "C:\\work\\my notes\\plan.md"
    ]
    assert required_reread_paths("不要重读 C:\\work\\old.md，直接更新团队") == []
    assert required_reread_paths("请更新团队名称，不要读取旧摘要") == []
    assert required_reread_paths("重读 notes.md 后给出通过/退回意见") == ["notes.md"]
    assert required_reread_paths("重读 https://example.com/a.md 后继续") == []


def test_approval_can_coexist_with_exclusion_from_research_decisions():
    from core.assistant_runtime.team_update_checks import _member_duties_conflict
    assert not _member_duties_conflict("独立审批甲的提案，给出通过或退回", ["不参与科研决策"])
    assert required_reread_paths("先重读 a.md，再输出到 b.md") == ["a.md"]


def test_complete_markdown_receipt_guards_counts_before_dispatch(journal_env, tmp_path):
    from tests.test_pa_team_source_counts import _read_receipt
    service = _FakeService(tmp_path / "management")
    journal_env.append_person_message("请先重读 C:/sample/plan.md 再配置团队")
    journal_env.append_read_receipt("C:/sample/plan.md", result=_read_receipt(
        "C:/sample/plan.md", "# 方案\n\n第一段\n同一段\n\n第二段\n"))
    def submit(claim):
        args = _update_args(updates={"description": f"依据 C:/sample/plan.md（{claim}）"})
        return _run(service, "team_update", args, runtime=journal_env.runtime)

    assert submit("7 行，4 段正文")["code"] == "TEAM_UPDATE_SOURCE_COUNT_MISMATCH"
    assert not service.management.calls
    assert submit("6 行，2 段正文")["verified"]


def test_manual_writeback_is_rejected_before_dispatch(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    args = _update_args(updates={"members": [_member(
        responsibilities=["把经独立审批通过的结论写入知识库"])]})
    outcome = _run(service, "team_update", args, runtime=journal_env.runtime)
    assert outcome["code"] == "TEAM_ROLE_APPROVED_KNOWLEDGE_WRITEBACK"
    assert not service.management.calls


def test_first_knowledge_proposal_requires_a_registered_source_before_dispatch(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    args = _update_args(updates={"members": [_member(
        responsibilities=["空库首条提案可直接引用原始资料；缺证标待核验，不替换基线"])]})
    outcome = _run(service, "team_update", args, runtime=journal_env.runtime)
    assert outcome["code"] == "TEAM_PROPOSAL_SOURCE_REGISTRATION_REQUIRED"
    assert outcome["correctable"] and "来源记录" in outcome["message"]
    assert not service.management.calls

    fixed = _update_args(request_id="corrected", updates={"members": [_member(
        responsibilities=["首条提案先登记来源记录并关联中央来源，再以来源记录 ID 提案"])]})
    assert _run(service, "team_update", fixed, runtime=journal_env.runtime)["action"] == "team_update"
    assert len(service.management.calls) == 1


@pytest.mark.parametrize(("code", "hint"), [
    ("TEAM_ROLE_KNOWLEDGE_METADATA_CONFLICT", "核对标签"),
    ("TEAM_PROPOSAL_SOURCE_REGISTRATION_REQUIRED", "来源记录 ID"),
])
def test_native_team_rejection_has_a_specific_retry_hint(journal_env, tmp_path, code, hint):
    from core.assistant_runtime.dispatch import DispatchError

    async def rejected(*args, **kwargs):
        raise DispatchError("blocked", code=code)

    service = _FakeService(tmp_path / "management")
    service.management.invoke = rejected
    result = _run(service, "team_update", _update_args(), runtime=journal_env.runtime)
    assert result["correctable"] and result["code"] == code
    assert hint in result["message"] and "新请求编号" in result["message"]


def test_unrelated_team_update_without_reread_instruction_passes(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    journal_env.append_person_message("请把团队名称改成 Renamed Team")

    result = _run(service, "team_update", _update_args(), runtime=journal_env.runtime)

    assert result["action"] == "team_update"
    assert len(service.management.calls) == 1


def test_new_team_update_requires_current_turn_successful_read_receipt(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    target = journal_env.root / "evidence" / "notes.md"
    journal_env.append_person_message(f"请先重读 {target} 后再把团队名称改成 Renamed Team")

    blocked = _run(service, "team_update", _update_args(), runtime=journal_env.runtime)

    assert blocked["ok"] is False
    assert blocked["status"] == "blocked"
    assert blocked["code"] == "TEAM_UPDATE_REREAD_RECEIPT_REQUIRED"
    assert "read_file_tool" in blocked["message"]
    assert blocked["missingReadPaths"] == [str(target)]
    assert service.management.calls == []

    journal_env.append_read_receipt(target, semantic_status="failed")
    journal_env.append_read_receipt(journal_env.root / "other.md")
    still_blocked = _run(service, "team_update", _update_args(), runtime=journal_env.runtime)
    assert still_blocked["code"] == "TEAM_UPDATE_REREAD_RECEIPT_REQUIRED"
    assert service.management.calls == []

    journal_env.append_read_receipt(target)
    result = _run(service, "team_update", _update_args(), runtime=journal_env.runtime)
    assert result["action"] == "team_update"
    assert len(service.management.calls) == 1


def test_old_turn_receipt_does_not_replace_current_turn_reread(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    target = journal_env.root / "evidence" / "old-notes.md"
    journal_env.append_person_message("旧轮次说明", turn_id="turn-old")
    journal_env.append_read_receipt(target, turn_id="turn-old")
    journal_env.append_person_message(f"请重读 {target} 后再更新团队")

    blocked = _run(service, "team_update", _update_args(), runtime=journal_env.runtime)

    assert blocked["code"] == "TEAM_UPDATE_REREAD_RECEIPT_REQUIRED"
    assert service.management.calls == []


def test_relative_reread_path_matches_current_turn_absolute_read_receipt(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    journal_env.append_person_message("请重新读取 core/notes.md 后更新团队")
    journal_env.append_read_receipt(tmp_path / "repo" / "core" / "notes.md")

    result = _run(service, "team_update", _update_args(), runtime=journal_env.runtime)

    assert result["action"] == "team_update"
    assert len(service.management.calls) == 1


def test_existing_request_id_replay_is_not_blocked_by_new_write_checks(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    request_id = "req-replay"
    (service.management._root / f"{PROJECT_ID}-team_update-{request_id}.json").write_text("{}", encoding="utf-8")
    journal_env.append_person_message(f"请重读 {journal_env.root / 'missing.md'} 后再更新团队")
    args = _update_args(request_id=request_id, updates={"members": [
        _member(purpose="独立审批 张三提案：给出通过或退回",
                responsibilities=["不参与写入与决策，只做独立核验与退回"]),
    ]})

    result = _run(service, "team_update", args, runtime=journal_env.runtime)

    assert result["action"] == "team_update"
    assert len(service.management.calls) == 1


@pytest.mark.parametrize("purpose,responsibilities", [
    ("独立审批 张三提案：给出通过或退回", ["只做独立核验与退回"]),
    ("独立审批 张三提案：给出通过或退回", ["不参与写入与决策，只做独立核验与退回"]),
    ("独立审批 科研提案：给出通过或退回", ["不参与科研决策，只做独立核验与退回"]),
])
def test_contradictory_member_duties_are_correctively_blocked(journal_env, tmp_path, purpose, responsibilities):
    service = _FakeService(tmp_path / "management")
    args = _update_args(updates={"members": [_member(purpose=purpose, responsibilities=responsibilities)]})

    blocked = check_team_update_write(service, args, runtime=None)

    assert blocked["ok"] is False
    assert blocked["code"] == "TEAM_UPDATE_MEMBER_DUTY_CONFLICT"
    assert blocked["correctable"] is True
    assert "独立审批" in blocked["message"] and "不参与写入与决策" in blocked["message"]
    assert "科研决策" in blocked["nextStep"] and "入库审批" in blocked["nextStep"]
    assert service.management.calls == []


def test_research_decision_and_intake_approval_domains_are_distinguished(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    journal_env.append_person_message("请更新成员分工")
    args = _update_args(updates={"members": [
        _member(purpose="独立审批 入库提案：给出通过或退回",
                responsibilities=["不参与科研决策，只做独立核验与退回"]),
    ]})

    result = _run(service, "team_update", args, runtime=journal_env.runtime)

    assert result["action"] == "team_update"
    assert len(service.management.calls) == 1

    separated = _update_args(updates={"members": [
        _member(agent_id="agent-1", member_id="member-1",
                purpose="独立审批 张三提案：给出通过或退回"),
        _member(agent_id="agent-2", member_id="member-2", role="observer",
                purpose="核验记录", responsibilities=["不参与写入与决策，只做独立核验与退回"]),
    ]})
    allowed = _run(service, "team_update", separated, runtime=journal_env.runtime)
    assert allowed["action"] == "team_update"
    assert len(service.management.calls) == 2


def test_team_update_without_governed_approval_still_returns_approval_required(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    result = _run(service, "team_update", _update_args(), runtime=journal_env.runtime, governed=False)

    assert result == {"ok": False, "status": "approval_required", "action": "team_update",
                      "tool": "personal_assistant_manage_tool"}
    assert service.management.calls == []


def test_action_guidance_and_room_list_team_id_schema_feedback(journal_env, tmp_path):
    service = _FakeService(tmp_path / "management")
    asset_help = _run(service, "describe", {"action": "team_asset_get"})["description"]
    room_help = _run(service, "describe", {"action": "room_list"})["description"]

    assert "先读原文" in asset_help
    assert "不混算标题/尾空行" in asset_help
    assert "不支持 team_id 字段" in room_help
    assert "roomId" in room_help

    with pytest.raises(ValueError) as failed:
        _run(service, "room_list", {"project_id": PROJECT_ID, "team_id": TEAM_ID})
    message = str(failed.value)
    assert message.startswith("Action parameters do not match describe schema；字段 team_id: ")
    assert "不支持 team_id 字段" in message
    assert "严格 schema" in message
    assert "roomId" in message
