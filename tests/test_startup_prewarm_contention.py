"""Startup prewarm contention guards: serial imports and trailing key tools."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi import FastAPI

from core.llm import warmup
from core.web import lifecycle, startup_readiness
from core.web.startup_jobs import StartupJobGroup


def _stub_ui_prewarm(monkeypatch):
    calls: list[str] = []

    def touch(name):
        calls.append(name)

    monkeypatch.setattr(lifecycle, "_prewarm_key_tool_definitions", lambda: touch("tools"))
    monkeypatch.setattr(lifecycle, "_prewarm_web_search_availability", lambda: touch("search"))

    def git():
        touch("git")
        return (
            type(
                "GitState",
                (),
                {"available": True, "dirty": False, "head_rev": "head", "indexed_head_rev": "head"},
            )(),
            0,
        )

    monkeypatch.setattr(lifecycle, "_prewarm_git_memory_on_startup", git)
    monkeypatch.setattr(
        "core.web.services.runtime_scene_service.record_runtime_scene_event",
        lambda *args, **kwargs: None,
    )
    return calls


def test_local_imports_serialize_transport_agent_and_wait_for_bootstrap(monkeypatch):
    monkeypatch.setattr(
        "core.web.services.session.directory_runtime.should_skip_directory_runtime_for_pytest",
        lambda: False,
    )
    events: list[str] = []
    threads: dict[str, int] = {}
    transport_entered = threading.Event()
    release_transport = threading.Event()
    loop_thread = threading.get_ident()

    def prepare():
        events.append("prepare")
        return True

    def preload_transport():
        events.append("transport")
        threads["transport"] = threading.get_ident()
        transport_entered.set()
        assert release_transport.wait(3)
        return {"openai": {"ok": True, "ms": 1}}

    def preload_agent():
        events.append("agent")
        threads["agent"] = threading.get_ident()
        return {"agent": {"ok": True, "ms": 2}}

    monkeypatch.setattr(warmup, "prepare_chat_preload", prepare)
    monkeypatch.setattr(warmup, "preload_chat_dependencies", preload_transport)
    monkeypatch.setattr(warmup, "preload_agent_dependencies", preload_agent)

    async def exercise():
        app = FastAPI()
        app.state.web_bootstrap_routes_ready_event = asyncio.Event()
        task = asyncio.create_task(lifecycle._preload_chat_imports(app, None))
        try:
            assert await asyncio.to_thread(transport_entered.wait, 2)
            assert events == ["prepare", "transport"]
            # Agent imports start only after the transport group finishes.
            await asyncio.sleep(0.05)
            assert events == ["prepare", "transport"]
            release_transport.set()
            await asyncio.sleep(0.05)
            # Even after transport completes, the Agent group still waits for
            # bootstrap routes before starting its import thread.
            assert events == ["prepare", "transport"]
            assert not task.done()
            app.state.web_bootstrap_routes_ready_event.set()
            result = await asyncio.wait_for(task, 3)
        finally:
            release_transport.set()
            if not task.done():
                task.cancel()

        assert events == ["prepare", "transport", "agent"]
        assert result == {
            "openai": {"ok": True, "ms": 1},
            "agent": {"ok": True, "ms": 2},
        }
        assert threads["transport"] != loop_thread
        assert threads["agent"] != loop_thread

    asyncio.run(exercise())


def test_key_tool_prewarm_trails_local_imports_before_routes_gate(monkeypatch):
    monkeypatch.setenv("VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS", "0")
    monkeypatch.delenv("VIBELUTION_DEFER_STARTUP_CACHE_PREWARM", raising=False)
    calls = _stub_ui_prewarm(monkeypatch)
    marked: list[str] = []
    monkeypatch.setattr(
        startup_readiness,
        "mark_startup_point",
        lambda app, point, **kwargs: marked.append(point),
    )
    tools_started = threading.Event()

    def warm_tools():
        calls.append("tools")
        tools_started.set()

    monkeypatch.setattr(lifecycle, "_prewarm_key_tool_definitions", warm_tools)

    async def exercise():
        app = FastAPI()
        app.state.web_bootstrap_routes_ready_event = asyncio.Event()
        app.state.web_bootstrap_routes_ready_event.set()
        app.state.web_routes_ready_event = asyncio.Event()
        local_imports = asyncio.get_running_loop().create_future()
        worker = asyncio.create_task(
            lifecycle.prewarm_ui_caches_on_startup(app=app, local_imports=local_imports)
        )
        try:
            await asyncio.sleep(0.05)
            assert calls == [], "key tools must wait for the local import owner"
            local_imports.set_result({"agent": {"ok": True}})
            assert await asyncio.to_thread(tools_started.wait, 2)
            await asyncio.sleep(0.02)
            # Routes are still not ready: only the static tool build ran.
            assert calls == ["tools"]
            assert marked == ["staticTools"]
            app.state.web_routes_ready_event.set()
            await asyncio.wait_for(worker, 3)
        finally:
            if not worker.done():
                worker.cancel()

    asyncio.run(exercise())
    assert sorted(calls) == ["git", "search", "tools"]
    assert marked == ["staticTools"]


@pytest.mark.parametrize("finish", ["failed", "cancelled"])
def test_key_tool_prewarm_proceeds_after_local_import_failure_or_cancel(monkeypatch, finish):
    monkeypatch.setenv("VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS", "0")
    monkeypatch.delenv("VIBELUTION_DEFER_STARTUP_CACHE_PREWARM", raising=False)
    calls = _stub_ui_prewarm(monkeypatch)
    marked: list[str] = []
    monkeypatch.setattr(
        startup_readiness, "mark_startup_point",
        lambda app, point, **kwargs: marked.append(point),
    )
    tools_started = threading.Event()

    def warm_tools():
        calls.append("tools")
        tools_started.set()

    monkeypatch.setattr(lifecycle, "_prewarm_key_tool_definitions", warm_tools)

    async def exercise():
        app = FastAPI()
        app.state.web_bootstrap_routes_ready_event = asyncio.Event()
        app.state.web_bootstrap_routes_ready_event.set()
        app.state.web_routes_ready_event = asyncio.Event()
        app.state.web_routes_ready_event.set()

        async def failing_import():
            if finish == "cancelled":
                await asyncio.sleep(30)
            raise RuntimeError("synthetic import failure")

        local_imports = asyncio.create_task(failing_import())
        if finish == "cancelled":
            local_imports.cancel()
        worker = asyncio.create_task(
            lifecycle.prewarm_ui_caches_on_startup(app=app, local_imports=local_imports)
        )
        try:
            assert await asyncio.to_thread(tools_started.wait, 2)
            await asyncio.wait_for(worker, 3)
        finally:
            if not worker.done():
                worker.cancel()
            if not local_imports.done():
                local_imports.cancel()
            with pytest.raises((RuntimeError, asyncio.CancelledError)):
                await local_imports

    asyncio.run(exercise())
    assert sorted(calls) == ["git", "search", "tools"]
    assert marked == ["staticTools"]


def test_key_tool_prewarm_has_bounded_wait_for_stalled_local_imports(monkeypatch):
    monkeypatch.setenv("VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS", "0")
    monkeypatch.delenv("VIBELUTION_DEFER_STARTUP_CACHE_PREWARM", raising=False)
    monkeypatch.setattr(lifecycle, "_DEFAULT_STARTUP_PREWARM_STAGGER_SECONDS", 0.03)
    calls = _stub_ui_prewarm(monkeypatch)
    _tools_started = threading.Event()

    def warm_tools():
        calls.append("tools")
        _tools_started.set()

    monkeypatch.setattr(lifecycle, "_prewarm_key_tool_definitions", warm_tools)

    async def exercise():
        app = FastAPI()
        app.state.web_bootstrap_routes_ready_event = asyncio.Event()
        app.state.web_bootstrap_routes_ready_event.set()
        app.state.web_routes_ready_event = asyncio.Event()
        app.state.web_routes_ready_event.set()
        local_imports = asyncio.get_running_loop().create_future()
        started = time.monotonic()
        worker = asyncio.create_task(
            lifecycle.prewarm_ui_caches_on_startup(app=app, local_imports=local_imports)
        )
        try:
            await asyncio.wait_for(worker, 2)
        finally:
            if not local_imports.done():
                local_imports.cancel()
        elapsed = time.monotonic() - started
        assert "tools" in calls
        assert elapsed >= 0.025
        assert elapsed < 1.0

    asyncio.run(exercise())


def test_gate_disabled_key_tool_prewarm_stays_immediate(monkeypatch):
    monkeypatch.setenv("VIBELUTION_DEFER_STARTUP_CACHE_PREWARM", "0")
    calls = _stub_ui_prewarm(monkeypatch)

    async def exercise():
        app = FastAPI()
        app.state.web_bootstrap_routes_ready_event = asyncio.Event()
        app.state.web_routes_ready_event = asyncio.Event()
        local_imports = asyncio.get_running_loop().create_future()
        try:
            await asyncio.wait_for(
                lifecycle.prewarm_ui_caches_on_startup(app=app, local_imports=local_imports),
                timeout=2,
            )
        finally:
            if not local_imports.done():
                local_imports.cancel()
        assert not app.state.web_bootstrap_routes_ready_event.is_set()
        assert not app.state.web_routes_ready_event.is_set()

    asyncio.run(exercise())
    assert sorted(calls) == ["git", "search", "tools"]


def test_lifespan_hands_local_import_owner_to_ui_cache_prewarm(monkeypatch):
    prewarm_called = asyncio.Event()
    captured: dict[str, object] = {}
    created: list[object] = []

    class RecordingJobs(StartupJobGroup):
        def __init__(self):
            super().__init__()
            self.tasks: dict[str, asyncio.Task[object]] = {}
            created.append(self)

        def start_thread(self, name, callback, *args, **kwargs):
            return super().start_async(name, asyncio.sleep(0))

        def start_async(self, name, awaitable):
            if name in {"startup-chat-imports", "startup-ui-cache-prewarm"}:
                task = super().start_async(name, awaitable)
                self.tasks[name] = task
                return task
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            return super().start_async(name, asyncio.sleep(0))

    async def capture_prewarm(**kwargs):
        captured.update(kwargs)
        prewarm_called.set()

    monkeypatch.setattr(
        "core.web.services.session.directory_runtime.should_skip_directory_runtime_for_pytest",
        lambda: True,
    )
    monkeypatch.setattr(lifecycle, "StartupJobGroup", RecordingJobs)
    monkeypatch.setattr(lifecycle, "prewarm_ui_caches_on_startup", capture_prewarm)
    monkeypatch.setattr(lifecycle, "_begin_owned_runtime_lifecycle", lambda: None)
    monkeypatch.setattr(lifecycle, "_stop_virtual_human_life_runtime", lambda: None)
    monkeypatch.setattr(lifecycle, "_stop_research_workflow_runtime", lambda: None)
    monkeypatch.setattr(
        lifecycle,
        "_shutdown_owned_runtime_resources",
        lambda **_kwargs: asyncio.sleep(0, result={"closed": True}),
    )
    monkeypatch.setattr(
        lifecycle,
        "shutdown_session_catalog_on_shutdown",
        lambda **_kwargs: {"closed": True},
    )
    monkeypatch.setattr(
        lifecycle, "_shutdown_transcript_writer", lambda **_kwargs: {"closed": True, "drained": True},
    )
    monkeypatch.setattr(lifecycle, "mark_server_shutdown_clean", lambda: None)
    monkeypatch.setattr("core.web.route_bootstrap.register_spa_routes", lambda _app: None)

    async def exercise():
        app = FastAPI()
        async with lifecycle.web_workbench_lifespan(app):
            await asyncio.wait_for(prewarm_called.wait(), 1)
            jobs = created[-1]
            assert captured["startup_jobs"] is jobs
            assert captured["local_imports"] is jobs.tasks["startup-chat-imports"]
            assert isinstance(captured["local_imports"], asyncio.Task)

    asyncio.run(exercise())
