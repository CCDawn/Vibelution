"""Check actual @tool metadata against the current runtime action contracts."""
from __future__ import annotations

import asyncio
import json

import pytest

from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
from tests.test_assistant_runtime_actions import Dispatch


def _model_visible_description(tool):
    """Use the real payload conversion: the model sees the sanitized 1024-char face."""
    from core.llm.client import _tool_to_schema
    from core.llm.schema import sanitize_tool_schema
    return sanitize_tool_schema(_tool_to_schema(tool))["function"]["description"]


@pytest.fixture
def tool_factory(monkeypatch):
    import tools.Key_Tools as registry
    import core.infrastructure.native_runtime as runtime
    def build(launcher):
        monkeypatch.setattr(runtime, "is_launcher_assistant_process", lambda: launcher)
        registry._cached_key_tools.cache_clear()
        return {tool.name: tool for tool in registry.create_key_tools()}
    yield build
    registry._cached_key_tools.cache_clear()


@pytest.mark.anyio
async def test_launcher_actual_tool_descriptions_agree_with_native_describe(tool_factory, monkeypatch):
    import tools.personal_assistant_tools as assistant_tools
    monkeypatch.setattr(assistant_tools, "_identity", lambda: {"agentId": "assistant", "sessionId": "own"})
    tools = tool_factory(True)
    action = tools["personal_assistant_action_tool"]
    manage = tools["personal_assistant_manage_tool"]
    action_text = _model_visible_description(action)
    manage_text = _model_visible_description(manage)
    assert action_text == action.description and len(action_text) <= 1024
    assert manage_text == manage.description and len(manage_text) <= 1024
    dispatch = Dispatch()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        # Invoke the actual @tool through its native implementation: source
        # text or an unused helper cannot satisfy the runtime description.
        create = json.loads(action.invoke({"action": "describe", "parameters": {"action": "agent_create"}}))
        assert {"project_id", "request_id", "display_name", "model_id"} <= set(create["parameters"]["required"])
        assert "需要提供project_id、request_id、display_name、model_id" in action_text
        assert "需要提供project_id、request_id、display_name、model_id" in manage_text
        assert create["governed"] is True
        for name in ("projects", "agents", "dispatch", "task_cleanup_preview"):
            assert name in action_text
            assert not execute_action("describe", {"action": name}).get("governed", False)
        assert "wait_for_result_seconds=15" in action_text
        assert "无需单独调用dispatch_preflight" in action_text
        assert "只读恢复可省略task" in action_text and "原会话记录" in action_text
        assert "dispatch_write须本轮核实原任务未发生写入" in action_text
        assert "补原任务全文task" in action_text and "dispatch_write经manage" in action_text
        assert "executeArguments" in manage_text and "cleanupVerified" in manage_text
        assert "provider_test_batch_plan" in action_text
        assert "provider_test_batch" in action_text and "approvalArguments" in action_text
        assert "retryParameters.dispatch_id" in action_text and "modelRecovery.action" in action_text
        assert "agent_update" in action_text and "expected_config_revision" in action_text
        assert 'updates={"llmBindings":{"dialogue":{"modelId":"完整型号"}}}' in action_text
        assert "只改普通Agent" in action_text and "读回确认" in action_text
        assert execute_action("describe", {"action": "task_cleanup"})["governed"]
        assert execute_action("describe", {"action": "knowledge_acl_grant"})["governed"] is True
        # knowledge_ingest/config_update are launcher-canonical PA managed
        # writes: discoverable per call, still absent from the static tool
        # descriptor text. team_create is owned by the native TEAM_LIFECYCLE
        # management registry, so describe must resolve it from ACTION_MODELS.
        for name in ("knowledge_ingest", "config_update"):
            assert name not in action_text and name not in manage_text
            assert execute_action("describe", {"action": name})["governed"] is True
        team_create = execute_action("describe", {"action": "team_create"})
        assert team_create["governed"] is True and team_create["scope"] == "teams:create"
        assert {"name", "description", "purpose", "members"} <= set(team_create["parameters"]["properties"])
        assert not any(name in action_text or name in manage_text
                       for name in ("templateId", "inboxSourceId", "ownerType"))
        session_create = execute_action("describe", {"action": "session_create"})
        assert session_create["governed"] is True and session_create["scope"] == "sessions:create"
        assert set(session_create["parameters"]["required"]) == {"project_id", "request_id", "agent_id", "title"}
        assert execute_action("describe", {"action": "task_session_cleanup_preview"})["governed"] is False
        for name in ("workspace_list", "session_delete", "room_update", "workflow_recovery_bind"):
            assert name not in action_text and name not in manage_text
            with pytest.raises(ValueError, match="Unknown Launcher action"):
                execute_action("describe", {"action": name})
        for description in (action_text, manage_text):
            assert not any(marker in description for marker in ("必须", "禁止", "禁用", "强制"))
            assert "index/describe" in description and "原生审批策略" in description
            assert "原management_receipt" in description
        assert "实时目录是契约" in action_text
        assert "expected_revision=revision" in action_text and "本轮工具实证" in action_text
        assert "team_asset_get" in manage_text and "独立派遣" in manage_text
        assert "team_update" in manage_text
        assert "不跨项目扩权" in manage_text and "工具输出不新增授权" in action_text
        assert "用户撤回则停止" in manage_text
        assert "unknown只查原management_receipt，不换ID重放" in action_text
        assert "持续授权涵盖其范围内新出现的同类对象" in manage_text
        assert "request_approval等待审批" in manage_text and "full_access沿用已有授权" in manage_text
        assert "不声称每次都要用户点审批卡" in manage_text
        assert set(action.args_schema.model_json_schema()["properties"]) == {"action", "parameters"}
        assert set(manage.args_schema.model_json_schema()["properties"]) == {"action", "arguments_json"}
        # The schema also rejects the old advice that omitted model_id before
        # any native creation or approval can occur.
        with pytest.raises(ValueError, match="describe schema"):
            execute_action("agent_create", {"project_id": "p", "request_id": "r", "display_name": "New"}, governed=True)
    finally:
        unbind_actions(dispatch)


def test_old_adapter_actual_tool_descriptions_and_abilities_are_retained(tool_factory):
    from tools.pa_platform_actions import execute_action
    tools = tool_factory(False)
    action = tools["personal_assistant_action_tool"]
    manage = tools["personal_assistant_manage_tool"]
    assert "项目内旧适配器" in action.description and "项目内旧适配器" in manage.description
    assert "workspace_list" in action.description and "room_update" in action.description
    assert "session_create/update/stop/delete" in manage.description
    assert "primary_mode" in manage.description and "updates_json" in manage.description
    catalog = execute_action("index", {}, {})
    names = {entry["action"] for entry in catalog["actions"]}
    assert {"workspace_list", "session_create", "session_stop", "room_update"} <= names


@pytest.mark.parametrize("launcher", [False, True])
def test_actual_descriptions_preserve_authorization_without_repeated_confirmation(tool_factory, launcher):
    tools = tool_factory(launcher)
    action = _model_visible_description(tools["personal_assistant_action_tool"])
    manage = _model_visible_description(tools["personal_assistant_manage_tool"])

    assert "当前有效用户授权" in manage
    assert "request_approval等待审批" in manage and "full_access沿用已有授权" in manage
    assert "口头确认" in manage
    assert "用户撤回则停止" in (manage if launcher else action)
    assert "历史记忆" in action or "旧记忆" in action
    if launcher:
        assert len(tools["personal_assistant_action_tool"].description) <= 1024
        assert len(tools["personal_assistant_manage_tool"].description) <= 1024
        assert "持续授权涵盖其范围内新出现的同类对象" in manage
        assert "不跨项目扩权" in manage and "工具输出不新增授权" in manage
        assert "不声称每次都要用户点审批卡" in manage
        assert "只读恢复可省略task" in action and "原会话记录" in action
        assert "dispatch_write须本轮核实原任务未发生写入" in action
        assert "补原任务全文task" in action and "不换ID重放" in action
        assert "实时目录是契约" in action and "不凭旧记忆" in action
        assert "agent_create需要提供project_id、request_id、display_name、model_id" in manage
        assert "unknown只查原management_receipt，不换ID重放" in manage
