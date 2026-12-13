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
from core.web.services.external_management.contracts import (
    DEFAULT_READ_SCOPES,
    EXPLICIT_UPGRADE_SCOPES,
    SCOPES,
)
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
                "assistantHost": {"current": True, "action": "none"},
            },
        },
    )
    scene_events = [
        {
            "eventCode": "llm.invoke.failed",
            "provider": "openai",
            "timestamp": now - timedelta(hours=1),
            "severity": "error",
        },
        {
            "eventCode": "llm.invoke.failed",
            "provider": "openai",
            "timestamp": now - timedelta(hours=2),
            "severity": "error",
        },
        {
            "eventCode": "lifecycle.restart_failed",
            "provider": "",
            "timestamp": now - timedelta(hours=3),
            "severity": "error",
        },
        {
            "eventCode": "dispatch.timeout",
            "provider": "",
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
    assert data["freshness"]["layers"]["assistantHost"]["current"] is True
    assert data["freshness"]["layers"]["assistantHost"]["action"] == "none"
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


# --- R3: a binding created before platform:overview:read existed -------------

_PRE_OVERVIEW_DEFAULT_SCOPES = sorted(set(_MANAGEMENT_SCOPES) - {OVERVIEW_SCOPE})
_LEGACY_PRE_PIN_SCOPES = sorted(["agents:avatar", "agents:create", "agents:read", "agents:update",
    "platform:describe", "sessions:read", "teams:read", "teams:run"])


def _bare_service(tmp_path: Path, gateway):
    return ManagementService(
        tmp_path / "management",
        identity=lambda: TargetIdentity(dict(BINDING), "canonical-authority"),
        native=gateway,
    )


def test_pre_existing_binding_gains_overview_scope_on_bind_refresh(tmp_path: Path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    gateway, _ = _make_gateway(project_root)
    service = _bare_service(tmp_path, gateway)
    monkeypatch.setattr(route, "_SERVICE", service)
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    # Replicate a binding created before the overview scope existed.
    grant = service.bind({"client_id": "legacy-assistant-client", "expected_binding": dict(BINDING),
        "scopes": list(_PRE_OVERVIEW_DEFAULT_SCOPES)})
    headers = {CONTROL_TOKEN_HEADER: get_control_token(), route.SUBJECT_HEADER: grant["subject_id"],
        route.CAPABILITY_HEADER: grant["subject_capability"]}
    with TestClient(app) as client:
        denied = client.get(f"{PREFIX}/platform/overview", headers=headers)
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "SCOPE_DENIED"

    # Bind refresh with the SAME old scope list (a client that does not know
    # the new scope) tops up the default read on the server, durably, without
    # any authorization_upgrade.
    refreshed = service.bind({"client_id": "legacy-assistant-client", "expected_binding": dict(BINDING),
        "scopes": list(_PRE_OVERVIEW_DEFAULT_SCOPES)})
    assert refreshed["subject_id"] == grant["subject_id"]
    assert OVERVIEW_SCOPE in refreshed["scopes"]
    persisted = service.store.read(service.store.path("subjects", grant["subject_id"]))
    assert OVERVIEW_SCOPE in persisted["scopes"]
    with TestClient(app) as client:
        ok = client.get(f"{PREFIX}/platform/overview", headers=headers)
    assert ok.status_code == 200 and ok.json()["untrustedContent"] is True


def test_bind_refresh_never_adds_writes_explicit_or_reduced_scopes(tmp_path: Path):
    gateway, _ = _make_gateway(tmp_path / "project")
    gateway.project_root.mkdir()
    service = _bare_service(tmp_path, gateway)
    from core.web.services.external_management.service import ManagementError

    # A pre-pin legacy subject gains only default reads, never writes.
    grant = service.bind({"client_id": "old-eight-client", "expected_binding": dict(BINDING),
        "scopes": list(_LEGACY_PRE_PIN_SCOPES)})
    refreshed = service.bind({"client_id": "old-eight-client", "expected_binding": dict(BINDING),
        "scopes": list(_LEGACY_PRE_PIN_SCOPES)})
    assert set(refreshed["scopes"]) == set(_LEGACY_PRE_PIN_SCOPES) | DEFAULT_READ_SCOPES
    persisted = service.store.read(service.store.path("subjects", grant["subject_id"]))
    # No write scope outside the originally granted set was added.
    assert not {"agents:archive", "sessions:pin"} & set(persisted["scopes"])
    assert persisted["scopes"] == refreshed["scopes"]

    # Explicit-upgrade scopes are rejected on refresh.
    with pytest.raises(ManagementError) as escalated:
        service.bind({"client_id": "old-eight-client", "expected_binding": dict(BINDING),
            "scopes": sorted(set(_LEGACY_PRE_PIN_SCOPES) | {"operations:read"})})
    assert escalated.value.code == "SUBJECT_GRANT_CONFLICT"

    # Shrinking a granted write is still a conflict.
    with pytest.raises(ManagementError) as narrowed:
        service.bind({"client_id": "old-eight-client", "expected_binding": dict(BINDING),
            "scopes": sorted(set(_LEGACY_PRE_PIN_SCOPES) - {"agents:create"})})
    assert narrowed.value.code == "SUBJECT_GRANT_CONFLICT"

    # A default read the operator explicitly reduced is never re-added.
    reduced = {**persisted, "scopes": sorted(set(persisted["scopes"]) - {"rooms:read"}),
        "scopeReductions": {"proof-1": {"receipt": {"authorization": {
            "subjectId": grant["subject_id"], "previousScopes": persisted["scopes"],
            "removedScopes": ["rooms:read"], "scopes": sorted(set(persisted["scopes"]) - {"rooms:read"}),
            "grantRevision": 1, "revoked": False}}}}}
    service.store.write(service.store.path("subjects", grant["subject_id"]), reduced)
    after = service.bind({"client_id": "old-eight-client", "expected_binding": dict(BINDING),
        "scopes": list(_LEGACY_PRE_PIN_SCOPES)})
    assert "rooms:read" not in after["scopes"]
    assert OVERVIEW_SCOPE in after["scopes"]


@pytest.mark.anyio
async def test_sdk_bind_refresh_saves_server_default_read_topup(tmp_path: Path, monkeypatch):
    sdk = ManagedAgentBackendClient(tmp_path, state_path=tmp_path / "s.json")
    binding = dict(BINDING)
    sdk._state["management"] = {"clientId": "legacy_client_1234567890", "binding": binding,
        "subjectId": "ops-1234567890abcdef", "capability": "a" * 48,
        "scopes": list(_PRE_OVERVIEW_DEFAULT_SCOPES)}
    requested_sentinel = {}

    async def request(method, route_path, **kwargs):
        if route_path.endswith("/binding"):
            return {"protocolVersion": 1, "binding": binding}
        body = kwargs["json_payload"]
        requested_sentinel["scopes"] = body["scopes"]
        # The server tops up exactly the default read; the client must accept it.
        return {"protocolVersion": 1, "binding": binding,
            "scopes": sorted(set(body["scopes"]) | {OVERVIEW_SCOPE}),
            "subject_id": sdk._state["management"]["subjectId"],
            "subject_capability": sdk._state["management"]["capability"]}

    monkeypatch.setattr(sdk, "_request_json", request)
    grant = await sdk._management_grant(require_existing=True)
    assert requested_sentinel["scopes"] == _PRE_OVERVIEW_DEFAULT_SCOPES  # client never widens on its own
    assert OVERVIEW_SCOPE in grant["scopes"]
    assert sdk._state["management"]["scopes"] == grant["scopes"]


# --- R2: single-entry short-TTL cache for the scene event scan ---------------


def test_scene_event_scan_cache_hits_within_ttl_and_keys_by_window(tmp_path: Path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    calls = []
    payload = {"available": True, "scenesScanned": 2,
        "events": [{"eventCode": "llm.invoke.failed", "severity": "error",
            "timestamp": datetime(2026, 12, 1, 11, 0, 0, tzinfo=timezone.utc), "provider": "openai"}]}

    def fake_reader(root, *, since, max_scenes, max_events_per_scene):
        calls.append((str(root), since.isoformat(), max_scenes, max_events_per_scene))
        return dict(payload)

    from core.web.services import runtime_scene_service

    monkeypatch.setattr(runtime_scene_service, "read_recent_scene_events", fake_reader)
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    overview_mod._SCENE_EVENT_CACHE.clear()

    first = overview_mod._scan_scene_events(project_root, max_hours=24, now=now)
    # Consecutive calls within the 3s TTL hit even as wall-clock ``now`` advances.
    second = overview_mod._scan_scene_events(
        project_root,
        max_hours=24,
        now=now + timedelta(milliseconds=250),
    )
    assert len(calls) == 1  # second call within TTL reuses the cached scan
    assert first == second and first[2] is True

    # A different time window misses the single-entry cache.
    overview_mod._scan_scene_events(project_root, max_hours=48, now=now)
    assert len(calls) == 2
    assert calls[1][1] != calls[0][1]

    # After the TTL expires the scan runs again.
    real_monotonic = overview_mod.time.monotonic
    monkeypatch.setattr(overview_mod.time, "monotonic", lambda: real_monotonic() + 5)
    overview_mod._scan_scene_events(project_root, max_hours=24, now=now)
    assert len(calls) == 3


def test_collect_sessions_count_uses_single_status_aggregate_query(tmp_path: Path, monkeypatch):
    from core.chat.conversation_store.repository import SessionDao
    from core.web.services import session_service
    from core.web.services.session import directory_runtime

    project_root = (tmp_path / "project").resolve()
    project_root.mkdir()
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            """
            CREATE TABLE sessions (
                session_id TEXT PRIMARY KEY,
                status TEXT,
                archived_at_ms INTEGER,
                hidden_from_index INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.executemany(
            "INSERT INTO sessions VALUES (?, ?, ?, ?)",
            [
                ("s1", "running", None, 0),
                ("s2", "queued", None, 0),
                ("s3", "failed", None, 0),
                ("s4", "failed_runtime", None, 1),  # hidden non-archived still counted
                ("s5", "ready", None, 0),
                ("s6", "needs_continue", None, 0),
                ("s7", "failed", 1700000000000, 0),  # archived excluded
            ],
        )

        class _Repo:
            def count_directory_by_status(self, *, include_hidden: bool = False):
                return SessionDao(conn).count_directory_by_status(include_hidden=include_hidden)

            def list_directory_page(self, **_kw):
                raise AssertionError("pagination must not be called")

        monkeypatch.setattr(directory_runtime, "get_open_directory_store", lambda: SimpleNamespace(repository=_Repo()))
        monkeypatch.setattr(directory_runtime, "directory_store_project_root", lambda: project_root)
        monkeypatch.setattr(
            session_service,
            "read_session_runtime_inventory",
            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("runtime inventory must not be called")),
        )

        # Verify DAO exclude-hidden option directly as well.
        assert SessionDao(conn).count_directory_by_status(include_hidden=False)["failed"] == 1
        assert "failed_runtime" not in SessionDao(conn).count_directory_by_status(include_hidden=False)

        result = overview_mod._collect_sessions_count(project_root)
        assert result == {
            "available": True,
            "total": 6,
            "byStatus": {"running": 1, "queued": 1, "failed": 2, "ready": 1, "other": 1},
        }
    finally:
        conn.close()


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
        from core.assistant_runtime.dispatch import DispatchService

        async def healthy():
            return {"status": "healthy"}

        monkeypatch.setattr(sdk, "diagnostics", healthy)
        dispatch = DispatchService(tmp_path / "profile", {"proj-1": project_root}, client_factory=lambda *a, **k: sdk)
        dispatch.management = adapter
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

            monkeypatch.setattr(overview_mod, "_collect_active_operations_count", lambda gateway: {
                "available": True, "total": 3, "partial": False, "incompleteKinds": [],
                "byKind": {"team_run": 3}, "attentionByKind": {"team_run": 1}})
            page = await asyncio.to_thread(execute_action, "projects", {"include_overview": True})
            summary = page["projects"][0]["overview"]
            assert summary["attentionByKind"] == {"team_run": 1} and summary["activeOperations"] == 3
            assert len(json.dumps(page, ensure_ascii=False)) < ACTION_RESULT_MODEL_CHARS
        finally:
            unbind_actions(dispatch)


def test_collect_freshness_projects_assistant_host_layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The freshness projection whitelists the assistantHost layer verbatim."""
    from core.web.services import code_freshness as freshness_mod

    raw = {
        "verdict": "backend_behind",
        "requiredAction": "reload_assistant_host",
        "layers": {
            "frontend": {"current": True, "action": "none"},
            "backend": {"current": True, "action": "none"},
            "desktopShell": {"current": True, "action": "none"},
            "assistantHost": {"current": False, "action": "reload_assistant_host"},
        },
    }
    monkeypatch.setattr(freshness_mod, "resolve_code_freshness", lambda *, project_root: raw)

    overview = overview_mod._collect_freshness(tmp_path)

    assert overview["status"] == "available"
    assert overview["requiredAction"] == "reload_assistant_host"
    assert overview["layers"]["assistantHost"] == {"current": False, "action": "reload_assistant_host"}


def test_platform_followup_scene_failure_stays_unavailable_in_cache(tmp_path, monkeypatch):
    from core.web.services import runtime_scene_service

    def fail(*args, **kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(runtime_scene_service, "read_recent_scene_events", fail)
    for _ in range(2):
        assert overview_mod._scan_scene_events(tmp_path, max_hours=24, now=overview_mod._utcnow()) == ([], 0, False)


def test_platform_followup_overview_reports_gaps_and_attention_without_identities(tmp_path, monkeypatch):
    from core.web.services import session_service
    from core.web.services.external_management import runtime_operations

    def inventory(root, *, max_rows, include_journal):
        assert include_journal is False
        return {"sourceCoverage": [
            {"source": "running_controller", "state": "available", "complete": True},
            {"source": "scheduler", "state": "unavailable", "complete": False},
            {"source": "persisted_queue", "state": "available", "complete": True}],
            "turns": [{"status": "running"}], "queues": [{"status": "blocked", "sessionId": "private-id"}]}

    def snapshot(gateway, kind):
        states = {"external_task": ["succeeded", "awaiting_approval"], "research_run": ["archived", "waiting_human"],
                  "self_evolution_run": ["done"], "runtime_task": ["idle", "unknown", "closed"]}
        full = kind != "runtime_task"
        return [{"status": s} for s in states.get(kind, [])], {
            "source": kind, "state": "available" if full else "partial", "complete": full}

    monkeypatch.setattr(session_service, "read_session_runtime_inventory", inventory)
    monkeypatch.setattr(runtime_operations, "_snapshot", snapshot)
    gateway, _ = _make_gateway(tmp_path)
    result = gateway.read_platform_overview(PlatformOverviewQuery(sections=["inventory"]))
    ops = result["inventory"]["activeOperations"]
    assert ops["partial"] and ops["total"] == 4
    assert set(ops["incompleteKinds"]) == {"session_turn", "runtime_task"}
    assert ops["attentionByKind"] == {"session_queue": 1, "external_task": 1, "research_run": 1}
    assert "private-id" not in json.dumps(result)
    assert any("session_turn" in s and "runtime_task" in s for s in result["anomalies"])
    assert any("3 项" in s and "待跟进" in s for s in result["anomalies"])


def test_platform_followup_stable_pages_when_resource_ids_repeat(tmp_path, monkeypatch):
    from core.web.services.external_management import runtime_operations

    rows = [{"kind": "session_queue", "resourceId": "q", "sessionId": sid, "teamId": "", "flowId": "",
             "status": "blocked"} for sid in ("a", "b")]
    monkeypatch.setattr(runtime_operations, "_snapshot", lambda gateway, kind: (
        list(rows), {"source": kind, "state": "available", "complete": True}))
    gateway, _ = _make_gateway(tmp_path)
    query = {"kind": "session_queue", "limit": 1}
    first = runtime_operations.read_operations(gateway, query)
    rows.reverse()
    second = runtime_operations.read_operations(gateway, dict(query, offset=1, expected_snapshot=first["snapshot"]))
    assert {page["operations"][0]["sessionId"] for page in (first, second)} == {"a", "b"}
