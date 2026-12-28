"""Isolated server download and team-project data tests."""

from __future__ import annotations

import io
import os
import stat
import time
import zipfile
from datetime import UTC, datetime, timedelta

import pytest

from core.research.kaggle import santa, study_store
from core.research.kaggle.competition import DataFile, Snapshot
from core.web.services.team_workflow.kaggle import campaigns
from core.web.services.team_workflow.kaggle import santa_data as service
from core.web.services.team_workflow.kaggle import santa_data_archive as archive
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    local_control_operator,
    server_operator_scope,
)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    actor = local_control_operator()
    downloads = tmp_path / "Downloads"
    downloads.mkdir(mode=0o700)
    teams = tmp_path / "teams"
    project = teams / "team" / "research_projects" / "kaggle-santa-2026" / "workspace"
    monkeypatch.setattr(archive, "_downloads", lambda: downloads)
    monkeypatch.setattr(archive, "_QUIET_NS", 0)
    monkeypatch.setattr(service, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(campaigns.workflow, "get_research_project", lambda *_: {})
    monkeypatch.setattr(campaigns.workflow, "_team_workflow_root", lambda *_: project)
    with server_operator_scope(actor.operator_id, roles=actor.roles):
        snapshot = Snapshot(
            slug=santa.SLUG,
            url="https://www.kaggle.com/competitions/santa-2026",
            observedAt=datetime.now(UTC),
            deadline=None,
            userHasEntered=None,
            numAllowedNow=None,
            dailyLimit=None,
            finalLimit=None,
            files=(),
            puzzleNumbers=(),
            pages={},
            metricVersion=None,
            metricSha256=None,
            localEvaluator=None,
        )
        campaign = campaigns.open_campaign(
            "team",
            "kaggle-santa-2026",
            snapshot.url,
            snapshot_reader=lambda _: snapshot,
        )
        scope = service.Scope(
            teamId=campaign.teamId,
            researchProjectId=campaign.researchProjectId,
            campaignId=campaign.campaignId,
        )
        yield scope, downloads / "santa-2026.zip", project, teams


@pytest.fixture
def zip_data():
    files = {
        "puzzles.csv": (
            "id,starting_values,targets,value_limit,registers\n"
            + "".join(f"scored_{i:04d},[3],[3],9,48\n" for i in range(1, 1001))
        ),
        "practice_puzzles.csv": (
            "id,starting_values,targets,value_limit,registers,family,design_tier,lower_bound\n"
            + "".join(
                f"practice_{i:04d},[3],[3],9,48,tiny,easy,0\n" for i in range(1, 201)
            )
        ),
        "sample_submission.csv": (
            "id,program\n" + "".join(f"scored_{i:04d},[]\n" for i in range(1, 1001))
        ),
    }
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for name, body in files.items():
            zipped.writestr(name, body)
    return stream.getvalue()


def _write_zip(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


def _await_status(scope, expected):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        state = service.status(scope)
        if state.status == expected:
            return state
        time.sleep(0.01)
    pytest.fail(f"last status: {service.status(scope)}")


def _state_file(scope, project):
    return project / "kaggle" / scope.campaignId / "santa-data" / "state.json"


def test_status_is_read_only_and_explicit_import_persists_project_archive(
    setup, zip_data, monkeypatch
):
    scope, download, project, _ = setup
    _write_zip(download, zip_data)
    with monkeypatch.context() as patch:
        patch.setattr(
            archive, "current_version", lambda: pytest.fail("GET probed downloads")
        )
        assert service.status(scope) == service.DataStatus()
    assert not _state_file(scope, project).parent.exists()

    assert service.command(scope, "import_existing").status == "checking"
    result = _await_status(scope, "verified")
    dataset = result.dataset
    assert dataset is not None
    assert (dataset.rows, dataset.practice, dataset.sampleScore) == (1000, 200, 0)
    assert dataset.source == "browser-file"
    assert dataset.contract is None
    assert not result.submissionEligible
    stored = (
        _state_file(scope, project).parent
        / "archives"
        / (dataset.archiveSha256 + ".zip")
    )
    assert stored.read_bytes() == zip_data
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    download.unlink()
    assert service.status(scope) == result
    stored.write_bytes(b"0" * len(zip_data))
    with pytest.raises(campaigns.CampaignConflict, match="ZIP 已变化"):
        service.status(scope)


def test_wait_skips_old_zip_and_recovers_after_restart(setup, zip_data, monkeypatch):
    scope, download, _, teams = setup
    _write_zip(download, zip_data)
    with monkeypatch.context() as patch:
        patch.setattr(service, "_schedule", lambda *_: None)
        first = service.command(scope, "wait_for_download")
    assert service.recover_active(teams, lambda: False) == 1
    time.sleep(0.04)
    assert service.status(scope).status == "waiting"
    download.chmod(0o640)
    time.sleep(0.04)
    assert service.status(scope).status == "waiting"
    temp = download.with_suffix(".crdownload")
    _write_zip(temp, b"incomplete")
    assert service.status(scope).status == "waiting"
    _write_zip(temp, zip_data)
    temp.replace(download)
    result = _await_status(scope, "verified")
    assert result.jobId == first.jobId
    assert result.deadlineAt == first.deadlineAt


def test_cancel_fences_result_already_being_verified(setup, zip_data, monkeypatch):
    from threading import Event

    scope, download, project, _ = setup
    _write_zip(download, zip_data)
    verify = service._verify
    entered, release, done = Event(), Event(), Event()
    settle = service._settle

    def hold(data, view):
        entered.set()
        assert release.wait(timeout=3)
        return verify(data, view)

    def observed(*args, **kwargs):
        settle(*args, **kwargs)
        done.set()

    monkeypatch.setattr(service, "_verify", hold)
    monkeypatch.setattr(service, "_settle", observed)
    try:
        start = service.command(scope, "import_existing")
        assert entered.wait(timeout=3)
        assert service.command(scope, "import_existing").jobId == start.jobId
        cancelled = service.command(scope, "cancel")
        assert cancelled.status == "cancelled"
    finally:
        release.set()
    assert done.wait(timeout=3)
    assert service.status(scope) == cancelled
    assert not (_state_file(scope, project).parent / "archives").exists()


def test_expiry_is_read_only_then_recovery_closes_the_grant(
    setup, zip_data, monkeypatch
):
    scope, download, project, teams = setup
    original = service._now()
    with monkeypatch.context() as patch:
        patch.setattr(service, "_schedule", lambda *_: None)
        service.command(scope, "wait_for_download")
    _write_zip(download, zip_data)
    path = _state_file(scope, project)
    before = path.read_bytes()
    monkeypatch.setattr(service, "_now", lambda: original + timedelta(minutes=11))
    assert service.status(scope).status == "expired"
    assert path.read_bytes() == before
    with monkeypatch.context() as patch:
        patch.setattr(
            service,
            "_schedule",
            lambda path, state, stop: service._run(path, state, stop),
        )
        assert service.recover_active(teams, lambda: False) == 1
    assert study_store.read(path)["result"]["status"] == "expired"
    assert service.status(scope).dataset is None


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "unsafe_permissions"])
def test_download_refuses_unsafe_local_source(setup, zip_data, kind):
    scope, download, project, _ = setup
    source = download.with_name("source.zip")
    _write_zip(source, zip_data)
    if kind == "symlink":
        download.symlink_to(source)
    elif kind == "hardlink":
        download.hardlink_to(source)
    elif kind == "fifo":
        os.mkfifo(download)
    else:
        _write_zip(download, zip_data)
        download.chmod(0o666)
    with pytest.raises(ValueError, match="无法安全读取"):
        service.command(scope, "import_existing")
    assert not _state_file(scope, project).exists()


@pytest.mark.parametrize(
    "kind", ["bad_zip", "path_escape", "zip_symlink", "short_inputs"]
)
def test_failed_validation_never_publishes_data(setup, kind):
    scope, download, _, _ = setup
    if kind == "bad_zip":
        _write_zip(download, b"incomplete zip")
    else:
        with zipfile.ZipFile(download, "w") as zipped:
            name = "../puzzles.csv" if kind == "path_escape" else "puzzles.csv"
            info = zipfile.ZipInfo(name)
            if kind == "zip_symlink":
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zipped.writestr(info, "short")
            zipped.writestr("practice_puzzles.csv", "short")
            zipped.writestr("sample_submission.csv", "short")
        download.chmod(0o600)
    service.command(scope, "import_existing")
    result = _await_status(scope, "failed")
    assert result.reason == "file_invalid"
    assert result.dataset is None


def test_snapshot_manifest_rejects_structurally_valid_data_with_wrong_sizes(
    setup, zip_data
):
    scope, _, _, _ = setup
    view = campaigns.get_campaign(
        scope.teamId, scope.researchProjectId, scope.campaignId
    )
    snapshot = view.snapshot.model_copy(
        update={"files": (DataFile(name="puzzles.csv", size=12),)}
    )
    with pytest.raises(ValueError, match="文件清单"):
        service._verify(zip_data, view.model_copy(update={"snapshot": snapshot}))


def test_recovery_ignores_a_different_operator_and_a_moved_record(setup, monkeypatch):
    scope, _, project, teams = setup
    calls = []
    monkeypatch.setattr(service, "_schedule", lambda *args: calls.append(args))
    with server_operator_scope("other", roles=("admin",)):
        service.command(scope, "wait_for_download")
    assert service.recover_active(teams, lambda: False) == 0
    assert len(calls) == 1
    path = _state_file(scope, project)
    state = study_store.read(path)
    state["authorizedBy"] = local_control_operator().operator_id
    # Use a real second project-shaped location, with the original scope unchanged.
    moved = (
        teams
        / "other"
        / "research_projects"
        / "other"
        / "workspace"
        / "kaggle"
        / scope.campaignId
        / service._STATE_PATH
    )
    study_store.write(moved, state)
    assert service.recover_active(teams, lambda: False) == 0
    assert len(calls) == 1
    with (
        server_operator_scope("viewer", roles=("viewer",)),
        pytest.raises(PermissionError),
    ):
        service.status(scope)


def test_stale_snapshot_cannot_authorize_import(setup, monkeypatch):
    scope, _, project, _ = setup
    monkeypatch.setattr(
        archive,
        "current_version",
        lambda: pytest.fail("stale snapshot probed downloads"),
    )
    with pytest.raises(campaigns.CampaignConflict, match="快照已变更"):
        service.command(scope, "import_existing", expected_snapshot_id="a" * 64)
    assert not _state_file(scope, project).exists()
