from types import SimpleNamespace

import pytest

from core.web.services import runtime_service


def test_restart_guard_excludes_dead_chat_snapshot_and_keeps_current_work(monkeypatch):
    stale_chat = {"runId": "crashed", "status": "running", "ownerPid": 1234, "ownerCreateTime": 321.5}
    persisted_queue_item = {**stale_chat, "runId": "queued-before-crash", "status": "queued"}
    work_runs = {"active": {"chat_turn": stale_chat}, "activeItems": {"chat_turn": [persisted_queue_item]}}
    monkeypatch.setattr(runtime_service, "_work_run_summary", lambda: work_runs)
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda: [persisted_queue_item])
    monkeypatch.setattr(runtime_service, "recorded_process_owner_is_gone", lambda pid, created: (pid, created) == (1234, 321.5))

    assert runtime_service._restart_guard_active_work_runs() == []
    assert work_runs["active"]["chat_turn"] is stale_chat

    work_runs["activeItems"]["chat_turn"].append({"runId": "live", "status": "running", "sessionId": "s"})

    assert [item["runId"] for item in runtime_service._restart_guard_active_work_runs()] == ["live"]


@pytest.fixture
def operator_retire_owners(monkeypatch):
    calls = []
    events = []
    owner_names = (
        "_stop_additional_work_for_restart",
        "_stop_active_evolution_runs_before_shutdown",
        "_stop_active_source_collection_runs_before_shutdown",
        "_stop_active_chat_room_rounds_before_shutdown",
        "_stop_active_chat_turns_before_shutdown",
    )
    for name in owner_names:
        def stop_owner(*, owner=name, **kwargs):
            calls.append((owner, kwargs))
            return [{"kind": owner, "status": "stopped"}]

        monkeypatch.setattr(runtime_service, name, stop_owner)
    monkeypatch.setattr(runtime_service, "get_web_language", lambda: "en")
    monkeypatch.setattr(
        runtime_service, "_restart_guard_active_work_runs",
        lambda: [] if len(calls) == len(owner_names) else [{"kind": "chat_turn", "runId": "active"}],
    )
    monkeypatch.setattr(runtime_service, "_schedule_local_backend_exit", lambda: calls.append(("exit", {})))
    monkeypatch.setattr(runtime_service, "_record_shutdown_event", lambda code, **kwargs: events.append((code, kwargs)))

    def unexpected_lifecycle_write(*args, **kwargs):
        raise AssertionError("Electron retirement must not submit another lifecycle operation")

    monkeypatch.setattr(runtime_service, "ensure_daemon_running", unexpected_lifecycle_write)
    monkeypatch.setattr(runtime_service, "submit_command", unexpected_lifecycle_write)
    return calls, events


@pytest.mark.parametrize("action", ["restart"])
def test_operator_retire_stops_task_owners_and_preserves_source(operator_retire_owners, action):
    calls, events = operator_retire_owners
    source = f"electron_user_{action}"

    response = runtime_service.request_runtime_shutdown(
        body_present=True, source=source, reason=f"user_{action}", interrupt_active_work=True,
    )

    assert response["mode"] == "local_retire"
    assert response["accepted"] is True
    assert [name for name, _ in calls] == [
        "_stop_additional_work_for_restart",
        "_stop_active_evolution_runs_before_shutdown",
        "_stop_active_source_collection_runs_before_shutdown",
        "_stop_active_chat_room_rounds_before_shutdown",
        "_stop_active_chat_turns_before_shutdown",
        "exit",
    ]
    assert len({kwargs["deadline"] for _, kwargs in calls[:-1]}) == 1
    assert calls[-2][1]["persist_partials"] is True
    assert response["chatTurns"][0]["status"] == "stopped"
    assert response["otherWorkRuns"][0]["status"] == "stopped"
    assert [code for code, _ in events] == [f"runtime.shutdown.user_{action}_paused", "runtime.shutdown.accepted"]
    assert all(event["fields"]["source"] == source for _, event in events)


@pytest.mark.parametrize("source,reason,interrupt,body_present,stop_manager", [
    ("web_ui", "user_close", True, True, False),
    ("electron_user_close", "user_restart", True, True, False),
    ("electron_user_restart", "user_close", True, True, False),
    ("electron_user_close", "user_close", False, True, False),
    ("electron_user_close", "user_close", True, False, False),
    ("electron_user_close", "user_close", True, True, True),
])
def test_operator_close_requires_exact_authorization(
    operator_retire_owners, source, reason, interrupt, body_present, stop_manager,
):
    calls, _ = operator_retire_owners

    with pytest.raises(runtime_service.RuntimeRestartActiveWorkBlocked):
        runtime_service.request_runtime_shutdown(
            body_present=body_present, source=source, reason=reason,
            interrupt_active_work=interrupt, stop_manager=stop_manager,
        )

    assert calls == []


@pytest.mark.parametrize("action", ["restart"])
def test_operator_retire_does_not_claim_saved_state_when_owner_times_out(
    monkeypatch, operator_retire_owners, action,
):
    calls, events = operator_retire_owners
    monkeypatch.setattr(
        runtime_service, "_stop_active_chat_turns_before_shutdown",
        lambda **kwargs: [{"kind": "chat_turn", "status": "timeout", "error": "chat_turn_stop_wait_timeout"}],
    )

    with pytest.raises(runtime_service.RuntimeRestartPauseFailed) as failure:
        runtime_service.request_runtime_shutdown(
            body_present=True, source=f"electron_user_{action}", reason=f"user_{action}", interrupt_active_work=True,
        )

    assert failure.value.results[0]["error"] == "chat_turn_stop_wait_timeout"
    assert all(name != "exit" for name, _ in calls)
    assert events[-1][0] == f"runtime.shutdown.user_{action}_pause_failed"
    assert events[-1][1]["fields"]["source"] == f"electron_user_{action}"


@pytest.fixture
def user_close_owners(monkeypatch):
    from core.web.services import runtime_service_user_close as close

    calls = []
    events = []
    for name in ("_stop_autonomous", "_stop_formal_review", "_stop_sources", "_stop_rooms", "_stop_chat_turns"):
        monkeypatch.setattr(close, name, lambda *args, owner=name: calls.append(owner) or [{"kind": owner, "status": "stopped"}])
    for name in ("_force_cancel_self_evolution_for_shutdown", "_force_cancel_supervised_evolution_for_shutdown", "_force_cancel_supervised_worktree_evolution_for_shutdown"):
        monkeypatch.setattr(runtime_service, name, lambda *args, owner=name: calls.append(owner) or [{"status": "cancelled"}])
    monkeypatch.setattr(close, "_remaining_work", lambda deadline: [])
    monkeypatch.setattr(runtime_service, "get_web_language", lambda: "en")
    monkeypatch.setattr(runtime_service, "_schedule_local_backend_exit", lambda: calls.append("exit"))
    monkeypatch.setattr(runtime_service, "_record_shutdown_event", lambda code, **kwargs: events.append((code, kwargs)))
    return close, calls, events


def _request_user_close():
    return runtime_service.request_runtime_shutdown(
        body_present=True, source="electron_user_close", reason="user_close", interrupt_active_work=True,
    )


def test_user_close_stops_all_owners_without_using_restart_harvest(monkeypatch, user_close_owners):
    close, calls, events = user_close_owners
    monkeypatch.setattr(runtime_service, "_retire_for_user_restart", lambda *args, **kwargs: pytest.fail("restart cleanup used"))
    response = _request_user_close()

    assert response["accepted"] is True
    assert len(calls) == 9
    assert calls[-1] == "exit"
    assert response["chatTurns"][0]["status"] == "stopped"
    assert len(response["evolutionRuns"]) == 3
    assert len(response["otherWorkRuns"]) == 2
    assert [code for code, _ in events] == ["runtime.shutdown.user_close_paused", "runtime.shutdown.accepted"]
    assert all(event["fields"]["source"] == "electron_user_close" for _, event in events)


def test_user_close_blocked_first_owner_does_not_delay_chat_save(monkeypatch, user_close_owners):
    import threading
    import time

    close, calls, events = user_close_owners
    release = threading.Event()
    saved = threading.Event()
    monkeypatch.setattr(close, "USER_CLOSE_SAVE_WAIT_SECONDS", 0.15)
    monkeypatch.setattr(close, "_stop_autonomous", lambda: release.wait(2) and [])
    monkeypatch.setattr(close, "_stop_chat_turns", lambda deadline: saved.set() or [{"kind": "chat_turn", "status": "stopped"}])
    started = time.monotonic()
    try:
        with pytest.raises(runtime_service.RuntimeRestartPauseFailed) as failure:
            _request_user_close()
        assert saved.is_set()
        assert time.monotonic() - started < 0.6
        assert failure.value.results[0]["status"] == "timeout"
        assert "exit" not in calls
        assert events[-1][0] == "runtime.shutdown.user_close_pause_failed"
    finally:
        release.set()


def test_user_close_partial_save_failure_does_not_report_success(monkeypatch, user_close_owners):
    close, calls, events = user_close_owners

    def fail_save(deadline):
        raise OSError("disk write failed")

    monkeypatch.setattr(close, "_stop_chat_turns", fail_save)
    with pytest.raises(runtime_service.RuntimeRestartPauseFailed) as failure:
        _request_user_close()
    assert failure.value.results[0]["error"] == "OSError"
    assert "exit" not in calls
    assert events[-1][0] == "runtime.shutdown.user_close_pause_failed"


def test_user_close_rechecks_unsettled_active_owner(monkeypatch, user_close_owners):
    close, calls, _ = user_close_owners
    monkeypatch.setattr(close, "_remaining_work", lambda deadline: [{"kind": "chat_turn", "runId": "late-turn", "status": "running"}])
    with pytest.raises(runtime_service.RuntimeRestartPauseFailed) as failure:
        _request_user_close()
    assert failure.value.results[0]["runId"] == "late-turn"
    assert "exit" not in calls


def test_user_close_dispatches_session_owners_without_waiting_for_previous_callback(monkeypatch):
    import threading
    import time
    from core.web.services import runtime_service_user_close as close

    release = threading.Event()
    saved = threading.Event()
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda **kwargs: [
        {"sessionId": "blocked", "runId": "turn-1"}, {"sessionId": "other", "runId": "turn-2"},
    ])

    def persist(session_id, **kwargs):
        release.wait(2) if session_id == "blocked" else saved.set()

    # Scheduling only: production persistence still shares the Session lock.
    monkeypatch.setattr(runtime_service, "_stop_and_persist_chat_turn_for_restart", persist)
    try:
        results = close._stop_chat_turns(time.monotonic() + 0.15)
        assert saved.is_set()
        assert any(item.get("sessionId") == "other" and item["status"] == "stopped" for item in results)
        assert any(item["status"] == "timeout" for item in results)
    finally:
        release.set()


@pytest.mark.parametrize("save_error", [False, True])
def test_user_close_reaches_existing_session_persistence_with_other_owner_blocked(monkeypatch, save_error):
    import threading
    import time
    from core.chat import turn_journal
    from core.web.services import runtime_service_user_close as close, session_service

    release = threading.Event()
    persisted = threading.Event()
    order = []
    controller = SimpleNamespace(
        turn_id="turn", snapshot=lambda: {"turnId": "turn"},
        mark_released_to_user=lambda: order.append("released"),
    )
    monkeypatch.setattr(runtime_service, "list_active_session_work_runs", lambda **kwargs: [{"sessionId": "chat", "runId": "turn"}])
    monkeypatch.setattr(runtime_service, "request_stop_session_turn", lambda target, **kwargs: order.append("stop"))
    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda target: controller)
    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda *args: True)
    monkeypatch.setattr(session_service, "_set_session_running", lambda *args, **kwargs: order.append("not_running"))
    monkeypatch.setattr(turn_journal, "turn_has_terminal_event", lambda *args: False)

    def persist(*args, **kwargs):
        order.append("persist")
        persisted.set()
        if save_error:
            raise OSError("disk write failed")

    monkeypatch.setattr(session_service, "_persist_session_interrupted_snapshot", persist)
    deadline = time.monotonic() + 0.15
    try:
        results = close._parallel({
            "blocked": lambda: release.wait(2) and [],
            "chat": lambda: close._stop_chat_turns(deadline),
        }, deadline)
        assert persisted.is_set()
        assert order[:2] == ["stop", "persist"]
        assert results["blocked"][0]["status"] == "timeout"
        if save_error:
            assert results["chat"][0]["error"] == "OSError"
            assert "released" not in order
        else:
            assert results["chat"][0]["status"] == "stopped"
            assert order[-2:] == ["not_running", "released"]
    finally:
        release.set()


def test_user_close_idle_autonomous_does_not_construct_orchestrator(monkeypatch):
    import sys
    from core.web.services import runtime_service_user_close as close

    monkeypatch.delitem(sys.modules, "core.web.services.self_evolution_autonomous_loop_orchestrator", raising=False)
    monkeypatch.setattr(close, "_active_autonomous", lambda: [])
    assert close._stop_autonomous() == []
    assert "core.web.services.self_evolution_autonomous_loop_orchestrator" not in sys.modules


def test_user_close_review_only_autonomous_is_not_active_execution(monkeypatch):
    from core.web.services import runtime_service_user_close as close

    store = SimpleNamespace(load_active_snapshots=lambda kind: [
        {"runId": "review", "status": "awaiting_user_approval"},
    ] if kind == "self_evolution_autonomous_loop" else [])
    monkeypatch.setattr(close, "_autonomous_store", lambda: store)
    assert close._active_autonomous() == []


def test_user_close_persisted_autonomous_is_not_skipped_when_module_unloaded(monkeypatch):
    import sys
    from core.web.services import runtime_service_user_close as close

    called = []
    owner = SimpleNamespace(interrupt_active_for_restart=lambda reason: called.append(reason) or [{"runId": "persisted", "status": "stopped"}])
    # A module with no initialized owner must still go through persisted active
    # discovery, then invoke the production composition only when needed.
    module = SimpleNamespace(_DEFAULT_ORCHESTRATOR=None, default_orchestrator=lambda: owner)
    monkeypatch.setitem(sys.modules, "core.web.services.self_evolution_autonomous_loop_orchestrator", module)
    monkeypatch.setattr(close, "_active_autonomous", lambda: [{"runId": "persisted", "status": "running"}])
    assert close._stop_autonomous()[0]["runId"] == "persisted"
    assert called == ["Interrupted by an operator close."]


def test_user_close_readback_preserves_canonical_unindexed_blockers(monkeypatch):
    import time
    from core.web.services import runtime_service_user_close as close

    blocker = {"kind": "chat_turn", "runId": "unindexed", "status": "running"}
    monkeypatch.setattr(runtime_service, "_restart_guard_active_work_runs", lambda: [blocker])
    assert close._remaining_work(time.monotonic() + 1) == [blocker]


def test_user_close_stops_room_before_work_run_index_exists(monkeypatch):
    import time
    from core.web.services import runtime_service_user_close as close, chat_room_service

    round_snapshot = {"runId": "round", "roomId": "room", "status": "running"}
    monkeypatch.setattr(chat_room_service, "load_chat_room_work_run_summary", lambda: {
        "activeItems": [round_snapshot], "active": round_snapshot,
    })
    monkeypatch.setattr(close, "_active", lambda kind: pytest.fail("room index is not authoritative"))
    flags = []
    saved = []
    monkeypatch.setattr(chat_room_service, "_request_chat_room_round_stop", lambda run_id, reason: flags.append(run_id))
    monkeypatch.setattr(runtime_service, "cancel_agent_execution_reservation", lambda run_id: None)
    monkeypatch.setattr(chat_room_service, "force_stop_active_chat_room_rounds_for_shutdown", lambda reason: saved.append(True) or [
        {**round_snapshot, "status": "stopped"},
    ])
    result = close._stop_rooms(time.monotonic() + 1)
    assert flags == ["round"]
    assert saved == [True]
    assert result[0]["status"] == "stopped"


def test_local_backend_exit_requires_an_owned_uvicorn_server(monkeypatch):
    monkeypatch.setattr(runtime_service, "sys", SimpleNamespace(modules={}))
    monkeypatch.setattr(
        "core.web.server_shutdown.schedule_server_shutdown",
        lambda **_kwargs: False,
    )

    with pytest.raises(RuntimeError, match="requires an owned Uvicorn server"):
        runtime_service._schedule_local_backend_exit()


@pytest.mark.parametrize("storage", ["index_path", "runs_dir"])
def test_empty_collection_summary_defers_workflow_until_storage_appears(
    monkeypatch, tmp_path, storage,
):
    from core.web import services

    store_module = runtime_service.work_run_store
    monkeypatch.setattr(store_module, "WORK_RUNS_DIR", tmp_path)
    store = store_module.WorkRunStore(root=tmp_path)
    calls = []
    active = {"runId": "collection", "status": "running"}
    expected = {"active": active, "latest": active, "activeItems": [active]}

    def load_summary():
        calls.append("load")
        return expected

    monkeypatch.setattr(
        services, "team_workflow_orchestration_service",
        SimpleNamespace(load_source_collection_work_run_summary=load_summary),
        raising=False,
    )
    assert runtime_service._safe_load_source_collection_work_run_summary() == {
        "active": None, "latest": None, "activeItems": [],
    }
    assert calls == []
    # A new collection can appear between polls. Also preserve the owner's
    # fallback scan when snapshots exist without an index.
    path = getattr(store, storage)("source_collection_run")
    if storage == "index_path":
        path.parent.mkdir(parents=True)
        path.write_text("{}")
    else:
        path.mkdir(parents=True)
    assert runtime_service._safe_load_source_collection_work_run_summary() == expected
    assert calls == ["load"]


def test_work_run_summary_includes_source_collection_active_item(monkeypatch):
    source_active = {
        "runId": "dprun-source-live",
        "runKind": "source_collection_run",
        "status": "running",
        "currentPhase": "searching",
        "summary": "正在执行资料搜集。",
    }

    monkeypatch.setattr(
        runtime_service,
        "load_chat_turn_work_run_summary",
        lambda: {"active": None, "latest": None, "activeItems": []},
    )
    monkeypatch.setattr(
        runtime_service,
        "_safe_load_chat_room_work_run_summary",
        lambda: {"active": None, "latest": None},
    )
    monkeypatch.setattr(
        runtime_service,
        "_safe_load_source_collection_work_run_summary",
        lambda: {"active": source_active, "latest": source_active, "activeItems": [source_active]},
    )
    monkeypatch.setattr(runtime_service, "_safe_load_evolution_work_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime_service, "_safe_load_supervised_worktree_work_run", lambda *args, **kwargs: None)

    summary = runtime_service._work_run_summary()
    active_runs = runtime_service._active_work_runs(summary)

    assert summary["active"]["source_collection_run"] == source_active
    assert summary["latest"]["source_collection_run"] == source_active
    assert summary["activeItems"]["source_collection_run"] == [source_active]
    assert active_runs == [
        {
            "kind": "source_collection_run",
            "runId": "dprun-source-live",
            "status": "running",
            "sessionId": "",
        }
    ]


def test_work_run_summary_degrades_when_chat_turn_summary_fails(monkeypatch):
    def fail_chat_turn_summary():
        raise RuntimeError("session index is blocked")

    monkeypatch.setattr(runtime_service, "load_chat_turn_work_run_summary", fail_chat_turn_summary)
    monkeypatch.setattr(
        runtime_service,
        "_safe_load_chat_room_work_run_summary",
        lambda: {"active": None, "latest": None},
    )
    monkeypatch.setattr(
        runtime_service,
        "_safe_load_source_collection_work_run_summary",
        lambda: {"active": None, "latest": None, "activeItems": []},
    )
    monkeypatch.setattr(runtime_service, "_safe_load_evolution_work_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime_service, "_safe_load_supervised_worktree_work_run", lambda *args, **kwargs: None)

    summary = runtime_service._work_run_summary()

    assert summary["active"]["chat_turn"] is None
    assert summary["latest"]["chat_turn"] is None
    assert summary["activeItems"]["chat_turn"] == []


def _compression_summary_telemetry_fixtures():
    from core.chat.turn_journal import SCHEMA_VERSION, TurnJournalEvent

    checkpoint = TurnJournalEvent(
        schema_version=SCHEMA_VERSION,
        event_id="cp-1",
        session_id="session-telemetry",
        turn_id="turn-2",
        sequence=10,
        event_type="compaction_checkpoint",
        status="checkpointed",
        timestamp="2026-09-21T08:00:05Z",
        source="agent_context_compression",
        payload={
            "beforeTokens": 5000,
            "afterTokens": 1600,
            "savedTokens": 3400,
            "schema": "context_compression_checkpoint.v1",
        },
    )
    usage_rows = [
        {
            "event_id": "u-before",
            "recorded_at": "2026-09-21T08:00:00Z",
            "turn_id": "turn-2",
            "source": "provider_usage",
            "input_tokens": 5000,
            "cached_input_tokens": 4800,
            "cache_read_input_tokens": 4800,
            "cache_creation_input_tokens": 0,
            "uncached_input_tokens": 200,
            "total_tokens": 5200,
            "cache_usage_observed": True,
        },
        {
            "event_id": "u-after",
            "recorded_at": "2026-09-21T08:00:30Z",
            "turn_id": "turn-2",
            "source": "provider_usage",
            "input_tokens": 1600,
            "cached_input_tokens": 300,
            "cache_read_input_tokens": 300,
            "cache_creation_input_tokens": 1250,
            "uncached_input_tokens": 1300,
            "total_tokens": 1800,
            "cache_usage_observed": True,
        },
    ]
    return checkpoint, usage_rows


def test_context_compression_summary_includes_cache_telemetry(monkeypatch):
    checkpoint, usage_rows = _compression_summary_telemetry_fixtures()
    monkeypatch.setattr(
        runtime_service,
        "load_session_conversation_events_snapshot",
        lambda session_id: [checkpoint],
    )
    monkeypatch.setattr(
        "core.chat.context_compression_telemetry.load_session_usage_rows",
        lambda project_root, session_id: usage_rows,
    )

    summary = runtime_service._context_compression_summary({}, {}, {"id": "session-telemetry"})

    assert summary["source"] == "conversation_ledger"
    assert summary["compressionCount"] == 1
    telemetry = summary["cacheTelemetry"]
    assert telemetry["compressionCount"] == 1
    assert telemetry["savedTokensTotal"] == 3400
    assert telemetry["cacheRewrite"]["cacheHitDropTokens"] == 4800 - 300
    assert telemetry["cacheRewrite"]["cacheWriteTokensAfter"] == 1250
    assert telemetry["cacheRewrite"]["evidence"] == "complete"
    assert telemetry["replay"]["replayRatio"] == 1.0
    # The unbounded per-compression list stays behind the aggregate surface.
    assert "compressions" not in telemetry


def test_context_compression_summary_omits_cache_telemetry_on_failure(monkeypatch):
    def fail_snapshot(session_id):
        raise RuntimeError("journal is unavailable")

    monkeypatch.setattr(runtime_service, "load_session_conversation_events_snapshot", fail_snapshot)

    summary = runtime_service._context_compression_summary({}, {}, {"id": "session-telemetry"})

    assert "cacheTelemetry" not in summary
    assert summary["source"] == "runtime_state"


def test_context_compression_summary_skips_telemetry_without_compressions(monkeypatch):
    monkeypatch.setattr(runtime_service, "load_session_conversation_events_snapshot", lambda session_id: [])

    def unexpected(*args, **kwargs):
        raise AssertionError("telemetry join must not run without ledger compressions")

    monkeypatch.setattr(
        "core.chat.context_compression_telemetry.load_session_usage_rows", unexpected
    )

    summary = runtime_service._context_compression_summary({}, {}, {"id": "session-telemetry"})

    assert "cacheTelemetry" not in summary
    assert summary["compressionCount"] == 0


# ---------------------------------------------------------------------------
# Operator-restart boundary pause (turn pauses at its step boundary first)
# ---------------------------------------------------------------------------


def _fut_monotonic(offset):
    import time

    return time.monotonic() + offset


def _pause_harvest_fixtures(monkeypatch, *, controller):
    from core.web.services import session_service

    calls = []
    monkeypatch.setattr(
        session_service, "_get_session_turn_control",
        lambda target: controller,
    )

    def fake_pause(target, *, reason=""):
        calls.append(("pause", target, reason))
        return bool(controller is not None)

    monkeypatch.setattr(runtime_service, "request_pause_session_turn", fake_pause)

    def fake_hard(target, **kwargs):
        calls.append(("hard", target, kwargs.get("stop_reason")))

    monkeypatch.setattr(runtime_service, "_stop_and_persist_chat_turn_for_restart", fake_hard)
    monkeypatch.setattr(
        runtime_service, "request_stop_session_turn",
        lambda target, **kwargs: calls.append(("stop", target, kwargs.get("stop_reason"))),
    )
    return calls


def _install_terminal_gate(monkeypatch, settled_sessions):
    from core.chat import turn_journal

    def fake_terminal(project_root, session_id, turn_id):
        return session_id in settled_sessions

    monkeypatch.setattr(turn_journal, "turn_has_terminal_event", fake_terminal)


def test_restart_pause_boundary_seconds_env_contract(monkeypatch):
    monkeypatch.delenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, raising=False)
    assert runtime_service.restart_pause_boundary_seconds() == 10.0
    monkeypatch.setenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, "5")
    assert runtime_service.restart_pause_boundary_seconds() == 5.0
    monkeypatch.setenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, "0")
    assert runtime_service.restart_pause_boundary_seconds() == 0.0
    monkeypatch.setenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, "-1")
    assert runtime_service.restart_pause_boundary_seconds() == 0.0
    monkeypatch.setenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, "not-a-number")
    assert runtime_service.restart_pause_boundary_seconds() == 10.0


def test_restart_preserves_time_for_partial_save_and_active_work_readback(monkeypatch):
    controller = SimpleNamespace(turn_id="turn-pause")
    calls = _pause_harvest_fixtures(monkeypatch, controller=controller)
    _install_terminal_gate(monkeypatch, settled_sessions=set())
    now = runtime_service.time.monotonic()
    monkeypatch.setattr(runtime_service, "time", SimpleNamespace(
        monotonic=lambda: now,
        sleep=lambda *_: pytest.fail("pause used the time reserved for readback"),
    ))
    assert not runtime_service._pause_and_wait_chat_turn_for_restart(
        "chat", stop_reason="electron_user_restart", budget_seconds=10,
        deadline=now + runtime_service.SHUTDOWN_HARVEST_ITEM_WAIT_SECONDS,
    )
    assert calls == [("pause", "chat", "electron_user_restart")]


def test_restart_harvest_pause_settles_within_budget_without_hard_stop(monkeypatch):
    """(g) 预算内落定：只发暂停，不触发硬停，条目标记 pauseBoundary。"""

    controller = SimpleNamespace(turn_id="turn-pause")
    calls = _pause_harvest_fixtures(monkeypatch, controller=controller)
    _install_terminal_gate(monkeypatch, settled_sessions={"settling-chat"})
    monkeypatch.setattr(
        runtime_service, "list_active_session_work_runs",
        lambda: [{"sessionId": "settling-chat", "runId": "turn-pause"}],
    )
    monkeypatch.setenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, "2")

    results = runtime_service._stop_active_chat_turns_before_shutdown(
        persist_partials=True, stop_reason="electron_user_restart",
    )

    assert len(results) == 1
    entry = results[0]
    assert entry["status"] == "stopped"
    assert entry["pauseBoundary"] is True
    assert calls == [("pause", "settling-chat", "electron_user_restart")]


def test_restart_harvest_pause_escalates_to_hard_stop_after_budget(monkeypatch):
    """(h) 预算内没落定：升级既有硬停路径，快照与账本语义与改动前一致。"""

    controller = SimpleNamespace(turn_id="turn-pause")
    calls = _pause_harvest_fixtures(monkeypatch, controller=controller)
    _install_terminal_gate(monkeypatch, settled_sessions=set())
    monkeypatch.setattr(
        runtime_service, "list_active_session_work_runs",
        lambda: [{"sessionId": "wedged-chat", "runId": "turn-pause"}],
    )
    monkeypatch.setenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, "0.2")

    results = runtime_service._stop_active_chat_turns_before_shutdown(
        persist_partials=True, stop_reason="electron_user_restart",
    )

    assert len(results) == 1
    entry = results[0]
    assert entry["status"] == "stopped"
    assert "pauseBoundary" not in entry
    # Pause was requested first, then the unchanged hard stop escalated.
    assert calls == [
        ("pause", "wedged-chat", "electron_user_restart"),
        ("hard", "wedged-chat", "electron_user_restart"),
    ]


@pytest.mark.parametrize("stop_reason", ["electron_user_close", "runtime_shutdown", "user_stop"])
def test_restart_harvest_non_restart_sources_skip_pause(monkeypatch, stop_reason):
    """(i-1) 其它停止来源一律直走原硬停路径。"""

    controller = SimpleNamespace(turn_id="turn-pause")
    calls = _pause_harvest_fixtures(monkeypatch, controller=controller)
    monkeypatch.setattr(
        runtime_service, "list_active_session_work_runs",
        lambda: [{"sessionId": "chat", "runId": "turn-pause"}],
    )
    monkeypatch.delenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, raising=False)

    results = runtime_service._stop_active_chat_turns_before_shutdown(
        persist_partials=True, stop_reason=stop_reason,
    )

    assert results[0]["status"] == "stopped"
    assert calls == [("hard", "chat", stop_reason)]


def test_restart_harvest_env_zero_disables_pause(monkeypatch):
    """(i-2) 环境变量设 0：一键回退，直接硬停。"""

    controller = SimpleNamespace(turn_id="turn-pause")
    calls = _pause_harvest_fixtures(monkeypatch, controller=controller)
    monkeypatch.setattr(
        runtime_service, "list_active_session_work_runs",
        lambda: [{"sessionId": "chat", "runId": "turn-pause"}],
    )
    monkeypatch.setenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, "0")

    results = runtime_service._stop_active_chat_turns_before_shutdown(
        persist_partials=True, stop_reason="electron_user_restart",
    )

    assert results[0]["status"] == "stopped"
    assert calls == [("hard", "chat", "electron_user_restart")]


def test_restart_harvest_pause_without_controller_escalates_immediately(monkeypatch):
    from core.web.services import session_service

    calls = _pause_harvest_fixtures(monkeypatch, controller=None)
    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _: None)
    monkeypatch.setattr(
        runtime_service, "list_active_session_work_runs",
        lambda: [{"sessionId": "chat", "runId": "turn-pause"}],
    )
    monkeypatch.setenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, "2")

    results = runtime_service._stop_active_chat_turns_before_shutdown(
        persist_partials=True, stop_reason="electron_user_restart",
    )

    assert results[0]["status"] == "stopped"
    assert calls == [("hard", "chat", "electron_user_restart")]


def test_restart_harvest_mixed_turns_settle_and_escalate_within_window(monkeypatch):
    """(j) 多活动轮并发：部分落定、部分升级，全部在 12 秒窗口内收工。"""

    controller = SimpleNamespace(turn_id="turn-pause")
    calls = _pause_harvest_fixtures(monkeypatch, controller=controller)
    _install_terminal_gate(monkeypatch, settled_sessions={"settling-fast", "settling-mid"})
    monkeypatch.setattr(
        runtime_service, "list_active_session_work_runs",
        lambda: [
            {"sessionId": "settling-fast", "runId": "turn-a"},
            {"sessionId": "wedged-slow", "runId": "turn-b"},
            {"sessionId": "settling-mid", "runId": "turn-c"},
        ],
    )
    monkeypatch.setenv(runtime_service._RESTART_PAUSE_BOUNDARY_ENV, "0.3")

    import time as _time

    started = _time.monotonic()
    results = runtime_service._stop_active_chat_turns_before_shutdown(
        persist_partials=True, stop_reason="electron_user_restart",
    )
    elapsed = _time.monotonic() - started

    assert elapsed < runtime_service.SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS
    by_session = {item["sessionId"]: item for item in results}
    assert by_session["settling-fast"]["status"] == "stopped"
    assert by_session["settling-fast"]["pauseBoundary"] is True
    assert by_session["wedged-slow"]["status"] == "stopped"
    assert "pauseBoundary" not in by_session["wedged-slow"]
    assert by_session["settling-mid"]["status"] == "stopped"
    assert by_session["settling-mid"]["pauseBoundary"] is True
    hard_targets = [target for kind, target, _ in calls if kind == "hard"]
    assert hard_targets == ["wedged-slow"]
    pause_targets = [target for kind, target, _ in calls if kind == "pause"]
    assert sorted(pause_targets) == ["settling-fast", "settling-mid", "wedged-slow"]


def test_pause_wait_helper_rejects_pause_without_live_turn(monkeypatch):
    from core.web.services import session_service

    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _: None)
    assert runtime_service._pause_and_wait_chat_turn_for_restart(
        "chat", stop_reason="electron_user_restart",
        budget_seconds=1, deadline=_fut_monotonic(2),
    ) is False
