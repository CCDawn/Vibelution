"""Exercise the formal round through real isolated Ledger and outbox workers."""

from __future__ import annotations

import sys
import time
from contextlib import closing
from types import ModuleType

import pytest

from core.research.workflow import autonomous_round_definition as definition
from core.research.workflow.contracts import (
    ActorRef,
    CommandRequest,
    WorkflowCommandKind,
)
from core.research.workflow.contracts._canonical import sha256_hex
from core.web.services.team_workflow.research_runtime import autonomous_round as rounds
from core.web.services.team_workflow.research_runtime import run_creation
from core.web.services.team_workflow.research_runtime.command_service import (
    CommandForbiddenError,
)
from core.web.services.team_workflow.research_runtime.errors import (
    ResearchWorkflowError,
)
from core.web.services.team_workflow.research_runtime.formal_read_runtime import (
    get_query_service,
)
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    server_operator_scope,
)
from core.web.services.team_workflow.research_runtime.runtime_factory import (
    build_workflow_runtime,
)

TEAM = "round-test-team"
INPUT = {"team_id": TEAM, "project_id": "ar-test-project", "round_number": 1, "plan_hash": "a" * 64}
FORMAL_MODULE = "core.web.services.team_workflow.autonomous.formal"


@pytest.fixture
def isolated_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("VIBELUTION_PROJECTS_HOME", str(tmp_path / "projects"))
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(tmp_path / "config" / "config.toml"))
    monkeypatch.setenv("VIBELUTION_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("VIBELUTION_RESEARCH_WORKFLOW_DATA_ROOT", str(tmp_path))
    clock = [int(time.time() * 1000)]
    with closing(build_workflow_runtime(tmp_path / "workflow-ledger.sqlite", clock=lambda: clock[0])) as runtime:
        monkeypatch.setattr(runtime.graph_worker, "_now", lambda: clock[0])
        monkeypatch.setattr(runtime.adapter_worker, "_now", lambda: clock[0])
        yield runtime, clock


@pytest.fixture
def domain(monkeypatch):
    module = ModuleType(FORMAL_MODULE)
    module.advanced = []
    module.verified = []
    module.wait = False
    module.invalid = False

    def advance_stage(**scope):
        assert {field: scope[field] for field in INPUT} == INPUT
        assert scope["run_id"] == rounds.round_id(**INPUT)
        module.advanced.append(scope["stage"])
        if module.wait and scope["stage"] == "plan" and module.advanced.count("plan") == 1:
            return None
        return sha256_hex(scope)

    def stage_receipt(**scope):
        module.verified.append(scope["stage"])
        return "invalid" if module.invalid and scope["stage"] == "challenge" else sha256_hex(scope)

    module.advance_stage = advance_stage
    module.stage_receipt = stage_receipt
    monkeypatch.setitem(sys.modules, FORMAL_MODULE, module)
    return module


def _drain(runtime):
    for _ in range(80):
        if not runtime.claim_and_run_one():
            return
    pytest.fail("Autonomous round dispatch did not drain")


def test_formal_round_replays_and_requeues_same_attempt(isolated_runtime, domain):
    runtime, clock = isolated_runtime
    domain.wait = True
    run_id = rounds.round_id(**INPUT)
    assert rounds.round_status(TEAM, run_id) == ""
    assert rounds.start_round(**INPUT) == rounds.start_round(**INPUT) == run_id
    assert rounds.round_id(**{**INPUT, "plan_hash": "b" * 64}) == run_id
    with pytest.raises(ResearchWorkflowError) as conflict:
        rounds.start_round(**{**INPUT, "plan_hash": "b" * 64})
    assert conflict.value.code == "idempotency_conflict"
    assert rounds.round_id(**{**INPUT, "team_id": "other-team"}) != run_id
    assert rounds.round_status("other-team", run_id) == ""

    _drain(runtime)
    assert domain.advanced == ["plan"]
    attempt = runtime.store.latest_attempt(run_id, "plan")
    waiting = next(
        row for row in runtime.store.list_pending_outbox(run_id) if row.action_kind == "adapter_dispatch"
    )
    assert waiting.available_at_ms == clock[0] + 1000
    assert waiting.attempt_count == 0
    assert attempt.status == "dispatching"

    clock[0] += 999
    _drain(runtime)
    assert domain.advanced == ["plan"]
    clock[0] += 1
    _drain(runtime)
    assert domain.advanced == ["plan", *definition.STAGES]
    assert domain.verified == list(definition.STAGES)
    assert rounds.round_status(TEAM, run_id) == "succeeded"
    assert rounds.start_round(**INPUT) == run_id
    attempts = runtime.store.list_attempts(run_id)
    assert sorted(row.node_id for row in attempts) == sorted(definition.STAGES)
    assert all(row.status == "succeeded" and row.attempt == 1 for row in attempts)
    assert runtime.store.latest_attempt(run_id, "plan").node_run_id == attempt.node_run_id
    snapshot = get_query_service().get_snapshot(team_id=TEAM, run_id=run_id)
    assert snapshot.artifact_summary["materializedCount"] == 7


def test_readback_failure_retries_current_node(isolated_runtime, domain):
    runtime, _ = isolated_runtime
    domain.invalid = True
    run_id = rounds.start_round(**INPUT)
    _drain(runtime)
    assert rounds.round_status(TEAM, run_id) == "blocked"
    assert runtime.store.latest_attempt(run_id, "allocate") is None

    domain.invalid = False
    rounds.retry_round(TEAM, run_id)
    _drain(runtime)
    assert rounds.round_status(TEAM, run_id) == "succeeded"
    assert domain.advanced == ["plan", "propose", "challenge", *definition.STAGES[2:]]
    assert runtime.store.latest_attempt(run_id, "challenge").attempt == 2


def test_created_run_can_restart_and_public_commands_cannot_launch(isolated_runtime, domain, monkeypatch):
    runtime, _ = isolated_runtime
    run_id = rounds.round_id(**INPUT)
    inputs = definition.round_input(**INPUT)
    with server_operator_scope("operator-id", roles=("operator",)), pytest.raises(PermissionError):
        run_creation.create_run(definition.WORKFLOW_ID, run_input=inputs, idempotency_key="forged")

    with monkeypatch.context() as fault:
        def fail_submit():
            raise RuntimeError("isolated crash after run creation")

        fault.setattr(rounds, "get_command_service", fail_submit)
        with pytest.raises(RuntimeError, match="after run creation"):
            rounds.start_round(**INPUT)

    assert rounds.round_status(TEAM, run_id) == "created"
    assert runtime.store.latest_attempt(run_id, "plan") is None
    with server_operator_scope("operator-id", roles=("operator",)), pytest.raises(CommandForbiddenError):
        runtime.command_service.submit(CommandRequest(
            command_id="fake-start",
            run_id=run_id,
            team_id=TEAM,
            command=WorkflowCommandKind.START_NODE,
            node_id="plan",
            expected_run_version=1,
            idempotency_key="fake-start",
            payload={},
            requested_by=ActorRef("system", definition.INTERNAL_ACTOR),
            requested_at_ms=0,
        ))
    assert rounds.start_round(**INPUT) == run_id
    _drain(runtime)
    assert rounds.round_status(TEAM, run_id) == "succeeded"
    assert [event.event_type for event in runtime.store.list_events(run_id)].count("run_created") == 1


def test_retry_resumes_pause_and_cancel_stops_pending_work(isolated_runtime, domain):
    from core.web.services.team_workflow.research_runtime.dispatch_governance import (
        _commit_pause,
    )

    runtime, clock = isolated_runtime
    run_id = rounds.start_round(**INPUT)
    assert runtime.graph_worker.run_once(limit=1) == 1
    run = runtime.store.get_run(run_id)
    assert runtime.store.submit(
        lambda uow: _commit_pause(
            uow.repository, run=run, problem={"code": "isolated-deadlock-pause"},
            now_ms=clock[0], actor_id="test", actor_type="system",
        ), force_flush=True,
    ).result(timeout=5)
    assert rounds.round_status(TEAM, run_id) == "paused"
    assert rounds.retry_round(TEAM, run_id) == "running"
    assert rounds.cancel_round("other-team", run_id) == ""
    assert rounds.cancel_round(TEAM, run_id) == "cancelled"
    assert rounds.cancel_round(TEAM, run_id) == "cancelled"
    _drain(runtime)
    assert domain.advanced == []
    assert rounds.round_status(TEAM, run_id) == "cancelled"
