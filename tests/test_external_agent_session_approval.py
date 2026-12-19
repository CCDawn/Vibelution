"""Session-level bound preview/decision for external task approvals.

These tests drive the new workbench session route helpers through the real
in-memory approval registry and the real task-service bound validation chain,
with only the Project/Agent/Team authority and task storage isolated in tmp.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from copy import deepcopy
from pathlib import Path

import pytest

from core.web.services import (
    agent_config_authority,
    agent_directory_service,
    session_service,
    team_service,
)
from core.web.services.external_agent import session_approval
from core.web.services.external_agent.approval_binding import (
    freeze_arguments,
    register_external_session,
    registered_external_task,
    unregister_external_session,
)
from core.web.services.external_agent.service import (
    ExternalAgentTaskService,
    ExternalAgentTaskServiceDependencies,
)
from core.web.services.external_agent.store import ExternalAgentTaskStore
from core.web.services.local_assistant.service import LocalAssistantTaskService
from core.web.services.local_assistant.task_cleanup import (
    LocalAssistantCleanupTaskStore,
)
from core.web.services.session import tool_approvals
from core.web.services.session.tool_approvals import (
    ToolApprovalConflictError,
    ToolApprovalNotFoundError,
)
from tests.test_external_agent_task_service import FakeRuntime
from tests.test_tool_approval_flow import _wait_for_pending

OWNER = "private-task-owner"
AGENT_ID = "coder"
CONFIG_REVISION = 3
CONFIG_HASH = "hash-3"
AUTHORITY = "a" * 64
RUNTIME_REVISION = "runtime-rev"
PREVIEW_FIELDS = {
    "taskId", "sessionId", "agentId", "requestId", "turnId", "callId", "toolName",
    "revision", "approval", "risk", "permissionPreset", "decisionFingerprint",
    "configRevision", "configHash", "argumentsJson", "executionArgumentsJson",
}
FUTURE = "2099-01-01T00:00:00Z"


class Harness:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.project = tmp_path / "project"
        self.project.mkdir()
        self.runtime_home = tmp_path / "runtime"
        self.runtime_home.mkdir()
        self.authority = AUTHORITY
        self.counter = 0
        self.threads: list[threading.Thread] = []
        self.outcomes: list[dict[str, object]] = []
        self.registrations: list[tuple[str, str, str]] = []
        self.lane_calls: list[tuple[str, Path]] = []
        self.sessions: dict[str, dict] = {}
        self.runtime = FakeRuntime()
        self.runtime.agents[0].update(
            agentId=AGENT_ID,
            configRevision=CONFIG_REVISION,
            configHash=CONFIG_HASH,
            status="active",
            conversationIndexKind="personal_agent",
            externalMaximumPermissionProfile="workspace_write",
        )
        monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path))
        monkeypatch.setattr(session_service, "PROJECT_ROOT", self.project)
        monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", self.project)
        monkeypatch.setattr(team_service, "PROJECT_ROOT", self.project)
        monkeypatch.setattr("vibelution_storage.resolve_project_runtime_home", lambda _project: self.runtime_home)
        from core.web.services.local_assistant import service as local_assistant_service

        monkeypatch.setattr(
            local_assistant_service,
            "resolve_project_runtime_home",
            lambda _project: self.runtime_home,
        )
        monkeypatch.setattr(
            agent_directory_service,
            "load_agent_record",
            lambda agent_id, **kwargs: self.runtime.get_agent(agent_id, **kwargs),
        )
        monkeypatch.setattr(agent_config_authority, "agent_config_hash", lambda agent: agent.get("configHash"))
        monkeypatch.setattr(tool_approvals, "_canonical_agent_configs", lambda agent_id="": [])
        monkeypatch.setattr(session_service, "load_session_chat_state", self._load_session)
        monkeypatch.setattr(session_approval, "_lane_service", self._lane_service)
        self.dependencies = ExternalAgentTaskServiceDependencies(
            list_agents=self.runtime.list_agents,
            get_agent=self.runtime.get_agent,
            active_team_lookup=self.runtime.active_team,
            create_session=self.runtime.create_session,
            submit_message=self.runtime.submit_message,
            get_session_detail=self.runtime.get_detail,
            list_approvals=lambda session_id, **kwargs: tool_approvals.list_tool_approval_requests(
                session_id, status=str(kwargs.get("status") or "")
            ),
            resolve_approval=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("generic task approval path must not run")
            ),
            stop_turn=self.runtime.stop_turn,
            record_event=self.runtime.record_event,
            register_approval_session=register_external_session,
            unregister_approval_session=unregister_external_session,
            registered_approval_task=registered_external_task,
            preview_bound_approval=tool_approvals.preview_external_task_approval,
            resolve_bound_approval=tool_approvals.resolve_external_task_approval,
        )

    def _load_session(self, _project_root, session_id):
        raw = self.sessions.get(session_id)
        return deepcopy(raw) if isinstance(raw, dict) else None

    def _lane_service(self, project_root: Path, lane: str, store: ExternalAgentTaskStore):
        self.lane_calls.append((lane, Path(store.root).resolve()))
        if lane == "local":
            return LocalAssistantTaskService(
                store,
                project_root=project_root,
                dependencies=self.dependencies,
                authority_fingerprint=lambda: self.authority,
                workspace_factory=lambda _task_id: self.project,
            )
        return ExternalAgentTaskService(
            store,
            dependencies=self.dependencies,
            operator_permission_ceiling="workspace_write",
            runtime_permission_ceiling="workspace_write",
            lease_seconds=30,
            approval_persist_enabled=True,
        )

    def store(self, lane: str = "external", *, legacy_local: bool = False) -> ExternalAgentTaskStore:
        if lane == "local" and not legacy_local:
            return LocalAssistantCleanupTaskStore(self.runtime_home / "local_assistant_tasks")
        return ExternalAgentTaskStore(self.runtime_home / "external_agents")

    def create_task(
        self,
        *,
        lane: str = "external",
        legacy_local: bool = False,
        status: str = "running",
        session_id: str = "session-1",
        turn_id: str = "turn-1",
        profile: str = "workspace_write",
    ) -> dict:
        self.counter += 1
        store = self.store(lane, legacy_local=legacy_local)
        record, _ = store.create_task(
            owner_id=OWNER,
            agent_id=AGENT_ID,
            task_digest="task-digest",
            client_request_id=f"request-{self.counter}",
            request_digest="request-digest",
            permission_profile=profile,
            lease_seconds=30,
            adapter_connection_id="connection",
            runtime_revision=RUNTIME_REVISION,
        )
        fields = {
            "sessionId": session_id,
            "turnId": turn_id,
            "leaseExpiresAt": FUTURE,
            "deadlineAt": FUTURE,
        }
        if lane == "local" or legacy_local:
            fields["localCleanupAuthorityFingerprint"] = AUTHORITY
        if lane == "local" and not legacy_local:
            fields["localAuthorityFingerprint"] = AUTHORITY
            fields["localWorkspacePath"] = str(self.project)
        record = store.transition(
            record["taskId"],
            status="running",
            expected_revision=record["revision"],
            fields=fields,
        )
        if status == "awaiting_approval":
            record = store.transition(
                record["taskId"],
                status="awaiting_approval",
                expected_revision=record["revision"],
            )
        elif status != "running":
            raise ValueError(status)
        self.sessions[session_id] = {
            "conversation_id": session_id,
            "agent_id": AGENT_ID,
            "conversation_index_kind": "hidden",
            "metadata": {
                "source": "external_agent_task",
                "externalTaskId": record["taskId"],
                "effectivePermissionProfile": profile,
                "runtimeRevision": RUNTIME_REVISION,
            },
        }
        self.runtime.details[session_id] = {
            "sessionId": session_id,
            "phase": "idle",
            "running": False,
            "messages": [],
        }
        return record

    def read_task(self, task_id: str, *, lane: str = "external", legacy_local: bool = False) -> dict:
        return self.store(lane, legacy_local=legacy_local).get_task(task_id)

    def transition_task(
        self,
        task_id: str,
        *,
        lane: str = "external",
        legacy_local: bool = False,
        status: str = "running",
        fields: dict | None = None,
    ) -> dict:
        store = self.store(lane, legacy_local=legacy_local)
        current = store.get_task(task_id)
        return store.transition(
            task_id,
            status=status,
            expected_revision=current["revision"],
            fields=fields or {},
        )

    def install_approval(
        self,
        record: dict,
        *,
        approval: str = "always",
        tool_name: str = "exec_command",
        risk: str = "execute",
        arguments: dict | None = None,
        execution_arguments: dict | None = None,
        call_id: str | None = None,
    ) -> tuple[dict, threading.Thread, dict]:
        session_id = record["sessionId"]
        turn_id = record["turnId"]
        task_id = record["taskId"]
        arguments = arguments or {"command": "actual command", "value": 2**80}
        execution_arguments = execution_arguments or {
            **arguments,
            "timeoutSeconds": 30,
        }
        register_external_session(
            task_id=task_id,
            session_id=session_id,
            agent_id=AGENT_ID,
            launcher_local=bool(record.get("localAuthorityFingerprint")),
        )
        self.registrations.append((task_id, session_id, AGENT_ID))
        outcome: dict[str, object] = {}
        call_id = call_id or f"call-{self.counter}-{uuid.uuid4().hex[:8]}"

        def wait() -> None:
            outcome["value"] = tool_approvals.authorize_or_wait(
                session_id=session_id,
                turn_id=turn_id,
                agent_id=AGENT_ID,
                call_id=call_id,
                tool_name=tool_name,
                tool_args=arguments,
                approval=approval,
                risk=risk,
                decision_fingerprint="fingerprint",
                config_revision=CONFIG_REVISION,
                config_hash=CONFIG_HASH,
                permission_preset="request_approval",
                timeout_seconds=10,
                external_task_id=task_id,
                external_arguments_json=freeze_arguments(arguments),
                external_execution_arguments_json=freeze_arguments(execution_arguments),
            )

        thread = threading.Thread(target=wait, daemon=True)
        thread.start()
        pending = _wait_for_pending(session_id)
        self.threads.append(thread)
        self.outcomes.append(outcome)
        return pending, thread, outcome


@pytest.fixture
def env(tmp_path, monkeypatch):
    tool_approvals.reset_tool_approval_state(clear_durable=False)
    harness = Harness(tmp_path, monkeypatch)
    yield harness
    tool_approvals.reset_tool_approval_state(clear_durable=False)
    for thread in harness.threads:
        thread.join(timeout=3)
    for task_id, session_id, agent_id in harness.registrations:
        unregister_external_session(
            task_id=task_id,
            session_id=session_id,
            agent_id=agent_id,
        )


def _preview(harness: Harness, record: dict, request_id: str, *, session_id: str | None = None):
    return session_approval.preview_session_external_task_approval(
        session_id=session_id or record["sessionId"],
        request_id=request_id,
    )


def _decide(
    harness: Harness,
    record: dict,
    request_id: str,
    decision: str,
    revision: str,
    *,
    session_id: str | None = None,
):
    return session_approval.resolve_session_external_task_approval(
        session_id=session_id or record["sessionId"],
        request_id=request_id,
        decision=decision,
        expected_revision=revision,
    )


@pytest.mark.parametrize(
    ("lane", "legacy_local"),
    [("external", False), ("local", False), ("external", True)],
)
def test_bound_preview_and_accept_restore_awaiting_approval(env, lane, legacy_local):
    record = env.create_task(
        lane=lane,
        legacy_local=legacy_local,
        status="awaiting_approval",
    )
    pending, thread, outcome = env.install_approval(record)
    request_id = pending["requestId"]
    preview = _preview(env, record, request_id)

    assert set(preview) == PREVIEW_FIELDS
    assert preview["taskId"] == record["taskId"]
    assert preview["sessionId"] == record["sessionId"]
    assert preview["agentId"] == AGENT_ID
    assert preview["requestId"] == request_id
    assert preview["turnId"] == record["turnId"]
    assert len(preview["revision"]) == 64
    assert str(2**80) in preview["argumentsJson"]
    assert json.loads(preview["executionArgumentsJson"]) == {
        "command": "actual command",
        "value": 2**80,
        "timeoutSeconds": 30,
    }
    assert env.lane_calls[-1][0] == ("local" if lane == "local" or legacy_local else "external")

    resolved = _decide(env, record, request_id, "accept", preview["revision"])
    assert resolved["status"] == "accepted"
    assert resolved["decision"] == "accept"
    assert resolved["externalTaskApproval"] is True
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert outcome["value"].allowed is True
    saved = env.read_task(record["taskId"], lane=lane, legacy_local=legacy_local)
    assert saved["status"] == "running"
    assert saved["approvalDecisions"][request_id]["decision"] == "accept"
    assert saved["approvalDecisions"][request_id]["revision"] == preview["revision"]

    repeated = _decide(env, record, request_id, "accept", preview["revision"])
    assert repeated["status"] == "accepted"
    assert env.read_task(record["taskId"], lane=lane, legacy_local=legacy_local)["revision"] == saved["revision"]


@pytest.mark.parametrize(
    ("decision", "status", "task_status", "thread_code"),
    [
        ("decline", "declined", "running", "approval_declined"),
        ("cancel", "cancelled", "cancelled", "approval_cancelled"),
    ],
)
def test_bound_decline_and_cancel_are_recorded_and_idempotent(
    env, decision, status, task_status, thread_code
):
    record = env.create_task(lane="external")
    pending, thread, outcome = env.install_approval(record)
    request_id = pending["requestId"]
    preview = _preview(env, record, request_id)

    resolved = _decide(env, record, request_id, decision, preview["revision"])
    assert resolved["status"] == status
    assert resolved["decision"] == decision
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert outcome["value"].code == thread_code
    saved = env.read_task(record["taskId"])
    assert saved["status"] == task_status
    assert saved["approvalDecisions"][request_id]["decision"] == decision

    repeated = _decide(env, record, request_id, decision, preview["revision"])
    assert repeated["status"] == status
    assert env.read_task(record["taskId"])["revision"] == saved["revision"]
    with pytest.raises(ToolApprovalConflictError):
        _decide(
            env,
            record,
            request_id,
            "accept" if decision != "accept" else "decline",
            preview["revision"],
        )
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, request_id, decision, "b" * 64)


def test_local_lane_requires_current_launcher_authority(env):
    record = env.create_task(lane="local")
    pending, _thread, _outcome = env.install_approval(record)
    request_id = pending["requestId"]
    preview = _preview(env, record, request_id)
    assert env.lane_calls[-1][0] == "local"

    env.authority = "b" * 64
    with pytest.raises(ToolApprovalConflictError):
        _preview(env, record, request_id)
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, request_id, "accept", preview["revision"])
    assert tool_approvals.get_tool_approval_request(record["sessionId"], request_id)["status"] == "pending"


@pytest.mark.parametrize(
    "mutation",
    [
        "session_source",
        "session_task",
        "session_agent",
        "session_hidden",
        "session_conversation",
        "record_task",
        "record_turn",
        "record_agent",
        "missing_task",
    ],
)
def test_session_binding_mismatch_is_rejected(env, mutation):
    record = env.create_task(lane="external")
    pending, _thread, _outcome = env.install_approval(record)
    request_id = pending["requestId"]
    session_id = record["sessionId"]
    if mutation == "session_source":
        env.sessions[session_id]["metadata"]["source"] = "generic"
    elif mutation == "session_task":
        env.sessions[session_id]["metadata"]["externalTaskId"] = "eat-forged"
    elif mutation == "session_agent":
        env.sessions[session_id]["agent_id"] = "other-agent"
    elif mutation == "session_hidden":
        env.sessions[session_id]["conversation_index_kind"] = "user_chat"
    elif mutation == "session_conversation":
        env.sessions[session_id]["conversation_id"] = "other-session"
    elif mutation in {"record_task", "record_turn", "record_agent"}:
        store = env.store("external")
        edited = store.get_task(record["taskId"])
        if mutation == "record_task":
            edited["taskId"] = "eat-forged"
        elif mutation == "record_turn":
            edited["turnId"] = "turn-forged"
        else:
            edited["agentId"] = "agent-forged"
        path = store.task_path(record["taskId"])
        path.write_text(
            json.dumps(edited, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    elif mutation == "missing_task":
        env.store("external").task_path(record["taskId"]).unlink()

    with pytest.raises(ToolApprovalConflictError):
        _preview(env, record, request_id)
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, request_id, "accept", "a" * 64)


def test_cross_session_preview_and_decision_are_not_found(env):
    record = env.create_task(lane="external")
    pending, _thread, _outcome = env.install_approval(record)
    request_id = pending["requestId"]
    with pytest.raises(ToolApprovalNotFoundError):
        _preview(env, record, request_id, session_id="other-session")
    with pytest.raises(ToolApprovalNotFoundError):
        _decide(env, record, request_id, "decline", "a" * 64, session_id="other-session")


def test_session_preview_rejects_expired_request(env):
    record = env.create_task(lane="external")
    pending, _thread, _outcome = env.install_approval(record)
    request_id = pending["requestId"]
    with tool_approvals._LOCK:
        tool_approvals._REQUESTS[request_id].expires_at = time.monotonic() - 1
    with pytest.raises(ToolApprovalConflictError):
        _preview(env, record, request_id)
    assert tool_approvals.get_tool_approval_request(record["sessionId"], request_id)["status"] == "pending"


@pytest.mark.parametrize(
    "fields",
    [
        {"leaseExpiresAt": "2000-01-01T00:00:00Z"},
        {"deadlineAt": "2000-01-01T00:00:00Z"},
        {"stopRequestedAt": "2026-01-01T00:00:00Z"},
    ],
)
def test_session_preview_and_decision_reject_expired_or_stopping_task(env, fields):
    record = env.create_task(lane="external")
    pending, _thread, _outcome = env.install_approval(record)
    request_id = pending["requestId"]
    preview = _preview(env, record, request_id)
    env.transition_task(record["taskId"], status="running", fields=fields)
    with pytest.raises(ToolApprovalConflictError):
        _preview(env, record, request_id)
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, request_id, "accept", preview["revision"])
    assert tool_approvals.get_tool_approval_request(record["sessionId"], request_id)["status"] == "pending"


def test_session_preview_rejects_already_resolved_request(env):
    record = env.create_task(lane="external")
    pending, thread, _outcome = env.install_approval(record)
    request_id = pending["requestId"]
    declined = tool_approvals.resolve_tool_approval_request(
        record["sessionId"], request_id, decision="decline"
    )
    assert declined["status"] == "declined"
    thread.join(timeout=3)
    with pytest.raises(ToolApprovalConflictError):
        _preview(env, record, request_id)
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, request_id, "decline", "a" * 64)


def test_generic_decision_still_rejects_external_accept_but_allows_decline(env):
    record = env.create_task(lane="external")
    pending, thread, _outcome = env.install_approval(record)
    request_id = pending["requestId"]
    with pytest.raises(ToolApprovalConflictError, match="bound preview"):
        tool_approvals.resolve_tool_approval_request(
            record["sessionId"], request_id, decision="accept"
        )
    assert tool_approvals.get_tool_approval_request(record["sessionId"], request_id)["status"] == "pending"
    resolved = tool_approvals.resolve_tool_approval_request(
        record["sessionId"], request_id, decision="decline"
    )
    assert resolved["status"] == "declined"
    thread.join(timeout=3)


@pytest.mark.parametrize(
    "decision",
    [
        "acceptForSession",
        "acceptForSessionTool",
        "acceptWithActionWindow",
        "acceptAlways",
        "approve",
        "",
    ],
)
def test_session_decision_allows_only_three_decisions(env, decision):
    record = env.create_task(lane="external")
    pending, _thread, _outcome = env.install_approval(record)
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, pending["requestId"], decision, "a" * 64)
    assert tool_approvals.get_tool_approval_request(record["sessionId"], pending["requestId"])["status"] == "pending"


@pytest.mark.parametrize(
    "revision",
    ["a" * 63, "A" * 64, "g" * 64, "a" * 64 + " ", ""],
)
def test_session_decision_requires_64_hex_revision(env, revision):
    record = env.create_task(lane="external")
    pending, _thread, _outcome = env.install_approval(record)
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, pending["requestId"], "accept", revision)


def test_session_decision_rejects_config_change_and_team_exclusion(env):
    record = env.create_task(lane="external")
    pending, _thread, _outcome = env.install_approval(record)
    request_id = pending["requestId"]
    preview = _preview(env, record, request_id)

    env.runtime.agents[0]["configRevision"] = CONFIG_REVISION + 1
    with pytest.raises(ToolApprovalConflictError):
        _preview(env, record, request_id)
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, request_id, "accept", preview["revision"])
    env.runtime.agents[0].update(configRevision=CONFIG_REVISION, configHash=CONFIG_HASH)

    env.monkeypatch.setattr(agent_config_authority, "agent_config_hash", lambda _agent: "different-hash")
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, request_id, "accept", preview["revision"])
    env.monkeypatch.setattr(agent_config_authority, "agent_config_hash", lambda agent: agent.get("configHash"))

    env.runtime.active_teams[AGENT_ID] = {"teamId": "team-test"}
    with pytest.raises(ToolApprovalConflictError):
        _preview(env, record, request_id)
    env.runtime.active_teams.clear()

    teams_path = team_service._teams_index_path(seed=False)
    teams_path.parent.mkdir(parents=True, exist_ok=True)
    teams_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "teams": [
                    {
                        "teamId": "team-test",
                        "status": "active",
                        "members": [{"agentId": AGENT_ID}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ToolApprovalConflictError):
        _decide(env, record, request_id, "accept", preview["revision"])
    assert tool_approvals.get_tool_approval_request(record["sessionId"], request_id)["status"] == "pending"
    assert env.read_task(record["taskId"])["approvalDecisions"] == {}
