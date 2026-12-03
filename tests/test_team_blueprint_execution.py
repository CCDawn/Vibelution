"""Original intent admission, recovery, execution pins and final Journal lineage."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from core.assistant_runtime.actions import AuthorizationStatus
from core.assistant_runtime.management_scopes import plan_project_scopes
from core.web.services.external_management import team_blueprint
from core.web.services.external_management.contracts import EXPLICIT_UPGRADE_SCOPES, TeamRun
from core.web.services.external_management.service import ManagementError, ManagementService
from core.web.services.external_management.store import digest
from core.web.services.team_workflow import one_shot
from core.web.services.team_workflow.generic import native, service as workflows
from core.web.services.team_workflow.generic.models import Step
from core.web.services.team_workflow.research_runtime.operator_authorization import server_operator_scope
from tests.test_external_management_team import BINDING, env
from tests.test_external_management_team_result import result_env, read
from tests.test_configured_agent_creation import configured_env  # noqa: F401


def parameters():
    return TeamRun(name="Research", goal="Compare evidence and deliver the conclusion", blueprint={"version": 1,
        "members": [{"member_key": key, "display_name": key, "role": key, "mission": mission,
                     "model_id": model, "capability_preset": preset}
                    for key, mission, model, preset in [
                        ("research", "Find traceable evidence", "model-research", "research_v1"),
                        ("deliver", "Check counterevidence and deliver", "model-review", "analysis_v1")]]}).model_dump()


def upgrade(env):
    scopes = env.service._authorize(*env.args, "teams:run")["scopes"]
    with server_operator_scope("operator-test", roles=("operator",)):
        env.service.invoke(*env.args, "authorization_upgrade", {"request_id": "upgrade-blueprint",
            "expected_binding": BINDING, "parameters": {"expected_scopes": sorted(scopes), "add_scopes": ["teams:run:blueprint"]}})


@pytest.fixture
def blueprint_env(env, monkeypatch):
    progress = {"calls": [], "made": None, "lose_ack": False, "ambiguous": False}

    class Gateway:
        def __init__(self, native):
            pass

        def validate(self, plan):
            if progress.get("unavailable"):
                raise ManagementError("MODEL_UNAVAILABLE", 422)

        def recover(self, plan, marker, stages):
            return deepcopy(progress["made"])

        def can_resume(self, plan, marker, stages):
            return not progress["ambiguous"]

        def materialize(self, plan, marker, stages, checkpoint):
            assert not progress["made"]
            progress["calls"].append("materialize")
            stages["intent"] = "creating"
            checkpoint()
            actors = [{"agentId": "agent-" + m["member_key"], "metadata": {"teamBlueprintMemberKey": m["member_key"]}}
                      for m in plan["blueprint"]["members"]]
            team = {"teamId": "team-1", "status": "active", "teamSource": marker["teamSource"],
                    "members": [{"agentId": a["agentId"]} for a in actors]}
            env.teams["team-1"] = team
            progress["made"] = {"team": team, "createdAgents": actors,
                                "configFingerprints": {m["member_key"]: digest(m) for m in plan["blueprint"]["members"]}}
            if progress["lose_ack"]:
                raise OSError("lost native acknowledgement")

    monkeypatch.setattr(team_blueprint, "BlueprintGateway", Gateway)
    env.payload["parameters"] = parameters()
    env.progress = progress
    return env


def invoke(env):
    return env.service.invoke(*env.args, "team_run", env.payload)


def test_new_scope_is_explicit_and_denied_before_any_native_effect(blueprint_env):
    c = blueprint_env
    assert "teams:run:blueprint" in EXPLICIT_UPGRADE_SCOPES
    with pytest.raises(ManagementError, match="SCOPE_DENIED"):
        invoke(c)
    assert c.progress["calls"] == [] and not (c.root / "management/team-requests").exists()
    assert plan_project_scopes(["team_run"])["team_run"] == ["teams:run"]
    assert plan_project_scopes(["team_run"], {"team_run": "blueprint"})["team_run"] == ["teams:run", "teams:run:blueprint"]
    with pytest.raises(ValidationError):
        AuthorizationStatus(project_id="project", actions=[], action_variants={"team_run": "blueprint"})


def test_concurrent_blueprint_and_backend_restart_keep_one_original_run(blueprint_env):
    c = blueprint_env
    upgrade(c)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: invoke(c), range(4)))
    assert all(r["verified"] for r in results)
    assert len({r["teamRun"]["runId"] for r in results}) == 1
    assert c.progress["calls"] == ["materialize"]
    restarted = ManagementService(c.root / "management", identity=c.identity, native=None, teams=c.gateway)
    assert restarted.team_receipt(*c.args, "request-1")["teamRun"]["runId"] == results[0]["teamRun"]["runId"]
    raw = next((c.root / "teams/team-1/generic-workflows/runs").glob("*.json"))
    import json
    steps = json.loads(raw.read_text())["flow"]["steps"]
    assert [s["id"] for s in steps] == ["research", "deliver"]
    assert all(s["expectedAgentConfigHash"] for s in steps)
    c.payload["parameters"]["blueprint"]["members"][0]["model_id"] = "other-model"
    with pytest.raises(ManagementError, match="IDEMPOTENCY_CONFLICT"):
        invoke(c)


def test_lost_creation_ack_read_is_pure_then_original_post_resumes(blueprint_env):
    c = blueprint_env
    upgrade(c)
    c.progress["lose_ack"] = True
    assert invoke(c)["resumeAllowed"] is True
    before = {p: p.read_bytes() for p in c.root.rglob("*") if p.is_file()}
    receipt = c.service.team_receipt(*c.args, "request-1")
    assert receipt["resumeAllowed"] and receipt["phase"] == "materialized"
    assert before == {p: p.read_bytes() for p in c.root.rglob("*") if p.is_file()}
    assert invoke(c)["verified"] and c.progress["calls"] == ["materialize"]


def test_ambiguous_creation_does_not_start_or_recreate(blueprint_env):
    c = blueprint_env
    upgrade(c)
    c.progress["ambiguous"] = True
    assert invoke(c)["resumeAllowed"] is False
    assert invoke(c)["resumeAllowed"] is False
    assert c.progress["calls"] == []


def test_unavailable_model_blocks_original_resume_without_retry_loop(blueprint_env):
    c = blueprint_env
    upgrade(c)
    c.progress["lose_ack"] = True
    assert invoke(c)["resumeAllowed"]
    c.progress["unavailable"] = True
    assert c.service.team_receipt(*c.args, "request-1")["resumeAllowed"] is False
    with pytest.raises(ManagementError, match="MODEL_UNAVAILABLE"):
        invoke(c)
    assert c.progress["calls"] == ["materialize"]


@pytest.mark.parametrize("drift", ["none", "current", "execution_session", "live_registry"])
def test_actual_execution_session_pin_precedes_submit(configured_env, monkeypatch, drift):
    from core.web.services import agent_operation_service as operations
    from core.web.services.external_management.native import NativeAgentGateway
    env = configured_env
    agent = operations.create_configured_agent_with_session(
        display_name="Pinned worker", primary_mode="chat", role_key="configured_worker",
        prompt_template_id="prompt-chat-default", llm_bindings={"dialogue": {"modelId": "model-primary"}},
        tool_policy={"allowedTools": []}, permission_preset="auto_review", source="pin-test")
    gateway = NativeAgentGateway(env["root"])
    config = gateway.compiled(agent["agentId"], agent["directSessionId"])
    assert config
    monkeypatch.setattr(NativeAgentGateway, "current_compiled", lambda *_: {**config, "drift": True} if drift == "current" else config)
    monkeypatch.setattr(NativeAgentGateway, "compiled", lambda *_: {**config, "drift": True} if drift == "execution_session" else config)
    calls = []
    monkeypatch.setattr(native, "_submit", lambda attempt, prompt, **kwargs: calls.append(attempt["sessionId"]) or "turn-1")
    attempt = {"agentId": agent["agentId"], "sessionId": agent["directSessionId"], "key": "original-pin-key"}
    if drift == "live_registry":
        env["directory"].update_agent_instance(agent["agentId"], permission_preset="full_access")
    if drift == "none":
        assert native.submit_pinned(attempt, "goal", digest(config)) == "turn-1"
        assert calls == [agent["directSessionId"]]
    else:
        with pytest.raises(native.WorkflowError, match="执行配置"):
            native.submit_pinned(attempt, "goal", digest(config))
        assert calls == []
    assert "expectedAgentConfigHash" not in Step(id="old", label="Old", kind="agent").model_dump(exclude_none=True)


@pytest.mark.parametrize("change", ["none", "prompt", "source"])
def test_pin_recovers_only_exact_original_admission_before_config_checks(configured_env, monkeypatch, change):
    from core.web.services.session import journal_bridge, submit as admission
    from core.web.services.external_management.native import NativeAgentGateway

    attempt = {"agentId": "agent-1", "sessionId": "session-1", "key": "original-key"}
    options = {"content": "original goal", "attachment_ids": None, "references": None,
               "mental_model_enabled": None, "runtime_status_enabled": None, "turn_mode": "",
               "write_intent": None, "message_metadata": None, "message_source": "generic_team_workflow",
               "turn_status_tail": None, "model_selection": None}
    event = SimpleNamespace(turn_id="original-turn", payload={
        "source": "other" if change == "source" else "generic_team_workflow",
        "metadata": {"clientSubmissionFingerprint": admission._session_submission_fingerprint(**options)}})
    monkeypatch.setattr(native, "_detail", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_by_correlation", lambda *_args, **_kwargs: [event])
    monkeypatch.setattr(NativeAgentGateway, "current_compiled", lambda *_: pytest.fail("accepted work must not be repinned"))
    monkeypatch.setattr(native, "_submit", lambda *_args, **_kwargs: pytest.fail("accepted work must not be resubmitted"))
    prompt = "changed goal" if change == "prompt" else "original goal"
    if change == "none":
        assert native.submit_pinned(attempt, prompt, "changed-config") == "original-turn"
    else:
        with pytest.raises((native.WorkflowError, ValueError)):
            native.submit_pinned(attempt, prompt, "changed-config")


def test_non_developer_final_step_reads_original_journal(result_env):
    c = result_env
    record_path = c.intents.store.path("team-requests", c.intents._key("request-1"))
    record = c.intents.store.read(record_path)
    step = c.run["flow"]["steps"][-1]
    step["id"] = "deliver"
    key = "gw-" + workflows.digest([str(c.run_path.resolve()), c.run["id"], "deliver", 1])[:48]
    c.run["attempts"][-1].update(nodeId="deliver", key=key)
    c.runtime["metadata"]["externalTaskId"] = key
    c.events[0]["correlationId"] = key
    record.update(blueprintVersion=1, finalStepId="deliver", flowFingerprint=one_shot._flow_fingerprint(c.run["flow"]))
    c.intents.store.write(record_path, record)
    c.save_run()
    c.save_events()
    assert read(c)["text"] == "Verified result"
    record["finalStepId"] = "wrong"
    c.intents.store.write(record_path, record)
    assert read(c)["status"] == "unavailable"
