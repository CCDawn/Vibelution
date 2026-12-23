"""R4 常驻 Dawn 运行时控制面服务的定向 SQLite 验收测试。"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.web.services import research_dawn_runtime_service as runtime_module
from core.web.services.research_dawn_runtime_service import (
    DawnCheckpointManifest,
    DawnCheckpointRetentionPolicy,
    DawnCompatibilityManifest,
    DawnRuntimeActivationReceipt,
    DawnSleepAdoptionReceipt,
    DawnSleepRecoveryReceipt,
    ResearchDawnArtifactAuthorizationError,
    ResearchDawnCheckpointConflictError,
    ResearchDawnCheckpointError,
    ResearchDawnCompatibilityError,
    ResearchDawnConflictError,
    ResearchDawnIdempotencyConflictError,
    ResearchDawnLeaseError,
    ResearchDawnNotFoundError,
    ResearchDawnPayloadError,
    ResearchDawnRetentionError,
    ResearchDawnRuntimeService,
    ResearchDawnSchemaError,
    ResearchDawnSleepError,
    ResearchDawnTelemetryError,
)
from core.web.services.research_ledger_service import Actor, Role
from core.web.services.research_registry_service import ResearchRegistryService

TEAM = "team-r4"
OTHER_TEAM = "team-r4-other"
RUNTIME = "dawn-runtime-1"
MODEL = "dawn-model"
HOLDER_A = "holder-a"
HOLDER_B = "holder-b"


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, milliseconds: int) -> None:
        self.current += timedelta(milliseconds=milliseconds)


class FakeTensor:
    """无需导入 torch/numpy 的张量替身。"""


def _compat(**overrides: Any) -> DawnCompatibilityManifest:
    values: dict[str, Any] = {
        "architecture_version": "dawn-arch-v1",
        "state_shape": {"layers": 4, "hidden": 64},
        "tokenizer": {"vocabSize": 32000, "sha256": "a" * 64},
        "template": {"chat": "dawn-chat-v1"},
        "kv_semantics": {"layout": "gqa-v1", "dtype": "bf16"},
        "runtime_protocol": "dawn-runtime-protocol-v1",
    }
    values.update(overrides)
    return DawnCompatibilityManifest(**values)


COMPAT = _compat()


def _make_service(
    tmp_path: Path, clock: FakeClock | None = None
) -> tuple[ResearchDawnRuntimeService, Path, Path]:
    database_path = tmp_path / "dawn_runtime.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    service = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=clock or FakeClock(),
        busy_timeout_ms=5000,
    )
    return service, database_path, checkpoint_root


def _register_runtime(
    service: ResearchDawnRuntimeService,
    *,
    team_id: str = TEAM,
    runtime_id: str = RUNTIME,
    desired: str = "v1",
    model_id: str = MODEL,
    manifest: DawnCompatibilityManifest = COMPAT,
):
    return service.register_runtime(
        team_id=team_id,
        runtime_id=runtime_id,
        model_id=model_id,
        desired_active_version=desired,
        compatibility_manifest=manifest,
        actor_id="operator-1",
    )


def _loaded_runtime(
    service: ResearchDawnRuntimeService,
    *,
    team_id: str = TEAM,
    runtime_id: str = RUNTIME,
    desired: str = "v1",
    loaded: str = "v1",
    generation: int = 1,
    parameter_epoch: int = 1,
    ttl_ms: int = 60_000,
    artifact_digest: str | None = None,
):
    _register_runtime(
        service,
        team_id=team_id,
        runtime_id=runtime_id,
        desired=desired,
    )
    lease = service.acquire_lease(
        team_id=team_id,
        runtime_id=runtime_id,
        holder_id=HOLDER_A,
        ttl_ms=ttl_ms,
    )
    snapshot = service.report_loaded_version(
        team_id=team_id,
        runtime_id=runtime_id,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version=loaded,
        parameter_epoch=parameter_epoch,
        runtime_generation=generation,
        compatibility_manifest=COMPAT,
        artifact_digest=artifact_digest,
    )
    return lease, snapshot


def _checkpoint_manifest(
    checkpoint_root: Path,
    relative_path: str,
    content: bytes,
    *,
    checkpoint_id: str,
    generation: int,
    parameter_epoch: int,
    loaded_version: str = "v1",
    session_revision: int = 1,
    compatibility: DawnCompatibilityManifest = COMPAT,
    artifact_digest: str | None = None,
) -> DawnCheckpointManifest:
    path = checkpoint_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return DawnCheckpointManifest(
        checkpoint_id=checkpoint_id,
        relative_path=relative_path,
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        runtime_generation=generation,
        parameter_epoch=parameter_epoch,
        session_revision=session_revision,
        loaded_version=loaded_version,
        compatibility_manifest=compatibility,
        artifact_digest=artifact_digest,
    )


def _adopt_sleep_checkpoint(
    service: ResearchDawnRuntimeService,
    *,
    lease_epoch: int,
    decision_id: str,
    manifest: DawnCheckpointManifest,
    holder_id: str = HOLDER_A,
    team_id: str = TEAM,
    runtime_id: str = RUNTIME,
    receipt_id: str | None = None,
):
    """按生产调用顺序模拟：begin_sleep_adoption -> 外部真实加载 -> confirm_sleep_adoption(receipt)。"""

    started = service.begin_sleep_adoption(
        team_id=team_id,
        runtime_id=runtime_id,
        holder_id=holder_id,
        fencing_epoch=lease_epoch,
        decision_id=decision_id,
        checkpoint_id=manifest.checkpoint_id,
        new_runtime_generation=manifest.runtime_generation,
        new_parameter_epoch=manifest.parameter_epoch,
    )
    assert started.adoption_state == "loading"
    assert started.adoption_attempt_id is not None
    receipt = DawnSleepAdoptionReceipt(
        receipt_id=receipt_id or f"receipt-{decision_id}",
        attempt_id=started.adoption_attempt_id,
        decision_id=decision_id,
        checkpoint_id=manifest.checkpoint_id,
        runtime_generation=manifest.runtime_generation,
        parameter_epoch=manifest.parameter_epoch,
        loaded_version=manifest.loaded_version,
        checkpoint_sha256=manifest.sha256,
        artifact_digest=manifest.artifact_digest,
    )
    return service.confirm_sleep_adoption(
        team_id=team_id,
        runtime_id=runtime_id,
        holder_id=holder_id,
        fencing_epoch=lease_epoch,
        decision_id=decision_id,
        receipt=receipt,
    )


def _issue_sleep_grant(
    service: ResearchDawnRuntimeService,
    *,
    lease_epoch: int,
    decision_id: str,
    checkpoint_id: str,
    holder_id: str = HOLDER_A,
    team_id: str = TEAM,
    runtime_id: str = RUNTIME,
):
    return service.issue_checkpoint_generation_grant(
        team_id=team_id,
        runtime_id=runtime_id,
        holder_id=holder_id,
        fencing_epoch=lease_epoch,
        decision_id=decision_id,
        checkpoint_id=checkpoint_id,
    )


def _register_sleep_checkpoint(
    service: ResearchDawnRuntimeService,
    *,
    lease_epoch: int,
    decision_id: str,
    manifest: DawnCheckpointManifest,
    holder_id: str = HOLDER_A,
    team_id: str = TEAM,
    runtime_id: str = RUNTIME,
):
    grant = _issue_sleep_grant(
        service,
        lease_epoch=lease_epoch,
        decision_id=decision_id,
        checkpoint_id=manifest.checkpoint_id,
        holder_id=holder_id,
        team_id=team_id,
        runtime_id=runtime_id,
    )
    return service.register_checkpoint(
        team_id=team_id,
        runtime_id=runtime_id,
        holder_id=holder_id,
        fencing_epoch=lease_epoch,
        manifest=manifest,
        generation_grant=grant,
    )


def _seed_gc_old_and_latest(
    service: ResearchDawnRuntimeService,
    checkpoint_root: Path,
    *,
    prefix: str = "gc",
) -> tuple[Any, DawnCheckpointManifest, DawnCheckpointManifest]:
    lease, _ = _loaded_runtime(service, ttl_ms=10_000_000)
    old = _checkpoint_manifest(
        checkpoint_root,
        f"files/{prefix}-old.bin",
        f"{prefix}-old".encode(),
        checkpoint_id=f"{prefix}-old",
        generation=1,
        parameter_epoch=1,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=old,
    )
    service.set_desired_active_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        desired_active_version="v2",
    )
    service.report_loaded_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version="v2",
        parameter_epoch=2,
        runtime_generation=2,
        compatibility_manifest=COMPAT,
    )
    latest = _checkpoint_manifest(
        checkpoint_root,
        f"files/{prefix}-latest.bin",
        f"{prefix}-latest".encode(),
        checkpoint_id=f"{prefix}-latest",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=latest,
    )
    return lease, old, latest


def test_runtime_lifecycle_desired_loaded_history_and_reopen(tmp_path: Path) -> None:
    clock = FakeClock()
    service, database_path, checkpoint_root = _make_service(tmp_path, clock)
    initial = _register_runtime(service, desired="v1")
    assert initial.status == "awake"
    assert initial.loaded_version is None
    assert initial.parameter_epoch == 0
    assert initial.runtime_generation == 0
    assert initial.desired_matches_loaded is False

    desired = service.set_desired_active_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        desired_active_version="v2",
        actor_id="operator-2",
        expected_revision=initial.revision,
    )
    assert desired.desired_active_version == "v2"
    assert desired.loaded_version is None
    assert desired.desired_matches_loaded is False

    lease = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=60_000
    )
    loaded_v1 = service.report_loaded_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version="v1",
        parameter_epoch=1,
        runtime_generation=1,
        compatibility_manifest=COMPAT,
    )
    assert loaded_v1.desired_active_version == "v2"
    assert loaded_v1.loaded_version == "v1"
    assert loaded_v1.desired_matches_loaded is False
    assert loaded_v1.loaded_compatibility_manifest == COMPAT

    with pytest.raises(ResearchDawnCompatibilityError) as incompatible:
        service.report_loaded_version(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            loaded_version="v3",
            parameter_epoch=2,
            runtime_generation=2,
            compatibility_manifest=_compat(architecture_version="dawn-arch-v2"),
        )
    assert incompatible.value.mismatched_fields == ("architecture_version",)
    unchanged = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert unchanged.loaded_version == "v1"
    assert unchanged.parameter_epoch == 1

    loaded_v2 = service.report_loaded_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version="v2",
        parameter_epoch=2,
        runtime_generation=2,
        compatibility_manifest=COMPAT,
    )
    assert loaded_v2.loaded_version == "v2"
    assert loaded_v2.desired_matches_loaded is True
    assert loaded_v2.parameter_epoch == 2
    assert loaded_v2.runtime_generation == 2

    history = service.list_runtime_history(team_id=TEAM, runtime_id=RUNTIME)
    assert [event.event_type for event in history] == [
        "runtime_registered",
        "desired_version_changed",
        "lease_acquired",
        "loaded_version_reported",
        "loaded_version_reported",
    ]
    audit = service.list_audit_events(team_id=TEAM, runtime_id=RUNTIME)
    assert {"register_runtime", "set_desired_active_version", "report_loaded_version"}.issubset(
        {event.command for event in audit}
    )

    service.close()
    reopened = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=clock, busy_timeout_ms=5000
    )
    restored = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert restored.loaded_version == "v2"
    assert restored.desired_active_version == "v2"
    assert restored.parameter_epoch == 2
    assert restored.runtime_generation == 2
    active = reopened.get_active_lease(team_id=TEAM, runtime_id=RUNTIME)
    assert active is not None
    assert active.lease_id == lease.lease_id
    assert len(reopened.list_runtime_history(team_id=TEAM, runtime_id=RUNTIME)) == 5
    reopened.close()


def test_lease_exclusivity_expiration_and_stale_epoch_fencing(tmp_path: Path) -> None:
    clock = FakeClock()
    service, _, checkpoint_root = _make_service(tmp_path, clock)
    _register_runtime(service)
    lease_a = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=1000
    )
    assert lease_a.fencing_epoch == 1
    with pytest.raises(ResearchDawnConflictError) as active_conflict:
        service.acquire_lease(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_B, ttl_ms=1000
        )
    assert active_conflict.value.reason == "lease_active"

    clock.advance(999)
    heartbeat = service.heartbeat(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease_a.fencing_epoch,
        ttl_ms=1500,
    )
    assert heartbeat.active is True
    assert heartbeat.ttl_ms == 1500
    assert heartbeat.expires_at_ms == lease_a.acquired_at_ms + 999 + 1500
    clock.advance(1500)
    with pytest.raises(ResearchDawnLeaseError) as expired:
        service.renew_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease_a.fencing_epoch,
        )
    assert expired.value.reason == "lease_expired"

    with pytest.raises(ResearchDawnLeaseError) as holder_mismatch:
        service.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease_a.fencing_epoch,
        )
    assert holder_mismatch.value.reason == "holder_mismatch"

    checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "files/c-epoch.bin",
        b"epoch-checkpoint",
        checkpoint_id="c-epoch",
        generation=1,
        parameter_epoch=1,
    )
    stale_calls = [
        lambda: service.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
        ),
        lambda: service.report_loaded_version(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            loaded_version="v1",
            parameter_epoch=1,
            runtime_generation=1,
            compatibility_manifest=COMPAT,
        ),
        lambda: service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            local_sequence=1,
            idempotency_key="stale-obs",
            event_type="semantic.tick",
            payload={"state": "awake"},
        ),
        lambda: service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            batch_id="stale-batch",
            bucket_start=1000,
            bucket_end=2000,
            ticks=1,
        ),
        lambda: service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            manifest=checkpoint,
        ),
        lambda: service.request_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            decision_id="sleep-stale",
            base_parameter_epoch=0,
            source_revision=1,
            evidence={"source": "stale"},
        ),
        lambda: service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            decision_id="sleep-stale",
            decision="rejected",
        ),
    ]
    for call in stale_calls:
        with pytest.raises(ResearchDawnLeaseError) as expired_write:
            call()
        assert expired_write.value.reason == "lease_expired"

    lease_b = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_B, ttl_ms=1000
    )
    assert lease_b.fencing_epoch == 2
    with pytest.raises(ResearchDawnLeaseError) as stale_epoch:
        service.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
        )
    assert stale_epoch.value.reason == "stale_epoch"
    with pytest.raises(ResearchDawnLeaseError) as stale_epoch_write:
        service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            batch_id="late-batch",
            bucket_start=1000,
            bucket_end=2000,
            ticks=3,
        )
    assert stale_epoch_write.value.reason == "stale_epoch"

    released = service.release_lease(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_b.fencing_epoch,
    )
    assert released.active is False
    assert released.end_reason == "released"
    with pytest.raises(ResearchDawnLeaseError) as released_error:
        service.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease_b.fencing_epoch,
        )
    assert released_error.value.reason == "lease_released"
    lease_c = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id="holder-c", ttl_ms=1000
    )
    assert lease_c.fencing_epoch == 3
    clock.advance(1000)
    expired_rows = service.expire_leases(team_id=TEAM, runtime_id=RUNTIME)
    assert [row.lease_id for row in expired_rows] == [lease_c.lease_id]
    assert expired_rows[0].end_reason == "expired"
    assert service.get_active_lease(team_id=TEAM, runtime_id=RUNTIME) is None
    assert [lease.fencing_epoch for lease in service.list_leases(team_id=TEAM, runtime_id=RUNTIME)] == [
        1,
        2,
        3,
    ]


def test_concurrent_acquire_has_single_winner(tmp_path: Path) -> None:
    service, _, _ = _make_service(tmp_path)
    _register_runtime(service)
    workers = 8
    barrier = threading.Barrier(workers)

    def attempt(index: int):
        barrier.wait()
        try:
            return (
                "ok",
                service.acquire_lease(
                    team_id=TEAM,
                    runtime_id=RUNTIME,
                    holder_id=f"holder-{index}",
                    ttl_ms=5000,
                ),
            )
        except Exception as error:  # noqa: BLE001 - 汇总并发竞争结果
            return ("error", error)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(attempt, range(workers)))
    successes = [value for status, value in results if status == "ok"]
    errors = [value for status, value in results if status == "error"]
    assert len(successes) == 1
    assert len(errors) == workers - 1
    assert all(
        isinstance(error, ResearchDawnConflictError)
        and error.reason == "lease_active"
        for error in errors
    )
    assert successes[0].fencing_epoch == 1
    leases = service.list_leases(team_id=TEAM, runtime_id=RUNTIME)
    assert len(leases) == 1
    assert leases[0].active is True


def test_offline_observation_idempotency_replay_ack_and_payload_limits(
    tmp_path: Path,
) -> None:
    service, _, _ = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service)
    first = service.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        local_sequence=1,
        idempotency_key="obs-key-1",
        event_type="semantic.awake",
        payload={"mood": "calm", "reason": "resume"},
        captured_at="2026-07-01T12:00:01.000Z",
    )
    third = service.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        local_sequence=3,
        idempotency_key="obs-key-3",
        event_type="semantic.thought",
        payload={"summary": "observed gap"},
    )
    replay_first = service.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        local_sequence=1,
        idempotency_key="obs-key-1",
        event_type="semantic.awake",
        payload={"mood": "calm", "reason": "resume"},
        captured_at="2026-07-01T12:00:01.000Z",
    )
    assert replay_first.event_id == first.event_id
    assert replay_first.received_at == first.received_at
    with pytest.raises(ResearchDawnIdempotencyConflictError):
        service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="obs-key-1",
            event_type="semantic.awake",
            payload={"mood": "changed"},
            captured_at="2026-07-01T12:00:01.000Z",
        )
    with pytest.raises(ResearchDawnConflictError) as sequence_conflict:
        service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="obs-key-other",
            event_type="semantic.awake",
            payload={"mood": "calm"},
        )
    assert sequence_conflict.value.reason == "sequence_conflict"

    assert [
        (item.start_sequence, item.end_sequence)
        for item in service.list_missing_observation_ranges(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A
        )
    ] == [(2, 2)]
    replay = service.read_replay(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, limit=10
    )
    assert [item.local_sequence for item in replay.observations] == [1, 3]
    assert [
        (item.start_sequence, item.end_sequence) for item in replay.missing_ranges
    ] == [(2, 2)]
    assert replay.ack_cursor is None
    assert replay.next_after_sequence == 3
    assert replay.has_more is False

    with pytest.raises(ResearchDawnConflictError) as beyond_received:
        service.acknowledge_observations(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            up_to_sequence=2,
        )
    assert beyond_received.value.reason == "ack_beyond_received"
    ack_one = service.acknowledge_observations(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        up_to_sequence=1,
    )
    assert ack_one.acked_sequence == 1
    assert service.get_ack_cursor(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A
    ) == ack_one
    second = service.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        local_sequence=2,
        idempotency_key="obs-key-2",
        event_type="semantic.missing",
        payload={"filler": True},
    )
    assert second.local_sequence == 2
    ack_three = service.acknowledge_observations(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        up_to_sequence=3,
    )
    assert ack_three.acked_sequence == 3
    with pytest.raises(ResearchDawnConflictError) as regression:
        service.acknowledge_observations(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            up_to_sequence=1,
        )
    assert regression.value.reason == "ack_regression"

    service.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        local_sequence=4,
        idempotency_key="obs-key-4",
        event_type="semantic.thought",
        payload={"summary": "page one"},
    )
    service.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        local_sequence=5,
        idempotency_key="obs-key-5",
        event_type="semantic.thought",
        payload={"summary": "page two"},
    )
    paged = service.read_replay(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        after_sequence=3,
        limit=1,
    )
    assert [item.local_sequence for item in paged.observations] == [4]
    assert paged.has_more is True
    assert paged.next_after_sequence == 4
    assert paged.missing_ranges == ()

    with pytest.raises(ResearchDawnPayloadError) as tensor_error:
        service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=6,
            idempotency_key="obs-tensor",
            event_type="semantic.bad",
            payload=FakeTensor(),
        )
    assert tensor_error.value.reason == "tensor_rejected"
    with pytest.raises(ResearchDawnPayloadError) as full_state_error:
        service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=6,
            idempotency_key="obs-full-state",
            event_type="semantic.bad",
            payload={"full_state": [[1, 2], [3, 4]]},
        )
    assert full_state_error.value.reason == "full_state_rejected"
    with pytest.raises(ResearchDawnPayloadError) as too_large:
        service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=6,
            idempotency_key="obs-large",
            event_type="semantic.bad",
            payload={"values": list(range(200))},
        )
    assert too_large.value.reason == "payload_too_large"
    assert third.local_sequence == 3
    assert service.read_replay(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        after_sequence=5,
    ).observations == ()


def test_telemetry_aggregation_dedup_and_tensor_rejection(tmp_path: Path) -> None:
    service, _, _ = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service)
    start = 1_750_000_000_000
    end = start + 60_000
    first = service.record_telemetry(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        batch_id="batch-1",
        bucket_start=start,
        bucket_end=end,
        ticks=10,
        neural_updates=4,
        nanbeige_calls=2,
        sleep_requests=1,
        errors=1,
        latency_ms_sum=120.5,
        latency_ms_max=80.0,
        checkpoint_count=1,
    )
    assert first.ticks == 10
    second = service.record_telemetry(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        batch_id="batch-2",
        bucket_start=start,
        bucket_end=end,
        ticks=5,
        neural_updates=3,
        nanbeige_calls=1,
        sleep_requests=1,
        errors=2,
        latency_ms_sum=20.5,
        latency_ms_max=10.0,
        checkpoint_count=2,
    )
    assert second.batch_count == 2
    assert second.ticks == 15
    assert second.neural_updates == 7
    assert second.nanbeige_calls == 3
    assert second.sleep_requests == 2
    assert second.errors == 3
    assert second.latency_ms_sum == pytest.approx(141.0)
    assert second.latency_ms_max == pytest.approx(80.0)
    assert second.checkpoint_count == 3

    duplicate = service.record_telemetry(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        batch_id="batch-1",
        bucket_start=start,
        bucket_end=end,
        ticks=10,
        neural_updates=4,
        nanbeige_calls=2,
        sleep_requests=1,
        errors=1,
        latency_ms_sum=120.5,
        latency_ms_max=80.0,
        checkpoint_count=1,
    )
    assert duplicate.batch_count == 2
    assert duplicate.ticks == 15
    with pytest.raises(ResearchDawnIdempotencyConflictError):
        service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            batch_id="batch-1",
            bucket_start=start,
            bucket_end=end,
            ticks=999,
        )

    next_start = end
    next_end = end + 60_000
    service.record_telemetry(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        batch_id="batch-3",
        bucket_start=next_start,
        bucket_end=next_end,
        ticks=7,
        errors=0,
    )
    aggregates = service.query_telemetry(team_id=TEAM, runtime_id=RUNTIME)
    assert len(aggregates) == 2
    assert aggregates[0].batch_count == 2
    assert aggregates[0].ticks == 15
    assert aggregates[1].ticks == 7
    exact = service.query_telemetry(
        team_id=TEAM,
        runtime_id=RUNTIME,
        bucket_start=next_start,
        bucket_end=next_end,
    )
    assert [item.batch_count for item in exact] == [1]

    with pytest.raises(ResearchDawnTelemetryError) as tensor_error:
        service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            batch_id="batch-tensor",
            bucket_start=start,
            bucket_end=end,
            ticks=FakeTensor(),
        )
    assert tensor_error.value.reason == "heavy_payload_rejected"
    with pytest.raises(ResearchDawnTelemetryError) as list_error:
        service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            batch_id="batch-list",
            bucket_start=start,
            bucket_end=end,
            errors=list(range(10_000)),
        )
    assert list_error.value.reason == "heavy_payload_rejected"
    with pytest.raises(ResearchDawnTelemetryError) as inconsistent:
        service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            batch_id="batch-inconsistent",
            bucket_start=start,
            bucket_end=end,
            latency_ms_sum=5,
            latency_ms_max=10,
        )
    assert inconsistent.value.reason == "inconsistent_metric"
    assert service.query_telemetry(team_id=TEAM, runtime_id=RUNTIME)[0].ticks == 15


def test_checkpoint_registration_tamper_and_outside_root_rejection(
    tmp_path: Path,
) -> None:
    service, database_path, checkpoint_root = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service)
    manifest = _checkpoint_manifest(
        checkpoint_root,
        "models/c1.bin",
        b"checkpoint-v1",
        checkpoint_id="c1",
        generation=1,
        parameter_epoch=1,
        loaded_version="v1",
        session_revision=3,
    )
    registered = service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=manifest,
    )
    assert registered.checkpoint_id == "c1"
    assert registered.pinned is False
    assert registered.recovery_pending is False
    assert registered.session_revision == 3
    assert registered.compatibility_manifest == COMPAT
    replay = service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=manifest,
    )
    assert replay.created_at == registered.created_at

    other_file = _checkpoint_manifest(
        checkpoint_root,
        "models/c1-conflict.bin",
        b"different-bytes",
        checkpoint_id="c1",
        generation=1,
        parameter_epoch=1,
        loaded_version="v1",
        session_revision=3,
    )
    with pytest.raises(ResearchDawnCheckpointConflictError) as hash_conflict:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=other_file,
        )
    assert hash_conflict.value.reason == "identity_hash_conflict"
    assert service.get_checkpoint(
        team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="c1"
    ).sha256 == manifest.sha256

    bad_hash = _checkpoint_manifest(
        checkpoint_root,
        "models/bad-hash.bin",
        b"bad-hash-content",
        checkpoint_id="bad-hash",
        generation=1,
        parameter_epoch=1,
    )
    bad_hash = DawnCheckpointManifest(
        checkpoint_id=bad_hash.checkpoint_id,
        relative_path=bad_hash.relative_path,
        sha256="0" * 64,
        size_bytes=bad_hash.size_bytes,
        runtime_generation=bad_hash.runtime_generation,
        parameter_epoch=bad_hash.parameter_epoch,
        session_revision=bad_hash.session_revision,
        loaded_version=bad_hash.loaded_version,
        compatibility_manifest=bad_hash.compatibility_manifest,
    )
    with pytest.raises(ResearchDawnCheckpointError) as hash_error:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=bad_hash,
        )
    assert hash_error.value.reason == "hash_mismatch"

    wrong_size = _checkpoint_manifest(
        checkpoint_root,
        "models/wrong-size.bin",
        b"size-content",
        checkpoint_id="wrong-size",
        generation=1,
        parameter_epoch=1,
    )
    wrong_size = DawnCheckpointManifest(
        checkpoint_id=wrong_size.checkpoint_id,
        relative_path=wrong_size.relative_path,
        sha256=wrong_size.sha256,
        size_bytes=wrong_size.size_bytes + 1,
        runtime_generation=wrong_size.runtime_generation,
        parameter_epoch=wrong_size.parameter_epoch,
        session_revision=wrong_size.session_revision,
        loaded_version=wrong_size.loaded_version,
        compatibility_manifest=wrong_size.compatibility_manifest,
    )
    with pytest.raises(ResearchDawnCheckpointError) as size_error:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=wrong_size,
        )
    assert size_error.value.reason == "size_mismatch"

    (tmp_path / "outside.bin").write_bytes(b"outside")
    outside = DawnCheckpointManifest(
        checkpoint_id="outside",
        relative_path="../outside.bin",
        sha256=hashlib.sha256(b"outside").hexdigest(),
        size_bytes=7,
        runtime_generation=1,
        parameter_epoch=1,
        session_revision=1,
        loaded_version="v1",
        compatibility_manifest=COMPAT,
    )
    with pytest.raises(ResearchDawnCheckpointError) as outside_error:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=outside,
        )
    assert outside_error.value.reason == "path_outside_root"

    directory_manifest = DawnCheckpointManifest(
        checkpoint_id="directory",
        relative_path="models",
        sha256=hashlib.sha256(b"x").hexdigest(),
        size_bytes=1,
        runtime_generation=1,
        parameter_epoch=1,
        session_revision=1,
        loaded_version="v1",
        compatibility_manifest=COMPAT,
    )
    with pytest.raises(ResearchDawnCheckpointError) as directory_error:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=directory_manifest,
        )
    assert directory_error.value.reason == "not_regular_file"

    bad_compat = _checkpoint_manifest(
        checkpoint_root,
        "models/bad-compat.bin",
        b"compat",
        checkpoint_id="bad-compat",
        generation=1,
        parameter_epoch=1,
        compatibility=_compat(runtime_protocol="dawn-runtime-protocol-v2"),
    )
    with pytest.raises(ResearchDawnCompatibilityError) as compat_error:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=bad_compat,
        )
    assert compat_error.value.mismatched_fields == ("runtime_protocol",)
    service.close()

    reopened = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock()
    )
    reopened_checkpoint = reopened.get_checkpoint(
        team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="c1"
    )
    assert reopened_checkpoint.sha256 == manifest.sha256
    reopened.close()


def test_checkpoint_retention_protects_current_pinned_version_and_recovery(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    service, _, checkpoint_root = _make_service(tmp_path, clock)
    lease, _ = _loaded_runtime(service, desired="v1", loaded="v1", ttl_ms=10_000_000)
    c1 = _checkpoint_manifest(
        checkpoint_root,
        "files/c1.bin",
        b"c1",
        checkpoint_id="c1",
        generation=1,
        parameter_epoch=1,
        loaded_version="v1",
    )
    c2 = _checkpoint_manifest(
        checkpoint_root,
        "files/c2.bin",
        b"c2",
        checkpoint_id="c2",
        generation=1,
        parameter_epoch=1,
        loaded_version="v1",
    )
    for manifest in (c1, c2):
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=manifest,
        )
    service.pin_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        checkpoint_id="c1",
        actor_id="operator-1",
        reason="keep baseline",
    )
    service.set_desired_active_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        desired_active_version="v2",
        actor_id="operator-1",
    )
    service.report_loaded_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version="v2",
        parameter_epoch=2,
        runtime_generation=2,
        compatibility_manifest=COMPAT,
    )
    c3 = _checkpoint_manifest(
        checkpoint_root,
        "files/c3.bin",
        b"c3",
        checkpoint_id="c3",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=c3,
    )

    sleep = service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-adopt",
        base_parameter_epoch=2,
        source_revision=5,
        evidence={"request": "consolidate"},
    )
    assert sleep.status == "pending"
    c4 = _checkpoint_manifest(
        checkpoint_root,
        "files/c4.bin",
        b"c4",
        checkpoint_id="c4",
        generation=3,
        parameter_epoch=3,
        loaded_version="v3",
        session_revision=6,
    )
    _register_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-adopt",
        manifest=c4,
    )
    adopted = _adopt_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-adopt",
        manifest=c4,
    )
    assert adopted.status == "adopted"
    assert adopted.adoption_state == "confirmed"
    service.set_desired_active_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        desired_active_version="v3",
        actor_id="operator-1",
    )
    unrelated = checkpoint_root / "unrelated" / "keep.txt"
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    unrelated.write_text("not managed", encoding="utf-8")

    gc = service.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert set(gc.deleted_checkpoint_ids) == {"c2", "c3"}
    reasons = {item.checkpoint_id: set(item.reasons) for item in gc.kept}
    assert reasons["c1"] == {"pinned"}
    assert {"current", "latest", "effective_version"}.issubset(reasons["c4"])
    assert not (checkpoint_root / c2.relative_path).exists()
    assert not (checkpoint_root / c3.relative_path).exists()
    assert (checkpoint_root / c1.relative_path).exists()
    assert (checkpoint_root / c4.relative_path).exists()
    assert unrelated.exists()
    assert not list(checkpoint_root.rglob("*.gc-*.tmp"))

    pending = service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-reject",
        base_parameter_epoch=3,
        source_revision=7,
        evidence={"request": "try again"},
    )
    assert pending.status == "pending"
    c5 = _checkpoint_manifest(
        checkpoint_root,
        "files/c5.bin",
        b"c5",
        checkpoint_id="c5",
        generation=4,
        parameter_epoch=4,
        loaded_version="v4",
        session_revision=8,
    )
    c6 = _checkpoint_manifest(
        checkpoint_root,
        "files/c6.bin",
        b"c6",
        checkpoint_id="c6",
        generation=4,
        parameter_epoch=4,
        loaded_version="v4",
        session_revision=8,
    )
    for manifest in (c5, c6):
        registered = _register_sleep_checkpoint(
            service,
            lease_epoch=lease.fencing_epoch,
            decision_id="sleep-reject",
            manifest=manifest,
        )
        assert registered.recovery_pending is True
    protected_gc = service.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert protected_gc.deleted_checkpoint_ids == ()
    protected_reasons = {
        item.checkpoint_id: set(item.reasons) for item in protected_gc.kept
    }
    assert "incomplete_recovery" in protected_reasons["c5"]
    assert "incomplete_recovery" in protected_reasons["c6"]

    service.resolve_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-reject",
        decision="rejected",
        reason="quality gate failed",
    )
    after_reject = service.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert after_reject.deleted_checkpoint_ids == ("c5",)
    assert {item.checkpoint_id for item in after_reject.kept} == {
        "c1",
        "c4",
        "c6",
    }


def test_checkpoint_gc_tamper_fails_before_partial_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _, checkpoint_root = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service, ttl_ms=10_000_000)
    first = _checkpoint_manifest(
        checkpoint_root,
        "files/old1.bin",
        b"old-one",
        checkpoint_id="old1",
        generation=1,
        parameter_epoch=1,
    )
    second = _checkpoint_manifest(
        checkpoint_root,
        "files/old2.bin",
        b"old-two",
        checkpoint_id="old2",
        generation=1,
        parameter_epoch=1,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=first,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=second,
    )
    service.set_desired_active_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        desired_active_version="v2",
    )
    service.report_loaded_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version="v2",
        parameter_epoch=2,
        runtime_generation=2,
        compatibility_manifest=COMPAT,
    )
    newest = _checkpoint_manifest(
        checkpoint_root,
        "files/new.bin",
        b"new",
        checkpoint_id="new",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=newest,
    )
    old_path = checkpoint_root / first.relative_path
    old_path.write_bytes(b"tampered-after-registration")

    with pytest.raises(ResearchDawnRetentionError) as tampered:
        service.collect_checkpoint_garbage(
            team_id=TEAM,
            runtime_id=RUNTIME,
            policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
        )
    assert tampered.value.reason == "candidate_verification_failed"
    assert {item.checkpoint_id for item in service.list_checkpoints(team_id=TEAM)} == {
        "old1",
        "old2",
        "new",
    }
    assert old_path.exists()
    assert old_path.read_bytes() == b"tampered-after-registration"
    assert (checkpoint_root / second.relative_path).exists()
    assert (checkpoint_root / newest.relative_path).exists()

    old_path.write_bytes(b"old-one")
    real_verify = service._verify_checkpoint_file_identity
    swapped = {"done": False}

    def verify_then_replace_target(
        *, relative_path: str, sha256: str, size_bytes: int
    ):
        token = real_verify(
            relative_path=relative_path, sha256=sha256, size_bytes=size_bytes
        )
        if relative_path == first.relative_path and not swapped["done"]:
            old_path.write_bytes(b"replaced-after-verification")
            swapped["done"] = True
        return token

    monkeypatch.setattr(
        service, "_verify_checkpoint_file_identity", verify_then_replace_target
    )
    with pytest.raises(ResearchDawnRetentionError) as replaced_after_verify:
        service.collect_checkpoint_garbage(
            team_id=TEAM,
            runtime_id=RUNTIME,
            policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
        )
    assert replaced_after_verify.value.reason == "candidate_verification_failed"
    assert {item.checkpoint_id for item in service.list_checkpoints(team_id=TEAM)} == {
        "old1",
        "old2",
        "new",
    }
    assert old_path.read_bytes() == b"replaced-after-verification"
    assert (checkpoint_root / second.relative_path).read_bytes() == b"old-two"
    assert (checkpoint_root / newest.relative_path).read_bytes() == b"new"


def test_sleep_rejected_blocks_old_writes_and_preserves_epoch(tmp_path: Path) -> None:
    service, _, checkpoint_root = _make_service(tmp_path)
    lease, loaded = _loaded_runtime(service)
    pending = service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-1",
        base_parameter_epoch=loaded.parameter_epoch,
        source_revision=4,
        evidence={"reason": "fatigue", "sourceRevision": 4},
    )
    assert pending.status == "pending"
    consolidating = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert consolidating.status == "consolidating"
    assert consolidating.active_sleep_decision_id == "sleep-1"
    retried = service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-1",
        base_parameter_epoch=1,
        source_revision=4,
        evidence={"sourceRevision": 4, "reason": "fatigue"},
    )
    assert retried == pending

    blocked_calls = [
        lambda: service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="blocked",
            event_type="semantic.tick",
            payload={"mode": "awake"},
        ),
        lambda: service.acknowledge_observations(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            up_to_sequence=1,
        ),
        lambda: service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            batch_id="blocked-batch",
            bucket_start=1000,
            bucket_end=2000,
            ticks=1,
        ),
        lambda: service.report_loaded_version(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            loaded_version="v2",
            parameter_epoch=2,
            runtime_generation=2,
            compatibility_manifest=COMPAT,
        ),
    ]
    for call in blocked_calls:
        with pytest.raises(ResearchDawnSleepError) as blocked:
            call()
        assert blocked.value.reason == "consolidating"
    heartbeat = service.heartbeat(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
    )
    assert heartbeat.active is True

    old_checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "files/old-during-sleep.bin",
        b"old-during-sleep",
        checkpoint_id="old-during-sleep",
        generation=1,
        parameter_epoch=1,
    )
    with pytest.raises(ResearchDawnSleepError) as missing_grant:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=old_checkpoint,
        )
    assert missing_grant.value.reason == "generation_grant_required"
    with pytest.raises(ResearchDawnSleepError) as stale_checkpoint:
        _register_sleep_checkpoint(
            service,
            lease_epoch=lease.fencing_epoch,
            decision_id="sleep-1",
            manifest=old_checkpoint,
        )
    assert stale_checkpoint.value.reason == "stale_checkpoint_for_sleep"
    with pytest.raises(ResearchDawnSleepError) as wrong_decision:
        service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="wrong-decision",
            decision="rejected",
        )
    assert wrong_decision.value.reason == "no_pending_sleep"

    service.release_lease(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        reason="handoff during sleep",
    )
    lease_b = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_B, ttl_ms=60_000
    )
    assert lease_b.fencing_epoch == 2
    with pytest.raises(ResearchDawnLeaseError) as old_resolver:
        service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-1",
            decision="rejected",
        )
    assert old_resolver.value.reason == "stale_epoch"
    assert service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).status == "consolidating"

    rejected = service.resolve_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_b.fencing_epoch,
        decision_id="sleep-1",
        decision="rejected",
        reason="insufficient evidence",
    )
    assert rejected.status == "rejected"
    assert rejected.reason == "insufficient evidence"
    after = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert after.status == "awake"
    assert after.parameter_epoch == 1
    assert after.runtime_generation == 1
    assert after.loaded_version == "v1"
    assert after.active_sleep_decision_id is None
    accepted_write = service.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_b.fencing_epoch,
        local_sequence=1,
        idempotency_key="after-reject",
        event_type="semantic.awake",
        payload={"mode": "awake"},
    )
    assert accepted_write.local_sequence == 1


def test_sleep_adopted_is_two_phase_revalidates_and_survives_restart(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    service, database_path, checkpoint_root = _make_service(tmp_path, clock)
    v2_model_digest = hashlib.sha256(b"adopted-v2-model-artifact").hexdigest()
    lease, _ = _loaded_runtime(
        service, desired="v2", loaded="v1", ttl_ms=1000
    )
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-adopt",
        base_parameter_epoch=1,
        source_revision=5,
        evidence={"sourceRevision": 5, "checkpointPlan": "nightly"},
    )
    valid = _checkpoint_manifest(
        checkpoint_root,
        "sleep/adopt.bin",
        b"adopted-checkpoint",
        checkpoint_id="adopt",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=6,
        artifact_digest=v2_model_digest,
    )
    _register_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-adopt",
        manifest=valid,
    )
    tampered = _checkpoint_manifest(
        checkpoint_root,
        "sleep/tampered.bin",
        b"soon-tampered",
        checkpoint_id="tampered",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=6,
    )
    _register_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-adopt",
        manifest=tampered,
    )
    tampered_path = checkpoint_root / tampered.relative_path
    tampered_path.write_bytes(b"X" * len(b"soon-tampered"))
    bad_compat = _checkpoint_manifest(
        checkpoint_root,
        "sleep/bad-compat.bin",
        b"bad-compat",
        checkpoint_id="bad-compat",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=6,
        compatibility=_compat(kv_semantics={"layout": "different"}),
    )
    with pytest.raises(ResearchDawnCompatibilityError) as compat_error:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=bad_compat,
        )
    assert compat_error.value.mismatched_fields == ("kv_semantics",)

    with pytest.raises(ResearchDawnSleepError) as one_shot:
        service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-adopt",
            decision="adopted",
            checkpoint_id="adopt",
            new_runtime_generation=2,
            new_parameter_epoch=2,
        )
    assert one_shot.value.reason == "two_phase_adoption_required"

    with pytest.raises(ResearchDawnCheckpointError) as tampered_error:
        service.begin_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-adopt",
            checkpoint_id="tampered",
            new_runtime_generation=2,
            new_parameter_epoch=2,
        )
    assert tampered_error.value.reason == "hash_mismatch"
    still_pending = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert still_pending.status == "consolidating"
    assert still_pending.parameter_epoch == 1

    for generation, parameter_epoch in ((1, 2), (2, 1)):
        with pytest.raises(ResearchDawnSleepError) as non_growing:
            service.begin_sleep_adoption(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                decision_id="sleep-adopt",
                checkpoint_id="adopt",
                new_runtime_generation=generation,
                new_parameter_epoch=parameter_epoch,
            )
        assert non_growing.value.reason == "stale_parameter_epoch"

    started = service.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-adopt",
        checkpoint_id="adopt",
        new_runtime_generation=2,
        new_parameter_epoch=2,
    )
    assert started.status == "pending"
    assert started.adoption_state == "loading"
    assert started.adoption_checkpoint_id == "adopt"
    assert started.adoption_runtime_generation == 2
    assert started.adoption_parameter_epoch == 2
    assert started.adoption_attempt_id is not None
    assert started.adoption_attempt_generation == 1
    runtime_loading = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert runtime_loading.status == "consolidating"
    assert runtime_loading.loaded_version == "v1"
    assert runtime_loading.parameter_epoch == 1
    with pytest.raises(ResearchDawnSleepError) as write_blocked:
        service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="during-loading",
            event_type="semantic.tick",
            payload={"mode": "consolidating"},
        )
    assert write_blocked.value.reason == "consolidating"

    receipt = DawnSleepAdoptionReceipt(
        receipt_id="load-receipt-1",
        attempt_id=started.adoption_attempt_id,
        decision_id="sleep-adopt",
        checkpoint_id="adopt",
        runtime_generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        checkpoint_sha256=valid.sha256,
        artifact_digest=v2_model_digest,
    )
    with pytest.raises(ResearchDawnLeaseError) as wrong_holder:
        service.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-adopt",
            receipt=receipt,
        )
    assert wrong_holder.value.reason == "holder_mismatch"
    with pytest.raises(ResearchDawnSleepError) as wrong_decision:
        service.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="wrong-decision",
            receipt=receipt,
        )
    assert wrong_decision.value.reason == "no_pending_sleep"
    mismatch_receipt = DawnSleepAdoptionReceipt(
        receipt_id="load-receipt-mismatch",
        attempt_id=started.adoption_attempt_id,
        decision_id="sleep-adopt",
        checkpoint_id="adopt",
        runtime_generation=2,
        parameter_epoch=3,
        loaded_version="v2",
        checkpoint_sha256=valid.sha256,
        artifact_digest=v2_model_digest,
    )
    with pytest.raises(ResearchDawnSleepError) as receipt_mismatch:
        service.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-adopt",
            receipt=mismatch_receipt,
        )
    assert receipt_mismatch.value.reason == "receipt_mismatch"

    valid_path = checkpoint_root / valid.relative_path
    valid_bytes = valid_path.read_bytes()
    valid_path.write_bytes(b"Z" * len(valid_bytes))
    with pytest.raises(ResearchDawnCheckpointError) as changed_before_confirm:
        service.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-adopt",
            receipt=receipt,
        )
    assert changed_before_confirm.value.reason == "hash_mismatch"
    valid_path.write_bytes(valid_bytes)
    assert service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).status == "consolidating"
    assert (
        service.get_sleep_request(
            team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-adopt"
        ).adoption_state
        == "loading"
    )

    service.close()
    clock.advance(2000)
    reopened = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=clock, busy_timeout_ms=5000
    )
    recovered = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert recovered.status == "consolidating"
    assert recovered.active_sleep_decision_id == "sleep-adopt"
    assert recovered.loaded_version == "v1"
    persisted_sleep = reopened.get_sleep_request(
        team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-adopt"
    )
    assert persisted_sleep.adoption_state == "loading"
    with pytest.raises(ResearchDawnLeaseError) as old_heartbeat:
        reopened.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
        )
    assert old_heartbeat.value.reason == "lease_expired"
    lease_b = reopened.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_B, ttl_ms=60_000
    )
    assert lease_b.fencing_epoch == 2
    with pytest.raises(ResearchDawnLeaseError) as stale_old:
        reopened.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-adopt",
            receipt=receipt,
        )
    assert stale_old.value.reason == "stale_epoch"
    with pytest.raises(ResearchDawnSleepError) as unbound_receipt:
        reopened.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease_b.fencing_epoch,
            decision_id="sleep-adopt",
            receipt=receipt,
        )
    assert unbound_receipt.value.reason == "adoption_lease_mismatch"

    rebound = reopened.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_b.fencing_epoch,
        decision_id="sleep-adopt",
        checkpoint_id="adopt",
        new_runtime_generation=2,
        new_parameter_epoch=2,
    )
    assert rebound.adoption_state == "loading"
    assert rebound.adoption_attempt_id is not None
    assert rebound.adoption_attempt_id != started.adoption_attempt_id
    assert rebound.adoption_attempt_generation == 2
    with pytest.raises(ResearchDawnSleepError) as stale_attempt:
        reopened.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease_b.fencing_epoch,
            decision_id="sleep-adopt",
            receipt=receipt,
        )
    assert stale_attempt.value.reason == "attempt_mismatch"
    rebound_receipt = DawnSleepAdoptionReceipt(
        receipt_id="load-receipt-1",
        attempt_id=rebound.adoption_attempt_id,
        decision_id="sleep-adopt",
        checkpoint_id="adopt",
        runtime_generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        checkpoint_sha256=valid.sha256,
        artifact_digest=v2_model_digest,
    )
    adopted = reopened.confirm_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_b.fencing_epoch,
        decision_id="sleep-adopt",
        receipt=rebound_receipt,
    )
    assert adopted.status == "adopted"
    assert adopted.adoption_state == "confirmed"
    assert adopted.adoption_receipt_id == "load-receipt-1"
    assert adopted.resolution_checkpoint_id == "adopt"
    assert adopted.new_parameter_epoch == 2
    awake = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert awake.status == "awake"
    assert awake.loaded_version == "v2"
    assert awake.loaded_artifact_digest == v2_model_digest
    assert awake.desired_matches_loaded is True
    assert awake.parameter_epoch == 2
    assert awake.runtime_generation == 2
    assert awake.current_checkpoint_id == "adopt"
    assert reopened.get_checkpoint(
        team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="adopt"
    ).recovery_pending is False
    assert reopened.get_checkpoint(
        team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="tampered"
    ).recovery_pending is False
    reopened.close()

    final = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=clock, busy_timeout_ms=5000
    )
    final_snapshot = final.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert final_snapshot.status == "awake"
    assert final_snapshot.loaded_version == "v2"
    assert final_snapshot.parameter_epoch == 2
    with pytest.raises(ResearchDawnLeaseError) as old_state_write:
        final.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="late-old-epoch",
            event_type="semantic.late",
            payload={"late": True},
        )
    assert old_state_write.value.reason == "stale_epoch"
    accepted = final.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_b.fencing_epoch,
        local_sequence=1,
        idempotency_key="new-epoch",
        event_type="semantic.awake",
        payload={"mode": "awake", "version": "v2"},
    )
    assert accepted.local_sequence == 1
    final.close()

def test_schema_version_and_team_isolation(tmp_path: Path) -> None:
    service, database_path, checkpoint_root = _make_service(tmp_path)
    _register_runtime(service, team_id=TEAM, desired="team-a-v1")
    _register_runtime(service, team_id=OTHER_TEAM, desired="team-b-v1")
    with pytest.raises(ResearchDawnNotFoundError):
        service.get_runtime(team_id=OTHER_TEAM, runtime_id="missing")
    assert service.get_runtime(
        team_id=TEAM, runtime_id=RUNTIME
    ).desired_active_version == "team-a-v1"
    assert service.get_runtime(
        team_id=OTHER_TEAM, runtime_id=RUNTIME
    ).desired_active_version == "team-b-v1"
    lease_a = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=1000
    )
    lease_b = service.acquire_lease(
        team_id=OTHER_TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=1000
    )
    assert lease_a.fencing_epoch == 1
    assert lease_b.fencing_epoch == 1
    assert service.list_runtimes(team_id=TEAM)[0].team_id == TEAM
    assert service.list_runtimes(team_id=OTHER_TEAM)[0].team_id == OTHER_TEAM
    service.close()

    connection = sqlite3.connect(str(database_path))
    try:
        mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        assert mode == "wal"
        connection.execute("PRAGMA user_version=99")
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ResearchDawnSchemaError):
        ResearchDawnRuntimeService(database_path, checkpoint_root)


def test_sleep_adoption_abort_retry_and_rejected_loading_are_safe(
    tmp_path: Path,
) -> None:
    service, _, checkpoint_root = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service, desired="v2", loaded="v1")
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-retry",
        base_parameter_epoch=1,
        source_revision=2,
        evidence={"reason": "retryable-load"},
    )
    first = _checkpoint_manifest(
        checkpoint_root,
        "sleep/retry.bin",
        b"retry-checkpoint",
        checkpoint_id="retry-c1",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=3,
    )
    _register_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-retry",
        manifest=first,
    )
    loading = service.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-retry",
        checkpoint_id="retry-c1",
        new_runtime_generation=2,
        new_parameter_epoch=2,
    )
    assert loading.adoption_state == "loading"
    assert loading.adoption_attempt_id is not None
    failed = service.abort_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-retry",
        attempt_id=loading.adoption_attempt_id,
        reason="loader busy",
    )
    assert failed.status == "pending"
    assert failed.adoption_state == "failed"
    assert failed.adoption_reason == "loader busy"
    assert failed.adoption_attempt_id == loading.adoption_attempt_id
    assert service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).status == "consolidating"

    retried = service.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-retry",
        checkpoint_id="retry-c1",
        new_runtime_generation=2,
        new_parameter_epoch=2,
    )
    assert retried.adoption_state == "loading"
    assert retried.adoption_attempt_id is not None
    assert retried.adoption_attempt_id != loading.adoption_attempt_id
    assert retried.adoption_attempt_generation == 2
    adopted = _adopt_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-retry",
        manifest=first,
    )
    assert adopted.status == "adopted"
    assert adopted.adoption_state == "confirmed"
    assert adopted.adoption_attempt_id == retried.adoption_attempt_id
    assert service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).status == "awake"

    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-cancel",
        base_parameter_epoch=2,
        source_revision=4,
        evidence={"reason": "cancelled-load"},
    )
    second = _checkpoint_manifest(
        checkpoint_root,
        "sleep/cancel.bin",
        b"cancel-checkpoint",
        checkpoint_id="cancel-c2",
        generation=3,
        parameter_epoch=3,
        loaded_version="v3",
        session_revision=5,
    )
    _register_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-cancel",
        manifest=second,
    )
    cancelling = service.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-cancel",
        checkpoint_id="cancel-c2",
        new_runtime_generation=3,
        new_parameter_epoch=3,
    )
    assert cancelling.adoption_state == "loading"
    assert cancelling.adoption_attempt_id is not None
    cancelled = service.resolve_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-cancel",
        decision="rejected",
        reason="operator cancelled load",
    )
    assert cancelled.status == "rejected"
    assert cancelled.adoption_state == "failed"
    assert cancelled.adoption_attempt_id == cancelling.adoption_attempt_id
    assert cancelled.recovery_state == "awaiting_confirmation"
    assert cancelled.recovery_required_action == "cancel_or_restore"
    runtime = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert runtime.status == "consolidating"
    assert runtime.safety_state == "isolating"
    assert runtime.safety_reason == "sleep_recovery_awaiting_confirmation"
    assert runtime.active_sleep_decision_id == "sleep-cancel"
    assert runtime.loaded_version == "v2"
    assert runtime.parameter_epoch == 2
    with pytest.raises(ResearchDawnSleepError) as blocked_while_recovering:
        service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="blocked-recovery",
            event_type="semantic.tick",
            payload={"mode": "consolidating"},
        )
    assert blocked_while_recovering.value.reason == "consolidating"

    recovery_receipt = DawnSleepRecoveryReceipt(
        receipt_id="recovery-cancel-1",
        decision_id="sleep-cancel",
        attempt_id=cancelling.adoption_attempt_id,
        outcome="cancelled",
        loaded_version="v2",
        runtime_generation=2,
        parameter_epoch=2,
    )
    recovered = service.confirm_sleep_recovery(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-cancel",
        receipt=recovery_receipt,
    )
    assert recovered.status == "rejected"
    assert recovered.adoption_state == "cancelled"
    assert recovered.recovery_state == "cancelled"
    assert recovered.recovery_confirmed_outcome == "cancelled"
    assert recovered.recovery_receipt_id == "recovery-cancel-1"
    awake_again = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert awake_again.status == "awake"
    assert awake_again.safety_state == "ready"
    assert awake_again.safety_reason is None
    assert awake_again.active_sleep_decision_id is None
    assert awake_again.loaded_version == "v2"
    assert awake_again.parameter_epoch == 2
    accepted = service.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        local_sequence=1,
        idempotency_key="after-recovery",
        event_type="semantic.awake",
        payload={"mode": "awake"},
    )
    assert accepted.local_sequence == 1
    service.close()


def test_checkpoint_file_ownership_rejects_cross_team_and_path_aliases(
    tmp_path: Path,
) -> None:
    service, _, checkpoint_root = _make_service(tmp_path)
    lease_a, _ = _loaded_runtime(service, team_id=TEAM, ttl_ms=10_000_000)
    lease_b, _ = _loaded_runtime(
        service, team_id=OTHER_TEAM, ttl_ms=10_000_000
    )
    shared = _checkpoint_manifest(
        checkpoint_root,
        "shared/model.bin",
        b"owned-checkpoint",
        checkpoint_id="owned-a",
        generation=1,
        parameter_epoch=1,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease_a.fencing_epoch,
        manifest=shared,
    )

    same_path_other_team = DawnCheckpointManifest(
        checkpoint_id="owned-b",
        relative_path=shared.relative_path,
        sha256=shared.sha256,
        size_bytes=shared.size_bytes,
        runtime_generation=1,
        parameter_epoch=1,
        session_revision=1,
        loaded_version="v1",
        compatibility_manifest=COMPAT,
    )
    with pytest.raises(ResearchDawnCheckpointConflictError) as same_path:
        service.register_checkpoint(
            team_id=OTHER_TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease_b.fencing_epoch,
            manifest=same_path_other_team,
        )
    assert same_path.value.reason == "file_ownership_conflict"

    if os.name == "nt":
        case_alias = DawnCheckpointManifest(
            checkpoint_id="owned-case-alias",
            relative_path="SHARED/MODEL.BIN",
            sha256=shared.sha256,
            size_bytes=shared.size_bytes,
            runtime_generation=1,
            parameter_epoch=1,
            session_revision=1,
            loaded_version="v1",
            compatibility_manifest=COMPAT,
        )
        with pytest.raises(ResearchDawnCheckpointConflictError) as alias_error:
            service.register_checkpoint(
                team_id=OTHER_TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease_b.fencing_epoch,
                manifest=case_alias,
            )
        assert alias_error.value.reason == "file_ownership_conflict"

    hardlink_path = checkpoint_root / "shared/model-hardlink.bin"
    try:
        os.link(checkpoint_root / shared.relative_path, hardlink_path)
    except OSError:
        hardlink_path = None
    if hardlink_path is not None:
        hardlink_manifest = DawnCheckpointManifest(
            checkpoint_id="owned-hardlink",
            relative_path="shared/model-hardlink.bin",
            sha256=shared.sha256,
            size_bytes=shared.size_bytes,
            runtime_generation=1,
            parameter_epoch=1,
            session_revision=1,
            loaded_version="v1",
            compatibility_manifest=COMPAT,
        )
        with pytest.raises(ResearchDawnCheckpointConflictError) as inode_error:
            service.register_checkpoint(
                team_id=OTHER_TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease_b.fencing_epoch,
                manifest=hardlink_manifest,
            )
        assert inode_error.value.reason == "file_ownership_conflict"

    assert [item.checkpoint_id for item in service.list_checkpoints(team_id=TEAM)] == [
        "owned-a"
    ]
    assert service.list_checkpoints(team_id=OTHER_TEAM) == ()
    service.close()


def test_gc_unlink_failure_leaves_retryable_orphan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, database_path, checkpoint_root = _make_service(tmp_path)
    _, old, _ = _seed_gc_old_and_latest(service, checkpoint_root)
    old_path = checkpoint_root / old.relative_path
    real_unlink = runtime_module.os.unlink
    failed = {"done": False}

    def fail_first_unlink(path: Any) -> None:
        if Path(path) == old_path and not failed["done"]:
            failed["done"] = True
            raise PermissionError("simulated locked checkpoint")
        real_unlink(path)

    monkeypatch.setattr(runtime_module.os, "unlink", fail_first_unlink)
    result = service.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert result.deleted_checkpoint_ids == ("gc-old",)
    assert result.orphaned_files == (str(old_path),)
    assert old_path.exists()
    assert [item.checkpoint_id for item in service.list_checkpoints(team_id=TEAM)] == [
        "gc-latest"
    ]
    connection = sqlite3.connect(str(database_path))
    try:
        orphan = connection.execute(
            "SELECT checkpoint_id, attempts, last_error "
            "FROM research_dawn_checkpoint_gc_orphans"
        ).fetchone()
        assert orphan is not None
        assert orphan[0] == "gc-old"
        assert int(orphan[1]) == 1
        assert "simulated locked checkpoint" in str(orphan[2])
    finally:
        connection.close()

    retry = service.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert retry.deleted_checkpoint_ids == ()
    assert retry.orphaned_files == ()
    assert not old_path.exists()
    connection = sqlite3.connect(str(database_path))
    try:
        count = connection.execute(
            "SELECT COUNT(*) FROM research_dawn_checkpoint_gc_orphans"
        ).fetchone()[0]
        assert int(count) == 0
    finally:
        connection.close()
    service.close()


def test_gc_orphan_drain_preserves_file_reregistered_by_other_team(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, database_path, checkpoint_root = _make_service(tmp_path)
    _, old, _ = _seed_gc_old_and_latest(service, checkpoint_root)
    old_path = checkpoint_root / old.relative_path
    real_unlink = runtime_module.os.unlink
    failed = {"done": False}

    def fail_once(path: Any) -> None:
        if Path(path) == old_path and not failed["done"]:
            failed["done"] = True
            raise PermissionError("simulated locked checkpoint")
        real_unlink(path)

    monkeypatch.setattr(runtime_module.os, "unlink", fail_once)
    first = service.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert first.deleted_checkpoint_ids == ("gc-old",)
    assert first.orphaned_files == (str(old_path),)

    lease_b, _ = _loaded_runtime(
        service, team_id=OTHER_TEAM, ttl_ms=10_000_000
    )
    replacement_owner = DawnCheckpointManifest(
        checkpoint_id="other-owner",
        relative_path=old.relative_path,
        sha256=old.sha256,
        size_bytes=old.size_bytes,
        runtime_generation=1,
        parameter_epoch=1,
        session_revision=1,
        loaded_version="v1",
        compatibility_manifest=COMPAT,
    )
    service.register_checkpoint(
        team_id=OTHER_TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease_b.fencing_epoch,
        manifest=replacement_owner,
    )
    service.pin_checkpoint(
        team_id=OTHER_TEAM,
        runtime_id=RUNTIME,
        checkpoint_id="other-owner",
        actor_id="operator-1",
    )
    retry = service.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert retry.orphaned_files == ()
    assert old_path.exists()
    assert service.get_checkpoint(
        team_id=OTHER_TEAM, runtime_id=RUNTIME, checkpoint_id="other-owner"
    ).pinned is True
    connection = sqlite3.connect(str(database_path))
    try:
        count = connection.execute(
            "SELECT COUNT(*) FROM research_dawn_checkpoint_gc_orphans"
        ).fetchone()[0]
        assert int(count) == 0
    finally:
        connection.close()
    service.close()


def test_gc_drain_does_not_unlink_file_replaced_after_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, database_path, checkpoint_root = _make_service(tmp_path)
    _, old, latest = _seed_gc_old_and_latest(service, checkpoint_root)
    old_path = checkpoint_root / old.relative_path
    real_drain = service._drain_gc_orphans
    replaced = {"done": False}

    def replace_after_commit(connection: sqlite3.Connection, *, team_id: str):
        if not replaced["done"]:
            old_path.write_bytes(b"replacement-after-commit")
            replaced["done"] = True
        return real_drain(connection, team_id=team_id)

    monkeypatch.setattr(service, "_drain_gc_orphans", replace_after_commit)
    result = service.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert result.deleted_checkpoint_ids == ("gc-old",)
    assert result.orphaned_files == ()
    assert old_path.read_bytes() == b"replacement-after-commit"
    remaining = service.list_checkpoints(team_id=TEAM)
    assert [item.checkpoint_id for item in remaining] == ["gc-latest"]
    for checkpoint in remaining:
        assert (checkpoint_root / checkpoint.relative_path).exists()
    assert (checkpoint_root / latest.relative_path).exists()
    connection = sqlite3.connect(str(database_path))
    try:
        count = connection.execute(
            "SELECT COUNT(*) FROM research_dawn_checkpoint_gc_orphans"
        ).fetchone()[0]
        assert int(count) == 0
    finally:
        connection.close()
    service.close()


def test_gc_crash_after_metadata_commit_recovers_without_dangling_record(
    tmp_path: Path,
) -> None:
    workspace = Path(__file__).resolve().parents[1]
    compat_json = json.dumps(COMPAT.as_dict())
    script = f"""
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from core.web.services import research_dawn_runtime_service as m
root = Path({json.dumps(str(tmp_path))})
checkpoint_root = root / "checkpoints"
checkpoint_root.mkdir(parents=True, exist_ok=True)
service = m.ResearchDawnRuntimeService(
    root / "crash.sqlite3",
    checkpoint_root,
    clock=lambda: datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC),
    busy_timeout_ms=5000,
)
compat = json.loads({compat_json!r})
service.register_runtime(
    team_id="team-r4",
    runtime_id="dawn-runtime-1",
    model_id="dawn-model",
    desired_active_version="v1",
    compatibility_manifest=compat,
)
lease = service.acquire_lease(
    team_id="team-r4",
    runtime_id="dawn-runtime-1",
    holder_id="holder-a",
    ttl_ms=60000000,
)
service.report_loaded_version(
    team_id="team-r4",
    runtime_id="dawn-runtime-1",
    holder_id="holder-a",
    fencing_epoch=lease.fencing_epoch,
    loaded_version="v1",
    parameter_epoch=1,
    runtime_generation=1,
    compatibility_manifest=compat,
)
old_bytes = b"crash-old"
old_path = checkpoint_root / "files/crash-old.bin"
old_path.parent.mkdir(parents=True, exist_ok=True)
old_path.write_bytes(old_bytes)
old = m.DawnCheckpointManifest(
    checkpoint_id="crash-old",
    relative_path="files/crash-old.bin",
    sha256=hashlib.sha256(old_bytes).hexdigest(),
    size_bytes=len(old_bytes),
    runtime_generation=1,
    parameter_epoch=1,
    session_revision=1,
    loaded_version="v1",
    compatibility_manifest=compat,
)
service.register_checkpoint(
    team_id="team-r4",
    runtime_id="dawn-runtime-1",
    holder_id="holder-a",
    fencing_epoch=lease.fencing_epoch,
    manifest=old,
)
service.set_desired_active_version(
    team_id="team-r4",
    runtime_id="dawn-runtime-1",
    desired_active_version="v2",
)
service.report_loaded_version(
    team_id="team-r4",
    runtime_id="dawn-runtime-1",
    holder_id="holder-a",
    fencing_epoch=lease.fencing_epoch,
    loaded_version="v2",
    parameter_epoch=2,
    runtime_generation=2,
    compatibility_manifest=compat,
)
latest_bytes = b"crash-latest"
latest_path = checkpoint_root / "files/crash-latest.bin"
latest_path.write_bytes(latest_bytes)
latest = m.DawnCheckpointManifest(
    checkpoint_id="crash-latest",
    relative_path="files/crash-latest.bin",
    sha256=hashlib.sha256(latest_bytes).hexdigest(),
    size_bytes=len(latest_bytes),
    runtime_generation=2,
    parameter_epoch=2,
    session_revision=1,
    loaded_version="v2",
    compatibility_manifest=compat,
)
service.register_checkpoint(
    team_id="team-r4",
    runtime_id="dawn-runtime-1",
    holder_id="holder-a",
    fencing_epoch=lease.fencing_epoch,
    manifest=latest,
)
def crash_unlink(path):
    os._exit(37)
m.os.unlink = crash_unlink
service.collect_checkpoint_garbage(
    team_id="team-r4",
    runtime_id="dawn-runtime-1",
    policy=m.DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
)
"""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(workspace) + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(workspace),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 37, completed.stderr
    database_path = tmp_path / "crash.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    old_path = checkpoint_root / "files/crash-old.bin"
    latest_path = checkpoint_root / "files/crash-latest.bin"
    connection = sqlite3.connect(str(database_path))
    try:
        checkpoint_ids = {
            str(row[0])
            for row in connection.execute(
                "SELECT checkpoint_id FROM research_dawn_checkpoints"
            ).fetchall()
        }
        orphans = connection.execute(
            "SELECT checkpoint_id, attempts FROM research_dawn_checkpoint_gc_orphans"
        ).fetchall()
    finally:
        connection.close()
    assert checkpoint_ids == {"crash-latest"}
    assert orphans == [("crash-old", 0)]
    assert old_path.read_bytes() == b"crash-old"
    assert latest_path.read_bytes() == b"crash-latest"

    reopened = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock(), busy_timeout_ms=5000
    )
    recovered = reopened.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert recovered.deleted_checkpoint_ids == ()
    assert recovered.orphaned_files == ()
    assert not old_path.exists()
    assert latest_path.exists()
    for checkpoint in reopened.list_checkpoints(team_id=TEAM):
        assert (checkpoint_root / checkpoint.relative_path).exists()
    connection = sqlite3.connect(str(database_path))
    try:
        count = connection.execute(
            "SELECT COUNT(*) FROM research_dawn_checkpoint_gc_orphans"
        ).fetchone()[0]
        assert int(count) == 0
    finally:
        connection.close()
    reopened.close()


def test_rejected_sleep_checkpoint_cannot_rebind_to_next_decision(
    tmp_path: Path,
) -> None:
    service, _, checkpoint_root = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service, ttl_ms=10_000_000)
    awake_checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "sleep/awake.bin",
        b"awake-checkpoint",
        checkpoint_id="awake-c",
        generation=1,
        parameter_epoch=1,
        session_revision=1,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=awake_checkpoint,
    )
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-first",
        base_parameter_epoch=1,
        source_revision=3,
        evidence={"decision": "first"},
    )
    bound = _checkpoint_manifest(
        checkpoint_root,
        "sleep/first.bin",
        b"first-sleep-candidate",
        checkpoint_id="first-c",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=3,
    )
    first_grant = _issue_sleep_grant(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-first",
        checkpoint_id="first-c",
    )
    registered = service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=bound,
        generation_grant=first_grant,
    )
    assert registered.recovery_pending is True
    service.resolve_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-first",
        decision="rejected",
        reason="first decision failed",
    )
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-second",
        base_parameter_epoch=1,
        source_revision=3,
        evidence={"decision": "second"},
    )
    with pytest.raises(ResearchDawnSleepError) as grant_required:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=bound,
        )
    assert grant_required.value.reason == "generation_grant_required"
    with pytest.raises(ResearchDawnSleepError) as rebind_error:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=bound,
            generation_grant=first_grant,
        )
    assert rebind_error.value.reason == "checkpoint_generation_bound_to_other_decision"
    with pytest.raises(ResearchDawnSleepError) as regrant_denied:
        _issue_sleep_grant(
            service,
            lease_epoch=lease.fencing_epoch,
            decision_id="sleep-second",
            checkpoint_id="first-c",
        )
    assert regrant_denied.value.reason == "checkpoint_generation_bound_other_decision"
    assert service.get_checkpoint(
        team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="first-c"
    ).recovery_pending is False

    with pytest.raises(ResearchDawnSleepError) as awake_replay:
        _issue_sleep_grant(
            service,
            lease_epoch=lease.fencing_epoch,
            decision_id="sleep-second",
            checkpoint_id="awake-c",
        )
    assert awake_replay.value.reason == "checkpoint_already_registered"

    stale_candidate = _checkpoint_manifest(
        checkpoint_root,
        "sleep/stale.bin",
        b"stale-sleep-candidate",
        checkpoint_id="stale-c",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=2,
    )
    stale_grant = _issue_sleep_grant(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-second",
        checkpoint_id="stale-c",
    )
    with pytest.raises(ResearchDawnSleepError) as stale_error:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=stale_candidate,
            generation_grant=stale_grant,
        )
    assert stale_error.value.reason == "stale_checkpoint_for_sleep"
    assert {item.checkpoint_id for item in service.list_checkpoints(team_id=TEAM)} == {
        "awake-c",
        "first-c",
    }
    service.close()


def test_injected_r3_authorizer_guards_versions_and_digests(
    tmp_path: Path,
) -> None:
    class RecordingAuthorizer:
        def __init__(self) -> None:
            self.allowed: set[tuple[str, str, str, str | None]] = set()
            self.calls: list[tuple[str, str, str, str | None]] = []

        def permit(
            self, version_id: str, artifact_digest: str | None
        ) -> None:
            self.allowed.add((TEAM, MODEL, version_id, artifact_digest))

        def revoke(
            self, version_id: str, artifact_digest: str | None
        ) -> None:
            self.allowed.discard((TEAM, MODEL, version_id, artifact_digest))

        def authorize_artifact(
            self,
            *,
            team_id: str,
            model_id: str,
            version_id: str,
            artifact_digest: str | None,
        ) -> bool:
            key = (team_id, model_id, version_id, artifact_digest)
            self.calls.append(key)
            return key in self.allowed

    database_path = tmp_path / "authorized.sqlite3"
    checkpoint_root = tmp_path / "authorized-checkpoints"
    checkpoint_root.mkdir()
    gate = RecordingAuthorizer()
    gate.permit("v1", None)
    gate.permit("v1", "b" * 64)
    gate.permit("v2", None)
    service = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=FakeClock(),
        busy_timeout_ms=5000,
        artifact_authorizer=gate,
    )
    _register_runtime(service, desired="v1")
    lease = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=10_000_000
    )
    with pytest.raises(ResearchDawnArtifactAuthorizationError):
        service.report_loaded_version(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            loaded_version="unregistered-version",
            parameter_epoch=1,
            runtime_generation=1,
            compatibility_manifest=COMPAT,
            artifact_digest="b" * 64,
        )
    with pytest.raises(ResearchDawnArtifactAuthorizationError):
        service.report_loaded_version(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            loaded_version="v1",
            parameter_epoch=1,
            runtime_generation=1,
            compatibility_manifest=COMPAT,
            artifact_digest="c" * 64,
        )
    assert service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).loaded_version is None
    loaded = service.report_loaded_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version="v1",
        parameter_epoch=1,
        runtime_generation=1,
        compatibility_manifest=COMPAT,
        artifact_digest="b" * 64,
    )
    assert loaded.loaded_artifact_digest == "b" * 64

    awake_checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "authorized/awake.bin",
        b"authorized-awake",
        checkpoint_id="auth-awake",
        generation=1,
        parameter_epoch=1,
        session_revision=1,
        artifact_digest="b" * 64,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=awake_checkpoint,
    )
    unauthorized_checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "authorized/denied.bin",
        b"denied-checkpoint",
        checkpoint_id="auth-denied",
        generation=1,
        parameter_epoch=1,
        session_revision=1,
        loaded_version="unregistered-version",
    )
    with pytest.raises(ResearchDawnArtifactAuthorizationError):
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=unauthorized_checkpoint,
        )
    with pytest.raises(ResearchDawnArtifactAuthorizationError):
        service.set_desired_active_version(
            team_id=TEAM,
            runtime_id=RUNTIME,
            desired_active_version="desired-not-registered",
        )

    service.set_desired_active_version(
        team_id=TEAM, runtime_id=RUNTIME, desired_active_version="v2"
    )
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="authorized-sleep",
        base_parameter_epoch=1,
        source_revision=3,
        evidence={"reason": "authorized-adoption"},
    )
    sleep_checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "authorized/sleep.bin",
        b"authorized-sleep-checkpoint",
        checkpoint_id="auth-sleep",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=4,
        artifact_digest="d" * 64,
    )
    gate.permit("v2", "d" * 64)
    sleep_grant = _issue_sleep_grant(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="authorized-sleep",
        checkpoint_id="auth-sleep",
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=sleep_checkpoint,
        generation_grant=sleep_grant,
    )
    gate.revoke("v2", "d" * 64)
    with pytest.raises(ResearchDawnArtifactAuthorizationError):
        service.begin_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="authorized-sleep",
            checkpoint_id="auth-sleep",
            new_runtime_generation=2,
            new_parameter_epoch=2,
        )
    gate.permit("v2", "d" * 64)
    started = service.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="authorized-sleep",
        checkpoint_id="auth-sleep",
        new_runtime_generation=2,
        new_parameter_epoch=2,
    )
    assert started.adoption_attempt_id is not None
    receipt = DawnSleepAdoptionReceipt(
        receipt_id="authorized-receipt",
        attempt_id=started.adoption_attempt_id,
        decision_id="authorized-sleep",
        checkpoint_id="auth-sleep",
        runtime_generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        checkpoint_sha256=sleep_checkpoint.sha256,
        artifact_digest="d" * 64,
    )
    gate.revoke("v2", "d" * 64)
    with pytest.raises(ResearchDawnArtifactAuthorizationError):
        service.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="authorized-sleep",
            receipt=receipt,
        )
    gate.permit("v2", "d" * 64)
    adopted = service.confirm_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="authorized-sleep",
        receipt=receipt,
    )
    assert adopted.status == "adopted"
    assert (TEAM, MODEL, "v1", None) in gate.calls
    assert (TEAM, MODEL, "v1", "b" * 64) in gate.calls
    assert (TEAM, MODEL, "v2", "d" * 64) in gate.calls
    assert all(
        call[3] not in {awake_checkpoint.sha256, sleep_checkpoint.sha256}
        for call in gate.calls
    )
    service.close()


def test_toctou_replacement_and_windows_reparse_point_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, database_path, checkpoint_root = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service, ttl_ms=10_000_000)
    manifest = _checkpoint_manifest(
        checkpoint_root,
        "toctou/checkpoint.bin",
        b"verified-checkpoint",
        checkpoint_id="toctou-c1",
        generation=1,
        parameter_epoch=1,
    )
    target_path = checkpoint_root / manifest.relative_path
    real_verify = service._verify_checkpoint_file_identity

    def verify_then_replace(
        *, relative_path: str, sha256: str, size_bytes: int
    ):
        token = real_verify(
            relative_path=relative_path, sha256=sha256, size_bytes=size_bytes
        )
        replacement = target_path.with_name("replacement.tmp")
        replacement.write_bytes(b"X" * len(b"verified-checkpoint"))
        os.replace(replacement, target_path)
        return token

    monkeypatch.setattr(
        service, "_verify_checkpoint_file_identity", verify_then_replace
    )
    with pytest.raises(ResearchDawnCheckpointError) as changed:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=manifest,
        )
    assert changed.value.reason == "file_changed"
    assert service.list_checkpoints(team_id=TEAM) == ()
    connection = sqlite3.connect(str(database_path))
    try:
        ownership_count = connection.execute(
            "SELECT COUNT(*) FROM research_dawn_checkpoint_files"
        ).fetchone()[0]
        assert int(ownership_count) == 0
    finally:
        connection.close()

    monkeypatch.setattr(
        service, "_verify_checkpoint_file_identity", real_verify
    )
    reparse_dir = checkpoint_root / "reparse-dir"
    reparse_dir.mkdir()
    reparse_file = reparse_dir / "nested.bin"
    reparse_file.write_bytes(b"inside-reparse")
    real_lstat = Path.lstat

    def fake_reparse_lstat(path: Path):
        info = real_lstat(path)
        if path == reparse_dir:
            return types.SimpleNamespace(
                st_mode=info.st_mode,
                st_file_attributes=getattr(info, "st_file_attributes", 0) | 0x400,
            )
        return info

    monkeypatch.setattr(Path, "lstat", fake_reparse_lstat)
    reparse_manifest = DawnCheckpointManifest(
        checkpoint_id="reparse-c",
        relative_path="reparse-dir/nested.bin",
        sha256=hashlib.sha256(b"inside-reparse").hexdigest(),
        size_bytes=len(b"inside-reparse"),
        runtime_generation=1,
        parameter_epoch=1,
        session_revision=1,
        loaded_version="v1",
        compatibility_manifest=COMPAT,
    )
    with pytest.raises(ResearchDawnCheckpointError) as reparse_error:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=reparse_manifest,
        )
    assert reparse_error.value.reason == "symlink_rejected"
    service.close()


def test_clock_rollback_cannot_revive_expired_lease_but_new_epoch_uses_clock(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    service, _, _ = _make_service(tmp_path, clock)
    _register_runtime(service)
    t0 = int(clock().timestamp() * 1000)
    lease_1 = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=1000
    )
    assert lease_1.acquired_at_ms == t0
    clock.advance(1000)
    with pytest.raises(ResearchDawnLeaseError) as observed_expiry:
        service.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease_1.fencing_epoch,
        )
    assert observed_expiry.value.reason == "lease_expired"
    clock.advance(-600)
    with pytest.raises(ResearchDawnLeaseError) as rolled_back:
        service.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease_1.fencing_epoch,
        )
    assert rolled_back.value.reason == "lease_expired"
    persisted = service.get_lease(
        team_id=TEAM, runtime_id=RUNTIME, lease_id=lease_1.lease_id
    )
    assert persisted.active is False
    assert persisted.ended_at_ms == t0 + 1000

    lease_2 = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=1000
    )
    assert lease_2.fencing_epoch == 2
    assert lease_2.acquired_at_ms == t0 + 400
    assert lease_2.expires_at_ms == t0 + 1400
    clock.advance(1000)
    lease_3 = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_B, ttl_ms=2000
    )
    assert lease_3.fencing_epoch == 3
    assert lease_3.acquired_at_ms == t0 + 1400
    assert lease_3.expires_at_ms == t0 + 3400
    clock.advance(-1000)
    with pytest.raises(ResearchDawnLeaseError) as old_epoch:
        service.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease_2.fencing_epoch,
        )
    assert old_epoch.value.reason == "stale_epoch"
    active_new = service.heartbeat(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_3.fencing_epoch,
    )
    assert active_new.active is True
    service.close()


def test_telemetry_integer_aggregation_overflow_rolls_back_whole_batch(
    tmp_path: Path,
) -> None:
    service, database_path, _ = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service)
    max_int64 = 2**63 - 1
    base_start = 1_760_000_000_000
    increment_fields = (
        "ticks",
        "neural_updates",
        "nanbeige_calls",
        "sleep_requests",
        "errors",
        "checkpoint_count",
    )
    for index, field in enumerate(increment_fields):
        start = base_start + index * 120_000
        service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            batch_id=f"max-{field}",
            bucket_start=start,
            bucket_end=start + 60_000,
            **{field: max_int64},
        )
        with pytest.raises(ResearchDawnTelemetryError) as overflow:
            service.record_telemetry(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                batch_id=f"overflow-{field}",
                bucket_start=start,
                bucket_end=start + 60_000,
                **{field: 2},
            )
        assert overflow.value.reason == "integer_overflow"
        aggregate = service.query_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            bucket_start=start,
            bucket_end=start + 60_000,
        )[0]
        assert getattr(aggregate, field) == max_int64
        assert aggregate.batch_count == 1

    batch_count_start = base_start + len(increment_fields) * 120_000
    batch_count_end = batch_count_start + 60_000
    connection = sqlite3.connect(str(database_path))
    try:
        connection.execute(
            "INSERT INTO research_dawn_telemetry_aggregates ("
            "team_id, runtime_id, bucket_start_ms, bucket_end_ms, batch_count, "
            "ticks, neural_updates, nanbeige_calls, sleep_requests, errors, "
            "latency_ms_sum, latency_ms_max, checkpoint_count, updated_at"
            ") VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 0, 0, 0, 0, ?)",
            (
                TEAM,
                RUNTIME,
                batch_count_start,
                batch_count_end,
                max_int64,
                "2026-07-01T12:00:00.000Z",
            ),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ResearchDawnTelemetryError) as batch_count_overflow:
        service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            batch_id="overflow-batch-count",
            bucket_start=batch_count_start,
            bucket_end=batch_count_end,
            ticks=1,
        )
    assert batch_count_overflow.value.reason == "integer_overflow"
    aggregates = service.query_telemetry(
        team_id=TEAM,
        runtime_id=RUNTIME,
        bucket_start=batch_count_start,
        bucket_end=batch_count_end,
    )
    assert aggregates[0].batch_count == max_int64
    assert aggregates[0].ticks == 0

    connection = sqlite3.connect(str(database_path))
    try:
        rejected_batches = connection.execute(
            "SELECT batch_id FROM research_dawn_telemetry_batches "
            "WHERE batch_id LIKE 'overflow-%'"
        ).fetchall()
        assert rejected_batches == []
    finally:
        connection.close()
    service.close()


def test_replay_pagination_is_bounded_and_preserves_missing_ranges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _, _ = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service)
    for sequence in (2, 5, 6, 9, 12):
        service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=sequence,
            idempotency_key=f"page-{sequence}",
            event_type="semantic.page",
            payload={"sequence": sequence},
        )

    captured_sql: list[str] = []
    real_connect = sqlite3.connect

    def traced_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = real_connect(*args, **kwargs)
        connection.set_trace_callback(captured_sql.append)
        return connection

    monkeypatch.setattr(runtime_module.sqlite3, "connect", traced_connect)
    page_one = service.read_replay(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, limit=2
    )
    page_queries = [
        statement
        for statement in captured_sql
        if "FROM research_dawn_observations" in statement
        and "MAX(local_sequence)" not in statement
    ]
    assert page_queries
    assert all("ORDER BY local_sequence LIMIT" in statement for statement in page_queries)
    assert [item.local_sequence for item in page_one.observations] == [2, 5]
    assert [
        (item.start_sequence, item.end_sequence) for item in page_one.missing_ranges
    ] == [(1, 1), (3, 4)]
    assert page_one.has_more is True
    assert page_one.next_after_sequence == 5

    page_two = service.read_replay(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        after_sequence=page_one.next_after_sequence,
        limit=2,
    )
    assert [item.local_sequence for item in page_two.observations] == [6, 9]
    assert [
        (item.start_sequence, item.end_sequence) for item in page_two.missing_ranges
    ] == [(7, 8)]
    assert page_two.has_more is True
    assert page_two.next_after_sequence == 9

    page_three = service.read_replay(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        after_sequence=page_two.next_after_sequence,
        through_sequence=15,
        limit=2,
    )
    assert [item.local_sequence for item in page_three.observations] == [12]
    assert [
        (item.start_sequence, item.end_sequence) for item in page_three.missing_ranges
    ] == [(10, 11), (13, 15)]
    assert page_three.has_more is False
    assert page_three.next_after_sequence == 12
    service.close()


def test_sleep_adoption_attempts_fence_stale_receipts_and_aborts(
    tmp_path: Path,
) -> None:
    service, _, checkpoint_root = _make_service(tmp_path)
    lease, _ = _loaded_runtime(
        service, desired="v2", loaded="v1", ttl_ms=10_000_000
    )
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-attempt",
        base_parameter_epoch=1,
        source_revision=5,
        evidence={"reason": "attempt-fencing"},
    )
    manifest = _checkpoint_manifest(
        checkpoint_root,
        "sleep/attempt.bin",
        b"attempt-checkpoint",
        checkpoint_id="attempt-cp",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=6,
    )
    _register_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-attempt",
        manifest=manifest,
    )

    first = service.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-attempt",
        checkpoint_id="attempt-cp",
        new_runtime_generation=2,
        new_parameter_epoch=2,
    )
    assert first.adoption_state == "loading"
    assert first.adoption_attempt_id is not None
    assert first.adoption_attempt_generation == 1
    late_receipt = DawnSleepAdoptionReceipt(
        receipt_id="late-attempt-receipt",
        attempt_id=first.adoption_attempt_id,
        decision_id="sleep-attempt",
        checkpoint_id="attempt-cp",
        runtime_generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        checkpoint_sha256=manifest.sha256,
    )

    failed = service.abort_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-attempt",
        attempt_id=first.adoption_attempt_id,
        reason="loader process exited",
    )
    assert failed.status == "pending"
    assert failed.adoption_state == "failed"
    assert failed.adoption_attempt_id == first.adoption_attempt_id
    assert service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).status == "consolidating"
    with pytest.raises(ResearchDawnSleepError) as duplicate_abort:
        service.abort_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-attempt",
            attempt_id=first.adoption_attempt_id,
            reason="duplicate abort",
        )
    assert duplicate_abort.value.reason == "adoption_not_loading"
    assert (
        service.get_sleep_request(
            team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-attempt"
        ).adoption_state
        == "failed"
    )

    second = service.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-attempt",
        checkpoint_id="attempt-cp",
        new_runtime_generation=2,
        new_parameter_epoch=2,
    )
    assert second.adoption_state == "loading"
    assert second.adoption_attempt_id is not None
    assert second.adoption_attempt_id != first.adoption_attempt_id
    assert second.adoption_attempt_generation == 2

    with pytest.raises(ResearchDawnSleepError) as stale_confirm:
        service.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-attempt",
            receipt=late_receipt,
        )
    assert stale_confirm.value.reason == "attempt_mismatch"
    unresolved = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert unresolved.status == "consolidating"
    assert unresolved.loaded_version == "v1"
    assert unresolved.parameter_epoch == 1
    still_loading = service.get_sleep_request(
        team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-attempt"
    )
    assert still_loading.status == "pending"
    assert still_loading.adoption_state == "loading"
    assert still_loading.adoption_attempt_id == second.adoption_attempt_id

    with pytest.raises(ResearchDawnSleepError) as wrong_attempt:
        service.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-attempt",
            receipt=DawnSleepAdoptionReceipt(
                receipt_id="bogus-attempt-receipt",
                attempt_id="sleep-attempt-does-not-exist",
                decision_id="sleep-attempt",
                checkpoint_id="attempt-cp",
                runtime_generation=2,
                parameter_epoch=2,
                loaded_version="v2",
                checkpoint_sha256=manifest.sha256,
            ),
        )
    assert wrong_attempt.value.reason == "attempt_mismatch"
    with pytest.raises(ResearchDawnSleepError) as stale_abort:
        service.abort_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-attempt",
            attempt_id=first.adoption_attempt_id,
            reason="stale abort",
        )
    assert stale_abort.value.reason == "attempt_mismatch"
    assert (
        service.get_sleep_request(
            team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-attempt"
        ).adoption_state
        == "loading"
    )

    good_receipt = DawnSleepAdoptionReceipt(
        receipt_id="attempt-two-receipt",
        attempt_id=second.adoption_attempt_id,
        decision_id="sleep-attempt",
        checkpoint_id="attempt-cp",
        runtime_generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        checkpoint_sha256=manifest.sha256,
    )
    adopted = service.confirm_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-attempt",
        receipt=good_receipt,
    )
    assert adopted.status == "adopted"
    assert adopted.adoption_state == "confirmed"
    assert adopted.adoption_attempt_id == second.adoption_attempt_id
    awake = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert awake.status == "awake"
    assert awake.loaded_version == "v2"
    assert awake.runtime_generation == 2
    assert awake.parameter_epoch == 2
    assert awake.current_checkpoint_id == "attempt-cp"
    with pytest.raises(ResearchDawnSleepError) as duplicate_confirm:
        service.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-attempt",
            receipt=good_receipt,
        )
    assert duplicate_confirm.value.reason == "no_pending_sleep"
    assert service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).revision == awake.revision
    service.close()


def test_rejected_loading_isolation_requires_restore_receipt_and_survives_restart(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    service, database_path, checkpoint_root = _make_service(tmp_path, clock)
    old_model_digest = hashlib.sha256(b"old-v1-model-artifact").hexdigest()
    lease, _ = _loaded_runtime(
        service,
        desired="v2",
        loaded="v1",
        ttl_ms=1000,
        artifact_digest=old_model_digest,
    )
    old_checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "awake/old-v1.bin",
        b"old-v1-before-sleep",
        checkpoint_id="old-v1-cp",
        generation=1,
        parameter_epoch=1,
        loaded_version="v1",
        session_revision=3,
        artifact_digest=old_model_digest,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=old_checkpoint,
    )
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-restore",
        base_parameter_epoch=1,
        source_revision=4,
        evidence={"reason": "restore-path"},
    )
    manifest = _checkpoint_manifest(
        checkpoint_root,
        "sleep/restore.bin",
        b"restore-checkpoint",
        checkpoint_id="restore-cp",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=5,
    )
    _register_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-restore",
        manifest=manifest,
    )
    loading = service.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-restore",
        checkpoint_id="restore-cp",
        new_runtime_generation=2,
        new_parameter_epoch=2,
    )
    attempt_id = loading.adoption_attempt_id
    assert attempt_id is not None

    rejected = service.resolve_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-restore",
        decision="rejected",
        reason="quality gate failed",
    )
    assert rejected.status == "rejected"
    assert rejected.adoption_state == "failed"
    assert rejected.adoption_attempt_id == attempt_id
    assert rejected.recovery_state == "awaiting_confirmation"
    assert rejected.recovery_required_action == "cancel_or_restore"
    isolated = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert isolated.status == "consolidating"
    assert isolated.safety_state == "isolating"
    assert isolated.safety_reason == "sleep_recovery_awaiting_confirmation"
    assert isolated.active_sleep_decision_id == "sleep-restore"
    assert isolated.loaded_version == "v1"
    assert isolated.runtime_generation == 1
    assert isolated.parameter_epoch == 1

    ordinary_writes = [
        lambda: service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="isolated-observation",
            event_type="semantic.tick",
            payload={"mode": "isolated"},
        ),
        lambda: service.acknowledge_observations(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            up_to_sequence=1,
        ),
        lambda: service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            batch_id="isolated-telemetry",
            bucket_start=1000,
            bucket_end=2000,
            ticks=1,
        ),
        lambda: service.report_loaded_version(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            loaded_version="v2",
            parameter_epoch=2,
            runtime_generation=2,
            compatibility_manifest=COMPAT,
        ),
    ]
    for blocked_call in ordinary_writes:
        with pytest.raises(ResearchDawnSleepError) as blocked:
            blocked_call()
        assert blocked.value.reason == "consolidating"
    state_calls = [
        lambda: service.request_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-other",
            base_parameter_epoch=1,
            source_revision=5,
            evidence={"other": True},
        ),
        lambda: service.begin_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-restore",
            checkpoint_id="restore-cp",
            new_runtime_generation=2,
            new_parameter_epoch=2,
        ),
        lambda: service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=manifest,
        ),
    ]
    for blocked_call in state_calls:
        with pytest.raises(ResearchDawnSleepError) as blocked_state:
            blocked_call()
        assert blocked_state.value.reason in {
            "already_resolved",
            "no_pending_sleep",
            "runtime_isolated",
        }

    recovery_base = {
        "receipt_id": "recovery-restored-1",
        "decision_id": "sleep-restore",
        "attempt_id": attempt_id,
        "outcome": "restored",
        "loaded_version": "v1",
        "runtime_generation": 1,
        "parameter_epoch": 1,
        "checkpoint_id": old_checkpoint.checkpoint_id,
        "checkpoint_sha256": old_checkpoint.sha256,
        "artifact_digest": old_model_digest,
    }
    with pytest.raises(ResearchDawnSleepError) as wrong_decision_receipt:
        service.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-restore",
            receipt=DawnSleepRecoveryReceipt(
                **{**recovery_base, "decision_id": "other-decision"}
            ),
        )
    assert wrong_decision_receipt.value.reason == "receipt_mismatch"
    with pytest.raises(ResearchDawnSleepError) as wrong_attempt_receipt:
        service.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-restore",
            receipt=DawnSleepRecoveryReceipt(
                **{**recovery_base, "attempt_id": "wrong-attempt"}
            ),
        )
    assert wrong_attempt_receipt.value.reason == "attempt_mismatch"
    with pytest.raises(ResearchDawnSleepError) as new_target_receipt:
        service.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-restore",
            receipt=DawnSleepRecoveryReceipt(
                **{
                    **recovery_base,
                    "loaded_version": "v2",
                    "runtime_generation": 2,
                    "parameter_epoch": 2,
                }
            ),
        )
    assert new_target_receipt.value.reason == "receipt_mismatch"
    with pytest.raises(ResearchDawnLeaseError) as wrong_holder_receipt:
        service.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-restore",
            receipt=DawnSleepRecoveryReceipt(**recovery_base),
        )
    assert wrong_holder_receipt.value.reason == "holder_mismatch"
    still_isolated = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert still_isolated.status == "consolidating"
    assert still_isolated.safety_state == "isolating"
    assert (
        service.get_sleep_request(
            team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-restore"
        ).recovery_state
        == "awaiting_confirmation"
    )

    service.close()
    clock.advance(2000)
    reopened = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=clock, busy_timeout_ms=5000
    )
    after_restart = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert after_restart.status == "consolidating"
    assert after_restart.safety_state == "isolating"
    assert after_restart.safety_reason == "sleep_recovery_awaiting_confirmation"
    assert after_restart.loaded_version == "v1"
    persisted = reopened.get_sleep_request(
        team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-restore"
    )
    assert persisted.recovery_state == "awaiting_confirmation"
    assert persisted.adoption_attempt_id == attempt_id

    restore_receipt = DawnSleepRecoveryReceipt(**recovery_base)
    with pytest.raises(ResearchDawnLeaseError) as expired_old:
        reopened.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-restore",
            receipt=restore_receipt,
        )
    assert expired_old.value.reason == "lease_expired"
    lease_b = reopened.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_B, ttl_ms=60_000
    )
    assert lease_b.fencing_epoch == 2
    with pytest.raises(ResearchDawnSleepError) as post_restart_blocked:
        reopened.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease_b.fencing_epoch,
            batch_id="post-restart-blocked",
            bucket_start=1000,
            bucket_end=2000,
            ticks=1,
        )
    assert post_restart_blocked.value.reason in {"consolidating", "runtime_isolated"}
    with pytest.raises(ResearchDawnLeaseError) as stale_old_lease:
        reopened.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-restore",
            receipt=restore_receipt,
        )
    assert stale_old_lease.value.reason == "stale_epoch"
    with pytest.raises(ResearchDawnSleepError) as stale_attempt_after_restart:
        reopened.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease_b.fencing_epoch,
            decision_id="sleep-restore",
            receipt=DawnSleepRecoveryReceipt(
                **{**recovery_base, "attempt_id": "stale-attempt"}
            ),
        )
    assert stale_attempt_after_restart.value.reason == "attempt_mismatch"
    recovered = reopened.confirm_sleep_recovery(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_b.fencing_epoch,
        decision_id="sleep-restore",
        receipt=restore_receipt,
    )
    assert recovered.status == "rejected"
    assert recovered.adoption_state == "cancelled"
    assert recovered.recovery_state == "restored"
    assert recovered.recovery_confirmed_outcome == "restored"
    assert recovered.recovery_receipt_id == "recovery-restored-1"
    awake = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert awake.status == "awake"
    assert awake.safety_state == "ready"
    assert awake.safety_reason is None
    assert awake.active_sleep_decision_id is None
    assert awake.loaded_version == "v1"
    assert awake.runtime_generation == 1
    assert awake.parameter_epoch == 1
    assert awake.current_checkpoint_id == old_checkpoint.checkpoint_id
    with pytest.raises(ResearchDawnLeaseError) as old_epoch_write:
        reopened.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="old-epoch-after-restore",
            event_type="semantic.awake",
            payload={"mode": "awake"},
        )
    assert old_epoch_write.value.reason == "stale_epoch"
    accepted = reopened.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_b.fencing_epoch,
        local_sequence=1,
        idempotency_key="restored-awake",
        event_type="semantic.awake",
        payload={"mode": "awake"},
    )
    assert accepted.local_sequence == 1
    reopened.close()


def test_late_checkpoint_grant_cannot_bind_rejected_decision_to_next_sleep(
    tmp_path: Path,
) -> None:
    service, _, checkpoint_root = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service, ttl_ms=10_000_000)
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-a",
        base_parameter_epoch=1,
        source_revision=5,
        evidence={"decision": "A"},
    )
    late_manifest = _checkpoint_manifest(
        checkpoint_root,
        "sleep/late-a.bin",
        b"late-a-checkpoint",
        checkpoint_id="late-a",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=5,
    )
    grant_a = _issue_sleep_grant(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-a",
        checkpoint_id="late-a",
    )
    replayed_grant = _issue_sleep_grant(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-a",
        checkpoint_id="late-a",
    )
    assert replayed_grant == grant_a
    service.resolve_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-a",
        decision="rejected",
        reason="A rejected before registering its file",
    )
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-b",
        base_parameter_epoch=1,
        source_revision=5,
        evidence={"decision": "B"},
    )
    with pytest.raises(ResearchDawnSleepError) as no_grant:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=late_manifest,
        )
    assert no_grant.value.reason == "generation_grant_required"
    with pytest.raises(ResearchDawnSleepError) as foreign_grant:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=late_manifest,
            generation_grant=grant_a,
        )
    assert foreign_grant.value.reason == "checkpoint_generation_bound_to_other_decision"
    with pytest.raises(ResearchDawnSleepError) as regrant_denied:
        _issue_sleep_grant(
            service,
            lease_epoch=lease.fencing_epoch,
            decision_id="sleep-b",
            checkpoint_id="late-a",
        )
    assert regrant_denied.value.reason == "checkpoint_generation_bound_other_decision"
    assert service.list_checkpoints(team_id=TEAM) == ()
    with pytest.raises(ResearchDawnNotFoundError):
        service.get_checkpoint(
            team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="late-a"
        )
    assert (
        service.get_sleep_request(
            team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-b"
        ).status
        == "pending"
    )

    own_manifest = _checkpoint_manifest(
        checkpoint_root,
        "sleep/b-own.bin",
        b"b-own-checkpoint",
        checkpoint_id="b-own",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=5,
    )
    registered = _register_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-b",
        manifest=own_manifest,
    )
    assert registered.recovery_pending is True
    with pytest.raises(ResearchDawnSleepError) as replay_foreign:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=late_manifest,
            generation_grant=grant_a,
        )
    assert replay_foreign.value.reason == "checkpoint_generation_bound_to_other_decision"
    assert {
        item.checkpoint_id for item in service.list_checkpoints(team_id=TEAM)
    } == {"b-own"}
    adopted = _adopt_sleep_checkpoint(
        service,
        lease_epoch=lease.fencing_epoch,
        decision_id="sleep-b",
        manifest=own_manifest,
    )
    assert adopted.status == "adopted"
    runtime = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert runtime.status == "awake"
    assert runtime.loaded_version == "v2"
    assert runtime.current_checkpoint_id == "b-own"
    service.close()


def test_concurrent_gc_cannot_delete_replacement_registered_after_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    service, _, checkpoint_root = _make_service(tmp_path, clock)
    lease, _ = _loaded_runtime(
        service, desired="v1", loaded="v1", ttl_ms=10_000_000
    )
    old_manifest = _checkpoint_manifest(
        checkpoint_root,
        "gc-aba/target.bin",
        b"gc-aba-old",
        checkpoint_id="gc-aba",
        generation=1,
        parameter_epoch=1,
        loaded_version="v1",
        session_revision=1,
    )
    old = service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=old_manifest,
    )
    assert old.registration_token != ""
    service.set_desired_active_version(
        team_id=TEAM, runtime_id=RUNTIME, desired_active_version="v2"
    )
    service.report_loaded_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version="v2",
        parameter_epoch=2,
        runtime_generation=2,
        compatibility_manifest=COMPAT,
    )
    pinned_manifest = _checkpoint_manifest(
        checkpoint_root,
        "gc-aba/pinned.bin",
        b"gc-aba-pinned",
        checkpoint_id="gc-pinned",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=2,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=pinned_manifest,
    )
    service.pin_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        checkpoint_id="gc-pinned",
        actor_id="operator-1",
        reason="keep while GC races",
    )

    verified_event = threading.Event()
    resume_event = threading.Event()
    hook_lock = threading.Lock()
    verified_once = {"done": False}
    real_verify = service._verify_checkpoint_file_identity

    def blocking_verify(*, relative_path: str, sha256: str, size_bytes: int):
        token = real_verify(
            relative_path=relative_path, sha256=sha256, size_bytes=size_bytes
        )
        with hook_lock:
            should_block = (
                relative_path == old_manifest.relative_path
                and not verified_once["done"]
            )
            if should_block:
                verified_once["done"] = True
        if should_block:
            verified_event.set()
            assert resume_event.wait(15)
        return token

    monkeypatch.setattr(
        service, "_verify_checkpoint_file_identity", blocking_verify
    )
    gc_errors: list[BaseException] = []

    def run_old_gc() -> None:
        try:
            service.collect_checkpoint_garbage(
                team_id=TEAM,
                runtime_id=RUNTIME,
                policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
            )
        except BaseException as error:  # noqa: BLE001 - surfaced by the assertions below
            gc_errors.append(error)

    old_gc_thread = threading.Thread(target=run_old_gc, daemon=True)
    old_gc_thread.start()
    assert verified_event.wait(10)

    first_gc = service.collect_checkpoint_garbage(
        team_id=TEAM,
        runtime_id=RUNTIME,
        policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
    )
    assert first_gc.deleted_checkpoint_ids == ("gc-aba",)
    assert not (checkpoint_root / old_manifest.relative_path).exists()

    replacement_bytes = b"gc-aba-replacement-created-after-old-gc"
    replacement_manifest = _checkpoint_manifest(
        checkpoint_root,
        old_manifest.relative_path,
        replacement_bytes,
        checkpoint_id="gc-aba",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=3,
    )
    replacement = service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=replacement_manifest,
    )
    assert replacement.registration_token != old.registration_token
    assert replacement.sha256 == hashlib.sha256(replacement_bytes).hexdigest()

    service.set_desired_active_version(
        team_id=TEAM, runtime_id=RUNTIME, desired_active_version="v3"
    )
    service.report_loaded_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version="v3",
        parameter_epoch=3,
        runtime_generation=3,
        compatibility_manifest=COMPAT,
    )
    newest_manifest = _checkpoint_manifest(
        checkpoint_root,
        "gc-aba/newest.bin",
        b"gc-aba-newest",
        checkpoint_id="gc-newest",
        generation=3,
        parameter_epoch=3,
        loaded_version="v3",
        session_revision=4,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=newest_manifest,
    )
    resume_event.set()
    old_gc_thread.join(15)
    assert not old_gc_thread.is_alive()
    assert len(gc_errors) == 1
    assert isinstance(gc_errors[0], ResearchDawnRetentionError)
    assert gc_errors[0].reason == "candidate_set_changed"
    stored = service.get_checkpoint(
        team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="gc-aba"
    )
    assert stored.registration_token == replacement.registration_token
    assert stored.sha256 == replacement.sha256
    replacement_path = checkpoint_root / old_manifest.relative_path
    assert replacement_path.exists()
    assert replacement_path.read_bytes() == replacement_bytes
    assert service.get_checkpoint(
        team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="gc-pinned"
    ).pinned is True
    assert service.get_checkpoint(
        team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="gc-newest"
    ).checkpoint_id == "gc-newest"
    service.close()


def test_clock_rollback_at_expiration_lock_boundary_cannot_revive_old_epoch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    service, _, _ = _make_service(tmp_path, clock)
    lease, _ = _loaded_runtime(service, ttl_ms=1000)
    expiry_ms = lease.expires_at_ms
    clock.current = datetime.fromtimestamp(expiry_ms / 1000.0, tz=UTC)
    entered = threading.Event()
    release = threading.Event()
    real_record = service._record_lease_expiration_in_tx
    hook_lock = threading.Lock()
    record_calls = {"count": 0}

    def blocking_record(connection: sqlite3.Connection, **kwargs: Any) -> bool:
        with hook_lock:
            should_block = record_calls["count"] == 0
            if should_block:
                record_calls["count"] += 1
        if should_block:
            entered.set()
            assert release.wait(15)
        return real_record(connection, **kwargs)

    monkeypatch.setattr(
        service, "_record_lease_expiration_in_tx", blocking_record
    )
    a_result: dict[str, Any] = {}

    def heartbeat_a() -> None:
        try:
            service.heartbeat(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
            )
        except BaseException as error:  # noqa: BLE001 - asserted below
            a_result["error"] = error
        else:
            a_result["ok"] = True

    thread_a = threading.Thread(target=heartbeat_a, daemon=True)
    thread_a.start()
    assert entered.wait(10)
    rolled_back_ms = expiry_ms - 900
    clock.current = datetime.fromtimestamp(rolled_back_ms / 1000.0, tz=UTC)
    b_done = threading.Event()
    b_result: dict[str, Any] = {}

    def heartbeat_b() -> None:
        try:
            service.heartbeat(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
            )
        except BaseException as error:  # noqa: BLE001 - asserted below
            b_result["error"] = error
        else:
            b_result["ok"] = True
        finally:
            b_done.set()

    thread_b = threading.Thread(target=heartbeat_b, daemon=True)
    thread_b.start()
    assert b_done.wait(0.25) is False
    release.set()
    thread_a.join(10)
    thread_b.join(10)
    assert not thread_a.is_alive()
    assert not thread_b.is_alive()
    error_a = a_result.get("error")
    assert isinstance(error_a, ResearchDawnLeaseError)
    assert error_a.reason == "lease_expired"
    assert error_a.expiration_recorded is True
    error_b = b_result.get("error")
    assert isinstance(error_b, ResearchDawnLeaseError)
    assert error_b.reason == "lease_expired"
    assert b_result.get("ok") is not True
    persisted = service.get_lease(
        team_id=TEAM, runtime_id=RUNTIME, lease_id=lease.lease_id
    )
    assert persisted.active is False
    assert persisted.ended_at_ms == expiry_ms
    assert persisted.end_reason == "expired"

    fenced_calls = [
        lambda: service.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
        ),
        lambda: service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="rolled-back-expired",
            event_type="semantic.tick",
            payload={"mode": "expired"},
        ),
        lambda: service.acknowledge_observations(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            up_to_sequence=1,
        ),
        lambda: service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            batch_id="rolled-back-expired",
            bucket_start=1000,
            bucket_end=2000,
            ticks=1,
        ),
    ]
    for fenced_call in fenced_calls:
        with pytest.raises(ResearchDawnLeaseError) as fenced:
            fenced_call()
        assert fenced.value.reason == "lease_expired"
    assert (
        service.get_ack_cursor(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A
        )
        is None
    )
    assert (
        service.read_replay(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A
        ).observations
        == ()
    )
    assert (
        service.query_telemetry(
            team_id=TEAM, runtime_id=RUNTIME, bucket_start=1000, bucket_end=2000
        )
        == ()
    )

    lease_b = service.acquire_lease(
        team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_B, ttl_ms=500
    )
    assert lease_b.fencing_epoch == 2
    assert lease_b.acquired_at_ms == rolled_back_ms
    assert lease_b.expires_at_ms == rolled_back_ms + 500
    clock.current = datetime.fromtimestamp(
        lease_b.expires_at_ms / 1000.0, tz=UTC
    )
    with pytest.raises(ResearchDawnLeaseError) as telemetry_observation:
        service.record_telemetry(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease_b.fencing_epoch,
            batch_id="boundary-telemetry",
            bucket_start=1000,
            bucket_end=2000,
            ticks=1,
        )
    assert telemetry_observation.value.reason == "lease_expired"
    assert telemetry_observation.value.expiration_recorded is True
    clock.current = datetime.fromtimestamp((rolled_back_ms + 100) / 1000.0, tz=UTC)
    with pytest.raises(ResearchDawnLeaseError) as after_rollback:
        service.heartbeat(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=lease_b.fencing_epoch,
        )
    assert after_rollback.value.reason == "lease_expired"
    persisted_b = service.get_lease(
        team_id=TEAM, runtime_id=RUNTIME, lease_id=lease_b.lease_id
    )
    assert persisted_b.active is False
    assert persisted_b.ended_at_ms == lease_b.expires_at_ms
    service.close()


def test_missing_ranges_api_is_bounded_and_read_replay_uses_page_rows_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _, _ = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service)
    for sequence in (2, 5, 6, 9, 12):
        service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=sequence,
            idempotency_key=f"gap-{sequence}",
            event_type="semantic.gap",
            payload={"sequence": sequence},
        )
    first_page = service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        from_sequence=1,
        through_sequence=15,
        limit=2,
    )
    assert [
        (item.start_sequence, item.end_sequence) for item in first_page
    ] == [(1, 1), (3, 4)]
    second_page = service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        from_sequence=first_page[-1].end_sequence + 1,
        through_sequence=15,
        limit=2,
    )
    assert [
        (item.start_sequence, item.end_sequence) for item in second_page
    ] == [(7, 8), (10, 11)]
    third_page = service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        from_sequence=second_page[-1].end_sequence + 1,
        through_sequence=15,
        limit=2,
    )
    assert [
        (item.start_sequence, item.end_sequence) for item in third_page
    ] == [(13, 15)]

    def fail_full_scan(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("read_replay 不应调用全量缺口扫描")

    monkeypatch.setattr(
        service, "list_missing_observation_ranges", fail_full_scan
    )
    replay = service.read_replay(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        after_sequence=1,
        through_sequence=15,
        limit=2,
    )
    assert [item.local_sequence for item in replay.observations] == [2, 5]
    assert [
        (item.start_sequence, item.end_sequence) for item in replay.missing_ranges
    ] == [(3, 4)]
    assert replay.has_more is True
    assert replay.next_after_sequence == 5
    service.close()


def _seed_v1_database(
    database_path: Path,
    checkpoint_root: Path,
    records: list[tuple[str, str, str, str, bytes]],
    *,
    schema_version: int = 1,
    checkpoint_state: dict[str, tuple[str, int, int]] | None = None,
) -> dict[tuple[str, str, str], str]:
    if schema_version not in {1, 2}:
        raise AssertionError("legacy fixture 仅支持 schema v1/v2")
    connection = sqlite3.connect(str(database_path))
    try:
        for statement in runtime_module._SCHEMA_V1_STATEMENTS:
            connection.execute(statement)
        if schema_version == 2:
            for statement in runtime_module._SCHEMA_V2_ADDITIONS:
                connection.execute(statement)
        connection.execute(f"PRAGMA user_version={schema_version}")
        compatibility_json = json.dumps(
            COMPAT.as_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        compatibility_digest = hashlib.sha256(
            compatibility_json.encode("utf-8")
        ).hexdigest()
        created_at = "2026-07-01T12:00:00.000Z"
        created_at_ms = 1_782_907_200_000
        inserted_runtimes: set[tuple[str, str]] = set()
        manifest_digests: dict[tuple[str, str, str], str] = {}
        for team_id, runtime_id, checkpoint_id, relative_path, content in records:
            path = checkpoint_root / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            loaded_version, runtime_generation, parameter_epoch = (
                checkpoint_state.get(checkpoint_id, ("v1", 1, 1))
                if checkpoint_state is not None
                else ("v1", 1, 1)
            )
            sha256 = hashlib.sha256(content).hexdigest()
            manifest_digest = runtime_module._manifest_digest(
                DawnCheckpointManifest(
                    checkpoint_id=checkpoint_id,
                    relative_path=relative_path,
                    sha256=sha256,
                    size_bytes=len(content),
                    runtime_generation=runtime_generation,
                    parameter_epoch=parameter_epoch,
                    session_revision=4,
                    loaded_version=loaded_version,
                    compatibility_manifest=COMPAT,
                )
            )
            manifest_digests[(team_id, runtime_id, checkpoint_id)] = manifest_digest
            runtime_key = (team_id, runtime_id)
            if runtime_key not in inserted_runtimes:
                connection.execute(
                    "INSERT INTO research_dawn_runtimes ("
                    "team_id, runtime_id, model_id, desired_active_version, "
                    "loaded_version, loaded_manifest_json, "
                    "compatibility_manifest_json, compatibility_digest, "
                    "parameter_epoch, runtime_generation, status, "
                    "active_sleep_decision_id, current_checkpoint_id, revision, "
                    "fencing_epoch, created_by, created_at, updated_at"
                    ") VALUES (?, ?, ?, 'v1', 'v1', ?, ?, ?, 1, 1, 'awake', "
                    "NULL, NULL, 1, 0, 'v1-seed', ?, ?)",
                    (
                        team_id,
                        runtime_id,
                        MODEL,
                        compatibility_json,
                        compatibility_json,
                        compatibility_digest,
                        created_at,
                        created_at,
                    ),
                )
                inserted_runtimes.add(runtime_key)
            connection.execute(
                "INSERT INTO research_dawn_checkpoints ("
                "team_id, runtime_id, checkpoint_id, relative_path, sha256, "
                "size_bytes, runtime_generation, parameter_epoch, "
                "session_revision, loaded_version, compatibility_manifest_json, "
                "manifest_digest, created_at, created_at_ms, registered_by, "
                "holder_id, lease_id, fencing_epoch"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 4, ?, ?, ?, ?, ?, "
                "'v1-seed', 'holder-v1', 'lease-v1', 1)",
                (
                    team_id,
                    runtime_id,
                    checkpoint_id,
                    relative_path,
                    sha256,
                    len(content),
                    runtime_generation,
                    parameter_epoch,
                    loaded_version,
                    compatibility_json,
                    manifest_digest,
                    created_at,
                    created_at_ms,
                ),
            )
            if schema_version == 2:
                resolved = path.resolve(strict=True)
                info = path.lstat()
                connection.execute(
                    "INSERT INTO research_dawn_checkpoint_files ("
                    "path_key, file_device, file_inode, team_id, runtime_id, "
                    "checkpoint_id, relative_path, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        os.path.normcase(os.path.normpath(str(resolved))),
                        runtime_module._sqlite_int64(info.st_dev),
                        runtime_module._sqlite_int64(info.st_ino),
                        team_id,
                        runtime_id,
                        checkpoint_id,
                        relative_path,
                        created_at,
                    ),
                )
        connection.commit()
        return manifest_digests
    finally:
        connection.close()


def _insert_legacy_sleep_request(
    connection: sqlite3.Connection,
    *,
    team_id: str,
    runtime_id: str,
    decision_id: str,
    status: str,
    source_revision: int,
    checkpoint_id: str | None = None,
    new_generation: int | None = None,
    new_epoch: int | None = None,
    reason: str | None = None,
) -> str:
    created_at = "2026-07-01T12:00:00.000Z"
    request_digest = hashlib.sha256(
        f"legacy:{team_id}:{runtime_id}:{decision_id}".encode()
    ).hexdigest()
    resolved_at = created_at if status != "pending" else None
    resolved_holder = "holder-v1" if status != "pending" else None
    resolved_epoch = 1 if status != "pending" else None
    connection.execute(
        "INSERT INTO research_dawn_sleep_requests ("
        "team_id, runtime_id, decision_id, base_parameter_epoch, "
        "source_revision, evidence_json, request_digest, status, "
        "requested_by, request_holder_id, request_lease_id, "
        "request_fencing_epoch, created_at, resolved_at, resolved_holder_id, "
        "resolved_fencing_epoch, resolution_checkpoint_id, "
        "new_runtime_generation, new_parameter_epoch, reason"
        ") VALUES (?, ?, ?, 1, ?, ?, ?, ?, 'holder-v1', 'holder-v1', "
        "'lease-v1', 1, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            team_id,
            runtime_id,
            decision_id,
            source_revision,
            json.dumps({"legacy": decision_id}, sort_keys=True),
            request_digest,
            status,
            created_at,
            resolved_at,
            resolved_holder,
            resolved_epoch,
            checkpoint_id,
            new_generation,
            new_epoch,
            reason,
        ),
    )
    return request_digest


def test_schema_v1_migration_quarantines_active_runtime_until_authenticated_restore(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "v1.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    digests = _seed_v1_database(
        database_path,
        checkpoint_root,
        [(TEAM, RUNTIME, "v1-checkpoint", "v1/model.bin", b"v1-checkpoint")],
    )
    request_digest = hashlib.sha256(b"v1-sleep-request").hexdigest()
    created_at = "2026-07-01T12:00:00.000Z"
    connection = sqlite3.connect(str(database_path))
    try:
        connection.execute(
            "INSERT INTO research_dawn_sleep_requests ("
            "team_id, runtime_id, decision_id, base_parameter_epoch, "
            "source_revision, evidence_json, request_digest, status, "
            "requested_by, request_holder_id, request_lease_id, "
            "request_fencing_epoch, created_at"
            ") VALUES (?, ?, 'sleep-v1', 1, 3, ?, ?, 'pending', "
            "'holder-v1', 'holder-v1', 'lease-v1', 1, ?)",
            (
                TEAM,
                RUNTIME,
                json.dumps({"reason": "v1-pending"}),
                request_digest,
                created_at,
            ),
        )
        connection.execute(
            "INSERT INTO research_dawn_recovery_references ("
            "team_id, runtime_id, decision_id, checkpoint_id, created_at"
            ") VALUES (?, ?, 'sleep-v1', 'v1-checkpoint', ?)",
            (TEAM, RUNTIME, created_at),
        )
        connection.execute(
            "UPDATE research_dawn_runtimes SET status='consolidating', "
            "active_sleep_decision_id='sleep-v1', "
            "current_checkpoint_id='v1-checkpoint' "
            "WHERE team_id=? AND runtime_id=?",
            (TEAM, RUNTIME),
        )
        connection.commit()
    finally:
        connection.close()

    service = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock()
    )
    try:
        runtime = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert runtime.desired_active_version == "v1"
        assert runtime.loaded_version == "v1"
        assert runtime.status == "consolidating"
        assert runtime.active_sleep_decision_id == "sleep-v1"
        assert runtime.safety_state == "isolating"
        assert runtime.safety_reason == "v1_interrupted_pending_sleep"
        isolation = service.get_runtime_isolation(team_id=TEAM, runtime_id=RUNTIME)
        assert isolation is not None
        assert isolation.state == "awaiting_confirmation"
        assert isolation.reason == "v1_interrupted_pending_sleep"
        assert isolation.legacy_status == "consolidating"
        assert isolation.legacy_loaded_version == "v1"
        assert isolation.legacy_runtime_generation == 1
        assert isolation.legacy_parameter_epoch == 1
        assert isolation.legacy_active_sleep_decision_id == "sleep-v1"
        checkpoint = service.get_checkpoint(
            team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="v1-checkpoint"
        )
        assert checkpoint.sha256 == hashlib.sha256(b"v1-checkpoint").hexdigest()
        assert checkpoint.recovery_pending is True
        assert checkpoint.registration_token != ""
        assert checkpoint.registration_generation >= 1
        sleep_request = service.get_sleep_request(
            team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-v1"
        )
        assert sleep_request.status == "pending"
        assert sleep_request.source_revision == 3

        lease = service.acquire_lease(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=60_000
        )
        assert lease.fencing_epoch == 1
        for blocked_call in (
            lambda: service.record_telemetry(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                batch_id="blocked-v1-telemetry",
                bucket_start=1000,
                bucket_end=2000,
                ticks=1,
            ),
            lambda: service.append_observation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                local_sequence=1,
                idempotency_key="blocked-v1-observation",
                event_type="semantic.tick",
                payload={"mode": "isolated"},
            ),
        ):
            with pytest.raises(ResearchDawnSleepError):
                blocked_call()

        activation = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            mode="restore_legacy",
        )
        assert activation.state == "loading"
        assert activation.mode == "restore_legacy"
        assert activation.target_loaded_version == "v1"
        assert activation.target_runtime_generation == 1
        assert activation.target_parameter_epoch == 1
        assert activation.target_loaded_artifact_digest is None
        with pytest.raises(ResearchDawnSleepError):
            service.record_telemetry(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                batch_id="still-isolated",
                bucket_start=1000,
                bucket_end=2000,
                ticks=1,
            )
        restore_receipt = DawnRuntimeActivationReceipt(
            receipt_id="v1-restore-receipt",
            attempt_id=activation.attempt_id,
            loaded_version="v1",
            runtime_generation=1,
            parameter_epoch=1,
            artifact_digest=None,
        )
        confirmed = service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            attempt_id=activation.attempt_id,
            receipt=restore_receipt,
        )
        assert confirmed.state == "confirmed"
        recovered = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert recovered.status == "awake"
        assert recovered.safety_state == "ready"
        assert recovered.safety_reason is None
        assert recovered.active_sleep_decision_id is None
        assert recovered.loaded_version == "v1"
        assert recovered.runtime_generation == 1
        assert recovered.parameter_epoch == 1
        cleared_isolation = service.get_runtime_isolation(
            team_id=TEAM, runtime_id=RUNTIME
        )
        assert cleared_isolation is not None
        assert cleared_isolation.state == "cleared"
        assert cleared_isolation.cleared_at is not None
        resolved_sleep = service.get_sleep_request(
            team_id=TEAM, runtime_id=RUNTIME, decision_id="sleep-v1"
        )
        assert resolved_sleep.status == "rejected"
        assert resolved_sleep.reason == "v1_migration_activation_confirmed"
        assert service.get_checkpoint(
            team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="v1-checkpoint"
        ).recovery_pending is False
        history_events = [
            event.event_type
            for event in service.list_runtime_history(
                team_id=TEAM, runtime_id=RUNTIME, limit=200
            )
        ]
        assert "schema_migration_quarantined" in history_events
        assert "runtime_activation_confirmed" in history_events
        accepted = service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="after-v1-recovery",
            event_type="semantic.awake",
            payload={"mode": "awake"},
        )
        assert accepted.local_sequence == 1
    finally:
        service.close()

    connection = sqlite3.connect(str(database_path))
    try:
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 5
        ownership = connection.execute(
            "SELECT team_id, runtime_id, checkpoint_id "
            "FROM research_dawn_checkpoint_files"
        ).fetchall()
        assert ownership == [(TEAM, RUNTIME, "v1-checkpoint")]
        bindings = connection.execute(
            "SELECT decision_id, request_digest, source_revision, manifest_digest "
            "FROM research_dawn_checkpoint_sleep_bindings"
        ).fetchall()
        assert bindings == [
            ("sleep-v1", request_digest, 3, digests[(TEAM, RUNTIME, "v1-checkpoint")])
        ]
        loaded_artifact_digest = connection.execute(
            "SELECT loaded_artifact_digest FROM research_dawn_runtimes "
            "WHERE team_id=? AND runtime_id=?",
            (TEAM, RUNTIME),
        ).fetchone()[0]
        assert loaded_artifact_digest is None
    finally:
        connection.close()

    reopened = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock()
    )
    try:
        reopened_runtime = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert reopened_runtime.status == "awake"
        assert reopened_runtime.safety_state == "ready"
        assert reopened.get_checkpoint(
            team_id=TEAM, runtime_id=RUNTIME, checkpoint_id="v1-checkpoint"
        ).checkpoint_id == "v1-checkpoint"
    finally:
        reopened.close()


def test_schema_v1_direct_adoption_and_other_active_rows_are_quarantined(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "v1-direct-adoption.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    compatibility_json = json.dumps(
        COMPAT.as_dict(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    _seed_v1_database(
        database_path,
        checkpoint_root,
        [
            (TEAM, "runtime-awake", "cp-awake", "v1/awake.bin", b"awake-v1"),
            (
                TEAM,
                "runtime-pending",
                "cp-pending",
                "v1/pending.bin",
                b"pending-v2",
            ),
            (
                TEAM,
                "runtime-pending",
                "cp-pending-old",
                "v1/pending-old.bin",
                b"pending-old-v1",
            ),
            (
                TEAM,
                "runtime-adopted",
                "cp-adopted",
                "v1/adopted.bin",
                b"adopted-v2",
            ),
            (
                TEAM,
                "runtime-history",
                "cp-history",
                "v1/history.bin",
                b"history-v1",
            ),
        ],
        checkpoint_state={
            "cp-pending": ("v2", 2, 2),
            "cp-adopted": ("v2", 2, 2),
        },
    )
    created_at = "2026-07-01T12:00:00.000Z"
    connection = sqlite3.connect(str(database_path))
    try:
        connection.execute(
            "UPDATE research_dawn_runtimes SET loaded_version='v2', "
            "loaded_manifest_json=?, runtime_generation=2, parameter_epoch=2, "
            "current_checkpoint_id='cp-adopted', status='awake', revision=2 "
            "WHERE team_id=? AND runtime_id='runtime-adopted'",
            (compatibility_json, TEAM),
        )
        _insert_legacy_sleep_request(
            connection,
            team_id=TEAM,
            runtime_id="runtime-adopted",
            decision_id="sleep-direct-adopted",
            status="adopted",
            source_revision=3,
            checkpoint_id="cp-adopted",
            new_generation=2,
            new_epoch=2,
        )
        connection.execute(
            "UPDATE research_dawn_runtimes SET status='consolidating', "
            "active_sleep_decision_id='sleep-pending-v1', "
            "current_checkpoint_id='cp-pending-old', revision=2 "
            "WHERE team_id=? AND runtime_id='runtime-pending'",
            (TEAM,),
        )
        pending_digest = _insert_legacy_sleep_request(
            connection,
            team_id=TEAM,
            runtime_id="runtime-pending",
            decision_id="sleep-pending-v1",
            status="pending",
            source_revision=3,
        )
        connection.execute(
            "INSERT INTO research_dawn_recovery_references ("
            "team_id, runtime_id, decision_id, checkpoint_id, created_at"
            ") VALUES (?, 'runtime-pending', 'sleep-pending-v1', "
            "'cp-pending', ?)",
            (TEAM, created_at),
        )
        _insert_legacy_sleep_request(
            connection,
            team_id=TEAM,
            runtime_id="runtime-history",
            decision_id="sleep-history-rejected",
            status="rejected",
            source_revision=2,
            reason="historical-reject",
        )
        connection.execute(
            "INSERT INTO research_dawn_runtime_history ("
            "team_id, runtime_id, revision, event_type, status, actor_id, "
            "details_json, occurred_at"
            ") VALUES (?, 'runtime-adopted', 2, 'legacy_sleep_adopted', "
            "'awake', 'holder-v1', '{}', ?)",
            (TEAM, created_at),
        )
        connection.execute(
            "INSERT INTO research_dawn_runtime_audit ("
            "team_id, runtime_id, command, actor_id, details_json, occurred_at"
            ") VALUES (?, 'runtime-adopted', 'resolve_sleep_adopted', "
            "'holder-v1', '{}', ?)",
            (TEAM, created_at),
        )
        connection.commit()
    finally:
        connection.close()

    service = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock()
    )
    try:
        expected = {
            "runtime-awake": ("v1", 1, 1, None, "v1_unauthenticated_loaded_runtime"),
            (
                "runtime-pending"
            ): ("v1", 1, 1, "sleep-pending-v1", "v1_interrupted_pending_sleep"),
            (
                "runtime-adopted"
            ): ("v2", 2, 2, None, "v1_unauthenticated_sleep_adoption"),
            (
                "runtime-history"
            ): ("v1", 1, 1, None, "v1_unauthenticated_loaded_runtime"),
        }
        for runtime_id, values in expected.items():
            loaded, generation, epoch, active_decision, reason = values
            runtime = service.get_runtime(team_id=TEAM, runtime_id=runtime_id)
            assert runtime.status == "consolidating"
            assert runtime.safety_state == "isolating"
            assert runtime.safety_reason == reason
            assert runtime.loaded_version == loaded
            assert runtime.runtime_generation == generation
            assert runtime.parameter_epoch == epoch
            assert runtime.active_sleep_decision_id == active_decision
            isolation = service.get_runtime_isolation(
                team_id=TEAM, runtime_id=runtime_id
            )
            assert isolation is not None
            assert isolation.state == "awaiting_confirmation"

        assert (
            service.get_sleep_request(
                team_id=TEAM,
                runtime_id="runtime-adopted",
                decision_id="sleep-direct-adopted",
            ).status
            == "adopted"
        )
        assert (
            service.get_sleep_request(
                team_id=TEAM,
                runtime_id="runtime-pending",
                decision_id="sleep-pending-v1",
            ).status
            == "pending"
        )
        assert (
            service.get_sleep_request(
                team_id=TEAM,
                runtime_id="runtime-history",
                decision_id="sleep-history-rejected",
            ).status
            == "rejected"
        )

        adopted_lease = service.acquire_lease(
            team_id=TEAM, runtime_id="runtime-adopted", holder_id=HOLDER_A, ttl_ms=60_000
        )
        with pytest.raises(ResearchDawnSleepError) as blocked:
            service.record_telemetry(
                team_id=TEAM,
                runtime_id="runtime-adopted",
                holder_id=HOLDER_A,
                fencing_epoch=adopted_lease.fencing_epoch,
                batch_id="blocked-v1-adopted",
                bucket_start=1000,
                bucket_end=2000,
                ticks=1,
            )
        assert blocked.value.reason in {"consolidating", "runtime_isolated"}
        adopted_activation = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id="runtime-adopted",
            holder_id=HOLDER_A,
            fencing_epoch=adopted_lease.fencing_epoch,
            mode="restore_legacy",
        )
        assert adopted_activation.target_loaded_version == "v2"
        assert adopted_activation.target_runtime_generation == 2
        assert adopted_activation.target_parameter_epoch == 2
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id="runtime-adopted",
            holder_id=HOLDER_A,
            fencing_epoch=adopted_lease.fencing_epoch,
            attempt_id=adopted_activation.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id="restore-v1-adopted",
                attempt_id=adopted_activation.attempt_id,
                loaded_version="v2",
                runtime_generation=2,
                parameter_epoch=2,
                artifact_digest=None,
            ),
        )
        restored = service.get_runtime(
            team_id=TEAM, runtime_id="runtime-adopted"
        )
        assert restored.status == "awake"
        assert restored.loaded_version == "v2"
        assert restored.current_checkpoint_id == "cp-adopted"
        assert (
            service.get_sleep_request(
                team_id=TEAM,
                runtime_id="runtime-adopted",
                decision_id="sleep-direct-adopted",
            ).status
            == "adopted"
        )
        event_types = {
            event.event_type
            for event in service.list_runtime_history(
                team_id=TEAM, runtime_id="runtime-adopted", limit=200
            )
        }
        assert "legacy_sleep_adopted" in event_types
        assert "schema_migration_quarantined" in event_types

        pending_lease = service.acquire_lease(
            team_id=TEAM, runtime_id="runtime-pending", holder_id=HOLDER_B, ttl_ms=60_000
        )
        pending_activation = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id="runtime-pending",
            holder_id=HOLDER_B,
            fencing_epoch=pending_lease.fencing_epoch,
            mode="restore_legacy",
        )
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id="runtime-pending",
            holder_id=HOLDER_B,
            fencing_epoch=pending_lease.fencing_epoch,
            attempt_id=pending_activation.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id="restore-v1-pending",
                attempt_id=pending_activation.attempt_id,
                loaded_version="v1",
                runtime_generation=1,
                parameter_epoch=1,
                artifact_digest=None,
            ),
        )
        resolved_pending = service.get_sleep_request(
            team_id=TEAM,
            runtime_id="runtime-pending",
            decision_id="sleep-pending-v1",
        )
        assert resolved_pending.status == "rejected"
        assert resolved_pending.reason == "v1_migration_activation_confirmed"
        assert service.get_checkpoint(
            team_id=TEAM, runtime_id="runtime-pending", checkpoint_id="cp-pending"
        ).recovery_pending is False
        assert service.get_checkpoint(
            team_id=TEAM, runtime_id="runtime-adopted", checkpoint_id="cp-adopted"
        ).checkpoint_id == "cp-adopted"
        connection = sqlite3.connect(str(database_path))
        try:
            assert connection.execute(
                "SELECT COUNT(*) FROM research_dawn_recovery_references "
                "WHERE team_id=? AND runtime_id='runtime-pending'",
                (TEAM,),
            ).fetchone()[0] == 0
            assert connection.execute(
                "SELECT request_digest FROM research_dawn_checkpoint_sleep_bindings "
                "WHERE team_id=? AND runtime_id='runtime-pending'",
                (TEAM,),
            ).fetchone()[0] == pending_digest
        finally:
            connection.close()
    finally:
        service.close()

    reopened = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock()
    )
    try:
        assert reopened.get_runtime(
            team_id=TEAM, runtime_id="runtime-adopted"
        ).status == "awake"
        assert reopened.get_sleep_request(
            team_id=TEAM,
            runtime_id="runtime-history",
            decision_id="sleep-history-rejected",
        ).status == "rejected"
    finally:
        reopened.close()


def test_schema_v2_migration_quarantines_all_legacy_runtimes_conservatively(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "v2-migration.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    compatibility_json = json.dumps(
        COMPAT.as_dict(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    _seed_v1_database(
        database_path,
        checkpoint_root,
        [
            (TEAM, "v2-awake", "cp-v2-awake", "v2/awake.bin", b"v2-awake"),
            (
                TEAM,
                "v2-loading",
                "cp-v2-loading",
                "v2/loading.bin",
                b"v2-loading",
            ),
            (
                TEAM,
                "v2-loading",
                "cp-v2-loading-old",
                "v2/loading-old.bin",
                b"v2-loading-old",
            ),
            (
                TEAM,
                "v2-confirmed",
                "cp-v2-confirmed",
                "v2/confirmed.bin",
                b"v2-confirmed",
            ),
            (
                TEAM,
                "v2-rejected",
                "cp-v2-rejected",
                "v2/rejected.bin",
                b"v2-rejected",
            ),
        ],
        schema_version=2,
        checkpoint_state={
            "cp-v2-loading": ("v2", 2, 2),
            "cp-v2-confirmed": ("v2", 2, 2),
        },
    )
    created_at = "2026-07-01T12:00:00.000Z"
    connection = sqlite3.connect(str(database_path))
    try:
        connection.execute(
            "UPDATE research_dawn_runtimes SET loaded_version='v2', "
            "loaded_manifest_json=?, runtime_generation=2, parameter_epoch=2, "
            "current_checkpoint_id='cp-v2-confirmed', status='awake', revision=2 "
            "WHERE team_id=? AND runtime_id='v2-confirmed'",
            (compatibility_json, TEAM),
        )
        connection.execute(
            "UPDATE research_dawn_runtimes SET status='consolidating', "
            "active_sleep_decision_id='sleep-v2-loading', "
            "current_checkpoint_id='cp-v2-loading-old', revision=2 "
            "WHERE team_id=? AND runtime_id='v2-loading'",
            (TEAM,),
        )
        loading_digest = _insert_legacy_sleep_request(
            connection,
            team_id=TEAM,
            runtime_id="v2-loading",
            decision_id="sleep-v2-loading",
            status="pending",
            source_revision=3,
        )
        confirmed_digest = _insert_legacy_sleep_request(
            connection,
            team_id=TEAM,
            runtime_id="v2-confirmed",
            decision_id="sleep-v2-confirmed",
            status="adopted",
            source_revision=3,
            checkpoint_id="cp-v2-confirmed",
            new_generation=2,
            new_epoch=2,
        )
        _insert_legacy_sleep_request(
            connection,
            team_id=TEAM,
            runtime_id="v2-rejected",
            decision_id="sleep-v2-rejected",
            status="rejected",
            source_revision=2,
            reason="v2-historical-reject",
        )
        loading_checkpoint = connection.execute(
            "SELECT sha256, manifest_digest FROM research_dawn_checkpoints "
            "WHERE team_id=? AND runtime_id='v2-loading' AND checkpoint_id=?",
            (TEAM, "cp-v2-loading"),
        ).fetchone()
        confirmed_checkpoint = connection.execute(
            "SELECT sha256, manifest_digest FROM research_dawn_checkpoints "
            "WHERE team_id=? AND runtime_id='v2-confirmed' AND checkpoint_id=?",
            (TEAM, "cp-v2-confirmed"),
        ).fetchone()
        assert loading_checkpoint is not None and confirmed_checkpoint is not None
        connection.execute(
            "INSERT INTO research_dawn_sleep_adoptions ("
            "team_id, runtime_id, decision_id, checkpoint_id, "
            "target_runtime_generation, target_parameter_epoch, "
            "target_loaded_version, target_checkpoint_sha256, "
            "checkpoint_manifest_digest, sleep_request_digest, state, "
            "started_at, started_by, started_holder_id, started_lease_id, "
            "started_fencing_epoch, updated_at"
            ") VALUES (?, 'v2-loading', 'sleep-v2-loading', 'cp-v2-loading', "
            "2, 2, 'v2', ?, ?, ?, 'loading', ?, 'holder-v1', 'holder-v1', "
            "'lease-v1', 1, ?)",
            (
                TEAM,
                loading_checkpoint[0],
                loading_checkpoint[1],
                loading_digest,
                created_at,
                created_at,
            ),
        )
        connection.execute(
            "INSERT INTO research_dawn_sleep_adoptions ("
            "team_id, runtime_id, decision_id, checkpoint_id, "
            "target_runtime_generation, target_parameter_epoch, "
            "target_loaded_version, target_checkpoint_sha256, "
            "checkpoint_manifest_digest, sleep_request_digest, state, "
            "started_at, started_by, started_holder_id, started_lease_id, "
            "started_fencing_epoch, updated_at, receipt_id, confirmed_at, "
            "confirmed_holder_id, confirmed_lease_id, confirmed_fencing_epoch"
            ") VALUES (?, 'v2-confirmed', 'sleep-v2-confirmed', "
            "'cp-v2-confirmed', 2, 2, 'v2', ?, ?, ?, 'confirmed', ?, "
            "'holder-v1', 'holder-v1', 'lease-v1', 1, ?, 'legacy-v2-receipt', "
            "?, 'holder-v1', 'lease-v1', 1)",
            (
                TEAM,
                confirmed_checkpoint[0],
                confirmed_checkpoint[1],
                confirmed_digest,
                created_at,
                created_at,
                created_at,
            ),
        )
        connection.execute(
            "INSERT INTO research_dawn_recovery_references ("
            "team_id, runtime_id, decision_id, checkpoint_id, created_at"
            ") VALUES (?, 'v2-loading', 'sleep-v2-loading', "
            "'cp-v2-loading', ?)",
            (TEAM, created_at),
        )
        connection.execute(
            "INSERT INTO research_dawn_checkpoint_sleep_bindings ("
            "team_id, runtime_id, checkpoint_id, decision_id, request_digest, "
            "source_revision, manifest_digest, created_at"
            ") VALUES (?, 'v2-loading', 'cp-v2-loading', "
            "'sleep-v2-loading', ?, 3, ?, ?)",
            (TEAM, loading_digest, loading_checkpoint[1], created_at),
        )
        connection.execute(
            "INSERT INTO research_dawn_runtime_history ("
            "team_id, runtime_id, revision, event_type, status, actor_id, "
            "details_json, occurred_at"
            ") VALUES (?, 'v2-confirmed', 2, 'v2_confirmed_before_upgrade', "
            "'awake', 'holder-v1', '{}', ?)",
            (TEAM, created_at),
        )
        connection.execute(
            "INSERT INTO research_dawn_runtime_audit ("
            "team_id, runtime_id, command, actor_id, details_json, occurred_at"
            ") VALUES (?, 'v2-confirmed', 'confirm_sleep_adoption_v2', "
            "'holder-v1', '{}', ?)",
            (TEAM, created_at),
        )
        connection.commit()
    finally:
        connection.close()

    service = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock()
    )
    try:
        for runtime_id, loaded in (
            ("v2-awake", "v1"),
            ("v2-loading", "v1"),
            ("v2-confirmed", "v2"),
            ("v2-rejected", "v1"),
        ):
            runtime = service.get_runtime(team_id=TEAM, runtime_id=runtime_id)
            assert runtime.status == "consolidating"
            assert runtime.safety_state == "isolating"
            assert runtime.safety_reason.startswith("v2_")
            assert runtime.loaded_version == loaded
        assert service.get_sleep_request(
            team_id=TEAM, runtime_id="v2-loading", decision_id="sleep-v2-loading"
        ).status == "pending"
        assert service.get_sleep_request(
            team_id=TEAM, runtime_id="v2-confirmed", decision_id="sleep-v2-confirmed"
        ).status == "adopted"
        assert service.get_sleep_request(
            team_id=TEAM, runtime_id="v2-rejected", decision_id="sleep-v2-rejected"
        ).status == "rejected"

        loading_lease = service.acquire_lease(
            team_id=TEAM, runtime_id="v2-loading", holder_id=HOLDER_A, ttl_ms=60_000
        )
        loading_activation = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id="v2-loading",
            holder_id=HOLDER_A,
            fencing_epoch=loading_lease.fencing_epoch,
            mode="restore_legacy",
        )
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id="v2-loading",
            holder_id=HOLDER_A,
            fencing_epoch=loading_lease.fencing_epoch,
            attempt_id=loading_activation.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id="v2-loading-restored",
                attempt_id=loading_activation.attempt_id,
                loaded_version="v1",
                runtime_generation=1,
                parameter_epoch=1,
                artifact_digest=None,
            ),
        )
        resolved_loading = service.get_sleep_request(
            team_id=TEAM, runtime_id="v2-loading", decision_id="sleep-v2-loading"
        )
        assert resolved_loading.status == "rejected"
        assert resolved_loading.reason == "v2_migration_activation_confirmed"
        assert resolved_loading.adoption_state == "cancelled"
        assert service.get_checkpoint(
            team_id=TEAM, runtime_id="v2-loading", checkpoint_id="cp-v2-loading"
        ).recovery_pending is False

        confirmed_lease = service.acquire_lease(
            team_id=TEAM, runtime_id="v2-confirmed", holder_id=HOLDER_B, ttl_ms=60_000
        )
        with pytest.raises(ResearchDawnSleepError) as isolated_write:
            service.record_telemetry(
                team_id=TEAM,
                runtime_id="v2-confirmed",
                holder_id=HOLDER_B,
                fencing_epoch=confirmed_lease.fencing_epoch,
                batch_id="blocked-v2-confirmed",
                bucket_start=1000,
                bucket_end=2000,
                ticks=1,
            )
        assert isolated_write.value.reason in {"consolidating", "runtime_isolated"}
        confirmed_activation = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id="v2-confirmed",
            holder_id=HOLDER_B,
            fencing_epoch=confirmed_lease.fencing_epoch,
            mode="restore_legacy",
        )
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id="v2-confirmed",
            holder_id=HOLDER_B,
            fencing_epoch=confirmed_lease.fencing_epoch,
            attempt_id=confirmed_activation.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id="v2-confirmed-restored",
                attempt_id=confirmed_activation.attempt_id,
                loaded_version="v2",
                runtime_generation=2,
                parameter_epoch=2,
                artifact_digest=None,
            ),
        )
        restored_confirmed = service.get_runtime(
            team_id=TEAM, runtime_id="v2-confirmed"
        )
        assert restored_confirmed.status == "awake"
        assert restored_confirmed.loaded_version == "v2"
        assert service.get_sleep_request(
            team_id=TEAM, runtime_id="v2-confirmed", decision_id="sleep-v2-confirmed"
        ).status == "adopted"
        event_types = {
            event.event_type
            for event in service.list_runtime_history(
                team_id=TEAM, runtime_id="v2-confirmed", limit=200
            )
        }
        assert "v2_confirmed_before_upgrade" in event_types
        assert "schema_migration_quarantined" in event_types

        awake_lease = service.acquire_lease(
            team_id=TEAM, runtime_id="v2-awake", holder_id=HOLDER_B, ttl_ms=60_000
        )
        reload_activation = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id="v2-awake",
            holder_id=HOLDER_B,
            fencing_epoch=awake_lease.fencing_epoch,
            mode="reload",
            loaded_version="v3",
            runtime_generation=3,
            parameter_epoch=3,
            compatibility_manifest=COMPAT,
            artifact_digest=hashlib.sha256(b"reload-v3-artifact").hexdigest(),
        )
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id="v2-awake",
            holder_id=HOLDER_B,
            fencing_epoch=awake_lease.fencing_epoch,
            attempt_id=reload_activation.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id="v2-awake-reloaded",
                attempt_id=reload_activation.attempt_id,
                loaded_version="v3",
                runtime_generation=3,
                parameter_epoch=3,
                artifact_digest=hashlib.sha256(b"reload-v3-artifact").hexdigest(),
            ),
        )
        assert service.get_runtime(
            team_id=TEAM, runtime_id="v2-awake"
        ).loaded_version == "v3"
        connection = sqlite3.connect(str(database_path))
        try:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
            assert connection.execute(
                "SELECT COUNT(*) FROM research_dawn_runtime_quarantines "
                "WHERE team_id=? AND state='cleared'",
                (TEAM,),
            ).fetchone()[0] == 3
            assert connection.execute(
                "SELECT state FROM research_dawn_sleep_adoptions "
                "WHERE team_id=? AND runtime_id='v2-loading'",
                (TEAM,),
            ).fetchone()[0] == "cancelled"
            assert connection.execute(
                "SELECT COUNT(*) FROM research_dawn_recovery_references "
                "WHERE team_id=? AND runtime_id='v2-loading'",
                (TEAM,),
            ).fetchone()[0] == 0
        finally:
            connection.close()
    finally:
        service.close()

    reopened = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock()
    )
    try:
        assert reopened.get_runtime(
            team_id=TEAM, runtime_id="v2-confirmed"
        ).status == "awake"
        assert reopened.get_runtime(
            team_id=TEAM, runtime_id="v2-rejected"
        ).status == "consolidating"
    finally:
        reopened.close()


def test_schema_v1_migration_conflict_rolls_back_cleanly(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "v1-conflict.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    _seed_v1_database(
        database_path,
        checkpoint_root,
        [
            (TEAM, RUNTIME, "v1-a", "shared/model.bin", b"shared-v1"),
            (OTHER_TEAM, RUNTIME, "v1-b", "shared/model.bin", b"shared-v1"),
        ],
    )
    with pytest.raises(ResearchDawnSchemaError):
        ResearchDawnRuntimeService(
            database_path, checkpoint_root, clock=FakeClock()
        )

    connection = sqlite3.connect(str(database_path))
    try:
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 1
        table_names = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type='table'"
            ).fetchall()
        }
        assert "research_dawn_checkpoint_files" not in table_names
        assert "research_dawn_sleep_adoptions" not in table_names
        runtime_columns = {
            str(row[1])
            for row in connection.execute(
                "PRAGMA table_info(research_dawn_runtimes)"
            ).fetchall()
        }
        assert "loaded_artifact_digest" not in runtime_columns
        checkpoint_count = connection.execute(
            "SELECT COUNT(*) FROM research_dawn_checkpoints"
        ).fetchone()[0]
        assert int(checkpoint_count) == 2
    finally:
        connection.close()


def test_restore_legacy_revalidates_bound_file_and_reload_clears_old_pointer(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "v1-restore.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    _seed_v1_database(
        database_path,
        checkpoint_root,
        [
            (TEAM, RUNTIME, "legacy-cp", "legacy/model.bin", b"legacy-payload"),
            (
                TEAM,
                "runtime-reload",
                "old-reload-cp",
                "legacy/reload-old.bin",
                b"reload-old-payload",
            ),
        ],
    )
    connection = sqlite3.connect(str(database_path))
    try:
        connection.execute(
            "UPDATE research_dawn_runtimes SET current_checkpoint_id='legacy-cp' "
            "WHERE team_id=? AND runtime_id=?",
            (TEAM, RUNTIME),
        )
        connection.execute(
            "UPDATE research_dawn_runtimes SET current_checkpoint_id='old-reload-cp' "
            "WHERE team_id=? AND runtime_id='runtime-reload'",
            (TEAM,),
        )
        connection.commit()
    finally:
        connection.close()

    service = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock()
    )
    try:
        lease = service.acquire_lease(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=60_000
        )
        original_bytes = b"legacy-payload"
        checkpoint_path = checkpoint_root / "legacy/model.bin"

        checkpoint_path.unlink()
        with pytest.raises(ResearchDawnCheckpointError) as missing_before_begin:
            service.begin_runtime_activation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                mode="restore_legacy",
            )
        assert missing_before_begin.value.reason == "path_missing"
        isolated = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert isolated.status == "consolidating"
        assert isolated.safety_state == "isolating"

        checkpoint_path.write_bytes(original_bytes)
        activation = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            mode="restore_legacy",
        )
        assert activation.target_loaded_artifact_digest is None

        checkpoint_path.unlink()
        receipt = DawnRuntimeActivationReceipt(
            receipt_id="legacy-restore-receipt",
            attempt_id=activation.attempt_id,
            loaded_version="v1",
            runtime_generation=1,
            parameter_epoch=1,
            artifact_digest=None,
        )
        with pytest.raises(ResearchDawnCheckpointError) as missing_at_confirm:
            service.confirm_runtime_activation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                attempt_id=activation.attempt_id,
                receipt=receipt,
            )
        assert missing_at_confirm.value.reason == "path_missing"
        still_isolated = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert still_isolated.status == "consolidating"
        assert still_isolated.safety_state == "isolating"
        quarantine = service.get_runtime_isolation(
            team_id=TEAM, runtime_id=RUNTIME
        )
        assert quarantine is not None
        assert quarantine.state == "awaiting_confirmation"

        checkpoint_path.write_bytes(b"X" * len(original_bytes))
        with pytest.raises(ResearchDawnCheckpointError) as replaced_at_confirm:
            service.confirm_runtime_activation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                attempt_id=activation.attempt_id,
                receipt=receipt,
            )
        assert replaced_at_confirm.value.reason == "hash_mismatch"
        assert (
            service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).status
            == "consolidating"
        )

        checkpoint_path.write_bytes(original_bytes)
        confirmed = service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            attempt_id=activation.attempt_id,
            receipt=receipt,
        )
        assert confirmed.state == "confirmed"
        restored = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert restored.status == "awake"
        assert restored.loaded_version == "v1"
        assert restored.current_checkpoint_id == "legacy-cp"
        assert restored.loaded_artifact_digest is None

        reload_lease = service.acquire_lease(
            team_id=TEAM,
            runtime_id="runtime-reload",
            holder_id=HOLDER_B,
            ttl_ms=60_000,
        )
        new_digest = hashlib.sha256(b"reloaded-v2").hexdigest()
        reloaded_attempt = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id="runtime-reload",
            holder_id=HOLDER_B,
            fencing_epoch=reload_lease.fencing_epoch,
            mode="reload",
            loaded_version="v2",
            runtime_generation=2,
            parameter_epoch=2,
            compatibility_manifest=COMPAT,
            artifact_digest=new_digest,
        )
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id="runtime-reload",
            holder_id=HOLDER_B,
            fencing_epoch=reload_lease.fencing_epoch,
            attempt_id=reloaded_attempt.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id="reload-v2-receipt",
                attempt_id=reloaded_attempt.attempt_id,
                loaded_version="v2",
                runtime_generation=2,
                parameter_epoch=2,
                artifact_digest=new_digest,
            ),
        )
        reloaded = service.get_runtime(
            team_id=TEAM, runtime_id="runtime-reload"
        )
        assert reloaded.status == "awake"
        assert reloaded.loaded_version == "v2"
        assert reloaded.current_checkpoint_id is None
        assert reloaded.loaded_artifact_digest == new_digest
        assert service.get_checkpoint(
            team_id=TEAM,
            runtime_id="runtime-reload",
            checkpoint_id="old-reload-cp",
        ).checkpoint_id == "old-reload-cp"
    finally:
        service.close()


def test_migration_rejects_foreign_checkpoint_binding_and_tampered_manifest_digest(
    tmp_path: Path,
) -> None:
    wrong_database = tmp_path / "wrong-owner.sqlite3"
    wrong_root = tmp_path / "wrong-checkpoints"
    _seed_v1_database(
        wrong_database,
        wrong_root,
        [
            (TEAM, RUNTIME, "own-cp", "own/model.bin", b"own"),
            (OTHER_TEAM, RUNTIME, "foreign-team-cp", "other/team.bin", b"foreign"),
            (TEAM, "other-runtime", "other-runtime-cp", "other/runtime.bin", b"other"),
            (TEAM, "victim-runtime", "victim-cp", "victim/model.bin", b"victim"),
        ],
    )
    connection = sqlite3.connect(str(wrong_database))
    try:
        connection.execute(
            "UPDATE research_dawn_runtimes SET current_checkpoint_id='foreign-team-cp' "
            "WHERE team_id=? AND runtime_id=?",
            (TEAM, RUNTIME),
        )
        connection.execute(
            "UPDATE research_dawn_runtimes SET current_checkpoint_id='other-runtime-cp' "
            "WHERE team_id=? AND runtime_id='victim-runtime'",
            (TEAM,),
        )
        connection.commit()
    finally:
        connection.close()

    service = ResearchDawnRuntimeService(
        wrong_database, wrong_root, clock=FakeClock()
    )
    try:
        for runtime_id in (RUNTIME, "victim-runtime"):
            lease = service.acquire_lease(
                team_id=TEAM,
                runtime_id=runtime_id,
                holder_id=HOLDER_A,
                ttl_ms=60_000,
            )
            with pytest.raises(ResearchDawnSleepError) as missing_binding:
                service.begin_runtime_activation(
                    team_id=TEAM,
                    runtime_id=runtime_id,
                    holder_id=HOLDER_A,
                    fencing_epoch=lease.fencing_epoch,
                    mode="restore_legacy",
                )
            assert missing_binding.value.reason == "legacy_checkpoint_binding_missing"
            runtime = service.get_runtime(team_id=TEAM, runtime_id=runtime_id)
            assert runtime.status == "consolidating"
            assert runtime.safety_state == "isolating"
    finally:
        service.close()

    tampered_database = tmp_path / "tampered-manifest.sqlite3"
    tampered_root = tmp_path / "tampered-checkpoints"
    _seed_v1_database(
        tampered_database,
        tampered_root,
        [(TEAM, RUNTIME, "tampered-cp", "tampered/model.bin", b"tampered")],
    )
    connection = sqlite3.connect(str(tampered_database))
    try:
        trigger = next(
            statement
            for statement in runtime_module._SCHEMA_V1_STATEMENTS
            if "CREATE TRIGGER research_dawn_checkpoints_immutable" in statement
        )
        connection.execute("DROP TRIGGER research_dawn_checkpoints_immutable")
        connection.execute(
            "UPDATE research_dawn_checkpoints SET manifest_digest=? "
            "WHERE team_id=? AND runtime_id=? AND checkpoint_id='tampered-cp'",
            ("f" * 64, TEAM, RUNTIME),
        )
        connection.execute(trigger)
        connection.execute(
            "UPDATE research_dawn_runtimes SET current_checkpoint_id='tampered-cp' "
            "WHERE team_id=? AND runtime_id=?",
            (TEAM, RUNTIME),
        )
        connection.commit()
    finally:
        connection.close()

    tampered_service = ResearchDawnRuntimeService(
        tampered_database, tampered_root, clock=FakeClock()
    )
    try:
        lease = tampered_service.acquire_lease(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=60_000
        )
        with pytest.raises(ResearchDawnSleepError) as tampered_digest:
            tampered_service.begin_runtime_activation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                mode="restore_legacy",
            )
        assert tampered_digest.value.reason == "legacy_checkpoint_identity_mismatch"
        runtime = tampered_service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert runtime.status == "consolidating"
        assert runtime.safety_state == "isolating"
    finally:
        tampered_service.close()


def test_sleep_recovery_restored_reauthorizes_artifact_across_restart(
    tmp_path: Path,
) -> None:
    class Gate:
        def __init__(self) -> None:
            self.allowed: set[tuple[str, str, str, str | None]] = set()
            self.calls: list[tuple[str, str, str, str | None]] = []
            self.fail = False

        def permit(self, version_id: str, digest: str | None) -> None:
            self.allowed.add((TEAM, MODEL, version_id, digest))

        def revoke(self, version_id: str, digest: str | None) -> None:
            self.allowed.discard((TEAM, MODEL, version_id, digest))

        def authorize_artifact(
            self,
            *,
            team_id: str,
            model_id: str,
            version_id: str,
            artifact_digest: str | None,
        ) -> bool:
            key = (team_id, model_id, version_id, artifact_digest)
            self.calls.append(key)
            if self.fail:
                raise RuntimeError("R3 authorizer unavailable")
            return key in self.allowed

    database_path = tmp_path / "recovery-auth.sqlite3"
    checkpoint_root = tmp_path / "recovery-auth-checkpoints"
    old_model_digest = hashlib.sha256(b"old-auth-model-artifact").hexdigest()
    sleep_model_digest = hashlib.sha256(b"sleep-auth-model-artifact").hexdigest()
    old_checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "awake/old.bin",
        b"old-awake-artifact",
        checkpoint_id="auth-old-cp",
        generation=1,
        parameter_epoch=1,
        loaded_version="v1",
        session_revision=2,
        artifact_digest=old_model_digest,
    )
    sleep_checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "sleep/new.bin",
        b"new-sleep-artifact",
        checkpoint_id="auth-sleep-cp",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
        session_revision=4,
        artifact_digest=sleep_model_digest,
    )
    gate = Gate()
    gate.permit("v1", None)
    gate.permit("v1", old_model_digest)
    gate.permit("v2", sleep_model_digest)
    clock = FakeClock()
    service = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=clock,
        artifact_authorizer=gate,
    )
    try:
        _register_runtime(service, desired="v1")
        lease = service.acquire_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            ttl_ms=600_000,
        )
        service.report_loaded_version(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            loaded_version="v1",
            parameter_epoch=1,
            runtime_generation=1,
            compatibility_manifest=COMPAT,
            artifact_digest=old_model_digest,
        )
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=old_checkpoint,
        )
        service.request_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-auth-restore",
            base_parameter_epoch=1,
            source_revision=3,
            evidence={"reason": "auth-restore"},
        )
        _register_sleep_checkpoint(
            service,
            lease_epoch=lease.fencing_epoch,
            decision_id="sleep-auth-restore",
            manifest=sleep_checkpoint,
        )
        loading = service.begin_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-auth-restore",
            checkpoint_id=sleep_checkpoint.checkpoint_id,
            new_runtime_generation=2,
            new_parameter_epoch=2,
        )
        attempt_id = loading.adoption_attempt_id
        assert attempt_id is not None
        service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-auth-restore",
            decision="rejected",
            reason="rollback requested",
        )
        receipt_base = {
            "receipt_id": "auth-restored-receipt",
            "decision_id": "sleep-auth-restore",
            "attempt_id": attempt_id,
            "outcome": "restored",
            "loaded_version": "v1",
            "runtime_generation": 1,
            "parameter_epoch": 1,
            "checkpoint_id": old_checkpoint.checkpoint_id,
            "checkpoint_sha256": old_checkpoint.sha256,
            "artifact_digest": old_model_digest,
        }

        gate.revoke("v1", old_model_digest)
        gate.calls.clear()
        with pytest.raises(ResearchDawnArtifactAuthorizationError) as revoked:
            service.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                decision_id="sleep-auth-restore",
                receipt=DawnSleepRecoveryReceipt(**receipt_base),
            )
        assert revoked.value.reason == "artifact_not_authorized"
        assert (TEAM, MODEL, "v1", old_model_digest) in gate.calls
        isolated = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert isolated.status == "consolidating"
        assert isolated.safety_state == "isolating"

        gate.permit("v1", old_model_digest)
        gate.calls.clear()
        with pytest.raises(ResearchDawnSleepError) as digest_mismatch:
            service.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                decision_id="sleep-auth-restore",
                receipt=DawnSleepRecoveryReceipt(
                    **{**receipt_base, "artifact_digest": "d" * 64}
                ),
            )
        assert digest_mismatch.value.reason == "receipt_mismatch"
        assert gate.calls == []

        gate.fail = True
        gate.calls.clear()
        with pytest.raises(ResearchDawnArtifactAuthorizationError) as failed_gate:
            service.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                decision_id="sleep-auth-restore",
                receipt=DawnSleepRecoveryReceipt(**receipt_base),
            )
        assert failed_gate.value.reason == "authorizer_error"
        assert gate.calls
        assert service.get_runtime(
            team_id=TEAM, runtime_id=RUNTIME
        ).safety_state == "isolating"
        gate.fail = False
    finally:
        service.close()

    reopened = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=clock,
        artifact_authorizer=gate,
    )
    try:
        gate.calls.clear()
        recovered = reopened.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-auth-restore",
            receipt=DawnSleepRecoveryReceipt(**receipt_base),
        )
        assert recovered.recovery_state == "restored"
        assert (TEAM, MODEL, "v1", old_model_digest) in gate.calls
        awake = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert awake.status == "awake"
        assert awake.safety_state == "ready"
        assert awake.current_checkpoint_id == old_checkpoint.checkpoint_id
    finally:
        reopened.close()


def test_migrated_reload_rotates_fencing_and_requires_strict_generation_epoch(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "v1-reload.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    _seed_v1_database(
        database_path,
        checkpoint_root,
        [(TEAM, RUNTIME, "legacy-reload-cp", "legacy/reload.bin", b"legacy-reload")],
    )
    clock = FakeClock()
    now_ms = int(clock().timestamp() * 1000)
    connection = sqlite3.connect(str(database_path))
    try:
        connection.execute(
            "UPDATE research_dawn_runtimes SET current_checkpoint_id='legacy-reload-cp', "
            "fencing_epoch=1 WHERE team_id=? AND runtime_id=?",
            (TEAM, RUNTIME),
        )
        connection.execute(
            "INSERT INTO research_dawn_leases ("
            "team_id, runtime_id, lease_id, holder_id, fencing_epoch, ttl_ms, "
            "acquired_at_ms, expires_at_ms, last_heartbeat_at_ms"
            ") VALUES (?, ?, 'legacy-lease', ?, 1, 3600000, ?, ?, ?)",
            (TEAM, RUNTIME, HOLDER_A, now_ms, now_ms + 3_600_000, now_ms),
        )
        connection.commit()
    finally:
        connection.close()

    service = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=clock
    )
    try:
        new_digest = hashlib.sha256(b"migrated-v2-artifact").hexdigest()
        with pytest.raises(ResearchDawnLeaseError) as rotate_required:
            service.begin_runtime_activation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=1,
                mode="reload",
                loaded_version="v2",
                runtime_generation=2,
                parameter_epoch=2,
                compatibility_manifest=COMPAT,
                artifact_digest=new_digest,
            )
        assert rotate_required.value.reason == "fencing_epoch_rotation_required"
        assert service.get_runtime(
            team_id=TEAM, runtime_id=RUNTIME
        ).safety_state == "isolating"

        service.release_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            reason="rotate fencing epoch for model switch",
        )
        new_lease = service.acquire_lease(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_B, ttl_ms=60_000
        )
        assert new_lease.fencing_epoch == 2

        with pytest.raises(ResearchDawnSleepError) as stale_state:
            service.begin_runtime_activation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_B,
                fencing_epoch=new_lease.fencing_epoch,
                mode="reload",
                loaded_version="v2",
                runtime_generation=1,
                parameter_epoch=1,
                compatibility_manifest=COMPAT,
                artifact_digest=new_digest,
            )
        assert stale_state.value.reason == "stale_runtime_state"

        attempt = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=new_lease.fencing_epoch,
            mode="reload",
            loaded_version="v2",
            runtime_generation=2,
            parameter_epoch=2,
            compatibility_manifest=COMPAT,
            artifact_digest=new_digest,
        )
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=new_lease.fencing_epoch,
            attempt_id=attempt.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id="migrated-reload-receipt",
                attempt_id=attempt.attempt_id,
                loaded_version="v2",
                runtime_generation=2,
                parameter_epoch=2,
                artifact_digest=new_digest,
            ),
        )
        reloaded = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert reloaded.status == "awake"
        assert reloaded.loaded_version == "v2"
        assert reloaded.runtime_generation == 2
        assert reloaded.parameter_epoch == 2
        assert reloaded.current_checkpoint_id is None
        with pytest.raises(ResearchDawnLeaseError) as old_epoch:
            service.append_observation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=1,
                local_sequence=1,
                idempotency_key="old-epoch-after-model-switch",
                event_type="semantic.awake",
                payload={"mode": "awake"},
            )
        assert old_epoch.value.reason == "stale_epoch"
        assert service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=new_lease.fencing_epoch,
            local_sequence=1,
            idempotency_key="new-epoch-after-model-switch",
            event_type="semantic.awake",
            payload={"mode": "awake"},
        ).local_sequence == 1
    finally:
        service.close()


def test_max_int64_observation_gap_queries_ack_and_replay(tmp_path: Path) -> None:
    max_sequence = 2**63 - 1
    service, database_path, _ = _make_service(tmp_path)
    lease, _ = _loaded_runtime(service, ttl_ms=10_000_000)
    service.append_observation(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        local_sequence=max_sequence,
        idempotency_key="max-sequence",
        event_type="semantic.max",
        payload={"sequence": max_sequence},
    )
    assert service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        from_sequence=max_sequence,
        through_sequence=max_sequence,
    ) == ()
    assert [
        (item.start_sequence, item.end_sequence)
        for item in service.list_missing_observation_ranges(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            limit=10,
        )
    ] == [(1, max_sequence - 1)]
    first_page = service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        from_sequence=1,
        through_sequence=max_sequence,
        limit=1,
    )
    assert [
        (item.start_sequence, item.end_sequence) for item in first_page
    ] == [(1, max_sequence - 1)]
    assert service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        from_sequence=max_sequence,
        through_sequence=max_sequence,
        limit=1,
    ) == ()
    replay = service.read_replay(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        after_sequence=max_sequence - 1,
        through_sequence=max_sequence,
        limit=10,
    )
    assert [item.local_sequence for item in replay.observations] == [max_sequence]
    assert replay.missing_ranges == ()
    assert replay.has_more is False
    assert replay.next_after_sequence == max_sequence
    after_max = service.read_replay(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        after_sequence=max_sequence,
        through_sequence=max_sequence,
        limit=10,
    )
    assert after_max.observations == ()
    assert after_max.missing_ranges == ()

    connection = sqlite3.connect(str(database_path))
    try:
        connection.execute(
            "INSERT INTO research_dawn_ack_cursors ("
            "team_id, runtime_id, holder_id, acked_sequence, updated_at, "
            "lease_id, fencing_epoch"
            ") VALUES (?, ?, ?, ?, '2026-07-01T12:00:00.000Z', ?, ?)",
            (
                TEAM,
                RUNTIME,
                HOLDER_A,
                max_sequence - 1,
                lease.lease_id,
                lease.fencing_epoch,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    acked = service.acknowledge_observations(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        up_to_sequence=max_sequence,
    )
    assert acked.acked_sequence == max_sequence
    assert service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
    ) == ()
    replay_with_gap = service.read_replay(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        after_sequence=0,
        through_sequence=max_sequence,
        limit=1,
    )
    assert [item.local_sequence for item in replay_with_gap.observations] == [
        max_sequence
    ]
    assert [
        (item.start_sequence, item.end_sequence)
        for item in replay_with_gap.missing_ranges
    ] == [(1, max_sequence - 1)]

    tail_lease, _ = _loaded_runtime(
        service, runtime_id="tail-runtime", ttl_ms=10_000_000
    )
    for sequence in (1, 2, 3):
        service.append_observation(
            team_id=TEAM,
            runtime_id="tail-runtime",
            holder_id=HOLDER_A,
            fencing_epoch=tail_lease.fencing_epoch,
            local_sequence=sequence,
            idempotency_key=f"tail-{sequence}",
            event_type="semantic.small",
            payload={"sequence": sequence},
        )
    tail_gap = service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id="tail-runtime",
        holder_id=HOLDER_A,
        from_sequence=1,
        through_sequence=max_sequence,
        limit=10,
    )
    assert [
        (item.start_sequence, item.end_sequence) for item in tail_gap
    ] == [(4, max_sequence)]
    assert service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id="tail-runtime",
        holder_id=HOLDER_A,
        from_sequence=1,
        through_sequence=3,
    ) == ()
    tail_replay = service.read_replay(
        team_id=TEAM,
        runtime_id="tail-runtime",
        holder_id=HOLDER_A,
        after_sequence=1,
        through_sequence=max_sequence,
        limit=10,
    )
    assert [item.local_sequence for item in tail_replay.observations] == [2, 3]
    assert [
        (item.start_sequence, item.end_sequence)
        for item in tail_replay.missing_ranges
    ] == [(4, max_sequence)]
    service.acknowledge_observations(
        team_id=TEAM,
        runtime_id="tail-runtime",
        holder_id=HOLDER_A,
        fencing_epoch=tail_lease.fencing_epoch,
        up_to_sequence=3,
    )
    service.append_observation(
        team_id=TEAM,
        runtime_id="tail-runtime",
        holder_id=HOLDER_A,
        fencing_epoch=tail_lease.fencing_epoch,
        local_sequence=5,
        idempotency_key="tail-5",
        event_type="semantic.small",
        payload={"sequence": 5},
    )
    small_gaps = service.list_missing_observation_ranges(
        team_id=TEAM,
        runtime_id="tail-runtime",
        holder_id=HOLDER_A,
        from_sequence=4,
        through_sequence=6,
    )
    assert [
        (item.start_sequence, item.end_sequence) for item in small_gaps
    ] == [(4, 4), (6, 6)]
    service.close()


def test_healthy_lease_queries_bypass_writer_lock_and_expiry_stays_irreversible(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "lease-read-lock.sqlite3"
    checkpoint_root = tmp_path / "lease-read-checkpoints"
    clock = FakeClock()
    service = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=clock,
        busy_timeout_ms=100,
    )
    writer = sqlite3.connect(str(database_path), timeout=1.0, isolation_level=None)
    try:
        _register_runtime(service)
        lease = service.acquire_lease(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=1000
        )
        writer.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        by_id = service.get_lease(
            team_id=TEAM, runtime_id=RUNTIME, lease_id=lease.lease_id
        )
        active = service.get_active_lease(team_id=TEAM, runtime_id=RUNTIME)
        listed = service.list_leases(team_id=TEAM, runtime_id=RUNTIME)
        elapsed = time.monotonic() - started
        assert by_id.active is True
        assert active is not None and active.active is True
        assert len(listed) == 1 and listed[0].active is True
        assert elapsed < 1.0
        writer.execute("ROLLBACK")

        clock.advance(1000)
        expired = service.get_lease(
            team_id=TEAM, runtime_id=RUNTIME, lease_id=lease.lease_id
        )
        assert expired.active is False
        assert expired.end_reason == "expired"
        assert expired.ended_at_ms == lease.expires_at_ms
        clock.advance(-1000)
        with pytest.raises(ResearchDawnLeaseError) as rolled_back:
            service.heartbeat(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
            )
        assert rolled_back.value.reason == "lease_expired"
        assert service.get_lease(
            team_id=TEAM, runtime_id=RUNTIME, lease_id=lease.lease_id
        ).active is False
    finally:
        if writer.in_transaction:
            writer.execute("ROLLBACK")
        writer.close()
        service.close()


def test_schema_v3_database_upgrades_with_immutable_legacy_fencing_and_binding(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "v3.sqlite3"
    checkpoint_root = tmp_path / "v3-checkpoints"
    checkpoint_root.mkdir()
    content = b"v3-legacy-artifact"
    checkpoint_path = checkpoint_root / "v3" / "model.bin"
    checkpoint_path.parent.mkdir(parents=True)
    checkpoint_path.write_bytes(content)
    sha256 = hashlib.sha256(content).hexdigest()
    manifest_digest = runtime_module._manifest_digest(
        DawnCheckpointManifest(
            checkpoint_id="v3-cp",
            relative_path="v3/model.bin",
            sha256=sha256,
            size_bytes=len(content),
            runtime_generation=1,
            parameter_epoch=1,
            session_revision=4,
            loaded_version="v1",
            compatibility_manifest=COMPAT,
        )
    )
    compatibility_json = json.dumps(
        COMPAT.as_dict(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    compatibility_digest = hashlib.sha256(
        compatibility_json.encode("utf-8")
    ).hexdigest()
    created_at = "2026-07-01T12:00:00.000Z"
    created_at_ms = 1_782_907_200_000
    connection = sqlite3.connect(str(database_path))
    try:
        for statement in (
            *runtime_module._SCHEMA_V1_STATEMENTS,
            *runtime_module._SCHEMA_V2_ADDITIONS,
            *runtime_module._SCHEMA_V3_ADDITIONS,
        ):
            connection.execute(statement)
        connection.execute(
            "INSERT INTO research_dawn_runtimes ("
            "team_id, runtime_id, model_id, desired_active_version, "
            "loaded_version, loaded_manifest_json, compatibility_manifest_json, "
            "compatibility_digest, parameter_epoch, runtime_generation, status, "
            "active_sleep_decision_id, current_checkpoint_id, revision, "
            "fencing_epoch, created_by, created_at, updated_at, safety_state, "
            "safety_reason"
            ") VALUES (?, ?, ?, 'v1', 'v1', ?, ?, ?, 1, 1, 'consolidating', "
            "NULL, 'v3-cp', 2, 1, 'v3-seed', ?, ?, 'isolating', 'v3_test')",
            (
                TEAM,
                RUNTIME,
                MODEL,
                compatibility_json,
                compatibility_json,
                compatibility_digest,
                created_at,
                created_at,
            ),
        )
        connection.execute(
            "INSERT INTO research_dawn_checkpoints ("
            "team_id, runtime_id, checkpoint_id, relative_path, sha256, "
            "size_bytes, runtime_generation, parameter_epoch, session_revision, "
            "loaded_version, compatibility_manifest_json, manifest_digest, "
            "created_at, created_at_ms, registered_by, holder_id, lease_id, "
            "fencing_epoch, registration_token, registration_generation"
            ") VALUES (?, ?, 'v3-cp', 'v3/model.bin', ?, ?, 1, 1, 4, 'v1', ?, ?, "
            "?, ?, 'v3-seed', 'holder-v1', 'lease-v1', 1, 'v3-registration-token', 1)",
            (
                TEAM,
                RUNTIME,
                sha256,
                len(content),
                compatibility_json,
                manifest_digest,
                created_at,
                created_at_ms,
            ),
        )
        connection.execute(
            "INSERT INTO research_dawn_runtime_quarantines ("
            "team_id, runtime_id, reason, state, legacy_status, "
            "legacy_loaded_version, legacy_loaded_manifest_json, "
            "legacy_loaded_artifact_digest, legacy_runtime_generation, "
            "legacy_parameter_epoch, legacy_active_sleep_decision_id, "
            "legacy_current_checkpoint_id, created_at"
            ") VALUES (?, ?, 'v3_test', 'awaiting_confirmation', 'awake', "
            "'v1', ?, NULL, 1, 1, NULL, 'v3-cp', ?)",
            (TEAM, RUNTIME, compatibility_json, created_at),
        )
        connection.execute("PRAGMA user_version=3")
        connection.commit()
    finally:
        connection.close()

    service = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=FakeClock()
    )
    try:
        connection = sqlite3.connect(str(database_path))
        try:
            assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 5
            fencing_epoch = connection.execute(
                "SELECT legacy_fencing_epoch FROM research_dawn_runtime_quarantines "
                "WHERE team_id=? AND runtime_id=?",
                (TEAM, RUNTIME),
            ).fetchone()[0]
            assert int(fencing_epoch) == 1
            binding = connection.execute(
                "SELECT checkpoint_id, registration_token, manifest_digest, sha256 "
                "FROM research_dawn_runtime_quarantine_checkpoints "
                "WHERE team_id=? AND runtime_id=?",
                (TEAM, RUNTIME),
            ).fetchone()
            assert tuple(binding) == (
                "v3-cp",
                "v3-registration-token",
                manifest_digest,
                sha256,
            )
        finally:
            connection.close()
        lease = service.acquire_lease(
            team_id=TEAM, runtime_id=RUNTIME, holder_id=HOLDER_A, ttl_ms=60_000
        )
        assert lease.fencing_epoch == 2
        attempt = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            mode="restore_legacy",
        )
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            attempt_id=attempt.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id="v3-restore-receipt",
                attempt_id=attempt.attempt_id,
                loaded_version="v1",
                runtime_generation=1,
                parameter_epoch=1,
                artifact_digest=None,
            ),
        )
        assert service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).status == "awake"
    finally:
        service.close()


_R3_SHA_A = "a" * 64
_R3_SHA_B = "b" * 64
_R3_LEAD = Actor("lead-r3", Role.RESEARCH_LEAD)
_R3_CREATOR = Actor("creator-r3", Role.EXECUTOR)
_R3_EVALUATOR = Actor("evaluator-r3", Role.RESEARCH_ASSISTANT)
_R3_REVIEWER = Actor("reviewer-r3", Role.INDEPENDENT_REVIEWER)


def _r3_artifact(
    artifact_dir: Path,
    name: str,
    content: bytes,
    *,
    kind: str = "weights",
) -> dict[str, Any]:
    path = artifact_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return {
        "type": "model",
        "kind": kind,
        "sha256": hashlib.sha256(content).hexdigest(),
        "size": len(content),
        "path": name,
    }


def _r3_qualify_candidate(
    registry: ResearchRegistryService,
    artifact_dir: Path,
    *,
    version_id: str,
    suffix: str,
) -> str:
    weights = _r3_artifact(
        artifact_dir,
        f"models/{version_id}.safetensors",
        f"weights-{version_id}".encode(),
    )
    registry.create_candidate(
        team_id=TEAM,
        actor=_R3_CREATOR,
        idempotency_key=f"r3-create-{version_id}",
        model_id=MODEL,
        version_id=version_id,
        training_job_id=f"r3-train-{suffix}",
        job_spec_sha256=_R3_SHA_A,
        artifact_manifest=[weights],
        architecture={"layers": 4, "hidden": 64},
        environment={"python": "3.12", "torch": "2.6"},
        tokenizer={"vocabSize": 32000, "sha256": _R3_SHA_A},
        state_shape={"hidden": 64, "layers": 4},
    )
    report_artifact = _r3_artifact(
        artifact_dir,
        f"reports/{version_id}.json",
        b'{"score":0.94}',
        kind="report",
    )
    report = registry.record_evaluation_report(
        team_id=TEAM,
        actor=_R3_EVALUATOR,
        idempotency_key=f"r3-report-{version_id}",
        version_id=version_id,
        training_job_id=f"r3-train-{suffix}",
        job_spec_sha256=_R3_SHA_A,
        evaluation_job_id=f"r3-eval-{suffix}",
        evaluator_id=_R3_EVALUATOR.actor_id,
        evaluator_session_id=f"r3-session-{suffix}",
        config_sha256=_R3_SHA_A,
        dataset_sha256=_R3_SHA_B,
        report_artifact=report_artifact,
        summary="held-out independent evaluation",
    )
    evidence = _r3_artifact(
        artifact_dir,
        f"reviews/{version_id}.txt",
        b"independent review evidence",
        kind="review-evidence",
    )
    review = registry.submit_independent_review(
        team_id=TEAM,
        actor=_R3_REVIEWER,
        idempotency_key=f"r3-review-{version_id}",
        version_id=version_id,
        evaluation_report_id=report["reportId"],
        verdict="passed",
        evidence_artifacts=[evidence],
        summary="independent protocol and artifact check",
    )
    registry.record_promotion_decision(
        team_id=TEAM,
        actor=_R3_LEAD,
        idempotency_key=f"r3-decision-{version_id}",
        version_id=version_id,
        review_id=review["reviewId"],
        decision="approved",
        reason="metrics and review accepted",
    )
    snapshot = registry.get_version(team_id=TEAM, version_id=version_id)
    return str(snapshot["artifactManifestSha256"])


def _prepare_real_r3_registry(
    base: Path, *, qualify_v2: bool
) -> tuple[
    ResearchRegistryService,
    Path,
    str,
    str | None,
]:
    base.mkdir(parents=True, exist_ok=True)
    database_path = base / "research_registry.sqlite3"
    artifact_dir = base / "r3_artifacts"
    registry = ResearchRegistryService(
        database_path,
        artifact_store_dir=artifact_dir,
        clock=FakeClock(),
    )
    registry.register_model(
        team_id=TEAM,
        actor=_R3_LEAD,
        idempotency_key="r3-register-model",
        model_id=MODEL,
        name="Dawn Model",
        description="real registry integration fixture",
    )
    v1_digest = _r3_qualify_candidate(
        registry, artifact_dir, version_id="v1", suffix="1"
    )
    registry.promote_candidate(
        team_id=TEAM,
        model_id=MODEL,
        version_id="v1",
        actor=_R3_LEAD,
        idempotency_key="r3-promote-v1",
        expected_active_version_id=None,
    )
    v2_digest = (
        _r3_qualify_candidate(
            registry, artifact_dir, version_id="v2", suffix="2"
        )
        if qualify_v2
        else None
    )
    promoted = registry.get_version(team_id=TEAM, version_id="v1")
    assert promoted["artifactManifestSha256"] == v1_digest
    return registry, database_path, v1_digest, v2_digest


class _RegistryArtifactAuthorizer:
    """真实 R3 SQLite 注册表上的授权器，可注入最终校验时的撤销或故障。"""

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self.calls: list[tuple[str, str, str, str | None]] = []
        self._lock = threading.Lock()
        self._allow_count = 0
        self.revoke_after_allow: Any = None
        self.raise_after_allows: int | None = None

    def _allowed(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        model_id: str,
        version_id: str,
        artifact_digest: str | None,
    ) -> bool:
        row = connection.execute(
            "SELECT m.active_version_id, v.artifact_manifest_sha256 "
            "FROM models m JOIN model_versions v "
            "ON v.team_id=m.team_id AND v.model_id=m.model_id "
            "AND v.version_id=? "
            "WHERE m.team_id=? AND m.model_id=?",
            (version_id, team_id, model_id),
        ).fetchone()
        if row is None or row[0] != version_id:
            return False
        return artifact_digest is None or str(row[1]) == artifact_digest

    def authorize_artifact(
        self,
        *,
        team_id: str,
        model_id: str,
        version_id: str,
        artifact_digest: str | None,
    ) -> bool:
        connection = sqlite3.connect(str(self.database_path))
        try:
            allowed = self._allowed(
                connection,
                team_id=team_id,
                model_id=model_id,
                version_id=version_id,
                artifact_digest=artifact_digest,
            )
        finally:
            connection.close()
        with self._lock:
            self.calls.append(
                (team_id, model_id, version_id, artifact_digest)
            )
        if not allowed:
            return False
        self._allow_count += 1
        if self.raise_after_allows == self._allow_count:
            raise RuntimeError("injected R3 authorization outage")
        callback = self.revoke_after_allow
        if callback is not None:
            self.revoke_after_allow = None
            callback()
        return True


class _GuardingRegistryArtifactAuthorizer(_RegistryArtifactAuthorizer):
    def __init__(self, database_path: Path) -> None:
        super().__init__(database_path)
        self.guard_entered = threading.Event()
        self.release_guard = threading.Event()
        self.events: list[str] = []
        self.pause_guard = False

    @contextmanager
    def authorize_artifact_guard(
        self,
        *,
        team_id: str,
        model_id: str,
        version_id: str,
        artifact_digest: str | None,
    ):
        connection = sqlite3.connect(
            str(self.database_path), timeout=10.0, isolation_level=None
        )
        connection.execute("PRAGMA busy_timeout=10000")
        connection.execute("BEGIN IMMEDIATE")
        try:
            if not self._allowed(
                connection,
                team_id=team_id,
                model_id=model_id,
                version_id=version_id,
                artifact_digest=artifact_digest,
            ):
                raise ResearchDawnArtifactAuthorizationError(
                    "R3 guard 复核拒绝当前有效版本或模型产物摘要",
                    reason="artifact_not_authorized",
                    team_id=team_id,
                    version_id=version_id,
                    artifact_digest=artifact_digest,
                )
            self.events.append("guard_enter")
            self.guard_entered.set()
            if self.pause_guard:
                assert self.release_guard.wait(10)
            yield
        finally:
            self.events.append("guard_exit")
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            connection.close()


def _prepare_r3_loaded_runtime(
    service: ResearchDawnRuntimeService,
    checkpoint_root: Path,
    *,
    model_digest: str,
):
    _register_runtime(service)
    lease = service.acquire_lease(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        ttl_ms=600_000,
    )
    service.report_loaded_version(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        loaded_version="v1",
        parameter_epoch=1,
        runtime_generation=1,
        compatibility_manifest=COMPAT,
        artifact_digest=model_digest,
    )
    old_checkpoint = _checkpoint_manifest(
        checkpoint_root,
        "awake/r3-old.bin",
        b"r3-awake-snapshot",
        checkpoint_id="r3-old-cp",
        generation=1,
        parameter_epoch=1,
        loaded_version="v1",
        session_revision=2,
        artifact_digest=model_digest,
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=old_checkpoint,
    )
    return lease, old_checkpoint


def _start_r3_sleep_adoption(
    service: ResearchDawnRuntimeService,
    checkpoint_root: Path,
    *,
    lease_epoch: int,
    decision_id: str,
    base_parameter_epoch: int,
    source_revision: int,
    checkpoint_id: str,
    relative_path: str,
    content: bytes,
    generation: int,
    parameter_epoch: int,
    model_digest: str,
):
    service.request_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease_epoch,
        decision_id=decision_id,
        base_parameter_epoch=base_parameter_epoch,
        source_revision=source_revision,
        evidence={"reason": decision_id},
    )
    manifest = _checkpoint_manifest(
        checkpoint_root,
        relative_path,
        content,
        checkpoint_id=checkpoint_id,
        generation=generation,
        parameter_epoch=parameter_epoch,
        loaded_version="v1",
        session_revision=source_revision + 1,
        artifact_digest=model_digest,
    )
    _register_sleep_checkpoint(
        service,
        lease_epoch=lease_epoch,
        decision_id=decision_id,
        manifest=manifest,
    )
    loading = service.begin_sleep_adoption(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease_epoch,
        decision_id=decision_id,
        checkpoint_id=manifest.checkpoint_id,
        new_runtime_generation=generation,
        new_parameter_epoch=parameter_epoch,
    )
    assert loading.adoption_attempt_id is not None
    return manifest, loading


def _exercise_r3_recovery_path(
    base: Path,
    *,
    qualify_v2: bool,
    authorizer_type: type[_RegistryArtifactAuthorizer],
) -> tuple[
    ResearchRegistryService,
    _RegistryArtifactAuthorizer,
    ResearchDawnRuntimeService,
    Any,
    dict[str, Any],
]:
    registry, registry_db, model_digest, _ = _prepare_real_r3_registry(
        base / "registry", qualify_v2=qualify_v2
    )
    authorizer = authorizer_type(registry_db)
    database_path = base / "dawn_runtime.sqlite3"
    checkpoint_root = base / "checkpoints"
    service = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=FakeClock(),
        busy_timeout_ms=5000,
        artifact_authorizer=authorizer,
    )
    lease, _ = _prepare_r3_loaded_runtime(
        service, checkpoint_root, model_digest=model_digest
    )
    checkpoint, loading = _start_r3_sleep_adoption(
        service,
        checkpoint_root,
        lease_epoch=lease.fencing_epoch,
        decision_id="r3-recovery-sleep",
        base_parameter_epoch=1,
        source_revision=3,
        checkpoint_id="r3-candidate-cp",
        relative_path="sleep/r3-candidate.bin",
        content=b"r3-sleep-candidate",
        generation=2,
        parameter_epoch=2,
        model_digest=model_digest,
    )
    service.resolve_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="r3-recovery-sleep",
        decision="rejected",
        reason="rollback to active R3 model",
    )
    context = {
        "database_path": database_path,
        "checkpoint_root": checkpoint_root,
        "model_digest": model_digest,
        "lease": lease,
        "candidate": checkpoint,
        "attempt_id": loading.adoption_attempt_id,
    }
    return registry, authorizer, service, loading, context


def test_real_r3_registry_models_artifact_and_checkpoint_file_identities_separately(
    tmp_path: Path,
) -> None:
    registry, registry_db, model_digest, _ = _prepare_real_r3_registry(
        tmp_path / "registry", qualify_v2=False
    )
    authorizer = _RegistryArtifactAuthorizer(registry_db)
    database_path = tmp_path / "dawn_runtime.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    service = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=FakeClock(),
        busy_timeout_ms=5000,
        artifact_authorizer=authorizer,
    )
    try:
        lease, old_checkpoint = _prepare_r3_loaded_runtime(
            service, checkpoint_root, model_digest=model_digest
        )
        assert old_checkpoint.sha256 != model_digest
        loaded = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert loaded.loaded_artifact_digest == model_digest

        with pytest.raises(ResearchDawnArtifactAuthorizationError) as wrong_model:
            service.report_loaded_version(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                loaded_version="v1",
                parameter_epoch=2,
                runtime_generation=2,
                compatibility_manifest=COMPAT,
                artifact_digest="d" * 64,
            )
        assert wrong_model.value.reason == "artifact_not_authorized"
        assert service.get_runtime(
            team_id=TEAM, runtime_id=RUNTIME
        ).runtime_generation == 1

        bad_sha = _checkpoint_manifest(
            checkpoint_root,
            "invalid/r3-sha.bin",
            b"r3-invalid-sha",
            checkpoint_id="r3-bad-sha",
            generation=1,
            parameter_epoch=1,
            loaded_version="v1",
            session_revision=2,
            artifact_digest=model_digest,
        )
        with pytest.raises(ResearchDawnCheckpointError) as hash_mismatch:
            service.register_checkpoint(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                manifest=replace(bad_sha, sha256="e" * 64),
            )
        assert hash_mismatch.value.reason == "hash_mismatch"

        new_checkpoint, loading = _start_r3_sleep_adoption(
            service,
            checkpoint_root,
            lease_epoch=lease.fencing_epoch,
            decision_id="r3-sleep-adopt",
            base_parameter_epoch=1,
            source_revision=3,
            checkpoint_id="r3-new-cp",
            relative_path="sleep/r3-new.bin",
            content=b"r3-new-snapshot",
            generation=2,
            parameter_epoch=2,
            model_digest=model_digest,
        )
        assert new_checkpoint.sha256 != model_digest
        assert new_checkpoint.sha256 != old_checkpoint.sha256
        wrong_receipt = DawnSleepAdoptionReceipt(
            receipt_id="r3-wrong-sha-receipt",
            attempt_id=loading.adoption_attempt_id,
            decision_id="r3-sleep-adopt",
            checkpoint_id=new_checkpoint.checkpoint_id,
            runtime_generation=2,
            parameter_epoch=2,
            loaded_version="v1",
            checkpoint_sha256="f" * 64,
            artifact_digest=model_digest,
        )
        with pytest.raises(ResearchDawnSleepError) as wrong_checkpoint_sha:
            service.confirm_sleep_adoption(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                decision_id="r3-sleep-adopt",
                receipt=wrong_receipt,
            )
        assert wrong_checkpoint_sha.value.reason == "receipt_mismatch"
        assert service.get_runtime(
            team_id=TEAM, runtime_id=RUNTIME
        ).status == "consolidating"
        adopted = service.confirm_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="r3-sleep-adopt",
            receipt=DawnSleepAdoptionReceipt(
                receipt_id="r3-adopt-receipt",
                attempt_id=loading.adoption_attempt_id,
                decision_id="r3-sleep-adopt",
                checkpoint_id=new_checkpoint.checkpoint_id,
                runtime_generation=2,
                parameter_epoch=2,
                loaded_version="v1",
                checkpoint_sha256=new_checkpoint.sha256,
                artifact_digest=model_digest,
            ),
        )
        assert adopted.adoption_state == "confirmed"
        awake = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert awake.status == "awake"
        assert awake.current_checkpoint_id == new_checkpoint.checkpoint_id
        assert awake.loaded_artifact_digest == model_digest
        assert awake.runtime_generation == 2
        assert awake.parameter_epoch == 2

        candidate, recovery_loading = _start_r3_sleep_adoption(
            service,
            checkpoint_root,
            lease_epoch=lease.fencing_epoch,
            decision_id="r3-sleep-restore",
            base_parameter_epoch=2,
            source_revision=5,
            checkpoint_id="r3-candidate-2-cp",
            relative_path="sleep/r3-candidate-2.bin",
            content=b"r3-sleep-candidate-2",
            generation=3,
            parameter_epoch=3,
            model_digest=model_digest,
        )
        service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="r3-sleep-restore",
            decision="rejected",
            reason="recover prior R3 snapshot",
        )
        restore_receipt = DawnSleepRecoveryReceipt(
            receipt_id="r3-restored-receipt",
            decision_id="r3-sleep-restore",
            attempt_id=recovery_loading.adoption_attempt_id,
            outcome="restored",
            loaded_version="v1",
            runtime_generation=2,
            parameter_epoch=2,
            artifact_digest=model_digest,
            checkpoint_id=new_checkpoint.checkpoint_id,
            checkpoint_sha256=new_checkpoint.sha256,
        )
        snapshot_path = checkpoint_root / new_checkpoint.relative_path
        snapshot_path.write_bytes(b"tampered-snapshot")
        with pytest.raises(ResearchDawnCheckpointError) as tampered:
            service.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=lease.fencing_epoch,
                decision_id="r3-sleep-restore",
                receipt=restore_receipt,
            )
        assert tampered.value.reason in {"size_mismatch", "hash_mismatch"}
        isolated = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert isolated.status == "consolidating"
        assert isolated.safety_state == "isolating"
        snapshot_path.write_bytes(b"r3-new-snapshot")
        restored = service.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="r3-sleep-restore",
            receipt=restore_receipt,
        )
        assert restored.recovery_state == "restored"
        recovered = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert recovered.status == "awake"
        assert recovered.current_checkpoint_id == new_checkpoint.checkpoint_id
        assert recovered.loaded_artifact_digest == model_digest

        forbidden = {
            old_checkpoint.sha256,
            new_checkpoint.sha256,
            candidate.sha256,
        }
        observed_digests = {
            call[3]
            for call in authorizer.calls
            if call[3] is not None and call[3] != "d" * 64
        }
        assert observed_digests == {model_digest}
        assert forbidden.isdisjoint(observed_digests)
        assert registry.get_active_version(
            team_id=TEAM, model_id=MODEL
        )["versionId"] == "v1"
    finally:
        service.close()


def test_real_r3_revocation_and_authorizer_error_before_commit_keep_runtime_isolated(
    tmp_path: Path,
) -> None:
    registry, authorizer, service, _, context = _exercise_r3_recovery_path(
        tmp_path / "revoked",
        qualify_v2=True,
        authorizer_type=_RegistryArtifactAuthorizer,
    )
    try:
        candidate = context["candidate"]
        receipt = DawnSleepRecoveryReceipt(
            receipt_id="r3-revoked-receipt",
            decision_id="r3-recovery-sleep",
            attempt_id=context["attempt_id"],
            outcome="restored",
            loaded_version="v1",
            runtime_generation=1,
            parameter_epoch=1,
            artifact_digest=context["model_digest"],
            checkpoint_id="r3-old-cp",
            checkpoint_sha256=str(
                hashlib.sha256(b"r3-awake-snapshot").hexdigest()
            ),
        )

        def switch_to_v2() -> None:
            registry.promote_candidate(
                team_id=TEAM,
                model_id=MODEL,
                version_id="v2",
                actor=_R3_LEAD,
                idempotency_key="r3-promote-v2-during-recovery",
                expected_active_version_id="v1",
            )

        authorizer.revoke_after_allow = switch_to_v2
        with pytest.raises(ResearchDawnArtifactAuthorizationError) as revoked:
            service.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=context["lease"].fencing_epoch,
                decision_id="r3-recovery-sleep",
                receipt=receipt,
            )
        assert revoked.value.reason == "artifact_not_authorized"
        assert registry.get_active_version(
            team_id=TEAM, model_id=MODEL
        )["versionId"] == "v2"
        isolated = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert isolated.status == "consolidating"
        assert isolated.safety_state == "isolating"
        assert isolated.loaded_version == "v1"
        assert service.get_sleep_request(
            team_id=TEAM,
            runtime_id=RUNTIME,
            decision_id="r3-recovery-sleep",
        ).recovery_state == "awaiting_confirmation"
        assert candidate.sha256 not in {
            call[3] for call in authorizer.calls if call[3] is not None
        }
    finally:
        service.close()

    _, error_authorizer, error_service, _, error_context = _exercise_r3_recovery_path(
        tmp_path / "authorizer-error",
        qualify_v2=False,
        authorizer_type=_RegistryArtifactAuthorizer,
    )
    try:
        error_receipt = DawnSleepRecoveryReceipt(
            receipt_id="r3-error-receipt",
            decision_id="r3-recovery-sleep",
            attempt_id=error_context["attempt_id"],
            outcome="restored",
            loaded_version="v1",
            runtime_generation=1,
            parameter_epoch=1,
            artifact_digest=error_context["model_digest"],
            checkpoint_id="r3-old-cp",
            checkpoint_sha256=hashlib.sha256(b"r3-awake-snapshot").hexdigest(),
        )
        error_authorizer.raise_after_allows = error_authorizer._allow_count + 2
        with pytest.raises(ResearchDawnArtifactAuthorizationError) as failed:
            error_service.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=error_context["lease"].fencing_epoch,
                decision_id="r3-recovery-sleep",
                receipt=error_receipt,
            )
        assert failed.value.reason == "authorizer_error"
        failed_runtime = error_service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert failed_runtime.status == "consolidating"
        assert failed_runtime.safety_state == "isolating"
        assert failed_runtime.loaded_version == "v1"
    finally:
        error_service.close()


def test_real_r3_guard_serializes_version_switch_with_awake_commit(
    tmp_path: Path,
) -> None:
    registry, authorizer, service, _, context = _exercise_r3_recovery_path(
        tmp_path / "guarded",
        qualify_v2=True,
        authorizer_type=_GuardingRegistryArtifactAuthorizer,
    )
    receipt = DawnSleepRecoveryReceipt(
        receipt_id="r3-guarded-receipt",
        decision_id="r3-recovery-sleep",
        attempt_id=context["attempt_id"],
        outcome="restored",
        loaded_version="v1",
        runtime_generation=1,
        parameter_epoch=1,
        artifact_digest=context["model_digest"],
        checkpoint_id="r3-old-cp",
        checkpoint_sha256=hashlib.sha256(b"r3-awake-snapshot").hexdigest(),
    )
    service_result: dict[str, Any] = {}

    def recover() -> None:
        try:
            service_result["snapshot"] = service.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=context["lease"].fencing_epoch,
                decision_id="r3-recovery-sleep",
                receipt=receipt,
            )
        except BaseException as error:  # noqa: BLE001 - asserted below
            service_result["error"] = error

    recover_thread = threading.Thread(target=recover, daemon=True)
    authorizer.events.clear()
    authorizer.guard_entered.clear()
    authorizer.pause_guard = True
    recover_thread.start()
    assert authorizer.guard_entered.wait(10)
    promoted = threading.Event()

    def switch_to_v2() -> None:
        authorizer.events.append("r3_promote_started")
        registry.promote_candidate(
            team_id=TEAM,
            model_id=MODEL,
            version_id="v2",
            actor=_R3_LEAD,
            idempotency_key="r3-promote-v2-under-guard",
            expected_active_version_id="v1",
        )
        authorizer.events.append("r3_promote_finished")
        promoted.set()

    promote_thread = threading.Thread(target=switch_to_v2, daemon=True)
    promote_thread.start()
    assert promoted.wait(0.2) is False
    authorizer.release_guard.set()
    recover_thread.join(10)
    promote_thread.join(10)
    try:
        assert not recover_thread.is_alive()
        assert not promote_thread.is_alive()
        assert "error" not in service_result, service_result.get("error")
        assert service_result["snapshot"].recovery_state == "restored"
        assert promoted.is_set()
        assert registry.get_active_version(
            team_id=TEAM, model_id=MODEL
        )["versionId"] == "v2"
        assert authorizer.events[:4] == [
            "guard_enter",
            "r3_promote_started",
            "guard_exit",
            "r3_promote_finished",
        ]
        awake = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert awake.status == "awake"
        assert awake.loaded_version == "v1"
        assert awake.loaded_artifact_digest == context["model_digest"]
    finally:
        authorizer.release_guard.set()
        service.close()


_HISTORICAL_V3_COMMIT = "c01c58083f9b27c7a6a927da4830bbb7658d8186"


def _load_historical_runtime_module(commit: str) -> types.ModuleType:
    repository_root = Path(__file__).resolve().parents[1]
    source = subprocess.check_output(
        [
            "git",
            "show",
            f"{commit}:core/web/services/research_dawn_runtime_service.py",
        ],
        cwd=repository_root,
        text=True,
        encoding="utf-8",
    )
    module_name = f"_dawn_runtime_historical_{commit}"
    module = types.ModuleType(module_name)
    module.__file__ = f"git:{commit}:core/web/services/research_dawn_runtime_service.py"
    sys.modules[module_name] = module
    exec(compile(source, module.__file__, "exec"), module.__dict__)  # noqa: S102
    return module


def _seed_real_v3_awaiting_recovery(
    base: Path,
    *,
    runtime_artifact_digest: str | None,
) -> dict[str, Any]:
    base.mkdir(parents=True, exist_ok=True)
    database_path = base / "dawn_runtime_v3.sqlite3"
    checkpoint_root = base / "checkpoints"
    clock = FakeClock()
    module = _load_historical_runtime_module(_HISTORICAL_V3_COMMIT)
    assert module.SCHEMA_VERSION == 3
    compatibility = COMPAT.as_dict()
    service = module.ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=clock,
        busy_timeout_ms=5000,
    )
    try:
        service.register_runtime(
            team_id=TEAM,
            runtime_id=RUNTIME,
            model_id=MODEL,
            desired_active_version="v1",
            compatibility_manifest=compatibility,
            actor_id="v3-operator",
        )
        lease = service.acquire_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            ttl_ms=600_000,
        )
        service.report_loaded_version(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            loaded_version="v1",
            parameter_epoch=1,
            runtime_generation=1,
            compatibility_manifest=compatibility,
            artifact_digest=runtime_artifact_digest,
        )
        old_relative = "v3/awake-old.bin"
        old_content = b"v3-real-awake-snapshot"
        old_path = checkpoint_root / old_relative
        old_path.parent.mkdir(parents=True, exist_ok=True)
        old_path.write_bytes(old_content)
        old_sha = hashlib.sha256(old_content).hexdigest()
        old_manifest = module.DawnCheckpointManifest(
            checkpoint_id="v3-old-cp",
            relative_path=old_relative,
            sha256=old_sha,
            size_bytes=len(old_content),
            runtime_generation=1,
            parameter_epoch=1,
            session_revision=2,
            loaded_version="v1",
            compatibility_manifest=compatibility,
        )
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=old_manifest,
        )
        service.request_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="v3-recovery-sleep",
            base_parameter_epoch=1,
            source_revision=3,
            evidence={"reason": "real-v3-awaiting-recovery"},
        )
        grant = service.issue_checkpoint_generation_grant(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="v3-recovery-sleep",
            checkpoint_id="v3-sleep-candidate",
        )
        candidate_relative = "v3/sleep-candidate.bin"
        candidate_content = b"v3-real-sleep-candidate"
        candidate_path = checkpoint_root / candidate_relative
        candidate_path.parent.mkdir(parents=True, exist_ok=True)
        candidate_path.write_bytes(candidate_content)
        candidate_sha = hashlib.sha256(candidate_content).hexdigest()
        candidate_manifest = module.DawnCheckpointManifest(
            checkpoint_id="v3-sleep-candidate",
            relative_path=candidate_relative,
            sha256=candidate_sha,
            size_bytes=len(candidate_content),
            runtime_generation=2,
            parameter_epoch=2,
            session_revision=4,
            loaded_version="v1",
            compatibility_manifest=compatibility,
        )
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            manifest=candidate_manifest,
            generation_grant=grant,
        )
        loading = service.begin_sleep_adoption(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="v3-recovery-sleep",
            checkpoint_id="v3-sleep-candidate",
            new_runtime_generation=2,
            new_parameter_epoch=2,
        )
        assert loading.adoption_attempt_id is not None
        unresolved = service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="v3-recovery-sleep",
            decision="rejected",
            reason="v3 legacy restore probe",
        )
        assert unresolved.recovery_state == "awaiting_confirmation"
    finally:
        service.close()
    return {
        "database_path": database_path,
        "checkpoint_root": checkpoint_root,
        "clock": clock,
        "lease_epoch": lease.fencing_epoch,
        "attempt_id": loading.adoption_attempt_id,
        "old_checkpoint_id": old_manifest.checkpoint_id,
        "old_checkpoint_sha256": old_sha,
        "old_checkpoint_path": old_path,
        "old_checkpoint_content": old_content,
        "artifact_digest": runtime_artifact_digest,
    }


def _v5_recovery_receipt(
    fixture: dict[str, Any], *, receipt_id: str
) -> DawnSleepRecoveryReceipt:
    return DawnSleepRecoveryReceipt(
        receipt_id=receipt_id,
        decision_id="v3-recovery-sleep",
        attempt_id=fixture["attempt_id"],
        outcome="restored",
        loaded_version="v1",
        runtime_generation=1,
        parameter_epoch=1,
        artifact_digest=fixture["artifact_digest"],
        checkpoint_id=fixture["old_checkpoint_id"],
        checkpoint_sha256=fixture["old_checkpoint_sha256"],
    )


def test_real_v3_c01c58083_awaiting_recovery_backfills_target_and_retries_restore(
    tmp_path: Path,
) -> None:
    model_digest = hashlib.sha256(b"real-v3-model-artifact").hexdigest()
    fixture = _seed_real_v3_awaiting_recovery(
        tmp_path / "v3-valid", runtime_artifact_digest=model_digest
    )
    service = ResearchDawnRuntimeService(
        fixture["database_path"],
        fixture["checkpoint_root"],
        clock=fixture["clock"],
        busy_timeout_ms=5000,
    )
    try:
        isolation = service.get_runtime_isolation(
            team_id=TEAM, runtime_id=RUNTIME
        )
        assert isolation is not None
        assert isolation.state == "awaiting_confirmation"
        assert isolation.reason == "v3_awaiting_sleep_recovery"
        connection = sqlite3.connect(str(fixture["database_path"]))
        try:
            target = connection.execute(
                "SELECT checkpoint_id, artifact_digest, checkpoint_sha256 "
                "FROM research_dawn_sleep_recovery_targets "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (TEAM, RUNTIME, "v3-recovery-sleep"),
            ).fetchone()
            assert tuple(target) == (
                fixture["old_checkpoint_id"],
                model_digest,
                fixture["old_checkpoint_sha256"],
            )
        finally:
            connection.close()
    finally:
        service.close()

    reopened = ResearchDawnRuntimeService(
        fixture["database_path"],
        fixture["checkpoint_root"],
        clock=fixture["clock"],
        busy_timeout_ms=5000,
    )
    try:
        wrong_receipt = replace(
            _v5_recovery_receipt(fixture, receipt_id="v3-wrong-recovery"),
            checkpoint_sha256="e" * 64,
        )
        with pytest.raises(ResearchDawnSleepError) as mismatch:
            reopened.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=fixture["lease_epoch"],
                decision_id="v3-recovery-sleep",
                receipt=wrong_receipt,
            )
        assert mismatch.value.reason == "receipt_mismatch"
        still_isolated = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert still_isolated.status == "consolidating"
        assert still_isolated.safety_state == "isolating"
        restored = reopened.confirm_sleep_recovery(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=fixture["lease_epoch"],
            decision_id="v3-recovery-sleep",
            receipt=_v5_recovery_receipt(
                fixture, receipt_id="v3-restored-recovery"
            ),
        )
        assert restored.recovery_state == "restored"
        awake = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert awake.status == "awake"
        assert awake.current_checkpoint_id == fixture["old_checkpoint_id"]
        assert awake.loaded_artifact_digest == model_digest
    finally:
        reopened.close()

    restarted = ResearchDawnRuntimeService(
        fixture["database_path"],
        fixture["checkpoint_root"],
        clock=fixture["clock"],
        busy_timeout_ms=5000,
    )
    try:
        assert restarted.get_runtime(
            team_id=TEAM, runtime_id=RUNTIME
        ).status == "awake"
    finally:
        restarted.close()


@pytest.mark.parametrize("damage", ["missing", "tampered", "unauthenticated"])
def test_real_v3_c01c58083_unprovable_recovery_stays_isolated_until_fenced_reload(
    tmp_path: Path, damage: str
) -> None:
    model_digest = hashlib.sha256(b"real-v3-damage-model").hexdigest()
    fixture = _seed_real_v3_awaiting_recovery(
        tmp_path / f"v3-{damage}",
        runtime_artifact_digest=(
            None if damage == "unauthenticated" else model_digest
        ),
    )
    if damage == "missing":
        fixture["old_checkpoint_path"].unlink()
    elif damage == "tampered":
        fixture["old_checkpoint_path"].write_bytes(b"v3-tampered")
    new_digest = hashlib.sha256(b"real-v3-reload-v2-model").hexdigest()
    allowed: set[tuple[str, str, str, str | None]] = {
        (TEAM, MODEL, "v2", new_digest)
    }

    class Gate:
        def authorize_artifact(
            self,
            *,
            team_id: str,
            model_id: str,
            version_id: str,
            artifact_digest: str | None,
        ) -> bool:
            return (
                team_id,
                model_id,
                version_id,
                artifact_digest,
            ) in allowed

    service = ResearchDawnRuntimeService(
        fixture["database_path"],
        fixture["checkpoint_root"],
        clock=fixture["clock"],
        busy_timeout_ms=5000,
        artifact_authorizer=Gate() if damage == "unauthenticated" else None,
    )
    try:
        isolation = service.get_runtime_isolation(
            team_id=TEAM, runtime_id=RUNTIME
        )
        assert isolation is not None
        assert isolation.reason == "v3_awaiting_sleep_recovery"
        with pytest.raises((ResearchDawnCheckpointError, ResearchDawnArtifactAuthorizationError)) as rejected:
            service.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=fixture["lease_epoch"],
                decision_id="v3-recovery-sleep",
                receipt=_v5_recovery_receipt(
                    fixture, receipt_id=f"v3-{damage}-recovery"
                ),
            )
        if damage == "unauthenticated":
            assert isinstance(
                rejected.value, ResearchDawnArtifactAuthorizationError
            )
            assert rejected.value.reason == "artifact_digest_required"
        else:
            assert isinstance(rejected.value, ResearchDawnCheckpointError)
            assert rejected.value.reason in {
                "path_missing",
                "size_mismatch",
                "hash_mismatch",
            }
        still_isolated = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert still_isolated.status == "consolidating"
        assert still_isolated.safety_state == "isolating"

        with pytest.raises(ResearchDawnLeaseError) as rotation_required:
            service.begin_runtime_activation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=fixture["lease_epoch"],
                mode="reload",
                loaded_version="v2",
                runtime_generation=2,
                parameter_epoch=2,
                compatibility_manifest=COMPAT,
                artifact_digest=new_digest,
            )
        assert rotation_required.value.reason == "fencing_epoch_rotation_required"
        assert service.get_runtime(
            team_id=TEAM, runtime_id=RUNTIME
        ).safety_state == "isolating"

        service.release_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=fixture["lease_epoch"],
            reason="rotate fence for migrated v3 reload",
        )
        new_lease = service.acquire_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            ttl_ms=600_000,
        )
        assert new_lease.fencing_epoch == fixture["lease_epoch"] + 1
        attempt = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=new_lease.fencing_epoch,
            mode="reload",
            loaded_version="v2",
            runtime_generation=2,
            parameter_epoch=2,
            compatibility_manifest=COMPAT,
            artifact_digest=new_digest,
        )
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=new_lease.fencing_epoch,
            attempt_id=attempt.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id=f"v3-{damage}-reload-receipt",
                attempt_id=attempt.attempt_id,
                loaded_version="v2",
                runtime_generation=2,
                parameter_epoch=2,
                artifact_digest=new_digest,
            ),
        )
        awake = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert awake.status == "awake"
        assert awake.loaded_version == "v2"
        assert awake.active_sleep_decision_id is None
        assert awake.current_checkpoint_id is None
        assert awake.safety_state == "ready"
        resolved_sleep = service.get_sleep_request(
            team_id=TEAM,
            runtime_id=RUNTIME,
            decision_id="v3-recovery-sleep",
        )
        assert resolved_sleep.recovery_state == "cancelled"
        connection = sqlite3.connect(str(fixture["database_path"]))
        try:
            assert connection.execute(
                "SELECT state FROM research_dawn_sleep_adoption_attempts "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (TEAM, RUNTIME, "v3-recovery-sleep"),
            ).fetchone()[0] == "cancelled"
            assert connection.execute(
                "SELECT state FROM research_dawn_sleep_recovery_confirmations "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (TEAM, RUNTIME, "v3-recovery-sleep"),
            ).fetchone()[0] == "cancelled"
        finally:
            connection.close()
        with pytest.raises(ResearchDawnSleepError) as old_receipt:
            service.confirm_sleep_recovery(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_B,
                fencing_epoch=new_lease.fencing_epoch,
                decision_id="v3-recovery-sleep",
                receipt=_v5_recovery_receipt(
                    fixture, receipt_id=f"v3-{damage}-late-recovery"
                ),
            )
        assert old_receipt.value.reason == "no_recovery_pending"
        assert service.get_runtime(
            team_id=TEAM, runtime_id=RUNTIME
        ).status == "awake"
    finally:
        service.close()

    restarted = ResearchDawnRuntimeService(
        fixture["database_path"],
        fixture["checkpoint_root"],
        clock=fixture["clock"],
        busy_timeout_ms=5000,
        artifact_authorizer=Gate() if damage == "unauthenticated" else None,
    )
    try:
        after_restart = restarted.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert after_restart.status == "awake"
        assert after_restart.loaded_version == "v2"
        assert after_restart.safety_state == "ready"
    finally:
        restarted.close()


def test_v1_unknown_digest_reload_requires_strict_generation_epoch_and_fence_rotation(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "v1-unknown-digest.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    _seed_v1_database(
        database_path,
        checkpoint_root,
        [(TEAM, RUNTIME, "legacy-unreferenced", "legacy/unreferenced.bin", b"legacy")],
    )
    clock = FakeClock()
    now_ms = int(clock().timestamp() * 1000)
    connection = sqlite3.connect(str(database_path))
    try:
        connection.execute(
            "UPDATE research_dawn_runtimes SET current_checkpoint_id=NULL, "
            "fencing_epoch=1, loaded_version='v1', runtime_generation=1, "
            "parameter_epoch=1 WHERE team_id=? AND runtime_id=?",
            (TEAM, RUNTIME),
        )
        connection.execute(
            "INSERT INTO research_dawn_leases ("
            "team_id, runtime_id, lease_id, holder_id, fencing_epoch, ttl_ms, "
            "acquired_at_ms, expires_at_ms, last_heartbeat_at_ms"
            ") VALUES (?, ?, 'legacy-unknown-lease', ?, 1, 600000, ?, ?, ?)",
            (
                TEAM,
                RUNTIME,
                HOLDER_A,
                now_ms,
                now_ms + 600_000,
                now_ms,
            ),
        )
        connection.commit()
    finally:
        connection.close()

    service = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=clock,
        busy_timeout_ms=5000,
    )
    try:
        connection = sqlite3.connect(str(database_path))
        try:
            quarantine = connection.execute(
                "SELECT legacy_loaded_artifact_digest, "
                "legacy_current_checkpoint_id, legacy_fencing_epoch "
                "FROM research_dawn_runtime_quarantines "
                "WHERE team_id=? AND runtime_id=?",
                (TEAM, RUNTIME),
            ).fetchone()
            assert tuple(quarantine) == (None, None, 1)
        finally:
            connection.close()
        migrated = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert migrated.status == "consolidating"
        assert migrated.safety_state == "isolating"
        assert migrated.loaded_version == "v1"
        assert migrated.loaded_artifact_digest is None
        assert migrated.runtime_generation == 1
        assert migrated.parameter_epoch == 1

        with pytest.raises(ResearchDawnSleepError) as same_state:
            service.begin_runtime_activation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=1,
                mode="reload",
                loaded_version="v1",
                runtime_generation=1,
                parameter_epoch=1,
                compatibility_manifest=COMPAT,
                artifact_digest=None,
            )
        assert same_state.value.reason == "stale_runtime_state"
        assert service.get_runtime(
            team_id=TEAM, runtime_id=RUNTIME
        ).safety_state == "isolating"

        with pytest.raises(ResearchDawnLeaseError) as old_fence:
            service.begin_runtime_activation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=1,
                mode="reload",
                loaded_version="v1",
                runtime_generation=2,
                parameter_epoch=2,
                compatibility_manifest=COMPAT,
                artifact_digest=None,
            )
        assert old_fence.value.reason == "fencing_epoch_rotation_required"
        assert service.get_runtime(
            team_id=TEAM, runtime_id=RUNTIME
        ).safety_state == "isolating"

        service.release_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            reason="rotate unknown legacy artifact identity",
        )
        new_lease = service.acquire_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            ttl_ms=600_000,
        )
        assert new_lease.fencing_epoch == 2
        attempt = service.begin_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=2,
            mode="reload",
            loaded_version="v1",
            runtime_generation=2,
            parameter_epoch=2,
            compatibility_manifest=COMPAT,
            artifact_digest=None,
        )
        service.confirm_runtime_activation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=2,
            attempt_id=attempt.attempt_id,
            receipt=DawnRuntimeActivationReceipt(
                receipt_id="unknown-digest-reload-receipt",
                attempt_id=attempt.attempt_id,
                loaded_version="v1",
                runtime_generation=2,
                parameter_epoch=2,
                artifact_digest=None,
            ),
        )
        reloaded = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
        assert reloaded.status == "awake"
        assert reloaded.runtime_generation == 2
        assert reloaded.parameter_epoch == 2
        assert reloaded.fencing_epoch == 2

        with pytest.raises(ResearchDawnLeaseError) as stale_write:
            service.append_observation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=1,
                local_sequence=1,
                idempotency_key="unknown-digest-old-fence",
                event_type="semantic.awake",
                payload={"mode": "awake"},
            )
        assert stale_write.value.reason == "stale_epoch"
        assert service.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=2,
            local_sequence=1,
            idempotency_key="unknown-digest-new-fence",
            event_type="semantic.awake",
            payload={"mode": "awake"},
        ).local_sequence == 1
    finally:
        service.close()


@pytest.mark.parametrize(
    "query_kind", ["get_lease", "get_active_lease", "list_leases"]
)
def test_stale_lease_read_snapshot_time_never_expires_new_epoch_after_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query_kind: str
) -> None:
    clock = FakeClock()
    database_path = tmp_path / "lease-concurrency.sqlite3"
    checkpoint_root = tmp_path / "checkpoints"
    service_a = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=clock,
        busy_timeout_ms=5000,
    )
    service_b = ResearchDawnRuntimeService(
        database_path,
        checkpoint_root,
        clock=clock,
        busy_timeout_ms=5000,
    )
    entered = threading.Event()
    release = threading.Event()
    result: dict[str, Any] = {}
    try:
        _register_runtime(service_a)
        t0_ms = int(clock().timestamp() * 1000)
        old_lease = service_a.acquire_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            ttl_ms=1000,
        )
        expiry_ms = t0_ms + 1000
        assert old_lease.expires_at_ms == expiry_ms
        clock.current = datetime.fromtimestamp(expiry_ms / 1000.0, tz=UTC)
        original_read = service_a._execute_read
        read_count = {"value": 0}

        def pause_after_expired_read(operation: Any) -> Any:
            value = original_read(operation)
            read_count["value"] += 1
            if read_count["value"] == 1:
                entered.set()
                assert release.wait(10)
            return value

        monkeypatch.setattr(
            service_a, "_execute_read", pause_after_expired_read
        )

        def run_first_query() -> Any:
            if query_kind == "get_lease":
                return service_a.get_lease(
                    team_id=TEAM,
                    runtime_id=RUNTIME,
                    lease_id=old_lease.lease_id,
                )
            if query_kind == "get_active_lease":
                return service_a.get_active_lease(
                    team_id=TEAM, runtime_id=RUNTIME
                )
            return service_a.list_leases(team_id=TEAM, runtime_id=RUNTIME)

        def query_worker() -> None:
            try:
                result["value"] = run_first_query()
            except BaseException as error:  # noqa: BLE001 - asserted below
                result["error"] = error

        query_thread = threading.Thread(target=query_worker, daemon=True)
        query_thread.start()
        assert entered.wait(10)

        # 查询已在旧时钟下观察到 epoch 1 过期；随后回拨并切到健康的新 epoch。
        clock.current = datetime.fromtimestamp(t0_ms / 1000.0, tz=UTC)
        service_b.release_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=1,
            reason="concurrent handoff during stale read",
        )
        new_lease = service_b.acquire_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            ttl_ms=500,
        )
        assert new_lease.fencing_epoch == 2
        assert new_lease.expires_at_ms == t0_ms + 500
        assert new_lease.expires_at_ms < expiry_ms

        release.set()
        query_thread.join(10)
        assert not query_thread.is_alive()
        assert "error" not in result, result.get("error")
        value = result["value"]
        if query_kind == "get_lease":
            assert value.lease_id == old_lease.lease_id
            assert value.fencing_epoch == 1
            assert value.active is False
        elif query_kind == "get_active_lease":
            assert value.lease_id == new_lease.lease_id
            assert value.fencing_epoch == 2
            assert value.active is True
            assert value.ended_at_ms is None
        else:
            by_epoch = {lease.fencing_epoch: lease for lease in value}
            assert by_epoch[1].active is False
            assert by_epoch[2].lease_id == new_lease.lease_id
            assert by_epoch[2].active is True
            assert by_epoch[2].ended_at_ms is None

        active = service_b.get_active_lease(team_id=TEAM, runtime_id=RUNTIME)
        assert active is not None
        assert active.lease_id == new_lease.lease_id
        assert active.fencing_epoch == 2
        assert active.active is True
        assert active.ended_at_ms is None
        assert service_b.get_lease(
            team_id=TEAM,
            runtime_id=RUNTIME,
            lease_id=new_lease.lease_id,
        ).active is True
        listed = service_b.list_leases(team_id=TEAM, runtime_id=RUNTIME)
        listed_by_epoch = {lease.fencing_epoch: lease for lease in listed}
        assert listed_by_epoch[1].active is False
        assert listed_by_epoch[2].active is True
        assert listed_by_epoch[2].ended_at_ms is None
        with pytest.raises(ResearchDawnLeaseError) as old_epoch_write:
            service_b.append_observation(
                team_id=TEAM,
                runtime_id=RUNTIME,
                holder_id=HOLDER_A,
                fencing_epoch=1,
                local_sequence=1,
                idempotency_key="rolled-back-old-epoch",
                event_type="semantic.awake",
                payload={"mode": "awake"},
            )
        assert old_epoch_write.value.reason in {
            "stale_epoch",
            "lease_expired",
        }
        assert service_b.append_observation(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_B,
            fencing_epoch=2,
            local_sequence=1,
            idempotency_key="rolled-back-new-epoch",
            event_type="semantic.awake",
            payload={"mode": "awake"},
        ).local_sequence == 1
    finally:
        release.set()
        service_a.close()
        service_b.close()
