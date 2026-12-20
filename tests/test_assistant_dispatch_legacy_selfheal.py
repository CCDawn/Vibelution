"""Legacy dispatch records (pre-capabilityMinted) self-heal to never-submitted.

UNKNOWN_REQUEST from ``get_task_for_request`` proves the shared ledger holds
no durable credential for the request, so a legacy unconfirmed record was
never submitted. Marking ``capabilityMinted=False`` is retry-neutral — the
retry path already treats unmarked records as never minted — and stops the
per-minute heartbeat/patrol from re-querying the backend forever.
"""

from __future__ import annotations

import json
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from core.assistant_runtime.dispatch import DispatchError, DispatchService
from core.external_agent.backend_client import BackendClientError


class LookupProbe:
    """Client probe faithful to the credential-ledger semantics.

    ``get_task_for_request`` raises UNKNOWN_REQUEST when the local ledger
    holds no durable credential for the request and TASK_NOT_FOUND when a
    credential exists but the backend does not know the request — the real
    client contract the heal decision rests on.
    """

    def __init__(self) -> None:
        self.diagnostics_error = False
        self.start_error = False
        self.calls: list[tuple[str, dict[str, Any]]] = []
        # Request ids with a durable credential in the local ledger.
        self.capabilities: set[str] = set()

    def factory(self, project_root: Path, **kwargs: Any):
        probe = self

        class Client:
            async def diagnostics(self):
                probe.calls.append(("diagnostics", {}))
                if probe.diagnostics_error:
                    raise BackendClientError("private token and path", code="RUNTIME_IDENTITY_MISMATCH")
                return {"status": "healthy"}

            async def start_task(self, **kwargs):
                probe.calls.append(("start", kwargs))
                request_id = str(kwargs.get("client_request_id") or "")
                if kwargs.get("require_existing_capability") and request_id not in probe.capabilities:
                    raise BackendClientError("no durable credential for this request", code="UNKNOWN_REQUEST")
                probe.capabilities.add(request_id)
                if probe.start_error:
                    raise BackendClientError("secret transport detail", code="BACKEND_UNAVAILABLE")
                return {"taskId": "eat-1", "status": "running", "pollAfterMs": 500}

            async def task_capability_present(self, *, client_request_id):
                return str(client_request_id) in probe.capabilities

            async def get_task_for_request(self, **kwargs):
                probe.calls.append(("lookup", kwargs))
                if str(kwargs.get("client_request_id") or "") not in probe.capabilities:
                    raise BackendClientError("no durable credential for this request", code="UNKNOWN_REQUEST")
                raise BackendClientError("request not accepted", code="TASK_NOT_FOUND")

            async def heartbeat_task(self, *, task_id):
                probe.calls.append(("heartbeat", {"task_id": task_id}))

            async def get_task(self, **kwargs):
                probe.calls.append(("get", kwargs))
                return {"taskId": kwargs["task_id"], "status": "running"}

            def shutdown(self):
                raise AssertionError("ordinary adapter operations must never shut down native tasks")

        return Client()


def adapter(tmp_path: Path, probe: LookupProbe) -> DispatchService:
    return DispatchService(tmp_path / "profile", {"project-a": tmp_path / "project"}, client_factory=probe.factory)


@pytest.fixture
def journal_source(monkeypatch):
    from core.assistant_runtime import native

    runtime = {"agentId": "assistant-a", "sessionId": "own-session", "turnId": "turn-a"}
    source = {**runtime, "eventId": "user-a", "content": "只回复 E3_RECEIPT_3E159D2DFC294ED1"}
    monkeypatch.setattr(native, "read_task_source", lambda caller, *, source_ref=None: deepcopy(source))
    monkeypatch.setattr(native, "read_recent_operator_messages",
                        lambda caller, **_: [{**deepcopy(source), "sequence": 2,
                                              "timestampMs": int(time.time() * 1000)}])
    return runtime, source


def _strip_capability_flag(service: DispatchService, dispatch_id: str) -> None:
    """Rewind a record to the pre-capabilityMinted on-disk shape."""
    path = service._path(dispatch_id)
    stored = json.loads(path.read_text(encoding="utf-8"))
    del stored["capabilityMinted"]
    path.write_text(json.dumps(stored), encoding="utf-8")


def _set_capability_flag(service: DispatchService, dispatch_id: str, value: Any) -> Path:
    path = service._path(dispatch_id)
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["capabilityMinted"] = value
    path.write_text(json.dumps(stored), encoding="utf-8")
    return path


async def _legacy_never_submitted(tmp_path, probe, journal_source, dispatch_id):
    """Create a legacy record whose first dispatch was blocked pre-submission."""
    runtime, _ = journal_source
    probe.diagnostics_error = True
    service = adapter(tmp_path, probe)
    with pytest.raises(DispatchError):
        await service.dispatch_from_source("project-a", agent_id="coder", dispatch_id=dispatch_id,
            runtime=runtime, task_source={})
    stored = json.loads(service._path(dispatch_id).read_text(encoding="utf-8"))
    assert stored["capabilityMinted"] is False and stored["nativeTaskId"] == ""
    assert probe.capabilities == set()  # no credential was ever minted
    _strip_capability_flag(service, dispatch_id)
    probe.diagnostics_error = False
    probe.calls.clear()
    return adapter(tmp_path, probe)


@pytest.mark.anyio
async def test_reconcile_heals_legacy_unknown_request_as_never_submitted(tmp_path, journal_source):
    probe = LookupProbe()
    service = await _legacy_never_submitted(tmp_path, probe, journal_source, "legacy-heal")
    row = await service.reconcile("legacy-heal")
    assert row["lastError"]["code"] == "DISPATCH_NOT_SUBMITTED"
    assert row["nativeTaskId"] == ""
    stored = json.loads(service._path("legacy-heal").read_text(encoding="utf-8"))
    assert stored["capabilityMinted"] is False
    assert stored["lastError"]["code"] == "DISPATCH_NOT_SUBMITTED"
    assert stored["clientRequestId"] == "launcher-assistant:legacy-heal"
    assert not any(name == "start" for name, _ in probe.calls)  # never auto-resubmits
    assert [name for name, _ in probe.calls] == ["diagnostics", "lookup"]
    # The healed record is now treated as explicitly never submitted: the next
    # reconcile performs no backend traffic at all (not even the diagnostics gate).
    probe.calls.clear()
    healed = await service.reconcile("legacy-heal")
    assert healed["lastError"]["code"] == "DISPATCH_NOT_SUBMITTED"
    assert probe.calls == []


@pytest.mark.anyio
async def test_heartbeat_and_patrol_heal_legacy_unknown_request_as_never_submitted(tmp_path, journal_source):
    probe = LookupProbe()
    service = await _legacy_never_submitted(tmp_path, probe, journal_source, "legacy-patrol")
    rows = await service.heartbeat()
    row = next(row for row in rows if row["dispatchId"] == "legacy-patrol")
    assert row["lastError"]["code"] == "DISPATCH_NOT_SUBMITTED"
    stored = json.loads(service._path("legacy-patrol").read_text(encoding="utf-8"))
    assert stored["capabilityMinted"] is False
    assert stored["lastError"]["code"] == "DISPATCH_NOT_SUBMITTED"
    assert [name for name, _ in probe.calls] == ["diagnostics", "lookup"]
    # The next patrol round skips the healed record without any backend traffic.
    probe.calls.clear()
    rows = await service.heartbeat()
    row = next(row for row in rows if row["dispatchId"] == "legacy-patrol")
    assert row["lastError"]["code"] == "DISPATCH_NOT_SUBMITTED"
    assert probe.calls == []


@pytest.mark.anyio
async def test_reconcile_keeps_task_not_found_denial_for_legacy_records(tmp_path, journal_source):
    probe = LookupProbe()
    service = await _legacy_never_submitted(tmp_path, probe, journal_source, "legacy-tnf")
    # A durable credential exists but the backend does not know the request:
    # the record may have reached the backend, so the denial must stay.
    probe.capabilities.add("launcher-assistant:legacy-tnf")
    row = await service.reconcile("legacy-tnf")
    assert row["lastError"]["code"] == "TASK_NOT_FOUND"
    stored = json.loads(service._path("legacy-tnf").read_text(encoding="utf-8"))
    assert "capabilityMinted" not in stored  # the flag is never written back
    assert stored["lastError"]["code"] == "TASK_NOT_FOUND"
    # Legacy TASK_NOT_FOUND keeps the original behavior: every round re-queries.
    probe.calls.clear()
    row = await service.reconcile("legacy-tnf")
    assert row["lastError"]["code"] == "TASK_NOT_FOUND"
    assert [name for name, _ in probe.calls] == ["diagnostics", "lookup"]


@pytest.mark.anyio
async def test_patrol_keeps_task_not_found_denial_for_legacy_records(tmp_path, journal_source):
    probe = LookupProbe()
    service = await _legacy_never_submitted(tmp_path, probe, journal_source, "legacy-tnf-patrol")
    probe.capabilities.add("launcher-assistant:legacy-tnf-patrol")
    rows = await service.heartbeat()
    row = next(row for row in rows if row["dispatchId"] == "legacy-tnf-patrol")
    assert row["lastError"]["code"] == "TASK_NOT_FOUND"
    assert row["lastError"]["message"] == "Native task observation failed."
    stored = json.loads(service._path("legacy-tnf-patrol").read_text(encoding="utf-8"))
    assert "capabilityMinted" not in stored
    probe.calls.clear()
    rows = await service.heartbeat()
    row = next(row for row in rows if row["dispatchId"] == "legacy-tnf-patrol")
    assert row["lastError"]["code"] == "TASK_NOT_FOUND"
    assert [name for name, _ in probe.calls] == ["diagnostics", "lookup"]


@pytest.mark.anyio
async def test_minted_record_keeps_unknown_request_denial_without_heal(tmp_path, journal_source):
    runtime, _ = journal_source
    probe = LookupProbe()
    probe.start_error = True  # capability mints before the failure
    service = adapter(tmp_path, probe)
    with pytest.raises(DispatchError):
        await service.dispatch_from_source("project-a", agent_id="coder", dispatch_id="minted-lost",
            runtime=runtime, task_source={})
    stored = json.loads(service._path("minted-lost").read_text(encoding="utf-8"))
    assert stored["capabilityMinted"] is True
    probe.capabilities.clear()  # ledger loss after a real submission
    probe.calls.clear()
    resumed = adapter(tmp_path, probe)
    row = await resumed.reconcile("minted-lost")
    assert row["lastError"]["code"] == "UNKNOWN_REQUEST"
    rows = await resumed.heartbeat()
    row = next(row for row in rows if row["dispatchId"] == "minted-lost")
    assert row["lastError"]["code"] == "UNKNOWN_REQUEST"
    stored = json.loads(service._path("minted-lost").read_text(encoding="utf-8"))
    assert stored["capabilityMinted"] is True  # minted state is never downgraded
    assert "DISPATCH_NOT_SUBMITTED" not in json.dumps(stored)


@pytest.mark.anyio
@pytest.mark.parametrize("flag", [0, None, "", [], {}, 0.0],
                         ids=["zero", "null", "empty-string", "empty-list", "empty-object", "float-zero"])
async def test_abnormal_falsey_capability_flag_never_self_heals(tmp_path, journal_source, flag):
    probe = LookupProbe()
    dispatch_id = "invalid-flag"
    service = await _legacy_never_submitted(tmp_path, probe, journal_source, dispatch_id)
    path = _set_capability_flag(service, dispatch_id, flag)

    # The real refresh path must query the backend for the invalid shape, but
    # UNKNOWN_REQUEST cannot prove this record was never submitted.
    rows = await service._refresh_batch([dispatch_id], include_terminal=False)
    assert any(name == "lookup" and kwargs.get("client_request_id") == f"launcher-assistant:{dispatch_id}"
               for name, kwargs in probe.calls)
    assert rows[0]["lastError"]["code"] == "UNKNOWN_REQUEST"
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["capabilityMinted"] == flag and type(stored["capabilityMinted"]) is type(flag)
    assert stored["capabilityMinted"] is not False
    assert stored["lastError"]["code"] == "UNKNOWN_REQUEST"
    assert "DISPATCH_NOT_SUBMITTED" not in json.dumps(stored)

    # Reconcile takes the same conservative path and never downgrades the flag.
    probe.calls.clear()
    row = await service.reconcile(dispatch_id)
    assert any(name == "lookup" for name, _ in probe.calls)
    assert row["lastError"]["code"] == "UNKNOWN_REQUEST"
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["capabilityMinted"] == flag and type(stored["capabilityMinted"]) is type(flag)
    assert stored["capabilityMinted"] is not False
    assert stored["lastError"]["code"] == "UNKNOWN_REQUEST"
    assert "DISPATCH_NOT_SUBMITTED" not in json.dumps(stored)

    # Drain must not release an unresolved record carrying the malformed flag.
    probe.calls.clear()
    async with service.drain_fence() as fence:
        assert (await fence.observe())["drained"] is False
    assert any(name == "lookup" for name, _ in probe.calls)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["capabilityMinted"] == flag and type(stored["capabilityMinted"]) is type(flag)
    assert stored["capabilityMinted"] is not False
    assert stored["lastError"]["code"] == "UNKNOWN_REQUEST"
    assert "DISPATCH_NOT_SUBMITTED" not in json.dumps(stored)


@pytest.mark.anyio
async def test_confirmed_legacy_record_keeps_native_task_renewal(tmp_path, journal_source):
    runtime, _ = journal_source
    probe = LookupProbe()
    service = adapter(tmp_path, probe)
    result = await service.dispatch_from_source("project-a", agent_id="coder", dispatch_id="confirmed",
        runtime=runtime, task_source={})
    assert result["nativeTaskId"] == "eat-1"
    _strip_capability_flag(service, "confirmed")
    probe.calls.clear()
    resumed = adapter(tmp_path, probe)
    row = await resumed.reconcile("confirmed")
    assert row["nativeTaskId"] == "eat-1" and row["receipt"]["status"] == "running"
    assert row["lastError"] is None
    # A known task renews by id; the request lookup never runs.
    assert "lookup" not in [name for name, _ in probe.calls]
    assert "DISPATCH_NOT_SUBMITTED" not in json.dumps(
        json.loads(service._path("confirmed").read_text(encoding="utf-8")))
