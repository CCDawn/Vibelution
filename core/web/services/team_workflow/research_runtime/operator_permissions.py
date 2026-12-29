"""Operator roles/permissions for high-impact workflow commands (review P1)."""

from __future__ import annotations

# Roles that may control catalog runs, cancel/fork/rebind, extend budgets,
# resolve human gates, approve research phase boundaries (stage-one finalize),
# or change Agent-wide perception policy.
OPERATOR_PRIVILEGED_ROLES: frozenset[str] = frozenset(
    {
        "operator",
        "admin",
        "research_lead",
        "team_owner",
        "challenge_operator",
    }
)

HIGH_IMPACT_COMMANDS: frozenset[str] = frozenset(
    {
        "cancel_node",
        "cancel_run",
        "pause_run",
        "resume_run",
        "authorize_catalog_run",
        "start_catalog_run",
        "start_research_experiment",
        "poll_catalog_run",
        "cancel_catalog_run",
        "resolve_human_task",
        "finalize_stage_one",
        "extend_budget",
        "rebind_node",
        "fork_revision",
        "read_agent_perception_configuration",
        "configure_agent_perception",
        "read_agent_perception_runtime",
        "cancel_agent_perception_run",
    }
)


def operator_has_privileged_role(roles: tuple[str, ...] | list[str] | None) -> bool:
    normalized = {
        str(item or "").strip().lower()
        for item in (roles or ())
        if str(item or "").strip()
    }
    return bool(normalized & {role.lower() for role in OPERATOR_PRIVILEGED_ROLES})


def require_operator_permission(
    *,
    operator_id: str,
    roles: tuple[str, ...] | list[str] | None,
    command: str,
) -> None:
    """Raise PermissionError when high-impact command lacks privileged roles."""
    if not str(operator_id or "").strip():
        raise PermissionError("command_forbidden")
    command_key = str(command or "").strip().lower()
    if command_key not in HIGH_IMPACT_COMMANDS:
        return
    if not operator_has_privileged_role(roles):
        raise PermissionError("command_forbidden")
