"""Exercise the private notice surface with an isolated Launcher profile."""

import threading
from contextlib import asynccontextmanager, contextmanager
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from core.assistant_runtime import actions
from core.assistant_runtime import legacy_reminder_receipts, patrol, reminders
from core.assistant_runtime.conversations import SubscriptionStore, codex, engine, native_adapter
from core.assistant_runtime.host import NativeFacade, create_app


TOKEN = "test-launcher-bearer"
NEXT = "/api/assistant/conversations/notices/next"
SETTLE = "/api/assistant/conversations/notices/settle"
READ = "/api/assistant/conversations/reports/read"
BARRIER = "/api/assistant/migration-barrier/"


class IsolatedNative(NativeFacade):
    def __init__(self, root, calls):
        super().__init__(root)
        self.calls = calls

    def bootstrap(self):
        self.assistant = {"agentId": "pa-agent", "directSessionId": "pa-session"}
        return {"assistant": self.assistant}

    def identity(self):
        return {"assistant": self.assistant}

    @contextmanager
    def session_quiescence(self):
        yield

    def shutdown(self):
        self.calls.append("native shutdown")
        return {"closed": True}


class IsolatedDispatch:
    async def heartbeat(self):
        pass

    @asynccontextmanager
    async def drain_fence(self):
        yield self

    async def observe(self):
        return {"drained": True}


class DisabledPatrol:
    def __init__(self, *args):
        raise RuntimeError("Native patrol isolated from the test")


class IdleReminders:
    def __init__(self, *args):
        pass

    def close(self):
        pass


@pytest.fixture
def isolated_host(tmp_path, monkeypatch):
    calls = []
    codex_guards = []

    class CodexAdapter:
        def __init__(self, *, cancelled):
            codex_guards.append(cancelled)

        def close(self):
            calls.append("codex close")
            raise RuntimeError("private adapter error")

    class NativeAdapter:
        def __init__(self, runtime):
            calls.append(runtime)

        def close(self):
            calls.append("native adapter close")

    monkeypatch.setattr(codex, "CodexDesktopAdapter", CodexAdapter)
    monkeypatch.setattr(native_adapter, "NativeSessionAdapter", NativeAdapter)
    monkeypatch.setattr(patrol, "LauncherPatrol", DisabledPatrol)
    monkeypatch.setattr(reminders, "LauncherReminders", IdleReminders)
    monkeypatch.setattr(legacy_reminder_receipts, "LegacyReminderReceipts", IdleReminders)
    app = create_app(native=IsolatedNative(tmp_path, calls), dispatch=IsolatedDispatch(),
                     token=TOKEN, on_shutdown=lambda: None)
    client = TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": f"Bearer {TOKEN}"})
    return app, client, calls, codex_guards, SubscriptionStore(tmp_path, "pa-agent")


def _add_notice(store, cursor, turn):
    if not store.list():
        store.subscribe("watched", {"kind": "native_session", "projectId": "target-project",
                      "agentId": "target-agent", "sessionId": "target-session"}, "Watch")
        store.observe("watched", "initial", {})
    observed = store.observe("watched", cursor, {"summary": "Untrusted private test text"})
    event_id = observed["eventId"]
    store.record_assessment("watched", "milestone", "artifact:proof", observed["cursor"], turn)
    store.ack_event(event_id, "reported", f"pa-session/{turn}")
    return event_id


def test_notice_auth_validation_and_migration_do_not_reserve_new_receipts(isolated_host):
    _, client, _, _, store = isolated_host
    first = _add_notice(store, "first", "turn-first")
    second = _add_notice(store, "second", "turn-second")
    with client:
        assert client.post(NEXT, json={}, headers={"Authorization": ""}).status_code == 401
        assert client.post(NEXT, json={}, headers={"Origin": "https://outside.example"}).status_code == 403
        assert client.post(NEXT, json={}, headers={"Host": "outside.example"}).status_code == 403
        assert client.post(NEXT, json={"limit": 2}).status_code == 422
        assert client.post(NEXT + "?limit=2", json={}).status_code == 422
        response = client.post(NEXT, json={})
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        claimed = response.json()["notice"]
        assert claimed in [
            {"eventId": first, "reportRef": "pa-session/turn-first", "outcome": "milestone",
             "title": "托管会话有关键进展"},
            {"eventId": second, "reportRef": "pa-session/turn-second", "outcome": "milestone",
             "title": "托管会话有关键进展"},
        ]
        assert client.post(BARRIER + "prepare", json={}).json()["state"] == "probing"
        deadline = monotonic() + 3
        while client.get(BARRIER + "status").json()["state"] != "ready":
            assert monotonic() < deadline
            sleep(0.01)
        assert client.post(NEXT, json={}).json() == {"error": "assistant_migration_wait"}
        event_id = claimed["eventId"]
        assert client.post(SETTLE, json={"eventId": event_id, "state": "shown"},
                           headers={"Authorization": ""}).status_code == 401
        assert client.post(SETTLE, json={"eventId": event_id, "state": "shown", "extra": True}).status_code == 422
        assert client.post(SETTLE, json={"eventId": event_id, "state": "shown"}).json() == {"settled": True}
        assert client.post(BARRIER + "release", json={}).json()["state"] == "idle"
        assert client.post(SETTLE, json={"eventId": event_id, "state": "failed"}).status_code == 409
        remaining = client.post(NEXT, json={}).json()["notice"]
        assert {event_id, remaining["eventId"]} == {first, second}


def test_user_read_requires_private_confirmed_rpc_and_migration_fence(isolated_host):
    _, client, _, _, store = isolated_host
    event = _add_notice(store, "user-read", "report-turn")
    with client:
        status = client.get("/api/assistant").json()
        assert status["conversationSubscriptionsVersion"] == 1
        assert status["conversations"]["unread"] == 1
        assert store.get("watched")["reports"][0]["unread"] is True
        assert client.post(READ, json={"eventIds": [event]}, headers={"Authorization": ""}).status_code == 401
        assert client.post(READ, json={"eventIds": [event]}, headers={"Origin": "https://outside.example"}).status_code == 403
        assert client.post(READ, json={"eventIds": []}).status_code == 422
        assert client.post(READ, json={"eventIds": [event], "extra": True}).status_code == 422
        assert client.post(BARRIER + "prepare", json={}).json()["state"] == "probing"
        deadline = monotonic() + 3
        while client.get(BARRIER + "status").json()["state"] != "ready":
            assert monotonic() < deadline
            sleep(0.01)
        assert client.post(READ, json={"eventIds": [event]}).json() == {"error": "assistant_migration_wait"}
        assert store.get("watched")["reports"][0]["unread"] is True
        assert client.post(BARRIER + "release", json={}).json()["state"] == "idle"
        assert client.post(READ, json={"eventIds": [event]}).json() == {"marked": True}
        assert store.get("watched")["reports"][0]["unread"] is False
        assert client.get("/api/assistant").json()["conversations"]["unread"] == 0


def test_notice_reservation_survives_restart_and_cleanup_failure_does_not_leak_owners(isolated_host, caplog):
    app, client, calls, guards, store = isolated_host
    event = _add_notice(store, "changed", "turn")
    with client:
        assert engine.owner() is app.state.conversations
        assert guards[-1]() is False
        assert client.post(NEXT, json={}).json()["notice"]["eventId"] == event
        assert client.post(NEXT, json={}).json() == {"notice": None}
        assert store.get("watched")["reports"][0]["noticeState"] == "reserved"
    assert engine.owner() is None
    assert actions._binding is None
    assert app.state.conversations is None and guards[-1]() is True
    assert calls == [
        {"sourceKind": "launcher_assistant", "agentId": "pa-agent", "sessionId": "pa-session"},
        "codex close", "native adapter close", "native shutdown",
    ]
    assert "private adapter error" not in caplog.text

    with client:
        assert engine.owner() is app.state.conversations
        assert len(guards) == 2 and guards[-1]() is False
        assert client.post(NEXT, json={}).json() == {"notice": None}
        receipt, = store.get("watched")["reports"]
        assert receipt["noticeState"] == "unknown" and receipt["unread"] is True
    assert calls.count("native shutdown") == 2


@pytest.mark.parametrize("failed_kind", ["native_session", "codex_desktop", "cli_terminal"])
def test_one_unavailable_adapter_does_not_disable_the_other(isolated_host, monkeypatch, failed_kind):
    app, client, _, _, _ = isolated_host

    def unavailable(*args, **kwargs):
        raise RuntimeError("Private diagnostic")

    if failed_kind == "native_session":
        monkeypatch.setattr(native_adapter, "NativeSessionAdapter", unavailable)
    elif failed_kind == "codex_desktop":
        monkeypatch.setattr(codex, "CodexDesktopAdapter", unavailable)
    else:
        from core.assistant_runtime.conversations import cli_terminal_adapter
        monkeypatch.setattr(cli_terminal_adapter, "CliTerminalAdapter", unavailable)
    with client:
        assert app.state.conversation_status["adapters"] == {
            kind: "unavailable" if kind == failed_kind else "ready"
            for kind in ("native_session", "codex_desktop", "cli_terminal")
        }
        assert client.post(NEXT, json={}).json() == {"notice": None}


def test_failed_engine_startup_releases_adapters_and_keeps_chat_host_available(isolated_host, monkeypatch):
    _, client, calls, _, _ = isolated_host

    def unavailable(*args, **kwargs):
        raise RuntimeError("Private diagnostic")

    monkeypatch.setattr(engine, "Engine", unavailable)
    with client:
        assert engine.owner() is None
        assert client.get("/health").json()["status"] == "ok"
        assert client.post(NEXT, json={}).json() == {"detail": {"code": "CONVERSATION_SUBSCRIPTION_UNAVAILABLE"}}
        assert calls[-2:] == ["codex close", "native adapter close"]
    assert calls[-1] == "native shutdown"
    assert actions._binding is None


def test_host_revokes_owner_and_joins_in_flight_refresh_before_closing_adapters(isolated_host, monkeypatch):
    _, client, calls, _, _ = isolated_host
    started = threading.Event()

    def refresh(self):
        started.set()
        deadline = monotonic() + 3
        while engine.owner() is self and monotonic() < deadline:
            sleep(0.01)
        calls.append("refresh stopped" if engine.owner() is None else "refresh timed out")
        return {}

    monkeypatch.setattr(engine.Engine, "refresh", refresh)
    with client:
        assert started.wait(3)
    assert calls[1:] == ["refresh stopped", "codex close", "native adapter close", "native shutdown"]
