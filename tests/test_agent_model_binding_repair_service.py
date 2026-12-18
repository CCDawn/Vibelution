from __future__ import annotations

import copy
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.web.services import agent_model_binding_repair_service as repair


_FIXED_NOW = datetime(2026, 12, 17, tzinfo=timezone.utc)


def _candidate(
    ref: str,
    *,
    provider_enabled: bool = True,
    provider_healthy: bool = True,
    runtime_selectable: bool = True,
    verification: str = "verified",
    catalog_stale: bool = False,
    tool_calling: str | None = "supported",
    reasoning: bool = False,
    reasoning_values: list[str] | None = None,
    reasoning_capability: str | None = None,
    image_input: str | None = "unknown",
    supports_image_input: bool | None = None,
    context_window: int = 128000,
    dialogue_allowed: bool = True,
    dialogue_reason: str = "",
    vision_allowed: bool | None = None,
    vision_reason: str | None = None,
) -> dict[str, Any]:
    provider_id, model_key = ref.split("/", 1)
    capabilities: dict[str, Any] = {}
    if tool_calling is not None:
        capabilities["tool_calling"] = {
            "value": tool_calling,
            "source": "runtime_probe",
        }
    if image_input is not None:
        capabilities["image_input"] = {
            "value": image_input,
            "source": "runtime_probe",
        }
    if reasoning_capability is not None:
        capabilities["reasoning_effort"] = {
            "value": reasoning_capability,
            "source": "runtime_probe",
        }
    if supports_image_input is None:
        if image_input == "supported":
            supports_image_input = True
        elif image_input == "unsupported":
            supports_image_input = False
        else:
            supports_image_input = None
    if vision_allowed is None:
        if supports_image_input is True or image_input == "supported":
            vision_allowed = True
            vision_reason = "" if vision_reason is None else vision_reason
        elif supports_image_input is False or image_input == "unsupported":
            vision_allowed = False
            vision_reason = (
                "image_input_unsupported" if vision_reason is None else vision_reason
            )
        else:
            vision_allowed = False
            vision_reason = (
                "image_input_unknown" if vision_reason is None else vision_reason
            )
    if not dialogue_allowed and not dialogue_reason:
        dialogue_reason = "non_dialogue_model"
    if reasoning and reasoning_values is None:
        reasoning_values = ["low", "high"]
    return {
        "modelId": ref,
        "modelRef": ref,
        "modelKey": model_key,
        "upstreamId": model_key,
        "label": model_key,
        "providerId": provider_id,
        "providerEnabled": provider_enabled,
        "providerHealthy": provider_healthy,
        "runtimeSelectable": runtime_selectable,
        "verificationStatus": verification,
        "catalogStale": catalog_stale,
        "capabilities": capabilities,
        "supportsImageInput": supports_image_input,
        "supportsReasoningEffort": reasoning,
        "reasoningEffortValues": list(reasoning_values or []),
        "contextWindow": context_window,
        "slotCompatibility": {
            "dialogue": {
                "allowed": dialogue_allowed,
                "reasonCode": dialogue_reason,
            },
            "vision": {
                "allowed": vision_allowed,
                "reasonCode": vision_reason or "",
            },
        },
    }


def _agent(
    agent_id: str = "agent-1",
    *,
    dialogue: str | None = "p/old",
    vision: str | None = None,
    role_key: str = "chat",
    display_name: str = "Assistant",
    primary_mode: str = "chat",
    allowed_tools: list[str] | None = None,
    reasoning_effort: str | None = None,
    metadata: dict[str, Any] | None = None,
    status: str = "active",
    updated_at: str = "2026-12-17T00:00:00Z",
) -> dict[str, Any]:
    bindings: dict[str, dict[str, str]] = {}
    if dialogue is not None:
        bindings["dialogue"] = {"modelId": dialogue}
    if vision is not None:
        bindings["vision"] = {"modelId": vision}
    meta = copy.deepcopy(metadata or {})
    if reasoning_effort is not None:
        meta["llmReasoningEffort"] = {"dialogue": reasoning_effort}
    return {
        "agentId": agent_id,
        "displayName": display_name,
        "roleKey": role_key,
        "primaryMode": primary_mode,
        "status": status,
        "llmBindings": bindings,
        "toolPolicy": {"allowedTools": list(allowed_tools or [])},
        "updatedAt": updated_at,
        "metadata": meta,
    }


class _State:
    def __init__(
        self,
        tmp_path: Path,
        agents: list[dict[str, Any]],
        candidates: list[dict[str, Any]],
    ) -> None:
        self.agents = {agent["agentId"]: copy.deepcopy(agent) for agent in agents}
        self.candidates = copy.deepcopy(candidates)
        self.raw_snapshots: dict[str, dict[str, Any]] = {}
        self.promote_calls: list[dict[str, Any]] = []
        self.update_calls: list[str] = []
        self.replace_calls: list[dict[str, Any]] = []
        self.load_config_calls = 0
        self.get_agent_calls = 0
        self.list_agents_calls = 0
        self.promote_behavior = None
        self.update_behavior = None
        self.replace_behavior = None
        self.rev = 0
        self.config_path = (tmp_path / "config.toml").resolve()
        self.catalog_path = (tmp_path / "model-catalog-state.json").resolve()

    def set_binding(self, agent_id: str, slot: str, model_ref: str) -> None:
        agent = self.agents[agent_id]
        bindings = agent.setdefault("llmBindings", {})
        if model_ref:
            bindings[slot] = {"modelId": model_ref}
        else:
            bindings.pop(slot, None)
        self.rev += 1
        agent["updatedAt"] = f"2026-12-17T02:00:{self.rev:02d}Z"

    def default_promote(self, agent_id: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        self.set_binding(agent_id, kwargs["slot"], kwargs["model_ref"])
        return {
            "status": "completed",
            "modelRef": kwargs["model_ref"],
            "operatorConfigHash": f"after-hash-{len(self.promote_calls)}",
        }

    def default_update(self, model_id: str) -> dict[str, Any]:
        pa_id = next(
            (
                aid
                for aid, agent in self.agents.items()
                if (agent.get("metadata") or {}).get("personalAssistantProfile")
                or agent.get("roleKey") == "personal_assistant"
            ),
            next(iter(self.agents), None),
        )
        if pa_id:
            self.set_binding(pa_id, "dialogue", model_id)
        return {"model": {"currentModelId": model_id}}

    def default_replace(
        self, agent_id: str, kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        agent = self.agents.get(agent_id)
        if agent is None:
            raise RuntimeError("Agent not found.")
        expected = str(kwargs.get("expected_updated_at") or "").strip()
        if expected and str(agent.get("updatedAt") or "").strip() != expected:
            raise RuntimeError("Agent changed during model promotion.")
        agent["llmBindings"] = copy.deepcopy(kwargs.get("llm_bindings") or {})
        self.rev += 1
        agent["updatedAt"] = f"2026-12-17T03:00:{self.rev:02d}Z"
        return copy.deepcopy(agent)


def _install(
    monkeypatch,
    tmp_path: Path,
    agents: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> _State:
    state = _State(tmp_path, agents, candidates)

    def fake_load_public_config(config_path=None, **kwargs):
        state.load_config_calls += 1
        return {"marker": state.load_config_calls}

    def fake_public_config_hash(public_config):
        return f"hash-{public_config['marker']}"

    def fake_load_catalog(path=None):
        return copy.deepcopy({"schemaVersion": 2, "providers": {}, "marker": str(path)})

    def fake_project(public_config, catalog_state):
        return copy.deepcopy(state.candidates)

    def fake_list_agents(*args, **kwargs):
        state.list_agents_calls += 1
        include_archived = bool(kwargs.get("include_archived", False))
        rows = []
        for agent in state.agents.values():
            if not include_archived and agent.get("status") == "archived":
                continue
            rows.append(copy.deepcopy(agent))
        return rows

    def fake_get_agent(agent_id, include_archived=True, **kwargs):
        state.get_agent_calls += 1
        agent = state.agents.get(agent_id)
        if agent is None:
            return None
        if not include_archived and agent.get("status") == "archived":
            return None
        return copy.deepcopy(agent)

    def fake_parameter_snapshot(agent_id, *args, **kwargs):
        snapshot = state.raw_snapshots.get(agent_id)
        return copy.deepcopy(snapshot) if snapshot is not None else None

    def fake_promote(agent_id, **kwargs):
        state.promote_calls.append({"agent_id": agent_id, **copy.deepcopy(kwargs)})
        if state.promote_behavior is not None:
            result = state.promote_behavior(agent_id, kwargs)
            if result is not None:
                return result
        return state.default_promote(agent_id, kwargs)

    def fake_update(model_id):
        state.update_calls.append(model_id)
        if state.update_behavior is not None:
            result = state.update_behavior(model_id)
            if result is not None:
                return result
        return state.default_update(model_id)

    def fake_replace(agent_id, **kwargs):
        state.replace_calls.append(
            {"agent_id": agent_id, **copy.deepcopy(kwargs)}
        )
        if state.replace_behavior is not None:
            result = state.replace_behavior(agent_id, kwargs)
            if result is not None:
                return result
        return state.default_replace(agent_id, kwargs)

    monkeypatch.setattr(repair, "load_public_config", fake_load_public_config)
    monkeypatch.setattr(repair, "public_config_hash", fake_public_config_hash)
    monkeypatch.setattr(repair, "load_model_catalog_state", fake_load_catalog)
    monkeypatch.setattr(
        repair, "resolve_model_catalog_state_path", lambda *args, **kwargs: state.catalog_path
    )
    monkeypatch.setattr(repair, "project_agent_model_candidates", fake_project)
    monkeypatch.setattr(repair, "list_agents", fake_list_agents)
    monkeypatch.setattr(repair, "get_agent", fake_get_agent)
    monkeypatch.setattr(
        repair, "get_agent_parameter_snapshot", fake_parameter_snapshot
    )
    monkeypatch.setattr(repair, "promote_agent_model", fake_promote)
    monkeypatch.setattr(
        repair, "update_personal_assistant_model", fake_update
    )
    monkeypatch.setattr(
        repair, "replace_agent_llm_bindings_if_current", fake_replace
    )
    return state


def _run(state: _State, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "apply": True,
        "config_path": state.config_path,
        "catalog_path": state.catalog_path,
        "now": _FIXED_NOW,
    }
    payload.update(overrides)
    return repair.repair_agent_bindings(**payload)


def test_healthy_verified_binding_is_unchanged(monkeypatch, tmp_path):
    agent = _agent(dialogue="p/old", allowed_tools=["read_file_tool"])
    candidates = [_candidate("p/old", tool_calling="supported")]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["ok"] is True
    assert result["checkedAt"] == "2026-12-17T00:00:00Z"
    assert result["mode"] == "apply"
    assert result["scannedAgents"] == 1
    assert result["healthyUnchanged"] == 1
    assert result["changed"] == []
    assert result["unresolved"] == []
    assert result["unverifiedPreserved"] == []
    assert result["skipped"] == []
    assert state.promote_calls == []
    assert state.update_calls == []
    assert state.replace_calls == []
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


def test_verified_binding_with_unknown_capability_is_not_treated_as_bad(
    monkeypatch, tmp_path
):
    agent = _agent(dialogue="p/old", allowed_tools=["read_file_tool"])
    candidates = [
        _candidate(
            "p/old",
            verification="verified",
            tool_calling="unknown",
            image_input="unknown",
        ),
        _candidate("p/stronger", tool_calling="supported", context_window=512000),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["healthyUnchanged"] == 1
    assert result["changed"] == []
    assert result["unresolved"] == []
    assert state.promote_calls == []
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


@pytest.mark.parametrize(
    ("old_kwargs", "expected_reason"),
    [
        ({"verification": "failed"}, "verification_failed"),
        ({"verification": "stale"}, "verification_stale"),
        ({"provider_enabled": False}, "provider_disabled"),
        ({"provider_healthy": False}, "provider_unhealthy"),
        ({"runtime_selectable": False}, "runtime_not_selectable"),
        ({"tool_calling": "unsupported"}, "tool_calling_unsupported"),
        ({"dialogue_allowed": False}, "slot_incompatible"),
    ],
)
def test_bad_binding_selects_healthy_verified_compatible_candidate(
    monkeypatch, tmp_path, old_kwargs, expected_reason
):
    agent = _agent(dialogue="p/old", allowed_tools=["read_file_tool"])
    candidates = [
        _candidate("p/old", **old_kwargs),
        _candidate("p/disabled", provider_enabled=False),
        _candidate("p/unhealthy", provider_healthy=False),
        _candidate("p/unverified", verification="unverified", context_window=900000),
        _candidate("p/badtool", tool_calling="unsupported", context_window=900000),
        _candidate("p/unknowntool", tool_calling="unknown", context_window=900000),
        _candidate("p/nondialogue", dialogue_allowed=False, context_window=900000),
        _candidate("p/small", context_window=64000),
        _candidate("p/unknown-context", context_window=0),
        _candidate("p/zzz-target", context_window=256000),
        _candidate("p/aaa-target", context_window=256000),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["ok"] is True
    assert result["healthyUnchanged"] == 0
    assert len(result["changed"]) == 1
    change = result["changed"][0]
    assert change["status"] == "changed"
    assert change["applied"] is True
    assert change["agentId"] == "agent-1"
    assert change["slot"] == "dialogue"
    assert change["writePath"] == "promote_agent_model"
    assert change["before"]["modelRef"] == "p/old"
    assert change["after"]["modelRef"] == "p/aaa-target"
    assert change["reasons"] == [expected_reason]
    assert change["requirements"]["dialogue"] is True
    assert change["requirements"]["tool_calling"] is True
    assert change["requirements"]["context_window_min"] == 128000
    assert change["selection"]["eligibleCandidateCount"] == 3
    assert change["verified"] is True
    assert change["rollback"]["originalModelRef"] == "p/old"
    assert change["rollback"]["originalBindings"] == {
        "dialogue": {"modelId": "p/old"}
    }
    assert (
        change["rollback"]["bindingRestoreMethod"]
        == "replace_agent_llm_bindings_if_current"
    )
    assert change["rollback"]["expectedUpdatedAtBefore"] == "2026-12-17T00:00:00Z"
    assert change["rollback"]["previousOperatorConfigHash"] == "hash-2"
    assert change["rollback"]["operatorConfigHashAfter"] == "after-hash-1"

    assert len(state.promote_calls) == 1
    call = state.promote_calls[0]
    assert call["agent_id"] == "agent-1"
    assert call["slot"] == "dialogue"
    assert call["model_ref"] == "p/aaa-target"
    assert call["expected_base_hash"] == "hash-2"
    assert call["expected_agent_updated_at"] == "2026-12-17T00:00:00Z"
    assert call["confirmed"] is True
    assert call["config_path"] == state.config_path
    assert state.load_config_calls == 2
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/aaa-target"
    }
    assert result["unresolved"] == []
    assert result["unverifiedPreserved"] == []


def test_unknown_capability_unverified_binding_is_preserved_with_explanation(
    monkeypatch, tmp_path
):
    agents = [
        _agent(
            "agent-unverified",
            dialogue="p/unverified",
            allowed_tools=["read_file_tool"],
        ),
    ]
    candidates = [
        _candidate(
            "p/unverified",
            verification="unverified",
            tool_calling="unknown",
            image_input="unknown",
        ),
        _candidate("p/better", tool_calling="supported", context_window=512000),
    ]
    state = _install(monkeypatch, tmp_path, agents, candidates)

    result = _run(state)

    assert result["healthyUnchanged"] == 0
    assert result["changed"] == []
    assert result["unresolved"] == []
    assert len(result["unverifiedPreserved"]) == 1
    preserved = result["unverifiedPreserved"][0]
    assert preserved["agentId"] == "agent-unverified"
    assert preserved["slot"] == "dialogue"
    assert preserved["modelRef"] == "p/unverified"
    assert preserved["verificationStatus"] == "unverified"
    assert preserved["reason"] == "unverified_preserved"
    assert preserved["detail"]
    assert state.promote_calls == []
    assert state.agents["agent-unverified"]["llmBindings"]["dialogue"] == {
        "modelId": "p/unverified"
    }


def test_no_eligible_candidate_leaves_binding_unchanged_and_unresolved(
    monkeypatch, tmp_path
):
    agent = _agent(dialogue="p/old", allowed_tools=["read_file_tool"])
    candidates = [
        _candidate("p/old", verification="failed"),
        _candidate("p/only-unverified", verification="unverified"),
        _candidate("p/badtool", tool_calling="unsupported"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["ok"] is True
    assert result["changed"] == []
    assert result["healthyUnchanged"] == 0
    assert len(result["unresolved"]) == 1
    unresolved = result["unresolved"][0]
    assert unresolved["agentId"] == "agent-1"
    assert unresolved["slot"] == "dialogue"
    assert unresolved["status"] == "unresolved_no_candidate"
    assert unresolved["currentModelRef"] == "p/old"
    assert unresolved["reasons"] == ["verification_failed"]
    assert unresolved["requirements"]["tool_calling"] is True
    assert unresolved["eligibleCandidateCount"] == 0
    assert unresolved["applied"] is False
    assert state.promote_calls == []
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


def test_missing_dialogue_binding_is_repaired(monkeypatch, tmp_path):
    agent = _agent(dialogue=None)
    candidates = [_candidate("p/new")]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert len(result["changed"]) == 1
    change = result["changed"][0]
    assert change["before"]["modelRef"] == ""
    assert change["after"]["modelRef"] == "p/new"
    assert change["reasons"] == ["missing_binding"]
    assert change["requirements"]["context_window_min"] == 0
    assert state.promote_calls[0]["model_ref"] == "p/new"
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/new"
    }


def test_apply_false_only_plans_and_calls_no_writer(monkeypatch, tmp_path):
    agent = _agent(dialogue="p/old")
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state, apply=False)

    assert result["ok"] is True
    assert result["mode"] == "plan"
    assert result["applied"] is False
    assert len(result["changed"]) == 1
    change = result["changed"][0]
    assert change["status"] == "planned"
    assert change["applied"] is False
    assert change["verified"] is False
    assert change["after"]["modelRef"] == "p/target"
    assert change["rollback"]["originalModelRef"] == "p/old"
    assert state.promote_calls == []
    assert state.update_calls == []
    assert state.replace_calls == []
    assert state.get_agent_calls == 0
    assert state.load_config_calls == 1
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


def test_post_write_verification_failure_triggers_rollback_and_record(
    monkeypatch, tmp_path
):
    agent = _agent(dialogue="p/old")
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    def write_wrong_binding(agent_id, kwargs):
        state.set_binding(agent_id, kwargs["slot"], "p/wrong-model")
        return {
            "status": "completed",
            "modelRef": kwargs["model_ref"],
            "operatorConfigHash": "after-hash-wrong",
        }

    state.promote_behavior = write_wrong_binding

    result = _run(state)

    assert result["changed"] == []
    assert len(result["unresolved"]) == 1
    unresolved = result["unresolved"][0]
    assert unresolved["status"] == "verification_failed"
    assert unresolved["observedModelRef"] == "p/wrong-model"
    assert unresolved["target"]["modelRef"] == "p/target"
    assert unresolved["rollback"]["attempted"] is True
    assert unresolved["rollback"]["status"] == "restored"
    assert unresolved["rollback"]["originalModelRef"] == "p/old"
    assert unresolved["applied"] is False

    assert len(state.replace_calls) == 1
    replace_call = state.replace_calls[0]
    assert replace_call["agent_id"] == "agent-1"
    assert replace_call["expected_updated_at"] == "2026-12-17T02:00:01Z"
    assert replace_call["llm_bindings"] == {"dialogue": {"modelId": "p/old"}}
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


def test_write_failure_is_recorded_and_does_not_block_next_agent(
    monkeypatch, tmp_path
):
    agents = [
        _agent("agent-1", dialogue="p/old"),
        _agent("agent-2", dialogue="p/old"),
    ]
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, agents, candidates)

    def fail_first(agent_id, kwargs):
        if agent_id == "agent-1":
            raise RuntimeError(
                "upstream https://secret.example/v1?token=sk-secret failed "
                "api_key=sk-secret"
            )
        return None

    state.promote_behavior = fail_first

    result = _run(state)

    assert result["ok"] is True
    assert len(result["unresolved"]) == 1
    failed = result["unresolved"][0]
    assert failed["agentId"] == "agent-1"
    assert failed["status"] == "write_failed"
    assert failed["rollback"]["status"] == "not_needed"
    assert "secret.example" not in failed["error"]
    assert "sk-secret" not in failed["error"]
    assert "[redacted-url]" in failed["error"]
    assert "[redacted]" in failed["error"]

    assert len(result["changed"]) == 1
    assert result["changed"][0]["agentId"] == "agent-2"
    assert result["changed"][0]["status"] == "changed"

    assert [call["expected_base_hash"] for call in state.promote_calls] == [
        "hash-2",
        "hash-3",
    ]
    assert state.load_config_calls == 3
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }
    assert state.agents["agent-2"]["llmBindings"]["dialogue"] == {
        "modelId": "p/target"
    }


@pytest.mark.parametrize(
    ("metadata", "role_key"),
    [
        ({"personalAssistantProfile": "personal_assistant_v1"}, "general"),
        ({}, "personal_assistant"),
    ],
)
def test_personal_assistant_uses_dedicated_model_update_path(
    monkeypatch, tmp_path, metadata, role_key
):
    agent = _agent(
        "pa-1",
        dialogue="p/old",
        role_key=role_key,
        metadata=metadata,
    )
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["ok"] is True
    assert state.promote_calls == []
    assert state.update_calls == ["p/target"]
    assert len(result["changed"]) == 1
    change = result["changed"][0]
    assert change["writePath"] == "update_personal_assistant_model"
    assert change["verified"] is True
    assert change["rollback"]["bindingRestoreMethod"] == (
        "update_personal_assistant_model"
    )
    assert change["rollback"]["originalModelRef"] == "p/old"
    assert change["rollback"]["previousOperatorConfigHash"] == ""
    assert change["rollback"]["operatorConfigHashAfter"] == ""
    assert state.load_config_calls == 1
    assert state.agents["pa-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/target"
    }


def test_personal_assistant_write_failure_is_recorded_not_raised(
    monkeypatch, tmp_path
):
    agent = _agent(
        "pa-1",
        dialogue="p/old",
        role_key="personal_assistant",
        metadata={"personalAssistantProfile": "personal_assistant_v1"},
    )
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    def fail_update(model_id):
        raise RuntimeError("personal assistant session is not ready")

    state.update_behavior = fail_update

    result = _run(state)

    assert result["ok"] is True
    assert result["changed"] == []
    assert len(result["unresolved"]) == 1
    unresolved = result["unresolved"][0]
    assert unresolved["status"] == "write_failed"
    assert unresolved["writePath"] == "update_personal_assistant_model"
    assert unresolved["rollback"]["status"] == "not_needed"
    assert state.promote_calls == []
    assert state.update_calls == ["p/target"]
    assert state.agents["pa-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


def test_personal_assistant_vision_slot_is_not_rewritten_through_dialogue_action(
    monkeypatch, tmp_path
):
    agent = _agent(
        "pa-1",
        dialogue="p/text",
        vision="p/vision-bad",
        role_key="personal_assistant",
        metadata={"personalAssistantProfile": "personal_assistant_v1"},
    )
    candidates = [
        _candidate("p/text"),
        _candidate(
            "p/vision-bad",
            provider_enabled=False,
            image_input="supported",
        ),
        _candidate(
            "p/no-image",
            image_input="unsupported",
            context_window=256000,
        ),
        _candidate("p/image-good", image_input="supported"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["healthyUnchanged"] == 1
    assert result["changed"] == []
    assert len(result["unresolved"]) == 1
    unresolved = result["unresolved"][0]
    assert unresolved["slot"] == "vision"
    assert unresolved["status"] == "unresolved_unsupported_write_path"
    assert unresolved["reasons"] == [
        "provider_disabled",
        "personal_assistant_non_dialogue_slot",
    ]
    assert unresolved["target"]["modelRef"] == "p/image-good"
    assert state.promote_calls == []
    assert state.update_calls == []
    assert state.agents["pa-1"]["llmBindings"]["vision"] == {
        "modelId": "p/vision-bad"
    }


def test_normal_agent_vision_slot_repair_requires_image_input(monkeypatch, tmp_path):
    agent = _agent(
        dialogue="p/text",
        vision="p/vision-old",
    )
    candidates = [
        _candidate("p/text"),
        _candidate(
            "p/vision-old",
            provider_enabled=False,
            image_input="supported",
        ),
        _candidate(
            "p/no-image",
            image_input="unsupported",
            context_window=256000,
        ),
        _candidate("p/vision-good", image_input="supported"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["healthyUnchanged"] == 1
    assert len(result["changed"]) == 1
    change = result["changed"][0]
    assert change["slot"] == "vision"
    assert change["requirements"]["image_input"] is True
    assert change["reasons"] == ["provider_disabled"]
    assert change["after"]["modelRef"] == "p/vision-good"
    assert state.promote_calls[0]["slot"] == "vision"
    assert state.promote_calls[0]["model_ref"] == "p/vision-good"
    assert state.promote_calls[0]["expected_base_hash"] == "hash-2"
    assert state.agents["agent-1"]["llmBindings"]["vision"] == {
        "modelId": "p/vision-good"
    }


@pytest.mark.parametrize(
    ("agent_overrides", "raw_snapshot"),
    [
        ({"role_key": "reviewer"}, None),
        ({"display_name": "代码审查助手"}, None),
        ({"primary_mode": "planner"}, None),
        (
            {"role_key": "chat"},
            {"metadata": {"llmReasoningEffort": {"dialogue": "high"}}},
        ),
    ],
)
def test_reasoning_requirement_selects_reasoning_capable_candidate(
    monkeypatch, tmp_path, agent_overrides, raw_snapshot
):
    agent = _agent(dialogue="p/old", **agent_overrides)
    candidates = [
        _candidate(
            "p/old",
            reasoning=False,
            reasoning_values=[],
            reasoning_capability="unsupported",
        ),
        _candidate(
            "p/huge-no-reason",
            reasoning=False,
            reasoning_values=[],
            context_window=512000,
        ),
        _candidate(
            "p/reasoning",
            reasoning=True,
            reasoning_values=["low", "high"],
            reasoning_capability="supported",
        ),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)
    if raw_snapshot is not None:
        state.raw_snapshots["agent-1"] = raw_snapshot

    result = _run(state)

    assert len(result["changed"]) == 1
    change = result["changed"][0]
    assert change["requirements"]["reasoning_effort"] is True
    assert change["reasons"] == ["reasoning_unsupported"]
    assert change["after"]["modelRef"] == "p/reasoning"
    assert state.promote_calls[0]["model_ref"] == "p/reasoning"


def test_default_reasoning_effort_and_non_complex_role_do_not_require_reasoning(
    monkeypatch, tmp_path
):
    agent = _agent(dialogue="p/old", role_key="chat")
    candidates = [
        _candidate(
            "p/old",
            reasoning=False,
            reasoning_values=[],
            reasoning_capability="unsupported",
        ),
        _candidate(
            "p/reasoning",
            reasoning=True,
            reasoning_values=["low", "high"],
            context_window=512000,
        ),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)
    state.raw_snapshots["agent-1"] = {
        "metadata": {"llmReasoningEffort": {"dialogue": "none"}}
    }

    result = _run(state)

    assert result["healthyUnchanged"] == 1
    assert result["changed"] == []
    assert state.promote_calls == []


def test_personal_assistant_verification_failure_restores_original_via_update(
    monkeypatch, tmp_path
):
    agent = _agent(
        "pa-1",
        dialogue="p/old",
        role_key="personal_assistant",
        metadata={"personalAssistantProfile": "personal_assistant_v1"},
    )
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    def write_wrong_binding(model_id):
        if model_id == "p/target":
            state.set_binding("pa-1", "dialogue", "p/wrong-model")
            return {"model": {"currentModelId": model_id}}
        return None

    state.update_behavior = write_wrong_binding

    result = _run(state)

    assert result["changed"] == []
    assert len(result["unresolved"]) == 1
    unresolved = result["unresolved"][0]
    assert unresolved["status"] == "verification_failed"
    assert unresolved["writePath"] == "update_personal_assistant_model"
    assert unresolved["rollback"]["attempted"] is True
    assert unresolved["rollback"]["status"] == "restored"
    assert unresolved["rollback"]["originalModelRef"] == "p/old"
    assert state.promote_calls == []
    assert state.update_calls == ["p/target", "p/old"]
    assert state.agents["pa-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


@pytest.mark.parametrize(
    "mode_fields",
    [
        {"primary_mode": "self_evolution"},
        {
            "primary_mode": "supervised_evolution",
            "role_key": "auditor",
            "metadata": {"supervisedRole": "auditor"},
        },
        {"primary_mode": "general", "metadata": {"selfEvolutionRole": "executor"}},
        {"primary_mode": "general", "role_key": "supervised_evolution_reviewer"},
    ],
)
def test_evolution_builtin_healthy_binding_ignores_inferred_capability_needs(
    monkeypatch, tmp_path, mode_fields
):
    agent = _agent(
        "evo-1",
        dialogue="p/old",
        role_key=mode_fields.get("role_key", "reviewer"),
        primary_mode=mode_fields.get("primary_mode", "general"),
        metadata=mode_fields.get("metadata"),
        allowed_tools=["apply_patch_tool"],
    )
    candidates = [
        _candidate(
            "p/old",
            tool_calling="unsupported",
            reasoning=False,
            reasoning_values=[],
            reasoning_capability="unsupported",
            image_input="unknown",
        ),
        _candidate(
            "p/stronger",
            tool_calling="supported",
            reasoning=True,
            reasoning_values=["low", "high"],
            context_window=512000,
        ),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["ok"] is True
    assert result["healthyUnchanged"] == 1
    assert result["changed"] == []
    assert result["unresolved"] == []
    assert result["unverifiedPreserved"] == []
    assert state.promote_calls == []
    assert state.update_calls == []
    assert state.agents["evo-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


@pytest.mark.parametrize(
    "mode_fields",
    [
        {"primary_mode": "self_evolution"},
        {
            "primary_mode": "supervised_evolution",
            "role_key": "auditor",
            "metadata": {"supervisedRole": "auditor"},
        },
    ],
)
@pytest.mark.parametrize(
    ("old_dialogue", "old_kwargs", "expected_reason"),
    [
        (None, None, "missing_binding"),
        ("p/old", {"provider_enabled": False}, "provider_disabled"),
        ("p/old", {"verification": "failed"}, "verification_failed"),
        ("p/old", {"dialogue_allowed": False}, "slot_incompatible"),
    ],
)
def test_evolution_builtin_missing_or_explicitly_bad_binding_is_repaired(
    monkeypatch,
    tmp_path,
    mode_fields,
    old_dialogue,
    old_kwargs,
    expected_reason,
):
    agent = _agent(
        "evo-1",
        dialogue=old_dialogue,
        role_key=mode_fields.get("role_key", "reviewer"),
        primary_mode=mode_fields.get("primary_mode", "self_evolution"),
        metadata=mode_fields.get("metadata"),
        allowed_tools=["apply_patch_tool"],
    )
    candidates = [
        _candidate(
            "p/target",
            tool_calling="unknown",
            reasoning=False,
            reasoning_values=[],
            context_window=64000,
        )
    ]
    if old_dialogue and old_kwargs is not None:
        candidates.insert(
            0,
            _candidate("p/old", tool_calling="unknown", **old_kwargs),
        )
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["ok"] is True
    assert result["healthyUnchanged"] == 0
    assert len(result["changed"]) == 1
    change = result["changed"][0]
    assert change["after"]["modelRef"] == "p/target"
    assert change["reasons"] == [expected_reason]
    assert change["requirements"]["dialogue"] is True
    assert change["requirements"]["tool_calling"] is False
    assert change["requirements"]["reasoning_effort"] is False
    assert change["requirements"]["image_input"] is False
    assert change["requirements"]["context_window_min"] == 0
    assert len(state.promote_calls) == 1
    assert state.promote_calls[0]["model_ref"] == "p/target"
    assert state.agents["evo-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/target"
    }


def test_evolution_builtin_vision_explicit_incompatibility_is_repaired(
    monkeypatch, tmp_path
):
    agent = _agent(
        "evo-1",
        dialogue="p/text",
        vision="p/vision-bad",
        primary_mode="self_evolution",
        role_key="reviewer",
        allowed_tools=["apply_patch_tool"],
    )
    candidates = [
        _candidate(
            "p/text",
            tool_calling="unknown",
            reasoning_capability="unsupported",
        ),
        _candidate(
            "p/vision-bad",
            tool_calling="unknown",
            image_input="unsupported",
        ),
        _candidate(
            "p/vision-good",
            tool_calling="unknown",
            image_input="supported",
            context_window=64000,
        ),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["healthyUnchanged"] == 1
    assert len(result["changed"]) == 1
    change = result["changed"][0]
    assert change["slot"] == "vision"
    assert change["requirements"]["image_input"] is False
    assert change["reasons"] == ["image_input_unsupported"]
    assert change["after"]["modelRef"] == "p/vision-good"
    assert len(state.promote_calls) == 1
    assert state.promote_calls[0]["slot"] == "vision"
    assert state.promote_calls[0]["model_ref"] == "p/vision-good"
    assert state.agents["evo-1"]["llmBindings"]["vision"] == {
        "modelId": "p/vision-good"
    }


def test_evolution_builtin_vision_unknown_compatibility_is_preserved(
    monkeypatch, tmp_path
):
    agent = _agent(
        "evo-1",
        dialogue="p/text",
        vision="p/vision-unknown",
        primary_mode="self_evolution",
        role_key="reviewer",
        allowed_tools=["apply_patch_tool"],
    )
    candidates = [
        _candidate(
            "p/text",
            tool_calling="unknown",
            reasoning_capability="unsupported",
        ),
        _candidate(
            "p/vision-unknown",
            tool_calling="unknown",
            image_input="unknown",
        ),
        _candidate(
            "p/vision-stronger",
            image_input="supported",
            context_window=512000,
        ),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state)

    assert result["ok"] is True
    assert result["healthyUnchanged"] == 2
    assert result["changed"] == []
    assert result["unresolved"] == []
    assert state.promote_calls == []
    assert state.agents["evo-1"]["llmBindings"] == {
        "dialogue": {"modelId": "p/text"},
        "vision": {"modelId": "p/vision-unknown"},
    }


def test_cancelled_token_stops_before_reads_and_writes(monkeypatch, tmp_path):
    agent = _agent(dialogue="p/old")
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)
    stop_event = threading.Event()
    stop_event.set()
    token = SimpleNamespace(_vibelution_stop_event=stop_event)

    result = _run(state, cancel_checker=token)

    assert result["ok"] is True
    assert result["cancelled"] is True
    assert result["cancelReason"] == "stop_requested"
    assert result["changed"] == []
    assert result["unresolved"] == []
    assert len(result["skipped"]) == 1
    assert result["skipped"][0]["reason"] == "cancelled"
    assert result["skipped"][0]["cancelReason"] == "stop_requested"
    assert state.load_config_calls == 0
    assert state.list_agents_calls == 0
    assert state.get_agent_calls == 0
    assert state.promote_calls == []
    assert state.update_calls == []
    assert state.replace_calls == []
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


def test_cancellation_before_write_performs_zero_writes(monkeypatch, tmp_path):
    agent = _agent(dialogue="p/old")
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    def cancel_after_revision_read():
        if state.get_agent_calls >= 1:
            return "operator_cancelled"
        return ""

    result = _run(state, cancel_checker=cancel_after_revision_read)

    assert result["ok"] is True
    assert result["cancelled"] is True
    assert result["cancelReason"] == "operator_cancelled"
    assert result["changed"] == []
    assert result["unresolved"] == []
    assert result["skipped"] == [
        {
            "agentId": "agent-1",
            "slot": "dialogue",
            "reason": "cancelled",
            "cancelReason": "operator_cancelled",
        }
    ]
    assert state.get_agent_calls == 1
    assert state.promote_calls == []
    assert state.update_calls == []
    assert state.replace_calls == []
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


def test_cancellation_stops_before_subsequent_agents(monkeypatch, tmp_path):
    agents = [
        _agent("agent-1", dialogue="p/old"),
        _agent("agent-2", dialogue="p/old"),
    ]
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, agents, candidates)

    def cancel_after_first_write():
        return True if state.promote_calls else False

    result = _run(state, cancel_checker=cancel_after_first_write)

    assert result["ok"] is True
    assert result["cancelled"] is True
    assert result["cancelReason"] == "cancelled"
    assert len(result["changed"]) == 1
    assert result["changed"][0]["agentId"] == "agent-1"
    assert result["changed"][0]["status"] == "changed"
    assert len(state.promote_calls) == 1
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/target"
    }
    assert state.agents["agent-2"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }
    cancelled_entries = [
        entry
        for entry in result["skipped"]
        if entry.get("reason") == "cancelled"
    ]
    assert len(cancelled_entries) == 1
    assert cancelled_entries[0]["agentId"] == "agent-2"


def test_cancelled_write_with_readback_mismatch_still_rolls_back(
    monkeypatch, tmp_path
):
    agent = _agent("agent-1", dialogue="p/old")
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)
    stop_event = threading.Event()
    token = SimpleNamespace(_vibelution_stop_event=stop_event)

    def write_wrong_binding_and_cancel(agent_id, kwargs):
        state.set_binding(agent_id, kwargs["slot"], "p/wrong-model")
        stop_event.set()
        return {
            "status": "completed",
            "modelRef": kwargs["model_ref"],
            "operatorConfigHash": "after-hash-wrong",
        }

    state.promote_behavior = write_wrong_binding_and_cancel

    result = _run(state, cancel_checker=token)

    assert result["ok"] is True
    assert result["cancelled"] is True
    assert result["cancelReason"] == "stop_requested"
    assert len(state.promote_calls) == 1
    assert len(state.replace_calls) == 1
    assert state.replace_calls[0]["expected_updated_at"] == "2026-12-17T02:00:01Z"
    assert state.replace_calls[0]["llm_bindings"] == {
        "dialogue": {"modelId": "p/old"}
    }
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }
    assert result["changed"] == []
    assert len(result["unresolved"]) == 1
    unresolved = result["unresolved"][0]
    assert unresolved["status"] == "verification_failed"
    assert unresolved["rollback"]["attempted"] is True
    assert unresolved["rollback"]["status"] == "restored"
    assert unresolved["rollback"]["originalModelRef"] == "p/old"


def test_cancel_checker_error_stops_writes_fail_closed(monkeypatch, tmp_path):
    agent = _agent("agent-1", dialogue="p/old")
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    def broken_after_revision_read():
        if state.get_agent_calls >= 1:
            raise RuntimeError("checker exploded")
        return ""

    result = _run(state, cancel_checker=broken_after_revision_read)

    assert result["ok"] is True
    assert result["cancelled"] is True
    assert result["cancelReason"] == "cancel_checker_error"
    assert result["changed"] == []
    assert result["unresolved"] == []
    assert result["skipped"] == [
        {
            "agentId": "agent-1",
            "slot": "dialogue",
            "reason": "cancelled",
            "cancelReason": "cancel_checker_error",
        }
    ]
    assert state.get_agent_calls == 1
    assert state.promote_calls == []
    assert state.update_calls == []
    assert state.replace_calls == []
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }


def test_cancel_checker_truthy_non_bool_value_cancels(monkeypatch, tmp_path):
    agent = _agent("agent-1", dialogue="p/old")
    candidates = [
        _candidate("p/old", provider_enabled=False),
        _candidate("p/target"),
    ]
    state = _install(monkeypatch, tmp_path, [agent], candidates)

    result = _run(state, cancel_checker=lambda: 1)

    assert result["ok"] is True
    assert result["cancelled"] is True
    assert result["cancelReason"] == "cancelled"
    assert result["changed"] == []
    assert result["skipped"] == [
        {
            "agentId": "",
            "slot": "",
            "reason": "cancelled",
            "cancelReason": "cancelled",
        }
    ]
    assert state.load_config_calls == 0
    assert state.list_agents_calls == 0
    assert state.promote_calls == []
    assert state.agents["agent-1"]["llmBindings"]["dialogue"] == {
        "modelId": "p/old"
    }
