"""Private platform-cleanup RPC routes: strict payloads and Launcher authority."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.routes import local_assistant_platform_cleanup as route_module
from core.web.services.local_assistant import platform_cleanup_native

DELETE_PATH = "/api/local-assistant/v1/platform-cleanup/sessions/archived/delete"
RETIRED_PATH = "/api/local-assistant/v1/platform-cleanup/sessions/retired/purge"
AGENT_PATH = "/api/local-assistant/v1/platform-cleanup/agents/archived/purge"


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(route_module.router, prefix="/api")
    app.dependency_overrides[route_module._local_principal] = lambda: None
    return TestClient(app)


def test_every_platform_cleanup_route_depends_on_local_principal():
    routes = list(route_module.router.routes)
    assert {route.path for route in routes} == {
        "/local-assistant/v1/platform-cleanup/sessions/archived/delete",
        "/local-assistant/v1/platform-cleanup/sessions/retired/purge",
        "/local-assistant/v1/platform-cleanup/agents/archived/purge",
    }
    for route in routes:
        calls = [
            getattr(dependency, "dependency", None)
            for dependency in getattr(route, "dependencies", [])
        ]
        calls.extend(
            getattr(dependant, "call", None)
            for dependant in getattr(route.dependant, "dependencies", []) or []
        )
        assert route_module._local_principal in calls


def test_archived_session_delete_route_sets_no_store_and_forwards(monkeypatch):
    calls = []

    def fake_delete(session_id):
        calls.append(session_id)
        return {"schemaVersion": 1, "ok": True, "status": "deleted", "sessionId": session_id}

    monkeypatch.setattr(platform_cleanup_native, "delete_archived_session", fake_delete)
    response = _client().post(DELETE_PATH, json={"sessionId": "session-1"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "schemaVersion": 1,
        "ok": True,
        "status": "deleted",
        "sessionId": "session-1",
    }
    assert calls == ["session-1"]


def test_retired_session_purge_route_forwards(monkeypatch):
    calls = []

    def fake_purge(session_id):
        calls.append(session_id)
        return {"schemaVersion": 1, "ok": True, "status": "purged", "sessionId": session_id}

    monkeypatch.setattr(platform_cleanup_native, "purge_retired_session_record", fake_purge)
    response = _client().post(RETIRED_PATH, json={"sessionId": "session-2"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["status"] == "purged"
    assert calls == ["session-2"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"sessionId": 123},
        {"sessionId": "bad/id"},
        {"sessionId": ""},
        {"sessionId": "session-1", "extra": True},
    ],
)
def test_session_routes_reject_strict_invalid_payloads(monkeypatch, payload):
    calls = []
    monkeypatch.setattr(
        platform_cleanup_native,
        "delete_archived_session",
        lambda session_id: calls.append(session_id) or {},
    )
    monkeypatch.setattr(
        platform_cleanup_native,
        "purge_retired_session_record",
        lambda session_id: calls.append(session_id) or {},
    )
    client = _client()
    assert client.post(DELETE_PATH, json=payload).status_code == 422
    assert client.post(RETIRED_PATH, json=payload).status_code == 422
    assert calls == []


def test_archived_agent_purge_route_forwards_revision(monkeypatch):
    calls = []

    def fake_purge_agent(agent_id, expected_config_revision=None):
        calls.append((agent_id, expected_config_revision))
        return {"schemaVersion": 1, "ok": True, "status": "purged", "agentId": agent_id}

    monkeypatch.setattr(platform_cleanup_native, "purge_archived_agent", fake_purge_agent)
    client = _client()
    with_revision = client.post(
        AGENT_PATH, json={"agentId": "agent-1", "expectedConfigRevision": 7}
    )
    assert with_revision.status_code == 200
    assert with_revision.headers["cache-control"] == "no-store"
    without_revision = client.post(AGENT_PATH, json={"agentId": "agent-1"})
    assert without_revision.status_code == 200
    assert calls == [("agent-1", 7), ("agent-1", None)]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"agentId": "bad/id"},
        {"agentId": "agent-1", "expectedConfigRevision": True},
        {"agentId": "agent-1", "expectedConfigRevision": False},
        {"agentId": "agent-1", "expectedConfigRevision": 0},
        {"agentId": "agent-1", "expectedConfigRevision": "2"},
        {"agentId": "agent-1", "expectedConfigRevision": 2.5},
        {"agentId": "agent-1", "expectedConfigRevision": 2, "extra": 1},
    ],
)
def test_archived_agent_purge_route_rejects_non_strict_payloads(monkeypatch, payload):
    calls = []
    monkeypatch.setattr(
        platform_cleanup_native,
        "purge_archived_agent",
        lambda *args, **kwargs: calls.append((args, kwargs)) or {},
    )
    response = _client().post(AGENT_PATH, json=payload)
    assert response.status_code == 422
    assert calls == []


def test_routes_convert_unexpected_exceptions_and_non_dict_results_to_safe_failed(monkeypatch):
    def explode(session_id):
        raise RuntimeError("secret C:/private/path")

    monkeypatch.setattr(platform_cleanup_native, "delete_archived_session", explode)
    monkeypatch.setattr(
        platform_cleanup_native, "purge_retired_session_record", lambda session_id: None
    )
    client = _client()
    exploded = client.post(DELETE_PATH, json={"sessionId": "session-1"})
    assert exploded.status_code == 200
    assert exploded.headers["cache-control"] == "no-store"
    assert exploded.json() == {
        "schemaVersion": 1,
        "ok": False,
        "status": "failed",
        "error": "operation_failed",
    }
    assert "secret" not in exploded.text and "private" not in exploded.text

    malformed = client.post(RETIRED_PATH, json={"sessionId": "session-1"})
    assert malformed.status_code == 200
    assert malformed.json()["ok"] is False
    assert malformed.json()["status"] == "failed"


def test_route_requires_control_token_and_launcher_authority(monkeypatch):
    from core.web.routes import local_assistant_tasks

    calls = []
    monkeypatch.setattr(
        local_assistant_tasks,
        "verify_launcher_authority",
        lambda token: token == "private-launcher-secret",
    )
    monkeypatch.setattr(
        local_assistant_tasks,
        "local_service",
        lambda: SimpleNamespace(request_authority_fingerprint=""),
    )
    monkeypatch.setattr(
        platform_cleanup_native,
        "delete_archived_session",
        lambda session_id: calls.append(session_id)
        or {"schemaVersion": 1, "ok": True, "status": "deleted", "sessionId": session_id},
    )
    app = FastAPI()
    app.include_router(route_module.router, prefix="/api")
    client = TestClient(app)
    control = {CONTROL_TOKEN_HEADER: get_control_token()}
    body = {"sessionId": "session-1"}

    assert client.post(DELETE_PATH, json=body).status_code == 403
    assert client.post(DELETE_PATH, json=body, headers=control).status_code == 403
    missing_capability = {
        **control,
        "X-Vibelution-Management-Subject": "launcher-local",
    }
    assert client.post(DELETE_PATH, json=body, headers=missing_capability).status_code == 403
    headers = {
        **control,
        "X-Vibelution-Management-Subject": "launcher-local",
        "X-Vibelution-Management-Capability": "private-launcher-secret",
    }
    response = client.post(DELETE_PATH, json=body, headers=headers)
    assert response.status_code == 200
    assert response.json()["status"] == "deleted"
    assert calls == ["session-1"]
