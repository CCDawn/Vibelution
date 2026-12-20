"""Launcher main-process actions stay outside remote project scope planning."""
from __future__ import annotations

import pytest

from core.assistant_runtime.management_scopes import LAUNCHER_MAIN_ACTIONS, plan_project_scopes


def test_real_mixed_list_keeps_launcher_actions_empty_and_team_scopes_real():
    actions = [
        "project_status",
        "project_lifecycle",
        "project_lifecycle_receipt",
        "team_member_remove",
        "team_update",
        "team_get",
        "room_list",
        "team_knowledge_list",
    ]

    assert plan_project_scopes(actions) == {
        "project_status": [],
        "project_lifecycle": [],
        "project_lifecycle_receipt": [],
        "team_member_remove": ["teams:write"],
        "team_update": ["teams:write"],
        "team_get": ["teams:directory:read"],
        "room_list": ["rooms:read"],
        "team_knowledge_list": ["knowledge:catalog:read", "teams:directory:read"],
    }
    assert LAUNCHER_MAIN_ACTIONS == {"project_status", "project_lifecycle", "project_lifecycle_receipt"}


def test_unknown_action_is_still_rejected_in_mixed_plan():
    with pytest.raises(ValueError, match="无法核对动作 unknown_action"):
        plan_project_scopes(["project_lifecycle", "team_update", "unknown_action"])
