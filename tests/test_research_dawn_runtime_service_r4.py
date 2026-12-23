"""R4 常驻 Dawn 运行时控制面服务的定向 SQLite 验收测试。"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.web.services import research_dawn_runtime_service as runtime_module
from core.web.services.research_dawn_runtime_service import (
    DawnCheckpointManifest,
    DawnCheckpointRetentionPolicy,
    DawnCompatibilityManifest,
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
    )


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
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=c4,
    )
    service.resolve_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        decision_id="sleep-adopt",
        decision="adopted",
        checkpoint_id="c4",
        new_runtime_generation=3,
        new_parameter_epoch=3,
    )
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
    )
    c6 = _checkpoint_manifest(
        checkpoint_root,
        "files/c6.bin",
        b"c6",
        checkpoint_id="c6",
        generation=4,
        parameter_epoch=4,
        loaded_version="v4",
    )
    for manifest in (c5, c6):
        registered = service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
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
    assert not list(checkpoint_root.rglob("*.gc-*.tmp"))

    old_path.write_bytes(b"old-one")
    real_replace = os.replace
    replace_calls = {"count": 0}

    def fail_second_stage(source: Any, destination: Any) -> None:
        replace_calls["count"] += 1
        if replace_calls["count"] == 2:
            raise OSError("simulated second staging failure")
        real_replace(source, destination)

    monkeypatch.setattr(runtime_module.os, "replace", fail_second_stage)
    with pytest.raises(ResearchDawnRetentionError) as stage_failed:
        service.collect_checkpoint_garbage(
            team_id=TEAM,
            runtime_id=RUNTIME,
            policy=DawnCheckpointRetentionPolicy(keep_latest=1, min_age_ms=0),
        )
    assert stage_failed.value.reason == "stage_failed"
    assert replace_calls["count"] >= 3
    assert {item.checkpoint_id for item in service.list_checkpoints(team_id=TEAM)} == {
        "old1",
        "old2",
        "new",
    }
    assert old_path.read_bytes() == b"old-one"
    assert (checkpoint_root / second.relative_path).read_bytes() == b"old-two"
    assert (checkpoint_root / newest.relative_path).read_bytes() == b"new"
    assert not list(checkpoint_root.rglob("*.gc-*.tmp"))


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
    with pytest.raises(ResearchDawnSleepError) as stale_checkpoint:
        service.register_checkpoint(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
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


def test_sleep_adopted_revalidates_checkpoint_and_survives_restart(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    service, database_path, checkpoint_root = _make_service(tmp_path, clock)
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
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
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
    )
    service.register_checkpoint(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_A,
        fencing_epoch=lease.fencing_epoch,
        manifest=tampered,
    )
    (checkpoint_root / tampered.relative_path).write_bytes(b"X" * len(b"soon-tampered"))
    bad_compat = _checkpoint_manifest(
        checkpoint_root,
        "sleep/bad-compat.bin",
        b"bad-compat",
        checkpoint_id="bad-compat",
        generation=2,
        parameter_epoch=2,
        loaded_version="v2",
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

    with pytest.raises(ResearchDawnCheckpointError) as tampered_error:
        service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-adopt",
            decision="adopted",
            checkpoint_id="tampered",
            new_runtime_generation=2,
            new_parameter_epoch=2,
        )
    assert tampered_error.value.reason == "hash_mismatch"
    still_pending = service.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert still_pending.status == "consolidating"
    assert still_pending.parameter_epoch == 1

    with pytest.raises(ResearchDawnSleepError):
        service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-adopt",
            decision="adopted",
            checkpoint_id="adopt",
            new_runtime_generation=2,
            new_parameter_epoch=1,
        )
    with pytest.raises(ResearchDawnSleepError):
        service.resolve_sleep(
            team_id=TEAM,
            runtime_id=RUNTIME,
            holder_id=HOLDER_A,
            fencing_epoch=lease.fencing_epoch,
            decision_id="sleep-adopt",
            decision="adopted",
            checkpoint_id="adopt",
            new_runtime_generation=1,
            new_parameter_epoch=2,
        )
    assert service.get_runtime(team_id=TEAM, runtime_id=RUNTIME).status == "consolidating"

    service.close()
    clock.advance(2000)
    reopened = ResearchDawnRuntimeService(
        database_path, checkpoint_root, clock=clock, busy_timeout_ms=5000
    )
    recovered = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert recovered.status == "consolidating"
    assert recovered.active_sleep_decision_id == "sleep-adopt"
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
        reopened.resolve_sleep(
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
    assert stale_old.value.reason == "stale_epoch"

    adopted = reopened.resolve_sleep(
        team_id=TEAM,
        runtime_id=RUNTIME,
        holder_id=HOLDER_B,
        fencing_epoch=lease_b.fencing_epoch,
        decision_id="sleep-adopt",
        decision="adopted",
        checkpoint_id="adopt",
        new_runtime_generation=2,
        new_parameter_epoch=2,
    )
    assert adopted.status == "adopted"
    assert adopted.resolution_checkpoint_id == "adopt"
    assert adopted.new_parameter_epoch == 2
    awake = reopened.get_runtime(team_id=TEAM, runtime_id=RUNTIME)
    assert awake.status == "awake"
    assert awake.loaded_version == "v2"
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
