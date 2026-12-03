"""Settled history request rows never become paid patrol reports."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from core.assistant_runtime import patrol, runtime_watch
from core.assistant_runtime.dispatch import DispatchError
from core.assistant_runtime.management import ManagementAdapter
from core.assistant_runtime.runtime_watch import RuntimeWatchObserver, _digest
from tests.test_assistant_management_watch import install_context, refresh, watch
from tests.test_assistant_runtime_patrol import setup as dispatch_setup
from tests.test_assistant_runtime_watch_dormancy import StubDispatch


def _coded(recorder, receipt_code):
    async def raise_coded(*, action, request_id):
        recorder(("receipt", action, request_id))
        error = RuntimeError("SECRET store detail")
        error.code = receipt_code
        raise error
    return raise_coded


def _row(observer):
    return next(iter(observer._state["rows"].values()))


def _commands_source(observer):
    return observer._state["sources"][_digest(["project-a", "commands"])]


def test_three_missing_receipts_settle_unrecoverable_without_any_wake(watch, monkeypatch):
    root, dispatch, remote, runtime, add = watch
    ref = add("agent_archive", request="lost-original")
    association = dispatch.management._root / (dispatch.management._key("project-a", "agent_archive", "lost-original") + ".json")
    original_association = association.read_bytes()
    observer = runtime._runtime
    calls = install_context(runtime, monkeypatch)
    monkeypatch.setattr(remote, "management_receipt", _coded(remote.calls.append, "REQUEST_UNAVAILABLE"))
    assert refresh(runtime, 10000) == []
    item = observer._state["rows"][_digest(["management_request", ref])]
    # Failure counts accumulated under the old rule must not survive one
    # missing-receipt observation, or a later budget cancel could still turn
    # them into a paid requires_review wake.
    item.update(failures=2, failedAt=9900)
    assert refresh(runtime, 10061) == []
    assert item["failures"] == 0 and "failedAt" not in item and item["notFound"] == 2
    # A stale requires_review episode from an earlier pass is retracted, not rewoken.
    item.update(status="requires_review", failures=3, failedAt=9000)
    stale = observer._management_issue(item)[0]
    assert observer.current(stale)
    assert refresh(runtime, 10122) == []
    assert item["status"] == "unrecoverable" and item["notFound"] == 3
    assert item["failures"] == 0 and "failedAt" not in item
    assert not observer.current(stale)
    assert runtime.inspect([], now=10122)["wake"] == "none" and calls == []
    # Settled rows are skipped without any further receipt read.
    before = len(remote.calls)
    assert refresh(runtime, 10200) == []
    assert all(entry[0] != "receipt" for entry in remote.calls[before:])
    runtime.close()
    restarted = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    before = len(remote.calls)
    assert refresh(restarted, 10300) == []
    assert all(entry[0] != "receipt" for entry in remote.calls[before:])
    row = _row(restarted._runtime)
    assert row["status"] == "unrecoverable" and row["notFound"] == 3
    assert association.read_bytes() == original_association


def test_scope_denied_withholds_row_without_lane_denial_and_rereads_when_due(watch, monkeypatch):
    _, dispatch, remote, runtime, add = watch
    add("agent_purge", request="denied-original")
    observer = runtime._runtime
    calls = install_context(runtime, monkeypatch)
    monkeypatch.setattr(remote, "management_receipt", _coded(remote.calls.append, "SCOPE_DENIED"))
    assert refresh(runtime, 10000) == []
    item = _row(observer)
    assert item["status"] == "withheld"
    assert item["nextRetryAt"] == 10000 + runtime_watch._WITHHELD_RETRY_SECONDS
    assert item["failures"] == 0 and "failedAt" not in item and "notFound" not in item
    source = _commands_source(observer)
    assert source["coverage"] == "available" and "lastErrorCode" not in source
    assert runtime.inspect([], now=10000)["wake"] == "none" and calls == []
    # Before nextRetryAt the row is skipped entirely.
    before = len(remote.calls)
    assert refresh(runtime, 10100) == []
    assert all(entry[0] != "receipt" for entry in remote.calls[before:])
    # When due it is read again once and re-arms for another day.
    assert refresh(runtime, 10000 + runtime_watch._WITHHELD_RETRY_SECONDS) == []
    assert sum(entry[0] == "receipt" for entry in remote.calls[before:]) == 1
    assert _row(observer)["status"] == "withheld"
    assert _row(observer)["nextRetryAt"] == 10000 + 2 * runtime_watch._WITHHELD_RETRY_SECONDS


@pytest.mark.parametrize("code", ["SUBJECT_REVOKED", "MANAGEMENT_IDENTITY_ROTATED",
                                  "ORIGINAL_MANAGEMENT_IDENTITY_UNAVAILABLE", "RUNTIME_IDENTITY_MISMATCH"])
def test_identity_denials_keep_row_unavailable_and_lane_denied(watch, monkeypatch, code):
    _, dispatch, remote, runtime, add = watch
    add("team_update", request="revoked-original")
    observer = runtime._runtime
    monkeypatch.setattr(remote, "management_receipt", _coded(remote.calls.append, code))
    assert refresh(runtime, 10000) == []
    assert _row(observer)["status"] == "unavailable"
    source = _commands_source(observer)
    assert source["coverage"] == "partial" and source["lastErrorCode"] == code


def test_directory_partial_replaces_stale_denial_code_and_recovers(watch, monkeypatch, caplog):
    _, dispatch, remote, runtime, add = watch
    add("agent_archive", request="settled", receipt="completed")
    observer = runtime._runtime
    original_receipt = remote.management_receipt
    monkeypatch.setattr(remote, "management_receipt", _coded(remote.calls.append, "SUBJECT_REVOKED"))
    with caplog.at_level(logging.WARNING, logger=runtime_watch.__name__):
        assert refresh(runtime, 10000) == []
        source = _commands_source(observer)
        assert source["coverage"] == "partial" and source["lastErrorCode"] == "SUBJECT_REVOKED"
        # The directory turns partial without any denial: the stale identity
        # code must be replaced, logged once, and never left behind.
        original_listing = dispatch.management.list_requests
        def partial_page(**query):
            return {**original_listing(**query), "status": "partial"}
        monkeypatch.setattr(remote, "management_receipt", original_receipt)
        monkeypatch.setattr(dispatch.management, "list_requests", partial_page)
        assert refresh(runtime, 10100) == []
        assert source["coverage"] == "partial"
        assert source["lastErrorCode"] == "DIRECTORY_PARTIAL" and source["lastFailedAt"] == 10100
        assert refresh(runtime, 10200) == []
        assert sum("source_partial" in record.getMessage() for record in caplog.records) == 1
        assert sum("source_denied" in record.getMessage() for record in caplog.records) == 1
        # Recovery to a complete directory clears the label again.
        monkeypatch.setattr(dispatch.management, "list_requests", original_listing)
        assert refresh(runtime, 10300) == []
        assert source["coverage"] == "available"
        assert "lastErrorCode" not in source and "lastFailedAt" not in source


def test_legacy_records_keep_directory_ok_and_invalid_records_partial(tmp_path):
    writes = []

    class Client:
        async def management_action(self, **values):
            writes.append(values)
            raise DispatchError("Lost acknowledgement", code="BACKEND_UNAVAILABLE")

        async def management_receipt(self, **values):
            return {"action": values["action"], "requestId": values["request_id"], "status": "unknown"}

    async def call(_project_id, operation):
        return await operation(Client())

    adapter = ManagementAdapter(tmp_path, {"p": tmp_path / "project"}, call)
    with pytest.raises(DispatchError):
        asyncio.run(adapter.invoke("p", action="team_run", request_id="healthy", parameters={"goal": "x"}))
    root = tmp_path / "assistant_management"
    (root / ("0" * 64 + ".json")).write_text(json.dumps({"schemaVersion": 1, "fingerprint": "a" * 64}), encoding="utf-8")
    page = adapter.list_requests()
    assert page["status"] == "ok"
    assert page["requests"] == [{"projectId": "p", "action": "team_run", "requestId": "healthy"}]
    assert page["coverage"] == {"kind": "local_associations", "historyComplete": False,
                                "legacyUnrecoverable": 1, "invalidRecords": 0}
    (root / ("1" * 64 + ".json")).write_text("not json", encoding="utf-8")
    page = adapter.list_requests()
    assert page["status"] == "partial"
    assert page["coverage"]["legacyUnrecoverable"] == 1 and page["coverage"]["invalidRecords"] == 1


def test_patrol_status_counts_unrecoverable_and_withheld_requests(watch, monkeypatch):
    _, dispatch, remote, runtime, add = watch
    add("agent_archive", request="lost-a")
    add("agent_archive", request="lost-b")
    add("agent_purge", request="held-a")
    observer = runtime._runtime
    calls = install_context(runtime, monkeypatch)

    def receipt(*, action, request_id):
        error = RuntimeError("SECRET store detail")
        error.code = "REQUEST_UNAVAILABLE" if action == "agent_archive" else "SCOPE_DENIED"
        raise error

    monkeypatch.setattr(remote, "management_receipt", receipt)
    # One row per commands visit: the two archive rows each need three
    # observations to settle; the purge row withholds on its first read.
    for now in range(10000, 10009):
        assert refresh(runtime, now) == []
    statuses = [row["status"] for row in observer._state["rows"].values()]
    assert statuses.count("unrecoverable") == 2 and statuses.count("withheld") == 1
    status = runtime.platform_observation
    assert status["unrecoverableRequests"] == 2 and status["withheldRequests"] == 1
    assert calls == []


def test_state_loader_accepts_settled_row_states_and_old_files(tmp_path):
    dispatch = StubDispatch(tmp_path)
    binding = _digest(str(tmp_path / "project-a"))
    ref = {"projectId": "project-a", "action": "team_update", "requestId": "old-1"}
    key = _digest(["management_request", ref])
    settled = {"projectId": "project-a", "runtimeKind": "management_request", "binding": binding,
               "ref": ref, "status": "unrecoverable", "changedAt": 1000.0, "failures": 0,
               "lastSeen": 2000.0, "notFound": 3}

    def write_row(row):
        (tmp_path / "runtime-watch.json").write_text(json.dumps(
            {"schemaVersion": 1, "cursor": 0, "sources": {}, "rows": {key: row}}), encoding="utf-8")

    write_row(settled)
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    assert observer._state["rows"][key]["status"] == "unrecoverable"
    write_row({**settled, "status": "withheld", "notFound": 1,
               "nextRetryAt": 1000.0 + runtime_watch._WITHHELD_RETRY_SECONDS})
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    assert observer._state["rows"][key]["status"] == "withheld"
    # Old files without the new fields still load.
    write_row({k: value for k, value in settled.items() if k not in ("status", "notFound", "lastSeen")}
              | {"status": "observing"})
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    assert observer._state["rows"][key]["status"] == "observing"
    for bad in ({"notFound": -1}, {"notFound": True}, {"notFound": 1.5}, {"notFound": "2"},
                {"nextRetryAt": "soon"}, {"status": "unknown!state"}):
        write_row({**settled, **bad})
        with pytest.raises(RuntimeError, match="runtime_watch_state_invalid"):
            RuntimeWatchObserver(dispatch, tmp_path)
