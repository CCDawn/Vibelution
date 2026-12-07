"""Standing subscriptions pass the actual native approval classifier."""
import json

import pytest

from core.assistant_runtime.conversations import actions
from core.assistant_runtime.conversations.engine import Engine, bind_owner
from core.web.services.local_assistant import management_approval, management_permissions
from core.web.services.session.tool_approvals import _assistant_management_summary
from tests.test_assistant_conversation_subscriptions import TARGET
from tests.test_assistant_runtime_patrol import setup


def call(action, **parameters):
    return {"action": action, "arguments_json": json.dumps(parameters)}


def test_standing_consent_is_fixed_to_native_owner_and_existing_subscription(setup, monkeypatch):
    root, _, _ = setup
    engine = bind_owner(Engine(root, "pa", "session", adapters={"codex_desktop": object()}))
    runtime = {"agentId": "pa", "sessionId": "session", "turnId": "original-turn"}
    monkeypatch.setattr(management_permissions, "read", lambda _: {"preset": "request_approval"})
    requirement = management_approval.approval_requirement
    try:
        subscribe = call("conversation_subscribe", subscription_id="sub", target=TARGET, goal="Review owned result")
        assert requirement(runtime, subscribe) == ("always", "destructive")
        assert actions.execute("conversation_subscribe", json.loads(subscribe["arguments_json"]), runtime)["status"] == "approval_required"
        # Approved subscription creates standing authority for this exact target.
        assert actions.execute("conversation_subscribe", json.loads(subscribe["arguments_json"]), runtime, governed=True)["subscription"]["status"] == "active"
        send = call("conversation_send", subscription_id="sub", request_id="one", text="Check")
        assert requirement(runtime, send) is None
        for foreign in [{**runtime, "agentId": "other"}, {**runtime, "sessionId": "other"}]:
            assert requirement(foreign, send) == ("always", "destructive")
        assert requirement(runtime, call("conversation_send", subscription_id="unapproved", request_id="one", text="Check")) == ("always", "destructive")
        assert requirement(runtime, call("conversation_control", subscription_id="sub", command="pause")) is None
        engine.control("sub", "pause")
        assert requirement(runtime, send) == ("always", "destructive")
        assert requirement(runtime, call("conversation_control", subscription_id="sub", command="resume")) == ("always", "destructive")
        assert "conversation_reports_read" not in actions.contracts()
        with pytest.raises(ValueError, match="未知"):
            actions.execute("conversation_reports_read", {"event_ids": ["conversation-" + "a" * 64]}, runtime, governed=True)
    finally:
        engine.close()


def test_subscription_approval_preview_preserves_complete_fixed_target():
    request = call("conversation_subscribe", subscription_id="sub", target=TARGET, goal="Review owned result")
    summary = _assistant_management_summary(request)
    assert summary["assistantConversationPreviewVersion"] == 1
    assert summary["assistantTargets"] == json.loads(request["arguments_json"])
    invalid = call("conversation_subscribe", subscription_id="sub", target={**TARGET, "foreign": "value"}, goal="Check")
    assert _assistant_management_summary(invalid)["assistantArgumentsInvalid"]


def test_subscription_approval_preserves_every_acceptance_condition():
    criteria = [{"id": f"check-{i}", "description": f"{i}" + "验" * 399} for i in range(8)]
    parameters = {"subscription_id": "review", "target": TARGET, "goal": "核对交付",
                  "acceptance_criteria": criteria}
    request = {"action": "conversation_subscribe", "arguments_json": json.dumps(parameters, ensure_ascii=False)}
    assert _assistant_management_summary(request)["assistantTargets"] == parameters

    criteria[-1]["id"] = criteria[0]["id"]
    request["arguments_json"] = json.dumps(parameters, ensure_ascii=False)
    assert _assistant_management_summary(request)["assistantArgumentsInvalid"]
