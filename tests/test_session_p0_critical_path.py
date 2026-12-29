from __future__ import annotations

import asyncio

from core.infrastructure import git_memory
from core.web import lifecycle
from core.web.services import runtime_scene_service
from tools import Key_Tools, web_search_tool


def test_plain_text_submit_skips_privacy_store_import(monkeypatch):
    import builtins

    from core.web.services.session import submit

    original = builtins.__import__

    def track(name, globals_=None, locals_=None, fromlist=(), level=0):
        if name == "core.assistant_runtime" and "secret_attachments" in (fromlist or ()):
            raise AssertionError("plain text must not load the privacy store")
        return original(name, globals_, locals_, fromlist, level)

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "__import__", track)
        assert submit._partition_secret_attachment_ids(None) == ([], [])
        assert submit._partition_secret_attachment_ids([]) == ([], [])
        assert submit._peek_secret_attachment_rows([]) == []


def test_key_tool_factory_reuses_static_definitions_but_returns_isolated_lists():
    first = Key_Tools.create_key_tools()
    second = Key_Tools.create_key_tools()
    cached = Key_Tools._cached_key_tools()

    assert first is not second
    assert first
    assert [tool.name for tool in first] == [tool.name for tool in second]
    assert [tool.name for tool in first] == [tool.name for tool in cached]
    assert all(left is not right for left, right in zip(first, second, strict=True))
    assert all(
        getattr(left, "func", None) is getattr(right, "func", None)
        for left, right in zip(first, second, strict=True)
    )


def test_first_chat_shares_inflight_static_tool_build_with_prewarm(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from types import SimpleNamespace

    building = Event()
    release = Event()
    chat_started = Event()
    builds = []

    def build():
        builds.append(True)
        building.set()
        assert release.wait(5)
        return [SimpleNamespace(name="shared")]

    def chat():
        chat_started.set()
        return Key_Tools.create_key_tools()

    monkeypatch.setattr(Key_Tools, "_build_key_tools", build)
    Key_Tools._cached_key_tools.cache_clear()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            prewarm = pool.submit(Key_Tools.prewarm_key_tool_definitions)
            try:
                assert building.wait(5)
                first_turn = pool.submit(chat)
                assert chat_started.wait(5)
            finally:
                release.set()
            assert prewarm.result() == 1
            assert first_turn.result()[0].name == "shared"
            assert first_turn.result()[0] is not Key_Tools._cached_key_tools()[0]
            assert len(builds) == 1
    finally:
        Key_Tools._cached_key_tools.cache_clear()


def test_llm_tool_filter_rechecks_runtime_availability_with_cached_definitions(monkeypatch):
    monkeypatch.setattr(Key_Tools, "_is_autoglm_search_tool_available", lambda: False)
    unavailable = {tool.name for tool in Key_Tools.create_llm_facing_tools()}
    monkeypatch.setattr(Key_Tools, "_is_autoglm_search_tool_available", lambda: True)
    available = {tool.name for tool in Key_Tools.create_llm_facing_tools()}

    assert "web_search_tool" not in unavailable
    assert "web_search_tool" in available


def test_startup_cache_prewarm_moves_tool_definition_build_out_of_first_turn(monkeypatch):
    calls = []
    recorded_events = []
    monkeypatch.setattr(
        Key_Tools,
        "prewarm_key_tool_definitions",
        lambda: calls.append("tool_definitions"),
        raising=False,
    )
    monkeypatch.setattr(
        web_search_tool,
        "autoglm_search_tool_availability",
        lambda **_kwargs: calls.append("web_search_availability"),
    )
    monkeypatch.setattr(
        git_memory,
        "refresh_git_memory",
        lambda **kwargs: calls.append(f"git_memory:{kwargs.get('force')}"),
    )
    monkeypatch.setattr(
        runtime_scene_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: recorded_events.append((args, kwargs)),
    )
    asyncio.run(lifecycle.prewarm_ui_caches_on_startup())

    assert sorted(calls) == [
        "git_memory:True",
        "tool_definitions",
        "web_search_availability",
    ]
    args, kwargs = recorded_events[-1]
    assert args == (
        "runtime_manager",
        "startup_prewarm",
        "runtime.startup.git_memory_prewarmed",
    )
    assert kwargs["outcome"] == "completed"
    assert kwargs["fields"]["durationMs"] >= 0
    assert kwargs["fields"]["totalPrewarmMs"] >= kwargs["fields"]["durationMs"]
