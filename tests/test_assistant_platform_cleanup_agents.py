"""Platform cleanup provider: archived Agents."""

from __future__ import annotations

import copy
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.assistant_runtime import platform_cleanup_archived_agents as provider
from core.assistant_runtime import platform_cleanup_utils as utils

NOW = 1_800_000_000.0
DAY = 86400.0

SUMMARY_KEYS = {
    "totalAgents",
    "activeAgents",
    "archivedAgents",
    "protectedArchivedAgents",
    "archivedWithWorkspace",
    "archivedWorkspaceBytes",
    "totalWorkspaceBytes",
    "unmanagedWorkspaceCount",
    "unmanagedWorkspaceBytes",
    "invalidRecords",
}


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _iso_offset(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), timezone.utc).isoformat()


def _set_mtime(path: Path, timestamp: float) -> None:
    if path.is_symlink():
        return
    if path.is_dir():
        for child in path.iterdir():
            _set_mtime(child, timestamp)
    os.utime(path, (timestamp, timestamp))


def _tree_bytes(root: Path) -> int:
    total = 0
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            total += path.stat().st_size
    return total


def _context(data_root: Path, project_root: Path, **extra) -> dict:
    context = {"root": project_root, "data": data_root}
    context.update(extra)
    return context


def _write_registry(
    agents_root: Path,
    agents: list | None = None,
    *,
    payload: dict | str | None = None,
) -> Path:
    agents_root.mkdir(parents=True, exist_ok=True)
    path = agents_root / "agents.json"
    if payload is not None:
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    else:
        text = json.dumps({"version": 1, "agents": agents or []}, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")
    return path


def _make_workspace(
    agents_root: Path,
    fragment: str,
    *,
    files: dict[str, bytes | str] | None = None,
    mtime: float = NOW - 40 * DAY,
) -> Path:
    directory = agents_root / fragment
    directory.mkdir(parents=True, exist_ok=True)
    payload = files if files is not None else {"notes.txt": b"archived agent workspace"}
    for relative, data in payload.items():
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            data = data.encode("utf-8")
        target.write_bytes(data)
    _set_mtime(directory, mtime)
    return directory


def _agent(
    agent_id: str,
    *,
    status: str = "active",
    display_name: str | None = None,
    role_key: str = "researcher",
    metadata: dict | None = None,
    updated_at: str | None = None,
    created_at: str | None = None,
    config_revision: int | None = None,
    workspace_path: str | None = None,
) -> dict:
    record: dict = {
        "agentId": agent_id,
        "displayName": display_name if display_name is not None else agent_id,
        "status": status,
        "roleKey": role_key,
        "metadata": dict(metadata or {}),
    }
    if updated_at is not None:
        record["updatedAt"] = updated_at
    if created_at is not None:
        record["createdAt"] = created_at
    if config_revision is not None:
        record["configRevision"] = config_revision
    if workspace_path is not None:
        record["workspacePath"] = workspace_path
    return record


def _scan(project_root: Path, data_root: Path, **criteria) -> dict:
    values = {"older_than_days": 7, "keep_newest": 0, "item_ids": None}
    values.update(criteria)
    return provider.scan(
        project_root,
        "archived_agents",
        now=NOW,
        criteria=values,
        context=_context(data_root, project_root),
    )


def _scan_one_item(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    data_root = tmp_path / "data"
    agents_root = data_root / "workspace" / "agents"
    workspace = _make_workspace(
        agents_root,
        "purge-me",
        files={"f.txt": b"x" * 64},
        mtime=NOW - 30 * DAY,
    )
    _write_registry(
        agents_root,
        [
            _agent(
                "purge-me",
                status="archived",
                updated_at=_iso(NOW - 30 * DAY),
                config_revision=5,
            )
        ],
    )
    result = _scan(project_root, data_root, older_than_days=7, keep_newest=0)
    assert result["ok"] is True and len(result["items"]) == 1
    return project_root, data_root, agents_root, workspace, result["items"][0]


# ---------------------------------------------------------------------------
# Scan: candidates, summary, public path safety
# ---------------------------------------------------------------------------


def test_scan_archived_candidates_and_summary(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    data_root = tmp_path / "data"
    agents_root = data_root / "workspace" / "agents"
    old = NOW - 40 * DAY
    ws_archived = _make_workspace(
        agents_root,
        "archived-with-ws",
        files={"memory.txt": b"x" * 120, "events/a.jsonl": b"y" * 30},
        mtime=NOW - 20 * DAY,
    )
    ws_active = _make_workspace(
        agents_root,
        "active-one",
        files={"notes.txt": b"z" * 45},
        mtime=old,
    )
    ws_bytes = _tree_bytes(ws_archived)
    active_bytes = _tree_bytes(ws_active)
    _write_registry(
        agents_root,
        [
            _agent(
                "archived-empty",
                status="archived",
                display_name="Archived Empty",
                role_key="researcher",
                updated_at=_iso(NOW - 50 * DAY),
                config_revision=3,
            ),
            _agent(
                "archived-with-ws",
                status="archived",
                display_name="Archived WS",
                metadata={"archivedAt": _iso(NOW - 60 * DAY)},
                updated_at=_iso(NOW - 70 * DAY),
            ),
            _agent(
                "active-one",
                status="active",
                updated_at=_iso(NOW - 40 * DAY),
            ),
            _agent(
                "active-two",
                status="active",
                updated_at=_iso(NOW - 40 * DAY),
            ),
        ],
    )

    assert provider.CATEGORIES == ("archived_agents",)
    result = _scan(project_root, data_root, older_than_days=7, keep_newest=0)
    assert result["ok"] is True and result["error"] == ""
    items = {item["id"]: item for item in result["items"]}
    assert set(items) == {
        "archived-agent:archived-empty",
        "archived-agent:archived-with-ws",
    }

    empty = items["archived-agent:archived-empty"]
    assert empty["eligible"] is True and empty["protected"] is False
    assert empty["reason"] == "archived_agent_purge"
    assert empty["sizeBytes"] == 0
    assert empty["source"] == "workspace/agents/archived-empty"
    assert empty["modifiedAt"] == pytest.approx(NOW - 50 * DAY)
    assert empty["detail"]["agentId"] == "archived-empty"
    assert empty["detail"]["displayName"] == "Archived Empty"
    assert empty["detail"]["roleKey"] == "researcher"
    assert empty["detail"]["configRevision"] == 3
    assert empty["detail"]["updatedAt"] == _iso(NOW - 50 * DAY)
    assert empty["detail"]["workspacePresent"] is False
    assert empty["detail"]["workspaceBytes"] == 0
    assert empty["detail"]["protectedBy"] == []
    assert empty["target"]["agent_id"] == "archived-empty"
    assert empty["target"]["expected_config_revision"] == 3
    assert empty["target"]["workspace_path"] == str(agents_root / "archived-empty")
    assert empty["target"]["workspace_root"] == str(agents_root)

    with_ws = items["archived-agent:archived-with-ws"]
    assert with_ws["eligible"] is True and with_ws["protected"] is False
    assert with_ws["sizeBytes"] == ws_bytes
    assert with_ws["modifiedAt"] == pytest.approx(NOW - 20 * DAY)
    assert with_ws["detail"]["workspacePresent"] is True
    assert with_ws["detail"]["workspaceBytes"] == ws_bytes
    assert with_ws["detail"]["configRevision"] is None
    assert with_ws["target"]["expected_config_revision"] is None
    assert with_ws["target"]["workspace_path"] == str(agents_root / "archived-with-ws")

    assert result["summary"] == {
        "totalAgents": 4,
        "activeAgents": 2,
        "archivedAgents": 2,
        "protectedArchivedAgents": 0,
        "archivedWithWorkspace": 1,
        "archivedWorkspaceBytes": ws_bytes,
        "totalWorkspaceBytes": ws_bytes + active_bytes,
        "unmanagedWorkspaceCount": 0,
        "unmanagedWorkspaceBytes": 0,
        "invalidRecords": 0,
    }

    public = {
        "name": [item["name"] for item in result["items"]],
        "source": [item["source"] for item in result["items"]],
        "reason": [item["reason"] for item in result["items"]],
        "detail": [item["detail"] for item in result["items"]],
        "policy": result["policy"],
        "summary": result["summary"],
    }
    serialized = json.dumps(public, ensure_ascii=False)
    assert str(tmp_path) not in serialized
    assert str(agents_root) not in serialized
    for item in result["items"]:
        assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}", item["id"])


def test_scan_modified_time_rules(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    data_root = tmp_path / "data"
    agents_root = data_root / "workspace" / "agents"
    _make_workspace(
        agents_root,
        "ws-time-only",
        files={"a.txt": b"12345"},
        mtime=NOW - 30 * DAY,
    )
    _write_registry(
        agents_root,
        [
            _agent(
                "unknown-time",
                status="archived",
                metadata={"archivedAt": "not-a-date"},
                updated_at="also-bad",
                created_at="",
            ),
            _agent(
                "ws-time-only",
                status="archived",
                metadata={"archivedAt": "bad"},
                updated_at="",
                created_at="",
            ),
            _agent(
                "agent-time-only",
                status="archived",
                metadata={"archivedAt": _iso_offset(NOW - 25 * DAY)},
            ),
            _agent(
                "retired-time",
                status="archived",
                metadata={"retiredAt": _iso(NOW - 35 * DAY)},
                updated_at="garbage",
            ),
        ],
    )
    result = _scan(project_root, data_root, older_than_days=7, keep_newest=0)
    assert result["ok"] is True
    items = {item["id"]: item for item in result["items"]}

    unknown = items["archived-agent:unknown-time"]
    assert unknown["protected"] is True
    assert unknown["eligible"] is False
    assert unknown["reason"] == "modified_time_unknown"
    assert unknown["modifiedAt"] == 0.0
    assert "modified_time_unknown" in unknown["detail"]["protectedBy"]

    ws_time = items["archived-agent:ws-time-only"]
    assert ws_time["eligible"] is True
    assert ws_time["modifiedAt"] == pytest.approx(NOW - 30 * DAY)
    assert ws_time["sizeBytes"] == 5

    agent_time = items["archived-agent:agent-time-only"]
    assert agent_time["eligible"] is True
    assert agent_time["modifiedAt"] == pytest.approx(NOW - 25 * DAY)

    retired = items["archived-agent:retired-time"]
    assert retired["eligible"] is True
    assert retired["modifiedAt"] == pytest.approx(NOW - 35 * DAY)

    assert result["summary"]["protectedArchivedAgents"] == 1
    assert result["summary"]["archivedWithWorkspace"] == 1
    assert result["summary"]["archivedWorkspaceBytes"] == 5
    assert result["summary"]["totalWorkspaceBytes"] == 5


# ---------------------------------------------------------------------------
# Scan: protection rules
# ---------------------------------------------------------------------------


def test_scan_protection_rules_for_archived_agents(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    data_root = tmp_path / "data"
    agents_root = data_root / "workspace" / "agents"
    old = _iso(NOW - 40 * DAY)

    protected_cases = [
        ("protected-flag", {"metadata": {"protected": True}}),
        ("fixed-role", {"metadata": {"fixedRole": True}}),
        ("system-role", {"metadata": {"systemRole": "custom"}}),
        ("self-evolution", {"metadata": {"selfEvolutionRole": "executor"}}),
        ("supervised", {"metadata": {"supervisedRole": "reviewer"}}),
        ("ai-search", {"metadata": {"aiSearchRole": "indexer"}}),
        ("research-ceo", {"metadata": {"researchOrgRole": "ceo"}}),
        ("research-advisor", {"metadata": {"researchOrgRole": " organization_advisor "}}),
        ("research-capability", {"metadata": {"researchOrgRole": "capability_steward"}}),
        ("research-knowledge", {"metadata": {"researchOrgRole": "knowledge_steward"}}),
        ("personal-role", {"role_key": "personal_assistant"}),
        (
            "personal-profile",
            {"metadata": {"personalAssistantProfile": "personal_assistant_v1"}},
        ),
    ]
    agents = [
        _agent(agent_id, status="archived", updated_at=old, **kwargs)
        for agent_id, kwargs in protected_cases
    ]
    agents.extend(
        [
            _agent(
                "invalid-ws-path",
                status="archived",
                updated_at=old,
                workspace_path="workspace/agents/someone-else",
            ),
            _agent(
                "absolute-ws-path",
                status="archived",
                updated_at=old,
                workspace_path=str(tmp_path / "escape"),
            ),
            _agent(
                "backslash-ws-path",
                status="archived",
                updated_at=old,
                workspace_path="workspace\\agents\\backslash-ws-path",
            ),
            _agent(
                "non-protected-research-role",
                status="archived",
                updated_at=old,
                metadata={"researchOrgRole": "member"},
            ),
            _agent(
                "colon-agent",
                status="archived",
                updated_at=old,
                workspace_path="workspace/agents/colon-agent",
            ),
            _agent(
                "mixed:Case",
                status="archived",
                updated_at=old,
                workspace_path="workspace/agents/mixed-Case",
            ),
        ]
    )
    _write_registry(agents_root, agents)

    result = _scan(project_root, data_root, older_than_days=7, keep_newest=0)
    assert result["ok"] is True
    by_id = {item["id"]: item for item in result["items"]}
    assert len(by_id) == len(agents)

    for agent_id, _kwargs in protected_cases:
        item = by_id[f"archived-agent:{agent_id}"]
        assert item["protected"] is True, agent_id
        assert item["eligible"] is False, agent_id
        assert item["reason"] == "protected_agent", agent_id
        assert item["detail"]["protectedBy"], agent_id

    assert by_id["archived-agent:invalid-ws-path"]["reason"] == "workspace_path_invalid"
    assert by_id["archived-agent:invalid-ws-path"]["protected"] is True
    assert by_id["archived-agent:absolute-ws-path"]["reason"] == "workspace_path_invalid"
    assert "workspace_path_invalid" in by_id["archived-agent:invalid-ws-path"]["detail"]["protectedBy"]
    assert "systemRole" in by_id["archived-agent:system-role"]["detail"]["protectedBy"]
    assert "personalAssistantRole" in by_id["archived-agent:personal-role"]["detail"]["protectedBy"]
    assert "personalAssistantProfile" in by_id["archived-agent:personal-profile"]["detail"]["protectedBy"]
    assert "researchOrgRole" in by_id["archived-agent:research-ceo"]["detail"]["protectedBy"]

    for eligible_id in (
        "backslash-ws-path",
        "non-protected-research-role",
        "colon-agent",
        "mixed:Case",
    ):
        item = by_id[f"archived-agent:{eligible_id}"]
        assert item["eligible"] is True, eligible_id
        assert item["protected"] is False, eligible_id
        assert item["reason"] == "archived_agent_purge", eligible_id
    assert by_id["archived-agent:mixed:Case"]["target"]["workspace_path"].endswith(
        "mixed-Case"
    )

    assert result["summary"]["totalAgents"] == len(agents)
    assert result["summary"]["archivedAgents"] == len(agents)
    assert result["summary"]["protectedArchivedAgents"] == len(protected_cases) + 2


def test_scan_workspace_unsafe_tree_and_budget_are_protected(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    data_root = tmp_path / "data"
    agents_root = data_root / "workspace" / "agents"
    old = _iso(NOW - 40 * DAY)
    _make_workspace(agents_root, "unsafe-ws", files={"a.txt": b"a" * 10}, mtime=NOW - 30 * DAY)
    _make_workspace(agents_root, "budget-ws", files={"b.txt": b"b" * 20}, mtime=NOW - 30 * DAY)
    _make_workspace(agents_root, "normal-ws", files={"c.txt": b"c" * 30}, mtime=NOW - 30 * DAY)
    _write_registry(
        agents_root,
        [
            _agent("unsafe-ws", status="archived", updated_at=old),
            _agent("budget-ws", status="archived", updated_at=old),
            _agent("normal-ws", status="archived", updated_at=old),
        ],
    )

    original_safe_tree = utils.safe_tree
    original_path_size = utils.path_size_bytes

    def fake_safe_tree(path):
        if Path(path).name == "unsafe-ws":
            raise ValueError("unsafe_resource_link")
        return original_safe_tree(path)

    def fake_path_size(path, *args, **kwargs):
        if Path(path).name == "budget-ws":
            raise ValueError("scan_budget_exceeded")
        return original_path_size(path, *args, **kwargs)

    monkeypatch.setattr(utils, "safe_tree", fake_safe_tree)
    monkeypatch.setattr(utils, "path_size_bytes", fake_path_size)

    result = _scan(project_root, data_root, older_than_days=7, keep_newest=0)
    assert result["ok"] is True
    by_id = {item["id"]: item for item in result["items"]}

    unsafe = by_id["archived-agent:unsafe-ws"]
    assert unsafe["protected"] is True
    assert unsafe["eligible"] is False
    assert unsafe["reason"] == "unsafe_tree"
    assert unsafe["sizeBytes"] == 0
    assert unsafe["detail"]["workspacePresent"] is True
    assert "unsafe_tree" in unsafe["detail"]["protectedBy"]

    budget = by_id["archived-agent:budget-ws"]
    assert budget["protected"] is True
    assert budget["eligible"] is False
    assert budget["reason"] == "scan_budget_exceeded"
    assert budget["sizeBytes"] == 0
    assert budget["detail"]["workspacePresent"] is True
    assert "scan_budget_exceeded" in budget["detail"]["protectedBy"]

    normal = by_id["archived-agent:normal-ws"]
    assert normal["eligible"] is True
    assert normal["sizeBytes"] == 30

    assert result["summary"]["protectedArchivedAgents"] == 2
    assert result["summary"]["archivedWithWorkspace"] == 3
    assert result["summary"]["archivedWorkspaceBytes"] == 30
    assert result["summary"]["totalWorkspaceBytes"] == 30


# ---------------------------------------------------------------------------
# Scan: retention rules
# ---------------------------------------------------------------------------


def test_scan_retention_rules(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    data_root = tmp_path / "data"
    agents_root = data_root / "workspace" / "agents"
    times = {
        "newest": NOW - 1 * DAY,
        "recent": NOW - 3 * DAY,
        "old-a": NOW - 30 * DAY,
        "old-b": NOW - 40 * DAY,
    }
    agents = []
    for agent_id, timestamp in times.items():
        _make_workspace(
            agents_root,
            agent_id,
            files={"f.bin": b"a" * 10},
            mtime=timestamp,
        )
        agents.append(
            _agent(agent_id, status="archived", updated_at=_iso(timestamp))
        )
    agents.append(
        _agent(
            "hard-protected",
            status="archived",
            updated_at=_iso(NOW - 60 * DAY),
            metadata={"protected": True},
        )
    )
    _write_registry(agents_root, agents)

    result = _scan(project_root, data_root, older_than_days=7, keep_newest=1)
    items = {item["id"]: item for item in result["items"]}
    assert items["archived-agent:newest"]["protected"] is True
    assert items["archived-agent:newest"]["eligible"] is False
    assert items["archived-agent:newest"]["reason"] == "keep_newest"
    assert items["archived-agent:recent"]["protected"] is True
    assert items["archived-agent:recent"]["eligible"] is False
    assert items["archived-agent:recent"]["reason"] == "too_recent"
    assert items["archived-agent:old-a"]["eligible"] is True
    assert items["archived-agent:old-a"]["reason"] == "archived_agent_purge"
    assert items["archived-agent:old-b"]["eligible"] is True
    assert items["archived-agent:old-b"]["reason"] == "archived_agent_purge"
    assert items["archived-agent:hard-protected"]["protected"] is True
    assert items["archived-agent:hard-protected"]["reason"] == "protected_agent"

    selected = _scan(
        project_root,
        data_root,
        older_than_days=7,
        keep_newest=0,
        item_ids=[
            "archived-agent:recent",
            "archived-agent:old-a",
            "archived-agent:hard-protected",
        ],
    )
    selected_items = {item["id"]: item for item in selected["items"]}
    assert selected_items["archived-agent:recent"]["reason"] == "too_recent"
    assert selected_items["archived-agent:recent"]["protected"] is True
    assert selected_items["archived-agent:recent"]["eligible"] is False
    assert selected_items["archived-agent:old-a"]["eligible"] is True
    assert selected_items["archived-agent:old-a"]["protected"] is False
    assert selected_items["archived-agent:hard-protected"]["reason"] == "protected_agent"
    assert selected_items["archived-agent:hard-protected"]["protected"] is True
    assert selected_items["archived-agent:old-b"]["reason"] == "not_selected"
    assert selected_items["archived-agent:old-b"]["eligible"] is False
    assert selected_items["archived-agent:old-b"]["protected"] is False
    assert selected_items["archived-agent:newest"]["reason"] == "not_selected"

    kept_selected = _scan(
        project_root,
        data_root,
        older_than_days=7,
        keep_newest=1,
        item_ids=["archived-agent:newest", "archived-agent:old-b"],
    )
    kept_items = {item["id"]: item for item in kept_selected["items"]}
    assert kept_items["archived-agent:newest"]["reason"] == "keep_newest"
    assert kept_items["archived-agent:newest"]["protected"] is True
    assert kept_items["archived-agent:old-b"]["eligible"] is True
    assert kept_items["archived-agent:old-a"]["reason"] == "not_selected"


# ---------------------------------------------------------------------------
# Scan: registry failure modes, legacy merge/degrade, unmanaged workspaces
# ---------------------------------------------------------------------------


def test_scan_governed_failure_modes_and_empty_storage(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    data_root = tmp_path / "data"

    missing_data = provider.scan(
        project_root,
        "archived_agents",
        now=NOW,
        criteria={},
        context={"root": project_root},
    )
    assert missing_data["ok"] is False
    assert missing_data["error"] == "storage_unavailable"
    assert missing_data["items"] == []
    assert set(missing_data["summary"]) == SUMMARY_KEYS
    assert all(value == 0 for value in missing_data["summary"].values())

    unknown_category = provider.scan(
        project_root,
        "not_archived_agents",
        now=NOW,
        criteria={},
        context=_context(data_root, project_root),
    )
    assert unknown_category["ok"] is False
    assert unknown_category["error"] == "unknown_category"

    data_root.mkdir()
    empty = _scan(project_root, data_root)
    assert empty["ok"] is True
    assert empty["error"] == ""
    assert empty["items"] == []
    assert set(empty["summary"]) == SUMMARY_KEYS
    assert all(value == 0 for value in empty["summary"].values())

    agents_root = data_root / "workspace" / "agents"
    agents_root.mkdir(parents=True)
    missing_registry = _scan(project_root, data_root)
    assert missing_registry["ok"] is False
    assert missing_registry["error"] == "agent_registry_missing"
    assert missing_registry["items"] == []
    assert set(missing_registry["summary"]) == SUMMARY_KEYS

    agents_json = agents_root / "agents.json"
    agents_json.write_text("{broken", encoding="utf-8")
    invalid_json = _scan(project_root, data_root)
    assert invalid_json["ok"] is False
    assert invalid_json["error"] == "agent_registry_invalid"

    agents_json.write_text(json.dumps({"agents": "not-a-list"}), encoding="utf-8")
    invalid_payload = _scan(project_root, data_root)
    assert invalid_payload["ok"] is False
    assert invalid_payload["error"] == "agent_registry_invalid"

    agents_json.write_text(json.dumps([]), encoding="utf-8")
    non_dict_payload = _scan(project_root, data_root)
    assert non_dict_payload["ok"] is False
    assert non_dict_payload["error"] == "agent_registry_invalid"

    agents_json.unlink()
    agents_json.mkdir()
    unreadable = _scan(project_root, data_root)
    assert unreadable["ok"] is False
    assert unreadable["error"] == "agent_registry_unreadable"
    agents_json.rmdir()
    agents_json.write_text(json.dumps({"agents": []}), encoding="utf-8")

    original_is_reparse = utils.is_reparse_point
    target_path = {"value": agents_json}

    def fake_reparse(path):
        if Path(path) == target_path["value"]:
            return True
        return original_is_reparse(path)

    monkeypatch.setattr(utils, "is_reparse_point", fake_reparse)

    file_link = _scan(project_root, data_root)
    assert file_link["ok"] is False
    assert file_link["error"] == "agent_registry_unreadable"

    target_path["value"] = agents_root
    dir_link = _scan(project_root, data_root)
    assert dir_link["ok"] is False
    assert dir_link["error"] == "unsafe_storage_root"


def test_scan_legacy_merge_dedupe_invalid_records_and_unmanaged(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    data_root = tmp_path / "data"
    governed_root = data_root / "workspace" / "agents"
    legacy_root = project_root / "workspace" / "agents"
    old = NOW - 40 * DAY

    _make_workspace(
        governed_root, "shared", files={"g.bin": b"g" * 20}, mtime=old
    )
    _make_workspace(
        governed_root, "gov-active", files={"a.bin": b"a" * 30}, mtime=old
    )
    _make_workspace(
        legacy_root, "legacy-only", files={"l.bin": b"l" * 15}, mtime=old
    )
    _make_workspace(
        legacy_root, "legacy-active", files={"b.bin": b"b" * 25}, mtime=old
    )

    orphan_governed = governed_root / "orphan-governed"
    orphan_governed.mkdir()
    (orphan_governed / "o.bin").write_bytes(b"o" * 7)
    orphan_legacy = legacy_root / "orphan-legacy"
    orphan_legacy.mkdir()
    (orphan_legacy / "o.bin").write_bytes(b"o" * 11)
    hidden_orphan = governed_root / ".hidden-orphan"
    hidden_orphan.mkdir()
    (hidden_orphan / "h.bin").write_bytes(b"h" * 5)
    (governed_root / "stray.txt").write_bytes(b"stray")
    external_dir = tmp_path / "external"
    external_dir.mkdir()
    (external_dir / "e.bin").write_bytes(b"e" * 9)
    try:
        os.symlink(external_dir, governed_root / "link-orphan", target_is_directory=True)
    except (OSError, NotImplementedError):
        pass

    _write_registry(
        governed_root,
        [
            _agent(
                "shared",
                status="archived",
                display_name="Governed Shared",
                metadata={"archivedAt": _iso(old)},
                updated_at=_iso(old),
            ),
            _agent("gov-active", status="active", updated_at=_iso(old)),
            "not-a-dict",
            {"agentId": "bad/id", "status": "archived"},
            {"status": "archived"},
        ],
    )
    _write_registry(
        legacy_root,
        [
            _agent(
                "shared",
                status="archived",
                display_name="Legacy Shared",
                updated_at=_iso(old),
            ),
            _agent(
                "legacy-only",
                status="archived",
                display_name="Legacy Only",
                updated_at=_iso(old),
            ),
            _agent("legacy-active", status="active", updated_at=_iso(old)),
        ],
    )

    result = _scan(project_root, data_root, older_than_days=7, keep_newest=0)
    assert result["ok"] is True and result["error"] == ""
    by_id = {item["id"]: item for item in result["items"]}
    assert set(by_id) == {
        "archived-agent:shared",
        "archived-agent:legacy-only",
    }

    shared = by_id["archived-agent:shared"]
    assert shared["source"] == "workspace/agents/shared"
    assert shared["detail"]["displayName"] == "Governed Shared"
    assert shared["target"]["workspace_root"] == str(governed_root)
    assert shared["sizeBytes"] == 20
    assert shared["detail"]["workspacePresent"] is True

    legacy_only = by_id["archived-agent:legacy-only"]
    assert legacy_only["source"] == "project-workspace/agents/legacy-only"
    assert legacy_only["detail"]["displayName"] == "Legacy Only"
    assert legacy_only["target"]["workspace_root"] == str(legacy_root)
    assert legacy_only["sizeBytes"] == 15
    assert legacy_only["detail"]["workspacePresent"] is True

    assert result["summary"] == {
        "totalAgents": 4,
        "activeAgents": 2,
        "archivedAgents": 2,
        "protectedArchivedAgents": 0,
        "archivedWithWorkspace": 2,
        "archivedWorkspaceBytes": 35,
        "totalWorkspaceBytes": 90,
        "unmanagedWorkspaceCount": 2,
        "unmanagedWorkspaceBytes": 18,
        "invalidRecords": 3,
    }
    assert orphan_governed.exists()
    assert orphan_legacy.exists()
    assert hidden_orphan.exists()
    assert all(
        not str(item["id"]).startswith("archived-agent:orphan")
        for item in result["items"]
    )
    public = {
        "name": [item["name"] for item in result["items"]],
        "source": [item["source"] for item in result["items"]],
        "reason": [item["reason"] for item in result["items"]],
        "detail": [item["detail"] for item in result["items"]],
        "policy": result["policy"],
        "summary": result["summary"],
    }
    assert str(tmp_path) not in json.dumps(public, ensure_ascii=False)


def test_scan_legacy_degraded_notes(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    data_root = tmp_path / "data"
    governed_root = data_root / "workspace" / "agents"
    _write_registry(
        governed_root,
        [
            _agent(
                "gov-archived",
                status="archived",
                updated_at=_iso(NOW - 40 * DAY),
            )
        ],
    )
    legacy_root = project_root / "workspace" / "agents"
    legacy_root.mkdir(parents=True, exist_ok=True)
    legacy_json = legacy_root / "agents.json"
    legacy_json.write_text("{not-json", encoding="utf-8")

    invalid_legacy = _scan(project_root, data_root)
    assert invalid_legacy["ok"] is True and invalid_legacy["error"] == ""
    assert [item["id"] for item in invalid_legacy["items"]] == [
        "archived-agent:gov-archived"
    ]
    assert "legacy" in invalid_legacy["policy"]
    assert "格式非法" in invalid_legacy["policy"]
    assert invalid_legacy["summary"]["totalAgents"] == 1

    legacy_json.unlink()
    silent_missing = _scan(project_root, data_root)
    assert silent_missing["ok"] is True
    assert silent_missing["policy"] == provider.POLICY_BASE
    assert [item["id"] for item in silent_missing["items"]] == [
        "archived-agent:gov-archived"
    ]

    legacy_json.write_text(json.dumps({"agents": []}), encoding="utf-8")
    original_is_reparse = utils.is_reparse_point
    target_path = {"value": legacy_root}

    def fake_reparse(path):
        if Path(path) == target_path["value"]:
            return True
        return original_is_reparse(path)

    monkeypatch.setattr(utils, "is_reparse_point", fake_reparse)
    linked_legacy = _scan(project_root, data_root)
    assert linked_legacy["ok"] is True and linked_legacy["error"] == ""
    assert [item["id"] for item in linked_legacy["items"]] == [
        "archived-agent:gov-archived"
    ]
    assert "legacy" in linked_legacy["policy"]
    assert "链接" in linked_legacy["policy"]


# ---------------------------------------------------------------------------
# Execute
# ---------------------------------------------------------------------------


def test_execute_item_purged_reports_deleted_and_host_does_not_delete(tmp_path):
    project_root, data_root, agents_root, workspace, item = _scan_one_item(tmp_path)
    calls = []

    def purge_archived_agent(agent_id, expected_config_revision):
        calls.append((agent_id, expected_config_revision))
        return {"ok": True, "status": "purged", "deleted": True}

    context = _context(
        data_root,
        project_root,
        project_ops={"purge_archived_agent": purge_archived_agent},
    )
    result = provider.execute_item(
        project_root, "archived_agents", item, now=NOW, context=context
    )
    assert calls == [("purge-me", 5)]
    assert result == {
        "status": "deleted",
        "releasedBytes": item["sizeBytes"],
        "quarantineBytes": 0,
        "quarantineId": "",
        "error": "",
        "detail": "",
    }
    assert item["sizeBytes"] == 64
    assert workspace.exists()
    assert (agents_root / "agents.json").exists()


@pytest.mark.parametrize(
    "native_status",
    [
        "not_archived",
        "protected",
        "busy",
        "not_found",
        "blocked",
        "already_missing",
    ],
)
def test_execute_item_native_skipped_statuses(tmp_path, native_status):
    project_root, data_root, _agents_root, _workspace, item = _scan_one_item(tmp_path)

    def purge_archived_agent(agent_id, expected_config_revision):
        return {"ok": True, "status": native_status}

    context = _context(
        data_root,
        project_root,
        project_ops={"purge_archived_agent": purge_archived_agent},
    )
    result = provider.execute_item(
        project_root, "archived_agents", item, now=NOW, context=context
    )
    assert result["status"] == "skipped"
    assert result["error"] == native_status
    assert result["releasedBytes"] == 0
    assert result["quarantineBytes"] == 0
    assert result["quarantineId"] == ""


def test_execute_item_native_skipped_reason_code_precedence(tmp_path):
    project_root, data_root, _agents_root, _workspace, item = _scan_one_item(tmp_path)
    outcomes = [
        ({"ok": True, "status": "busy", "reason": "agent_busy"}, "agent_busy"),
        ({"ok": True, "status": "busy", "reason": "Not Safe"}, "busy"),
        ({"ok": True, "status": "not_found", "reason": ""}, "not_found"),
    ]
    for outcome, expected_error in outcomes:
        context = _context(
            data_root,
            project_root,
            project_ops={
                "purge_archived_agent": (
                    lambda agent_id, expected_config_revision, value=outcome: value
                )
            },
        )
        result = provider.execute_item(
            project_root, "archived_agents", item, now=NOW, context=context
        )
        assert result["status"] == "skipped"
        assert result["error"] == expected_error


def test_execute_item_native_failures(tmp_path):
    project_root, data_root, _agents_root, _workspace, item = _scan_one_item(tmp_path)

    def raising(agent_id, expected_config_revision):
        raise RuntimeError("boom")

    def non_dict(agent_id, expected_config_revision):
        return ["bad"]

    def non_bool_ok(agent_id, expected_config_revision):
        return {"ok": 1, "status": "purged"}

    def ok_false_safe(agent_id, expected_config_revision):
        return {"ok": False, "error": "busy"}

    def ok_false_unsafe(agent_id, expected_config_revision):
        return {"ok": False, "error": "Busy Error!"}

    def unknown_status(agent_id, expected_config_revision):
        return {"ok": True, "status": "mystery"}

    cases = [
        (raising, "native_operation_failed"),
        (non_dict, "native_operation_result_invalid"),
        (non_bool_ok, "native_operation_result_invalid"),
        (ok_false_safe, "busy"),
        (ok_false_unsafe, "native_operation_failed"),
        (unknown_status, "native_operation_result_invalid"),
    ]
    for purge_fn, expected_error in cases:
        context = _context(
            data_root,
            project_root,
            project_ops={"purge_archived_agent": purge_fn},
        )
        result = provider.execute_item(
            project_root, "archived_agents", item, now=NOW, context=context
        )
        assert result["status"] == "failed"
        assert result["error"] == expected_error
        assert result["releasedBytes"] == 0
        assert result["quarantineBytes"] == 0
        assert result["quarantineId"] == ""


def test_execute_item_requires_native_project_operation(tmp_path):
    project_root, data_root, _agents_root, _workspace, item = _scan_one_item(tmp_path)
    contexts = [_context(data_root, project_root)]
    for ops in (None, {}, {"purge_archived_agent": "not-callable"}):
        context = _context(data_root, project_root)
        context["project_ops"] = ops
        contexts.append(context)
    for context in contexts:
        result = provider.execute_item(
            project_root, "archived_agents", item, now=NOW, context=context
        )
        assert result["status"] == "failed"
        assert result["error"] == "native_project_operation_unavailable"
        assert result["releasedBytes"] == 0


def test_execute_item_validates_item_protection_eligibility_and_target(tmp_path):
    project_root, data_root, _agents_root, _workspace, item = _scan_one_item(tmp_path)

    def purge_archived_agent(agent_id, expected_config_revision):
        return {"ok": True, "status": "purged"}

    context = _context(
        data_root,
        project_root,
        project_ops={"purge_archived_agent": purge_archived_agent},
    )
    no_ops_context = _context(data_root, project_root)

    unknown = provider.execute_item(
        project_root, "wrong_category", item, now=NOW, context=context
    )
    assert unknown["status"] == "failed"
    assert unknown["error"] == "unknown_category"

    invalid_item = provider.execute_item(
        project_root, "archived_agents", "bad", now=NOW, context=context
    )
    assert invalid_item["status"] == "skipped"
    assert invalid_item["error"] == "invalid_item"

    protected_item = copy.deepcopy(item)
    protected_item["protected"] = True
    protected_item["eligible"] = False
    protected_item["reason"] = "protected_agent"
    protected_result = provider.execute_item(
        project_root, "archived_agents", protected_item, now=NOW, context=context
    )
    assert protected_result["status"] == "skipped"
    assert protected_result["error"] == "protected_agent"
    protected_without_ops = provider.execute_item(
        project_root,
        "archived_agents",
        protected_item,
        now=NOW,
        context=no_ops_context,
    )
    assert protected_without_ops["status"] == "skipped"
    assert protected_without_ops["error"] == "protected_agent"

    ineligible_item = copy.deepcopy(item)
    ineligible_item["eligible"] = False
    ineligible_item["reason"] = "keep_newest"
    ineligible = provider.execute_item(
        project_root, "archived_agents", ineligible_item, now=NOW, context=context
    )
    assert ineligible["status"] == "skipped"
    assert ineligible["error"] == "keep_newest"

    bad_agent = copy.deepcopy(item)
    bad_agent["target"]["agent_id"] = "../evil"
    bad_agent["id"] = "archived-agent:../evil"
    bad_agent_result = provider.execute_item(
        project_root, "archived_agents", bad_agent, now=NOW, context=context
    )
    assert bad_agent_result["status"] == "skipped"
    assert bad_agent_result["error"] == "invalid_target"

    bad_revision = copy.deepcopy(item)
    bad_revision["target"]["expected_config_revision"] = True
    bad_revision_result = provider.execute_item(
        project_root, "archived_agents", bad_revision, now=NOW, context=context
    )
    assert bad_revision_result["status"] == "skipped"
    assert bad_revision_result["error"] == "invalid_target"

    bad_id = copy.deepcopy(item)
    bad_id["id"] = "archived-agent:someone-else"
    bad_id_result = provider.execute_item(
        project_root, "archived_agents", bad_id, now=NOW, context=context
    )
    assert bad_id_result["status"] == "skipped"
    assert bad_id_result["error"] == "invalid_target"

    bad_target = copy.deepcopy(item)
    bad_target["target"] = "not-a-dict"
    bad_target_result = provider.execute_item(
        project_root, "archived_agents", bad_target, now=NOW, context=context
    )
    assert bad_target_result["status"] == "skipped"
    assert bad_target_result["error"] == "invalid_target"


def test_execute_item_accepts_minimal_target_and_none_revision(tmp_path):
    project_root, data_root, _agents_root, _workspace, _item = _scan_one_item(tmp_path)
    calls = []

    def purge_archived_agent(agent_id, expected_config_revision):
        calls.append((agent_id, expected_config_revision))
        return {"ok": True, "status": "purged"}

    minimal_item = {
        "eligible": True,
        "protected": False,
        "sizeBytes": 12,
        "target": {"agent_id": "purge-me", "expected_config_revision": None},
    }
    context = _context(
        data_root,
        project_root,
        project_ops={"purge_archived_agent": purge_archived_agent},
    )
    result = provider.execute_item(
        project_root, "archived_agents", minimal_item, now=NOW, context=context
    )
    assert calls == [("purge-me", None)]
    assert result["status"] == "deleted"
    assert result["releasedBytes"] == 12
    assert result["quarantineBytes"] == 0
    assert result["quarantineId"] == ""
