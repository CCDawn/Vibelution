"""Durable dispatch identity survives retries and ambiguous admission crashes."""
from concurrent.futures import ThreadPoolExecutor
import pytest
from core.web.services import cli_agent_task_kernel as kernel
from core.web.services import cli_agent_terminal_service as terminals


@pytest.fixture
def task_owner(monkeypatch, tmp_path):
    monkeypatch.setattr(kernel, "TASK_STATE_DIR", tmp_path / "tasks")
    monkeypatch.setattr(kernel, "_ensure_watcher_started", lambda: None)
    monkeypatch.setattr(kernel, "_finalize_task_result", lambda *a, **kw: None)
    writes = []
    monkeypatch.setattr(terminals, "write_cli_agent_terminal_input", lambda *args: writes.append(args))
    args = dict(terminal_session={"terminalSessionId": "cli-one", "sourceSessionId": "session-one", "adapterId": "codex_code", "alive": True, "status": "running"}, task="inspect project", timeout_seconds=60, output_limit=2000, client_request_id="management-original")
    return args, writes


def test_concurrent_retries_send_input_once_and_recover_after_cache_reset(task_owner):
    args, writes = task_owner
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: kernel.submit_cli_agent_task(**args), range(8)))
    assert len(writes) == 1
    assert len({result["taskId"] for result in results}) == 1
    kernel._STORE_CACHE.clear()
    state = kernel.read_cli_agent_task_for_request(args["client_request_id"])
    assert state["taskId"] == results[0]["taskId"]
    args["terminal_session"]["alive"] = False
    assert kernel.submit_cli_agent_task(**args)["taskId"] == state["taskId"]
    assert len(writes) == 1


def test_reusing_request_id_for_changed_task_is_rejected(task_owner):
    args, writes = task_owner
    kernel.submit_cli_agent_task(**args)
    result = kernel.submit_cli_agent_task(**{**args, "task": "different task"})
    assert result["code"] == "CLI_AGENT_TASK_REQUEST_CONFLICT"
    assert len(writes) == 1


def test_ambiguous_registered_task_is_never_resent(task_owner, monkeypatch):
    args, writes = task_owner
    def crash(*_):
        raise KeyboardInterrupt("crash before transport acknowledgement")
    monkeypatch.setattr(terminals, "write_cli_agent_terminal_input", crash)
    with pytest.raises(KeyboardInterrupt):
        kernel.submit_cli_agent_task(**args)
    original = kernel.read_cli_agent_task_for_request(args["client_request_id"])
    assert original["status"] == "queued"
    monkeypatch.setattr(terminals, "write_cli_agent_terminal_input", lambda *a: writes.append(a))
    result = kernel.submit_cli_agent_task(**args)
    assert result["taskId"] == original["taskId"]
    assert result["internalStatus"] == "queued"
    assert writes == []


def test_startup_restarts_watchdog_for_unconfirmed_active_request(task_owner, monkeypatch):
    args, _ = task_owner
    kernel.submit_cli_agent_task(**args)
    started = []
    monkeypatch.setattr(kernel, "_PENDING_FINALIZATIONS", {})
    monkeypatch.setattr(kernel, "_ensure_watcher_started", lambda: started.append(True))
    monkeypatch.setattr(terminals, "get_cli_agent_terminal_session", lambda _: args["terminal_session"])
    report = kernel.recover_pending_cli_agent_task_results_on_startup()
    assert report == {"pendingResultCount": 0, "activeTaskCount": 1}
    assert started == [True]


def test_restart_settles_lost_owner_without_resending(task_owner, monkeypatch):
    args, writes = task_owner
    args["terminal_session"]["processStartedAt"] = "old-generation"
    first = kernel.submit_cli_agent_task(**args)
    monkeypatch.setattr(kernel, "_PENDING_FINALIZATIONS", {})
    monkeypatch.setattr(terminals, "get_cli_agent_terminal_session", lambda _: {
        **args["terminal_session"], "processStartedAt": "new-generation"})
    report = kernel.recover_pending_cli_agent_task_results_on_startup()
    assert report["activeTaskCount"] == 0
    original = kernel.read_cli_agent_task_for_request(args["client_request_id"])
    assert original["taskId"] == first["taskId"]
    assert original["code"] == "CLI_AGENT_TERMINAL_UNCONFIRMED"
    assert len(writes) == 1


def test_old_process_cannot_feed_or_close_task_of_new_generation(task_owner):
    args, _ = task_owner
    args["terminal_session"]["processStartedAt"] = "new-generation"
    result = kernel.submit_cli_agent_task(**args)
    stale = {**args["terminal_session"], "processStartedAt": "old-generation"}
    kernel.ingest_terminal_output(stale, "old output")
    kernel.mark_terminal_closed(stale)
    current = kernel._read_task_state(result["taskId"])
    assert current["status"] == "sent"
    assert current["output"] == ""
