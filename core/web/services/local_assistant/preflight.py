"""Read the tool availability for a prospective Launcher task."""
from typing import Literal

from core.authorization.tool_authorization_service import resolve_enforced_authorization
from core.web.services import agent_directory_service as directory, tool_registry_service
from core.web.services.external_management.state_snapshot import ExistingStateSnapshot

from .policy import LOCAL_RUNTIME_SOURCE_PREFIX, local_runtime_tool_grants
from .service import LocalAssistantTaskService

PermissionProfile = Literal["read_only", "workspace_write"]
MAX_REQUIRED_TOOLS = 32


def execution_profile(service: LocalAssistantTaskService, *, agent_id: str,
                      permission_profile: PermissionProfile, required_tools: list[str]) -> dict:
    service._require_gateway_enabled()
    required = sorted(set(required_tools))
    if len(required) > MAX_REQUIRED_TOOLS:
        raise ValueError(f"At most {MAX_REQUIRED_TOOLS} distinct tools may be required")
    grants = local_runtime_tool_grants(permission_profile)
    with directory.scoped_project_root(service.project_root):
        try:
            agent = service.dependencies.get_agent(agent_id.strip(), include_archived=False)
            service._require_eligible(agent)
            resolved_id = str(agent.get("agentId") or agent.get("id") or "").strip()
            with directory.active_agent_runtime(
                resolved_id,
                runtime_tool_grants=grants,
                runtime_tool_source=f"{LOCAL_RUNTIME_SOURCE_PREFIX}{permission_profile}",
            ) as runtime:
                service._require_eligible(runtime.get("agent"))
                # The canonical evaluator needs a decision identity, but the
                # snapshot has no session, turn-scoped grants, or installed decision.
                snapshot = ExistingStateSnapshot(service.project_root, directory, pin_workspace=True)
                decision = resolve_enforced_authorization(
                    runtime={**runtime, "turnId": "launcher-execution-profile"},
                    registry_payload=tool_registry_service.get_existing_tool_registry(snapshot),
                ).decision
                available = sorted(set(grants).intersection(
                    runtime["toolPolicy"]["allowedTools"], decision.executable_tools,
                ))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Native tool availability could not be determined") from exc
    service._require_gateway_enabled()

    missing = sorted(set(required).difference(available))
    return {
        "agentId": resolved_id,
        "permissionProfile": permission_profile,
        "availableTools": available,
        "requiredTools": required,
        "missingTools": missing,
        "ready": not missing,
        "grantsPermission": False,
        "snapshotOnly": True,
        "approvalPolicy": "native_per_call",
    }
