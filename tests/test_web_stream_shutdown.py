from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

import pytest

import scripts.web_workbench as workbench_entrypoint
from core.web import server_shutdown
from core.web.routes import platform_version, runtime as runtime_routes
from core.web.services.session import publish, session_index_stream


_STOP = object()


class _FakeServer:
    def __init__(self) -> None:
        self.should_exit = False


class _FakeSessionService:
    _SESSION_STREAM_QUEUE_SIZE = 4
    _SESSION_STREAM_HEARTBEAT_SECONDS = 30.0
    SessionNotFoundError = LookupError

    def __init__(self) -> None:
        self.registered: list[Any] = []
        self.unregistered: list[Any] = []
        self.lifecycle: list[tuple[str, dict[str, Any]]] = []

    def normalize_session_stream_initial_mode(self, initial: str, *, default: str) -> str:
        return str(initial or default)

    def get_session_stream_initial_state(self, session_id: str) -> dict[str, Any]:
        return {
            "type": "session_initial",
            "sessionId": session_id,
            "ledgerSeq": 0,
        }

    def _register_session_stream_subscriber(self, _session_id: str, subscriber: Any) -> None:
        self.registered.append(subscriber)

    def _unregister_session_stream_subscriber(self, _session_id: str, subscriber: Any) -> None:
        self.unregistered.append(subscriber)

    def _encode_sse_event(
        self,
        event_name: str,
        payload: dict[str, Any],
        *,
        event_seq: int = 0,
    ) -> str:
        return f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"

    def record_runtime_scene_event(
        self,
        component: str,
        phase: str,
        event_code: str,
        **kwargs: Any,
    ) -> None:
        self.lifecycle.append((event_code, dict(kwargs.get("fields") or {})))


@pytest.fixture(autouse=True)
def _isolate_shutdown_stream_state():
    with server_shutdown._SERVER_LOCK:
        server_shutdown._SHUTDOWN_REQUESTED.clear()
        server_shutdown._ASYNC_SHUTDOWN_WAITERS.clear()
    with session_index_stream._SUBSCRIBERS_LOCK:
        session_index_stream._SUBSCRIBERS.clear()
    yield
    with server_shutdown._SERVER_LOCK:
        server_shutdown._SHUTDOWN_REQUESTED.clear()
        server_shutdown._ASYNC_SHUTDOWN_WAITERS.clear()
    with session_index_stream._SUBSCRIBERS_LOCK:
        session_index_stream._SUBSCRIBERS.clear()


async def _next_or_stop(iterator: Any) -> Any:
    try:
        return await anext(iterator)
    except StopAsyncIteration:
        return _STOP


def test_shutdown_signal_wakes_waiter_and_resets_between_owned_servers() -> None:
    async def exercise() -> None:
        with server_shutdown.own_server(_FakeServer()):
            assert not server_shutdown.server_shutdown_requested()
            waiter = asyncio.create_task(
                server_shutdown.wait_for_server_shutdown(timeout=5.0)
            )
            await asyncio.sleep(0)
            assert not waiter.done()
            assert server_shutdown.request_server_shutdown() is True
            assert await asyncio.wait_for(waiter, timeout=0.5) is True
            assert server_shutdown.server_shutdown_requested() is True

        assert server_shutdown.server_shutdown_requested() is False
        with server_shutdown.own_server(_FakeServer()):
            assert await server_shutdown.wait_for_server_shutdown(timeout=0.01) is False

    asyncio.run(exercise())


def test_workbench_server_shutdown_signals_streams_before_super() -> None:
    observed: list[bool] = []

    async def fake_base_shutdown(self: Any, sockets: Any = None) -> None:
        observed.append(server_shutdown.server_shutdown_requested())

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            workbench_entrypoint.uvicorn.Server,
            "shutdown",
            fake_base_shutdown,
        )
        server = workbench_entrypoint.create_workbench_server(
            "fixture.module:app",
            host="127.0.0.1",
            port=8000,
        )
        with server_shutdown.own_server(server):
            asyncio.run(server.shutdown())
            assert server_shutdown.server_shutdown_requested() is True
        assert server_shutdown.server_shutdown_requested() is False

    assert observed == [True]


def test_runtime_event_stream_exits_cleanly_on_shutdown() -> None:
    async def exercise() -> None:
        server = _FakeServer()
        with server_shutdown.own_server(server):
            response = await runtime_routes.runtime_events()
            body = response.body_iterator
            first = await anext(body)
            assert first.startswith("event: heartbeat\n")
            pending = asyncio.create_task(_next_or_stop(body))
            await asyncio.sleep(0)
            assert server_shutdown.request_server_shutdown() is True
            assert await asyncio.wait_for(pending, timeout=0.5) is _STOP
            assert server.should_exit is True
            await body.aclose()

    asyncio.run(exercise())


def test_runtime_event_stream_does_not_swallow_wait_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def explode(_timeout: float) -> bool:
        raise RuntimeError("stream wait failed")

    monkeypatch.setattr(runtime_routes, "wait_for_server_shutdown", explode)

    async def exercise() -> None:
        with server_shutdown.own_server(_FakeServer()):
            response = await runtime_routes.runtime_events()
            body = response.body_iterator
            assert await anext(body)
            with pytest.raises(RuntimeError, match="stream wait failed"):
                await anext(body)
            await body.aclose()

    asyncio.run(exercise())


def test_async_session_stream_ends_and_unregisters_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _FakeSessionService()
    monkeypatch.setattr(publish, "_service", lambda: service)

    async def exercise() -> None:
        with server_shutdown.own_server(_FakeServer()):
            stream = publish.stream_session_events_async("session-async", initial="light")
            first = await anext(stream)
            assert "event: session_initial" in first
            pending = asyncio.create_task(_next_or_stop(stream))
            await asyncio.sleep(0)
            assert server_shutdown.request_server_shutdown() is True
            assert await asyncio.wait_for(pending, timeout=0.5) is _STOP
            assert service.unregistered == service.registered
            codes = [code for code, _fields in service.lifecycle]
            assert codes == ["session.stream.opened", "session.stream.closed"]

    asyncio.run(exercise())


def test_sync_session_stream_ends_and_unregisters_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _FakeSessionService()
    monkeypatch.setattr(publish, "_service", lambda: service)

    with server_shutdown.own_server(_FakeServer()):
        stream = publish.stream_session_events("session-sync", initial="light")
        first = next(stream)
        assert "event: session_initial" in first
        done = threading.Event()
        outcome: list[Any] = []

        def consume() -> None:
            try:
                outcome.append(next(stream))
            except StopIteration:
                outcome.append(_STOP)
            except Exception as exc:  # pragma: no cover - asserted below
                outcome.append(exc)
            finally:
                done.set()

        worker = threading.Thread(target=consume, daemon=True)
        worker.start()
        time.sleep(0.05)
        assert server_shutdown.request_server_shutdown() is True
        assert done.wait(timeout=1.0)
        worker.join(timeout=1.0)
        assert outcome == [_STOP]
        assert service.unregistered == service.registered
        codes = [code for code, _fields in service.lifecycle]
        assert codes == ["session.stream.opened", "session.stream.closed"]


def test_session_index_stream_ends_and_unsubscribes_on_shutdown() -> None:
    async def exercise() -> None:
        with server_shutdown.own_server(_FakeServer()):
            stream = session_index_stream.stream_session_index_events_async(
                heartbeat_seconds=30.0
            )
            ready = await anext(stream)
            assert "event: ready" in ready
            assert session_index_stream.session_index_subscriber_count() == 1
            pending = asyncio.create_task(_next_or_stop(stream))
            await asyncio.sleep(0)
            assert server_shutdown.request_server_shutdown() is True
            assert await asyncio.wait_for(pending, timeout=0.5) is _STOP
            assert session_index_stream.session_index_subscriber_count() == 0

    asyncio.run(exercise())


def test_session_index_stream_delivers_after_shutdown_signal_reset() -> None:
    async def exercise() -> None:
        with server_shutdown.own_server(_FakeServer()):
            assert server_shutdown.request_server_shutdown() is True
        assert server_shutdown.server_shutdown_requested() is False

        with server_shutdown.own_server(_FakeServer()):
            stream = session_index_stream.stream_session_index_events_async(
                heartbeat_seconds=30.0
            )
            ready = await anext(stream)
            assert "event: ready" in ready
            assert session_index_stream.publish_session_index_delta("session-1", "upsert") == 1
            frame = await asyncio.wait_for(anext(stream), timeout=0.5)
            payload = json.loads(frame.split("data: ", 1)[1])
            assert payload["type"] == session_index_stream.SESSION_INDEX_CHANGE_UPSERTED
            assert payload["sessionId"] == "session-1"
            await stream.aclose()
            assert session_index_stream.session_index_subscriber_count() == 0

    asyncio.run(exercise())


def test_version_subscription_releases_idle_reader_at_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        waiting, closed = asyncio.Event(), asyncio.Event()

        class Watcher:
            async def subscribe(self):
                try:
                    yield {"type": "version.snapshot"}
                    waiting.set()
                    await asyncio.Event().wait()
                finally:
                    closed.set()

        async def watcher(_root):
            return Watcher()

        monkeypatch.setattr(platform_version, "get_watcher", watcher)
        with server_shutdown.own_server(_FakeServer()):
            response = await platform_version.platform_version_stream()
            stream = response.body_iterator
            assert "version.snapshot" in await anext(stream)
            pending = asyncio.create_task(_next_or_stop(stream))
            await asyncio.wait_for(waiting.wait(), timeout=0.5)
            server_shutdown.signal_server_shutdown()
            assert await asyncio.wait_for(pending, timeout=0.5) is _STOP
            assert closed.is_set()
            assert not server_shutdown._ASYNC_SHUTDOWN_WAITERS

    asyncio.run(exercise())
