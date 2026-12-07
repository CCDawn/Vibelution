from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.assistant_runtime.conversations import SubscriptionStore, SubscriptionStoreError
from core.assistant_runtime.conversations import store as subscription_store


TARGET = {"kind": "codex_desktop", "app": "codex", "project": "",
          "title": "Experiment", "anchor": "A durable observation anchor"}
NATIVE = {"kind": "native_session", "projectId": "project-a", "agentId": "agent-a",
          "sessionId": "session-a"}
T0 = "2026-12-03T00:00:00+00:00"
T1 = "2026-12-03T00:01:00+00:00"
T2 = "2026-12-03T00:02:00+00:00"


@pytest.fixture
def store(tmp_path):
    return SubscriptionStore(tmp_path, "assistant-a")


def test_binding_is_explicit_and_idempotent(store):
    first = store.subscribe("experiment", TARGET, "Watch", T0)
    assert first == store.subscribe("experiment", dict(reversed(tuple(TARGET.items()))), "Watch", T1)
    assert store.get("experiment") == first
    with pytest.raises(SubscriptionStoreError, match="CONFLICT"):
        store.subscribe("experiment", {**TARGET, "anchor": "Different"}, "Watch", T1)
    with pytest.raises(SubscriptionStoreError, match="CONFLICT"):
        store.subscribe("experiment", TARGET, "Change the goal", T1)
    for invalid in ({**TARGET, "anchor": ""}, {**TARGET, "pid": 123}, {**NATIVE, "sessionId": "  "},
                    {**TARGET, "project": "界" * 513}, {"kind": "unknown"}):
        with pytest.raises(SubscriptionStoreError, match="INVALID"):
            store.subscribe("other", invalid, "Watch")
    assert store.subscribe("native", NATIVE, "Watch")["target"] == NATIVE
    assert len(store.list()) == 2


def test_change_events_are_stable_across_restart_and_keep_latest_facts(store, tmp_path):
    store.subscribe("experiment", TARGET, "Watch", T0)
    assert store.observe("experiment", "empty", {"summary": "quiet"}, T0)["eventId"] is None
    assert store.pending_events() == []
    assert store.observe("experiment", "empty", {"summary": "still quiet"}, T1)["lastChangeAt"] == T0
    first = store.observe("experiment", "a", {"summary": "transient"}, T1)["eventId"]
    assert first
    assert store.pending_events()[0]["eventId"] == first
    second = store.observe("experiment", "b", {"summary": "newest"}, T2)["eventId"]
    assert second != first
    reopened = SubscriptionStore(tmp_path, "assistant-a")
    event, = reopened.pending_events()
    assert event["subscriptionId"] == "experiment"
    assert event["eventId"] == second
    assert event["fingerprint"] == "b"
    assert event["createdAt"] == T2
    assert event["facts"] == {"summary": "newest"}
    assert "transient" not in reopened.path.read_text(encoding="utf-8")
    exact_state_after_change = reopened.path.read_bytes()
    unchanged = reopened.observe("experiment", "b", {"summary": "newest"}, "2026-12-03T04:00:00Z")
    assert unchanged["eventId"] is None
    assert unchanged["observation"]["observedAt"] == T2
    assert reopened.path.read_bytes() == exact_state_after_change
    with pytest.raises(SubscriptionStoreError, match="INVALID"):
        reopened.ack_event(second, "reported")
    assert reopened.ack_event(second, "reported", "native-turn-1")["reportRef"] == "native-turn-1"
    assert store.pending_events() == []
    assert store.ack_event(second, "reported", "native-turn-1")["state"] == "reported"
    with pytest.raises(SubscriptionStoreError, match="EVENT_TRANSITION_INVALID"):
        store.ack_event(second, "reported", "another-turn")
    third = store.observe("experiment", "a", {}, T2)["eventId"]
    assert third not in {None, first, second}
    assert store.pending_events(limit=0) == []


def test_pause_cancel_and_resume_preserve_send_and_observation_identity(store):
    store.subscribe("experiment", TARGET, "Watch", T0)
    assert store.observe("experiment", "initial", {}, T0)["eventId"] is None
    store.queue_send("experiment", "work", "Proofread this", T0)
    assert store.observe("experiment", "pending", {}, T1)["eventId"]
    assert store.control("experiment", "pause", T1)["status"] == "paused"
    assert store.pending_events() == []
    assert store.observe("experiment", "paused-observation", {}, T1)["eventId"] is None
    with pytest.raises(SubscriptionStoreError, match="INACTIVE"):
        store.reserve_send("experiment", "work", "Proofread this", T1)
    with pytest.raises(SubscriptionStoreError, match="INACTIVE"):
        store.queue_send("experiment", "other", "Leave untouched", T1)
    resumed = store.control("experiment", "resume", T2)
    assert resumed["fingerprint"] == "paused-observation"
    assert resumed["outbox"]["work"]["state"] == "queued"
    with pytest.raises(SubscriptionStoreError, match="OBSERVATION_REQUIRED"):
        store.reserve_send("experiment", "work", "Proofread this", T2)
    assert store.observe("experiment", "missed", {}, T2)["eventId"] is None
    assert store.observe("experiment", "own-echo", {}, T2, baseline=True)["eventId"] is None
    assert store.observe("experiment", "new reply", {}, T2)["eventId"]
    assert store.control("experiment", "cancel", T2)["status"] == "cancelled"
    assert store.control("experiment", "cancel", T2)["outbox"]["work"]["state"] == "queued"
    assert store.pending_events() == []
    for command in ("resume", "pause"):
        with pytest.raises(SubscriptionStoreError, match="CANCELLED"):
            store.control("experiment", command, T2)


def test_reservation_recovery_and_delivery_keep_replay_fence(store, tmp_path):
    store.subscribe("experiment", TARGET, "Watch", T0)
    queued = store.queue_send("experiment", "one", "Do work", T0)
    assert queued["state"] == "queued" and not queued["acquired"]
    first = store.reserve_send("experiment", "one", "Do work", T1)
    assert first["state"] == "reserved" and first["acquired"]
    assert not store.reserve_send("experiment", "one", "Do work", T1)["acquired"]
    with pytest.raises(SubscriptionStoreError, match="SEND_CONFLICT"):
        store.reserve_send("experiment", "one", "Do different work", T1)
    reopened = SubscriptionStore(tmp_path, "assistant-a")
    assert reopened.recover_reserved(T2) == 1
    assert reopened.recover_reserved(T2) == 0
    retry = store.reserve_send("experiment", "one", "Do work", T2)
    assert not retry["acquired"] and retry["state"] == "unknown"
    with pytest.raises(SubscriptionStoreError, match="TRANSITION_INVALID"):
        store.transition_send("experiment", "one", "queued")
    with pytest.raises(SubscriptionStoreError, match="EVIDENCE_REQUIRED"):
        store.transition_send("experiment", "one", "delivered")
    delivered = store.transition_send("experiment", "one", "delivered", {"messageRef": "codex-turn-1"})
    assert delivered["text"] is None
    replied = store.transition_send("experiment", "one", "replied", {"messageRef": "codex-turn-2"})
    assert replied["state"] == "replied"
    assert replied["deliveryEvidence"] == {"messageRef": "codex-turn-1"}
    assert store.reserve_send("experiment", "one", "Do work")["state"] == "replied"
    assert "Do work" not in store.path.read_text(encoding="utf-8")


def test_native_reservation_requeue_requires_the_current_exact_reservation(store):
    store.subscribe("native", NATIVE, "Watch", T0)
    original = store.reserve_send("native", "one", "Do work", T1)
    reason = "SESSION_WAITING_FOR_PERSON"
    assert not store.requeue_native_send("native", {**original, "contentHash": "0" * 64}, reason)
    assert not store.requeue_native_send("native", {**original, "updatedAt": T0}, reason)
    assert store.requeue_native_send("native", original, reason)
    queued = store.get("native")["outbox"]["one"]
    assert queued["state"] == "queued" and queued["requestId"] == "one"
    assert queued["contentHash"] == original["contentHash"] and queued["evidence"] == {"reason": reason}

    retry = store.reserve_send("native", "one", "Do work", T2)
    assert retry["acquired"]
    assert not store.requeue_native_send("native", original, reason)
    store.transition_send("native", "one", "unknown")
    assert not store.requeue_native_send("native", retry, reason)


def test_store_rejects_other_owner_and_bad_state_without_overwriting(store, tmp_path):
    store.subscribe("experiment", TARGET, "Watch", T0)
    original = store.path.read_bytes()
    other = SubscriptionStore(tmp_path, "assistant-b")
    with pytest.raises(SubscriptionStoreError, match="OWNER_CHANGED"):
        other.subscribe("other", TARGET, "Watch")
    assert store.path.read_bytes() == original

    malformed = json.loads(original)
    malformed["schemaVersion"] = True
    store.path.write_text(json.dumps(malformed), encoding="utf-8")
    damaged = store.path.read_bytes()
    with pytest.raises(SubscriptionStoreError, match="STORAGE_INVALID"):
        store.subscribe("other", TARGET, "Watch")
    assert store.path.read_bytes() == damaged

    malformed = json.loads(original)
    malformed["subscriptions"]["experiment"]["createdAt"] = None
    store.path.write_text(json.dumps(malformed), encoding="utf-8")
    with pytest.raises(SubscriptionStoreError, match="STORAGE_INVALID"):
        store.get("experiment")


def test_targeted_budgets_and_atomic_failure(store, monkeypatch):
    monkeypatch.setattr(subscription_store, "MAX_SUBSCRIPTIONS", 1)
    monkeypatch.setattr(subscription_store, "MAX_OUTBOX", 1)
    assert store.list() == []
    assert not store.path.parent.exists()
    store.subscribe("experiment", TARGET, "Watch")
    with pytest.raises(SubscriptionStoreError, match="CAPACITY"):
        store.subscribe("other", NATIVE, "Watch")
    store.reserve_send("experiment", "valid", "s" * 8000)
    with pytest.raises(SubscriptionStoreError, match="OUTBOX_CAPACITY"):
        store.reserve_send("experiment", "other", "Another message")
    with pytest.raises(SubscriptionStoreError, match="INVALID"):
        store.reserve_send("experiment", "oversized", "s" * 8001)
    for facts in ({"summary": "a" * 4001}, {"float": float("inf")}, {1: "invalid key"}):
        with pytest.raises(SubscriptionStoreError, match="INVALID"):
            store.observe("experiment", "initial", facts)
    original = store.path.read_bytes()

    def fail_replace(*args, **kwargs):
        assert kwargs["strict_replace"] is True
        raise PermissionError("simulated scanner collision")

    monkeypatch.setattr(subscription_store, "atomic_write_text", fail_replace)
    with pytest.raises(SubscriptionStoreError, match="STORAGE_UNAVAILABLE"):
        store.control("experiment", "pause")
    assert store.path.read_bytes() == original
    assert store.get("experiment")["status"] == "active"


def test_rejects_hard_linked_storage_leaf(store, tmp_path):
    store.subscribe("experiment", TARGET, "Watch")
    alias = tmp_path / "outside-state.json"
    alias.hardlink_to(store.path)
    original = alias.read_bytes()
    with pytest.raises(SubscriptionStoreError, match="STORAGE_UNAVAILABLE"):
        store.control("experiment", "pause")
    assert alias.read_bytes() == original


def test_only_one_process_acquires_a_reservation(store, tmp_path):
    store.subscribe("experiment", TARGET, "Watch")
    script = """
import sys
from pathlib import Path
from core.assistant_runtime.conversations import SubscriptionStore

store = SubscriptionStore(Path(sys.argv[1]), "assistant-a")
sys.stdin.readline()
print(store.reserve_send("experiment", "same", "One delivery only")["acquired"])
"""
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    root = Path(__file__).resolve().parents[1]
    children = [subprocess.Popen([sys.executable, "-c", script, str(tmp_path)], cwd=root,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, **options) for _ in range(3)]
    try:
        for child in children:
            child.stdin.write("\n")
            child.stdin.flush()
        outputs = []
        for child in children:
            output, error = child.communicate(timeout=15)
            assert child.returncode == 0, error
            outputs.append(output.strip())
        assert sorted(outputs) == ["False", "False", "True"]
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()


def _report(store, cursor, *, outcome=None, turn="source-turn", report_turn=None, now=T1):
    observed = store.observe("experiment", cursor, {"summary": "external untrusted text"}, now)
    event_id = observed["eventId"]
    assert event_id
    if outcome is not None:
        store.record_assessment("experiment", outcome, "artifact:validated", observed["cursor"], turn)
    store.ack_event(event_id, "reported", f"source-session/{report_turn or turn}")
    return event_id


def test_notice_is_atomic_with_the_matching_journal_report_and_unread_is_explicit(store, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    store.subscribe("experiment", TARGET, "Watch", T0)
    store.observe("experiment", "initial", {}, T0)
    event_id = _report(store, "changed-a", outcome="milestone")
    store.ack_event(event_id, "reported", "source-session/source-turn")
    assert store.report_counts() == {"unread": 1, "total": 1, "unreadIds": [event_id]}
    assert store.get("experiment")["assessment"] == {
        "outcome": "milestone", "evidenceRef": "artifact:validated",
        "cursor": store.get("experiment")["cursor"], "turnId": "source-turn",
    }

    with ThreadPoolExecutor(max_workers=3) as workers:
        claims = list(workers.map(lambda _: store.claim_notice(), range(3)))
    notice, = [claim for claim in claims if claim is not None]
    assert notice == {"eventId": event_id, "reportRef": "source-session/source-turn",
                      "outcome": "milestone", "title": "托管会话有关键进展"}
    assert store.settle_notice(event_id, "shown")["noticeState"] == "shown"
    assert store.settle_notice(event_id, "shown")["unread"]
    with pytest.raises(SubscriptionStoreError, match="NOTICE_TRANSITION_INVALID"):
        store.settle_notice(event_id, "failed")

    reopened = SubscriptionStore(tmp_path, "assistant-a")
    assert reopened.claim_notice() is None
    assert reopened.mark_reports_read([event_id]) == {"unread": 0, "total": 1, "unreadIds": []}
    assert store.get("experiment")["reports"][0]["noticeState"] == "shown"
    assert not store.get("experiment")["reports"][0]["unread"]


def test_assessment_requires_current_active_cursor_and_report_from_same_turn(store):
    store.subscribe("experiment", TARGET, "Watch", T0)
    old = store.observe("experiment", "change", {}, T0)
    store.observe("experiment", "middle", {}, T1)
    newer = store.observe("experiment", "change", {}, T2)
    event_id = newer["eventId"]
    assert newer["cursor"] != old["cursor"]
    with pytest.raises(SubscriptionStoreError, match="ASSESSMENT_STALE"):
        store.record_assessment("experiment", "completed", "receipt:a", old["cursor"], "old")
    assigned = store.record_assessment("experiment", "completed", "receipt:a", newer["cursor"], "turn-a")
    assert assigned == store.record_assessment("experiment", "completed", "receipt:a", newer["cursor"], "turn-a")
    with pytest.raises(SubscriptionStoreError, match="ASSESSMENT_CONFLICT"):
        store.record_assessment("experiment", "failed", "receipt:a", newer["cursor"], "turn-a")
    with pytest.raises(SubscriptionStoreError, match="EVENT_NOT_FOUND"):
        store.settle_notice(event_id, "shown")
    assert store.claim_notice() is None


def test_report_notifications_exclude_progress_unmatched_turn_and_recurrent_cursor(store):
    store.subscribe("experiment", TARGET, "Watch", T0)
    store.observe("experiment", "baseline", {}, T0)
    progress = _report(store, "first", outcome="progress", turn="progress-turn")
    mismatch = _report(store, "second", outcome="completed", turn="other-turn", report_turn="native-turn")
    store.observe("experiment", "third", {}, T2)
    again = _report(store, "second", turn="other-turn", now=T2)
    assert store.claim_notice() is None
    receipts = {report["eventId"]: report for report in store.get("experiment")["reports"]}
    assert receipts[progress]["outcome"] == "progress"
    assert receipts[mismatch]["outcome"] is None
    assert receipts[again]["outcome"] is None
    assert all(report["noticeState"] == "not_eligible" for report in receipts.values())
    store.control("experiment", "pause", T2)
    with pytest.raises(SubscriptionStoreError, match="INACTIVE"):
        store.record_assessment("experiment", "needs_user", "receipt:a", store.get("experiment")["cursor"], "turn-c")


def test_recovered_notice_is_unknown_and_retained_unread_without_retry(store, tmp_path):
    store.subscribe("experiment", TARGET, "Watch", T0)
    store.observe("experiment", "initial", {}, T0)
    event_id = _report(store, "changed-a", outcome="needs_user")
    assert store.claim_notice()["eventId"] == event_id
    reopened = SubscriptionStore(tmp_path, "assistant-a")
    assert reopened.recover_reserved() == 0  # The return count stays scoped to conversation sends.
    receipt, = reopened.get("experiment")["reports"]
    assert receipt["noticeState"] == "unknown" and receipt["unread"]
    assert reopened.claim_notice() is None
    assert reopened.settle_notice(event_id, "shown")["noticeState"] == "shown"
    assert reopened.claim_notice() is None


def test_failed_atomic_report_write_keeps_event_pending_without_a_notice(store, monkeypatch):
    store.subscribe("experiment", TARGET, "Watch", T0)
    store.observe("experiment", "initial", {}, T0)
    observed = store.observe("experiment", "changed", {}, T1)
    event_id = observed["eventId"]
    store.record_assessment("experiment", "failed", "receipt:a", observed["cursor"], "turn-a")

    def fail_write(*args, **kwargs):
        raise PermissionError("simulated write failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(subscription_store, "atomic_write_text", fail_write)
        with pytest.raises(SubscriptionStoreError, match="STORAGE_UNAVAILABLE"):
            store.ack_event(event_id, "reported", "source-session/turn-a")
        assert store.report_counts()["total"] == 0
        assert store.claim_notice() is None
        assert store.pending_events()[0]["eventId"] == event_id

    store.ack_event(event_id, "reported", "source-session/turn-a")
    assert store.claim_notice()["eventId"] == event_id


def test_unread_limit_preserves_pending_report_and_other_subscriptions(store, monkeypatch):
    store.subscribe("experiment", TARGET, "Watch", T0)
    store.subscribe("other", NATIVE, "Observe", T0)
    store.observe("experiment", "initial", {}, T0)
    store.observe("other", "initial", {}, T0)
    first = _report(store, "one", outcome="milestone")
    second = store.observe("experiment", "two", {}, T2)["eventId"]
    monkeypatch.setattr(subscription_store, "MAX_REPORTS", 1)

    with pytest.raises(SubscriptionStoreError, match="REPORT_CAPACITY"):
        store.ack_event(second, "reported", "source-session/turn-2")
    with pytest.raises(SubscriptionStoreError, match="REPORT_CAPACITY"):
        store.observe("experiment", "newer", {}, T2, baseline=True)
    assert store.get("experiment")["fingerprint"] == "two"
    assert store.pending_events()[0]["eventId"] == second
    assert store.observe("other", "two", {}, T2)["eventId"]

    store.mark_reports_read([first])
    with pytest.raises(SubscriptionStoreError, match="REPORT_CAPACITY"):
        store.ack_event(second, "reported", "source-session/turn-2")
    assert store.claim_notice()["eventId"] == first
    store.settle_notice(first, "failed")
    store.ack_event(second, "reported", "source-session/turn-2")
    assert store.report_counts() == {"unread": 1, "total": 1, "unreadIds": [second]}


def test_legacy_report_upgrade_preserves_reference_without_replaying_notifications(store):
    store.subscribe("experiment", TARGET, "Watch", T0)
    store.observe("experiment", "initial", {}, T0)
    event_id = _report(store, "one")
    legacy = json.loads(store.path.read_bytes())
    legacy["schemaVersion"] = 1
    row = legacy["subscriptions"]["experiment"]
    del row["assessment"], row["reports"], row["receipts"]
    for event in row["events"].values():
        del event["reportTurn"], event["reportAdmitted"], event["assessment"]
    store.path.write_text(json.dumps(legacy), encoding="utf-8")

    assert store.report_counts() == {"unread": 1, "total": 1, "unreadIds": [event_id]}
    assert store.get("experiment")["reports"][0]["reportRef"] == "source-session/source-turn"
    assert store.claim_notice() is None
    store.mark_reports_read([event_id])
    assert json.loads(store.path.read_bytes())["schemaVersion"] == 4

def test_completed_receipts_rotate_and_original_request_remains_idempotent(store, tmp_path, monkeypatch):
    store.subscribe("experiment", TARGET, "Watch", T0)
    for index in range(140):
        request_id, message = f"request-{index}", f"Body only while in flight {index}"
        assert store.reserve_send("experiment", request_id, message)["acquired"]
        store.transition_send("experiment", request_id, "replied", {"anchor": f"reply-{index}"})

    reopened = SubscriptionStore(tmp_path, "assistant-a")
    assert not reopened.get("experiment")["outbox"]
    recent, next_offset = reopened.send_receipts("experiment", limit=64)
    assert len(recent) == 64 and next_offset is None
    assert recent[0]["requestId"] == "request-139"
    archived, _ = reopened.send_receipts("experiment", request_id="request-0")
    assert archived[0]["evidence"] == {"anchor": "reply-0"}
    assert archived[0]["text"] is None
    assert reopened.reserve_send("experiment", "request-0", "Body only while in flight 0")["acquired"] is False
    with pytest.raises(SubscriptionStoreError, match="SEND_CONFLICT"):
        reopened.queue_send("experiment", "request-0", "Changed body")
    assert b"Body only while in flight" not in reopened._archive_path("experiment", "request-0").read_bytes()

    def no_archive_access(*args):
        pytest.fail("Reading active status or poll candidates touched cold history")

    monkeypatch.setattr(reopened, "_read_archive", no_archive_access)
    assert reopened.pending_events() == []
    assert len(reopened.list()) == 1
    assert reopened.status_summary()[0][0]["status"] == "active"


def test_archive_eviction_is_retryable_after_interrupted_main_commit(store, monkeypatch):
    monkeypatch.setattr(subscription_store, "MAX_RECENT_RECEIPTS", 1)
    store.subscribe("experiment", TARGET, "Watch")
    for name in ("first", "second"):
        store.reserve_send("experiment", name, f"text {name}")
        if name == "first":
            store.transition_send("experiment", name, "replied", {"anchor": "old"})

    original_write = subscription_store.atomic_write_text

    def fail_main(path, *args, **kwargs):
        if path == store.path:
            raise PermissionError("simulated interrupted main publication")
        original_write(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(subscription_store, "atomic_write_text", fail_main)
        with pytest.raises(SubscriptionStoreError, match="STORAGE_UNAVAILABLE"):
            store.transition_send("experiment", "second", "replied", {"anchor": "new"})
    assert store._archive_path("experiment", "first").is_file()
    assert store.get("experiment")["outbox"]["second"]["state"] == "reserved"
    store.transition_send("experiment", "second", "replied", {"anchor": "new"})
    assert store.send_receipts("experiment", request_id="first")[0][0]["evidence"] == {"anchor": "old"}
    assert store.get("experiment")["outbox"] == {}


def test_version_two_ready_receipt_and_assessed_episode_survive_upgrade(store, tmp_path):
    store.subscribe("experiment", TARGET, "Watch")
    store.observe("experiment", "baseline", {})
    at_a = store.observe("experiment", "A", {})
    store.record_assessment("experiment", "completed", "artifact:a", at_a["cursor"], "turn-a")
    at_b = store.observe("experiment", "B", {})
    store.reserve_send("experiment", "first", "Original request")
    store.transition_send("experiment", "first", "replied", {"anchor": "original"})
    legacy = json.loads(store.path.read_bytes())
    legacy["schemaVersion"] = 2
    row = legacy["subscriptions"]["experiment"]
    row["outbox"].update(row.pop("receipts"))
    for event in row["events"].values():
        del event["reportTurn"], event["reportAdmitted"], event["assessment"]
    store.path.write_bytes(json.dumps(legacy).encode())

    reopened = SubscriptionStore(tmp_path, "assistant-a")
    assert reopened.get("experiment")["outbox"] == {}
    assert reopened.send_receipts("experiment", request_id="first")[0][0]["state"] == "replied"
    with pytest.raises(SubscriptionStoreError, match="EVENT_TRANSITION_INVALID"):
        reopened.ack_event(at_a["eventId"], "reported", "session/turn-b")
    reopened.ack_event(at_a["eventId"], "reported", "session/turn-a")
    assert reopened.pending_events()[0]["eventId"] == at_b["eventId"]
    assert reopened.claim_notice()["eventId"] == at_a["eventId"]
    assert json.loads(store.path.read_bytes())["schemaVersion"] == 4


def test_version_three_subscription_without_criteria_preserves_legacy_assessment(store):
    store.subscribe("experiment", TARGET, "Watch")
    observed = store.observe("experiment", "baseline", {})
    assessment = store.record_assessment("experiment", "completed", "artifact:a", observed["cursor"], "turn-a")
    legacy = json.loads(store.path.read_bytes())
    legacy["schemaVersion"] = 3
    store.path.write_bytes(json.dumps(legacy).encode())

    row = store.get("experiment")
    assert "acceptanceCriteria" not in row
    assert row["assessment"] == assessment
    assert store.record_assessment("experiment", "completed", "artifact:a", row["cursor"], "turn-a") == assessment
    assert json.loads(store.path.read_bytes())["schemaVersion"] == 4


def test_acceptance_criteria_are_fixed_and_survive_deferred_report_recovery(store, tmp_path):
    criteria = [{"id": "build", "description": "核对已交付的构建产物"},
                {"id": "test", "description": "核对已交付的测试日志"}]
    criteria.extend({"id": f"check-{index}", "description": "核对其他已交付产物"}
                    for index in range(subscription_store.MAX_CRITERIA - len(criteria)))
    initial = store.subscribe("experiment", TARGET, "Verify artifacts", acceptance_criteria=criteria)
    assert initial == store.subscribe("experiment", TARGET, "Verify artifacts", acceptance_criteria=criteria)
    for changed in (None, [*reversed(criteria)], [{**criteria[0], "description": "Changed"}, *criteria[1:]]):
        with pytest.raises(SubscriptionStoreError, match="SUBSCRIPTION_CONFLICT"):
            store.subscribe("experiment", TARGET, "Verify artifacts", acceptance_criteria=changed)

    store.observe("experiment", "changed:baseline", {})
    observed = store.observe("experiment", "changed:with-artifacts", {})
    result = [{"id": criterion["id"], "status": "passed", "evidence_ref": "🧪" * subscription_store.MAX_CRITERION_EVIDENCE}
              for criterion in criteria]
    assessment = store.record_assessment("experiment", "completed", "artifact:checks", observed["cursor"],
                                         "turn-a", criterion_results=result)
    assert store.record_assessment("experiment", "completed", "artifact:checks", observed["cursor"], "turn-a",
                                   criterion_results=list(reversed(result))) == assessment
    assert [item["id"] for item in assessment["criterionResults"]] == [criterion["id"] for criterion in criteria]
    event, = store.pending_events()
    key = subscription_store.patrol_event(event)["eventId"]
    assert store.report_turn("experiment", event["eventId"], "turn-a")
    store.observe("experiment", "changed:newer", {})
    assert store.defer_report("experiment", event["eventId"], key, "assistant-session")
    assert store._report_archive_path(key).stat().st_size > subscription_store.MAX_ARCHIVE_BYTES

    reopened = SubscriptionStore(tmp_path, "assistant-a")
    assert reopened.get("experiment")["acceptanceCriteria"] == criteria
    assert reopened.get("experiment")["assessment"] == assessment
    assert reopened.settle_deferred_report("experiment", key, "assistant-session", "turn-a", publish=True)
    report, = reopened.get("experiment")["reports"]
    assert report["criterionResults"] == assessment["criterionResults"]
    assert report["outcome"] == "completed"

def test_admitted_journal_turn_can_replace_a_manual_assessment_but_needs_its_own(store):
    store.subscribe("experiment", TARGET, "Watch")
    store.observe("experiment", "baseline", {})
    current = store.observe("experiment", "changed", {})
    event_id = current["eventId"]
    store.record_assessment("experiment", "milestone", "artifact:manual", current["cursor"], "manual-turn")
    assert store.report_turn("experiment", event_id, "admitted-turn")
    assert not store.report_turn("experiment", event_id, "unproven-turn")
    assert store.report_turn("experiment", event_id, "retry-turn", replace_turn_id="admitted-turn")
    store.observe("experiment", "changed-again", {})
    with pytest.raises(SubscriptionStoreError, match="EVENT_TRANSITION_INVALID"):
        store.ack_event(event_id, "reported", "session/admitted-turn")
    store.ack_event(event_id, "reported", "session/retry-turn")
    receipt, = store.get("experiment")["reports"]
    assert receipt["outcome"] is None
    assert not store.claim_notice()
