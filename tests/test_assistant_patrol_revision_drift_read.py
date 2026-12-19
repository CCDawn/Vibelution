"""Tests for revision-drift-tolerated patrol read-only runtime queries."""
from __future__ import annotations

import asyncio
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.assistant_runtime import runtime_watch
from core.assistant_runtime.dispatch import DispatchError, DispatchService
from core.assistant_runtime.local_project_client import LocalAssistantBackendClient
from core.assistant_runtime.runtime_watch import RuntimeWatchObserver, _digest
from core.external_agent.backend_client import (
    BackendClientError,
    ManagedAgentBackendClient,
)
from core.external_agent.contracts import API_PROTOCOL_VERSION, SERVER_VERSION


_BINDING = {"projectId": "proj-1", "instanceId": "inst-1"}
_LAUNCHER_CAPABILITY = "launcher-cap-" + "a" * 32


def _write_runtime_state(
    root: Path,
    *,
    checkout_rev: str | None = "rev-1",
    launcher_rev: str | None = "rev-1",
    url: str = "http://127.0.0.1:8123",
) -> None:
    git_dir = root / ".git"
    git_dir.mkdir(parents=True, exist_ok=True)
    head_path = git_dir / "HEAD"
    if checkout_rev is None:
        if head_path.exists():
            head_path.unlink()
    else:
        head_path.write_text(f"{checkout_rev}\n", encoding="utf-8")
    state_path = root / ".runtime" / "launcher" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "url": url,
        "runtimeProjectRoot": str(root.resolve()),
    }
    if launcher_rev is not None:
        payload["runtimeSourceCommit"] = launcher_rev
    state_path.write_text(json.dumps(payload), encoding="utf-8")


def _seed_management_state(state_path: Path, project_root: Path) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schemaVersion": 1,
        "projectRoot": str(project_root.resolve()),
        "tasks": {},
        "requests": {},
        "management": {
            "clientId": "client-patrol-drift-1234567890",
            "binding": dict(_BINDING),
            "subjectId": "ops-patrol1234567890",
            "capability": "cap-patrol-" + "a" * 32,
            "scopes": ["operations:read"],
        },
    }
    state_path.write_text(json.dumps(payload), encoding="utf-8")


def _operation(
    kind: str = "external_task",
    resource_id: str = "external-1",
    status: str = "failed",
    revision: str = "1",
) -> dict[str, Any]:
    return {
        "kind": kind,
        "resourceId": resource_id,
        "status": status,
        "revision": revision,
        "agentId": "",
        "sessionId": "session-1" if kind in {"session_turn", "session_queue"} else "",
        "teamId": "team-1" if kind in {"team_run", "research_run"} else "",
        "flowId": "flow-1" if kind in {"team_run", "research_run"} else "",
        "commands": [],
    }


def _make_transport(
    project_root: Path,
    calls: list[httpx.Request],
    state: dict[str, Any],
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path == "/api/control-token":
            return httpx.Response(
                200,
                json={
                    "header": "X-Vibelution-Control-Token",
                    "controlToken": state.get("control_token", "control-1"),
                },
            )
        if path == "/api/v1/external-agent/info":
            return httpx.Response(
                200,
                json={
                    "apiProtocolVersion": state.get("api_protocol_version", API_PROTOCOL_VERSION),
                    "serverVersion": state.get("server_version", SERVER_VERSION),
                    "projectRoot": str(state.get("project_root", project_root).resolve()),
                    "runtimeSourceRevision": state.get("info_rev", "rev-1"),
                },
            )
        if path in {"/api/v1/external-agent/agents", "/api/local-assistant/v1/external-agent/agents"}:
            return httpx.Response(200, json={"status": "ok", "agents": []})
        if path == "/api/v1/launcher-assistant-management/binding":
            return httpx.Response(
                200,
                json={"protocolVersion": 1, "binding": dict(_BINDING)},
            )
        if path == "/api/v1/launcher-assistant-management/subjects/bind":
            return httpx.Response(
                200,
                json={
                    "protocolVersion": 1,
                    "binding": dict(_BINDING),
                    "subject_id": "ops-patrol1234567890",
                    "subject_capability": "cap-patrol-" + "a" * 32,
                    "scopes": ["operations:read"],
                },
            )
        if path == "/api/v1/launcher-assistant-management/runtime/inventory":
            kind = request.url.params.get("kind", "external_task")
            offset = int(request.url.params.get("offset", "0"))
            limit = int(request.url.params.get("limit", "3"))
            rows = deepcopy(state.get("operations", {}).get(kind, []))
            snapshot = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
            end = min(offset + limit, len(rows))
            return httpx.Response(
                200,
                json={
                    "untrustedContent": True,
                    "snapshot": snapshot,
                    "operations": rows[offset:end],
                    "offset": offset,
                    "total": len(rows),
                    "nextOffset": end if end < len(rows) else None,
                    "coverage": [
                        {
                            "source": kind,
                            "state": "available",
                            "complete": True,
                            "details": [],
                        }
                    ],
                    "complete": True,
                },
            )
        if path == "/api/v1/launcher-assistant-management/runtime/item":
            kind = request.url.params.get("kind", "external_task")
            resource_id = request.url.params.get("resource_id", "")
            rows = deepcopy(state.get("operations", {}).get(kind, []))
            match = next(row for row in rows if row["resourceId"] == resource_id)
            return httpx.Response(
                200,
                json={
                    "untrustedContent": True,
                    "operation": match,
                },
            )
        return httpx.Response(404, json={"detail": {"code": "NOT_FOUND", "message": path}})

    return httpx.MockTransport(handler)


@pytest.mark.anyio
async def test_allow_revision_drift_only_admits_explicit_patrol_runtime_reads_and_records_short_revisions(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "repo"
    project_root.mkdir()
    checkout_rev = "abcdef1234567890fedcba"
    running_rev = "1111222233334444555566"
    _write_runtime_state(project_root, checkout_rev=checkout_rev, launcher_rev=running_rev)
    state_path = tmp_path / "adapter-state.json"
    _seed_management_state(state_path, project_root)

    calls: list[httpx.Request] = []
    op = _operation(kind="external_task", resource_id="external-1", status="failed")
    transport = _make_transport(
        project_root,
        calls,
        {"info_rev": running_rev, "operations": {"external_task": [op]}},
    )

    for client in (
        ManagedAgentBackendClient(project_root, state_path=state_path, transport=transport),
        LocalAssistantBackendClient(
            project_root,
            capability=_LAUNCHER_CAPABILITY,
            state_path=state_path,
            transport=transport,
        ),
    ):
        listed = await client.management_runtime(
            "list",
            kind="external_task",
            state="all",
            offset=0,
            limit=3,
            allow_revision_drift=True,
        )
        assert [row["resourceId"] for row in listed["operations"]] == ["external-1"]
        assert client.revision_drift == {
            "checkout": "abcdef123456",
            "info": "111122223333",
            "launcher": "111122223333",
        }
        detail = await client.management_runtime(
            "get",
            kind="external_task",
            resource_id="external-1",
            allow_revision_drift=True,
        )
        assert detail["operation"]["resourceId"] == "external-1"
        assert client._verified is False

    assert all(req.method == "GET" for req in calls)


@pytest.mark.anyio
async def test_non_patrol_and_write_paths_still_reject_same_revision_drift(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    project_root.mkdir()
    _write_runtime_state(project_root, checkout_rev="rev-2", launcher_rev="rev-1")
    state_path = tmp_path / "adapter-state.json"
    _seed_management_state(state_path, project_root)

    calls: list[httpx.Request] = []
    transport = _make_transport(
        project_root,
        calls,
        {"info_rev": "rev-1", "operations": {"external_task": [_operation()]}},
    )
    client = ManagedAgentBackendClient(project_root, state_path=state_path, transport=transport)

    for coro in (
        client.management_runtime("list", kind="external_task", state="all", offset=0, limit=3),
        client.list_agents(),
        client.diagnostics(),
        client.management_action(
            action="session_pin",
            request_id="pin-1",
            parameters={"session_id": "session-1", "pinned": True},
        ),
        # Non-GET methods and requests with a JSON body must ignore allow_revision_drift.
        client._request_json(
            "POST",
            "/api/v1/launcher-assistant-management/actions/session_pin",
            json_payload={"session_id": "session-1"},
            allow_revision_drift=True,
        ),
        client._request_json(
            "DELETE",
            "/api/v1/external-agent/agents",
            allow_revision_drift=True,
        ),
        client._request_json(
            "GET",
            "/api/v1/external-agent/agents",
            json_payload={"unexpected": True},
            allow_revision_drift=True,
        ),
    ):
        with pytest.raises(BackendClientError) as exc_info:
            await coro
        assert exc_info.value.code == "RUNTIME_IDENTITY_MISMATCH"
        assert exc_info.value.reason == "runtime_revision_mismatch"

    assert all(
        req.url.path in {"/api/control-token", "/api/v1/external-agent/info"}
        for req in calls
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "case",
    [
        "launcher_info_mismatch",
        "missing_checkout",
        "missing_launcher",
        "missing_info",
        "protocol_mismatch",
        "server_version_mismatch",
        "project_root_mismatch",
    ],
)
async def test_allow_revision_drift_still_rejects_hard_identity_mismatches(
    tmp_path: Path,
    case: str,
) -> None:
    project_root = tmp_path / "repo"
    other_root = tmp_path / "other"
    project_root.mkdir()
    other_root.mkdir()

    checkout_rev: str | None = "rev-2"
    launcher_rev: str | None = "rev-1"
    state: dict[str, Any] = {"info_rev": "rev-1", "operations": {"external_task": [_operation()]}}

    if case == "launcher_info_mismatch":
        launcher_rev = "rev-launcher"
        state["info_rev"] = "rev-info"
    elif case == "missing_checkout":
        checkout_rev = None
    elif case == "missing_launcher":
        launcher_rev = None
    elif case == "missing_info":
        state["info_rev"] = ""
    elif case == "protocol_mismatch":
        state["api_protocol_version"] = "0.9"
    elif case == "server_version_mismatch":
        state["server_version"] = "0.2.0"
    elif case == "project_root_mismatch":
        state["project_root"] = other_root

    _write_runtime_state(project_root, checkout_rev=checkout_rev, launcher_rev=launcher_rev)
    state_path = tmp_path / "adapter-state.json"
    _seed_management_state(state_path, project_root)
    calls: list[httpx.Request] = []
    client = ManagedAgentBackendClient(
        project_root,
        state_path=state_path,
        transport=_make_transport(project_root, calls, state),
    )

    with pytest.raises(BackendClientError) as exc_info:
        await client.management_runtime(
            "list",
            kind="external_task",
            state="all",
            offset=0,
            limit=3,
            allow_revision_drift=True,
        )
    assert exc_info.value.code == "RUNTIME_IDENTITY_MISMATCH"
    assert client.revision_drift is None
    assert not any("/runtime/" in req.url.path for req in calls)


@pytest.mark.anyio
async def test_drift_and_strict_verification_caches_do_not_contaminate_each_other(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "repo"
    project_root.mkdir()
    state_path = tmp_path / "adapter-state.json"
    _seed_management_state(state_path, project_root)

    # Part A: drift-tolerated read must never make subsequent strict calls pass.
    _write_runtime_state(project_root, checkout_rev="rev-2", launcher_rev="rev-1")
    calls_a: list[httpx.Request] = []
    backend_a: dict[str, Any] = {"info_rev": "rev-1", "operations": {"external_task": [_operation()]}}
    client_a = ManagedAgentBackendClient(
        project_root,
        state_path=state_path,
        transport=_make_transport(project_root, calls_a, backend_a),
    )
    await client_a.management_runtime(
        "list", kind="external_task", state="all", offset=0, limit=3, allow_revision_drift=True
    )
    assert client_a._verified is False
    assert client_a.revision_drift == {"checkout": "rev-2", "info": "rev-1", "launcher": "rev-1"}

    with pytest.raises(BackendClientError) as strict_list:
        await client_a.list_agents()
    assert strict_list.value.code == "RUNTIME_IDENTITY_MISMATCH"

    with pytest.raises(BackendClientError) as strict_runtime:
        await client_a.management_runtime("list", kind="external_task", state="all", offset=0, limit=3)
    assert strict_runtime.value.code == "RUNTIME_IDENTITY_MISMATCH"

    # Drift cache survives strict rejection, and clears once backend restarts to rev-2.
    await client_a.management_runtime(
        "list", kind="external_task", state="all", offset=0, limit=3, allow_revision_drift=True
    )
    assert client_a.revision_drift == {"checkout": "rev-2", "info": "rev-1", "launcher": "rev-1"}

    _write_runtime_state(project_root, checkout_rev="rev-2", launcher_rev="rev-2")
    backend_a["info_rev"] = "rev-2"
    await client_a.management_runtime(
        "list", kind="external_task", state="all", offset=0, limit=3, allow_revision_drift=True
    )
    assert client_a.revision_drift is None
    assert client_a._verified is True
    assert (await client_a.list_agents())["status"] == "ok"

    # Part B: prior strict cache must not hide newly introduced checkout drift.
    _write_runtime_state(project_root, checkout_rev="rev-1", launcher_rev="rev-1")
    calls_b: list[httpx.Request] = []
    backend_b: dict[str, Any] = {"info_rev": "rev-1", "operations": {"external_task": [_operation()]}}
    client_b = ManagedAgentBackendClient(
        project_root,
        state_path=state_path,
        transport=_make_transport(project_root, calls_b, backend_b),
    )
    assert (await client_b.list_agents())["status"] == "ok"
    assert client_b._verified is True
    assert client_b.revision_drift is None

    (project_root / ".git" / "HEAD").write_text("rev-3\n", encoding="utf-8")
    await client_b.management_runtime(
        "list", kind="external_task", state="all", offset=0, limit=3, allow_revision_drift=True
    )
    assert client_b._verified is False
    assert client_b.revision_drift == {"checkout": "rev-3", "info": "rev-1", "launcher": "rev-1"}

    with pytest.raises(BackendClientError) as strict_after_drift:
        await client_b.list_agents()
    assert strict_after_drift.value.code == "RUNTIME_IDENTITY_MISMATCH"


@pytest.mark.anyio
async def test_unbound_client_under_revision_drift_never_mints_subject(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    project_root.mkdir()
    _write_runtime_state(project_root, checkout_rev="rev-2", launcher_rev="rev-1")
    state_path = tmp_path / "empty-state.json"

    calls: list[httpx.Request] = []
    client = ManagedAgentBackendClient(
        project_root,
        state_path=state_path,
        transport=_make_transport(
            project_root,
            calls,
            {"info_rev": "rev-1", "operations": {"external_task": [_operation()]}},
        ),
    )
    with pytest.raises(BackendClientError) as exc_info:
        await client.management_runtime(
            "list", kind="external_task", state="all", offset=0, limit=3, allow_revision_drift=True
        )
    assert exc_info.value.code == "RUNTIME_IDENTITY_MISMATCH"
    assert not any(req.method == "POST" for req in calls)


@pytest.mark.anyio
async def test_dispatch_management_and_runtime_watch_read_through_drift_expose_status_and_clear_on_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    profile_root = tmp_path / "profile"
    project_root = tmp_path / "project-a"
    profile_root.mkdir()
    project_root.mkdir()

    checkout_rev = "aaaa1111222233334444"
    running_rev = "bbbb4444555566667777"
    _write_runtime_state(project_root, checkout_rev=checkout_rev, launcher_rev=running_rev)

    calls: list[httpx.Request] = []
    backend_state: dict[str, Any] = {
        "info_rev": running_rev,
        "operations": {
            "external_task": [_operation(kind="external_task", resource_id="ext-drift-1", status="failed")]
        },
    }
    transport = _make_transport(project_root, calls, backend_state)

    def client_factory(root: Path, *, state_path: Path | None = None) -> LocalAssistantBackendClient:
        return LocalAssistantBackendClient(
            root,
            capability=_LAUNCHER_CAPABILITY,
            state_path=state_path,
            transport=transport,
        )

    dispatch = DispatchService(profile_root, {"project-a": project_root}, client_factory=client_factory)
    _seed_management_state(dispatch._credential_path("project-a", project_root), project_root)
    observer = RuntimeWatchObserver(dispatch, profile_root)

    # Patrol read succeeds under revision drift and exposes backendCodeLagging + short revisions.
    events = await observer.refresh(now=10000.0)
    assert any(event["resourceId"] == "ext-drift-1" and event["issue"] == "terminal" for event in events)
    assert observer.status["state"] == "ready"
    assert observer.status["backendCodeLagging"] is True
    assert observer.status["revisionDrift"] == {
        "project-a": {
            "checkout": "aaaa11112222",
            "info": "bbbb44445555",
            "launcher": "bbbb44445555",
        }
    }
    assert "project-a" not in dispatch._active_project_clients

    # Ordinary non-patrol reads and writes through the same DispatchService stay blocked.
    with pytest.raises(DispatchError) as direct_runtime:
        await dispatch.management.runtime(
            "project-a", "list", kind="external_task", state="all", offset=0, limit=3
        )
    assert direct_runtime.value.code == "RUNTIME_IDENTITY_MISMATCH"

    with pytest.raises(DispatchError) as discover_err:
        await dispatch.discover("project-a")
    assert discover_err.value.code == "RUNTIME_IDENTITY_MISMATCH"

    with pytest.raises(DispatchError) as non_patrol_flag:
        await dispatch._call(
            "project-a",
            lambda client: client.list_agents(),
            operation="management.invoke",
            allow_revision_drift=True,
        )
    assert non_patrol_flag.value.code == "RUNTIME_IDENTITY_MISMATCH"

    # Once backend restarts to checkout_rev, drift status clears automatically.
    _write_runtime_state(project_root, checkout_rev=checkout_rev, launcher_rev=checkout_rev)
    backend_state["info_rev"] = checkout_rev
    await observer.refresh(now=10010.0)
    assert observer.status["state"] == "ready"
    assert observer.status["backendCodeLagging"] is False
    assert "revisionDrift" not in observer.status

    recovered_page = await dispatch.management.runtime(
        "project-a", "list", kind="external_task", state="all", offset=0, limit=3
    )
    assert [row["resourceId"] for row in recovered_page["operations"]] == ["ext-drift-1"]


@pytest.mark.anyio
async def test_runtime_watch_non_tolerated_identity_mismatch_still_denies_reads_and_clears_lag_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    profile_root = tmp_path / "profile"
    project_root = tmp_path / "project-a"
    profile_root.mkdir()
    project_root.mkdir()

    _write_runtime_state(project_root, checkout_rev="rev-2", launcher_rev="rev-1")
    calls: list[httpx.Request] = []
    backend_state: dict[str, Any] = {
        "info_rev": "rev-1",
        "operations": {
            "external_task": [_operation(kind="external_task", resource_id="ext-1", status="failed")]
        },
    }
    transport = _make_transport(project_root, calls, backend_state)
    dispatch = DispatchService(
        profile_root,
        {"project-a": project_root},
        client_factory=lambda root, *, state_path=None: LocalAssistantBackendClient(
            root,
            capability=_LAUNCHER_CAPABILITY,
            state_path=state_path,
            transport=transport,
        ),
    )
    _seed_management_state(dispatch._credential_path("project-a", project_root), project_root)
    observer = RuntimeWatchObserver(dispatch, profile_root)

    first_events = await observer.refresh(now=10000.0)
    assert len(first_events) == 1
    assert observer.current(first_events[0])
    assert observer.status["backendCodeLagging"] is True

    # Introduce a hard identity mismatch (serverVersion changed): patrol must deny reads.
    backend_state["server_version"] = "0.2.0"
    assert await observer.refresh(now=10020.0) == []
    assert not observer.current(first_events[0])
    assert observer.status["state"] == "partial"
    assert observer.status["backendCodeLagging"] is False
    assert "revisionDrift" not in observer.status
    ext_source = observer._state["sources"][_digest(["project-a", "external_task"])]
    assert ext_source["coverage"] == "unavailable"
    assert ext_source["lastErrorCode"] == "RUNTIME_IDENTITY_MISMATCH"


def test_runtime_watch_passes_drift_flag_for_list_and_get_and_tracks_multiple_projects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime_watch, "_CALLS", 2 * (len(runtime_watch.KINDS) + 1))

    class StubDriftManagement:
        def __init__(self) -> None:
            self.drift: dict[str, dict[str, str] | None] = {
                "project-a": {
                    "checkout": "rev\\bad abcdef1234567890",
                    "info": "1111222233334444",
                    "launcher": "1111222233334444",
                },
                "project-b": None,
            }
            self.calls: list[tuple[str, str, bool, dict[str, Any]]] = []
            self.requests: dict[str, list[dict[str, str]]] = {
                "project-a": [{"projectId": "project-a", "action": "runtime_command", "requestId": "cmd-1"}],
                "project-b": [],
            }

        def runtime_revision_drift(self, project_id: str) -> dict[str, str] | None:
            value = self.drift.get(project_id)
            return dict(value) if isinstance(value, dict) else None

        async def runtime(
            self,
            project: str,
            mode: str,
            *,
            allow_revision_drift: bool = False,
            **query: Any,
        ) -> dict[str, Any]:
            self.calls.append((project, mode, allow_revision_drift, deepcopy(query)))
            if mode == "get":
                return {
                    "projectId": project,
                    "operation": _operation(kind=query["kind"], resource_id=query["resource_id"], status="cancelled"),
                }
            rows = []
            snapshot = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
            return {
                "projectId": project,
                "operations": rows,
                "offset": query["offset"],
                "total": 0,
                "nextOffset": None,
                "snapshot": snapshot,
                "coverage": [{"source": query["kind"], "state": "available", "complete": True}],
                "complete": True,
            }

        def list_requests(self, *, project_id: str, action: str, offset: int, limit: int) -> dict[str, Any]:
            rows = self.requests.get(project_id, [])[offset:offset + limit]
            end = offset + len(rows)
            total = len(self.requests.get(project_id, []))
            return {"requests": rows, "offset": offset, "total": total, "nextOffset": end if end < total else None}

        async def receipt(self, project: str, *, action: str, request_id: str) -> dict[str, Any]:
            return {
                "projectId": project,
                "action": action,
                "requestId": request_id,
                "verified": True,
                "status": "completed",
                "operation": {
                    "operation": _operation(kind="external_task", resource_id="ext-cmd", status="running"),
                    "command": "stop",
                    "accepted": True,
                    "stopRequested": True,
                },
            }

    class StubDispatch:
        def __init__(self, root: Path) -> None:
            self.root = root
            self.management = StubDriftManagement()

        def project_ids(self) -> tuple[str, ...]:
            return ("project-a", "project-b")

        def _project_read_binding(self, project: str) -> tuple[int, Path]:
            return (1, self.root / project)

    dispatch = StubDispatch(tmp_path)
    observer = RuntimeWatchObserver(dispatch, tmp_path)

    asyncio.run(observer.refresh(now=10000.0))
    assert any(mode == "list" and allow for _, mode, allow, _ in dispatch.management.calls)
    assert any(mode == "get" and allow for _, mode, allow, _ in dispatch.management.calls)
    assert all(allow is True for _, _, allow, _ in dispatch.management.calls)
    assert observer.status["backendCodeLagging"] is True
    assert list(observer.status["revisionDrift"]) == ["project-a"]
    checkout_short = observer.status["revisionDrift"]["project-a"]["checkout"]
    assert checkout_short == "revbadabcdef" and "\\" not in checkout_short and " " not in checkout_short
    assert observer.status["revisionDrift"]["project-a"]["info"] == "111122223333"

    # Once project-a catches up, backendCodeLagging flips to False and revisionDrift is omitted.
    dispatch.management.drift["project-a"] = None
    asyncio.run(observer.refresh(now=10010.0))
    assert observer.status["backendCodeLagging"] is False
    assert "revisionDrift" not in observer.status


@pytest.mark.anyio
async def test_dispatch_runtime_probe_reports_drift_current_and_hard_identity_without_cache_writes(
    tmp_path: Path,
) -> None:
    profile_root = tmp_path / "profile"
    project_root = tmp_path / "project-a"
    profile_root.mkdir()
    project_root.mkdir()

    checkout_rev = "aaaa1111222233334444"
    running_rev = "bbbb4444555566667777"
    _write_runtime_state(project_root, checkout_rev=checkout_rev, launcher_rev=running_rev)
    calls: list[httpx.Request] = []
    backend_state: dict[str, Any] = {"info_rev": running_rev}
    transport = _make_transport(project_root, calls, backend_state)

    def client_factory(root: Path, *, state_path: Path | None = None) -> LocalAssistantBackendClient:
        return LocalAssistantBackendClient(
            root,
            capability=_LAUNCHER_CAPABILITY,
            state_path=state_path,
            transport=transport,
        )

    dispatch = DispatchService(profile_root, {"project-a": project_root}, client_factory=client_factory)
    credential_path = dispatch._credential_path("project-a", project_root)
    _seed_management_state(credential_path, project_root)
    credential_before = credential_path.read_bytes()

    lagging = await dispatch.probe_runtime_drift("project-a")
    assert lagging == {
        "state": "lagging",
        "revisionDrift": {
            "checkout": "aaaa11112222",
            "info": "bbbb44445555",
            "launcher": "bbbb44445555",
        },
    }
    assert dispatch._active_project_clients == {}
    assert credential_path.read_bytes() == credential_before
    assert all(req.method == "GET" for req in calls)

    _write_runtime_state(project_root, checkout_rev=checkout_rev, launcher_rev=checkout_rev)
    backend_state["info_rev"] = checkout_rev
    assert await dispatch.probe_runtime_drift("project-a") == {"state": "current"}

    backend_state["server_version"] = "0.2.0"
    hard = await dispatch.probe_runtime_drift("project-a")
    assert hard == {"state": "identity_mismatch", "code": "RUNTIME_IDENTITY_MISMATCH"}
    assert credential_path.read_bytes() == credential_before

    missing = await dispatch.probe_runtime_drift("missing")
    assert missing == {"state": "unavailable", "code": "PROJECT_NOT_AUTHORIZED"}


def test_runtime_maintenance_project_ids_keeps_distinct_main_line_roots_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from core.infrastructure import branch_workspace

    main_root = tmp_path / "main"
    branch_root = tmp_path / "branch"
    retired_root = tmp_path / "retired"
    for root in (main_root, branch_root, retired_root):
        root.mkdir()
    roles = {
        main_root.resolve(): "main",
        branch_root.resolve(): "branch",
        retired_root.resolve(): "retired",
    }
    monkeypatch.setattr(
        branch_workspace,
        "resolve_branch_workspace",
        lambda checkout: SimpleNamespace(role=roles[Path(checkout).resolve()]),
    )
    dispatch = DispatchService(
        tmp_path / "profile",
        {
            "main-one": main_root,
            "duplicate-main-root": main_root,
            "branch-worktree": branch_root,
            "retired-worktree": retired_root,
        },
    )
    assert dispatch.runtime_maintenance_project_ids() == ("main-one",)
    dispatch.suspend_projects()
    assert dispatch.runtime_maintenance_project_ids() == ()
