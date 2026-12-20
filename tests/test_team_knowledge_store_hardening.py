# -*- coding: utf-8 -*-
"""Tests: team knowledge store hardening (line-tolerant read, atomic surrogate-immune write)."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.web.services import team_knowledge_service, team_service  # noqa: E402
from core.web.services.team_knowledge import read_cache, store  # noqa: E402
from tests.test_team_knowledge_service import (  # noqa: E402,F401
    isolate_developer_sandbox_config,
    knowledge_env,
)


@pytest.fixture(autouse=True)
def _fresh_knowledge_read_cache():
    read_cache.reset_knowledge_read_cache_for_tests()
    yield
    read_cache.reset_knowledge_read_cache_for_tests()


def _team_registry_path(tmp_path: Path, team_id: str) -> Path:
    return tmp_path / "workspace" / "teams" / team_id / "knowledge" / "knowledge_bases.json"


def test_read_jsonl_keeps_good_lines_when_one_line_is_corrupt(tmp_path: Path) -> None:
    path = tmp_path / "index.jsonl"
    path.write_text(
        '{"id": "a"}\n{"id": broken\n{"id": "c"}\n',
        encoding="utf-8",
    )
    items = store._read_jsonl(path)
    assert [item["id"] for item in items] == ["a", "c"]


def test_read_jsonl_survives_bad_bytes_without_emptying(tmp_path: Path) -> None:
    path = tmp_path / "index.jsonl"
    path.write_bytes(b'{"id": "a"}\n\xff\xfe bad bytes \n{"id": "c"}\n')
    items = store._read_jsonl(path)
    ids = [item.get("id") for item in items]
    assert "a" in ids and "c" in ids


def test_write_json_is_surrogate_immune_and_roundtrips(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    payload = {"title": "lone surrogate \ud800 end", "plain": "正常中文"}
    store._write_json(path, payload)
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["plain"] == "正常中文"
    assert loaded["title"].endswith(" end")


def test_write_jsonl_leaves_no_temp_residue(tmp_path: Path) -> None:
    path = tmp_path / "rows.jsonl"
    store._write_jsonl(path, [{"id": 1}, {"id": 2}])
    assert len(store._read_jsonl(path)) == 2
    assert list(tmp_path.glob(".rows.jsonl.*")) == []


def test_load_registry_state_from_path_distinguishes_missing_and_corrupt(tmp_path: Path) -> None:
    missing = store._load_knowledge_bases_state_from_path(tmp_path / "missing.json")
    assert missing["knowledgeBases"] == []

    path = tmp_path / "knowledge_bases.json"
    path.write_text('{"knowledgeBases": [', encoding="utf-8")
    with pytest.raises(team_knowledge_service.TeamKnowledgeError, match="corrupt"):
        store._load_knowledge_bases_state_from_path(path)


def test_save_bases_state_rejects_invalid_structure_without_overwriting(
    knowledge_env, tmp_path: Path
) -> None:
    team = knowledge_env["team"]
    owner = team_knowledge_service._owner_context("team", team["teamId"])
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    original = registry_path.read_bytes()

    with pytest.raises(team_knowledge_service.TeamKnowledgeError):
        team_knowledge_service._save_bases_state_for_owner(
            owner, {"schemaVersion": 1, "knowledgeBases": "bad"}
        )

    assert registry_path.read_bytes() == original


def test_create_knowledge_base_refuses_corrupt_registry(knowledge_env, tmp_path: Path) -> None:
    team = knowledge_env["team"]
    lead_id = knowledge_env["lead"]["agentId"]
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    corrupted = b'{"schemaVersion": 1, "knowledgeBases": [{"knowledgeBaseId": "kb-shared-decisions"'
    registry_path.write_bytes(corrupted)

    with pytest.raises(team_knowledge_service.TeamKnowledgeError):
        team_knowledge_service.create_knowledge_base(
            team["teamId"],
            name="Overwriting Base",
            actor_agent_id=lead_id,
        )

    with pytest.raises(team_knowledge_service.TeamKnowledgeError):
        team_knowledge_service.list_team_knowledge_bases(team["teamId"], internal=True)
    with pytest.raises(team_knowledge_service.TeamKnowledgeError):
        team_knowledge_service.ensure_knowledge_base_review_grant(
            knowledge_env["base"]["knowledgeBaseId"],
            knowledge_env["member"]["agentId"],
        )
    assert registry_path.read_bytes() == corrupted
    assert list(registry_path.parent.glob(".knowledge_bases.json.*")) == []


@pytest.mark.parametrize(
    "raw_registry",
    [
        b"[]",
        b"{}",
        b'{"schemaVersion": 1, "knowledgeBases": {"bad": true}}',
        b'{"schemaVersion": 1, "knowledgeBases": [{"knowledgeBaseId": "kb-ok"}, "bad-row"]}',
        b'{"schemaVersion": 99, "knowledgeBases": []}',
        b'{"schemaVersion": true, "knowledgeBases": []}',
        b'{"knowledgeBases": [], "updatedAt": []}',
        b"\xff\xfe",
    ],
    ids=[
        "top-level-array",
        "missing-knowledgeBases",
        "knowledgeBases-not-list",
        "non-object-row",
        "unsupported-schemaVersion",
        "boolean-schemaVersion",
        "non-string-updatedAt",
        "invalid-utf8",
    ],
)
def test_create_knowledge_base_refuses_structurally_invalid_registry(
    knowledge_env, tmp_path: Path, raw_registry: bytes
) -> None:
    team = knowledge_env["team"]
    lead_id = knowledge_env["lead"]["agentId"]
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    registry_path.write_bytes(raw_registry)

    with pytest.raises(team_knowledge_service.TeamKnowledgeError):
        team_knowledge_service.create_knowledge_base(
            team["teamId"],
            name="Structurally Invalid Base",
            actor_agent_id=lead_id,
        )
    with pytest.raises(team_knowledge_service.TeamKnowledgeError):
        team_knowledge_service.list_team_knowledge_bases(team["teamId"], internal=True)

    assert registry_path.read_bytes() == raw_registry
    assert list(registry_path.parent.glob(".knowledge_bases.json.*")) == []


def test_create_knowledge_base_refuses_registry_replaced_by_directory(knowledge_env, tmp_path: Path) -> None:
    team = knowledge_env["team"]
    lead_id = knowledge_env["lead"]["agentId"]
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    registry_path.unlink()
    registry_path.mkdir()

    with pytest.raises(team_knowledge_service.TeamKnowledgeError, match="unreadable"):
        team_knowledge_service.create_knowledge_base(
            team["teamId"],
            name="Directory Registry Base",
            actor_agent_id=lead_id,
        )

    assert registry_path.is_dir()


def test_unreadable_registry_is_not_served_from_warm_cache_or_overwritten(
    knowledge_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = knowledge_env["team"]
    lead_id = knowledge_env["lead"]["agentId"]
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    original_bytes = registry_path.read_bytes()
    owner = team_knowledge_service._owner_context("team", team["teamId"])
    team_knowledge_service._load_bases_state_for_owner(owner)
    signature = read_cache.jsonl_signature(registry_path)
    assert signature is not None
    assert read_cache.cached_json_payload(registry_path, signature) is not None

    original_open = Path.open

    def deny_registry_open(self: Path, *args, **kwargs):
        if Path(self) == registry_path:
            raise PermissionError("registry is unreadable")
        return original_open(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", deny_registry_open)
        with pytest.raises(team_knowledge_service.TeamKnowledgeError, match="unreadable"):
            team_knowledge_service._load_bases_state_for_owner(owner)
        with pytest.raises(team_knowledge_service.TeamKnowledgeError, match="unreadable"):
            team_knowledge_service.create_knowledge_base(
                team["teamId"],
                name="Unreadable Registry Base",
                actor_agent_id=lead_id,
            )

    assert registry_path.read_bytes() == original_bytes
    assert list(registry_path.parent.glob(".knowledge_bases.json.*")) == []


def test_missing_registry_allows_first_knowledge_base_create(knowledge_env, tmp_path: Path) -> None:
    lead_id = knowledge_env["outsider"]["agentId"]
    team = team_service.create_team(
        name="Fresh Registry Team",
        members=[{"agentId": lead_id, "role": "lead"}],
    )
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    assert not registry_path.exists()

    created = team_knowledge_service.create_knowledge_base(
        team["teamId"],
        name="First Fresh Base",
        actor_agent_id=lead_id,
    )

    assert created["name"] == "First Fresh Base"
    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    assert payload["schemaVersion"] == team_knowledge_service.SCHEMA_VERSION
    assert [row["knowledgeBaseId"] for row in payload["knowledgeBases"]] == [created["knowledgeBaseId"]]


def test_valid_empty_registry_allows_knowledge_base_create(knowledge_env, tmp_path: Path) -> None:
    lead_id = knowledge_env["outsider"]["agentId"]
    team = team_service.create_team(
        name="Empty Registry Team",
        members=[{"agentId": lead_id, "role": "lead"}],
    )
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        json.dumps({"schemaVersion": 1, "updatedAt": "", "knowledgeBases": []}) + "\n",
        encoding="utf-8",
    )

    created = team_knowledge_service.create_knowledge_base(
        team["teamId"],
        name="First Listed Base",
        actor_agent_id=lead_id,
    )

    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    assert [row["knowledgeBaseId"] for row in payload["knowledgeBases"]] == [created["knowledgeBaseId"]]


def test_legacy_registry_without_schema_version_preserves_existing_rows_on_create(
    knowledge_env, tmp_path: Path
) -> None:
    team = knowledge_env["team"]
    lead_id = knowledge_env["lead"]["agentId"]
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    existing_ids = {row["knowledgeBaseId"] for row in payload["knowledgeBases"]}
    payload.pop("schemaVersion", None)
    registry_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    created = team_knowledge_service.create_knowledge_base(
        team["teamId"],
        name="Added To Legacy Registry",
        actor_agent_id=lead_id,
    )

    reloaded = json.loads(registry_path.read_text(encoding="utf-8"))
    assert reloaded["schemaVersion"] == team_knowledge_service.SCHEMA_VERSION
    assert {row["knowledgeBaseId"] for row in reloaded["knowledgeBases"]} == existing_ids | {
        created["knowledgeBaseId"]
    }


def test_create_bypasses_warm_cache_when_corrupt_file_keeps_stat_signature(
    knowledge_env, tmp_path: Path
) -> None:
    team = knowledge_env["team"]
    lead_id = knowledge_env["lead"]["agentId"]
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    owner = team_knowledge_service._owner_context("team", team["teamId"])
    original = registry_path.read_bytes()
    original_stat = registry_path.stat()
    team_knowledge_service._load_bases_state_for_owner(owner)
    signature = read_cache.jsonl_signature(registry_path)
    assert signature is not None
    assert read_cache.cached_json_payload(registry_path, signature) is not None

    corrupted = b"{" + b"x" * (len(original) - 2) + b"}"
    registry_path.write_bytes(corrupted)
    os.utime(registry_path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert read_cache.jsonl_signature(registry_path) == signature

    with pytest.raises(team_knowledge_service.TeamKnowledgeError, match="corrupt"):
        team_knowledge_service.create_knowledge_base(
            team["teamId"],
            name="Cache Collision Base",
            actor_agent_id=lead_id,
        )
    assert registry_path.read_bytes() == corrupted
    # The failed fresh read must also evict the stale valid cache entry.
    with pytest.raises(team_knowledge_service.TeamKnowledgeError):
        team_knowledge_service._load_bases_state_for_owner(owner)


def test_concurrent_creates_and_reads_keep_registry_atomic(knowledge_env, tmp_path: Path) -> None:
    lead_id = knowledge_env["outsider"]["agentId"]
    team = team_service.create_team(
        name="Concurrent Registry Team",
        members=[{"agentId": lead_id, "role": "lead"}],
    )
    team_id = team["teamId"]
    registry_path = _team_registry_path(tmp_path, team_id)
    owner = team_knowledge_service._owner_context("team", team_id)
    names = [f"Concurrent Base {index}" for index in range(6)]
    barrier = threading.Barrier(len(names))
    stop_readers = threading.Event()
    read_errors: list[BaseException] = []

    def create_one(name: str) -> dict:
        barrier.wait(timeout=5)
        return team_knowledge_service.create_knowledge_base(
            team_id, name=name, actor_agent_id=lead_id
        )

    def read_loop() -> None:
        while not stop_readers.is_set():
            try:
                state = team_knowledge_service._load_bases_state_for_owner(owner)
                assert isinstance(state.get("knowledgeBases"), list)
            except BaseException as exc:  # pragma: no cover - surfaced via assertion
                read_errors.append(exc)
                return
            time.sleep(0.001)

    with ThreadPoolExecutor(max_workers=8) as pool:
        readers = [pool.submit(read_loop) for _ in range(2)]
        writers = [pool.submit(create_one, name) for name in names]
        created = [future.result(timeout=15) for future in writers]
        stop_readers.set()
        for reader in readers:
            reader.result(timeout=5)

    assert read_errors == []
    assert len({item["knowledgeBaseId"] for item in created}) == len(names)
    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    assert {row["name"] for row in payload["knowledgeBases"]} == set(names)
    assert len(payload["knowledgeBases"]) == len(names)
    assert list(registry_path.parent.glob(".knowledge_bases.json.*")) == []


def test_aggregate_reads_isolate_one_corrupt_registry_while_keeping_healthy_library_visible(
    knowledge_env, tmp_path: Path
) -> None:
    broken_team = knowledge_env["team"]
    broken_team_id = broken_team["teamId"]
    member = knowledge_env["member"]
    outsider = knowledge_env["outsider"]

    healthy_team = team_service.create_team(
        name="Healthy Registry Team",
        members=[{"agentId": outsider["agentId"], "role": "lead"}],
    )
    healthy_base = team_knowledge_service.create_knowledge_base(
        healthy_team["teamId"],
        name="Healthy Shared Base",
        actor_agent_id=outsider["agentId"],
        acl={"grants": {"read": [member["agentId"]]}},
    )
    broken_registry = _team_registry_path(tmp_path, broken_team_id)
    corrupted = b'{"schemaVersion": 1, "knowledgeBases": ['
    broken_registry.write_bytes(corrupted)

    internal_overview = team_knowledge_service.list_knowledge_overview(internal=True)
    assert [row["knowledgeBaseId"] for row in internal_overview["knowledgeBases"]] == [
        healthy_base["knowledgeBaseId"]
    ]
    assert internal_overview["summary"]["knowledgeBaseCount"] == 1
    assert internal_overview["availability"] == {
        "status": "partial",
        "unavailableScopeCount": 1,
        "issues": [
            {
                "code": "knowledge_registry_corrupt",
                "ownerType": "team",
                "ownerId": broken_team_id,
            }
        ],
    }
    serialized_internal = json.dumps(internal_overview, ensure_ascii=False)
    assert str(tmp_path) not in serialized_internal
    assert "knowledge_bases.json" not in serialized_internal
    assert corrupted.decode("utf-8") not in serialized_internal

    member_overview = team_knowledge_service.list_knowledge_overview(agent_id=member["agentId"])
    assert [row["knowledgeBaseId"] for row in member_overview["knowledgeBases"]] == [
        healthy_base["knowledgeBaseId"]
    ]
    assert member_overview["availability"]["status"] == "partial"
    assert member_overview["availability"]["issues"][0]["ownerId"] == broken_team_id

    outsider_overview = team_knowledge_service.list_knowledge_overview(agent_id=outsider["agentId"])
    assert [row["knowledgeBaseId"] for row in outsider_overview["knowledgeBases"]] == [
        healthy_base["knowledgeBaseId"]
    ]
    assert outsider_overview["summary"]["knowledgeBaseCount"] == 1
    assert outsider_overview["availability"] == {
        "status": "partial",
        "unavailableScopeCount": 1,
        "issues": [{"code": "knowledge_registry_corrupt"}],
    }
    serialized_outsider_overview = json.dumps(outsider_overview, ensure_ascii=False)
    assert broken_team_id not in serialized_outsider_overview
    assert broken_team["name"] not in serialized_outsider_overview
    assert knowledge_env["base"]["knowledgeBaseId"] not in serialized_outsider_overview

    outsider_catalog = team_knowledge_service.list_team_knowledge_catalog(agent_id=outsider["agentId"])
    assert [row["knowledgeBaseId"] for row in outsider_catalog["knowledgeBases"]] == [
        healthy_base["knowledgeBaseId"]
    ]
    assert outsider_catalog["summary"]["knowledgeBaseCount"] == 1
    assert outsider_catalog["availability"] == {
        "status": "partial",
        "unavailableScopeCount": 1,
        "issues": [{"code": "knowledge_registry_corrupt"}],
    }
    serialized_outsider_catalog = json.dumps(outsider_catalog, ensure_ascii=False)
    assert broken_team_id not in serialized_outsider_catalog
    assert broken_team["name"] not in serialized_outsider_catalog
    assert knowledge_env["base"]["knowledgeBaseId"] not in serialized_outsider_catalog

    anonymous_catalog = team_knowledge_service.list_team_knowledge_catalog()
    assert [row["knowledgeBaseId"] for row in anonymous_catalog["knowledgeBases"]] == [
        healthy_base["knowledgeBaseId"]
    ]
    assert anonymous_catalog["availability"]["status"] == "partial"
    assert anonymous_catalog["availability"]["issues"] == [{"code": "knowledge_registry_corrupt"}]
    assert broken_team_id not in json.dumps(anonymous_catalog, ensure_ascii=False)

    member_catalog = team_knowledge_service.list_team_knowledge_catalog(agent_id=member["agentId"])
    assert [row["knowledgeBaseId"] for row in member_catalog["knowledgeBases"]] == [
        healthy_base["knowledgeBaseId"]
    ]
    assert member_catalog["availability"]["status"] == "partial"
    assert member_catalog["availability"]["issues"][0]["ownerType"] == "team"
    assert member_catalog["availability"]["issues"][0]["ownerId"] == broken_team_id

    assert broken_registry.read_bytes() == corrupted


def test_aggregate_reads_preserve_healthy_contract_without_availability(knowledge_env) -> None:
    overview = team_knowledge_service.list_knowledge_overview(internal=True)
    catalog = team_knowledge_service.list_team_knowledge_catalog(agent_id=knowledge_env["lead"]["agentId"])

    assert set(overview) == {"schemaVersion", "agentId", "summary", "knowledgeBases", "updatedAt"}
    assert set(catalog) == {"schemaVersion", "agentId", "summary", "knowledgeBases", "updatedAt"}
    assert overview["summary"]["knowledgeBaseCount"] == 1
    assert catalog["summary"]["knowledgeBaseCount"] == 1


def test_single_library_and_write_paths_still_reject_registry_corruption(
    knowledge_env, tmp_path: Path
) -> None:
    team = knowledge_env["team"]
    lead_id = knowledge_env["lead"]["agentId"]
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    corrupted = b'{"schemaVersion": 1, "knowledgeBases": ['
    registry_path.write_bytes(corrupted)

    with pytest.raises(team_knowledge_service.TeamKnowledgeRegistryError) as read_exc:
        team_knowledge_service.list_team_knowledge_bases(team["teamId"], internal=True)
    assert read_exc.value.error_code == "knowledge_registry_corrupt"

    with pytest.raises(team_knowledge_service.TeamKnowledgeRegistryError) as write_exc:
        team_knowledge_service.create_knowledge_base(
            team["teamId"],
            name="Must Not Overwrite",
            actor_agent_id=lead_id,
        )
    assert write_exc.value.error_code == "knowledge_registry_corrupt"
    assert registry_path.read_bytes() == corrupted
    assert list(registry_path.parent.glob(".knowledge_bases.json.*")) == []


@pytest.mark.parametrize(
    ("raw_registry", "expected_code"),
    [
        (b'{"schemaVersion": 1, "knowledgeBases": [', "knowledge_registry_corrupt"),
        (b"\xff\xfe", "knowledge_registry_corrupt"),
        (b"{}", "knowledge_registry_invalid"),
        (b'{"schemaVersion": 99, "knowledgeBases": []}', "knowledge_registry_invalid"),
    ],
)
def test_registry_layer_errors_carry_non_sensitive_codes(
    knowledge_env, tmp_path: Path, raw_registry: bytes, expected_code: str
) -> None:
    team = knowledge_env["team"]
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    registry_path.write_bytes(raw_registry)

    with pytest.raises(team_knowledge_service.TeamKnowledgeRegistryError) as exc_info:
        team_knowledge_service.list_team_knowledge_bases(team["teamId"], internal=True)

    assert exc_info.value.error_code == expected_code
    assert str(tmp_path) not in str(exc_info.value)


def test_aggregate_read_reports_unavailable_when_no_registry_is_readable(
    knowledge_env, tmp_path: Path
) -> None:
    team = knowledge_env["team"]
    registry_path = _team_registry_path(tmp_path, team["teamId"])
    registry_path.write_bytes(b'{"schemaVersion": 1, "knowledgeBases": [')

    anonymous_overview = team_knowledge_service.list_knowledge_overview()
    assert anonymous_overview["knowledgeBases"] == []
    assert anonymous_overview["availability"] == {
        "status": "unavailable",
        "unavailableScopeCount": 1,
        "issues": [{"code": "knowledge_registry_corrupt"}],
    }

    lead_catalog = team_knowledge_service.list_team_knowledge_catalog(
        agent_id=knowledge_env["lead"]["agentId"]
    )
    assert lead_catalog["knowledgeBases"] == []
    assert lead_catalog["availability"] == {
        "status": "unavailable",
        "unavailableScopeCount": 1,
        "issues": [
            {
                "code": "knowledge_registry_corrupt",
                "ownerType": "team",
                "ownerId": team["teamId"],
            }
        ],
    }


def test_aggregate_reads_do_not_swallow_non_registry_errors(
    knowledge_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_runtime(owner):
        raise RuntimeError("unexpected registry-adjacent failure")

    monkeypatch.setattr(team_knowledge_service, "_knowledge_bases_for_owner", fail_runtime)
    with pytest.raises(RuntimeError, match="unexpected registry-adjacent failure"):
        team_knowledge_service.list_knowledge_overview(internal=True)
    with pytest.raises(RuntimeError, match="unexpected registry-adjacent failure"):
        team_knowledge_service.list_team_knowledge_catalog()

    def fail_base_error(owner):
        raise team_knowledge_service.TeamKnowledgeError("unscoped knowledge error")

    monkeypatch.setattr(team_knowledge_service, "_knowledge_bases_for_owner", fail_base_error)
    with pytest.raises(team_knowledge_service.TeamKnowledgeError, match="unscoped knowledge error"):
        team_knowledge_service.list_knowledge_overview(internal=True)
    with pytest.raises(team_knowledge_service.TeamKnowledgeError, match="unscoped knowledge error"):
        team_knowledge_service.list_team_knowledge_catalog()
