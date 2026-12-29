"""The Squares overview reads only the persisted campaign and bounded status."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.infrastructure import developer_sandbox
from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import competition, cpu, proposals, reader
from core.web import control as http_control
from core.web.routes.team_workflows import router
from core.web.services import session_service, team_service
from core.web.services.team.kaggle_research import TEAM_ID, TEAM_SOURCE
from core.web.services.team_workflow.kaggle import (
    campaigns,
    control,
    jobs,
    native_run,
    native_team,
)
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    server_operator_scope,
)
from tests._support.team_workflow.helpers import _use_tmp_project_root
from tests.test_kaggle_campaigns import SLUG, URL, responses

_PRIVATE = "PRIVATE-MARKER"


@pytest.fixture
def monitor_api(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)
    monkeypatch.setattr(campaigns, "_event", lambda *args, **kwargs: None)
    team_service._save_index(
        {"teams": [{"teamId": TEAM_ID, "teamSource": TEAM_SOURCE, "status": "active"}]}
    )
    with server_operator_scope("fixture", roles=("operator",)):
        project = native_team.resolve_project(TEAM_ID, SLUG)
        view = campaigns.open_campaign(
            TEAM_ID,
            project,
            URL,
            snapshot_reader=lambda slug: competition.parse_snapshot(slug, responses()),
        )
        santa = campaigns.open_campaign(
            TEAM_ID,
            project,
            URL.replace(SLUG, competition.SANTA),
            snapshot_reader=lambda slug: competition.parse_snapshot(slug, responses()),
        )
        root = campaigns._root(TEAM_ID, project, view.campaignId)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    client = TestClient(app, base_url="http://127.0.0.1")
    client.headers[http_control.CONTROL_TOKEN_HEADER] = http_control.get_control_token()
    scope = {"teamId": TEAM_ID, "researchProjectId": project}
    endpoint = f"/api/kaggle/campaigns/{view.campaignId}/research/monitor"
    return client, endpoint, scope, root, santa.campaignId


def _forbid_side_effects(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("monitor invoked a write, config, or execution path")

    for module, name in (
        (jobs.KaggleJobs, "__init__"),
        (control, "_schedule"),
        (native_run, "bind"),
        (session_service, "get_config"),
        (proposals, "propose"),
        (cpu, "launch"),
        (reader, "fetch_snapshot"),
        (team_service, "get_team"),
        (developer_sandbox, "_ensure_active_state"),
        (developer_sandbox, "_load_public_config"),
    ):
        monkeypatch.setattr(module, name, forbidden)


def _files(root):
    return {
        str(path.relative_to(root)): (path.stat().st_mtime_ns, path.read_bytes())
        if path.is_file()
        else None
        for path in root.rglob("*")
    }


def _write(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"state": state, "digest": sha256_hex(state)}), encoding="utf-8"
    )


def _state(scope, root):
    return {
        **scope,
        "campaignId": root.name,
        "runId": "kg-" + "1" * 32,
        "status": "completed",
        "revision": 31,
        "updatedAt": "2026-12-29T01:02:03.123456+00:00",
        "authorizedBy": _PRIVATE,
        "baseline": {"score": 10, "csvSha256": _PRIVATE},
        "best": {"score": 8.5, "jobId": _PRIVATE},
        "history": [
            {
                "round": n,
                "score": 8.5,
                "before": 10,
                "outcome": "gain",
                "evidence": {"raw": _PRIVATE},
                "decision": {"reason": "比较同一预算下的外框尺寸", "solver": _PRIVATE},
            }
            for n in range(1, 9)
        ],
        "stopDecision": {"reason": "继续同一路线的收益有限", "raw": _PRIVATE},
    }


def test_idle_read_creates_no_files_or_tasks(monitor_api, tmp_path, monkeypatch):
    client, endpoint, scope, root, _ = monitor_api
    _forbid_side_effects(monkeypatch)
    before = _files(tmp_path)
    response = client.get(endpoint, params=scope)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "idle",
        "revision": 0,
        "thinking": False,
        "history": [],
        "pending": None,
    }
    assert _files(tmp_path) == before
    assert not (root / "cpu").exists()


def test_plain_history_has_scores_and_bounded_decisions(
    monitor_api, tmp_path, monkeypatch
):
    client, endpoint, scope, root, _ = monitor_api
    state = _state(scope, root)
    state["history"][-1]["decision"]["observation"] = "测" * 500
    state["history"][-1]["decision"]["question"] = "password=" + _PRIVATE
    _write(root / "cpu/research/current.json", state)
    _forbid_side_effects(monkeypatch)
    before = _files(tmp_path)
    response = client.get(endpoint, params=scope)
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["baseline"] == {"score": 10}
    assert view["best"] == {"score": 8.5}
    assert view["updatedAt"] == state["updatedAt"]
    assert [row["round"] for row in view["history"]] == list(range(3, 9))
    assert view["history"][-1]["score"] == 8.5
    assert view["history"][-1]["decision"]["reason"] == "比较同一预算下的外框尺寸"
    assert len(view["history"][-1]["decision"]["observation"]) == 240
    assert view["history"][-1]["decision"]["question"] == ""
    assert view["stopDecision"] == {"reason": "继续同一路线的收益有限"}
    assert _PRIVATE not in response.text
    assert _files(tmp_path) == before


def test_evolution_rounds_keep_role_answers_and_measured_choice(
    monitor_api, monkeypatch
):
    client, endpoint, scope, root, _ = monitor_api
    state = _state(scope, root)
    answers = {
        "method": {
            "route": "contact",
            "hypothesis": "尝试减少外框",
            "falsifier": "同预算无收益",
        },
        "engineer": {
            "route": "restart",
            "hypothesis": "扩大覆盖",
            "falsifier": "复算退化",
        },
        "critic": {
            "counterexample": "大题间隙不足",
            "challenge": "A",
            "test": "逐对核查相交",
        },
        "reviewer": {
            "verdict": "both",
            "reason": "两路满足配对条件",
            "test": "复算布局合法性",
        },
        "lead": {"choice": "A", "reason": "优先测边界接触"},
    }
    measured = {
        "status": "verified",
        "score": 8.5,
        "delta": -1.5,
        "outcome": "gain",
        "jobId": "job_" + "2" * 32,
        "verificationRunId": _PRIVATE,
        "input": _PRIVATE,
        "codeSha256": "a" * 64,
        "cpuNs": 1000,
    }
    state.update(
        provider=native_run.PROVIDER,
        nativeDecision={
            "role": "unknown",
            "round": 3,
            "sessionId": _PRIVATE,
            "status": "running",
        },
        nativeAttempts=[
            {"role": role, "round": n, "status": "completed", "turnId": _PRIVATE}
            for n in range(1, 4)
            for role in native_run.ROLES
        ]
        + [{"role": "engineer", "round": 3, "status": "failed", "raw": _PRIVATE}],
        council={
            "phase": "done",
            "evolution": True,
            "mode": "code",
            "startScore": 10,
            "rounds": [
                {
                    "round": n,
                    "answers": answers,
                    "winner": "B",
                    "lesson": "按实测分选优",
                    "adaptive": measured,
                    "fixed": {**measured, "score": 10, "delta": 0, "outcome": "flat"},
                    "candidates": {"A": {"status": "rejected"}, "B": measured},
                    "programs": {"method": {"source": _PRIVATE}},
                    "draft": _PRIVATE,
                }
                for n in range(1, 4)
            ],
            "library": [{"source": _PRIVATE}],
        },
    )
    _write(root / "cpu/research/current.json", state)
    _forbid_side_effects(monkeypatch)
    response = client.get(endpoint, params=scope)
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["nativeDecision"] == {"round": 3, "status": "running"}
    assert len(view["nativeReceipts"]) == 16
    assert view["nativeReceipts"][-1] == {
        "role": "engineer",
        "round": 3,
        "status": "failed",
    }
    assert view["council"]["phase"] == "done"
    assert len(view["council"]["rounds"]) == 3
    assert "metrics" not in view["council"]
    row = view["council"]["rounds"][-1]
    assert row["answers"] == answers
    assert row["winner"] == "B" and row["lesson"] == "按实测分选优"
    assert row["adaptive"]["score"] == 8.5 and row["fixed"]["score"] == 10
    assert row["candidates"]["B"]["score"] == 8.5
    assert _PRIVATE not in response.text
    assert all(key not in row for key in ("programs", "draft", "diagnostics"))


def test_monitor_rejects_wrong_auth_scope_competition_and_run(monitor_api, monkeypatch):
    client, endpoint, scope, root, santa = monitor_api
    _forbid_side_effects(monkeypatch)
    token = client.headers.pop(http_control.CONTROL_TOKEN_HEADER)
    assert client.get(endpoint, params=scope).status_code == 403
    client.headers[http_control.CONTROL_TOKEN_HEADER] = token
    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ROLES", "viewer")
    assert client.get(endpoint, params=scope).status_code == 403
    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ROLES", "operator")
    assert client.get(endpoint, params={**scope, "teamId": "other"}).status_code == 404
    assert (
        client.get(endpoint, params={**scope, "researchProjectId": "other"}).status_code
        == 404
    )
    assert (
        client.get(
            endpoint.replace(root.name, "kg-" + "0" * 24), params=scope
        ).status_code
        == 404
    )
    assert (
        client.get(endpoint.replace(root.name, santa), params=scope).status_code == 422
    )
    path = root / "cpu/research/current.json"
    for key in ("teamId", "researchProjectId", "campaignId"):
        _write(path, {**_state(scope, root), key: "copied-from-another-scope"})
        assert client.get(endpoint, params=scope).status_code == 409
    path.write_text('{"state":{},"digest":"wrong"}', encoding="utf-8")
    assert client.get(endpoint, params=scope).status_code == 409


def test_oversized_and_linked_research_records_are_rejected(
    monitor_api, tmp_path, monkeypatch
):
    from core.web.services.team_workflow.kaggle import monitor

    client, endpoint, scope, root, _ = monitor_api
    path = root / "cpu/research/current.json"
    _write(path, _state(scope, root))
    monkeypatch.setattr(monitor, "_RECORD_LIMIT", 8)
    _forbid_side_effects(monkeypatch)
    assert client.get(endpoint, params=scope).status_code == 409

    path.unlink()
    external = tmp_path / "unrelated.json"
    external.write_text(_PRIVATE, encoding="utf-8")
    path.symlink_to(external)
    response = client.get(endpoint, params=scope)
    assert response.status_code == 409
    assert _PRIVATE not in response.text


def test_overview_does_not_bootstrap_cold_developer_workspace(
    monitor_api, monkeypatch, tmp_path
):
    client, endpoint, scope, _, _ = monitor_api
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: True)
    monkeypatch.setattr(developer_sandbox, "_read_active_state", lambda _root: {})
    _forbid_side_effects(monkeypatch)
    before = _files(tmp_path)
    assert client.get("/api/kaggle/projects").status_code == 404
    assert client.get(endpoint, params=scope).status_code == 404
    assert _files(tmp_path) == before


def test_monitor_rejects_non_numeric_scores(monitor_api):
    client, endpoint, scope, root, _ = monitor_api
    state = _state(scope, root)
    state["best"]["score"] = "invalid"
    _write(root / "cpu/research/current.json", state)
    assert client.get(endpoint, params=scope).status_code == 409
