"""Bind an ordinary desktop call to one native approval and live direct session."""
from __future__ import annotations

from dataclasses import dataclass

from core.authorization.tool_authorization_service import (
    ToolExecutionAuthorizationResult, current_execution_authorization,
)
from . import agent_directory_service as directory, personal_assistant_service as assistant
from .personal_assistant_computer_driver import ComputerBlocked

TOOL = "desktop_control_tool"


def _deny():
    raise ComputerBlocked("需要当前 Agent 的直接会话、有效电脑操作授权和本次批准。",
                          "An active direct session, desktop permission and approval for this call are required.")


def _owner(runtime):
    return tuple(runtime.get(k) for k in ("agentId", "sessionId", "turnId"))


@dataclass(frozen=True)
class DesktopAccess:
    owner: tuple[str, str, str]
    approval: ToolExecutionAuthorizationResult
    vision: bool

    @classmethod
    def bind(cls, approval, vision):
        runtime = directory.current_agent_runtime(bound_only=True)
        access = cls(_owner(runtime), approval, vision)
        access.validate(access.owner)
        return access

    def validate(self, owner):
        runtime = directory.current_agent_runtime(bound_only=True)
        context = current_execution_authorization()
        approval = self.approval
        if (owner != self.owner or owner != _owner(runtime)
                or not all(isinstance(v, str) and v.strip() for v in owner)
                or runtime.get("roomId") or runtime.get("supervisedRole")
                or not isinstance(approval, ToolExecutionAuthorizationResult)
                or not approval.enforced or not approval.allowed or approval.code != "approved"
                or not context or TOOL not in context.executable_tools or not context.config_hash
                or approval.decision_fingerprint != context.decision_fingerprint
                or (context.agent_id, context.turn_id) != (owner[0], owner[2])
                or (approval.agent_id, approval.turn_id) != (owner[0], owner[2])):
            _deny()
        agent = directory.get_agent(owner[0], include_activity=False)
        if (not agent or agent.get("agentId") != owner[0] or agent.get("status") != "active"
                or agent.get("directSessionId") != owner[1] or agent.get("roleKey") == assistant.ROLE
                or (agent.get("configRevision"), agent.get("configHash")) != (context.config_revision, context.config_hash)
                or not assistant._owns_session(agent, assistant._session_row(agent))):
            _deny()
        for policy in (agent.get("toolPolicy"), runtime.get("toolPolicy")):
            if (not isinstance(policy, dict) or TOOL not in (policy.get("allowedTools") or [])
                    or TOOL in (policy.get("blockedTools") or [])
                    or policy.get("mutationAccess") not in {"controlled", "inherit", "restricted"}
                    or (self.vision and policy.get("networkAccess") in {"none", None})):
                _deny()
        return agent


def approval_preview(args):
    """Bounded decision facts. Never copy typed text, screenshots or observation tickets."""
    from .personal_assistant_computer_service import observed_app
    from .desktop_control_actions import OBSERVATION_ACTIONS

    action = args.get("action", "")
    result = {"action": action}
    if action in OBSERVATION_ACTIONS:
        runtime = directory.current_agent_runtime(bound_only=True)
        result["window"] = observed_app(_owner(runtime), args.get("observation_id", ""))
    elif action in {"observe", "browser", "hotkey"}:
        result["window"] = str(args.get("window", ""))[:200]
    if action in {"observe", "browser"}:
        result["screenshot"] = args.get("screenshot") is True
    if action == "launch":
        result["target"] = str(args.get("target", ""))[:500]

    def step(item):
        name = item.get("action")
        row = {"action": name}
        if name in {"set_value", "type_text", "click"}:
            row["element"] = item.get("label" if action == "browser" else "element_id", "")
        if name in {"set_value", "type_text"}:
            row["chars"] = len(item.get("text", ""))
        if name in {"scroll", "hotkey"}:
            row["keys"] = item.get("text", "")[:80]
        for key in ("x", "y", "to_x", "to_y"):
            if type(item.get(key)) is int:
                row[key] = item[key]
        return row

    result["steps"] = [step(item) for item in (args.get("steps") or [])[:6]] if action in {"sequence", "browser"} else [step(args)]
    return result
