from hashlib import sha256

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core.authorization import tool_authorization_service
from core.infrastructure import developer_sandbox
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.routes import external_agent, local_assistant_tasks
from core.web.services import agent_directory_service as directory, tool_registry_service
from core.web.services.local_assistant.policy import local_runtime_tool_grants
from tests.test_local_assistant_tasks import local_service


PATH = "/api/local-assistant/v1/external-agent/agents/coder/execution-profile"


@pytest.fixture
def profile_api(tmp_path, monkeypatch):
    service, _, runtime, _ = local_service(tmp_path)
    capability = "fixture-launcher-authority"
    service.authority_fingerprint = lambda: sha256(capability.encode()).hexdigest()
    runtime.agents[0]["toolPolicy"] = {"policyId": "tool-coder", "allowedTools": ["read_file_tool"]}
    monkeypatch.setattr(directory, "get_agent", runtime.get_agent)
    monkeypatch.setattr(local_assistant_tasks, "local_service", lambda: service)
    monkeypatch.setattr(local_assistant_tasks, "verify_launcher_authority", lambda token: token == capability)

    # Use native built-in descriptors without probing unrelated external tools.
    config = tmp_path / "config.toml"
    config.touch()
    monkeypatch.setattr(directory, "CONFIG_PATH", config)
    monkeypatch.setattr(tool_registry_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(developer_sandbox, "_active_state_path", lambda _root: tmp_path / "developer-state.json")
    monkeypatch.setattr(developer_sandbox, "formal_workspace_path", lambda _root, *parts: tmp_path.joinpath(*parts))

    def unexpected_write(*args, **kwargs):
        pytest.fail("Execution preflight must not create or authorize execution")

    monkeypatch.setattr(service, "workspace_factory", unexpected_write)
    monkeypatch.setattr(service, "start_task", unexpected_write)
    monkeypatch.setattr(service.store, "create_task", unexpected_write)
    monkeypatch.setattr(tool_authorization_service, "install_execution_authorization", unexpected_write)
    monkeypatch.setattr(tool_registry_service, "get_tool_registry", unexpected_write)
    monkeypatch.setattr(tool_registry_service, "peek_cached_tool_registry", unexpected_write)
    app = FastAPI()
    app.include_router(external_agent.router, prefix="/api")
    app.include_router(local_assistant_tasks.router, prefix="/api")
    headers = {CONTROL_TOKEN_HEADER: get_control_token(), "X-Vibelution-Management-Subject": "launcher-local",
               "X-Vibelution-Management-Capability": capability}
    return TestClient(app), headers, service, runtime


def get_profile(profile_api, *, profile="workspace_write", required=("cli_tool",)):
    client, headers, _, _ = profile_api
    return client.get(PATH, headers=headers, params=[("permission_profile", profile), *(
        ("required_tools", name) for name in required
    )])


def test_read_only_profile_reports_missing_cli_and_write_profile_is_ready(profile_api):
    _, _, service, runtime = profile_api
    reads = get_profile(profile_api, profile="read_only", required=("read_file_tool", "cli_tool", "cli_tool"))
    writes = get_profile(profile_api, required=("read_file_tool", "cli_tool"))
    assert reads.status_code == writes.status_code == 200
    assert reads.json() == {
        "agentId": "coder", "permissionProfile": "read_only",
        "availableTools": sorted(local_runtime_tool_grants("read_only")),
        "requiredTools": ["cli_tool", "read_file_tool"], "missingTools": ["cli_tool"],
        "ready": False, "grantsPermission": False, "snapshotOnly": True, "approvalPolicy": "native_per_call",
    }
    assert writes.json() == {
        **reads.json(), "permissionProfile": "workspace_write",
        "availableTools": sorted(local_runtime_tool_grants("workspace_write")), "missingTools": [], "ready": True,
    }
    assert reads.headers["Cache-Control"] == writes.headers["Cache-Control"] == "no-store"
    assert not runtime.create_calls and not runtime.submit_calls and not runtime.events
    assert not service.store.tasks_dir.exists()
    assert tool_authorization_service.current_execution_authorization() is None


def test_explicit_block_and_zero_tools_cannot_satisfy_requested_cli(profile_api):
    _, _, _, runtime = profile_api
    policy = runtime.agents[0]["toolPolicy"]
    policy["blockedTools"] = ["cli_tool"]
    blocked = get_profile(profile_api)
    assert blocked.status_code == 200
    assert blocked.json()["missingTools"] == ["cli_tool"]
    assert blocked.json()["ready"] is False
    assert "cli_tool" not in blocked.json()["availableTools"]

    policy["blockedTools"] = list(local_runtime_tool_grants("workspace_write"))
    zero = get_profile(profile_api)
    assert zero.status_code == 200
    assert zero.json()["availableTools"] == []
    assert zero.json()["ready"] is False


def test_corrupt_agent_policy_fails_closed_without_returning_policy_details(profile_api):
    _, _, _, runtime = profile_api
    runtime.agents[0]["toolPolicy"]["networkAccess"] = "private-invalid-policy-value"
    result = get_profile(profile_api)
    assert result.status_code == 422
    assert result.json()["detail"]["code"] == "INVALID_REQUEST"
    assert "private-invalid-policy-value" not in result.text


@pytest.mark.parametrize("reason", ["team", "hidden", "companion", "operator_deny", "disabled"])
def test_profile_reuses_native_eligibility(profile_api, reason):
    _, _, service, runtime = profile_api
    if reason == "team":
        runtime.active_teams["coder"] = {"teamId": "test-team"}
    elif reason == "hidden":
        runtime.agents[0]["conversationIndexKind"] = "hidden"
    elif reason == "companion":
        runtime.agents[0]["metadata"] = {"virtualHumanCompanion": True}
    elif reason == "operator_deny":
        service.denied_agent_ids = {"coder"}
    else:
        runtime.agents[0]["status"] = "disabled"
    result = get_profile(profile_api)
    assert result.status_code == 404
    assert result.json()["detail"]["code"] == "AGENT_NOT_FOUND"


def test_profile_requires_fresh_launcher_authority_and_is_absent_on_external_router(profile_api):
    client, headers, service, _ = profile_api
    params = {"permission_profile": "read_only"}
    assert client.get(PATH, headers={CONTROL_TOKEN_HEADER: get_control_token()}, params=params).status_code == 403
    assert client.get(PATH, headers={key: value for key, value in headers.items() if key != CONTROL_TOKEN_HEADER},
                      params=params).status_code == 403
    assert client.get(PATH.replace("/local-assistant", ""), headers=headers, params=params).status_code == 404
    service.authority_fingerprint = lambda: "stale"
    result = client.get(PATH, headers=headers, params=params)
    assert result.status_code == 404
    assert result.json()["detail"]["code"] == "LOCAL_ASSISTANT_DISABLED"


@pytest.mark.parametrize(("profile", "required"), [
    ("full_access", ()), ("read_only", ("",)), ("read_only", ("a.tool",)),
    ("read_only", ("tool\n",)), ("read_only", ("x" * 121,)),
    ("read_only", tuple(f"tool_{index}" for index in range(33))),
])
def test_profile_rejects_invalid_query_values(profile_api, profile, required):
    assert get_profile(profile_api, profile=profile, required=required).status_code == 422


def test_profile_accepts_at_most_32_unique_strict_names(profile_api):
    client, headers, _, _ = profile_api
    assert client.get(PATH, headers=headers).status_code == 422
    query = ["x" * 120, *(f"tool:{index}" for index in range(31))]
    result = get_profile(profile_api, required=(*query, *query))
    assert result.status_code == 200
    assert result.json()["requiredTools"] == sorted(query)
    assert result.json()["missingTools"] == sorted(query)
