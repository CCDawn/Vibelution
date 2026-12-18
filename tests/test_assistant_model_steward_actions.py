"""Contract, approval and safe-report tests for model steward assistant actions."""

from __future__ import annotations

import json
import threading

import pytest

from core.assistant_runtime import local_actions as local
from core.assistant_runtime import model_steward_loop as steward


@pytest.fixture(autouse=True)
def _isolated_steward_state(tmp_path, monkeypatch):
    config_path = tmp_path / "operator" / "config.toml"
    config_path.parent.mkdir()
    config_path.write_text("", encoding="utf-8")
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("VIBELUTION_CONFIG_HOME", str(config_path.parent))
    monkeypatch.setattr(steward, "_record_round_event", lambda *args, **kwargs: None)
    yield config_path


def _ok_service_report(**kwargs):
    return {
        "ok": True,
        "startedAt": "2026-12-17T01:00:00+00:00",
        "finishedAt": "2026-12-17T01:00:05+00:00",
        "budget": {"roundBudget": 20, "callsUsed": 1, "remaining": 19},
        "providers": [{
            "providerId": "relay_a",
            "status": "verified",
            "reason": "ok",
            "baseUrl": "https://relay.example/v1?api_key=SECRET",
            "apiKey": "SECRET",
        }],
        "changes": [{
            "providerId": "relay_a",
            "modelId": "relay_a/good",
            "reason": "capability_verified",
            "applied": True,
            "before": {"status": "unknown"},
            "after": {"status": "verified"},
        }],
        "proposals": [{
            "kind": "disable_provider",
            "providerId": "relay_a",
            "reason": "quota_exhausted",
            "risk": "high",
        }],
        "bindingChecks": {"checked": 2, "failed": 0},
        "deferred": [{"providerId": "relay_b", "reason": "backoff"}],
        "warnings": ["upstream failed at https://relay.example/v1 Authorization: Bearer SECRET"],
        "unresolved": [{"providerId": "relay_b", "reason": "deferred"}],
    }


def _ok_binding_report(**kwargs):
    return {
        "ok": True,
        "checkedAt": "2026-12-17T01:00:06+00:00",
        "applied": True,
        "mode": "apply",
        "scannedAgents": 3,
        "healthyUnchanged": 2,
        "changed": [{
            "agentId": "agent-a",
            "slot": "dialogue",
            "status": "changed",
            "applied": True,
            "before": {"modelRef": "relay_bad/model", "verificationStatus": "failed"},
            "after": {"modelRef": "relay_a/good", "verificationStatus": "verified"},
            "reasons": ["verification_failed"],
            "selection": {"eligibleCandidateCount": 1},
            "rollback": {
                "originalModelRef": "relay_bad/model",
                "originalBindings": {"dialogue": {"modelId": "relay_bad/model"}},
                "bindingRestoreMethod": "promote_agent_model",
                "previousOperatorConfigHash": "a" * 64,
                "operatorConfigHashAfter": "b" * 64,
            },
        }],
        "unresolved": [{
            "agentId": "agent-b",
            "slot": "dialogue",
            "status": "unresolved_no_candidate",
            "reasons": ["model_not_found"],
            "currentModelRef": "bad/model",
            "error": "secret https://relay.example/v1",
            "applied": False,
        }],
        "unverifiedPreserved": [{"agentId": "agent-c", "modelRef": "relay_a/unverified"}],
        "skipped": [],
        "error": None,
    }


def test_contracts_expose_strict_status_and_governed_check_actions():
    contracts = local.contracts()
    status = contracts["model_steward_status"]
    check = contracts["model_steward_check"]

    assert status["governed"] is False and check["governed"] is True
    assert status["parameters"]["additionalProperties"] is False
    assert status["parameters"].get("properties", {}) == {}
    assert check["parameters"]["additionalProperties"] is False
    assert set(check["parameters"]["properties"]) == {"provider_ids", "repair_bindings"}
    assert "20" in check["description"]
    assert "最小调用" in check["description"]
    assert "不自动停用" in check["description"] or "不会自动停用" in check["description"]
    assert "scoped_provider_recheck" in check["description"]
    assert "全局" in check["description"]
    assert "主动判断" in check["description"]
    assert "不会后台定时巡检" in check["description"]
    assert "不会后台定时巡检" in status["description"]
    assert "按需" in status["description"]

    from core.assistant_runtime import actions, action_tiers

    bound = {"assistant": {"operator_tier_enabled": True}}
    monkeypatch_targets = action_tiers.OPERATOR_TIER_ACTIONS
    assert "model_steward_status" not in monkeypatch_targets
    assert "model_steward_check" not in monkeypatch_targets
    assert action_tiers.operator_tier_enabled(bound) is True


def test_status_rejects_non_empty_parameters_and_check_rejects_invalid_dtos():
    with pytest.raises(ValueError):
        local.execute("model_steward_status", {"provider_ids": ["a"]}, {})
    with pytest.raises(ValueError):
        local.execute("model_steward_status", {"governed": True}, {})
    with pytest.raises(ValueError):
        local.execute("model_steward_check", {"provider_ids": ["UPPER"], "repair_bindings": True},
                      {}, governed=True)
    with pytest.raises(ValueError):
        local.execute("model_steward_check", {"provider_ids": ["a"] * 17}, {}, governed=True)
    with pytest.raises(ValueError):
        local.execute("model_steward_check", {"repair_bindings": "true"}, {}, governed=True)
    with pytest.raises(ValueError):
        local.execute("model_steward_check", {"unknown": 1}, {}, governed=True)


@pytest.mark.parametrize("governed", [False, None, 1, "true"])
def test_unapproved_check_never_executes_service_or_binding_repair(monkeypatch, governed):
    called = []
    monkeypatch.setattr(steward, "run_model_steward_check", lambda **kwargs: called.append(kwargs) or {})
    result = local.execute("model_steward_check", {}, {}, governed=governed)
    assert result["ok"] is False
    assert result["status"] == "approval_required"
    assert result["action"] == "model_steward_check"
    assert result["tool"] == "personal_assistant_manage_tool"
    assert called == []
    assert not steward.resolve_model_steward_state_path().exists()


def test_approved_check_runs_service_then_binding_repair_and_returns_safe_report(monkeypatch):
    calls = []

    def run_round(**kwargs):
        calls.append(("service", kwargs))
        return _ok_service_report()

    def repair(**kwargs):
        calls.append(("binding", kwargs))
        return _ok_binding_report()

    monkeypatch.setattr(steward, "_run_config_steward_round", run_round)
    monkeypatch.setattr(steward, "_repair_agent_bindings", repair)

    result = local.execute(
        "model_steward_check",
        {"provider_ids": [], "repair_bindings": True},
        {"agentId": "assistant"},
        governed=True,
    )

    assert [name for name, _ in calls] == ["service", "binding"]
    service_kwargs = calls[0][1]
    assert service_kwargs["force_provider_ids"] is None
    assert service_kwargs["round_budget"] == 20

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["action"] == "model_steward_check"
    assert result["checkedAt"]
    assert result["nextCheckAt"]
    assert result["budget"]["roundBudget"] == 20
    assert result["summary"]["appliedChangeCount"] == 1
    assert result["summary"]["appliedBindingChangeCount"] == 1
    assert result["changes"][0]["before"] == {"status": "unknown"}
    assert result["changes"][0]["after"] == {"status": "verified"}
    assert result["changes"][0]["reason"] == "capability_verified"
    assert result["bindingChanges"][0]["reasons"] == ["verification_failed"]
    assert result["rollback"][0]["originalModelRef"] == "relay_bad/model"
    assert result["rollback"][0]["originalBindings"] == {"dialogue": {"modelId": "relay_bad/model"}}
    assert result["proposals"] == [{
        "kind": "disable_provider",
        "providerId": "relay_a",
        "reason": "quota_exhausted",
        "risk": "high",
        "requiresConfirmation": True,
        "applied": False,
    }]
    assert result["requiresConfirmation"] is True
    assert result["unresolved"]

    decoded = json.dumps(result, ensure_ascii=False)
    assert "SECRET" not in decoded
    assert "https://" not in decoded.lower()
    assert "Authorization" not in decoded
    assert "apiKey" not in decoded and "api_key" not in decoded
    assert "baseUrl" not in decoded

    saved_text = steward.resolve_model_steward_state_path().read_text(encoding="utf-8")
    assert "SECRET" not in saved_text and "https://" not in saved_text.lower()
    saved = json.loads(saved_text)
    assert saved["stateStatus"] == "ready"
    assert saved["proposals"][0]["applied"] is False


def test_provider_scoped_check_skips_global_binding_repair(monkeypatch):
    calls = []

    def run_round(**kwargs):
        calls.append(("service", kwargs))
        return _ok_service_report()

    def repair(**kwargs):
        calls.append(("binding", kwargs))
        return _ok_binding_report()

    monkeypatch.setattr(steward, "_run_config_steward_round", run_round)
    monkeypatch.setattr(steward, "_repair_agent_bindings", repair)

    result = local.execute(
        "model_steward_check",
        {"provider_ids": ["relay_a"], "repair_bindings": True},
        {"agentId": "assistant"},
        governed=True,
    )

    assert [name for name, _ in calls] == ["service"]
    assert calls[0][1]["force_provider_ids"] == ["relay_a"]
    assert result["ok"] is True and result["status"] == "completed"
    assert result["repairBindingsRequested"] is True
    assert result["bindingRepair"]["skipped"] is True
    assert result["bindingRepair"]["reason"] == "scoped_provider_recheck"
    assert result["bindingRepair"]["skippedReason"] == "scoped_provider_recheck"
    assert result["summary"]["bindingRepairSkipped"] is True
    assert result["summary"]["bindingRepairSkippedReason"] == "scoped_provider_recheck"
    assert any("scoped_provider_recheck" in str(note) for note in result["summary"].get("notes") or [])
    assert result["summary"]["appliedBindingChangeCount"] == 0
    assert result["bindingChanges"] == []
    saved = json.loads(steward.resolve_model_steward_state_path().read_text(encoding="utf-8"))
    assert saved["bindingRepair"]["skipped"] is True
    assert saved["bindingRepair"]["reason"] == "scoped_provider_recheck"


def test_check_action_passes_cancel_checker_to_steward_runner(monkeypatch):
    captured = {}

    def fake_run(**kwargs):
        captured.update(kwargs)
        return {
            "ok": True,
            "status": "completed",
            "checkedAt": "2026-12-17T01:00:00+00:00",
            "nextCheckAt": "2026-12-17T07:00:00+00:00",
            "summary": {},
            "changes": [],
            "bindingChanges": [],
            "proposals": [],
            "unresolved": [],
            "rollback": [],
            "budget": {"roundBudget": 20},
        }

    monkeypatch.setattr(steward, "run_model_steward_check", fake_run)
    checker = threading.Event()
    result = local.execute(
        "model_steward_check",
        {},
        {"agentId": "assistant"},
        governed=True,
        cancel_checker=checker,
    )
    assert captured.get("cancel_checker") is checker
    assert result["ok"] is True and result["status"] == "completed"


def test_repair_bindings_false_skips_binding_repair(monkeypatch):
    calls = []

    def run_round(**kwargs):
        calls.append(("service", kwargs))
        return _ok_service_report()

    def repair(**kwargs):
        calls.append(("binding", kwargs))
        return _ok_binding_report()

    monkeypatch.setattr(steward, "_run_config_steward_round", run_round)
    monkeypatch.setattr(steward, "_repair_agent_bindings", repair)

    result = local.execute(
        "model_steward_check",
        {"repair_bindings": False},
        {"agentId": "assistant"},
        governed=True,
    )

    assert [name for name, _ in calls] == ["service"]
    assert calls[0][1]["force_provider_ids"] is None
    assert result["ok"] is True and result["status"] == "completed"
    assert result["bindingRepair"]["skipped"] is True
    assert result["bindingRepair"]["skippedReason"] == "repair_bindings_disabled"
    assert result["repairBindingsRequested"] is False


def test_failed_components_are_isolated_and_never_reported_as_success(monkeypatch):
    calls = []

    def failing_round(**kwargs):
        calls.append("service")
        raise RuntimeError("Bearer SECRET at https://relay.example/v1 C:\\Users\\Secret\\config.toml")

    def ok_repair(**kwargs):
        calls.append("binding")
        return _ok_binding_report()

    monkeypatch.setattr(steward, "_run_config_steward_round", failing_round)
    monkeypatch.setattr(steward, "_repair_agent_bindings", ok_repair)

    partial = local.execute("model_steward_check", {}, {}, governed=True)
    assert calls == ["service", "binding"]
    assert partial["ok"] is False
    assert partial["status"] == "partial"
    assert partial["serviceRound"]["ok"] is False
    assert partial["serviceRound"]["error"] == "service_round_failed"
    assert partial["bindingRepair"]["ok"] is True
    text = json.dumps(partial, ensure_ascii=False)
    assert "SECRET" not in text and "https://" not in text.lower() and "Users" not in text
    assert json.loads(steward.resolve_model_steward_state_path().read_text(encoding="utf-8"))["stateStatus"] == "unavailable"

    def failing_repair(**kwargs):
        raise ValueError("SECRET http://internal.example/path")

    monkeypatch.setattr(steward, "_run_config_steward_round", failing_round)
    monkeypatch.setattr(steward, "_repair_agent_bindings", failing_repair)
    failed = local.execute("model_steward_check", {}, {}, governed=True)
    assert failed["ok"] is False and failed["status"] == "failed"
    assert failed["serviceRound"]["ok"] is False
    assert failed["bindingRepair"]["ok"] is False
    assert "SECRET" not in json.dumps(failed, ensure_ascii=False)


def test_status_is_read_only_and_recovers_from_corrupt_state(monkeypatch):
    monkeypatch.setattr(steward, "_run_config_steward_round", lambda **kw: _ok_service_report())
    monkeypatch.setattr(steward, "_repair_agent_bindings", lambda **kw: _ok_binding_report())

    state_path = steward.resolve_model_steward_state_path()
    assert not state_path.exists() and not state_path.parent.exists()
    empty = local.execute("model_steward_status", {}, {})
    assert empty["status"] == "never_run" and empty["state"] == "never_run"
    assert empty["budget"]["roundBudget"] == 20
    assert empty["nextCheckAt"] is None
    assert empty["changes"] == [] and empty["proposals"] == []
    assert not state_path.exists() and not state_path.parent.exists()

    local.execute("model_steward_check", {}, {}, governed=True)
    assert state_path.exists()
    before_bytes = state_path.read_bytes()
    status = local.execute("model_steward_status", {}, {})
    assert status["ok"] is True and status["status"] == "ready"
    assert status["lastAttemptAt"] == status["checkedAt"]
    assert status["nextCheckAt"]
    assert status["summary"]["appliedChangeCount"] == 1
    assert status["proposals"][0]["requiresConfirmation"] is True
    assert status["unresolved"]
    assert "SECRET" not in json.dumps(status, ensure_ascii=False)
    assert state_path.read_bytes() == before_bytes
    assert not list(state_path.parent.glob("*.tmp"))

    state_path.write_text("{corrupt json", encoding="utf-8")
    corrupt_bytes = state_path.read_bytes()
    corrupt = local.execute("model_steward_status", {}, {})
    assert corrupt["ok"] is True and corrupt["status"] == "unavailable"
    assert corrupt["error"] == "state_corrupt"
    assert state_path.read_bytes() == corrupt_bytes

    recovered = local.execute("model_steward_check", {}, {}, governed=True)
    assert recovered["ok"] is True
    assert json.loads(state_path.read_text(encoding="utf-8"))["stateStatus"] == "ready"
    assert local.execute("model_steward_status", {}, {})["status"] == "ready"


def test_status_limits_long_report_lists(monkeypatch):
    service = _ok_service_report()
    service["providers"] = [{"providerId": f"p{i}"} for i in range(80)]
    service["changes"] = [{"providerId": f"p{i}", "applied": True} for i in range(80)]
    service["proposals"] = [{"kind": "disable_provider", "providerId": f"p{i}"} for i in range(40)]
    service["unresolved"] = [{"providerId": f"p{i}"} for i in range(40)]
    service["warnings"] = [f"warning {i}" for i in range(40)]
    binding = _ok_binding_report()
    binding["changed"] = [{**binding["changed"][0], "agentId": f"a{i}"} for i in range(40)]
    binding["unresolved"] = [{"agentId": f"b{i}", "error": "x"} for i in range(40)]
    monkeypatch.setattr(steward, "_run_config_steward_round", lambda **kw: service)
    monkeypatch.setattr(steward, "_repair_agent_bindings", lambda **kw: binding)

    local.execute("model_steward_check", {}, {}, governed=True)
    status = local.execute("model_steward_status", {}, {})
    assert len(status["providers"]) <= steward.MAX_PROVIDERS
    assert len(status["changes"]) <= steward.MAX_CHANGES
    assert len(status["proposals"]) <= steward.MAX_PROPOSALS
    assert len(status["unresolved"]) <= steward.MAX_UNRESOLVED
    assert len(status["warnings"]) <= steward.MAX_WARNINGS
    assert len(status["bindingChanges"]) <= steward.MAX_BINDING_CHANGES
    assert len(status["rollback"]) <= steward.MAX_ROLLBACK


def test_approval_summary_exposes_effective_parameters_and_invalid_arguments_fail_closed(monkeypatch):
    from core.assistant_runtime.provider_approval import provider_approval_summary
    from core.web.services.local_assistant import management_approval, management_permissions
    from core.web.services.session import tool_approvals

    parameters = {"provider_ids": ["relay_a", "relay_b"], "repair_bindings": False}
    summary = provider_approval_summary("model_steward_check", parameters)
    assert summary["assistantAction"] == "model_steward_check"
    assert summary["assistantProviderPreviewVersion"] == 1
    assert summary["assistantDetailsOmitted"] is False
    assert summary["assistantTargets"] == {
        "provider_ids": "relay_a,relay_b",
        "repair_bindings": "false",
        "round_budget": "20",
    }
    assert "20" in summary["assistantOperationDescription"]
    assert "不修复" in summary["assistantOperationDescription"]

    args = {"action": "model_steward_check", "arguments_json": json.dumps(parameters)}
    argument_summary = tool_approvals._argument_summary("personal_assistant_manage_tool", args)
    assert argument_summary["assistantAction"] == "model_steward_check"
    assert argument_summary["assistantTargets"] == summary["assistantTargets"]
    invalid_args = {"action": "model_steward_check", "arguments_json": '{"provider_ids":["BAD"],"secret":"SECRET"}'}
    invalid_summary = tool_approvals._argument_summary("personal_assistant_manage_tool", invalid_args)
    assert invalid_summary == {
        "argumentKeys": ["action", "arguments_json"],
        "assistantAction": "model_steward_check",
        "assistantArgumentsInvalid": True,
    }
    assert "SECRET" not in str(invalid_summary)

    monkeypatch.setattr(management_permissions, "read", lambda _agent: {"preset": "request_approval"})
    assert management_approval.approval_requirement({"agentId": "assistant"}, args) == ("always", "write")
    monkeypatch.setattr(management_permissions, "read", lambda _agent: {"preset": "auto_review"})
    assert management_approval.approval_requirement({"agentId": "assistant"}, args) == ("always", "write")
    monkeypatch.setattr(management_permissions, "read", lambda _agent: {"preset": "full_access"})
    assert management_approval.approval_requirement({"agentId": "assistant"}, args) is None
