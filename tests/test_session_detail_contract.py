import json
import queue

import pytest
from fastapi.testclient import TestClient

from core.chat.conversation_ledger import (
    EVENT_ASSISTANT_DELTA_COMMITTED,
    EVENT_ASSISTANT_MESSAGE,
    EVENT_TOOL_RESULT,
    EVENT_USER_MESSAGE,
    append_conversation_event,
    load_conversation_events,
)
from core.chat.turn_journal import EVENT_ASSISTANT_ITEM_COMMITTED
from core.ui.chat_state import load_chat_state, save_chat_state
from core.web.app import create_app
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.services import (
    agent_directory_service,
    config_service,
    self_evolution_control_service,
    session_service,
    supervised_control_service,
)
from core.web.services.session import directory_runtime
from tests.test_agent_config_workspace_service import _fake_config_workspace, _use_tmp_project_root
from tests.helpers.web_chat_state import _seed_chat_state


client = TestClient(create_app(), headers={CONTROL_TOKEN_HEADER: get_control_token()})


@pytest.fixture(autouse=True)
def disable_runtime_manager_live_control(tmp_path, monkeypatch: pytest.MonkeyPatch):
    for name, path in {
        "VIBELUTION_CONFIG_PATH": tmp_path / "config" / "config.toml",
        "VIBELUTION_CONFIG_HOME": tmp_path / "config",
        "VIBELUTION_DATA_HOME": tmp_path / "data",
        "VIBELUTION_PROJECTS_HOME": tmp_path / "projects",
        "USERPROFILE": tmp_path / "profile",
        "LOCALAPPDATA": tmp_path / "local-app-data",
    }.items():
        monkeypatch.setenv(name, str(path))
    monkeypatch.setattr(directory_runtime, "_STORE", None)
    monkeypatch.setattr(directory_runtime, "_PROJECT_ROOT", None)
    monkeypatch.setattr(supervised_control_service, "_runtime_manager_live_control_enabled", lambda: False)
    monkeypatch.setattr(self_evolution_control_service, "_runtime_manager_live_control_enabled", lambda: False)


def _visible_conversation_message_text(message: dict) -> str:
    if message.get("role") == "user":
        return str(message.get("content") or "")
    return "\n".join(
        str(item.get("text") or "")
        for item in message.get("turnItems") or []
        if item.get("type") == "agent_message"
        and item.get("phase") in {"commentary", "final_answer"}
    ).strip()


def test_session_detail_surfaces_missing_agent_placeholder(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)
    created = []
    original_ensure = session_service.ensure_agent_for_session
    monkeypatch.setattr(
        session_service, "ensure_agent_for_session",
        lambda *args, **kwargs: created.append(args) or original_ensure(*args, **kwargs),
    )
    save_chat_state(
        tmp_path,
        {
            "version": 1,
            "active_conversation_id": "session-live",
            "conversations": [
                {
                    "conversation_id": "session-live",
                    "title": "断链会话",
                    "agent_id": "agent-missing",
                    "agentId": "agent-missing",
                    "updated_at": "2026-05-18T12:00:00",
                    "last_turn_status": "ready",
                    "messages": [
                        {
                            "role": "user",
                            "content": "继续",
                            "timestamp": "2026-05-18T11:55:00",
                        }
                    ],
                }
            ],
        },
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    sessions_response = client.get("/api/sessions")
    detail_response = client.get("/api/sessions/session-live")

    assert sessions_response.status_code == 200
    assert sessions_response.json() == []
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["agentMissing"] is True
    assert detail["agentStatusCode"] == "missing_agent"
    assert detail["agentDisplayName"] == "缺少有效 Agent"
    assert "缺少有效 Agent" in detail["agentStatusMessage"]
    assert detail["groupContextEvents"] == []
    assert detail["agentInboxMessages"] == []
    assert detail["toolPolicy"] is None
    assert detail["memoryPolicy"] is None
    for _ in range(3):
        select_response = client.post("/api/sessions/session-live/select")
        assert select_response.status_code == 200
        assert select_response.json()["agentMissing"] is True
        session_service._load_conversations(repair=True)
        reloaded = client.get("/api/sessions/session-live").json()
        assert reloaded["agentMissing"] is True
        assert reloaded["agentStatusCode"] == "missing_agent"
        persisted = session_service.load_session_chat_state(tmp_path, "session-live")
        assert persisted["agentMissingId"] == persisted["agent_missing_id"] == "agent-missing"
        assert persisted["agent_id"] == persisted["agentId"] == ""
    assert created == []


def test_session_detail_does_not_project_another_agent_as_missing_identity(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)
    other = {
        "agentId": "other-agent", "directSessionId": "session-live", "status": "active",
        "displayName": "Other", "primaryMode": "chat",
    }
    monkeypatch.setattr(session_service, "_agent_lookup_for_conversations", lambda **kwargs: {"other-agent": other})
    monkeypatch.setattr(
        session_service, "ensure_agent_for_session",
        lambda *args, **kwargs: pytest.fail("Detail must preserve the known missing identity"),
    )
    _seed_chat_state(tmp_path, conversations=[{
        "conversation_id": "session-live", "agent_missing_id": "original-agent",
        "agentMissing": True, "agentStatusCode": "missing_agent", "messages": [],
    }])

    for _ in range(3):
        for response in (
            client.get("/api/sessions/session-live"),
            client.post("/api/sessions/session-live/select"),
        ):
            assert response.status_code == 200
            detail = response.json()
            identity = {key: detail[key] for key in ("agentId", "agentMissing", "agentStatusCode", "agentMissingId")}
            assert identity == {
                "agentId": "", "agentMissing": True,
                "agentStatusCode": "missing_agent", "agentMissingId": "original-agent",
            }, identity
        session_service._load_conversations(repair=True)


def test_secondary_only_returns_the_same_lists_without_projecting_messages(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    url = "/api/sessions/session-live"
    full = client.get(url).json()
    assert full["messages"] and full["secondaryHydrated"]

    def unexpected(*args, **kwargs):
        pytest.fail("secondary lists must not build transcript or ledger metrics")

    monkeypatch.setattr(session_service, "_build_session_detail", unexpected)
    monkeypatch.setattr(session_service, "_session_detail_messages_with_window", unexpected)
    result = client.get(url + "?messageLimit=1&transcriptScope=none&secondaryOnly=true")
    assert result.status_code == 200
    keys = ("id", "secondaryHydrated", "nextStateSignals", "groupContextEvents",
            "agentInboxMessages", "pendingToolGovernanceRequests")
    assert result.json() == {key: full[key] for key in keys}
    assert client.get("/api/sessions/not-found?secondaryOnly=true").status_code == 404


def test_session_detail_context_usage_comes_from_ledger_after_restart(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-ledger-2",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "重启后仍然应该统计这一条历史用户消息。"},
    )
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-ledger-2",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "收到，当前对话上下文应来自持久 ledger，而不是运行时临时计数。"},
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload["messages"]) == 4
    assert payload["contextUsage"]["messageCount"] == 4
    assert payload["contextUsage"]["userMessageCount"] == 2
    assert payload["contextUsage"]["assistantMessageCount"] == 2
    assert payload["contextUsage"]["source"] == "conversation_ledger"
    assert payload["contextUsage"]["used"] == payload["contextUsage"]["estimatedTokens"]
    assert payload["contextUsage"]["used"] > 0


def test_session_detail_exposes_latest_llm_payload_trace(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    trace = {
        "schemaVersion": 1,
        "traceId": "trace-safe-1",
        "sessionId": "session-live",
        "turnId": "turn-trace",
        "agentId": "agent-safe",
        "provider": "relay",
        "model": "gpt-5.5",
        "selectedProtocol": "relay_responses",
        "messageCount": 2,
        "messageRoles": ["system", "user"],
        "messageRoleCounts": {"system": 1, "user": 1},
        "promptCache": {
            "promptCacheMode": "automatic",
            "promptCachePartitionHash": "hash-safe",
            "promptPreview": "secret raw prompt",
        },
        "metadata": {"promptPreview": "secret raw prompt"},
    }

    session_service._set_session_llm_payload_trace_live_output(
        "session-live",
        trace,
        turn_id="turn-trace",
    )

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    payload = response.json()
    assert payload["lastLlmPayloadTrace"]["traceId"] == "trace-safe-1"
    assert payload["lastLlmPayloadTrace"]["turnId"] == "turn-trace"
    assert payload["lastLlmPayloadTrace"]["provider"] == "relay"
    assert payload["lastLlmPayloadTrace"]["promptCache"]["promptCachePartitionHash"] == "hash-safe"
    assert "secret raw prompt" not in json.dumps(payload, ensure_ascii=False)


def test_session_detail_context_limit_uses_agent_dialogue_model_window(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    cfg = session_service.get_config().model_copy(deep=True)
    provider_id = cfg.llm.get_profile(role="primary").provider_id
    cfg.llm.get_provider(provider_id).context_window = 200_000
    cfg.llm.model_library["agent-dialogue-window-test"] = {
        "provider_id": provider_id,
        "model": "claude-opus-window-test",
        "label": "Agent dialogue window test",
    }
    cfg.context_compression.max_token_limit = 32_768
    monkeypatch.setattr(session_service, "get_config", lambda: cfg)
    agent = agent_directory_service.ensure_agent_for_session(
        "session-live",
        display_name="真实会话",
        llm_bindings={"dialogue": {"modelId": "agent-dialogue-window-test"}},
        prompt_template_id="prompt-chat-default",
    )

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    payload = response.json()
    assert payload["agentId"] == agent["agentId"]
    assert payload["contextUsage"]["limit"] == 200_000
    assert payload["contextUsage"]["limitSource"] == "agent_dialogue_model"
    assert payload["contextUsage"]["limitModelId"] == "agent-dialogue-window-test"
    assert payload["contextUsage"]["limitAgentId"] == agent["agentId"]


def test_session_detail_context_limit_ignores_stale_runtime_window(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    runtime_state_path = tmp_path / "workspace" / "ui_runtime_state.json"
    runtime_state_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_state_path.write_text(
        json.dumps(
            {
                "context_token_limit": 900_000,
                "context_compression": {
                    "effectiveTokenLimit": 450_000,
                    "contextWindowLimit": 900_000,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    cfg = session_service.get_config().model_copy(deep=True)
    provider_id = cfg.llm.get_profile(role="primary").provider_id
    cfg.llm.get_provider(provider_id).context_window = 200_000
    cfg.llm.model_library["agent-dialogue-runtime-stale-test"] = {
        "provider_id": provider_id,
        "model": "claude-opus-window-test",
        "label": "Agent dialogue runtime stale test",
    }
    cfg.context_compression.max_token_limit = 32_768
    monkeypatch.setattr(session_service, "get_config", lambda: cfg)
    agent_directory_service.ensure_agent_for_session(
        "session-live",
        display_name="真实会话",
        llm_bindings={"dialogue": {"modelId": "agent-dialogue-runtime-stale-test"}},
        prompt_template_id="prompt-chat-default",
    )

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    payload = response.json()
    assert payload["contextUsage"]["limit"] == 200_000
    assert payload["contextUsage"]["limitSource"] == "agent_dialogue_model"
    assert payload["contextUsage"]["limitModelId"] == "agent-dialogue-runtime-stale-test"


def test_session_detail_uses_provider_usage_for_prompt_cache_observation(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    runtime_state = {
        "turn_input_tokens": 1000,
        "turn_cached_input_tokens": 640,
        "last_input_tokens": 500,
        "last_cached_input_tokens": 320,
        "total_input_tokens": 5000,
        "total_cached_input_tokens": 2500,
        "updated_at": "2026-05-18T12:03:00",
    }
    runtime_state_path = tmp_path / "workspace" / "ui_runtime_state.json"
    runtime_state_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_state_path.write_text(json.dumps(runtime_state), encoding="utf-8")
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-cache-usage",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": "缓存观测来自 ledger。",
            "llmUsage": {
                "source": "provider_usage",
                "input_tokens": 800,
                "output_tokens": 120,
                "cached_input_tokens": 200,
                "cache_creation_input_tokens": 160,
                "recorded_at": "2026-05-18T12:04:00",
            },
        },
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    cache_usage = response.json()["cacheUsage"]
    assert cache_usage["turnInputTokens"] == 800
    assert cache_usage["turnCachedInputTokens"] == 200
    assert cache_usage["turnCacheReadInputTokens"] == 200
    assert cache_usage["turnCacheCreationInputTokens"] == 160
    assert cache_usage["turnUncachedInputTokens"] == 600
    assert cache_usage["lastInputTokens"] == 800
    assert cache_usage["lastCachedInputTokens"] == 200
    assert cache_usage["lastCacheCreationInputTokens"] == 160
    assert cache_usage["lastUncachedInputTokens"] == 600
    assert cache_usage["turnCacheHitRate"] == pytest.approx(0.25)
    assert cache_usage["totalCacheHitRate"] == pytest.approx(0.25)
    assert cache_usage["updatedAt"] == "2026-05-18T12:04:00"
    assert cache_usage["source"] == "provider_usage"


def test_session_detail_marks_prompt_cache_missing_without_provider_usage(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    runtime_state = {
        "turn_input_tokens": 1000,
        "turn_cached_input_tokens": 640,
        "updated_at": "2026-05-18T12:03:00",
    }
    runtime_state_path = tmp_path / "workspace" / "ui_runtime_state.json"
    runtime_state_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_state_path.write_text(json.dumps(runtime_state), encoding="utf-8")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    cache_usage = response.json()["cacheUsage"]
    assert cache_usage["turnInputTokens"] == 0
    assert cache_usage["turnCachedInputTokens"] == 0
    assert cache_usage["turnCacheHitRate"] == 0.0
    assert cache_usage["source"] == "missing"


def test_session_detail_keeps_llm_usage_but_marks_missing_cache_telemetry(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-provider-cache-unknown",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": "上游返回了 token usage，但没有缓存计数。",
            "llmUsage": {
                "source": "provider_usage",
                "input_tokens": 2048,
                "output_tokens": 256,
                "cache_usage_observed": False,
                "cache_usage_missing_reason": "provider_cache_usage_missing",
                "recorded_at": "2026-05-18T12:04:00",
            },
        },
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    detail = client.get("/api/sessions/session-live").json()

    assert detail["llmUsage"]["source"] == "provider_usage"
    assert detail["llmUsage"]["inputTokens"] == 2048
    assert detail["llmUsage"]["cacheUsageObserved"] is False
    assert detail["llmUsage"]["cacheUsageMissingReason"] == "provider_cache_usage_missing"
    assert detail["cacheUsage"]["source"] == "missing"
    assert detail["cacheUsage"]["cacheUsageObserved"] is False
    assert detail["cacheUsage"]["cacheUsageMissingReason"] == "provider_cache_usage_missing"
    assert detail["lastCacheComposition"]["source"] == "missing"


def test_session_detail_exposes_last_provider_llm_usage(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-provider-usage",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": "模型用量来自 ledger。",
            "llmUsage": {
                "source": "provider_usage",
                "input_tokens": 2048,
                "output_tokens": 256,
                "cached_input_tokens": 512,
                "cache_creation_input_tokens": 384,
                "provider": "openai",
                "model": "gpt-5",
                "recorded_at": "2026-05-18T12:04:00",
            },
        },
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    llm_usage = response.json()["llmUsage"]
    assert llm_usage["source"] == "provider_usage"
    assert llm_usage["inputTokens"] == 2048
    assert llm_usage["outputTokens"] == 256
    assert llm_usage["totalTokens"] == 2304
    assert llm_usage["cachedInputTokens"] == 512
    assert llm_usage["cacheReadInputTokens"] == 512
    assert llm_usage["cacheCreationInputTokens"] == 384
    assert llm_usage["uncachedInputTokens"] == 1536
    assert llm_usage["cacheHitRate"] == pytest.approx(0.25)
    assert llm_usage["provider"] == "openai"
    assert llm_usage["model"] == "gpt-5"
    assert llm_usage["recordedAt"] == "2026-05-18T12:04:00"


def test_session_detail_compacts_repeated_provider_metadata_from_stream_merge(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-provider-usage-repeated",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": "模型用量来自被聚合后的 stream chunk。",
            "llmUsage": {
                "source": "provider_usage",
                "input_tokens": 2048,
                "output_tokens": 256,
                "cached_input_tokens": 512,
                "provider": "xiaomixiaomixiaomi",
                "model": "mimo-v2.5-promimo-v2.5-promimo-v2.5-pro",
                "recorded_at": "2026-05-18T12:04:00",
            },
        },
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    llm_usage = response.json()["llmUsage"]
    assert llm_usage["provider"] == "xiaomi"
    assert llm_usage["model"] == "mimo-v2.5-pro"


def test_session_detail_recovers_llm_usage_from_assistant_ledger_payload(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-usage",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": "收到，当前对话上下文来自 ledger。",
            "llmUsage": {
                "source": "provider_usage",
                "inputTokens": 111,
                "outputTokens": 22,
                "totalTokens": 133,
                "cachedInputTokens": 0,
                "recordedAt": "2026-05-18T12:05:00",
            },
        },
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    assert response.json()["llmUsage"]["source"] == "provider_usage"
    assert response.json()["llmUsage"]["inputTokens"] == 111
    assert response.json()["llmUsage"]["outputTokens"] == 22


def test_persist_turn_result_records_missing_llm_usage_without_estimate(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    events: list[dict[str, object]] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: events.append({"args": args, "kwargs": kwargs}) or {"accepted": True},
    )
    session_service._set_session_running("session-live", True, turn_id="turn-missing-usage")

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "completed",
            "summary": "已完成。",
            "raw_output": "已完成。",
            "outcome": "done",
            "tool_call_count": 0,
            "tool_trace": [],
        },
        turn_id="turn-missing-usage",
    )

    conversation = load_chat_state(tmp_path)["conversations"][0]
    assert "last_llm_usage" not in conversation
    assert not conversation.get("messages")
    detail = session_service.get_session_detail("session-live")
    assistant_metadata = detail["messages"][-1].get("metadata")
    llm_usage = assistant_metadata["llmUsage"]
    assert assistant_metadata["turnId"] == "turn-missing-usage"
    assert llm_usage["source"] == "missing"
    assert llm_usage["inputTokens"] == 0
    assert detail["llmUsage"]["source"] == "missing"
    assert detail["llmUsage"]["inputTokens"] == 0
    assert any(
        event["args"][:3] == ("conversation", "llm_usage", "conversation.llm_usage.missing")
        and event["kwargs"]["level"] == "warning"
        and event["kwargs"]["outcome"] == "missing"
        for event in events
    )


def test_persist_pre_model_stop_records_not_called_usage_without_warning(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    events: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: events.append({"args": args, "kwargs": kwargs}) or {"accepted": True},
    )
    session_service._set_session_running("session-live", True, turn_id="turn-before-model")
    result = session_service._build_stopped_turn_result("operator requested stop")
    result["llm_usage"] = {"source": "not_called"}

    receipt = session_service._persist_session_turn_result("session-live", result, turn_id="turn-before-model")

    assert receipt["finalStatus"] == "stopped"
    terminals = [
        event for event in load_conversation_events(tmp_path, "session-live")
        if event.event_type in {
            session_service.EVENT_TURN_COMPLETED,
            session_service.EVENT_TURN_FAILED,
            session_service.EVENT_TURN_INTERRUPTED,
        }
    ]
    assert len(terminals) == 1
    assert terminals[0].event_type == session_service.EVENT_TURN_INTERRUPTED
    assert terminals[0].payload["llmUsage"]["source"] == "not_called"
    detail = session_service.get_session_detail("session-live")
    assert detail["llmUsage"]["source"] == "not_called"
    assert detail["llmUsage"]["totalTokens"] == 0
    usage_events = [event for event in events if event["args"][:2] == ("conversation", "llm_usage")]
    assert len(usage_events) == 1
    assert usage_events[0]["args"][2] == "conversation.llm_usage.not_called"
    assert usage_events[0]["kwargs"]["level"] == "info"
    assert usage_events[0]["kwargs"]["outcome"] == "not_called"


def test_record_session_llm_usage_warns_when_runtime_scene_rejects_event(monkeypatch):
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: {"accepted": False, "reason": "no_runtime_scene"},
    )
    monkeypatch.setattr(
        session_service._debug_logger,
        "warning",
        lambda message, tag="": warnings.append((message, tag)),
    )

    session_service._record_session_llm_usage_event(
        "session-live",
        "turn-provider-usage",
        {
            "source": "provider_usage",
            "input_tokens": 1000,
            "cached_input_tokens": 250,
            "provider": "xiaomi",
            "model": "mimo-v2.5-pro",
        },
    )

    assert warnings
    assert warnings[-1][1] == "CHAT"
    assert "conversation.llm_usage.recorded" in warnings[-1][0]
    assert "no_runtime_scene" in warnings[-1][0]
    assert "session-live" in warnings[-1][0]
    assert "turn-provider-usage" in warnings[-1][0]


def test_persist_turn_result_does_not_revive_legacy_feedback_events(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: {"accepted": True},
    )
    session_service._set_session_running("session-live", True, turn_id="turn-feedback")

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "completed",
            "summary": "已完成。",
            "raw_output": "已完成。",
            "outcome": "done",
            "thought": "再查 React 链路。",
            "tool_trace": [
                {"name": "read_log", "status": "done", "summary": "opened latest log"},
                {"name": "rg", "status": "done", "summary": "searched feedbackEvents"},
            ],
            "feedback_events": [
                {
                    "sequence": 1,
                    "kind": "thought",
                    "status": "running",
                    "summary": "先看日志。",
                    "resultPreview": "先看日志。",
                },
                {
                    "sequence": 2,
                    "kind": "tool",
                    "status": "done",
                    "name": "read_log",
                    "summary": "opened latest log",
                    "relatedThoughtSequence": 1,
                },
                {
                    "sequence": 3,
                    "kind": "thought",
                    "status": "running",
                    "summary": "再查 React 链路。",
                    "resultPreview": "再查 React 链路。",
                },
                {
                    "sequence": 4,
                    "kind": "tool",
                    "status": "done",
                    "name": "rg",
                    "summary": "searched feedbackEvents",
                    "relatedThoughtSequence": 3,
                },
            ],
        },
        turn_id="turn-feedback",
    )

    detail = session_service.get_session_detail("session-live")
    assistant = detail["messages"][-1]
    assert "feedbackEvents" not in assistant
    assert "timelineItems" not in assistant
    turn_items = assistant["turnItems"]
    # The old feedback rail is no longer a public source. Result-only tool facts
    # are committed once into the durable turn-item journal instead.
    assert [item["type"] for item in turn_items] == [
        "reasoning",
        "tool_call",
        "tool_call",
        "agent_message",
    ]
    assert turn_items[0]["text"] == "再查 React 链路。"
    assert [item["toolName"] for item in turn_items[1:3]] == ["read_log", "rg"]
    assert turn_items[-1]["type"] == "agent_message"
    assert turn_items[-1]["phase"] == "final_answer"
    assert turn_items[-1]["text"] == "已完成。"


def test_session_detail_attaches_turn_timeline_once_for_tool_result_packets(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    turn_id = "turn-interleaved-dedupe"
    append_conversation_event(
        tmp_path,
        "session-live",
        turn_id,
        EVENT_TOOL_RESULT,
        status="done",
        payload={
            "toolCall": {
                "id": "tool-read-log",
                "name": "read_log",
                "feedbackSequence": 1,
                "result": "opened latest package",
            },
        },
        tool_call_id="tool-read-log",
    )
    append_conversation_event(
        tmp_path,
        "session-live",
        turn_id,
        EVENT_TOOL_RESULT,
        status="done",
        payload={
            "toolCall": {
                "id": "tool-rg",
                "name": "rg",
                "feedbackSequence": 2,
                "result": "searched session detail",
            },
        },
        tool_call_id="tool-rg",
    )
    append_conversation_event(
        tmp_path,
        "session-live",
        turn_id,
        EVENT_ASSISTANT_DELTA_COMMITTED,
        status="completed",
        payload={
            "content": "先说明现象，再给出结论。",
            "feedbackSequence": 3,
            "metadata": {"source": "session_ui_capture"},
        },
        source="session_ui_capture",
        projection_kind="assistant_timeline_segment",
    )
    append_conversation_event(
        tmp_path,
        "session-live",
        turn_id,
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": "先说明现象，再给出结论。",
            "toolCalls": [
                {"id": "tool-read-log", "name": "read_log", "status": "done"},
                {"id": "tool-rg", "name": "rg", "status": "done"},
            ],
            "feedbackEvents": [
                {"sequence": 1, "kind": "tool", "status": "done", "name": "read_log", "summary": "opened latest package"},
                {"sequence": 2, "kind": "tool", "status": "done", "name": "rg", "summary": "searched session detail"},
            ],
        },
        source="persist_session_turn_result",
    )

    detail = session_service.get_session_detail("session-live")
    turn_messages = [message for message in detail["messages"] if message.get("turnId") == turn_id]

    assert len(turn_messages) == 1
    assistant = turn_messages[0]
    assert assistant["metadata"]["kind"] == "journal_assistant_message"
    assert all(field not in assistant for field in ("content", "toolCalls", "feedbackEvents", "timelineItems", "codexTranscript"))
    assert [item["toolName"] for item in assistant["turnItems"] if item["type"] == "tool_call"] == [
        "read_log", "rg",
    ]
    assert _visible_conversation_message_text(assistant) == "先说明现象，再给出结论。"


def _append_window_test_turn(project_root, session_id: str, turn_number: int) -> None:
    turn_id = f"turn-window-{turn_number}"
    append_conversation_event(
        project_root,
        session_id,
        turn_id,
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": f"窗口问题 {turn_number}"},
    )
    append_conversation_event(
        project_root,
        session_id,
        turn_id,
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": f"窗口回答 {turn_number}",
            "toolCalls": [
                {"id": f"tool-window-{turn_number}", "name": "rg", "status": "done", "summary": f"搜索 {turn_number}"},
            ],
            "feedbackEvents": [
                {
                    "sequence": 1,
                    "kind": "tool",
                    "status": "done",
                    "name": "rg",
                    "summary": f"搜索 {turn_number}",
                },
            ],
        },
    )


def test_session_detail_window_returns_latest_messages_and_paging_metadata(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    for turn_number in range(1, 4):
        _append_window_test_turn(tmp_path, "session-live", turn_number)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live?messageLimit=4&transcriptScope=window")

    assert response.status_code == 200
    payload = response.json()
    assert [_visible_conversation_message_text(message) for message in payload["messages"]] == [
        "窗口问题 2",
        "窗口回答 2",
        "窗口问题 3",
        "窗口回答 3",
    ]
    # 索引覆盖完整投影项：seed 里带 <think>/tool_calls 的旧 assistant 消息按
    # turn-items 契约拆出的隐藏 reasoning/tool 项计入 totalMessages 与索引，
    # 但不出现在返回的 messages 里（可见序列不变，整体平移 +2）。
    assert payload["messageWindow"] == {
        "mode": "window",
        "totalMessages": 10,
        "returnedMessages": 4,
        "oldestMessageIndex": 7,
        "newestMessageIndex": 10,
        "hasEarlier": True,
        "hasLater": False,
        "nextBeforeMessageIndex": 7,
        "transcriptScope": "window",
    }


def test_session_detail_window_can_page_earlier_without_reindexing_messages(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    for turn_number in range(1, 4):
        _append_window_test_turn(tmp_path, "session-live", turn_number)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    # seed assistant 拆分项占 3/4 号索引，第一批对话消息从 5 开始；
    # before=7 取 5/6 两项（窗口问题 1 / 窗口回答 1）。
    response = client.get("/api/sessions/session-live?messageLimit=2&beforeMessageIndex=7&transcriptScope=window")

    assert response.status_code == 200
    payload = response.json()
    assert [_visible_conversation_message_text(message) for message in payload["messages"]] == [
        "窗口问题 1",
        "窗口回答 1",
    ]
    assert [message["id"] for message in payload["messages"]] == [
        "session-live-message-5",
        "session-live-message-6",
    ]
    assert payload["messageWindow"]["oldestMessageIndex"] == 5
    assert payload["messageWindow"]["newestMessageIndex"] == 6
    assert payload["messageWindow"]["hasEarlier"] is True
    assert payload["messageWindow"]["hasLater"] is True
    assert payload["messageWindow"]["nextBeforeMessageIndex"] == 5


def test_session_detail_window_can_omit_native_transcript_for_light_payloads(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    _append_window_test_turn(tmp_path, "session-live", 1)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live?messageLimit=2&transcriptScope=none")

    assert response.status_code == 200
    payload = response.json()
    assistant = payload["messages"][-1]
    assert _visible_conversation_message_text(assistant) == "窗口回答 1"
    assert all(field not in assistant for field in ("content", "toolCalls", "feedbackEvents", "timelineItems", "codexTranscript"))
    # `transcriptScope=none` is intentionally the minimal detail payload: no
    # projected tool cells are synthesized from the retired raw tool rail.
    assert all(item["type"] != "tool_call" for item in assistant["turnItems"])
    assert payload["messageWindow"]["transcriptScope"] == "none"


def test_session_detail_window_skips_heavy_codex_transcript_for_settled_turns(tmp_path, monkeypatch):
    """Chat-switch window payloads ship one minimal turn-item package only."""
    _seed_chat_state(tmp_path, task_status="done")
    _append_window_test_turn(tmp_path, "session-live", 1)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live?messageLimit=4&transcriptScope=window")

    assert response.status_code == 200
    payload = response.json()
    assistant = next(
        message
        for message in payload["messages"]
        if message["role"] == "assistant" and _visible_conversation_message_text(message) == "窗口回答 1"
    )
    assert all(field not in assistant for field in ("content", "toolCalls", "feedbackEvents", "timelineItems", "codexTranscript"))
    # Settled window turns carry one v3 item package, including final answer.
    turn_items = assistant.get("turnItems") or []
    assert turn_items, "window settled assistant must expose turnItems as UI package"
    final_items = [
        item
        for item in turn_items
        if str(item.get("phase") or "") == "final_answer"
        or str(item.get("kind") or item.get("type") or "") in {"assistant_message", "agent_message"}
    ]
    assert final_items
    assert final_items[0]["text"] == "窗口回答 1"
    assert final_items[0].get("version") == 3
    assert payload["messageWindow"]["transcriptScope"] == "window"


def test_select_chat_session_returns_windowed_detail_contract(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    for turn_number in range(1, 4):
        _append_window_test_turn(tmp_path, "session-live", turn_number)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.post("/api/sessions/session-live/select")

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "session-live"
    assert payload["messageWindow"]["mode"] == "window"
    assert payload["messageWindow"]["transcriptScope"] == "window"
    assert payload["messageWindow"]["returnedMessages"] <= 40
    # Select must not rebuild full unwindowed history for switch latency.
    assert all("codexTranscript" not in message for message in payload["messages"])


def test_lightweight_select_returns_transcript_free_handoff(tmp_path, monkeypatch):
    """UI select (Prefer: respond-async) ships a handoff, never a transcript."""

    _seed_chat_state(tmp_path, task_status="done")
    for turn_number in range(1, 4):
        _append_window_test_turn(tmp_path, "session-live", turn_number)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.ensure_agent_for_session("session-live", display_name="真实会话")

    def unexpected_history_projection(*args, **kwargs):
        pytest.fail("A transcript-free select must not project history or load a preview")

    from core.web.services.session import projection

    monkeypatch.setattr(session_service, "_session_ledger_visible_messages", unexpected_history_projection)
    monkeypatch.setattr(projection, "_load_lightweight_conversation_preview", unexpected_history_projection)

    response = client.post(
        "/api/sessions/session-live/select",
        headers={"Prefer": "respond-async"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "session-live"
    assert payload["selectedLightweight"] is True
    assert payload["agentId"] == agent["agentId"]
    assert payload["ledgerSeq"] > 0
    assert payload["messages"] == []
    assert "messageWindow" not in payload
    # The handoff must not carry any transcript payload in another field.
    assert "窗口回答" not in json.dumps(payload)


@pytest.mark.parametrize("before_index, expected_turns", [(None, [2, 3]), (7, [1])])
def test_session_window_enriches_only_returned_turns(tmp_path, monkeypatch, before_index, expected_turns):
    from core.chat import file_change_ledger

    _seed_chat_state(tmp_path, task_status="done")
    for turn_number in range(1, 4):
        _append_window_test_turn(tmp_path, "session-live", turn_number)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    file_reads = []
    header_reads = []

    def file_changes(project_root, session_id, turn_id):
        file_reads.append(turn_id)
        return [{"path": f"{turn_id}.py", "status": "modified"}]

    def turn_header(session_id, turn_id, **kwargs):
        header_reads.append(turn_id)
        return {"turnState": "completed", "turnActiveMs": 123}

    monkeypatch.setattr(file_change_ledger, "turn_file_changes", file_changes)
    monkeypatch.setattr(session_service, "_assistant_turn_header_fields", turn_header)
    messages, window, stats = session_service._session_detail_messages_with_window(
        "session-live",
        message_limit=4 if before_index is None else 2,
        before_message_index=before_index,
        transcript_scope="window",
    )

    expected_ids = [f"turn-window-{number}" for number in expected_turns]
    assert file_reads == expected_ids
    assert header_reads == expected_ids
    assert window["hasEarlier"] is True
    assert len(stats) > len(messages)
    for message in messages:
        if message["role"] == "assistant":
            assert message["metadata"]["changedFiles"] == [
                {"path": f"{message['turnId']}.py", "status": "modified"}
            ]
            assert message["turnActiveMs"] == 123


@pytest.mark.parametrize("with_live", [False, True])
@pytest.mark.parametrize("compacted_tokens", [0, 1234])
def test_session_window_statistics_match_full_normalization(tmp_path, monkeypatch, with_live, compacted_tokens):
    from core.chat import file_change_ledger
    from core.web.services.session import projection

    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_now_timestamp", lambda: "2026-10-22T04:02:00Z")
    append_conversation_event(
        tmp_path, "session-live", "turn-1", EVENT_ASSISTANT_ITEM_COMMITTED,
        status="completed",
        payload={
            "kind": "tool_call", "itemId": "tool-stat", "toolName": "rg",
            "summary": "search result", "input": "query", "output": "found", "revision": 1,
        },
    )
    usage = {
        "source": "provider_usage", "inputTokens": 8000, "outputTokens": 400,
        "cachedInputTokens": 6000, "cacheUsageObserved": True,
        "recordedAt": "2026-10-22T04:00:00Z",
    }
    raw = [
        {"role": "user", "content": "question", "turnId": "turn-1"},
        {"role": "assistant", "content": "hidden", "metadata": {"kind": "checkpoint"}},
        {"role": "assistant", "content": "first", "turnId": "turn-1"},
        {"role": "assistant", "content": "final", "turnId": "turn-1", "metadata": {"llmUsage": usage}},
        {"role": "user", "content": "next question", "turnId": "turn-2"},
        {"role": "assistant", "content": "partial", "turnId": "turn-2", "streaming": True,
         "metadata": {"turnId": "turn-2", "kind": "journal_assistant_partial"}},
    ]
    live = {
        "id": "live-message", "role": "assistant", "turnId": "turn-2", "status": "running",
        "turnItems": [{"type": "agent_message", "text": "latest partial", "phase": "final_answer"}],
        "metadata": {"turnId": "turn-2", "llmUsage": usage},
    } if with_live else None
    monkeypatch.setattr(session_service, "_ledger_visible_messages_for_session", lambda _: raw)
    monkeypatch.setattr(session_service, "_build_live_output_message", lambda _: live)
    monkeypatch.setattr(file_change_ledger, "turn_file_changes", lambda *args: [{"path": "old.py"}])
    monkeypatch.setattr(
        projection, "_session_compaction_tokens",
        lambda *args: (compacted_tokens, "2026-10-22T04:01:00Z" if compacted_tokens else ""),
    )
    baseline = session_service._normalize_messages(
        "session-live", raw, transcript_scope="none", include_timeline=False,
    )
    if live is not None:
        baseline = session_service._without_live_turn_ledger_partials(baseline, live) + [live]
    _, _, stats = session_service._session_detail_messages_with_window("session-live", message_limit=2)
    conversation = {"id": "session-live"}
    expected = session_service._session_runtime_metrics(conversation, baseline)

    assert session_service._session_runtime_metrics(conversation, stats) == expected
    assert expected["contextUsage"]["userMessageCount"] == 2
    assert expected["contextUsage"]["assistantMessageCount"] == 2
    assert expected["contextUsage"]["toolCallCount"] > 0
    assert expected["llmUsage"]["inputTokens"] == 8000
    assert expected["contextUsage"]["used"] == (compacted_tokens or 8400)


def test_session_window_reuses_one_active_branch_for_all_turns(tmp_path, monkeypatch):
    from core.chat import turn_journal

    _seed_chat_state(tmp_path, task_status="done")
    for number in range(1, 9):
        _append_window_test_turn(tmp_path, "session-live", number)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    raw = session_service._ledger_visible_messages_for_session("session-live")
    # Isolate the two detail/stat normalizations from replay, timeline and live
    # projections, which have their own legitimate branch consumers.
    monkeypatch.setattr(session_service, "_ledger_visible_messages_for_session", lambda _: raw)
    monkeypatch.setattr(
        session_service, "_assistant_timeline_events_by_turn", lambda *_a, **_k: {}
    )
    monkeypatch.setattr(session_service, "_build_live_output_message", lambda _: None)
    monkeypatch.setattr(session_service, "_assistant_turn_header_fields", lambda *a, **k: {})
    calls = []
    build_tree = turn_journal.build_journal_event_tree

    def counted_tree(events):
        calls.append(1)
        return build_tree(events)

    monkeypatch.setattr(turn_journal, "build_journal_event_tree", counted_tree)
    messages, _, stats = session_service._session_detail_messages_with_window(
        "session-live", message_limit=4, transcript_scope="window",
    )

    assert len(stats) > len(messages)
    assert len(calls) == 1


def test_session_normalization_reloads_projection_after_journal_append(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    raw = [{"role": "assistant", "content": "fallback", "turnId": "turn-refresh"}]

    def normalize():
        return session_service._normalize_messages(
            "session-refresh", raw, transcript_scope="none", include_timeline=False,
            include_display_metadata=False,
        )

    before = normalize()
    append_conversation_event(
        tmp_path, "session-refresh", "turn-refresh", EVENT_ASSISTANT_ITEM_COMMITTED,
        payload={"kind": "assistant_message", "itemId": "fresh", "text": "committed"},
    )
    after = normalize()
    assert _visible_conversation_message_text(before[0]) == "fallback"
    assert _visible_conversation_message_text(after[0]) == "committed"
    append_conversation_event(
        tmp_path, "session-refresh", "turn-refresh", "branch_rebase",
        payload={"operation": "head_select", "fromEventId": ""},
    )
    assert _visible_conversation_message_text(normalize()[0]) == "fallback"


def test_session_normalization_rejects_cross_session_projection():
    from core.web.services.session import projection

    with pytest.raises(ValueError, match="session"):
        session_service._normalize_messages(
            "other-session", [], journal_projection=projection._SessionJournalProjection("session"),
        )


def test_session_detail_snapshot_publish_uses_windowed_detail_by_default(monkeypatch):
    subscriber: queue.Queue[dict[str, object]] = queue.Queue()
    captured_calls: list[dict[str, object]] = []

    def fake_get_session_detail(
        session_id,
        *,
        message_limit=None,
        before_message_index=None,
        transcript_scope="all",
    ):
        captured_calls.append(
            {
                "sessionId": session_id,
                "messageLimit": message_limit,
                "beforeMessageIndex": before_message_index,
                "transcriptScope": transcript_scope,
            }
        )
        return {
            "id": session_id,
            "ledgerSeq": 7,
            "currentPhase": "ready",
            "messages": [{"id": "message-latest", "role": "assistant", "content": "latest"}],
            "messageWindow": {
                "mode": "window",
                "totalMessages": 120,
                "returnedMessages": 1,
                "oldestMessageIndex": 120,
                "newestMessageIndex": 120,
                "hasEarlier": True,
                "hasLater": False,
                "nextBeforeMessageIndex": 120,
                "transcriptScope": "window",
            },
        }

    monkeypatch.setattr(session_service, "get_session_detail", fake_get_session_detail)
    session_service._register_session_stream_subscriber("session-live", subscriber)
    try:
        session_service._publish_session_detail_snapshot("session-live")
        event = subscriber.get_nowait()
    finally:
        session_service._unregister_session_stream_subscriber("session-live", subscriber)

    assert captured_calls == [
        {
            "sessionId": "session-live",
            "messageLimit": 40,
            "beforeMessageIndex": None,
            "transcriptScope": "window",
        }
    ]
    assert event["type"] == "session_detail"
    assert event["detail"]["messageWindow"]["transcriptScope"] == "window"


def test_persist_turn_result_does_not_project_completed_legacy_feedback_statuses(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: {"accepted": True},
    )
    session_service._set_session_running("session-live", True, turn_id="turn-feedback-status")

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "completed",
            "summary": "已完成。",
            "raw_output": "已完成。",
            "outcome": "done",
            "feedback_events": [
                {"sequence": 1, "kind": "thought", "status": "completed", "summary": "思考完成。"},
                {"sequence": 2, "kind": "tool", "status": "succeeded", "name": "cli_tool", "summary": "命令完成。"},
                {"sequence": 3, "kind": "status", "status": "finished", "name": "model_request", "summary": "模型完成。"},
            ],
        },
        turn_id="turn-feedback-status",
    )

    detail = session_service.get_session_detail("session-live")
    assistant = detail["messages"][-1]
    assert "feedbackEvents" not in assistant
    assert all(item["status"] == "completed" for item in assistant["turnItems"])
    assert assistant["turnItems"][-1]["type"] == "agent_message"


def test_persist_turn_result_does_not_project_failed_legacy_feedback_statuses(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: {"accepted": True},
    )
    session_service._set_session_running("session-live", True, turn_id="turn-feedback-failed")

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "failed",
            "summary": "模型请求失败。",
            "raw_output": "模型请求失败。",
            "outcome": "failed",
            "feedback_events": [
                {"sequence": 1, "kind": "status", "status": "running", "name": "context_prepare", "summary": "准备上下文。"},
                {"sequence": 2, "kind": "status", "status": "running", "name": "agent_prepare", "summary": "绑定 Agent。"},
                {"sequence": 3, "kind": "tool", "status": "done", "name": "cli_tool", "summary": "命令完成。"},
                {"sequence": 4, "kind": "status", "status": "running", "name": "model_request", "summary": "请求模型。"},
            ],
        },
        turn_id="turn-feedback-failed",
    )

    detail = session_service.get_session_detail("session-live")
    # Failed turns no longer project an error assistant message to the journal;
    # the failure surfaces through lastTurnError only.
    assert not any(
        message.get("metadata", {}).get("kind") == "turn_error"
        for message in detail["messages"]
    )
    assert detail["lastTurnError"] is not None
    assert all("feedbackEvents" not in message for message in detail["messages"])


def test_persist_provider_failure_keeps_bounded_retry_history(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: {"accepted": True},
    )
    session_service._set_session_running("session-live", True, turn_id="turn-retry-failed")

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "failed",
            "summary": "provider_protocol_error: server_error upstream failed",
            "raw_output": "provider_protocol_error: server_error upstream failed",
            "error": "provider_protocol_error: server_error upstream failed",
            "outcome": "failed",
            "feedback_events": [
                {
                    "sequence": 1,
                    "kind": "status",
                    "status": "running",
                    "name": "model_retry",
                    "attempt": 1,
                    "maxAttempts": 5,
                    "category": "server_error",
                    "summary": "模型连接正在重试...\n第 1/5 次；原因：server_error。",
                },
                {
                    "sequence": 2,
                    "kind": "status",
                    "status": "running",
                    "name": "model_retry",
                    "attempt": 2,
                    "maxAttempts": 5,
                    "category": "server_error",
                    "summary": "模型连接正在重试...\n第 2/5 次；原因：server_error。",
                },
            ],
            "llm_failure": {
                "category": "server_error",
                "retryable": True,
                "attempts": 5,
                "max_attempts": 5,
                "consecutive_failures": 5,
                "stop_reason": "retry budget exhausted",
            },
        },
        turn_id="turn-retry-failed",
    )

    detail = session_service.get_session_detail("session-live")
    assert detail["lastTurnError"] is not None
    assert detail["lastTurnError"]["retryHistory"] == [
        {"attempt": 1, "maxAttempts": 5, "category": "server_error"},
        {"attempt": 2, "maxAttempts": 5, "category": "server_error"},
        {"attempt": 5, "maxAttempts": 5, "category": "server_error"},
    ]


def test_persist_tool_trace_without_conclusion_stays_resumable(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: {"accepted": True},
    )
    session_service._set_session_running("session-live", True, turn_id="turn-tool-visible")

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "completed",
            "summary": "你好！我是 Vibelution agent，目前工作区状态正常。有什么可以帮你的吗？",
            "raw_output": "你好！我是 Vibelution agent，目前工作区状态正常。有什么可以帮你的吗？",
            "tool_call_count": 1,
            "tool_trace": [
                {
                    "name": "get_git_status_summary_tool",
                    "status": "done",
                    "summary": "工作区干净。",
                }
            ],
            "feedback_events": [
                {"sequence": 1, "kind": "status", "status": "running", "name": "context_prepare", "summary": "准备上下文。"},
                {"sequence": 2, "kind": "tool", "status": "done", "name": "get_git_status_summary_tool", "summary": "工作区干净。"},
                {"sequence": 3, "kind": "thought", "status": "running", "summary": "现在可以回应用户。"},
            ],
        },
        turn_id="turn-tool-visible",
    )

    conversation = load_chat_state(tmp_path)["conversations"][0]
    # A tool-backed greeting that closes with a next-action offer ("有什么可以帮你")
    # carries a next-action signal, so the terminal-state policy treats it as a
    # completed turn (ready) instead of leaving it resumable.
    assert conversation["last_turn_status"] == "ready"

    journal_events = load_conversation_events(tmp_path, "session-live")
    completed_event = next(item for item in reversed(journal_events) if item.event_type == "turn_completed")
    assert completed_event.status == "completed"
    assert completed_event.payload["resultStatus"] == "completed"
    assert completed_event.payload["finalStatus"] == "completed"

    detail = session_service.get_session_detail("session-live")
    assistant = detail["messages"][-1]
    assert _visible_conversation_message_text(assistant) == "你好！我是 Vibelution agent，目前工作区状态正常。有什么可以帮你的吗？"
    assert "feedbackEvents" not in assistant


def test_persist_turn_result_records_provider_llm_usage(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    events: list[dict[str, object]] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: events.append({"args": args, "kwargs": kwargs}) or {"accepted": True},
    )
    session_service._set_session_running("session-live", True, turn_id="turn-provider-usage")

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "completed",
            "summary": "已完成。",
            "raw_output": "已完成。",
            "outcome": "done",
            "tool_call_count": 0,
            "tool_trace": [],
            "llm_usage": {
                "source": "provider_usage",
                "input_tokens": 1500,
                "output_tokens": 120,
                "cached_input_tokens": 300,
                "cache_creation_input_tokens": 450,
            },
        },
        turn_id="turn-provider-usage",
    )

    conversation = load_chat_state(tmp_path)["conversations"][0]
    assert "last_llm_usage" not in conversation
    assert not conversation.get("messages")
    detail = session_service.get_session_detail("session-live")
    assistant_metadata = detail["messages"][-1]["metadata"]
    assert assistant_metadata["llmUsage"]["inputTokens"] == 1500
    assert assistant_metadata["llmUsage"]["cacheCreationInputTokens"] == 450
    assert assistant_metadata["llmUsage"]["cacheHitRate"] == pytest.approx(0.2)
    assert detail["llmUsage"]["source"] == "provider_usage"
    assert detail["llmUsage"]["inputTokens"] == 1500
    assert any(
        event["args"][:3] == ("conversation", "llm_usage", "conversation.llm_usage.recorded")
        and event["kwargs"]["fields"]["inputTokens"] == 1500
        and event["kwargs"]["fields"]["cacheCreationInputTokens"] == 450
        and event["kwargs"]["fields"]["uncachedInputTokens"] == 1200
        for event in events
    )


def test_persist_turn_usage_enriches_existing_canonical_assistant(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: {"accepted": True},
    )
    turn_id = "turn-canonical-provider-usage"
    append_conversation_event(
        tmp_path,
        "session-live",
        turn_id,
        EVENT_ASSISTANT_ITEM_COMMITTED,
        status="completed",
        payload={
            "kind": "assistant_message",
            "channel": "answer",
            "phase": "final_answer",
            "text": "CACHE-PROBE-B-OK",
            "invocationId": "invocation-usage",
            "itemId": "item-usage",
            "revision": 1,
        },
    )
    session_service._set_session_running("session-live", True, turn_id=turn_id)

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "completed",
            "summary": "CACHE-PROBE-B-OK",
            "raw_output": "CACHE-PROBE-B-OK",
            "outcome": "done",
            "tool_call_count": 0,
            "tool_trace": [],
            "llm_usage": {
                "source": "provider_usage",
                "input_tokens": 15418,
                "output_tokens": 9,
                "cached_input_tokens": 15360,
            },
        },
        turn_id=turn_id,
    )

    journal_events = load_conversation_events(tmp_path, "session-live")
    completed_event = next(item for item in reversed(journal_events) if item.event_type == "turn_completed")
    assert completed_event.payload["llmUsage"]["cachedInputTokens"] == 15360
    detail = session_service.get_session_detail("session-live")
    assistant = detail["messages"][-1]
    assert _visible_conversation_message_text(assistant) == "CACHE-PROBE-B-OK"
    assert "content" not in assistant
    assert assistant["metadata"]["llmUsage"]["source"] == "provider_usage"
    assert detail["llmUsage"]["cachedInputTokens"] == 15360


def test_persist_turn_result_exposes_previous_context_and_cache_composition(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-cache-history",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": "上一轮回答",
            "llmUsage": {
                "source": "provider_usage",
                "inputTokens": 500,
                "outputTokens": 40,
                "cachedInputTokens": 100,
                "cacheCreationInputTokens": 0,
                "recordedAt": "2026-05-18T12:05:00",
            },
        },
    )
    session_service._set_session_running("session-live", True, turn_id="turn-context-composition")

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "completed",
            "summary": "已完成。",
            "raw_output": "已完成。",
            "outcome": "done",
            "tool_call_count": 0,
            "tool_trace": [],
            "context_composition": {
                "turnId": "turn-context-composition",
                "recordedAt": "2026-05-18T12:06:00",
                "source": "runtime_assembly",
                "modelInputOrdering": ["history", "current_user"],
                "segments": [
                    {
                        "key": "current_user",
                        "label": "current user",
                        "chars": 8,
                        "tokens": 4,
                        "itemCount": 1,
                        "source": "raw_user_message",
                        "description": "safe summary",
                        "contentPreview": "本轮输入：请审查缓存圆环的外圈分段",
                        "cachePolicy": "never_cache",
                        "includedInModelInput": True,
                    },
                    {
                        "key": "history",
                        "label": "history",
                        "chars": 120,
                        "tokens": 50,
                        "itemCount": 2,
                        "source": "seed_chat_history",
                        "description": "safe summary",
                        "contentPreview": "历史摘要：上一轮确认要显示真实/计算/总均命中",
                        "cachePolicy": "prefix_candidate",
                        "includedInModelInput": True,
                    },
                ],
            },
            "llm_usage": {
                "source": "provider_usage",
                "input_tokens": 1000,
                "output_tokens": 80,
                "cached_input_tokens": 250,
                "cache_creation_input_tokens": 125,
                "provider": "xiaomi",
                "model": "mimo-v2.5-pro",
            },
        },
        turn_id="turn-context-composition",
    )

    detail = session_service.get_session_detail("session-live")

    assert detail["lastContextComposition"]["turnId"] == "turn-context-composition"
    assert [item["key"] for item in detail["lastContextComposition"]["segments"]] == ["current_user", "history"]
    assert "已完成" not in json.dumps(detail["lastContextComposition"], ensure_ascii=False)
    assert detail["lastCacheComposition"]["source"] == "provider_usage"
    assert detail["lastCacheComposition"]["inputTokens"] == 1000
    assert detail["lastCacheComposition"]["cachedInputTokens"] == 250
    assert detail["lastCacheComposition"]["cacheCreationInputTokens"] == 125
    assert detail["lastCacheComposition"]["uncachedInputTokens"] == 750
    assert [item["key"] for item in detail["lastCacheComposition"]["segments"]] == ["cached", "cache_write", "uncached"]
    assert detail["cacheUsage"]["totalInputTokens"] == 1500
    assert detail["cacheUsage"]["totalCachedInputTokens"] == 350
    assert detail["cacheUsage"]["totalObservedTurnCount"] == 2
    assert detail["cacheUsage"]["totalCacheHitRate"] == pytest.approx(350 / 1500)
    assert detail["lastCacheComposition"]["computedInputTokens"] == 1000
    assert detail["lastCacheComposition"]["computedCachedInputTokens"] == 996
    assert detail["lastCacheComposition"]["computedUncachedInputTokens"] == 4
    assert detail["lastCacheComposition"]["computedCacheHitRate"] == pytest.approx(0.996)
    assert detail["lastCacheComposition"]["upperBoundInputTokens"] == 1000
    assert detail["lastCacheComposition"]["upperBoundCachedInputTokens"] == 996
    assert detail["lastCacheComposition"]["upperBoundUncachedInputTokens"] == 4
    assert detail["lastCacheComposition"]["upperBoundCacheHitRate"] == pytest.approx(0.996)
    assert detail["lastCacheComposition"]["calibratedCachedInputTokens"] == 250
    assert detail["lastCacheComposition"]["calibratedCacheHitRate"] == pytest.approx(0.25)
    assert detail["lastCacheComposition"]["predictedInputTokens"] == 1000
    assert detail["lastCacheComposition"]["predictedCachedInputTokens"] == 996
    assert detail["lastCacheComposition"]["predictedUncachedInputTokens"] == 4
    assert detail["lastCacheComposition"]["predictedCacheHitRate"] == pytest.approx(0.996)
    assert detail["lastCacheComposition"]["computedOverestimatedInputTokens"] == 746
    assert detail["lastCacheComposition"]["providerExtraCachedInputTokens"] == 0
    assert detail["lastCacheComposition"]["calibrationStatus"] == "provider_lower_than_computed"
    assert detail["lastCacheComposition"]["predictionStatus"] == "computed_upper_bound"
    assert "Xiaomi/MiMo" in detail["lastCacheComposition"]["calibrationReason"]
    assert "stable prompt-prefix" in detail["lastCacheComposition"]["predictionReason"]
    assert detail["lastCacheComposition"]["averageInputTokens"] == 1500
    assert detail["lastCacheComposition"]["averageCachedInputTokens"] == 350
    assert detail["lastCacheComposition"]["averageObservedTurnCount"] == 2
    assert detail["lastCacheComposition"]["averageCacheHitRate"] == pytest.approx(350 / 1500)
    computed_segments = detail["lastCacheComposition"]["computedSegments"]
    assert [item["key"] for item in computed_segments] == [
        "system_prompt",
        "agent_protocol",
        "tool_descriptions",
        "tool_schema",
        "provider_unmapped",
        "history",
        "current_user",
    ]
    assert sum(item["tokens"] for item in computed_segments[:5]) == 946
    assert computed_segments[0]["tokens"] == 132
    assert computed_segments[0]["status"] == "computed_hit"
    assert computed_segments[0]["source"] == "provider_input_remainder"
    assert computed_segments[0]["promptCategory"] == "system_prompt"
    assert computed_segments[0]["estimated"] is True
    assert "系统提示词估算段" in computed_segments[0]["contentPreview"]
    assert computed_segments[2]["promptCategory"] == "tool_descriptions"
    assert computed_segments[3]["promptCategory"] == "tool_schema"
    assert computed_segments[5]["status"] == "computed_hit"
    assert computed_segments[5]["contentPreview"] == "历史摘要：上一轮确认要显示真实/计算/总均命中"
    assert computed_segments[6]["status"] == "computed_miss"
    assert computed_segments[6]["contentPreview"] == "本轮输入：请审查缓存圆环的外圈分段"
    calibrated_segments = detail["lastCacheComposition"]["calibratedSegments"]
    assert [item["key"] for item in calibrated_segments] == [
        "system_prompt",
        "agent_protocol",
        "tool_descriptions",
        "tool_schema",
        "provider_unmapped",
        "history",
        "current_user",
    ]
    assert calibrated_segments[0]["observedStatus"] == "observed_miss"
    assert calibrated_segments[0]["observedMissedInputTokens"] == 132
    assert calibrated_segments[1]["observedStatus"] == "observed_miss"
    assert calibrated_segments[1]["observedMissedInputTokens"] == 132
    assert calibrated_segments[2]["observedStatus"] == "observed_miss"
    assert calibrated_segments[2]["observedMissedInputTokens"] == 189
    assert calibrated_segments[3]["observedStatus"] == "observed_partial"
    assert calibrated_segments[3]["observedCachedInputTokens"] == 104
    assert calibrated_segments[3]["observedMissedInputTokens"] == 293
    assert sum(item["computedOverestimatedInputTokens"] for item in calibrated_segments) == 746
    assert calibrated_segments[4]["observedStatus"] == "observed_hit"
    assert calibrated_segments[4]["observedCachedInputTokens"] == 96
    assert calibrated_segments[5]["observedStatus"] == "observed_hit"
    assert calibrated_segments[5]["observedCachedInputTokens"] == 50
    assert calibrated_segments[6]["observedStatus"] == "computed_miss"
    assert calibrated_segments[6]["observedMissedInputTokens"] == 4


def test_cache_composition_context_manifest_adds_bounded_content_previews(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    conversation = load_chat_state(tmp_path)["conversations"][0]

    manifest = session_service._build_last_context_composition(
        conversation=conversation,
        turn_id="turn-preview",
        user_message="请把外圈每段都显示提示词内容，并且不要让小段无法 hover。",
        history_messages=[
            {"role": "user", "content": "上一轮我要求用圆圈显示计算命中。"},
            {"role": "assistant", "content": "已经实现双层圆环，但外圈同色段不容易审查。"},
        ],
        active_task={
            "kind": "chat_turn",
            "status": "running",
            "title": "缓存圆环细节",
            "goal": "显示外圈分段内容摘要",
        },
        runtime_context_block="Agent 上下文：稳定系统前缀。",
        guidance_context_block="最近操作指导：按顺序修复。",
        guidance_context_included=True,
    )

    by_key = {item["key"]: item for item in manifest["segments"]}
    assert by_key["current_user"]["contentPreview"] == "请把外圈每段都显示提示词内容，并且不要让小段无法 hover。"
    assert "上一轮我要求用圆圈显示计算命中" in by_key["history"]["contentPreview"]
    assert by_key["agent_context"]["contentPreview"] == "Agent 上下文：稳定系统前缀。"
    assert by_key["guidance"]["contentPreview"] == "最近操作指导：按顺序修复。"


def test_context_manifest_expands_agent_context_segments_for_cache_audit(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    conversation = load_chat_state(tmp_path)["conversations"][0]

    manifest = session_service._build_last_context_composition(
        conversation=conversation,
        turn_id="turn-agent-context-segments",
        user_message="审查外环提示词分段",
        history_messages=[],
        active_task=None,
        runtime_context_block="agent static + project rules",
        dynamic_runtime_context_block="registry dynamic state",
        dynamic_runtime_context_included=True,
        runtime_context_segments=[
            {
                "key": "agent_runtime",
                "block": "Agent Runtime Context\nAgentCode: A014",
                "placement": "cache_prefix",
                "stability": "agent_static",
                "chars": 38,
                "hash": "agent-hash",
            },
            {
                "key": "prompt_template",
                "block": "Agent prompt template\nFollow project rules.",
                "placement": "cache_prefix",
                "stability": "agent_static",
                "chars": 43,
                "hash": "prompt-hash",
            },
            {
                "key": "project_agent_registry",
                "block": "Registry active work snapshot",
                "placement": "volatile_turn",
                "stability": "turn_dynamic",
                "chars": 29,
                "hash": "registry-hash",
            },
        ],
    )

    by_key = {item["key"]: item for item in manifest["segments"]}
    assert "agent_context" not in by_key
    assert by_key["agent_runtime"]["kind"] == "agent_spec"
    assert by_key["agent_runtime"]["cachePolicy"] == "cacheable"
    assert by_key["agent_runtime"]["contentPreview"].startswith("Agent Runtime Context")
    assert by_key["prompt_template"]["kind"] == "agent_spec"
    assert by_key["project_agent_registry"]["includedInModelInput"] is True
    assert by_key["project_agent_registry"]["cachePolicy"] == "volatile"
    assert by_key["project_agent_registry"]["contentPreview"] == "Registry active work snapshot"


def test_session_detail_live_context_uses_current_missing_cache_composition(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    state = load_chat_state(tmp_path)
    state["conversations"][0]["last_cache_composition"] = {
        "turnId": "previous-turn",
        "recordedAt": "2026-05-18T12:05:00",
        "source": "provider_usage",
        "inputTokens": 1000,
        "cachedInputTokens": 250,
        "uncachedInputTokens": 750,
    }
    save_chat_state(tmp_path, state)
    session_service._set_session_running("session-live", True, turn_id="live-turn")
    session_service._set_session_live_context_composition(
        "session-live",
        {
            "turnId": "live-turn",
            "recordedAt": "2026-05-18T12:07:00",
            "source": "runtime_assembly",
            "segments": [
                {
                    "key": "current_user",
                    "label": "current user",
                    "chars": 10,
                    "tokens": 5,
                    "itemCount": 1,
                }
            ],
        },
        turn_id="live-turn",
    )

    try:
        detail = session_service.get_session_detail("session-live")
    finally:
        session_service._set_session_running("session-live", False, turn_id="live-turn")
        session_service._clear_session_live_output("session-live", turn_id="live-turn")

    assert detail["lastContextComposition"]["turnId"] == "live-turn"
    assert detail["lastCacheComposition"]["turnId"] == "live-turn"
    assert detail["lastCacheComposition"]["source"] == "missing"
    assert detail["lastCacheComposition"]["inputTokens"] == 0
    assert detail["lastCacheComposition"]["segments"][0]["key"] == "missing"


def test_provider_failure_persists_previous_context_composition_with_missing_cache(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    session_service._set_session_running("session-live", True, turn_id="turn-context-failure")

    session_service._persist_session_turn_result(
        "session-live",
        {
            "status": "failed_provider",
            "error": (
                "provider_protocol_error: litellm.BadGatewayError: "
                "OpenAIException - upstream request failed"
            ),
            "summary": "模型服务上游暂时失败，本轮没有完成。",
            "context_composition": {
                "turnId": "turn-context-failure",
                "segments": [
                    {
                        "key": "current_user",
                        "label": "current user",
                        "chars": 10,
                        "tokens": 5,
                        "itemCount": 1,
                    }
                ],
            },
        },
        turn_id="turn-context-failure",
    )

    detail = session_service.get_session_detail("session-live")

    assert detail["lastContextComposition"]["turnId"] == "turn-context-failure"
    assert detail["lastContextComposition"]["segments"][0]["key"] == "current_user"
    assert detail["lastCacheComposition"]["source"] == "missing"
    assert detail["lastCacheComposition"]["segments"][0]["key"] == "missing"
    # Provider failures no longer persist error assistant messages to the journal;
    # the sanitized failure surfaces through lastTurnError only.
    assert not any(
        message.get("metadata", {}).get("kind") == "turn_error"
        for message in detail["messages"]
    )
    assert detail["lastTurnError"] is not None
    assert detail["lastTurnError"]["errorType"] == "provider_upstream_error"


def test_session_detail_keeps_persisted_tool_only_assistant_message(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-tool-only",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": "<state",
            "toolCalls": [
                {"name": "read_file_tool", "status": "done", "summary": "session_service.py"},
            ],
        },
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    payload = response.json()
    assistant = payload["messages"][-1]
    assert assistant["role"] == "assistant"
    assert "content" not in assistant
    assert "toolCalls" not in assistant
    assert [item["toolName"] for item in assistant["turnItems"] if item["type"] == "tool_call"] == ["read_file_tool"]


_PENDING_QUESTION_CONTRACT_SLOT = {
    "id": "pq-contract-1",
    "questionText": "要把简报发给全员吗？",
    "askedAt": "2026-05-18T11:58:00",
    "turnId": "turn-ask-contract",
    "consumedAt": "",
}


def _seed_pending_question_state(tmp_path) -> None:
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-live",
                "title": "待回答会话",
                "updated_at": "2026-05-18T12:00:00",
                "last_turn_status": "ready",
                "pendingQuestion": dict(_PENDING_QUESTION_CONTRACT_SLOT),
                "messages": [
                    {
                        "role": "user",
                        "content": "继续",
                        "timestamp": "2026-05-18T11:55:00",
                    },
                ],
            }
        ],
    )


def test_session_detail_projects_pending_question_contract(tmp_path, monkeypatch):
    _seed_pending_question_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    detail = client.get("/api/sessions/session-live").json()
    # The detail contract always carries the key; a pending slot surfaces as
    # the public four-field shape only — consumption internals stay internal.
    assert detail["pendingQuestion"] == {
        "id": "pq-contract-1",
        "questionText": "要把简报发给全员吗？",
        "askedAt": "2026-05-18T11:58:00",
        "turnId": "turn-ask-contract",
    }
    # The lightweight poll path (includeSecondary=false) carries it too.
    light_detail = client.get("/api/sessions/session-live?includeSecondary=false").json()
    assert light_detail["pendingQuestion"] == detail["pendingQuestion"]

    # A consumed slot reads null; the key itself never disappears.
    state = load_chat_state(tmp_path)
    state["conversations"][0]["pendingQuestion"]["consumedAt"] = "2026-05-18T12:01:00"
    save_chat_state(tmp_path, state)
    consumed_detail = client.get("/api/sessions/session-live").json()
    assert "pendingQuestion" in consumed_detail
    assert consumed_detail["pendingQuestion"] is None


def test_session_detail_pending_question_is_null_without_slot(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    detail = client.get("/api/sessions/session-live").json()

    assert "pendingQuestion" in detail
    assert detail["pendingQuestion"] is None


def test_session_summary_projection_omits_pending_question(tmp_path, monkeypatch):
    _seed_pending_question_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.ensure_agent_for_session("session-live", display_name="真实会话")

    summaries = client.get("/api/sessions").json()
    # The pendingQuestion key is detail-only: the summary whitelist (and with
    # it the list cache and index stream patch) stays without it.
    assert summaries
    assert all("pendingQuestion" not in summary for summary in summaries)
