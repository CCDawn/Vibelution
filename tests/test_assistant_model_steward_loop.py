"""Background steward loop, fingerprint recheck and failure-entry tests."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import suppress

import pytest

from core.assistant_runtime import model_steward_loop as steward


@pytest.fixture(autouse=True)
def _isolated_steward_env(tmp_path, monkeypatch):
    config_path = tmp_path / "operator" / "config.toml"
    config_path.parent.mkdir()
    config_path.write_text("", encoding="utf-8")
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("VIBELUTION_CONFIG_HOME", str(config_path.parent))
    monkeypatch.setattr(steward, "_record_round_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(steward, "MODEL_STEWARD_STARTUP_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_BLOCKED_POLL_SECONDS", 0.01)
    monkeypatch.setattr(steward, "MODEL_STEWARD_ERROR_RETRY_SECONDS", 0.01)
    yield config_path


def _report(source="background", ok=True, status="completed", **extra):
    return {
        "ok": ok,
        "status": status,
        "stateStatus": "ready" if ok else "unavailable",
        "roundId": "round-test",
        "source": source,
        "checkedAt": "2026-12-17T02:00:00+00:00",
        "lastAttemptAt": "2026-12-17T02:00:00+00:00",
        "nextCheckAt": "2026-12-17T08:00:00+00:00",
        "budget": {"roundBudget": 20},
        "summary": {},
        "changes": [],
        "bindingChanges": [],
        "proposals": [],
        "unresolved": [],
        "deferred": [],
        "warnings": [],
        "providers": [],
        "errors": [],
        "rollback": [],
        **extra,
    }


async def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.005)
    return predicate()


def test_constants_keep_the_approved_budget_interval_and_backoff():
    assert steward.MODEL_STEWARD_INTERVAL_SECONDS == 21600
    assert steward.MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS == 60
    assert steward.MODEL_STEWARD_ROUND_BUDGET == 20
    assert steward.MODEL_STEWARD_MAX_PROBES_PER_MODEL == 3
    assert steward.MODEL_STEWARD_SUCCESS_CACHE_SECONDS == 21600
    assert steward.MODEL_STEWARD_FAILURE_BACKOFF_SECONDS == (900, 3600, 21600)
    assert steward.MODEL_STEWARD_MAX_PROVIDER_IDS == 16


def test_loop_runs_once_after_startup_then_on_the_interval(monkeypatch):
    calls = []

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 3600.0)

    async def scenario():
        published = []
        task = asyncio.create_task(steward.maintain_model_steward(publish=published.append))
        try:
            assert await _wait_until(lambda: len(calls) >= 1)
            await asyncio.sleep(0.05)
            assert len(calls) == 1
            assert calls[0]["source"] == "background"
            assert calls[0]["repair_bindings"] is True
            assert calls[0]["round_budget"] == 20
            assert published and published[-1]["status"] == "ready"
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_loop_repeats_on_the_configured_interval_and_publishes(monkeypatch):
    calls = []
    monkeypatch.setattr(steward, "run_model_steward_check",
                        lambda **kwargs: calls.append(kwargs) or _report(**{"source": kwargs.get("source", "background")}))
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 0.03)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 3600.0)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: len(calls) >= 2)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_config_fingerprint_change_triggers_single_provider_recheck(monkeypatch):
    calls = []
    requests = []
    reads = {"count": 0}

    def fake_read(_path=None):
        reads["count"] += 1
        if reads["count"] <= 1:
            return {"relay_a": "fp-a-1", "relay_b": "fp-b-1"}
        return {"relay_a": "fp-a-2", "relay_b": "fp-b-1"}

    def fake_round(*args, **kwargs):
        requests.append({"provider_id": args[0] if args else kwargs.get("provider_id"), **kwargs})
        return {"ok": True, "providerId": kwargs.get("provider_id") or (args[0] if args else "")}

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "read_provider_fingerprints", fake_read)
    monkeypatch.setattr(steward, "_request_provider_recheck", fake_round)
    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.01)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: any(call.get("source") == "config_changed" for call in calls))
            changed = next(call for call in calls if call.get("source") == "config_changed")
            assert changed["force_provider_ids"] == ["relay_a"]
            assert changed["round_budget"] == 20
            assert changed["repair_bindings"] is False
            assert requests
            assert requests[0]["provider_id"] == "relay_a"
            assert requests[0]["reason"] == "config_changed"
            assert all(request["provider_id"] != "relay_b" for request in requests)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_real_provider_fingerprints_ignore_unrelated_config_changes(tmp_path, monkeypatch, _isolated_steward_env):
    config_path = _isolated_steward_env
    template = """[llm]
schema_version = 2

[llm.providers.relay_a]
label = "Relay A"
driver = "openai"
base_url = "https://a.example/v1"
auth_kind = "none"
credential_ref = "none"

[llm.providers.relay_a.protocols]
default = "responses"
allowed = ["responses"]

[llm.providers.relay_a.models.good]
upstream_id = "good-model"
label = "Good"

[llm.providers.relay_b]
label = "Relay B"
driver = "openai"
base_url = "https://b.example/v1"
auth_kind = "none"
credential_ref = "none"

[llm.providers.relay_b.protocols]
default = "responses"
allowed = ["responses"]
"""
    config_path.write_text(template, encoding="utf-8")
    baseline = steward.read_provider_fingerprints()
    assert set(baseline) == {"relay_a", "relay_b"}

    # Unrelated sections must not change fingerprints.
    config_path.write_text(template + '\n[ui]\nlanguage = "zh"\n', encoding="utf-8")
    same = steward.read_provider_fingerprints()
    assert same == baseline
    assert steward.changed_provider_ids(baseline, same) == []

    # Provider and model fields (label/upstream_id/enabled) are model-aware.
    provider_label = template.replace('label = "Relay A"', 'label = "Renamed A"')
    config_path.write_text(provider_label, encoding="utf-8")
    assert steward.changed_provider_ids(baseline, steward.read_provider_fingerprints()) == ["relay_a"]

    model_label = template.replace('label = "Good"', 'label = "Good Renamed"')
    config_path.write_text(model_label, encoding="utf-8")
    assert steward.changed_provider_ids(baseline, steward.read_provider_fingerprints()) == ["relay_a"]

    model_disabled = template.replace('label = "Good"\n', 'label = "Good"\nenabled = false\n')
    assert model_disabled != template
    config_path.write_text(model_disabled, encoding="utf-8")
    assert steward.changed_provider_ids(baseline, steward.read_provider_fingerprints()) == ["relay_a"]

    model_upstream = template.replace('upstream_id = "good-model"', 'upstream_id = "good-model-v2"')
    config_path.write_text(model_upstream, encoding="utf-8")
    assert steward.changed_provider_ids(baseline, steward.read_provider_fingerprints()) == ["relay_a"]

    # Changing one provider's connection triggers only it.
    changed_text = template.replace("https://b.example/v1", "https://b2.example/v1")
    config_path.write_text(changed_text, encoding="utf-8")
    changed = steward.read_provider_fingerprints()
    assert steward.changed_provider_ids(baseline, changed) == ["relay_b"]

    # Missing/corrupt config raises so the loop can preserve old fingerprints.
    config_path.write_text("[llm\n", encoding="utf-8")
    with pytest.raises(ValueError):
        steward.read_provider_fingerprints()


def test_provider_config_fingerprint_covers_models_and_ignores_secret_keys():
    provider = {
        "label": "Relay",
        "base_url": "https://relay.example/v1",
        "credential_ref": "relay_key",
        "api_key": "SECRET-ONE",
        "headers": {"Authorization": "Bearer SECRET-ONE"},
        "models": {
            "good": {"upstream_id": "good-model", "enabled": True, "label": "Good"},
        },
    }
    same_secret = {
        **provider,
        "api_key": "SECRET-TWO",
        "headers": {"Authorization": "Bearer SECRET-TWO"},
    }
    changed_model = {
        **provider,
        "models": {
            "good": {"upstream_id": "good-model-v2", "enabled": False, "label": "Good"},
        },
    }
    first = steward.provider_config_fingerprint(provider)
    assert first == steward.provider_config_fingerprint(same_secret)
    assert first != steward.provider_config_fingerprint(changed_model)


def test_loop_real_config_change_runs_only_changed_provider(monkeypatch, _isolated_steward_env):
    config_path = _isolated_steward_env
    config_path.write_text("""[llm]
schema_version = 2

[llm.providers.relay_a]
driver = "openai"
base_url = "https://a.example/v1"
auth_kind = "none"
credential_ref = "none"

[llm.providers.relay_b]
driver = "openai"
base_url = "https://b.example/v1"
auth_kind = "none"
credential_ref = "none"
""", encoding="utf-8")
    calls = []
    requests = []
    reads = {"count": 0}
    real_read = steward.read_provider_fingerprints

    def counted_read(path=None):
        reads["count"] += 1
        return real_read(path)

    def fake_request(provider_id, *, reason, **kwargs):
        requests.append((provider_id, reason))
        return {"ok": True, "providerId": provider_id, "reason": reason}

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "read_provider_fingerprints", counted_read)
    monkeypatch.setattr(steward, "_request_provider_recheck", fake_request)
    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.01)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: reads["count"] >= 2)
            config_path.write_text(config_path.read_text(encoding="utf-8").replace(
                "https://b.example/v1", "https://b2.example/v1"
            ), encoding="utf-8")
            assert await _wait_until(lambda: any(call.get("source") == "config_changed" for call in calls))
            changed = next(call for call in calls if call.get("source") == "config_changed")
            assert changed["force_provider_ids"] == ["relay_b"]
            assert changed["round_budget"] == 20
            assert requests == [("relay_b", "config_changed")]
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_single_provider_recheck_caps_budget_at_twenty(monkeypatch):
    round_calls = []
    requests = []

    def fake_round(**kwargs):
        round_calls.append(kwargs)
        requested = kwargs.get("round_budget", 20)
        return {
            "ok": True,
            "budget": {
                "roundBudget": requested,
                "maxCalls": requested,
                "usedCalls": 0,
                "remainingCalls": requested,
            },
        }

    monkeypatch.setattr(steward, "_run_config_steward_round", fake_round)
    monkeypatch.setattr(steward, "_request_provider_recheck",
                        lambda provider_id, *, reason, **kwargs: requests.append((provider_id, reason)) or {"ok": True})

    result = steward.handle_config_changes(["relay_a"])
    assert result["ok"] is True
    assert requests == [("relay_a", "config_changed")]
    assert len(round_calls) == 1
    assert round_calls[0]["force_provider_ids"] == ["relay_a"]
    assert round_calls[0]["round_budget"] == 20

    capped = steward.run_model_steward_check(
        force_provider_ids=["relay_a"],
        repair_bindings=False,
        round_budget=99,
    )
    assert capped["ok"] is True
    assert round_calls[-1]["round_budget"] == 20

    zero = steward.run_model_steward_check(
        force_provider_ids=["relay_a"],
        repair_bindings=False,
        round_budget=0,
    )
    assert zero["ok"] is True
    assert round_calls[-1]["round_budget"] == 0
    assert zero["budget"]["roundBudget"] == 0
    assert zero["limits"]["roundBudget"] == 0
    assert zero["limits"]["maxCalls"] == 0


def test_round_in_progress_skip_does_not_run_bindings_or_overwrite_state(monkeypatch):
    existing_next = "2099-01-01T00:00:00+00:00"
    steward.save_model_steward_report(
        _report(source="background", nextCheckAt=existing_next),
        next_check_at=existing_next,
    )
    state_path = steward.resolve_model_steward_state_path()
    before = state_path.read_bytes()
    calls = []

    def fake_round(**kwargs):
        calls.append(("service", kwargs))
        return {
            "ok": True,
            "status": "skipped",
            "skipped": True,
            "reason": "round_in_progress",
            "budget": {"maxCalls": 20, "usedCalls": 0, "remainingCalls": 20},
            "providers": [],
            "models": [],
            "changes": [],
            "proposals": [],
        }

    def fake_repair(**kwargs):
        calls.append(("binding", kwargs))
        return {"ok": True, "applied": True, "changed": []}

    monkeypatch.setattr(steward, "_run_config_steward_round", fake_round)
    monkeypatch.setattr(steward, "_repair_agent_bindings", fake_repair)
    result = steward.run_model_steward_check(repair_bindings=True)
    assert [name for name, _ in calls] == ["service"]
    assert result["ok"] is True
    assert result["status"] == "skipped"
    assert result["skipped"] is True
    assert result["reason"] == "round_in_progress"
    assert "stateSaved" not in result
    assert state_path.read_bytes() == before


def test_round_exception_is_isolated_and_next_round_still_runs(monkeypatch):
    calls = []

    def flaky_check(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("SECRET https://internal.example/v1")
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "run_model_steward_check", flaky_check)
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 3600.0)

    async def scenario():
        published = []
        task = asyncio.create_task(steward.maintain_model_steward(publish=published.append))
        try:
            assert await _wait_until(lambda: len(calls) >= 2)
            assert any(item.get("status") == "unavailable" and item.get("error") == "maintenance_loop_error"
                       for item in published if isinstance(item, dict))
            assert any(item.get("status") == "ready" for item in published if isinstance(item, dict))
            assert all("SECRET" not in json.dumps(item, ensure_ascii=False) for item in published if isinstance(item, dict))
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_loop_cancel_is_safe_and_sets_stop_event(monkeypatch):
    calls = []
    monkeypatch.setattr(steward, "run_model_steward_check", lambda **kwargs: calls.append(kwargs) or _report())
    monkeypatch.setattr(steward, "MODEL_STEWARD_STARTUP_DELAY_SECONDS", 10.0)

    async def scenario():
        stop_event = threading.Event()
        task = asyncio.create_task(steward.maintain_model_steward(stop_event=stop_event))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stop_event.is_set()
        assert calls == []

    asyncio.run(scenario())


def test_loop_skips_rounds_while_blocked_and_resumes_after_unblock(monkeypatch):
    calls = []
    state = {"blocked": True}
    monkeypatch.setattr(steward, "run_model_steward_check",
                        lambda **kwargs: calls.append(kwargs) or _report(source=kwargs.get("source", "background")))
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 3600.0)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward(blocked=lambda: state["blocked"]))
        try:
            await asyncio.sleep(0.05)
            assert calls == []
            state["blocked"] = False
            assert await _wait_until(lambda: len(calls) >= 1)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_in_process_rounds_never_overlap(monkeypatch):
    active = {"count": 0, "max": 0}
    lock = threading.Lock()

    def fake_round(**kwargs):
        with lock:
            active["count"] += 1
            active["max"] = max(active["max"], active["count"])
        time.sleep(0.05)
        with lock:
            active["count"] -= 1
        return {"ok": True, "budget": {"roundBudget": 20}}

    monkeypatch.setattr(steward, "_run_config_steward_round", fake_round)
    results = []

    def worker():
        results.append(steward.run_model_steward_check(repair_bindings=False))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2)
    assert len(results) == 2 and all(result["ok"] is True for result in results)
    assert active["max"] == 1


def test_config_read_failure_preserves_previous_state_and_fingerprints(monkeypatch):
    calls = []
    fail = {"value": False}

    def fake_read(_path=None):
        if fail["value"]:
            raise ValueError("EXISTING_CONFIG_UNAVAILABLE")
        return {"relay_a": "fp-a"}

    def fake_check(**kwargs):
        calls.append(kwargs)
        report = _report(source=kwargs.get("source", "background"))
        steward.save_model_steward_report(report)
        return report

    monkeypatch.setattr(steward, "read_provider_fingerprints", fake_read)
    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.01)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            state_path = steward.resolve_model_steward_state_path()
            assert await _wait_until(lambda: state_path.exists() and len(calls) == 1)
            before = state_path.read_bytes()
            fail["value"] = True
            await asyncio.sleep(0.06)
            assert state_path.read_bytes() == before
            assert len(calls) == 1
            fail["value"] = False
            await asyncio.sleep(0.03)
            assert len(calls) == 1
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_notify_model_call_failure_is_safe_and_parses_provider(monkeypatch):
    calls = []

    def fake_request(provider_id, *, reason, **kwargs):
        calls.append((provider_id, reason, kwargs))
        return {"ok": True, "providerId": provider_id, "reason": reason}

    monkeypatch.setattr(steward, "_request_provider_recheck", fake_request)

    # Without active steward state the hook is closed by default (no pollution).
    gated = steward.notify_model_call_failure("relay_a/model-key", error_type="timeout")
    assert gated["ok"] is True and gated["scheduled"] is False
    assert gated["gate"] == "steward_inactive"
    assert calls == []

    # A pre-created state directory without a state file keeps the hook closed.
    steward.resolve_model_steward_state_path().parent.mkdir(parents=True, exist_ok=True)
    bare_dir = steward.notify_model_call_failure("relay_a/model-key", error_type="timeout")
    assert bare_dir["ok"] is True and bare_dir["scheduled"] is False
    assert bare_dir["gate"] == "steward_inactive"
    assert calls == []

    # Active state (or explicit injection) opens the hook.
    steward.save_model_steward_report(_report())
    result = steward.notify_model_call_failure("relay_a/model-key", error_type="timeout")
    assert result["ok"] is True and result["scheduled"] is True
    assert result["providerId"] == "relay_a" and result["reason"] == "call_failure"
    assert result["errorType"] == "timeout"
    assert calls and calls[0][0] == "relay_a" and calls[0][1] == "call_failure"

    calls.clear()
    injected = steward.notify_model_call_failure(
        "relay_b/model-key", error_type="timeout", active=True
    )
    assert injected["scheduled"] is True and calls and calls[0][0] == "relay_b"

    calls.clear()
    for invalid in ("", "model-only", "BAD/model", None, "https://x.example/a/b"):
        denied = steward.notify_model_call_failure(invalid, active=True)
        assert denied["ok"] is False and denied["scheduled"] is False
        assert calls == []

    def raising_request(provider_id, **kwargs):
        raise RuntimeError("SECRET https://relay.example/v1")

    monkeypatch.setattr(steward, "_request_provider_recheck", raising_request)
    failed = steward.notify_model_call_failure("relay_a/model-key")
    assert failed["ok"] is False and failed["scheduled"] is False
    assert failed["error"] == "recheck_request_failed"
    assert "SECRET" not in json.dumps(failed, ensure_ascii=False)
    assert "https://" not in json.dumps(failed, ensure_ascii=False).lower()


def test_is_cancel_requested_supports_callable_event_and_token_fail_closed():
    assert steward.is_cancel_requested(None) is False

    event = threading.Event()
    assert steward.is_cancel_requested(event) is False
    event.set()
    assert steward.is_cancel_requested(event) is True

    token_event = threading.Event()

    class Token:
        _vibelution_stop_event = token_event

        def __init__(self):
            self.calls = 0

        def __call__(self):
            self.calls += 1
            raise AssertionError("stop token must not be called directly")

    token = Token()
    assert steward.is_cancel_requested(token) is False
    assert token.calls == 0
    token_event.set()
    assert steward.is_cancel_requested(token) is True
    assert token.calls == 0

    assert steward.is_cancel_requested(lambda: False) is False
    assert steward.is_cancel_requested(lambda: True) is True
    assert steward.is_cancel_requested(lambda: "stop_requested") is True
    assert steward.is_cancel_requested(lambda: "") is False

    def raising():
        raise RuntimeError("checker exploded")

    assert steward.is_cancel_requested(raising) is True


@pytest.mark.parametrize("kind", ["event", "token"])
def test_round_accepts_event_or_token_cancel_checker(monkeypatch, kind):
    stop_event = threading.Event()
    calls = []
    captured = {}

    class Token:
        _vibelution_stop_event = stop_event

        def __init__(self):
            self.calls = 0

        def __call__(self):
            self.calls += 1
            raise AssertionError("stop token must not be called directly")

    token = Token()
    checker = stop_event if kind == "event" else token

    def fake_round(**kwargs):
        calls.append("service")
        captured["service"] = kwargs.get("cancel_checker")
        return {
            "ok": True,
            "budget": {"maxCalls": 20, "usedCalls": 0, "remainingCalls": 20},
            "providers": [],
            "changes": [],
            "proposals": [],
        }

    def fake_repair(**kwargs):
        calls.append("binding")
        captured["binding"] = kwargs.get("cancel_checker")
        return {"ok": True, "applied": True, "changed": []}

    monkeypatch.setattr(steward, "_run_config_steward_round", fake_round)
    monkeypatch.setattr(steward, "_repair_agent_bindings", fake_repair)
    result = steward.run_model_steward_check(repair_bindings=True, cancel_checker=checker)
    assert result["ok"] is True and result["status"] == "completed"
    assert calls == ["service", "binding"]
    assert callable(captured.get("service")) and callable(captured.get("binding"))
    assert captured["service"]() is False
    assert captured["binding"]() is False
    if kind == "token":
        assert token.calls == 0

    calls.clear()
    stop_event.set()
    skipped = steward.run_model_steward_check(repair_bindings=True, cancel_checker=checker)
    assert skipped["status"] == "skipped" and skipped["reason"] == "blocked_or_stopping"
    assert calls == []
    if kind == "token":
        assert token.calls == 0


def test_unprocessed_changed_provider_ids_uses_state_fingerprint_and_current_only():
    assert steward.unprocessed_changed_provider_ids(
        {"relay_a": "fp1", "relay_removed": "fp-old"},
        {"relay_a": "fp2"},
        {},
    ) == ["relay_a"]
    assert steward.unprocessed_changed_provider_ids(
        {"relay_a": "fp1"},
        {"relay_a": "fp2"},
        {"relay_a": "fp2"},
    ) == []
    assert steward.unprocessed_changed_provider_ids(
        {"relay_a": "fp1"},
        {"relay_a": "fp2"},
        {"relay_a": "fp1"},
    ) == ["relay_a"]
    assert steward.unprocessed_changed_provider_ids(
        {"relay_a": "fp1", "relay_removed": "fp-old"},
        {"relay_a": "fp1"},
        {"relay_removed": "fp-old"},
    ) == []


def test_host_lifespan_starts_and_cancels_model_steward(monkeypatch):
    from fastapi.testclient import TestClient

    from core.assistant_runtime import host

    started = threading.Event()
    stopped = threading.Event()
    observed = {}

    async def fake_maintain(**kwargs):
        started.set()
        observed["stopEvent"] = kwargs.get("stop_event")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            observed["stopSetBeforeCancel"] = bool(
                observed["stopEvent"] is not None and observed["stopEvent"].is_set()
            )
            stopped.set()
            raise

    monkeypatch.setattr(steward, "maintain_model_steward", fake_maintain)

    class Native:
        assistant = {"agentId": "local-assistant", "directSessionId": "native-session"}

        def bootstrap(self):
            return {"assistant": self.assistant}

        def shutdown(self):
            return {"closed": True}

    token = "private-test-token-1234567890"
    app = host.create_app(native=Native(), token=token)
    with TestClient(app, base_url="http://127.0.0.1"):
        assert started.wait(2.0)
    assert stopped.wait(2.0)
    assert observed.get("stopEvent") is not None
    assert observed.get("stopSetBeforeCancel") is True


def test_handle_config_changes_preserves_existing_next_check_at_before_save(monkeypatch):
    round_calls = []
    monkeypatch.setattr(
        steward,
        "_run_config_steward_round",
        lambda **kwargs: round_calls.append(kwargs)
        or {"ok": True, "budget": {"maxCalls": 20}, "providers": [], "changes": [], "proposals": []},
    )
    monkeypatch.setattr(
        steward,
        "_request_provider_recheck",
        lambda provider_id, *, reason, **kwargs: {"ok": True, "providerId": provider_id, "reason": reason},
    )
    existing_next = "2099-01-01T00:00:00+00:00"
    steward.save_model_steward_report(
        _report(source="background", nextCheckAt=existing_next),
        next_check_at=existing_next,
    )
    result = steward.handle_config_changes(["relay_a"])
    state_path = steward.resolve_model_steward_state_path()
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert result["nextCheckAt"] == existing_next
    assert saved["nextCheckAt"] == existing_next
    assert saved["changedProviderIds"] == ["relay_a"]
    assert saved["recheckRequests"][0]["providerId"] == "relay_a"


def _write_w3_state(config_path, payload):
    from config.paths import resolve_model_steward_state_path as resolve_w3_state_path

    path = resolve_w3_state_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_watch_tick_consumes_pending_rechecks_as_scoped_round(monkeypatch, _isolated_steward_env):
    config_path = _isolated_steward_env
    _write_w3_state(
        config_path,
        {
            "schemaVersion": 1,
            "pendingRechecks": {
                "relay_a": {"reason": "call_failure", "requestedAt": "2026-12-17T00:00:00+00:00"},
            },
            "providers": {},
            "models": {},
            "audit": [],
            "updatedAt": "",
        },
    )
    calls = []

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {"relay_a": "fp"})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.02)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: any(call.get("source") == "recheck_due" for call in calls))
            scoped = next(call for call in calls if call.get("source") == "recheck_due")
            assert scoped["force_provider_ids"] == ["relay_a"]
            assert scoped["repair_bindings"] is False
            assert scoped["round_budget"] <= 20
            assert scoped.get("next_check_at")
            assert callable(scoped.get("cancel_checker"))
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_watch_tick_triggers_expired_backoff_and_next_check_only(monkeypatch, _isolated_steward_env):
    config_path = _isolated_steward_env
    _write_w3_state(
        config_path,
        {
            "schemaVersion": 1,
            "pendingRechecks": {},
            "providers": {
                "relay_past": {"backoffUntil": "2000-01-01T00:00:00+00:00", "failureKind": "timeout"},
                "relay_future": {"backoffUntil": "2999-01-01T00:00:00+00:00", "failureKind": "timeout"},
                "relay_due_cache": {"nextCheckAt": "2000-01-01T00:00:00+00:00"},
                "relay_fresh": {"nextCheckAt": "2999-01-01T00:00:00+00:00"},
            },
            "models": {},
            "audit": [],
            "updatedAt": "",
        },
    )
    calls = []

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(
        steward,
        "read_provider_fingerprints",
        lambda _path=None: {
            "relay_past": "fp-past",
            "relay_future": "fp-future",
            "relay_due_cache": "fp-due",
            "relay_fresh": "fp-fresh",
        },
    )
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.02)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: any(call.get("source") == "recheck_due" for call in calls))
            scoped = next(call for call in calls if call.get("source") == "recheck_due")
            assert set(scoped["force_provider_ids"]) == {"relay_past", "relay_due_cache"}
            assert scoped["repair_bindings"] is False
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_watch_tick_does_not_busy_recheck_future_backoff(monkeypatch, _isolated_steward_env):
    config_path = _isolated_steward_env
    _write_w3_state(
        config_path,
        {
            "schemaVersion": 1,
            "pendingRechecks": {},
            "providers": {
                "relay_future": {"backoffUntil": "2999-01-01T00:00:00+00:00", "failureKind": "timeout"},
            },
            "models": {},
            "audit": [],
            "updatedAt": "",
        },
    )
    calls = []

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {"relay_future": "fp-future"})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.02)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: len(calls) >= 1)
            await asyncio.sleep(0.08)
            assert not any(call.get("source") == "recheck_due" for call in calls)
            assert len(calls) == 1
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_watch_tick_ignores_removed_provider_pending_and_backoff(monkeypatch, _isolated_steward_env):
    config_path = _isolated_steward_env
    _write_w3_state(
        config_path,
        {
            "schemaVersion": 1,
            "pendingRechecks": {"relay_removed": {"reason": "call_failure"}},
            "providers": {
                "relay_removed": {"backoffUntil": "2000-01-01T00:00:00+00:00", "failureKind": "timeout"},
            },
            "models": {},
            "audit": [],
            "updatedAt": "",
        },
    )
    calls = []

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {"relay_a": "fp"})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.02)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: len(calls) >= 1)
            await asyncio.sleep(0.08)
            assert not any(call.get("source") == "recheck_due" for call in calls)
            assert len(calls) == 1
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_watch_pending_backoff_suppresses_until_expiry(monkeypatch, _isolated_steward_env):
    config_path = _isolated_steward_env
    future_state = {
        "schemaVersion": 1,
        "pendingRechecks": {"relay_a": {"reason": "call_failure"}},
        "providers": {
            "relay_a": {"backoffUntil": "2999-01-01T00:00:00+00:00", "failureKind": "timeout"},
        },
        "models": {},
        "audit": [],
        "updatedAt": "",
    }
    _write_w3_state(config_path, future_state)
    calls = []

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {"relay_a": "fp"})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.02)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: len(calls) >= 1)
            await asyncio.sleep(0.08)
            assert not any(call.get("source") == "recheck_due" for call in calls)
            expired_state = {
                **future_state,
                "providers": {
                    "relay_a": {"backoffUntil": "2000-01-01T00:00:00+00:00", "failureKind": "timeout"},
                },
            }
            _write_w3_state(config_path, expired_state)
            assert await _wait_until(lambda: any(call.get("source") == "recheck_due" for call in calls))
            scoped = next(call for call in calls if call.get("source") == "recheck_due")
            assert scoped["force_provider_ids"] == ["relay_a"]
            assert scoped["repair_bindings"] is False
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_watch_busy_round_keeps_pending_without_busy_spin(monkeypatch, _isolated_steward_env):
    config_path = _isolated_steward_env
    _write_w3_state(
        config_path,
        {
            "schemaVersion": 1,
            "pendingRechecks": {"relay_b": {"reason": "call_failure"}},
            "providers": {},
            "models": {},
            "audit": [],
            "updatedAt": "",
        },
    )
    calls = []

    def fake_check(**kwargs):
        calls.append(kwargs)
        if kwargs.get("source") == "recheck_due":
            return _report(
                source="recheck_due",
                ok=True,
                status="skipped",
                skipped=True,
                reason="round_in_progress",
            )
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {"relay_b": "fp"})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.02)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: any(call.get("source") == "recheck_due" for call in calls))
            await asyncio.sleep(0.1)
            assert len([call for call in calls if call.get("source") == "recheck_due"]) == 1
            state, problem = steward.read_model_steward_service_state(config_path)
            assert problem == "" and "relay_b" in (state or {}).get("pendingRechecks", {})
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_watch_refreshes_fingerprints_after_scoped_round_without_self_trigger(
    monkeypatch, _isolated_steward_env
):
    config_path = _isolated_steward_env
    fp_map = {"relay_a": "fp1"}
    reads = {"count": 0}
    calls = []

    def fake_read(_path=None):
        reads["count"] += 1
        return dict(fp_map)

    def fake_check(**kwargs):
        calls.append(kwargs)
        source = kwargs.get("source", "background")
        if source == "config_changed":
            fp_map["relay_a"] = "fp-self"
            _write_w3_state(
                config_path,
                {
                    "schemaVersion": 1,
                    "pendingRechecks": {},
                    "providers": {"relay_a": {"fingerprint": "fp-self"}},
                    "models": {},
                    "audit": [],
                    "updatedAt": "",
                },
            )
        return _report(
            source=source,
            nextCheckAt=kwargs.get("next_check_at") or "2026-12-17T08:00:00+00:00",
        )

    monkeypatch.setattr(steward, "read_provider_fingerprints", fake_read)
    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(
        steward,
        "_request_provider_recheck",
        lambda provider_id, *, reason, **kwargs: {"ok": True, "providerId": provider_id, "reason": reason},
    )
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.02)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: reads["count"] >= 2)
            fp_map["relay_a"] = "fp-external"
            assert await _wait_until(lambda: any(call.get("source") == "config_changed" for call in calls))
            changed = next(call for call in calls if call.get("source") == "config_changed")
            assert changed["force_provider_ids"] == ["relay_a"]
            await asyncio.sleep(0.1)
            assert len([call for call in calls if call.get("source") == "config_changed"]) == 1
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_watch_suppresses_changed_when_w3_state_fingerprint_matches(
    monkeypatch, _isolated_steward_env
):
    config_path = _isolated_steward_env
    fp_map = {"relay_a": "fp1"}
    reads = {"count": 0}
    calls = []

    def fake_read(_path=None):
        reads["count"] += 1
        return dict(fp_map)

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(
            source=kwargs.get("source", "background"),
            nextCheckAt=kwargs.get("next_check_at") or "2026-12-17T08:00:00+00:00",
        )

    monkeypatch.setattr(steward, "read_provider_fingerprints", fake_read)
    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(
        steward,
        "_request_provider_recheck",
        lambda provider_id, *, reason, **kwargs: {"ok": True, "providerId": provider_id, "reason": reason},
    )
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.02)

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(lambda: reads["count"] >= 2)
            fp_map["relay_a"] = "fp2"
            _write_w3_state(
                config_path,
                {
                    "schemaVersion": 1,
                    "pendingRechecks": {},
                    "providers": {"relay_a": {"fingerprint": "fp2"}},
                    "models": {},
                    "audit": [],
                    "updatedAt": "",
                },
            )
            await asyncio.sleep(0.08)
            assert not any(call.get("source") == "config_changed" for call in calls)

            fp_map["relay_a"] = "fp3"
            assert await _wait_until(lambda: any(call.get("source") == "config_changed" for call in calls))
            changed = next(call for call in calls if call.get("source") == "config_changed")
            assert changed["force_provider_ids"] == ["relay_a"]
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_watch_tick_ignores_corrupt_service_state(monkeypatch, _isolated_steward_env):
    config_path = _isolated_steward_env
    from config.paths import resolve_model_steward_state_path as resolve_w3_state_path

    bad_path = resolve_w3_state_path(config_path)
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_text("{not-json", encoding="utf-8")
    calls = []

    def fake_check(**kwargs):
        calls.append(kwargs)
        return _report(source=kwargs.get("source", "background"))

    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {})
    monkeypatch.setattr(steward, "MODEL_STEWARD_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(steward, "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS", 0.02)

    async def scenario():
        published = []
        task = asyncio.create_task(steward.maintain_model_steward(publish=published.append))
        try:
            assert await _wait_until(lambda: len(calls) >= 1)
            await asyncio.sleep(0.05)
            assert len(calls) == 1
            assert not any(item.get("error") == "maintenance_loop_error" for item in published)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_round_passes_cancel_checker_to_w3_and_w4(monkeypatch):
    captured = {}

    def fake_round(**kwargs):
        captured["service"] = kwargs.get("cancel_checker")
        return {"ok": True, "budget": {"maxCalls": 20}, "providers": [], "changes": [], "proposals": []}

    def fake_repair(**kwargs):
        captured["binding"] = kwargs.get("cancel_checker")
        return {"ok": True, "applied": True, "changed": []}

    monkeypatch.setattr(steward, "_run_config_steward_round", fake_round)
    monkeypatch.setattr(steward, "_repair_agent_bindings", fake_repair)
    result = steward.run_model_steward_check(repair_bindings=True)
    assert result["ok"] is True and result["status"] == "completed"
    assert callable(captured.get("service")) and callable(captured.get("binding"))
    assert captured["service"]() is False
    assert captured["binding"]() is False


def test_round_cancel_stops_w4_and_state_write(monkeypatch):
    captured = {}
    stop_event = threading.Event()

    def fake_round(**kwargs):
        captured["service"] = kwargs.get("cancel_checker")
        stop_event.set()
        return {"ok": True, "budget": {"maxCalls": 20}, "providers": [], "changes": [], "proposals": []}

    def fake_repair(**kwargs):
        captured["binding"] = kwargs.get("cancel_checker")
        return {"ok": True, "applied": True, "changed": []}

    monkeypatch.setattr(steward, "_run_config_steward_round", fake_round)
    monkeypatch.setattr(steward, "_repair_agent_bindings", fake_repair)
    result = steward.run_model_steward_check(repair_bindings=True, stop_event=stop_event)
    assert callable(captured.get("service"))
    assert captured["service"]() is True
    assert "binding" not in captured
    assert result["cancelled"] is True
    assert result["ok"] is False and result["status"] == "partial"
    assert not steward.resolve_model_steward_state_path().exists()


def test_maintain_waits_for_cancelled_worker_and_passes_cancel_checker(monkeypatch):
    started = threading.Event()
    exited = threading.Event()
    captured = {}

    def fake_check(**kwargs):
        captured.update(kwargs)
        started.set()
        checker = kwargs.get("cancel_checker")
        deadline = time.monotonic() + 2.0
        try:
            while time.monotonic() < deadline:
                if callable(checker) and checker():
                    return _report(source="background")
                time.sleep(0.005)
            return _report(source="background")
        finally:
            exited.set()

    monkeypatch.setattr(steward, "run_model_steward_check", fake_check)
    monkeypatch.setattr(steward, "read_provider_fingerprints", lambda _path=None: {})

    async def scenario():
        task = asyncio.create_task(steward.maintain_model_steward())
        try:
            assert await _wait_until(started.is_set)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert exited.is_set()
            assert callable(captured.get("cancel_checker"))
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "result_extra",
    [
        {"llm_usage": {"source": "provider_usage", "input_tokens": 1, "output_tokens": 1, "llmModelId": "relay_a/model-key"}},
        {"metadata": {"llmModelId": "relay_a/model-key"}},
    ],
)
def test_persist_provider_failure_notifies_steward_entry_best_effort(
    tmp_path, monkeypatch, result_extra
):
    from core.infrastructure import developer_sandbox
    from core.ui.chat_state import save_session_chat_state
    from core.web.services import session_service
    from core.web.services.session import persist

    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    calls = []

    def fake_notify(model_ref, **kwargs):
        calls.append((model_ref, kwargs))
        raise RuntimeError("hook failure must not propagate")

    monkeypatch.setattr(steward, "notify_model_call_failure", fake_notify)
    save_session_chat_state(
        tmp_path,
        "session-steward",
        {
            "conversation_id": "session-steward",
            "title": "T",
            "last_turn_status": "running",
            "updated_at": "2026-12-17T00:00:00",
        },
    )
    session_service._set_session_running("session-steward", True, turn_id="turn-steward")
    error_text = "provider_protocol_error: HTTP 429 rate limit exceeded"
    result = {
        "status": "failed",
        "summary": error_text,
        "raw_output": error_text,
        "error": error_text,
        **result_extra,
    }
    receipt = persist._persist_session_turn_result(
        "session-steward", result, turn_id="turn-steward"
    )
    assert receipt is not None and receipt["finalStatus"] == "failed_provider"
    assert calls and calls[0][0] == "relay_a/model-key"
    assert calls[0][1].get("error_type")
    assert "SECRET" not in json.dumps(calls, ensure_ascii=False)


def test_persist_turn_failure_notifies_steward_entry_from_context(tmp_path, monkeypatch):
    from core.infrastructure import developer_sandbox
    from core.ui.chat_state import save_session_chat_state
    from core.web.services import session_service
    from core.web.services.session import persist

    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    calls = []

    def fake_notify(model_ref, **kwargs):
        calls.append((model_ref, kwargs))
        raise RuntimeError("hook failure must not propagate")

    monkeypatch.setattr(steward, "notify_model_call_failure", fake_notify)
    save_session_chat_state(
        tmp_path,
        "session-steward-exc",
        {
            "conversation_id": "session-steward-exc",
            "title": "T",
            "last_turn_status": "running",
            "updated_at": "2026-12-17T00:00:00",
        },
    )
    session_service._set_session_running("session-steward-exc", True, turn_id="turn-steward-exc")
    persist._persist_session_turn_failure(
        "session-steward-exc",
        {
            "turn_id": "turn-steward-exc",
            "model_selection": {"modelRef": "relay_b/model-y"},
        },
        RuntimeError("provider_protocol_error: HTTP 429 rate limit exceeded"),
    )
    assert calls and calls[0][0] == "relay_b/model-y"
    assert calls[0][1].get("error_type")
