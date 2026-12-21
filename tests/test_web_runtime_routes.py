import copy
import json
import os
import shutil
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from config.public_config import load_public_config
from core.infrastructure.feature_gate import FeatureDecision
from core.launcher import desktop_session_store
from core.launcher import service as standalone_launcher_service
from core.runtime_manager.work_run_store import WorkRunStore
from core.ui.chat_state import save_chat_state
from core.web import app as web_app
from core.web import lifecycle as web_lifecycle
from core.web.middleware import runtime_scene_api
from core.web.app import create_app
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.services import (
    agent_directory_service,
    agent_mode_binding_service,
    chat_room_service,
    log_service,
    runtime_scene_service,
    runtime_service,
    self_evolution_autonomous_loop_orchestrator,
    self_evolution_control_service,
    self_evolution_service,
    session_service,
    supervised_control_service,
)
from core.web.services.team_workflow.source_collection import runs as source_collection_runs
from tests.helpers.web_chat_state import _bind_seeded_session_agent
from tests.helpers.web_runtime_scene import _runtime_scene_local_index_parts, _seed_runtime_scene_bundle

pytestmark = pytest.mark.serial


@pytest.fixture(autouse=True)
def _pin_runtime_web_language_zh(monkeypatch):
    """Pin runtime status texts to their zh variants.

    runtime_service resolves every bilingual text_for() status line and
    lifecycle block message through get_web_language(), which reads the live
    operator config's ui.language.  Without a pin these tests inherit the
    operator machine's locale (the machine language may already be "en"), so
    pin the product default zh (i18n.DEFAULT_LANGUAGE).  Tests that exercise
    English explicitly re-patch get_web_language locally and still win.
    """

    monkeypatch.setattr(runtime_service, "get_web_language", lambda: "zh")


_TEST_SERVING_DIST = Path(__file__).resolve().parents[1] / "web"


def _create_test_app():
    """Pin API-only test apps to the checked-in SPA shell directory.

    A production app pins an immutable built release during construction.  This
    route module exercises API behavior without building a frontend, so use the
    existing source shell as the stable directory that lets route bootstrap
    mount.  Static-route tests override this state with their temporary dist.
    """

    app = create_app()
    app.state.serving_frontend_dist = str(_TEST_SERVING_DIST)
    return app


client = TestClient(_create_test_app(), headers={CONTROL_TOKEN_HEADER: get_control_token()})


@pytest.fixture(autouse=True)
def disable_runtime_manager_live_control(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(supervised_control_service, "_runtime_manager_live_control_enabled", lambda: False)
    monkeypatch.setattr(self_evolution_control_service, "_runtime_manager_live_control_enabled", lambda: False)


@pytest.fixture(autouse=True)
def isolate_live_desktop_session(monkeypatch: pytest.MonkeyPatch):
    """Keep runtime-summary unit tests independent of a concurrently running Electron shell."""

    default_db_path = desktop_session_store.DESKTOP_SESSION_DB_PATH
    original_workbench_projection = desktop_session_store.latest_active_workbench_projection
    original_provider_projection = desktop_session_store.latest_active_window_provider_projection

    def workbench_projection():
        if desktop_session_store.DESKTOP_SESSION_DB_PATH == default_db_path:
            return {}
        return original_workbench_projection()

    def provider_projection(**kwargs):
        if desktop_session_store.DESKTOP_SESSION_DB_PATH == default_db_path:
            return {}
        return original_provider_projection(**kwargs)

    monkeypatch.setattr(desktop_session_store, "latest_active_workbench_projection", workbench_projection)
    monkeypatch.setattr(desktop_session_store, "latest_active_window_provider_projection", provider_projection)


@pytest.fixture(autouse=True)
def isolate_evolution_live_state():
    self_evolution_service.invalidate_self_evolution_overview_cache()
    with supervised_control_service._RUN_STATE_LOCK:
        supervised_control_service._RUN_STATES.clear()
        supervised_control_service._RUN_CONTROLLERS.clear()
        supervised_control_service._ACTIVE_RUN_ID = None
    with supervised_control_service._RUN_SUBSCRIBERS_LOCK:
        supervised_control_service._RUN_SUBSCRIBERS.clear()
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES.clear()
        self_evolution_control_service._RUN_INTERNALS.clear()
        self_evolution_control_service._ACTIVE_RUN_ID = None
    with self_evolution_control_service._RUN_SUBSCRIBERS_LOCK:
        self_evolution_control_service._RUN_SUBSCRIBERS.clear()
    yield
    self_evolution_service.invalidate_self_evolution_overview_cache()
    with supervised_control_service._RUN_STATE_LOCK:
        supervised_control_service._RUN_STATES.clear()
        supervised_control_service._RUN_CONTROLLERS.clear()
        supervised_control_service._ACTIVE_RUN_ID = None
    with supervised_control_service._RUN_SUBSCRIBERS_LOCK:
        supervised_control_service._RUN_SUBSCRIBERS.clear()
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES.clear()
        self_evolution_control_service._RUN_INTERNALS.clear()
        self_evolution_control_service._ACTIVE_RUN_ID = None
    with self_evolution_control_service._RUN_SUBSCRIBERS_LOCK:
        self_evolution_control_service._RUN_SUBSCRIBERS.clear()


def _seed_chat_state(project_root, *, task_status="reading", active_task=None, conversations=None):
    seeded_conversations = conversations
    if seeded_conversations is None:
        seeded_conversations = [
            {
                "conversation_id": "session-live",
                "title": "真实会话",
                "updated_at": "2026-05-18T12:00:00",
                "last_turn_status": "failed" if task_status == "failed" else "ready",
                "active_task": active_task,
                "messages": [
                    {
                        "role": "user",
                        "content": "继续前端开发",
                        "timestamp": "2026-05-18T11:55:00",
                    },
                    {
                        "role": "assistant",
                        "content": "<think>internal</think>\n\n已经接到真实状态了。",
                        "timestamp": "2026-05-18T11:56:00",
                        "tool_calls": [
                            {"name": "read_file_tool"},
                            {"function": {"name": "search_code_tool"}},
                        ],
                    },
                ],
            }
        ]
    save_chat_state(
        project_root,
        {
            "version": 1,
            "active_conversation_id": "session-live",
            "updated_at": "2026-05-18T12:00:00",
            "conversations": seeded_conversations,
        },
    )
    session_service._invalidate_session_list_cache()


def _reset_self_evolution_live_state() -> None:
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES.clear()
        self_evolution_control_service._ACTIVE_RUN_ID = None


def test_web_control_token_endpoint_is_local_and_required_for_mutations():
    guarded_client = TestClient(_create_test_app())

    token_response = guarded_client.get("/api/control-token")
    assert token_response.status_code == 200
    token_payload = token_response.json()
    assert token_payload["header"] == CONTROL_TOKEN_HEADER
    assert token_payload["controlToken"]

    read_response = guarded_client.get("/api/health")
    assert read_response.status_code == 200

    rejected_response = guarded_client.post("/api/runtime/shutdown")
    assert rejected_response.status_code == 403
    assert "control token" in rejected_response.json()["detail"]

    accepted_client = TestClient(_create_test_app(), headers={CONTROL_TOKEN_HEADER: token_payload["controlToken"]})
    accepted_response = accepted_client.post(
        "/api/runtime/browser-telemetry",
        json={"phase": "page", "eventCode": "probe", "message": "accepted"},
    )
    assert accepted_response.status_code == 202

def test_web_control_guard_rejects_untrusted_origin_even_with_token():
    guarded_client = TestClient(_create_test_app())

    response = guarded_client.post(
        "/api/runtime/browser-telemetry",
        headers={
            CONTROL_TOKEN_HEADER: get_control_token(),
            "Origin": "https://example.invalid",
        },
        json={"phase": "page", "eventCode": "probe", "message": "blocked"},
    )

    assert response.status_code == 403
    assert "origin" in response.json()["detail"].lower()

def test_web_control_token_endpoint_rejects_untrusted_origin():
    guarded_client = TestClient(_create_test_app())

    response = guarded_client.get(
        "/api/control-token",
        headers={"Origin": "https://example.invalid"},
    )

    assert response.status_code == 403
    assert "origin" in response.json()["detail"].lower()

def test_web_control_guard_rejects_untrusted_host_by_default():
    guarded_client = TestClient(_create_test_app(), base_url="http://192.168.20.30:8000")

    response = guarded_client.get("/api/control-token")

    assert response.status_code == 403
    assert "host" in response.json()["detail"].lower()

def test_web_control_guard_allows_configured_remote_host(monkeypatch):
    monkeypatch.setenv("VIBELUTION_TRUSTED_WEB_HOSTS", "192.168.20.30")
    guarded_client = TestClient(_create_test_app(), base_url="http://192.168.20.30:8000")

    response = guarded_client.get(
        "/api/control-token",
        headers={"Origin": "http://192.168.20.30:8000"},
    )

    assert response.status_code == 200
    assert response.json()["controlToken"]

def test_static_assets_allow_same_origin_referer_on_custom_port(tmp_path):
    dist_dir = tmp_path / "web-dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text("<!doctype html><html><body>app</body></html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")

    temp_app = create_app()
    temp_app.state.serving_frontend_dist = str(dist_dir)
    temp_client = TestClient(temp_app, base_url="http://127.0.0.1:8012")

    response = temp_client.get("/assets/app.js", headers={"Referer": "http://127.0.0.1:8012/"})

    assert response.status_code == 200, response.text
    assert "console.log" in response.text

def test_static_assets_reject_cross_origin_referer(tmp_path):
    dist_dir = tmp_path / "web-dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text("<!doctype html><html><body>app</body></html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")

    temp_app = create_app()
    temp_app.state.serving_frontend_dist = str(dist_dir)
    temp_client = TestClient(temp_app, base_url="http://127.0.0.1:8012")

    response = temp_client.get("/assets/app.js", headers={"Referer": "https://example.invalid/"})

    assert response.status_code == 403
    assert "referer" in response.json()["detail"].lower()

def test_runtime_summary_shape():
    response = client.get("/api/runtime/summary")
    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["agentName"] == "Vibelution"
    assert isinstance(payload["userName"], str)
    assert "userProfile" in payload
    assert set(payload["userProfile"]) == {"displayName", "bio", "preferences", "avatarPreset", "avatarImageUrl"}
    assert "mode" in payload
    assert "profile" in payload
    assert "sessionState" in payload
    assert "sessionStateLine" in payload
    assert "sessionNeedsResponse" in payload
    assert "sessionUpdatedAt" in payload
    assert "mentalState" in payload
    assert "runtimeManager" in payload
    assert "contextCompression" in payload
    assert "strategy" in payload["contextCompression"]
    assert [item["level"] for item in payload["contextCompression"]["strategy"]["levels"]] == [
        "light",
        "standard",
        "deep",
        "emergency",
    ]
    assert "workbench" in payload
    assert "workRuns" in payload
    assert "lifecycleProof" in payload
    assert "overallState" in payload["lifecycleProof"]
    assert "components" in payload["lifecycleProof"]


def test_runtime_cache_usage_marks_missing_provider_usage_as_unavailable():
    cache_usage = runtime_service._runtime_cache_usage(
        {
            "last_llm_usage": {"source": "missing"},
            "last_input_tokens": 800,
            "last_cached_input_tokens": 400,
            "turn_input_tokens": 1200,
            "turn_cached_input_tokens": 600,
            "total_input_tokens": 5000,
            "total_cached_input_tokens": 2500,
        }
    )

    assert cache_usage["source"] == "missing"
    assert cache_usage["lastInputTokens"] == 0
    assert cache_usage["turnInputTokens"] == 0
    assert cache_usage["lastCacheHitRate"] is None
    assert cache_usage["turnCacheHitRate"] is None
    assert cache_usage["totalCacheHitRate"] is None
    assert cache_usage["totalSource"] == "missing"


def test_runtime_cache_usage_projects_observed_provider_usage():
    cache_usage = runtime_service._runtime_cache_usage(
        {
            "last_llm_usage": {
                "source": "provider_usage",
                "inputTokens": 1000,
                "cachedInputTokens": 640,
                "cacheUsageObserved": True,
            },
            "turn_input_tokens": 1500,
            "turn_cached_input_tokens": 900,
            "total_input_tokens": 5000,
            "total_cached_input_tokens": 2500,
            "last_cache_composition": {"averageObservedTurnCount": 4},
        }
    )

    assert cache_usage["source"] == "provider_usage"
    assert cache_usage["lastCacheHitRate"] == pytest.approx(0.64)
    assert cache_usage["turnCacheHitRate"] == pytest.approx(0.6)
    assert cache_usage["totalCacheHitRate"] == pytest.approx(0.5)
    assert cache_usage["totalObservedTurnCount"] == 4
    assert cache_usage["totalSource"] == "provider_usage"


def test_runtime_cache_usage_treats_legacy_zero_cache_counters_as_unobservable():
    cache_usage = runtime_service._runtime_cache_usage(
        {
            "last_llm_usage": {
                "source": "provider_usage",
                "inputTokens": 1000,
                "cachedInputTokens": 0,
            },
            "turn_input_tokens": 1500,
            "turn_cached_input_tokens": 0,
            "total_input_tokens": 5000,
            "total_cached_input_tokens": 0,
        }
    )

    assert cache_usage["source"] == "missing"
    assert cache_usage["lastInputTokens"] == 0
    assert cache_usage["lastCacheHitRate"] is None
    assert cache_usage["turnCacheHitRate"] is None
    assert cache_usage["totalCacheHitRate"] is None
    assert cache_usage["totalSource"] == "missing"


def test_runtime_cache_usage_preserves_explicit_zero_cache_hit():
    cache_usage = runtime_service._runtime_cache_usage(
        {
            "last_llm_usage": {
                "source": "provider_usage",
                "inputTokens": 1000,
                "cachedInputTokens": 0,
                "cacheUsageObserved": True,
            },
            "turn_input_tokens": 1500,
            "turn_cached_input_tokens": 0,
            "total_input_tokens": 5000,
            "total_cached_input_tokens": 0,
            "last_cache_composition": {"averageObservedTurnCount": 4},
        }
    )

    assert cache_usage["source"] == "provider_usage"
    assert cache_usage["lastCacheHitRate"] == 0.0
    assert cache_usage["turnCacheHitRate"] == 0.0
    assert cache_usage["totalCacheHitRate"] == 0.0
    assert cache_usage["totalSource"] == "provider_usage"


def test_runtime_summary_refuses_stale_cli_usage_fallback(monkeypatch):
    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "current_context_tokens": 7000,
            "context_token_limit": 12000,
            "last_llm_usage": {
                "source": "provider_usage",
                "inputTokens": 1234,
                "cachedInputTokens": 1000,
                "cacheUsageObserved": True,
            },
            "last_tool_name": "stale_tool",
            "updated_at": stale_ts,
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["contextUsage"] == {"used": 0, "limit": 128000}
    assert payload["lastLlmUsage"] is None
    assert payload["lastContextComposition"] is None
    assert payload["lastCacheComposition"] is None
    assert payload["cacheUsage"]["source"] == "missing"
    # contextCompression keeps its documented snapshot semantics: the raw
    # runtime_state snapshot stays visible and labeled even when the usage
    # fallback has been refused as stale.
    assert payload["contextCompression"]["currentTokens"] == 7000


def test_runtime_summary_keeps_fresh_cli_usage_fallback(monkeypatch):
    fresh_ts = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "current_context_tokens": 7000,
            "context_token_limit": 12000,
            "last_llm_usage": {
                "source": "provider_usage",
                "inputTokens": 1234,
                "cachedInputTokens": 1000,
                "cacheUsageObserved": True,
            },
            "updated_at": fresh_ts,
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["contextUsage"] == {"used": 7000, "limit": 12000}
    assert payload["lastLlmUsage"]["source"] == "provider_usage"
    assert payload["lastLlmUsage"]["inputTokens"] == 1234
    assert payload["cacheUsage"]["source"] == "provider_usage"
    assert payload["contextCompression"]["currentTokens"] == 7000


def test_runtime_summary_refuses_stale_runtime_state_session_updated_at(monkeypatch):
    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "status": "IDLE",
            "updated_at": stale_ts,
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["sessionUpdatedAt"] == ""


def test_runtime_summary_keeps_fresh_runtime_state_session_updated_at(monkeypatch):
    fresh_ts = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "status": "IDLE",
            "updated_at": fresh_ts,
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["sessionUpdatedAt"] == fresh_ts


def test_runtime_summary_session_updated_at_prefers_pointer_session_without_fallback(
    monkeypatch,
):
    stale_ts = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "id": "sess-pointer",
            "updatedAt": "2026-05-18T20:00:00",
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "status": "IDLE",
            "updated_at": stale_ts,
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["sessionUpdatedAt"] == "2026-05-18T20:00:00"


def test_runtime_last_cache_composition_hides_legacy_zero_cache_calibration():
    composition = runtime_service._runtime_last_cache_composition(
        {
            "last_llm_usage": {
                "source": "provider_usage",
                "inputTokens": 1000,
                "cachedInputTokens": 0,
            },
            "last_cache_composition": {
                "turnId": "turn-legacy",
                "source": "provider_usage",
                "inputTokens": 1000,
                "cachedInputTokens": 0,
                "uncachedInputTokens": 1000,
                "cacheHitRate": 0.0,
            },
        }
    )

    assert composition is not None
    assert composition["source"] == "missing"
    assert composition["cacheUsageObserved"] is False
    assert composition["cacheUsageMissingReason"] == "provider_cache_usage_missing"
    assert composition["inputTokens"] == 0
    assert composition["segments"][0]["key"] == "missing"


def test_runtime_summary_uses_active_session_agent_dialogue_model(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    cfg = runtime_service.get_config().model_copy(deep=True)
    primary_profile = cfg.llm.get_profile(role="primary")
    provider_id = primary_profile.provider_id
    cfg.llm.model_library["agent-dialogue-runtime-summary-test"] = {
        "provider_id": provider_id,
        "model": "gpt-5.5",
        "label": "Runtime summary Agent dialogue test",
    }
    monkeypatch.setattr(runtime_service, "get_config", lambda: cfg)
    monkeypatch.setattr(session_service, "get_config", lambda: cfg)
    agent = agent_directory_service.ensure_agent_for_session(
        "session-live",
        display_name="真实会话",
        llm_bindings={"dialogue": {"modelId": "agent-dialogue-runtime-summary-test"}},
        prompt_template_id="prompt-chat-default",
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["model"] == "gpt-5.5"
    assert payload["modelId"] == "agent-dialogue-runtime-summary-test"
    assert payload["modelAgentId"] == agent["agentId"]
    assert payload["modelSource"] == "active_session_agent_dialogue_model"
    assert payload["profile"] == provider_id
    assert payload["profileSource"] == "active_session_agent_dialogue_provider"

def test_runtime_summary_uses_light_active_session_summary(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "id": "session-light",
            "title": "Light session",
            "agentId": "",
            "currentPhase": "running",
            "taskSummary": "light task",
            "updatedAt": "2026-06-07T09:30:00+00:00",
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_detail",
        lambda: (_ for _ in ()).throw(AssertionError("runtime summary must not hydrate full session detail")),
        raising=False,
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["sessionTitle"] == "Light session"
    assert payload["taskSummary"] == "light task"
    assert payload["currentPhase"] == "running"


def test_runtime_summary_degrades_session_family_when_pointer_mismatch(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "id": "session-viewing",
            "title": "正在查看的会话",
            "taskSummary": "查看会话 B 的摘要",
            "currentPhase": "ready",
            "updatedAt": "2026-06-07T09:30:00+00:00",
        },
    )
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": {
                    "runId": "turn-mismatch",
                    "sessionId": "session-running",
                    "status": "failed",
                },
            },
            "latest": {"chat_turn": None},
        },
    )

    payload = runtime_service.get_runtime_summary()
    neutral = runtime_service._pending_session_sync_text(runtime_service.get_web_language())

    assert payload["activeSessionId"] == "session-viewing"
    assert payload["taskSummary"] == neutral
    assert payload["recentAction"] == neutral
    assert payload["agentStatusLine"] == neutral
    assert payload["sessionStateLine"] == neutral
    assert payload["sessionNeedsResponse"] is False
    assert payload["sessionToolName"] == ""
    # Pointer-session facts that stay truthful under the mismatch are kept.
    assert payload["sessionTitle"] == "正在查看的会话"


def test_runtime_summary_keeps_session_family_when_pointer_matches(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "id": "session-viewing",
            "title": "正在查看的会话",
            "taskSummary": "查看会话的最新摘要",
            "currentPhase": "ready",
            "updatedAt": "2026-06-07T09:30:00+00:00",
        },
    )
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": {
                    "runId": "turn-matched",
                    "sessionId": "session-viewing",
                    "status": "running",
                },
            },
            "latest": {"chat_turn": None},
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["activeSessionId"] == "session-viewing"
    assert payload["taskSummary"] == "查看会话的最新摘要"
    assert payload["recentAction"] == "查看会话的最新摘要"
    assert payload["agentStatusLine"] == runtime_service._agent_status_line(
        runtime_service.get_web_language(), "success", "ready"
    )
    assert payload["sessionNeedsResponse"] is True


def test_runtime_summary_without_chat_turn_keeps_session_family(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "id": "session-viewing",
            "title": "正在查看的会话",
            "taskSummary": "查看会话的最新摘要",
            "currentPhase": "ready",
        },
    )
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {"active": {"chat_turn": None}, "latest": {"chat_turn": None}},
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["activeSessionId"] == "session-viewing"
    assert payload["taskSummary"] == "查看会话的最新摘要"
    assert payload["sessionNeedsResponse"] is True

def test_runtime_summary_falls_back_when_agent_model_identity_fails(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    expected_profile = str(public_config.get("runtime", {}).get("profile") or "safe_local")
    primary_profile = public_config["llm"]["profiles"]["primary"]
    fallback_model_ref = str(primary_profile.get("model_ref") or primary_profile.get("model"))
    scene_events: list[tuple[str, str, str, dict]] = []

    monkeypatch.setattr(runtime_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {"agentId": "agent-model-broken", "currentPhase": "ready"},
    )
    monkeypatch.setattr(
        runtime_service,
        "_active_session_model_identity",
        lambda active_session: (_ for _ in ()).throw(NameError("missing model identity helper")),
    )
    monkeypatch.setattr(
        runtime_service,
        "record_runtime_scene_event",
        lambda component, phase, event_code, **kwargs: scene_events.append(
            (component, phase, event_code, kwargs)
        ),
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["model"] == fallback_model_ref
    assert payload["profile"] == expected_profile
    assert payload["modelSource"] == "public_config_primary"
    assert payload["modelId"] == ""
    assert scene_events
    assert scene_events[-1][0:3] == (
        "runtime",
        "summary",
        "runtime.summary.model_identity_failed",
    )
    assert scene_events[-1][3]["outcome"] == "fallback"
    assert scene_events[-1][3]["level"] == "warning"
    assert scene_events[-1][3]["fields"]["exceptionType"] == "NameError"

def test_runtime_summary_prefers_configured_user_profile(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["user_profile"] = {
        "display_name": "Vibe Owner",
        "bio": "Prefers direct operational summaries.",
        "preferences": ["Keep answers compact", "Mention validation evidence"],
        "avatar_preset": "codex",
        "avatar_image_path": "workspace/user_avatars/avatar-test.png",
    }
    monkeypatch.setattr(runtime_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(runtime_service, "_local_user_name", lambda: "os-user")

    payload = runtime_service.get_runtime_summary()

    assert payload["userName"] == "Vibe Owner"
    assert payload["userProfile"] == {
        "displayName": "Vibe Owner",
        "bio": "Prefers direct operational summaries.",
        "preferences": ["Keep answers compact", "Mention validation evidence"],
        "avatarPreset": "codex",
        "avatarImageUrl": "/api/config/avatar-image/avatar-test.png",
    }

def test_runtime_summary_ignores_unsafe_user_avatar_path(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["user_profile"] = {
        "display_name": "Vibe Owner",
        "avatar_preset": "codex",
        "avatar_image_path": "../outside.png",
    }
    monkeypatch.setattr(runtime_service, "load_public_config", lambda: copy.deepcopy(public_config))

    payload = runtime_service.get_runtime_summary()

    assert payload["userProfile"]["avatarImageUrl"] == ""

def test_runtime_summary_exposes_real_context_compression_snapshot(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "current_context_tokens": 7000,
            "context_token_limit": 12000,
            "updated_at": "2026-05-25T10:00:00",
            "context_compression": {
                "enabled": True,
                "effectiveTokenLimit": 12000,
                "contextWindowLimit": 24000,
                "compressionCount": 2,
                "updatedAt": "2026-05-25T10:01:00",
                "lastCompression": {
                    "level": "standard",
                    "reason": "测试压缩",
                    "triggerSource": "manual",
                    "beforeTokens": 13000,
                    "afterTokens": 6200,
                    "savedTokens": 6800,
                    "iteration": 8,
                    "summaryWritten": True,
                    "timestamp": "2026-05-25T10:01:00",
                },
            },
        },
    )

    payload = runtime_service.get_runtime_summary()
    compression = payload["contextCompression"]

    assert compression["source"] == "runtime_state"
    assert compression["scope"] == "runtime_prompt_estimate"
    assert compression["tokenBasis"] == "current_context_tokens"
    assert compression["limitBasis"] == "effective_token_limit"
    assert compression["currentTokens"] == 7000
    assert compression["effectiveTokenLimit"] == 12000
    assert compression["contextWindowLimit"] == 24000
    assert compression["usageRatio"] == pytest.approx(0.5833)
    assert compression["compressionCount"] == 2
    assert compression["lastCompression"]["level"] == "standard"
    assert compression["lastCompression"]["triggerSource"] == "manual"
    assert compression["lastCompression"]["summaryWritten"] is True
    assert compression["strategy"]["levels"][0]["thresholdTokens"] == 7200


def test_runtime_summary_prefers_ledger_context_compression_checkpoint(monkeypatch, tmp_path):
    from core.chat.conversation_ledger import append_context_compression_checkpoint, load_conversation_events

    append_context_compression_checkpoint(
        tmp_path,
        "session-ledger-compression",
        turn_id="turn-compress",
        summary="旧上下文已经压缩。",
        level="deep",
        reason="context_pressure",
        before_tokens=30000,
        after_tokens=9000,
        iteration=9,
        trigger_source="auto",
        effectiveness_threshold=0.3,
        effectiveness_ratio=0.7,
        effective=True,
    )
    events = load_conversation_events(tmp_path, "session-ledger-compression")
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {"id": "session-ledger-compression", "agentId": ""},
    )
    loaded_session_ids: list[str] = []

    def load_events(session_id):
        loaded_session_ids.append(session_id)
        return events

    monkeypatch.setattr(runtime_service, "load_session_conversation_events_snapshot", load_events)
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "current_context_tokens": 12000,
            "context_token_limit": 40000,
            "context_compression": {
                "compressionCount": 99,
                "lastCompression": {"level": "light", "reason": "stale runtime state"},
            },
        },
    )

    payload = runtime_service.get_runtime_summary()
    compression = payload["contextCompression"]

    assert compression["source"] == "conversation_ledger"
    assert compression["compressionCount"] == 1
    assert compression["lastCompression"]["level"] == "deep"
    assert compression["lastCompression"]["savedTokens"] == 21000
    assert compression["lastCompression"]["effectivenessRatio"] == pytest.approx(0.7)
    assert compression["strategy"]["summaryStorage"] == "conversation_ledger"
    assert loaded_session_ids == ["session-ledger-compression"]


def test_runtime_summary_uses_active_agent_context_compression_policy(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {"agentId": "agent-compression"})
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "current_context_tokens": 9000,
            "context_token_limit": 50000,
            "updated_at": "2026-05-25T10:00:00",
        },
    )
    fake_config = SimpleNamespace(
        context_compression=SimpleNamespace(
            enabled=True,
            max_token_limit=16000,
            max_compressions_per_session=20,
            levels=SimpleNamespace(light=0.6, standard=0.8, deep=0.9, emergency=0.95),
            summary_chars=SimpleNamespace(light=500, standard=1000, deep=2000, emergency=3000),
            preservation=SimpleNamespace(
                keep_ai_messages=5,
                preserve_errors=True,
                extract_key_decisions=True,
            ),
        )
    )
    agent = {
        "agentId": "agent-compression",
        "contextCompressionPolicy": {
            "mode": "custom",
            "enabled": True,
            "maxTokenLimit": 10000,
            "maxCompressionsPerSession": 3,
            "levels": {"light": 0.45, "standard": 0.7, "deep": 0.85, "emergency": 0.92},
            "summaryChars": {"light": 333, "standard": 777, "deep": 1111, "emergency": 1555},
            "preservation": {
                "keepAiMessages": 2,
                "preserveErrors": False,
                "extractKeyDecisions": True,
            },
        },
    }
    agent_reads: list[str] = []

    def get_agent(agent_id, include_archived=True):
        agent_reads.append(agent_id)
        return agent

    monkeypatch.setattr(runtime_service, "get_config", lambda: fake_config)
    monkeypatch.setattr(agent_directory_service, "get_agent", get_agent)

    payload = runtime_service.get_runtime_summary()
    compression = payload["contextCompression"]

    assert compression["policySource"] == "agent_custom"
    assert compression["policyMode"] == "custom"
    assert compression["policyAgentId"] == "agent-compression"
    assert compression["effectiveTokenLimit"] == 10000
    assert compression["contextWindowLimit"] == 50000
    assert compression["usageRatio"] == pytest.approx(0.9)
    assert compression["strategy"]["levels"][1]["thresholdTokens"] == 7000
    assert compression["strategy"]["levels"][1]["summaryMaxChars"] == 777
    assert compression["strategy"]["levels"][0]["keepAiMessages"] == 2
    assert compression["strategy"]["preserveErrors"] is False
    assert agent_reads == ["agent-compression"]

    runtime_service.get_runtime_summary()

    assert agent_reads == ["agent-compression", "agent-compression"]


def test_runtime_summary_keeps_applied_snapshot_but_marks_agent_policy_unmaterialized(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {"agentId": "agent-inherit"})
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "current_context_tokens": 43372,
            "context_token_limit": 1000000,
            "updated_at": "2026-06-27T16:14:01",
            "context_compression": {
                "enabled": True,
                "effectiveTokenLimit": 500000,
                "contextWindowLimit": 1000000,
                "updatedAt": "2026-06-27T16:04:31",
            },
        },
    )
    fake_config = SimpleNamespace(
        context_compression=SimpleNamespace(
            enabled=True,
            max_token_limit=32768,
            max_compressions_per_session=20,
            levels=SimpleNamespace(light=0.6, standard=0.8, deep=0.9, emergency=0.95),
            summary_chars=SimpleNamespace(light=500, standard=1000, deep=2000, emergency=3000),
            preservation=SimpleNamespace(
                keep_ai_messages=5,
                preserve_errors=True,
                extract_key_decisions=True,
            ),
        )
    )
    agent = {
        "agentId": "agent-inherit",
        "contextCompressionPolicy": {"mode": "inherit"},
    }
    monkeypatch.setattr(runtime_service, "get_config", lambda: fake_config)
    monkeypatch.setattr(agent_directory_service, "get_agent", lambda agent_id, include_archived=True: agent)

    payload = runtime_service.get_runtime_summary()
    compression = payload["contextCompression"]

    assert compression["policyMode"] == "unmaterialized"
    assert compression["policySource"] == "migration_required"
    assert compression["policyAgentId"] == "agent-inherit"
    assert compression["currentTokens"] == 43372
    assert compression["effectiveTokenLimit"] == 500000
    assert compression["contextWindowLimit"] == 1000000
    assert compression["usageRatio"] == pytest.approx(0.0867)
    assert compression["currentLevel"] == "normal"
    assert compression["strategy"]["levels"][0]["thresholdTokens"] == 300000


def test_runtime_summary_prefers_current_phase_over_stale_task_progress(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "title": "真实会话",
            "taskSummary": "继续前端开发",
            "currentPhase": "ready",
            "changedFiles": ["web/src/routes/ChatCodingRoute.tsx"],
        },
    )
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})

    payload = runtime_service.get_runtime_summary()

    assert payload["status"] == "success"
    assert payload["currentPhase"] == "ready"


def test_runtime_summary_exposes_runtime_manager_workbench_state(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", dict)
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": True,
            "runtimeState": "running",
            "managerPid": 9912,
            "stateVersion": 17,
            "workbench": {
                "desiredState": "closed",
                "observedState": "open",
                "phase": "closing",
                "backendPid": 3001,
                "browserWindowPid": 4002,
                "browserManaged": True,
                "url": "http://127.0.0.1:8000",
                "lastReason": "web_close_button",
                "failureMessage": "",
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["runtimeManager"]["running"] is True
    assert payload["runtimeManager"]["managerPid"] == 9912
    assert payload["workbench"]["desiredState"] == "closed"
    assert payload["workbench"]["observedState"] == "open"
    assert payload["workbench"]["phase"] == "closing"
    assert payload["workbench"]["backendPid"] == 3001
    assert payload["workbench"]["windowProvider"] in {"none", "edge_app", "electron"}
    assert isinstance(payload["workbench"]["windowManaged"], bool)
    assert payload["workbench"]["browserManaged"] == (
        payload["workbench"]["windowProvider"] == "edge_app"
        and payload["workbench"]["windowManaged"]
    )


def test_runtime_summary_uses_light_runtime_manager_snapshot(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "load_runtime_manager_state",
        lambda: {
            "runtimeState": "running",
            "managerPid": 9912,
            "stateVersion": 17,
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": 3001,
                "browserWindowPid": 4002,
                "browserManaged": True,
                "url": "http://127.0.0.1:8000",
            },
        },
    )
    monkeypatch.setattr(runtime_service, "current_runtime_manager_pid", lambda project_root: 9912)
    monkeypatch.setattr(
        runtime_service,
        "load_runtime_snapshot",
        lambda: (_ for _ in ()).throw(AssertionError("runtime summary must not perform full runtime snapshot observation")),
        raising=False,
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["runtimeManager"]["running"] is True
    assert payload["runtimeManager"]["managerPid"] == 9912
    assert payload["workbench"]["observedState"] == "open"
    assert payload["lifecycleProof"]["projectRootMatches"] is True


def _daemon_state_payload(
    *,
    updated_at: str,
    workbench: dict,
    runtime_state: str = "running",
) -> dict:
    return {
        "version": 1,
        "runtimeState": runtime_state,
        "managerPid": 0,
        "updatedAt": updated_at,
        "workbench": workbench,
    }


def test_runtime_manager_snapshot_gate_resets_stale_observation_bits(monkeypatch):
    """Frozen daemon evidence must not pass as live workbench observation."""

    fresh = datetime.now(timezone.utc).isoformat()
    stale = (datetime.now(timezone.utc) - timedelta(hours=18)).isoformat()
    observed_workbench = {
        "desiredState": "open",
        "observedState": "open",
        "phase": "steady",
        "backendPid": 41880,
        "backendPortOwnerPid": 24860,
        "backendAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPort": 8000,
        "url": "http://127.0.0.1:8000",
    }

    def _load(state: dict, manager_pid: int) -> dict:
        monkeypatch.setattr(runtime_service, "load_runtime_manager_state", lambda: state)
        monkeypatch.setattr(runtime_service, "current_runtime_manager_pid", lambda project_root: manager_pid)
        return runtime_service._load_runtime_manager_snapshot()

    # Daemon dead: state.json outlives its writer and freezes observation.
    payload = _load(_daemon_state_payload(updated_at=fresh, workbench=dict(observed_workbench)), 0)
    assert payload["daemonRunning"] is False
    assert payload["workbench"]["backendPid"] == 0
    assert payload["workbench"]["backendPortOwnerPid"] == 0
    assert payload["workbench"]["backendAlive"] is False
    assert payload["workbench"]["backendHealthy"] is False
    assert payload["workbench"]["backendObserved"] is False
    assert payload["workbench"]["desiredState"] == "open"

    # Daemon alive but snapshot stale: nobody is maintaining the file.
    payload = _load(_daemon_state_payload(updated_at=stale, workbench=dict(observed_workbench)), 9912)
    assert payload["daemonRunning"] is True
    assert payload["workbench"]["backendAlive"] is False
    assert payload["workbench"]["backendObserved"] is False
    assert payload["workbench"]["backendPid"] == 0

    # Snapshot claims observation for a provably dead backend pid.
    monkeypatch.setattr(runtime_service, "_pid_is_alive", lambda pid: pid == 9912)
    payload = _load(_daemon_state_payload(updated_at=fresh, workbench=dict(observed_workbench)), 9912)
    assert payload["workbench"]["backendAlive"] is False
    assert payload["workbench"]["backendObserved"] is False

    # Fresh, alive, and consistent: durable lifecycle fields are untouched and
    # observation passes through to the durable-field projection.
    monkeypatch.setattr(runtime_service, "_pid_is_alive", lambda pid: True)
    payload = _load(_daemon_state_payload(updated_at=fresh, workbench=dict(observed_workbench)), 9912)
    assert payload["workbench"]["backendPid"] == 41880
    assert payload["workbench"]["backendAlive"] is True
    assert payload["workbench"]["backendObserved"] is True


def test_runtime_summary_replaces_stale_daemon_observation_with_own_process(monkeypatch):
    """A dead daemon's frozen workbench pids must not mask the live backend."""

    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    stale_updated_at = (datetime.now(timezone.utc) - timedelta(hours=18)).isoformat()
    monkeypatch.setattr(
        runtime_service,
        "load_runtime_manager_state",
        lambda: _daemon_state_payload(
            updated_at=stale_updated_at,
            workbench={
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": 41880,
                "backendPortOwnerPid": 24860,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "url": "http://127.0.0.1:8000",
            },
        ),
    )
    monkeypatch.setattr(runtime_service, "current_runtime_manager_pid", lambda project_root: 0)

    payload = runtime_service.get_runtime_summary()

    own_pid = os.getpid()
    workbench = payload["workbench"]
    assert workbench["backendPid"] == own_pid
    assert workbench["backendPortOwnerPid"] == own_pid
    assert workbench["backendAlive"] is True
    assert workbench["backendObserved"] is True
    assert workbench["backendObservedSource"] == "summary_request"
    backend_component = next(
        item for item in payload["lifecycleProof"]["components"] if item["id"] == "backend"
    )
    assert backend_component["pid"] == own_pid
    assert f"backend pid {own_pid}" in backend_component["detail"]


def test_runtime_summary_keeps_fresh_consistent_snapshot_observation(monkeypatch):
    """A fresh snapshot naming the answering process stays untouched."""

    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    own_pid = os.getpid()
    monkeypatch.setattr(
        runtime_service,
        "load_runtime_manager_state",
        lambda: _daemon_state_payload(
            updated_at=datetime.now(timezone.utc).isoformat(),
            workbench={
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": own_pid,
                "backendPortOwnerPid": own_pid,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "url": "http://127.0.0.1:8000",
            },
        ),
    )
    monkeypatch.setattr(runtime_service, "current_runtime_manager_pid", lambda project_root: 9912)

    payload = runtime_service.get_runtime_summary()

    workbench = payload["workbench"]
    assert workbench["backendPid"] == own_pid
    assert workbench["backendPortOwnerPid"] == own_pid
    assert workbench["backendAlive"] is True
    assert workbench["backendObserved"] is True
    assert "backendObservedSource" not in workbench


def test_runtime_summary_corrects_snapshot_pid_that_differs_from_answering_process(monkeypatch):
    """First-hand evidence outranks a snapshot naming a different backend pid."""

    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "load_runtime_manager_state",
        lambda: _daemon_state_payload(
            updated_at=datetime.now(timezone.utc).isoformat(),
            workbench={
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": 3001,
                "backendPortOwnerPid": 3001,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "url": "http://127.0.0.1:8000",
            },
        ),
    )
    monkeypatch.setattr(runtime_service, "current_runtime_manager_pid", lambda project_root: 9912)
    # Keep the snapshot gate "fresh and trusted" deterministically: the claimed
    # pid must look alive so only the self-attestation mismatch branch fires.
    monkeypatch.setattr(runtime_service, "_pid_is_alive", lambda pid: True)

    payload = runtime_service.get_runtime_summary()

    own_pid = os.getpid()
    workbench = payload["workbench"]
    assert workbench["backendPid"] == own_pid
    assert workbench["backendPortOwnerPid"] == own_pid
    assert workbench["backendAlive"] is True
    assert workbench["backendObserved"] is True
    assert workbench["backendObservedSource"] == "summary_request"


def test_runtime_summary_labels_launcher_control_surface_separately(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(standalone_launcher_service.desktop_session_store, "latest_active_workbench_projection", lambda: {})
    monkeypatch.setattr(
        standalone_launcher_service.desktop_session_store,
        "latest_active_window_provider_projection",
        lambda **_kwargs: {},
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": True,
            "runtimeState": "running",
            "managerPid": 9912,
            "stateVersion": 19,
            "workbench": {
                "sessionRole": "launcher_control_surface",
                "desiredState": "closed",
                "observedState": "closed",
                "phase": "steady",
                "backendPid": 3001,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "browserWindowPid": 4002,
                "browserWindowAlive": True,
                "browserManaged": True,
                "url": "http://127.0.0.1:8000",
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["workbench"]["sessionRole"] == "launcher_control_surface"
    assert payload["workbench"]["observedState"] == "closed"
    assert "Launcher 控制台正在运行" in payload["workbench"]["statusLine"]
    assert payload["lifecycleProof"]["overallState"] == "partial"


def test_runtime_summary_exposes_orphaned_browser_status(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": True,
            "runtimeState": "running",
            "managerPid": 9912,
            "stateVersion": 18,
            "workbench": {
                "desiredState": "closed",
                "observedState": "open",
                "phase": "failed",
                "backendPid": 0,
                "browserWindowPid": 12132,
                "backendObserved": False,
                "backendPortListening": False,
                "browserWindowAlive": True,
                "browserManaged": True,
                "backendMissing": True,
                "frontendOrphaned": True,
                "lifecycleConsistency": "orphaned_browser",
                "url": "http://127.0.0.1:8000",
                "lastReason": "external_close",
                "failureMessage": "",
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["workbench"]["frontendOrphaned"] is True
    assert payload["workbench"]["backendMissing"] is True
    assert payload["workbench"]["lifecycleConsistency"] == "orphaned_browser"
    assert "后端服务已经离线" in payload["workbench"]["statusLine"]
    assert payload["lifecycleProof"]["overallState"] == "failed"


def test_runtime_summary_marks_missing_managed_window_as_partial(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
            "latest": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": True,
            "runtimeState": "running",
            "managerPid": 9912,
            "stateVersion": 18,
            "projectRoot": str(runtime_service.PROJECT_ROOT),
            "runtimeManager": {"sourceMatches": True},
            "workbench": {
                "desiredState": "open",
                "observedState": "partial",
                "phase": "steady",
                "backendPid": 3001,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 3001,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "browserWindowPid": 4002,
                "browserWindowAlive": False,
                "browserManaged": True,
                "lifecycleConsistency": "browser_missing",
                "url": "http://127.0.0.1:8000",
                "lastReason": "start",
                "failureMessage": "",
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["workbench"]["observedState"] == "partial"
    assert payload["workbench"]["lifecycleConsistency"] == "browser_missing"
    assert payload["workbench"]["statusLine"] == "工作台窗口已关闭，后端仍在运行。"
    proof = payload["lifecycleProof"]
    assert proof["overallState"] == "partial"
    backend = next(component for component in proof["components"] if component["id"] == "backend")
    window = next(component for component in proof["components"] if component["id"] == "workbench_window")
    assert backend["ok"] is True
    assert window["state"] == "missing"


def test_runtime_summary_uses_active_electron_workbench_session(tmp_path, monkeypatch):
    from core.launcher import desktop_session_store

    monkeypatch.setattr(
        desktop_session_store,
        "DESKTOP_SESSION_DB_PATH",
        tmp_path / ".runtime" / "launcher" / "desktop_sessions.sqlite3",
    )
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", dict)
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
            "latest": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": True,
            "runtimeState": "running",
            "managerPid": 9912,
            "stateVersion": 18,
            "projectRoot": str(runtime_service.PROJECT_ROOT),
            "runtimeManager": {"sourceMatches": True},
            "workbench": {
                "desiredState": "open",
                "observedState": "partial",
                "phase": "steady",
                "backendPid": 3001,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 3001,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "browserWindowPid": 4002,
                "browserWindowAlive": False,
                "browserManaged": True,
                "lifecycleConsistency": "browser_missing",
                "url": "http://127.0.0.1:8000",
                "lastReason": "start",
                "failureMessage": "",
            },
        },
    )
    created = desktop_session_store.register_desktop_session(
        {
            "desktopSessionId": "desktop-session-1",
            "provider": "electron",
            "workspaceRoot": str(tmp_path),
            "capabilities": ["desktop_actions.claim"],
        }
    )
    desktop_session_store.update_desktop_session_window(
        "desktop-session-1",
        "workbench",
        {
            "revision": created["revision"],
            "provider": "electron",
            "open": True,
            "focused": True,
            "windowId": 42,
            "rendererProcessId": 4242,
            "url": "http://127.0.0.1:8000/",
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["workbench"]["windowProvider"] == "electron"
    assert payload["workbench"]["windowManaged"] is True
    assert payload["workbench"]["observedState"] == "open"
    assert payload["workbench"]["lifecycleConsistency"] == "consistent"
    assert payload["workbench"]["statusLine"] == "工作台正在运行。"
    assert payload["lifecycleProof"]["overallState"] == "ready"


def test_runtime_workbench_payload_projects_launcher_only_electron_session(tmp_path, monkeypatch):
    from core.launcher import desktop_session_store

    monkeypatch.setattr(
        desktop_session_store,
        "DESKTOP_SESSION_DB_PATH",
        tmp_path / ".runtime" / "launcher" / "desktop_sessions.sqlite3",
    )
    monkeypatch.setattr(runtime_service, "PROJECT_ROOT", tmp_path)
    desktop_session_store.register_desktop_session(
        {
            "desktopSessionId": "electron-runtime-launcher-only-1",
            "provider": "electron",
            "workspaceRoot": str(tmp_path),
            "capabilities": ["desktop_actions.claim"],
        }
    )

    payload = runtime_service._workbench_payload(
        "zh",
        {
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
            }
        },
    )

    assert payload["windowProvider"] == "electron"
    assert payload["windowManaged"] is False
    assert payload["browserManaged"] is False


@pytest.mark.parametrize("has_active_close_transaction", [False, True])
def test_runtime_workbench_payload_reconciles_stale_closed_state_against_active_electron_window(
    has_active_close_transaction, monkeypatch
):
    from core.launcher import lifecycle_intent_store

    desktop_session_id = "electron-runtime-reconcile-1"
    monkeypatch.setattr(
        desktop_session_store,
        "latest_active_workbench_projection",
        lambda: {
            "observedState": "open",
            "browserWindowAlive": True,
            "browserManaged": False,
            "windowProvider": "electron",
            "windowManaged": True,
            "desktopSessionId": desktop_session_id,
        },
    )
    monkeypatch.setattr(desktop_session_store, "latest_active_window_provider_projection", lambda **_kwargs: {})
    monkeypatch.setattr(
        lifecycle_intent_store,
        "latest_active_workbench_close_transaction_for_session",
        lambda session_id: {"closeId": "workbench-close-active"}
        if has_active_close_transaction and session_id == desktop_session_id
        else {},
    )

    payload = runtime_service._workbench_payload(
        "zh",
        {
            "daemonRunning": False,
            "command": {"activeCommandId": "", "activeType": ""},
            "workbench": {
                "desiredState": "closed",
                "observedState": "closed",
                "phase": "steady",
            },
        },
    )

    assert payload["observedState"] == "open"
    if has_active_close_transaction:
        assert payload["desiredState"] == "closed"
        assert payload["statusLine"] == "正在关闭工作台。"
    else:
        assert payload["desiredState"] == "open"
        assert payload["phase"] == "steady"
        assert payload["statusLine"] == "工作台正在运行。"


def test_runtime_lifecycle_proof_marks_ready_when_components_agree(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
            "latest": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": True,
            "runtimeState": "running",
            "managerPid": 9912,
            "stateVersion": 17,
            "projectRoot": str(runtime_service.PROJECT_ROOT),
            "runtimeManager": {"sourceMatches": True},
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": 3001,
                "browserWindowPid": 4002,
                "browserManaged": True,
                "url": "http://127.0.0.1:8000",
                "lastReason": "start",
                "failureMessage": "",
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    proof = payload["lifecycleProof"]
    assert proof["overallState"] == "ready"
    assert proof["projectRootMatches"] is True
    assert proof["activeWorkRuns"]["count"] == 0
    assert {component["id"] for component in proof["components"]} >= {
        "runtime_manager",
        "backend",
        "workbench_window",
        "project_root",
        "active_work_runs",
    }


def test_runtime_lifecycle_proof_keeps_advisory_source_staleness_non_blocking(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
            "latest": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": True,
            "runtimeState": "running",
            "managerPid": 9912,
            "stateVersion": 18,
            "projectRoot": str(runtime_service.PROJECT_ROOT),
            "runtimeManager": {"sourceMatches": False},
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": 3001,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 3001,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "browserWindowPid": 0,
                "browserWindowAlive": False,
                "browserManaged": True,
                "url": "http://127.0.0.1:8000",
                "lastReason": "start",
                "failureMessage": "",
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    proof = payload["lifecycleProof"]
    source_component = next(component for component in proof["components"] if component["id"] == "source_freshness")
    assert proof["overallState"] == "ready"
    assert source_component["state"] == "failed"
    assert source_component["requiredForOpen"] is False


def test_runtime_lifecycle_proof_does_not_mark_closed_with_active_work_runs(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": {
                    "runId": "turn-live",
                    "runKind": "chat_turn",
                    "status": "running",
                },
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
            "latest": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": False,
            "runtimeState": "idle",
            "managerPid": 0,
            "stateVersion": 17,
            "projectRoot": str(runtime_service.PROJECT_ROOT),
            "workbench": {
                "desiredState": "closed",
                "observedState": "closed",
                "phase": "steady",
                "backendPid": 0,
                "browserWindowPid": 0,
                "browserManaged": True,
                "url": "http://127.0.0.1:8000",
                "lastReason": "web_close_button",
                "failureMessage": "",
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    proof = payload["lifecycleProof"]
    assert proof["overallState"] == "partial"
    assert proof["activeWorkRuns"]["count"] == 1
    assert proof["activeWorkRuns"]["kinds"] == ["chat_turn"]


def test_runtime_lifecycle_proof_ignores_finished_needs_continue_work_run(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    finished_run = {
        "runId": "turn-needs-continue",
        "runKind": "chat_turn",
        "sessionId": "session-a",
        "status": "needs_continue",
        "currentPhase": "needs_continue",
        "updatedAt": "2026-06-05T11:30:33Z",
        "finishedAt": "2026-06-05T11:30:33Z",
    }
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": finished_run,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
                "supervised_worktree_evolution_run": None,
            },
            "latest": {
                "chat_turn": finished_run,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
                "supervised_worktree_evolution_run": None,
            },
            "activeItems": {
                "chat_turn": [finished_run],
            },
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": False,
            "runtimeState": "idle",
            "managerPid": 0,
            "stateVersion": 17,
            "projectRoot": str(runtime_service.PROJECT_ROOT),
            "workbench": {
                "desiredState": "closed",
                "observedState": "closed",
                "phase": "steady",
                "backendPid": 0,
                "browserWindowPid": 0,
                "browserManaged": True,
                "url": "http://127.0.0.1:8000",
                "lastReason": "web_close_button",
                "failureMessage": "",
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    proof = payload["lifecycleProof"]
    assert proof["overallState"] == "closed"
    assert proof["activeWorkRuns"]["count"] == 0
    assert runtime_service._restart_guard_active_work_runs() == []


def test_runtime_summary_projects_autonomous_self_evolution_loop(monkeypatch):
    active = {
        "runId": "self-loop-active",
        "runKind": "self_evolution_autonomous_loop",
        "status": "running",
        "phase": "planning",
    }
    latest = {
        "runId": "self-loop-latest",
        "runKind": "self_evolution_autonomous_loop",
        "status": "completed",
        "phase": "completed",
        "finishedAt": "2026-08-01T00:00:00Z",
    }
    monkeypatch.setattr(runtime_service, "_safe_load_chat_turn_work_run_summary", lambda: {})
    monkeypatch.setattr(runtime_service, "_safe_load_chat_room_work_run_summary", lambda: {})
    monkeypatch.setattr(runtime_service, "_safe_load_source_collection_work_run_summary", lambda: {})
    monkeypatch.setattr(runtime_service, "_safe_load_evolution_work_run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runtime_service, "_safe_load_supervised_worktree_work_run", lambda **_kwargs: None)
    monkeypatch.setattr(
        self_evolution_autonomous_loop_orchestrator,
        "get_active_autonomous_self_evolution_run",
        lambda: active,
    )
    monkeypatch.setattr(
        self_evolution_autonomous_loop_orchestrator,
        "get_latest_autonomous_self_evolution_run",
        lambda: latest,
    )

    summary = runtime_service._work_run_summary()

    assert summary["active"]["self_evolution_autonomous_loop"] == active
    assert summary["latest"]["self_evolution_autonomous_loop"] == latest
    assert runtime_service._active_work_runs(summary) == [
        {
            "kind": "self_evolution_autonomous_loop",
            "runId": "self-loop-active",
            "status": "running",
            "sessionId": "",
        }
    ]


def test_autonomous_self_evolution_review_wait_does_not_block_launcher(monkeypatch):
    review_wait = {
        "runId": "self-loop-review",
        "runKind": "self_evolution_autonomous_loop",
        "status": "awaiting_user_approval",
        "phase": "reporting",
    }
    monkeypatch.setattr(
        self_evolution_autonomous_loop_orchestrator,
        "get_active_autonomous_self_evolution_run",
        lambda: review_wait,
    )
    monkeypatch.setattr(
        self_evolution_autonomous_loop_orchestrator,
        "get_latest_autonomous_self_evolution_run",
        lambda: review_wait,
    )

    assert runtime_service._safe_load_autonomous_self_evolution_work_run(active=True) is None
    assert runtime_service._safe_load_autonomous_self_evolution_work_run(active=False) == review_wait


def test_runtime_lifecycle_proof_does_not_mark_closed_when_backend_port_is_still_owned(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
            "latest": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": True,
            "runtimeState": "running",
            "managerPid": 9912,
            "stateVersion": 18,
            "projectRoot": str(runtime_service.PROJECT_ROOT),
            "runtimeManager": {"sourceMatches": True},
            "workbench": {
                "desiredState": "closed",
                "observedState": "closed",
                "phase": "steady",
                "backendPid": 19964,
                "backendAlive": False,
                "backendHealthy": False,
                "backendObserved": True,
                "backendPort": 8766,
                "backendPortListening": True,
                "backendPortOwnerPid": 52396,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": True,
                "browserWindowPid": 0,
                "browserWindowAlive": False,
                "browserManaged": True,
                "url": "http://127.0.0.1:8766",
                "lastReason": "web_close_button",
                "failureMessage": "",
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    proof = payload["lifecycleProof"]
    backend_component = next(component for component in proof["components"] if component["id"] == "backend")
    assert proof["overallState"] == "partial"
    assert backend_component["ok"] is False
    assert backend_component["state"] == "closing"
    assert backend_component["pid"] == 19964
    assert "52396" in backend_component["detail"]


def test_runtime_lifecycle_proof_does_not_mark_closed_with_residual_repo_processes(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
            "latest": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": False,
            "runtimeState": "idle",
            "managerPid": 0,
            "stateVersion": 19,
            "projectRoot": str(runtime_service.PROJECT_ROOT),
            "runtimeManager": {"sourceMatches": True},
            "workbench": {
                "desiredState": "closed",
                "observedState": "closed",
                "phase": "steady",
                "backendPid": 0,
                "backendAlive": False,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8766,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "browserWindowPid": 0,
                "browserWindowAlive": False,
                "browserManaged": True,
                "url": "http://127.0.0.1:8766",
                "lastReason": "web_close_button",
                "failureMessage": "",
            },
            "residualProcesses": {
                "count": 1,
                "items": [
                    {
                        "pid": 49780,
                        "parentPid": 0,
                        "kind": "unmanaged_workbench",
                        "name": "python.exe",
                        "commandLine": "python scripts/web_workbench.py --port 8001 --no-browser",
                        "cwd": str(runtime_service.PROJECT_ROOT),
                        "port": 8001,
                    }
                ],
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    proof = payload["lifecycleProof"]
    residual_component = next(component for component in proof["components"] if component["id"] == "residual_processes")
    assert proof["overallState"] == "partial"
    assert proof["residualProcesses"]["count"] == 1
    assert residual_component["ok"] is False
    assert residual_component["state"] == "running"
    assert residual_component["pid"] == 49780


def test_runtime_lifecycle_proof_detects_unmanaged_frontend_dev_server(monkeypatch):
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
            "latest": {
                "chat_turn": None,
                "self_evolution_run": None,
                "supervised_evolution_run": None,
            },
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_manager_snapshot",
        lambda: {
            "daemonRunning": False,
            "runtimeState": "idle",
            "managerPid": 0,
            "stateVersion": 19,
            "projectRoot": str(runtime_service.PROJECT_ROOT),
            "runtimeManager": {"sourceMatches": True},
            "workbench": {
                "desiredState": "closed",
                "observedState": "closed",
                "phase": "steady",
                "backendPid": 0,
                "backendAlive": False,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8766,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "browserWindowPid": 0,
                "browserWindowAlive": False,
                "browserManaged": True,
                "url": "http://127.0.0.1:8766",
                "lastReason": "web_close_button",
                "failureMessage": "",
            },
            "residualProcesses": {
                "count": 1,
                "items": [
                    {
                        "pid": 51517,
                        "parentPid": 1,
                        "kind": "unmanaged_frontend_dev_server",
                        "name": "python.exe",
                        "commandLine": "python -m http.server 5173 -d frontend",
                        "cwd": str(runtime_service.PROJECT_ROOT),
                        "port": 5173,
                    }
                ],
            },
        },
    )

    payload = runtime_service.get_runtime_summary()

    proof = payload["lifecycleProof"]
    residual_component = next(component for component in proof["components"] if component["id"] == "residual_processes")
    assert proof["overallState"] == "partial"
    assert proof["residualProcesses"]["count"] == 1
    assert proof["residualProcesses"]["items"][0]["kind"] == "unmanaged_frontend_dev_server"
    assert residual_component["ok"] is False
    assert residual_component["pid"] == 51517
    assert "5173" in residual_component["detail"]


def test_runtime_summary_exposes_tool_call_session_state(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "title": "真实会话",
            "taskSummary": "继续前端开发",
            "currentPhase": "running",
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "status": "THINKING",
            "runtime_status": "ACTING",
            "last_tool_name": "read_file_tool",
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["sessionState"] == "tooling"
    assert payload["sessionNeedsResponse"] is False
    assert payload["sessionToolName"] == "read_file_tool"
    assert "tool" in payload["sessionStateLine"].lower() or "工具" in payload["sessionStateLine"]


def test_runtime_summary_exposes_thinking_session_state(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "title": "真实会话",
            "taskSummary": "继续前端开发",
            "currentPhase": "running",
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "status": "THINKING",
            "runtime_status": "WORKING",
            "last_tool_name": "grep_search_tool",
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["sessionState"] == "thinking"
    assert payload["sessionNeedsResponse"] is False
    assert payload["sessionToolName"] == "grep_search_tool"


def test_runtime_summary_exposes_answering_session_state(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "title": "真实会话",
            "taskSummary": "继续前端开发",
            "currentPhase": "running",
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "status": "WORKING",
            "runtime_status": "WORKING",
            "turn_output_tokens": 64,
            "last_tool_name": "",
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["sessionState"] == "answering"
    assert payload["sessionNeedsResponse"] is False


def test_runtime_summary_treats_stopping_session_as_active(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "title": "真实会话",
            "taskSummary": "正在收束当前轮。",
            "currentPhase": "stopping",
        },
    )
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})

    payload = runtime_service.get_runtime_summary()

    assert payload["status"] == "running"
    assert payload["sessionState"] == "running"
    assert payload["sessionNeedsResponse"] is False


def test_runtime_summary_marks_ready_session_as_needing_response(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "title": "真实会话",
            "taskSummary": "继续前端开发",
            "currentPhase": "ready",
        },
    )
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})

    payload = runtime_service.get_runtime_summary()

    assert payload["sessionState"] == "ready"
    assert payload["sessionNeedsResponse"] is True
    assert "继续" in payload["sessionStateLine"] or "ready" in payload["sessionStateLine"].lower()


def test_runtime_summary_treats_needs_continue_as_ready_despite_stale_working_runtime(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "title": "GPT Pixel",
            "taskSummary": "已完成修复并通过验证；还可以继续提交。",
            "currentPhase": "needs_continue",
            "updatedAt": "2026-07-07T00:39:58",
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "status": "WORKING",
            "runtime_status": "WORKING",
            "last_tool_name": "read_log",
            "updated_at": "2026-07-07T09:20:21",
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["status"] == "success"
    assert payload["currentPhase"] == "needs_continue"
    assert payload["sessionState"] == "ready"
    assert payload["sessionNeedsResponse"] is True
    assert payload["sessionToolName"] == ""
    assert payload["activeTools"] == []
    assert "继续" in payload["sessionStateLine"] or "ready" in payload["sessionStateLine"].lower()


def test_runtime_summary_marks_failed_session_as_needing_response(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "title": "真实会话",
            "taskSummary": "测试失败，需要你决定先修测试还是先回退。",
            "currentPhase": "failed",
            "updatedAt": "2026-05-18T20:00:00",
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "status": "ERROR",
            "runtime_status": "ERROR",
            "updated_at": "2026-05-18T20:00:01",
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["sessionState"] == "failed"
    assert payload["sessionNeedsResponse"] is True
    assert payload["sessionUpdatedAt"] == "2026-05-18T20:00:00"


def test_runtime_summary_ready_session_ignores_stale_runtime_error(monkeypatch):
    monkeypatch.setattr(
        runtime_service,
        "get_active_session_summary",
        lambda **_: {
            "title": "真实会话",
            "taskSummary": "继续前端开发",
            "currentPhase": "ready",
            "updatedAt": "2026-05-18T20:30:00",
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_load_runtime_state",
        lambda: {
            "status": "ERROR",
            "runtime_status": "IDLE",
            "updated_at": "2026-05-18T20:29:59",
        },
    )

    payload = runtime_service.get_runtime_summary()

    assert payload["status"] == "success"
    assert payload["sessionState"] == "ready"
    assert payload["sessionNeedsResponse"] is True


def test_runtime_summary_exposes_latest_mental_state(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["mental_model"] = {"enabled": True}

    monkeypatch.setattr(runtime_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})

    class DummyMentalModel:
        def get_last_state(self):
            return {
                "mood": "专注",
                "feeling": "规则感知: normal",
                "whisper": "继续推进",
                "timestamp": "2026-05-18T20:00:02",
            }

        def diagnose(self):
            return SimpleNamespace(
                state="normal",
                confidence=0.82,
                metrics={"sample_size": 6, "intervention_count": 1},
                timestamp="2026-05-18T20:00:02",
            )

    monkeypatch.setattr(runtime_service, "get_mental_model", lambda *args, **kwargs: DummyMentalModel())

    payload = runtime_service.get_runtime_summary()

    assert payload["mentalState"]["mood"] == "专注"
    assert payload["mentalState"]["feeling"] == "规则感知: normal"
    assert payload["mentalState"]["whisper"] == "继续推进"
    assert payload["mentalState"]["cognitiveState"] == "normal"
    assert payload["mentalState"]["source"] == "state"
    assert payload["mentalState"]["confidence"] == pytest.approx(0.82)
    assert payload["mentalState"]["sampleSize"] == 6
    assert payload["mentalState"]["updatedAt"] == "2026-05-18T20:00:02"


def test_runtime_summary_reports_disabled_mental_model(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["mental_model"] = {"enabled": False}

    monkeypatch.setattr(runtime_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_manager_snapshot", lambda: {})

    payload = runtime_service.get_runtime_summary()

    assert payload["mentalState"]["source"] == "disabled"
    assert "关闭" in payload["mentalState"]["summary"] or "disabled" in payload["mentalState"]["summary"].lower()


def test_runtime_summary_falls_back_to_mental_diagnosis_when_state_is_empty(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["mental_model"] = {"enabled": True}

    monkeypatch.setattr(runtime_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(runtime_service, "get_active_session_summary", lambda **_: {})
    monkeypatch.setattr(runtime_service, "_load_runtime_state", lambda: {})

    class DummyMentalModel:
        def get_last_state(self):
            return {}

        def diagnose(self):
            return SimpleNamespace(
                state="thrashing",
                confidence=0.71,
                metrics={"sample_size": 8, "intervention_count": 3},
                timestamp="2026-05-18T20:00:03",
            )

    monkeypatch.setattr(runtime_service, "get_mental_model", lambda *args, **kwargs: DummyMentalModel())

    payload = runtime_service.get_runtime_summary()

    assert payload["mentalState"]["mood"] == ""
    assert payload["mentalState"]["cognitiveState"] == "thrashing"
    assert payload["mentalState"]["source"] == "diagnosis"
    assert payload["mentalState"]["confidence"] == pytest.approx(0.71)
    assert payload["mentalState"]["sampleSize"] == 8
    assert payload["mentalState"]["updatedAt"] == "2026-05-18T20:00:03"

def test_ignores_windows_proactor_disconnect_noise(monkeypatch):
    monkeypatch.setattr(web_lifecycle.os, "name", "nt", raising=False)

    context = {
        "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
        "exception": ConnectionResetError(10054, "connection reset"),
        "handle": "<Handle _ProactorBasePipeTransport._call_connection_lost(None)>",
    }

    assert web_lifecycle.is_windows_proactor_disconnect_noise(context) is True

def test_keeps_non_proactor_or_non_windows_disconnects_visible(monkeypatch):
    monkeypatch.setattr(web_lifecycle.os, "name", "nt", raising=False)

    assert web_lifecycle.is_windows_proactor_disconnect_noise(
        {
            "message": "Exception in callback some_other_handle",
            "exception": ConnectionResetError(10054, "connection reset"),
            "handle": "<Handle some_other_handle>",
        }
    ) is False

    monkeypatch.setattr(web_lifecycle.os, "name", "posix", raising=False)
    assert web_lifecycle.is_windows_proactor_disconnect_noise(
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
            "exception": ConnectionResetError(10054, "connection reset"),
            "handle": "<Handle _ProactorBasePipeTransport._call_connection_lost(None)>",
        }
    ) is False

@pytest.mark.skipif(os.name != "nt", reason="monkeypatches os.name=nt; delayed module imports dispatch WindowsPath on POSIX")
def test_runtime_shutdown_queues_runtime_manager_when_state_exists(tmp_path, monkeypatch):
    script_path = tmp_path / "vibelution_launcher.ps1"
    script_path.write_text("Write-Host managed\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    calls: list[object] = []
    scene_events: list[tuple[str, str, str, dict]] = []

    def record_scene_event(component, phase, event_code, **kwargs):
        scene_events.append((component, phase, event_code, kwargs))
        return {"accepted": True}

    monkeypatch.setattr(runtime_service, "LAUNCHER_SCRIPT_PATH", script_path)
    monkeypatch.setattr(runtime_service, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(runtime_service.os, "name", "nt", raising=False)
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "record_runtime_scene_event", record_scene_event, raising=False)
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )

    response = client.post("/api/runtime/shutdown", json={"source": "web_ui", "reason": "web_close_button"})

    assert response.status_code == 202
    assert response.json()["accepted"] is True
    assert response.json()["mode"] == "runtime_manager"
    assert response.json()["chatTurns"] == []
    assert calls[0] == "ensure"
    assert calls[1] == (
        "close_workbench",
        {"reason": "web_close_button", "source": "web_ui", "stopManager": False},
        "web_ui",
    )
    event_codes = [item[2] for item in scene_events]
    assert "runtime.shutdown.requested" in event_codes
    assert "runtime.shutdown.accepted" in event_codes
    accepted_event = next(item for item in scene_events if item[2] == "runtime.shutdown.accepted")
    assert accepted_event[1] == "shutdown"
    assert accepted_event[3]["lifecycle"] is True
    assert accepted_event[3]["fields"]["mode"] == "runtime_manager"
    assert accepted_event[3]["fields"]["chatTurnCount"] == 0

def test_runtime_shutdown_electron_retire_schedules_local_exit_without_daemon(tmp_path, monkeypatch):
    """The body-less Electron retire contract exits the backend itself.

    workbenchBackendRetire.ts POSTs /api/runtime/shutdown with no body and then
    polls for process-gone + port-gone. This path must never spawn the runtime
    manager daemon or enqueue close_workbench (the old queue round-trip
    forwarded a destructive desktop "stop" back into Electron and aborted
    in-flight restarts).
    """

    calls: list[object] = []
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    # Even a canary claiming Electron ownership must not matter: the retire
    # path never consults the queue at all.
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: True)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )
    monkeypatch.setattr(
        runtime_service,
        "_schedule_local_backend_exit",
        lambda delay_seconds=0.35: calls.append("local_exit"),
    )

    response = client.post("/api/runtime/shutdown")

    assert response.status_code == 202
    payload = response.json()
    assert payload["accepted"] is True
    assert payload["mode"] == "local_retire"
    assert calls == ["local_exit"]

def test_runtime_shutdown_window_close_delegates_to_electron_and_dedupes(monkeypatch):
    """Window-level web close under an Electron-owned queue is idempotent.

    No daemon spawn, no close_workbench enqueue, and retries within the dedupe
    window reuse the first response instead of amplifying the retry storm.
    """

    runtime_service._WINDOW_CLOSE_DEDUPE.clear()
    calls: list[object] = []
    scene_events: list[tuple[str, str, str, dict]] = []

    def record_scene_event(component, phase, event_code, **kwargs):
        scene_events.append((component, phase, event_code, kwargs))
        return {"accepted": True}

    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "record_runtime_scene_event", record_scene_event, raising=False)
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: True)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )

    try:
        first = client.post("/api/runtime/shutdown", json={"source": "web_ui", "reason": "web_close_button"})
        second = client.post("/api/runtime/shutdown", json={"source": "web_ui", "reason": "web_close_button"})
    finally:
        runtime_service._WINDOW_CLOSE_DEDUPE.clear()

    assert first.status_code == 202
    assert second.status_code == 202
    first_payload = first.json()
    assert first_payload["accepted"] is True
    assert first_payload["mode"] == "electron_window_close"
    assert first_payload["delegatedTo"] == "electron_close_transaction"
    assert second.json() == first_payload
    assert calls == []
    delegated_events = [item for item in scene_events if item[2] == "runtime.shutdown.window_close_delegated"]
    assert len(delegated_events) == 1

def test_runtime_shutdown_operator_stop_dedupes_when_intent_in_flight(monkeypatch):
    """An operator stop identical to an in-flight intent never re-spawns the daemon."""

    calls: list[object] = []
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: True)
    monkeypatch.setattr(runtime_service, "has_recent_lifecycle_command", lambda *, grace_seconds: grace_seconds > 0)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )

    response = client.post("/api/runtime/shutdown", json={"source": "operator", "reason": "cli_stop", "stopManager": True})

    assert response.status_code == 202
    payload = response.json()
    assert payload["accepted"] is True
    assert payload["mode"] == "runtime_manager"
    assert calls == []

def test_runtime_shutdown_operator_stop_queues_manager_with_stop_manager_args(tmp_path, monkeypatch):
    script_path = tmp_path / "vibelution_launcher.ps1"
    script_path.write_text("Write-Host managed\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    calls: list[object] = []
    monkeypatch.setattr(runtime_service, "LAUNCHER_SCRIPT_PATH", script_path)
    monkeypatch.setattr(runtime_service, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(runtime_service.os, "name", "nt", raising=False)
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: True)
    monkeypatch.setattr(runtime_service, "has_recent_lifecycle_command", lambda *, grace_seconds: False)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )

    response = client.post("/api/runtime/shutdown", json={"source": "operator", "reason": "cli_stop", "stopManager": True})

    assert response.status_code == 202
    assert response.json()["mode"] == "runtime_manager"
    assert calls[0] == "ensure"
    assert calls[1] == (
        "close_workbench",
        {"reason": "cli_stop", "source": "operator", "stopManager": True},
        "operator",
    )

def test_runtime_restart_queues_runtime_manager_and_records_lifecycle(monkeypatch):
    calls: list[object] = []
    scene_events: list[tuple[str, str, str, dict]] = []

    def record_scene_event(component, phase, event_code, **kwargs):
        scene_events.append((component, phase, event_code, kwargs))
        return {"accepted": True}

    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "record_runtime_scene_event", record_scene_event, raising=False)
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by))
        or {"commandId": "cmd-restart-web"},
    )

    response = client.post("/api/runtime/restart")

    assert response.status_code == 202
    payload = response.json()
    assert payload["accepted"] is True
    assert payload["mode"] == "runtime_manager"
    assert payload["commandId"] == "cmd-restart-web"
    assert payload["chatTurns"] == []
    assert calls == [
        "ensure",
        (
            "restart_workbench",
            {"reason": "web_restart_button", "source": "web_ui", "noBrowser": False},
            "web_ui",
        ),
    ]
    event_codes = [item[2] for item in scene_events]
    assert "runtime.restart.requested" in event_codes
    assert "runtime.restart.accepted" in event_codes
    accepted_event = next(item for item in scene_events if item[2] == "runtime.restart.accepted")
    assert accepted_event[1] == "restart"
    assert accepted_event[3]["lifecycle"] is True
    assert accepted_event[3]["fields"]["mode"] == "runtime_manager"
    assert accepted_event[3]["fields"]["commandId"] == "cmd-restart-web"

def test_runtime_restart_delegates_to_electron_control_plane(monkeypatch):
    """With Electron owning the main-line queue, restart never spawns the daemon.

    Enqueueing restart_workbench here would double-write against the desktop
    CLI restart path, so the request is answered with a delegation result.
    """

    calls: list[object] = []
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: True)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )

    response = client.post("/api/runtime/restart")

    assert response.status_code == 202
    payload = response.json()
    assert payload["accepted"] is True
    assert payload["mode"] == "electron_restart_delegated"
    assert payload["commandId"] == ""
    assert calls == []

def test_launcher_status_exposes_project_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(standalone_launcher_service, "LAUNCHER_STATE_PATH", tmp_path / "missing-launcher-state.json")
    monkeypatch.setattr(
        standalone_launcher_service,
        "load_state",
        lambda: {
            "runtimeState": "running",
            "managerPid": 2001,
            "stateVersion": 2,
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "url": "http://127.0.0.1:8000",
                "lastReason": "launcher_start_button",
                "lastSource": "launcher_api",
                "lastTransitionAt": "2026-06-02T12:00:00Z",
            },
        },
    )
    monkeypatch.setattr(standalone_launcher_service, "load_pid", lambda: 2001)
    monkeypatch.setattr(standalone_launcher_service, "_is_process_alive", lambda pid: int(pid) == 2001)
    monkeypatch.setattr(
        standalone_launcher_service,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 3001,
            "backendAlive": True,
            "backendHealthy": True,
            "backendPort": 8000,
            "backendPortListening": True,
            "browserManaged": True,
            "browserWindowPid": 4001,
            "browserWindowAlive": True,
            "url": "http://127.0.0.1:8000",
        },
    )

    response = client.get("/api/launcher/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["launcher"]["mode"] == "standalone_control_plane"
    assert payload["launcher"]["phase"] == "phase_2a"
    assert payload["launcher"]["controlPlane"]["adapter"] == "runtime_manager"
    assert payload["launcher"]["controlPlane"]["independent"] is True
    assert payload["projectBundle"]["schemaVersion"] == 1
    assert payload["projectBundle"]["mode"] == "bundled"
    assert payload["projectBundle"]["observedState"] == "open"
    assert payload["projectBundle"]["lastOperation"]["source"] == "launcher_api"
    assert payload["projectBundle"]["backend"]["pid"] == 3001
    assert payload["projectBundle"]["frontend"]["mode"] == "bundled_static_dist"
    assert payload["projectBundle"]["browser"]["windowPid"] == 4001
    assert [component["id"] for component in payload["projectBundle"]["components"]] == ["backend", "frontend", "browser"]
    assert payload["projectBundle"]["components"][0]["requiredForRunning"] is True


def test_launcher_lifecycle_intent_claim_ack_updates_pending_row(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    db_path = tmp_path / "launcher" / "lifecycle.sqlite3"
    monkeypatch.setattr(lifecycle_intent_store, "LIFECYCLE_DB_PATH", db_path)

    result = lifecycle_intent_store.submit_lifecycle_intent(
        {
            "action": "focus_workbench",
            "reason": "recover focus after apply",
            "idempotencyKey": "self-run-1:focus",
        },
        actor_context={
            "actorType": "self_evolution_agent",
            "actorId": "self-agent",
            "sourceRunId": "self-run-1",
            "sourceTaskId": "task-1",
            "sourceWorktree": str(tmp_path / "worktree"),
        },
        active_work_runs=[],
    )

    assert result["status"] == "accepted"
    claimed = lifecycle_intent_store.claim_desktop_action(
        desktop_session_id="desktop-session-1",
        lease_seconds=30,
    )
    assert claimed["action"] == "focus_workbench"
    assert claimed["status"] == "claimed"
    assert lifecycle_intent_store.claim_desktop_action(desktop_session_id="desktop-session-2", lease_seconds=30) == {}

    acked = lifecycle_intent_store.ack_desktop_action(
        claimed["actionId"],
        desktop_session_id="desktop-session-1",
        result={"windowId": 42, "rendererProcessId": 4242},
    )
    assert acked["status"] == "succeeded"
    assert lifecycle_intent_store.claim_desktop_action(desktop_session_id="desktop-session-1", lease_seconds=30) == {}


def test_web_launcher_desktop_action_claim_forwards_bounded_wait(monkeypatch):
    calls = []
    monkeypatch.setattr(
        standalone_launcher_service,
        "claim_desktop_action",
        lambda desktop_session_id, *, lease_seconds=30, wait_ms=0: calls.append(
            (desktop_session_id, lease_seconds, wait_ms)
        )
        or {},
    )

    response = client.post(
        "/api/launcher/desktop-actions/claim",
        json={"desktopSessionId": "desktop-session-1", "leaseSeconds": 30, "waitMs": 1750},
    )

    assert response.status_code == 200
    assert response.json() == {}
    assert calls == [("desktop-session-1", 30, 1750)]


def test_launcher_lifecycle_intent_long_poll_claims_action_created_while_waiting(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    monkeypatch.setattr(
        lifecycle_intent_store,
        "LIFECYCLE_DB_PATH",
        tmp_path / "launcher" / "lifecycle.sqlite3",
    )
    submitted = False

    def submit_after_first_wait(_seconds: float) -> None:
        nonlocal submitted
        if submitted:
            return
        submitted = True
        lifecycle_intent_store.submit_lifecycle_intent(
            {
                "action": "focus_workbench",
                "reason": "wake bounded desktop action poll",
                "idempotencyKey": "long-poll:focus",
            },
            actor_context={
                "actorType": "desktop_supervisor",
                "actorId": "desktop-1",
                "sourceRunId": "",
                "sourceTaskId": "",
                "sourceWorktree": "",
            },
            active_work_runs=[],
        )

    monkeypatch.setattr(lifecycle_intent_store.time, "sleep", submit_after_first_wait)

    claimed = lifecycle_intent_store.claim_desktop_action(
        desktop_session_id="desktop-session-1",
        lease_seconds=30,
        wait_ms=5000,
        poll_interval_ms=10,
    )

    assert submitted is True
    assert claimed["action"] == "focus_workbench"
    assert claimed["claimedBy"] == "desktop-session-1"


def test_launcher_lifecycle_intent_empty_long_poll_does_not_repeat_write_claims(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    monkeypatch.setattr(
        lifecycle_intent_store,
        "LIFECYCLE_DB_PATH",
        tmp_path / "launcher" / "lifecycle.sqlite3",
    )
    monotonic_values = iter((0.0, 0.0, 0.2))
    last_monotonic = 0.0

    def monotonic() -> float:
        nonlocal last_monotonic
        # Teardown can read the clock after the poll script ends. Keep the last
        # sample instead of raising StopIteration out of a fixture generator.
        last_monotonic = next(monotonic_values, last_monotonic)
        return last_monotonic

    monkeypatch.setattr(lifecycle_intent_store.time, "monotonic", monotonic)
    monkeypatch.setattr(lifecycle_intent_store.time, "sleep", lambda _seconds: None)
    original_claim_once = lifecycle_intent_store._claim_desktop_action_once
    claim_attempts = 0

    def count_claim_attempts(*args, **kwargs):
        nonlocal claim_attempts
        claim_attempts += 1
        return original_claim_once(*args, **kwargs)

    monkeypatch.setattr(lifecycle_intent_store, "_claim_desktop_action_once", count_claim_attempts)

    assert (
        lifecycle_intent_store.claim_desktop_action(
            desktop_session_id="desktop-session-1",
            wait_ms=100,
            poll_interval_ms=10,
        )
        == {}
    )
    assert claim_attempts == 1


def test_launcher_lifecycle_intent_rejects_runtime_effects_during_active_work(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    monkeypatch.setattr(lifecycle_intent_store, "LIFECYCLE_DB_PATH", tmp_path / "launcher" / "lifecycle.sqlite3")

    result = lifecycle_intent_store.submit_lifecycle_intent(
        {
            "action": "restart_after_apply",
            "reason": "apply completed",
            "idempotencyKey": "self-run-1:restart",
        },
        actor_context={
            "actorType": "self_evolution_agent",
            "actorId": "self-agent",
            "sourceRunId": "self-run-1",
            "sourceTaskId": "task-1",
            "sourceWorktree": str(tmp_path / "worktree"),
        },
        active_work_runs=[{"runId": "active-1", "status": "running"}],
    )

    assert result["status"] == "rejected"
    assert result["rejectionReason"] == "active_work_running"
    assert lifecycle_intent_store.claim_desktop_action(desktop_session_id="desktop-session-1", lease_seconds=30) == {}


def test_launcher_lifecycle_intent_releases_expired_desktop_action_lease(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    db_path = tmp_path / "launcher" / "lifecycle.sqlite3"
    monkeypatch.setattr(lifecycle_intent_store, "LIFECYCLE_DB_PATH", db_path)
    lifecycle_intent_store.submit_lifecycle_intent(
        {"action": "open_workbench", "reason": "focus", "idempotencyKey": "run-1:open"},
        actor_context={
            "actorType": "desktop_supervisor",
            "actorId": "desktop-1",
            "sourceRunId": "",
            "sourceTaskId": "",
            "sourceWorktree": "",
        },
        active_work_runs=[],
    )
    first = lifecycle_intent_store.claim_desktop_action(desktop_session_id="desktop-session-1", lease_seconds=1)
    expired = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE desktop_actions SET lease_expires_at = ? WHERE action_id = ?",
            (expired, first["actionId"]),
        )

    second = lifecycle_intent_store.claim_desktop_action(desktop_session_id="desktop-session-2", lease_seconds=30)
    assert second["actionId"] == first["actionId"]
    assert second["claimAttempt"] == 2


def test_launcher_lifecycle_wrong_session_cannot_finish_desktop_action(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    db_path = tmp_path / "launcher" / "lifecycle.sqlite3"
    monkeypatch.setattr(lifecycle_intent_store, "LIFECYCLE_DB_PATH", db_path)
    intent = lifecycle_intent_store.submit_lifecycle_intent(
        {"action": "focus_workbench", "reason": "focus", "idempotencyKey": "run-1:focus"},
        actor_context={
            "actorType": "desktop_supervisor",
            "actorId": "desktop-1",
            "sourceRunId": "",
            "sourceTaskId": "",
            "sourceWorktree": "",
        },
        active_work_runs=[],
    )
    claimed = lifecycle_intent_store.claim_desktop_action(desktop_session_id="desktop-session-1", lease_seconds=30)

    assert lifecycle_intent_store.ack_desktop_action(
        claimed["actionId"],
        desktop_session_id="desktop-session-2",
        result={"windowId": 42},
    ) == {}
    assert lifecycle_intent_store.fail_desktop_action(
        claimed["actionId"],
        desktop_session_id="desktop-session-2",
        result={"reason": "wrong session"},
    ) == {}
    assert lifecycle_intent_store.get_lifecycle_intent(intent["intentId"])["status"] == "accepted"

    acked = lifecycle_intent_store.ack_desktop_action(
        claimed["actionId"],
        desktop_session_id="desktop-session-1",
        result={"windowId": 42},
    )
    assert acked["status"] == "succeeded"
    assert lifecycle_intent_store.get_lifecycle_intent(intent["intentId"])["status"] == "succeeded"


def test_launcher_lifecycle_desktop_action_retry_exhaustion_fails_parent_intent(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    db_path = tmp_path / "launcher" / "lifecycle.sqlite3"
    monkeypatch.setattr(lifecycle_intent_store, "LIFECYCLE_DB_PATH", db_path)
    intent = lifecycle_intent_store.submit_lifecycle_intent(
        {"action": "open_workbench", "reason": "open", "idempotencyKey": "run-1:open"},
        actor_context={
            "actorType": "desktop_supervisor",
            "actorId": "desktop-1",
            "sourceRunId": "",
            "sourceTaskId": "",
            "sourceWorktree": "",
        },
        active_work_runs=[],
    )

    action_id = ""
    for expected_attempt in (1, 2, 3):
        claimed = lifecycle_intent_store.claim_desktop_action(
            desktop_session_id=f"desktop-session-{expected_attempt}",
            lease_seconds=1,
        )
        assert claimed["claimAttempt"] == expected_attempt
        action_id = claimed["actionId"]
        expired = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "UPDATE desktop_actions SET lease_expires_at = ? WHERE action_id = ?",
                (expired, action_id),
            )

    assert lifecycle_intent_store.claim_desktop_action(desktop_session_id="desktop-session-4", lease_seconds=30) == {}

    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT status FROM desktop_actions WHERE action_id = ?", (action_id,)).fetchone()
    assert row[0] == "failed"
    assert lifecycle_intent_store.get_lifecycle_intent(intent["intentId"])["status"] == "failed"


def test_launcher_lifecycle_runtime_dispatch_and_completion_are_terminal_truth(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    monkeypatch.setattr(lifecycle_intent_store, "LIFECYCLE_DB_PATH", tmp_path / "launcher" / "lifecycle.sqlite3")
    intent = lifecycle_intent_store.submit_lifecycle_intent(
        {"action": "restart_after_apply", "reason": "apply complete", "idempotencyKey": "run-1:restart"},
        actor_context={
            "actorType": "self_evolution_agent",
            "actorId": "self-agent",
            "sourceRunId": "run-1",
            "sourceTaskId": "task-1",
            "sourceWorktree": str(tmp_path / "worktree"),
        },
        active_work_runs=[],
    )

    executing = lifecycle_intent_store.record_runtime_dispatch(intent["intentId"], command_id="cmd-1")
    assert executing["status"] == "executing"
    assert executing["commandId"] == "cmd-1"

    completed = lifecycle_intent_store.complete_lifecycle_intent(
        intent["intentId"],
        status="succeeded",
        result={"commandId": "cmd-1", "ok": True},
    )
    assert completed["status"] == "succeeded"
    assert completed["result"]["ok"] is True


def test_launcher_lifecycle_reconciles_runtime_manager_success_result(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    scene_events: list[tuple[str, dict]] = []
    results_dir = tmp_path / "runtime_manager" / "results"
    results_dir.mkdir(parents=True)
    monkeypatch.setattr(lifecycle_intent_store, "LIFECYCLE_DB_PATH", tmp_path / "launcher" / "lifecycle.sqlite3")
    monkeypatch.setattr(standalone_launcher_service, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(
        standalone_launcher_service,
        "append_runtime_manager_file_event",
        lambda event_code, payload, **kwargs: scene_events.append((event_code, payload)) or "2026-06-26T09:00:00Z",
    )
    intent = lifecycle_intent_store.submit_lifecycle_intent(
        {"action": "restart_after_apply", "reason": "apply complete", "idempotencyKey": "run-1:restart"},
        actor_context={
            "actorType": "self_evolution_agent",
            "actorId": "self-agent",
            "sourceRunId": "run-1",
            "sourceTaskId": "task-1",
            "sourceWorktree": str(tmp_path / "worktree"),
        },
        active_work_runs=[],
    )
    lifecycle_intent_store.record_runtime_dispatch(intent["intentId"], command_id="cmd-success")
    (results_dir / "cmd-success.json").write_text(
        json.dumps({"commandId": "cmd-success", "completed": True, "ok": True, "message": "done"}),
        encoding="utf-8",
    )

    reconciled = standalone_launcher_service.get_lifecycle_intent(intent["intentId"])

    assert reconciled["status"] == "succeeded"
    assert reconciled["result"]["commandId"] == "cmd-success"
    assert reconciled["result"]["ok"] is True
    assert scene_events[-1][0] == "launcher.lifecycle_intent.runtime_terminal"
    assert scene_events[-1][1]["fields"] == {
        "action": "restart_after_apply",
        "commandId": "cmd-success",
        "intentId": intent["intentId"],
        "ok": True,
        "sourceRunId": "run-1",
        "sourceTaskId": "task-1",
        "status": "succeeded",
    }


def test_launcher_lifecycle_intent_status_route_reconciles_runtime_manager_failure(tmp_path, monkeypatch):
    from core.launcher import lifecycle_intent_store

    scene_events: list[tuple[str, dict]] = []
    results_dir = tmp_path / "runtime_manager" / "results"
    results_dir.mkdir(parents=True)
    monkeypatch.setattr(lifecycle_intent_store, "LIFECYCLE_DB_PATH", tmp_path / "launcher" / "lifecycle.sqlite3")
    monkeypatch.setattr(standalone_launcher_service, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(
        standalone_launcher_service,
        "append_runtime_manager_file_event",
        lambda event_code, payload, **kwargs: scene_events.append((event_code, payload)) or "2026-06-26T09:00:00Z",
    )
    intent = lifecycle_intent_store.submit_lifecycle_intent(
        {"action": "recover_after_crash", "reason": "recover", "idempotencyKey": "run-1:recover"},
        actor_context={
            "actorType": "launcher_api",
            "actorId": "launcher-control-plane",
            "sourceRunId": "",
            "sourceTaskId": "",
            "sourceWorktree": "",
        },
        active_work_runs=[],
    )
    lifecycle_intent_store.record_runtime_dispatch(intent["intentId"], command_id="cmd-failed")
    (results_dir / "cmd-failed.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-failed",
                "completed": True,
                "ok": False,
                "message": "recover failed",
                "errorType": "RuntimeError",
            }
        ),
        encoding="utf-8",
    )

    response = client.get(f"/api/launcher/lifecycle-intents/{intent['intentId']}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "failed"
    assert payload["result"]["commandId"] == "cmd-failed"
    assert payload["result"]["ok"] is False
    assert scene_events[-1][0] == "launcher.lifecycle_intent.runtime_terminal"
    assert scene_events[-1][1]["fields"]["intentId"] == intent["intentId"]
    assert scene_events[-1][1]["fields"]["status"] == "failed"
    assert scene_events[-1][1]["fields"]["commandId"] == "cmd-failed"
    assert scene_events[-1][1]["fields"]["ok"] is False
    assert scene_events[-1][1]["fields"]["errorType"] == "RuntimeError"


def test_self_evolution_restart_request_uses_launcher_lifecycle_service(monkeypatch):
    captured: dict[str, object] = {}
    captured_context: dict[str, object] = {}
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES["self-run-1"] = {
            "runId": "self-run-1",
            "status": "done",
            "phase": "done",
            "taskId": "task-1",
            "worktree": "C:/worktree",
            "rollback": {"status": "available"},
        }

    def fake_submit(payload: dict[str, object], *, actor_context: dict[str, object]) -> dict[str, object]:
        captured.update(payload)
        captured_context.update(actor_context)
        return {"intentId": "intent-1", "status": "accepted", "action": payload["action"]}

    monkeypatch.setattr(self_evolution_control_service.launcher_service, "submit_lifecycle_intent", fake_submit)

    result = self_evolution_control_service.request_lifecycle_intent(
        action="restart_after_apply",
        reason="apply completed",
        run_id="self-run-1",
        task_id="task-1",
        worktree="C:/worktree",
    )

    assert result["intentId"] == "intent-1"
    assert captured["action"] == "restart_after_apply"
    assert captured_context["actorType"] == "self_evolution_agent"
    assert captured_context["sourceRunId"] == "self-run-1"


def test_self_evolution_lifecycle_intent_uses_trusted_run_context(monkeypatch):
    captured: dict[str, object] = {}
    captured_context: dict[str, object] = {}
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES["self-run-trusted"] = {
            "runId": "self-run-trusted",
            "status": "done",
            "phase": "done",
            "taskId": "trusted-task",
            "worktree": "C:/trusted-worktree",
            "rollback": {"status": "available"},
        }

    def fake_submit(payload: dict[str, object], *, actor_context: dict[str, object]) -> dict[str, object]:
        captured.update(payload)
        captured_context.update(actor_context)
        return {"intentId": "intent-trusted", "status": "accepted", "action": payload["action"]}

    monkeypatch.setattr(self_evolution_control_service.launcher_service, "submit_lifecycle_intent", fake_submit)

    result = self_evolution_control_service.request_lifecycle_intent(
        action="restart_after_apply",
        reason="apply completed",
        run_id="self-run-trusted",
        task_id="payload-task",
        worktree="C:/payload-worktree",
    )

    assert result["intentId"] == "intent-trusted"
    assert captured["idempotencyKey"] == "self-run-trusted:restart_after_apply"
    assert captured_context["sourceRunId"] == "self-run-trusted"
    assert captured_context["sourceTaskId"] == "trusted-task"
    assert captured_context["sourceWorktree"] == "C:/trusted-worktree"


@pytest.mark.parametrize(
    ("status", "rollback_status"),
    [
        ("running", "available"),
        ("done", "unavailable"),
    ],
)
def test_self_evolution_restart_after_apply_rejects_invalid_apply_rollback_state(
    monkeypatch,
    status,
    rollback_status,
):
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES["self-run-invalid-apply"] = {
            "runId": "self-run-invalid-apply",
            "status": status,
            "phase": status,
            "taskId": "task-1",
            "worktree": "C:/worktree",
            "rollback": {"status": rollback_status},
        }

    monkeypatch.setattr(
        self_evolution_control_service.launcher_service,
        "submit_lifecycle_intent",
        lambda *args, **kwargs: pytest.fail("invalid apply state must not be submitted to Launcher"),
    )

    with pytest.raises(self_evolution_control_service.SelfEvolutionRunValidationError):
        self_evolution_control_service.request_lifecycle_intent(
            action="restart_after_apply",
            reason="apply completed",
            run_id="self-run-invalid-apply",
            task_id="task-1",
            worktree="C:/worktree",
        )


@pytest.mark.parametrize(
    ("run_status", "expected_error"),
    [
        (None, self_evolution_control_service.SelfEvolutionRunNotFoundError),
        ("done", self_evolution_control_service.SelfEvolutionRunValidationError),
        ("running", self_evolution_control_service.SelfEvolutionRunValidationError),
    ],
)
def test_self_evolution_resume_lifecycle_intent_rejects_unknown_terminal_or_running_runs(
    monkeypatch,
    run_status,
    expected_error,
):
    if run_status is not None:
        with self_evolution_control_service._RUN_STATE_LOCK:
            self_evolution_control_service._RUN_STATES["self-run-resume"] = {
                "runId": "self-run-resume",
                "status": run_status,
                "phase": run_status,
                "taskId": "task-1",
                "worktree": "C:/worktree",
                "rollback": {"status": "available"},
            }

    monkeypatch.setattr(
        self_evolution_control_service.launcher_service,
        "submit_lifecycle_intent",
        lambda *args, **kwargs: pytest.fail("invalid resume state must not be submitted to Launcher"),
    )

    with pytest.raises(expected_error):
        self_evolution_control_service.request_lifecycle_intent(
            action="resume_self_evolution",
            reason="resume after pause",
            run_id="self-run-resume",
            task_id="task-1",
            worktree="C:/worktree",
        )


def test_self_evolution_lifecycle_intent_status_route_uses_trusted_context(tmp_path, monkeypatch):
    from core.launcher import lifecycle_action_dispatcher, lifecycle_intent_store

    monkeypatch.setattr(lifecycle_intent_store, "LIFECYCLE_DB_PATH", tmp_path / "launcher" / "lifecycle.sqlite3")
    monkeypatch.setattr(standalone_launcher_service, "launcher_active_work_runs", lambda: [])
    monkeypatch.setattr(
        lifecycle_action_dispatcher,
        "dispatch_runtime_effect_intent",
        lambda intent: {"commandId": "cmd-self-1", "action": intent["action"]},
    )
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES["self-run-route"] = {
            "runId": "self-run-route",
            "status": "done",
            "phase": "done",
            "taskId": "trusted-route-task",
            "worktree": str(tmp_path / "trusted-worktree"),
            "rollback": {"status": "available"},
        }

    intent = self_evolution_control_service.request_lifecycle_intent(
        action="restart_after_apply",
        reason="apply completed",
        run_id="self-run-route",
        task_id="payload-task",
        worktree=str(tmp_path / "payload-worktree"),
    )

    response = client.get(f"/api/launcher/lifecycle-intents/{intent['intentId']}")

    assert intent["sourceRunId"] == "self-run-route"
    assert intent["sourceTaskId"] == "trusted-route-task"
    assert intent["sourceWorktree"] == str(tmp_path / "trusted-worktree")
    assert response.status_code == 200
    payload = response.json()
    assert payload["intentId"] == intent["intentId"]
    assert payload["status"] == "executing"
    assert payload["commandId"] == "cmd-self-1"
    assert payload["sourceRunId"] == "self-run-route"
    assert payload["sourceTaskId"] == "trusted-route-task"
    assert payload["sourceWorktree"] == str(tmp_path / "trusted-worktree")


def test_runtime_restart_blocks_active_work(monkeypatch):
    calls: list[object] = []
    scene_events: list[tuple[str, str, str, dict]] = []

    def record_scene_event(component, phase, event_code, **kwargs):
        scene_events.append((component, phase, event_code, kwargs))
        return {"accepted": True}

    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {},
            "activeItems": {
                "chat_turn": [
                    {
                        "sessionId": "session-live",
                        "runId": "chat-turn-live",
                        "status": "running",
                    }
                ]
            },
        },
    )
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "record_runtime_scene_event", record_scene_event, raising=False)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by))
        or {"commandId": "cmd-restart-web"},
    )

    response = client.post("/api/runtime/restart")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "active_work_restart_blocked"
    assert detail["message"] == "有进行中的任务，无法重启 Vibelution。请等待任务完成或先停止任务。"
    assert detail["activeWorkRuns"] == [
        {
            "kind": "chat_turn",
            "runId": "chat-turn-live",
            "status": "running",
            "sessionId": "session-live",
        }
    ]
    assert detail["forceAvailable"] is True
    assert detail["forceChannelHint"]
    assert calls == []
    event_codes = [item[2] for item in scene_events]
    assert "runtime.restart.requested" in event_codes
    assert "runtime.restart.blocked_active_work" in event_codes
    assert "runtime.restart.accepted" not in event_codes
    blocked_event = next(item for item in scene_events if item[2] == "runtime.restart.blocked_active_work")
    assert blocked_event[3]["outcome"] == "blocked"
    assert blocked_event[3]["fields"]["activeWorkCount"] == 1
    assert blocked_event[3]["fields"]["forceAvailable"] is True

def test_runtime_restart_blocks_without_stopping_active_work(monkeypatch):
    calls: list[object] = []
    self_calls: list[str] = []
    supervised_calls: list[str] = []
    worktree_calls: list[str] = []
    stop_calls: list[str] = []

    def fail_stop(session_id):
        stop_calls.append(session_id)
        raise RuntimeError(f"stop failed for {session_id}")

    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(
        runtime_service,
        "list_active_session_work_runs",
        lambda: [{"sessionId": "session-live", "runId": "chat-turn-live", "status": "running"}],
    )
    monkeypatch.setattr(runtime_service, "request_stop_session_turn", fail_stop)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by))
        or {"commandId": "cmd-restart-web"},
    )
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_self_evolution_for_shutdown",
        lambda reason: self_calls.append(reason) or [{"runId": "web-self-active", "status": "cancelled"}],
    )
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_supervised_evolution_for_shutdown",
        lambda reason: supervised_calls.append(reason) or [{"runId": "web-supervised-active", "status": "cancelled"}],
    )
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_supervised_worktree_evolution_for_shutdown",
        lambda reason: worktree_calls.append(reason) or [{"runId": "web-worktree-active", "status": "cancelled"}],
        raising=False,
    )

    response = client.post("/api/runtime/restart")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "active_work_restart_blocked"
    assert detail["activeWorkRuns"][0]["runId"] == "chat-turn-live"
    assert detail["forceAvailable"] is True
    assert stop_calls == []
    assert self_calls == []
    assert supervised_calls == []
    assert worktree_calls == []
    assert calls == []

@pytest.mark.skipif(os.name != "nt", reason="monkeypatches os.name=nt; delayed module imports dispatch WindowsPath on POSIX")
@pytest.mark.parametrize("user_restart", [False, True])
def test_runtime_shutdown_blocks_active_chat_turn_before_manager_close(tmp_path, monkeypatch, user_restart):
    monkeypatch.setattr(runtime_service, "get_web_language", lambda: "zh")
    monkeypatch.setattr(runtime_service, "_stop_additional_work_for_restart", lambda **kwargs: [])
    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    cfg = runtime_service.get_config().model_copy(deep=True)
    primary_profile = cfg.llm.get_profile(role="primary")
    provider_id = primary_profile.provider_id
    cfg.llm.providers[provider_id].context_window = 8192
    cfg.llm.model_library["runtime-shutdown-test"] = {
        "provider_id": provider_id,
        "model": "runtime-shutdown-test",
        "label": "Runtime shutdown test",
    }
    monkeypatch.setattr(runtime_service, "get_config", lambda: cfg)
    monkeypatch.setattr(session_service, "get_config", lambda: cfg)
    # Harvest now reads the projection before the guard; keep the room/evolution
    # reads hermetic so only the real session turn participates in this test.
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "_force_cancel_self_evolution_for_shutdown", lambda reason: [])
    monkeypatch.setattr(runtime_service, "_force_cancel_supervised_evolution_for_shutdown", lambda reason: [])
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_supervised_worktree_evolution_for_shutdown",
        lambda reason: [],
        raising=False,
    )
    agent = agent_directory_service.ensure_agent_for_session(
        "session-live",
        display_name="真实会话",
        llm_bindings={"dialogue": {"modelId": "runtime-shutdown-test"}},
        prompt_template_id="prompt-chat-default",
    )
    _bind_seeded_session_agent(tmp_path, agent)
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: None)
    script_path = tmp_path / "vibelution_launcher.ps1"
    script_path.write_text("Write-Host managed\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    calls: list[object] = []

    monkeypatch.setattr(runtime_service, "LAUNCHER_SCRIPT_PATH", script_path)
    monkeypatch.setattr(runtime_service, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(runtime_service.os, "name", "nt", raising=False)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(runtime_service, "_schedule_local_backend_exit", lambda: calls.append("local_exit"))
    monkeypatch.setattr(runtime_service, "_stop_active_source_collection_runs_before_shutdown", lambda **kwargs: [])
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )

    try:
        submit_response = client.post(
            "/api/sessions/session-live/messages",
            json={"content": "关闭前保存当前对话现场"},
        )
        assert submit_response.status_code == 202
        turn_control = session_service._get_session_turn_control("session-live")
        assert turn_control is not None
        session_service._set_session_live_output(
            "session-live",
            turn_id=turn_control.turn_id,
            thought="关闭前已经捕获到思考片段。",
            content="当前回答已经输出了一半。",
            tool_calls=[{"name": "read_file_tool", "status": "done", "summary": "runtime_service.py"}],
        )

        if user_restart:
            response = client.post("/api/runtime/shutdown", json={
                "source": "electron_user_restart", "reason": "user_restart", "interruptActiveWork": True,
            })
            assert response.status_code == 202
            assert response.json()["mode"] == "local_retire"
            assert calls == ["local_exit"]  # No daemon command or second lifecycle writer.
            assert session_service.load_chat_turn_work_run_summary()["active"] is None
            detail = session_service.get_session_detail("session-live")
            assert detail["currentPhase"] == "ready"
            events = session_service.load_conversation_events(tmp_path, "session-live")
            assistant = next(event for event in events if event.event_type == session_service.EVENT_ASSISTANT_MESSAGE and event.turn_id == turn_control.turn_id)
            assert "当前回答已经输出了一半。" in assistant.payload["content"]
            assert assistant.status == "stopped"
            # Read the durable state and journal rather than only the controller.
            persisted = session_service.load_session_chat_state(tmp_path, "session-live")
            assert persisted["last_turn_terminal_reason"] == "stopped_by_user"
            from core.chat.turn_journal import turn_has_terminal_event
            assert turn_has_terminal_event(tmp_path, "session-live", turn_control.turn_id)
            # A worker finishing after interruption must not append its answer
            # or change the saved stopped turn to a completed one.
            before = [(event.event_id, event.event_type) for event in events]
            session_service._persist_session_turn_result(
                "session-live", {"status": "completed", "summary": "late worker answer"},
                turn_id=turn_control.turn_id,
            )
            after = session_service.load_conversation_events(tmp_path, "session-live")
            assert [(event.event_id, event.event_type) for event in after] == before
        else:
            response = client.post("/api/runtime/shutdown")
            assert response.status_code == 409
            detail = response.json()["detail"]
            assert detail["code"] == "active_work_stop_blocked"
            assert detail["message"] == "有进行中的任务，无法停止 Vibelution。请等待任务完成或先停止任务。"
            assert detail["activeWorkRuns"][0]["runId"] == turn_control.turn_id
            assert calls == []
            active = session_service.load_chat_turn_work_run_summary()["active"]
            assert active["runId"] == turn_control.turn_id
    finally:
        session_service._set_session_running("session-live", False)
        session_service._clear_session_turn_control("session-live")
        session_service._clear_session_live_output("session-live")

@pytest.mark.slow
@pytest.mark.skipif(os.name != "nt", reason="monkeypatches os.name=nt; delayed module imports dispatch WindowsPath on POSIX")
def test_runtime_shutdown_blocks_active_chat_room_round_without_stopping_it(tmp_path, monkeypatch):
    scene_events: list[tuple[str, str, str, dict]] = []

    def record_scene_event(component, phase, event_code, **kwargs):
        scene_events.append((component, phase, event_code, kwargs))
        return {"accepted": True}

    monkeypatch.setattr(runtime_service, "record_runtime_scene_event", record_scene_event, raising=False)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(chat_room_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    script_path = tmp_path / "vibelution_launcher.ps1"
    script_path.write_text("Write-Host managed\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    calls: list[object] = []

    monkeypatch.setattr(runtime_service, "LAUNCHER_SCRIPT_PATH", script_path)
    monkeypatch.setattr(runtime_service, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(runtime_service.os, "name", "nt", raising=False)
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])

    alpha = session_service.create_chat_session(title="Alpha Agent")
    beta = session_service.create_chat_session(title="Beta Agent")
    room = chat_room_service.create_chat_room(
        title="关闭前群聊",
        participant_agent_ids=[alpha["agentId"], beta["agentId"]],
        config={"maxSpeakers": 1},
    )
    room_started = threading.Event()
    release_room = threading.Event()

    def blocking_runner(participant, prompt, context):
        room_started.set()
        assert release_room.wait(2.0)
        return {
            "status": "completed",
            "raw_output": "room done",
            "summary": "room done",
        }

    room_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pytest-runtime-shutdown-room")
    monkeypatch.setattr(chat_room_service, "_CHAT_ROOM_EXECUTOR", room_executor)
    detail = chat_room_service.start_chat_room_round(
        room["roomId"],
        "关闭前保存群聊现场",
        agent_runner=blocking_runner,
        background=True,
    )
    round_id = detail["activeRoundId"]
    assert round_id
    assert room_started.wait(1.0)

    try:
        response = client.post("/api/runtime/shutdown", json={"source": "web_ui", "reason": "web_close_button"})

        assert response.status_code == 409, json.dumps(response.json(), ensure_ascii=False, default=str)
        payload = response.json()["detail"]
        assert payload["code"] == "active_work_stop_blocked"
        assert payload["activeWorkRuns"][0]["runId"] == round_id
        assert calls == []
        final_detail = chat_room_service.get_chat_room_detail(room["roomId"])
        assert final_detail["status"] == "running"
        assert final_detail["activeRoundId"] == round_id
        harvest_events = [item for item in scene_events if item[2] == "runtime.shutdown.harvest_action"]
        assert harvest_events == []
        event_codes = [item[2] for item in scene_events]
        assert "runtime.shutdown.blocked_active_work" in event_codes
        assert "runtime.shutdown.accepted" not in event_codes
    finally:
        release_room.set()
        room_executor.shutdown(wait=True, cancel_futures=True)


def test_runtime_shutdown_blocks_active_source_collection_without_stopping_it(monkeypatch):
    active = True
    stop_calls: list[tuple[str, str, str]] = []
    exit_calls: list[str] = []

    def work_run_summary():
        payload = (
            {
                "runId": "source-collection-live",
                "runKind": "source_collection_run",
                "teamId": "research-team",
                "status": "running",
                "currentPhase": "searching",
            }
            if active
            else None
        )
        return {
            "active": {"source_collection_run": payload},
            "activeItems": {
                "source_collection_run": [payload] if payload is not None else [],
            },
        }

    def stop_source_collection(team_id: str, run_id: str, *, reason: str):
        nonlocal active
        stop_calls.append((team_id, run_id, reason))
        active = False
        return {"runId": run_id, "status": "cancelled"}

    monkeypatch.setattr(runtime_service, "_work_run_summary", work_run_summary)
    monkeypatch.setattr(runtime_service, "get_web_language", lambda: "en")
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(
        source_collection_runs,
        "stop_source_collection_search",
        stop_source_collection,
    )
    monkeypatch.setattr(runtime_service, "_force_cancel_self_evolution_for_shutdown", lambda reason: [])
    monkeypatch.setattr(runtime_service, "_force_cancel_supervised_evolution_for_shutdown", lambda reason: [])
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_supervised_worktree_evolution_for_shutdown",
        lambda reason: [],
    )
    monkeypatch.setattr(
        runtime_service,
        "_schedule_local_backend_exit",
        lambda delay_seconds=0.35: exit_calls.append("local"),
    )

    response = client.post("/api/runtime/shutdown")

    assert response.status_code == 409
    payload = response.json()["detail"]
    assert payload["activeWorkRuns"][0]["runId"] == "source-collection-live"
    assert stop_calls == []
    assert exit_calls == []


def test_runtime_shutdown_blocks_active_evolution_runs_before_manager_close(tmp_path, monkeypatch):
    script_path = tmp_path / "vibelution_launcher.ps1"
    script_path.write_text("Write-Host managed\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    calls: list[object] = []
    self_calls: list[str] = []
    supervised_calls: list[str] = []
    worktree_calls: list[str] = []

    monkeypatch.setattr(runtime_service, "LAUNCHER_SCRIPT_PATH", script_path)
    monkeypatch.setattr(runtime_service, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(runtime_service.os, "name", "nt", raising=False)
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "self_evolution_run": {"runId": "web-self-active", "status": "running"},
                "supervised_evolution_run": {"runId": "web-supervised-active", "status": "running"},
                "supervised_worktree_evolution_run": {"runId": "web-worktree-active", "status": "running"},
            },
            "activeItems": {},
        },
    )
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_self_evolution_for_shutdown",
        lambda reason: self_calls.append(reason) or [{"runId": "web-self-active", "status": "cancelled"}],
    )
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_supervised_evolution_for_shutdown",
        lambda reason: supervised_calls.append(reason) or [{"runId": "web-supervised-active", "status": "cancelled"}],
    )
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_supervised_worktree_evolution_for_shutdown",
        lambda reason: worktree_calls.append(reason) or [{"runId": "web-worktree-active", "status": "cancelled"}],
        raising=False,
    )

    response = client.post("/api/runtime/shutdown")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "active_work_stop_blocked"
    assert detail["message"] == "有进行中的任务，无法停止 Vibelution。请等待任务完成或先停止任务。"
    assert {item["runId"] for item in detail["activeWorkRuns"]} == {
        "web-self-active",
        "web-supervised-active",
        "web-worktree-active",
    }
    assert self_calls == []
    assert supervised_calls == []
    assert worktree_calls == []
    assert calls == []

def test_runtime_shutdown_blocks_active_chat_turn_when_stop_fails(tmp_path, monkeypatch):
    script_path = tmp_path / "vibelution_launcher.ps1"
    script_path.write_text("Write-Host managed\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    calls: list[object] = []
    stop_calls: list[str] = []

    def fail_stop(session_id):
        stop_calls.append(session_id)
        raise RuntimeError(f"stop failed for {session_id}")

    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "LAUNCHER_SCRIPT_PATH", script_path)
    monkeypatch.setattr(runtime_service, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(runtime_service.os, "name", "nt", raising=False)
    monkeypatch.setattr(
        runtime_service,
        "list_active_session_work_runs",
        lambda: [{"sessionId": "session-live", "runId": "chat-turn-live", "status": "running"}],
    )
    monkeypatch.setattr(runtime_service, "request_stop_session_turn", fail_stop)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_service,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by)),
    )

    response = client.post("/api/runtime/shutdown")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "active_work_stop_blocked"
    assert detail["activeWorkRuns"][0]["sessionId"] == "session-live"
    assert detail["activeWorkRuns"][0]["runId"] == "chat-turn-live"
    assert detail["forceAvailable"] is True
    assert detail["forceChannelHint"]
    assert stop_calls == []
    assert calls == []

@pytest.mark.parametrize("source,reason,interrupt", [
    ("web_ui", "user_restart", True),
    ("electron_user_restart", "web_close_button", True),
    ("electron_user_restart", "user_restart", False),
])
def test_runtime_shutdown_pause_flag_does_not_authorize_other_sources(monkeypatch, source, reason, interrupt):
    calls = []
    monkeypatch.setattr(runtime_service, "_restart_guard_active_work_runs", lambda: [{"kind": "chat_turn", "runId": "r", "status": "running"}])
    monkeypatch.setattr(runtime_service, "_retire_for_user_restart", lambda lang: calls.append("retire"))
    response = client.post("/api/runtime/shutdown", json={"source": source, "reason": reason, "interruptActiveWork": interrupt})
    assert response.status_code == 409
    assert calls == []


def test_runtime_user_restart_cleanup_failure_preserves_backend(monkeypatch):
    monkeypatch.setattr(runtime_service, "_stop_additional_work_for_restart", lambda **kwargs: [])
    calls = []
    deadlines = []
    monkeypatch.setattr(runtime_service, "_stop_active_chat_room_rounds_before_shutdown", lambda **kwargs: deadlines.append(kwargs["deadline"]) or [])
    monkeypatch.setattr(runtime_service, "_stop_active_chat_turns_before_shutdown", lambda **kwargs: deadlines.append(kwargs["deadline"]) or [{"kind": "chat_turn", "runId": "r", "status": "timeout", "error": "chat_turn_stop_wait_timeout"}])
    monkeypatch.setattr(runtime_service, "_stop_active_source_collection_runs_before_shutdown", lambda **kwargs: deadlines.append(kwargs["deadline"]) or [])
    monkeypatch.setattr(runtime_service, "_stop_active_evolution_runs_before_shutdown", lambda **kwargs: deadlines.append(kwargs["deadline"]) or [])
    monkeypatch.setattr(runtime_service, "_schedule_local_backend_exit", lambda: calls.append("exit"))
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: calls.append("daemon"))
    response = client.post("/api/runtime/shutdown", json={"source": "electron_user_restart", "reason": "user_restart", "interruptActiveWork": True})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "user_restart_pause_failed"
    assert len(deadlines) == 4 and len(set(deadlines)) == 1
    assert calls == []


def test_runtime_user_restart_rechecks_unsettled_task_owner(monkeypatch):
    calls = []
    for name in ("_stop_additional_work_for_restart", "_stop_active_chat_room_rounds_before_shutdown", "_stop_active_chat_turns_before_shutdown", "_stop_active_source_collection_runs_before_shutdown", "_stop_active_evolution_runs_before_shutdown"):
        monkeypatch.setattr(runtime_service, name, lambda **kwargs: [])
    monkeypatch.setattr(runtime_service, "_restart_guard_active_work_runs", lambda: [{"kind": "formal_review", "runId": "unsettled", "status": "running"}])
    monkeypatch.setattr(runtime_service, "_schedule_local_backend_exit", lambda: calls.append("exit"))
    response = client.post("/api/runtime/shutdown", json={"source": "electron_user_restart", "reason": "user_restart", "interruptActiveWork": True})
    assert response.status_code == 503
    assert response.json()["detail"]["pauseResults"][0]["error"] == "restart_pause_not_settled"
    assert calls == []


def test_runtime_shutdown_does_not_enter_a_wedged_room_stop_channel(monkeypatch):
    """Normal shutdown guards before the stop channel and returns promptly."""

    scene_events: list[tuple[str, str, str, dict]] = []

    def record_scene_event(component, phase, event_code, **kwargs):
        scene_events.append((component, phase, event_code, kwargs))
        return {"accepted": True}

    monkeypatch.setattr(runtime_service, "SHUTDOWN_HARVEST_ITEM_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(runtime_service, "SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS", 0.8)
    monkeypatch.setattr(
        runtime_service,
        "_work_run_summary",
        lambda: {
            "active": {
                "chat_room_round": {
                    "runId": "room-round-zombie",
                    "roomId": "room-zombie",
                    "status": "running",
                }
            },
            "activeItems": {},
        },
    )
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "record_runtime_scene_event", record_scene_event, raising=False)

    light_flags: list[tuple[str, str]] = []
    monkeypatch.setattr(
        chat_room_service,
        "_request_chat_room_round_stop",
        lambda round_id, reason: light_flags.append((round_id, reason)),
    )
    monkeypatch.setattr(runtime_service, "cancel_agent_execution_reservation", lambda run_id: True)
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_self_evolution_for_shutdown",
        lambda reason: [],
    )
    monkeypatch.setattr(runtime_service, "_force_cancel_supervised_evolution_for_shutdown", lambda reason: [])
    monkeypatch.setattr(
        runtime_service,
        "_force_cancel_supervised_worktree_evolution_for_shutdown",
        lambda reason: [],
        raising=False,
    )

    lock_held = threading.Event()
    release_lock = threading.Event()

    def hold_room_lock():
        with chat_room_service._CHAT_ROOM_LOCK:
            lock_held.set()
            assert release_lock.wait(5.0)

    lock_thread = threading.Thread(target=hold_room_lock, name="pytest-room-lock-holder", daemon=True)
    lock_thread.start()
    assert lock_held.wait(2.0)

    started_at = time.monotonic()
    try:
        response = client.post("/api/runtime/shutdown", json={"source": "web_ui", "reason": "web_close_button"})
    finally:
        release_lock.set()
        lock_thread.join(timeout=2.0)

    elapsed_seconds = time.monotonic() - started_at
    assert response.status_code == 409
    assert elapsed_seconds < 2.0
    detail = response.json()["detail"]
    assert detail["code"] == "active_work_stop_blocked"
    assert detail["activeWorkRuns"][0]["runId"] == "room-round-zombie"
    assert detail["forceAvailable"] is True
    assert detail["forceChannelHint"]
    assert light_flags == []
    event_codes = [item[2] for item in scene_events]
    assert "runtime.shutdown.harvest_action" not in event_codes
    blocked_event = next(item for item in scene_events if item[2] == "runtime.shutdown.blocked_active_work")
    assert blocked_event[3]["fields"]["forceAvailable"] is True

def test_runtime_shutdown_falls_back_to_launcher_stop_when_manager_queue_fails(tmp_path, monkeypatch):
    script_path = tmp_path / "vibelution_launcher.ps1"
    script_path.write_text("Write-Host managed\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    calls: list[str] = []

    monkeypatch.setattr(runtime_service, "LAUNCHER_SCRIPT_PATH", script_path)
    monkeypatch.setattr(runtime_service, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(runtime_service.os, "name", "nt", raising=False)
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(runtime_service, "ensure_daemon_running", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(runtime_service, "_spawn_managed_launcher_shutdown", lambda: calls.append("fallback"))

    response = client.post("/api/runtime/shutdown", json={"source": "web_ui", "reason": "web_close_button"})

    assert response.status_code == 202
    assert response.json()["accepted"] is True
    assert response.json()["mode"] == "managed_fallback"
    assert response.json()["chatTurns"] == []
    assert calls == ["fallback"]

def test_runtime_shutdown_falls_back_to_local_exit_when_not_managed(monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(runtime_service, "LAUNCHER_SCRIPT_PATH", Path("missing-launcher.ps1"))
    monkeypatch.setattr(runtime_service, "LAUNCHER_STATE_PATH", Path("missing-state.json"))
    monkeypatch.setattr(runtime_service.os, "name", "nt", raising=False)
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})
    monkeypatch.setattr(runtime_service, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(runtime_service, "_schedule_local_backend_exit", lambda delay_seconds=0.35: calls.append("local"))

    response = client.post("/api/runtime/shutdown", json={"source": "web_ui", "reason": "web_close_button"})

    assert response.status_code == 202
    assert response.json()["accepted"] is True
    assert response.json()["mode"] == "local"
    assert response.json()["chatTurns"] == []
    assert calls == ["local"]


def test_local_backend_exit_schedule_is_defused_under_pytest(monkeypatch):
    """回归守卫：pytest 进程内调度本地后端退出不得硬退。

    修复前该调用会在 0.35s 后静默 os._exit(0) 杀掉 pytest/xdist worker，
    控制器随即死等已死节点、整套测试悬挂到死。
    """
    recorded: list[str] = []
    monkeypatch.setattr(runtime_service, "_record_pytest_hard_exit_skip", lambda kind: recorded.append(kind))

    runtime_service._schedule_local_backend_exit(0.05)
    time.sleep(0.3)

    assert recorded == ["runtime_service.local_backend_exit"]


def test_runtime_scene_detail_endpoint_does_not_rewrite_scene_files(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-read-only")
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    # Request telemetry has its own explicit writer; isolate the query contract.
    monkeypatch.setattr(runtime_scene_api, "should_record_api_runtime_event", lambda _request: False)
    before = {
        path.relative_to(scene_dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in scene_dir.rglob("*") if path.is_file()
    }

    for _ in range(2):
        response = client.get("/api/logs/runtime-scenes/scene-read-only")
        assert response.status_code == 200
        assert response.json()["packageDiagnosis"]["severity"] == "error"

    assert {
        path.relative_to(scene_dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in scene_dir.rglob("*") if path.is_file()
    } == before


def test_runtime_scene_endpoints_list_detail_content_and_delete(tmp_path, monkeypatch):
    _seed_runtime_scene_bundle(tmp_path, scene_id="scene-a")
    _seed_runtime_scene_bundle(tmp_path, scene_id="scene-b")
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(log_service, "PROJECT_ROOT", tmp_path)

    list_response = client.get("/api/logs/runtime-scenes")
    assert list_response.status_code == 200
    scenes = list_response.json()
    assert {item["runtimeSceneId"] for item in scenes} == {"scene-a", "scene-b"}
    scene_a = next(item for item in scenes if item["runtimeSceneId"] == "scene-a")
    local_date, local_time, local_time_key = _runtime_scene_local_index_parts("2026-05-18T12:00:00Z")
    assert scene_a["displayName"] != "scene-a"
    assert scene_a["packageIndex"]["packageId"] == "scene-a"
    assert scene_a["packageIndex"]["displayName"] == scene_a["displayName"]
    assert scene_a["packageIndex"]["startedDate"] == local_date
    assert scene_a["packageIndex"]["startedTime"] == local_time
    assert scene_a["packageIndex"]["durationSeconds"] == 180
    assert scene_a["packageIndex"]["indexKey"] == f"{local_date}_{local_time_key}_workbench-start_manual-stop"
    assert "scene-a" in scene_a["packageIndex"]["searchText"]
    assert local_date in scene_a["packageIndex"]["searchText"]
    assert "workbench-lifecycle" in scene_a["packageIndex"]["tags"]
    assert "工作台启动" in scene_a["displayName"]
    assert "手动停止" in scene_a["displayName"]
    assert scene_a["eventCount"] >= 3
    assert scene_a["rawLogCount"] >= 5
    assert scene_a["eventLogCount"] == 3
    assert scene_a["warningCount"] == 1
    assert scene_a["errorCount"] == 1

    detail_response = client.get("/api/logs/runtime-scenes/scene-a")
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["runtimeSceneId"] == "scene-a"
    assert detail["displayName"] == scene_a["displayName"]
    for key in [
        "schemaVersion",
        "packageId",
        "displayName",
        "indexKey",
        "startedAt",
        "startedDate",
        "startedTime",
        "durationSeconds",
    ]:
        assert detail["packageIndex"][key] == scene_a["packageIndex"][key]
    assert "diagnosis-active-issue" in detail["packageIndex"]["tags"]
    assert detail["status"] == "stopped"
    assert detail["frontend"]["build_status"] == "success"
    assert detail["timeline"][0]["eventCode"] == "frontend.build.started"
    assert any(item["eventCode"] == "backend.health.succeeded" for item in detail["timeline"])
    assert detail["timeline"][-1]["eventCode"] == "supervisor.unexpected_exit"
    assert any(item["path"] == "raw/backend.stdout.log" for item in detail["rawFiles"])
    assert [item["path"] for item in detail["eventLogs"]] == [
        "events/backend.jsonl",
        "events/frontend.jsonl",
        "events/supervisor.jsonl",
    ]
    assert detail["packageSummary"]["schemaVersion"] == 2
    assert detail["packageSummary"]["lifecycleEventCount"] >= 3
    assert detail["packageSummary"]["eventLogCount"] == 3
    assert detail["packageSummary"]["warningCount"] == 1
    assert detail["packageSummary"]["errorCount"] == 1
    assert detail["lifecycle"][0]["eventCode"] == "backend.health.succeeded" or detail["lifecycle"][0]["eventCode"].startswith("frontend.")

    content_response = client.get(
        "/api/logs/runtime-scenes/scene-a/content",
        params={"path": "raw/backend.stdout.log"},
    )
    assert content_response.status_code == 200
    content_payload = content_response.json()
    assert content_payload["rootId"] == "runtime_scenes"
    assert content_payload["relativePath"] == "raw/backend.stdout.log"
    assert "uvicorn started" in content_payload["content"]
    assert content_payload["diagnostics"]["severity"] == "info"
    assert content_payload["diagnostics"]["agentHint"] == "runtime_scenes/scene-a/raw/backend.stdout.log; severity=info"

    event_response = client.get(
        "/api/logs/runtime-scenes/scene-a/content",
        params={"path": "events/backend.jsonl"},
    )
    assert event_response.status_code == 200
    assert event_response.json()["relativePath"] == "events/backend.jsonl"

    delete_response = client.post(
        "/api/logs/runtime-scenes/delete",
        json={"sceneIds": ["scene-a"]},
    )
    assert delete_response.status_code == 200
    delete_payload = delete_response.json()
    assert delete_payload["deletedCount"] == 1
    assert delete_payload["deletedSceneIds"] == ["scene-a"]
    assert not (tmp_path / "logs" / "runtime_scenes" / "20260518T120000Z__scene-a").exists()
    assert (tmp_path / "logs" / "runtime_scenes" / "20260518T120000Z__scene-b").exists()

def test_runtime_scene_endpoints_read_timeline_package_without_legacy_events(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-package-only")
    shutil.rmtree(scene_dir / "events")
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)

    list_response = client.get("/api/logs/runtime-scenes")
    assert list_response.status_code == 200
    [summary] = list_response.json()
    local_date, _, local_time_key = _runtime_scene_local_index_parts("2026-05-18T12:00:00Z")
    assert summary["runtimeSceneId"] == "scene-package-only"
    assert summary["eventCount"] >= 3
    assert summary["packageIndex"]["startedDate"] == local_date
    assert summary["packageIndex"]["indexKey"] == f"{local_date}_{local_time_key}_workbench-start_manual-stop"

    detail_response = client.get("/api/logs/runtime-scenes/scene-package-only")
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["timeline"][0]["eventCode"] == "frontend.build.started"
    assert any(item["eventCode"] == "backend.health.succeeded" for item in detail["timeline"])
    assert detail["packageSummary"]["eventCount"] >= 3
    assert detail["packageSummary"]["lifecycleEventCount"] >= 3
    assert detail["packageSummary"]["eventLogCount"] == 0
    assert detail["eventLogs"] == []
    assert "scene-package-only" in detail["packageIndex"]["searchText"]

def test_runtime_scene_event_keeps_safe_token_usage_counters(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-token-counters", status="running")
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-token-counters",
                "runtimeSceneDir": str(scene_dir),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    result = runtime_scene_service.record_runtime_scene_event(
        "llm",
        "stream",
        "llm.stream.succeeded",
        fields={
            "inputTokens": 100,
            "outputTokens": 20,
            "cachedInputTokens": 64,
            "accessToken": "secret-token",
        },
    )

    assert result["accepted"] is True
    llm_events = (scene_dir / "events" / "llm.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(llm_events[-1])
    assert event["fields"]["inputTokens"] == 100
    assert event["fields"]["outputTokens"] == 20
    assert event["fields"]["cachedInputTokens"] == 64
    assert event["fields"]["accessToken"] == runtime_scene_service.REDACTED_FIELD_VALUE

def test_runtime_scene_child_log_preserves_agent_llm_binding_shape(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-agent-binding", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-agent-binding",
                "runtimeSceneDir": str(scene_dir),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    result = runtime_scene_service.record_runtime_scene_event(
        "supervision",
        "progress",
        "supervised.role_finish",
        child_log_path="agent/supervised_runs/web-supervised-binding.jsonl",
        child_log_payload={
            "agentBinding": {
                "agentId": "agent-a",
                "llmBindings": {
                    "dialogue": {
                        "modelId": "model-a",
                    },
                },
            },
        },
    )

    assert result["accepted"] is True
    child_log = scene_dir / "agent" / "supervised_runs" / "web-supervised-binding.jsonl"
    child_event = json.loads(child_log.read_text(encoding="utf-8").splitlines()[-1])
    assert child_event["agentBinding"]["llmBindings"]["dialogue"]["modelId"] == "model-a"

def test_agent_runtime_evidence_api_returns_matching_runtime_scene_events(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-agent-evidence")
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    from core.web.services import agent_directory_service

    agent = agent_directory_service.create_agent_instance(
        display_name="证据 Agent",
        direct_session_id="session-evidence",
    )
    evidence_event = {
        "runtime_scene_id": "scene-agent-evidence",
        "ts": "2026-05-18T12:00:07Z",
        "seq": 1,
        "component": "agent_directory",
        "phase": "message",
        "event_code": "agent.message.consumed",
        "level": "info",
        "outcome": "succeeded",
        "message": "Agent message consumed.",
        "fields": {
            "agentId": agent["agentId"],
            "sessionId": "session-evidence",
            "runId": "run-evidence",
        },
        "raw_refs": [{"path": "events/agent_directory.jsonl", "tail_lines": 80}],
    }
    with (scene_dir / "timeline.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(evidence_event, ensure_ascii=False) + "\n")

    response = client.get(
        f"/api/agents/{agent['agentId']}/runtime-evidence",
        params={"sessionId": "session-evidence", "runId": "run-evidence"},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["agentId"] == agent["agentId"]
    assert payload["matches"][0]["runtimeSceneId"] == "scene-agent-evidence"
    assert payload["matches"][0]["eventCode"] == "agent.message.consumed"
    assert payload["matches"][0]["rawRefs"] == [{"path": "events/agent_directory.jsonl", "tail_lines": 80}]
    assert payload["matches"][0]["matchedFields"] == {
        "agentId": agent["agentId"],
        "sessionId": "session-evidence",
        "runId": "run-evidence",
    }

def test_runtime_scene_package_records_conversation_as_child_log(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-chat", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-chat",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    sensitive_content = "帮我分析这个周期日志"
    payload = runtime_scene_service.record_runtime_scene_conversation_event(
        "session-demo",
        "user",
        sensitive_content,
        message={
            "id": "message-demo",
            "role": "user",
            "content": sensitive_content,
            "thought": "不应进入诊断包的思考内容",
            "metadata": {
                "turnId": "turn-demo",
                "turn_id": "turn-shadowed",
                "clientSubmissionId": "submission-demo",
                "client_submission_id": "submission-shadowed",
                "submissionId": "submission-alias-shadowed",
                "submission_id": "submission-alias-snake-shadowed",
                "invocationId": "invocation-demo",
                "invocation_id": "invocation-shadowed",
            },
        },
        event="user_message",
        status="running",
        tool_calls=[
            {
                "id": "tool-demo",
                "callId": "call-demo",
                "invocationId": "tool-invocation-demo",
                "invocation_id": "tool-invocation-shadowed",
                "name": "inspect_logs",
                "status": "done",
                "summary": "read package",
                "arguments": {"path": "secret-package"},
                "result": "secret-result",
                "prompt": "secret-prompt",
                "content": "secret-content",
            }
        ],
    )

    assert payload["accepted"] is True
    conversation_log = scene_dir / "sessions" / "session-demo" / "transcript.jsonl"
    assert conversation_log.exists()
    conversation_text = conversation_log.read_text(encoding="utf-8")
    assert sensitive_content not in conversation_text
    assert "不应进入诊断包的思考内容" not in conversation_text
    conversation_event = json.loads(conversation_text)
    assert conversation_event["content"] == ""
    assert conversation_event["content_length"] == len(sensitive_content)
    assert conversation_event["content_redacted"] is True
    assert conversation_event["session_id"] == "session-demo"
    assert conversation_event["turn_id"] == "turn-demo"
    assert conversation_event["client_submission_id"] == "submission-demo"
    assert conversation_event["invocation_id"] == "invocation-demo"
    assert conversation_event["message"] == {
        "id": "message-demo",
        "role": "user",
        "metadata": {
            "turnId": "turn-demo",
            "clientSubmissionId": "submission-demo",
            "invocationId": "invocation-demo",
        },
    }
    assert conversation_event["tool_calls"] == [
        {
            "id": "tool-demo",
            "callId": "call-demo",
            "invocationId": "tool-invocation-demo",
            "name": "inspect_logs",
            "status": "done",
            "summary": "read package",
        }
    ]
    assert (scene_dir / "agent" / "turns.jsonl").exists()
    assert (scene_dir / "agent" / "tool_calls.jsonl").exists()
    timeline_text = (scene_dir / "timeline.jsonl").read_text(encoding="utf-8")
    assert "conversation.user_message" in timeline_text
    assert sensitive_content not in timeline_text
    assert "contentPreview" not in timeline_text
    timeline_event = json.loads(timeline_text.splitlines()[-1])
    assert timeline_event["fields"]["sessionId"] == "session-demo"
    assert timeline_event["fields"]["turnId"] == "turn-demo"
    assert timeline_event["fields"]["clientSubmissionId"] == "submission-demo"
    assert timeline_event["fields"]["invocationId"] == "invocation-demo"
    turn_text = (scene_dir / "agent" / "turns.jsonl").read_text(encoding="utf-8")
    assert sensitive_content not in turn_text
    turn_event = json.loads(turn_text)
    assert turn_event["session_id"] == "session-demo"
    assert turn_event["turn_id"] == "turn-demo"
    assert turn_event["client_submission_id"] == "submission-demo"
    assert turn_event["invocation_id"] == "invocation-demo"
    tool_call_text = (scene_dir / "agent" / "tool_calls.jsonl").read_text(encoding="utf-8")
    tool_call_event = json.loads(tool_call_text)
    assert tool_call_event["session_id"] == "session-demo"
    assert tool_call_event["turn_id"] == "turn-demo"
    assert tool_call_event["client_submission_id"] == "submission-demo"
    assert tool_call_event["invocation_id"] == "tool-invocation-demo"
    assert tool_call_event["id"] == "tool-demo"
    assert tool_call_event["callId"] == "call-demo"
    assert tool_call_event["summary"] == "read package"
    for forbidden_key in ("arguments", "result", "prompt", "content"):
        assert forbidden_key not in tool_call_event
        assert forbidden_key not in conversation_event["tool_calls"][0]
    for forbidden_text in ("secret-package", "secret-result", "secret-prompt", "secret-content"):
        assert forbidden_text not in conversation_text
        assert forbidden_text not in tool_call_text

    detail_response = client.get("/api/logs/runtime-scenes/scene-chat")
    assert detail_response.status_code == 200
    detail = detail_response.json()
    local_date, _, local_time_key = _runtime_scene_local_index_parts("2026-05-18T12:00:00Z")
    assert detail["packageIndex"]["indexKey"] == f"{local_date}_{local_time_key}_workbench-start_running"
    assert detail["packageIndex"]["durationSeconds"] is None
    assert detail["packageSummary"]["conversationLogCount"] == 1
    assert detail["packageSummary"]["agentLogCount"] == 2
    assert detail["timeline"][-1]["eventCode"] == "conversation.user_message"
    assert detail["timeline"][-1]["rawRefs"] == [{"path": "sessions/session-demo/transcript.jsonl", "tail_lines": 80}]
    assert detail["conversationLogs"][0]["path"] == "sessions/session-demo/transcript.jsonl"


def test_runtime_scene_conversation_keeps_no_runtime_scene_behavior(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", tmp_path / "missing-launcher-state.json")

    payload = runtime_scene_service.record_runtime_scene_conversation_event(
        "session-no-scene",
        "user",
        "content must not be persisted",
        message={"metadata": {"turnId": "turn-no-scene"}},
        tool_calls=[{"name": "inspect_logs", "arguments": {"secret": True}}],
    )

    assert payload == {"accepted": False, "reason": "no_runtime_scene"}
    assert not (tmp_path / "logs" / "runtime_scenes").exists()

def test_runtime_scene_event_helper_records_structured_lifecycle_event(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-event", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-event",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = runtime_scene_service.record_runtime_scene_event(
        "work_run",
        "state",
        "work_run.snapshot.persisted",
        message="Snapshot persisted",
        outcome="succeeded",
        fields={
            "runId": "run-1",
            "status": "running",
            "apiKey": "secret-value",
            "longText": "x" * 1400,
        },
        raw_refs=[{"path": "raw/work.log", "tail_lines": 20}],
        lifecycle=True,
    )

    assert response["accepted"] is True
    event_rows = [
        json.loads(line)
        for line in (scene_dir / "events" / "work_run.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    event = event_rows[-1]
    assert event["component"] == "work_run"
    assert event["phase"] == "state"
    assert event["event_code"] == "work_run.snapshot.persisted"
    assert event["fields"]["runId"] == "run-1"
    assert event["fields"]["apiKey"] == "[redacted]"
    assert event["fields"]["longText"].endswith("...")
    assert len(event["fields"]["longText"]) == runtime_scene_service.MAX_TELEMETRY_FIELD_TEXT_CHARS
    assert event["raw_refs"] == [{"path": "raw/work.log", "tail_lines": 20}]

    lifecycle_text = (scene_dir / "lifecycle.jsonl").read_text(encoding="utf-8")
    assert "work_run.snapshot.persisted" in lifecycle_text

    manifest = json.loads((scene_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["package"]["timeline_path"] == "timeline.jsonl"
    assert manifest["package"]["lifecycle_path"] == "lifecycle.jsonl"

def test_launcher_runtime_scene_event_records_electron_supervisor_event(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-electron", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-electron",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = client.post(
        "/api/launcher/runtime-scene/events",
        json={
            "eventCode": "electron.desktop_action.claimed",
            "message": "Desktop action claimed.",
            "fields": {
                "actionId": "desktop-action-1",
                "desktopSessionId": "desktop-session-1",
                "controlToken": "secret-token",
            },
        },
    )

    assert response.status_code == 202
    assert response.json()["accepted"] is True
    timeline = (scene_dir / "timeline.jsonl").read_text(encoding="utf-8")
    assert "electron.desktop_action.claimed" in timeline
    event_rows = [
        json.loads(line)
        for line in (scene_dir / "events" / "electron_launcher.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert event_rows[-1]["component"] == "electron_launcher"
    assert event_rows[-1]["phase"] == "desktop_supervisor"
    assert event_rows[-1]["fields"]["controlToken"] == runtime_scene_service.REDACTED_FIELD_VALUE

def test_launcher_desktop_session_routes_write_revisioned_window_projection(monkeypatch):
    calls = []
    monkeypatch.setattr(
        standalone_launcher_service,
        "register_desktop_session",
        lambda payload: calls.append(("register", payload))
        or {"desktopSessionId": payload["desktopSessionId"], "revision": 1, "status": "active"},
    )
    monkeypatch.setattr(
        standalone_launcher_service,
        "update_desktop_session_window",
        lambda desktop_session_id, role, payload: calls.append(("window", desktop_session_id, role, payload))
        or {"desktopSessionId": desktop_session_id, "revision": 2, "status": "active"},
    )
    monkeypatch.setattr(
        standalone_launcher_service,
        "heartbeat_desktop_session",
        lambda desktop_session_id, payload: calls.append(("heartbeat", desktop_session_id, payload))
        or {"desktopSessionId": desktop_session_id, "revision": 3, "status": "active"},
    )
    monkeypatch.setattr(
        standalone_launcher_service,
        "close_desktop_session",
        lambda desktop_session_id, payload: calls.append(("close", desktop_session_id, payload))
        or {"desktopSessionId": desktop_session_id, "revision": 4, "status": "closed"},
    )

    registered = client.post(
        "/api/launcher/desktop-sessions",
        json={"desktopSessionId": "desktop-session-1", "provider": "electron", "capabilities": ["desktop_actions.claim"]},
    )
    window = client.put(
        "/api/launcher/desktop-sessions/desktop-session-1/windows/launcher",
        json={"revision": 1, "provider": "electron", "open": True, "focused": True, "windowId": 7, "rendererProcessId": 7070, "url": "http://127.0.0.1:8765/launcher"},
    )
    heartbeat = client.post("/api/launcher/desktop-sessions/desktop-session-1/heartbeat", json={"revision": 2})
    closed = client.request("DELETE", "/api/launcher/desktop-sessions/desktop-session-1", json={"revision": 3})

    assert registered.status_code == 201
    assert window.status_code == 200
    assert heartbeat.status_code == 200
    assert closed.status_code == 200
    assert calls[0][0] == "register"
    assert calls[1][0:3] == ("window", "desktop-session-1", "launcher")
    assert calls[2:] == [
        ("heartbeat", "desktop-session-1", {"revision": 2}),
        ("close", "desktop-session-1", {"revision": 3}),
    ]


def test_web_launcher_workbench_close_transaction_routes_delegate_to_launcher_service(monkeypatch):
    calls = []
    transaction = {
        "closeId": "workbench-close-web-1",
        "phase": "backend_closing",
        "desktopSessionId": "desktop-session-web-1",
        "expectedDesktopSessionRevision": 6,
    }
    monkeypatch.setattr(
        standalone_launcher_service,
        "submit_workbench_close_transaction",
        lambda payload: calls.append(("submit", payload)) or transaction,
    )
    monkeypatch.setattr(
        standalone_launcher_service,
        "get_workbench_close_transaction",
        lambda close_id: calls.append(("get", close_id)) or transaction,
    )
    monkeypatch.setattr(
        standalone_launcher_service,
        "ack_workbench_close_transaction_window_closed",
        lambda close_id, payload: calls.append(("ack", close_id, payload))
        or {**transaction, "phase": "succeeded"},
    )

    submitted = client.post(
        "/api/launcher/workbench-close-transactions",
        json={
            "desktopSessionId": "desktop-session-web-1",
            "idempotencyKey": "desktop-session-web-1:close:1",
            "mode": "normal",
        },
    )
    fetched = client.get("/api/launcher/workbench-close-transactions/workbench-close-web-1")
    acknowledged = client.post(
        "/api/launcher/workbench-close-transactions/workbench-close-web-1/window-closed",
        json={"desktopSessionId": "desktop-session-web-1", "desktopSessionRevision": 6},
    )

    assert submitted.status_code == 202
    assert fetched.status_code == 200
    assert acknowledged.status_code == 202
    assert calls == [
        (
            "submit",
            {
                "desktopSessionId": "desktop-session-web-1",
                "idempotencyKey": "desktop-session-web-1:close:1",
                "mode": "normal",
                "reason": "",
                "confirmationCloseId": "",
            },
        ),
        ("get", "workbench-close-web-1"),
        (
            "ack",
            "workbench-close-web-1",
            {"desktopSessionId": "desktop-session-web-1", "desktopSessionRevision": 6},
        ),
    ]


def test_launcher_desktop_session_window_revision_conflict_is_structured(monkeypatch):
    from core.launcher.desktop_session_store import DesktopSessionRevisionConflict

    monkeypatch.setattr(
        standalone_launcher_service,
        "update_desktop_session_window",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(DesktopSessionRevisionConflict(3, 4)),
    )

    conflict = client.put(
        "/api/launcher/desktop-sessions/desktop-session-1/windows/workbench",
        json={"revision": 3, "provider": "electron", "open": True},
    )

    assert conflict.status_code == 409
    assert conflict.json()["detail"] == {
        "code": "desktop_session_revision_conflict",
        "message": "desktop session revision conflict: expected 3, actual 4",
        "expectedDesktopSessionRevision": 3,
        "actualDesktopSessionRevision": 4,
    }


def test_runtime_scene_event_helper_keeps_noisy_observations_out_of_timeline(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-event-noise", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-event-noise",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    runtime_scene_service.record_runtime_scene_event(
        "conversation",
        "session_list",
        "session.list.loaded",
        message="Session list loaded through read-only lightweight indexes.",
        fields={"sessionCount": 3, "readOnly": True},
    )
    runtime_scene_service.record_runtime_scene_event(
        "image2",
        "generate",
        "image2.generate.failed",
        message="image2.generate.failed",
        level="error",
        outcome="failed",
        fields={"errorType": "RuntimeError"},
    )

    conversation_events = [
        json.loads(line)
        for line in (scene_dir / "events" / "conversation.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert conversation_events[-1]["event_code"] == "session.list.loaded"

    timeline_events = [
        json.loads(line)
        for line in (scene_dir / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert "session.list.loaded" not in {event["event_code"] for event in timeline_events}
    assert "image2.generate.failed" in {event["event_code"] for event in timeline_events}

def test_session_list_loaded_event_marks_stale_matching_signature(monkeypatch):
    events = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: events.append((args, kwargs)),
    )

    session_service._record_session_list_loaded_event(
        session_count=3,
        conversation_count=4,
        agent_count=2,
        elapsed_ms=5,
        cache_hit=True,
        cache_age_ms=5000,
        cache_ttl_ms=4000,
        waited_for_inflight=False,
        chat_state_wait_ms=7,
        chat_state_read_ms=11,
        conversation_normalize_ms=13,
        summary_projection_ms=17,
        ledger_tail_ms=19,
        agent_inbox_ms=23,
        agent_directory_ms=29,
    )

    fields = events[-1][1]["fields"]
    assert fields["cacheExpired"] is True
    assert fields["servedStaleMatchingSignature"] is True
    assert fields["phaseTimingsRecorded"] is True
    assert fields["chatStateWaitMs"] == 7
    assert fields["chatStateReadMs"] == 11
    assert fields["conversationNormalizeMs"] == 13
    assert fields["summaryProjectionMs"] == 17
    assert fields["ledgerTailMs"] == 19
    assert fields["agentInboxMs"] == 23
    assert fields["agentDirectoryMs"] == 29

def test_runtime_scene_reconciliation_closes_running_package(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-reconciled", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-reconciled",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = runtime_scene_service.record_runtime_scene_event(
        "runtime_manager",
        "runtime",
        "runtime.snapshot.reconciled",
        message="Runtime manager runtime event: runtime.snapshot.reconciled",
        outcome="observed",
        occurred_at="2026-05-18T12:05:00Z",
        fields={
            "managerRunning": False,
            "managerPid": 0,
            "desiredState": "closed",
            "observedState": "closed",
            "backendPid": 0,
            "browserWindowPid": 0,
            "lifecycleConsistency": "consistent",
        },
        lifecycle=True,
    )

    assert response["accepted"] is True
    manifest = json.loads((scene_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "stopped"
    assert manifest["result"] == "state_reconciled"
    assert manifest["ended_at"] == "2026-05-18T12:05:00+00:00"
    assert manifest["backend"]["pid"] == 0
    assert manifest["backend"]["health_status"] == "stopped"
    assert manifest["browser"]["window_pid"] == 0
    assert manifest["browser"]["status"] == "stopped"
    assert manifest["runtime_manager"]["observed_state"] == "closed"

    package_index = json.loads((scene_dir / "package_index.json").read_text(encoding="utf-8"))
    assert package_index["ended_at"] == "2026-05-18T12:05:00+00:00"
    assert package_index["duration_seconds"] == 300
    assert package_index["index_key"].endswith("_workbench-start_state-reconciled")
    assert "state-reconciled" in package_index["tags"]

    summary = json.loads((scene_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "stopped"
    assert summary["result"] == "state_reconciled"
    assert summary["display_name"].endswith("状态校准")

def test_runtime_scene_detail_projects_historical_reconciliation_without_writing(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-history", status="running")
    with (scene_dir / "timeline.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "runtime_scene_id": "scene-history",
                    "ts": "2026-05-18T12:05:00Z",
                    "seq": 1,
                    "component": "runtime_manager",
                    "phase": "runtime",
                    "event_code": "runtime.snapshot.reconciled",
                    "level": "info",
                    "outcome": "observed",
                    "message": "Runtime manager runtime event: runtime.snapshot.reconciled",
                    "fields": {
                        "managerRunning": False,
                        "managerPid": 0,
                        "desiredState": "closed",
                        "observedState": "closed",
                        "backendPid": 0,
                        "browserWindowPid": 0,
                        "lifecycleConsistency": "consistent",
                    },
                    "raw_refs": [],
                    "lifecycle": True,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    manifest_before = json.loads((scene_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest_before["status"] == "running"
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    files_before = {
        path.relative_to(scene_dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in scene_dir.rglob("*") if path.is_file()
    }

    detail = runtime_scene_service.get_runtime_scene_detail("scene-history")

    assert detail["status"] == "stopped"
    assert detail["result"] == "state_reconciled"
    assert detail["packageIndex"]["indexKey"].endswith("_workbench-start_state-reconciled")
    assert detail["manifest"]["ended_at"] == "2026-05-18T12:05:00+00:00"
    manifest_after = json.loads((scene_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest_after == manifest_before
    assert {
        path.relative_to(scene_dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in scene_dir.rglob("*") if path.is_file()
    } == files_before

def test_runtime_scene_list_does_not_repair_or_rewrite_sidecars(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-history-list", status="running")
    with (scene_dir / "timeline.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "runtime_scene_id": "scene-history-list",
                    "ts": "2026-05-18T12:05:00Z",
                    "seq": 1,
                    "component": "runtime_manager",
                    "phase": "runtime",
                    "event_code": "runtime.snapshot.reconciled",
                    "level": "info",
                    "outcome": "observed",
                    "message": "Runtime manager runtime event: runtime.snapshot.reconciled",
                    "fields": {
                        "managerRunning": False,
                        "managerPid": 0,
                        "desiredState": "closed",
                        "observedState": "closed",
                        "backendPid": 0,
                        "browserWindowPid": 0,
                        "lifecycleConsistency": "consistent",
                    },
                    "raw_refs": [],
                    "lifecycle": True,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    manifest_path = scene_dir / "manifest.json"
    package_index_path = scene_dir / "package_index.json"
    package_index = json.loads(package_index_path.read_text(encoding="utf-8"))
    package_index["search_text"] = "stale package index search text"
    package_index_path.write_text(json.dumps(package_index, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["package"]["search_text"] = "stale manifest package search text"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest_before = manifest_path.read_text(encoding="utf-8")
    package_index_before = package_index_path.read_text(encoding="utf-8")
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)

    [summary] = runtime_scene_service.list_runtime_scenes()

    assert summary["runtimeSceneId"] == "scene-history-list"
    assert summary["status"] in {"running", "stopped"}
    assert manifest_path.read_text(encoding="utf-8") == manifest_before
    assert package_index_path.read_text(encoding="utf-8") == package_index_before

def test_runtime_scene_lifecycle_fallback_indexes_operational_phases(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-lifecycle-fallback", status="running")
    timeline_path = scene_dir / "timeline.jsonl"
    timeline_path.write_text(
        "\n".join(
            json.dumps(
                {
                    "runtime_scene_id": "scene-lifecycle-fallback",
                    "ts": f"2026-05-18T12:00:{index:02d}Z",
                    "seq": index,
                    "component": component,
                    "phase": phase,
                    "event_code": event_code,
                    "level": "info",
                    "outcome": "observed",
                    "message": event_code,
                    "fields": {},
                },
                ensure_ascii=False,
            )
            for index, (component, phase, event_code) in enumerate(
                [
                    ("frontend", "dependencies", "frontend.dependencies.current"),
                    ("launcher", "python_dependencies", "backend.dependencies.current"),
                    ("browser", "window", "browser.window.opened"),
                    ("backend", "api", "backend.api.request"),
                    ("browser_page", "lifecycle", "browser.visibility.changed"),
                    ("browser_page", "navigation", "browser.route.changed"),
                    ("browser_page", "focus", "browser.focus.changed"),
                ],
                start=1,
            )
        )
        + "\n",
        encoding="utf-8",
    )
    lifecycle_path = scene_dir / "lifecycle.jsonl"
    lifecycle_path.unlink()
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)

    detail = runtime_scene_service.get_runtime_scene_detail("scene-lifecycle-fallback")

    lifecycle_codes = [event["eventCode"] for event in detail["lifecycle"]]
    assert "frontend.dependencies.current" in lifecycle_codes
    assert "backend.dependencies.current" in lifecycle_codes
    assert "browser.window.opened" in lifecycle_codes
    assert "backend.api.request" in lifecycle_codes
    assert "browser.visibility.changed" in lifecycle_codes
    assert "browser.route.changed" in lifecycle_codes
    assert "browser.focus.changed" not in lifecycle_codes

def test_runtime_scene_event_helper_uses_launcher_pointer_for_stopped_scene(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-event-stopped", status="stopped")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-event-stopped",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = runtime_scene_service.record_runtime_scene_event(
        "work_run",
        "state",
        "work_run.snapshot.persisted",
    )

    assert response["accepted"] is True
    assert response["runtimeSceneId"] == "scene-event-stopped"
    assert (scene_dir / "events" / "work_run.jsonl").exists()

def test_runtime_scene_event_helper_rejects_foreign_project_scene(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-event-foreign", status="running")
    manifest_path = scene_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["project_root"] = str(tmp_path / "other-repo")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-event-foreign",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = runtime_scene_service.record_runtime_scene_event(
        "work_run",
        "state",
        "work_run.snapshot.persisted",
    )

    assert response == {"accepted": False, "reason": "no_runtime_scene"}
    assert not (scene_dir / "events" / "work_run.jsonl").exists()

def test_runtime_scene_event_helper_ignores_absolute_child_log_path(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-event-absolute-child", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-event-absolute-child",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = runtime_scene_service.record_runtime_scene_event(
        "work_run",
        "state",
        "work_run.snapshot.persisted",
        child_log_path=str(tmp_path / "outside.jsonl"),
        child_log_payload={"status": "running"},
    )

    assert response["accepted"] is True
    assert response["path"] == ""
    assert not (tmp_path / "outside.jsonl").exists()
    event_rows = [
        json.loads(line)
        for line in (scene_dir / "events" / "work_run.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert event_rows[-1]["raw_refs"] == []

def test_runtime_scene_event_helper_ignores_traversal_child_log_path(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-event-traversal-child", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-event-traversal-child",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = runtime_scene_service.record_runtime_scene_event(
        "work_run",
        "state",
        "work_run.snapshot.persisted",
        child_log_path="agent/../outside.jsonl",
        child_log_payload={"status": "running"},
    )

    assert response["accepted"] is True
    assert response["path"] == ""
    assert not (scene_dir / "outside.jsonl").exists()
    event_rows = [
        json.loads(line)
        for line in (scene_dir / "events" / "work_run.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert event_rows[-1]["raw_refs"] == []

def test_runtime_scene_event_helper_returns_false_without_active_scene(tmp_path, monkeypatch):
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = runtime_scene_service.record_runtime_scene_event(
        "work_run",
        "state",
        "work_run.snapshot.persisted",
    )

    assert response == {"accepted": False, "reason": "no_runtime_scene"}
    assert not (tmp_path / "logs" / "runtime_scenes").exists()

def test_pytest_runtime_scene_recording_defaults_to_isolated_launcher_state(tmp_path):
    response = runtime_scene_service.record_runtime_scene_event(
        "work_run",
        "state",
        "work_run.snapshot.persisted",
    )

    assert response == {"accepted": False, "reason": "no_runtime_scene"}
    assert runtime_scene_service.PROJECT_ROOT == tmp_path
    assert runtime_scene_service.LAUNCHER_STATE_PATH == tmp_path / ".runtime" / "launcher" / "state.json"
    assert not (tmp_path / "logs" / "runtime_scenes").exists()

def test_work_run_store_records_snapshot_into_active_runtime_scene(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-work-run", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-work-run",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    store = WorkRunStore(root=tmp_path / ".runtime" / "runtime-manager" / "work_runs")
    store.persist_snapshot(
        "supervised",
        {
            "runId": "run-1",
            "status": "failed",
            "currentPhase": "failed",
            "runtimeStatus": "failed",
            "updatedAt": "2026-05-18T12:01:00Z",
            "error": "boom",
        },
        active_run_id="run-1",
    )

    rows = [
        json.loads(line)
        for line in (scene_dir / "events" / "work_run.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    event = rows[-1]
    assert event["event_code"] == "work_run.snapshot.persisted"
    assert event["level"] == "info"
    assert event["outcome"] == "succeeded"
    assert event["fields"]["runKind"] == "supervised"
    assert event["fields"]["runId"] == "run-1"
    assert event["fields"]["status"] == "failed"
    assert event["fields"]["error"] == "boom"
    assert "work_run.snapshot.persisted" in (scene_dir / "lifecycle.jsonl").read_text(encoding="utf-8")

def test_work_run_store_records_chat_completed_and_stopped_snapshots_in_lifecycle(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-work-run-chat-terminal", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-work-run-chat-terminal",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    store = WorkRunStore(root=tmp_path / ".runtime" / "runtime-manager" / "work_runs")
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": "turn-completed",
            "status": "completed",
            "currentPhase": "completed",
            "updatedAt": "2026-05-18T12:02:00Z",
            "finishedAt": "2026-05-18T12:02:00Z",
        },
        active_run_id="",
    )
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": "turn-stopped",
            "status": "stopped",
            "currentPhase": "stopped",
            "updatedAt": "2026-05-18T12:03:00Z",
            "finishedAt": "2026-05-18T12:03:00Z",
        },
        active_run_id="",
    )

    lifecycle_events = [
        json.loads(line)
        for line in (scene_dir / "lifecycle.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    statuses = [
        event["fields"]["status"]
        for event in lifecycle_events
        if event.get("event_code") == "work_run.snapshot.persisted"
    ]
    assert statuses[-2:] == ["completed", "stopped"]

def test_work_run_store_clears_finished_needs_continue_active_index(tmp_path):
    store = WorkRunStore(root=tmp_path / ".runtime" / "runtime-manager" / "work_runs")

    store.persist_snapshot(
        "chat_turn",
        {
            "runId": "turn-needs-continue",
            "runKind": "chat_turn",
            "status": "needs_continue",
            "currentPhase": "needs_continue",
            "updatedAt": "2026-06-05T11:30:33Z",
            "finishedAt": "2026-06-05T11:30:33Z",
        },
        active_run_id="turn-needs-continue",
    )

    assert store.load_active_snapshot("chat_turn") is None
    assert store.load_latest_snapshot("chat_turn")["runId"] == "turn-needs-continue"
    assert store.load_run_index("chat_turn")["activeRunId"] == ""

def test_work_run_store_keeps_duplicate_snapshot_out_of_lifecycle(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-work-run-dedupe", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-work-run-dedupe",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    store = WorkRunStore(root=tmp_path / ".runtime" / "runtime-manager" / "work_runs")
    base_snapshot = {
        "runId": "run-dedupe",
        "status": "running",
        "currentPhase": "running",
        "runtimeStatus": "running",
        "updatedAt": "2026-05-18T12:01:00Z",
    }
    store.persist_snapshot("supervised", base_snapshot, active_run_id="run-dedupe")
    store.persist_snapshot(
        "supervised",
        {**base_snapshot, "updatedAt": "2026-05-18T12:01:01Z"},
        active_run_id="run-dedupe",
    )
    store.persist_snapshot(
        "supervised",
        {
            **base_snapshot,
            "status": "done",
            "currentPhase": "completed",
            "runtimeStatus": "idle",
            "updatedAt": "2026-05-18T12:02:00Z",
            "finishedAt": "2026-05-18T12:02:00Z",
        },
        active_run_id="",
    )

    work_events = [
        json.loads(line)
        for line in (scene_dir / "events" / "work_run.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [event["fields"]["status"] for event in work_events[-3:]] == ["running", "running", "done"]

    lifecycle_events = [
        json.loads(line)
        for line in (scene_dir / "lifecycle.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    work_lifecycle = [
        event for event in lifecycle_events
        if event.get("event_code") == "work_run.snapshot.persisted"
    ]
    assert [event["fields"]["status"] for event in work_lifecycle] == ["running", "done"]

def test_supervised_progress_records_child_log_into_runtime_scene(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-supervised", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-supervised",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    supervised_control_service._record_supervised_progress_scene_event(
        "web-supervised-demo",
        {
            "timestamp": "2026-05-18T12:01:00Z",
            "event": "role_finish",
            "title": "Case 完成",
            "summary": "case-1 candidate status=success reason=improved",
            "status": "success",
            "caseId": "case-1",
            "caseIndex": 1,
            "caseTotal": 2,
            "role": "candidate",
            "scenario": "compare prompt",
            "mode": "supervised",
            "bundleName": "demo-bundle",
            "sessionId": "session-1",
            "decision": "",
            "reason": "improved",
            "errorType": "",
            "elapsedSeconds": 1.5,
            "resultStatus": "success",
        },
    )

    child_log = scene_dir / "runs" / "supervised" / "web-supervised-demo" / "timeline.jsonl"
    assert child_log.exists()
    child_event = json.loads(child_log.read_text(encoding="utf-8").splitlines()[-1])
    assert child_event["event"] == "role_finish"
    assert child_event["caseId"] == "case-1"
    assert child_event["role"] == "candidate"
    assert "prompt" not in child_event

    event_rows = [
        json.loads(line)
        for line in (scene_dir / "events" / "supervised_run.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    event = event_rows[-1]
    assert event["event_code"] == "supervised_run.progress.role_finish"
    assert event["raw_refs"] == [{"path": "runs/supervised/web-supervised-demo/timeline.jsonl", "tail_lines": 80}]
    assert "supervised_run.progress.role_finish" in (scene_dir / "timeline.jsonl").read_text(encoding="utf-8")
    assert "supervised_run.progress.role_finish" not in (scene_dir / "lifecycle.jsonl").read_text(encoding="utf-8")

def test_supervised_failed_case_progress_is_evidence_not_lifecycle_error(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-supervised-failed-case", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-supervised-failed-case",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    supervised_control_service._record_supervised_progress_scene_event(
        "web-supervised-demo",
        {
            "timestamp": "2026-06-01T12:17:19",
            "event": "role_finish",
            "title": "Case 完成",
            "summary": "case-1 candidate status=failed reason=事务探针未关账",
            "status": "failed",
            "caseId": "case-1",
            "caseIndex": 1,
            "caseTotal": 1,
            "role": "candidate",
            "scenario": "transaction",
            "mode": "multi_step_react",
            "bundleName": "terminal_bench_core_v1",
            "sessionId": "session-1",
            "reason": "事务探针未关账",
            "elapsedSeconds": 150.0,
            "resultStatus": "failed",
        },
    )

    event_rows = [
        json.loads(line)
        for line in (scene_dir / "events" / "supervised_run.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    event = event_rows[-1]
    assert event["event_code"] == "supervised_run.progress.role_finish"
    assert event["level"] == "info"
    assert event["outcome"] == "failed"
    assert "supervised_run.progress.role_finish" in (scene_dir / "timeline.jsonl").read_text(encoding="utf-8")
    assert "supervised_run.progress.role_finish" not in (scene_dir / "lifecycle.jsonl").read_text(encoding="utf-8")

def test_self_evolution_state_records_child_log_into_runtime_scene(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-self", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-self",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    self_evolution_control_service._record_self_state_change_scene_event(
        "web-self-demo",
        {
            "runId": "web-self-demo",
            "status": "done",
            "phase": "completed",
            "runtimeStatus": "idle",
            "toolCallCount": 3,
            "lastToolName": "read_file",
            "summary": "finished current bounded pass",
            "updatedAt": "2026-05-18T12:02:00Z",
            "finishedAt": "2026-05-18T12:02:00Z",
            "rollback": {
                "status": "available",
                "manifestPath": "workspace/web_self_evolution/web-self-demo/rollback_manifest.json",
            },
        },
        {"status": "done", "phase": "completed"},
        clear_active=True,
    )

    child_log = scene_dir / "runs" / "self_evolution" / "web-self-demo" / "timeline.jsonl"
    assert child_log.exists()
    child_event = json.loads(child_log.read_text(encoding="utf-8").splitlines()[-1])
    assert child_event["status"] == "done"
    assert child_event["toolCallCount"] == 3
    assert child_event["lastToolName"] == "read_file"
    assert child_event["rollbackStatus"] == "available"

    event_rows = [
        json.loads(line)
        for line in (scene_dir / "events" / "self_evolution_run.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    event = event_rows[-1]
    assert event["event_code"] == "self_evolution_run.state.changed"
    assert event["raw_refs"] == [{"path": "runs/self_evolution/web-self-demo/timeline.jsonl", "tail_lines": 80}]
    assert "self_evolution_run.state.changed" in (scene_dir / "timeline.jsonl").read_text(encoding="utf-8")
    assert "self_evolution_run.state.changed" in (scene_dir / "lifecycle.jsonl").read_text(encoding="utf-8")

def test_self_evolution_control_paths_record_child_log_before_agent_turn(tmp_path, monkeypatch):
    _reset_self_evolution_live_state()
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-self-control", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-self-control",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)
    monkeypatch.setattr(self_evolution_control_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(self_evolution_control_service, "ROLLBACK_ROOT", tmp_path / "workspace" / "web_self_evolution")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_mode_binding_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        self_evolution_control_service,
        "get_workbench_contract",
        lambda: {"modeAvailability": {"self_evolution": True}},
    )
    monkeypatch.setattr(
        self_evolution_control_service,
        "resolve_feature_decision",
        lambda feature, **_kwargs: FeatureDecision(
            feature=feature,
            configured_enabled=True,
            effective_enabled=True,
            source="test",
            reason="host operator config may disable self_evolution",
            config_revision="test",
        ),
    )
    monkeypatch.setattr(self_evolution_control_service, "active_session_has_write_leases", lambda: False)
    monkeypatch.setattr(self_evolution_control_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(self_evolution_control_service, "get_active_supervised_run", lambda: None)
    monkeypatch.setattr(
        self_evolution_control_service,
        "_capture_preflight_state",
        lambda run_id: {
            "runDir": "",
            "backupDir": "",
            "manifestPath": "",
            "baseRev": "base-rev",
        },
    )
    monkeypatch.setattr(self_evolution_control_service._RUN_EXECUTOR, "submit", lambda *args, **kwargs: None)

    # Historical log replay must not provision retired agents.
    monkeypatch.setattr(self_evolution_control_service, "self_evolution_agent_bindings", lambda: {
        role: {"agentId": f"historical-{role}", "roleKey": role}
        for role in ("executor", "reviewer", "observer")
    })
    started = self_evolution_control_service.start_self_evolution_run({"goal": "只验证日志包"})
    paused = self_evolution_control_service.request_pause_self_evolution_run(started["runId"])

    assert paused["status"] == "paused"
    child_log = scene_dir / "runs" / "self_evolution" / started["runId"] / "timeline.jsonl"
    assert child_log.exists()
    child_events = [
        json.loads(line)
        for line in child_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [event["status"] for event in child_events[-2:]] == ["queued", "paused"]

    event_rows = [
        json.loads(line)
        for line in (scene_dir / "events" / "self_evolution_run.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    state_events = [event for event in event_rows if event["event_code"] == "self_evolution_run.state.changed"]
    assert state_events[-1]["raw_refs"] == [
        {"path": f"runs/self_evolution/{started['runId']}/timeline.jsonl", "tail_lines": 80}
    ]
    assert state_events[-1]["fields"]["status"] == "paused"
    assert state_events[-1]["fields"]["clearActive"] is False

def test_backend_api_runtime_event_records_mutating_request(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-api", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-api",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)
    monkeypatch.setattr(runtime_service, "_schedule_local_backend_exit", lambda delay_seconds=0.35: None)
    monkeypatch.setattr(runtime_service, "LAUNCHER_SCRIPT_PATH", tmp_path / "missing-launcher.ps1")
    monkeypatch.setattr(runtime_service, "LAUNCHER_STATE_PATH", tmp_path / "missing-state.json")
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [])
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: {"active": {}, "activeItems": {}})

    response = client.post("/api/runtime/shutdown")

    assert response.status_code == 202
    backend_raw = (scene_dir / "raw" / "backend.api.log").read_text(encoding="utf-8")
    assert "backend.api.request" in backend_raw
    assert "/api/runtime/shutdown" in backend_raw

    backend_events = [
        json.loads(line)
        for line in (scene_dir / "events" / "backend.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    api_event = backend_events[-1]
    assert api_event["phase"] == "api"
    assert api_event["event_code"] == "backend.api.request"
    assert api_event["fields"]["method"] == "POST"
    assert api_event["fields"]["pathTemplate"] == "/api/runtime/shutdown"
    assert api_event["fields"]["statusCode"] == 202
    assert api_event["raw_refs"] == [{"path": "raw/backend.api.log", "tail_lines": 80}]
    lifecycle_text = (scene_dir / "lifecycle.jsonl").read_text(encoding="utf-8")
    assert "backend.api.request" in lifecycle_text

    manifest = json.loads((scene_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["backend"]["api_log_path"] == "raw/backend.api.log"
    assert manifest["backend"]["last_api_path"] == "/api/runtime/shutdown"

def test_backend_api_runtime_event_records_request_source_summary(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-api-source", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-api-source",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = client.get(
        "/api/source-probe-missing?tab=runs&secret=hidden&token=abc123",
        headers={
            "referer": "http://testserver/supervised-evolution?tab=runs&secret=hidden#detail",
            "origin": "http://testserver",
            "user-agent": "Mozilla/5.0 AppleWebKit/537.36 Chrome/125.0 Safari/537.36 Edg/125.0",
        },
    )

    assert response.status_code == 404
    backend_raw = (scene_dir / "raw" / "backend.api.log").read_text(encoding="utf-8")
    assert "/api/source-probe-missing" in backend_raw
    assert "/supervised-evolution" in backend_raw
    assert "tab=runs" not in backend_raw
    assert "secret=hidden" not in backend_raw
    assert "token=abc123" not in backend_raw
    assert "Mozilla/5.0" not in backend_raw
    assert "Chrome/125.0" not in backend_raw

    backend_events = [
        json.loads(line)
        for line in (scene_dir / "events" / "backend.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    api_event = backend_events[-1]
    assert api_event["event_code"] == "backend.api.request"
    assert api_event["fields"]["path"] == "/api/source-probe-missing"
    assert api_event["fields"]["statusCode"] == 404
    assert api_event["fields"]["query"] == "params=3;length=35;keys=tab;sensitiveKeys=2"
    assert api_event["fields"]["queryParamCount"] == 3
    assert api_event["fields"]["queryKeys"] == ["tab"]
    assert api_event["fields"]["queryLength"] == 35
    assert api_event["fields"]["sensitiveQueryKeyCount"] == 2
    assert api_event["fields"]["refererPath"] == "/supervised-evolution"
    assert api_event["fields"]["requestOrigin"] == "http://testserver"
    assert api_event["fields"]["userAgentFamily"] == "edge"


def test_backend_api_runtime_event_records_slow_get_request(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-slow-get", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-slow-get",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)
    perf_values = iter([100.0, 101.2])
    monkeypatch.setattr(runtime_scene_api, "_api_runtime_perf_counter", lambda: next(perf_values, 101.2), raising=False)

    response = client.get("/api/runtime/summary")

    assert response.status_code == 200
    backend_raw = (scene_dir / "raw" / "backend.api.log").read_text(encoding="utf-8")
    assert "backend.api.request" in backend_raw
    assert "/api/runtime/summary" in backend_raw

    backend_events = [
        json.loads(line)
        for line in (scene_dir / "events" / "backend.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    api_event = backend_events[-1]
    assert api_event["event_code"] == "backend.api.request"
    assert api_event["fields"]["method"] == "GET"
    assert api_event["fields"]["path"] == "/api/runtime/summary"
    assert api_event["fields"]["statusCode"] == 200
    assert api_event["fields"]["durationMs"] >= 1200


def test_backend_api_runtime_event_skips_fast_success_get_request(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-fast-get", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-fast-get",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)
    perf_values = iter([200.0, 200.05])
    monkeypatch.setattr(runtime_scene_api, "_api_runtime_perf_counter", lambda: next(perf_values, 200.05), raising=False)

    response = client.get("/api/runtime/summary")

    assert response.status_code == 200
    assert not (scene_dir / "raw" / "backend.api.log").exists()


def test_backend_api_runtime_event_records_fast_team_workbench_get_request(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-fast-team-workbench-get", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-fast-team-workbench-get",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)
    perf_values = iter([300.0, 300.05])
    monkeypatch.setattr(runtime_scene_api, "_api_runtime_perf_counter", lambda: next(perf_values, 300.05), raising=False)

    response = client.get(
        "/api/runtime/summary",
        headers={"referer": "http://testserver/teams?team=research-team&researchView=source_collection"},
    )

    assert response.status_code == 200
    backend_raw = (scene_dir / "raw" / "backend.api.log").read_text(encoding="utf-8")
    assert "backend.api.request" in backend_raw
    assert "/api/runtime/summary" in backend_raw

    backend_events = [
        json.loads(line)
        for line in (scene_dir / "events" / "backend.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    api_event = backend_events[-1]
    assert api_event["event_code"] == "backend.api.request"
    assert api_event["fields"]["method"] == "GET"
    assert api_event["fields"]["path"] == "/api/runtime/summary"
    assert api_event["fields"]["refererPath"] == "/teams"
    assert api_event["fields"]["durationMs"] < runtime_scene_api.API_RUNTIME_SLOW_GET_THRESHOLD_MS


def test_backend_api_runtime_event_marks_model_discovery_client_error_operational(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-model-discovery-api", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-model-discovery-api",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)
    runtime_scene_service.record_backend_api_event(
        {
            "method": "POST",
            "path": "/api/config/discover-models",
            "path_template": "/api/config/discover-models",
            "status_code": 422,
            "duration_ms": 12.3,
            "client": "127.0.0.1",
        }
    )

    backend_events = [
        json.loads(line)
        for line in (scene_dir / "events" / "backend.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    api_event = backend_events[-1]
    assert api_event["level"] == "info"
    assert api_event["outcome"] == "operational_client_error"
    assert api_event["fields"]["statusCode"] == 422
    assert api_event["fields"]["operationalClientError"] is True
    summary = json.loads((scene_dir / "summary.json").read_text(encoding="utf-8"))
    active_codes = {
        cluster["eventCode"]
        for cluster in summary["diagnosis"]["issueState"]["activeClusters"]
    }
    assert "backend.api.request" not in active_codes

def test_backend_api_runtime_event_skips_health_noise(tmp_path, monkeypatch):
    scene_dir = _seed_runtime_scene_bundle(tmp_path, scene_id="scene-health", status="running")
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "runtimeSceneId": "scene-health",
                "runtimeSceneDir": str(scene_dir),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    response = client.get("/api/health")

    assert response.status_code == 200
    assert not (scene_dir / "raw" / "backend.api.log").exists()

def test_runtime_logs_reject_runtime_scene_path_operations(tmp_path, monkeypatch):
    _seed_runtime_scene_bundle(tmp_path, scene_id="scene-guard")
    monkeypatch.setattr(log_service, "PROJECT_ROOT", tmp_path)

    response = client.post(
        "/api/logs/delete",
        json={"root": "runtime_logs", "paths": ["runtime_scenes/20260518T120000Z__scene-guard/manifest.json"]},
    )

    assert response.status_code == 400
    assert "runtime scenes surface" in response.json()["detail"].lower()

def test_runtime_scene_delete_rejects_running_bundle(tmp_path, monkeypatch):
    _seed_runtime_scene_bundle(tmp_path, scene_id="scene-live", status="running")
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)

    response = client.post(
        "/api/logs/runtime-scenes/delete",
        json={"sceneIds": ["scene-live"]},
    )

    assert response.status_code == 400
    assert "still running" in response.json()["detail"]

def test_missing_static_asset_returns_404_instead_of_index(tmp_path):
    dist_dir = tmp_path / "web-dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text("<!doctype html><html><body>app</body></html>", encoding="utf-8")

    temp_app = create_app()
    temp_app.state.serving_frontend_dist = str(dist_dir)
    temp_client = TestClient(temp_app)

    response = temp_client.get("/assets/FilePreview-missing.js")

    assert response.status_code == 404
    assert response.json()["detail"] == "Not Found"

def test_spa_route_still_falls_back_to_index_html(tmp_path):
    dist_dir = tmp_path / "web-dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    index_html = "<!doctype html><html><body>app shell</body></html>"
    (dist_dir / "index.html").write_text(index_html, encoding="utf-8")

    temp_app = create_app()
    temp_app.state.serving_frontend_dist = str(dist_dir)
    temp_client = TestClient(temp_app)

    response = temp_client.get("/logs")

    assert response.status_code == 200
    assert "app shell" in response.text


def test_summary_request_self_observation_marks_backend_open():
    observed = runtime_service._observe_backend_from_summary_request(
        {"desiredState": "open", "observedState": "open", "backendPortConflict": False}
    )

    assert observed["backendObserved"] is True
    assert observed["backendAlive"] is True
    assert observed["backendHealthy"] is True
    assert observed["backendPortListening"] is True
    assert observed["backendPid"] == os.getpid()
    assert observed["backendPortOwnerPid"] == os.getpid()
    assert observed["backendPortOwnerTrusted"] is True
    assert observed["backendObservedSource"] == "summary_request"


def test_summary_request_self_observation_keeps_closed_and_conflict_snapshots(monkeypatch):
    # A pytest run started by the live product inherits that backend's bound
    # port, and the observer treats a bound port as first-hand evidence for
    # the snapshot. Drop it so the snapshots stay exactly as passed in.
    monkeypatch.delenv("VIBELUTION_PORT", raising=False)
    monkeypatch.delenv("AGENT_WORKBENCH_BACKEND_PORT", raising=False)
    closed = runtime_service._observe_backend_from_summary_request(
        {"desiredState": "closed", "backendObserved": False}
    )
    conflict = runtime_service._observe_backend_from_summary_request(
        {"desiredState": "open", "backendPortConflict": True, "backendObserved": False}
    )

    assert closed.get("backendObserved") is False
    assert "backendObservedSource" not in closed
    assert conflict.get("backendObserved") is False
    assert "backendObservedSource" not in conflict


def test_lifecycle_proof_accepts_electron_managed_lifecycle_without_daemon():
    proof = runtime_service._runtime_lifecycle_proof(
        "zh",
        {"daemonRunning": False, "managerPid": 0, "projectRoot": str(runtime_service.PROJECT_ROOT)},
        {
            "desiredState": "open",
            "observedState": "open",
            "windowProvider": "electron",
            "windowManaged": True,
            "browserWindowAlive": True,
            "backendObserved": True,
            "backendAlive": True,
            "backendPid": 4242,
        },
        {"items": []},
    )

    manager_component = next(item for item in proof["components"] if item["id"] == "runtime_manager")
    assert manager_component["state"] == "verified"
    assert manager_component["ok"] is True
    assert proof["overallState"] == "ready"


def test_lifecycle_proof_still_requires_manager_for_non_electron_workbench():
    proof = runtime_service._runtime_lifecycle_proof(
        "zh",
        {"daemonRunning": False, "managerPid": 0, "projectRoot": str(runtime_service.PROJECT_ROOT)},
        {
            "desiredState": "open",
            "observedState": "open",
            "browserWindowAlive": True,
            "backendObserved": True,
            "backendAlive": True,
            "backendPid": 4242,
        },
        {"items": []},
    )

    manager_component = next(item for item in proof["components"] if item["id"] == "runtime_manager")
    assert manager_component["state"] == "missing"
    assert proof["overallState"] == "partial"


def test_apply_fresh_session_metrics_prefers_live_session_projection():
    stale_context = {"used": 21370, "limit": 262144, "source": "ui_runtime_state"}
    stale_cache = {"source": "missing", "totalInputTokens": 160405663}
    stale_usage = {"source": "provider_usage", "recordedAt": "2026-08-16T07:04:00Z"}
    stale_last_cache = {"source": "provider_usage", "recordedAt": "2026-08-16T07:04:00Z"}

    result = runtime_service._apply_fresh_session_metrics(
        {
            "contextUsage": {"used": 312, "limit": 262144, "messageCount": 4, "source": "conversation_ledger"},
            "cacheUsage": {"source": "not_called", "updatedAt": "2026-09-12T00:53:03Z"},
            "llmUsage": {"source": "not_called", "recordedAt": "2026-09-12T00:53:03Z"},
            "lastContextComposition": {"turnId": "turn-1"},
            "lastCacheComposition": {"turnId": "turn-1", "source": "not_called"},
        },
        context_usage=stale_context,
        cache_usage=stale_cache,
        last_llm_usage=stale_usage,
        last_context_composition=None,
        last_cache_composition=stale_last_cache,
    )

    assert result[0]["used"] == 312
    assert result[0]["source"] == "conversation_ledger"
    assert result[1]["source"] == "not_called"
    assert result[2]["recordedAt"] == "2026-09-12T00:53:03Z"
    assert result[3] == {"turnId": "turn-1"}
    assert result[4]["turnId"] == "turn-1"


def test_apply_fresh_session_metrics_keeps_snapshot_without_turn():
    stale_context = {"used": 1}
    stale_cache = {"source": "missing"}
    stale_usage = {"source": "missing"}

    result = runtime_service._apply_fresh_session_metrics(
        {"contextUsage": {"used": 0, "messageCount": 0}, "cacheUsage": {}, "llmUsage": None},
        context_usage=stale_context,
        cache_usage=stale_cache,
        last_llm_usage=stale_usage,
        last_context_composition=None,
        last_cache_composition=None,
    )

    assert result == (stale_context, stale_cache, stale_usage, None, None)


def test_apply_fresh_session_metrics_passthrough_without_metrics():
    stale_context = {"used": 5}
    stale_cache = {"source": "missing"}
    stale_usage = {"source": "missing"}
    stale_last_cache = {"source": "missing"}

    result = runtime_service._apply_fresh_session_metrics(
        None,
        context_usage=stale_context,
        cache_usage=stale_cache,
        last_llm_usage=stale_usage,
        last_context_composition=None,
        last_cache_composition=stale_last_cache,
    )

    assert result[0] is stale_context
    assert result[1] is stale_cache
    assert result[2] is stale_usage
    assert result[3] is None
    assert result[4] is stale_last_cache


def test_code_freshness_route_publishes_assistant_host_layer(monkeypatch: pytest.MonkeyPatch):
    """The assistantHost panel and layer survive the route DTO unchanged."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.web.routes import runtime as runtime_routes

    def fake_resolve(*, project_root, fallback_snapshot=None):
        return {
            "schemaVersion": 1,
            "verdict": "backend_behind",
            "backend": {
                "available": True, "behind": True, "behindCount": 1, "restartRequired": True,
                "pathClassification": "available", "reason": "", "source": "fingerprint_file",
                "running": None, "disk": None,
                "changedPathCounts": {"frontend": 0, "desktop_shell": 0, "version_projection": 0,
                                      "non_runtime": 0, "assistant_host": 0, "backend": 1},
            },
            "frontend": {"available": True, "stale": False, "reason": "", "builtFromCommit": "",
                         "frontendTree": "", "buildKey": "", "servingBuildKey": "",
                         "servingRelease": "", "activeRelease": ""},
            "desktopShell": {"schemaVersion": 1, "available": False, "stale": False, "current": False,
                             "reason": "missing_binary", "shellKind": "unpackaged", "action": "none",
                             "unpackaged": {}, "packaged": {}},
            "assistantHost": {
                "available": True, "reason": None, "stale": True,
                "runningHead": "hosthead000001", "currentHead": "currenthead0001",
                "sourceRoot": "/repo", "pid": 4321, "startedAt": "2026-01-01T00:00:00+00:00",
                "observedAt": "2026-01-02T00:00:00+00:00", "instanceId": "route-host",
                "changedPathCounts": {"frontend": 0, "desktop_shell": 0, "version_projection": 0,
                                      "non_runtime": 0, "assistant_host": 1, "backend": 0},
            },
            "layers": {
                "frontend": {"current": True, "action": "none"},
                "backend": {"current": False, "action": "restart_backend"},
                "desktopShell": {"current": False, "action": "none"},
                "assistantHost": {"current": False, "action": "reload_assistant_host"},
            },
            "requiredAction": "restart_backend",
        }

    monkeypatch.setattr(runtime_routes, "resolve_code_freshness", fake_resolve)
    app = FastAPI()
    app.include_router(runtime_routes.router, prefix="/api")
    client = TestClient(app)
    payload = client.get("/api/runtime/code-freshness").json()

    assert payload["assistantHost"]["stale"] is True
    assert payload["assistantHost"]["reason"] is None
    assert payload["assistantHost"]["instanceId"] == "route-host"
    assert payload["layers"]["assistantHost"] == {"current": False, "action": "reload_assistant_host"}
    assert payload["requiredAction"] == "restart_backend"
