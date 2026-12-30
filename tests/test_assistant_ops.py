"""Test the assistant from outside the workbench, without any production data."""

import sqlite3
from argparse import Namespace
from contextlib import closing

import httpx
import pytest

from scripts.assistant_ops.__main__ import execute, operate
from scripts.assistant_ops.client import Platform, digest, final_text, ident
from scripts.assistant_ops.ledger import Ledger


@pytest.fixture
def store(tmp_path):
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as db:
        yield Ledger(db)


@pytest.fixture
def remote(tmp_path):
    routes = {
        "health": {
            "status": "ok",
            "workspaceRoot": str(tmp_path),
            "routesReady": True,
            "runningVersion": "test",
        },
        "control-token": {
            "header": "X-Vibelution-Control-Token",
            "controlToken": "test-only",
        },
        "sessions/query": {"items": [{"id": "s", "status": "ready"}]},
        "sessions/s/tool-approvals": [],
        "runtime-tasks": {"ended": {"items": []}, "running": []},
        "agents": [
            {
                "agentId": "a",
                "status": "active",
                "conversationIndexKind": "personal_agent",
            }
        ],
        "teams": {"teams": []},
        "sessions": {"id": "s", "agentId": "a"},
    }
    calls = []

    def respond(req):
        route = req.url.path.removeprefix("/api/")
        calls.append((req.method, route))
        if route not in routes:
            return httpx.Response(404)
        item = routes[route]
        if isinstance(item, Exception):
            raise item
        return httpx.Response(200, json=item)

    with httpx.Client(
        base_url="http://127.0.0.1/api/", transport=httpx.MockTransport(respond)
    ) as client:
        yield Platform(client, tmp_path), routes, calls


def test_wrong_instance_stops_before_handshake(remote, tmp_path):
    api, _, calls = remote
    calls.clear()
    with pytest.raises(ValueError, match="instance_mismatch"):
        Platform(api.http, tmp_path / "wrong")
    assert calls == [("GET", "health")]


@pytest.fixture
def workbench(tmp_path, monkeypatch, store):
    import os
    import subprocess
    import sys

    if sys.platform != "linux":
        pytest.skip("msa2 user service validation requires Linux procfs")
    monkeypatch.setenv("HOME", str(tmp_path))
    server = tmp_path / ".local/share/vibelution-server"
    releases = server / "releases"
    storage = server / "state/data/workspace"
    storage.mkdir(parents=True)
    old = releases / "vibe-012345678"  # May have already been pruned.
    store.put("meta", "config", {"port": 18642, "root": str(old)})
    unit = {"ActiveState": "active", "MainPID": str(os.getpid())}
    health = {
        "status": "ok",
        "routesReady": True,
        "pid": os.getpid(),
        "storageWorkspaceRoot": str(storage),
    }
    calls = []
    replies = []

    def switch(name, version):
        path = releases / name
        path.mkdir(parents=True)
        (path / "VERSION").write_text(version + "\n")
        monkeypatch.chdir(path)
        unit["WorkingDirectory"] = str(path)
        health.update(workspaceRoot=str(path), runningVersion=version)
        return path

    def show(args, **kwargs):
        assert "vibelution-workbench.service" in args and "--user" in args
        return subprocess.CompletedProcess(
            args, 0, "\n".join(f"{k}={v}" for k, v in unit.items())
        )

    def respond(req):
        route = req.url.path.removeprefix("/api/")
        calls.append(route)
        if route == "health" and replies:
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return httpx.Response(200, json=reply)
        return httpx.Response(
            200,
            json={
                "health": health,
                "control-token": {
                    "header": "X-Vibelution-Control-Token",
                    "controlToken": "test-only",
                },
                "sessions/query": {"items": []},
                "tool-approvals/pending": [],
                "runtime-tasks": {"ended": {"items": []}, "running": []},
            }[route],
        )

    client = httpx.Client
    monkeypatch.setattr(subprocess, "run", show)
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    switch("vibe-123456789", "1.2.3")
    return switch, unit, health, calls, replies


def test_patrol_follows_two_verified_upgrades(workbench, store, monkeypatch):
    switch, _, health, calls, replies = workbench
    monkeypatch.setattr("time.sleep", lambda delay: None)
    replies.extend(
        [
            httpx.ConnectError("restarting"),
            dict(health, routesReady=False),
            dict(health, pid=health["pid"] + 1),
        ]
    )
    for version in ("1.2.3", "1.2.4"):
        result = execute(Namespace(cmd="patrol"), store)
        assert result["version"] == version and not result["errors"]
        assert store.get("meta", "config")["root"] == health["workspaceRoot"]
        if version == "1.2.3":
            switch("vibe-234567890", "1.2.4")
    assert calls.count("control-token") == calls.count("sessions/query") == 2


def test_release_is_not_saved_on_failed_handshake(workbench, store, monkeypatch):
    _, _, _, calls, _ = workbench
    original = store.get("meta", "config")
    get = Platform.get

    def reject(self, path, **params):
        if path == "control-token":
            raise httpx.ReadError("interrupted handshake")
        return get(self, path, **params)

    monkeypatch.setattr(Platform, "get", reject)
    with pytest.raises(httpx.ReadError):
        execute(Namespace(cmd="patrol"), store)
    assert calls == ["health"]
    assert store.get("meta", "config") == original


def test_patrol_stops_after_bounded_readiness_checks(workbench, store, monkeypatch):
    _, _, health, calls, _ = workbench
    original = store.get("meta", "config")
    delays = []
    monkeypatch.setattr("time.sleep", delays.append)
    health["routesReady"] = False
    with pytest.raises(ValueError, match="workbench_not_ready"):
        execute(Namespace(cmd="patrol"), store)
    assert calls == ["health"] * 4 and delays == [2, 4, 8]
    assert store.get("meta", "config") == original


@pytest.mark.parametrize(
    "fault",
    [
        "pid",
        "cwd",
        "storage",
        "version",
        "inactive",
        "outside",
        "symlink",
        "wrong_port",
        "unmanaged",
        "init",
        "missing_service",
        "same_path_wrong_storage",
        "redirected_pin",
    ],
)
def test_unverified_release_never_authenticates(
    workbench, store, tmp_path, monkeypatch, fault
):
    import subprocess

    _, unit, health, calls, _ = workbench
    config = store.get("meta", "config")
    cmd = Namespace(cmd="health")
    if fault == "pid":
        health["pid"] += 1
    elif fault == "cwd":
        monkeypatch.chdir(tmp_path)
    elif fault in ("storage", "same_path_wrong_storage"):
        health["storageWorkspaceRoot"] = str(tmp_path)
        if fault == "same_path_wrong_storage":
            config["root"] = health["workspaceRoot"]
    elif fault == "version":
        health["runningVersion"] = "different"
    elif fault == "inactive":
        unit["ActiveState"] = "activating"
    elif fault == "outside":
        health["workspaceRoot"] = unit["WorkingDirectory"] = str(tmp_path)
        monkeypatch.chdir(tmp_path)
        (tmp_path / "VERSION").write_text(health["runningVersion"])
    elif fault == "symlink":
        from pathlib import Path

        alias = Path(health["workspaceRoot"]).with_name("vibe-abcdef123")
        alias.symlink_to(health["workspaceRoot"], target_is_directory=True)
        health["workspaceRoot"] = unit["WorkingDirectory"] = str(alias)
    elif fault == "redirected_pin":
        from pathlib import Path

        Path(config["root"]).symlink_to(
            health["workspaceRoot"], target_is_directory=True
        )
    elif fault == "wrong_port":
        config["port"] += 1
    elif fault == "unmanaged":
        config["root"] = str(tmp_path)
    elif fault == "init":
        cmd = Namespace(cmd="init", port=config["port"], root=config["root"])
        config = None
    elif fault == "missing_service":

        def missing(*args, **kwargs):
            raise subprocess.TimeoutExpired("systemctl", 3)

        monkeypatch.setattr(subprocess, "run", missing)
    store.put("meta", "config", config)
    with pytest.raises(ValueError, match="instance_mismatch"):
        execute(cmd, store)
    assert calls == ([] if fault == "redirected_pin" else ["health"])
    assert store.get("meta", "config") == config


@pytest.mark.parametrize(
    "value", ["..", "a/b", "a?b", "a#b", "%2f", "", "https://localhost"]
)
def test_path_segments_are_not_urls(value):
    with pytest.raises(ValueError, match="invalid_id"):
        ident(value)


def test_no_duplicate_after_uncertain_submission(remote, store):
    api, routes, calls = remote
    routes["sessions/s/messages"] = httpx.ReadTimeout("lost receipt")
    with pytest.raises(httpx.ReadTimeout):
        store.start(api, "one", "a", "private task content")
    assert store.start(api, "one", "a", "private task content")["state"] == "uncertain"
    assert calls.count(("POST", "sessions/s/messages")) == 1
    assert "private task content" not in str(store.rows("task"))
    assert store.tracked() == {"s"}
    with pytest.raises(ValueError, match="task_key_conflict"):
        store.start(api, "one", "a", "different")
    store.patrol(api)
    assert store.rows("event")[0]["issue"] == "uncertain"


def test_no_direct_dispatch_to_team_member(remote, store):
    api, routes, calls = remote
    routes["teams"]["teams"].append({"members": [{"agentId": "a"}]})
    with pytest.raises(ValueError, match="use_personal_agent"):
        store.start(api, "one", "a", "body")
    assert not store.rows("task")
    assert all(method == "GET" for method, _ in calls)


def test_result_requires_matching_turn_and_final_answer(remote):
    api, routes, calls = remote
    turn = {
        "role": "assistant",
        "turnId": "t",
        "turnItems": [
            {
                "type": "agent_message",
                "phase": "commentary",
                "text": "not final",
                "turnId": "t",
            },
            {
                "type": "agent_message",
                "phase": "final_answer",
                "text": "unrelated",
                "turnId": "other",
            },
        ],
    }
    session = {
        "id": "s",
        "lastTurnTerminalTurnId": "other",
        "terminalReason": "success",
        "messages": [turn],
    }
    routes["sessions/s"] = session
    assert api.session_state("s", "t") == ("unverified", [])
    session["lastTurnTerminalTurnId"] = "t"
    assert api.session_state("s", "t") == ("missing_output", [])
    turn["turnItems"][-1]["turnId"] = "t"
    assert final_text(session, "t") == "unrelated"
    session.update(terminalReason="failed_runtime", lastTurnStatus="failed")
    assert api.session_state("s", "t") == ("failed", [])
    session["activeTurnId"] = "other"
    with pytest.raises(ValueError, match="turn_changed"):
        api.stop("s", "t")
    assert all(method == "GET" for method, _ in calls)


def test_fallback_approval_is_read_only_until_explicit_current_decision(store, remote):
    api, routes, calls = remote
    pending = {
        "sessionId": "s",
        "requestId": "r",
        "status": "pending",
        "argumentSummary": "private",
    }
    routes["sessions/s/tool-approvals"] = [pending]
    found = api.approvals([])
    assert "fallback" in found["coverage"]
    assert "private" not in str(found)
    rev = found["items"][0]["revision"]
    with pytest.raises(ValueError, match="confirmation_required"):
        operate(Namespace(cmd="decide", confirmed=False), store, api)
    with pytest.raises(ValueError, match="single_decision_only"):
        api.decide("s", "r", rev, "acceptAlways")
    pending.update(argumentsHash="new")
    with pytest.raises(ValueError, match="approval_changed"):
        api.decide("s", "r", rev, "accept")
    assert all(m == "GET" for m, _ in calls)
    routes["sessions/s/tool-approvals/r/decision"] = dict(
        pending, status="declined", decision="decline"
    )
    assert api.decide("s", "r", digest(pending), "decline")["status"] == "declined"


def test_watch_deduplicates_and_records_resolution(store, remote, monkeypatch):
    api, routes, _ = remote
    store.put(
        "task",
        "one",
        {
            "key": "one",
            "target": "a",
            "sessions": ["s"],
            "turn": "t",
            "flow": None,
            "state": "running",
            "changed": 0,
        },
    )
    routes["sessions/s"] = {"id": "s", "activeTurnId": "t"}
    routes["runtime-tasks"]["ended"]["items"] = [{"taskId": "bad", "status": "failed"}]
    monkeypatch.setattr("scripts.assistant_ops.ledger.now", lambda: 2000)
    store.patrol(api)
    store.patrol(api)
    assert sorted(e["issue"] for e in store.rows("event")) == [
        "failed",
        "no_status_change_30m",
    ]
    routes["sessions/s"] = {
        "id": "s",
        "lastTurnTerminalTurnId": "t",
        "terminalReason": "success",
        "messages": [{"role": "assistant", "turnId": "t", "content": "result"}],
    }
    store.patrol(api)
    _, items = store.refresh(api, "one", True)
    with pytest.raises(ValueError, match="output_changed"):
        store.review(api, "one", "wrong", "accept", "test")
    store.review(api, "one", digest(items), "accept", "verified")
    assert store.get("watch", "task/one")["issue"] == ""
    assert "result" not in str(store.rows("task"))


def test_note_deadline_and_ack_survive_reopen(store):
    store.notes("decision", "approval", "ask first")
    with pytest.raises(ValueError, match="timezone_required"):
        store.notes("todo", "next", "check", "2020-01-01")
    store.notes("todo", "next", "check", "2020-01-01T00:00:00+08:00")
    reopened = Ledger(store.db)
    reopened.deadlines()
    event = execute(Namespace(cmd="alerts"), reopened)["alerts"][0]
    assert event["issue"] == "overdue"
    execute(Namespace(cmd="ack", id=event["id"]), reopened)
    assert not execute(Namespace(cmd="alerts"), reopened)["alerts"]
    execute(Namespace(cmd="done", key="next"), reopened)
    assert not execute(Namespace(cmd="report"), reopened)["active"]
    assert reopened.get("note", "approval")["text"] == "ask first"


def test_rejection_and_startup_are_distinct(remote, store):
    api, _routes, calls = remote
    api.health["firstMessageReady"] = False
    with pytest.raises(ValueError, match="runtime_starting"):
        store.start(api, "job", "team", {}, "flow", 1)
    assert not store.rows("task")
    assert not any(m == "POST" for m, _ in calls)
    api.health["firstMessageReady"] = True
    with pytest.raises(httpx.HTTPStatusError):
        store.start(api, "job", "team", {}, "flow", 1)
    assert store.get("task", "job")["state"] == "rejected"
    assert store.get("watch", "task/job")["issue"] == "rejected"


def test_team_outputs_require_matching_attempt(remote, store):
    api, routes, _ = remote
    run = {
        "teamId": "team",
        "id": "r",
        "revision": 2,
        "current": 3,
        "status": "completed",
        "attempts": [{"sessionId": "s", "turnId": "t"}],
    }
    routes["teams/team/workflow-runs/r"] = run
    routes["teams/team/workflow-runs/r/artifacts"] = {
        "artifacts": [{"sessionId": "s", "turnId": "next", "content": "wrong turn"}]
    }
    store.put(
        "task",
        "k",
        {"key": "k", "target": "team", "run": "r", "flow": "f", "state": "submitted"},
    )
    assert store.refresh(api, "k")[0]["state"] == "missing_output"
    assert store.get("watch", "task/k")["issue"] == "missing_output"


def test_stale_or_unconfirmed_workflow_command_never_posts(remote, store):
    api, routes, calls = remote
    routes["teams/team/workflow-runs/r"] = {
        "teamId": "team",
        "id": "r",
        "revision": 3,
        "current": 1,
        "status": "waiting",
        "attempts": [],
    }
    store.put(
        "task",
        "k",
        {"key": "k", "target": "team", "run": "r", "flow": "f", "state": "submitted"},
    )
    args = Namespace(
        cmd="command", key="k", revision="2", action="confirm", confirmed=False
    )
    with pytest.raises(ValueError, match="confirmation_required"):
        operate(args, store, api)
    args.confirmed = True
    with pytest.raises(ValueError, match="revision_mismatch"):
        operate(args, store, api)
    assert not any(m == "POST" for m, _ in calls)


def test_pinned_session_on_two_pages_uses_newest_status(remote, store, monkeypatch):
    api, _, _ = remote
    pages = iter(
        [
            {
                "items": [
                    {"id": "s", "status": "needs_continue", "updatedAt": "2026-12-20"}
                ],
                "nextCursor": "page2",
            },
            {"items": [{"id": "s", "status": "ready", "updatedAt": "2026-12-18"}]},
        ]
    )
    original = api.get

    def get(path, **params):
        if path == "sessions/query":
            return next(pages)
        return original(path, **params)

    monkeypatch.setattr(api, "get", get)
    assert store.patrol(api)["sessions"] == 1
    assert store.get("watch", "session/s")["issue"] == "needs_continue"


def test_legacy_approval_sweep_keeps_active_and_pending_sessions(
    remote, store, monkeypatch
):
    api, routes, calls = remote
    tick = [100]
    monkeypatch.setattr("scripts.assistant_ops.ledger.now", lambda: tick[0])
    item = routes["sessions/query"]["items"][0]
    item["updatedAt"] = "2026-12-20"
    path = "sessions/s/tool-approvals"
    store.patrol(api)
    calls.clear()
    assert "hourly" in store.patrol(api)["coverage"]
    assert ("GET", path) not in calls
    tick[0] += 3600
    routes[path] = [{"sessionId": "s", "requestId": "one", "status": "pending"}]
    assert store.patrol(api)["approvals"] == 1
    assert store.patrol(api)["approvals"] == 1
    routes[path] = []
    assert store.patrol(api)["approvals"] == 0
    assert not store.get("watch", "approval/s/one")["issue"]
    calls.clear()
    item["status"] = "running"
    store.patrol(api)
    assert ("GET", path) in calls


def test_local_queue_collapses_by_source_and_excludes_platform_text(store):
    from scripts.assistant_ops.notice import enqueue

    thread = "00000000-1111-2222-3333-444444444444"
    messages = []

    def send(target, body):
        assert target == thread
        messages.append(body)

    store.mark("session/private-user-note", "failed")
    store.mark("session/private-user-note", "needs_continue")
    store.mark("platform", "unexpected-private-provider-detail")
    assert enqueue(store, thread, send) == 1
    assert enqueue(store, thread, send) == 0
    assert len(messages) == 1
    assert "private" not in messages[0]
    assert "失败" not in messages[0]
    assert "需要继续" not in messages[0]
    assert "巡检异常" in messages[0]
    assert all(not e["acknowledged"] for e in store.rows("event"))


def test_patrol_only_alerts_active_exceptions_and_decisions(store):
    from scripts.assistant_ops.notice import enqueue

    thread = "00000000-1111-2222-3333-444444444444"
    messages = []

    def send(_, text):
        messages.append(text)

    for issue in (
        "needs_continue",
        "review_needed",
        "running_over_1h",
        "no_status_change_30m",
    ):
        store.mark("task/" + issue, issue)
    store.mark("approval/resolved", "pending")
    store.mark("approval/resolved", "")
    assert enqueue(store, thread, send) == 0 and not messages
    store.mark("approval/open", "pending")
    store.mark("runtime/private", "timed_out")
    store.mark("task/another", "failed")
    assert enqueue(store, thread, send) == 3
    assert len(messages) == 1 and "待审批 1 项" in messages[0]
    assert "超时" in messages[0] and "private" not in messages[0]
    store.mark("runtime/private", "")
    store.mark("task/another", "review_needed")
    assert enqueue(store, thread, send) == 0
    assert len(messages) == 1
    assert len(execute(Namespace(cmd="alerts"), store)["alerts"]) == 11


def test_ack_of_previous_alert_cannot_hide_an_active_failure(store):
    from scripts.assistant_ops.notice import enqueue

    store.mark("task/a", "needs_continue")
    previous = store.rows("event")[0]
    store.mark("task/a", "failed")
    execute(Namespace(cmd="ack", id=previous["id"]), store)
    sent = []
    assert (
        enqueue(
            store, "00000000-1111-2222-3333-444444444444", lambda _, b: sent.append(b)
        )
        == 1
    )
    assert "失败 1 项" in sent[0]


def test_local_queue_keeps_unsent_events_on_failure(store):
    from scripts.assistant_ops.notice import enqueue

    store.mark("task/test", "waiting")

    def fail(*args):
        raise OSError("offline")

    with pytest.raises(ValueError):
        enqueue(store, "not-a-thread", fail)
    with pytest.raises(OSError):
        enqueue(store, "00000000-1111-2222-3333-444444444444", fail)
    assert not store.rows("event")[0].get("queued")


def replacement_fixture(routes):
    routes["sessions/query"]["items"][0]["status"] = "failed"
    routes["sessions/s"] = {
        "id": "s",
        "lastTurnTerminalTurnId": "first",
        "status": "failed",
        "terminalReason": "failed_runtime",
        "lastTurnStatus": "failed",
    }
    routes["sessions/new"] = {
        "id": "new",
        "lastTurnTerminalTurnId": "second",
        "status": "ready",
        "terminalReason": "success",
        "messages": [
            {"role": "assistant", "turnId": "second", "content": "verified result"}
        ],
    }
    routes["sessions/new/tool-approvals"] = []
    return digest(
        [{"sessionId": "new", "turnId": "second", "content": "verified result"}]
    )


def test_resolution_requires_accepted_exact_turn_and_live_output(remote, store):
    api, routes, calls = remote
    proof = replacement_fixture(routes)
    store.patrol(api)
    with pytest.raises(ValueError, match="acceptance_required"):
        operate(Namespace(cmd="reconcile", accepted=False), store, api)
    with pytest.raises(ValueError, match="original_turn_changed"):
        store.reconcile(api, "s", "wrong", "new", "second", proof, "inspected")
    with pytest.raises(ValueError, match="replacement_not_verified"):
        store.reconcile(api, "s", "first", "new", "second", "wrong", "inspected")
    assert store.patrol(api)["verifiedReplacements"] == 0
    assert store.get("watch", "session/s")["issue"] == "failed"
    store.reconcile(api, "s", "first", "new", "second", proof, "reviewed")
    assert store.patrol(api)["verifiedReplacements"] == 1
    assert not store.get("watch", "session/s")["issue"]
    assert "verified result" not in str(store.rows("resolution"))
    routes["sessions/new"]["messages"][0]["content"] = "changed"
    assert store.patrol(api)["verifiedReplacements"] == 0
    assert store.get("watch", "session/s")["issue"] == "failed"
    routes["sessions/new"]["messages"][0]["content"] = "verified result"
    assert store.patrol(api)["verifiedReplacements"] == 1
    routes["sessions/s"]["lastTurnTerminalTurnId"] = "third"
    assert store.patrol(api)["verifiedReplacements"] == 0
    assert store.get("watch", "session/s")["issue"] == "failed"
    assert all(method == "GET" for method, _ in calls)


def test_replacement_only_closes_original_after_review(remote, store):
    api, routes, _ = remote
    proof = replacement_fixture(routes)
    store.put(
        "task",
        "old",
        {
            "key": "old",
            "sessions": ["s"],
            "turn": "first",
            "flow": None,
            "state": "failed",
            "changed": 1,
        },
    )
    routes["sessions"] = {"agentId": "a", "id": "new"}
    routes["sessions/new/messages"] = {
        "sessionId": "new",
        "turnId": "second",
        "accepted": True,
        "clientSubmissionId": "pa-" + digest("redo"),
    }
    store.start(api, "redo", "a", "redo", replaces="old")
    with pytest.raises(ValueError, match="replacement_exists"):
        store.start(api, "another", "a", "redo", replaces="old")
    assert store.patrol(api)["verifiedReplacements"] == 0
    assert store.get("watch", "task/old")["issue"] == "failed"
    store.review(api, "redo", proof, "accept", "checks complete")
    assert store.patrol(api)["verifiedReplacements"] == 1
    assert store.refresh(api, "old")[0]["resolvedBy"] == "second"
    assert not store.get("watch", "task/old")["issue"]
    routes["sessions/new"] = httpx.ReadTimeout("offline")
    assert store.patrol(api)["errors"]
    assert store.get("watch", "task/old")["issue"] == "failed"
    assert "resolvedBy" not in store.get("task", "old")


def test_team_config_uses_only_selected_team_and_configured_model(remote, store):
    api, routes, calls = remote
    routes["teams"] = {
        "teams": [
            {
                "teamId": "r",
                "purpose": "研究范围",
                "members": [{"agentId": "a", "role": "复核"}, {"agentId": "missing"}],
            },
            {"teamId": "unrelated", "purpose": "unrelated-private"},
        ]
    }
    routes["agents"][0].update(
        roleKey="review",
        configHash="actual",
        agentCode="A01",
        llmBindings={"dialogue": {"modelId": "model-x"}},
        metadata={
            "llmModelParameters": {
                "model-x": {"reasoningEffort": "high", "other": "model-private"},
                "other": {"reasoningEffort": "low"},
            }
        },
        memoryPolicy={"enabled": False, "privateMemoryRoot": "path-private"},
        contextCompressionEffectivePolicy={"effectiveTokenLimit": 100},
        taskProfile={"mission": "证据审核", "constraints": "instructions-private"},
    )
    routes["agents"].append({"agentId": "other", "displayName": "unrelated-private"})
    routes["teams/r/workflows"] = {
        "flows": [
            {
                "id": "wf",
                "revision": 9,
                "steps": [
                    {"id": "input", "kind": "input", "owner": "user"},
                    {
                        "id": "step",
                        "kind": "agent",
                        "owner": "a",
                        "instruction": "step-private",
                        "expectedAgentConfigHash": "old",
                    },
                    {"id": "extra", "kind": "agent", "owner": "other"},
                    {"id": "new", "kind": "agent", "owner": "a"},
                ],
            }
        ]
    }
    calls.clear()
    x = operate(Namespace(cmd="team-config", team="r"), store, api)
    assert x["team"]["purpose"] == "研究范围"
    a, absent = x["members"]
    assert (a["role"], a["roleKey"], a["mission"]) == ("复核", "review", "证据审核")
    assert (a["model"], a["reasoningEffort"]) == ("model-x", "high")
    assert (
        a["memoryEnabled"] is False and a["compression"]["effectiveTokenLimit"] == 100
    )
    assert absent["missing"] is True
    assert [s.get("binding") for s in x["flows"][0]["steps"]] == [
        None,
        "changed",
        "not_in_team",
        "unbound",
    ]
    assert "private" not in str(x)
    assert calls == [("GET", "teams"), ("GET", "agents"), ("GET", "teams/r/workflows")]
    step = routes["teams/r/workflows"]["flows"][0]["steps"][1]
    for agent, binding in (("a", "matched"), ("missing", "unavailable")):
        step.update(owner=agent, expectedAgentConfigHash="actual")
        assert api.team_config("r")["flows"][0]["steps"][1]["binding"] == binding


def test_team_config_unknown_team_stops_before_reading_members(remote):
    api, _, calls = remote
    calls.clear()
    with pytest.raises(ValueError, match="unknown_team"):
        api.team_config("other")
    assert calls == [("GET", "teams")]


def test_member_receipt_requires_same_member_and_turn_and_excludes_text(remote, store):
    api, routes, calls = remote
    routes["teams"]["teams"] = [{"teamId": "lab", "members": [{"agentId": "a"}]}]
    usage = {
        "source": "provider_usage",
        "llmModelId": "actual",
        "totalTokens": 17,
        "other": "private",
    }
    row = routes["sessions/s"] = {
        "agentId": "a",
        "id": "s",
        "terminalReason": "success",
        "lastTurnTerminalTurnId": "t",
        "dialogueModelId": "configured",
        "messages": [
            {
                "role": "assistant",
                "turnId": "t",
                "content": "abc",
                "metadata": {"llmUsage": usage},
            }
        ],
    }
    cmd = Namespace(cmd="member-receipt", team="lab", agent="a", session="s", turn="t")
    receipt = operate(cmd, store, api)
    assert receipt["state"] == "completed" and receipt["sessionTeamId"] is None
    assert receipt["usage"] == {
        "source": "provider_usage",
        "llmModelId": "actual",
        "totalTokens": 17,
    }
    assert (
        receipt["responseSha256"]
        == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
    assert "private" not in str(receipt) and "content" not in str(receipt)
    row["teamId"] = "lab"
    row["messages"][0]["metadata"].clear()
    assert operate(cmd, store, api)["usage"] == {}
    row["lastTurnTerminalTurnId"] = "later"
    changed = operate(cmd, store, api)
    assert changed["state"] == "unverified" and "responseSha256" not in changed
    row["activeTurnId"] = "t"
    assert operate(cmd, store, api)["state"] == "running"
    row["teamId"] = "other"
    with pytest.raises(ValueError, match="session_mismatch"):
        operate(cmd, store, api)
    row.update(teamId="", agentId="b")
    with pytest.raises(ValueError, match="session_mismatch"):
        operate(cmd, store, api)
    cmd.agent = "b"
    with pytest.raises(ValueError, match="not_team_member"):
        operate(cmd, store, api)
    assert not store.rows("task") and all(method == "GET" for method, _ in calls)


def test_receipts_are_silent_scoped_and_idempotent(
    remote, store, tmp_path, monkeypatch
):
    import json

    from scripts.assistant_ops import notice

    api, routes, calls = remote
    routes["teams"]["teams"] = [{"teamId": "lab", "members": [], "status": "active"}]
    out = []
    manager = "00000000-1111-2222-3333-444444444444"
    reviewer = "22222222-3333-4444-5555-666666666666"
    settings = tmp_path / "links" / "lab.json"
    settings.parent.mkdir()
    settings.write_text(
        json.dumps({"root": str(tmp_path), "manager": manager, "reviewer": reviewer})
    )
    settings.chmod(0o600)
    proof = tmp_path / "test-1" / "coordination" / "result.json"
    proof.parent.mkdir(parents=True)
    proof.write_text("never include raw receipt")
    cmd = Namespace(
        cmd="handoff", home=tmp_path, team="lab", cycle="test-1", receipt="result.json"
    )
    monkeypatch.setattr(
        notice, "queue_local", lambda dest, text: out.append((dest, text))
    )
    monkeypatch.setenv("CODEX_THREAD_ID", manager)
    row = operate(cmd, store, api)
    inbox = Namespace(cmd="inbox", home=tmp_path, team="lab")
    ack = Namespace(cmd="received", home=tmp_path, team="lab", id=row["id"])
    assert row["state"] == "stored" and row["destination"] == "reviewer"
    assert operate(cmd, store, api) == row
    assert execute(inbox, store) == []
    with pytest.raises(ValueError, match="not_pending"):
        execute(ack, store)
    monkeypatch.setenv("CODEX_THREAD_ID", reviewer)
    assert execute(inbox, store) == [row]
    inbox.cycle = "test-2"
    assert execute(inbox, store) == []
    inbox.cycle = "test-1"
    assert execute(Namespace(cmd="report"), store)["pendingHandoffs"] == 1
    other = operate(cmd, store, api)
    assert other["destination"] == "manager"
    assert execute(ack, store)["state"] == "received"
    assert execute(inbox, store) == []
    assert not out
    assert "never include" not in str(store.rows("handoff"))
    monkeypatch.setenv("CODEX_THREAD_ID", "unknown")
    with pytest.raises(ValueError, match="not_a_participant"):
        operate(cmd, store, api)
    with pytest.raises(ValueError, match="not_a_participant"):
        execute(inbox, store)
    monkeypatch.setenv("CODEX_THREAD_ID", manager)
    assert operate(cmd, store, api)["state"] == "received"
    assert execute(inbox, store) == [other]
    proof.write_text("second version")
    with pytest.raises(ValueError, match="receipt_changed"):
        execute(
            Namespace(cmd="received", home=tmp_path, team="lab", id=other["id"]), store
        )
    current = operate(cmd, store, api)
    assert current["sha256"] != row["sha256"]
    monkeypatch.setenv("CODEX_THREAD_ID", reviewer)
    assert execute(inbox, store) == [current]
    assert notice.enqueue(store, manager, lambda *args: out.append(args)) == 0
    assert not out
    monkeypatch.setenv("CODEX_THREAD_ID", manager)
    cmd.receipt = "../other.json"
    with pytest.raises(ValueError):
        operate(cmd, store, api)
    cmd.receipt = "other.json"
    (proof.parent / cmd.receipt).symlink_to(settings)
    with pytest.raises(ValueError, match="unsafe_receipt"):
        operate(cmd, store, api)
    settings.chmod(0o644)
    with pytest.raises(ValueError, match="private_link_required"):
        operate(cmd, store, api)
    assert all(method == "GET" for method, _ in calls)


def test_silent_handoff_batch_survives_reopen_and_keeps_legacy_out_of_inbox(
    remote, store, tmp_path, monkeypatch
):
    import hashlib
    import json

    from scripts.assistant_ops import notice

    api, routes, _ = remote
    routes["teams"]["teams"] = [{"teamId": "lab", "members": [], "status": "active"}]
    manager = "00000000-1111-2222-3333-444444444444"
    reviewer = "22222222-3333-4444-5555-666666666666"
    link = tmp_path / "links/lab.json"
    link.parent.mkdir()
    link.write_text(
        json.dumps({"root": str(tmp_path), "manager": manager, "reviewer": reviewer})
    )
    link.chmod(0o600)
    cmd = Namespace(cmd="handoff", home=tmp_path, team="lab")
    monkeypatch.setattr(
        notice, "queue_local", lambda *_: pytest.fail("unexpected visible message")
    )
    monkeypatch.setenv("CODEX_THREAD_ID", manager)
    for i, name in enumerate(
        ["legacy.md", "result.json", "review.json", "decision.json", "plan.md"]
    ):
        cmd.receipt = name
        cmd.cycle = "run-2" if i == 4 else "run-1"
        p = tmp_path / cmd.cycle / "coordination" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("private")
        if i == 0:
            key = digest(
                [
                    "lab",
                    cmd.cycle,
                    name,
                    hashlib.sha256(b"private").hexdigest(),
                    manager,
                    reviewer,
                    "reviewer",
                ]
            )
            store.put("handoff", key, {"state": "queued"})
        row = operate(cmd, store, api)
        assert row["state"] == ("stored" if i else "queued")
        assert operate(cmd, store, api) == row
    monkeypatch.setenv("CODEX_THREAD_ID", reviewer)
    check = Namespace(cmd="inbox", home=tmp_path, team="lab", cycle="run-1")
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as db:
        reopened = Ledger(db)
        rows = execute(check, reopened)
        assert len(rows) == 3 and "private" not in str(rows)
        for r in rows:
            execute(
                Namespace(cmd="received", home=tmp_path, team="lab", id=r["id"]),
                reopened,
            )
        assert execute(check, reopened) == []
        check.cycle = "run-2"
        assert [r["receipt"] for r in execute(check, reopened)] == ["plan.md"]
        assert len(store.rows("handoff")) == 5


@pytest.mark.parametrize("lost", [False, True])
def test_team_order_claims_once_even_if_manager_is_busy(
    remote, store, tmp_path, monkeypatch, lost
):
    import json

    from scripts.assistant_ops import notice, orders

    api, routes, calls = remote
    routes["teams"]["teams"] = [{"teamId": "lab", "members": [], "status": "active"}]
    manager = "11111111-2222-3333-4444-555555555555"
    reviewer = "22222222-3333-4444-5555-666666666666"
    link = tmp_path / "links/lab.json"
    link.parent.mkdir()
    link.write_text(
        json.dumps({"root": str(tmp_path), "manager": manager, "reviewer": reviewer})
    )
    link.chmod(0o600)
    file = tmp_path / "r1/coordination/plan.md"
    file.parent.mkdir(parents=True)
    file.write_text("private note")
    cmd = Namespace(
        home=tmp_path,
        key="work1",
        team="lab",
        cycle="r1",
        receipt="plan.md",
        revision="1",
        flow="study",
    )
    run = {
        "id": "run1",
        "flow": {"id": "study"},
        "teamId": "lab",
        "revision": 1,
        "status": "running",
        "current": 1,
        "attempts": [{"sessionId": "member"}],
    }
    fields = {"goal": "approved only"}
    routes["teams/lab/workflows/study/runs"] = (
        httpx.ReadTimeout("lost") if lost else run
    )
    routes["teams/lab/workflow-runs/run1"] = run
    monkeypatch.setenv("CODEX_THREAD_ID", manager)
    with pytest.raises(ValueError, match="reviewer_required"):
        orders.dispatch(cmd, store, api, fields)
    monkeypatch.setenv("CODEX_THREAD_ID", reviewer)
    if lost:
        with pytest.raises(httpx.ReadTimeout):
            orders.dispatch(cmd, store, api, fields)
    else:
        store.start(api, cmd.key, cmd.team, fields, cmd.flow, 1)
    row = orders.dispatch(cmd, store, api, fields)
    assert row["managerReceipt"] == "stored" and row["workflow"] == (
        "uncertain" if lost else "submitted"
    )
    assert orders.dispatch(cmd, store, api, fields) == row
    with pytest.raises(ValueError, match="cycle_order_conflict"):
        orders.dispatch(Namespace(**dict(vars(cmd), key="second")), store, api, fields)
    with pytest.raises(ValueError, match="task_key_conflict"):
        orders.dispatch(cmd, store, api, {"goal": "different"})
    assert sum(m == "POST" for m, _ in calls) == 1
    assert "private note" not in str(
        store.rows("order")
    ) and "approved only" not in str(store.rows("order"))
    if lost:
        return
    monkeypatch.setattr(orders, "now", lambda: store.rows("order")[0]["created"] + 301)
    orders.patrol_orders(store)
    assert store.get("watch", "order/work1")["issue"] == "workflow_not_started"
    store.refresh(api, "work1")
    orders.patrol_orders(store)
    assert store.get("watch", "order/work1")["issue"] == "manager_unread"
    assert orders.report(store)[0]["memberSessions"] == 1
    sent = []
    for _ in range(2):
        orders.patrol_orders(store)
        notice.enqueue(store, manager, lambda *a: sent.append(a))
    assert len(sent) == 1
    monkeypatch.setenv("CODEX_THREAD_ID", manager)
    notice.inbox(
        Namespace(
            cmd="received",
            home=tmp_path,
            team="lab",
            id=store.rows("order")[0]["delivery"],
        ),
        store,
    )
    orders.patrol_orders(store)
    assert store.get("watch", "order/work1")["issue"] == ""
    assert orders.report(store)[0]["managerReceipt"] == "received"


def test_notice_wait_does_not_hold_management_lock(tmp_path, monkeypatch):
    import fcntl
    from scripts.assistant_ops import notice

    def send(thread, message):
        with (tmp_path / "lock").open("a") as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with closing(sqlite3.connect(tmp_path / "ops.db")) as db:
                store = Ledger(db)
                event, = store.rows("event")
                store.put("event", event["id"], dict(event, acknowledged=True))

    with closing(sqlite3.connect(tmp_path / "ops.db")) as db:
        Ledger(db).mark("platform", "failed")
        monkeypatch.setattr(notice, "queue_local", send)
        monkeypatch.setattr("sys.argv", ["notice", "--home", str(tmp_path), "--thread",
                                        "00000000-1111-2222-3333-444444444444"])
        assert notice.main() == 0
        event, = Ledger(db).rows("event")
        assert event["acknowledged"] and event["queued"]


def test_approvals_can_find_new_team_session_before_patrol(store):
    from types import SimpleNamespace
    store.put("task", "job", dict(flow="f", target="team", run="r", sessions=["prior"], state="submitted"))
    store.put("task", "done", dict(flow="f", target="team", run="closed", state="completed"))

    def run(team, rid):
        assert (team, rid) == ("team", "r")
        return {"attempts": [{"sessionId": None}, {"sessionId": "fresh"}]}

    assert store.tracked(SimpleNamespace(run=run)) == {"prior", "fresh"}
    assert store.tracked() == {"prior"}
