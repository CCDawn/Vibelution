"""Run the public Santa operator contract against isolated projects and fixtures."""

import threading
import time
from pathlib import Path

import pytest

from core.research.kaggle import santa, santa_trials, santa_worker, study_store
from core.web.services.team_workflow.kaggle import santa_native, santa_research
from tests.test_kaggle_santa_data import zip_data  # noqa: F401
from tests.test_kaggle_workspace import client  # noqa: F401


@pytest.fixture
def project(request, monkeypatch):
    api = request.getfixturevalue("client")
    view = api.post(
        "/api/kaggle/projects",
        json={"url": "https://www.kaggle.com/competitions/santa-2026"},
    ).json()
    url = "/api/kaggle/campaigns/" + view["campaignId"] + "/santa-research"
    scope = {k: view[k] for k in ("teamId", "researchProjectId")}
    monkeypatch.setattr(
        santa_native, "bindings", lambda _: {"method": {"modelId": "test/model"}}
    )
    return (
        api,
        url,
        scope,
        {
            **scope,
            "snapshotId": view["snapshotId"],
            "runId": None,
            "action": "start_proxy",
        },
    )


def test_intent_fence_and_stop(project, monkeypatch):
    api, url, scope, body = project
    assert api.get(url, params=scope).json()["status"] == "idle"
    assert api.post(url, json={**body, "action": "start_dataset"}).status_code == 409
    assert api.post(url, json={**body, "snapshotId": "0" * 64}).status_code == 409
    assert api.post(url, json={**body, "action": "submit"}).status_code == 422
    calls = []
    monkeypatch.setattr(santa_research, "_schedule", calls.append)
    started = api.post(url, json=body).json()
    assert started["submissionEligible"] is False
    assert started["status"] == "running"
    assert api.post(url, json=body).status_code == 409
    assert api.post(url, json={**body, "runId": started["runId"]}).status_code == 409
    assert len(calls) == 1
    assert (
        api.post(
            url, json={**body, "action": "stop", "runId": started["runId"]}
        ).json()["status"]
        == "stopping"
    )
    calls[0].drive()
    assert api.get(url, params=scope).json()["status"] == "stopped"
    api.headers.clear()
    assert api.get(url, params=scope).status_code == 403


def test_parallel_blind_review_and_replay(project, monkeypatch):
    api, url, scope, body = project
    seen = []
    waiting = threading.Barrier(2, timeout=10)

    def ask(*, role, context, **_kwargs):
        seen.append((role, context))
        if role != "lead":
            waiting.wait()
        answer = {
            "method": {"radices": [2, 3], "order": "asc", "reuse": True},
            "engineer": {"radices": [7], "order": "desc", "reuse": False},
            "critic": {"challenge": "A"},
            "reviewer": {"verdict": "both"},
            "lead": {
                "choice": "stop",
                "evidence": context.get("facts"),
                "falsifier": "独立题复算无收益",
            },
        }[role]
        return (
            {**answer, "note": "ok"},
            {"usageKnown": True, "inputTokens": 7, "outputTokens": 4},
            "",
        )

    monkeypatch.setattr(santa_native, "ask", ask)
    captured = []
    start = santa_research._schedule

    def schedule(run):
        captured.append(run)
        start(run)

    monkeypatch.setattr(santa_research, "_schedule", schedule)
    assert api.post(url, json=body).json()["source"] == "proxy"
    for _ in range(320):
        view = api.get(url, params=scope).json()
        if view["status"] != "running":
            break
        time.sleep(0.1)
    assert view["status"] == "completed", view
    assert view["model"] == "test/model" and view["tokens"] == 55
    assert view["rounds"][0]["stepsSaved"] == view["baseline"] - view["best"]
    assert view["rounds"][0]["choice"] == "stop"
    assert view["rounds"][0]["verdict"] == "both"
    assert len(seen) == view["calls"] == 5
    assert all("plans" not in c for _, c in seen[:2])
    assert all("critique" not in c for _, c in seen[:4])
    decision = seen[-1][1]
    assert decision["critique"] == {"challenge": "A", "tested": True}
    assert set(decision["nextDirections"]) == {"method", "engineer"}
    assert "note" not in decision["plans"]["A"]
    assert view["rounds"][0]["improved"] > 0 and view["rounds"][0]["overlap"] > 0
    assert view["best"] < view["baseline"]
    folder = captured[0].folder
    record = study_store.read(folder / "run.json")
    assert len(record["calls"]) == 5 and "history" not in view
    puzzles = (folder / "puzzles.csv").read_bytes()
    assert (
        santa.evaluate(puzzles, (folder / "best-1.csv").read_bytes()).score
        == view["best"]
    )
    assert view["best"] <= min(view["rounds"][0]["a"], view["rounds"][0]["b"])


def test_worker_cancel_before_launch_and_effective_duplicate():
    with pytest.raises(InterruptedError):
        santa_worker.run(Path("."), "unused", {}, lambda: True)
    sample = {"radices": [2, 3], "order": "asc", "reuse": False}
    assert santa_trials.signature(sample) == santa_trials.signature(
        {**sample, "order": "given", "radices": [3, 2]}
    )
    assert santa_trials.signature(sample) != santa_trials.signature(
        {**sample, "order": "desc"}
    )


def test_no_unverified_promotion_or_hidden_retry(project, monkeypatch):
    api, url, _scope, body = project

    def reject(**kwargs):
        return None, {"usageKnown": False}, "native_usage_unknown"

    monkeypatch.setattr(santa_native, "ask", reject)
    monkeypatch.setattr(santa_research, "_schedule", lambda run: run.drive())
    view = api.post(url, json=body).json()
    assert view["reason"] == "native_usage_unknown"
    assert view["calls"] == 2 and view["status"] == "failed"
    assert not view["rounds"] and view["best"] == view["baseline"]


def test_dataset_only_uses_current_authenticated_archive(
    project, monkeypatch, request, tmp_path
):
    from core.research.kaggle import santa_study
    from core.web.services.team_workflow.kaggle import santa_data, santa_data_archive

    api, url, scope, body = project
    blob = request.getfixturevalue("zip_data")
    downloads = tmp_path / "Downloads"
    downloads.mkdir(mode=0o700)
    f = downloads / "santa-2026.zip"
    f.write_bytes(blob)
    f.chmod(0o600)
    monkeypatch.setattr(santa_data_archive, "_downloads", lambda: downloads)
    monkeypatch.setattr(santa_data_archive, "_QUIET_NS", 0)
    monkeypatch.setattr(santa_study, "contract", lambda _: "b" * 64)
    monkeypatch.setattr(
        santa_data_archive,
        "validate",
        lambda data, **kw: santa_data.santa_archive.replay_archive(data),
    )
    monkeypatch.setattr(
        santa_data,
        "_schedule",
        lambda path, state: santa_data._run(path, state, lambda: False),
    )
    monkeypatch.setattr(santa_research, "_schedule", lambda run: run.drive())

    def fake(*, role, **kwargs):
        a = {
            "method": {"radices": [7], "order": "asc", "reuse": True},
            "engineer": {"radices": [3], "order": "desc", "reuse": False},
            "critic": {"challenge": "A"},
            "reviewer": {"verdict": "B"},
            "lead": {
                "choice": "stop",
                "evidence": kwargs["context"].get("facts"),
                "falsifier": "独立题复算无收益",
            },
        }[role]
        return (
            {**a, "note": "ok"},
            {"usageKnown": True, "inputTokens": 7, "outputTokens": 4},
            "",
        )

    monkeypatch.setattr(santa_native, "ask", fake)
    data_url = url.replace("santa-research", "santa-data")
    assert (
        api.post(
            data_url,
            json={
                **scope,
                "snapshotId": body["snapshotId"],
                "action": "import_existing",
            },
        ).status_code
        == 200
    )
    assert api.get(data_url, params=scope).json()["status"] == "verified"
    f.unlink()
    ds = {**body, "action": "start_dataset"}
    result = api.post(url, json=ds).json()
    assert (
        result["source"] == "dataset"
        and result["best"] == 0
        and result["submissionEligible"] is False
    )
    assert result["rounds"][0]["a"] is None and result["rounds"][0]["b"] == 0
    monkeypatch.setattr(santa_study, "contract", lambda _: "a" * 64)
    assert api.post(url, json={**ds, "runId": result["runId"]}).status_code == 409


def test_proxy_reference_is_private_and_replayed_before_dispatch(project, monkeypatch):
    from core.research.kaggle.channels import digest

    api, url, _scope, body = project
    runs = []
    monkeypatch.setattr(santa_research, "_schedule", runs.append)
    api.post(url, json=body).raise_for_status()
    run = runs[0]
    puzzles, initial = run._inputs()
    assert not run.view.importedReference
    ref = run.home / f"proxy-{digest(puzzles)}.csv"
    ref.write_bytes(b"invalid")
    assert run._inputs() == (puzzles, b"invalid")
    assert run.view.importedReference
    with pytest.raises(ValueError):
        from core.web.services.team_workflow.kaggle import santa_driver

        santa_driver.execute(run, *run._inputs())
    assert not run.record["calls"]
    run.ds = object()
    monkeypatch.setattr(santa_research, "_load_data", lambda *_: (puzzles, initial))
    assert run._inputs() == (puzzles, initial)


def test_proxy_comparison_scoped_and_optional(project, monkeypatch):
    api, url, scope, body = project
    locate = santa_research._location
    observed = {}

    def capture(cx):
        home, campaign = locate(cx)
        observed.update(
            home=home,
            scope=cx.model_dump(),
            owner=santa_research.require_server_operator().operator_id,
        )
        return home, campaign

    monkeypatch.setattr(santa_research, "_location", capture)
    assert api.get(url, params=scope).json()["proxyHistory"] == []
    home = observed.pop("home")
    home.mkdir(exist_ok=True)
    path = home / "proxy-comparison.json"
    sample = [{"name": "run", "steps": 250, "improved": 10, "worse": 0}]
    record = dict(
        observed,
        proxy=santa_trials.PROXY_VERSION,
        snapshotId=body["snapshotId"],
        comparisons=sample,
    )
    study_store.write(path, record)
    assert api.get(url, params=scope).json()["proxyHistory"] == sample
    for patch in (
        {"owner": "another"},
        {"scope": {}},
        {"proxy": "obsolete"},
        {"snapshotId": ""},
        {"comparisons": sample * 21},
        {"comparisons": [dict(sample[0], worse=1000)]},
    ):
        study_store.write(path, {**record, **patch})
        assert api.get(url, params=scope).json()["proxyHistory"] == []
    path.write_text("broken")
    assert api.get(url, params=scope).json()["status"] == "idle"
    study_store.write(path, record)
    monkeypatch.setattr(
        santa_research, "_current", lambda *_: santa_research.Status(source="dataset")
    )
    assert api.get(url, params=scope).json()["proxyHistory"] == []
    assert not (home / "current.json").exists()


@pytest.mark.parametrize("mutate", [False, True])
def test_scope_claim_exactly_once_with_admitted_owner_and_pinned_bindings(
    project, monkeypatch, mutate
):
    from core.infrastructure.canonical_json import sha256_hex
    from core.web.services.team_workflow.kaggle import santa_process
    from core.web.services.team_workflow.research_runtime.operator_authorization import (
        server_operator_scope,
    )

    api, url, scope, body = project
    runs = []
    monkeypatch.setattr(santa_research, "_schedule", runs.append)
    assert api.post(url, json=body).status_code == 200
    run = runs[0]
    run.record["bindingHash"] = sha256_hex(run.bindings) if not mutate else "changed"
    run.save()
    dispatched = []
    monkeypatch.setattr(
        santa_research.Run, "drive", lambda self: dispatched.append(self)
    )
    with (
        server_operator_scope("unrelated", roles=("operator",)),
        pytest.raises(PermissionError),
    ):
        santa_process.execute(run.scope, run.view.runId)
    with server_operator_scope(run.record["owner"], roles=("operator",)):
        with pytest.raises(PermissionError):
            santa_process.execute(run.scope, "different")
        santa_process.execute(run.scope, run.view.runId)
        with pytest.raises(PermissionError):
            santa_process.execute(run.scope, run.view.runId)
    assert len(dispatched) == (0 if mutate else 1)
    if mutate:
        assert api.get(url, params=scope).json()["reason"] == "worker_validation_failed"


def test_operator_only_policy_and_missing_worker_identity(project, monkeypatch):
    api, url, scope, body = project
    assert api.post(url, json={**body, "policyDigest": "a" * 64}).status_code == 422
    runs = []
    monkeypatch.setattr(santa_research, "_schedule", runs.append)
    assert api.post(url, json=body).status_code == 200
    run = runs[0]
    run.record["startTicks"] = None
    run.save()
    monkeypatch.setattr(santa_research, "_identity", lambda pid: None)
    state = api.get(url, params=scope).json()
    assert state["status"] == "failed" and state["reason"] == "worker_interrupted"
    assert len(runs) == 1


def test_default_policy_display_and_pinned_admission(project, monkeypatch):
    from types import SimpleNamespace

    from core.infrastructure.canonical_json import sha256_hex
    from core.web.services.team_workflow.kaggle import santa_data

    api, url, scope, body = project
    context = {}
    original = santa_research._location

    def location(sel):
        home, campaign = original(sel)
        context.update(
            home=home,
            operator=santa_research.require_server_operator(),
            campaign=campaign,
        )
        return home, campaign

    monkeypatch.setattr(santa_research, "_location", location)
    api.get(url, params=scope)
    home = context["home"]
    home.mkdir(exist_ok=True)
    ds = SimpleNamespace(archiveSha256="c" * 64)
    monkeypatch.setattr(santa_research, "_dataset", lambda *args: ds)
    selector = santa_data.Scope(**scope, campaignId=url.split("/")[-2])
    monkeypatch.setattr(
        santa_research, "require_server_operator", lambda: context["operator"]
    )
    monkeypatch.setattr(
        santa_research, "_location", lambda scope: (home, context["campaign"])
    )
    settings = {
        **santa_research._policy_identity(selector, context["campaign"], ds),
        "model": "gpt-6.3-astra",
        "effort": "xhigh",
        "goalBelow": 1,
        "brief": "default",
    }
    path = home / "director.json"
    study_store.write(path, settings)
    path.chmod(0o600)
    saved = path.read_bytes()
    assert api.get(url, params=scope).json()["nextDatasetPolicy"]["solver"] == "builtin"
    other = {**settings, "brief": "isolated"}
    pin = sha256_hex(other)
    pinned = home / f"director-{pin}.json"
    study_store.write(pinned, other)
    pinned.chmod(0o600)
    runs = []
    monkeypatch.setattr(santa_research, "_schedule", runs.append)
    monkeypatch.setattr(
        santa_native,
        "bindings",
        lambda *args, **kw: {
            role: {"modelId": "test"} for role in santa_research.native_run.ROLES
        },
    )
    santa_research.command(
        selector, "start_dataset", body["snapshotId"], None, policy_digest=pin
    )
    assert runs[0].record["director"]["brief"] == "isolated"
    study_store.write(pinned, settings)
    monkeypatch.setattr(santa_research.campaigns, "_event", lambda *args, **kw: None)
    runs[0].drive()
    assert runs[0].view.status == "failed" and not runs[0].record["calls"]
    assert path.read_bytes() == saved
