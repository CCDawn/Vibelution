import threading

import pytest

from core.agent_plugins.virtual_human_life.service import VirtualHumanLifeService
from core.web.services import (
    agent_bulk_delete_service,
    agent_directory_service,
    agent_mode_binding_service,
    chat_room_service,
    session_service,
    team_service,
)
from core.web.services.virtual_human_life_service import (
    set_virtual_human_life_service_for_tests,
)


def _use_tmp_project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_bulk_delete_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_mode_binding_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(chat_room_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)


def test_bulk_purge_blocks_agent_delete_when_session_purge_staging_fails(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent_session = session_service.create_chat_session(title="Tombstone Failure Agent")
    agent_record = agent_directory_service.get_agent(agent_session["agentId"])
    agent_directory_service.archive_agent_instance(agent_session["agentId"], repair_mode_bindings=False)

    def fail_session_purge_stage(*args, **kwargs):
        raise OSError("session workspace unavailable")

    monkeypatch.setattr(session_service, "stage_agent_session_purge", fail_session_purge_stage)

    result = agent_bulk_delete_service.bulk_purge_agents([agent_session["agentId"]])

    assert result["status"] == "failed"
    assert result["summary"]["failedCount"] == 1
    assert result["failed"][0]["reason"] == "session_purge_stage_failed"
    assert agent_directory_service.get_agent(agent_session["agentId"], include_archived=True)["status"] == "archived"
    assert (tmp_path / agent_record["workspacePath"]).exists()
    detail = session_service.get_session_detail(agent_session["id"])
    assert detail["agentId"] == agent_session["agentId"]
    assert detail["agentStatusCode"] == "archived_agent"


def test_purge_restores_virtual_human_plugin_when_registry_commit_fails(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent_session = session_service.create_chat_session(title="Plugin Purge Compensation")
    agent_id = agent_session["agentId"]
    life_service = VirtualHumanLifeService(
        tmp_path,
        agent_loader=lambda target_id, include_archived=False: agent_directory_service.get_agent(
            target_id,
            include_archived=include_archived,
        ),
        agent_lister=lambda: agent_directory_service.list_agents(
            include_archived=False,
            detail="summary",
        ),
        plugin_root_resolver=lambda target_id: (
            tmp_path / "workspace" / "agents" / target_id / "plugins" / "virtual-human-life"
        ),
    )
    set_virtual_human_life_service_for_tests(life_service)
    try:
        enabled = life_service.set_binding(agent_id, enabled=True, expected_version=0)
        plugin_root = life_service.plugin_root(agent_id)
        assert plugin_root.exists()

        agent_directory_service.archive_agent_instance(
            agent_id,
            repair_mode_bindings=False,
        )
        assert agent_directory_service.get_agent(agent_id, include_archived=True)["status"] == "archived"
        assert life_service.binding_for(agent_id)["enabled"] is False

        def fail_registry_commit(_state):
            raise OSError("agent registry unavailable")

        monkeypatch.setattr(agent_directory_service, "save_state", fail_registry_commit)
        with pytest.raises(OSError, match="agent registry unavailable"):
            agent_directory_service.purge_archived_agent_instance(agent_id)

        restored = life_service.binding_for(agent_id)
        assert restored is not None
        assert restored["enabled"] is False
        assert restored["bindingRevision"] == enabled["bindingRevision"] + 1
        assert plugin_root.exists()
        assert (plugin_root / "state.json").exists()
        assert agent_directory_service.get_agent(agent_id, include_archived=True)["status"] == "archived"
        staging_parent = tmp_path / ".tmp" / "virtual-human-life-purge"
        assert not list(staging_parent.iterdir())
    finally:
        set_virtual_human_life_service_for_tests(None)


def test_bulk_purge_rolls_back_staged_sessions_when_agent_delete_fails(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent_session = session_service.create_chat_session(title="Workspace Locked Agent")
    peer_session = session_service.create_chat_session(title="Peer Agent")
    agent_record = agent_directory_service.get_agent(agent_session["agentId"])
    workspace_path = tmp_path / agent_record["workspacePath"]
    workspace_path.mkdir(parents=True, exist_ok=True)
    agent_mode_binding_service.update_mode_binding(
        "chat",
        default_agent_id=agent_session["agentId"],
        available_agent_ids=[agent_session["agentId"], peer_session["agentId"]],
    )
    room = chat_room_service.create_chat_room(
        title="Rollback Room",
        participant_agent_ids=[agent_session["agentId"], peer_session["agentId"]],
    )
    team = team_service.create_team(
        name="Rollback Team",
        members=[{"agentId": agent_session["agentId"], "role": "lead"}],
    )
    agent_directory_service.archive_agent_instance(agent_session["agentId"], repair_mode_bindings=False)

    def fail_rmtree(path):
        raise PermissionError("locked")

    monkeypatch.setattr(agent_directory_service.shutil, "rmtree", fail_rmtree)

    result = agent_bulk_delete_service.bulk_purge_agents([agent_session["agentId"]])

    assert result["status"] == "failed"
    assert result["summary"]["failedCount"] == 1
    assert "PermissionError" in result["failed"][0]["message"]
    assert result["timingsMs"]["rollback_agent_session_purge"] >= 0
    assert result["cleanupSummary"]["sessions"] == []
    assert agent_directory_service.get_agent(agent_session["agentId"], include_archived=True)["status"] == "archived"
    assert workspace_path.exists()
    detail = session_service.get_session_detail(agent_session["id"])
    assert detail["agentId"] == agent_session["agentId"]
    assert detail["agentStatusCode"] == "archived_agent"
    room_detail = chat_room_service.get_chat_room_detail(room["roomId"])
    assert [participant["agentId"] for participant in room_detail["participants"]] == [
        agent_session["agentId"],
        peer_session["agentId"],
    ]
    team_detail = team_service.get_team(team["teamId"])
    assert [member["agentId"] for member in team_detail["members"]] == [
        agent_session["agentId"]
    ]
    bindings = agent_mode_binding_service.get_mode_bindings_payload()["modes"]
    assert bindings["chat"]["defaultAgentId"] == peer_session["agentId"]
    assert agent_session["agentId"] not in bindings["chat"]["availableAgentIds"]


def test_bulk_archive_skips_system_fixed_role_agent(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    protected = agent_directory_service.create_agent_instance(
        display_name="System Fixed Role",
        # supervisedRole marks a retired legacy Agent. Exercise the active fixed role.
        metadata={"fixedRole": True},
        primary_mode="supervised_evolution",
        role_key="baseline",
    )

    result = agent_bulk_delete_service.bulk_archive_agents([protected["agentId"]])

    assert result["status"] == "completed"
    assert result["summary"]["successCount"] == 0
    assert result["summary"]["skippedCount"] == 1
    assert result["skipped"] == [
        {
            "agentId": protected["agentId"],
            "reason": "protected",
            "message": "Protected core Agent cannot be archived.",
        }
    ]
    assert agent_directory_service.get_agent(protected["agentId"])["status"] == "active"


def test_bulk_archive_restores_teams_when_room_cleanup_fails(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent = session_service.create_chat_session(title="Bulk Archive Cleanup Rollback")
    team = team_service.create_team(
        name="Bulk Archive Cleanup Rollback Team",
        members=[{"agentId": agent["agentId"], "role": "lead"}],
    )

    def fail_room_cleanup(*args, **kwargs):
        raise chat_room_service.ChatRoomBusyError("room cleanup failed")

    monkeypatch.setattr(
        agent_bulk_delete_service,
        "remove_agents_from_chat_rooms",
        fail_room_cleanup,
    )

    result = agent_bulk_delete_service.bulk_archive_agents([agent["agentId"]])

    assert result["status"] == "failed"
    assert result["summary"]["failedCount"] == 1
    assert result["failed"][0]["reason"] == "busy"
    assert agent_directory_service.get_agent(agent["agentId"])["status"] == "active"
    restored_members = team_service.get_team(team["teamId"])["members"]
    assert [member["agentId"] for member in restored_members] == [agent["agentId"]]
    assert [member["role"] for member in restored_members] == ["lead"]
    detail = session_service.get_session_detail(agent["id"])
    assert detail["readOnly"] is False
    assert detail["archiveState"] == {}


def test_bulk_archive_restores_references_for_failed_agent(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent = session_service.create_chat_session(title="Bulk Archive Rollback Agent")
    peer = session_service.create_chat_session(title="Bulk Archive Rollback Peer")
    room = chat_room_service.create_chat_room(
        title="Bulk Archive Rollback Room",
        participant_session_ids=[agent["id"], peer["id"]],
    )
    team = team_service.create_team(
        name="Bulk Archive Rollback Team",
        members=[{"agentId": agent["agentId"], "role": "lead"}],
    )
    agent_mode_binding_service.update_mode_binding(
        "chat",
        available_agent_ids=[agent["agentId"], peer["agentId"]],
    )
    original_available = agent_mode_binding_service.get_mode_bindings_payload()["modes"]["chat"]["availableAgentIds"]

    def fail_archive(*args, **kwargs):
        raise agent_directory_service.AgentDirectoryError("archive write failed")

    monkeypatch.setattr(agent_bulk_delete_service, "archive_agent_instance", fail_archive)

    result = agent_bulk_delete_service.bulk_archive_agents([agent["agentId"]])

    assert result["status"] == "failed"
    assert result["summary"]["failedCount"] == 1
    assert agent_directory_service.get_agent(agent["agentId"])["status"] == "active"
    restored_session = session_service.get_session_detail(agent["id"])
    assert restored_session["readOnly"] is False
    assert restored_session["archiveState"] == {}
    assert team_service.get_team(team["teamId"])["members"][0]["agentId"] == agent["agentId"]
    room_detail = chat_room_service.get_chat_room_detail(room["roomId"])
    assert [participant["agentId"] for participant in room_detail["participants"]] == [
        agent["agentId"],
        peer["agentId"],
    ]
    assert agent_mode_binding_service.get_mode_bindings_payload()["modes"]["chat"]["availableAgentIds"] == original_available
    assert result["timingsMs"]["rollback_teams"] >= 0


def test_bulk_archive_keeps_earlier_success_when_later_agent_fails(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    first = session_service.create_chat_session(title="Bulk Archive First")
    second = session_service.create_chat_session(title="Bulk Archive Second")
    team = team_service.create_team(
        name="Bulk Archive Partial Team",
        members=[
            {"agentId": first["agentId"], "role": "lead"},
            {"agentId": second["agentId"], "role": "reviewer"},
        ],
    )
    original_archive = agent_bulk_delete_service.archive_agent_instance

    def fail_second(agent_id, *args, **kwargs):
        if agent_id == second["agentId"]:
            raise agent_directory_service.AgentDirectoryError("second archive write failed")
        return original_archive(agent_id, *args, **kwargs)

    monkeypatch.setattr(agent_bulk_delete_service, "archive_agent_instance", fail_second)

    result = agent_bulk_delete_service.bulk_archive_agents([first["agentId"], second["agentId"]])

    assert result["status"] == "partial_failed"
    assert result["summary"]["successCount"] == 1
    assert result["summary"]["failedCount"] == 1
    assert result["failed"] == [
        {
            "agentId": second["agentId"],
            "reason": "invalid",
            "message": "second archive write failed",
        }
    ]
    assert agent_directory_service.get_agent(first["agentId"], include_archived=True)["status"] == "archived"
    assert agent_directory_service.get_agent(second["agentId"])["status"] == "active"
    member_ids = [member["agentId"] for member in team_service.get_team(team["teamId"])["members"]]
    assert first["agentId"] not in member_ids
    assert second["agentId"] in member_ids
    assert "rollback_archived_agents" not in result["timingsMs"]


def test_bulk_archive_rejects_more_than_max_agent_ids():
    too_many = [f"agent-{index}" for index in range(agent_bulk_delete_service.MAX_BULK_AGENT_IDS + 1)]
    with pytest.raises(agent_directory_service.AgentDirectoryError, match="at most 100"):
        agent_bulk_delete_service.bulk_archive_agents(too_many)


def test_bulk_archive_rejects_overlapping_in_flight_work(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent = session_service.create_chat_session(title="Busy Archive Agent")
    started = threading.Event()
    release = threading.Event()
    original_archive = agent_bulk_delete_service.archive_agent_instance

    def block_archive(agent_id, *args, **kwargs):
        started.set()
        assert release.wait(timeout=5)
        return original_archive(agent_id, *args, **kwargs)

    monkeypatch.setattr(agent_bulk_delete_service, "archive_agent_instance", block_archive)

    first_result: dict = {}
    first_error: list[BaseException] = []

    def run_first():
        try:
            first_result.update(agent_bulk_delete_service.bulk_archive_agents([agent["agentId"]]))
        except BaseException as exc:
            first_error.append(exc)

    worker = threading.Thread(target=run_first)
    worker.start()
    assert started.wait(timeout=5)
    with pytest.raises(agent_bulk_delete_service.AgentLifecycleBusyError, match="already in progress"):
        agent_bulk_delete_service.bulk_archive_agents([agent["agentId"]])
    release.set()
    worker.join(timeout=5)
    assert not first_error
    assert first_result.get("status") == "completed"


def test_bulk_archive_compensation_continues_after_an_earlier_rollback_fails():
    calls: list[str] = []

    def fail_first():
        calls.append("first")
        raise OSError("first rollback failed")

    def run_second():
        calls.append("second")

    failures = agent_bulk_delete_service._run_best_effort_compensations(
        {},
        [
            ("rollback_first", fail_first),
            ("rollback_second", run_second),
        ],
    )

    assert calls == ["first", "second"]
    assert failures == ["rollback_first:OSError"]


def test_bulk_archive_rollback_does_not_reactivate_legacy_archived_agent(
    tmp_path,
    monkeypatch,
):
    _use_tmp_project_root(tmp_path, monkeypatch)
    legacy = session_service.create_chat_session(title="Legacy Archived")
    failing = session_service.create_chat_session(title="Failing Active")
    agent_directory_service.archive_agent_instance(
        legacy["agentId"],
        repair_mode_bindings=False,
    )
    original_archive = agent_bulk_delete_service.archive_agent_instance

    def fail_active(agent_id, *args, **kwargs):
        if agent_id == failing["agentId"]:
            raise agent_directory_service.AgentDirectoryError("archive write failed")
        return original_archive(agent_id, *args, **kwargs)

    monkeypatch.setattr(
        agent_bulk_delete_service,
        "archive_agent_instance",
        fail_active,
    )

    result = agent_bulk_delete_service.bulk_archive_agents(
        [legacy["agentId"], failing["agentId"]]
    )

    assert result["status"] == "partial_failed"
    assert result["summary"]["successCount"] == 1
    assert result["summary"]["failedCount"] == 1
    assert agent_directory_service.get_agent(
        legacy["agentId"],
        include_archived=True,
    )["status"] == "archived"
    assert agent_directory_service.get_agent(failing["agentId"])["status"] == "active"


def test_bulk_purge_reconciles_references_when_one_agent_delete_fails(
    tmp_path,
    monkeypatch,
):
    _use_tmp_project_root(tmp_path, monkeypatch)
    first = session_service.create_chat_session(title="Purge Success")
    second = session_service.create_chat_session(title="Purge Failure")
    peer = session_service.create_chat_session(title="Purge Peer")
    room = chat_room_service.create_chat_room(
        title="Partial Purge Room",
        participant_agent_ids=[
            first["agentId"],
            second["agentId"],
            peer["agentId"],
        ],
    )
    team = team_service.create_team(
        name="Partial Purge Team",
        members=[
            {"agentId": first["agentId"], "role": "lead"},
            {"agentId": second["agentId"], "role": "reviewer"},
        ],
    )
    for item in (first, second):
        agent_directory_service.archive_agent_instance(
            item["agentId"],
            repair_mode_bindings=False,
        )
    original_purge = agent_bulk_delete_service.purge_archived_agent_instance

    def fail_second(agent_id, *args, **kwargs):
        if agent_id == second["agentId"]:
            raise agent_directory_service.AgentDirectoryError("purge failed")
        return original_purge(agent_id, *args, **kwargs)

    monkeypatch.setattr(
        agent_bulk_delete_service,
        "purge_archived_agent_instance",
        fail_second,
    )

    result = agent_bulk_delete_service.bulk_purge_agents(
        [first["agentId"], second["agentId"]]
    )

    assert result["status"] == "partial_failed"
    assert result["summary"] == {
        "requestedCount": 2,
        "successCount": 1,
        "skippedCount": 0,
        "failedCount": 1,
    }
    assert agent_directory_service.get_agent(
        first["agentId"],
        include_archived=True,
    ) is None
    assert agent_directory_service.get_agent(
        second["agentId"],
        include_archived=True,
    )["status"] == "archived"
    assert session_service.get_session_detail(first["id"]) is None
    assert session_service.get_session_detail(second["id"]) is not None
    room_detail = chat_room_service.get_chat_room_detail(room["roomId"])
    assert [participant["agentId"] for participant in room_detail["participants"]] == [
        second["agentId"],
        peer["agentId"],
    ]
    team_detail = team_service.get_team(team["teamId"])
    assert [member["agentId"] for member in team_detail["members"]] == [
        second["agentId"]
    ]


def test_bulk_purge_skips_system_fixed_role_agent_even_when_legacy_archived(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    protected = agent_directory_service.create_agent_instance(display_name="Legacy Archived Fixed Role")
    agent_directory_service.archive_agent_instance(protected["agentId"])
    agent_directory_service.update_agent_instance(
        protected["agentId"],
        metadata={"fixedRole": True, "supervisedRole": "reviewer"},
    )

    result = agent_bulk_delete_service.bulk_purge_agents([protected["agentId"]])

    assert result["status"] == "completed"
    assert result["summary"]["successCount"] == 0
    assert result["summary"]["skippedCount"] == 1
    assert result["skipped"] == [
        {
            "agentId": protected["agentId"],
            "reason": "protected",
            "message": "Protected core Agent cannot be purged.",
        }
    ]
    assert agent_directory_service.get_agent(protected["agentId"], include_archived=True)["status"] == "archived"


def test_bulk_archive_dissolves_room_when_last_member_archived(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent = session_service.create_chat_session(title="Bulk Archive Last Member")
    room = chat_room_service.create_chat_room(
        title="Bulk Last Member Room",
        participant_session_ids=[agent["id"]],
    )

    result = agent_bulk_delete_service.bulk_archive_agents([agent["agentId"]])

    assert result["status"] == "completed"
    assert result["summary"]["successCount"] == 1
    assert result["cleanupSummary"]["removedFromRoomIds"] == [room["roomId"]]
    assert result["cleanupSummary"]["dissolvedRoomIds"] == [room["roomId"]]
    assert result["success"][0]["archiveSummary"]["dissolvedRoomIds"] == [room["roomId"]]
    assert [item["roomId"] for item in chat_room_service.list_chat_rooms()] == []


def test_bulk_archive_failure_rebuilds_dissolved_last_member_room(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent = session_service.create_chat_session(title="Bulk Archive Rebuild")
    room = chat_room_service.create_chat_room(
        title="Bulk Rebuild Room",
        participant_session_ids=[agent["id"]],
    )

    def fail_archive(*args, **kwargs):
        raise agent_directory_service.AgentDirectoryError("archive write failed")

    monkeypatch.setattr(agent_bulk_delete_service, "archive_agent_instance", fail_archive)

    result = agent_bulk_delete_service.bulk_archive_agents([agent["agentId"]])

    assert result["status"] == "failed"
    assert result["summary"]["failedCount"] == 1
    assert agent_directory_service.get_agent(agent["agentId"])["status"] == "active"
    detail = chat_room_service.get_chat_room_detail(room["roomId"])
    assert detail is not None
    assert [item["agentId"] for item in detail["participants"]] == [agent["agentId"]]


def test_bulk_archive_keeps_registry_mutation_out_until_compensation_finishes(
    tmp_path, monkeypatch,
):
    _use_tmp_project_root(tmp_path, monkeypatch)
    direct = session_service.create_chat_session(title="Bulk Archive Atomic Compensation")
    team = team_service.create_team(
        name="Rollback stays fenced", members=[{"agentId": direct["agentId"], "role": "lead"}],
    )
    rollback_started = threading.Event()
    release_rollback = threading.Event()
    mutation_started = threading.Event()
    mutation_finished = threading.Event()
    results: dict[str, object] = {}
    errors: list[BaseException] = []
    original_restore = agent_bulk_delete_service.restore_removed_agents_to_teams

    def fail_commit(*args, **kwargs):
        raise agent_directory_service.AgentDirectoryError("archive registry commit failed")

    def hold_rollback(token):
        rollback_started.set()
        assert release_rollback.wait(timeout=5)
        return original_restore(token)

    monkeypatch.setattr(agent_bulk_delete_service, "archive_agent_instance", fail_commit)
    monkeypatch.setattr(agent_bulk_delete_service, "restore_removed_agents_to_teams", hold_rollback)

    def archive():
        try:
            results["archive"] = agent_bulk_delete_service.bulk_archive_agents([direct["agentId"]])
        except BaseException as exc:
            errors.append(exc)

    def mutate():
        mutation_started.set()
        try:
            agent_directory_service.create_agent_instance(display_name="After archive compensation")
            mutation_finished.set()
        except BaseException as exc:
            errors.append(exc)

    archiver = threading.Thread(target=archive, daemon=True)
    mutator = threading.Thread(target=mutate, daemon=True)
    archiver.start()
    try:
        assert rollback_started.wait(timeout=3)
        mutator.start()
        assert mutation_started.wait(timeout=1)
        assert not mutation_finished.wait(timeout=0.1)
    finally:
        release_rollback.set()
        archiver.join(timeout=5)
        if mutator.ident is not None:
            mutator.join(timeout=5)
    assert not archiver.is_alive()
    assert not mutator.is_alive()
    assert errors == []
    assert mutation_finished.is_set()
    assert results["archive"]["summary"]["failedCount"] == 1
    assert agent_directory_service.get_agent(direct["agentId"])["status"] == "active"
    assert session_service.get_session_detail(direct["id"])["readOnly"] is False
    assert team_service.get_team(team["teamId"])["members"][0]["agentId"] == direct["agentId"]


def test_bulk_archive_missing_agent_remains_skipped_inside_bounded_preflight(
    tmp_path, monkeypatch,
):
    _use_tmp_project_root(tmp_path, monkeypatch)

    result = agent_bulk_delete_service.bulk_archive_agents(["missing-agent"])

    assert result["summary"]["skippedCount"] == 1
    assert result["summary"]["failedCount"] == 0
    assert result["skipped"][0]["reason"] == "not_found"
