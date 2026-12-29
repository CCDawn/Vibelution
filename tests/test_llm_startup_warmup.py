"""Startup LLM warmup: deferred scheduling, idempotence, ledger exclusion, switches."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from core.llm import warmup
from core.web import lifecycle
from core.web.startup_jobs import StartupJobGroup

from tests.test_llm_client import local_chat_config, make_config


def _disable_developer_mode(monkeypatch) -> None:
    monkeypatch.setattr(
        "core.infrastructure.developer_sandbox.is_developer_mode_enabled", lambda **_kwargs: False
    )


def _relay_config(**extra):
    options = {
        "llm.providers.default.kind": "relay",
        "llm.providers.default.api_key": "test-key",
        "llm.providers.default.base_url": "https://relay.example.test/v1",
        "llm.profiles.primary.provider_id": "default",
        "llm.profiles.primary.model": "chat-model",
    }
    options.update(extra)
    config = make_config(**options)
    # Legacy inline imports start disabled. These synthetic providers opt in
    # explicitly so the tests exercise warmup rather than the import policy.
    for provider in config.llm.providers.values():
        provider.enabled = True
    return config


class _FakeWarmupClient:
    instances: list["_FakeWarmupClient"] = []

    def __init__(self, *, config, profile_id) -> None:
        self.config = config
        self.profile_id = profile_id
        self.invocations: list[dict] = []
        self.closed = False
        _FakeWarmupClient.instances.append(self)

    def invoke(self, messages, metadata=None):
        self.invocations.append({"messages": messages, "metadata": dict(metadata or {})})
        return SimpleNamespace(content="ok")

    def close(self):
        self.closed = True


def _install_fake_client(monkeypatch) -> list[_FakeWarmupClient]:
    _FakeWarmupClient.instances = []
    monkeypatch.setattr("core.llm.client.LLMClient", _FakeWarmupClient)
    return _FakeWarmupClient.instances


def _stub_preload(monkeypatch) -> list[str]:
    labels: list[str] = []
    monkeypatch.setattr(
        warmup, "prewarm_llm_imports", lambda: {label: {"ok": True, "ms": 0, "error": ""} for label in labels}
    )
    return labels


# ---------------------------------------------------------------------------
# Lifecycle scheduling: the delayed channel receives the warmup worker.
# ---------------------------------------------------------------------------


def test_llm_warmup_waits_for_routes_ready_and_runs_off_loop(monkeypatch):
    monkeypatch.setenv("VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS", "0")
    monkeypatch.delenv("VIBELUTION_DEFER_STARTUP_CACHE_PREWARM", raising=False)
    monkeypatch.delenv("VIBELUTION_LLM_STARTUP_WARMUP", raising=False)
    monkeypatch.setattr(
        "core.web.services.session.directory_runtime.should_skip_directory_runtime_for_pytest",
        lambda: False,
    )
    monkeypatch.setattr(warmup, "prepare_chat_preload", lambda: False)
    calls: list[tuple[int, dict]] = []

    def fake_worker(gate_timings=None):
        calls.append((threading.get_ident(), dict(gate_timings or {})))
        return {"enabled": True}

    monkeypatch.setattr(lifecycle, "_llm_startup_warmup_worker", fake_worker)
    app = FastAPI()

    async def exercise():
        app.state.web_routes_ready_event = asyncio.Event()
        jobs = StartupJobGroup()
        worker = jobs.start_async(
            "llm-warmup-test", lifecycle._run_llm_warmup_after_routes_ready(app, startup_jobs=jobs)
        )
        await asyncio.sleep(0.02)
        assert calls == []  # gate holds the warmup until routes are ready
        app.state.web_routes_ready_event.set()
        await asyncio.wait_for(worker, timeout=5)

    loop_thread = threading.get_ident()
    asyncio.run(exercise())
    assert len(calls) == 1
    assert calls[0][0] != loop_thread  # imports/probes never run on the event loop
    assert calls[0][1]["waitedForRoutesMs"] >= 0
    assert calls[0][1]["staggerMs"] == 0


def test_local_imports_serialize_agent_after_transport_without_advancing_probes(monkeypatch):
    monkeypatch.setattr("core.web.services.session.directory_runtime.should_skip_directory_runtime_for_pytest", lambda: False)
    monkeypatch.setenv("VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS", "0.06")
    events = []
    imports = {"openai": {"ok": True, "ms": 1}}
    loaded = threading.Event()
    release_transport = threading.Event()
    sdk_ready = threading.Event()

    def preload():
        events.append("transport")
        loaded.set()
        assert release_transport.wait(3), "Transport preload was not released"
        return imports

    def preload_agent():
        events.append("agent")
        return {"agent": {"ok": True, "ms": 2}}

    def preload_sdk():
        events.append("sdk")
        sdk_ready.set()
        return {"litellm.completion": {"ok": True, "ms": 3}}

    monkeypatch.setattr(warmup, "prepare_chat_preload", lambda: True)
    monkeypatch.setattr(warmup, "preload_chat_dependencies", preload)
    monkeypatch.setattr(warmup, "preload_agent_dependencies", preload_agent)
    monkeypatch.setattr(warmup, "preload_primary_provider_sdk", preload_sdk)
    monkeypatch.setattr(warmup, "run_llm_startup_warmup", lambda **kwargs: events.append(kwargs))

    async def run():
        app = FastAPI()
        app.state.web_routes_ready_event = asyncio.Event()
        app.state.web_bootstrap_routes_ready_event = asyncio.Event()
        app.state.web_bootstrap_routes_ready_event.set()
        app.state.web_chat_accepted_event = asyncio.Event()
        task = asyncio.create_task(lifecycle._run_llm_warmup_after_routes_ready(app, startup_jobs=StartupJobGroup()))
        assert await asyncio.to_thread(loaded.wait, 2)
        # Bootstrap is ready, but the Agent group waits for the transport group
        # instead of sharing the GIL with it.
        await asyncio.sleep(0.06)
        assert events == ["transport"]
        release_transport.set()
        assert await asyncio.to_thread(sdk_ready.wait, 2)
        assert events == ["transport", "agent", "sdk"]
        start = asyncio.get_running_loop().time()
        app.state.web_routes_ready_event.set()
        await task
        assert asyncio.get_running_loop().time() - start >= 0.055

    asyncio.run(run())
    assert events[3]["preload"] == {
        **imports, "agent": {"ok": True, "ms": 2}, "litellm.completion": {"ok": True, "ms": 3},
    }
    assert events[3]["gate_timings"]["staggerMs"] == 60


def test_accepted_chat_wakes_local_sdk_without_advancing_provider_probes(monkeypatch):
    monkeypatch.setattr("core.web.services.session.directory_runtime.should_skip_directory_runtime_for_pytest", lambda: False)
    monkeypatch.setattr(lifecycle, "_PRIMARY_SDK_GRACE_SECONDS", 60)
    monkeypatch.setenv("VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS", "60")
    sdk_ready = threading.Event()
    probes = []
    monkeypatch.setattr(warmup, "preload_primary_provider_sdk", lambda: sdk_ready.set() or {})
    monkeypatch.setattr(warmup, "run_llm_startup_warmup", lambda **kwargs: probes.append(kwargs))

    async def run():
        app = FastAPI()
        app.state.web_routes_ready_event = asyncio.Event()
        app.state.web_chat_accepted_event = asyncio.Event()
        local = asyncio.create_task(asyncio.sleep(0, result={}))
        worker = asyncio.create_task(lifecycle._run_llm_warmup_after_routes_ready(app, local_imports=local))
        try:
            await local
            assert not sdk_ready.is_set()
            app.state.web_chat_accepted_event.set()
            assert await asyncio.to_thread(sdk_ready.wait, 2)
            assert probes == []
            assert not worker.done()
        finally:
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker

    asyncio.run(run())


def test_early_imports_honor_both_switches(monkeypatch):
    monkeypatch.setattr(warmup, "prewarm_llm_imports", lambda: (_ for _ in ()).throw(AssertionError()))
    monkeypatch.setenv(warmup.LLM_STARTUP_WARMUP_ENV, "0")
    assert warmup.prepare_chat_preload() is False
    assert warmup.preload_primary_provider_sdk() == {}
    monkeypatch.delenv(warmup.LLM_STARTUP_WARMUP_ENV)
    monkeypatch.setattr("config.get_config", lambda: _relay_config(**{"llm.startup_warmup": False}))
    assert warmup.prepare_chat_preload() is False
    assert warmup.preload_primary_provider_sdk() == {}


def test_primary_sdk_import_is_local_and_reused_by_deferred_worker(monkeypatch):
    config = _relay_config()
    calls = []

    def load(targets):
        calls.append(targets)
        return {label: {"ok": True, "ms": 1} for label, *_ in targets}

    monkeypatch.setattr("config.get_config", lambda: config)
    monkeypatch.setattr(warmup, "prewarm_llm_imports", load)
    monkeypatch.setattr(warmup, "_active_provider_profile_pairs", lambda config: [])
    imports = warmup.preload_primary_provider_sdk()
    assert calls == [warmup._LITELLM_IMPORTS]
    summary = warmup.run_llm_startup_warmup(config=config, preload=imports)
    assert calls == [warmup._LITELLM_IMPORTS]
    assert summary["preloadTotalMs"] == len(warmup._LITELLM_IMPORTS)


@pytest.mark.parametrize("route", ["deepseek", "anthropic", "subscription", "disabled"])
def test_primary_sdk_import_skips_native_and_disabled_routes(monkeypatch, route):
    config = _relay_config()
    provider = config.llm.get_provider(role="primary")
    if route == "disabled":
        provider.enabled = False
    elif route == "subscription":
        provider.credential_ref = "oauth:chatgpt"
    else:
        provider.kind = route
    monkeypatch.setattr("config.get_config", lambda: config)
    monkeypatch.setattr(warmup, "_preload_litellm_dependencies", lambda: pytest.fail("unexpected preload"))
    assert warmup.preload_primary_provider_sdk() == {}


@pytest.mark.parametrize("enabled", [False, True])
def test_local_chat_skips_both_sdk_imports_without_changing_probe_policy(monkeypatch, enabled):
    config = local_chat_config()
    config.llm.get_provider().enabled = enabled
    monkeypatch.setattr("config.get_config", lambda: config)
    monkeypatch.setattr(warmup, "_preload_litellm_dependencies", lambda: pytest.fail("unexpected preload"))
    probes = []
    monkeypatch.setattr(warmup, "warmup_provider", lambda pid, profile, **kw: probes.append(profile))
    assert warmup.preload_primary_provider_sdk() == {}
    warmup.run_llm_startup_warmup(config=config, preload={"openai": {"ok": True}})
    assert probes == (["primary"] if enabled else [])


def test_another_wire_on_the_same_local_provider_keeps_deferred_sdk_import(monkeypatch):
    config = local_chat_config()
    config.llm.profiles["secondary"] = config.llm.get_profile().model_copy(
        update={"protocol": "openai_responses", "transport": "responses"},
    )
    calls = []
    monkeypatch.setattr("config.get_config", lambda: config)
    monkeypatch.setattr(warmup, "_preload_litellm_dependencies", lambda: calls.append("sdk") or {})
    monkeypatch.setattr(warmup, "_active_provider_profile_pairs", lambda config: [])
    assert warmup.preload_primary_provider_sdk() == {}
    assert calls == []
    warmup.run_llm_startup_warmup(config=config, preload={})
    assert calls == ["sdk"]


def test_llm_warmup_never_probes_under_pytest(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(lifecycle, "_llm_startup_warmup_worker", lambda *_a, **_k: calls.append("ran"))

    async def exercise():
        return await lifecycle._run_llm_warmup_after_routes_ready(None)

    assert asyncio.run(exercise()) == {"skipped": "pytest"}
    assert calls == []


def test_cancelled_route_wait_never_starts_llm_warmup(monkeypatch):
    monkeypatch.setenv("VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS", "0")
    monkeypatch.delenv("VIBELUTION_DEFER_STARTUP_CACHE_PREWARM", raising=False)
    monkeypatch.setattr(
        "core.web.services.session.directory_runtime.should_skip_directory_runtime_for_pytest",
        lambda: False,
    )
    calls: list[str] = []
    monkeypatch.setattr(lifecycle, "_llm_startup_warmup_worker", lambda *_a, **_k: calls.append("ran"))
    app = FastAPI()

    async def exercise():
        app.state.web_routes_ready_event = asyncio.Event()
        worker = asyncio.create_task(lifecycle._run_llm_warmup_after_routes_ready(app))
        await asyncio.sleep(0)
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass

    asyncio.run(exercise())
    assert calls == []


# ---------------------------------------------------------------------------
# Import preload targets.
# ---------------------------------------------------------------------------


def test_prewarm_llm_imports_covers_call_path_modules_without_heavy_import(monkeypatch):
    requested: list[str] = []

    def fake_import_module(name):
        requested.append(name)
        return SimpleNamespace(completion=object(), responses=object(), HTTPHandler=object)

    monkeypatch.setattr(warmup.importlib, "import_module", fake_import_module)

    results = warmup.prewarm_llm_imports()

    assert requested == [entry[1] for entry in warmup._LLM_CALL_PATH_IMPORTS]
    assert requested.index("litellm") < requested.index("agent")
    assert set(results) == {
        "agent",
        "httpx",
        "openai",
        "litellm.completion",
        "litellm.responses",
        "litellm.HTTPHandler",
        "core.chat.conversation_invariant",
        "core.chat.model_messages",
        "tools.token_manager",
        "core.llm.usage_ledger",
    }
    assert all(entry["ok"] and entry["ms"] >= 0 for entry in results.values())


def test_prewarm_llm_imports_swallows_individual_failures(monkeypatch):
    def fake_import_module(name):
        if name == "litellm":
            raise ImportError("no litellm in this environment")
        return SimpleNamespace()

    monkeypatch.setattr(warmup.importlib, "import_module", fake_import_module)

    results = warmup.prewarm_llm_imports()

    assert results["litellm.completion"]["ok"] is False
    assert results["litellm.completion"]["error"] == "ImportError"
    assert results["httpx"]["ok"] is True


# ---------------------------------------------------------------------------
# Provider probes: idempotence, selection, bounded payloads.
# ---------------------------------------------------------------------------


def test_warmup_provider_is_idempotent_per_process(monkeypatch):
    warmup.reset_warmup_state_for_tests()
    instances = _install_fake_client(monkeypatch)
    config = _relay_config()

    first = warmup.warmup_provider("default", "primary", config=config)
    second = warmup.warmup_provider("default", "primary", config=config)

    assert first["outcome"] == "succeeded" and first["errorType"] == ""
    assert second["skipped"] == "already_warmed"
    assert len(instances) == 1
    assert len(instances[0].invocations) == 1
    assert instances[0].closed
    metadata = instances[0].invocations[0]["metadata"]
    assert metadata["llmWarmup"] is True
    assert metadata["disableAutomaticRetries"] is True
    assert metadata["llmMaxOutputTokensOverride"] == 1
    assert instances[0].invocations[0]["messages"] == [{"role": "user", "content": "hi"}]


def test_warmup_provider_caps_timeouts_and_disables_prompt_cache(monkeypatch):
    warmup.reset_warmup_state_for_tests()
    instances = _install_fake_client(monkeypatch)
    config = _relay_config(
        **{
            "llm.profiles.primary.timeout": 120,
            "llm.profiles.primary.connect_timeout": 60,
            "llm.profiles.primary.prompt_cache.mode": "automatic",
        }
    )

    warmup.warmup_provider("default", "primary", config=config, timeout_seconds=15)

    profile = instances[0].config.llm.profiles["primary"]
    assert profile.timeout == 15
    assert profile.connect_timeout == 15
    assert profile.prompt_cache.mode == "disabled"
    # The operator config object itself stays untouched.
    assert config.llm.profiles["primary"].timeout == 120


def test_only_enabled_credentialed_referenced_providers_are_warmed(monkeypatch):
    """Schema v2 is the operator shape: provider identity, enabled flag and
    credential requirements survive intact (v1 test kwargs get inlined per
    profile and drop ``enabled``)."""

    from config.models import AppConfig, LLMConfig, LLMProfile, ProviderConfig

    warmup.reset_warmup_state_for_tests()
    _stub_preload(monkeypatch)
    instances = _install_fake_client(monkeypatch)
    # Machine env (e.g. a real OPENAI_API_KEY) would make "keyless" credentialed
    # through the canonical relay alias; pin resolution to the declared fields.
    monkeypatch.setattr("config.models.get_provider_api_key_env", lambda _kind: None)
    config = AppConfig(
        llm=LLMConfig(
            schema_version=2,
            providers={
                "default": ProviderConfig(
                    provider_id="default",
                    kind="relay",
                    enabled=True,
                    api_key="test-key",
                    base_url="https://relay.example.test/v1",
                ),
                # Referenced but disabled: hidden from warmup like from the picker.
                "ghost": ProviderConfig(
                    provider_id="ghost",
                    kind="relay",
                    api_key="ghost-key",
                    base_url="https://ghost.example.test/v1",
                    enabled=False,
                ),
                # Requires a key that is not resolvable: credentials not ready.
                "keyless": ProviderConfig(
                    provider_id="keyless",
                    kind="relay",
                    enabled=True,
                    base_url="https://keyless.example.test/v1",
                ),
            },
            profiles={
                "primary": LLMProfile(profile_id="primary", provider_id="default", model="chat-model"),
                "aux": LLMProfile(profile_id="aux", provider_id="ghost", model="ghost-model"),
                "keyless": LLMProfile(profile_id="keyless", provider_id="keyless", model="keyless-model"),
            },
        )
    )

    summary = warmup.run_llm_startup_warmup(config=config)

    assert summary["enabled"] is True
    assert [provider["provider"] for provider in summary["providers"]] == ["default"]
    assert len(instances) == 1
    assert instances[0].profile_id == "primary"


def test_run_llm_startup_warmup_is_idempotent_across_runs(monkeypatch):
    warmup.reset_warmup_state_for_tests()
    _stub_preload(monkeypatch)
    instances = _install_fake_client(monkeypatch)
    config = _relay_config()

    warmup.run_llm_startup_warmup(config=config)
    warmup.run_llm_startup_warmup(config=config)

    assert len(instances) == 1


# ---------------------------------------------------------------------------
# Switches: env kill switch and operator config item.
# ---------------------------------------------------------------------------


def test_env_kill_switch_disables_warmup_entirely(monkeypatch):
    warmup.reset_warmup_state_for_tests()
    monkeypatch.setenv("VIBELUTION_LLM_STARTUP_WARMUP", "0")
    instances = _install_fake_client(monkeypatch)
    preloaded: list[str] = []
    monkeypatch.setattr(warmup, "prewarm_llm_imports", lambda: preloaded.append("ran") or {})

    summary = warmup.run_llm_startup_warmup(config=_relay_config())

    assert summary["enabled"] is False
    assert summary["skipped"] == "disabled"
    assert instances == []
    assert preloaded == []


def test_config_item_disables_warmup(monkeypatch):
    warmup.reset_warmup_state_for_tests()
    monkeypatch.delenv("VIBELUTION_LLM_STARTUP_WARMUP", raising=False)
    instances = _install_fake_client(monkeypatch)
    monkeypatch.setattr(warmup, "prewarm_llm_imports", lambda: {})

    config = _relay_config(**{"llm.startup_warmup": False})
    summary = warmup.run_llm_startup_warmup(config=config)

    assert summary["enabled"] is False
    assert instances == []


def test_config_item_disables_warmup_via_default_config_resolution(monkeypatch):
    """The lifecycle owner calls with config=None; the switch must still apply."""

    warmup.reset_warmup_state_for_tests()
    monkeypatch.delenv("VIBELUTION_LLM_STARTUP_WARMUP", raising=False)
    instances = _install_fake_client(monkeypatch)
    monkeypatch.setattr(warmup, "prewarm_llm_imports", lambda: {})
    config = _relay_config(**{"llm.startup_warmup": False})
    monkeypatch.setattr("config.get_config", lambda: config)

    summary = warmup.run_llm_startup_warmup()

    assert summary["enabled"] is False
    assert instances == []


def test_switch_defaults_to_enabled(monkeypatch):
    monkeypatch.delenv("VIBELUTION_LLM_STARTUP_WARMUP", raising=False)
    assert warmup.llm_startup_warmup_enabled() is True
    assert warmup.llm_startup_warmup_enabled(_relay_config()) is True
    for value in ("0", "false", "no", "off"):
        monkeypatch.setenv("VIBELUTION_LLM_STARTUP_WARMUP", value)
        assert warmup.llm_startup_warmup_enabled(_relay_config()) is False


# ---------------------------------------------------------------------------
# Usage ledger exclusion for warmup-marked invocations.
# ---------------------------------------------------------------------------


def _usage_config():
    return make_config(
        **{
            "llm.providers.default.kind": "local",
            "llm.providers.default.requires_api_key": False,
            "llm.providers.default.base_url": "http://localhost:8000/v1",
            "llm.providers.default.context_window": 128000,
            "llm.profiles.primary.provider_id": "default",
            "llm.profiles.primary.model": "custom-ledger-model",
            "llm.profiles.primary.prompt_cache.mode": "disabled",
        }
    )


def _usage_response():
    return {
        "choices": [{"message": {"role": "assistant", "content": "hello", "tool_calls": []}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 90, "completion_tokens": 15, "total_tokens": 105},
    }


def test_record_usage_ledger_event_skips_warmup_marker(monkeypatch):
    recorded: list[object] = []
    monkeypatch.setattr("core.llm.client.record_usage_event", lambda event: recorded.append(event))

    from core.llm.client import _record_usage_ledger_event
    from core.llm.types import UsageStats

    _record_usage_ledger_event(
        usage=UsageStats(input_tokens=1, output_tokens=1, total_tokens=2),
        metadata={"llmWarmup": True},
        provider="relay",
        model="m",
        profile_id="primary",
        transport="chat_completions",
    )
    _record_usage_ledger_event(
        usage=UsageStats(input_tokens=1, output_tokens=1, total_tokens=2),
        metadata={"sessionId": "s"},
        provider="relay",
        model="m",
        profile_id="primary",
        transport="chat_completions",
    )

    assert len(recorded) == 1


def test_warmup_invoke_never_reaches_usage_ledger(tmp_path, monkeypatch):
    from core.infrastructure import developer_sandbox
    from core.llm.client import LLMClient
    from core.llm.usage_ledger import build_usage_summary

    _disable_developer_mode(monkeypatch)
    monkeypatch.setattr(developer_sandbox, "resolve_workspace_home", lambda *args, **kwargs: tmp_path / "workspace")
    monkeypatch.setattr("core.llm.usage_ledger.PROJECT_ROOT", tmp_path)

    client = LLMClient(config=_usage_config(), backend=lambda _payload: _usage_response())
    # A warmup-marked call shares the session id with a real call on purpose:
    # if the marker were dropped anywhere on the invoke path, the warmup
    # invocation would double-count in the session rollup below.
    client.invoke(
        [{"role": "user", "content": "warm"}],
        metadata={"llmWarmup": True, "sessionId": "warm-session"},
    )
    client.invoke([{"role": "user", "content": "real"}], metadata={"sessionId": "warm-session"})

    summary = build_usage_summary(scope="session", session_id="warm-session", project_root=tmp_path)
    assert summary["sessionTokenUsage"]["observedCallCount"] == 1
    assert summary["sessionTokenUsage"]["totalTokens"] == 105


def test_restart_reuses_local_imports_without_waiting_for_routes_or_probe(monkeypatch):
    monkeypatch.setattr("core.web.services.session.directory_runtime.should_skip_directory_runtime_for_pytest", lambda: False)
    monkeypatch.setattr(warmup, "prepare_chat_preload", lambda: True)
    monkeypatch.setattr(warmup, "preload_agent_dependencies", lambda: {})
    monkeypatch.setattr(warmup, "preload_primary_provider_sdk", lambda: {})
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def preload():
        calls.append("sdk")
        entered.set()
        assert release.wait(5)
        return {"sdk": {"ok": True}}

    monkeypatch.setattr(warmup, "preload_chat_dependencies", preload)
    monkeypatch.setattr(lifecycle, "_resume_restart_marker_sessions_on_startup",
                        lambda **kw: calls.append("resume"))
    monkeypatch.setattr(lifecycle, "_llm_startup_warmup_worker", lambda timings: calls.append(timings["imports"]))
    monkeypatch.setenv("VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS", "0")

    async def run():
        app = FastAPI()
        app.state.web_routes_ready_event = asyncio.Event()
        app.state.web_bootstrap_routes_ready_event = asyncio.Event()
        app.state.web_bootstrap_routes_ready_event.set()
        jobs = StartupJobGroup()
        directory = asyncio.create_task(asyncio.sleep(0))
        imports = jobs.start_async("local", lifecycle._preload_chat_imports(app, jobs))
        probe = jobs.start_async("probe", lifecycle._run_llm_warmup_after_routes_ready(
            app, startup_jobs=jobs, local_imports=imports))
        marker = jobs.start_async("marker", lifecycle._run_restart_marker_resume_after_directory(
            directory, jobs, imports))
        sweep = jobs.start_async("sweep", lifecycle._run_session_recovery_after_first_frame(
            None, directory, jobs, lambda: calls.append("sweep"),
            worker_name="test-sweep", marker_resume=marker))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            await asyncio.sleep(.04)
            assert calls == ["sdk"] and not marker.done()
        finally:
            release.set()
        await asyncio.wait_for(asyncio.gather(marker, sweep), 2)
        assert calls == ["sdk", "resume", "sweep"] and not probe.done()
        app.state.web_routes_ready_event.set()
        await asyncio.wait_for(probe, 2)
        assert calls == ["sdk", "resume", "sweep", {"sdk": {"ok": True}}]

    asyncio.run(run())


def test_restart_survives_stuck_or_failed_imports_and_respects_shutdown(monkeypatch):
    calls = []
    monkeypatch.setattr(lifecycle, "_resume_restart_marker_sessions_on_startup",
                        lambda **kw: calls.append("resumed"))
    monkeypatch.setattr(lifecycle, "_DEFAULT_STARTUP_PREWARM_STAGGER_SECONDS", .02)

    async def run():
        jobs = StartupJobGroup()
        directory = asyncio.create_task(asyncio.sleep(0))
        imports = asyncio.get_running_loop().create_future()
        await asyncio.wait_for(lifecycle._run_restart_marker_resume_after_directory(directory, jobs, imports), 1)
        assert calls == ["resumed"] and not imports.done()
        imports.set_exception(ImportError("unavailable"))
        assert isinstance(imports.exception(), ImportError)
        await lifecycle._run_restart_marker_resume_after_directory(directory, jobs, imports)
        assert calls == ["resumed", "resumed"]
        jobs.request_stop()
        task = asyncio.create_task(lifecycle._run_restart_marker_resume_after_directory(directory, jobs, imports))
        await asyncio.wait({task}, timeout=1)
        assert task.cancelled() and len(calls) == 2

    asyncio.run(run())


def test_sdk_import_batches_collection_only_during_litellm(monkeypatch):
    import gc

    original = gc.get_threshold()
    seen = {}

    def load(targets):
        for name, module, _ in targets:
            seen[name] = (module, gc.get_threshold())
        return dict.fromkeys((name for name, *_ in targets), {"ok": True})

    monkeypatch.setattr(warmup, "prewarm_llm_imports", load)
    try:
        gc.set_threshold(700, 12, 14)
        warmup.preload_chat_dependencies()
        warmup._preload_litellm_dependencies()
        assert seen["httpx"][1] == seen["openai"][1] == (700, 12, 14)
        assert seen["litellm.completion"][1] == (8000, 12, 14)
        assert gc.get_threshold() == (700, 12, 14)

        def fail(targets):
            if targets[0][1] == "litellm":
                assert gc.get_threshold() == (8000, 12, 14)
                raise ImportError("unavailable")
            return {}

        monkeypatch.setattr(warmup, "prewarm_llm_imports", fail)
        with pytest.raises(ImportError):
            warmup._preload_litellm_dependencies()
        assert gc.get_threshold() == (700, 12, 14)

        monkeypatch.setattr(warmup, "prewarm_llm_imports", load)
        for threshold in (0, 12000):
            gc.set_threshold(threshold, 12, 14)
            warmup._preload_litellm_dependencies()
            assert seen["litellm.completion"][1] == (threshold, 12, 14)
            assert gc.get_threshold() == (threshold, 12, 14)

        def host_changed(targets):
            if targets[0][1] == "litellm":
                gc.set_threshold(9000, 13, 15)
            return {}

        gc.set_threshold(700, 12, 14)
        monkeypatch.setattr(warmup, "prewarm_llm_imports", host_changed)
        warmup._preload_litellm_dependencies()
        assert gc.get_threshold() == (9000, 13, 15)
    finally:
        gc.set_threshold(*original)


def test_early_chat_imports_leave_litellm_to_existing_provider_worker(monkeypatch):
    calls = []

    def load(targets):
        calls.extend(label for label, *_ in targets)
        return {label: {"ok": label != "litellm.responses", "ms": 1} for label, *_ in targets}

    monkeypatch.setattr(warmup, "prewarm_llm_imports", load)
    monkeypatch.setattr(warmup, "_active_provider_profile_pairs", lambda config: [])
    early = {**warmup.preload_chat_dependencies(), **warmup.preload_agent_dependencies()}
    assert {"openai", "httpx", "agent"} <= early.keys()
    assert not any(label.startswith("litellm.") for label in calls)

    summary = warmup.run_llm_startup_warmup(config=_relay_config(), preload=early)
    assert len(calls) == len(set(calls)) == len(warmup._LLM_CALL_PATH_IMPORTS)
    assert summary["preloadTotalMs"] == len(calls)
    assert summary["preloadFailures"] == ["litellm.responses"]
    assert "litellm.responses" not in early


def test_knowledge_warmup_waits_for_routes_and_uses_background_worker(monkeypatch):
    from core.web.services.team_knowledge import semantic

    monkeypatch.setattr(
        "core.web.services.session.directory_runtime.should_skip_directory_runtime_for_pytest",
        lambda: False,
    )
    calls = []
    monkeypatch.setattr(semantic, "warm_prepared_model", lambda: calls.append(threading.get_ident()))
    app = FastAPI()

    async def exercise():
        app.state.web_routes_ready_event = asyncio.Event()
        jobs = StartupJobGroup()
        task = jobs.start_async("knowledge-test", lifecycle._warm_knowledge_after_routes_ready(app, jobs))
        await asyncio.sleep(0)
        assert not calls
        app.state.web_routes_ready_event.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(exercise())
    assert len(calls) == 1 and calls[0] != threading.get_ident()


@pytest.mark.skipif(
    lifecycle.sys.implementation.name != "cpython" or lifecycle.sys.version_info[:2] != (3, 12),
    reason="standalone CPython 3.12 workbench policy",
)
def test_chat_import_budget_restores_on_cancellation_and_respects_host_changes():
    import gc

    original = gc.get_threshold()
    enabled = gc.isenabled()
    try:
        gc.enable()
        gc.set_threshold(4096, 10, 10)
        with pytest.raises(asyncio.CancelledError), lifecycle._chat_import_budget():
            assert gc.get_threshold()[0] > 4096
            raise asyncio.CancelledError
        assert gc.get_threshold() == (4096, 10, 10)

        gc.disable()
        with lifecycle._chat_import_budget():
            assert gc.get_threshold() == (4096, 10, 10)
        gc.enable()
        with lifecycle._chat_import_budget():
            gc.set_threshold(7654, 11, 12)
        assert gc.get_threshold() == (7654, 11, 12)
        with lifecycle._chat_import_budget():
            assert gc.get_threshold() == (7654, 11, 12)
    finally:
        gc.set_threshold(*original)
        if not enabled:
            gc.disable()
