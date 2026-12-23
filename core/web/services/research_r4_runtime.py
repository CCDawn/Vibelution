"""Per-application Dawn resident ownership. The fixture cannot select a real model or rent a GPU."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config.models import ResearchR4RuntimeConfig
from core.web.services import research_r3_runtime, team_service
from core.web.services.research_dawn_resident import (
    PROTOCOL_SCHEMA,
    DawnResidentSupervisor,
    read_resident_applied_watermark,
    read_resident_journal_page,
)
from core.web.services.research_dawn_runtime_service import (
    DawnCompatibilityManifest,
    ResearchDawnLeaseError,
    ResearchDawnRuntimeService,
)

logger = logging.getLogger(__name__)
_RUNTIME = "dawn-cpu-fixture"
_STREAM = "resident-journal"
_VERSION = "synthetic-fixture-v1"
_MSA2_LINK_TEAM_ID = "dawn"
_MSA2_LINK_REMOTE_PORT = 19443
_MSA2_LINK_SHUTDOWN_TIMEOUT_SECONDS = 5.0
_MANIFEST = DawnCompatibilityManifest(
    architecture_version=_VERSION,
    state_shape="fixture",
    tokenizer="fixture",
    template="fixture",
    kv_semantics="fixture",
    runtime_protocol=PROTOCOL_SCHEMA,
)


class ResidentBusy(RuntimeError):
    pass


class TeamResident:
    """One stable journal stream per team, with a different fenced lease on each launch."""

    def __init__(self, team_id: str, config: ResearchR4RuntimeConfig):
        paths = research_r3_runtime.load_research_r3_runtime_config()
        base = (
            research_r3_runtime.resolve_research_r3_storage_paths(
                team_id, data_dir=paths.data_dir, artifact_dir=paths.artifact_dir
            ).team_root
            / "resident"
        )
        self.workspace: Path = base / "session"
        self.service = ResearchDawnRuntimeService(
            base / "control.sqlite3",
            base / "checkpoints",
            busy_timeout_ms=min(1000, config.lease_ttl_ms // 5),
        )
        self.key = {"team_id": team_id, "runtime_id": _RUNTIME}
        self.stream = dict(**self.key, holder_id=_STREAM)
        self.service.register_runtime(
            **self.key,
            model_id=_RUNTIME,
            desired_active_version=_VERSION,
            compatibility_manifest=_MANIFEST,
        )
        self.supervisor = DawnResidentSupervisor(
            dawn_root=paths.dawn_root or None,
            python_executable=paths.dawn_python or None,
            workspace_root=base,
            default_idle_timeout=config.idle_timeout_seconds,
        )
        self.ttl_ms = config.lease_ttl_ms
        self.owned_epoch: int | None = None
        self.thread: threading.Thread | None = None
        self.stop = threading.Event()
        self.phase = "idle"
        self.error: str | None = None

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def status(self) -> dict[str, Any]:
        # Sample liveness first. Once a response reports the child stopped,
        # it must include the final sleep decision, cursor and lease release.
        running = self.running()
        state = self.service.get_runtime(**self.key)
        lease = self.service.get_active_lease(**self.key)
        ack = self.service.get_ack_cursor(**self.stream)
        return {
            "teamId": state.team_id,
            "runtimeId": state.runtime_id,
            "syntheticFixture": True,
            "realLing": False,
            "device": "cpu",
            "running": running,
            "phase": self.phase,
            "error": self.error,
            "leaseEpoch": lease.fencing_epoch if lease else None,
            "acknowledged": ack.acked_sequence if ack else 0,
            "runtime": asdict(state),
        }

    def _check_stream(self) -> None:
        # One durable DB ack may lead the file watermark when interrupted
        # between the callback and the runner's fsync. The inverse is unsafe.
        ack = self.service.get_ack_cursor(**self.stream)
        committed = ack.acked_sequence if ack else 0
        if not self.workspace.exists():
            if committed:
                raise ResidentBusy("resident journal missing")
            return
        applied = read_resident_applied_watermark(self.workspace)
        if committed - applied not in (0, 1):
            raise ResidentBusy("control and journal cursors diverged")
        if committed:
            page = read_resident_journal_page(
                self.workspace,
                after_sequence=committed - 1,
                limit=1,
            )
            stored = self.service.read_replay(
                **self.stream,
                after_sequence=committed - 1,
                limit=1,
            ).observations
            if (
                not page.records
                or not stored
                or (
                    page.records[0]["dawn_receipt_sha256"]
                    != stored[0].payload["dawn_receipt_sha256"]
                )
            ):
                raise ResidentBusy("resident journal identity changed")

    def start(self, max_events: int | None) -> None:
        if self.running():
            raise ResidentBusy("resident already active")
        state = self.service.get_runtime(**self.key)
        if state.status != "awake" or state.safety_state != "ready":
            raise ResidentBusy("runtime requires recovery or sleep review")
        lease = self.service.acquire_lease(**self.stream, ttl_ms=self.ttl_ms)
        fence = dict(**self.stream, fencing_epoch=lease.fencing_epoch)
        try:
            self._check_stream()
        except BaseException:
            self.service.release_lease(**fence, reason="stream check failed")
            raise
        self.owned_epoch = lease.fencing_epoch
        self.stop.clear()
        self.phase, self.error = "starting", None
        self.thread = threading.Thread(
            target=self._execute,
            args=(fence, max_events),
            name="research-dawn-resident",
            daemon=True,
        )
        try:
            self.thread.start()
        except BaseException:
            self.phase = "failed"
            self.service.release_lease(**fence)
            raise

    def _renew(self, fence: dict[str, Any]) -> None:
        while not self.stop.wait(self.ttl_ms / 3000):
            try:
                self.service.renew_lease(**fence)
            except Exception as exc:  # noqa: BLE001 - report only the exception class across the worker boundary
                self.error = type(exc).__name__
                self.stop.set()
                return

    def _observe(self, fence: dict[str, Any], event: dict[str, Any]) -> None:
        # Live frames contain additional fields absent from the durable replay.
        # Only persist fields that are identical on both paths.
        seq = event["local_sequence"]
        captured = datetime.fromisoformat(event["timestamp"])
        minute = captured.replace(second=0, microsecond=0)
        if self.phase == "starting":
            state = self.service.get_runtime(**self.key)
            if state.loaded_version is None:
                self.service.report_loaded_version(
                    **fence,
                    loaded_version=_VERSION,
                    parameter_epoch=1,
                    runtime_generation=1,
                    compatibility_manifest=_MANIFEST,
                )
            self.phase = "running"
        payload = {
            k: event[k]
            for k in (
                "event_id",
                "session_revision",
                "neural_state_sha256",
                "parameter_epoch",
                "completed_reads",
                "sleep_requested",
                "result_status",
                "neural_advanced",
                "recovery_step",
                "dawn_receipt_sha256",
            )
        }
        self.service.append_observation(
            **fence,
            local_sequence=seq,
            idempotency_key=f"journal-{seq}",
            event_type=event["kind"],
            captured_at=captured,
            payload=payload,
        )
        self.service.record_telemetry(
            **fence,
            batch_id=f"journal-{seq}",
            bucket_start=minute,
            bucket_end=minute + timedelta(minutes=1),
            ticks=1,
            neural_updates=int(event["neural_advanced"]),
            sleep_requests=int(event["sleep_requested"]),
        )
        self.service.acknowledge_observations(**fence, up_to_sequence=seq)

    def _execute(self, fence: dict[str, Any], max_events: int | None) -> None:
        renew = threading.Thread(
            target=self._renew,
            args=(fence,),
            name="research-dawn-heartbeat",
            daemon=True,
        )
        try:
            renew.start()
            result = self.supervisor.run(
                self.workspace,
                instance_id=_RUNTIME,
                max_events=max_events,
                stop_event=self.stop,
                on_step=lambda event: self._observe(fence, event),
            )
            if result.sleep_request:
                request = result.sleep_request["requests"][0]
                state = self.service.get_runtime(**self.key)
                self.service.request_sleep(
                    **fence,
                    decision_id=request["decision_id"],
                    base_parameter_epoch=state.parameter_epoch,
                    source_revision=request["source_revision"]
                    if request["source_revision"] is not None
                    else result.session_revision,
                    evidence={"requests": result.sleep_request["requests"]},
                )
            self.phase = result.status
        except Exception as exc:  # noqa: BLE001 - report only the exception class across the worker boundary
            self.error = type(exc).__name__
            logger.warning("Dawn resident stopped (%s)", self.error)
        finally:
            self.stop.set()
            if renew.ident is not None:
                renew.join()
            try:
                self.service.release_lease(**fence)
            except ResearchDawnLeaseError:
                self.error = self.error or "LeaseLost"
            except Exception as exc:  # noqa: BLE001 - report only the exception class across the worker boundary
                self.error = type(exc).__name__
            if self.error:
                self.phase = "failed"


class ResidentFleet:
    def __init__(self, config: ResearchR4RuntimeConfig):
        self.config = config
        self._lock = threading.RLock()
        self._teams: dict[str, TeamResident] = {}
        self._closed = False

    def team(self, team_id: str) -> TeamResident:
        if not self.config.enabled or team_id not in self.config.team_ids:
            raise PermissionError("team is not enabled for R4")
        team_service.get_team(team_id)
        with self._lock:
            if self._closed:
                raise ResidentBusy("resident service is stopping")
            if team_id not in self._teams:
                self._teams[team_id] = TeamResident(team_id, self.config)
            return self._teams[team_id]

    def status(self, team_id: str) -> dict[str, Any]:
        team = self.team(team_id)
        with self._lock:
            return team.status()

    def start(self, team_id: str, max_events: int | None) -> dict[str, Any]:
        team = self.team(team_id)
        with self._lock:
            if (
                self._closed
                or sum(t.running() for t in self._teams.values())
                >= self.config.max_parallel
            ):
                raise ResidentBusy("resident service closed or at capacity")
            team.start(max_events)
            return team.status()

    def stop(self, team_id: str, epoch: int) -> dict[str, Any]:
        team = self.team(team_id)
        with self._lock:
            lease = team.service.get_active_lease(**team.key)
            if (
                not team.running()
                or not lease
                or lease.fencing_epoch != epoch
                or epoch != team.owned_epoch
            ):
                raise ResidentBusy("resident lease changed or inactive")
            team.stop.set()
            return team.status()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            teams = list(self._teams.values())
            for team in teams:
                team.stop.set()
        for team in teams:
            if team.running():
                team.thread.join()
            team.service.close()


def load_config() -> ResearchR4RuntimeConfig:
    from config.settings import get_config

    return ResearchR4RuntimeConfig.model_validate(
        getattr(getattr(get_config(), "research", None), "r4", None) or {}
    )


def _msa2_link_settings(config: ResearchR4RuntimeConfig) -> tuple[Path, int] | None:
    if os.name != "nt" or not config.enabled:
        return None
    if not config.team_ids or any(
        team_id != _MSA2_LINK_TEAM_ID for team_id in config.team_ids
    ):
        return None
    port = config.msa2_link_backend_port
    if port == 0:
        return None
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("invalid Dawn msa2 backend port")
    raw_path = config.worker_token_file
    if not isinstance(raw_path, str) or not raw_path:
        raise ValueError("invalid Dawn msa2 worker token path")
    worker_key = Path(raw_path)
    if not worker_key.is_absolute() or worker_key.name != "worker.key":
        raise ValueError("invalid Dawn msa2 worker token path")
    return worker_key.parent, port


def _serve_msa2_link(
    directory: Path, backend_port: int, should_stop: Callable[[], bool]
) -> None:
    try:
        from scripts import research_r4_link

        research_r4_link.serve(
            directory,
            backend_port,
            _MSA2_LINK_REMOTE_PORT,
            should_stop=should_stop,
        )
    except Exception as exc:  # noqa: BLE001 - keep optional relay failures isolated
        logger.warning("Dawn msa2 relay stopped (%s)", type(exc).__name__)


def serve_residents(app: Any, *, should_stop: Callable[[], bool]) -> None:
    config = load_config()
    if not config.enabled or not config.team_ids:
        return
    fleet = ResidentFleet(config)
    app.state.research_r4 = fleet
    link_stop = threading.Event()
    link_thread: threading.Thread | None = None
    try:
        if not should_stop():
            try:
                settings = _msa2_link_settings(config)
            except Exception as exc:  # noqa: BLE001 - reject only the optional relay
                logger.warning(
                    "Dawn msa2 relay configuration rejected (%s)",
                    type(exc).__name__,
                )
                settings = None
            if settings is not None:
                directory, backend_port = settings

                def _link_should_stop() -> bool:
                    return link_stop.is_set() or should_stop()

                link_thread = threading.Thread(
                    target=_serve_msa2_link,
                    args=(directory, backend_port, _link_should_stop),
                    name="research-r4-msa2-link",
                    daemon=True,
                )
                try:
                    link_thread.start()
                except Exception as exc:  # noqa: BLE001 - keep R4 residents running
                    logger.warning("Dawn msa2 relay unavailable (%s)", type(exc).__name__)
                    link_thread = None
        while not should_stop():
            time.sleep(0.05)
    finally:
        link_stop.set()
        if link_thread is not None:
            link_thread.join(timeout=_MSA2_LINK_SHUTDOWN_TIMEOUT_SECONDS)
            if link_thread.is_alive():
                logger.warning("Dawn msa2 relay shutdown timed out")
        app.state.research_r4 = None
        fleet.close()
