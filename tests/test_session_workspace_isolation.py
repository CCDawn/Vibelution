from __future__ import annotations

import json
from pathlib import Path

import pytest

from config.settings import AppConfig
from core.infrastructure.mental_model import (
    active_mental_workspace,
    get_mental_model,
    reset_mental_model,
    update_self_model_tool,
)
from core.prompt_manager.core_prompt_sources import (
    PERSONAL_ASSISTANT_AGENTS_RELATIVE_PATH,
    load_core_prompt_bundle,
)
from core.orchestration.task_planner import task_storage_override
from core.ui.chat_state import CHAT_STATE_VERSION, load_chat_state, save_chat_state
from core.web.services import agent_directory_service, chat_room_service, conversation_service, prompt_template_service, session_service
from tools.memory_tools import memory_storage_override
from tools.shell_tools import create_file, workspace_root_override
from tools.memory_tools import task_create_tool


@pytest.fixture(autouse=True)
def _seed_dialogue_context_windows(monkeypatch):
    """Give the base config's dialogue models an explicit context window.

    The submit path refuses silent numeric fallbacks: a turn whose resolved
    dialogue model has no ``context_window`` (the stock config's primary model
    ships without one) fails SessionValidationError before the turn runs. Tests
    here exercise workspace injection / prompt snapshots, not window policy, so
    seed a window for the primary model (bare and provider-prefixed ids) in a
    private config copy. Tests that build their own ``base_config`` start from
    this patched ``get_config`` and keep the seeding.
    """

    original_get_config = session_service.get_config

    def _patched_get_config():
        config = original_get_config().model_copy(deep=True)
        profile = config.llm.profiles["primary"]
        provider_id = str(profile.provider_id or "").strip()
        model = str(profile.model or "").strip()
        for model_id in (f"{provider_id}/{model}", model):
            if not model_id:
                continue
            entry = config.llm.model_library.get(model_id)
            if isinstance(entry, dict):
                if not entry.get("context_window"):
                    entry["context_window"] = 200000
            else:
                config.llm.model_library[model_id] = {
                    "provider_id": provider_id,
                    "model": model,
                    "context_window": 200000,
                    "contract": "basic_chat",
                }
        return config

    monkeypatch.setattr(session_service, "get_config", _patched_get_config)


def _seed_session(project_root: Path, session_id: str = "session-live") -> None:
    core_prompt_root = project_root / "core" / "core_prompt"
    core_prompt_root.mkdir(parents=True, exist_ok=True)
    (core_prompt_root / "COMMON.md").write_text("# Test COMMON\n\nTEST_COMMON_CORE", encoding="utf-8")
    (core_prompt_root / "SOUL.md").write_text("# Test SOUL\n\nTEST_SOUL_CORE", encoding="utf-8")
    (core_prompt_root / "AGENTS.personal_assistant.md").write_text(
        "# Test compact AGENTS\n\nTEST_PERSONAL_ASSISTANT_AGENTS_CORE",
        encoding="utf-8",
    )
    (project_root / "AGENTS.md").write_text("# Test AGENTS\n\nTEST_AGENTS_CORE", encoding="utf-8")
    save_chat_state(
        project_root,
        {
            "version": CHAT_STATE_VERSION,
            "active_conversation_id": session_id,
            "updated_at": "2026-05-21T12:00:00",
            "conversations": [
                {
                    "conversation_id": session_id,
                    "title": "Agent 会话",
                    "updated_at": "2026-05-21T12:00:00",
                    "last_turn_status": "ready",
                    "messages": [],
                    "active_task": None,
                }
            ],
        },
    )


def _allow_session_model_choice(monkeypatch, model_id: str) -> None:
    monkeypatch.setattr(
        session_service,
        "_session_llm_model_choices",
        lambda: [
            {
                "modelId": model_id,
                "modelRef": model_id,
                "reasoningEffortValues": [],
                "reasoningEffortOptions": [],
                "defaultReasoningEffort": "",
            }
        ],
    )


def test_session_workspace_path_is_safe_and_created(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    workspace = session_service._ensure_session_workspace("abc/../../x")

    assert workspace.parent == tmp_path / "workspace" / "sessions"
    assert workspace.name.startswith("abc-..-..-x-")
    assert (workspace / "artifacts").is_dir()
    assert (workspace / "tmp").is_dir()
    assert (workspace / "mental_model").is_dir()
    assert (workspace / "notes").is_dir()
    assert (workspace / "logs").is_dir()
    assert (workspace / "memory").is_dir()


def test_existing_session_detail_backfills_workspace_metadata(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    detail = session_service.get_session_detail("session-live")

    assert detail is not None
    assert detail["workspacePath"] == "workspace/sessions/session-live"
    assert (tmp_path / "workspace" / "sessions" / "session-live").is_dir()
    state = load_chat_state(tmp_path)
    assert state["conversations"][0]["workspace_path"] == "workspace/sessions/session-live"


def test_run_session_turn_injects_session_workspace(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="Workspace Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
    )
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    save_chat_state(tmp_path, state)
    captured = {}

    class WorkspaceAwareAgent:
        def __init__(self, workspace_path=None):
            captured["workspace_path"] = str(workspace_path or "")

        def seed_chat_history(self, messages):
            self.messages = list(messages)

        def run_single_turn(self, initial_prompt=None):
            create_file("artifacts/result.txt", "session artifact")
            task_create_tool([{"description": "session task"}], goal="session goal")
            update_self_model_tool('{"strengths": ["session scoped"]}')
            return {
                "status": "completed",
                "summary": "done",
                "raw_output": "done",
                "tool_call_count": 0,
                "tool_trace": [],
            }

    monkeypatch.setattr(session_service, "create_chat_agent", WorkspaceAwareAgent)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: session_service._run_session_turn(context))

    payload = session_service.submit_session_message("session-live", "do it", mental_model_enabled=False)

    agent_id = payload["agentId"]
    session_workspace = tmp_path / "workspace" / "sessions" / "session-live"
    agent_workspace = tmp_path / "workspace" / "agents" / agent_id
    assert Path(captured["workspace_path"]) == agent_workspace.resolve()
    assert payload["workspacePath"] == "workspace/sessions/session-live"
    assert (agent_workspace / "artifacts" / "result.txt").read_text(encoding="utf-8") == "session artifact"
    assert not (tmp_path / "workspace" / "artifacts" / "result.txt").exists()
    task_payload = json.loads((agent_workspace / "memory" / "tasks.json").read_text(encoding="utf-8"))
    assert task_payload["goal"] == "session goal"
    self_model = json.loads((agent_workspace / "mental_model" / "self_model.json").read_text(encoding="utf-8"))
    assert self_model["strengths"] == ["session scoped"]
    conversation_log = session_workspace / "logs" / "conversation.jsonl"
    assert conversation_log.exists()
    log_records = [
        json.loads(line)
        for line in conversation_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [record["role"] for record in log_records] == ["user", "assistant"]
    assert log_records[0]["content"] == "do it"
    assert log_records[1]["content"] == "done"
    readable_log = session_workspace / "logs" / "conversation.md"
    assert "## " in readable_log.read_text(encoding="utf-8")


def test_run_session_turn_ignores_legacy_profile_and_uses_agent_binding(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="统一会话 Agent",
        llm_bindings={"dialogue": {"modelId": "agent-dialogue-model"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_profile_id"] = "subagent_explorer"
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    save_chat_state(tmp_path, state)
    captured = {}

    class ProfileAwareAgent:
        def __init__(self, workspace_path=None, config=None):
            captured["workspace_path"] = str(workspace_path or "")
            captured["primary_profile_id"] = config.llm.get_profile(role="primary").profile_id
            captured["primary_model"] = config.llm.get_profile(role="primary").model

        def seed_chat_history(self, messages):
            self.messages = list(messages)

        def run_single_turn(self, initial_prompt=None):
            return {
                "status": "completed",
                "summary": "done",
                "raw_output": "done",
                "tool_call_count": 0,
                "tool_trace": [],
            }

    base_config = session_service.get_config()
    base_config = base_config.model_copy(deep=True)
    base_config.llm.model_library["agent-dialogue-model"] = {
        "provider_id": base_config.llm.profiles["primary"].provider_id,
        "model": "agent-dialogue-runtime",
        "context_window": 200000,
        "contract": "basic_chat",
        "streaming": False,
        "tool_calling_mode": "disabled",
    }
    base_config.llm.profiles["subagent_explorer"] = base_config.llm.profiles["primary"].model_copy(deep=True)
    base_config.llm.profiles["subagent_explorer"].profile_id = "subagent_explorer"
    base_config.llm.profiles["subagent_explorer"].model = "explorer-model"
    base_config = AppConfig.model_validate(base_config.model_dump(mode="python"))
    monkeypatch.setattr(session_service, "get_config", lambda: base_config)
    _allow_session_model_choice(monkeypatch, "agent-dialogue-model")
    monkeypatch.setattr(session_service, "create_chat_agent", ProfileAwareAgent)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: session_service._run_session_turn(context))

    session_service.submit_session_message("session-live", "do it", mental_model_enabled=False)

    repaired_state = load_chat_state(tmp_path)
    agent_id = repaired_state["conversations"][0]["agent_id"]
    assert Path(captured["workspace_path"]) == (tmp_path / "workspace" / "agents" / agent_id).resolve()
    assert captured["primary_profile_id"] == "primary"
    assert captured["primary_model"] == "agent-dialogue-runtime"
    assert "agent_profile_id" not in repaired_state["conversations"][0]


def test_run_session_turn_prefers_agent_instance_profile_over_legacy_profile(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="统一会话 Agent",
        llm_bindings={"dialogue": {"modelId": "model-subagent-explorer"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    state["conversations"][0]["agent_profile_id"] = "primary"
    save_chat_state(tmp_path, state)
    captured = {}

    class ProfileAwareAgent:
        def __init__(self, workspace_path=None, config=None):
            captured["primary_model"] = config.llm.get_profile(role="primary").model

        def seed_chat_history(self, messages):
            self.messages = list(messages)

        def run_single_turn(self, initial_prompt=None):
            return {
                "status": "completed",
                "summary": "done",
                "raw_output": "done",
                "tool_call_count": 0,
                "tool_trace": [],
            }

    base_config = session_service.get_config().model_copy(deep=True)
    base_config.llm.profiles["primary"].model = "legacy-primary-model"
    base_config.llm.model_library["model-subagent-explorer"] = {
        "provider_id": base_config.llm.profiles["primary"].provider_id,
        "model": "agent-instance-model",
        "context_window": 200000,
        "contract": "basic_chat",
        "streaming": False,
        "tool_calling_mode": "disabled",
    }
    base_config = AppConfig.model_validate(base_config.model_dump(mode="python"))
    monkeypatch.setattr(session_service, "get_config", lambda: base_config)
    _allow_session_model_choice(monkeypatch, "model-subagent-explorer")
    monkeypatch.setattr(session_service, "create_chat_agent", ProfileAwareAgent)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: session_service._run_session_turn(context))

    session_service.submit_session_message("session-live", "do it", mental_model_enabled=False)

    assert captured["primary_model"] == "agent-instance-model"
    repaired_state = load_chat_state(tmp_path)
    assert "agent_profile_id" not in repaired_state["conversations"][0]


def test_run_session_turn_restores_persisted_llm_key_env_before_agent_create(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="Env Restore Agent",
        llm_bindings={"dialogue": {"modelId": "agent-dialogue-model"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    save_chat_state(tmp_path, state)

    model_env = "VIBELUTION_LLM_MODEL_AGENT_DIALOGUE_API_KEY"
    provider_env = "OPENAI_API_KEY"
    fake_key = "unit-chat-turn-secret"
    monkeypatch.delenv(model_env, raising=False)
    monkeypatch.delenv(provider_env, raising=False)

    base_config = session_service.get_config().model_copy(deep=True)
    provider_id = base_config.llm.profiles["primary"].provider_id
    base_config.llm.providers[provider_id].kind = "openai"
    base_config.llm.providers[provider_id].requires_api_key = True
    base_config.llm.providers[provider_id].api_key = ""
    base_config.llm.providers[provider_id].api_key_env = ""
    # chat 凭据解析链 credential_ref 优先于 model env（读取真实环境/HKCU），
    # 测试需指向不存在的 env ref 才能让断点落在受控的 model env 上。
    base_config.llm.providers[provider_id].credential_ref = "env:VIBELUTION_TEST_UNSET_CREDENTIAL_REF"
    base_config.llm.model_library["agent-dialogue-model"] = {
        "provider_id": provider_id,
        "model": "agent-dialogue-runtime",
        "api_key_env": model_env,
        "context_window": 200000,
        "contract": "basic_chat",
        "streaming": False,
        "tool_calling_mode": "disabled",
    }
    base_config = AppConfig.model_validate(base_config.model_dump(mode="python"))
    monkeypatch.setattr(session_service, "get_config", lambda: base_config)
    _allow_session_model_choice(monkeypatch, "agent-dialogue-model")
    from config import llm_key_env

    monkeypatch.setattr(
        llm_key_env,
        "load_public_config",
        lambda: {
            "llm": {
                "model_library": {
                    "agent-dialogue-model": {
                        "api_key_env": model_env,
                    }
                },
                "providers": {
                    provider_id: {
                        "kind": "openai",
                        "api_key_env": "",
                    }
                },
            }
        },
    )
    monkeypatch.setattr(
        llm_key_env,
        "read_persisted_user_env_var",
        lambda name: fake_key if name == model_env else "",
    )
    lifecycle_events = []

    def capture_lifecycle_event(session_id, phase, *, fields=None, **kwargs):
        lifecycle_events.append(
            {
                "session_id": session_id,
                "phase": phase,
                "fields": dict(fields or {}),
            }
        )

    monkeypatch.setattr(session_service, "_record_session_turn_lifecycle_event", capture_lifecycle_event)
    captured = {}

    class KeyAwareAgent:
        def __init__(self, workspace_path=None, config=None):
            captured["api_key"] = config.get_api_key_for_profile(profile_id="primary")

        def seed_chat_history(self, messages):
            self.messages = list(messages)

        def run_single_turn(self, initial_prompt=None):
            return {
                "status": "completed",
                "summary": "done",
                "raw_output": "done",
                "tool_call_count": 0,
                "tool_trace": [],
            }

    monkeypatch.setattr(session_service, "create_chat_agent", KeyAwareAgent)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: session_service._run_session_turn(context))

    session_service.submit_session_message("session-live", "do it", mental_model_enabled=False)

    assert captured["api_key"] == fake_key
    assert llm_key_env.os.environ[model_env] == fake_key
    sync_event = next(event for event in lifecycle_events if event["phase"] == "llm_key_env_synced")
    assert sync_event["fields"]["syncedCount"] == 1
    assert model_env in sync_event["fields"]["syncedEnvNames"]
    assert fake_key not in json.dumps(sync_event, ensure_ascii=False)


def test_session_detail_repairs_stale_legacy_profile_from_agent_instance(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="统一会话 Agent",
        llm_bindings={"dialogue": {"modelId": "model-subagent-explorer"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    state["conversations"][0]["agent_profile_id"] = "primary"
    state["conversations"][0]["agentProfileId"] = "primary"
    save_chat_state(tmp_path, state)
    events = []

    def capture_runtime_scene_event(*args, **kwargs):
        events.append({"event_code": args[2], "fields": kwargs.get("fields") or {}})

    monkeypatch.setattr(session_service, "record_runtime_scene_event", capture_runtime_scene_event)

    detail = session_service.get_session_detail("session-live")
    sessions = session_service.list_sessions()
    conversations = conversation_service.list_conversations()
    participant = chat_room_service._participant_from_session(sessions[0], active_agent=agent)

    assert detail is not None
    assert detail["agentId"] == agent["agentId"]
    assert "agentProfileId" not in detail
    assert "agentProfileId" not in sessions[0]
    direct_conversation = next(item for item in conversations if item["conversationId"] == "session-live")
    assert "agentProfileId" not in direct_conversation
    assert "agentTemplateLabel" not in direct_conversation
    assert "agentProfileId" not in participant
    assert "agentTemplateId" not in participant
    assert "agentTemplateLabel" not in participant
    assert participant["dialogueModelId"] == "model-subagent-explorer"
    repaired_state = load_chat_state(tmp_path)
    repaired = repaired_state["conversations"][0]
    assert "agent_profile_id" not in repaired
    assert "agentProfileId" not in repaired
    repair_events = [event for event in events if event["event_code"] == "session.agent_legacy_model_fields_repaired"]
    assert repair_events
    assert repair_events[0]["fields"]["source"] == "AgentInstance"
    assert repair_events[0]["fields"]["removedFieldNames"] == ["agentProfileId", "agent_profile_id"]


def test_run_session_turn_uses_admission_captured_prompt_snapshot(tmp_path, monkeypatch):
    """每轮 prompt 在受理时刻冻结（5ffe7f899/a61c4c679）。

    旧契约（模板编辑只影响新会话）已被受理捕获取代：submit 受理时用
    当时模板捕获 prompt evidence，worker 优先使用该快照。模板更新对
    已有会话的**下一次受理**生效，本轮与后续轮不受中途漂移影响。
    """
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    prompt_template_service.update_prompt_template(
        "prompt-chat-custom",
        name="自定义会话提示词",
        category="chat",
        source_path="workspace/prompts/chat/custom.md",
        content="你是一个只回答统一 Agent 配置迁移问题的会话 Agent。",
    )
    agent = agent_directory_service.create_agent_instance(
        display_name="提示词会话 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-custom",
    )
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    save_chat_state(tmp_path, state)
    captured_contexts = []
    core_snapshot_marks = []

    class PromptAwareAgent:
        def __init__(self, workspace_path=None, config=None):
            self.runtime_context = ""

        def seed_chat_history(self, messages):
            self.messages = list(messages)

        def seed_runtime_context(self, content):
            captured_contexts.append(content)

        def mark_core_prompt_snapshot_seeded_by_host(self, included=True):
            core_snapshot_marks.append(bool(included))

        def run_single_turn(self, initial_prompt=None):
            return {
                "status": "completed",
                "summary": "done",
                "raw_output": "done",
                "tool_call_count": 0,
                "tool_trace": [],
            }

    base_config = session_service.get_config().model_copy(deep=True)
    base_config.llm.model_library["model-primary"] = {
        "provider_id": base_config.llm.profiles["primary"].provider_id,
        "model": base_config.llm.profiles["primary"].model,
        "context_window": 200000,
        "contract": "basic_chat",
        "streaming": False,
        "tool_calling_mode": "disabled",
    }
    monkeypatch.setattr(session_service, "get_config", lambda: base_config)
    monkeypatch.setattr(session_service, "create_chat_agent", PromptAwareAgent)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: session_service._run_session_turn(context))

    session_service.submit_session_message("session-live", "do it", mental_model_enabled=False)
    prompt_template_service.update_prompt_template(
        "prompt-chat-custom",
        content="你是第二版会话 Agent。第二版内容从下一次受理开始生效。",
    )
    session_service.submit_session_message("session-live", "continue", mental_model_enabled=False)

    assert len(captured_contexts) == 2
    # 第一轮在模板更新前受理：使用第一版内容。
    assert "Agent System Prompt Snapshot" in captured_contexts[0]
    assert "PromptTemplateId: prompt-chat-custom" in captured_contexts[0]
    assert "统一 Agent 配置迁移" in captured_contexts[0]
    assert "Agent Prompt Template" not in captured_contexts[0]
    # 第二轮在模板更新后受理：受理捕获链（accepted_prompt_config）按受理时
    # 模板重新捕获，第二版内容随本次受理生效；旧版内容不再出现。
    assert "Agent System Prompt Snapshot" in captured_contexts[1]
    assert "PromptTemplateId: prompt-chat-custom" in captured_contexts[1]
    assert "第二版内容从下一次受理开始生效" in captured_contexts[1]
    assert "统一 Agent 配置迁移" not in captured_contexts[1]
    # 受理捕获快照仍冻结完整核心提示词结构（每节恰好一次）。
    assert captured_contexts[1].count("## Core Prompt: COMMON") == 1
    assert captured_contexts[1].count("## Core Prompt: SOUL") == 1
    assert captured_contexts[1].count("## Core Prompt: AGENTS") == 1
    assert core_snapshot_marks == [True, True]


def test_session_refreshes_snapshot_when_builtin_prompt_version_advances(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    prompt_template_service.update_prompt_template(
        "prompt-chat-builtin",
        name="内置会话提示词",
        category="chat",
        source_path="workspace/prompts/chat/builtin.md",
        content="内置提示词第一版。",
        metadata={"builtin": True, "builtinContentVersion": 1},
    )
    agent = agent_directory_service.create_agent_instance(
        display_name="内置提示词会话 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-builtin",
    )
    initial = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-builtin",
        agent_id=agent["agentId"],
        project_root=tmp_path,
        include_chat_base=True,
    )
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    state["conversations"][0]["agentPromptSnapshot"] = initial
    save_chat_state(tmp_path, state)

    prompt_template_service.update_prompt_template(
        "prompt-chat-builtin",
        content="内置提示词第二版。",
        metadata={"builtin": True, "builtinContentVersion": 2},
    )

    refreshed = session_service._ensure_session_agent_prompt_snapshot("session-live", agent)

    assert initial["builtinContentVersion"] == 1
    assert refreshed["builtinContentVersion"] == 2
    assert "## Conversation Agent Common Prompt" in refreshed["content"]
    assert refreshed["content"].endswith("内置提示词第二版。")
    assert refreshed["contentHash"] != initial["contentHash"]


def test_session_refreshes_chat_snapshot_when_chat_base_version_advances(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="会话公共提示词版本 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    initial = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-default",
        agent_id=agent["agentId"],
        project_root=tmp_path,
        include_chat_base=True,
    )
    initial["chatBasePromptVersion"] = prompt_template_service.CHAT_AGENT_BASE_PROMPT_VERSION - 1
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    state["conversations"][0]["agentPromptSnapshot"] = initial
    save_chat_state(tmp_path, state)

    refreshed = session_service._ensure_session_agent_prompt_snapshot("session-live", agent)

    assert refreshed["chatBasePromptVersion"] == prompt_template_service.CHAT_AGENT_BASE_PROMPT_VERSION
    assert "## Conversation Agent Common Prompt" in refreshed["content"]
    assert "### BRT 任务推进" in refreshed["content"]


def test_session_upgrades_legacy_snapshot_once_then_reuses_it(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="旧快照升级 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    legacy = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-default",
        agent_id=agent["agentId"],
        project_root=tmp_path,
        include_chat_base=True,
    )
    legacy["schemaVersion"] = 1
    legacy.pop("corePromptSchemaVersion", None)
    legacy.pop("corePromptHash", None)
    legacy.pop("corePromptLength", None)
    legacy.pop("corePrompts", None)
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agentPromptSnapshot"] = legacy
    save_chat_state(tmp_path, state)

    upgraded = session_service._ensure_session_agent_prompt_snapshot("session-live", agent)
    monkeypatch.setattr(
        prompt_template_service,
        "build_agent_prompt_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("upgraded snapshot must be reused")
        ),
    )
    reused = session_service._ensure_session_agent_prompt_snapshot("session-live", agent)

    assert upgraded["schemaVersion"] == prompt_template_service.AGENT_PROMPT_SNAPSHOT_SCHEMA_VERSION
    assert upgraded["corePromptSchemaVersion"] == prompt_template_service.CORE_PROMPT_SCHEMA_VERSION
    assert [item["name"] for item in upgraded["corePrompts"]] == list(
        prompt_template_service.CORE_PROMPT_NAMES
    )
    assert reused == upgraded


def test_session_rebuilds_legacy_personal_assistant_snapshot_once_then_reuses_it(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="个人助理快照升级 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
        primary_mode="general",
        prompt_template_id="prompt-chat-default",
        metadata={"personalAssistantProfile": "personal_assistant_v1"},
    )
    legacy = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-default",
        agent_id=agent["agentId"],
        project_root=tmp_path,
    )
    legacy.pop("corePromptProfile", None)
    legacy.pop("corePromptProfileVersion", None)
    assert "TEST_AGENTS_CORE" in legacy["content"]
    assert "TEST_PERSONAL_ASSISTANT_AGENTS_CORE" not in legacy["content"]
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    state["conversations"][0]["agentPromptSnapshot"] = legacy
    save_chat_state(tmp_path, state)

    real_build = prompt_template_service.build_agent_prompt_snapshot
    build_calls = []

    def counting_build(*args, **kwargs):
        build_calls.append(kwargs)
        return real_build(*args, **kwargs)

    monkeypatch.setattr(prompt_template_service, "build_agent_prompt_snapshot", counting_build)
    rebuilt = session_service._ensure_session_agent_prompt_snapshot("session-live", agent)

    repo_root = Path(__file__).resolve().parents[1]
    compact_bundle = load_core_prompt_bundle(repo_root, profile="personal_assistant_v1")
    assert len(build_calls) == 1
    assert build_calls[0]["core_prompt_profile"] == "personal_assistant_v1"
    assert rebuilt["corePromptProfile"] == "personal_assistant_v1"
    assert rebuilt["corePromptProfileVersion"] == prompt_template_service.core_prompt_profile_version(
        "personal_assistant_v1"
    )
    assert rebuilt["contentHash"] != legacy["contentHash"]
    assert rebuilt["corePromptHash"] == compact_bundle["contentHash"]
    assert rebuilt["corePromptLength"] == compact_bundle["contentLength"]
    assert "TEST_AGENTS_CORE" not in rebuilt["content"]
    assert "TEST_PERSONAL_ASSISTANT_AGENTS_CORE" not in rebuilt["content"]
    assert "# Personal Assistant Project Rules" in rebuilt["content"]
    assert "## 2. Global Red Lines" not in rebuilt["content"]
    assert [item["sourcePath"] for item in rebuilt["corePrompts"]][2] == PERSONAL_ASSISTANT_AGENTS_RELATIVE_PATH
    persisted = load_chat_state(tmp_path)["conversations"][0]["agentPromptSnapshot"]
    assert persisted["corePromptProfile"] == "personal_assistant_v1"
    assert persisted["corePromptProfileVersion"] == rebuilt["corePromptProfileVersion"]

    monkeypatch.setattr(
        prompt_template_service,
        "build_agent_prompt_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("rebuilt personal assistant snapshot must be reused")
        ),
    )
    reused = session_service._ensure_session_agent_prompt_snapshot("session-live", agent)
    assert reused == rebuilt


def test_ordinary_legacy_snapshot_without_profile_fields_is_reused(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="普通旧快照复用 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    snapshot = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-default",
        agent_id=agent["agentId"],
        project_root=tmp_path,
        include_chat_base=True,
    )
    snapshot.pop("corePromptProfile", None)
    snapshot.pop("corePromptProfileVersion", None)
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agent_id"] = agent["agentId"]
    state["conversations"][0]["agentId"] = agent["agentId"]
    state["conversations"][0]["agentPromptSnapshot"] = snapshot
    save_chat_state(tmp_path, state)
    monkeypatch.setattr(
        prompt_template_service,
        "build_agent_prompt_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("ordinary snapshot must stay valid without profile fields")
        ),
    )

    reused = session_service._ensure_session_agent_prompt_snapshot("session-live", agent)

    assert reused == snapshot
    assert "TEST_AGENTS_CORE" in reused["content"]
    assert "TEST_PERSONAL_ASSISTANT_AGENTS_CORE" not in reused["content"]


def test_personal_assistant_profile_version_bump_only_invalidates_personal_assistant(tmp_path, monkeypatch):
    import core.prompt_manager.core_prompt_sources as core_sources
    from core.web.services.session.agent_runtime import _agent_prompt_snapshot_matches_agent

    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    personal_assistant = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-default",
        agent_id="agent-personal-assistant",
        project_root=tmp_path,
        core_prompt_profile="personal_assistant_v1",
    )
    ordinary = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-default",
        agent_id="agent-ordinary",
        project_root=tmp_path,
    )
    initial_version = personal_assistant["corePromptProfileVersion"]
    assert initial_version >= 1

    def matches(snapshot, profile, version):
        return _agent_prompt_snapshot_matches_agent(
            snapshot,
            agent_id=snapshot["agentId"],
            prompt_template_id="prompt-chat-default",
            builtin_content_version=0,
            chat_base_prompt_version=0,
            core_prompt_schema_version=prompt_template_service.CORE_PROMPT_SCHEMA_VERSION,
            core_prompt_profile=profile,
            core_prompt_profile_version=version,
        )

    assert matches(personal_assistant, "personal_assistant_v1", initial_version)
    assert matches(ordinary, "", 0)
    monkeypatch.setitem(
        core_sources.CORE_PROMPT_PROFILE_VERSIONS,
        core_sources.PERSONAL_ASSISTANT_CORE_PROMPT_PROFILE,
        initial_version + 1,
    )
    bumped_version = prompt_template_service.core_prompt_profile_version("personal_assistant_v1")
    assert bumped_version == initial_version + 1
    assert not matches(personal_assistant, "personal_assistant_v1", bumped_version)
    assert matches(ordinary, "", 0)
    rebuilt = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-default",
        agent_id="agent-personal-assistant",
        project_root=tmp_path,
        core_prompt_profile="personal_assistant_v1",
    )
    assert rebuilt["corePromptProfileVersion"] == bumped_version
    assert matches(rebuilt, "personal_assistant_v1", bumped_version)


def test_session_reuses_valid_prompt_snapshot_without_rebuilding_template_registry(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    prompt_template_service.update_prompt_template(
        "prompt-chat-custom",
        name="固定会话提示词",
        category="chat",
        content="保持当前会话快照。",
    )
    agent = agent_directory_service.create_agent_instance(
        display_name="快照复用 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-custom",
    )
    snapshot = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-custom",
        agent_id=agent["agentId"],
        project_root=tmp_path,
        include_chat_base=True,
    )
    snapshot["schemaVersion"] = 2
    snapshot.pop("promptAssembly", None)
    snapshot.pop("promptAssemblySchemaVersion", None)
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agentPromptSnapshot"] = snapshot
    save_chat_state(tmp_path, state)
    monkeypatch.setattr(
        prompt_template_service,
        "build_agent_prompt_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("valid snapshot must not rebuild")),
    )

    reused = session_service._ensure_session_agent_prompt_snapshot("session-live", agent)

    assert reused == snapshot
    assert "promptAssembly" not in reused


def test_session_keeps_valid_core_snapshot_frozen_when_core_files_change(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(
        display_name="核心快照冻结 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        direct_session_id="session-live",
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    snapshot = prompt_template_service.build_agent_prompt_snapshot(
        "prompt-chat-default",
        agent_id=agent["agentId"],
        project_root=tmp_path,
        include_chat_base=True,
    )
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agentPromptSnapshot"] = snapshot
    save_chat_state(tmp_path, state)
    (tmp_path / "core" / "core_prompt" / "SOUL.md").write_text(
        "# Test SOUL\n\nCHANGED_SOUL_CORE",
        encoding="utf-8",
    )

    reused = session_service._ensure_session_agent_prompt_snapshot("session-live", agent)

    assert reused == snapshot
    assert "TEST_SOUL_CORE" in reused["content"]
    assert "CHANGED_SOUL_CORE" not in reused["content"]


def test_session_detail_exposes_prompt_snapshot_metadata_without_content(tmp_path, monkeypatch):
    _seed_session(tmp_path, "session-live")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    state = load_chat_state(tmp_path)
    state["conversations"][0]["agentPromptSnapshot"] = {
        "schemaVersion": 2,
        "promptTemplateId": "prompt-chat-custom",
        "templateId": "prompt-chat-custom",
        "name": "会话提示词",
        "category": "chat",
        "content": "完整系统提示词不应该进入会话详情。",
        "contentHash": "sha256:fixed",
        "contentLength": 18,
        "corePromptSchemaVersion": 1,
        "corePromptHash": "sha256:core",
        "corePromptLength": 12,
        "corePrompts": [
            {
                "name": "COMMON",
                "sourcePath": "core/core_prompt/COMMON.md",
                "contentHash": "sha256:common",
                "contentLength": 4,
            },
            {
                "name": "SOUL",
                "sourcePath": "core/core_prompt/SOUL.md",
                "contentHash": "sha256:soul",
                "contentLength": 4,
            },
            {
                "name": "AGENTS",
                "sourcePath": "AGENTS.md",
                "contentHash": "sha256:agents",
                "contentLength": 4,
            },
        ],
        "capturedAt": "2026-06-23T01:00:00Z",
        "agentId": "agent-1",
        "reason": "",
        "promptAssemblySchemaVersion": 1,
        "promptAssembly": {
            "schemaVersion": 1,
            "assemblyMode": "session_snapshot_v2",
            "modelProtocol": "",
            "capabilityFingerprint": "",
            "permissionFingerprint": "",
            "stablePrefixHash": "stable-safe",
            "sessionSnapshotHash": "session-safe",
            "totalEstimatedTokens": 32,
            "budgetTokens": 0,
            "segments": [
                {
                    "key": "core_common",
                    "tier": "stable_core",
                    "placement": "system_prefix",
                    "stability": "project_static",
                    "trust": "protected_core",
                    "source": "core/core_prompt/COMMON.md",
                    "required": True,
                    "chars": 4,
                    "contentHash": "hash-safe",
                    "estimatedTokens": 1,
                    "budgetTokens": 0,
                    "cachePolicy": "prefix_candidate",
                    "capabilityRequirements": [],
                    "decision": "full",
                    "decisionReason": "snapshot",
                    "content": "不得泄漏的正文",
                    "unexpected": "drop-me",
                }
            ],
            "unexpected": "drop-me",
        },
    }
    save_chat_state(tmp_path, state)

    detail = session_service.get_session_detail("session-live")

    assert detail is not None
    snapshot = detail["agentPromptSnapshot"]
    assert snapshot["promptTemplateId"] == "prompt-chat-custom"
    assert snapshot["contentHash"] == "sha256:fixed"
    assert snapshot["contentLength"] == 18
    assert snapshot["corePromptSchemaVersion"] == 1
    assert snapshot["corePromptHash"] == "sha256:core"
    assert [item["name"] for item in snapshot["corePrompts"]] == ["COMMON", "SOUL", "AGENTS"]
    assert "content" not in snapshot
    assert snapshot["promptAssemblySchemaVersion"] == 1
    assert snapshot["promptAssembly"]["stablePrefixHash"] == "stable-safe"
    assert snapshot["promptAssembly"]["segments"][0]["key"] == "core_common"
    assert "content" not in snapshot["promptAssembly"]["segments"][0]
    assert "unexpected" not in snapshot["promptAssembly"]["segments"][0]
    assert "unexpected" not in snapshot["promptAssembly"]


def test_tool_storage_overrides_are_context_local(tmp_path):
    session_workspace = tmp_path / "workspace" / "sessions" / "session-live"
    session_workspace.mkdir(parents=True)
    reset_mental_model()
    try:
        with (
            workspace_root_override(session_workspace),
            memory_storage_override(session_workspace),
            task_storage_override(session_workspace),
            active_mental_workspace(session_workspace),
        ):
            create_file("notes/local.txt", "hello")
            task_create_tool([{"description": "local task"}], goal="local goal")
            update_self_model_tool('{"weaknesses": ["local only"]}')
            scoped = get_mental_model()

        global_model = get_mental_model(workspace_root=str(tmp_path / "workspace"))

        assert scoped is not global_model
        assert (session_workspace / "notes" / "local.txt").exists()
        assert (session_workspace / "memory" / "tasks.json").exists()
        assert (session_workspace / "mental_model" / "self_model.json").exists()
    finally:
        reset_mental_model()


def test_source_collection_stage_task_uses_task_specific_checklist_workspace(tmp_path):
    session_workspace = tmp_path / "workspace" / "sessions" / "session-source-finder"
    agent_workspace = tmp_path / "workspace" / "agents" / "agent-source-finder"
    context = {
        "message_metadata": {
            "kind": session_service.SOURCE_COLLECTION_STAGE_SESSION_TASK_KIND,
            "teamId": "research-team",
            "runId": "run-source-finder",
            "stageId": "finding",
            "sourceCollectionStageTaskId": "stagetask-source-finder",
            "agentId": "agent-source-finder",
            "agentRole": "source_finder",
        }
    }

    task_workspace = session_service._session_task_workspace_for_turn(
        context,
        session_workspace=session_workspace,
        default_workspace=agent_workspace,
    )

    assert task_workspace == session_workspace / "stage_tasks" / "stagetask-source-finder"

    with session_service._session_tool_workspace_override(
        agent_workspace,
        memory_workspace=agent_workspace,
        task_workspace=task_workspace,
    ):
        task_create_tool([{"description": "fresh stage checklist"}], goal="source finder stage")

    task_payload = json.loads((task_workspace / "memory" / "tasks.json").read_text(encoding="utf-8"))
    assert task_payload["goal"] == "source finder stage"
    assert not (agent_workspace / "memory" / "tasks.json").exists()


def test_non_stage_turn_keeps_default_agent_task_workspace(tmp_path):
    agent_workspace = tmp_path / "workspace" / "agents" / "agent-chat"

    task_workspace = session_service._session_task_workspace_for_turn(
        {"message_metadata": {"kind": "ordinary_chat"}},
        session_workspace=tmp_path / "workspace" / "sessions" / "session-chat",
        default_workspace=agent_workspace,
    )

    assert task_workspace == agent_workspace
