"""Durable, operator-authorized import of a local Santa browser download."""

from __future__ import annotations

import logging
import os
import stat
import tempfile
from collections.abc import Callable
from contextvars import copy_context
from datetime import UTC, datetime, timedelta
from itertools import chain
from pathlib import Path
from threading import Thread
from time import sleep
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from core.infrastructure.file_lock import cross_process_file_lock
from core.research.kaggle import santa, santa_archive, santa_study, study_store
from core.research.kaggle.channels import digest
from core.web.services.team_service import TeamNotFoundError

from ..research_projects import ResearchProjectNotFoundError
from ..research_runtime.operator_authorization import (
    local_control_operator,
    require_server_operator,
    server_operator_scope,
)
from ..research_runtime.operator_permissions import operator_has_privileged_role
from ..storage_durability import inter_process_lock
from . import campaigns, santa_data_archive

Action = Literal["import_existing", "wait_for_download", "cancel"]
JobStatus = Literal[
    "idle", "checking", "waiting", "verified", "cancelled", "expired", "failed"
]
_WAIT = timedelta(minutes=10)
_POLL_SECONDS = 1.0
_STATE_PATH = "santa-data/state.json"
_SHA = r"^[a-f0-9]{64}$"
_LOG = logging.getLogger(__name__)


class Scope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    teamId: str
    researchProjectId: str
    campaignId: str


class Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: Literal["browser-file"] = "browser-file"
    archiveSha256: str = Field(pattern=_SHA)
    archiveBytes: int = Field(gt=0, le=santa_archive.MAX_ARCHIVE)
    snapshotId: str = Field(pattern=_SHA)
    contract: str | None = Field(default=None, pattern=_SHA)
    hashes: dict[str, str]
    rows: Literal[1000]
    practice: Literal[200]
    sampleScore: int = Field(ge=0)
    evaluator: Literal[santa.EVALUATOR] = santa.EVALUATOR
    verifiedAt: AwareDatetime


class DataStatus(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: JobStatus = "idle"
    reason: str | None = None
    deadlineAt: AwareDatetime | None = None
    updatedAt: AwareDatetime | None = None
    jobId: str | None = None
    dataset: Dataset | None = None
    submissionEligible: Literal[False] = False


class _State(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schemaVersion: Literal[1] = 1
    scope: Scope
    authorizedBy: str
    jobId: str = Field(pattern=r"^[a-f0-9]{32}$")
    action: Literal["import_existing", "wait_for_download"]
    snapshotId: str = Field(pattern=_SHA)
    baseline: str | None = Field(default=None, pattern=_SHA)
    startedAt: AwareDatetime
    result: DataStatus


def _now() -> datetime:
    return datetime.now(UTC)


def _access(scope: Scope) -> tuple[Path, campaigns.Campaign]:
    root = campaigns._root(scope.teamId, scope.researchProjectId, scope.campaignId)
    path = root / _STATE_PATH
    _unlinked(path)
    view = campaigns._read(root, scope.teamId, scope.researchProjectId)
    if view.snapshot.slug != santa.SLUG:
        raise ValueError("此课题未绑定 Santa 2026")
    return path, view


def _unlinked(path: Path) -> None:
    if path.resolve() != path.absolute():
        raise ValueError("Santa 数据记录路径不符合要求")


def _read(path: Path, scope: Scope | None = None) -> _State | None:
    _unlinked(path)
    try:
        if path.stat().st_size > 16384 or not path.is_file():
            raise ValueError("Santa 数据记录无效")
        record = _State.model_validate(study_store.read(path))
    except FileNotFoundError:
        return None
    except (KeyError, TypeError, ValueError) as exc:
        raise campaigns.CampaignConflict("Santa 数据记录损坏") from exc
    deadline = record.result.deadlineAt
    if (
        record.result.jobId != record.jobId
        or deadline is None
        or not record.startedAt < deadline <= record.startedAt + _WAIT
    ):
        raise campaigns.CampaignConflict("Santa 数据授权记录不一致")
    if scope is not None and record.scope != scope:
        raise campaigns.CampaignConflict("Santa 数据记录归属不匹配")
    return record


def _write(path: Path, state: _State) -> None:
    study_store.write(path, state.model_dump(mode="json"))


def _active(state: _State) -> bool:
    return state.result.status in {"waiting", "checking"}


def _expired(state: _State) -> bool:
    deadline = state.result.deadlineAt
    return deadline is None or _now() >= deadline


def _result(state: _State, **changes) -> DataStatus:
    return state.result.model_copy(update={"updatedAt": _now(), **changes})


def _artifact(path: Path, key: str) -> Path:
    return path.parent / "archives" / f"{key}.zip"


def _check_artifact(path: Path, dataset: Dataset) -> None:
    _unlinked(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size != dataset.archiveBytes
                or digest(stream.read(dataset.archiveBytes + 1))
                != dataset.archiveSha256
            ):
                raise campaigns.CampaignConflict("已核验的 Santa ZIP 已变化")
    except FileNotFoundError as exc:
        raise campaigns.CampaignConflict("已核验的 Santa ZIP 缺失") from exc


def status(scope: Scope) -> DataStatus:
    """Read project state only. No download probes, background work or writes."""
    path, _ = _access(scope)
    record = _read(path, scope)
    if record is None:
        return DataStatus()
    if dataset := record.result.dataset:
        _check_artifact(_artifact(path, dataset.archiveSha256), dataset)
    if _active(record) and _expired(record):
        return record.result.model_copy(
            update={"status": "expired", "reason": "deadline_elapsed"}
        )
    return record.result


def command(
    scope: Scope, action: Action, *, expected_snapshot_id: str | None = None
) -> DataStatus:
    """Persist a bounded local grant before starting a detached worker."""
    if action not in {"import_existing", "wait_for_download", "cancel"}:
        raise ValueError("未知 Santa 数据操作")
    path, _ = _access(scope)
    actor = require_server_operator()
    if action == "cancel" and not path.exists():
        return DataStatus()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with (
        cross_process_file_lock(path),
        inter_process_lock(path.parent.parent / "update"),
    ):
        _, view = _access(scope)
        if expected_snapshot_id is not None:
            campaigns._expect(view, expected_snapshot_id)
        record = _read(path, scope)
        if record is not None and _active(record) and not _expired(record):
            if record.authorizedBy != actor.operator_id:
                raise PermissionError("command_forbidden")
            if action == "cancel":
                result = _result(
                    record, status="cancelled", reason="operator_cancelled"
                )
                _write(path, record.model_copy(update={"result": result}))
                return result
            if record.action != action:
                raise campaigns.CampaignConflict("已有 Santa 下载核验任务")
        elif action == "cancel":
            return status(scope)
        else:
            current = _download_version()
            existing = action == "import_existing"
            baseline = (
                (current.revision if existing else current.content) if current else None
            )
            now = _now()
            job_id = uuid4().hex
            record = _State(
                scope=scope,
                authorizedBy=actor.operator_id,
                jobId=job_id,
                action=action,
                snapshotId=view.snapshotId,
                baseline=baseline,
                startedAt=now,
                result=DataStatus(
                    status="checking" if action == "import_existing" else "waiting",
                    deadlineAt=now + _WAIT,
                    updatedAt=now,
                    jobId=job_id,
                    dataset=record.result.dataset if record else None,
                ),
            )
            _write(path, record)
    _schedule(path, record)
    return record.result


def _download_version() -> santa_data_archive.Version | None:
    try:
        return santa_data_archive.current_version()
    except (OSError, ValueError) as exc:
        raise ValueError("无法安全读取服务器 Santa 下载文件") from exc


def _save_archive(path: Path, data: bytes) -> None:
    _unlinked(path)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temp.replace(path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temp.unlink(missing_ok=True)


def _settle(
    path: Path,
    grant: _State,
    outcome: JobStatus,
    reason: str | None = None,
    *,
    dataset: Dataset | None = None,
    data: bytes | None = None,
) -> None:
    with (
        cross_process_file_lock(path),
        inter_process_lock(path.parent.parent / "update"),
    ):
        state = _read(path, grant.scope)
        if state is None or state.jobId != grant.jobId or not _active(state):
            return
        if _expired(state):
            outcome, reason = "expired", reason or "deadline_elapsed"
        elif outcome == "verified":
            _, view = _access(grant.scope)
            if view.snapshotId != grant.snapshotId:
                outcome, reason = "failed", "snapshot_changed"
            else:
                assert dataset is not None and data is not None
                _save_archive(_artifact(path, dataset.archiveSha256), data)
        result = _result(
            state,
            status=outcome,
            reason=reason,
            dataset=dataset if outcome == "verified" else state.result.dataset,
        )
        _write(path, state.model_copy(update={"result": result}))
        _LOG.info("Santa data job %s %s (%s)", grant.jobId, outcome, reason or "valid")


def _verify(data: bytes, view: campaigns.Campaign) -> Dataset:
    expected = {file.name: file.size for file in view.snapshot.files}
    if len(expected) != len(view.snapshot.files):
        raise ValueError("比赛文件清单无效")
    replay = santa_data_archive.validate(data, expected_sizes=expected)
    try:
        contract = santa_study.contract(view.snapshot)
    except ValueError:
        # Local replay still has value when the frozen official contract is unavailable.
        contract = None
    return Dataset(
        archiveSha256=digest(data),
        archiveBytes=len(data),
        snapshotId=view.snapshotId,
        contract=contract,
        hashes=replay["hashes"],
        rows=replay["rows"],
        practice=replay["practice"],
        sampleScore=replay["score"],
        evaluator=replay["evaluator"],
        verifiedAt=_now(),
    )


def _drive(path: Path, grant: _State, should_stop: Callable[[], bool]) -> None:
    failed_version = None
    reason = None
    while not should_stop():
        state = _read(path, grant.scope)
        if state is None or state.jobId != grant.jobId or not _active(state):
            return
        if _expired(state):
            _settle(path, grant, "expired", reason)
            return
        _, view = _access(grant.scope)
        if view.snapshotId != grant.snapshotId:
            _settle(path, grant, "failed", "snapshot_changed")
            return
        existing = grant.action == "import_existing"
        try:
            version = _download_version()
            if existing and version is None:
                _settle(path, grant, "failed", "file_missing")
                return
            if existing and version and version.revision != grant.baseline:
                raise santa_data_archive.DownloadChanged()
            if (
                version
                and (existing or version.content != grant.baseline)
                and version != failed_version
            ):
                data = santa_data_archive.read_version(version, settled=not existing)
                try:
                    dataset = _verify(data, view)
                except ValueError:
                    failed_version = version
                    raise
                if not should_stop():
                    _settle(path, grant, "verified", dataset=dataset, data=data)
                return
        except (FileNotFoundError, santa_data_archive.DownloadChanged):
            reason = "file_changed"
        except (OSError, ValueError):
            reason = "file_invalid"
        if existing:
            _settle(path, grant, "failed", reason)
            return
        sleep(_POLL_SECONDS)


def _keep_running() -> bool:
    return False


def _run(path: Path, state: _State, should_stop: Callable[[], bool]) -> None:
    try:
        with cross_process_file_lock(path.parent / f"worker-{state.jobId}", timeout=0):
            _drive(path, state, should_stop)
    except TimeoutError:
        return
    except (
        OSError,
        ValueError,
        campaigns.CampaignConflict,
        TeamNotFoundError,
        ResearchProjectNotFoundError,
    ) as exc:
        _LOG.warning("Santa data job %s stopped (%s)", state.jobId, type(exc).__name__)


def _schedule(
    path: Path, state: _State, should_stop: Callable[[], bool] = _keep_running
) -> None:
    context = copy_context()
    Thread(
        target=context.run,
        args=(_run, path, state, should_stop),
        daemon=True,
        name="kaggle-santa-data",
    ).start()


def recover_active(teams_root: Path, should_stop: Callable[[], bool]) -> int:
    """Reattach matching grants under the server's configured local operator."""
    actor = local_control_operator()
    if not operator_has_privileged_role(actor.roles):
        return 0
    resumed = 0
    suffix = f"kaggle/kg-*/{_STATE_PATH}"
    paths = chain(
        teams_root.glob(f"*/{suffix}"),
        teams_root.glob(f"*/research_projects/*/workspace/{suffix}"),
    )
    with server_operator_scope(actor.operator_id, roles=actor.roles):
        for path in paths:
            if should_stop():
                break
            try:
                state = _read(path)
                if (
                    not state
                    or not _active(state)
                    or state.authorizedBy != actor.operator_id
                ):
                    continue
                expected, _ = _access(state.scope)
                if path != expected:
                    continue
                _schedule(path, state, should_stop)
                resumed += 1
            except (
                OSError,
                ValueError,
                campaigns.CampaignConflict,
                TeamNotFoundError,
                ResearchProjectNotFoundError,
            ) as exc:
                _LOG.warning("Skipped Santa data recovery (%s)", type(exc).__name__)
    return resumed
