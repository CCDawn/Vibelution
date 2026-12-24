"""Offline contract tests for the loopback-only msa2 research client."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import stat
import time
from pathlib import Path
from typing import Any

import pytest

from scripts import research_msa2_client as cli

TEAM = "team-r4"
JOB = "job-a"
JOB_B = "job-b"
QUOTE = "a" * 64
BATCH = "b" * 64
CONTROL_TOKEN = "control-" + "c" * 40
WORKER_TOKEN = "worker-" + "w" * 40
LEAK_MARKER = "RAW_ERROR_BODY_DO_NOT_ECHO"
SPEC: dict[str, Any] = {
    "teamId": TEAM,
    "experimentId": "exp-1",
    "experimentRevision": 1,
    "experimentSlot": "dawn",
    "entrypoint": "dawn-p13",
    "config": {"provider": "autodl", "scheduler": "msa2"},
    "seed": 42,
    "resourceBudget": {
        "gpu_model": "RTX 5090",
        "gpu_count": 1,
        "region": "测试区",
        "image": "PyTorch",
        "base_image_uuid": "",
        "duration_hours": 2,
        "max_hourly_cents": 310,
    },
}


def _canonical_sha256(value: Any) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


SPEC_HASH = _canonical_sha256(SPEC)


class FakeResponse:
    def __init__(self, status: int = 200, body: Any = b"", headers: dict[str, str] | None = None):
        if isinstance(body, bytes):
            raw = body
        else:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.status = status
        self._body = raw
        self._headers = {"Content-Length": str(len(raw))} if headers is None else headers

    def getheader(self, name: str) -> str | None:
        for key, value in self._headers.items():
            if key.lower() == name.lower():
                return value
        return None

    def read(self, amount: int | None = None) -> bytes:
        return self._body if amount is None else self._body[:amount]


class FakeTransport:
    def __init__(self, responder: Any):
        self.responder = responder
        self.calls: list[dict[str, Any]] = []
        self.connections: list[dict[str, Any]] = []
        self.closed = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeTransport:
        state = self

        class FakeConnection:
            def __init__(self, host: str, port: int, timeout: float | None = None):
                self.host = host
                self.port = port
                self.timeout = timeout
                self.response: FakeResponse | None = None
                state.connections.append({"host": host, "port": port, "timeout": timeout})

            def request(self, method: str, path: str, body: bytes | None = None, headers: Any = None):
                payload = None if body is None else json.loads(body.decode("utf-8"))
                call = {
                    "method": method,
                    "path": path,
                    "payload": payload,
                    "body": body,
                    "headers": dict(headers or {}),
                    "host": self.host,
                    "port": self.port,
                    "timeout": self.timeout,
                }
                state.calls.append(call)
                result = state.responder(call)
                if isinstance(result, BaseException):
                    raise result
                self.response = result

            def getresponse(self) -> FakeResponse:
                assert self.response is not None
                return self.response

            def close(self) -> None:
                state.closed += 1

        monkeypatch.setattr(http.client, "HTTPConnection", FakeConnection)
        return state


def _responses(*items: Any) -> Any:
    pending = list(items)

    def responder(call: dict[str, Any]) -> Any:
        assert pending, f"unexpected request {call['path']}"
        item = pending.pop(0)
        if callable(item):
            item = item(call)
        if isinstance(item, (FakeResponse, BaseException)):
            return item
        if isinstance(item, tuple):
            status, body = item
            return FakeResponse(status, body)
        return FakeResponse(200, item)

    return responder


def _set_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cli.CONTROL_ENV, CONTROL_TOKEN)
    monkeypatch.setenv(cli.WORKER_ENV, WORKER_TOKEN)


def _workdir(tmp_path: Path) -> Path:
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    if os.name == "posix":
        os.chmod(root, 0o700)
    return root


def _write_private(path: Path, data: bytes | str) -> None:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)


def _write_json(path: Path, value: Any) -> None:
    _write_private(path, json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _run(capsys: pytest.CaptureFixture[str], *args: Any) -> tuple[int, dict[str, Any], str, str]:
    rc = cli.main([str(arg) for arg in args])
    captured = capsys.readouterr()
    output = captured.out.strip()
    payload = json.loads(output) if output else {}
    return rc, payload, captured.out, captured.err


def _snapshot(**overrides: Any) -> dict[str, Any]:
    now = int(time.time() * 1000)
    snapshot = {
        "ruleVersion": "r3-v1",
        "teamId": TEAM,
        "jobId": JOB,
        "experimentId": "exp-1",
        "experimentRevision": 1,
        "spec": SPEC,
        "specHash": SPEC_HASH,
        "status": "running",
        "revision": 2,
        "attemptCount": 1,
        "workerId": f"msa2-autodl-{QUOTE}",
        "leaseId": "lease_0123456789abcdef0123456789abcdef",
        "fencingEpoch": 3,
        "leaseExpiresAt": "2030-01-01T00:00:00Z",
        "leaseExpiresAtMs": now + 120_000,
        "leaseExpiresAtIso": "2030-01-01T00:00:00Z",
        "artifactManifestHash": None,
        "ledgerSync": {"start": {"status": "synced"}, "submit": {"status": "pending"}},
    }
    snapshot.update(overrides)
    return snapshot


def _heartbeat(**overrides: Any) -> dict[str, Any]:
    now = int(time.time() * 1000)
    body = {
        "teamId": TEAM,
        "jobId": JOB,
        "leaseId": "lease_0123456789abcdef0123456789abcdef",
        "workerId": f"msa2-autodl-{QUOTE}",
        "fencingEpoch": 3,
        "heartbeatAt": "2030-01-01T00:00:00Z",
        "expiresAt": "2030-01-01T00:02:00Z",
        "expiresAtMs": now + 120_000,
        "claimedAtMs": now,
    }
    body.update(overrides)
    return body


def _quote_response(job_ids: tuple[str, ...] = (JOB,), **overrides: Any) -> dict[str, Any]:
    jobs = []
    for index, job_id in enumerate(job_ids):
        job = {
            "job_id": job_id,
            "experiment_spec_summary": SPEC_HASH if index == 0 else "d" * 64,
            "gpu_model": "RTX 5090",
            "gpu_count": 1,
            "region": "测试区",
            "image": "PyTorch",
            "base_image_uuid": "",
            "duration_hours": 2,
            "max_hourly_cents": 310,
        }
        if index == 1:
            job.pop("base_image_uuid")
            job.pop("gpu_count")
        jobs.append(job)
    body = {"schema_version": 1, "team_id": TEAM, "batch_id": BATCH, "jobs": jobs}
    body.update(overrides)
    return body


def _report(**overrides: Any) -> dict[str, Any]:
    report = {
        "specHash": SPEC_HASH,
        "quoteDigest": QUOTE,
        "checkpointHash": "c" * 64,
        "logHash": "e" * 64,
        "metrics": {"loss": 0.125, "steps": 12},
    }
    report.update(overrides)
    return report


def _base_path() -> str:
    return f"/api/teams/{TEAM}/research-r4/autodl"


def test_full_flow_quote_claim_keepalive_submit(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    snapshot = _snapshot()
    state = {"beats": 0}

    def responder(call: dict[str, Any]) -> FakeResponse:
        path = call["path"]
        if path == _base_path() + "/quote-request":
            return FakeResponse(200, _quote_response())
        if path == _base_path() + f"/jobs/{JOB}/claim":
            return FakeResponse(200, snapshot)
        if path == _base_path() + f"/jobs/{JOB}/heartbeat":
            state["beats"] += 1
            if state["beats"] == 2:
                _write_private(root / "done.flag", b"done\n")
            return FakeResponse(200, _heartbeat())
        if path == _base_path() + f"/jobs/{JOB}/submit":
            return FakeResponse(
                200,
                _snapshot(status="succeeded", leaseId=None, leaseExpiresAt=None, leaseExpiresAtMs=None),
            )
        raise AssertionError(path)

    transport = FakeTransport(responder).install(monkeypatch)

    rc, payload, out, err = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB, "--http-timeout", "0.5",
    )
    assert rc == 0 and payload["ok"] is True and payload["command"] == "quote-request"
    assert err == ""
    exported = json.loads((root / "quote-request.json").read_text(encoding="utf-8"))
    assert exported == _quote_response()
    assert set(exported) == {"schema_version", "team_id", "batch_id", "jobs"}
    if os.name == "posix":
        assert stat.S_IMODE((root / "quote-request.json").stat().st_mode) == 0o600
    first = transport.calls[0]
    assert first["method"] == "POST" and first["host"] == "127.0.0.1" and first["port"] == 18443
    assert first["path"] == _base_path() + "/quote-request"
    assert first["payload"] == {"jobIds": [JOB]}
    assert first["headers"]["X-Vibelution-Control-Token"] == CONTROL_TOKEN
    assert "X-MSA2-Worker-Token" not in first["headers"]

    rc, payload, out, err = _run(
        capsys, "claim", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
        "--spec-hash", SPEC_HASH, "--quote-digest", QUOTE,
    )
    assert rc == 0 and payload["command"] == "claim" and payload["workerId"] == snapshot["workerId"]
    claimed_raw = (root / "claimed.json").read_bytes()
    assert json.loads(claimed_raw) == snapshot
    if os.name == "posix":
        assert stat.S_IMODE((root / "claimed.json").stat().st_mode) == 0o600
    claim_call = transport.calls[1]
    assert claim_call["path"] == _base_path() + f"/jobs/{JOB}/claim"
    assert claim_call["payload"] == {"specHash": SPEC_HASH, "quoteDigest": QUOTE}
    assert claim_call["headers"]["X-Vibelution-Control-Token"] == CONTROL_TOKEN
    assert claim_call["headers"]["X-MSA2-Worker-Token"] == WORKER_TOKEN
    assert "lease_0123456789abcdef0123456789abcdef" not in out

    rc, payload, out, err = _run(
        capsys, "keepalive", "--port", "18443", "--work-dir", root,
        "--interval", "0.01", "--timeout", "1", "--http-timeout", "0.5",
    )
    assert rc == 0 and payload["status"] == "done" and payload["heartbeatCount"] == 2
    assert err == "" and not (root / "stop.flag").exists()
    beat_calls = [c for c in transport.calls if c["path"].endswith("/heartbeat")]
    assert len(beat_calls) == 2
    for beat in beat_calls:
        assert beat["payload"] == {
            "quoteDigest": QUOTE,
            "leaseId": snapshot["leaseId"],
            "fencingEpoch": snapshot["fencingEpoch"],
        }
        assert beat["headers"]["X-MSA2-Worker-Token"] == WORKER_TOKEN

    _write_json(root / "report.json", _report())
    receipt = b"verified power-off receipt\x00\n"
    _write_private(root / "shutdown.receipt", receipt)
    rc, payload, out, err = _run(
        capsys, "submit", "--port", "18443", "--work-dir", root,
        "--report-file", "report.json", "--receipt-file", "shutdown.receipt",
        "--cost-cents", "1000000000000",
    )
    assert rc == 0 and payload["status"] == "succeeded" and payload["costCents"] == 1_000_000_000_000
    assert payload["shutdownReceiptHash"] == hashlib.sha256(receipt).hexdigest()
    submit_call = transport.calls[-1]
    assert submit_call["path"] == _base_path() + f"/jobs/{JOB}/submit"
    assert submit_call["payload"] == {
        "quoteDigest": QUOTE,
        "leaseId": snapshot["leaseId"],
        "fencingEpoch": snapshot["fencingEpoch"],
        "report": {
            "specHash": SPEC_HASH,
            "quoteDigest": QUOTE,
            "checkpointHash": "c" * 64,
            "logHash": "e" * 64,
            "metrics": {"loss": 0.125, "steps": 12},
            "shutdownReceiptHash": hashlib.sha256(receipt).hexdigest(),
            "costCents": 1_000_000_000_000,
        },
    }
    assert submit_call["headers"]["X-Vibelution-Control-Token"] == CONTROL_TOKEN
    assert submit_call["headers"]["X-MSA2-Worker-Token"] == WORKER_TOKEN
    for path in root.iterdir():
        if path.is_file():
            raw = path.read_bytes()
            assert CONTROL_TOKEN.encode() not in raw and WORKER_TOKEN.encode() not in raw
    assert CONTROL_TOKEN not in out and WORKER_TOKEN not in out and err == ""


def test_quote_validation_multi_job_and_no_overwrite(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    response = _quote_response((JOB, JOB_B))
    response["jobs"].reverse()
    transport = FakeTransport(_responses(response)).install(monkeypatch)
    rc, payload, _out, _err = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB, "--job-id", JOB_B,
    )
    assert rc == 0 and payload["jobCount"] == 2
    exported = json.loads((root / "quote-request.json").read_text(encoding="utf-8"))
    assert {item["job_id"] for item in exported["jobs"]} == {JOB, JOB_B}
    second = next(item for item in exported["jobs"] if item["job_id"] == JOB_B)
    assert second["base_image_uuid"] == "" and second["gpu_count"] == 1
    assert transport.calls[0]["payload"] == {"jobIds": [JOB, JOB_B]}
    before = len(transport.calls)
    rc, payload, _, _ = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
    )
    assert rc != 0 and payload["error"]["code"] == "file_exists"
    assert len(transport.calls) == before


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.update(team_id="team-other"),
        lambda b: b["jobs"][0].update(gpu_count=2),
        lambda b: b["jobs"][0].update(experiment_spec_summary="not-a-digest"),
        lambda b: b["jobs"][0].update(job_id="job-other"),
        lambda b: b["jobs"][0].update(process_command="rm -rf /"),
        lambda b: b.update(schema_version=True),
        lambda b: b.update(batch_id="xyz"),
    ],
)
def test_quote_rejects_invalid_response_without_writing(monkeypatch, tmp_path, capsys, mutate):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    response = _quote_response()
    mutate(response)
    FakeTransport(_responses(response)).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
    )
    assert rc != 0 and payload["ok"] is False
    assert payload["error"]["code"] == "quote_response_invalid"
    assert not (root / "quote-request.json").exists()
    assert CONTROL_TOKEN not in out + err and WORKER_TOKEN not in out + err


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"teamId": "team-other"}, "claim_mismatch"),
        ({"jobId": "job-other"}, "claim_mismatch"),
        ({"workerId": "msa2-autodl-" + "b" * 64}, "claim_mismatch"),
        ({"workerId": "msa2-autodl-not-hex"}, "claim_mismatch"),
        ({"status": "queued"}, "claim_mismatch"),
        ({"specHash": "b" * 64}, "claim_mismatch"),
        ({"spec": {**SPEC, "seed": 43}}, "claim_mismatch"),
        ({"leaseId": ""}, "claim_mismatch"),
        ({"fencingEpoch": 0}, "claim_mismatch"),
        ({"fencingEpoch": True}, "claim_mismatch"),
        ({"leaseExpiresAtMs": int(time.time() * 1000) - 1000}, "lease_expired"),
        ({"leaseExpiresAt": ""}, "claim_mismatch"),
    ],
)
def test_claim_rejects_mismatch_or_expired(monkeypatch, tmp_path, capsys, override, code):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    snapshot = _snapshot(**override)
    FakeTransport(_responses(snapshot)).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "claim", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
        "--spec-hash", SPEC_HASH, "--quote-digest", QUOTE,
    )
    assert rc != 0 and payload["error"]["code"] == code
    assert not (root / "claimed.json").exists()
    assert CONTROL_TOKEN not in out + err and WORKER_TOKEN not in out + err


def test_claim_refuses_overwrite_before_http(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    _write_private(root / "claimed.json", b"existing")
    transport = FakeTransport(_responses(_snapshot())).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "claim", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
        "--spec-hash", SPEC_HASH, "--quote-digest", QUOTE,
    )
    assert rc != 0 and payload["error"]["code"] == "file_exists"
    assert (root / "claimed.json").read_bytes() == b"existing"
    assert transport.calls == []


def test_keepalive_disconnect_and_timeout_write_atomic_stop(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    _write_json(root / "claimed.json", _snapshot())

    def disconnect(call: dict[str, Any]) -> Any:
        raise ConnectionResetError(LEAK_MARKER + CONTROL_TOKEN + WORKER_TOKEN)

    FakeTransport(disconnect).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "keepalive", "--port", "18443", "--work-dir", root,
        "--interval", "0.01", "--timeout", "1", "--http-timeout", "0.2",
    )
    assert rc != 0 and payload["error"]["code"] == "lease_lost"
    assert json.loads((root / "stop.flag").read_text(encoding="utf-8")) == {
        "schema": 1,
        "reason": "lease_lost",
    }
    assert not [p for p in root.iterdir() if p.name.startswith(".stop.flag.")]
    assert LEAK_MARKER not in out + err
    assert CONTROL_TOKEN not in out + err and WORKER_TOKEN not in out + err


def test_keepalive_expired_lease_stops_and_timeout_stops(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    _write_json(root / "claimed.json", _snapshot())
    expired = FakeResponse(409, {"detail": LEAK_MARKER + WORKER_TOKEN})
    transport = FakeTransport(_responses(expired)).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "keepalive", "--port", "18443", "--work-dir", root,
        "--interval", "0.01", "--timeout", "1",
    )
    assert rc != 0 and payload["error"]["code"] == "lease_lost"
    assert len(transport.calls) == 1
    assert json.loads((root / "stop.flag").read_text(encoding="utf-8"))["reason"] == "lease_lost"
    assert LEAK_MARKER not in out + err and WORKER_TOKEN not in out + err

    root_timeout = tmp_path / "timeout"
    root_timeout.mkdir(mode=0o700)
    if os.name == "posix":
        os.chmod(root_timeout, 0o700)
    _write_json(root_timeout / "claimed.json", _snapshot())
    beats = FakeTransport(_responses(*[_heartbeat() for _ in range(50)])).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "keepalive", "--port", "18443", "--work-dir", root_timeout,
        "--interval", "0.01", "--timeout", "0.06", "--http-timeout", "0.2",
    )
    assert rc != 0 and payload["error"]["code"] == "keepalive_timeout"
    assert len(beats.calls) >= 1
    assert set(json.loads((root_timeout / "stop.flag").read_text(encoding="utf-8"))) == {"schema", "reason"}
    assert json.loads((root_timeout / "stop.flag").read_text(encoding="utf-8"))["reason"] == "keepalive_timeout"
    assert not [p for p in root_timeout.iterdir() if p.name.startswith(".stop.flag.")]
    assert CONTROL_TOKEN not in out + err and WORKER_TOKEN not in out + err


def test_keepalive_done_existing_stop_and_invalid_heartbeat(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    _write_json(root / "claimed.json", _snapshot())
    _write_private(root / "done.flag", b"done")
    transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "keepalive", "--port", "18443", "--work-dir", root,
        "--interval", "0.01", "--timeout", "1",
    )
    assert rc == 0 and payload["status"] == "done" and payload["heartbeatCount"] == 0
    assert transport.calls == [] and not (root / "stop.flag").exists()

    root_stop = tmp_path / "stop"
    root_stop.mkdir(mode=0o700)
    if os.name == "posix":
        os.chmod(root_stop, 0o700)
    _write_json(root_stop / "claimed.json", _snapshot())
    _write_private(root_stop / "stop.flag", b"operator stop")
    transport2 = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "keepalive", "--port", "18443", "--work-dir", root_stop,
        "--interval", "0.01", "--timeout", "1",
    )
    assert rc != 0 and payload["error"]["code"] == "stop_present"
    assert transport2.calls == [] and (root_stop / "stop.flag").read_bytes() == b"operator stop"

    root_bad = tmp_path / "bad"
    root_bad.mkdir(mode=0o700)
    if os.name == "posix":
        os.chmod(root_bad, 0o700)
    _write_json(root_bad / "claimed.json", _snapshot())
    bad = _heartbeat(workerId="msa2-autodl-" + "f" * 64)
    FakeTransport(_responses(bad)).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "keepalive", "--port", "18443", "--work-dir", root_bad,
        "--interval", "0.01", "--timeout", "1",
    )
    assert rc != 0 and payload["error"]["code"] == "lease_lost"
    assert json.loads((root_bad / "stop.flag").read_text(encoding="utf-8"))["reason"] == "lease_lost"


@pytest.mark.parametrize(("option", "value"), [("--interval", "30.1"), ("--interval", "0"), ("--timeout", "inf"), ("--timeout", "0")])
def test_keepalive_bounds_interval_and_finite_timeout(monkeypatch, tmp_path, capsys, option, value):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "keepalive", "--port", "18443", "--work-dir", root, option, value,
    )
    assert rc != 0 and payload["error"]["code"] == "invalid_timeout"
    assert transport.calls == []


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"specHash": "b" * 64}, "report_binding_mismatch"),
        ({"quoteDigest": "b" * 64}, "report_binding_mismatch"),
        ({"checkpointHash": "short"}, "report_invalid"),
        ({"logHash": "z" * 64}, "report_invalid"),
        ({"metrics": {}}, "report_invalid"),
        ({"metrics": {"bad key": 1.0}}, "report_invalid"),
        ({"metrics": {"loss": True}}, "report_invalid"),
        ({"metrics": {"loss": "0.1"}}, "report_invalid"),
        ({"metrics": {f"m{i}": 1.0 for i in range(129)}}, "report_invalid"),
        ({"extra": "nope"}, "report_invalid"),
    ],
)
def test_submit_validates_report_binding_before_http(monkeypatch, tmp_path, capsys, overrides, code):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    _write_json(root / "claimed.json", _snapshot())
    _write_json(root / "report.json", _report(**overrides))
    _write_private(root / "receipt.bin", b"receipt")
    transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "submit", "--port", "18443", "--work-dir", root,
        "--report-file", "report.json", "--receipt-file", "receipt.bin", "--cost-cents", "201",
    )
    assert rc != 0 and payload["error"]["code"] == code
    assert transport.calls == []


@pytest.mark.parametrize("cost", ["-1", "1.5", "01", "1000000000001", " 2", "1e3"])
def test_submit_rejects_invalid_cost(monkeypatch, tmp_path, capsys, cost):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    _write_json(root / "claimed.json", _snapshot())
    _write_json(root / "report.json", _report())
    _write_private(root / "receipt.bin", b"receipt")
    transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "submit", "--port", "18443", "--work-dir", root,
        "--report-file", "report.json", "--receipt-file", "receipt.bin", "--cost-cents", cost,
    )
    assert rc != 0 and payload["error"]["code"] == "invalid_cost_cents"
    assert transport.calls == []


def test_submit_rejects_bad_receipt_and_http_error_without_leaking(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    _write_json(root / "claimed.json", _snapshot())
    _write_json(root / "report.json", _report())

    _write_private(root / "empty.receipt", b"")
    transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "submit", "--port", "18443", "--work-dir", root,
        "--report-file", "report.json", "--receipt-file", "empty.receipt", "--cost-cents", "201",
    )
    assert rc != 0 and payload["error"]["code"] == "receipt_invalid"
    assert transport.calls == []

    _write_private(root / "receipt.bin", b"receipt")
    bad = FakeResponse(409, {"detail": LEAK_MARKER + CONTROL_TOKEN + WORKER_TOKEN})
    FakeTransport(_responses(bad)).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "submit", "--port", "18443", "--work-dir", root,
        "--report-file", "report.json", "--receipt-file", "receipt.bin", "--cost-cents", "201",
    )
    assert rc != 0 and payload["error"]["code"] == "http_409"
    assert LEAK_MARKER not in out + err
    assert CONTROL_TOKEN not in out + err and WORKER_TOKEN not in out + err


def test_fail_success_and_validation(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    _write_json(root / "claimed.json", _snapshot())
    failed = _snapshot(status="failed", leaseId=None, leaseExpiresAt=None, leaseExpiresAtMs=None,
                       failureCode="remote_execution_failed", failureReason="executor failed")
    transport = FakeTransport(_responses(failed)).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "fail", "--port", "18443", "--work-dir", root, "--reason", "executor failed",
    )
    assert rc == 0 and payload["status"] == "failed"
    call = transport.calls[0]
    assert call["path"] == _base_path() + f"/jobs/{JOB}/fail"
    assert call["payload"] == {
        "quoteDigest": QUOTE,
        "leaseId": "lease_0123456789abcdef0123456789abcdef",
        "fencingEpoch": 3,
        "reason": "executor failed",
    }
    assert call["headers"]["X-MSA2-Worker-Token"] == WORKER_TOKEN
    assert CONTROL_TOKEN not in out + err and WORKER_TOKEN not in out + err

    for reason in ("", " leading", "line\nbreak", "x" * 501):
        before = len(transport.calls)
        rc, payload, _, _ = _run(
            capsys, "fail", "--port", "18443", "--work-dir", root, "--reason", reason,
        )
        assert rc != 0 and payload["error"]["code"] == "invalid_reason"
        assert len(transport.calls) == before


def test_transport_is_loopback_post_no_redirect_proxy_or_oversize(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    redirect = FakeResponse(302, b"", headers={"Location": "http://example.invalid/steal", "Content-Length": "0"})
    transport = FakeTransport(_responses(redirect)).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
    )
    assert rc != 0 and payload["error"]["code"] == "http_302"
    assert len(transport.calls) == 1
    assert transport.calls[0]["host"] == "127.0.0.1" and transport.calls[0]["method"] == "POST"
    assert not any(k.lower() == "proxy-authorization" for k in transport.calls[0]["headers"])

    huge = FakeResponse(200, b"x", headers={"Content-Length": str(cli.MAX_RESPONSE_BYTES + 1)})
    FakeTransport(_responses(huge)).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
    )
    assert rc != 0 and payload["error"]["code"] == "response_too_large"
    assert not (root / "quote-request.json").exists()

    huge_body = FakeResponse(200, b"x" * (cli.MAX_RESPONSE_BYTES + 1), headers={})
    FakeTransport(_responses(huge_body)).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
    )
    assert rc != 0 and payload["error"]["code"] == "response_too_large"

    for raw in (b'{"schema_version":1,"schema_version":1}', b'{"schema_version":NaN}'):
        FakeTransport(_responses(FakeResponse(200, raw, headers={}))).install(monkeypatch)
        rc, payload, _, _ = _run(
            capsys, "quote-request", "--port", "18443", "--work-dir", root,
            "--team-id", TEAM, "--job-id", JOB,
        )
        assert rc != 0 and payload["error"]["code"] == "json_invalid"

    for bad_port in ("0", "65536", "1.5", "abc"):
        transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
        rc, payload, _, _ = _run(
            capsys, "quote-request", "--port", bad_port, "--work-dir", root,
            "--team-id", TEAM, "--job-id", JOB,
        )
        assert rc != 0 and payload["error"]["code"] == "invalid_port"
        assert transport.calls == []


def test_path_confinement_and_private_workdir(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)

    rc, payload, _, _ = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", "relative",
        "--team-id", TEAM, "--job-id", JOB,
    )
    assert rc != 0 and payload["error"]["code"] == "invalid_work_dir"

    for bad_id in ("../team", "team/other", "team other", ""):
        rc, payload, _, _ = _run(
            capsys, "quote-request", "--port", "18443", "--work-dir", root,
            "--team-id", bad_id, "--job-id", JOB,
        )
        assert rc != 0 and payload["error"]["code"] == "invalid_identifier"

    outside = tmp_path / "outside.json"
    for out in ("../escape.json", str(outside)):
        rc, payload, _, _ = _run(
            capsys, "quote-request", "--port", "18443", "--work-dir", root,
            "--team-id", TEAM, "--job-id", JOB, "--out", out,
        )
        assert rc != 0 and payload["error"]["code"] == "path_escape"
        assert not outside.exists()

    try:
        os.symlink(tmp_path, root / "link")
    except (OSError, NotImplementedError):
        pass
    else:
        rc, payload, _, _ = _run(
            capsys, "quote-request", "--port", "18443", "--work-dir", root,
            "--team-id", TEAM, "--job-id", JOB, "--out", "link/escape.json",
        )
        assert rc != 0 and payload["error"]["code"] == "path_escape"

    _write_json(root / "claimed.json", _snapshot())
    _write_json(root / "report.json", _report())
    _write_private(root / "receipt.bin", b"receipt")

    for args in (
        ("--report-file", "../report.json", "--receipt-file", "receipt.bin", "--cost-cents", "1"),
        ("--report-file", "report.json", "--receipt-file", str(tmp_path / "outside.bin"), "--cost-cents", "1"),
        ("--report-file", "report.json", "--receipt-file", "receipt.bin", "--cost-cents", "1", "--claimed-file", "../claimed.json"),
    ):
        rc, payload, _, _ = _run(
            capsys, "submit", "--port", "18443", "--work-dir", root, *args,
        )
        assert rc != 0 and payload["error"]["code"] == "path_escape"
        assert transport.calls == []
    assert not outside.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits only")
def test_posix_workdir_must_be_private(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)
    os.chmod(root, 0o755)
    transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
    rc, payload, _, _ = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
    )
    assert rc != 0 and payload["error"]["code"] == "work_dir_not_private"
    assert transport.calls == []


def test_secret_scope_and_missing_tokens(monkeypatch, tmp_path, capsys):
    _set_tokens(monkeypatch)
    root = _workdir(tmp_path)

    for env_name, code in ((cli.CONTROL_ENV, "control_token_unavailable"),):
        monkeypatch.delenv(env_name, raising=False)
        transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
        rc, payload, out, err = _run(
            capsys, "quote-request", "--port", "18443", "--work-dir", root,
            "--team-id", TEAM, "--job-id", JOB,
        )
        assert rc != 0 and payload["error"]["code"] == code
        assert transport.calls == []
        assert CONTROL_TOKEN not in out + err and WORKER_TOKEN not in out + err
        _set_tokens(monkeypatch)

    monkeypatch.delenv(cli.WORKER_ENV, raising=False)
    transport = FakeTransport(lambda call: (_ for _ in ()).throw(AssertionError("no call"))).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "claim", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB, "--spec-hash", SPEC_HASH, "--quote-digest", QUOTE,
    )
    assert rc != 0 and payload["error"]["code"] == "worker_token_unavailable"
    assert transport.calls == []
    assert CONTROL_TOKEN not in out + err and WORKER_TOKEN not in out + err
    _set_tokens(monkeypatch)

    leaky_claim = _snapshot(experimentId=WORKER_TOKEN)
    FakeTransport(_responses(leaky_claim)).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "claim", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB, "--spec-hash", SPEC_HASH, "--quote-digest", QUOTE,
    )
    assert rc != 0 and payload["error"]["code"] == "secret_blocked"
    assert not (root / "claimed.json").exists()
    assert WORKER_TOKEN not in out + err and CONTROL_TOKEN not in out + err

    leaky_http = FakeResponse(500, {"detail": LEAK_MARKER + CONTROL_TOKEN + WORKER_TOKEN})
    FakeTransport(_responses(leaky_http)).install(monkeypatch)
    rc, payload, out, err = _run(
        capsys, "quote-request", "--port", "18443", "--work-dir", root,
        "--team-id", TEAM, "--job-id", JOB,
    )
    assert rc != 0 and payload["error"]["code"] == "http_500"
    assert not (root / "quote-request.json").exists()
    assert LEAK_MARKER not in out + err
    assert CONTROL_TOKEN not in out + err and WORKER_TOKEN not in out + err
