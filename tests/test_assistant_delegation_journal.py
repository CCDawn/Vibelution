"""Goal provenance crosses real native Journal turns without weakening dispatch."""
from __future__ import annotations

import dataclasses
import json
import threading
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest

from core.assistant_runtime import delegation, native
from core.assistant_runtime.dispatch import DispatchError, DispatchService
from core.assistant_runtime.task_source import resolve_task
from core.chat import turn_journal as journal
from core.infrastructure import native_runtime


@pytest.fixture
def canonical_goal(tmp_path, monkeypatch):
    """Inject only native identity/storage; Journal append, replay and readers are real."""
    root = tmp_path / "native-profile"
    root.mkdir()
    runtime = {"agentId": "assistant-a", "sessionId": "own-session", "turnId": "operator-turn"}
    directory = SimpleNamespace(PROJECT_ROOT=root, current_agent_runtime=lambda: dict(runtime))
    sessions = SimpleNamespace(PROJECT_ROOT=root, SessionNotFoundError=type("Missing", (Exception,), {}),
        SessionBusyError=type("Busy", (Exception,), {}), SessionValidationError=type("Invalid", (Exception,), {}))
    opened = SimpleNamespace(directory_store_project_root=lambda: root, get_open_directory_store=lambda: object())
    monkeypatch.setattr(native_runtime, "_ASSISTANT_NATIVE_ROOT", root)
    monkeypatch.setattr(native, "_STARTED", True)
    monkeypatch.setattr(native, "_STOP_REQUESTED", threading.Event())
    monkeypatch.setattr(native, "_LOCK", threading.RLock())
    monkeypatch.setattr(native, "_AGENT_ID", runtime["agentId"])
    monkeypatch.setattr(native, "_SESSION_ID", runtime["sessionId"])
    monkeypatch.setattr(native, "_OFFLINE_MIGRATION", False)
    monkeypatch.setattr(native, "_QUIESCING", False)
    monkeypatch.setattr(native, "_services", lambda: (directory, None, sessions, opened))
    monkeypatch.setattr(native, "_projection", lambda: pytest.fail("source read hydrated/repaired Session"))
    monkeypatch.setattr(journal.developer_sandbox, "sandboxed_workspace_path",
                        lambda project, *parts: Path(project).joinpath("workspace", *parts))

    content = "目标：🧭检查失败组件，保留组合字符 e\u0301，完成后核验原回执。"
    start, user = journal.append_turn_events(root, runtime["sessionId"], runtime["turnId"], [
        {"event_type": journal.EVENT_TURN_STARTED, "status": "running", "source": "submit_session_message",
         "correlation_id": "operator-submit", "source_kind": "operator", "visible_in_model": False,
         "payload": {"agentId": runtime["agentId"], "source": "raw"}},
        {"event_type": journal.EVENT_USER_MESSAGE, "source": "submit_session_message", "provider_role": "user",
         "correlation_id": "operator-submit", "source_kind": "operator",
         "payload": {"content": content, "source": "raw", "metadata": {
             "clientSubmissionId": "operator-submit", "turnId": runtime["turnId"]}}},
    ])
    task, reference, _ = resolve_task(dict(runtime), task_source={})
    assert task == content and reference["eventId"] == user.event_id
    journal.append_turn_event(root, runtime["sessionId"], runtime["turnId"], journal.EVENT_TURN_COMPLETED,
                              status="completed", visible_in_model=False)
    runtime["turnId"] = "proactive-turn"
    current_start, current_user = journal.append_turn_events(root, runtime["sessionId"], runtime["turnId"], [
        {"event_type": journal.EVENT_TURN_STARTED, "status": "running", "source": "submit_session_message",
         "source_kind": "personal-assistant-dialogue", "correlation_id": "patrol-trigger", "visible_in_model": False,
         "payload": {"agentId": runtime["agentId"], "source": "proactive"}},
        {"event_type": journal.EVENT_USER_MESSAGE, "source": "submit_session_message", "provider_role": "user",
         "source_kind": "personal-assistant-dialogue", "correlation_id": "patrol-trigger",
         "payload": {"content": "检查已授权目标的原任务回执。", "source": "proactive", "metadata": {
             "clientSubmissionId": "patrol-trigger", "kind": "proactive", "proactive": True}}},
    ])
    return SimpleNamespace(root=root, runtime=runtime, directory=directory, sessions=sessions, opened=opened,
        reference=reference, start=start, user=user, current_start=current_start, current_user=current_user,
        content=content, path=journal.turn_journal_path(root, runtime["sessionId"]))


def inventory(folder):
    return {str(path.relative_to(folder)): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in folder.rglob("*") if path.is_file()}


def rewrite_event(env, event_id, **changes):
    events = journal.load_turn_events(env.root, env.runtime["sessionId"])
    assert all(isinstance(event, journal.TurnJournalEvent) for event in events)
    journal.rewrite_turn_events(env.root, env.runtime["sessionId"], [
        dataclasses.replace(event, **changes) if event.event_id == event_id else event for event in events])


def test_real_operator_goal_can_be_verified_from_real_proactive_turn_without_journal_writes(canonical_goal):
    env = canonical_goal
    before = inventory(env.root)
    events = journal.load_turn_events(env.root, "own-session")
    assert env.user in events and env.current_user in events
    assert env.current_user.payload["source"] == "proactive"
    assert any(event.turn_id == "operator-turn" and event.event_type == journal.EVENT_TURN_COMPLETED for event in events)
    assert delegation.read_goal_source(dict(env.runtime), deepcopy(env.reference)) == env.reference
    assert inventory(env.root) == before
    assert env.content not in json.dumps(env.reference, ensure_ascii=False)


def test_proactive_turns_resolve_stored_operator_source_like_goal_reads(canonical_goal):
    env = canonical_goal
    assert delegation.read_goal_source(dict(env.runtime), env.reference) == env.reference
    source = native.read_task_source(dict(env.runtime), source_ref=env.reference)
    assert (source["turnId"], source["eventId"], source["content"]) == (
        env.user.turn_id, env.user.event_id, env.content)
    task, reference, hint = resolve_task(dict(env.runtime), task_source={}, source_ref=env.reference)
    assert task == env.content and reference == env.reference and hint == ""


@pytest.mark.anyio
async def test_proactive_turn_dispatches_assistant_authored_write_on_the_real_operator_basis(canonical_goal, tmp_path):
    env = canonical_goal
    target = tmp_path / "target-project"
    target.mkdir()
    started = []

    class Client:
        async def diagnostics(self):
            return {}

        async def start_task(self, **kwargs):
            started.append(kwargs)
            return {"taskId": "native-proactive", "status": "running"}

    service = DispatchService(tmp_path / "dispatch-profile", {"project-a": target},
                              client_factory=lambda *_args, **_kwargs: Client())
    result = await service.dispatch_write_from_source("project-a", agent_id="worker-a", dispatch_id="proactive-write",
                                                      runtime=dict(env.runtime), task="修复已核验的缺陷")
    assert result["nativeTaskId"] == "native-proactive"
    assert started[0]["task"] == "修复已核验的缺陷"
    record = json.loads(service._path("proactive-write").read_text(encoding="utf-8"))
    assert record["sourceRef"]["turnId"] == "operator-turn"
    assert env.content not in json.dumps(record, ensure_ascii=False)


def test_goal_creation_works_from_patrol_and_continuation_turns_within_the_window(canonical_goal, tmp_path):
    env = canonical_goal
    target = tmp_path / "target-project"
    target.mkdir()
    service = DispatchService(tmp_path / "dispatch-profile", {"project-a": target},
                              client_factory=lambda *_args, **_kwargs: pytest.fail("goal creation opens no client"))
    goal = {"goal_id": "goal-patrol", "targets": [{"project_id": "project-a", "agent_id": "worker"}],
            "permission_profile": "workspace_write", "max_tasks": 2, "ttl_minutes": 10}
    row = service.delegation.create(goal, dict(env.runtime))
    assert row["sourceTurnId"] == "operator-turn"
    # 系统续接轮同样能建目标；依据仍是最近一条本人消息。
    journal.append_turn_events(env.root, "own-session", "continuation-turn", [
        {"event_type": journal.EVENT_TURN_STARTED, "status": "running", "source": "submit_session_message",
         "correlation_id": "managed-continuation", "source_kind": "", "visible_in_model": False,
         "payload": {"agentId": env.runtime["agentId"], "source": "raw"}},
        {"event_type": journal.EVENT_USER_MESSAGE, "source": "submit_session_message", "provider_role": "user",
         "correlation_id": "managed-continuation", "source_kind": "",
         "payload": {"content": "继续推进当前会话中的剩余工作。", "source": "raw", "metadata": {
             "clientSubmissionId": "managed-continuation", "kind": "managed_continuation"}}},
    ])
    env.runtime["turnId"] = "continuation-turn"
    row = service.delegation.create({**goal, "goal_id": "goal-continuation"}, dict(env.runtime))
    assert row["sourceTurnId"] == "operator-turn"


def test_goal_creation_requires_a_fresh_operator_message(canonical_goal, tmp_path):
    env = canonical_goal
    target = tmp_path / "target-project"
    target.mkdir()
    service = DispatchService(tmp_path / "dispatch-profile", {"project-a": target},
                              client_factory=lambda *_args, **_kwargs: pytest.fail("goal creation opens no client"))
    goal = {"goal_id": "goal-fresh", "targets": [{"project_id": "project-a", "agent_id": "worker"}],
            "permission_profile": "workspace_write", "max_tasks": 2, "ttl_minutes": 10}
    assert service.delegation.create(goal, dict(env.runtime))["sourceTurnId"] == "operator-turn"
    from datetime import datetime, timedelta, timezone
    aged = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat().replace("+00:00", "Z")
    rewrite_event(env, env.user.event_id, timestamp=aged)
    with pytest.raises(DispatchError) as expired:
        service.delegation.create({**goal, "goal_id": "goal-expired"}, dict(env.runtime))
    assert expired.value.code == "TASK_SOURCE_NO_OPERATOR_MESSAGE"
    assert not list((tmp_path / "dispatch-profile" / "assistant_delegation").glob("goal-*.json"))


@pytest.mark.parametrize("source_kind", ["agent", "system", "proactive"])
def test_real_journal_original_source_cannot_be_promoted_from_nonoperator_kind(canonical_goal, source_kind):
    env = canonical_goal
    rewrite_event(env, env.user.event_id, source_kind=source_kind)
    with pytest.raises(DispatchError) as failure:
        delegation.read_goal_source(dict(env.runtime), env.reference)
    assert failure.value.code == "DELEGATION_SOURCE_UNAVAILABLE"


@pytest.mark.parametrize("change", ["proactive_payload", "agent_metadata", "system_metadata", "agent_actor",
                                   "foreign_start_agent", "invisible", "imported_source"])
def test_real_journal_provenance_flags_cannot_self_declare_operator(canonical_goal, change):
    env = canonical_goal
    payload = deepcopy(env.user.payload)
    if change == "foreign_start_agent":
        rewrite_event(env, env.start.event_id, payload={**env.start.payload, "agentId": "other-agent"})
    elif change == "invisible":
        rewrite_event(env, env.user.event_id, visible_in_model=False)
    elif change == "imported_source":
        rewrite_event(env, env.user.event_id, source="imported_transcript")
    else:
        if change == "proactive_payload":
            payload["source"] = "proactive"
            payload["metadata"].update(kind="proactive", proactive=True)
        elif change == "agent_metadata":
            payload["metadata"]["agentId"] = "assistant-a"
        elif change == "system_metadata":
            payload["metadata"]["system"] = True
        else:
            payload["metadata"]["actorType"] = "agent"
        rewrite_event(env, env.user.event_id, payload=payload)
    with pytest.raises(DispatchError) as failure:
        delegation.read_goal_source(dict(env.runtime), env.reference)
    assert failure.value.code == "DELEGATION_SOURCE_UNAVAILABLE"


@pytest.mark.parametrize("change", ["user_correlation", "start_correlation", "client_submission", "event_id",
                                   "content_hash", "span_hash", "range"])
def test_real_journal_correlation_event_and_hash_tampering_is_rejected(canonical_goal, change):
    env = canonical_goal
    reference = deepcopy(env.reference)
    if change == "user_correlation":
        rewrite_event(env, env.user.event_id, correlation_id="forged-submission")
    elif change == "start_correlation":
        rewrite_event(env, env.start.event_id, correlation_id="forged-start")
    elif change == "client_submission":
        payload = deepcopy(env.user.payload)
        payload["metadata"]["clientSubmissionId"] = "forged-client"
        rewrite_event(env, env.user.event_id, payload=payload)
    elif change == "event_id":
        reference["eventId"] = env.current_user.event_id
    elif change in {"content_hash", "span_hash"}:
        reference[{"content_hash": "contentHash", "span_hash": "spanHash"}[change]] = "0" * 64
    else:
        reference["end"] += 1
    with pytest.raises(DispatchError) as failure:
        delegation.read_goal_source(dict(env.runtime), reference)
    expected = "DELEGATION_SOURCE_CHANGED" if change in {"content_hash", "span_hash", "range"} else "DELEGATION_SOURCE_UNAVAILABLE"
    assert failure.value.code == expected


@pytest.mark.parametrize("change", ["reference_agent", "reference_session", "runtime_agent", "runtime_session",
                                   "runtime_turn", "directory_root", "sessions_root", "store_root", "closed_store"])
def test_real_journal_goal_cannot_cross_agent_session_runtime_or_native_root(canonical_goal, change):
    env = canonical_goal
    runtime, reference = dict(env.runtime), deepcopy(env.reference)
    if change.startswith("reference_"):
        reference[{"reference_agent": "agentId", "reference_session": "sessionId"}[change]] = "foreign"
    elif change.startswith("runtime_"):
        runtime[{"runtime_agent": "agentId", "runtime_session": "sessionId", "runtime_turn": "turnId"}[change]] = "foreign"
    elif change == "directory_root":
        env.directory.PROJECT_ROOT = env.root / "foreign"
    elif change == "sessions_root":
        env.sessions.PROJECT_ROOT = env.root / "foreign"
    elif change == "store_root":
        env.opened.directory_store_project_root = lambda: env.root / "foreign"
    else:
        env.opened.get_open_directory_store = lambda: None
    with pytest.raises(DispatchError) as failure:
        delegation.read_goal_source(runtime, reference)
    assert failure.value.code == "DELEGATION_IDENTITY_INVALID"


@pytest.mark.parametrize("terminal", sorted(journal.TERMINAL_EVENTS))
def test_real_current_terminal_event_revokes_goal_source_read(canonical_goal, terminal):
    env = canonical_goal
    journal.append_turn_event(env.root, "own-session", "proactive-turn", terminal, status="completed", visible_in_model=False)
    with pytest.raises(DispatchError) as failure:
        delegation.read_goal_source(dict(env.runtime), env.reference)
    assert failure.value.code == "DELEGATION_TURN_UNAVAILABLE"


@pytest.mark.parametrize("change", ["deleted_event", "deleted_turn", "corrupt_original", "deleted_journal"])
def test_removed_or_corrupt_original_source_is_not_recovered_from_cached_or_current_text(canonical_goal, change):
    env = canonical_goal
    assert delegation.read_goal_source(dict(env.runtime), env.reference) == env.reference
    if change in {"deleted_event", "deleted_turn"}:
        events = journal.load_turn_events(env.root, "own-session")
        journal.rewrite_turn_events(env.root, "own-session", [event for event in events
            if (event.event_id != env.user.event_id if change == "deleted_event" else event.turn_id != "operator-turn")])
    elif change == "corrupt_original":
        lines = env.path.read_text(encoding="utf-8").splitlines()
        env.path.write_text("\n".join("{invalid-original-event" if json.loads(line)["eventId"] == env.user.event_id else line
                                     for line in lines) + "\n", encoding="utf-8")
    else:
        env.path.unlink()
    with pytest.raises(DispatchError) as failure:
        delegation.read_goal_source(dict(env.runtime), env.reference)
    assert failure.value.code in {"DELEGATION_SOURCE_UNAVAILABLE", "DELEGATION_TURN_UNAVAILABLE"}
