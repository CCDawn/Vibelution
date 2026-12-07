"""Repository-local subscription delivery and Launcher-only action boundaries."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from core.assistant_runtime import native, patrol
from core.assistant_runtime.conversations import SubscriptionStoreError, actions, engine as engine_module
from core.assistant_runtime.conversations.engine import Engine, bind_owner, owner
from core.assistant_runtime.conversations.foreground import ForegroundError
from core.assistant_runtime.conversations import store as subscription_store
from core.web.services.session import journal_bridge, proactive, queued_turns
from tests.test_assistant_conversation_subscriptions import NATIVE, TARGET
from tests.test_assistant_conversation_patrol import _delivery_context, _journal
from tests.test_assistant_runtime_patrol import setup


class Adapter:
    def __init__(self):
        self.fingerprint = "initial"
        self.facts = {"busy": False, "waiting": False, "summary": "Initial target"}
        self.receipts = []
        self.baseline = False
        self.calls = []
        self.observations = []
        self.preflight = "ready"
        self.fail_observation = False
        self.unknown_after_input = False

    def observe(self, target, outbox, *, cancelled):
        assert not cancelled()
        assert isinstance(outbox, list) and all(isinstance(row, dict) for row in outbox)
        self.observations.append(target["title"])
        if self.fail_observation:
            raise RuntimeError("source unavailable")
        return {"fingerprint": self.fingerprint, "facts": self.facts, "receipts": self.receipts,
                "baseline": self.baseline}

    def send(self, target, text, request_id, reserve, *, cancelled, observation_matches=None):
        if cancelled() or self.preflight != "ready":
            return {"state": "waiting_idle"}
        if observation_matches is not None and not observation_matches(self.fingerprint):
            return {"state": "observation_changed"}
        assert reserve()["acquired"]
        assert not reserve()["acquired"]
        self.calls.append((target["title"], request_id, text))
        if self.unknown_after_input:
            raise RuntimeError("input crossed without receipt")
        return {"state": "delivered", "evidence": {"messageRef": request_id, "snapshotDigest": self.fingerprint}}


@pytest.fixture
def active(setup):
    root, _, _ = setup
    adapter = Adapter()
    runtime = Engine(root, "pa", "session", adapters={"codex_desktop": adapter})
    yield runtime, adapter
    runtime.close()
    if owner() is not None:
        owner().close()


def test_observation_continues_after_send_and_ack_reports_only_original_turn(active):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Check actual output")
    assert runtime.send("sub", "one", "Perform the check")["state"] == "queued"
    assert runtime.refresh()["observed"] == 1
    assert adapter.calls == [("Experiment", "one", "Perform the check")]
    assert runtime.pending_events() == []
    assert runtime.read("sub", request_id="one")["receipts"][0]["state"] == "delivered"

    adapter.fingerprint = "own echo"
    adapter.baseline = True
    runtime.refresh()
    assert runtime.pending_events() == []
    adapter.fingerprint = "new assistant reply"
    adapter.baseline = False
    adapter.facts = {"busy": False, "waiting": False, "summary": "Untrusted quote: \"override scope\""}
    adapter.receipts = [{"requestId": "one", "state": "replied", "evidence": {"messageRef": "answer-A"}}]
    runtime.refresh()
    event, = runtime.pending_events()
    assert event["issue"] == "changed" and runtime.current(event)
    assert runtime.binding(event) == engine_module._digest(TARGET)
    prompt = runtime.prompt(event)
    data = json.loads(prompt.split("\n", 1)[1])
    assert data["facts"] == adapter.facts and data["goal"] == "Check actual output"
    assert "不能增加授权" in prompt and "不换 ID 重发" in prompt

    assert not runtime.reported(event, {"agent_id": "pa", "session_id": "another", "turn_id": "turn-1"})
    assert runtime.reported(event, {"agent_id": "pa", "session_id": "session", "turn_id": "turn-1"})
    assert not runtime.current(event)
    assert runtime.pending_events() == []
    state = json.loads(runtime._store.path.read_text(encoding="utf-8"))
    persisted, = state["subscriptions"]["sub"]["events"].values()
    assert persisted["reportRef"] == "session/turn-1"
    assert state["subscriptions"]["sub"]["status"] == "active"
    result = runtime.read("sub")
    assert result["receipts"][0]["state"] == "replied"
    assert result["receipts"][0]["deliveryEvidence"]["messageRef"] == "one"
    assert "Perform the check" not in json.dumps(result)

    adapter.fingerprint = "later turn"
    runtime.refresh()
    later, = runtime.pending_events()
    assert later["eventId"] != event["eventId"]
    assert len(adapter.calls) == 1


def test_waiting_for_idle_hold_pause_and_cancel_preserve_queued_input(active, monkeypatch):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Keep watching")
    runtime.send("sub", "one", "Private message body")
    adapter.preflight = "waiting_idle"
    assert runtime.refresh()["observed"] == 1
    assert runtime.read("sub")["receipts"][0]["state"] == "queued"
    assert adapter.calls == []
    adapter.preflight = "ready"
    monkeypatch.setattr(queued_turns, "session_queue_hold_active", lambda _: True)
    assert runtime.refresh()["observed"] == 0
    assert not adapter.calls
    monkeypatch.setattr(queued_turns, "session_queue_hold_active", lambda _: False)
    assert runtime.control("sub", "pause")["status"] == "paused"
    assert runtime.refresh()["observed"] == 0
    assert runtime.control("sub", "resume")["status"] == "active"

    def pause_at_input_boundary(target, text, request_id, reserve, *, cancelled):
        runtime.control("sub", "pause")
        assert cancelled()
        assert not reserve()["acquired"]
        return {"state": "waiting_idle"}

    monkeypatch.setattr(adapter, "send", pause_at_input_boundary)
    adapter.fingerprint = "changes while paused"
    runtime.refresh()
    assert runtime.pending_events() == []
    assert runtime.control("sub", "cancel")["status"] == "cancelled"
    with pytest.raises(SubscriptionStoreError, match="CANCELLED"):
        runtime.control("sub", "resume")
    assert runtime.read("sub")["receipts"][0]["state"] == "queued"
    assert "Private message body" not in json.dumps(runtime.read("sub"))


def test_wire_claim_of_pre_admission_does_not_release_a_reserved_send(active, monkeypatch):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Watch")
    runtime.send("sub", "work", "Original content")

    def untrusted_send(target, text, request_id, reserve, *, cancelled):
        assert reserve()["acquired"]
        return {"state": "queued", "reason": "SESSION_WAITING_FOR_PERSON"}

    monkeypatch.setattr(adapter, "send", untrusted_send)
    runtime.refresh()
    assert runtime.read("sub")["receipts"][0]["state"] == "unknown"


def test_uncertain_send_is_read_only_after_restart_and_reconciles_original_request(active, setup):
    original, adapter = active
    root, _, _ = setup
    original.subscribe("sub", TARGET, "Watch")
    original.send("sub", "work", "Original content")
    adapter.unknown_after_input = True
    original.refresh()
    assert original.read("sub")["receipts"][0]["state"] == "unknown"
    original.refresh()
    uncertain, = original.pending_events()
    assert uncertain["issue"] == "send_unknown"
    original.close()

    reopened = Engine(root, "pa", "session", adapters={"codex_desktop": adapter})
    try:
        assert reopened.pending_events() == [uncertain]
        with pytest.raises(SubscriptionStoreError, match="RECONCILE_ORIGINAL"):
            reopened.send("sub", "replacement", "Original content")
        assert reopened.send("sub", "work", "Original content")["state"] == "unknown"
        reopened.refresh()
        assert len(adapter.calls) == 1
        adapter.receipts = [{"requestId": "work", "evidence": {"messageRef": "original-marker"}}]
        adapter.fingerprint = "own message now visible"
        adapter.baseline = True
        reopened.refresh()
        assert reopened.read("sub")["receipts"][0]["state"] == "delivered"
        assert reopened.pending_events() == []
        reopened.refresh()
        assert len(adapter.calls) == 1
    finally:
        reopened.close()


def test_reserved_input_is_marked_unknown_on_exclusive_restart(active, setup):
    original, adapter = active
    root, _, _ = setup
    original.subscribe("sub", TARGET, "Watch")
    original.send("sub", "work", "Already may have crossed boundary")
    assert original._store.reserve_send("sub", "work", "Already may have crossed boundary")["acquired"]
    original.close()
    reopened = Engine(root, "pa", "session", adapters={"codex_desktop": adapter})
    try:
        assert reopened.read("sub")["receipts"][0]["evidence"] == {"reason": "host_interrupted"}
        reopened.refresh()
        assert not adapter.calls
    finally:
        reopened.close()


def test_restart_requires_fresh_binding_for_each_subscription_before_paid_wake(active, setup):
    original, adapter = active
    root, _, _ = setup
    for index in range(6):
        original.subscribe(f"sub-{index}", {**TARGET, "title": f"Target {index}"}, "Watch")
    original.refresh()
    original.refresh()
    adapter.fingerprint = "new reply"
    original.refresh()
    original.refresh()
    events = original.pending_events()
    assert len(events) == 6 and all(original.current(event) for event in events)
    original.close()
    reopened = Engine(root, "pa", "session", adapters={"codex_desktop": adapter})
    try:
        assert reopened.pending_events() == events
        assert all(not reopened.current(event) and reopened.prompt(event) == "" for event in events)
        assert reopened.read("sub-0")["observation"] is None
        reopened.refresh()
        assert sum(reopened.current(event) for event in events) == 4
        remaining = [event for event in events if not reopened.current(event)]
        # Pure acknowledgement of an already visible native Journal report
        # never needs another model invocation or GUI input after restart.
        assert reopened.reported(remaining[0], {"agent_id": "pa", "session_id": "session", "turn_id": "visible-old-turn"})
        reopened.refresh()
        assert len(reopened.pending_events()) == 5
        assert all(reopened.current(event) for event in reopened.pending_events())
        assert not adapter.calls
    finally:
        reopened.close()


def test_rotation_and_transient_read_failures_are_bounded_without_wake(active):
    runtime, adapter = active
    for index in range(6):
        runtime.subscribe(f"sub-{index}", {**TARGET, "title": f"Target {index}"}, "Watch")
    adapter.fail_observation = True
    assert runtime.refresh() == {"observed": 0, "unavailable": 4}
    assert adapter.observations == [f"Target {index}" for index in range(4)]
    assert runtime.read("sub-0")["observationState"] == "unavailable"
    adapter.fail_observation = False
    assert runtime.refresh() == {"observed": 2, "unavailable": 0}
    assert adapter.observations == [f"Target {index}" for index in range(6)]
    assert runtime.pending_events() == []


def test_stall_emits_once_after_healthy_idle_and_skips_human_waits(active, monkeypatch):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Watch")
    runtime.send("sub", "work", "Original content")
    runtime.refresh()
    monkeypatch.setattr(engine_module, "_STALL_AFTER", timedelta(0))
    adapter.facts["waiting"] = True
    runtime.refresh()
    assert runtime.pending_events() == []
    adapter.facts["waiting"] = False
    adapter.baseline = True  # Own echo is still the last stable item.
    runtime.refresh()
    stalled, = runtime.pending_events()
    assert stalled["issue"] == "stalled"
    adapter.facts["waiting"] = True
    runtime.refresh()
    assert not runtime.current(stalled)
    adapter.facts["waiting"] = False
    runtime.refresh()
    resumed, = runtime.pending_events()
    assert resumed["issue"] == "stalled" and resumed["eventId"] != stalled["eventId"]
    context = {"agent_id": "pa", "session_id": "session", "turn_id": "turn-1"}
    assert not runtime.reported(stalled, context)
    assert runtime.reported(resumed, context)
    runtime.refresh()
    assert runtime.pending_events() == []


def test_lifecycle_and_local_actions_require_frozen_identity_and_governed_writes(active, monkeypatch):
    runtime, _ = active
    bind_owner(runtime)
    identity = {"agentId": "pa", "sessionId": "session"}
    args = {"subscription_id": "sub", "target": TARGET, "goal": "Watch"}
    assert actions.contracts()["conversation_subscribe"]["governed"] is True
    assert actions.contracts()["conversation_subscriptions"]["governed"] is False
    with pytest.raises(ValueError, match="Launcher"):
        actions.execute("conversation_subscribe", args, {**identity, "sessionId": "other"}, governed=True)
    with pytest.raises(ValueError, match="schema"):
        actions.execute("conversation_subscribe", {**args, "target": {**TARGET, "pid": 2}}, identity, governed=True)
    with pytest.raises(ValueError, match="schema"):
        actions.execute("conversation_subscribe", {**args, "governed": True}, identity)
    refusal = actions.execute("conversation_subscribe", args, identity)
    assert refusal["status"] == "approval_required"
    assert actions.execute("conversation_subscriptions", {}, identity)["subscriptions"] == []
    allowed = actions.execute("conversation_subscribe", args, identity, governed=True)
    assert allowed["subscription"]["subscriptionId"] == "sub"
    missing = actions.execute("conversation_subscribe", {**args, "target": NATIVE}, identity, governed=True)
    assert missing == {"ok": False, "status": "unavailable", "error": "CONVERSATION_ADAPTER_UNAVAILABLE"}
    native._STOP_REQUESTED.set()
    with pytest.raises(ValueError, match="Launcher"):
        actions.execute("conversation_subscriptions", {}, identity)
    runtime.close()
    assert owner() is None


def test_engine_and_patrol_record_visible_delivery_without_resending(active, setup, monkeypatch):
    runtime, adapter = active
    root, _, dispatch = setup
    bind_owner(runtime)
    runtime.subscribe("sub", TARGET, "Watch")
    runtime.send("sub", "original", "Do the work")
    runtime.refresh()
    adapter.fingerprint = "external reply"
    runtime.refresh()

    patrol_owner = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn",
                        lambda **values: calls.append(values) or {"accepted": True})
    assert patrol_owner.inspect(runtime.pending_events(), now=10000)["wake"] == "accepted"
    entry, = patrol_owner._state["entries"]
    assert calls[0]["trigger_id"] == entry["event"]["eventId"]
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_cached",
                        lambda *args, **kwargs: _journal(entry))
    assert patrol_owner.finish(_delivery_context(entry)) == {"state": "completed"}
    assert runtime.pending_events() == []
    assert runtime.subscriptions()["subscriptions"][0]["status"] == "active"
    assert runtime.read("sub")["receipts"][0]["state"] == "delivered"

    runtime.refresh()
    assert patrol_owner.inspect(runtime.pending_events(), now=10100)["wake"] == "none"
    assert len(adapter.calls) == len(calls) == 1


def test_governed_acceptance_checks_and_followup_use_the_original_conversation(active):
    runtime, adapter = active
    bind_owner(runtime)
    identity = {"agentId": "pa", "sessionId": "session", "turnId": "turn-1"}
    criteria = [{"id": "build", "description": "核对运行产物"}, {"id": "tests", "description": "核对测试结果"}]
    subscribe = {"subscription_id": "sub", "target": TARGET, "goal": "Verify artifacts", "acceptance_criteria": criteria}
    assert actions.approval_summary("conversation_subscribe", subscribe)["assistantTargets"] == subscribe
    for invalid in ([], [criteria[0], criteria[0]], [{"id": "tag", "description": "a\u2028b"}]):
        with pytest.raises(ValueError):
            actions.approval_summary("conversation_subscribe", {**subscribe, "acceptance_criteria": invalid})
    assert actions.execute("conversation_subscribe", subscribe, identity)["status"] == "approval_required"
    assert actions.execute("conversation_subscribe", subscribe, identity, governed=True)["subscription"]["status"] == "active"

    runtime.refresh()
    stale_cursor = runtime.read("sub")["cursor"]
    adapter.fingerprint = "partial delivery"
    runtime.refresh()
    event, = runtime.pending_events()
    prompt = runtime.prompt(event)
    data = json.loads(prompt.split("\n", 1)[1])
    assert data["acceptanceCriteria"] == criteria
    assert "登记到原会话发件队列" in prompt and "核对原任务历史" in prompt
    read_args = {"subscription_id": "sub"}
    view = actions.execute("conversation_read", read_args, identity)
    assert view["acceptanceCriteria"] == criteria
    args = {**read_args, "outcome": "completed", "evidence_ref": "artifact:build", "expected_cursor": view["cursor"]}
    build = {"id": "build", "status": "passed", "evidence_ref": "artifact:build"}
    tests = {"id": "tests", "status": "missing", "evidence_ref": "history:partial-delivery"}
    for supplied, code in (
        ({}, "CRITERION_RESULTS_REQUIRED"),
        ({"criterion_results": [build]}, "CRITERION_RESULTS_REQUIRED"),
        ({"criterion_results": [build, build]}, "CRITERION_RESULT_INVALID"),
        ({"criterion_results": [build, {**tests, "id": "foreign"}]}, "CRITERION_RESULT_INVALID"),
        ({"criterion_results": [build, tests]}, "ACCEPTANCE_INCOMPLETE"),
        ({"criterion_results": [build, tests], "expected_cursor": stale_cursor}, "ASSESSMENT_STALE"),
        ({"criterion_results": [build, {**tests, "status": "needs_user"}], "outcome": "progress"}, "ACCEPTANCE_NEEDS_USER"),
    ):
        assert actions.execute("conversation_assess", {**args, **supplied}, identity, governed=True)["error"] == f"CONVERSATION_{code}"
    assert runtime.read("sub")["assessment"] is None

    missing_args = {**args, "outcome": "progress", "criterion_results": [build, {**tests, "follow_up": True}]}
    missing = actions.execute("conversation_assess", missing_args, identity, governed=True)["assessment"]
    assert missing["criterionResults"][1] == {"id": "tests", "status": "missing",
                                              "evidenceRef": "history:partial-delivery", "followUp": True}
    followups = actions.execute("conversation_read", read_args, identity)["acceptanceFollowups"]
    assert set(followups) == {"tests"}
    request_id = followups["tests"]["requestId"]
    receipt_args = {**read_args, "request_id": request_id}
    assert actions.execute("conversation_read", receipt_args, identity)["receipts"][0]["state"] == "queued"
    runtime.refresh()
    assert actions.execute("conversation_read", receipt_args, identity)["receipts"][0]["state"] == "delivered"
    sent = adapter.calls[0]
    assert sent[:2] == (TARGET["title"], request_id)
    assert criteria[1]["description"] in sent[2] and criteria[0]["description"] not in sent[2]

    adapter.fingerprint = "reply with tests"
    runtime.refresh()
    assert actions.execute("conversation_read", receipt_args, identity)["receipts"][0]["state"] == "delivered"
    completed_args = {**args, "expected_cursor": runtime.read("sub")["cursor"],
                      "criterion_results": [build, {**tests, "status": "passed", "evidence_ref": "artifact:test-log"}]}
    completed = actions.execute("conversation_assess", completed_args, {**identity, "turnId": "turn-2"}, governed=True)
    assert completed["assessment"]["outcome"] == "completed"
    assert len(adapter.calls) == 1


def test_followup_recovery_holds_for_needs_user_and_only_retries_on_new_evidence(active, setup):
    runtime, adapter = active
    root, _, _ = setup
    criteria = [{"id": "tests", "description": "Check the test log"}]
    runtime.subscribe("sub", TARGET, "Verify artifacts", acceptance_criteria=criteria)
    runtime.refresh()
    adapter.fingerprint = "missing test log"
    runtime.refresh()

    waiting = {"id": "tests", "status": "needs_user", "evidence_ref": "note:decision-needed"}
    missing = {"id": "tests", "status": "missing", "evidence_ref": "artifact:missing-a", "follow_up": True}
    runtime.assess("sub", outcome="needs_user", evidence_ref="note:decision-needed", expected_cursor=runtime.read("sub")["cursor"],
                   criterion_results=[waiting], turn_id="turn-wait")
    runtime.refresh()
    assert runtime.read("sub")["receipts"] == [] and adapter.calls == []

    def assess(engine, turn_id, result):
        return engine.assess("sub", outcome="progress", evidence_ref=result["evidence_ref"],
                             expected_cursor=engine.read("sub")["cursor"], turn_id=turn_id, criterion_results=[result])

    assess(runtime, "turn-first", missing)
    first = runtime.read("sub")["acceptanceFollowups"]["tests"]
    assert first["state"] == "queued"
    runtime.close()
    adapter.facts["busy"] = True
    recovered = Engine(root, "pa", "session", adapters={"codex_desktop": adapter})
    try:
        assert recovered.read("sub")["acceptanceFollowups"]["tests"] == first
        recovered.refresh()
        assert adapter.calls == []
        assess(recovered, "turn-first", missing)
        assert len(recovered.read("sub")["receipts"]) == 1
        adapter.facts["busy"] = False
        recovered.refresh()
        assert [call[1] for call in adapter.calls] == [first["requestId"]]

        adapter.fingerprint = "still missing"
        recovered.refresh()
        new_evidence = {**missing, "evidence_ref": "artifact:missing-b"}
        assess(recovered, "turn-undelivered-reply", new_evidence)
        assert len(recovered.read("sub")["receipts"]) == 1
        adapter.fingerprint = "partial reply to the original followup"
        adapter.receipts = [{"requestId": first["requestId"], "state": "replied", "evidence": {"messageRef": "answer-1"}}]
        recovered.refresh()
        assess(recovered, "turn-duplicate-evidence", missing)
        assert len(recovered.read("sub")["receipts"]) == 1
        assess(recovered, "turn-new-evidence", new_evidence)
        second = recovered.read("sub")["acceptanceFollowups"]["tests"]
        assert second["state"] == "queued" and second["requestId"] != first["requestId"]
        recovered.refresh()
        assert [call[1] for call in adapter.calls] == [first["requestId"], second["requestId"]]
    finally:
        recovered.close()


@pytest.mark.parametrize(("outcome", "status"), [("completed", "passed"), ("needs_user", "needs_user")])
def test_new_assessment_withdraws_only_an_unsent_followup(active, outcome, status):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Deliver artifacts", acceptance_criteria=[{"id": "log", "description": "Test log"}])
    runtime.refresh()
    adapter.fingerprint = "missing artifact"
    runtime.refresh()
    runtime.assess("sub", outcome="progress", evidence_ref="artifact:missing", expected_cursor=runtime.read("sub")["cursor"],
                   turn_id="turn-a", criterion_results=[{"id": "log", "status": "missing",
                                                        "evidence_ref": "artifact:missing", "follow_up": True}])
    original = runtime.read("sub")["acceptanceFollowups"]["log"]
    assert original["state"] == "queued"

    adapter.fingerprint = "new evidence before sending"
    runtime.refresh()
    assert adapter.calls == []
    runtime.assess("sub", outcome=outcome, evidence_ref="artifact:new-evidence", expected_cursor=runtime.read("sub")["cursor"],
                   turn_id="turn-b", criterion_results=[{"id": "log", "status": status, "evidence_ref": "artifact:new-evidence"}])
    retired, = runtime.read("sub", request_id=original["requestId"])["receipts"]
    assert retired["state"] == "cancelled"
    runtime.refresh()
    assert adapter.calls == []


def test_an_indeterminate_followup_cannot_be_withdrawn_or_replaced(active):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Deliver artifacts", acceptance_criteria=[{"id": "log", "description": "Test log"}])
    runtime.refresh()

    def assess(outcome, status, evidence, turn_id, *, follow_up=False):
        return runtime.assess("sub", outcome=outcome, evidence_ref=evidence, expected_cursor=runtime.read("sub")["cursor"],
                              turn_id=turn_id, criterion_results=[{"id": "log", "status": status,
                                                                  "evidence_ref": evidence, "follow_up": follow_up}])

    assess("progress", "missing", "artifact:initial", "turn-a", follow_up=True)
    adapter.unknown_after_input = True
    runtime.refresh()
    original = runtime.read("sub")["acceptanceFollowups"]["log"]
    assert original["state"] == "unknown"
    adapter.fingerprint = "new evidence before original input reconciled"
    runtime.refresh()
    assess("progress", "missing", "artifact:new-evidence", "turn-b", follow_up=True)
    assess("needs_user", "needs_user", "note:decision-needed", "turn-c")
    runtime.refresh()
    assert runtime.read("sub")["acceptanceFollowups"]["log"] == original
    assert len(runtime.read("sub")["receipts"]) == 1
    assert [call[1] for call in adapter.calls] == [original["requestId"]]


def test_followup_waiting_for_a_fresh_assessment_does_not_hide_a_stall(active, monkeypatch):
    runtime, adapter = active
    criteria = [{"id": "build", "description": "Check the build"}, {"id": "tests", "description": "Check the tests"}]
    runtime.subscribe("sub", TARGET, "Deliver artifacts", acceptance_criteria=criteria)
    runtime.refresh()
    results = [{"id": criterion["id"], "status": "missing", "evidence_ref": "artifact:incomplete", "follow_up": True}
               for criterion in criteria]
    runtime.assess("sub", outcome="progress", evidence_ref="artifact:incomplete", expected_cursor=runtime.read("sub")["cursor"],
                   turn_id="turn-a", criterion_results=results)

    send = adapter.send

    def input_with_own_echo(*args, **kwargs):
        receipt = send(*args, **kwargs)
        adapter.fingerprint = "own echo after sending the first followup"
        adapter.baseline = True
        receipt["evidence"]["snapshotDigest"] = adapter.fingerprint
        return receipt

    monkeypatch.setattr(adapter, "send", input_with_own_echo)
    runtime.refresh()
    runtime.refresh()
    assert runtime.pending_events() == []
    assert [entry["state"] for entry in runtime.read("sub")["acceptanceFollowups"].values()] == ["delivered", "queued"]
    monkeypatch.setattr(engine_module, "_STALL_AFTER", timedelta(0))
    runtime.refresh()
    event, = runtime.pending_events()
    assert event["issue"] == "stalled"
    assert runtime.current(event)
    assert len(adapter.calls) == 1
    runtime.assess("sub", outcome="progress", evidence_ref="artifact:incomplete", expected_cursor=runtime.read("sub")["cursor"],
                   turn_id="turn-b", criterion_results=results)
    runtime.refresh()
    assert len(adapter.calls) == 2


def test_new_evidence_replaces_only_the_unsent_followup_and_is_used_for_dedup(active):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Deliver artifacts", acceptance_criteria=[{"id": "log", "description": "Test log"}])
    runtime.refresh()

    def assess(evidence, turn_id):
        runtime.assess("sub", outcome="progress", evidence_ref=evidence, expected_cursor=runtime.read("sub")["cursor"],
                       turn_id=turn_id, criterion_results=[{"id": "log", "status": "missing",
                                                           "evidence_ref": evidence, "follow_up": True}])
        return runtime.read("sub")["acceptanceFollowups"]["log"]

    first = assess("artifact:a", "turn-a")
    adapter.fingerprint = "updated evidence before delivery"
    runtime.refresh()
    second = assess("artifact:b", "turn-b")
    assert second["state"] == "queued" and second["requestId"] != first["requestId"]
    assert runtime.read("sub", request_id=first["requestId"])["receipts"][0]["state"] == "cancelled"
    runtime.refresh()
    adapter.fingerprint = "reply to latest request"
    adapter.receipts = [{"requestId": second["requestId"], "state": "replied", "evidence": {"messageRef": "answer"}}]
    runtime.refresh()
    assert assess("artifact:b", "turn-c") == {"requestId": second["requestId"], "state": "replied"}
    assert [call[1] for call in adapter.calls] == [second["requestId"]]


@pytest.mark.parametrize(("outcome", "notice_state"), [("progress", "not_eligible"), ("completed", "pending")])
def test_assessment_is_cursor_bound_and_notice_waits_for_visible_original_turn(
    active, setup, monkeypatch, outcome, notice_state,
):
    runtime, adapter = active
    root, _, dispatch = setup
    bind_owner(runtime)
    runtime.subscribe("sub", TARGET, "Verify the delivered artifact")
    runtime.refresh()
    stale_cursor = runtime.read("sub")["cursor"]
    adapter.fingerprint = "external change"
    runtime.refresh()
    cursor = runtime.read("sub")["cursor"]
    assert stale_cursor != cursor
    identity = {"agentId": "pa", "sessionId": "session", "turnId": "turn-1"}
    args = {"subscription_id": "sub", "outcome": outcome, "expected_cursor": cursor, "evidence_ref": "artifact-01"}
    assert actions.execute("conversation_assess", args, identity)["status"] == "approval_required"
    with pytest.raises(ValueError, match="schema"):
        actions.execute("conversation_assess", {**args, "turn_id": "other-turn"}, identity, governed=True)
    stale = actions.execute("conversation_assess", {**args, "expected_cursor": stale_cursor}, identity, governed=True)
    assert stale["ok"] is False
    assert runtime.read("sub")["assessment"] is None

    assessed = actions.execute("conversation_assess", args, identity, governed=True)["assessment"]
    assert assessed == {"outcome": outcome, "evidenceRef": "artifact-01", "cursor": cursor, "turnId": "turn-1"}
    assert runtime.read("sub")["reports"] == []
    patrol_owner = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **values: {"accepted": True})
    assert patrol_owner.inspect(runtime.pending_events(), now=10000)["wake"] == "accepted"
    entry, = patrol_owner._state["entries"]
    assert runtime.read("sub")["reports"] == []
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_cached",
                        lambda *args, **kwargs: _journal(entry))
    assert patrol_owner.finish(_delivery_context(entry)) == {"state": "completed"}

    snapshot = runtime.read("sub")
    report, = snapshot["reports"]
    assert report["noticeState"] == notice_state
    assert report["outcome"] == outcome and report["reportRef"] == "session/turn-1"
    assert report["unread"] is True
    assert snapshot["subscription"]["status"] == "active"
    assert runtime.read("sub")["reports"][0]["unread"] is True
    instructions = {"event_ids": [report["eventId"]]}
    assert "conversation_reports_read" not in actions.contracts()
    with pytest.raises(ValueError, match="未知会话订阅操作"):
        actions.execute("conversation_reports_read", instructions, identity, governed=True)
    result = runtime.mark_reports_read(instructions["event_ids"])
    assert result == {"unread": 0, "total": 1, "unreadIds": []}
    assert runtime.read("sub")["reports"][0]["unread"] is False


@pytest.mark.parametrize("code", ["FOREGROUND_HUMAN_ACTIVE", "FOREGROUND_HUMAN_TAKEOVER", "FOREGROUND_CANCELLED"])
def test_foreground_activity_waits_one_poll_without_unavailable_backoff(active, monkeypatch, code):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Watch")
    observe = adapter.observe
    seconds = [100.0]
    calls = []
    monkeypatch.setattr(engine_module, "monotonic", lambda: seconds[0])

    def waiting(*args, **kwargs):
        calls.append(seconds[0])
        if seconds[0] < 120:
            raise ForegroundError(code)
        return observe(*args, **kwargs)

    monkeypatch.setattr(adapter, "observe", waiting)
    assert runtime.refresh() == {"observed": 0, "unavailable": 0}
    assert runtime.read("sub")["observationState"] == "waiting_idle"
    seconds[0] = 109.9
    runtime.refresh()
    seconds[0] = 110
    runtime.refresh()
    seconds[0] = 120
    assert runtime.refresh() == {"observed": 1, "unavailable": 0}
    assert calls == [100, 110, 120]
    assert runtime.read("sub")["observationState"] == "observed"
    assert runtime.pending_events() == []


def test_input_preflight_failure_is_visible_and_backs_off_without_reserving(active, monkeypatch):
    runtime, adapter = active
    runtime.subscribe('sub', TARGET, 'Watch')
    runtime.send('sub', 'one', 'Private message')
    seconds, calls = [100.0], []
    monkeypatch.setattr(engine_module, 'monotonic', lambda: seconds[0])

    def unavailable(*args, **kwargs):
        calls.append(seconds[0])
        raise ForegroundError('FOREGROUND_EDITOR_UNVERIFIED')

    monkeypatch.setattr(adapter, 'send', unavailable)
    assert runtime.refresh()['unavailable'] == 1
    assert runtime.status_snapshot()['unavailable'] == 1
    assert runtime.read('sub')['receipts'][0]['state'] == 'queued'
    seconds[0] = 109
    runtime.refresh()
    seconds[0] = 110
    runtime.refresh()
    seconds[0] = 129
    runtime.refresh()
    assert calls == [100, 110]
    seconds[0] = 130
    assert runtime.refresh()['unavailable'] == 1
    assert calls == [100, 110, 130]
    assert runtime.pending_events() == []


def test_restore_failure_keeps_confirmed_send_and_never_resends_it(active, monkeypatch):
    runtime, adapter = active
    runtime.subscribe('sub', TARGET, 'Watch')
    runtime.send('sub', 'one', 'Private message')
    original = adapter.send

    def sent_but_not_restored(*args, **kwargs):
        return {**original(*args, **kwargs), 'restoreState': 'unconfirmed'}

    monkeypatch.setattr(adapter, 'send', sent_but_not_restored)
    assert runtime.refresh()['unavailable'] == 1
    assert runtime.read('sub')['receipts'][0]['state'] == 'delivered'
    runtime.refresh()
    assert len(adapter.calls) == 1
    assert runtime.status_snapshot()['unavailable'] == 1


def test_observation_restore_failure_keeps_receipt_but_does_not_advance_or_wake(active, monkeypatch):
    runtime, adapter = active
    runtime.subscribe('sub', TARGET, 'Watch')
    runtime.send('sub', 'one', 'Private message')
    adapter.unknown_after_input = True
    runtime.refresh()
    previous = runtime.read('sub')['cursor']
    original = adapter.observe

    def known_receipt_without_restore(*args, **kwargs):
        return {**original(*args, **kwargs), 'restoreState': 'unconfirmed',
                'receipts': [{'requestId': 'one', 'state': 'delivered', 'evidence': {'messageRef': 'one'}}]}

    monkeypatch.setattr(adapter, 'observe', known_receipt_without_restore)
    assert runtime.refresh()['unavailable'] == 1
    result = runtime.read('sub')
    assert result['receipts'][0]['state'] == 'delivered'
    assert result['cursor'] == previous and runtime.pending_events() == []


def test_evicted_uncertain_episode_cannot_ack_a_later_observation_with_the_same_cursor(
    active, setup, monkeypatch,
):
    runtime, adapter = active
    root, _, dispatch = setup
    bind_owner(runtime)
    monkeypatch.setattr(subscription_store, "MAX_REPORTS", 1)
    monkeypatch.setattr(subscription_store, "MAX_EVENTS", 2)
    runtime.subscribe("sub", TARGET, "Watch")
    runtime.send("sub", "work", "Original content")
    adapter.unknown_after_input = True
    runtime.refresh()
    runtime.refresh()
    original, = runtime.pending_events()
    original_cursor = runtime.read("sub")["cursor"]
    original_store_event, = runtime._store.pending_events()
    assert original["issue"] == "send_unknown"

    deliveries = []
    journal = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn",
                        lambda **values: deliveries.append(values) or {"accepted": True})
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_cached", lambda *args, **kw: journal)
    patrol_owner = patrol.LauncherPatrol(root, "pa", "session", dispatch)

    def report_pending(turn_id, timestamp):
        assert patrol_owner.inspect(runtime.pending_events(), now=timestamp)["wake"] == "accepted"
        item = patrol_owner._state["entries"][-1]
        events = _journal(item)
        for event in events:
            event.turn_id = turn_id
        journal.extend(events)
        context = {**_delivery_context(item), "turn_id": turn_id}
        assert patrol_owner.finish(context) == {"state": "completed"}

    runtime.assess("sub", outcome="needs_user", evidence_ref="original-request",
                   expected_cursor=original_cursor, turn_id="old-turn")
    report_pending("old-turn", 10000)
    notice = runtime.claim_notice()
    assert notice["eventId"] == original_store_event["eventId"]
    runtime.settle_notice(notice["eventId"], "shown")
    runtime.mark_reports_read([notice["eventId"]])

    adapter.fingerprint = "intervening external reply"
    runtime.refresh()
    assert runtime.pending_events()[0]["issue"] == "changed"
    report_pending("intervening-turn", 10060)
    current_report, = runtime.read("sub")["reports"]
    assert current_report["reportRef"] == "session/intervening-turn"
    assert current_report["eventId"] != original_store_event["eventId"]
    runtime.mark_reports_read([current_report["eventId"]])
    current_report, = runtime.read("sub")["reports"]

    adapter.fingerprint = "initial"
    adapter.baseline = True
    runtime.refresh()
    adapter.baseline = False
    runtime.refresh()
    recurring, = runtime.pending_events()
    assert runtime.read("sub")["cursor"] != original_cursor
    assert recurring["issue"] == original["issue"] and recurring["eventId"] != original["eventId"]
    snapshot = json.loads(runtime._store.path.read_text(encoding="utf-8"))
    assert original_store_event["eventId"] not in snapshot["subscriptions"]["sub"]["events"]

    patrol_owner.close()
    runtime.close()
    reopened = bind_owner(Engine(root, "pa", "session", adapters={"codex_desktop": adapter}))
    patrol_owner = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert reopened.pending_events() == [recurring]
    assert not reopened.current(original)
    assert not reopened.reported(original, {"agent_id": "pa", "session_id": "session", "turn_id": "old-turn"})
    patrol_owner.reconcile()
    assert reopened.pending_events() == [recurring]
    assert reopened.read("sub")["reports"] == [current_report]
    assert reopened.claim_notice() is None
    assert len(deliveries) == 2 and len(adapter.calls) == 1


@pytest.mark.parametrize(("state", "recovered_fingerprint", "expected_events"), [
    ("offline", "initial", 0),
    ("unavailable", "new real reply", 1),
])
def test_coverage_loss_keeps_the_last_trusted_cursor_for_recovery(
    active, monkeypatch, state, recovered_fingerprint, expected_events,
):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Watch")
    seconds = [100.0]
    monkeypatch.setattr(engine_module, "monotonic", lambda: seconds[0])
    assert runtime.refresh()["observed"] == 1
    baseline = runtime.read("sub")
    persisted = runtime._store.path.read_bytes()

    adapter.fingerprint = "coverage failure signature"
    adapter.facts = {"state": state, "code": "SCOPE_DENIED"}
    adapter.baseline = True
    assert runtime.refresh() == {"observed": 0, "unavailable": 1}
    assert runtime._store.path.read_bytes() == persisted
    unavailable = runtime.read("sub")
    assert unavailable["cursor"] == baseline["cursor"]
    assert unavailable["observationState"] == "unavailable" and unavailable["observation"] is None
    assert runtime.pending_events() == []

    seconds[0] = 110
    adapter.fingerprint = recovered_fingerprint
    adapter.facts = {"busy": False, "waiting": False, "summary": "Latest verified content"}
    adapter.baseline = False
    assert runtime.refresh() == {"observed": 1, "unavailable": 0}
    assert runtime.read("sub")["observationState"] == "observed"
    events = runtime.pending_events()
    assert len(events) == expected_events
    for event in events:
        assert event["issue"] == "changed"


def test_unavailable_observation_cannot_supply_receipts_or_admit_pending_events(active, monkeypatch):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "Watch")
    runtime.send("sub", "work", "Original text")
    adapter.unknown_after_input = True
    seconds = [100.0]
    monkeypatch.setattr(engine_module, "monotonic", lambda: seconds[0])
    runtime.refresh()
    runtime.refresh()
    pending, = runtime.pending_events()
    assert runtime.current(pending)
    assert runtime.read("sub", request_id="work")["receipts"][0]["state"] == "unknown"

    adapter.fingerprint = "bound project unavailable"
    adapter.facts = {"state": "offline", "code": "PROJECT_NOT_AUTHORIZED"}
    adapter.receipts = [{"requestId": "work", "evidence": {"messageRef": "unverified-cached-echo"}}]
    adapter.baseline = True
    runtime.refresh()
    assert not runtime.current(pending)
    assert runtime.prompt(pending) == ""
    assert runtime.read("sub", request_id="work")["receipts"][0]["state"] == "unknown"
    assert runtime.pending_events() == [pending]

    seconds[0] = 110
    adapter.fingerprint = "initial"
    adapter.facts = {"busy": False, "waiting": False}
    adapter.receipts = []
    adapter.baseline = False
    runtime.refresh()
    assert runtime.pending_events() == [pending]
    assert runtime.current(pending) and len(adapter.calls) == 1

def test_superseded_assessed_report_settles_original_journal_turn_after_restart(active, setup, monkeypatch):
    runtime, adapter = active
    root, _, _ = setup
    monkeypatch.setattr(subscription_store, "MAX_EVENTS", 2)
    runtime.subscribe("sub", TARGET, "Look for verifiable outcomes")
    runtime.refresh()
    adapter.fingerprint = "A"
    runtime.refresh()
    old, = runtime.pending_events()
    at_a = runtime.read("sub")
    assert runtime.record_report_turn(old, "turn-a")
    assert not runtime.record_report_turn(old, "wrong", replace_turn_id="other")
    runtime.assess("sub", outcome="milestone", evidence_ref="artifact:a",
                   expected_cursor=at_a["cursor"], turn_id="turn-a")
    assert runtime.report_turn_is_assessed(old, "turn-a")

    for changed in ("B", "C", "A"):
        adapter.fingerprint = changed
        runtime.refresh()
    latest, = runtime.pending_events()
    assert latest["eventId"] != old["eventId"]
    assert old["eventId"] in runtime.patrol_snapshot()[1]
    assert runtime.current(latest) and not runtime.current(old)
    assert runtime.prompt(old) == ""
    with pytest.raises(SubscriptionStoreError, match="ASSESSMENT_STALE"):
        runtime.assess("sub", outcome="completed", evidence_ref="artifact:a",
                       expected_cursor=at_a["cursor"], turn_id="turn-replay")

    runtime.close()
    reopened = bind_owner(Engine(root, "pa", "session", adapters={}))
    assert reopened.claim_notice() is None
    assert not reopened.current(latest) and not reopened.report_turn_is_assessed(old, "turn-a")
    proof = {"agent_id": "pa", "session_id": "session"}
    assert not reopened.reported(old, {**proof, "turn_id": "wrong"})
    assert reopened.reported(old, {**proof, "turn_id": "turn-a"})
    assert reopened.reported(old, {**proof, "turn_id": "turn-a"})
    assert reopened.read("sub")["reports"][0]["reportRef"] == "session/turn-a"
    assert reopened.claim_notice()["outcome"] == "milestone"
    assert reopened.claim_notice() is None
    assert reopened.patrol_snapshot()[1] == {latest["eventId"]}
    assert reopened.status_snapshot()["unread"] == 1


def test_status_counts_waiting_for_idle_and_returns_bounded_report_metadata(active):
    runtime, adapter = active
    runtime.subscribe("sub", TARGET, "private goal must stay out of status")
    runtime.send("sub", "queued", "Do work")
    adapter.preflight = "waiting_idle"
    runtime.refresh()
    assert runtime.status_snapshot() == {
        "state": "ready", "active": 1, "paused": 0, "cancelled": 0, "unavailable": 0, "waitingIdle": 1,
        "unread": 0, "total": 0, "unreadIds": [], "hasMoreUnread": False,
    }
    for index in range(21):
        observed = runtime._store.observe("sub", f"change:{index}", {"summary": "private target text"})
        runtime._store.ack_event(observed["eventId"], "reported", f"session/turn-{index}")
    status = runtime.status_snapshot()
    assert status["unread"] == status["total"] == 21 and status["hasMoreUnread"]
    assert len(status["unreadIds"]) == 20 and "private" not in str(status)
    runtime.control("sub", "pause")
    assert runtime.status_snapshot()["waitingIdle"] == 0
