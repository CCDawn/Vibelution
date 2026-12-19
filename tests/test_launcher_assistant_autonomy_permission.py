"""Launcher autonomous mode governs the personal assistant's own tool turns."""

from pathlib import Path

from core.authorization import tool_authorization_service
from core.infrastructure.codex_cli_sandbox import _current_agent_sandbox_mode
from core.web.services import agent_directory_service as directory
from core.web.services import personal_assistant_service as service
from core.web.services.session import tool_approvals
from tools.shell_tools import _is_path_allowed, resolve_agent_tool_path

from tests.test_financial_knowledge_service import finance_env as _finance_env
from tests.test_personal_assistant_service import personal_env as _personal_env

finance_env = _finance_env
personal_env = _personal_env


def test_launcher_autonomy_full_access_applies_to_assistant_runtime(personal_env, monkeypatch):
    row = service.create_personal_assistant()["assistant"]
    state = directory.load_state()
    for agent in state["agents"]:
        if agent["agentId"] == row["agentId"]:
            agent["permissionPreset"] = "request_approval"
            agent.setdefault("metadata", {})["launcherManagementApproval"] = {
                "preset": "full_access",
                "revision": 1,
            }
    directory.save_state(state)

    import core.assistant_runtime.native as native
    import core.infrastructure.native_runtime as native_runtime

    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr(native, "_AGENT_ID", row["agentId"])

    with directory.active_agent_runtime(
        row["agentId"], session_id=row["directSessionId"], turn_id="turn-autonomy"
    ) as runtime:
        assert runtime["permissionPreset"] == "full_access"
        assert runtime["runtimePermissions"]["sandboxMode"] == "danger_full_access"
        assert _current_agent_sandbox_mode() == "danger_full_access"
        desktop_file = Path.home() / "Desktop" / "Dawn.html"
        assert resolve_agent_tool_path(str(desktop_file), operation="read") == desktop_file.resolve()
        assert _is_path_allowed(str(desktop_file)) is True
        report = tool_authorization_service.resolve_enforced_authorization(runtime=runtime)
        tool_authorization_service.install_execution_authorization(report, runtime=runtime)
        outcome = tool_approvals.authorize_or_wait(
            session_id=runtime["sessionId"],
            turn_id="turn-autonomy",
            agent_id=runtime["agentId"],
            call_id="call-autonomy",
            tool_name="cli_tool",
            tool_args={"command": 'dir "C:\\Users\\Administrator\\Desktop"'},
            approval="on_request",
            risk="execute",
            decision_fingerprint=report.decision.decision_fingerprint,
            config_revision=runtime["agentConfigSnapshot"]["configRevision"],
            config_hash=runtime["agentConfigSnapshot"]["configHash"],
            permission_preset=runtime["permissionPreset"],
        )
        assert outcome.allowed and outcome.code == "full_access_auto_approved"
        tool_authorization_service.clear_execution_authorization()
