"""On-demand model steward round, cancellation and no-auto-trigger tests."""

from __future__ import annotations

import threading
import time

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
    yield config_path


def _report(source="manual", ok=True, status="completed", **extra):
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


def test_constants_and_no_background_entrypoints():
    assert steward.MODEL_STEWARD_ROUND_BUDGET == 20
    assert steward.MODEL_STEWARD_MAX_PROBES_PER_MODEL == 3
    assert steward.MODEL_STEWARD_SUCCESS_CACHE_SECONDS == 21600
    assert steward.MODEL_STEWARD_FAILURE_BACKOFF_SECONDS == (900, 3600, 21600)
    assert steward.MODEL_STEWARD_MAX_PROVIDER_IDS == 16
    assert not hasattr(steward, "maintain_model_steward")
    assert not hasattr(steward, "notify_model_call_failure")
    assert not hasattr(steward, "handle_config_changes")


def test_single_provider_recheck_caps_budget_at_twenty(monkeypatch):
    round_calls = []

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

    capped = steward.run_model_steward_check(
        force_provider_ids=["relay_a"],
        repair_bindings=False,
        round_budget=99,
    )
    assert capped["ok"] is True
    assert round_calls[-1]["round_budget"] == 20
    assert round_calls[-1]["force_provider_ids"] == ["relay_a"]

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
        _report(source="manual", nextCheckAt=existing_next),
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


def test_host_lifespan_does_not_start_background_steward(monkeypatch):
    from fastapi.testclient import TestClient

    from core.assistant_runtime import host

    calls = []
    monkeypatch.setattr(
        steward,
        "run_model_steward_check",
        lambda **kwargs: calls.append(kwargs) or _report(),
    )

    class Native:
        assistant = {"agentId": "local-assistant", "directSessionId": "native-session"}

        def bootstrap(self):
            return {"assistant": self.assistant}

        def shutdown(self):
            return {"closed": True}

    token = "private-test-token-1234567890"
    app = host.create_app(native=Native(), token=token)
    with TestClient(app, base_url="http://127.0.0.1"):
        assert calls == []
    assert calls == []


@pytest.mark.parametrize(
    "result_extra",
    [
        {"llm_usage": {"source": "provider_usage", "input_tokens": 1, "output_tokens": 1, "llmModelId": "relay_a/model-key"}},
        {"metadata": {"llmModelId": "relay_a/model-key"}},
    ],
)
def test_persist_provider_failure_does_not_queue_steward_recheck(
    tmp_path, monkeypatch, result_extra
):
    from core.infrastructure import developer_sandbox
    from core.ui.chat_state import save_session_chat_state
    from core.web.services import model_config_steward_service, session_service
    from core.web.services.session import persist

    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(
        model_config_steward_service,
        "request_provider_recheck",
        lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True},
    )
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
    assert calls == []
    assert not steward.resolve_model_steward_state_path().exists()


def test_persist_turn_failure_does_not_queue_steward_recheck(tmp_path, monkeypatch):
    from core.infrastructure import developer_sandbox
    from core.ui.chat_state import save_session_chat_state
    from core.web.services import model_config_steward_service, session_service
    from core.web.services.session import persist

    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(
        model_config_steward_service,
        "request_provider_recheck",
        lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True},
    )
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
    assert calls == []
    assert not steward.resolve_model_steward_state_path().exists()
