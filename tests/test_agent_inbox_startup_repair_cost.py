import json
from contextlib import contextmanager

import pytest

from core.chat.conversation_store.repository import ConversationRepository
from core.ui import chat_state
from core.web.services import session_service


@pytest.fixture
def tmp_project(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    return tmp_path


def _fail_hydration(*_args, **_kwargs):
    pytest.fail("candidate lookup must not hydrate runtime or debug payloads")


def test_candidate_lookup_reads_only_native_runtime_metadata(tmp_project, monkeypatch):
    rows = [
        {"conversation_id": "queued", "last_turn_status": "queued"},
        {"conversation_id": "running", "last_turn_status": " RUNNING "},
        {"conversation_id": "stopping", "lastTurnStatus": "stopping"},
        {"conversation_id": "terminal", "last_turn_status": "stopped", "lastTurnStatus": "running"},
        {"conversation_id": "missing-status"},
    ]
    chat_state.save_chat_state(tmp_project, {"conversations": rows})
    monkeypatch.setattr(ConversationRepository, "get_chat_state", _fail_hydration)
    monkeypatch.setattr(ConversationRepository, "get_session_runtime_state", _fail_hydration)

    assert chat_state.list_unfinished_session_runtime_ids(tmp_project) == ["queued", "running", "stopping"]


def test_startup_imports_legacy_state_if_native_initialization_is_missing(tmp_project, monkeypatch):
    legacy_path = chat_state.chat_state_path(tmp_project)
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(json.dumps({"conversations": [
        {"conversation_id": "legacy", "last_turn_status": "running"},
    ]}), encoding="utf-8")
    monkeypatch.setattr(session_service.agent_directory_service, "scan_wakeable_agent_inbox_messages", lambda: {})

    summary = session_service.recover_wakeable_agent_inbox_messages_on_startup()

    assert summary["errorCount"] == 0
    repaired = chat_state.load_session_chat_state(tmp_project, "legacy")
    assert repaired["last_turn_status"] == "ready"
    assert repaired["runtime_notices"][0]["previousStatus"] == "running"
    assert list(legacy_path.parent.glob("chat_state.json.pre-sqlite.*.bak.json"))


def test_startup_reports_failed_legacy_import_and_continues_inbox_scan(tmp_project, monkeypatch):
    legacy_path = chat_state.chat_state_path(tmp_project)
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text("{invalid JSON", encoding="utf-8")
    calls = []

    def scan():
        calls.append("scan")
        return {"scannedAgentCount": 1}

    monkeypatch.setattr(session_service, "reconcile_stale_chat_turn_work_runs", lambda: calls.append("reconcile"))
    monkeypatch.setattr(session_service.agent_directory_service, "scan_wakeable_agent_inbox_messages", scan)

    summary = session_service.recover_wakeable_agent_inbox_messages_on_startup()

    assert summary["errorCount"] == 1
    assert summary["errorTypeCounts"] == {"ChatStateImportError": 1}
    assert summary["scannedAgentCount"] == 1
    assert calls == ["reconcile", "scan"]
    assert list(legacy_path.parent.glob("chat_state.json.corrupt.*.json"))


@pytest.mark.parametrize("reconciliation_fails", [False, True])
def test_empty_runtime_candidate_scan_only_takes_lock_for_work_run_reconciliation(
    tmp_project, monkeypatch, reconciliation_fails,
):
    chat_state.save_chat_state(tmp_project, {"conversations": [
        {"conversation_id": "terminal", "last_turn_status": "stopped"},
    ]})

    calls = []
    lookup = session_service.list_unfinished_session_runtime_ids

    @contextmanager
    def track_lock():
        calls.append("lock")
        try:
            yield
        finally:
            calls.append("unlock")

    def scan_metadata(root):
        calls.append("metadata")
        return lookup(root)

    def reconcile():
        calls.append("reconcile")
        if reconciliation_fails:
            raise OSError("test reconciliation failure")

    def scan():
        calls.append("scan")
        return {"scannedAgentCount": 1}

    monkeypatch.setattr(session_service, "_CHAT_STATE_LOCK", track_lock())
    monkeypatch.setattr(session_service, "list_unfinished_session_runtime_ids", scan_metadata)
    monkeypatch.setattr(session_service, "load_chat_state", _fail_hydration)
    monkeypatch.setattr(session_service, "load_session_chat_state", _fail_hydration)
    monkeypatch.setattr(session_service, "reconcile_stale_chat_turn_work_runs", reconcile)
    monkeypatch.setattr(session_service.agent_directory_service, "scan_wakeable_agent_inbox_messages", scan)

    summary = session_service.recover_wakeable_agent_inbox_messages_on_startup()

    assert calls == ["metadata", "lock", "reconcile", "unlock", "scan"]
    assert summary["scannedAgentCount"] == 1
    assert summary["errorCount"] == 0


def test_startup_repairs_only_stale_row_without_wakeable_messages(tmp_project, monkeypatch):
    chat_state.save_chat_state(tmp_project, {"conversations": [
        {"conversation_id": "stale", "last_turn_status": "running"},
        {"conversation_id": "ready", "last_turn_status": "ready"},
    ]})
    monkeypatch.setattr(session_service, "load_chat_state", _fail_hydration)
    monkeypatch.setattr(session_service.agent_directory_service, "scan_wakeable_agent_inbox_messages", lambda: {})
    touched = []
    load_one = session_service.load_session_chat_state
    save_one = session_service.save_session_chat_state

    def read(root, session_id):
        touched.append(("read", session_id))
        return load_one(root, session_id)

    def write(root, session_id, payload):
        touched.append(("write", session_id))
        save_one(root, session_id, payload)

    monkeypatch.setattr(session_service, "load_session_chat_state", read)
    monkeypatch.setattr(session_service, "save_session_chat_state", write)

    summary = session_service.recover_wakeable_agent_inbox_messages_on_startup()

    assert summary["errorCount"] == 0
    assert summary["wakeableMessageCount"] == 0
    assert touched == [("read", "stale"), ("write", "stale")]
    repaired = load_one(tmp_project, "stale")
    assert repaired["last_turn_status"] == "ready"
    assert repaired["runtime_notices"][0]["previousStatus"] == "running"


@pytest.mark.parametrize("terminal_before_lock", [False, True])
def test_startup_rechecks_candidate_and_owner_under_lock(tmp_project, monkeypatch, terminal_before_lock):
    chat_state.save_session_chat_state(tmp_project, "candidate", {"last_turn_status": "running"})
    transaction = session_service.chat_state_transaction
    held = False
    lock_entries = 0
    checks = []

    @contextmanager
    def transaction_after_concurrent_change(root, **kwargs):
        nonlocal held, lock_entries
        lock_entries += 1
        if lock_entries == 2 and terminal_before_lock:
            chat_state.save_session_chat_state(root, "candidate", {"last_turn_status": "stopped"})
        with transaction(root, **kwargs):
            held = True
            try:
                yield
            finally:
                held = False

    def running(session_id):
        checks.append(("owner", session_id, held))
        return held and not terminal_before_lock

    def read(root, session_id):
        assert held
        checks.append(("read", session_id, held))
        return chat_state.load_session_chat_state(root, session_id)

    monkeypatch.setattr(session_service, "chat_state_transaction", transaction_after_concurrent_change)
    monkeypatch.setattr(session_service, "_is_session_running", running)
    monkeypatch.setattr(session_service, "load_session_chat_state", read)
    monkeypatch.setattr(session_service, "save_session_chat_state", _fail_hydration)
    monkeypatch.setattr(session_service.agent_directory_service, "scan_wakeable_agent_inbox_messages", lambda: {})

    summary = session_service.recover_wakeable_agent_inbox_messages_on_startup()

    assert summary["errorCount"] == 0
    assert checks[:2] == [("owner", "candidate", False), ("read", "candidate", True)]
    assert checks[2:] == ([] if terminal_before_lock else [("owner", "candidate", True)])
    latest = chat_state.load_session_chat_state(tmp_project, "candidate")
    assert latest["last_turn_status"] == ("stopped" if terminal_before_lock else "running")
    assert not latest.get("runtime_notices")
