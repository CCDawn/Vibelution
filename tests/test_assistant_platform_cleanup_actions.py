"""Platform cleanup actions: contracts, routing, approvals, summaries and guidance."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from core.assistant_runtime import action_tiers, actions, local_actions
from core.infrastructure import native_runtime
from core.web.services import personal_assistant_service as personal
from core.web.services.local_assistant import management_approval
from core.web.services.local_assistant import management_permissions
from core.web.services.local_assistant import platform_cleanup_actions as cleanup
from core.web.services.local_assistant.management_approval import _risk, approval_requirement
from core.web.services.session import tool_approvals

PLAN_ID = "pcp_" + "a" * 32
FINGERPRINT = "b" * 64
PLAN_ARGUMENTS = {"plan_id": PLAN_ID, "fingerprint": FINGERPRINT}


@pytest.fixture(autouse=True)
def isolated_approval_state(monkeypatch):
    tool_approvals.reset_tool_approval_state(clear_durable=False)
    monkeypatch.setattr(tool_approvals, "_record_approval_event", lambda *args, **kwargs: None)
    yield
    tool_approvals.reset_tool_approval_state(clear_durable=False)


def _set_preset(monkeypatch, preset: str) -> None:
    monkeypatch.setattr(management_permissions, "read", lambda *_args, **_kwargs: {"preset": preset})


def test_contracts_and_local_allowlist_expose_cleanup_actions():
    contracts = local_actions.contracts()
    for name in cleanup.ACTION_NAMES:
        assert name in contracts
        assert contracts[name]["action"] == name
        assert contracts[name]["parameters"]["additionalProperties"] is False
        assert type(contracts[name]["governed"]) is bool
    assert contracts["platform_cleanup_overview"]["governed"] is False
    assert contracts["platform_cleanup_plan"]["governed"] is False
    assert contracts["platform_cleanup_execute"]["governed"] is True
    assert contracts["platform_cleanup_overview"]["parameters"].get("properties", {}) == {}
    assert contracts["platform_cleanup_plan"]["parameters"]["required"] == ["rules"]
    assert contracts["platform_cleanup_execute"]["parameters"]["required"] == ["plan_id", "fingerprint"]
    assert "没有后台定时巡检" in contracts["platform_cleanup_overview"]["description"]
    assert "没有后台定时巡检" in contracts["platform_cleanup_plan"]["description"]
    assert "没有后台定时巡检" in contracts["platform_cleanup_execute"]["description"]

    assert "platform_cleanup_execute" in action_tiers.OPERATOR_TIER_ACTIONS
    assert "platform_cleanup_overview" not in action_tiers.OPERATOR_TIER_ACTIONS
    assert "platform_cleanup_plan" not in action_tiers.OPERATOR_TIER_ACTIONS


def test_index_and_describe_visibility_follow_operator_tier(monkeypatch):
    monkeypatch.setattr(actions, "_binding", (object(), object(), None))
    monkeypatch.setattr(
        action_tiers, "read_operator_config_snapshot",
        lambda: {"assistant": {"operator_tier_enabled": True}},
    )
    page = actions.execute_action("index", {"query": "platform_cleanup"})
    assert {"platform_cleanup_overview", "platform_cleanup_plan", "platform_cleanup_execute"} <= {
        row["action"] for row in page["actions"]
    }
    detail = actions.execute_action("describe", {"action": "platform_cleanup_execute"})
    assert detail["action"] == "platform_cleanup_execute"
    assert detail["governed"] is True
    assert detail["parameters"]["required"] == ["plan_id", "fingerprint"]

    monkeypatch.setattr(
        action_tiers, "read_operator_config_snapshot",
        lambda: {"assistant": {"operator_tier_enabled": False}},
    )
    closed = actions.execute_action("index", {"query": "platform_cleanup"})
    closed_names = {row["action"] for row in closed["actions"]}
    assert {"platform_cleanup_overview", "platform_cleanup_plan"} <= closed_names
    assert "platform_cleanup_execute" not in closed_names
    rejected = actions.execute_action("describe", {"action": "platform_cleanup_execute"})
    assert rejected["ok"] is False and rejected["code"] == "operator_tier_disabled"


def test_local_allowlist_dispatch_reaches_cleanup_module(monkeypatch):
    calls = []

    def stub_execute(name, parameters, runtime, *, governed=False):
        calls.append((name, parameters, runtime, governed))
        return {"ok": True, "action": name}

    monkeypatch.setattr(cleanup, "execute", stub_execute)
    runtime = {"agentId": "assistant"}
    for name, governed in (
        ("platform_cleanup_overview", False),
        ("platform_cleanup_plan", False),
        ("platform_cleanup_execute", True),
    ):
        result = local_actions.execute(name, {}, runtime, governed=governed)
        assert result == {"ok": True, "action": name}
        assert calls[-1] == (name, {}, runtime, governed)
    # Governed execute still requires the native approval flag at the local gate.
    blocked = local_actions.execute("platform_cleanup_execute", {}, runtime, governed=False)
    assert blocked["status"] == "approval_required"
    assert blocked["error"] == "native_approval_required"
    assert len(calls) == 3


def test_management_risk_classification():
    assert _risk("platform_cleanup_overview", {}) == "read"
    assert _risk("platform_cleanup_plan", {"rules": [{"category": "frontend_builds"}]}) == "read"
    assert _risk("platform_cleanup_execute", dict(PLAN_ARGUMENTS)) == "destructive"


@pytest.mark.parametrize("preset", ["request_approval", "auto_review", "full_access"])
def test_read_cleanup_actions_never_require_approval(monkeypatch, preset):
    _set_preset(monkeypatch, preset)
    runtime = {"agentId": "assistant"}
    assert approval_requirement(
        runtime, {"action": "platform_cleanup_overview", "arguments_json": "{}"}
    ) is None
    plan_args = {"rules": [{"category": "frontend_builds", "older_than_days": 7}]}
    assert approval_requirement(
        runtime,
        {"action": "platform_cleanup_plan", "arguments_json": json.dumps(plan_args)},
    ) is None


@pytest.mark.parametrize(
    ("preset", "expected"),
    [
        ("request_approval", ("always", "destructive")),
        ("auto_review", ("always", "destructive")),
        ("full_access", None),
    ],
)
def test_execute_approval_requirement_by_preset(monkeypatch, preset, expected):
    _set_preset(monkeypatch, preset)
    result = approval_requirement(
        {"agentId": "assistant"},
        {"action": "platform_cleanup_execute", "arguments_json": json.dumps(PLAN_ARGUMENTS)},
    )
    assert result == expected


@pytest.mark.parametrize("preset", ["request_approval", "auto_review", "full_access"])
@pytest.mark.parametrize(
    "tool_args",
    [
        {"action": "platform_cleanup_execute", "arguments_json": json.dumps({**PLAN_ARGUMENTS, "extra": 1})},
        {"action": "platform_cleanup_execute", "arguments_json": json.dumps({"plan_id": "", "fingerprint": FINGERPRINT})},
        {"action": "platform_cleanup_execute", "arguments_json": json.dumps({"plan_id": PLAN_ID, "fingerprint": "bad"})},
        {"action": "platform_cleanup_execute", "arguments_json": json.dumps(PLAN_ARGUMENTS), "extra": True},
        {"action": "platform_cleanup_execute", "arguments_json": "{bad"},
        {"action": "platform_cleanup_plan", "arguments_json": json.dumps({"rules": []})},
        {"action": "platform_cleanup_plan", "arguments_json": json.dumps({"rules": "bad"})},
        {"action": "platform_cleanup_plan", "arguments_json": json.dumps({"rules": [{"category": "nope"}]})},
        {"action": "platform_cleanup_plan", "arguments_json": json.dumps({"rules": [{"category": "quarantine_expired", "keep_newest": 2}]})},
        {"action": "platform_cleanup_overview", "arguments_json": json.dumps({"extra": True})},
    ],
)
def test_invalid_cleanup_arguments_always_require_destructive(monkeypatch, preset, tool_args):
    _set_preset(monkeypatch, preset)
    assert approval_requirement({"agentId": "assistant"}, tool_args) == ("always", "destructive")


def test_cleanup_execute_approval_summary_projects_plan_identity(monkeypatch):
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    summary = tool_approvals._assistant_management_summary(
        {"action": "platform_cleanup_execute", "arguments_json": json.dumps(PLAN_ARGUMENTS)}
    )
    assert summary["assistantAction"] == "platform_cleanup_execute"
    assert summary["assistantTargets"] == {"planId": PLAN_ID, "fingerprint": FINGERPRINT}
    assert isinstance(summary["assistantOperationDescription"], str)
    assert "清理" in summary["assistantOperationDescription"]
    assert "assistantArgumentsInvalid" not in summary

    for raw in ("{bad", "[]", "null", "123"):
        invalid = tool_approvals._assistant_management_summary(
            {"action": "platform_cleanup_execute", "arguments_json": raw}
        )
        assert invalid.get("assistantArgumentsInvalid") is True
    for parameters in (
        {"plan_id": PLAN_ID, "fingerprint": FINGERPRINT, "extra": True},
        {"plan_id": "bad", "fingerprint": FINGERPRINT},
        {"plan_id": PLAN_ID, "fingerprint": "f" * 63},
        {"plan_id": PLAN_ID},
        {"fingerprint": FINGERPRINT},
    ):
        invalid = tool_approvals._assistant_management_summary(
            {"action": "platform_cleanup_execute", "arguments_json": json.dumps(parameters)}
        )
        assert invalid.get("assistantArgumentsInvalid") is True

    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: False)
    non_launcher = tool_approvals._assistant_management_summary(
        {"action": "platform_cleanup_execute", "arguments_json": json.dumps(PLAN_ARGUMENTS)}
    )
    assert non_launcher.get("assistantArgumentsInvalid") is True


def test_readonly_cleanup_approval_summaries_identify_action_and_reject_invalid(monkeypatch):
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    overview = tool_approvals._assistant_management_summary(
        {"action": "platform_cleanup_overview", "arguments_json": "{}"}
    )
    assert overview["assistantAction"] == "platform_cleanup_overview"
    assert "只读" in overview["assistantOperationDescription"]
    assert "assistantArgumentsInvalid" not in overview
    valid_plan = {"rules": [{"category": "frontend_builds", "older_than_days": 1}]}
    plan = tool_approvals._assistant_management_summary(
        {"action": "platform_cleanup_plan", "arguments_json": json.dumps(valid_plan)}
    )
    assert plan["assistantAction"] == "platform_cleanup_plan"
    assert "只读" in plan["assistantOperationDescription"]
    assert "assistantArgumentsInvalid" not in plan
    invalid = tool_approvals._assistant_management_summary(
        {"action": "platform_cleanup_plan",
         "arguments_json": json.dumps({"rules": [{"category": "frontend_builds", "older_than_days": 0}]})}
    )
    assert invalid["assistantAction"] == "platform_cleanup_plan"
    assert invalid["assistantArgumentsInvalid"] is True
    extra = tool_approvals._assistant_management_summary(
        {"action": "platform_cleanup_overview", "arguments_json": "{}", "extra": True}
    )
    assert extra == {"assistantAction": "platform_cleanup_overview", "assistantArgumentsInvalid": True}
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: False)
    non_launcher = tool_approvals._assistant_management_summary(
        {"action": "platform_cleanup_plan", "arguments_json": json.dumps(valid_plan)}
    )
    assert non_launcher == {"assistantAction": "platform_cleanup_plan", "assistantArgumentsInvalid": True}


def test_invalid_cleanup_approval_cannot_be_accepted_through_resolution(monkeypatch):
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    outcomes = []
    kwargs = dict(
        session_id="cleanup-session",
        turn_id="turn-a",
        agent_id="assistant-a",
        call_id="call-invalid-plan",
        tool_name="personal_assistant_manage_tool",
        tool_args={"action": "platform_cleanup_plan",
                   "arguments_json": json.dumps({"rules": [{"category": "frontend_builds", "older_than_days": 0}]})},
        approval="always",
        risk="destructive",
        decision_fingerprint="policy-a",
        config_revision=1,
        config_hash="config-a",
        permission_preset="request_approval",
        timeout_seconds=5,
    )

    def run():
        outcomes.append(tool_approvals.authorize_or_wait(**kwargs))

    worker = threading.Thread(target=run)
    worker.start()
    try:
        deadline = time.monotonic() + 3
        request = None
        while time.monotonic() < deadline:
            pending = tool_approvals.list_tool_approval_requests("cleanup-session", status="pending")
            if pending:
                request = pending[0]
                break
            time.sleep(0.01)
        assert request is not None
        assert request["argumentSummary"]["assistantAction"] == "platform_cleanup_plan"
        assert request["argumentSummary"]["assistantArgumentsInvalid"] is True
        with pytest.raises(tool_approvals.ToolApprovalConflictError, match="cannot be verified"):
            tool_approvals.resolve_tool_approval_request(
                "cleanup-session", request["requestId"], decision="accept"
            )
        assert tool_approvals.get_tool_approval_request("cleanup-session", request["requestId"])["status"] == "pending"
        tool_approvals.resolve_tool_approval_request(
            "cleanup-session", request["requestId"], decision="decline"
        )
        worker.join(timeout=3)
        assert not worker.is_alive()
        assert outcomes and outcomes[0].allowed is False
    finally:
        for pending in tool_approvals.list_tool_approval_requests("cleanup-session", status="pending"):
            tool_approvals.resolve_tool_approval_request(
                "cleanup-session", pending["requestId"], decision="cancel"
            )
        worker.join(timeout=3)


def test_cleanup_execute_action_routes_engine_and_requires_governance(monkeypatch, tmp_path):
    root = tmp_path / "root"
    monkeypatch.setattr(cleanup, "_resolve_project_root", lambda runtime: (root, None))
    from core.assistant_runtime import platform_cleanup as engine

    calls = []

    def fake_overview(project_root):
        calls.append(("overview", project_root))
        return {"ok": True, "status": "observed", "categories": []}

    def fake_plan(project_root, rules, *, max_bytes=None):
        calls.append(("plan", project_root, rules, max_bytes))
        return {"ok": True, "status": "planned", "planId": PLAN_ID, "fingerprint": FINGERPRINT}

    def fake_execute(project_root, plan_id, fingerprint, *, project_ops=None):
        calls.append(("execute", project_root, plan_id, fingerprint))
        return {
            "ok": True,
            "status": "partial",
            "deletedCount": 1,
            "skippedCount": 1,
            "message": "done",
        }

    monkeypatch.setattr(engine, "overview", fake_overview)
    monkeypatch.setattr(engine, "plan_cleanup", fake_plan)
    monkeypatch.setattr(engine, "execute_cleanup", fake_execute)

    overview = cleanup.execute("platform_cleanup_overview", {}, {"agentId": "a"})
    assert overview["ok"] is True
    assert overview["action"] == "platform_cleanup_overview"
    assert overview["status"] == "observed"
    assert calls[-1] == ("overview", root)

    plan = cleanup.execute(
        "platform_cleanup_plan",
        {"rules": [{"category": "frontend_builds", "older_than_days": 10}], "max_bytes": 2048},
        {"agentId": "a"},
    )
    assert plan["ok"] is True and plan["action"] == "platform_cleanup_plan"
    assert calls[-1] == (
        "plan",
        root,
        [{"category": "frontend_builds", "older_than_days": 10, "keep_newest": None, "item_ids": None}],
        2048,
    )

    for governed in (False, 1, "true", None):
        blocked = cleanup.execute(
            "platform_cleanup_execute", dict(PLAN_ARGUMENTS), {"agentId": "a"}, governed=governed,
        )
        assert blocked["ok"] is False
        assert blocked["status"] == "approval_required"
        assert blocked["error"] == "native_approval_required"
        assert blocked["tool"] == "personal_assistant_manage_tool"
        assert blocked["action"] == "platform_cleanup_execute"
        assert blocked["nextAction"] == "platform_cleanup_execute"
    assert all(call[0] != "execute" for call in calls)

    executed = cleanup.execute(
        "platform_cleanup_execute", dict(PLAN_ARGUMENTS), {"agentId": "a"}, governed=True,
    )
    assert executed["ok"] is True
    assert executed["status"] == "partial"
    assert executed["deletedCount"] == 1
    assert executed["action"] == "platform_cleanup_execute"
    assert calls[-1] == ("execute", root, PLAN_ID, FINGERPRINT)


@pytest.mark.parametrize(
    "resolved",
    [
        (None, {
            "ok": False,
            "status": "unavailable",
            "error": "project_root_ambiguous",
            "message": "ambiguous",
        }),
        (None, None),
    ],
)
def test_cleanup_action_root_failure_returns_unavailable(monkeypatch, resolved):
    monkeypatch.setattr(cleanup, "_resolve_project_root", lambda runtime: resolved)
    from core.assistant_runtime import platform_cleanup as engine

    monkeypatch.setattr(engine, "overview", lambda *_args, **_kwargs: pytest.fail("engine called"))
    result = cleanup.execute("platform_cleanup_overview", {}, {})
    assert result["ok"] is False
    assert result["status"] == "unavailable"
    assert result["action"] == "platform_cleanup_overview"
    expected_error = resolved[1]["error"] if resolved[1] else "project_root_unavailable"
    assert result["error"] == expected_error


@pytest.mark.parametrize(
    ("action", "parameters"),
    [
        ("platform_cleanup_overview", {"extra": True}),
        ("platform_cleanup_plan", {"rules": []}),
        ("platform_cleanup_plan", {"rules": [{"category": "unknown"}]}),
        ("platform_cleanup_plan", {"rules": [{"category": "frontend_builds"}, {"category": "frontend_builds"}]}),
        ("platform_cleanup_plan", {"rules": [{"category": "frontend_builds", "extra": 1}]}),
        ("platform_cleanup_plan", {"rules": [{"category": "frontend_builds"}], "max_bytes": 0}),
        ("platform_cleanup_plan", {"rules": [{"category": "frontend_builds"}], "max_bytes": "10"}),
        ("platform_cleanup_plan", {"rules": [{"category": "frontend_builds", "older_than_days": 0}]}),
        ("platform_cleanup_plan", {"rules": [{"category": "frontend_builds", "older_than_days": 3651}]}),
        ("platform_cleanup_plan", {"rules": [{"category": "frontend_builds", "keep_newest": -1}]}),
        ("platform_cleanup_plan", {"rules": [{"category": "quarantine_expired", "keep_newest": 2}]}),
        ("platform_cleanup_plan", {"rules": [{"category": "quarantine_expired", "older_than_days": 1}]}),
        ("platform_cleanup_execute", {"plan_id": "bad", "fingerprint": FINGERPRINT}),
        ("platform_cleanup_execute", {"plan_id": PLAN_ID, "fingerprint": "bad"}),
        ("platform_cleanup_execute", {**PLAN_ARGUMENTS, "extra": 1}),
    ],
)
def test_invalid_cleanup_inputs_are_blocked_before_engine(monkeypatch, action, parameters):
    monkeypatch.setattr(
        cleanup, "_resolve_project_root", lambda runtime: pytest.fail("root resolution attempted")
    )
    from core.assistant_runtime import platform_cleanup as engine

    monkeypatch.setattr(engine, "overview", lambda *_args, **_kwargs: pytest.fail("engine called"))
    monkeypatch.setattr(engine, "plan_cleanup", lambda *_args, **_kwargs: pytest.fail("engine called"))
    monkeypatch.setattr(engine, "execute_cleanup", lambda *_args, **_kwargs: pytest.fail("engine called"))
    result = cleanup.execute(action, parameters, {}, governed=True)
    assert result["ok"] is False
    assert result["status"] == "blocked"
    assert result["error"] == "invalid_input"


def test_unknown_action_and_non_dict_parameters_are_rejected(monkeypatch):
    assert cleanup.execute("platform_cleanup_unknown", {}, {}) == {
        "ok": False, "status": "blocked", "error": "unknown_action",
    }
    result = cleanup.execute("platform_cleanup_overview", [], {})
    assert result["ok"] is False and result["status"] == "blocked"
    assert result["error"] == "invalid_input"


def test_engine_exception_is_reported_without_leaking_detail(monkeypatch, tmp_path):
    monkeypatch.setattr(cleanup, "_resolve_project_root", lambda runtime: (tmp_path, None))
    from core.assistant_runtime import platform_cleanup as engine

    def boom(*_args, **_kwargs):
        raise RuntimeError("secret /tmp/private-token")

    monkeypatch.setattr(engine, "overview", boom)
    monkeypatch.setattr(engine, "plan_cleanup", boom)
    monkeypatch.setattr(engine, "execute_cleanup", boom)
    for action, parameters, governed in (
        ("platform_cleanup_overview", {}, False),
        ("platform_cleanup_plan", {"rules": [{"category": "frontend_builds"}]}, False),
        ("platform_cleanup_execute", dict(PLAN_ARGUMENTS), True),
    ):
        result = cleanup.execute(action, parameters, {}, governed=governed)
        assert result["ok"] is False
        assert result["status"] == "failed"
        assert result["error"] == "cleanup_engine_failed"
        assert result["action"] == action
        assert "secret" not in json.dumps(result)
        assert "/tmp/private-token" not in json.dumps(result)


def test_full_access_execute_auto_approves_without_pending_request(monkeypatch):
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    outcome = tool_approvals.authorize_or_wait(
        session_id="cleanup-session",
        turn_id="turn-a",
        agent_id="assistant-a",
        call_id="call-a",
        tool_name="personal_assistant_manage_tool",
        tool_args={"action": "platform_cleanup_execute", "arguments_json": json.dumps(PLAN_ARGUMENTS)},
        approval="always",
        risk="destructive",
        decision_fingerprint="policy-a",
        config_revision=1,
        config_hash="config-a",
        permission_preset="full_access",
    )
    assert outcome.allowed is True
    assert outcome.code == "full_access_auto_approved"
    assert tool_approvals.list_tool_approval_requests("cleanup-session", status="pending") == []


def test_request_approval_card_contains_cleanup_summary_and_resolves(monkeypatch):
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    outcomes = []
    kwargs = dict(
        session_id="cleanup-session",
        turn_id="turn-a",
        agent_id="assistant-a",
        call_id="call-a",
        tool_name="personal_assistant_manage_tool",
        tool_args={"action": "platform_cleanup_execute", "arguments_json": json.dumps(PLAN_ARGUMENTS)},
        approval="always",
        risk="destructive",
        decision_fingerprint="policy-a",
        config_revision=1,
        config_hash="config-a",
        permission_preset="request_approval",
        timeout_seconds=5,
    )

    def run():
        outcomes.append(tool_approvals.authorize_or_wait(**kwargs))

    worker = threading.Thread(target=run)
    worker.start()
    try:
        deadline = time.monotonic() + 3
        request = None
        while time.monotonic() < deadline:
            pending = tool_approvals.list_tool_approval_requests("cleanup-session", status="pending")
            if pending:
                request = pending[0]
                break
            time.sleep(0.01)
        assert request is not None
        summary = request["argumentSummary"]
        assert summary["assistantAction"] == "platform_cleanup_execute"
        assert summary["assistantTargets"] == {"planId": PLAN_ID, "fingerprint": FINGERPRINT}
        assert "assistantOperationDescription" in summary
        assert "assistantArgumentsInvalid" not in summary
        tool_approvals.resolve_tool_approval_request(
            "cleanup-session", request["requestId"], decision="accept"
        )
        worker.join(timeout=3)
        assert not worker.is_alive()
        assert outcomes and outcomes[0].allowed is True and outcomes[0].code == "approved"
        assert tool_approvals.list_tool_approval_requests("cleanup-session", status="pending") == []
    finally:
        for pending in tool_approvals.list_tool_approval_requests("cleanup-session", status="pending"):
            tool_approvals.resolve_tool_approval_request(
                "cleanup-session", pending["requestId"], decision="cancel"
            )
        worker.join(timeout=3)


def test_personal_assistant_cleanup_guidance_is_wired():
    guidance = personal.PLATFORM_CLEANUP_GUIDANCE
    for marker in (
        "platform_cleanup_overview",
        "platform_cleanup_plan",
        "platform_cleanup_execute",
        "没有后台定时巡检",
        "隔离区",
        "活跃/有绑定/有子会话的会话",
        "受保护或active Agent",
        "正在写入的日志",
        "测试类标题只作分析提示",
    ):
        assert marker in guidance
    assert guidance in personal.PLATFORM_OPERATION_GUIDANCE
    assert guidance in personal.TASK["responsibilities"]
    # Existing guidance text remains intact when the cleanup guidance is appended.
    assert "仍有效的授权连续办完" in "".join(personal.PLATFORM_OPERATION_GUIDANCE)
    assert "配置与设置写入按实时目录判断" in "".join(personal.PLATFORM_OPERATION_GUIDANCE)
    assert "personal_assistant_manage_tool" in personal.TASK["responsibilities"]
