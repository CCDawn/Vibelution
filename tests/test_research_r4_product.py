"""R4 acceptance via the real product router, durable control DB and Dawn child."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from config.models import ResearchR3RuntimeConfig, ResearchR4RuntimeConfig
from core.web import lifecycle
from core.web.app import create_app
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.services import research_r3_runtime, team_service
from core.web.services import research_r4_runtime as r4
from core.web.startup_jobs import StartupJobGroup

ACTOR = {"actorId": "test-lead", "role": "research_lead"}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    dawn = Path(os.getenv("VIBELUTION_DAWN_ROOT") or Path.home() / "Desktop" / "Dawn")
    python = Path(
        os.getenv("VIBELUTION_DAWN_PYTHON") or dawn / ".venv-dawn/Scripts/python.exe"
    )
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    team = team_service.create_team(name="R4 product")["teamId"]
    paths = ResearchR3RuntimeConfig(
        data_dir=str(tmp_path / "data"), dawn_root=str(dawn), dawn_python=str(python)
    )
    monkeypatch.setattr(
        research_r3_runtime, "load_research_r3_runtime_config", lambda: paths
    )
    config = ResearchR4RuntimeConfig(enabled=True, team_ids=[team], lease_ttl_ms=3000)
    monkeypatch.setattr(r4, "load_config", lambda: config)
    app = create_app()
    app.state.research_r4 = fleet = r4.ResidentFleet(config)
    client = TestClient(app, headers={CONTROL_TOKEN_HEADER: get_control_token()})
    try:
        yield SimpleNamespace(
            team_id=team,
            fleet=fleet,
            app=app,
            client=client,
            config=config,
            url=f"/api/teams/{team}/research-r4",
            python=python,
        )
    finally:
        fleet.close()
        client.close()


def _wait(env, predicate):
    end = time.monotonic() + 100
    while True:
        response = env.client.get(env.url + "/resident")
        assert response.status_code == 200, response.text
        data = response.json()
        if predicate(data):
            return data
        assert not data["error"] and time.monotonic() < end, data
        time.sleep(0.05)


def _launch(env, **options):
    response = env.client.post(
        env.url + "/resident/start", json={"actor": ACTOR, **options}
    )
    assert response.status_code == 202, response.text
    return response.json()["leaseEpoch"]


def test_product_denies_unconfigured_team_invalid_actor_and_launch_overrides(env):
    assert env.client.get("/api/teams/other/research-r4/resident").status_code == 403
    url = env.url + "/resident/start"
    actor = {**ACTOR, "role": "executor"}
    assert env.client.post(url, json={"actor": actor}).status_code == 403
    for field in (
        {"maxEvents": 0},
        {"maxEvents": True},
        {"workspace": "../"},
        {"device": "cuda"},
    ):
        assert env.client.post(url, json={"actor": ACTOR, **field}).status_code == 422
    env.app.state.research_r4 = None
    assert env.client.get(env.url + "/resident").status_code == 503


def test_real_dawn_fixture_reopen_and_fenced_stop(env):
    if not env.python.is_file():
        pytest.skip("Dawn environment unavailable")
    first = _launch(env, maxEvents=2)
    assert (
        env.client.post(env.url + "/resident/start", json={"actor": ACTOR}).status_code
        == 409
    )
    data = _wait(env, lambda row: not row["running"])
    assert data["phase"] == "max_events", data
    assert data["syntheticFixture"] and not data["realLing"]
    assert data["acknowledged"] == 2 and data["leaseEpoch"] is None
    assert data["runtime"]["desired_matches_loaded"]
    env.fleet.close()
    env.app.state.research_r4 = fresh = r4.ResidentFleet(env.config)
    try:
        epoch = _launch(env)
        assert epoch > first
        stop_url = env.url + "/resident/stop"
        assert (
            env.client.post(
                stop_url, json={"actor": ACTOR, "leaseEpoch": first}
            ).status_code
            == 409
        )
        _wait(env, lambda row: row["acknowledged"] >= 3)
        assert (
            env.client.post(
                stop_url, json={"actor": ACTOR, "leaseEpoch": epoch}
            ).status_code
            == 202
        )
        stopped = _wait(env, lambda row: not row["running"])
        assert stopped["leaseEpoch"] is None and not stopped["error"], stopped
        rows = env.client.get(env.url + "/observations?after=1&limit=2").json()
        assert [item["local_sequence"] for item in rows["observations"]] == [2, 3]
        metrics = env.client.get(env.url + "/telemetry").json()
        assert sum(m["ticks"] for m in metrics) == stopped["acknowledged"]
        assert env.client.get(env.url + "/history").json()
        for endpoint in ("sleep-requests", "checkpoints"):
            assert env.client.get(env.url + "/" + endpoint).json() == []
    finally:
        fresh.close()


def test_projection_failure_replay_is_idempotent(env, monkeypatch):
    team = env.fleet.team(env.team_id)
    service = team.service
    lease = service.acquire_lease(**team.stream, ttl_ms=5000)
    team.phase = "starting"
    event = {
        "local_sequence": 1,
        "kind": "wake",
        "event_id": "one",
        "session_revision": 1,
        "neural_state_sha256": "a" * 64,
        "parameter_epoch": 0,
        "completed_reads": 1,
        "sleep_requested": False,
        "result_status": "success",
        "neural_advanced": True,
        "recovery_step": False,
        "dawn_receipt_sha256": "b" * 64,
        "timestamp": "2026-12-23T01:23:45.123Z",
    }

    def fail(**kwargs):
        raise OSError("crash after telemetry")

    with monkeypatch.context() as patch:
        patch.setattr(service, "acknowledge_observations", fail)
        with pytest.raises(OSError):
            team._observe(
                {**team.stream, "fencing_epoch": lease.fencing_epoch},
                {**event, "activity": "live"},
            )
    service.release_lease(**team.stream, fencing_epoch=lease.fencing_epoch)
    new = service.acquire_lease(**team.stream, ttl_ms=5000)
    team._observe({**team.stream, "fencing_epoch": new.fencing_epoch}, event)
    assert service.get_ack_cursor(**team.stream).acked_sequence == 1
    assert service.query_telemetry(**team.key)[0].ticks == 1
    service.release_lease(**team.stream, fencing_epoch=new.fencing_epoch)
    # The DB cursor exists but the journal was lost. Never bootstrap over it.
    assert (
        env.client.post(env.url + "/resident/start", json={"actor": ACTOR}).status_code
        == 409
    )
    assert service.get_active_lease(**team.key) is None


def test_lease_loss_stops_process_without_releasing_successor(env, monkeypatch):
    team = env.fleet.team(env.team_id)
    started = threading.Event()

    def block(*args, stop_event, **kwargs):
        started.set()
        assert stop_event.wait(8)
        return SimpleNamespace(status="stop_requested", sleep_request=None)

    monkeypatch.setattr(team.supervisor, "run", block)
    old = _launch(env)
    assert started.wait(3)
    team.service.release_lease(**team.stream, fencing_epoch=old)
    other = team.service.acquire_lease(**team.key, holder_id="successor", ttl_ms=30000)
    team.thread.join(5)
    assert not team.running() and team.phase == "failed"
    assert team.service.get_active_lease(**team.key).lease_id == other.lease_id


def test_lifecycle_job_releases_lease_on_shutdown(env, monkeypatch):
    started = threading.Event()

    def block(*args, stop_event, **kwargs):
        started.set()
        assert stop_event.wait(8)
        return SimpleNamespace(status="stop_requested", sleep_request=None)

    monkeypatch.setattr(r4.DawnResidentSupervisor, "run", block)
    env.app.state.research_r4 = None

    async def exercise():
        group = StartupJobGroup()
        task = group.start_thread(
            "r4",
            lifecycle._start_research_r4_runtime,
            env.app,
            stop_keyword="should_stop",
        )
        try:
            for _ in range(100):
                if env.app.state.research_r4 is not None:
                    break
                await asyncio.sleep(0.01)
            _launch(env)
            assert started.wait(2)
        finally:
            group.request_stop()
            result = await group.shutdown(deadline=time.monotonic() + 5)
            assert result["closed"] and task.done(), result

    asyncio.run(exercise())
    assert env.app.state.research_r4 is None
    assert (
        env.fleet.team(env.team_id).service.get_active_lease(
            **env.fleet.team(env.team_id).key
        )
        is None
    )


def _run_deployed_fixture(root, snapshot, digest):
    from scripts import research_dawn_gpu_exec as gpu
    from tests.test_research_dawn_gpu_exec import Case

    # Reuse the tiny test entrypoint, but deploy the actual product specification.
    fixture = Case(root)
    spec = snapshot["spec"]
    budget = spec["resourceBudget"]
    fixture.job_path.write_text(json.dumps(snapshot), encoding="utf-8")
    fixture.manifest.update(
        jobId=snapshot["jobId"],
        teamId=snapshot["teamId"],
        specHash=snapshot["specHash"],
        quoteDigest=digest,
        codeCommit=spec["codeCommit"],
        seed=spec["seed"],
        dataVersion=spec["dataVersion"],
        baseCheckpointHash=spec["baseCheckpointHash"],
        gpuModel=budget["gpu_model"],
        gpuCount=budget["gpu_count"],
        image=budget["image"],
    )
    fixture.write_manifest()

    def probe(model, count, **kwargs):
        assert (model, count) == ("RTX 5090", 1)

    report = gpu.execute_job(
        fixture.job_path, fixture.experiment, fixture.output, 10, gpu_probe=probe
    )
    assert report["metrics"]["loss"] == 0.125
    assert report["checkpointHash"] == hashlib.sha256(b"trained-checkpoint").hexdigest()
    assert (
        report["logHash"]
        == hashlib.sha256((fixture.output / gpu.LOG_NAME).read_bytes()).hexdigest()
    )
    return report


def test_gpu_batch_isolated_quote_and_fenced_result(env, monkeypatch, tmp_path):
    from core.web.services.research_autodl import AutoDLJobs
    from scripts import research_autodl_msa2 as bridge
    from scripts import research_msa2_client as msa2
    from tests.test_research_r3_product_routes import _approved_experiment

    context = research_r3_runtime.build_research_r3_team_context(env.team_id)
    cloud = AutoDLJobs(env.team_id)
    url = env.url + "/autodl"
    payload = {
        "actor": {"actorId": "executor-e2e", "role": "executor"},
        "experimentId": "missing",
        "revision": 1,
        "codeCommit": "a" * 40,
        "checkpointHash": hashlib.sha256(b"base-checkpoint-bytes").hexdigest(),
        "dataVersion": "heldout-r4",
        "seed": 42,
        "resources": {
            "gpu_model": "RTX 5090",
            "region": "测试区",
            "image": "PyTorch",
            "duration_hours": 2,
            "max_hourly_cents": 310,
        },
    }
    # Only a pinned image can pass the paid adapter and the deployed runner.
    assert env.client.post(url + "/jobs", json=payload).status_code == 422
    payload["resources"]["base_image_uuid"] = "fixtureimage001"
    assert env.client.post(url + "/jobs", json=payload).status_code == 404
    submitted = []
    for arm in ("x", "y"):
        exp = _approved_experiment(context, env.team_id, arm)
        payload.update(experimentId=exp["experimentId"], revision=exp["revision"])
        response = env.client.post(url + "/jobs", json=payload)
        assert response.status_code == 201, response.text
        job = response.json()
        submitted.append(job)
        assert (
            job["jobId"] == env.client.post(url + "/jobs", json=payload).json()["jobId"]
        )
    assert not context.batch.list_jobs(team_id=env.team_id)
    ids = [j["jobId"] for j in submitted]
    quote = url + "/quote-request"
    assert (
        env.client.post(quote, json={"jobIds": ids, "approved": True}).status_code
        == 422
    )
    assert env.client.post(quote, json={"jobIds": ids * 2}).status_code == 422
    # Exercise the actual scheduler client with in-process HTTP transport.
    exchange = tmp_path / "exchange"
    exchange.mkdir(mode=0o700)
    events = []

    def transport(port, path, payload, *, worker=False, timeout):
        assert port == 9010 and timeout > 0
        assert worker == (path != quote)
        response = env.client.post(path, json=payload)
        assert response.status_code == 200, response.text
        if path.endswith("/heartbeat"):
            (exchange / "done.flag").touch()
        return response.json()

    def command(name, *args):
        argv = [name, "--port", "9010", "--work-dir", str(exchange), *args]
        assert msa2.main(argv) == 0, events
        return events[-1]

    monkeypatch.setattr(msa2, "_post", transport)
    monkeypatch.setattr(msa2, "_emit", events.append)
    command(
        "quote-request",
        "--team-id",
        env.team_id,
        "--job-id",
        ids[0],
        "--job-id",
        ids[1],
    )
    request = json.loads((exchange / "quote-request.json").read_text(encoding="utf-8"))
    assert request == env.client.post(quote, json={"jobIds": ids[::-1]}).json()
    assert {j["experiment_spec_summary"] for j in request["jobs"]} == {
        j["specHash"] for j in submitted
    }
    assert all(j["gpu_count"] == 1 for j in request["jobs"])
    assert bridge._normalize_request(request) == request
    spec = job["specHash"]
    job_url = url + "/jobs/" + job["jobId"]
    assert (
        env.client.post(
            job_url + "/claim", json={"specHash": spec, "quoteDigest": "a" * 64}
        ).status_code
        == 403
    )
    monkeypatch.setenv("VIBELUTION_MSA2_WORKER_TOKEN", "x" * 40)
    env.client.headers["X-MSA2-Worker-Token"] = "x" * 40
    assert (
        env.client.post(
            job_url + "/claim", json={"quoteDigest": "a" * 64, "specHash": "e" * 64}
        ).status_code
        == 409
    )
    command(
        "claim",
        "--team-id",
        env.team_id,
        "--job-id",
        job["jobId"],
        "--spec-hash",
        spec,
        "--quote-digest",
        "a" * 64,
    )
    claimed = json.loads((exchange / "claimed.json").read_text(encoding="utf-8"))
    lease = {k: claimed[k] for k in ("leaseId", "fencingEpoch")}
    lease["quoteDigest"] = "a" * 64
    assert command("keepalive", "--timeout", "5")["heartbeatCount"] == 1
    assert env.client.post(quote, json={"jobIds": ids}).status_code == 409
    result = {
        **_run_deployed_fixture(tmp_path, claimed, lease["quoteDigest"]),
        # Only msa2 supplies these after checking billing and shutdown.
        "shutdownReceiptHash": hashlib.sha256(
            b"offline simulated shutdown"
        ).hexdigest(),
        "costCents": 201,
    }
    assert (
        env.client.post(
            job_url + "/submit", json={**lease, "report": result, "fencingEpoch": 99}
        ).status_code
        == 409
    )
    assert (
        env.client.post(
            job_url + "/submit",
            json={**lease, "report": {**result, "quoteDigest": "b" * 64}},
        ).status_code
        == 409
    )
    (exchange / "receipt").write_bytes(b"offline simulated shutdown")
    (exchange / "report.json").write_bytes(
        (tmp_path / "fresh-output/report.json").read_bytes()
    )
    command(
        "submit",
        "--report-file",
        "report.json",
        "--receipt-file",
        "receipt",
        "--cost-cents",
        "201",
    )
    completed = env.client.get(job_url).json()
    assert completed["status"] == "succeeded"
    actual = env.client.get(job_url + "/report").json()
    assert actual == {"teamId": env.team_id, "jobId": job["jobId"], **result}
    assert completed["ledgerSync"]["submit"]["status"] == "synced"
    assert (
        cloud.ledger.get_experiment(
            team_id=env.team_id, experiment_id=job["experimentId"]
        )["status"]
        == "awaiting_review"
    )
    command(
        "claim",
        "--team-id",
        env.team_id,
        "--job-id",
        ids[0],
        "--spec-hash",
        submitted[0]["specHash"],
        "--quote-digest",
        "a" * 64,
        "--out",
        "second.json",
    )
    command(
        "fail",
        "--claimed-file",
        "second.json",
        "--reason",
        "fixture stopped before execution",
    )
    assert cloud.get(ids[0])["status"] == "failed"
    assert not cloud.batch.list_artifacts(team_id=env.team_id, job_id=ids[0])


def test_sleep_signal_is_durable_and_blocks_relaunch(env, monkeypatch):
    def pending(*args, **kwargs):
        return SimpleNamespace(
            status="sleep_requested",
            session_revision=2,
            sleep_request={
                "requests": [
                    {
                        "decision_id": "decision",
                        "parameter_epoch": 0,
                        "source_revision": 2,
                        "activity": "sleep",
                    }
                ]
            },
        )

    team = env.fleet.team(env.team_id)
    monkeypatch.setattr(team.supervisor, "run", pending)
    _launch(env)
    state = _wait(env, lambda row: not row["running"])
    assert state["runtime"]["status"] == "consolidating", state
    assert state["leaseEpoch"] is None
    assert (
        env.client.get(env.url + "/sleep-requests").json()[0]["decision_id"]
        == "decision"
    )
    assert (
        env.client.post(env.url + "/resident/start", json={"actor": ACTOR}).status_code
        == 409
    )


def test_finished_status_cannot_be_combined_with_pre_sleep_snapshot(env, monkeypatch):
    team = env.fleet.team(env.team_id)
    running = True
    get_runtime = team.service.get_runtime

    def complete_during_read(**key):
        nonlocal running
        before = get_runtime(**key)
        running = False
        return before

    monkeypatch.setattr(team, "running", lambda: running)
    monkeypatch.setattr(team.service, "get_runtime", complete_during_read)
    assert env.fleet.status(env.team_id)["running"] is True
    assert env.fleet.status(env.team_id)["running"] is False
