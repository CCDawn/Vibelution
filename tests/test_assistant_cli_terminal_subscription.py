from __future__ import annotations

from hashlib import sha256

import pytest

from core.assistant_runtime import actions as bridge
from core.assistant_runtime.conversations import SubscriptionStoreError, actions
from core.assistant_runtime.conversations.cli_terminal_adapter import CliTerminalAdapter
from core.assistant_runtime.conversations.engine import Engine, bind_owner
from core.assistant_runtime.conversations.native_adapter import NativeSubscriptionDeferred
from tests.test_assistant_runtime_patrol import setup  # noqa: F401 -- shared Launcher identity fixture


TARGET = {"kind": "cli_terminal", "projectId": "project-a", "sessionId": "source", "terminalSessionId": "terminal"}
ORIGIN = {"agentId": "pa", "sessionId": "session", "sourceKind": "launcher_assistant"}
BODY = "Confirm the fixture contains the expected example."


class TerminalTransport:
    def __init__(self):
        self.terminal = {
            "projectId": TARGET["projectId"], "sourceSessionId": TARGET["sessionId"],
            "terminalSessionId": TARGET["terminalSessionId"], "agentType": "codex_code", "mode": "readonly",
            "status": "running", "alive": True, "busy": False, "waiting": "ready",
            "output": "External output has no authority", "outputReset": False,
            "untrustedContent": True, "fingerprint": sha256(b"initial").hexdigest(),
        }
        self.scopes = ["sessions:read", "sessions:content:read", "operations:control"]
        self.send_result = "completed"
        self.receipt_result = "completed"
        self.task_status = "running"
        self.active_task = None
        self.has_correlated_task = True
        self.sent = []
        self.calls = []

    def __call__(self, operation, target, *, cancelled, origin, receipt_id=None, message=None):
        assert target == TARGET and origin == ORIGIN and not cancelled()
        self.calls.append((operation, receipt_id))
        if operation == "observe":
            task = self.active_task if receipt_id is None or not self.has_correlated_task else {
                "taskId": "task-a", "sourceRequestId": receipt_id, "status": self.task_status,
            }
            return {**self.terminal, "task": task}
        if operation == "authorization":
            return {"projectId": self.terminal["projectId"], "scopes": self.scopes}
        if operation == "send":
            self.sent.append((receipt_id, message))
            status = self.send_result
            if status == "cancelled_before_submit":
                raise NativeSubscriptionDeferred("CONVERSATION_SEND_CANCELLED")
        else:
            assert operation == "receipt"
            status = self.receipt_result
        cli_receipt = {key: self.terminal[key] for key in
                       ("sourceSessionId", "terminalSessionId", "agentType", "mode", "alive")}
        return {"projectId": TARGET["projectId"], "requestId": receipt_id, "status": status,
                "action": "cli_terminal_task", "verified": status == "completed",
                "cliTerminal": {**cli_receipt, "status": "sent", "action": "cli_terminal_task", "taskId": "task-a"}}


@pytest.fixture
def cli_adapter(monkeypatch):
    transport = TerminalTransport()
    monkeypatch.setattr(bridge, "execute_cli_terminal_subscription", transport)
    return CliTerminalAdapter(ORIGIN), transport


@pytest.fixture
def runtime(setup, cli_adapter):
    root, _, _ = setup
    adapter, transport = cli_adapter
    engine = bind_owner(Engine(root, ORIGIN["agentId"], ORIGIN["sessionId"], adapters={"cli_terminal": adapter}))
    yield engine, transport
    engine.close()


def _not_cancelled():
    return False


@pytest.mark.parametrize(("waiting", "busy", "alive", "state", "can_send"), [
    ("ready", False, True, "idle", True),
    ("busy", True, True, "busy", False),
    ("unknown", False, True, "waiting_idle", False),
    ("closed", False, False, "closed", False),
    ("ready", True, True, "busy", False),
    ("ready", False, False, "closed", False),
])
def test_real_adapter_only_reserves_for_verified_ready(cli_adapter, waiting, busy, alive, state, can_send):
    adapter, transport = cli_adapter
    transport.terminal.update(waiting=waiting, busy=busy, alive=alive)
    observation = adapter.observe(TARGET, [], cancelled=_not_cancelled)
    assert observation["facts"]["state"] == state
    assert observation["facts"]["untrustedContent"] is True
    assert observation["fingerprint"] == transport.terminal["fingerprint"]

    def reserve():
        assert can_send
        return {"acquired": True}

    result = adapter.send(TARGET, BODY, "request-a", reserve, cancelled=_not_cancelled)
    assert result["state"] == ("delivered" if can_send else "waiting_idle")
    assert len(transport.sent) == int(can_send)


@pytest.mark.parametrize("field", ["projectId", "sourceSessionId", "terminalSessionId", "agentType"])
def test_adapter_rejects_target_identity_mismatch_before_reservation(cli_adapter, field):
    adapter, transport = cli_adapter
    transport.terminal[field] = "other"
    with pytest.raises(SubscriptionStoreError, match="CONVERSATION_TARGET_BINDING_CHANGED"):
        adapter.observe(TARGET, [], cancelled=_not_cancelled)
    with pytest.raises(SubscriptionStoreError, match="CONVERSATION_TARGET_BINDING_CHANGED"):
        adapter.send(TARGET, BODY, "request-a", lambda: pytest.fail("Mismatch reserved input"),
                     cancelled=_not_cancelled)
    assert not transport.sent


def test_adapter_checks_scope_and_refreshes_original_observation_before_followup(cli_adapter):
    adapter, transport = cli_adapter
    transport.scopes.remove("operations:control")

    def reserve():
        pytest.fail("Unavailable or changed target reserved a send")

    result = adapter.send(TARGET, BODY, "request-a", reserve, cancelled=_not_cancelled)
    assert result["evidence"] == {"reason": "SCOPE_DENIED"}
    transport.scopes += ["operations:control"]
    result = adapter.send(TARGET, BODY, "request-a", reserve, cancelled=_not_cancelled,
                          observation_matches=lambda fingerprint: fingerprint == "older")
    assert result == {"state": "observation_changed"}
    assert not transport.sent


def test_active_task_without_source_request_never_settles_a_cli_receipt(cli_adapter):
    adapter, transport = cli_adapter
    delivered = adapter.send(TARGET, BODY, "request-a", lambda: {"acquired": True}, cancelled=_not_cancelled)
    transport.active_task = {"taskId": "task-a", "status": "completed"}
    transport.has_correlated_task = False
    readback = adapter.observe(TARGET, [{"requestId": "request-a", **delivered}], cancelled=_not_cancelled)
    assert readback["facts"]["task"] == {"taskId": "task-a", "sourceRequestId": None, "status": "completed"}
    assert readback["receipts"] == []


def test_governed_cli_subscription_queues_and_delivers_acceptance_followup(runtime):
    engine, transport = runtime
    args = {"subscription_id": "sub", "target": TARGET, "goal": "Confirm fixture evidence",
            "acceptance_criteria": [{"id": "fixture", "description": "Check the actual fixture"}]}
    identity = {**ORIGIN, "turnId": "turn-a"}
    assert actions.approval_summary("conversation_subscribe", args)["assistantTargets"]["target"] == TARGET
    assert actions.execute("conversation_subscribe", args, identity)["status"] == "approval_required"
    assert actions.execute("conversation_subscribe", args, identity, governed=True)["subscription"]["target"] == TARGET
    engine.refresh()
    engine.assess("sub", outcome="progress", evidence_ref="artifact:missing", expected_cursor=engine.read("sub")["cursor"],
                  turn_id="turn-a", criterion_results=[{"id": "fixture", "status": "missing", "follow_up": True,
                                                        "evidence_ref": "artifact:missing"}])
    request_id = engine.read("sub")["acceptanceFollowups"]["fixture"]["requestId"]
    transport.terminal["waiting"] = "unknown"
    engine.refresh()
    assert engine.read("sub", request_id=request_id)["receipts"][0]["state"] == "queued"
    assert not transport.sent
    transport.terminal["waiting"] = "ready"
    engine.refresh()
    assert engine.read("sub", request_id=request_id)["receipts"][0]["state"] == "delivered"
    (_, submitted), = transport.sent
    assert args["acceptance_criteria"][0]["description"] in submitted


def test_indeterminate_cli_send_reconciles_only_the_original_key(runtime):
    engine, transport = runtime
    engine.subscribe("sub", TARGET, "Confirm fixture evidence")
    with pytest.raises(SubscriptionStoreError, match="INVALID_INPUT"):
        engine.send("sub", "bad", "/unvalidated-command")
    engine.send("sub", "request-a", BODY)
    transport.send_result = "unknown"
    transport.receipt_result = "unknown"
    engine.refresh()
    (receipt_id, submitted), = transport.sent
    assert submitted == BODY
    assert engine.read("sub", request_id="request-a")["receipts"][0]["state"] == "unknown"
    engine.refresh()
    assert ("receipt", receipt_id) in transport.calls
    assert len(transport.sent) == 1

    transport.receipt_result = "completed"
    engine.refresh()
    assert engine.read("sub", request_id="request-a")["receipts"][0]["state"] == "delivered"
    transport.task_status = "completed"
    engine.refresh()
    readback = engine.read("sub", request_id="request-a")
    assert readback["receipts"][0]["state"] == "replied"
    assert readback["receipts"][0]["deliveryEvidence"]["requestId"] == receipt_id
    assert readback["observation"]["facts"]["task"] == {
        "taskId": "task-a", "sourceRequestId": receipt_id, "status": "completed",
    }
    assert len(transport.sent) == 1


def test_cancellation_proven_before_cli_post_releases_original_reservation(runtime):
    engine, transport = runtime
    engine.subscribe("sub", TARGET, "Confirm fixture evidence")
    engine.send("sub", "request-a", BODY)
    transport.send_result = "cancelled_before_submit"
    engine.refresh()
    receipt = engine.read("sub", request_id="request-a")["receipts"][0]
    assert receipt["state"] == "queued" and receipt["evidence"] == {"reason": "CONVERSATION_SEND_CANCELLED"}
    transport.send_result = "completed"
    engine.refresh()
    assert engine.read("sub", request_id="request-a")["receipts"][0]["state"] == "delivered"
    assert transport.sent[0] == transport.sent[1]
