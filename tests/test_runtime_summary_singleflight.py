from __future__ import annotations

import threading

from core.web.services import runtime_service


def test_runtime_summary_http_requests_share_initial_computation(monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def build_summary():
        nonlocal calls
        calls += 1
        started.set()
        assert release.wait(timeout=2)
        return {"status": "ready"}

    runtime_service._reset_runtime_summary_http_cache()
    monkeypatch.setattr(runtime_service, "get_runtime_summary", build_summary)

    first = runtime_service.get_runtime_summary_http_future()
    assert started.wait(timeout=1)
    second = runtime_service.get_runtime_summary_http_future()

    assert first is second
    assert calls == 1
    release.set()
    assert first.result(timeout=1) == {"status": "ready"}

    cached = runtime_service.get_runtime_summary_http_future()
    assert cached.done()
    assert cached.result() == {"status": "ready"}
    assert calls == 1
    runtime_service._reset_runtime_summary_http_cache()


def test_runtime_summary_http_returns_stale_snapshot_while_refreshing(monkeypatch):
    refresh_started = threading.Event()
    refresh_release = threading.Event()

    runtime_service._reset_runtime_summary_http_cache()
    runtime_service._RUNTIME_SUMMARY_HTTP_SNAPSHOT = {"status": "stale"}
    runtime_service._RUNTIME_SUMMARY_HTTP_SNAPSHOT_AT = 0.0

    def refresh_summary():
        refresh_started.set()
        assert refresh_release.wait(timeout=2)
        return {"status": "fresh"}

    monkeypatch.setattr(runtime_service, "get_runtime_summary", refresh_summary)

    stale = runtime_service.get_runtime_summary_http_future()
    assert stale.done()
    assert stale.result() == {"status": "stale"}
    assert refresh_started.wait(timeout=1)

    concurrent = runtime_service.get_runtime_summary_http_future()
    assert concurrent.done()
    assert concurrent.result() == {"status": "stale"}
    refresh_release.set()
    runtime_service._RUNTIME_SUMMARY_HTTP_INFLIGHT.result(timeout=1)
    runtime_service._reset_runtime_summary_http_cache()


def test_session_release_invalidates_only_a_summary_counting_that_session(monkeypatch):
    from core.web.services import session_service
    from core.web.services.session import runtime_glue

    monkeypatch.setattr(session_service, "_RUNNING_SESSION_IDS", {"s1", "s2"})
    monkeypatch.setattr(session_service, "_SESSION_ACTIVE_TURN_IDS", {"s1": "turn-1", "s2": "turn-2"})
    monkeypatch.setattr(session_service, "_SESSION_ACTIVE_TURN_LEASES", {})
    runtime_service._reset_runtime_summary_http_cache()
    snapshot = {"workRuns": {"activeItems": {"chat_turn": [{"sessionId": "s1", "runId": "turn-1"}]}}}
    monkeypatch.setattr(runtime_service, "_RUNTIME_SUMMARY_HTTP_SNAPSHOT", snapshot)
    monkeypatch.setattr(runtime_service, "_RUNTIME_SUMMARY_HTTP_SNAPSHOT_AT", runtime_service.time.monotonic())
    runtime_glue._set_session_running("s1", False, turn_id="older")
    runtime_glue._set_session_running("s2", False)
    assert runtime_service.get_runtime_summary_http_future().result() is snapshot
    runtime_glue._set_session_running("s1", False)
    assert runtime_service._RUNTIME_SUMMARY_HTTP_SNAPSHOT is None


def test_refresh_started_before_completion_cannot_republish_the_finished_run(monkeypatch):
    stale = {"workRuns": {"active": {"chat_turn": {"sessionId": "s1", "runId": "turn-1"}}}}
    refresh = runtime_service.Future()
    refresh.add_done_callback(runtime_service._commit_runtime_summary_http_snapshot)
    monkeypatch.setattr(runtime_service, "_RUNTIME_SUMMARY_HTTP_SNAPSHOT", stale)
    monkeypatch.setattr(runtime_service, "_RUNTIME_SUMMARY_HTTP_INFLIGHT", refresh)
    runtime_service.invalidate_finished_chat_summary("s1", "turn-1")
    refresh.set_result(stale)
    assert runtime_service._RUNTIME_SUMMARY_HTTP_SNAPSHOT is None
    assert runtime_service._RUNTIME_SUMMARY_HTTP_INFLIGHT is None
