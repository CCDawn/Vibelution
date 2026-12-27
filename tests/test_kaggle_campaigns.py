"""Read-only Kaggle intake, account state and scope isolation."""

from datetime import UTC, datetime

import pytest

from core.research.kaggle import competition, reader, squares

SLUG = squares.SLUG
URL = "https://www.kaggle.com/competitions/" + SLUG
DATA = b"id,n,square_id,x,y,angle\r\n0,1,0,.5,.5,0\r\n"


def responses():
    return {
        "list": [
            {"ref": URL, "deadline": "2099-01-01T00:00:00", "userHasEntered": False}
        ],
        "pages": [
            {
                "name": "rules",
                "content": "maximum of ten (10) Submissions per day. "
                "select up to one (1) Final Submissions",
            },
            {"name": "Description", "content": "Unit squares"},
            {
                "name": "Evaluation",
                "content": "https://www.kaggle.com/code/metric/squares-in-squares",
            },
            {"name": "data-description", "content": "sample_submission.csv"},
            {"name": "Timeline", "content": "Dates"},
        ],
        "files": [{"name": "sample_submission.csv", "size": 30}],
        "submission-limits": {"numAllowedNow": 10},
        "metric": {"version": 20, "sourceSha256": squares.SOURCE_SHA256},
    }


@pytest.mark.parametrize(
    "url",
    [
        URL,
        URL + "/",
        URL + "/overview/evaluation?foo=bar#data",
        "https://kaggle.com/c/" + SLUG + "/rules",
        URL + "/data",
    ],
)
def test_canonical_competition_link(url):
    assert competition.parse_link(url) == SLUG


@pytest.mark.parametrize(
    "url",
    [
        "http://www.kaggle.com/c/test",
        "https://kaggle.com.example/c/test",
        "https://user@kaggle.com/c/test",
        "https://kaggle.com/c/../test",
        "https://kaggle.com/c/a%2Fb",
        "https://www.kaggle.com/code/metric/squares-in-squares",
        "https://www.kaggle.com/c/a;test",
        URL + "/../other",
        URL + "\nother",
    ],
)
def test_invalid_links_fail_before_network(url):
    with pytest.raises(ValueError):
        competition.parse_link(url)


def test_quota_never_implies_enrollment():
    info = competition.parse_snapshot(SLUG, responses())
    assert info.userHasEntered is False and info.numAllowedNow == 10
    assert (info.dailyLimit, info.finalLimit) == (10, 1)
    assert info.deadline.utcoffset().total_seconds() == 0
    assert info.localScoring
    assert "not_entered" in info.blockers()
    assert "closed" in info.blockers(datetime(2099, 1, 1, tzinfo=UTC))
    assert info.files[0].name == "sample_submission.csv"
    assert info.pages["description"] == "Unit squares"


@pytest.mark.parametrize(
    "version,digest", [(21, squares.SOURCE_SHA256), (20, "a" * 64)]
)
def test_metric_drift_disables_reuse(version, digest):
    source = responses()
    source["metric"] = {"version": version, "sourceSha256": digest}
    info = competition.parse_snapshot(SLUG, source)
    assert not info.localScoring
    assert "metric_changed" in info.blockers()


def test_unavailable_or_wrong_competition_is_not_a_grant():
    source = responses()
    source["list"][0]["ref"] += "-other"
    source["submission-limits"] = None
    source["files"] = None
    source["pages"] = None
    info = competition.parse_snapshot(SLUG, source)
    assert info.numAllowedNow is None and info.userHasEntered is None
    assert {"account_unknown", "files_unavailable", "rules_unavailable"} <= set(
        info.blockers()
    )
    assert not info.localScoring
    other = competition.parse_snapshot("other", {})
    assert "unsupported" in other.blockers() and not other.localScoring


def test_reader_only_uses_structured_read_commands(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        from subprocess import CompletedProcess

        calls.append(argv)
        assert kwargs["timeout"] and not kwargs.get("shell")
        return CompletedProcess(
            argv, 0, b'Warning: old CLI\r\n[{"name":"rules"}]\r\n', b""
        )

    monkeypatch.setattr(reader.subprocess, "run", run)
    assert reader.read_cli("local", "pages") == [{"name": "rules"}]
    assert reader.read_cli("laptop", "pages") == [{"name": "rules"}]
    assert calls[0][:3] == ["kaggle", "competitions", "pages"]
    assert calls[1][0] == "ssh" and "laptop" in calls[1]
    with pytest.raises(ValueError):
        reader.read_cli("local", "submit")
    assert len(calls) == 2


@pytest.fixture
def api(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.web import control
    from core.web.routes.team_workflows import router
    from core.web.services import team_service
    from core.web.services import team_workflow_orchestration_service as service
    from tests._support.team_workflow.helpers import _use_tmp_project_root

    _use_tmp_project_root(tmp_path, monkeypatch)
    team = team_service.create_team(name="Kaggle")["teamId"]
    project = service.get_active_research_project(team)["projectId"]
    app = FastAPI()
    app.include_router(router, prefix="/api")
    client = TestClient(app, base_url="http://127.0.0.1")
    client.headers[control.CONTROL_TOKEN_HEADER] = control.get_control_token()
    calls = []

    def load(slug):
        calls.append(slug)
        return competition.parse_snapshot(slug, responses())

    monkeypatch.setattr(reader, "fetch_snapshot", load)
    return client, {"teamId": team, "researchProjectId": project}, calls


PATH = "/api/kaggle/campaigns"


def test_campaign_reopen_replay_and_offline_evaluation(api, monkeypatch):
    from core.web.services import team_workflow_orchestration_service as service

    client, scope, calls = api
    posted = client.post(PATH, json={**scope, "url": URL})
    assert posted.status_code == 200, posted.text
    view = posted.json()
    assert view["localScoring"] and view["submissionEligible"] is False
    assert "not_entered" in view["blockers"] and view["latest"] is None
    assert (
        client.post(PATH, json={**scope, "url": URL + "/overview/evaluation"}).json()
        == view
    )
    assert calls == [SLUG]
    path = PATH + "/" + view["campaignId"]
    params = {**scope, "snapshotId": view["snapshotId"]}

    def score(data):
        return client.post(
            path + "/evaluations",
            params=params,
            content=data,
            headers={"content-type": "text/csv"},
        )

    result = score(DATA)
    assert result.status_code == 200, result.text
    result = result.json()
    assert result["accepted"] == 1 and result["source"] == "local"
    assert score(DATA).json() == result
    assert score(DATA.replace(b",1,0,", b",2,0,")).status_code == 422
    assert client.get(path, params=scope).json()["latest"] == result
    assert (
        client.post(
            path + "/evaluations", params=params, json={"file": "server.csv"}
        ).status_code
        == 415
    )
    other = service.create_research_project(scope["teamId"], {"name": "Other"})[
        "project"
    ]["projectId"]
    assert (
        client.get(path, params={**scope, "researchProjectId": other}).status_code
        == 404
    )
    assert (
        client.post(
            path + "/evaluations",
            params={**params, "researchProjectId": other},
            content=DATA,
            headers={"content-type": "text/csv"},
        ).status_code
        == 404
    )
    assert len(calls) == 1
    renewed = client.post(path + "/refresh", params=params).json()
    assert renewed["latest"] == result
    assert renewed["snapshot"]["puzzleNumbers"] == list(range(1, 1001))
    assert renewed["snapshotId"] != params["snapshotId"]
    assert score(DATA).status_code == 409
    params["snapshotId"] = renewed["snapshotId"]
    source = responses()
    source["metric"]["version"] += 1
    monkeypatch.setattr(
        reader, "fetch_snapshot", lambda slug: competition.parse_snapshot(slug, source)
    )
    fresh = client.post(path + "/refresh", params=params).json()
    assert not fresh["localScoring"] and "metric_changed" in fresh["blockers"]
    assert fresh["latest"] is None and fresh["snapshotId"] != view["snapshotId"]
    assert score(DATA).status_code == 409
    params["snapshotId"] = fresh["snapshotId"]
    assert score(DATA).status_code == 409
    root = (
        service._team_workflow_root(scope["teamId"], scope["researchProjectId"])
        / "kaggle"
    )
    (saved,) = root.rglob("*.csv")
    assert saved.read_bytes() == DATA
    assert len(list(root.rglob("snapshots/*.json"))) == 3


def test_control_and_scope_checked_before_kaggle_read(api, monkeypatch):
    from core.web import control

    client, scope, calls = api
    request = {**scope, "url": URL}
    assert (
        client.post(PATH, json={**request, "submissionEligible": True}).status_code
        == 422
    )
    assert (
        client.post(PATH, json={**request, "url": "https://example.org"}).status_code
        == 422
    )
    assert (
        client.post(PATH, json={**request, "researchProjectId": "unknown"}).status_code
        == 404
    )
    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ROLES", "viewer")
    assert client.post(PATH, json=request).status_code == 403
    client.headers.pop(control.CONTROL_TOKEN_HEADER)
    assert client.post(PATH, json=request).status_code == 403
    assert not calls


def test_unsupported_competition_explains_block_without_network(api, monkeypatch):
    client, scope, calls = api
    view = client.post(
        PATH, json={**scope, "url": "https://www.kaggle.com/c/other"}
    ).json()
    assert "unsupported" in view["blockers"] and not view["localScoring"]
    assert view["submissionEligible"] is False
    assert calls == ["other"]


def test_reader_never_uses_other_competition_as_an_argument(monkeypatch):
    monkeypatch.setattr(reader, "read_cli", lambda *args: pytest.fail("unexpected CLI"))
    monkeypatch.setattr(
        reader, "read_metric", lambda: pytest.fail("unexpected notebook")
    )
    assert reader.fetch_snapshot("other").blockers() == ["unsupported"]


def test_altered_candidate_is_not_served_as_verified(api):
    from core.web.services import team_workflow_orchestration_service as service

    client, scope, _ = api
    view = client.post(PATH, json={**scope, "url": URL}).json()
    path = PATH + "/" + view["campaignId"]
    params = {**scope, "snapshotId": view["snapshotId"]}
    assert (
        client.post(
            path + "/evaluations",
            params=params,
            content=DATA,
            headers={"content-type": "text/csv"},
        ).status_code
        == 200
    )
    root = (
        service._team_workflow_root(scope["teamId"], scope["researchProjectId"])
        / "kaggle"
    )
    (saved,) = root.rglob("*.csv")
    saved.write_bytes(DATA + b"0,1,0,1,2,3\n")
    assert client.get(path, params=scope).status_code == 409


def test_failed_cli_is_unknown_and_never_echoed(monkeypatch):
    from subprocess import CompletedProcess

    def failed(argv, **kwargs):
        return CompletedProcess(argv, 1, b'[{"userHasEntered":true}]', b"unavailable")

    monkeypatch.setattr(reader.subprocess, "run", failed)
    assert reader.read_cli("local", "list") is None


def test_size_limit_checked_before_evaluation(api, monkeypatch):
    from core.web.routes.team_workflows import kaggle

    client, scope, _ = api
    view = client.post(PATH, json={**scope, "url": URL}).json()
    monkeypatch.setattr(kaggle, "MAX_BYTES", 2)
    resp = client.post(
        PATH + "/" + view["campaignId"] + "/evaluations",
        params={**scope, "snapshotId": view["snapshotId"]},
        content=DATA,
        headers={"content-type": "text/csv"},
    )
    assert resp.status_code == 413


def test_same_link_concurrent_requests_only_fetch_once(api):
    from concurrent.futures import ThreadPoolExecutor

    client, scope, calls = api
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [
            pool.submit(client.post, PATH, json={**scope, "url": url})
            for url in (URL, URL + "/rules")
        ]
        replies = [job.result() for job in jobs]
    assert all(reply.status_code == 200 for reply in replies)
    assert replies[0].json() == replies[1].json()
    assert calls == [SLUG]


def test_account_state_and_limit_change_are_not_scoring_changes():
    original = competition.parse_snapshot(SLUG, responses())
    source = responses()
    source["list"][0]["userHasEntered"] = True
    source["submission-limits"]["numAllowedNow"] = 0
    changed = competition.parse_snapshot(SLUG, source)
    assert changed.blockers() == ["quota_exhausted"]
    assert changed.scoring_key == original.scoring_key
    source["pages"][2]["content"] += " amended"
    assert competition.parse_snapshot(SLUG, source).scoring_key != original.scoring_key
