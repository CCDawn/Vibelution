"""PA CLI control preserves project, Session, terminal and native request identity."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from core.assistant_runtime import actions
from core.assistant_runtime.actions import execute_action
from core.assistant_runtime.management_scopes import plan_project_scopes
from core.assistant_runtime.platform_approval import platform_management_approval_summary
from core.web.services import cli_agent_protocols, cli_agent_task_kernel as tasks
from core.web.services import cli_agent_terminal_service as terminals, cli_agent_workbench
from core.web.services.external_management.service import ManagementError, ManagementService, TargetIdentity


BINDING = {"projectId": "project-a", "instanceId": "instance-a"}
TARGET = {"source_session_id": "session-a", "terminal_session_id": "cli-term-a"}
PROMPT = "Inspect the controlled project files."
SCREEN = """› Ask Codex to do anything

  GPT-6.1-Sol high · Context 100% left · 0 in · 0 out
  ← for agents · ? for shortcuts"""


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.setattr(terminals, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(tasks, "PROJECT_ROOT", tmp_path)
    state = {"terminalSessionId": TARGET["terminal_session_id"], "sourceSessionId": TARGET["source_session_id"],
             "adapterId": "codex_code", "mode": "readonly", "alive": True, "canInput": True,
             "status": "running", "promptReady": True, "screenText": "token=sk-testsecret1234567890123456789\n" + SCREEN}
    rows, calls = {}, []
    outcome = {"status": "sent"}

    def snapshot(terminal_id, *, expected_source_session_id, include_transcript_tail):
        calls.append(("read", terminal_id, expected_source_session_id))
        return deepcopy(state)

    def read_session(source):
        calls.append(("session", source))
        if source.startswith("hidden"):
            raise ManagementError("SESSION_NOT_AVAILABLE", 404)

    def launch(**values):
        calls.append(("launch", values))
        return {**state, "lifecycleEvent": {"messageId": "linked-a"}}

    def submit(*, terminal_session, task, client_request_id, source, **_):
        calls.append(("submit", client_request_id))
        rows[client_request_id] = {"status": outcome["status"], "code": outcome.get("code", "CLI_AGENT_TASK_SENT"),
                                   "taskId": "native-cli-task-a", "sourceSessionId": terminal_session["sourceSessionId"],
                                   "terminalSessionId": terminal_session["terminalSessionId"], "adapterId": terminal_session["adapterId"],
                                   "source": source, "task": task, "clientRequestId": client_request_id,
                                   "sentAt": "timestamp" if outcome["status"] == "sent" else ""}
        if outcome.get("lost_ack"):
            raise OSError("lost response")
        return rows[client_request_id]

    def stop(terminal_id, *, expected_source_session_id):
        calls.append(("stop", terminal_id, expected_source_session_id))
        state.update(alive=False, status="closed", canInput=False)
        return deepcopy(state)

    monkeypatch.setattr(terminals, "get_cli_agent_terminal_session", snapshot)
    monkeypatch.setattr(terminals, "stop_cli_agent_terminal_session", stop)
    monkeypatch.setattr(cli_agent_workbench, "launch", launch)
    monkeypatch.setattr(tasks, "submit_cli_agent_task", submit)
    monkeypatch.setattr(tasks, "read_cli_agent_task_for_request", lambda key: rows.get(key, {}))
    monkeypatch.setattr(tasks, "active_cli_agent_task_for_terminal", lambda terminal_id: {})
    native = SimpleNamespace(project_root=tmp_path, read_session=read_session)
    service = ManagementService(tmp_path / "management", identity=lambda: TargetIdentity(BINDING, "authority"), native=native)

    def grant(scopes, suffix="a"):
        subject = "ops-" + suffix * 32
        capability = suffix * 32
        service.store.write(service.store.path("subjects", subject), {
            "subject_id": subject, "subject_capability": capability, "scopes": scopes,
            "binding": BINDING, "authority": "authority"})
        return subject, capability

    return service, grant, state, rows, calls, outcome


def _invoke(service, credentials, action, options, *, request="request-a", binding=BINDING):
    return service.invoke(*credentials, action, {"request_id": request, "expected_binding": binding, "parameters": options})


def test_cli_actions_are_discoverable_governed_and_have_exact_scopes(monkeypatch):
    monkeypatch.setattr(actions, "_binding", (SimpleNamespace(project_ids=lambda: ("project-a",)), None, None))
    page = execute_action("index", {"query": "cli_terminal", "limit": 12})
    assert set(q["action"] for q in page["actions"]) >= {
        "cli_terminal_read", "cli_terminal_start", "cli_terminal_task", "cli_terminal_stop",
    }
    for action in ("cli_terminal_start", "cli_terminal_task", "cli_terminal_stop"):
        described = execute_action("describe", {"action": action})
        assert described["governed"] is True
        assert set(described["parameters"]["required"]) >= {"project_id", "request_id", "source_session_id"}
        assert plan_project_scopes([action]) == {action: ["operations:control"]}
    read = execute_action("describe", {"action": "cli_terminal_read"})
    assert read["parameters"]["properties"]["limit"]["maximum"] == 1400
    assert plan_project_scopes(["cli_terminal_read"]) == {"cli_terminal_read": ["sessions:read", "sessions:content:read"]}
    summary = platform_management_approval_summary("cli_terminal_task", {
        **TARGET, "project_id": "project-a", "request_id": "request-a", "task": PROMPT})
    assert summary["assistantTargets"]["terminal_session_id"] == TARGET["terminal_session_id"]
    assert summary["assistantContentOmitted"] and not summary["assistantDetailsOmitted"]
    assert PROMPT not in repr(summary)
    assert execute_action("cli_terminal_stop", {**TARGET, "project_id": "project-a",
                                                "request_id": "request-a"})["status"] == "approval_required"
    with pytest.raises(ValueError, match="Project is not authorized"):
        execute_action("cli_terminal_stop", {**TARGET, "project_id": "foreign", "request_id": "request-a"},
                       governed=True)


def test_control_and_content_scopes_and_project_binding_precede_native_access(harness):
    service, grant, _, _, calls, _ = harness
    for scopes in (["sessions:read"], ["sessions:content:read"]):
        with pytest.raises(ManagementError, match="SCOPE_DENIED"):
            service.read_cli_terminal(*grant(scopes), TARGET)
    with pytest.raises(ManagementError, match="SCOPE_DENIED"):
        _invoke(service, grant(["sessions:read"]), "cli_terminal_stop", TARGET)
    with pytest.raises(ManagementError, match="TARGET_BINDING_CHANGED"):
        _invoke(service, grant(["operations:control"]), "cli_terminal_stop", TARGET,
                binding={**BINDING, "projectId": "foreign"})
    assert not calls


def test_start_read_and_stop_keep_exact_native_target_and_bounded_untrusted_content(harness):
    service, grant, state, _, calls, _ = harness
    credentials = grant(["operations:control", "sessions:read", "sessions:content:read"])
    start = _invoke(service, credentials, "cli_terminal_start", {"source_session_id": TARGET["source_session_id"]})
    assert start["status"] == "completed" and start["cliTerminal"]["lifecycleEventId"] == "linked-a"
    first = service.read_cli_terminal(*credentials, {**TARGET, "limit": 12})
    second = service.read_cli_terminal(*credentials, {**TARGET, "limit": 12, "cursor": first["nextCursor"]})
    assert first["output"] != second["output"] and second["outputReset"] is False
    assert first["fingerprint"] == second["fingerprint"]
    assert first["waiting"] == "ready" and first["untrustedContent"] is True and first["projectId"] == "project-a"
    state["screenText"] = "Different painted screen"
    assert service.read_cli_terminal(*credentials, {**TARGET, "cursor": first["nextCursor"]})["outputReset"] is True
    for foreign in ({**TARGET, "source_session_id": "session-other"}, {**TARGET, "terminal_session_id": "cli-term-other"}):
        with pytest.raises(ManagementError, match="CLI_TERMINAL_NOT_FOUND"):
            service.read_cli_terminal(*credentials, foreign)
        with pytest.raises(ManagementError, match="CLI_TERMINAL_NOT_FOUND"):
            _invoke(service, credentials, "cli_terminal_stop", foreign, request=next(str(value) for value in foreign.values() if "other" in value))
    stop = _invoke(service, credentials, "cli_terminal_stop", TARGET)
    assert stop["cliTerminal"]["alive"] is False
    assert [call for call in calls if call[0] == "stop"] == [("stop", "cli-term-a", "session-a")]


@pytest.mark.parametrize("prompt", ["!git status", "/quit", "safe\x1b[201~ text"])
def test_task_boundary_rejects_shell_shortcuts_and_terminal_controls(harness, prompt):
    service, grant, _, _, calls, _ = harness
    with pytest.raises(ManagementError, match="INVALID_INPUT"):
        _invoke(service, grant(["operations:control"]), "cli_terminal_task", {**TARGET, "task": prompt})
    assert not calls


@pytest.mark.parametrize("status,code", [("queued", "CLI_AGENT_TASK_QUEUED"), ("failed", "CLI_AGENT_TASK_SEND_FAILED")])
def test_inconclusive_kernel_state_stays_unknown_without_resend(harness, status, code):
    service, grant, _, _, calls, outcome = harness
    outcome.update(status=status, code=code)
    credentials = grant(["operations:control"])
    values = {**TARGET, "task": PROMPT}
    first = _invoke(service, credentials, "cli_terminal_task", values)
    assert first["status"] == "unknown" and not first["verified"]
    assert service.receipt(*credentials, "cli_terminal_task", "request-a")["status"] == "unknown"
    assert _invoke(service, credentials, "cli_terminal_task", values)["status"] == "unknown"
    assert sum(call[0] == "submit" for call in calls) == 1


def test_lost_task_ack_recovers_from_original_native_write_and_retains_only_digest(harness):
    service, grant, _, _, calls, outcome = harness
    outcome.update(lost_ack=True)
    credentials = grant(["operations:control", "sessions:read", "sessions:content:read"])
    values = {**TARGET, "task": PROMPT}
    assert _invoke(service, credentials, "cli_terminal_task", values)["status"] == "unknown"
    recovered = service.receipt(*credentials, "cli_terminal_task", "request-a")
    assert recovered["status"] == "completed" and recovered["cliTerminal"]["taskId"] == "native-cli-task-a"
    assert _invoke(service, credentials, "cli_terminal_task", values)["reused"]
    with pytest.raises(ManagementError, match="IDEMPOTENCY_CONFLICT"):
        _invoke(service, credentials, "cli_terminal_task", {**values, "task": "Another task"})
    own = service.read_cli_terminal(*credentials, {**TARGET, "task_request_id": "request-a"})["task"]
    assert own == {"taskId": "native-cli-task-a", "sourceRequestId": "request-a", "status": "sent"}
    other = grant(["sessions:read", "sessions:content:read"], suffix="b")
    assert service.read_cli_terminal(*other, {**TARGET, "task_request_id": "request-a"})["task"] is None
    key = service._request_key(credentials[0], "cli_terminal_task", "request-a")
    path = service.store.path("requests", key)
    assert PROMPT not in path.read_text()
    assert sum(call[0] == "submit" for call in calls) == 1


def test_terminal_read_defaults_to_latest_tail_and_restarts_at_tail_after_redraw(harness):
    service, grant, state, _, _, _ = harness
    credentials = grant(["sessions:read", "sessions:content:read"])
    state["screenText"] = "x" * 13000 + "\nLatest Codex result"
    first = service.read_cli_terminal(*credentials, {**TARGET, "limit": 1400})
    assert len(first["output"]) == 1400 and first["output"].endswith("Latest Codex result")
    state["screenText"] = "x" * 13000 + "\nNew Codex result"
    redrawn = service.read_cli_terminal(*credentials, {**TARGET, "cursor": first["nextCursor"]})
    assert redrawn["outputReset"] is True and redrawn["output"].endswith("New Codex result")

    state["screenText"] = "first"
    initial = service.read_cli_terminal(*credentials, TARGET)
    state["screenText"] += " plus new output"
    appended = service.read_cli_terminal(*credentials, {**TARGET, "cursor": initial["nextCursor"]})
    assert appended["outputReset"] is False and appended["output"] == " plus new output"


def test_codex_prompt_readiness_requires_focused_empty_composer_and_known_footer():
    assert cli_agent_protocols.codex_idle_composer(SCREEN, 0, 2)
    assert not cli_agent_protocols.codex_idle_composer(SCREEN, 1, 2)
    assert not cli_agent_protocols.codex_idle_composer(SCREEN, 0, 3)
    assert not cli_agent_protocols.codex_idle_composer(SCREEN.replace("Ask Codex to do anything", "User draft"), 0, 2)
    assert not cli_agent_protocols.codex_idle_composer(SCREEN + "\n  Approve this action?", 0, 2)


def test_bound_terminal_blocks_cross_source_reuse_and_fresh_start_drops_old_cli_id(monkeypatch, tmp_path):
    from core.web.services import cli_agent_service
    from tests.test_cli_agent_service import _configure_roots, _FakeTerminalProcess

    monkeypatch.setattr(terminals, "_RUNTIMES", {})
    project = _configure_roots(monkeypatch, tmp_path)
    monkeypatch.setattr(cli_agent_service.shutil, "which", lambda candidate: "/bin/codex" if candidate == "codex" else "")
    spawned = []
    monkeypatch.setattr(terminals, "_spawn_terminal_process",
                        lambda args, **kwargs: (spawned.append(args) or _FakeTerminalProcess(), "conpty"))
    monkeypatch.setattr(terminals._TerminalRuntime, "start", lambda self: None)
    terminal = terminals.ensure_cli_agent_terminal_session(
        agent_type="codex_code", source_session_id="session-a", source_run_id="run-a", cwd=str(project),
        bind_source_session=True, intent="start",
    )
    term_id = terminal["terminalSessionId"]
    assert spawned[0][spawned[0].index("--sandbox") + 1] == "read-only"
    for source in ("session-b", ""):
        with pytest.raises(terminals.CliAgentTerminalError) as error:
            terminals.ensure_cli_agent_terminal_session(
                agent_type="codex_code", source_session_id=source, source_run_id="foreign-run", cwd=str(project),
            )
        assert error.value.code == "TERMINAL_SOURCE_CONFLICT"
    assert terminals.get_cli_agent_terminal_session(term_id)["linkedSourceRunIds"] == ["run-a"]
    with pytest.raises(terminals.CliAgentTerminalError):
        terminals.stop_cli_agent_terminal_session(term_id, expected_source_session_id="session-b")

    runtime = terminals._RUNTIMES.pop(term_id)
    terminals._write_state({**runtime.state, "cliSessionId": "old-codex-session", "cliSessionIdSource": "test",
                            "status": "stale", "alive": False})
    discovered = []
    monkeypatch.setattr(terminals, "_discover_existing_cli_session_id", lambda **kw: discovered.append(kw) or "other")
    fresh = terminals.ensure_cli_agent_terminal_session(
        agent_type="codex_code", source_session_id="session-a", cwd=str(project), intent="start",
        bind_source_session=True,
    )
    assert fresh["terminalSessionId"] == term_id
    assert fresh["cliSessionId"] == "" and fresh["cliSessionIdSource"] == "" and not fresh["resumed"]
    assert not discovered and "resume" not in spawned[-1]

    fresh_runtime = terminals._RUNTIMES[term_id]
    written = []
    fresh_runtime.send_input = written.append
    fresh_runtime.screen.feed("\x1b[H" + SCREEN.replace("\n", "\r\n") + "\x1b[1;3H")
    terminals.write_bound_codex_task_input(fresh, "safe input")
    for reference in ({**fresh, "processStartedAtMs": fresh["processStartedAtMs"] - 1},
                      {**fresh, "sourceSessionId": "session-b"}):
        with pytest.raises(terminals.CliAgentTerminalError):
            terminals.write_bound_codex_task_input(reference, "unsafe input")
    fresh_runtime.screen.feed("\x1b[2J\x1b[HApprove this action?")
    with pytest.raises(terminals.CliAgentTerminalError, match="empty composer"):
        terminals.write_bound_codex_task_input(fresh, "unsafe input")
    assert written == ["safe input"]

    peer = "cli-term-legacy-peer"
    terminals._write_state({**fresh_runtime.state, "terminalSessionId": peer, "sourceSessionId": "session-b",
                            "sourceSessionBound": False, "status": "stale", "alive": False})
    stopped = terminals.stop_cli_agent_terminal_session(term_id, expected_source_session_id="session-a")
    assert stopped["status"] == "closed"
    assert terminals._read_state(peer)["status"] == "stale"


def test_source_bound_codex_rejects_unsafe_custom_sandbox():
    for options in (["--sandbox", "danger-full-access"], ["--yolo"], ["--sandbox", "read-only", "-s", "workspace-write"]):
        with pytest.raises(terminals.CliAgentTerminalError, match="sandbox"):
            terminals._source_bound_codex_args(["codex", *options], ["codex"], "read-only")
    assert terminals._source_bound_codex_args(["codex", "resume", "old"], ["codex"], "read-only") == [
        "codex", "--sandbox", "read-only", "resume", "old",
    ]
