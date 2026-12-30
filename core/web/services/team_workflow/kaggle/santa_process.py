"""Run a single, already admitted campaign in a separate Linux user scope.

The workbench owns admission. The worker can only consume the pristine record
bearing its own OS identity, current operator and original model bindings.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

from core.infrastructure.canonical_json import sha256_hex
from core.infrastructure.file_lock import cross_process_file_lock
from core.research.kaggle import santa_trials, study_store
from scripts.windowless_subprocess import no_window_subprocess_kwargs

from ..research_runtime.operator_authorization import (
    local_control_operator,
    server_operator_scope,
)
from ..research_runtime.operator_permissions import operator_has_privileged_role
from . import santa_data, santa_native
from . import santa_research as research


def launch(run: research.Run) -> None:
    # Parent holds the campaign command lock until the PID has been published.
    # systemd-run --scope execs the program in place and inherits the official
    # service environment. No model credentials or operator claims in argv.
    unit = f"vibelution-research-{run.view.runId}.scope"
    process = subprocess.Popen(
        [
            "/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect",
            "--unit=" + unit, "--", sys.executable, "-B", "-m", __name__,
            run.scope.campaignId, run.view.runId,
        ],
        cwd=Path(__file__).resolve().parents[5],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **no_window_subprocess_kwargs(),
    )
    Thread(target=process.wait, name="research-worker-reaper", daemon=True).start()
    ticks = research._identity(process.pid)
    if not ticks:
        raise RuntimeError("worker_unavailable")
    run.record.update(pid=process.pid, startTicks=ticks, bindingHash=sha256_hex(run.bindings))
    run.save()


def _accept(scope: santa_data.Scope, run_id: str) -> research.Run:
    home, _ = research._location(scope)
    with cross_process_file_lock(home / "command"):
        _, campaign = research._location(scope)
        view = research._current(home, scope)
        record = study_store.read(home / "current.json")
        if (
            record["pid"] != os.getpid()
            or not record["startTicks"]
            or record["startTicks"] != research._identity(os.getpid())
            or view.runId != run_id
            or view.status not in ("running", "stopping")
            or record["calls"]
            or record.get("workerAccepted")
            or record["snapshotId"] != campaign.snapshotId
        ):
            raise PermissionError("stale_worker")
        run = research.Run.restore(home, scope, view, record)
        run.record["workerAccepted"] = True
        run.save()
        return run


@contextmanager
def session_runtime():
    """Use the official directory without running the web startup recovery sweep."""
    from core.web.services import session_service as sessions
    from core.web.services.session import directory_runtime

    if directory_runtime.is_directory_store_open() or not sessions.begin_session_service_lifecycle()["opened"]:
        raise RuntimeError("session_worker_not_clean")
    try:
        status = directory_runtime.initialize_session_directory_runtime(
            project_root=Path(sessions.PROJECT_ROOT), attach_only=True,
        )
        if status.status != "ready":
            raise RuntimeError("session_directory_unavailable")
        yield
    finally:
        sessions.shutdown_session_service(deadline=time.monotonic() + 5)
        directory_runtime.shutdown_session_directory_runtime(timeout=5)


def execute(scope: santa_data.Scope, run_id: str) -> None:
    run = _accept(scope, run_id)
    try:
        run.check()
        if (run.record.get("director") or {}).get("scouting"):
            run.bindings = santa_native.bindings(scope.teamId, scouting=True)
        else:
            run.bindings = santa_native.bindings(scope.teamId)
        if "roleModels" in run.record:
            run.bindings = santa_native.configure(run.bindings, run.record["roleModels"])
        if sha256_hex(run.bindings) != run.record["bindingHash"]:
            raise ValueError("member_changed")
        if run.view.source == "dataset":
            run.ds = research._dataset(scope, research._location(scope)[1])
        if (run.ds.archiveSha256 if run.ds else santa_trials.PROXY_VERSION) != run.record["sourceId"]:
            raise ValueError("input_changed")
    except InterruptedError:
        run.view.status = "stopped"
        run.view.reason = "operator_stopped" if run.stop.exists() else "deadline"
    except Exception:  # noqa: BLE001 - record a terminal worker failure at the process boundary
        run.view.status = "failed"
        run.view.reason = "worker_validation_failed"
    else:
        run.drive()
        return
    with cross_process_file_lock(run.home / "command"):
        run.view.phase = "done"
        run.save()


if __name__ == "__main__":
    actor = local_control_operator()
    if not operator_has_privileged_role(actor.roles):
        raise PermissionError("command_forbidden")
    with server_operator_scope(actor.operator_id, roles=actor.roles), session_runtime():
        execute(santa_data.Scope(
            teamId=research.workspace.TEAM, researchProjectId="kaggle-santa-2026", campaignId=sys.argv[1],
        ), sys.argv[2])
