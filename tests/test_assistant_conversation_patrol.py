"""Conversation subscription wake authorization and original Journal delivery."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from core.assistant_runtime import native, patrol
from core.assistant_runtime.conversations.events import conversation_event
from core.web.services.session import journal_bridge, proactive, queued_turns
from tests.test_assistant_runtime_patrol import journal_events, setup


def row(revision=1):
    return {"kind": "conversation_subscription", "subscriptionId": "sub-1",
            "revision": f"{revision:064x}", "issue": "changed"}


@pytest.fixture
def conversation_owner(monkeypatch):
    engine = SimpleNamespace(active=True, target_binding="a" * 64, reports=[])
    engine.current = lambda event: engine.active and event["subscriptionId"] == "sub-1"
    engine.binding = lambda event: engine.target_binding
    engine.patrol_snapshot = lambda: (
        {"sub-1": engine.target_binding}, {conversation_event(row())["eventId"]} if engine.active else set(), set())
    engine.prompt = lambda event: f"托管订阅 {event['subscriptionId']}"

    def reported(event, context):
        engine.reports.append((event, context))
        engine.active = False

    engine.reported = reported
    monkeypatch.setattr(patrol, "_conversation_owner", lambda: engine)
    return engine


def test_canonical_event_is_digest_stable_and_contains_no_projection_data():
    expected = {**row(), "projectId": "sub-1"}
    encoded = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    expected["eventId"] = hashlib.sha256(encoded).hexdigest()
    assert conversation_event({**row(), "message": "untrusted body", "eventId": "ignored"}) == expected
    assert conversation_event(expected) == expected
    assert conversation_event({**row(), "issue": "stalled"})["eventId"] != expected["eventId"]


@pytest.mark.parametrize(("key", "value"), [
    ("kind", "dispatch_receipt"), ("subscriptionId", ""), ("subscriptionId", "a" * 161),
    ("subscriptionId", "subscription\nnew"), ("projectId", "other"),
    ("revision", "A" * 64), ("revision", "a" * 65), ("issue", []), ("issue", "ready"),
])
def test_event_rejects_unbounded_or_mismatched_identity(key, value):
    assert conversation_event({**row(), key: value}) is None


def test_absent_engine_or_native_hold_cannot_admit_subscription(setup, monkeypatch, conversation_owner):
    root, _, dispatch = setup
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: pytest.fail("unexpected wake"))
    monkeypatch.setattr(queued_turns, "session_queue_hold_active", lambda _: True)
    assert runtime.inspect([row()], now=10000)["wake"] == "none"
    monkeypatch.setattr(queued_turns, "session_queue_hold_active", lambda _: False)
    monkeypatch.setattr(patrol, "_conversation_owner", lambda: None)
    assert runtime.inspect([row()], now=10060)["wake"] == "none"
    assert runtime._state["entries"] == []


def test_subscription_prompt_uses_exact_pending_event_and_binding(setup, monkeypatch, conversation_owner):
    root, _, dispatch = setup
    dispatch.enabled = False
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw) or {"accepted": True})
    assert runtime.inspect([row()], now=10000)["wake"] == "accepted"
    assert len(calls) == 1 and calls[0]["trigger"] == {"deliveryKind": "launcher_conversation_subscription"}
    item = runtime._state["entries"][0]
    token = item["token"]
    context = _delivery_context(item)
    monkeypatch.setitem(proactive._PROACTIVE_CONTEXTS, token, context)

    assert runtime.current("pa", 1, token)
    assert runtime.prompt("pa", "session", "turn-1") == "托管订阅 sub-1"
    assert runtime.prompt("another-agent", "session", "turn-1") == ""
    conversation_owner.active = False
    assert not runtime.current("pa", 1, token)
    assert runtime.prompt("pa", "session", "turn-1") == ""
    conversation_owner.active = True

    def prompt_after_rebind(event):
        conversation_owner.target_binding = "b" * 64
        return "new target data"

    conversation_owner.prompt = prompt_after_rebind
    assert runtime.prompt("pa", "session", "turn-1") == ""
    assert not runtime.current("pa", 1, token)
    assert runtime.prompt("pa", "session", "turn-1") == ""


def test_subscription_rate_misses_do_not_delay_receipts_or_allow_duplicates(setup, monkeypatch, conversation_owner):
    root, receipt, dispatch = setup
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw) or {"accepted": True})

    assert runtime.inspect([row()], now=10000)["wake"] == "accepted"
    assert runtime.inspect([row(2)], now=10001)["wake"] == "none"
    assert runtime.inspect([row(2), receipt], now=10001)["wake"] == "accepted"
    assert calls[-1]["trigger"] == {"deliveryKind": "launcher_dispatch_receipt"}
    for index in range(2, 13):
        assert runtime.inspect([row(index)], now=10000 + (index - 1) * 60)["wake"] == "accepted"

    second_receipt = {**receipt, "dispatchId": "dispatch-2"}
    monkeypatch.setattr(dispatch, "list_dispatches", lambda project_id: [receipt, second_receipt])
    assert runtime.inspect([row(13), second_receipt], now=10720)["wake"] == "none"
    assert runtime.inspect([row(13), second_receipt], now=10901)["wake"] == "accepted"
    assert calls[-1]["trigger"] == {"deliveryKind": "launcher_dispatch_receipt"}
    assert runtime.inspect([row(13)], now=13599)["wake"] == "none"

    runtime.close()
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert runtime.inspect([row(13)], now=13600)["wake"] == "accepted"
    assert runtime.inspect([row(13)], now=20000)["wake"] == "none"
    assert len(calls) == 15


def _delivery_context(item):
    return {
        "agent_id": "pa", "session_id": "session", "turn_id": "turn-1", "origin": "proactive_plugin",
        "proactive_plugin": {
            "pluginId": "personal-assistant-dialogue", "sourceKind": "personal-assistant-dialogue",
            "bindingRevision": 1, "triggerId": item["event"]["eventId"], "deliveryToken": item["token"],
        },
    }


def _journal(item, *, visible=True, terminal="turn_completed",
             delivery_kind="launcher_conversation_subscription"):
    events = journal_events(item["token"], item["event"]["eventId"], terminal, visible)
    events[1].payload["deliveryKind"] = delivery_kind
    return events


@pytest.mark.parametrize("recover", [False, True])
def test_visible_journal_report_is_acked_only_after_patrol_persists_it(
    setup, monkeypatch, conversation_owner, recover,
):
    root, _, dispatch = setup
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: {"accepted": True})
    assert runtime.inspect([row()], now=10000)["wake"] == "accepted"
    item = runtime._state["entries"][0]
    context = _delivery_context(item)
    events = _journal(item)
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_cached", lambda *args, **kw: events)

    original_reported = conversation_owner.reported

    def checked_reported(event, receipt_context):
        saved = json.loads(runtime._path.read_text(encoding="utf-8"))["entries"][0]
        assert saved["state"] == "completed" and saved["visibleReport"] is True
        assert receipt_context == {"agent_id": "pa", "session_id": "session", "turn_id": "turn-1"}
        original_reported(event, receipt_context)

    if recover:
        def interrupted_ack(*args):
            raise OSError("write unavailable")

        conversation_owner.reported = interrupted_ack
        assert runtime.finish(context) == {"state": "completed"}
        assert conversation_owner.reports == []
        runtime.close()
        runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
        conversation_owner.reported = checked_reported
        with monkeypatch.context() as unavailable:
            unavailable.setattr(journal_bridge, "load_session_conversation_events_cached", lambda *a, **kw: [])
            assert runtime.reconcile()["completed"] == 1
            assert conversation_owner.reports == []
        assert runtime.reconcile()["completed"] == 1
    else:
        conversation_owner.reported = checked_reported
        assert runtime.finish(context) == {"state": "completed"}

    assert len(conversation_owner.reports) == 1
    assert runtime.reconcile()["completed"] == 1
    assert runtime.inspect([row()], now=20000)["wake"] == "none"
    assert len(conversation_owner.reports) == 1


@pytest.mark.parametrize(("visible", "kind"), [
    (False, "launcher_conversation_subscription"),
    (True, "launcher_dispatch_receipt"),
])
def test_uncertain_subscription_report_does_not_ack_or_replay(setup, monkeypatch, conversation_owner, visible, kind):
    root, _, dispatch = setup
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw) or {"accepted": True})
    assert runtime.inspect([row()], now=10000)["wake"] == "accepted"
    item = runtime._state["entries"][0]
    events = _journal(item, visible=visible, delivery_kind=kind)
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_cached", lambda *args, **kw: events)

    assert runtime.finish(_delivery_context(item)) == {"state": "unknown"}
    runtime.close()
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert runtime.inspect([row()], now=20000)["wake"] == "none"
    assert conversation_owner.reports == [] and len(calls) == 1


def test_unknown_subscription_event_is_sealed_across_native_session_rotation(
    setup, monkeypatch, conversation_owner,
):
    root, _, dispatch = setup
    original = patrol.LauncherPatrol(root, "pa", "session", dispatch)

    def lost_acceptance(**kwargs):
        raise RuntimeError("lost acceptance")

    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lost_acceptance)
    assert original.inspect([row()], now=10000)["wake"] == "unknown"
    original.close()
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("session",))
    monkeypatch.setattr(native, "_SESSION_ID", "new-session")
    monkeypatch.setattr(native, "_projection",
                        lambda: {"assistant": {"agentId": "pa", "directSessionId": "new-session"}})
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: pytest.fail("replayed sealed event"))
    rotated = patrol.LauncherPatrol(root, "pa", "new-session", dispatch)
    assert conversation_event(row())["eventId"] in rotated._sealed_event_ids
    assert rotated.inspect([row()], now=20000)["wake"] == "none"
    assert not conversation_owner.reports


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("own_echo", [False, True])
def test_superseded_assessed_turn_keeps_visible_native_report(setup, monkeypatch, restart, own_echo):
    from core.assistant_runtime.conversations.engine import Engine
    from tests.test_assistant_conversation_engine import Adapter, TARGET

    root, _, dispatch = setup
    adapter = Adapter()
    engine = Engine(root, "pa", "session", adapters={"codex_desktop": adapter})
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    monkeypatch.setattr(patrol, "_conversation_owner", lambda: engine)
    calls, journal = [], []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn",
                        lambda **kw: calls.append(kw) or {"accepted": True})
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_cached", lambda *a, **kw: journal)
    engine.subscribe("sub", TARGET, "Verify the result")
    engine.refresh()
    adapter.fingerprint = "first reply"
    engine.refresh()
    first, = engine.pending_events()

    def admit(event, turn_id, now, outcome):
        assert runtime.inspect([event], now=now)["wake"] == "accepted"
        item = runtime._state["entries"][-1]
        context = {**_delivery_context(item), "turn_id": turn_id, "_proactive_admitted": True}
        monkeypatch.setitem(proactive._PROACTIVE_CONTEXTS, item["token"], context)
        assert runtime.prompt("pa", "session", turn_id)
        engine.assess("sub", outcome=outcome, evidence_ref=f"source/{turn_id}",
                      expected_cursor=engine.read("sub")["cursor"], turn_id=turn_id)
        return item, context

    def append_journal(item, turn_id):
        events = _journal(item)
        for event in events:
            event.turn_id = turn_id
        journal.extend(events)

    first_item, first_context = admit(first, "turn-a", 10000, "milestone")
    assert engine.read("sub")["reports"] == []
    adapter.baseline = own_echo
    adapter.fingerprint = "own echo" if own_echo else "second reply"
    engine.refresh()
    assert not engine.current(first)
    assert runtime.current("pa", 1, first_item["token"])
    assert not runtime.current("pa", 1, first_item["token"], allow_assessed=False)
    assert not runtime.prompt("pa", "session", "turn-a")
    with monkeypatch.context() as held:
        held.setattr(queued_turns, "session_queue_hold_active", lambda _: True)
        assert not runtime.current("pa", 1, first_item["token"])
    with monkeypatch.context() as mismatched:
        mismatched.setitem(first_context, "turn_id", "different-turn")
        assert not runtime.current("pa", 1, first_item["token"])
    append_journal(first_item, "turn-a")

    if restart:
        monkeypatch.delitem(proactive._PROACTIVE_CONTEXTS, first_item["token"])
        runtime.close()
        engine.close()
        runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
        engine = Engine(root, "pa", "session", adapters={"codex_desktop": adapter})
        assert runtime.reconcile()["completed"] == 1
        engine.refresh()
    else:
        assert runtime.finish(first_context) == {"state": "completed"}
        monkeypatch.delitem(proactive._PROACTIVE_CONTEXTS, first_item["token"])

    report, = engine.read("sub")["reports"]
    assert (report["reportRef"], report["outcome"], report["noticeState"]) == (
        "session/turn-a", "milestone", "pending")
    assert runtime.inspect([first], now=10060)["wake"] == "none"
    if own_echo:
        assert engine.pending_events() == []
        adapter.baseline = False
        adapter.fingerprint = "second reply"
        engine.refresh()
    second, = engine.pending_events()
    assert second["eventId"] != first["eventId"]
    second_item, second_context = admit(second, "turn-b", 10120, "completed")
    append_journal(second_item, "turn-b")
    assert runtime.finish(second_context) == {"state": "completed"}
    assert runtime.reconcile()["completed"] == 2
    reports = engine.read("sub")["reports"]
    assert {report["reportRef"]: (report["outcome"], report["noticeState"]) for report in reports} == {
        "session/turn-a": ("milestone", "pending"), "session/turn-b": ("completed", "pending")}
    assert engine.pending_events() == []
    assert [call["trigger_id"] for call in calls] == [first["eventId"], second["eventId"]]
    runtime.close()
    engine.close()


@pytest.mark.parametrize(("terminal", "start_readable"), [
    ("turn_failed", True), ("turn_interrupted", True), (None, True), (None, False),
])
def test_superseded_report_capacity_and_late_exact_journal(setup, monkeypatch, terminal, start_readable):
    from core.assistant_runtime.conversations import store
    from core.assistant_runtime.conversations.engine import Engine
    from tests.test_assistant_conversation_engine import Adapter, TARGET

    root, _, dispatch = setup
    monkeypatch.setattr(store, "MAX_EVENTS", 2)
    monkeypatch.setattr(store, "MAX_REPORTS", 1)
    adapter = Adapter()
    adapters = {"codex_desktop": adapter}
    engine = Engine(root, "pa", "session", adapters=adapters)
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    monkeypatch.setattr(patrol, "_conversation_owner", lambda: engine)
    calls, journal, admitted = [], [], []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn",
                        lambda **kw: calls.append(kw) or {"accepted": True})
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_cached", lambda *a, **kw: journal)
    write_state = store.atomic_write_text

    def fail_main_state(path, *args, **kwargs):
        if path == engine._store.path:
            raise OSError("interrupted state commit")
        return write_state(path, *args, **kwargs)

    engine.subscribe("sub", TARGET, "Verify the result")
    assert engine.refresh() == {"observed": 1, "unavailable": 0}
    adapter.fingerprint = "first reply"
    assert engine.refresh() == {"observed": 1, "unavailable": 0}

    for index in range(6):
        event, = engine.pending_events()
        now, turn = 10000 + index * 60, f"turn-{index}"
        assert runtime.inspect([event], now=now)["wake"] == "accepted"
        item = runtime._state["entries"][-1]
        context = {**_delivery_context(item), "turn_id": turn, "_proactive_admitted": True}
        monkeypatch.setitem(proactive._PROACTIVE_CONTEXTS, item["token"], context)
        assert runtime.prompt("pa", "session", turn)
        engine.assess("sub", outcome="milestone", evidence_ref=f"source/{turn}",
                      expected_cursor=engine.read("sub")["cursor"], turn_id=turn)
        admitted.append((event, item, context))

        adapter.fingerprint = f"reply-{index}"
        assert engine.send("sub", f"ask-{index}", "Continue the check")["state"] == "queued"
        assert engine.refresh() == {"observed": 1, "unavailable": 0}
        assert engine.read("sub", request_id=f"ask-{index}")["receipts"][0]["state"] == "delivered"
        assert not engine.retire_report(event, {**context, "turn_id": "unrelated-turn"})

        events = _journal(item, visible=False, terminal=terminal)
        for native_event in events:
            native_event.turn_id = turn
        if start_readable:
            journal.extend(events)
        if index % 2:
            expected = terminal.removeprefix("turn_") if terminal else "observed" if start_readable else "unknown"
            assert runtime.finish(context) == {"state": expected}
        monkeypatch.delitem(proactive._PROACTIVE_CONTEXTS, item["token"])
        if index == 0 and not start_readable:
            with monkeypatch.context() as interrupted:
                interrupted.setattr(store, "atomic_write_text", fail_main_state)
                runtime.reconcile()
            assert engine._store._report_archive_path(event["eventId"]).is_file()
            assert engine._report_episode(event) is not None
            saved, = json.loads(runtime._path.read_text(encoding="utf-8"))["entries"]
            assert saved["state"] == "unknown" and saved["reportDeferred"]
        runtime.reconcile()
        assert not engine.current(event)
        assert runtime.inspect([event], now=now + 1)["wake"] == "none"

    assert len(calls) == len(adapter.calls) == 6
    assert engine.read("sub")["reports"] == []
    first, first_item, first_context = admitted[0]
    latest, = engine.pending_events()
    assert latest != first
    if terminal:
        assert all(item["state"] == terminal.removeprefix("turn_") for _, item, _ in admitted)
        assert not list((root / "conversation_subscriptions" / "report_episodes").glob("*/*.json"))
        return

    assert all(item["state"] == "unknown" and item["reportDeferred"] for _, item, _ in admitted)
    runtime.close()
    engine.close()
    rotated = Engine(root, "pa", "different-session", adapters=adapters)
    assert not rotated.reported(first, {**first_context, "session_id": "different-session"})
    rotated.close()
    engine = Engine(root, "pa", "session", adapters=adapters)
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert not engine.reported(first, {**first_context, "turn_id": "turn-1"})
    assert not engine.record_report_turn(first, "turn-replay")
    assert runtime.inspect([first], now=20000)["wake"] == "none"

    # The original exact native Journal finally becomes readable in full.
    visible = _journal(first_item)[2 if start_readable else 0:]
    for native_event in visible:
        native_event.turn_id = first_context["turn_id"]
    journal.extend(visible)
    if not start_readable:
        with monkeypatch.context() as interrupted:
            interrupted.setattr(store, "atomic_write_text", fail_main_state)
            runtime.reconcile()
        assert engine.read("sub")["reports"] == []
        runtime.close()
        engine.close()
        engine = Engine(root, "pa", "session", adapters=adapters)
        runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    runtime.reconcile()
    report, = engine.read("sub")["reports"]
    assert (report["reportRef"], report["outcome"], report["noticeState"]) == (
        "session/turn-0", "milestone", "pending")
    assert engine.read("sub")["assessment"]["turnId"] == "turn-5"
    assert engine.reported(first, first_context)
    notice = engine.claim_notice()
    assert notice["eventId"] == report["eventId"]
    engine.settle_notice(notice["eventId"], "shown")
    assert engine.claim_notice() is None
    assert len(calls) == 6

    # Once the user has seen this report and a later result replaces it in
    # the bounded inbox, the old archive cannot recreate the notification.
    engine.mark_reports_read([report["eventId"]])
    latest_context = {**first_context, "turn_id": "turn-last"}
    assert engine.record_report_turn(latest, "turn-last")
    assert engine.reported(latest, latest_context)
    assert not engine.reported(first, first_context)
    assert engine.claim_notice() is None
    runtime.close()
    engine.close()


def test_completed_history_uses_one_snapshot_and_only_proves_pending_report(setup, monkeypatch, conversation_owner):
    root, _, dispatch = setup
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    entries = [{
        "event": conversation_event(row(index)), "token": f"{index:064x}",
        "state": "completed", "projectBinding": conversation_owner.target_binding,
        "priorTurnId": "turn-1", "visibleReport": True, "createdAt": 10000,
    } for index in range(1, 1001)]
    runtime._state["entries"] = entries
    snapshot_reads, journal_reads, proofs = [], [], []

    def snapshot():
        snapshot_reads.append(True)
        return {"sub-1": conversation_owner.target_binding}, {entries[-1]["event"]["eventId"]}, set()

    def load(*args, **kwargs):
        journal_reads.append(True)
        return _journal(entries[-1])

    original_proof = runtime._journal_state

    def journal_state(item, events):
        proofs.append(item["token"])
        return original_proof(item, events)

    conversation_owner.patrol_snapshot = snapshot
    conversation_owner.binding = lambda event: pytest.fail("Historical entries must use the binding snapshot")
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_cached", load)
    monkeypatch.setattr(runtime, "_journal_state", journal_state)

    result = runtime.inspect([], now=10000)
    assert result["deliveryStates"]["completed"] == 1000
    assert result["deliveryEscalations"]["unresolved"] == 0
    assert len(snapshot_reads) == len(journal_reads) == 1
    assert proofs == [entries[-1]["token"]]
    assert [event["eventId"] for event, _ in conversation_owner.reports] == [entries[-1]["event"]["eventId"]]
