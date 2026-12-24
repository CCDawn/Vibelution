from __future__ import annotations

import hashlib
import inspect
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import research_autodl_msa2 as bridge  # noqa: E402
import research_r4_scheduler as scheduler  # noqa: E402


TEAM = "team-1"
BATCH = "a" * 32
JOB = "job-1"
MACHINE = "machinea1"
INSTANCE = "machinea1-abc123def456"
ATTEMPT = "12345678-1234-4123-8123-123456789abc"
SPEC_OBJECT = {"teamId": TEAM, "jobId": JOB, "fixture": "fake-offline"}
SPEC_HASH = hashlib.sha256(
    json.dumps(SPEC_OBJECT, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
).hexdigest()


def _utc(epoch_ms: int) -> str:
    return datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_ms(epoch_ms: int) -> str:
    dt = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _write_json(path: Path, value: Any, *, indent: int | None = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=indent, sort_keys=True) + "\n", encoding="utf-8")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha_json(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _make_batch(
    tmp_path: Path,
    *,
    sub_user: bool = False,
    duration_hours: int = 2,
    max_hourly_cents: int = 200,
    hourly_price_cny: str = "1.5",
    age_seconds: int = 1800,
    batch_status: str = "started",
    job_status: str = "started",
    auth_status: str = "consumed",
    auth_invalidated_at: str | None = None,
    auth_invalidated_reason: str = "",
    order_status: str = "accepted",
    order_machine: str = MACHINE,
    order_instance: str = INSTANCE,
    order_region: str = "westB_sign",
    quote_machine: str = MACHINE,
) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    created_ms = ((now_ms // 1000) - age_seconds) * 1000
    accepted_ms = created_ms + 1000
    started_epoch = created_ms // 1000 - 1
    started_at = _utc(started_epoch * 1000)
    authorized_at = _utc((started_epoch - 30) * 1000)
    quote_expires_ms = (started_epoch + 900) * 1000
    auth_expires_ms = (started_epoch + 600) * 1000
    plan_deadline_ms = (started_epoch + 60) * 1000

    request = bridge._normalize_request(
        {
            "schema_version": 1,
            "team_id": TEAM,
            "batch_id": BATCH,
            "jobs": [
                {
                    "job_id": JOB,
                    "experiment_spec_summary": SPEC_HASH,
                    "gpu_model": "RTX 4090",
                    "region": "westB",
                    "image": "ubuntu",
                    "base_image_uuid": "img-uuid-123",
                    "duration_hours": duration_hours,
                    "max_hourly_cents": max_hourly_cents,
                    "gpu_count": 1,
                }
            ],
        }
    )
    spec_job = request["jobs"][0]
    max_total_cents = max_hourly_cents * duration_hours
    qjob = {
        "job_id": JOB,
        "experiment_spec_summary": SPEC_HASH,
        "gpu_count": 1,
        "gpu_model": "RTX 4090",
        "region": "westB",
        "region_sign": "westB_sign",
        "machine_id": quote_machine,
        "image": {
            "preference": "ubuntu",
            "base_image_uuid": "img-uuid-123",
            "observed": "Ubuntu 22.04",
            "cuda": "12.1",
        },
        "duration_hours": duration_hours,
        "max_hourly_cents": max_hourly_cents,
        "max_hourly_cny": bridge._cents_to_cny(max_hourly_cents),
        "hourly_price_cny": hourly_price_cny,
        "hourly_price_cents_exact": "150",
        "disk_daily_cny": "0",
        "estimated_cents_exact": "300",
        "max_total_cents": max_total_cents,
        "max_total_cny": bridge._cents_to_cny(max_total_cents),
    }
    quote = {
        "schema_version": 1,
        "team_id": TEAM,
        "batch_id": BATCH,
        "batch_spec_digest": _sha_json(request),
        "sub_user": sub_user,
        "concurrency": 1,
        "total_cents": 300,
        "total_cny": "3.00",
        "estimated_total_cents": 300,
        "estimated_total_cny": "3.00",
        "max_total_cents": max_total_cents,
        "max_total_cny": bridge._cents_to_cny(max_total_cents),
        "actual_charge_may_differ_from_estimate": True,
        "quoted_at": _utc((started_epoch - 20) * 1000),
        "expires_at": _utc(quote_expires_ms),
        "jobs": [qjob],
    }
    quote_digest = _sha_json(quote)
    auth_record = {
        "authorization_id": "auth-0123456789abcdef01234567",
        "team_id": TEAM,
        "batch_id": BATCH,
        "quote_digest": quote_digest,
        "batch_spec_digest": _sha_json(request),
        "operator": "operator",
        "authorized_at": authorized_at,
        "expires_at": _utc(auth_expires_ms),
        "status": auth_status,
        "consumed_at": started_at if auth_status == "consumed" else None,
        "invalidated_at": auth_invalidated_at,
        "invalidated_reason": auth_invalidated_reason,
        "concurrency": 1,
        "total_cents": 300,
        "max_total_cents": max_total_cents,
        "job_caps": [
            {
                "job_id": JOB,
                "max_hourly_cents": max_hourly_cents,
                "duration_hours": duration_hours,
                "max_total_cents": max_total_cents,
            }
        ],
        "estimate_variance_acknowledged": True,
        "job_ids": [JOB],
    }
    auth_envelope = {"schema_version": 1, "authorization_digest": _sha_json(auth_record), "authorization": auth_record}
    plan = bridge._build_once_plan(
        state={
            "team_id": TEAM,
            "batch_id": BATCH,
            "spec_digest": _sha_json(request),
            "sub_user": sub_user,
        },
        quote_digest=quote_digest,
        quote_job=qjob,
        spec_job=spec_job,
        auth=auth_record,
        authorization_digest=auth_envelope["authorization_digest"],
        authorization_expires_epoch_ms=auth_expires_ms,
        quote_expires_epoch_ms=quote_expires_ms,
        deadline_epoch_ms=plan_deadline_ms,
        created_at=started_at,
    )
    job_key = bridge._job_key(JOB)
    batch_key = bridge._batch_key(TEAM, BATCH)
    state_dir = tmp_path / "state"
    batch_dir = state_dir / "batches" / batch_key
    job_dir = batch_dir / "jobs" / job_key / "autodl"
    config = {
        "operation": "create",
        "sourceInstanceUuid": "",
        "copyDataDisk": True,
        "optimizeSparseFiles": True,
        "regionName": "westB",
        "gpuModel": "RTX 4090",
        "gpuCount": 1,
        "maxGpuHourlyCny": max_hourly_cents / 100,
        "maxDiskDailyCny": 0,
        "extraDataDiskGb": 0,
        "minGpuMemoryGb": 0,
        "minCpuCores": 0,
        "minMemoryGb": 0,
        "machineIds": [],
        "pollIntervalMs": 2000,
        "requestTimeoutMs": 15000,
        "createTimeoutMs": 30000,
        "imagePreference": "ubuntu",
        "baseImageUuid": "img-uuid-123",
        "subUser": sub_user,
    }
    _write_json(job_dir / "config.json", config)
    _write_json(job_dir / "account.json", {"subUser": sub_user})
    _write_json(batch_dir / "quotes" / f"{quote_digest}.json", {"schema_version": 1, "quote_digest": quote_digest, "quote": quote})
    _write_json(batch_dir / "authorization.json", auth_envelope)
    _write_json(batch_dir / "attempts" / f"{job_key}.json", plan)
    order = {
        "status": order_status,
        "operation": "create",
        "sourceInstanceUuid": "",
        "copyDataDisk": False,
        "optimizeSparseFiles": False,
        "attempt": ATTEMPT,
        "name": f"autodl-new-{ATTEMPT[:8]}",
        "machineId": order_machine,
        "region": order_region,
        "imageUuid": "img-uuid-123",
        "extraDataDiskGb": 0,
        "quote": {"gpuHourlyCny": float(hourly_price_cny), "diskDailyCny": 0},
        "createdAt": _iso_ms(created_ms),
        "instanceUuid": order_instance,
        "acceptedAt": _iso_ms(accepted_ms),
        "secret": "fake-secret-must-not-leak",
    }
    _write_json(job_dir / "state.json", order)
    state = {
        "schema_version": 1,
        "team_id": TEAM,
        "batch_id": BATCH,
        "batch_key": batch_key,
        "sub_user": sub_user,
        "spec": request,
        "spec_digest": _sha_json(request),
        "status": batch_status,
        "latest_quote_digest": quote_digest,
        "active_authorization_id": auth_record["authorization_id"],
        "active_authorization_digest": auth_envelope["authorization_digest"],
        "jobs": [
            {
                "job_id": JOB,
                "job_key": job_key,
                "job_directory": f"jobs/{job_key}/autodl",
                "experiment_spec_summary": SPEC_HASH,
                "initialized": True,
                "status": job_status,
                "quote_digest": quote_digest,
                "pid": None,
                "mode": "buy",
                "started_at": started_at,
                "error_code": "",
            }
        ],
        "created_at": _utc((started_epoch - 60) * 1000),
        "updated_at": started_at,
    }
    _write_json(batch_dir / "state.json", state)

    ssh_config = tmp_path / "ssh-target.json"
    identity = tmp_path / "fake-key"
    known = tmp_path / "fake-known-hosts"
    identity.write_text("fake key\n", encoding="utf-8")
    known.write_text("fake host\n", encoding="utf-8")
    _write_json(
        ssh_config,
        {
            "host": "10.0.0.5",
            "port": 22,
            "user": "root",
            "identity_file": str(identity),
            "known_hosts": str(known),
        },
    )
    experiment = tmp_path / "experiment"
    experiment.mkdir()
    (experiment / "run_dawn.py").write_text("# fake experiment\n", encoding="utf-8")
    adapter = tmp_path / "adapter"
    runtime = tmp_path / "runtime"
    adapter.mkdir()
    runtime.mkdir()
    return {
        "stateDir": state_dir,
        "batchDir": batch_dir,
        "orderPath": job_dir / "state.json",
        "order": order,
        "sshConfig": ssh_config,
        "experimentDir": experiment,
        "adapterDir": adapter,
        "runtimeDir": runtime,
        "quoteDigest": quote_digest,
        "createdMs": created_ms,
        "deadlineMs": created_ms + duration_hours * 3_600_000,
        "hourlyMills": int(float(hourly_price_cny) * 1000),
        "maxTotalCents": max_total_cents,
    }


def _verify_batch(tmp_path: Path, *, sub_user: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    batch = _make_batch(tmp_path, sub_user=sub_user)
    verified = scheduler.verify_order_and_build_binding(
        state_dir=batch["stateDir"],
        team_id=TEAM,
        batch_id=BATCH,
        job_id=JOB,
        now_ms=int(time.time() * 1000),
    )
    return batch, verified


def test_scheduler_rebuilds_and_accepts_bound_sub_user_plan_without_changing_main_plan(tmp_path: Path) -> None:
    main_dir = tmp_path / "main"
    sub_dir = tmp_path / "sub"
    main_dir.mkdir()
    sub_dir.mkdir()
    main_batch, main_verified = _verify_batch(main_dir, sub_user=False)
    sub_batch, sub_verified = _verify_batch(sub_dir, sub_user=True)

    main_plan = json.loads(Path(main_verified["planPath"]).read_text(encoding="utf-8"))
    sub_plan = json.loads(Path(sub_verified["planPath"]).read_text(encoding="utf-8"))
    assert "sub_user" not in main_plan
    assert sub_plan["sub_user"] is True
    assert set(sub_plan) == set(main_plan) | {"sub_user"}
    assert sub_plan["max_total_cents"] == main_plan["max_total_cents"] == sub_batch["maxTotalCents"]
    assert main_verified["binding"]["maxTotalCents"] == main_batch["maxTotalCents"]
    assert sub_verified["binding"]["maxTotalCents"] == sub_batch["maxTotalCents"]
    assert sub_batch["quoteDigest"] == sub_verified["binding"]["quoteDigest"]


@pytest.mark.parametrize("sub_user", [False, True], ids=["main", "sub_user"])
def test_scheduler_rejects_quote_state_account_mode_mismatch(tmp_path: Path, sub_user: bool) -> None:
    batch = _make_batch(tmp_path, sub_user=sub_user)
    state_path = batch["batchDir"] / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["sub_user"] = not sub_user
    _write_json(state_path, state)

    with pytest.raises(scheduler.SchedulerError) as exc:
        scheduler.verify_order_and_build_binding(
            state_dir=batch["stateDir"],
            team_id=TEAM,
            batch_id=BATCH,
            job_id=JOB,
            now_ms=int(time.time() * 1000),
        )
    assert exc.value.code == "quote_invalid"
    assert exc.value.detail == "quote_account_mismatch"


@pytest.mark.parametrize(
    ("case", "expected_detail"),
    [
        ("missing", "schema_invalid"),
        ("false", "plan_account_mismatch"),
        ("budget_tamper", "plan_mismatch"),
        ("main_with_sub_user_field", "schema_invalid"),
    ],
)
def test_scheduler_rejects_missing_flipped_or_tampered_plan_modes(
    tmp_path: Path, case: str, expected_detail: str
) -> None:
    sub_user = case != "main_with_sub_user_field"
    batch = _make_batch(tmp_path, sub_user=sub_user)
    plan_path = batch["batchDir"] / "attempts" / f"{bridge._job_key(JOB)}.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if case == "missing":
        plan.pop("sub_user")
    elif case == "false":
        plan["sub_user"] = False
    elif case == "budget_tamper":
        plan["max_total_cents"] += 1
    else:
        plan["sub_user"] = False
    _write_json(plan_path, plan)

    with pytest.raises(scheduler.SchedulerError) as exc:
        scheduler.verify_order_and_build_binding(
            state_dir=batch["stateDir"],
            team_id=TEAM,
            batch_id=BATCH,
            job_id=JOB,
            now_ms=int(time.time() * 1000),
        )
    assert exc.value.code == "plan_invalid"
    assert exc.value.detail == expected_detail


@pytest.mark.parametrize(
    ("sub_user", "case", "expected_detail"),
    [
        (True, "config_false", "current_job_config_differs_from_approved_spec"),
        (True, "config_missing", "config_file_unavailable"),
        (True, "account_false", "account_mode_mismatch"),
        (True, "account_missing", "account_file_unavailable"),
        (True, "account_extra", "account_schema_mismatch"),
        (False, "config_true", "current_job_config_differs_from_approved_spec"),
        (False, "account_true", "account_mode_mismatch"),
    ],
)
def test_scheduler_rejects_job_config_or_account_cross_mode_and_missing_files(
    tmp_path: Path, sub_user: bool, case: str, expected_detail: str
) -> None:
    batch = _make_batch(tmp_path, sub_user=sub_user)
    job_dir = batch["orderPath"].parent
    config_path = job_dir / "config.json"
    account_path = job_dir / "account.json"
    if case in {"config_false", "config_true"}:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["subUser"] = case == "config_true"
        _write_json(config_path, config)
    elif case == "config_missing":
        config_path.unlink()
    elif case in {"account_false", "account_true"}:
        _write_json(account_path, {"subUser": case == "account_true"})
    elif case == "account_missing":
        account_path.unlink()
    else:
        _write_json(account_path, {"subUser": True, "extra": 1})

    with pytest.raises(scheduler.SchedulerError) as exc:
        scheduler.verify_order_and_build_binding(
            state_dir=batch["stateDir"],
            team_id=TEAM,
            batch_id=BATCH,
            job_id=JOB,
            now_ms=int(time.time() * 1000),
        )
    assert exc.value.code == "binding_invalid"
    assert exc.value.detail == expected_detail


POWER_SCRIPT = r'''
import hashlib, json, os, sys, time
from pathlib import Path

def canonical(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
def sha(v):
    return hashlib.sha256(canonical(v).encode()).hexdigest()
def log(entry):
    p = os.environ.get('FAKE_LOG')
    if p:
        with open(p, 'a', encoding='utf-8') as h:
            h.write(json.dumps(entry, sort_keys=True) + '\n')

action = sys.argv[1]
opts = dict(zip(sys.argv[2::2], sys.argv[3::2]))
binding = json.loads(Path(opts['--binding']).read_text(encoding='utf-8'))
order = json.loads(Path(opts['--order']).read_text(encoding='utf-8'))
msg = {'tool': 'power', 'action': action, 'channel': os.environ.get('AUTODL_BROWSER_CHANNEL'),
       'binding': opts['--binding'], 'order': opts['--order'], 'adapter': opts['--adapter-dir'],
       'runtime': opts['--runtime-dir'], 'argv0': Path(sys.argv[0]).name}
log(msg)
mode = os.environ.get('FAKE_POWER_MODE', 'ok')
now = int(time.time() * 1000)

def shutdown_receipt():
    basis = os.environ.get('FAKE_POWER_STOP_BASIS', 'platform_reported')
    if basis == 'first_observed_upper_bound':
        stopped = min(max(binding['startedAtMs'] + 1, now), binding['deadlineMs'])
        observed = max(now, stopped)
    else:
        stopped = max(binding['startedAtMs'] + 1, now - 1000)
        stopped = min(stopped, binding['deadlineMs'])
        observed = max(now, stopped)
    return {'instanceUuid': binding['instanceUuid'], 'machineId': binding['machineId'],
            'status': 'shutdown', 'stoppedAtMs': stopped, 'observedAtMs': observed,
            'sourceSha256': 'b' * 64, 'stoppedAtBasis': basis}

if action == 'arm':
    if mode == 'arm_fail':
        print(json.dumps({'ok': False, 'status': 'blocked', 'error': {'code': 'arm_unconfirmed'}}))
        raise SystemExit(3)
    if mode == 'arm_already_stopped':
        print(json.dumps(shutdown_receipt()))
        raise SystemExit(0)
    if mode == 'arm_bad_host':
        scheduled = (binding['deadlineMs'] // 60000) * 60000
        print(json.dumps({'status': 'armed', 'instanceUuid': binding['instanceUuid'],
                          'machineId': binding['machineId'], 'deadlineMs': binding['deadlineMs'],
                          'scheduledForMs': scheduled, 'observedAtMs': now,
                          'sourceSha256': 'a' * 64, 'hostNumber': 'invalid'}))
        raise SystemExit(0)
    scheduled = (binding['deadlineMs'] // 60000) * 60000
    if scheduled <= now + 1000:
        print(json.dumps({'ok': False, 'status': 'blocked', 'error': {'code': 'deadline_not_armable'}}))
        raise SystemExit(3)
    print(json.dumps({'status': 'armed', 'instanceUuid': binding['instanceUuid'],
                      'machineId': binding['machineId'], 'deadlineMs': binding['deadlineMs'],
                      'scheduledForMs': scheduled, 'observedAtMs': now,
                      'sourceSha256': 'a' * 64, 'hostNumber': '1234机'}))
    raise SystemExit(0)
if action == 'stop':
    if mode in ('stop_fail_uncertain', 'stop_fail_status_shutdown'):
        print(json.dumps({'ok': False, 'status': 'blocked', 'error': {'code': 'shutdown_button_invalid'}}))
        raise SystemExit(3)
    print(json.dumps(shutdown_receipt()))
    raise SystemExit(0)
if action == 'status':
    if mode == 'stop_fail_uncertain':
        print(json.dumps({'ok': False, 'status': 'blocked', 'error': {'code': 'instance_read_failed'}}))
        raise SystemExit(3)
    print(json.dumps(shutdown_receipt()))
    raise SystemExit(0)
raise SystemExit(2)
'''


CLIENT_SCRIPT = r'''
import hashlib, json, os, sys, time
from pathlib import Path

def canonical(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
def sha(v):
    return hashlib.sha256(canonical(v).encode()).hexdigest()
def log(entry):
    p = os.environ.get('FAKE_LOG')
    if p:
        with open(p, 'a', encoding='utf-8') as h:
            h.write(json.dumps(entry, sort_keys=True) + '\n')
def emit(obj):
    print(json.dumps(obj, sort_keys=True))

cmd = sys.argv[1]
opts = dict(zip(sys.argv[2::2], sys.argv[3::2]))
work = Path(opts['--work-dir'])
msg = {'tool': 'client', 'command': cmd, 'workDir': str(work), 'port': opts.get('--port')}
for k in ('--out', '--claimed-file', '--report-file', '--receipt-file', '--cost-cents', '--stop-file', '--done-file', '--timeout', '--team-id', '--job-id', '--spec-hash', '--quote-digest'):
    if k in opts:
        msg[k.lstrip('-')] = opts[k]
log(msg)
mode = os.environ.get('FAKE_CLIENT_MODE', 'ok')

if cmd == 'claim':
    if mode == 'claim_fail':
        emit({'ok': False, 'error': {'code': 'http_409'}})
        raise SystemExit(2)
    out = work / opts['--out']
    if out.exists():
        emit({'ok': False, 'error': {'code': 'file_exists'}})
        raise SystemExit(2)
    spec = json.loads(Path(os.environ['FAKE_SPEC_FILE']).read_text(encoding='utf-8'))
    if sha(spec) != opts['--spec-hash']:
        emit({'ok': False, 'error': {'code': 'claim_mismatch'}})
        raise SystemExit(2)
    now = int(time.time() * 1000)
    counter_path = work / '.fake-claim-counter'
    count = int(counter_path.read_text()) if counter_path.exists() else 0
    count += 1
    counter_path.write_text(str(count))
    data = {'teamId': opts['--team-id'], 'jobId': opts['--job-id'], 'spec': spec,
            'specHash': sha(spec), 'status': 'running',
            'workerId': 'msa2-autodl-' + opts['--quote-digest'],
            'leaseId': 'lease-' + str(count) + '-0123456789abcdef',
            'fencingEpoch': count, 'leaseExpiresAtMs': now + 120000,
            'leaseExpiresAt': '2030-01-01T00:02:00Z', 'leaseExpiresAtIso': '2030-01-01T00:02:00Z'}
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(out, flags, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as h:
        json.dump(data, h)
    emit({'ok': True, 'command': 'claim', 'teamId': opts['--team-id'], 'jobId': opts['--job-id'],
          'workerId': data['workerId'], 'status': 'running', 'specHash': data['specHash'],
          'fencingEpoch': count, 'file': opts['--out']})
    raise SystemExit(0)

if cmd == 'keepalive':
    work_path = work / opts['--claimed-file']
    if not work_path.is_file():
        emit({'ok': False, 'error': {'code': 'claimed_invalid'}})
        raise SystemExit(2)
    stop = work / opts['--stop-file']
    done = work / opts['--done-file']
    log({'tool': 'client', 'event': 'keepalive_started', 'stopFile': str(stop), 'doneFile': str(done)})
    if mode == 'lease_lost':
        time.sleep(0.6)
        stop.write_text('lease_lost\n', encoding='utf-8')
        emit({'ok': False, 'error': {'code': 'lease_lost'}})
        raise SystemExit(4)
    deadline = time.monotonic() + float(opts['--timeout'])
    while time.monotonic() < deadline:
        if done.exists():
            emit({'ok': True, 'command': 'keepalive', 'status': 'done', 'heartbeatCount': 1})
            raise SystemExit(0)
        if stop.exists():
            emit({'ok': False, 'error': {'code': 'stop_present'}})
            raise SystemExit(4)
        time.sleep(0.02)
    stop.write_text('keepalive_timeout\n', encoding='utf-8')
    emit({'ok': False, 'error': {'code': 'keepalive_timeout'}})
    raise SystemExit(3)

if cmd == 'submit':
    if mode == 'submit_fail':
        emit({'ok': False, 'error': {'code': 'http_503'}})
        raise SystemExit(2)
    receipt_path = work / opts['--receipt-file']
    report_path = work / opts['--report-file']
    receipt_bytes = receipt_path.read_bytes()
    report = json.loads(report_path.read_text(encoding='utf-8'))
    receipt = json.loads(receipt_bytes)
    emit({'ok': True, 'command': 'submit', 'teamId': os.environ['FAKE_SUBMIT_TEAM'],
          'jobId': os.environ['FAKE_SUBMIT_JOB'], 'status': 'succeeded',
          'costCents': int(opts['--cost-cents']),
          'shutdownReceiptHash': hashlib.sha256(receipt_bytes).hexdigest(),
          'checkpointHash': report['checkpointHash'], 'logHash': report['logHash']})
    raise SystemExit(0)
raise SystemExit(2)
'''


TRANSPORT_MODULE = r'''
import hashlib, json, os, time
from pathlib import Path

class ResearchTransportError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code

class ResearchTransportCancelled(ResearchTransportError):
    pass

def log(entry):
    p = os.environ.get('FAKE_LOG')
    if p:
        with open(p, 'a', encoding='utf-8') as h:
            h.write(json.dumps(entry, sort_keys=True) + '\n')

def run_remote(*, target, claimed_file, experiment_dir, output_dir, stop_file, max_seconds):
    claimed = json.loads(Path(claimed_file).read_text(encoding='utf-8'))
    log({'tool': 'transport', 'event': 'start', 'maxSeconds': max_seconds,
         'stopFile': str(stop_file), 'claimedFile': str(claimed_file),
         'outputDir': str(output_dir), 'target': target})
    mode = os.environ.get('FAKE_TRANSPORT_MODE', 'ok')
    if mode in ('wait_stop', 'slow'):
        deadline = time.monotonic() + min(8.0, float(max_seconds) + 2.0)
        while not Path(stop_file).exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        if mode == 'wait_stop' or Path(stop_file).exists():
            log({'tool': 'transport', 'event': 'stop_observed', 'stopExists': Path(stop_file).exists()})
            raise ResearchTransportCancelled('cancelled')
    if mode == 'fail':
        log({'tool': 'transport', 'event': 'failed'})
        raise ResearchTransportError('failed')
    if mode == 'cancel':
        log({'tool': 'transport', 'event': 'cancelled'})
        raise ResearchTransportCancelled('cancelled')
    output_dir = Path(output_dir)
    output_dir.mkdir(mode=0o700)
    (output_dir / 'result').mkdir(mode=0o700)
    checkpoint = b'fake-checkpoint-bytes'
    log_bytes = b'fake execution log\n'
    (output_dir / 'result' / 'checkpoint.pt').write_bytes(checkpoint)
    (output_dir / 'execution.log').write_bytes(log_bytes)
    quote = claimed['workerId'].split('msa2-autodl-', 1)[1]
    report = {'specHash': claimed['specHash'], 'quoteDigest': quote,
              'checkpointHash': hashlib.sha256(checkpoint).hexdigest(),
              'logHash': hashlib.sha256(log_bytes).hexdigest(),
              'metrics': {'loss': 1.25}}
    (output_dir / 'report.json').write_text(json.dumps(report, sort_keys=True) + '\n', encoding='utf-8')
    log({'tool': 'transport', 'event': 'done', 'report': report})
    return report
'''


BILLING_MODULE = r'''
import hashlib, json, os

class SettlementError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code

def canonical(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
def sha(v):
    return hashlib.sha256(canonical(v).encode()).hexdigest()

def verify_settlement(*, binding, shutdown, statement):
    mode = os.environ.get('FAKE_BILLING_MODE', 'ok')
    if mode == 'reject':
        raise SettlementError('billing_gap')
    top = {'schemaVersion', 'currency', 'amountUnit', 'instanceUuid', 'machineId',
           'periodStartMs', 'periodEndMs', 'status', 'sourceSha256', 'items'}
    if set(statement) != top or statement['status'] != 'settled' or statement['currency'] != 'CNY' or statement['amountUnit'] != 'milliCNY':
        raise SettlementError('invalid_statement')
    if statement['instanceUuid'] != binding['instanceUuid'] or statement['machineId'] != binding['machineId']:
        raise SettlementError('statement_mismatch')
    if statement['periodStartMs'] > binding['startedAtMs'] or statement['periodEndMs'] < shutdown['stoppedAtMs']:
        raise SettlementError('statement_period_incomplete')
    total = 0
    for item in statement['items']:
        if set(item) != {'itemId', 'instanceUuid', 'machineId', 'feeType', 'billingStartMs', 'billingEndMs', 'amountMills'}:
            raise SettlementError('invalid_statement')
        if item['feeType'] != 'gpu_rental' or item['instanceUuid'] != binding['instanceUuid'] or item['machineId'] != binding['machineId']:
            raise SettlementError('statement_mismatch')
        total += item['amountMills']
    if total * 3600000 > binding['hourlyMills'] * (shutdown['stoppedAtMs'] - binding['startedAtMs']):
        raise SettlementError('rate_limit_exceeded')
    if total > binding['maxTotalCents'] * 10:
        raise SettlementError('total_limit_exceeded')
    result = {'schemaVersion': 1, 'ok': True, 'verified': True,
              'jobId': binding['jobId'], 'teamId': binding['teamId'],
              'specHash': binding['specHash'], 'quoteDigest': binding['quoteDigest'],
              'instanceUuid': binding['instanceUuid'], 'machineId': binding['machineId'],
              'costCents': (total + 5) // 10, 'costMills': total, 'rounding': 'ROUND_HALF_UP',
              'currency': 'CNY', 'amountUnit': 'milliCNY',
              'bindingSha256': sha(binding), 'shutdownSha256': sha(shutdown),
              'statementSha256': sha(statement)}
    if mode == 'bad_receipt':
        result['statementSha256'] = '0' * 64
    return result
'''


@pytest.fixture()
def fake_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    power = tmp_path / "fake_power.py"
    client = tmp_path / "fake_client.py"
    transport = tmp_path / "fake_transport.py"
    billing = tmp_path / "fake_billing.py"
    power.write_text(POWER_SCRIPT, encoding="utf-8")
    client.write_text(CLIENT_SCRIPT, encoding="utf-8")
    transport.write_text(TRANSPORT_MODULE, encoding="utf-8")
    billing.write_text(BILLING_MODULE, encoding="utf-8")
    spec_file = tmp_path / "fake_spec.json"
    _write_json(spec_file, SPEC_OBJECT)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_SPEC_FILE", str(spec_file))
    monkeypatch.setenv("FAKE_SUBMIT_TEAM", TEAM)
    monkeypatch.setenv("FAKE_SUBMIT_JOB", JOB)
    monkeypatch.delenv("FAKE_POWER_MODE", raising=False)
    monkeypatch.delenv("FAKE_POWER_STOP_BASIS", raising=False)
    monkeypatch.delenv("FAKE_CLIENT_MODE", raising=False)
    monkeypatch.delenv("FAKE_TRANSPORT_MODE", raising=False)
    monkeypatch.delenv("FAKE_BILLING_MODE", raising=False)
    if os.name == "posix":
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        wrapper = bin_dir / "xvfb-run"
        wrapper.write_text('#!/bin/sh\nshift\nexec "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)
        monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    return {"power": power, "client": client, "transport": transport, "billing": billing, "log": log}


def _calls(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _base_args(tmp_path: Path, batch: dict[str, Any], fake: dict[str, Path], *, max_seconds: int = 60, reserve: int = 120) -> list[str]:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    if os.name == "posix":
        work.chmod(0o700)
    return [
        "run",
        "--work-dir", str(work),
        "--state-dir", str(batch["stateDir"]),
        "--team-id", TEAM,
        "--batch-id", BATCH,
        "--job-id", JOB,
        "--ssh-config", str(batch["sshConfig"]),
        "--experiment-dir", str(batch["experimentDir"]),
        "--max-seconds", str(max_seconds),
        "--port", "18443",
        "--adapter-dir", str(batch["adapterDir"]),
        "--runtime-dir", str(batch["runtimeDir"]),
        "--shutdown-reserve-seconds", str(reserve),
        "--transport-module", str(fake["transport"]),
        "--power-script", str(fake["power"]),
        "--node", sys.executable,
        "--client-script", str(fake["client"]),
        "--keepalive-interval", "0.2",
        "--http-timeout", "2",
        "--power-timeout-seconds", "10",
    ]


def _run_cli(argv: list[str], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[int, dict[str, Any]]:
    returncode = scheduler.main(argv)
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert lines, captured.out + captured.err
    return returncode, json.loads(lines[-1])


def _statement(batch: dict[str, Any], binding: dict[str, Any], shutdown: dict[str, Any], raw: bytes, *, amount_mills: int = 500) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "currency": "CNY",
        "amountUnit": "milliCNY",
        "instanceUuid": binding["instanceUuid"],
        "machineId": binding["machineId"],
        "periodStartMs": binding["startedAtMs"],
        "periodEndMs": shutdown["stoppedAtMs"],
        "status": "settled",
        "sourceSha256": hashlib.sha256(raw).hexdigest(),
        "items": [
            {
                "itemId": "settled-line-1",
                "instanceUuid": binding["instanceUuid"],
                "machineId": binding["machineId"],
                "feeType": "gpu_rental",
                "billingStartMs": binding["startedAtMs"],
                "billingEndMs": shutdown["stoppedAtMs"],
                "amountMills": amount_mills,
            }
        ],
    }


def _settle_files(tmp_path: Path, work: Path, *, amount_mills: int = 500, raw: bytes = b"raw-settled-export\n") -> tuple[Path, Path, bytes, dict[str, Any]]:
    binding = json.loads((work / "binding.json").read_text(encoding="utf-8"))
    shutdown = json.loads((work / "shutdown.json").read_text(encoding="utf-8"))
    statement = _statement(tmp_path, binding, shutdown, raw, amount_mills=amount_mills)
    statement_path = tmp_path / "statement.json"
    source_path = tmp_path / "statement-source.bin"
    _write_json(statement_path, statement)
    source_path.write_bytes(raw)
    return statement_path, source_path, raw, statement


def _billing_window_statement(
    binding: dict[str, Any],
    shutdown: dict[str, Any],
    raw: bytes,
    *,
    billing_start_ms: int,
    billing_end_ms: int,
    amount_mills: int = 500,
    period_start_ms: int | None = None,
    period_end_ms: int | None = None,
    status: str = "settled",
) -> dict[str, Any]:
    statement = _statement(
        None,  # type: ignore[arg-type]
        binding,
        shutdown,
        raw,
        amount_mills=amount_mills,
    )
    statement["periodStartMs"] = binding["startedAtMs"] if period_start_ms is None else period_start_ms
    statement["periodEndMs"] = shutdown["observedAtMs"] if period_end_ms is None else period_end_ms
    statement["status"] = status
    statement["items"] = [
        {
            "itemId": "settled-line-1",
            "instanceUuid": binding["instanceUuid"],
            "machineId": binding["machineId"],
            "feeType": "gpu_rental",
            "billingStartMs": billing_start_ms,
            "billingEndMs": billing_end_ms,
            "amountMills": amount_mills,
        }
    ]
    return statement


def _actual_billing_bounds(binding: dict[str, Any], shutdown: dict[str, Any]) -> tuple[int, int]:
    billing_start = binding["startedAtMs"] + 60_000
    billing_end = shutdown["observedAtMs"] - 5_000
    assert billing_start < billing_end
    return billing_start, billing_end


def _write_billing_window(
    path: Path,
    *,
    binding: dict[str, Any],
    statement: dict[str, Any],
    raw: bytes,
    billing_start_ms: int,
    billing_end_ms: int,
    statement_sha256: str | None = None,
    statement_source_sha256: str | None = None,
    instance_uuid: str | None = None,
    machine_id: str | None = None,
) -> Path:
    window = {
        "schemaVersion": 1,
        "kind": scheduler.BILLING_WINDOW_KIND,
        "instanceUuid": binding["instanceUuid"] if instance_uuid is None else instance_uuid,
        "machineId": binding["machineId"] if machine_id is None else machine_id,
        "billingStartMs": billing_start_ms,
        "billingEndMs": billing_end_ms,
        "statementSha256": _sha_json(statement) if statement_sha256 is None else statement_sha256,
        "statementSourceSha256": (
            hashlib.sha256(raw).hexdigest() if statement_source_sha256 is None else statement_source_sha256
        ),
    }
    _write_json(path, window)
    return path


def _settle_args(
    tmp_path: Path,
    batch: dict[str, Any],
    fake: dict[str, Path],
    statement_path: Path,
    source_path: Path,
    *,
    billing_window: Path | None = None,
    billing_module: Path | None = None,
) -> list[str]:
    options = [
        "settle",
        "--work-dir", str(tmp_path / "work"),
        "--port", "18443",
        "--statement", str(statement_path),
        "--statement-source", str(source_path),
        "--billing-module", str(billing_module or fake["billing"]),
        "--client-script", str(fake["client"]),
        "--http-timeout", "2",
    ]
    if billing_window is not None:
        options += ["--billing-window", str(billing_window)]
    return options


def test_run_success_arms_before_claim_and_always_stops(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    batch = _make_batch(tmp_path)
    argv = _base_args(tmp_path, batch, fake_runtime)
    code, payload = _run_cli(argv, capsys, monkeypatch)
    assert code == 0, payload
    assert payload["ok"] is True and payload["status"] == "completed"
    assert payload["powerState"] == "shutdown" and payload["shutdownConfirmed"] is True
    work = tmp_path / "work"
    binding = json.loads((work / "binding.json").read_text(encoding="utf-8"))
    assert binding == {
        "jobId": JOB,
        "teamId": TEAM,
        "specHash": SPEC_HASH,
        "quoteDigest": batch["quoteDigest"],
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "startedAtMs": batch["createdMs"],
        "deadlineMs": batch["deadlineMs"],
        "hourlyMills": 1500,
        "maxTotalCents": batch["maxTotalCents"],
    }
    shutdown = json.loads((work / "shutdown.json").read_text(encoding="utf-8"))
    assert set(shutdown) == {"instanceUuid", "machineId", "status", "stoppedAtMs", "observedAtMs", "sourceSha256"}
    assert shutdown["status"] == "shutdown"
    calls = _calls(fake_runtime["log"])
    kinds = [(item["tool"], item.get("action") or item.get("command") or item.get("event")) for item in calls]
    assert ("power", "arm") in kinds
    assert kinds.index(("power", "arm")) < kinds.index(("client", "claim"))
    assert kinds.index(("client", "claim")) < kinds.index(("transport", "start"))
    assert kinds.index(("transport", "done")) < kinds.index(("power", "stop")) < kinds.index(("power", "status"))
    power_calls = [item for item in calls if item["tool"] == "power"]
    assert all(item["channel"] == "chrome" for item in power_calls)
    assert all(Path(item["order"]) == work / "power-order.json" for item in power_calls)
    power_order = json.loads((work / "power-order.json").read_text(encoding="utf-8"))
    assert "secret" not in power_order
    transport_call = next(item for item in calls if item["tool"] == "transport" and item.get("event") == "start")
    reserve_ms = 120 * 1000
    reserved_shutdown_at = binding["deadlineMs"] - reserve_ms
    assert transport_call["maxSeconds"] == 60
    assert transport_call["maxSeconds"] * 1000 + 2000 <= reserved_shutdown_at - json.loads((work / "run-state.json").read_text(encoding="utf-8"))["startedAtMs"]
    keepalive_start = next(item for item in calls if item.get("event") == "keepalive_started")
    assert Path(keepalive_start["stopFile"]) == Path(transport_call["stopFile"]) == work / "stop.flag"
    state = json.loads((work / "run-state.json").read_text(encoding="utf-8"))
    assert state["phase"] == "finished" and state["ok"] is True
    assert state["arm"]["status"] == "armed" and state["arm"]["deadlineMs"] == binding["deadlineMs"]
    assert state["arm"]["hostNumber"] == "1234机"
    assert state["transport"]["reportSha256"] == hashlib.sha256((work / "output" / "report.json").read_bytes()).hexdigest()
    assert "fake-secret-must-not-leak" not in json.dumps(payload)
    assert "fake-secret-must-not-leak" not in (work / "binding.json").read_text(encoding="utf-8")
    assert "fake-secret-must-not-leak" not in (work / "run-state.json").read_text(encoding="utf-8")
    assert "fake-secret-must-not-leak" not in (work / "power-order.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["fail", "cancel"])
def test_remote_failure_and_cancel_still_shutdown_and_cannot_settle(mode: str, tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_TRANSPORT_MODE", mode)
    batch = _make_batch(tmp_path)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code != 0 and payload["ok"] is False
    assert payload["powerState"] == "shutdown" and payload["shutdownConfirmed"] is True
    assert payload["experiment"] == ("cancelled" if mode == "cancel" else "failed")
    calls = _calls(fake_runtime["log"])
    shut_index = next(i for i, item in enumerate(calls) if item["tool"] == "power" and item.get("action") == "stop")
    event_index = next(i for i, item in enumerate(calls) if item["tool"] == "transport" and item.get("event") in {"failed", "cancelled"})
    assert event_index < shut_index
    assert (tmp_path / "work" / "shutdown.json").is_file()
    statement_path, source_path, _, _ = _settle_files(tmp_path, tmp_path / "work")
    before = len(calls)
    code2, payload2 = _run_cli(_settle_args(tmp_path, batch, fake_runtime, statement_path, source_path), capsys, monkeypatch)
    assert code2 != 0 and payload2["error"]["code"] == "run_not_successful"
    assert len(_calls(fake_runtime["log"])) == before


def test_arm_failure_immediately_stops_without_claim_or_transport(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_POWER_MODE", "arm_fail")
    batch = _make_batch(tmp_path)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code != 0 and payload["error"]["code"] == "arm_failed"
    assert payload["powerState"] == "shutdown" and payload["shutdownConfirmed"] is True
    calls = _calls(fake_runtime["log"])
    assert not any(item["tool"] == "client" for item in calls)
    assert not any(item["tool"] == "transport" for item in calls)
    assert [item.get("action") for item in calls if item["tool"] == "power"] == ["arm", "stop", "status"]


def test_arm_receipt_must_include_valid_host_number_and_evidence(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_POWER_MODE", "arm_bad_host")
    batch = _make_batch(tmp_path)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code != 0 and payload["error"] == {"code": "arm_failed", "detail": "host_number_invalid"}
    assert payload["powerState"] == "shutdown" and payload["shutdownConfirmed"] is True
    calls = _calls(fake_runtime["log"])
    assert [item.get("action") for item in calls if item["tool"] == "power"] == ["arm", "stop", "status"]


def test_stop_failure_with_status_readback_confirms_shutdown(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_POWER_MODE", "stop_fail_status_shutdown")
    batch = _make_batch(tmp_path)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code == 0 and payload["shutdownConfirmed"] is True and payload["powerState"] == "shutdown"
    state = json.loads((tmp_path / "work" / "run-state.json").read_text(encoding="utf-8"))
    assert state["stop"]["ok"] is False and state["readback"]["ok"] is True


def test_unconfirmed_shutdown_is_never_reported_as_stopped(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_POWER_MODE", "stop_fail_uncertain")
    batch = _make_batch(tmp_path)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code != 0 and payload["ok"] is False
    assert payload["powerState"] == "uncertain" and payload["shutdownConfirmed"] is False
    assert payload["status"] == "shutdown_uncertain"
    work = tmp_path / "work"
    state = json.loads((work / "run-state.json").read_text(encoding="utf-8"))
    assert state["shutdown"] is None and state["nextAction"] == "reconcile_shutdown"
    assert state["stop"]["ok"] is False and state["readback"]["ok"] is False
    assert not (work / "shutdown.json").exists()
    assert (work / "power-stop.json").is_file() and (work / "power-status.json").is_file()
    # Even a syntactically valid statement cannot be settled without readback.
    raw = b"raw-settled-export\n"
    fake_binding = json.loads((work / "binding.json").read_text(encoding="utf-8"))
    statement = _statement(tmp_path, fake_binding, {"stoppedAtMs": fake_binding["startedAtMs"] + 1000}, raw)
    _write_json(tmp_path / "statement.json", statement)
    (tmp_path / "statement-source.bin").write_bytes(raw)
    code2, payload2 = _run_cli(
        _settle_args(tmp_path, batch, fake_runtime, tmp_path / "statement.json", tmp_path / "statement-source.bin"),
        capsys, monkeypatch,
    )
    assert code2 != 0 and payload2["error"]["code"] == "run_not_successful"


def test_lease_loss_stop_signal_reaches_transport_and_still_shuts_down(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLIENT_MODE", "lease_lost")
    monkeypatch.setenv("FAKE_TRANSPORT_MODE", "wait_stop")
    batch = _make_batch(tmp_path)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code != 0 and payload["experiment"] == "cancelled"
    assert payload["powerState"] == "shutdown" and payload["shutdownConfirmed"] is True
    calls = _calls(fake_runtime["log"])
    observed = next(item for item in calls if item["tool"] == "transport" and item.get("event") == "stop_observed")
    assert observed["stopExists"] is True
    keepalive_start = next(item for item in calls if item.get("event") == "keepalive_started")
    transport_start = next(item for item in calls if item["tool"] == "transport" and item.get("event") == "start")
    assert keepalive_start["stopFile"] == transport_start["stopFile"]
    assert (tmp_path / "work" / "stop.flag").read_text(encoding="utf-8").strip() == "lease_lost"
    assert any(item["tool"] == "power" and item.get("action") == "stop" for item in calls)


def test_replay_run_is_rejected_without_any_platform_action(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    batch = _make_batch(tmp_path)
    argv = _base_args(tmp_path, batch, fake_runtime)
    code, _ = _run_cli(argv, capsys, monkeypatch)
    assert code == 0
    before = len(_calls(fake_runtime["log"]))
    state_before = (tmp_path / "work" / "run-state.json").read_bytes()
    code2, payload2 = _run_cli(argv, capsys, monkeypatch)
    assert code2 != 0 and payload2["error"]["code"] == "replay_rejected"
    assert len(_calls(fake_runtime["log"])) == before
    assert (tmp_path / "work" / "run-state.json").read_bytes() == state_before


def test_insufficient_time_rejects_run_but_stops_confirmed_rental(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    batch = _make_batch(tmp_path, duration_hours=1, age_seconds=3570)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime, max_seconds=60, reserve=120), capsys, monkeypatch)
    assert code != 0 and payload["error"]["code"] == "insufficient_time"
    assert payload["powerState"] == "shutdown" and payload["shutdownConfirmed"] is True
    calls = _calls(fake_runtime["log"])
    assert not any(item["tool"] == "client" for item in calls)
    assert not any(item["tool"] == "transport" for item in calls)
    assert [item.get("action") for item in calls if item["tool"] == "power"] == ["stop", "status"]


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"batch_status": "unknown"}, "order_not_confirmed"),
        ({"job_status": "blocked"}, "order_not_confirmed"),
        ({"auth_status": "active"}, "authorization_not_consumed"),
        ({"auth_invalidated_at": "2030-01-01T00:00:00Z", "auth_invalidated_reason": "manual"}, "authorization_not_consumed"),
        ({"order_status": "pending"}, "order_not_accepted"),
        ({"order_status": "confirmed"}, "order_not_accepted"),
        ({"order_machine": "othermachine"}, "order_binding_mismatch"),
        ({"quote_machine": "othermachine"}, "order_binding_mismatch"),
        ({"order_region": "westB"}, "order_binding_mismatch"),
        ({"order_instance": "othermachine-abc123def456"}, "order_binding_mismatch"),
    ],
)
def test_unconfirmed_or_unowned_order_is_rejected_before_any_power_or_client_call(
    overrides: dict[str, Any], expected: str, tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = _make_batch(tmp_path, **overrides)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code != 0
    assert payload["ok"] is False
    assert payload["error"]["code"] in {expected, "binding_invalid", "authorization_invalid", "quote_invalid"}
    assert _calls(fake_runtime["log"]) == []
    assert not (tmp_path / "work" / "binding.json").exists()


def test_settle_reclaims_same_quote_submits_full_receipt_and_never_replays(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    batch = _make_batch(tmp_path)
    code, _ = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code == 0
    work = tmp_path / "work"
    original_claim = (work / "claimed-run.json").read_bytes()
    statement_path, source_path, _, statement = _settle_files(tmp_path, work)
    # Simulate a billing wait longer than the 120 second lease: the original
    # lease is no longer usable, but settle must reclaim the same quote.
    time.sleep(0.05)
    settle_cmd = _settle_args(tmp_path, batch, fake_runtime, statement_path, source_path)
    code2, payload2 = _run_cli(settle_cmd, capsys, monkeypatch)
    assert code2 == 0, payload2
    assert payload2["status"] == "submitted" and payload2["costCents"] == 50
    calls = _calls(fake_runtime["log"])
    claims = [item for item in calls if item["tool"] == "client" and item.get("command") == "claim"]
    assert len(claims) == 2
    assert claims[0]["out"] == "claimed-run.json"
    assert claims[1]["out"] == "claimed-settle-1.json"
    for key in ("team-id", "job-id", "spec-hash", "quote-digest"):
        assert claims[0][key] == claims[1][key]
    submit = next(item for item in calls if item.get("command") == "submit")
    assert submit["claimed-file"] == "claimed-settle-1.json"
    assert submit["report-file"] == "output/report.json"
    assert submit["receipt-file"] == "settlement-receipt-1.json"
    assert submit["cost-cents"] == "50"
    assert len([
        item for item in calls
        if item["tool"] == "transport" and item.get("event") == "start"
    ]) == 1
    receipt = json.loads((work / "settlement-receipt-1.json").read_text(encoding="utf-8"))
    assert set(receipt) >= scheduler.SETTLE_REQUIRED_RECEIPT_KEYS
    assert receipt["costCents"] == 50 and receipt["costMills"] == 500
    assert receipt["statementSha256"] == _sha_json(statement)
    assert receipt["shutdownSha256"] == _sha_json(json.loads((work / "shutdown.json").read_text(encoding="utf-8")))
    state = json.loads((work / "settle-state.json").read_text(encoding="utf-8"))
    assert state["phase"] == "submitted" and state["submitted"] is True
    assert (work / "claimed-run.json").read_bytes() == original_claim
    # Second settle must not claim or submit again.
    before = len(calls)
    code3, payload3 = _run_cli(settle_cmd, capsys, monkeypatch)
    assert code3 != 0 and payload3["error"]["code"] == "replay_rejected"
    assert len(_calls(fake_runtime["log"])) == before


def test_settle_rejects_raw_source_hash_mismatch_and_manual_total_before_claim(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    batch = _make_batch(tmp_path)
    code, _ = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code == 0
    work = tmp_path / "work"
    statement_path, source_path, _, statement = _settle_files(tmp_path, work)
    source_path.write_bytes(b"tampered raw export\n")
    before = len(_calls(fake_runtime["log"]))
    code2, payload2 = _run_cli(_settle_args(tmp_path, batch, fake_runtime, statement_path, source_path), capsys, monkeypatch)
    assert code2 != 0 and payload2["error"]["code"] == "statement_source_hash_mismatch"
    assert len(_calls(fake_runtime["log"])) == before
    state = json.loads((work / "settle-state.json").read_text(encoding="utf-8"))
    assert state["submitAttempted"] is False and state["phase"] == "blocked"
    # A hand-entered total is retained in the statement file and rejected by
    # the strict verifier; no claim or submit happens.
    source_path.write_bytes(b"raw-settled-export\n")
    statement["totalCents"] = 1
    _write_json(statement_path, statement)
    code3, payload3 = _run_cli(_settle_args(tmp_path, batch, fake_runtime, statement_path, source_path), capsys, monkeypatch)
    assert code3 != 0 and payload3["error"]["code"] == "billing_rejected"
    assert len(_calls(fake_runtime["log"])) == before


def test_settle_billing_rejection_can_retry_with_new_attempt_without_rerun(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    batch = _make_batch(tmp_path)
    code, _ = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code == 0
    work = tmp_path / "work"
    statement_path, source_path, _, _ = _settle_files(tmp_path, work)
    monkeypatch.setenv("FAKE_BILLING_MODE", "reject")
    code2, payload2 = _run_cli(_settle_args(tmp_path, batch, fake_runtime, statement_path, source_path), capsys, monkeypatch)
    assert code2 != 0 and payload2["error"] == {"code": "billing_rejected", "detail": "billing_gap"}
    calls = _calls(fake_runtime["log"])
    assert not any(item.get("command") in {"claim"} and item.get("out") == "claimed-settle-1.json" for item in calls)
    assert not any(item.get("command") == "submit" for item in calls)
    monkeypatch.setenv("FAKE_BILLING_MODE", "bad_receipt")
    code3, payload3 = _run_cli(_settle_args(tmp_path, batch, fake_runtime, statement_path, source_path), capsys, monkeypatch)
    assert code3 != 0 and payload3["error"]["code"] == "billing_receipt_invalid"
    monkeypatch.delenv("FAKE_BILLING_MODE")
    code4, payload4 = _run_cli(_settle_args(tmp_path, batch, fake_runtime, statement_path, source_path), capsys, monkeypatch)
    assert code4 == 0, payload4
    assert payload4["claimFile"] == "claimed-settle-1.json"
    assert len([
        item for item in _calls(fake_runtime["log"])
        if item["tool"] == "transport" and item.get("event") == "start"
    ]) == 1


def test_settle_submit_failure_latches_uncertain_and_never_replays(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    batch = _make_batch(tmp_path)
    code, _ = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code == 0
    work = tmp_path / "work"
    statement_path, source_path, _, _ = _settle_files(tmp_path, work)
    monkeypatch.setenv("FAKE_CLIENT_MODE", "submit_fail")
    code2, payload2 = _run_cli(_settle_args(tmp_path, batch, fake_runtime, statement_path, source_path), capsys, monkeypatch)
    assert code2 != 0 and payload2["error"]["code"] == "submit_uncertain"
    state = json.loads((work / "settle-state.json").read_text(encoding="utf-8"))
    assert state["phase"] == "submit_uncertain" and state["submitAttempted"] is True
    calls_after = len(_calls(fake_runtime["log"]))
    monkeypatch.delenv("FAKE_CLIENT_MODE")
    code3, payload3 = _run_cli(_settle_args(tmp_path, batch, fake_runtime, statement_path, source_path), capsys, monkeypatch)
    assert code3 != 0 and payload3["error"]["code"] == "submit_uncertain_reconciliation_required"
    assert len(_calls(fake_runtime["log"])) == calls_after


def test_settle_billing_window_uses_trusted_actual_interval_and_preserves_originals(
    tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_POWER_STOP_BASIS", "first_observed_upper_bound")
    batch = _make_batch(tmp_path)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code == 0, payload
    work = tmp_path / "work"
    binding_path = work / "binding.json"
    shutdown_path = work / "shutdown.json"
    binding_bytes = binding_path.read_bytes()
    shutdown_bytes = shutdown_path.read_bytes()
    binding = json.loads(binding_bytes)
    shutdown = json.loads(shutdown_bytes)
    assert shutdown["stoppedAtMs"] == shutdown["observedAtMs"]
    assert json.loads((work / "run-state.json").read_text(encoding="utf-8"))["shutdownStoppedAtBasis"] == "first_observed_upper_bound"

    billing_start, billing_end = _actual_billing_bounds(binding, shutdown)
    raw = b"raw-settled-export\n"
    statement = _billing_window_statement(
        binding,
        shutdown,
        raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
    )
    statement_path = tmp_path / "statement.json"
    source_path = tmp_path / "statement-source.bin"
    _write_json(statement_path, statement)
    source_path.write_bytes(raw)
    window_path = _write_billing_window(
        tmp_path / "billing-window.json",
        binding=binding,
        statement=statement,
        raw=raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
    )
    window_bytes = window_path.read_bytes()

    settle_cmd = _settle_args(
        tmp_path,
        batch,
        fake_runtime,
        statement_path,
        source_path,
        billing_window=window_path,
        billing_module=scheduler._default_billing_module(),
    )
    code2, payload2 = _run_cli(settle_cmd, capsys, monkeypatch)
    assert code2 == 0, payload2
    assert payload2["status"] == "submitted" and payload2["costCents"] == 50
    assert binding_path.read_bytes() == binding_bytes
    assert shutdown_path.read_bytes() == shutdown_bytes

    verification_binding = json.loads((work / "verification-binding.json").read_text(encoding="utf-8"))
    verification_shutdown = json.loads((work / "verification-shutdown.json").read_text(encoding="utf-8"))
    assert verification_binding == {**binding, "startedAtMs": billing_start}
    assert verification_shutdown == {**shutdown, "stoppedAtMs": billing_end}

    receipt = json.loads((work / "settlement-receipt-1.json").read_text(encoding="utf-8"))
    assert (work / "verification-receipt.json").read_bytes() == (work / "settlement-receipt-1.json").read_bytes()
    audit = receipt["schedulerAudit"]
    assert audit["mode"] == "billing_window"
    assert audit["shutdownStoppedAtBasis"] == "first_observed_upper_bound"
    assert audit["originalBindingSha256"] == _sha_json(binding)
    assert audit["originalShutdownSha256"] == _sha_json(shutdown)
    assert audit["verificationBindingSha256"] == _sha_json(verification_binding) == receipt["bindingSha256"]
    assert audit["verificationShutdownSha256"] == _sha_json(verification_shutdown) == receipt["shutdownSha256"]
    assert audit["originalInterval"] == {
        "startedAtMs": binding["startedAtMs"],
        "stoppedAtMs": shutdown["stoppedAtMs"],
        "observedAtMs": shutdown["observedAtMs"],
        "deadlineMs": binding["deadlineMs"],
    }
    assert audit["verificationInterval"] == {
        "startedAtMs": billing_start,
        "stoppedAtMs": billing_end,
        "observedAtMs": shutdown["observedAtMs"],
        "deadlineMs": binding["deadlineMs"],
    }
    assert audit["statementPeriod"] == {
        "startedAtMs": binding["startedAtMs"],
        "endedAtMs": shutdown["observedAtMs"],
    }
    assert audit["statementSha256"] == _sha_json(statement)
    assert audit["statementSourceSha256"] == hashlib.sha256(raw).hexdigest()
    assert audit["billingWindowSha256"] == hashlib.sha256(window_bytes).hexdigest()
    state = json.loads((work / "settle-state.json").read_text(encoding="utf-8"))
    assert state["phase"] == "submitted" and state["verificationMode"] == "billing_window"
    assert state["verificationBindingSha256"] == _sha_json(verification_binding)
    assert state["verificationShutdownSha256"] == _sha_json(verification_shutdown)

    calls = _calls(fake_runtime["log"])
    submit = next(item for item in calls if item.get("command") == "submit")
    assert submit["receipt-file"] == "settlement-receipt-1.json" and submit["cost-cents"] == "50"
    assert len([
        item for item in calls if item["tool"] == "transport" and item.get("event") == "start"
    ]) == 1
    before = len(calls)
    code3, payload3 = _run_cli(settle_cmd, capsys, monkeypatch)
    assert code3 != 0 and payload3["error"]["code"] == "replay_rejected"
    assert len(_calls(fake_runtime["log"])) == before


def test_settle_billing_window_rejects_precise_stop_and_strict_default(
    tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = _make_batch(tmp_path)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code == 0, payload
    work = tmp_path / "work"
    binding = json.loads((work / "binding.json").read_text(encoding="utf-8"))
    shutdown = json.loads((work / "shutdown.json").read_text(encoding="utf-8"))
    binding_bytes = (work / "binding.json").read_bytes()
    shutdown_bytes = (work / "shutdown.json").read_bytes()
    assert json.loads((work / "run-state.json").read_text(encoding="utf-8"))["shutdownStoppedAtBasis"] == "platform_reported"
    billing_start, _ = _actual_billing_bounds(binding, shutdown)
    billing_end = shutdown["stoppedAtMs"] - 500
    assert billing_start < billing_end
    raw = b"raw-settled-export\n"
    statement = _billing_window_statement(
        binding,
        shutdown,
        raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
    )
    statement_path = tmp_path / "statement.json"
    source_path = tmp_path / "statement-source.bin"
    _write_json(statement_path, statement)
    source_path.write_bytes(raw)
    before = len(_calls(fake_runtime["log"]))
    strict_cmd = _settle_args(
        tmp_path,
        batch,
        fake_runtime,
        statement_path,
        source_path,
        billing_module=scheduler._default_billing_module(),
    )
    code2, payload2 = _run_cli(strict_cmd, capsys, monkeypatch)
    assert code2 != 0 and payload2["error"] == {"code": "billing_rejected", "detail": "billing_gap"}
    window_path = _write_billing_window(
        tmp_path / "billing-window.json",
        binding=binding,
        statement=statement,
        raw=raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
    )
    window_cmd = _settle_args(
        tmp_path,
        batch,
        fake_runtime,
        statement_path,
        source_path,
        billing_window=window_path,
        billing_module=scheduler._default_billing_module(),
    )
    code3, payload3 = _run_cli(window_cmd, capsys, monkeypatch)
    assert code3 != 0 and payload3["error"] == {
        "code": "billing_window_rejected", "detail": "precise_stop_requires_strict"
    }
    assert len(_calls(fake_runtime["log"])) == before
    assert (work / "binding.json").read_bytes() == binding_bytes
    assert (work / "shutdown.json").read_bytes() == shutdown_bytes
    assert not (work / "verification-binding.json").exists()
    assert not (work / "settlement-receipt-1.json").exists()


def test_settle_billing_window_rejections_never_relax_without_trusted_complete_evidence(
    tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_POWER_STOP_BASIS", "first_observed_upper_bound")
    batch = _make_batch(tmp_path)
    code, payload = _run_cli(_base_args(tmp_path, batch, fake_runtime), capsys, monkeypatch)
    assert code == 0, payload
    work = tmp_path / "work"
    binding = json.loads((work / "binding.json").read_text(encoding="utf-8"))
    shutdown = json.loads((work / "shutdown.json").read_text(encoding="utf-8"))
    binding_bytes = (work / "binding.json").read_bytes()
    shutdown_bytes = (work / "shutdown.json").read_bytes()
    billing_start, billing_end = _actual_billing_bounds(binding, shutdown)
    raw = b"raw-settled-export\n"
    source_path = tmp_path / "statement-source.bin"
    source_path.write_bytes(raw)
    statement_path = tmp_path / "statement.json"
    window_path = tmp_path / "billing-window.json"
    before = len(_calls(fake_runtime["log"]))

    def reject_case(
        name: str,
        statement: dict[str, Any],
        *,
        expected: tuple[str, str],
        window: Path | None = None,
        use_window: bool = True,
    ) -> None:
        _write_json(statement_path, statement)
        if use_window and window is None:
            window = _write_billing_window(
                window_path,
                binding=binding,
                statement=statement,
                raw=raw,
                billing_start_ms=billing_start,
                billing_end_ms=billing_end,
            )
        cmd = _settle_args(
            tmp_path,
            batch,
            fake_runtime,
            statement_path,
            source_path,
            billing_window=window if use_window else None,
            billing_module=scheduler._default_billing_module(),
        )
        attempt_code, attempt_payload = _run_cli(cmd, capsys, monkeypatch)
        assert attempt_code != 0, name
        assert attempt_payload["error"] == {"code": expected[0], "detail": expected[1]}, (name, attempt_payload)

    base_statement = _billing_window_statement(
        binding,
        shutdown,
        raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
    )

    # Default strict path: narrower actual billing entries cannot imply their
    # own completeness when no trusted window is supplied.
    reject_case("no-window", base_statement, expected=("billing_rejected", "billing_gap"), use_window=False)

    bad_statement_sha = _write_billing_window(
        tmp_path / "bad-statement-sha.json",
        binding=binding,
        statement=base_statement,
        raw=raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
        statement_sha256="0" * 64,
    )
    reject_case(
        "statement-sha", base_statement,
        expected=("billing_window_invalid", "statement_digest_mismatch"), window=bad_statement_sha,
    )
    bad_source_sha = _write_billing_window(
        tmp_path / "bad-source-sha.json",
        binding=binding,
        statement=base_statement,
        raw=raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
        statement_source_sha256="1" * 64,
    )
    reject_case(
        "source-sha", base_statement,
        expected=("billing_window_invalid", "statement_digest_mismatch"), window=bad_source_sha,
    )
    bad_identity = _write_billing_window(
        tmp_path / "bad-identity.json",
        binding=binding,
        statement=base_statement,
        raw=raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
        instance_uuid="othermachine-abc123def456",
    )
    reject_case(
        "identity", base_statement,
        expected=("billing_window_invalid", "identity_mismatch"), window=bad_identity,
    )
    early_window = _write_billing_window(
        tmp_path / "early-window.json",
        binding=binding,
        statement=base_statement,
        raw=raw,
        billing_start_ms=binding["startedAtMs"] - 1,
        billing_end_ms=billing_end,
    )
    reject_case(
        "early-start", base_statement,
        expected=("billing_window_rejected", "billing_start_before_creation"), window=early_window,
    )
    late_window = _write_billing_window(
        tmp_path / "late-window.json",
        binding=binding,
        statement=base_statement,
        raw=raw,
        billing_start_ms=billing_start,
        billing_end_ms=shutdown["observedAtMs"] + 1,
    )
    reject_case(
        "late-end", base_statement,
        expected=("billing_window_rejected", "billing_end_after_observation"), window=late_window,
    )
    incomplete_statement = {**base_statement, "periodEndMs": shutdown["observedAtMs"] - 1}
    reject_case(
        "incomplete-period", incomplete_statement,
        expected=("billing_window_rejected", "statement_period_not_complete"),
    )
    late_period_start = {**base_statement, "periodStartMs": binding["startedAtMs"] + 1}
    reject_case(
        "late-period-start", late_period_start,
        expected=("billing_window_rejected", "statement_period_not_complete"),
    )
    unsettled_statement = {**base_statement, "status": "pending"}
    reject_case(
        "unsettled", unsettled_statement,
        expected=("billing_window_rejected", "statement_not_settled"),
    )
    truncated_items = json.loads(json.dumps(base_statement))
    truncated_items["items"][0]["billingEndMs"] = billing_end - 1000
    reject_case(
        "truncated-items", truncated_items,
        expected=("billing_rejected", "billing_gap"),
    )
    outside_items = json.loads(json.dumps(base_statement))
    outside_items["items"][0]["billingStartMs"] = billing_start - 1000
    reject_case(
        "outside-items", outside_items,
        expected=("billing_rejected", "billing_outside_instance"),
    )
    missing_items = {**base_statement, "items": []}
    reject_case(
        "missing-items", missing_items,
        expected=("billing_rejected", "invalid_statement"),
    )

    assert len(_calls(fake_runtime["log"])) == before
    assert not (work / "claimed-settle-1.json").exists()
    assert not (work / "settlement-receipt-1.json").exists()
    assert (work / "binding.json").read_bytes() == binding_bytes
    assert (work / "shutdown.json").read_bytes() == shutdown_bytes

    # A basis that cannot be cross-checked against the persisted power status
    # readback is never enough to relax the strict verification.
    run_state_path = work / "run-state.json"
    run_state = json.loads(run_state_path.read_text(encoding="utf-8"))
    run_state["shutdownStoppedAtBasis"] = None
    _write_json(run_state_path, run_state)
    status_path = work / "power-status.json"
    status = json.loads(status_path.read_text(encoding="utf-8"))
    status.pop("stoppedAtBasis", None)
    _write_json(status_path, status)
    reject_case(
        "missing-basis", base_statement,
        expected=("billing_window_rejected", "stop_basis_unverifiable"),
    )


def test_billing_window_deadline_bound_is_enforced() -> None:
    started = 1_700_000_000_000
    stopped = started + 10_000
    binding = {
        "jobId": JOB,
        "teamId": TEAM,
        "specHash": SPEC_HASH,
        "quoteDigest": "a" * 64,
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "startedAtMs": started,
        "deadlineMs": started + 20_000,
        "hourlyMills": 1500,
        "maxTotalCents": 400,
    }
    shutdown = {
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "status": "shutdown",
        "stoppedAtMs": started + 30_000,
        "observedAtMs": started + 30_000,
        "sourceSha256": "b" * 64,
    }
    raw = b"raw\n"
    statement = _billing_window_statement(
        binding,
        shutdown,
        raw,
        billing_start_ms=started + 1000,
        billing_end_ms=started + 25_000,
    )
    window = {
        "schemaVersion": 1,
        "kind": scheduler.BILLING_WINDOW_KIND,
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "billingStartMs": started + 1000,
        "billingEndMs": started + 25_000,
        "statementSha256": _sha_json(statement),
        "statementSourceSha256": hashlib.sha256(raw).hexdigest(),
    }
    with pytest.raises(scheduler.SchedulerError) as raised:
        scheduler._validate_billing_window(
            window,
            binding=binding,
            shutdown=shutdown,
            statement=statement,
            statement_sha256=_sha_json(statement),
            statement_source_sha256=hashlib.sha256(raw).hexdigest(),
            shutdown_basis="first_observed_upper_bound",
        )
    assert raised.value.code == "billing_window_rejected"
    assert raised.value.detail == "billing_end_after_deadline"


def test_workdir_must_be_local_private_and_not_remote(tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    batch = _make_batch(tmp_path)
    for raw in ("relative/work", "\\\\server\\share\\work"):
        argv = _base_args(tmp_path, batch, fake_runtime)
        argv[argv.index("--work-dir") + 1] = raw
        code, payload = _run_cli(argv, capsys, monkeypatch)
        assert code != 0 and payload["error"]["code"] in {"invalid_work_dir", "work_dir_not_private"}
    if os.name == "posix":
        work = tmp_path / "work"
        argv = _base_args(tmp_path, batch, fake_runtime)
        work.chmod(0o755)
        code, payload = _run_cli(argv, capsys, monkeypatch)
        assert code != 0 and payload["error"]["code"] == "work_dir_not_private"
    assert _calls(fake_runtime["log"]) == []


def test_deadline_signal_creates_stop_flag_once(tmp_path: Path) -> None:
    stop = tmp_path / "stop.flag"
    signal = scheduler._DeadlineSignal(stop, 0.05)
    signal.start()
    try:
        deadline = time.monotonic() + 2.0
        while not stop.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        signal.cancel()
    assert stop.read_text(encoding="utf-8").strip() == "shutdown_reserve_reached"


def test_transport_budget_is_recomputed_against_reserved_shutdown_time() -> None:
    assert scheduler._transport_budget({}, reserved_shutdown_at_ms=10_000, now_ms=1_000, max_seconds=10) == 7
    assert scheduler._transport_budget({}, reserved_shutdown_at_ms=10_000, now_ms=1_000, max_seconds=4) == 4
    with pytest.raises(scheduler.SchedulerError) as raised:
        scheduler._transport_budget({}, reserved_shutdown_at_ms=3_000, now_ms=1_000, max_seconds=1)
    assert raised.value.code == "insufficient_time"


def test_profile_lock_serializes_processes_sharing_runtime_dir(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "import research_r4_scheduler as scheduler\n"
        "with scheduler._ProfileLock(Path(sys.argv[1]), timeout=5):\n"
        "    print('locked', flush=True)\n"
        "    time.sleep(0.45)\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(runtime)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
        started = time.monotonic()
        with scheduler._ProfileLock(runtime, timeout=5):
            elapsed = time.monotonic() - started
        assert elapsed >= 0.25
        assert holder.wait(timeout=5) == 0
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)


def _beijing_minute_text(epoch_ms: int) -> str:
    shifted = epoch_ms + 8 * 3_600_000
    return datetime.fromtimestamp(shifted / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:00")


def _write_real_power_adapter(adapter_dir: Path, *, timer_text: str) -> None:
    module_path = adapter_dir / "src" / "adapters" / "autodl.mjs"
    module_path.parent.mkdir(parents=True, exist_ok=True)
    template = r'''
import { existsSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const INSTANCE = __INSTANCE__;
const ORDER_NAME = __ORDER_NAME__;
const HOST = __HOST__;
const GPU = __GPU__;
const REGION = __REGION__;
const TIMER = __TIMER__;

function rowText(armed) {
  const lines = [
    `实例ID: ${INSTANCE}`,
    `实例名称: ${ORDER_NAME}`,
    `主机: ${HOST}`,
    `显卡: ${GPU} × 1卡`,
    `区域: ${REGION}`,
    `状态: ${armed ? '已关机' : '运行中'}`,
  ];
  if (!armed) lines.push(`定时关机: ${TIMER}`);
  return lines.join('\n');
}

export class AutoDLBrowserAdapter {
  constructor(runtimeDir) {
    this.runtimeDir = runtimeDir;
    this.page = {
      waitForTimeout: async () => {},
      locator: () => ({ count: async () => 0 }),
    };
  }
  async login() {}
  async checkLogin() { return { session: { state: 'ready' } }; }
  async findInstanceRow(id) {
    const armed = existsSync(path.join(this.runtimeDir, 'fake-armed.marker'));
    const text = rowText(armed);
    const row = {
      count: async () => 1,
      innerText: async () => text,
      filter: () => row,
      getByText: () => ({ count: async () => 0 }),
      getByRole: () => ({ count: async () => 0 }),
    };
    return {
      row,
      info: {
        id,
        stopped: armed,
        running: !armed,
        failed: false,
        gpuModel: GPU,
        gpuCount: 1,
        region: REGION,
        hostNumber: HOST,
        progress: '',
      },
    };
  }
  async close() {
    writeFileSync(path.join(this.runtimeDir, 'fake-armed.marker'), 'armed');
  }
}
'''
    code = (
        template
        .replace("__INSTANCE__", json.dumps(INSTANCE))
        .replace("__ORDER_NAME__", json.dumps(f"autodl-new-{ATTEMPT[:8]}"))
        .replace("__HOST__", json.dumps("1234机"))
        .replace("__GPU__", json.dumps("RTX 4090"))
        .replace("__REGION__", json.dumps("westB"))
        .replace("__TIMER__", json.dumps(timer_text))
    )
    module_path.write_text(code, encoding="utf-8")


FAKE_SSH_SCRIPT = r'''
import hashlib, json, sys

MAGIC = b'VIBELUTION-R4-TRANSPORT-V1\n'

def read_exact(stream, size):
    out = bytearray()
    while len(out) < size:
        chunk = stream.read(size - len(out))
        if not chunk:
            raise SystemExit(3)
        out.extend(chunk)
    return bytes(out)

def frame(payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')
    return len(raw).to_bytes(8, 'big') + raw

stdin = sys.stdin.buffer
stdout = sys.stdout.buffer
if stdin.readline() != MAGIC:
    raise SystemExit(3)
header = json.loads(read_exact(stdin, int.from_bytes(read_exact(stdin, 8), 'big')))
claimed_raw = None
for item in header['files']:
    data = read_exact(stdin, item['size'])
    if item['name'] == 'claimed.json':
        claimed_raw = data
if claimed_raw is None:
    raise SystemExit(3)
claimed = json.loads(claimed_raw)
quote_digest = claimed['workerId'].split('msa2-autodl-', 1)[1]
checkpoint = b'fake-checkpoint-bytes'
log = b'fake transport log\n'
report = {
    'specHash': claimed['specHash'],
    'quoteDigest': quote_digest,
    'checkpointHash': hashlib.sha256(checkpoint).hexdigest(),
    'logHash': hashlib.sha256(log).hexdigest(),
    'metrics': {'loss': 1.25},
}
report_bytes = json.dumps(report, sort_keys=True, separators=(',', ':')).encode('utf-8')
files = [
    {'name': 'report.json', 'size': len(report_bytes), 'sha256': hashlib.sha256(report_bytes).hexdigest()},
    {'name': 'execution.log', 'size': len(log), 'sha256': hashlib.sha256(log).hexdigest()},
    {'name': 'result/checkpoint.pt', 'size': len(checkpoint), 'sha256': hashlib.sha256(checkpoint).hexdigest()},
]
stdout.write(MAGIC + frame({'type': 'started'}) + frame({'type': 'files', 'files': files}) + report_bytes + log + checkpoint)
stdout.flush()
'''


TRANSPORT_WRAPPER = r'''
import importlib.util, subprocess, sys

def _load_real(path):
    spec = importlib.util.spec_from_file_location('_real_r4_transport_interop', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

real = _load_real(__REAL__)

def _fake_launch(arguments):
    return subprocess.Popen(
        [sys.executable, __FAKE__],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )

real._launch_ssh = _fake_launch

def run_remote(*, target, claimed_file, experiment_dir, output_dir, stop_file, max_seconds):
    return real.run_remote(
        target=target,
        claimed_file=claimed_file,
        experiment_dir=experiment_dir,
        output_dir=output_dir,
        stop_file=stop_file,
        max_seconds=max_seconds,
    )
'''


def test_real_power_transport_billing_interop_offline(
    tmp_path: Path, fake_runtime: dict[str, Path], capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = shutil.which("node")
    assert node is not None, "node is required for offline power script interop"
    power_path = scheduler._default_power_script()
    transport_path = scheduler._default_transport_module()
    billing_path = scheduler._default_billing_module()
    assert power_path.is_file() and transport_path.is_file() and billing_path.is_file()

    batch = _make_batch(tmp_path)
    target_ms = (batch["deadlineMs"] // 60_000) * 60_000
    _write_real_power_adapter(batch["adapterDir"], timer_text=_beijing_minute_text(target_ms))
    fake_ssh = tmp_path / "fake_ssh.py"
    fake_ssh.write_text(FAKE_SSH_SCRIPT, encoding="utf-8")
    transport_wrapper = tmp_path / "transport_wrapper.py"
    transport_wrapper.write_text(
        TRANSPORT_WRAPPER
        .replace("__REAL__", repr(str(transport_path)))
        .replace("__FAKE__", repr(str(fake_ssh))),
        encoding="utf-8",
    )
    argv = _base_args(tmp_path, batch, fake_runtime)
    argv[argv.index("--power-script") + 1] = str(power_path)
    argv[argv.index("--transport-module") + 1] = str(transport_wrapper)
    argv[argv.index("--node") + 1] = node
    code, payload = _run_cli(argv, capsys, monkeypatch)
    assert code == 0, payload
    assert payload["status"] == "completed" and payload["shutdownConfirmed"] is True
    work = tmp_path / "work"
    arm = json.loads((work / "power-arm.json").read_text(encoding="utf-8"))
    status = json.loads((work / "power-status.json").read_text(encoding="utf-8"))
    assert arm["status"] == "armed" and arm["hostNumber"] == "1234机"
    assert arm["deadlineMs"] == batch["deadlineMs"]
    assert status["status"] == "shutdown" and status["stoppedAtBasis"] == "first_observed_upper_bound"
    report = json.loads((work / "output" / "report.json").read_text(encoding="utf-8"))
    assert report["specHash"] == SPEC_HASH and report["quoteDigest"] == batch["quoteDigest"]
    assert report["metrics"] == {"loss": 1.25}

    binding = json.loads((work / "binding.json").read_text(encoding="utf-8"))
    shutdown = json.loads((work / "shutdown.json").read_text(encoding="utf-8"))
    binding_bytes = (work / "binding.json").read_bytes()
    shutdown_bytes = (work / "shutdown.json").read_bytes()
    assert shutdown["stoppedAtMs"] == shutdown["observedAtMs"]
    billing_start, billing_end = _actual_billing_bounds(binding, shutdown)
    raw = b"raw-interop-settled-export\n"
    statement = _billing_window_statement(
        binding,
        shutdown,
        raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
    )
    statement_path = tmp_path / "interop-statement.json"
    source_path = tmp_path / "interop-statement-source.bin"
    _write_json(statement_path, statement)
    source_path.write_bytes(raw)
    window_path = _write_billing_window(
        tmp_path / "interop-billing-window.json",
        binding=binding,
        statement=statement,
        raw=raw,
        billing_start_ms=billing_start,
        billing_end_ms=billing_end,
    )
    settle_cmd = _settle_args(
        tmp_path,
        batch,
        fake_runtime,
        statement_path,
        source_path,
        billing_window=window_path,
        billing_module=billing_path,
    )
    code2, payload2 = _run_cli(settle_cmd, capsys, monkeypatch)
    assert code2 == 0, payload2
    assert payload2["costCents"] == 50
    receipt = json.loads((work / "settlement-receipt-1.json").read_text(encoding="utf-8"))
    assert receipt["schedulerAudit"]["mode"] == "billing_window"
    assert receipt["schedulerAudit"]["shutdownStoppedAtBasis"] == "first_observed_upper_bound"
    assert receipt["schedulerAudit"]["originalBindingSha256"] == _sha_json(binding)
    assert receipt["schedulerAudit"]["verificationShutdownSha256"] == _sha_json(
        {**shutdown, "stoppedAtMs": billing_end}
    )
    assert (work / "binding.json").read_bytes() == binding_bytes
    assert (work / "shutdown.json").read_bytes() == shutdown_bytes


def test_real_neighbor_contracts_are_compatible_offline(tmp_path: Path) -> None:
    assert scheduler._default_power_script().resolve() == (ROOT / "scripts" / "research_autodl_power.mjs").resolve()
    assert scheduler._default_billing_module().resolve() == (ROOT / "scripts" / "research_autodl_billing.py").resolve()
    assert scheduler._default_transport_module().resolve() == (ROOT / "scripts" / "research_msa2_transport.py").resolve()
    transport_path = scheduler._default_transport_module()
    billing_path = scheduler._default_billing_module()
    if not transport_path.is_file() or not billing_path.is_file():
        pytest.skip("neighbor component checkout unavailable")
    transport = scheduler._load_python_module(transport_path, label="contract_transport")
    signature = inspect.signature(transport.run_remote)
    assert list(signature.parameters) == [
        "target", "claimed_file", "experiment_dir", "output_dir", "stop_file", "max_seconds"
    ]
    assert all(item.kind is inspect.Parameter.KEYWORD_ONLY for item in signature.parameters.values())

    billing = scheduler._load_python_module(billing_path, label="contract_billing")
    started = 1_700_000_000_000
    stopped = started + 1_800_000
    binding = {
        "jobId": JOB,
        "teamId": TEAM,
        "specHash": SPEC_HASH,
        "quoteDigest": "a" * 64,
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "startedAtMs": started,
        "deadlineMs": started + 7_200_000,
        "hourlyMills": 1500,
        "maxTotalCents": 400,
    }
    shutdown = {
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "status": "shutdown",
        "stoppedAtMs": stopped,
        "observedAtMs": stopped,
        "sourceSha256": "b" * 64,
    }
    statement = {
        "schemaVersion": 1,
        "currency": "CNY",
        "amountUnit": "milliCNY",
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "periodStartMs": started,
        "periodEndMs": stopped,
        "status": "settled",
        "sourceSha256": "c" * 64,
        "items": [
            {
                "itemId": "line-1",
                "instanceUuid": INSTANCE,
                "machineId": MACHINE,
                "feeType": "gpu_rental",
                "billingStartMs": started,
                "billingEndMs": stopped,
                "amountMills": 500,
            }
        ],
    }
    verified = billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)
    assert scheduler._validate_settlement_receipt(
        verified, binding=binding, shutdown=shutdown, statement=statement
    ) == verified
    assert verified["costCents"] == 50 and verified["statementSha256"] == _sha_json(statement)
