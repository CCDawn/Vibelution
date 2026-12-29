from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.authorization import (
    ToolDenyCode,
    TurnToolGrant,
    evaluate_tool_policy,
    normalize_legacy_tool_policy,
)
from core.web.routes import agent_overview, agents as agent_routes
from core.web.services import agent_capabilities_service as service, tool_catalog


def _tool(name: str, **overrides):
    return {
        "name": name,
        "source": "builtin",
        "enabled": True,
        "runtimeActive": True,
        "llmVisible": True,
        "permissionTier": "read",
        "permissionPolicy": {"requiresExplicitAllow": False},
        "dependencyStatus": {"available": True},
        **overrides,
    }


def _agent(template_id: str = "coding") -> dict:
    return {
        "agentId": "agent-test",
        "agentCode": "A001",
        "displayName": "Synthetic Agent",
        "primaryMode": "research",
        "status": "active",
        "metadata": {"capabilityTemplateId": template_id},
        "toolPolicy": {
            "policyId": "policy-test",
            "allowedTools": ["grep_search_tool"],
            "writeScopes": ["workspace"],
            "networkAccess": "restricted",
            "mutationAccess": "workspace",
        },
        "permissionPreset": "request_approval",
        "workspaceTerritory": {"privateRoot": "/synthetic/workspace"},
        "updatedAt": "2026-12-26T00:00:00+00:00",
        "configRevision": 7,
    }


def _environment() -> dict:
    return {
        "capturedAt": "2026-12-26T00:00:00+00:00",
        "mode": "presence",
        "platform": {
            "system": "TestOS",
            "release": "1",
            "machine": "x64",
            "pythonVersion": "3.12.0",
            "cpuCount": 8,
        },
        "memory": {"totalBytes": 1024, "availableBytes": 512, "source": "test"},
        "workspace": {
            "path": "/synthetic/workspace",
            "resolvedPath": "/synthetic/workspace",
            "exists": True,
            "readable": True,
            "writable": True,
            "totalBytes": 2048,
            "freeBytes": 1024,
        },
        "executables": [
            {"id": "git", "label": "Git", "available": True, "path": "/bin/git", "version": ""},
            {"id": "node", "label": "Node.js", "available": True, "path": "/bin/node", "version": ""},
            {"id": "rg", "label": "ripgrep", "available": False, "path": "", "version": ""},
        ],
    }


def test_capability_templates_cover_required_product_modes():
    templates = service.list_capability_templates()

    assert [item["id"] for item in templates] == [
        "general",
        "coding",
        "research",
        "documents",
        "operations",
    ]
    assert [item["label"] for item in templates] == ["通用", "编程", "科研", "资料", "运维"]
    assert all(item["requiredTools"] for item in templates)


def test_web_diagnostics_are_independent_of_template_and_never_grant_tools(monkeypatch):
    decision = SimpleNamespace(executable_tools=("batch_web_search_tool",), denied=())
    monkeypatch.setattr(service, "_authorization_decision", lambda agent, payload: (decision, ""))
    registry = {"tools": [_tool("batch_web_search_tool"), _tool("web_fetch_tool")]}
    snapshot = service.build_agent_capability_snapshot(_agent("coding"), registry, environment=_environment())
    assert {row["name"]: row["state"] for row in snapshot["webTools"]} == {
        "batch_web_search_tool": "ready",
        "web_fetch_tool": "policy_not_granted",
        "web_search_tool": "missing_registration",
    }
    assert not any(row["name"] == "web_fetch_tool" for row in snapshot["diagnostics"][0]["tools"])
    registry["tools"][0]["dependencyStatus"] = {"available": False}
    snapshot = service.build_agent_capability_snapshot(_agent("coding"), registry, environment=_environment())
    assert snapshot["webTools"][0]["state"] == "dependency_unavailable"


def test_snapshot_diagnoses_policy_and_registration_without_mutating_permissions(monkeypatch):
    required = service.capability_template("coding")["requiredTools"]
    tools = [_tool(name) for name in required]
    tools.append(_tool("write_file_tool", enabled=False, runtimeActive=False, llmVisible=False))
    registry = {
        "registryVersion": 9,
        "registryFingerprint": "registry-test",
        "tools": tools,
    }
    blocked = SimpleNamespace(
        code=ToolDenyCode.AGENT_BLOCKED,
        message="Blocked by Agent policy",
        gate_id="policy.blockedTools",
    )
    allowed_missing = SimpleNamespace(
        code=ToolDenyCode.NOT_ASSIGNED,
        message="Tool is not assigned to the Agent",
        gate_id="policy.allowedTools",
    )
    external_missing = SimpleNamespace(
        code=ToolDenyCode.NOT_ASSIGNED,
        message="Plugin binding is disabled for the Agent",
        gate_id="binding.externallyBlockedTools",
    )
    decision = SimpleNamespace(
        executable_tools=("grep_search_tool",),
        denied=(
            ("apply_patch_tool", blocked),
            ("read_file_tool", allowed_missing),
            ("glob_tool", external_missing),
        ),
    )
    monkeypatch.setattr(service, "_authorization_decision", lambda agent, payload: (decision, ""))

    snapshot = service.build_agent_capability_snapshot(
        _agent("coding"),
        registry,
        environment=_environment(),
    )

    diagnostic = snapshot["diagnostics"][0]
    states = {item["name"]: item["state"] for item in diagnostic["tools"]}
    draft_eligible = {item["name"]: item["draftAllowlistEligible"] for item in diagnostic["tools"]}
    assert snapshot["appliedTemplateId"] == "coding"
    assert snapshot["recommendedTemplateId"] == "research"
    assert diagnostic["templateId"] == "coding"
    assert diagnostic["status"] == "needs_attention"
    assert states["grep_search_tool"] == "ready"
    assert states["apply_patch_tool"] == "policy_blocked"
    assert states["read_file_tool"] == "policy_not_granted"
    assert states["glob_tool"] == "policy_not_granted"
    assert states["write_file_tool"] == "inactive_registration"
    assert draft_eligible["read_file_tool"] is True
    assert draft_eligible["glob_tool"] is False
    assert draft_eligible["apply_patch_tool"] is False
    assert draft_eligible["write_file_tool"] is False
    assert snapshot["authority"] == {
        "updatedAt": "2026-12-26T00:00:00+00:00",
        "configRevision": 7,
        "policyId": "policy-test",
        "policyFingerprint": service.agent_directory_service.tool_policy_fingerprint(
            _agent("coding")["toolPolicy"]
        ),
        "registryVersion": "9",
        "registryFingerprint": "registry-test",
    }
    assert snapshot["templateApplyContract"]["mode"] == "metadata_only"
    assert snapshot["templateApplyContract"]["grantsPermissions"] is False
    assert "toolPolicy" in snapshot["templateApplyContract"]["preservedFields"]
    assert snapshot["policy"]["writeScopes"] == ["workspace"]


def test_empty_allowed_tools_stays_an_explicit_allowlist_and_blocked_tools_win():
    descriptors = tuple(
        tool_catalog.build_tool_descriptor(name, args_schema={"type": "object"})
        for name in ("grep_search_tool", "web_search_tool", "apply_patch_tool")
    )
    capabilities = tuple(
        sorted({capability for descriptor in descriptors for capability in descriptor.capabilities})
    )
    grant = TurnToolGrant(
        turn_id="turn-capability-test",
        source="session",
        allowed_capabilities=capabilities,
        denied_tools=(),
        approval_mode="on_request",
    )

    def evaluate(allowed_tools: list[str]):
        policy = normalize_legacy_tool_policy(
            {
                "policyId": "policy-capability-test",
                "allowedTools": allowed_tools,
                "blockedTools": ["web_search_tool"],
                "networkAccess": "none",
                "mutationAccess": "none",
            },
            registered_tool_names=[descriptor.name for descriptor in descriptors],
        )
        return policy, evaluate_tool_policy(
            agent_id="agent-test",
            policy=policy,
            grant=grant,
            descriptors=descriptors,
            registry_version=1,
            registry_fingerprint="registry-test",
            generated_at="2026-12-26T00:00:00Z",
        )

    empty_policy, empty_decision = evaluate([])
    assert empty_policy.allowed_tools == ()
    assert empty_decision.executable_tools == ()
    assert empty_decision.deny_reason_for("grep_search_tool").code is ToolDenyCode.NOT_ASSIGNED

    staged_policy, staged_decision = evaluate(["grep_search_tool"])
    assert staged_decision.executable_tools == ("grep_search_tool",)
    assert staged_decision.deny_reason_for("web_search_tool").code is ToolDenyCode.AGENT_BLOCKED
    assert staged_decision.deny_reason_for("apply_patch_tool").code is ToolDenyCode.NOT_ASSIGNED
    assert staged_policy.network_access == "none"
    assert staged_policy.mutation_access == "none"


def test_snapshot_can_diagnose_a_candidate_template_without_applying_it(monkeypatch):
    monkeypatch.setattr(
        service,
        "_authorization_decision",
        lambda agent, payload: (SimpleNamespace(executable_tools=(), denied=()), ""),
    )
    snapshot = service.build_agent_capability_snapshot(
        _agent(""),
        {"tools": []},
        environment=_environment(),
        diagnostic_template_id="operations",
    )

    assert snapshot["appliedTemplateId"] == ""
    assert snapshot["diagnosticTemplateId"] == "operations"
    assert snapshot["diagnostics"][0]["templateId"] == "operations"
    assert snapshot["diagnostics"][0]["readiness"]["requiredTotal"] == 3


def test_lightweight_probe_uses_only_version_commands_and_local_checks():
    snapshot = service.build_agent_capability_snapshot(
        _agent("coding"),
        {"tools": []},
        environment=_environment(),
        diagnostic_template_id="coding",
    )
    template = service.capability_template("coding")
    calls = []

    def runner(command, timeout):
        calls.append((command, timeout))
        return "ok", f"{command[0]} test-version", ""

    probe = service.run_lightweight_probe(
        snapshot,
        template,
        which=lambda name: None if name == "rg" else f"/bin/{name}",
        version_runner=runner,
    )

    assert calls == [
        (["/bin/git", "--version"], service.PROBE_TIMEOUT_SECONDS),
        (["/bin/node", "--version"], service.PROBE_TIMEOUT_SECONDS),
    ]
    assert probe["readOnly"] is True
    assert probe["executedAgentTools"] is False
    assert probe["networkRequests"] is False
    assert [item["status"] for item in probe["executables"]] == ["ok", "ok", "missing"]
    assert any(item["id"] == "workspace_readable" and item["status"] == "pass" for item in probe["checks"])
    assert any(item["id"] == "executable:rg" and item["status"] == "warn" for item in probe["checks"])


def test_probe_uses_fixed_commands_without_real_agent_data(monkeypatch):
    registry = {"tools": []}
    env = _environment()
    monkeypatch.setattr(service.agent_directory_service, "get_agent", lambda *args, **kwargs: _agent("coding"))
    monkeypatch.setattr(service, "_load_registry", lambda: registry)
    monkeypatch.setattr(service, "build_machine_environment", lambda *args, **kwargs: env)
    monkeypatch.setattr(
        service,
        "_authorization_decision",
        lambda agent, payload: (SimpleNamespace(executable_tools=(), denied=()), ""),
    )
    commands = []

    def runner(command, timeout):
        commands.append(command)
        return "ok", "version-ok", ""

    snapshot = service.probe_agent_capabilities(
        "agent-test",
        "coding",
        which=lambda name: None if name == "rg" else f"/bin/{name}",
        version_runner=runner,
    )

    assert commands == [["/bin/git", "--version"], ["/bin/node", "--version"]]
    assert snapshot["probe"]["templateId"] == "coding"
    assert snapshot["diagnostics"][0]["templateId"] == "coding"
    assert snapshot["probe"]["readOnly"] is True


def test_capability_routes_map_payloads_and_errors(monkeypatch):
    seen = {}

    def fake_snapshot(agent_id, *, template_id=""):
        seen["snapshot"] = (agent_id, template_id)
        return {"agentId": agent_id, "diagnosticTemplateId": template_id or "general"}

    def fake_probe(agent_id, template_id=""):
        seen["probe"] = (agent_id, template_id)
        return {"agentId": agent_id, "probe": {"templateId": template_id}}

    monkeypatch.setattr(service, "list_capability_templates", lambda: [{"id": "general"}])
    monkeypatch.setattr(service, "get_agent_capability_snapshot", fake_snapshot)
    monkeypatch.setattr(service, "probe_agent_capabilities", fake_probe)
    app = FastAPI()
    app.include_router(agent_overview.router, prefix="/api")
    app.include_router(agent_routes.router, prefix="/api")
    client = TestClient(app)

    templates = client.get("/api/agents/capabilities/templates")
    assert templates.status_code == 200
    assert templates.json()["templates"] == [{"id": "general"}]

    snapshot = client.get("/api/agents/a1/capabilities", params={"templateId": "coding"})
    assert snapshot.status_code == 200
    assert seen["snapshot"] == ("a1", "coding")

    probe = client.post("/api/agents/a1/capabilities/probe", json={"templateId": "research"})
    assert probe.status_code == 200
    assert seen["probe"] == ("a1", "research")

    def missing(agent_id, *, template_id=""):
        raise service.AgentCapabilityNotFoundError("Agent not found")

    def invalid_template(agent_id, template_id=""):
        raise service.AgentCapabilityTemplateNotFoundError("Unknown template")

    monkeypatch.setattr(service, "get_agent_capability_snapshot", missing)
    monkeypatch.setattr(service, "probe_agent_capabilities", invalid_template)
    assert client.get("/api/agents/missing/capabilities").status_code == 404
    assert client.post("/api/agents/a1/capabilities/probe", json={"templateId": "bad"}).status_code == 422
    assert client.post("/api/agents/a1/capabilities/probe", json={"unexpected": True}).status_code == 422


def test_workspace_uses_routed_data_home_without_seeding(monkeypatch, tmp_path):
    def route(*parts, seed):
        assert seed is False
        return tmp_path.joinpath("data", *parts)

    monkeypatch.setattr(service.agent_directory_service, "_workspace_path", route)
    agent = {"workspaceTerritory": {"privateRoot": "workspace/agents/example"}}
    expected = tmp_path / "data/agents/example"
    expected.mkdir(parents=True)
    assert service._resolve_workspace_path(agent, project_root=None) == expected
    assert service._resolve_workspace_path(agent, project_root=tmp_path) == tmp_path / "workspace/agents/example"
