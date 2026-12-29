"""Real Ledger, command, graph and CPU adapter coverage for local experiments."""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from core.research.workflow import experiment_definition as experiment
from core.research.workflow.contracts import (
    ActorRef,
    CommandRequest,
    WorkflowCommandKind,
)
from core.web.services.team_workflow.research_runtime import (
    local_experiment,
    run_creation,
)
from core.web.services.team_workflow.research_runtime.command_service import (
    TeamScopeMismatchError,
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

TEAM = "isolated-experiment-team"
ACTOR = "isolated-operator"


def _runtime(root: Path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(root / "data"))
    monkeypatch.setenv("VIBELUTION_PROJECTS_HOME", str(root / "projects"))
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(root / "config" / "config.toml"))
    monkeypatch.setenv("VIBELUTION_CONFIG_HOME", str(root / "config"))
    monkeypatch.setenv("VIBELUTION_RESEARCH_WORKFLOW_DATA_ROOT", str(root))
    root.mkdir(parents=True, exist_ok=True)
    return build_workflow_runtime(root / "workflow-ledger.sqlite")


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    with closing(_runtime(tmp_path, monkeypatch)) as value:
        yield value


def _launch(*, team_id=TEAM, repetitions=128):
    return local_experiment.start_experiment(
        team_id=team_id,
        project_id="isolated-project",
        experiment_id="compression-test",
        idempotency_key="roundtrip",
        repetitions=repetitions,
    )["runId"]


def _start(**kwargs):
    with server_operator_scope(ACTOR, roles=("operator",)):
        return _launch(**kwargs)


def _command(runtime, run_id, kind, *, node_id="", team_id=TEAM):
    run = runtime.store.get_run(run_id)
    with server_operator_scope(ACTOR, roles=("operator",)):
        return runtime.command_service.submit(CommandRequest(
            command_id=f"test-{kind.value}",
            run_id=run_id,
            team_id=team_id,
            command=kind,
            node_id=node_id,
            expected_run_version=run.run_version,
            idempotency_key=f"test-{kind.value}",
            payload={},
            requested_by=ActorRef("user", ACTOR),
            requested_at_ms=run.updated_at_ms,
        ))


def _drain(runtime):
    for _ in range(24):
        if not runtime.claim_and_run_one():
            return
    pytest.fail("Experiment dispatch did not drain")


def _result(run_id, team_id=TEAM):
    return local_experiment.get_experiment_result(team_id=team_id, run_id=run_id)


def _assert_result(run_id):
    snapshot = get_query_service().get_snapshot(team_id=TEAM, run_id=run_id)
    assert snapshot.run.status == "succeeded"
    assert snapshot.artifact_summary["materializedCount"] == 2
    assert set(snapshot.artifact_summary["kinds"]) == {"experiment_output", "experiment_result"}
    result = _result(run_id)
    assert result["verified"] is True
    expected = b"sample,group,value\nalpha,test,13\nbeta,control,21\n" * 128
    assert result["inputBytes"] == result["decodedBytes"] == len(expected)
    assert result["inputSha256"] == result["decodedSha256"] == hashlib.sha256(expected).hexdigest()
    assert 0 < result["compressedBytes"] < result["inputBytes"]
    assert result["canonicalRef"].startswith(f"experiment_result://{TEAM}/{run_id}/")


def test_concurrent_launch_pause_resume_result_and_team_isolation(runtime):
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, replay = list(pool.map(lambda _: _start(), range(2)))
    run_id = first
    assert replay == run_id
    with pytest.raises(ResearchWorkflowError) as error:
        _start(repetitions=129)
    assert error.value.code == "idempotency_conflict"

    other_team = "isolated-other-team"
    other_id = _start(team_id=other_team)
    assert other_id != run_id
    query = get_query_service()
    assert [run["runId"] for run in query.list_runs(team_id=TEAM, workflow_id=experiment.WORKFLOW_ID)["runs"]] == [run_id]
    assert [run["runId"] for run in query.list_runs(team_id=other_team, workflow_id=experiment.WORKFLOW_ID)["runs"]] == [other_id]
    assert query.list_runs(team_id=TEAM, workflow_id="kaggle-offline")["runs"] == []
    with pytest.raises(ResearchWorkflowError, match="team scope"):
        _result(run_id, other_team)

    assert runtime.graph_worker.run_once(limit=1) == 1
    with pytest.raises(TeamScopeMismatchError):
        _command(runtime, run_id, WorkflowCommandKind.PAUSE_RUN, team_id=other_team)
    assert _command(runtime, run_id, WorkflowCommandKind.PAUSE_RUN).status == "accepted"
    _drain(runtime)
    assert runtime.store.get_run(run_id).status == "paused"
    assert runtime.store.latest_attempt(run_id, experiment.VERIFY) is None
    assert _result(run_id) is None
    assert _command(runtime, run_id, WorkflowCommandKind.RESUME_RUN).status == "accepted"
    _drain(runtime)
    _assert_result(run_id)
    with pytest.raises(ResearchWorkflowError, match="team scope"):
        _result(run_id, other_team)
    assert len(runtime.store.list_attempts(run_id)) == 2
    events = [event.event_type for event in runtime.store.list_events(run_id)]
    assert events.count("run_created") == events.count("run_succeeded") == 1
    assert events.count("command_accepted") == 3


def test_verification_failure_and_operator_retry(runtime, monkeypatch):
    run_id = _start()
    with monkeypatch.context() as injected:
        def fail_decode():
            raise OSError("isolated transient decoder failure")

        injected.setattr(local_experiment.zlib, "decompressobj", fail_decode)
        _drain(runtime)

    assert runtime.store.get_run(run_id).status == "blocked"
    failed = runtime.store.latest_attempt(run_id, experiment.VERIFY)
    assert failed.status == "failed"
    assert _result(run_id) is None
    assert _command(
        runtime, run_id, WorkflowCommandKind.RETRY_NODE, node_id=experiment.VERIFY,
    ).status == "accepted"
    _drain(runtime)
    _assert_result(run_id)
    verify_attempts = [row for row in runtime.store.list_attempts(run_id) if row.node_id == experiment.VERIFY]
    assert [row.status for row in verify_attempts] == ["stale", "succeeded"]
    assert runtime.store.latest_attempt(run_id, experiment.EXECUTE).attempt == 1


def test_verifier_refuses_valid_stream_with_the_wrong_data(runtime, monkeypatch):
    run_id = _start()
    compress = zlib.compress

    def substitute(data, *, level):
        return compress(b"x" * len(data), level=level)

    monkeypatch.setattr(local_experiment.zlib, "compress", substitute)
    _drain(runtime)
    assert runtime.store.latest_attempt(run_id, experiment.EXECUTE).status == "succeeded"
    assert runtime.store.latest_attempt(run_id, experiment.VERIFY).status == "failed"
    assert runtime.store.get_run(run_id).status == "blocked"
    assert _result(run_id) is None
    receipts = runtime.store.read(lambda repo: repo.list_artifact_receipts_for_run(run_id))
    assert [row[4] for row in receipts] == [experiment.OUTPUT_KIND]


def test_start_denies_unprivileged_or_unknown_inputs(runtime):
    with pytest.raises(PermissionError):
        _launch()
    with server_operator_scope(ACTOR, roles=("viewer",)), pytest.raises(PermissionError):
        _launch()
    with pytest.raises(ValueError, match="repetitions"):
        _start(repetitions=1025)

    payload = experiment.experiment_input(
        team_id=TEAM, project_id="isolated-project", experiment_id="compression-test",
        repetitions=128, operator_id=ACTOR,
    )
    with server_operator_scope(ACTOR, roles=("operator",)):
        unknown = replace(experiment.experiment_definition(), schemaVersion="99.0.0")
        with pytest.raises(ResearchWorkflowError, match="Unsupported experiment definition"):
            run_creation.create_run(
                experiment.WORKFLOW_ID, run_input=payload, idempotency_key="unknown",
                workflow_definition=unknown,
            )
        with pytest.raises(ResearchWorkflowError, match="Invalid local experiment definition or scope"):
            run_creation.create_run(
                experiment.WORKFLOW_ID,
                run_input={**payload, "teamId": "unexpected-team"},
                idempotency_key="wrong-scope",
            )
    assert get_query_service().list_runs(team_id=TEAM, workflow_id=experiment.WORKFLOW_ID)["runs"] == []


@pytest.mark.parametrize("field", ["input_snapshot_json", "workflow_version_id"])
def test_tampered_run_cannot_dispatch(runtime, field):
    run_id = _start()
    run = runtime.store.get_run(run_id)
    if field == "input_snapshot_json":
        raw = json.loads(run.input_snapshot_json)
        raw["researchObjectiveContract"]["repetitions"] = 1
        value = json.dumps(raw)
    else:
        value = "wv-unknown"
    runtime.store.submit(
        lambda uow: uow.repository.execute(
            f"UPDATE workflow_runs SET {field} = ? WHERE run_id = ?", (value, run_id),
        ),
        force_flush=True,
    ).result(timeout=5)
    readiness = runtime.readiness.evaluate(
        team_id=TEAM, run_id=run_id, node_id=experiment.EXECUTE,
        context=runtime.readiness_context, use_cache=False,
    )
    assert not readiness.ready
    _drain(runtime)
    assert runtime.store.get_run(run_id).status != "succeeded"
    assert runtime.store.read(lambda repo: repo.list_artifact_receipts_for_run(run_id)) == []


def _cold_phase(root: Path, restart: bool):
    with pytest.MonkeyPatch.context() as env, closing(_runtime(root, env)) as runtime:
        run_id = _start()
        if not restart:
            assert runtime.claim_and_run_one()
            assert runtime.claim_and_run_one()
            assert runtime.store.latest_attempt(run_id, experiment.EXECUTE).status == "succeeded"
            assert runtime.store.latest_attempt(run_id, experiment.VERIFY) is None
            checkpoint = runtime.coordinator.snapshot(run_id, experiment.VERSION_ID)
            (root / "checkpoint-id").write_text(checkpoint["checkpointId"], encoding="ascii")
        else:
            checkpoint = runtime.coordinator.snapshot(run_id, experiment.VERSION_ID)
            assert checkpoint["checkpointId"] == (root / "checkpoint-id").read_text(encoding="ascii")
            _drain(runtime)
            _assert_result(run_id)
            assert len(runtime.store.list_attempts(run_id)) == 2
            assert runtime.store.latest_attempt(run_id, experiment.EXECUTE).attempt == 1


def test_cold_restart_with_pending_verification(tmp_path):
    for restart in (False, True):
        process = multiprocessing.get_context("spawn").Process(
            target=_cold_phase, args=(tmp_path, restart),
        )
        process.start()
        process.join(45)
        if process.is_alive():
            process.kill()
            process.join()
            pytest.fail(f"Local experiment cold phase timed out (restart={restart})")
        assert process.exitcode == 0
