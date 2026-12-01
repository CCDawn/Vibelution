"""Tests for the ACL-gated session_content_summary management endpoint and action."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
from core.assistant_runtime.management import ManagementAdapter
from core.assistant_runtime.management_scopes import plan_project_scopes
from core.external_agent.backend_client import ManagedAgentBackendClient, _MANAGEMENT_SCOPES
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.routes import launcher_assistant_management as route
from core.web.services.external_management import session_content as content_mod
from core.web.services.external_management.contracts import (
    EXPLICIT_UPGRADE_SCOPES,
    SCOPES,
)
from core.web.services.external_management.service import ManagementService, TargetIdentity
from core.web.services.external_management.session_content_contracts import (
    DEFAULT_MAX_MESSAGE_CHARS,
    DEFAULT_MAX_TURNS,
    DEFAULT_MAX_TOTAL_CHARS,
    SESSION_CONTENT_SCOPE,
    SessionContentSummaryQuery,
)

PREFIX = "/api/v1/launcher-assistant-management"
BINDING = {"projectId": "content-project", "instanceId": "content-instance"}
SECRET_TEXT = 'api_key = "sk-abcdef1234567890abcdef"'
LEGIT_TEXT = "请检查登录失败的问题并汇总最近三天日志。"
USER_TEXT = "帮我看看昨晚的构建为什么变慢。"


def _make_gateway(project_root: Path):
    directory = SimpleNamespace(
        PROJECT_ROOT=project_root,
        CONFIG_PATH=project_root / "config.toml",
        _active_project_root=lambda: project_root,
    )

    class Gateway:
        def __init__(self, root: Path):
            self.project_root = root

        def _owners(self):
            return directory

        def read_session_content_summary(self, session_id: str, query: SessionContentSummaryQuery):
            return content_mod.read_session_content_summary(self.project_root, self._owners(), query)

    return Gateway(project_root), directory


def _patch_session_data(monkeypatch, tmp_path: Path, *, messages, title="登录排查会话", agent_id="agent-9"):
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    row = {"sessionId": "sess-1", "agentId": agent_id, "title": title}

    def fake_validated_snapshot(project_root, directory, session_id, **_kwargs):
        return None, dict(row), {"sessionId": session_id}

    monkeypatch.setattr(content_mod, "_validated_session_snapshot", fake_validated_snapshot)

    from core.web.services import session_service

    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda session_id, **_kwargs: {"messages": list(messages), "title": title},
    )
    return project_root


def _make_env(tmp_path: Path, monkeypatch, gateway, *, scopes):
    service = ManagementService(
        tmp_path / "management",
        identity=lambda: TargetIdentity(dict(BINDING), "canonical-authority"),
        native=gateway,
    )
    grant = service.bind(
        {"client_id": "content-client-123456789", "expected_binding": dict(BINDING), "scopes": list(_MANAGEMENT_SCOPES)}
    )
    extra = [scope for scope in scopes if scope not in _MANAGEMENT_SCOPES]
    if extra:
        # Mirror the production path: only an explicit authorization_upgrade
        # may add sessions:content:read to the existing subject.
        upgraded = service.invoke(
            grant["subject_id"], grant["subject_capability"], "authorization_upgrade",
            {"request_id": "upgrade-content", "expected_binding": dict(BINDING),
             "parameters": {"expected_scopes": sorted(_MANAGEMENT_SCOPES), "add_scopes": sorted(extra)}},
        )
        assert upgraded["status"] == "completed"
        grant = {**grant, "scopes": service.store.read(
            service.store.path("subjects", grant["subject_id"]))["scopes"]}
    monkeypatch.setattr(route, "_SERVICE", service)
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    headers = {
        CONTROL_TOKEN_HEADER: get_control_token(),
        route.SUBJECT_HEADER: grant["subject_id"],
        route.CAPABILITY_HEADER: grant["subject_capability"],
    }
    return SimpleNamespace(app=app, headers=headers, grant=grant, service=service)


def _messages():
    messages = []
    for index in range(3):
        messages.append({"role": "user", "content": f"{USER_TEXT}（第{index + 1}次）", "id": f"u{index}"})
        messages.append({"role": "assistant", "content": LEGIT_TEXT, "id": f"a{index}", "status": "completed"})
    messages.append({"role": "user", "content": f"配置如下：{SECRET_TEXT}", "id": "u3"})
    messages.append({"role": "assistant", "content": LEGIT_TEXT, "id": "a3", "status": "completed"})
    return messages


def test_session_content_scope_is_explicit_upgrade_only():
    assert SESSION_CONTENT_SCOPE in SCOPES
    assert SESSION_CONTENT_SCOPE in EXPLICIT_UPGRADE_SCOPES
    assert SESSION_CONTENT_SCOPE not in _MANAGEMENT_SCOPES
    assert plan_project_scopes(["session_content_summary"]) == {
        "session_content_summary": ["sessions:read", SESSION_CONTENT_SCOPE]
    }


def test_session_content_summary_shape_truncation_and_redaction(tmp_path: Path, monkeypatch):
    messages = _messages()
    project_root = _patch_session_data(monkeypatch, tmp_path, messages=messages)
    gateway, _ = _make_gateway(project_root)
    env = _make_env(tmp_path, monkeypatch, gateway, scopes=[*_MANAGEMENT_SCOPES, "sessions:content:read"])
    with TestClient(env.app) as client:
        resp = client.get(f"{PREFIX}/sessions/sess-1/content-summary?max_turns=2", headers=env.headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["untrustedContent"] is True
    assert data["sessionId"] == "sess-1"
    assert data["agentId"] == "agent-9"
    assert data["totalTurns"] == 4
    assert data["returnedTurns"] == 2
    assert data["truncated"] is True
    # The latest turn contains a secret that must be redacted.
    last = data["turns"][-1]
    assert last["user"] is not None and "sk-abcdef" not in json.dumps(data, ensure_ascii=False)
    assert data["redacted"] is True
    # Message-level bound enforced
    for turn in data["turns"]:
        for side in ("user", "assistant"):
            part = turn.get(side)
            if part:
                assert len(part["text"]) <= DEFAULT_MAX_MESSAGE_CHARS
    serialized = json.dumps(data, ensure_ascii=False)
    assert len(serialized) <= DEFAULT_MAX_TOTAL_CHARS + 2000


def test_session_content_summary_denied_without_content_scope(tmp_path: Path, monkeypatch):
    messages = _messages()
    project_root = _patch_session_data(monkeypatch, tmp_path, messages=messages)
    gateway, _ = _make_gateway(project_root)
    env = _make_env(tmp_path, monkeypatch, gateway, scopes=_MANAGEMENT_SCOPES)
    with TestClient(env.app) as client:
        resp = client.get(f"{PREFIX}/sessions/sess-1/content-summary", headers=env.headers)
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "SCOPE_DENIED"


def test_session_content_summary_denied_for_private_session(tmp_path: Path, monkeypatch):
    from core.web.services.external_management.service import ManagementError

    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)

    def deny_snapshot(*_args, **_kwargs):
        error = ManagementError("SESSION_UNAVAILABLE", 404)
        error.known_private = True
        raise error

    monkeypatch.setattr(content_mod, "_validated_session_snapshot", deny_snapshot)
    gateway, _ = _make_gateway(project_root)
    env = _make_env(tmp_path, monkeypatch, gateway, scopes=[*_MANAGEMENT_SCOPES, "sessions:content:read"])
    with TestClient(env.app) as client:
        resp = client.get(f"{PREFIX}/sessions/hidden-sess/content-summary", headers=env.headers)
    assert resp.status_code == 404
    body = resp.json()
    assert body["detail"]["code"] == "SESSION_UNAVAILABLE"
    # No transcript content in the error path
    assert LEGIT_TEXT not in json.dumps(body) and USER_TEXT not in json.dumps(body)


def test_session_content_summary_message_budget_enforced(tmp_path: Path, monkeypatch):
    long_text = "很长的正文" * 200  # ~1000 chars
    messages = [
        {"role": "user", "content": long_text, "id": "u1"},
        {"role": "assistant", "content": long_text, "id": "a1"},
    ]
    project_root = _patch_session_data(monkeypatch, tmp_path, messages=messages)
    gateway, _ = _make_gateway(project_root)
    env = _make_env(tmp_path, monkeypatch, gateway, scopes=[*_MANAGEMENT_SCOPES, "sessions:content:read"])
    with TestClient(env.app) as client:
        resp = client.get(
            f"{PREFIX}/sessions/sess-1/content-summary?max_turns=1&max_message_chars=100&max_total_chars=300",
            headers=env.headers,
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["returnedTurns"] == 1
    assert data["truncated"] is True
    assert len(data["turns"][0]["user"]["text"]) <= 100
    serialized = json.dumps(data, ensure_ascii=False)
    # Body stays bounded even after wrapper overhead
    assert len(serialized) < 1200


@pytest.mark.anyio
async def test_session_content_summary_end_to_end_client_adapter_and_action(tmp_path: Path, monkeypatch):
    messages = _messages()
    project_root = _patch_session_data(monkeypatch, tmp_path, messages=messages)
    gateway, _ = _make_gateway(project_root)
    env = _make_env(tmp_path, monkeypatch, gateway, scopes=[*_MANAGEMENT_SCOPES, "sessions:content:read"])

    with TestClient(env.app) as http_client:
        sdk = ManagedAgentBackendClient(project_root, state_path=tmp_path / "sdk-state.json")

        async def transport(method, path, *, json_payload=None, management_auth=None, **_kwargs):
            headers = {CONTROL_TOKEN_HEADER: get_control_token()}
            if management_auth is not None:
                headers[route.SUBJECT_HEADER], headers[route.CAPABILITY_HEADER] = management_auth
            response = http_client.request(method, path, json=json_payload, headers=headers)
            assert response.status_code == 200, response.text
            return response.json()

        monkeypatch.setattr(sdk, "_request_json", transport)
        # Saved grant already carries the content scope (explicitly granted in env).
        sdk._state["management"] = {
            "clientId": "content-client-123456789", "binding": dict(BINDING),
            "subjectId": env.grant["subject_id"], "capability": env.grant["subject_capability"],
            "scopes": env.grant["scopes"],
        }

        async def call_project(project_id, fn):
            assert project_id == "proj-1"
            return await fn(sdk)

        adapter = ManagementAdapter(tmp_path / "profile", {"proj-1": project_root}, call_project)
        dispatch = SimpleNamespace(
            management=adapter, projects={"proj-1": project_root}, project_ids=lambda: ["proj-1"]
        )
        bind_actions(dispatch, asyncio.get_running_loop())
        try:
            described = await asyncio.to_thread(execute_action, "describe", {"action": "session_content_summary"})
            assert described["action"] == "session_content_summary"
            assert described.get("governed", False) is False
            assert DEFAULT_MAX_TURNS == 5

            result = await asyncio.to_thread(
                execute_action,
                "session_content_summary",
                {"project_id": "proj-1", "session_id": "sess-1", "max_turns": 2},
            )
            assert result["projectId"] == "proj-1"
            assert result["sessionId"] == "sess-1"
            assert result["returnedTurns"] == 2
            assert "sk-abcdef" not in json.dumps(result, ensure_ascii=False)
            assert result["redacted"] is True
        finally:
            unbind_actions(dispatch)
