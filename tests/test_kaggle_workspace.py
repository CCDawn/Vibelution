"""Exercise project discovery and data commands through the normal web router."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.research.kaggle import competition
from core.web import control
from core.web.routes.team_workflows import router
from core.web.services import session_service
from core.web.services.team_workflow.kaggle import native_team, santa_data, workspace
from tests._support.team_workflow.helpers import _use_tmp_project_root
from tests.test_kaggle_campaigns import SLUG, URL, responses
from tests.test_kaggle_jobs import units  # noqa: F401
from tests.test_kaggle_native_run import native_env  # noqa: F401


@pytest.fixture
def client(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(session_service, "default_session_llm_bindings", dict)
    native_team.ensure_team()
    metadata = tmp_path / "metadata"
    metadata.mkdir()
    for slug in [SLUG, competition.SANTA]:
        snapshot = competition.parse_snapshot(slug, responses())
        (metadata / (slug + ".json")).write_text(snapshot.model_dump_json())
    monkeypatch.setenv("VIBELUTION_KAGGLE_SNAPSHOTS", str(metadata))
    app = FastAPI()
    app.include_router(router, prefix="/api")
    c = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 4000))
    c.headers[control.CONTROL_TOKEN_HEADER] = control.get_control_token()
    return c


def test_overview_reads_existing_campaign_without_repairing_team(client, monkeypatch):
    from core.web.services import team_service

    url = URL.replace(SLUG, competition.SANTA)
    campaign = client.post("/api/kaggle/projects", json={"url": url}).json()
    monkeypatch.setattr(team_service, "get_team", lambda *_: pytest.fail("read may repair roster"))
    listing = client.get("/api/kaggle/projects")
    assert listing.status_code == 200
    assert [item["campaignId"] for item in listing.json()] == [campaign["campaignId"]]
    endpoint = f"/api/kaggle/campaigns/{campaign['campaignId']}/santa-research"
    scope = {key: campaign[key] for key in ("teamId", "researchProjectId")}
    assert client.get(endpoint, params=scope).json()["status"] == "idle"


def test_project_reopen_and_santa_access(client, monkeypatch):
    endpoint = "/api/kaggle/projects"
    assert client.get(endpoint).json() == []
    assert client.post(endpoint, json={"url": "https://example.org"}).status_code == 422
    first = client.post(endpoint, json={"url": URL}).json()
    second = client.post(endpoint, json={"url": URL + "/data"}).json()
    assert first == second
    assert first["localScoring"] and first["snapshot"]["userHasEntered"] is None
    assert first["teamId"] == workspace.TEAM
    santa = client.post(
        endpoint, json={"url": URL.replace(SLUG, competition.SANTA)}
    ).json()
    assert santa["researchProjectId"] != first["researchProjectId"]
    assert {x["campaignId"] for x in client.get(endpoint).json()} == {
        first["campaignId"],
        santa["campaignId"],
    }
    scope = {k: santa[k] for k in ("teamId", "researchProjectId")}
    path = "/api/kaggle/campaigns/" + santa["campaignId"] + "/santa-data"
    assert client.get(path, params=scope).json()["status"] == "idle"
    assert (
        client.get(
            path, params={**scope, "researchProjectId": first["researchProjectId"]}
        ).status_code
        == 404
    )
    body = {**scope, "action": "wait_for_download", "snapshotId": santa["snapshotId"]}
    assert client.post(path, json={**body, "snapshotId": "0" * 64}).status_code == 409
    monkeypatch.setattr(santa_data, "_schedule", lambda *args: None)
    monkeypatch.setattr(santa_data, "_download_version", lambda: None)
    job = client.post(path, json=body).json()
    assert job["status"] == "waiting"
    assert client.get(path, params=scope).json()["jobId"] == job["jobId"]
    assert (
        client.post(path, json={**body, "action": "cancel"}).json()["status"]
        == "cancelled"
    )
    for action in ("prepare", "confirm"):
        send = "/api/kaggle/campaigns/" + santa["campaignId"] + "/submissions/" + action
        assert (
            client.post(
                send, json={**scope, "snapshotId": santa["snapshotId"]}
            ).status_code
            == 403
        )
    client.headers.pop(control.CONTROL_TOKEN_HEADER)
    assert client.get(endpoint).status_code == 403


def test_candidate_review_survives_runtime_restart(request, tmp_path, monkeypatch):
    from core.web.services.team_workflow.kaggle import verification_workflow as gate
    from core.web.services.team_workflow.research_runtime import (
        runtime_factory as factory,
    )
    from core.web.services.team_workflow.research_runtime.operator_authorization import (
        CONTROL_OPERATOR_ID_ENV,
    )
    from tests.test_kaggle_jobs import CODE, propose

    q, lead, _, _ = request.getfixturevalue("native_env")
    request.getfixturevalue("units")
    plan = q.plan(CODE)
    job = q.dispatch(propose(q, plan), CODE)
    job = q.poll(job["jobId"])
    assert job["status"] == "succeeded"
    state = {
        "nativeBinding": {"agentId": lead},
        "runId": "test-review",
        "authorizedBy": "local",
        "snapshotId": q._view().snapshotId,
        "pending": {
            "input": plan["initialLayoutSha256"],
            "codeSha256": plan["codeSha256"],
        },
    }
    monkeypatch.setenv(CONTROL_OPERATOR_ID_ENV, "local")
    root = tmp_path / "reviews"
    monkeypatch.setenv("VIBELUTION_RESEARCH_WORKFLOW_DATA_ROOT", str(root))
    gate.load_definition()
    for after_restart in (False, True):
        runtime = factory.build_workflow_runtime(
            root / "ledger.sqlite3", checkpoint_path=root / "checkpoints.sqlite"
        )
        try:
            monkeypatch.setattr(
                factory, "production_workflow_runtime", lambda current=runtime: current
            )
            gate.install_actions(runtime)
            for _ in range(12):
                rid = gate.ensure_verified(q, state, job)
                if rid:
                    break
                runtime.graph_worker.run_once(limit=1)
                runtime.adapter_worker.run_once(limit=1)
                runtime.receipt_persistence_worker.run_once(limit=1)
                if not after_restart:
                    break
            if after_restart:
                assert rid
                events = [e.event_type for e in runtime.store.list_events(rid)]
                assert events.count("command_accepted") == 1
                assert events.count("node_succeeded") == 2
                assert gate.ensure_verified(q, state, job) == rid
                with pytest.raises(ValueError):
                    gate.ensure_verified(
                        q, state, {**job, "artifactManifestHash": "0" * 64}
                    )
        finally:
            runtime.close()
