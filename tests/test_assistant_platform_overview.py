"""Tests for the read-only platform_overview management endpoint, client, adapter, and action."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.assistant_runtime.actions import ACTION_RESULT_MODEL_CHARS, bind_actions, execute_action, unbind_actions
from core.assistant_runtime.management import ManagementAdapter
from core.assistant_runtime.management_scopes import plan_project_scopes
from core.external_agent.backend_client import ManagedAgentBackendClient, _MANAGEMENT_SCOPES
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.routes import launcher_assistant_management as route
from core.web.services.external_management import platform_overview as overview_mod
from core.web.services.external_management.contracts import EXPLICIT_UPGRADE_SCOPES, SCOPES
from core.web.services.external_management.platform_overview_contracts import (
    OVERVIEW_MAX_CHARS,
    OVERVIEW_SCOPE,
    OVERVIEW_SECTIONS,
    PlatformOverviewQuery,
)
from core.web.services.external_management.service import ManagementService, TargetIdentity

PREFIX = "/api/v1/launcher-assistant-management"
BINDING = {"projectId": "overview-project", "instanceId": "overview-instance"}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _seed_usage_db(path: Path, now: datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            """
            CREATE TABLE usage_events (
                event_id TEXT PRIMARY KEY,
                recorded_at TEXT NOT NULL,
                source TEXT NOT NULL,
                provider TEXT NOT NULL DEFAULT '',
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        rows = [
            ("e1", _iso(now - timedelta(hours=2)), "provider_usage", "openai", 100, 50, 150),
            ("e2", _iso(now - timedelta(hours=5)), "provider_usage", "anthropic", 300, 100, 400),
            ("e3", _iso(now - timedelta(days=3)), "provider_usage", "openai", 500, 200, 700),
            ("e4", _iso(now - timedelta(hours=1)), "not_called", "openai", 0, 0, 0),
        ]
        conn.executemany("INSERT INTO usage_events VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()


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

        def read_platform_overview(self, query: PlatformOverviewQuery):
            return overview_mod.read_platform_overview(self, query)

    return Gateway(project_root), directory


def _make_env(tmp_path: Path, monkeypatch, *, gateway=None, scopes=None):
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    gw = gateway if gateway is not None else _make_gateway(project_root)[0]
    service = ManagementService(
        tmp_path / "management",
        identity=lambda: TargetIdentity(dict(BINDING), "canonical-authority"),
        native=gw,
    )
    grant = service.bind(
        {
            "client_id": "overview-client-1234567890",
            "expected_binding": dict(BINDING),
            "scopes": list(scopes if scopes is not None else _MANAGEMENT_SCOPES),
        }
    )
    monkeypatch.setattr(route, "_SERVICE", service)
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    headers = {
        CONTROL_TOKEN_HEADER: get_control_token(),
        route.SUBJECT_HEADER: grant["subject_id"],
        route.CAPABILITY_HEADER: grant["subject_capability"],
    }
    return SimpleNamespace(
        project_root=project_root,
        gateway=gw,
        service=service,
        grant=grant,
        app=app,
        headers=headers,
    )


def test_platform_overview_scope_is_in_default_binding_and_planned():
    assert OVERVIEW_SCOPE in SCOPES
    assert OVERVIEW_SCOPE not in EXPLICIT_UPGRADE_SCOPES
    assert OVERVIEW_SCOPE in _MANAGEMENT_SCOPES
    assert plan_project_scopes(["platform_overview"]) == {"platform_overview": [OVERVIEW_SCOPE]}


def test_platform_overview_full_response_shape_and_anomalies(tmp_path: Path, monkeypatch):
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    project_root = tmp_path / "project"
    project_root.mkdir()
    gateway, _ = _make_gateway(project_root)

    # Seed real usage sqlite DB
    ledger_path = tmp_path / "usage.sqlite3"
    _seed_usage_db(ledger_path, now)
    monkeypatch.setattr(overview_mod, "_utcnow", lambda: now)

    from core.llm import usage_ledger

    monkeypatch.setattr(usage_ledger, "usage_ledger_path", lambda _root=None: ledger_path)

    # Patch sub-collectors with realistic data
    monkeypatch.setattr(
        overview_mod,
        "_collect_agents_count",
        lambda _root, _dir: {"available": True, "total": 5, "byStatus": {"active": 4, "archived": 1, "other": 0}},
    )
    monkeypatch.setattr(
        overview_mod,
        "_collect_teams_count",
        lambda _root, _dir: {"available": True, "total": 2, "active": 2, "archived": 0},
    )
    monkeypatch.setattr(
        overview_mod,
        "_collect_rooms_count",
        lambda _root, _dir: {"available": True, "total": 3, "active": 2, "archived": 1},
    )
    monkeypatch.setattr(
        overview_mod,
        "_collect_project_instances_count",
        lambda: {"available": True, "total": 2, "running": 1},
    )
    monkeypatch.setattr(
        overview_mod,
        "_collect_active_operations_count",
        lambda _gw: {"available": True, "partial": False, "total": 3, "byKind": {"session": 2, "external_task": 1}},
    )
    monkeypatch.setattr(
        overview_mod,
        "_collect_sessions_count",
        lambda _root: {
            "available": True,
            "total": 6,
            "byStatus": {"running": 1, "queued": 1, "failed": 1, "ready": 3, "other": 0},
        },
    )
    monkeypatch.setattr(
        overview_mod,
        "_collect_freshness",
        lambda _root: {
            "status": "available",
            "verdict": "stale",
            "requiredAction": "restart_backend",
            "layers": {
                "frontend": {"current": True, "action": "none"},
                "backend": {"current": False, "action": "restart_backend"},
                "desktopShell": {"current": True, "action": "none"},
            },
        },
    )
    scene_events = [
        {
            "event": {"eventCode": "llm.invoke.failed", "fields": {"provider": "openai"}},
            "timestamp": now - timedelta(hours=1),
            "severity": "error",
        },
        {
            "event": {"eventCode": "llm.invoke.failed", "fields": {"provider": "openai"}},
            "timestamp": now - timedelta(hours=2),
            "severity": "error",
        },
        {
            "event": {"eventCode": "lifecycle.restart_failed", "fields": {}},
            "timestamp": now - timedelta(hours=3),
            "severity": "error",
        },
        {
            "event": {"eventCode": "dispatch.timeout", "fields": {}},
            "timestamp": now - timedelta(hours=4),
            "severity": "warning",
        },
    ]
    monkeypatch.setattr(overview_mod, "_scan_scene_events", lambda _root, max_hours, now: (scene_events, 2, True))
    monkeypatch.setattr(
        overview_mod,
        "_collect_dispatches",
        lambda _gw, now: {
            "status": "available",
            "activeCount": 2,
            "stuckOrFailedCount": 3,
            "failedCount": 2,
            "stuckCount": 1,
            "pendingApprovalsCount": 1,
            "byStatus": {"running": 2, "failed": 2, "stop_unconfirmed": 1},
        },
    )

    env = _make_env(tmp_path, monkeypatch, gateway=gateway)
    with TestClient(env.app) as client:
        resp = client.get(f"{PREFIX}/platform/overview", headers=env.headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["untrustedContent"] is True
    assert data["sections"] == list(OVERVIEW_SECTIONS)
    assert data["truncated"] is False
    assert data["inventory"]["agents"]["total"] == 5
    assert data["inventory"]["sessions"]["byStatus"]["failed"] == 1
    assert data["freshness"]["requiredAction"] == "restart_backend"
    assert data["freshness"]["layers"]["backend"]["current"] is False
    assert data["usage"]["status"] == "available"
    assert data["usage"]["last24h"]["calls"] == 2
    assert data["usage"]["last24h"]["totalTokens"] == 550
    assert data["usage"]["last24h"]["failedCalls"] == 2
    assert data["usage"]["last7d"]["calls"] == 3
    assert data["usage"]["last7d"]["totalTokens"] == 1250
    assert data["recentErrors"]["errorCount"] == 3
    assert data["recentErrors"]["warningCount"] == 1
    assert data["recentErrors"]["topErrorCodes"][0]["code"] == "llm.invoke.failed"
    assert data["recentErrors"]["topErrorCodes"][0]["category"] == "llm"
    assert data["dispatches"]["activeCount"] == 2
    assert data["dispatches"]["stuckOrFailedCount"] == 3
    assert data["dispatches"]["pendingApprovalsCount"] == 1
    # Anomalies summarize freshness, failed session, dispatch issues, pending approvals, recent errors, LLM failures
    anomalies_text = "\n".join(data["anomalies"])
    assert "backend" in anomalies_text and "restart_backend" in anomalies_text
    assert "失败状态" in anomalies_text
    assert "派遣卡住或失败" in anomalies_text
    assert "待审批" in anomalies_text
    assert "llm.invoke.failed" in anomalies_text
    assert len(json.dumps(data, ensure_ascii=False)) < ACTION_RESULT_MODEL_CHARS


def test_platform_overview_partial_sections_and_degradation(tmp_path: Path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    gateway, _ = _make_gateway(project_root)

    # Make freshness and usage raise/fail to verify independent degradation
    from core.web.services import code_freshness
    from core.llm import usage_ledger

    monkeypatch.setattr(code_freshness, "resolve_code_freshness", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(usage_ledger, "usage_ledger_path", lambda _root=None: tmp_path / "does-not-exist.sqlite3")
    monkeypatch.setattr(overview_mod, "_scan_scene_events", lambda _root, max_hours, now: ([], 0, False))

    env = _make_env(tmp_path, monkeypatch, gateway=gateway)
    with TestClient(env.app) as client:
        resp = client.get(f"{PREFIX}/platform/overview?sections=freshness,usage", headers=env.headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["sections"] == ["freshness", "usage"]
    assert data["inventory"] is None
    assert data["recentErrors"] is None
    assert data["dispatches"] is None
    assert data["freshness"]["status"] == "unavailable"
    assert data["usage"]["status"] == "unavailable"
    assert len(data["anomalies"]) >= 2


def test_platform_overview_budget_trimming_preserves_anomalies_and_counts():
    huge_providers = [
        {"provider": f"provider-{i:03d}-" + ("x" * 40), "calls": i, "totalTokens": i * 100, "failedCalls": 1}
        for i in range(60)
    ]
    huge_codes = [
        {"code": f"error.code.{i:03d}." + ("y" * 50), "count": 100 - i, "category": "other"}
        for i in range(40)
    ]
    payload = {
        "untrustedContent": True,
        "observedAt": "2026-12-01T12:00:00Z",
        "sections": list(OVERVIEW_SECTIONS),
        "anomalies": ["代码生效落后：backend 不是最新，建议动作 restart_backend。", "派遣异常：有 2 个派遣卡住或失败。"],
        "inventory": {
            "status": "available",
            "agents": {"available": True, "total": 10, "byStatus": {"active": 8, "archived": 2, "other": 0}},
            "activeOperations": {"available": True, "total": 5, "byKind": {f"kind_{i}": i for i in range(30)}},
        },
        "freshness": {"status": "available", "verdict": "stale", "requiredAction": "restart_backend", "layers": {}},
        "usage": {
            "status": "available",
            "last24h": {"calls": 100, "totalTokens": 50000, "inputTokens": 30000, "outputTokens": 20000, "failedCalls": 5, "failedCallsAvailable": True, "byProvider": list(huge_providers)},
            "last7d": {"calls": 700, "totalTokens": 350000, "inputTokens": 200000, "outputTokens": 150000, "failedCalls": 20, "failedCallsAvailable": True, "byProvider": list(huge_providers)},
        },
        "recentErrors": {"status": "available", "windowHours": 24, "errorCount": 50, "warningCount": 10, "scenesScanned": 5, "topErrorCodes": list(huge_codes)},
        "dispatches": {"status": "available", "activeCount": 1, "stuckOrFailedCount": 2, "failedCount": 1, "stuckCount": 1, "pendingApprovalsCount": 1, "byStatus": {f"s_{i}": i for i in range(40)}},
        "truncated": False,
        "truncatedFields": [],
    }
    raw_before = len(json.dumps(payload, ensure_ascii=False))
    assert raw_before > OVERVIEW_MAX_CHARS

    trimmed = overview_mod._enforce_budget(payload, max_chars=OVERVIEW_MAX_CHARS)
    raw_after = len(json.dumps(trimmed, ensure_ascii=False))
    assert raw_after <= OVERVIEW_MAX_CHARS
    assert raw_after < ACTION_RESULT_MODEL_CHARS
    assert trimmed["truncated"] is True
    assert trimmed["truncatedFields"]
    # Anomalies and core counts are preserved
    assert len(trimmed["anomalies"]) == 2
    assert trimmed["inventory"]["agents"]["total"] == 10
    assert trimmed["usage"]["last24h"]["calls"] == 100
    assert trimmed["dispatches"]["stuckOrFailedCount"] == 2


def test_platform_overview_real_collectors_degrade_without_crash(tmp_path: Path, monkeypatch):
    """Default sections with real collectors on an empty project: every sub-source degrades."""
    project_root = tmp_path / "project"
    project_root.mkdir()
    gateway, _ = _make_gateway(project_root)
    from core.llm import usage_ledger

    monkeypatch.setattr(usage_ledger, "usage_ledger_path", lambda _root=None: tmp_path / "missing.sqlite3")

    env = _make_env(tmp_path, monkeypatch, gateway=gateway)
    with TestClient(env.app) as client:
        resp = client.get(f"{PREFIX}/platform/overview", headers=env.headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["untrustedContent"] is True
    assert data["sections"] == list(OVERVIEW_SECTIONS)
    assert data["usage"]["status"] == "unavailable"
    # The response always validates against the closed contract, stays in budget,
    # and anomalies mention at least the usage unavailability.
    assert len(json.dumps(data, ensure_ascii=False)) <= OVERVIEW_MAX_CHARS
    assert any("用量" in item or "不可用" in item for item in data["anomalies"])


def test_platform_overview_requires_scope_when_absent(tmp_path: Path, monkeypatch):
    env = _make_env(tmp_path, monkeypatch, scopes=["agents:read"])
    with TestClient(env.app) as client:
        resp = client.get(f"{PREFIX}/platform/overview", headers=env.headers)
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "SCOPE_DENIED"


@pytest.mark.anyio
async def test_platform_overview_end_to_end_client_adapter_and_action(tmp_path: Path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    gateway, _ = _make_gateway(project_root)

    monkeypatch.setattr(
        overview_mod,
        "_collect_freshness",
        lambda _root: {
            "status": "available",
            "verdict": "fresh",
            "requiredAction": "none",
            "layers": {
                "frontend": {"current": True, "action": "none"},
                "backend": {"current": True, "action": "none"},
                "desktopShell": {"current": True, "action": "none"},
            },
        },
    )
    env = _make_env(tmp_path, monkeypatch, gateway=gateway)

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

        async def call_project(project_id, fn):
            assert project_id == "proj-1"
            return await fn(sdk)

        adapter = ManagementAdapter(tmp_path / "profile", {"proj-1": project_root}, call_project)
        dispatch = SimpleNamespace(management=adapter, projects={"proj-1": project_root}, project_ids=lambda: ["proj-1"])
        bind_actions(dispatch, asyncio.get_running_loop())
        try:
            described = await asyncio.to_thread(execute_action, "describe", {"action": "platform_overview"})
            assert described["action"] == "platform_overview"
            assert described.get("governed", False) is False

            result = await asyncio.to_thread(
                execute_action,
                "platform_overview",
                {"project_id": "proj-1", "sections": ["freshness"]},
            )
            assert result["projectId"] == "proj-1"
            assert result["sections"] == ["freshness"]
            assert result["freshness"]["verdict"] == "fresh"
            assert result["untrustedContent"] is True
            # Default bind succeeded with platform:overview:read automatically
            assert OVERVIEW_SCOPE in sdk._state["management"]["scopes"]
        finally:
            unbind_actions(dispatch)
