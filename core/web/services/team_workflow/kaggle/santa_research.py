"""Bounded Santa runs in the native Kaggle team's private campaign workspace."""

from __future__ import annotations

import io
import os
import time
import zipfile
from contextvars import copy_context
from pathlib import Path
from threading import Thread
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from core.infrastructure.file_lock import cross_process_file_lock
from core.research.kaggle import (
    santa,
    santa_archive,
    santa_study,
    santa_trials,
    study_store,
)
from core.research.kaggle.channels import digest

from ..research_runtime.operator_authorization import require_server_operator
from ..storage_durability import inter_process_lock
from . import campaigns, native_run, santa_data, santa_native, workspace

Action = Literal["start_proxy", "start_dataset", "stop"]
_ACTIVE = ("running", "stopping")


class Agent(BaseModel):
    role: str
    modelId: str = ""
    escalationReason: str = ""
    status: Literal["waiting", "running", "done", "failed"] = "waiting"
    note: str = ""


class Round(BaseModel):
    round: int
    a: int | None
    b: int | None
    best: int
    improved: int
    overlap: int
    plans: list[str]
    stepsSaved: int | None = None
    verdict: str = ""
    choice: str = ""
    decision: str = ""


class Comparison(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    steps: int = Field(ge=0, le=4096000)
    improved: int = Field(ge=0, le=1000)
    worse: int = Field(ge=0, le=1000)


class DatasetPolicy(BaseModel):
    lead: str
    solver: Literal["cpp", "python", "builtin"]
    blindRows: int = 0


class Status(BaseModel):
    status: Literal["idle", "running", "stopping", "completed", "stopped", "failed"] = (
        "idle"
    )
    runId: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    source: Literal["proxy", "dataset"] | None = None
    model: str = ""
    tokens: int = 0
    elapsedSeconds: int = 0
    importedReference: bool = False
    publicSteps: int | None = None
    blindRows: int = 0
    formalBest: int | None = None
    nextDatasetPolicy: DatasetPolicy | None = None
    datasetPolicyInvalid: bool = False
    phase: str = "preparing"
    round: int = 0
    roundLimit: int = 3
    calls: int = 0
    callLimit: int = 20
    rows: int = 0
    baseline: int | None = None
    best: int | None = None
    # Published leaderboard observation, not a guarantee or an official score.
    bronze: int = 123595
    bronzeAt: str = "2026-12-28T22:53:00+08:00"
    reason: str | None = None
    submissionEligible: Literal[False] = False
    agents: list[Agent] = Field(
        default_factory=lambda: [Agent(role=k) for k in native_run.ROLES]
    )
    rounds: list[Round] = Field(default_factory=list)
    proxyHistory: list[Comparison] = Field(default_factory=list, max_length=20)


def _location(scope):
    if scope.teamId != workspace.TEAM or scope.researchProjectId != "kaggle-santa-2026":
        raise PermissionError("command_forbidden")
    path, view = santa_data._access(scope)
    home = path.parent.parent / "santa-research"
    santa_data._unlinked(home)
    return home, view


def _identity(pid):
    # Never replay a dispatch after a restart. Linux start ticks distinguish PID reuse.
    try:
        return Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _current(home, scope, campaign=None):
    path = home / "current.json"
    santa_data._unlinked(path)
    if not path.exists():
        return Status()
    record = study_store.read(path)
    if (
        record["scope"] != scope.model_dump()
        or record["owner"] != require_server_operator().operator_id
    ):
        raise PermissionError("command_forbidden")
    view = Status.model_validate(record["view"])
    view.formalBest = None
    blind = (record.get("director") or {}).get("blind")
    view.blindRows = len(blind["ids"]) if blind else 0
    if (
        campaign
        and view.source == "dataset"
        and campaign.snapshotId == record["snapshotId"]
    ):
        from . import santa_resume

        key = record.get("artifacts", {}).get("puzzles.csv")
        if key and record["evaluator"] == santa.EVALUATOR:
            try:
                saved = santa_resume.best(home, record, key)
                if saved:
                    view.formalBest = saved[0]
            except OSError:
                pass  # Optional history must not block stop controls.
    if view.status in _ACTIVE:
        if (
            not record.get("startTicks")
            or _identity(record["pid"]) != record["startTicks"]
        ):
            view.status = "failed"
            view.reason = "worker_interrupted"
        elif (home / view.runId / "stop").exists():
            view.status = "stopping"
    return view


def status(scope):
    home, campaign = _location(scope)
    view = _current(home, scope, campaign)
    # The last worker may have used a one-off policy. Show the actual next default.
    view.nextDatasetPolicy = None
    view.datasetPolicyInvalid = False
    if (home / "director.json").exists():
        from . import santa_director

        try:
            ds = _dataset(scope, campaign)
            policy = santa_director.policy(home, _policy_identity(scope, campaign, ds))
            if policy:
                view.nextDatasetPolicy = DatasetPolicy(
                    lead=santa_director.label(policy),
                    solver="cpp"
                    if policy.get("cpp")
                    else "python"
                    if policy.get("authoring")
                    else "builtin",
                    blindRows=len(santa_director.blind_ids(policy)),
                )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            campaigns.CampaignConflict,
            PermissionError,
        ):
            view.datasetPolicyInvalid = True
    # Display only. The worker independently validates its input CSV.
    view.proxyHistory = []
    path = home / "proxy-comparison.json"
    if view.source == "dataset" or not path.exists():
        return view
    try:
        santa_data._unlinked(path)
        if not path.is_file() or path.stat().st_size > 16384:
            return view
        record = study_store.read(path)
        if (
            record["scope"] != scope.model_dump()
            or record["snapshotId"] != campaign.snapshotId
            or record["owner"] != require_server_operator().operator_id
            or record["proxy"] != santa_trials.PROXY_VERSION
        ):
            return view
        rows = record["comparisons"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
            return view
        history = [Comparison.model_validate(row, strict=True) for row in rows]
        if any(row.improved + row.worse > 1000 for row in history):
            return view
        if view.importedReference and view.baseline not in (None, history[-1].steps):
            return view
        view.proxyHistory = history
    except (OSError, TypeError, KeyError, ValueError, RecursionError):
        # The optional offline comparison must never disable run controls.
        pass
    return view


def _policy_identity(scope, view, ds):
    return {
        "scope": scope.model_dump(),
        "owner": require_server_operator().operator_id,
        "snapshotId": view.snapshotId,
        "sourceId": ds.archiveSha256,
    }


def _dataset(scope, view):
    path, _ = santa_data._access(scope)
    record = santa_data._read(path, scope)
    if not record or record.result.status != "verified" or not record.result.dataset:
        raise campaigns.CampaignConflict("先核验 Santa 题集")
    if record.authorizedBy != require_server_operator().operator_id:
        raise PermissionError("command_forbidden")
    ds = record.result.dataset
    if (
        ds.snapshotId != view.snapshotId
        or not ds.contract
        or ds.contract != santa_study.contract(view.snapshot)
    ):
        raise campaigns.CampaignConflict("请按当前比赛版本重新核验题集")
    return ds


def _load_data(scope, ds):
    if not ds:
        return santa_trials.proxy()
    path, _ = santa_data._access(scope)
    archive = santa_data._artifact(path, ds.archiveSha256)
    santa_data._check_artifact(archive, ds)
    with archive.open("rb") as stream:
        raw = stream.read(santa_archive.MAX_ARCHIVE + 1)
    if digest(raw) != ds.archiveSha256:
        raise campaigns.CampaignConflict("题集已变化")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        names = ["puzzles.csv", "sample_submission.csv"]
        inputs = [z.read(name) for name in names]
    if any(
        digest(data) != ds.hashes[name]
        for data, name in zip(inputs, names, strict=True)
    ):
        raise campaigns.CampaignConflict("题集摘要不一致")
    return tuple(inputs)


class Run:
    def __init__(self, home, scope, snapshot, ds, bindings):
        self.view = Status(
            status="running",
            source="dataset" if ds else "proxy",
            runId=uuid4().hex,
            model=", ".join(dict.fromkeys(row["modelId"] for row in bindings.values())),
        )
        if bindings and all("routes" in row for row in bindings.values()):
            for agent in self.view.agents:
                agent.modelId = bindings[agent.role]["routes"]["base"]["modelId"]
            self.view.model = ", ".join(
                dict.fromkeys(a.modelId for a in self.view.agents)
            )
        self.scope = scope
        self.ds = ds
        self.bindings = bindings
        self.home = home
        self.folder = home / self.view.runId
        self.folder.mkdir(mode=0o700)
        self.snapshot = snapshot
        self.stop = self.folder / "stop"
        self.deadline = time.monotonic() + 3600
        self.record = {
            "scope": scope.model_dump(),
            "owner": require_server_operator().operator_id,
            "snapshotId": snapshot,
            "sourceId": ds.archiveSha256 if ds else santa_trials.PROXY_VERSION,
            "pid": os.getpid(),
            "startTicks": _identity(os.getpid()),
            "startedAt": time.time(),
            "evaluator": santa.EVALUATOR,
            "calls": [],
            "history": [],
        }

    @classmethod
    def restore(cls, home, scope, view, record):
        """Reattach only the worker pinned at admission, never a replacement."""
        run = cls.__new__(cls)
        run.view, run.record = view, record
        run.scope, run.home = scope, home
        run.ds, run.bindings = None, {}
        run.folder = home / view.runId
        santa_data._unlinked(run.folder)
        run.snapshot, run.stop = record["snapshotId"], run.folder / "stop"
        elapsed = max(0.0, time.time() - record["startedAt"])
        run.deadline = time.monotonic() + 3600 - elapsed
        return run

    def save(self):
        self.view.elapsedSeconds = max(0, int(time.time() - self.record["startedAt"]))
        self.view.tokens = sum(
            receipt.get("inputTokens", 0) + receipt.get("outputTokens", 0)
            for call in self.record["calls"]
            if (receipt := call.get("receipt")) and receipt.get("usageKnown")
        )
        self.record["view"] = self.view.model_dump()
        self.record["updatedAt"] = time.time()
        study_store.write(self.folder / "run.json", self.record)
        study_store.write(self.home / "current.json", self.record)

    def stopped(self):
        return self.stop.exists() or time.monotonic() >= self.deadline

    def check(self):
        if self.stopped():
            raise InterruptedError
        if _location(self.scope)[1].snapshotId != self.snapshot:
            raise campaigns.CampaignConflict("比赛版本已变化")

    def _inputs(self):
        puzzles, initial = _load_data(self.scope, self.ds)
        if self.ds is None:
            # Only a server-provisioned, campaign-local checkpoint for these exact
            # synthetic puzzles. execute() fully replays it before any model call.
            path = self.home / f"proxy-{digest(puzzles)}.csv"
            santa_data._unlinked(path)
            if path.exists():
                if not path.is_file() or path.stat().st_size > 64 << 20:
                    raise ValueError("合成题对照文件无效")
                initial = path.read_bytes()
                self.view.importedReference = True
        else:
            from .santa_recall import public_start

            initial = public_start(self, puzzles, initial)
        return puzzles, initial

    def drive(self):
        from .santa_driver import execute

        try:
            self.check()
            if self.view.source == "dataset":
                from . import santa_director

                if santa_director.policy(
                    self.home, self.record, self.record.get("policyDigest")
                ) != self.record.get("director"):
                    raise ValueError("研究负责人配置已改变")
            execute(self, *self._inputs())
            self.check()
            self.view.status = "completed"
        except InterruptedError:
            self.view.status = "stopped"
            self.view.reason = "operator_stopped" if self.stop.exists() else "deadline"
        except Exception as exc:  # noqa: BLE001 - persist a bounded failure for the detached worker
            self.view.status = "failed"
            self.view.reason = self.view.reason or type(exc).__name__
        finally:
            for agent in self.view.agents:
                if agent.status == "running":
                    agent.status = "failed"
            self.view.phase = "done"
            with cross_process_file_lock(self.home / "command"):
                if self.stop.exists():
                    self.view.status = "stopped"
                    self.view.reason = "operator_stopped"
                self.save()
            campaigns._event(
                self.scope.campaignId,
                "santa_research",
                self.view.status,
                runId=self.view.runId,
                calls=self.view.calls,
            )


def _schedule(run):
    if os.getenv("VIBELUTION_RESEARCH_WORKER_MODE") == "systemd":
        from .santa_process import launch

        launch(run)
        return
    Thread(
        target=copy_context().run,
        args=(run.drive,),
        name="kaggle-santa-research",
        daemon=True,
    ).start()


def command(
    scope, action, snapshot_id, run_id, *, role_models=None, policy_digest=None
):
    # Local admission only. The web request schema accepts no policy path or digest.
    if policy_digest is not None and action != "start_dataset":
        raise campaigns.CampaignConflict("单批策略仅用于正式题集")
    home, _ = _location(scope)
    home.mkdir(mode=0o700, exist_ok=True)
    with (
        cross_process_file_lock(home / "command"),
        inter_process_lock(home.parent / "update"),
    ):
        _, view = _location(scope)
        current = _current(home, scope)
        if current.runId != run_id:
            raise campaigns.CampaignConflict("运行已更新，请刷新")
        if action == "stop":
            if current.status in _ACTIVE:
                target = home / current.runId / "stop"
                santa_data._unlinked(target)
                target.touch(mode=0o600, exist_ok=True)
                current.status = "stopping"
            return current
        campaigns._expect(view, snapshot_id)
        if current.status in _ACTIVE or action not in ("start_dataset", "start_proxy"):
            raise campaigns.CampaignConflict("研究任务已在运行或操作无效")
        ds = _dataset(scope, view) if action == "start_dataset" else None
        director = None
        if ds:
            from . import santa_director

            try:
                director = santa_director.policy(
                    home, _policy_identity(scope, view, ds), policy_digest
                )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise campaigns.CampaignConflict(
                    "请核对当前题集科研负责人配置"
                ) from exc
            if director and role_models is not None:
                raise campaigns.CampaignConflict(
                    "该题集已绑定专用科研负责人，不可同时覆盖五个角色"
                )
        scouting = bool(director and director.get("scouting"))
        bindings = (
            santa_native.bindings(scope.teamId, scouting=True)
            if scouting
            else santa_native.bindings(scope.teamId)
        )
        if role_models is not None:
            try:
                bindings = santa_native.configure(bindings, role_models)
            except ValueError as exc:
                raise campaigns.CampaignConflict(str(exc)) from exc
        run = Run(home, scope, view.snapshotId, ds, bindings)
        if director:
            run.record["director"] = director
            if policy_digest:
                run.record["policyDigest"] = policy_digest
            if director.get("blind"):
                run.view.blindRows = len(director["blind"]["ids"])
            if scouting:
                run.view.agents = [a for a in run.view.agents if a.role in bindings]
            for agent in run.view.agents:
                agent.modelId = (
                    santa_director.label(director)
                    if agent.role == "lead"
                    else bindings[agent.role]["modelId"]
                )
            run.view.model = ", ".join(
                dict.fromkeys(agent.modelId for agent in run.view.agents)
            )
        if role_models is not None:
            run.record["roleModels"] = {
                key: {
                    "modelRef": row["routes"]["base"]["modelId"],
                    "escalateTo": row["routes"].get("upgrade", {}).get("modelId"),
                }
                for key, row in bindings.items()
            }
        run.save()
        try:
            _schedule(run)
        except Exception:
            run.view.status = "failed"
            run.view.reason = "worker_unavailable"
            run.save()
            raise
        return run.view.model_copy(deep=True)
