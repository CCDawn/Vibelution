"""Deferred workbench restart intents are fulfilled from the idle branch."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from core.runtime_manager import daemon as daemon_module
from core.runtime_manager import restart_coordinator


def _daemon_class():
    for value in vars(daemon_module).values():
        if isinstance(value, type) and hasattr(value, "_handle_command"):
            return value
    raise AssertionError("runtime manager daemon class not found")


def test_deferred_restart_intent_is_handed_off_and_completed(monkeypatch) -> None:
    claimed = [
        {
            "intentId": "intent_test_1",
            "target": "workbench_restart",
            "reason": "1 active work item(s) block lifecycle commands.",
            "requestedBy": "electron_main",
            "sourceCommandId": "cmd-42",
            "payload": {"action": "restart_workbench"},
        }
    ]
    completed: dict[str, object] = {}
    handled: list[dict[str, object]] = []

    monkeypatch.setattr(
        daemon_module,
        "claim_next_restart_intent",
        lambda **kwargs: claimed.pop(0) if claimed else None,
    )

    def fake_complete(intent_id: str, **kwargs: object) -> dict[str, object]:
        completed["intentId"] = intent_id
        completed.update(kwargs)
        return {}

    monkeypatch.setattr(daemon_module, "complete_restart_intent", fake_complete)

    instance = object.__new__(_daemon_class())

    def fake_handle(payload: dict[str, object]) -> dict[str, object]:
        handled.append(payload)
        return {"ok": True, "message": "handed off"}

    instance._handle_command = fake_handle  # type: ignore[method-assign]
    instance._process_deferred_restart_intent()

    assert handled, "deferred intent must be handed off through a lifecycle command"
    assert handled[0]["type"] == "restart_workbench"
    args = handled[0]["args"]
    assert isinstance(args, dict)
    assert args["deferredIntentId"] == "intent_test_1"
    assert completed["intentId"] == "intent_test_1"
    assert completed["status"] == "completed"


def test_unsupported_deferred_action_fails_closed(monkeypatch) -> None:
    claimed = [
        {
            "intentId": "intent_test_2",
            "target": "workbench_restart",
            "payload": {"action": "something_else"},
        }
    ]
    completed: dict[str, object] = {}
    monkeypatch.setattr(
        daemon_module,
        "claim_next_restart_intent",
        lambda **kwargs: claimed.pop(0) if claimed else None,
    )

    def fake_complete(intent_id: str, **kwargs: object) -> dict[str, object]:
        completed["intentId"] = intent_id
        completed.update(kwargs)
        return {}

    monkeypatch.setattr(daemon_module, "complete_restart_intent", fake_complete)
    instance = object.__new__(_daemon_class())
    instance._handle_command = lambda payload: (_ for _ in ()).throw(  # type: ignore[method-assign]
        AssertionError("unsupported actions must not reach the lifecycle command handler")
    )
    instance._process_deferred_restart_intent()

    assert completed["intentId"] == "intent_test_2"
    assert completed["status"] == "failed"


def test_deferred_intent_is_not_claimed_when_electron_owns_queue(monkeypatch) -> None:
    claims: list[dict] = []
    completed: dict[str, object] = {}

    monkeypatch.setattr(daemon_module, "electron_owns_main_line_queue", lambda: True)
    monkeypatch.setattr(
        daemon_module,
        "claim_next_restart_intent",
        lambda **kwargs: claims.append(kwargs) or None,
    )
    monkeypatch.setattr(
        daemon_module,
        "complete_restart_intent",
        lambda intent_id, **kwargs: completed.update({"intentId": intent_id, **kwargs}) or {},
    )
    instance = object.__new__(_daemon_class())
    instance._handle_command = lambda payload: pytest.fail(  # type: ignore[method-assign]
        "daemon must not restart while Electron owns the main-line queue"
    )

    instance._process_deferred_restart_intent(electron_owns_queue=True)

    assert claims == []
    assert completed == {}


def test_deferred_gate_defaults_to_live_ownership_check(monkeypatch) -> None:
    monkeypatch.setattr(daemon_module, "electron_owns_main_line_queue", lambda: True)
    monkeypatch.setattr(
        daemon_module,
        "claim_next_restart_intent",
        lambda **kwargs: pytest.fail("Electron-owned queue must not reach the intent claim"),
    )
    instance = object.__new__(_daemon_class())

    instance._process_deferred_restart_intent()


def test_deferred_intent_is_fulfilled_when_electron_does_not_own_queue(monkeypatch) -> None:
    claimed = [
        {
            "intentId": "intent_test_daemon_owner",
            "target": "workbench_restart",
            "reason": "1 active work item(s) block lifecycle commands.",
            "requestedBy": "electron_main",
            "sourceCommandId": "cmd-43",
            "payload": {"action": "restart_workbench"},
        }
    ]
    completed: dict[str, object] = {}
    handled: list[dict[str, object]] = []

    monkeypatch.setattr(daemon_module, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(
        daemon_module,
        "claim_next_restart_intent",
        lambda **kwargs: claimed.pop(0) if claimed else None,
    )
    monkeypatch.setattr(
        daemon_module,
        "complete_restart_intent",
        lambda intent_id, **kwargs: completed.update({"intentId": intent_id, **kwargs}) or {},
    )
    instance = object.__new__(_daemon_class())
    instance._handle_command = lambda payload: handled.append(payload) or {"ok": True, "message": "handed off"}  # type: ignore[method-assign]

    instance._process_deferred_restart_intent(electron_owns_queue=False)

    assert handled and handled[0]["type"] == "restart_workbench"
    assert completed["intentId"] == "intent_test_daemon_owner"
    assert completed["status"] == "completed"


def test_deferred_claim_requests_expiry_and_failure_gates(monkeypatch) -> None:
    captured: dict[str, object] = {}

    monkeypatch.setattr(daemon_module, "electron_owns_main_line_queue", lambda: False)

    def fake_claim(**kwargs):
        captured.update(kwargs)
        return None

    monkeypatch.setattr(daemon_module, "claim_next_restart_intent", fake_claim)
    instance = object.__new__(_daemon_class())

    instance._process_deferred_restart_intent(electron_owns_queue=False)

    assert captured["target"] == "workbench_restart"
    assert captured["expire_after_ms"] == restart_coordinator.DEFERRED_RESTART_INTENT_MAX_AGE_MS
    assert captured["max_failure_count"] == restart_coordinator.DEFERRED_RESTART_INTENT_MAX_FAILURE_COUNT


def _pin_intent_store(monkeypatch, tmp_path):
    intents_dir = tmp_path / "restart-intents"
    intents_dir.mkdir(parents=True, exist_ok=True)
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(restart_coordinator, "RESTART_INTENTS_DIR", intents_dir)
    monkeypatch.setattr(restart_coordinator, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(
        restart_coordinator,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **kwargs: events.append((event_type, payload))
        or "2026-01-01T00:00:00+00:00",
    )
    monkeypatch.setattr(restart_coordinator, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)
    return intents_dir, events


def _intent(
    intent_id: str,
    *,
    created_at: str,
    status: str = "pending",
    failure_count: int = 0,
    next_allowed_at: str = "",
    target: str = "workbench_restart",
) -> dict[str, object]:
    return {
        "intentId": intent_id,
        "target": target,
        "reason": "1 active work item(s) block lifecycle commands.",
        "requestedBy": "electron_main",
        "sourceCommandId": "",
        "status": status,
        "createdAt": created_at,
        "updatedAt": created_at,
        "attempts": 0,
        "failureCount": failure_count,
        "lastError": "",
        "nextAllowedAt": next_allowed_at,
        "payload": {"action": "restart_workbench"},
    }


def _now() -> datetime:
    return datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


def test_claim_settles_expired_intent_without_executing(monkeypatch, tmp_path) -> None:
    intents_dir, events = _pin_intent_store(monkeypatch, tmp_path)
    old_created_at = (_now() - timedelta(days=8)).isoformat()
    fresh_created_at = (_now() - timedelta(hours=1)).isoformat()
    restart_coordinator._write_intent(_intent("intent_old", created_at=old_created_at))
    restart_coordinator._write_intent(_intent("intent_fresh", created_at=fresh_created_at))

    claimed = restart_coordinator.claim_next_restart_intent(
        target="workbench_restart",
        expire_after_ms=restart_coordinator.DEFERRED_RESTART_INTENT_MAX_AGE_MS,
        max_failure_count=restart_coordinator.DEFERRED_RESTART_INTENT_MAX_FAILURE_COUNT,
        now=_now(),
    )

    assert claimed is not None
    assert claimed["intentId"] == "intent_fresh"
    assert claimed["status"] == "claimed"
    expired_payload = json.loads((intents_dir / "intent_old.json").read_text(encoding="utf-8"))
    assert expired_payload["status"] == "expired"
    assert "expired" in str(expired_payload.get("message") or "")
    assert any(event_type == "restart.intent.expired" for event_type, _payload in events)
    # The fresh intent is claimed, not expired, and no restart command ran here.
    assert not any(event_type == "restart.intent.failed" for event_type, _payload in events)


def test_claim_skips_future_next_allowed_at_without_touching_intent(monkeypatch, tmp_path) -> None:
    intents_dir, _events = _pin_intent_store(monkeypatch, tmp_path)
    created_at = (_now() - timedelta(minutes=5)).isoformat()
    next_allowed_at = (_now() + timedelta(seconds=10)).isoformat()
    restart_coordinator._write_intent(
        _intent("intent_deferred", created_at=created_at, next_allowed_at=next_allowed_at)
    )

    claimed = restart_coordinator.claim_next_restart_intent(
        target="workbench_restart",
        expire_after_ms=restart_coordinator.DEFERRED_RESTART_INTENT_MAX_AGE_MS,
        max_failure_count=restart_coordinator.DEFERRED_RESTART_INTENT_MAX_FAILURE_COUNT,
        now=_now(),
    )

    assert claimed is None
    stored = json.loads((intents_dir / "intent_deferred.json").read_text(encoding="utf-8"))
    assert stored["status"] == "pending"
    assert stored["updatedAt"] == created_at
    assert stored["attempts"] == 0


def test_claim_when_next_allowed_at_window_has_opened(monkeypatch, tmp_path) -> None:
    _intents_dir, _events = _pin_intent_store(monkeypatch, tmp_path)
    created_at = (_now() - timedelta(minutes=5)).isoformat()
    next_allowed_at = (_now() - timedelta(seconds=1)).isoformat()
    restart_coordinator._write_intent(
        _intent("intent_ready", created_at=created_at, next_allowed_at=next_allowed_at)
    )

    claimed = restart_coordinator.claim_next_restart_intent(
        target="workbench_restart",
        expire_after_ms=restart_coordinator.DEFERRED_RESTART_INTENT_MAX_AGE_MS,
        max_failure_count=restart_coordinator.DEFERRED_RESTART_INTENT_MAX_FAILURE_COUNT,
        now=_now(),
    )

    assert claimed is not None
    assert claimed["intentId"] == "intent_ready"


def test_claim_settles_retry_exhausted_intent_as_failed(monkeypatch, tmp_path) -> None:
    intents_dir, events = _pin_intent_store(monkeypatch, tmp_path)
    created_at = (_now() - timedelta(minutes=5)).isoformat()
    restart_coordinator._write_intent(
        _intent("intent_exhausted", created_at=created_at, failure_count=3)
    )

    claimed = restart_coordinator.claim_next_restart_intent(
        target="workbench_restart",
        expire_after_ms=restart_coordinator.DEFERRED_RESTART_INTENT_MAX_AGE_MS,
        max_failure_count=restart_coordinator.DEFERRED_RESTART_INTENT_MAX_FAILURE_COUNT,
        now=_now(),
    )

    assert claimed is None
    stored = json.loads((intents_dir / "intent_exhausted.json").read_text(encoding="utf-8"))
    assert stored["status"] == "failed"
    assert any(event_type == "restart.intent.failed" for event_type, _payload in events)


def test_claim_without_gates_keeps_legacy_behaviour(monkeypatch, tmp_path) -> None:
    _intents_dir, _events = _pin_intent_store(monkeypatch, tmp_path)
    created_at = (_now() - timedelta(days=30)).isoformat()
    restart_coordinator._write_intent(
        _intent("intent_legacy", created_at=created_at, failure_count=9)
    )

    claimed = restart_coordinator.claim_next_restart_intent(target="workbench_restart")

    assert claimed is not None
    assert claimed["intentId"] == "intent_legacy"
    assert claimed["status"] == "claimed"
    assert claimed["attempts"] == 1


def test_stale_claimed_intent_is_failed_without_restart(monkeypatch, tmp_path) -> None:
    intents_dir, events = _pin_intent_store(monkeypatch, tmp_path)
    stale_at = (_now() - timedelta(minutes=30)).isoformat()
    restart_coordinator._write_intent(
        _intent("intent_stale_claim", created_at=stale_at, status="claimed")
    )

    settled = restart_coordinator.settle_stale_claimed_restart_intents(now=_now())

    assert settled == ["intent_stale_claim"]
    stored = json.loads((intents_dir / "intent_stale_claim.json").read_text(encoding="utf-8"))
    assert stored["status"] == "failed"
    assert "履行者" in str(stored.get("message") or "")
    assert any(event_type == "restart.intent.failed" for event_type, _payload in events)
    # The intent left the pending pipeline entirely, so no restart can run from it.
    assert restart_coordinator.list_pending_restart_intents(target="workbench_restart") == []


def test_fresh_claimed_intent_is_left_untouched(monkeypatch, tmp_path) -> None:
    intents_dir, events = _pin_intent_store(monkeypatch, tmp_path)
    updated_at = (_now() - timedelta(minutes=5)).isoformat()
    restart_coordinator._write_intent(
        _intent("intent_live_claim", created_at=updated_at, status="claimed")
    )

    settled = restart_coordinator.settle_stale_claimed_restart_intents(now=_now())

    assert settled == []
    stored = json.loads((intents_dir / "intent_live_claim.json").read_text(encoding="utf-8"))
    assert stored["status"] == "claimed"
    assert stored["updatedAt"] == updated_at
    assert not any(event_type == "restart.intent.failed" for event_type, _payload in events)


def test_self_evolution_claimed_intent_is_left_untouched(monkeypatch, tmp_path) -> None:
    intents_dir, _events = _pin_intent_store(monkeypatch, tmp_path)
    stale_at = (_now() - timedelta(minutes=30)).isoformat()
    restart_coordinator._write_intent(
        _intent("intent_stale_evolution", created_at=stale_at, status="claimed", target="self_evolution_run")
    )

    settled = restart_coordinator.settle_stale_claimed_restart_intents(now=_now())

    assert settled == []
    stored = json.loads((intents_dir / "intent_stale_evolution.json").read_text(encoding="utf-8"))
    assert stored["status"] == "claimed"


def test_stale_claim_age_falls_back_to_created_at(monkeypatch, tmp_path) -> None:
    intents_dir, events = _pin_intent_store(monkeypatch, tmp_path)
    stale_created_at = (_now() - timedelta(minutes=30)).isoformat()
    intent = _intent("intent_claim_no_updated", created_at=stale_created_at, status="claimed")
    intent.pop("updatedAt")
    restart_coordinator._write_intent(intent)

    settled = restart_coordinator.settle_stale_claimed_restart_intents(now=_now())

    assert settled == ["intent_claim_no_updated"]
    stored = json.loads((intents_dir / "intent_claim_no_updated.json").read_text(encoding="utf-8"))
    assert stored["status"] == "failed"
    assert any(event_type == "restart.intent.failed" for event_type, _payload in events)


def test_claim_without_any_timestamps_is_left_untouched(monkeypatch, tmp_path) -> None:
    intents_dir, _events = _pin_intent_store(monkeypatch, tmp_path)
    intent = _intent("intent_claim_no_dates", created_at=(_now() - timedelta(minutes=30)).isoformat(), status="claimed")
    intent.pop("updatedAt")
    intent.pop("createdAt")
    restart_coordinator._write_intent(intent)

    settled = restart_coordinator.settle_stale_claimed_restart_intents(now=_now())

    assert settled == []
    stored = json.loads((intents_dir / "intent_claim_no_dates.json").read_text(encoding="utf-8"))
    assert stored["status"] == "claimed"


def test_daemon_reaps_stale_claims_before_claiming(monkeypatch) -> None:
    order: list[str] = []

    monkeypatch.setattr(daemon_module, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(
        daemon_module,
        "settle_stale_claimed_restart_intents",
        lambda **kwargs: order.append("sweep") or [],
    )
    monkeypatch.setattr(
        daemon_module,
        "claim_next_restart_intent",
        lambda **kwargs: order.append("claim") or None,
    )
    instance = object.__new__(_daemon_class())

    instance._process_deferred_restart_intent(electron_owns_queue=False)

    assert order == ["sweep", "claim"]


def test_daemon_does_not_reap_when_electron_owns_queue(monkeypatch) -> None:
    monkeypatch.setattr(daemon_module, "electron_owns_main_line_queue", lambda: True)
    monkeypatch.setattr(
        daemon_module,
        "settle_stale_claimed_restart_intents",
        lambda **kwargs: pytest.fail("Electron-owned queue must not trigger the stale claim sweep"),
    )
    instance = object.__new__(_daemon_class())

    instance._process_deferred_restart_intent(electron_owns_queue=True)


def test_daemon_sweep_failure_does_not_block_claim(monkeypatch) -> None:
    events: list[tuple[str, dict]] = []
    claims: list[dict] = []

    monkeypatch.setattr(daemon_module, "electron_owns_main_line_queue", lambda: False)

    def broken_sweep(**kwargs):
        raise OSError("unreadable intents directory")

    monkeypatch.setattr(daemon_module, "settle_stale_claimed_restart_intents", broken_sweep)
    monkeypatch.setattr(daemon_module, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon_module,
        "claim_next_restart_intent",
        lambda **kwargs: claims.append(kwargs) or None,
    )
    instance = object.__new__(_daemon_class())

    instance._process_deferred_restart_intent(electron_owns_queue=False)

    assert claims, "claim pass must continue after a sweep failure"
    assert any(event_type == "restart.intent.stale_claim_sweep_failed" for event_type, _payload in events)
