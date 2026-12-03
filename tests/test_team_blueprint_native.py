"""Native blueprint creation and failure recovery in an isolated project."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from core.web.services.external_management.service import ManagementError
from core.web.services.external_management.store import digest
from core.web.services.external_management.team_blueprint_contracts import TeamBlueprint, member_configuration
from core.web.services.external_management.team_blueprint_native import BlueprintGateway
from core.web.services.external_management.team_native import NativeTeamGateway
from tests.test_configured_agent_creation import configured_env  # noqa: F401


@pytest.fixture
def blueprint_env(configured_env, monkeypatch):
    from config import public_config
    from core.web.services import tool_registry_service

    root = configured_env["root"]
    config_path = configured_env["directory"].CONFIG_PATH
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[llm]\n", encoding="utf-8")
    monkeypatch.setattr(public_config, "load_public_config", lambda: {"llm": {"providers": {}}})
    monkeypatch.setattr(public_config, "list_llm_model_options",
        lambda _config: [{"model_id": "model-primary"}, {"model_id": "model-gpt-reasoning"}])
    monkeypatch.setattr(tool_registry_service, "PROJECT_ROOT", root)
    parameters = {"name": "Evidence team", "goal": "Verify and report.", "blueprint": {
        "version": 1, "members": [
            {"member_key": "analysis", "display_name": "Analysis", "role": "Analyze",
             "mission": "Analyze the question.", "model_id": "model-primary", "capability_preset": "analysis_v1"},
            {"member_key": "report", "display_name": "Report", "role": "Report",
             "mission": "Write the final report.", "model_id": "model-gpt-reasoning",
             "capability_preset": "workspace_execution_v1", "max_calls_per_turn": 3},
        ]}}
    marker = {"requestKey": "a" * 64, "teamSource": "external_team:" + "a" * 40,
              "requestFingerprint": digest(parameters), "subjectId": "test"}
    return configured_env, BlueprintGateway(NativeTeamGateway(root)), parameters, marker


def test_blueprint_schema_and_fixed_capabilities(blueprint_env):
    _, _, parameters, _ = blueprint_env
    parsed = TeamBlueprint.model_validate(parameters["blueprint"])
    policy = member_configuration(parsed.members[0].model_dump())["tool_policy"]
    assert policy["allowedTools"] == ["glob_tool", "grep_search_tool", "read_file_tool"]
    assert policy["writeScopes"] == [] and policy["maxCallsPerTurn"] == 12
    research = member_configuration(parsed.members[0].model_dump() | {"capability_preset": "research_v1"})
    assert research["tool_policy"]["allowedTools"][3:] == ["web_search_tool", "web_fetch_tool", "paper_search_tool"]
    directory = blueprint_env[0]["directory"]
    assert directory.normalize_tool_policy(research["tool_policy"])["approvalOverrides"] == {
        "web_search_tool": "never", "web_fetch_tool": "never", "paper_search_tool": "never"}
    execution = member_configuration(parsed.members[1].model_dump())
    assert execution["tool_policy"]["allowedTools"][3:] == ["write_file_tool", "apply_diff_edit_tool"]
    assert execution["tool_policy"]["writeScopes"] == ["private"]
    assert execution["permission_preset"] == "auto_review"
    for patch in ({"member_key": "Bad"}, {"display_name": "Name\nBreak"}, {"role": " "}, {"role": "re\u202eport"},
                  {"model_id": "model\t"}, {"mission": "\n"}, {"max_calls_per_turn": True},
                  {"max_calls_per_turn": 33}, {"agent_id": "already-created"}):
        with pytest.raises(ValidationError):
            TeamBlueprint.model_validate({"members": [parsed.members[0].model_dump() | patch]})
    with pytest.raises(ValidationError):
        TeamBlueprint.model_validate({"members": [parsed.members[0].model_dump()] * 2})
    with pytest.raises(ValidationError):
        TeamBlueprint.model_validate({"version": True, "members": [parsed.members[0].model_dump()]})


def test_model_tool_preflight_is_existing_only_even_with_cold_config(blueprint_env, monkeypatch):
    from config import public_config

    env, gateway, parameters, _ = blueprint_env
    monkeypatch.setattr(public_config, "load_public_config", lambda *_args, **_kwargs: pytest.fail("read must not initialize config"))
    paths = [env["directory"].CONFIG_PATH, env["directory"].registry_path()]
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) if p.exists() else None for p in paths}
    gateway.validate(parameters)
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns) if p.exists() else None for p in paths}


def _registry_members(env):
    return [row for row in env["directory"].load_state()["agents"]
            if row.get("metadata", {}).get("teamBlueprintInstantiation")]


def test_blueprint_lost_agent_ack_reuses_first_member_and_creates_unstarted_member(blueprint_env, monkeypatch):
    from core.web.services import agent_operation_service as operations

    env, gateway, parameters, marker = blueprint_env
    create = operations.create_configured_agent_with_session
    progress, receipts, calls = {}, [], []

    def lose_first_ack(**kwargs):
        calls.append(kwargs["metadata"]["teamBlueprintMemberKey"])
        result = create(**kwargs)
        if len(calls) == 1:
            raise OSError("ack lost after native Agent commit")
        return result

    monkeypatch.setattr(operations, "create_configured_agent_with_session", lose_first_ack)
    with pytest.raises(OSError, match="ack lost"):
        gateway.materialize(parameters, marker, progress, lambda: receipts.append(deepcopy(progress)))
    assert progress["members"] == {"analysis": {"status": "creating"}}
    first = _registry_members(env)[0]
    assert gateway.recover(parameters, marker, progress) is None
    assert gateway.can_resume(parameters, marker, progress)

    result = gateway.materialize(parameters, marker, progress, lambda: receipts.append(deepcopy(progress)))
    assert calls == ["analysis", "report"]
    assert result["createdAgents"][0]["agentId"] == first["agentId"]
    assert [row["llmBindings"]["dialogue"]["modelId"] for row in result["createdAgents"]] == [
        "model-primary", "model-gpt-reasoning"]
    assert result["team"]["teamSource"] == marker["teamSource"]
    assert [member["memberId"] for member in result["team"]["members"]] == [
        "blueprint-analysis-member", "blueprint-report-member"]
    for agent in result["createdAgents"]:
        member_key = agent["metadata"]["teamBlueprintMemberKey"]
        assert agent["metadata"]["teamBlueprintInstantiation"] == {**marker, "memberKey": member_key}
        assert result["configFingerprints"][member_key] == digest(
            gateway.native.agents.compiled(agent["agentId"], agent["directSessionId"]))
    saved = deepcopy(progress)
    assert gateway.recover(parameters, marker, progress) == result
    assert progress == saved
    assert receipts[0]["members"]["analysis"] == {"status": "creating"}
    assert receipts[-1]["team"]["status"] == "verified"


def test_blueprint_partial_agent_blocks_new_native_creations(blueprint_env, monkeypatch):
    env, gateway, parameters, marker = blueprint_env
    progress = {}

    def reject_session(**kwargs):
        raise OSError("native session not created")

    monkeypatch.setattr(env["sessions"], "create_chat_session", reject_session)
    with pytest.raises(OSError, match="not created"):
        gateway.materialize(parameters, marker, progress, lambda: None)
    agents_before = _registry_members(env)
    assert len(agents_before) == 1 and not agents_before[0]["directSessionId"]
    assert gateway.recover(parameters, marker, progress) is None
    assert not gateway.can_resume(parameters, marker, progress)
    with pytest.raises(ManagementError, match="OPERATION_UNCONFIRMED"):
        gateway.materialize(parameters, marker, progress, lambda: pytest.fail("must not checkpoint"))
    assert _registry_members(env) == agents_before


def test_blueprint_lost_team_ack_recovers_without_invoking_native_create_again(blueprint_env, monkeypatch):
    from core.web.services import team_service

    _, gateway, parameters, marker = blueprint_env
    create = team_service.create_team
    calls = []
    progress = {}

    def lose_ack(**kwargs):
        calls.append(kwargs["team_source"])
        create(**kwargs)
        raise OSError("ack lost after Team commit")

    monkeypatch.setattr(team_service, "create_team", lose_ack)
    with pytest.raises(OSError, match="Team commit"):
        gateway.materialize(parameters, marker, progress, lambda: None)
    assert progress["team"] == {"status": "creating"}
    recovered = gateway.recover(parameters, marker, progress)
    assert recovered and gateway.can_resume(parameters, marker, progress)
    assert progress["team"] == {"status": "creating"}
    result = gateway.materialize(parameters, marker, progress, lambda: None)
    assert calls == [marker["teamSource"]] and result == recovered


def test_blueprint_later_unavailable_model_or_tool_leaves_zero_writes(blueprint_env, monkeypatch):
    from core.web.services import tool_registry_service

    env, gateway, parameters, marker = blueprint_env
    progress = {}
    changed = deepcopy(parameters)
    changed["blueprint"]["members"][1]["model_id"] = "missing"
    with pytest.raises(ManagementError, match="MODEL_UNAVAILABLE"):
        gateway.materialize(changed, {**marker, "requestFingerprint": digest(changed)}, progress,
                            lambda: pytest.fail("must not checkpoint"))
    registry = tool_registry_service.get_existing_tool_registry

    def one_tool_disabled(snapshot):
        result = registry(snapshot)
        for row in result["tools"]:
            if row["name"] == "write_file_tool":
                row["enabled"] = False
        return result

    monkeypatch.setattr(tool_registry_service, "get_existing_tool_registry", one_tool_disabled)
    with pytest.raises(ManagementError, match="INVALID_INPUT"):
        gateway.materialize(parameters, marker, progress, lambda: pytest.fail("must not checkpoint"))
    assert not progress and not _registry_members(env)


def test_blueprint_unavailable_conversation_store_cannot_resume(blueprint_env, monkeypatch):
    env, gateway, parameters, marker = blueprint_env
    monkeypatch.setattr(gateway.native.agents, "_control_store", lambda: None)
    assert not gateway.can_resume(parameters, marker, {})
    assert gateway.recover(parameters, marker, {}) is None
    with pytest.raises(ManagementError, match="OPERATION_UNCONFIRMED"):
        gateway.materialize(parameters, marker, {}, lambda: pytest.fail("must not checkpoint"))
    assert not _registry_members(env)


def test_blueprint_changed_plan_or_config_cannot_resume(blueprint_env):
    env, gateway, parameters, marker = blueprint_env
    progress = {}
    result = gateway.materialize(parameters, marker, progress, lambda: None)
    changed = deepcopy(parameters)
    changed["blueprint"]["members"][0]["mission"] = "Changed after creation."
    assert not gateway.can_resume(changed, marker, progress)
    assert gateway.recover(changed, marker, progress) is None
    directory = env["directory"]
    directory.update_agent_instance(result["createdAgents"][0]["agentId"], permission_preset="full_access")
    agents_before = _registry_members(env)
    assert not gateway.can_resume(parameters, marker, progress)
    assert gateway.recover(parameters, marker, progress) is None
    with pytest.raises(ManagementError, match="OPERATION_UNCONFIRMED"):
        gateway.materialize(parameters, marker, progress, lambda: pytest.fail("must not checkpoint"))
    assert _registry_members(env) == agents_before


def test_blueprint_partial_team_queries_leave_native_authorities_unchanged(blueprint_env, monkeypatch):
    from core.web.services import team_service

    env, gateway, parameters, marker = blueprint_env
    progress = {}
    # The native owner has already written its Team roster and canvas before
    # reaching room creation. Recovery must not call the reconciling Team getter.
    def lose_room_create(_team):
        raise OSError("room creation interrupted")

    monkeypatch.setattr(team_service, "_ensure_team_chat_room_link", lose_room_create)
    with pytest.raises(OSError, match="room creation interrupted"):
        gateway.materialize(parameters, marker, progress, lambda: None)
    assert progress["team"] == {"status": "creating"}
    assert len(_registry_members(env)) == 2
    index = team_service._teams_index_path(seed=False)
    team_id = team_service._read_json(index)["teams"][0]["teamId"]
    canvas = index.parent / team_id / "canvas.json"
    authorities = (index, canvas, env["directory"].registry_path())
    before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in authorities]
    record_before = deepcopy(progress)
    assert not gateway.can_resume(parameters, marker, progress)
    assert gateway.recover(parameters, marker, progress) is None
    with pytest.raises(ManagementError, match="OPERATION_UNCONFIRMED"):
        gateway.materialize(parameters, marker, progress, lambda: pytest.fail("must not checkpoint"))
    assert progress == record_before
    assert [(path.read_bytes(), path.stat().st_mtime_ns) for path in authorities] == before


def test_blueprint_changed_capability_recipe_cannot_resume(blueprint_env, monkeypatch):
    from core.web.services.external_management import team_blueprint_native

    _, gateway, parameters, marker = blueprint_env
    progress = {}
    gateway.materialize(parameters, marker, progress, lambda: None)
    configure = team_blueprint_native.member_configuration

    def changed_configuration(member):
        configuration = configure(member)
        configuration["tool_policy"]["maxCallsPerTurn"] += 1
        return configuration

    monkeypatch.setattr(team_blueprint_native, "member_configuration", changed_configuration)
    assert not gateway.can_resume(parameters, marker, progress)
    assert gateway.recover(parameters, marker, progress) is None


def test_blueprint_intents_admits_real_native_run_with_frozen_member_configs(blueprint_env, monkeypatch):
    from core.web.services.external_management.team import TeamOwner
    from core.web.services.external_management.team_blueprint import BlueprintIntents
    from core.web.services.team_workflow.generic import runtime, service, store

    env, gateway, parameters, _ = blueprint_env
    wakes = []
    monkeypatch.setattr(runtime, "_ADMITTING", True)
    monkeypatch.setattr(service, "_wake", lambda: wakes.append(True))
    intents = BlueprintIntents(TeamOwner("owner", {"projectId": "test", "instanceId": "test"},
                                       "test-authority", env["root"] / "management"), gateway.native)
    result = intents.run("single-request", parameters)
    assert result["verified"] and result["phase"] == "started", result
    run = result["teamRun"]
    flow = store.read(store.path(run["teamId"], "flows", run["flowId"]))
    receipt = store.read(store.path(run["teamId"], "runs", run["runId"]))
    agents = _registry_members(env)
    assert [step["id"] for step in flow["steps"]] == ["analysis", "report"]
    assert len(agents) == len(flow["steps"]) == 2
    for step, agent in zip(flow["steps"], agents, strict=True):
        assert step["owner"] == agent["agentId"]
        assert step["expectedAgentConfigHash"] == digest(
            gateway.native.agents.compiled(agent["agentId"], agent["directSessionId"]))
    assert receipt["flow"]["steps"] == flow["steps"]
    assert receipt["values"] == {"goal": parameters["goal"]}
    assert len(wakes) == 1
    assert intents.run("single-request", parameters)["teamRun"]["runId"] == run["runId"]
    assert len(wakes) == 1 and len(_registry_members(env)) == 2
