"""Client, DispatchService binding and host-loop bridge for platform cleanup."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future, TimeoutError
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import httpx
import pytest

import core.assistant_runtime.actions as actions
import core.infrastructure.branch_workspace as branch_workspace
from core.assistant_runtime.dispatch import DispatchError, DispatchService
from core.assistant_runtime.local_project_client import LocalAssistantBackendClient
from core.external_agent.backend_client import BackendClientError

TOKEN = "test_only_" + "a" * 43
VALID_RESULT = {
    "schemaVersion": 1,
    "ok": True,
    "status": "deleted",
    "sessionId": "session-1",
}


def _client(tmp_path: Path, *, capability: str = TOKEN) -> LocalAssistantBackendClient:
    return LocalAssistantBackendClient(
        tmp_path,
        capability=capability,
        state_path=tmp_path / "sdk-state.json",
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )


@pytest.mark.anyio
async def test_platform_cleanup_operation_requires_launcher_authority(tmp_path):
    client = _client(tmp_path, capability="")

    async def unexpected_request(*args, **kwargs):
        raise AssertionError("request must not be sent without launcher authority")

    client._request_json = unexpected_request
    with pytest.raises(BackendClientError) as raised:
        await client.platform_cleanup_operation(
            "delete_archived_session", {"sessionId": "session-1"}
        )
    assert raised.value.code == "LAUNCHER_AUTHORITY_REQUIRED"


@pytest.mark.anyio
async def test_platform_cleanup_operation_rejects_unknown_operation(tmp_path):
    client = _client(tmp_path)

    async def unexpected_request(*args, **kwargs):
        raise AssertionError("unknown operations must not reach the backend")

    client._request_json = unexpected_request
    with pytest.raises(ValueError):
        await client.platform_cleanup_operation("delete_everything", {})
    with pytest.raises(ValueError):
        await client.platform_cleanup_operation("delete_archived_session", ["not-a-dict"])


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("operation", "arguments", "path"),
    [
        (
            "delete_archived_session",
            {"sessionId": "session-1"},
            "/api/local-assistant/v1/platform-cleanup/sessions/archived/delete",
        ),
        (
            "purge_retired_session_record",
            {"sessionId": "session-1"},
            "/api/local-assistant/v1/platform-cleanup/sessions/retired/purge",
        ),
        (
            "purge_archived_agent",
            {"agentId": "agent-1", "expectedConfigRevision": 3},
            "/api/local-assistant/v1/platform-cleanup/agents/archived/purge",
        ),
    ],
)
async def test_platform_cleanup_operation_maps_path_and_payload(tmp_path, operation, arguments, path):
    client = _client(tmp_path)
    captured = []

    async def fake_request_json(method, request_path, **kwargs):
        captured.append((method, request_path, kwargs))
        return {"schemaVersion": 1, "ok": True, "status": "purged"}

    client._request_json = fake_request_json
    result = await client.platform_cleanup_operation(operation, arguments)
    assert result == {"schemaVersion": 1, "ok": True, "status": "purged"}
    assert captured == [
        (
            "POST",
            path,
            {
                "management_auth": ("launcher-local", TOKEN),
                "json_payload": arguments,
                "max_response_bytes": 64 * 1024,
            },
        )
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "response",
    [
        "not-a-dict",
        ["not-a-dict"],
        {"schemaVersion": 2, "ok": True, "status": "deleted"},
        {"schemaVersion": True, "ok": True, "status": "deleted"},
        {"schemaVersion": 1, "ok": "true", "status": "deleted"},
        {"schemaVersion": 1, "ok": 1, "status": "deleted"},
        {"schemaVersion": 1, "ok": True, "status": 3},
        {"schemaVersion": 1, "ok": True},
    ],
)
async def test_platform_cleanup_operation_rejects_invalid_backend_protocol(tmp_path, response):
    client = _client(tmp_path)

    async def fake_request_json(method, request_path, **kwargs):
        return response

    client._request_json = fake_request_json
    with pytest.raises(BackendClientError) as raised:
        await client.platform_cleanup_operation(
            "delete_archived_session", {"sessionId": "session-1"}
        )
    assert raised.value.code == "BACKEND_PROTOCOL_ERROR"


@pytest.mark.anyio
async def test_platform_cleanup_operation_propagates_transport_errors(tmp_path):
    client = _client(tmp_path)

    async def fake_request_json(method, request_path, **kwargs):
        raise BackendClientError("backend unavailable", code="BACKEND_UNAVAILABLE")

    client._request_json = fake_request_json
    with pytest.raises(BackendClientError) as raised:
        await client.platform_cleanup_operation(
            "purge_archived_agent", {"agentId": "agent-1"}
        )
    assert raised.value.code == "BACKEND_UNAVAILABLE"


# ---------------------------------------------------------------------------
# DispatchService.main_project_binding
# ---------------------------------------------------------------------------


def _dispatch_service(projects: dict[str, Path]) -> DispatchService:
    service = object.__new__(DispatchService)
    service._projects = MappingProxyType(dict(projects))
    return service


def _patch_roles(monkeypatch, roles: dict[Path, str]) -> None:
    def resolve(path):
        resolved = Path(path).resolve()
        return SimpleNamespace(role=roles.get(resolved, "branch"))

    monkeypatch.setattr(branch_workspace, "resolve_branch_workspace", resolve)


def test_main_project_binding_single_main_root_ignores_branch(tmp_path, monkeypatch):
    main = tmp_path / "main"
    branch = tmp_path / "branch"
    main.mkdir()
    branch.mkdir()
    _patch_roles(monkeypatch, {main.resolve(): "main", branch.resolve(): "branch"})
    bound = _dispatch_service({"main-id": main, "branch-id": branch}).main_project_binding()
    assert bound == ("main-id", main.resolve())


def test_main_project_binding_returns_none_without_unique_main(tmp_path, monkeypatch):
    main_a = tmp_path / "main-a"
    main_b = tmp_path / "main-b"
    branch = tmp_path / "branch"
    for directory in (main_a, main_b, branch):
        directory.mkdir()
    _patch_roles(
        monkeypatch,
        {
            main_a.resolve(): "main",
            main_b.resolve(): "main",
            branch.resolve(): "branch",
        },
    )
    assert _dispatch_service({}).main_project_binding() is None
    assert _dispatch_service({"branch-id": branch}).main_project_binding() is None
    assert (
        _dispatch_service({"a": main_a, "b": main_b}).main_project_binding() is None
    )
    assert (
        _dispatch_service({"a": main_a, "b": main_a}).main_project_binding() is None
    )


def test_main_project_binding_skips_unresolvable_roots(tmp_path, monkeypatch):
    main = tmp_path / "main"
    main.mkdir()

    def resolve(path):
        if Path(path).name == "broken":
            raise RuntimeError("broken checkout")
        return SimpleNamespace(role="main")

    monkeypatch.setattr(branch_workspace, "resolve_branch_workspace", resolve)
    assert _dispatch_service({"broken": tmp_path / "broken"}).main_project_binding() is None
    bound = _dispatch_service({"broken": tmp_path / "broken", "main-id": main}).main_project_binding()
    assert bound == ("main-id", main.resolve())


# ---------------------------------------------------------------------------
# actions.call_platform_project_operation
# ---------------------------------------------------------------------------


class _FakeClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def platform_cleanup_operation(self, operation, arguments):
        self.calls.append((operation, arguments))
        return self.result


class _FakeService:
    def __init__(self, client):
        self.client = client
        self.calls = []

    async def _call(self, project_id, action, **kwargs):
        self.calls.append((project_id, kwargs))
        return await action(self.client)


def _run_coroutine_submit(records):
    def submit(coro, loop, cancel_checker):
        records.append((loop, cancel_checker))
        future: Future = Future()
        try:
            future.set_result(asyncio.run(coro))
        except BaseException as exc:  # test transport must expose real failures
            future.set_exception(exc)
        return future

    return submit


def test_call_platform_project_operation_requires_binding(monkeypatch):
    monkeypatch.setattr(actions, "_binding", None)
    with pytest.raises(DispatchError) as raised:
        actions.call_platform_project_operation(
            "project-1", "delete_archived_session", {"sessionId": "session-1"}
        )
    assert raised.value.code == "NATIVE_OPERATION_UNAVAILABLE"


def test_call_platform_project_operation_uses_host_loop_bridge(monkeypatch):
    client = _FakeClient(VALID_RESULT)
    service = _FakeService(client)
    loop = object()
    submitted = []
    monkeypatch.setattr(actions, "_binding", (service, loop, None))
    monkeypatch.setattr(actions, "_submit_on_host_loop", _run_coroutine_submit(submitted))
    result = actions.call_platform_project_operation(
        "project-1",
        "delete_archived_session",
        {"sessionId": "session-1"},
        timeout_seconds=1.5,
    )
    assert result == VALID_RESULT
    assert service.calls == [("project-1", {})]
    assert client.calls == [("delete_archived_session", {"sessionId": "session-1"})]
    assert submitted == [(loop, None)]


def test_call_platform_project_operation_timeout_cancels_future(monkeypatch):
    class _TimeoutFuture:
        def __init__(self):
            self.cancelled = False
            self.timeouts = []

        def result(self, timeout=None):
            self.timeouts.append(timeout)
            raise TimeoutError()

        def cancel(self):
            self.cancelled = True
            return True

    timeout_future = _TimeoutFuture()
    service = _FakeService(_FakeClient(VALID_RESULT))

    def submit(coro, loop, cancel_checker):
        coro.close()
        return timeout_future

    monkeypatch.setattr(actions, "_binding", (service, object(), None))
    monkeypatch.setattr(actions, "_submit_on_host_loop", submit)
    with pytest.raises(DispatchError) as raised:
        actions.call_platform_project_operation(
            "project-1",
            "delete_archived_session",
            {"sessionId": "session-1"},
            timeout_seconds=2.5,
        )
    assert raised.value.code == "NATIVE_OPERATION_TIMEOUT"
    assert timeout_future.cancelled is True
    assert timeout_future.timeouts == [2.5]


@pytest.mark.parametrize(
    "response",
    [
        "not-a-dict",
        {"schemaVersion": 2, "ok": True, "status": "deleted"},
        {"schemaVersion": True, "ok": True, "status": "deleted"},
        {"schemaVersion": 1, "ok": "true", "status": "deleted"},
        {"schemaVersion": 1, "ok": True, "status": 2},
        {"schemaVersion": 1, "ok": True},
    ],
)
def test_call_platform_project_operation_rejects_bad_protocol(monkeypatch, response):
    service = _FakeService(_FakeClient(response))
    submitted = []
    monkeypatch.setattr(actions, "_binding", (service, object(), None))
    monkeypatch.setattr(actions, "_submit_on_host_loop", _run_coroutine_submit(submitted))
    with pytest.raises(DispatchError) as raised:
        actions.call_platform_project_operation(
            "project-1", "purge_retired_session_record", {"sessionId": "session-1"}
        )
    assert raised.value.code == "BACKEND_PROTOCOL_ERROR"
