"""Platform cleanup: archived live sessions and stale session records."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.assistant_runtime import platform_cleanup_archived_sessions as provider
from core.assistant_runtime import platform_cleanup_utils as utils

NOW = 1_800_000_000.0
DAY = 86400.0
ITEM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ms(timestamp: float) -> int:
    return int(float(timestamp) * 1000)


def _set_mtime(path: Path, timestamp: float) -> None:
    if path.is_symlink():
        return
    if path.is_dir():
        for child in path.iterdir():
            _set_mtime(child, timestamp)
    os.utime(path, (timestamp, timestamp))


def _dir_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(Path(root) / name)
            except OSError:
                continue
    return total


def _make_env(base: Path) -> SimpleNamespace:
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    root = base / "project"
    data = base / "data"
    runtime = base / "runtime"
    root.mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    quarantine_root = data / ".cleanup" / "quarantine"
    return SimpleNamespace(
        base=base,
        root=root,
        data=data,
        runtime=runtime,
        quarantine_root=quarantine_root,
    )


def _context(env: SimpleNamespace, **overrides) -> dict:
    context = {
        "root": env.root,
        "data": env.data,
        "runtime": env.runtime,
        "quarantine_root": env.quarantine_root,
    }
    context.update(overrides)
    return context


def _with_ops(env: SimpleNamespace, **ops) -> dict:
    context = _context(env)
    context["project_ops"] = dict(ops)
    return context


def _payload_text(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _archived_payload(*, status: str = "archived", **extra) -> dict:
    state = {
        "status": status,
        "source": "session_archive",
        "archivedAt": _iso(NOW - 30 * DAY),
    }
    state.update(extra)
    return {
        "conversation_id": "session",
        "archive_state": dict(state),
        "archiveState": dict(state),
    }


def _session(session_id: str, **fields) -> dict:
    archived_at_ms = fields.get("archived_at_ms")
    row = {
        "session_id": session_id,
        "agent_id": "agent-1",
        "parent_session_id": "",
        "title": "Archived session",
        "status": "ready",
        "updated_at_ms": archived_at_ms,
        "archived_at_ms": archived_at_ms,
        "session_kind": "main",
        "conversation_index_kind": "",
        "hidden_from_index": 0,
    }
    row.update(fields)
    return row


def _make_db(
    db_path: Path,
    *,
    active_session_id: str = "",
    sessions=(),
    runtime=(),
    debug=(),
    turns=(),
    checkpoints=(),
    projection_offsets=(),
    admissions=(),
    edges=(),
) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(db_path))
    try:
        connection.executescript(
            """
            CREATE TABLE sessions (
                session_id TEXT PRIMARY KEY,
                agent_id TEXT,
                parent_session_id TEXT,
                title TEXT,
                status TEXT,
                updated_at_ms INTEGER,
                archived_at_ms INTEGER,
                session_kind TEXT,
                conversation_index_kind TEXT,
                hidden_from_index INTEGER
            );
            CREATE TABLE session_runtime_state (
                session_id TEXT PRIMARY KEY,
                payload_json TEXT
            );
            CREATE TABLE session_debug_snapshots (
                session_id TEXT PRIMARY KEY,
                payload_json TEXT
            );
            CREATE TABLE workspace_chat_state (
                id INTEGER PRIMARY KEY,
                active_session_id TEXT
            );
            CREATE TABLE turns (
                turn_id TEXT PRIMARY KEY,
                session_id TEXT
            );
            CREATE TABLE checkpoints (
                checkpoint_id TEXT PRIMARY KEY,
                session_id TEXT
            );
            CREATE TABLE session_projection_offsets (
                session_id TEXT PRIMARY KEY
            );
            CREATE TABLE session_admissions (
                session_id TEXT,
                client_submission_id TEXT,
                PRIMARY KEY (session_id, client_submission_id)
            );
            CREATE TABLE session_edges (
                source_session_id TEXT,
                target_session_id TEXT,
                relation_kind TEXT,
                PRIMARY KEY (source_session_id, target_session_id, relation_kind)
            );
            """
        )
        connection.execute(
            "INSERT INTO workspace_chat_state(id, active_session_id) VALUES (1, ?)",
            (active_session_id or "",),
        )
        for row in sessions:
            connection.execute(
                "INSERT INTO sessions(session_id, agent_id, parent_session_id, title, "
                "status, updated_at_ms, archived_at_ms, session_kind, "
                "conversation_index_kind, hidden_from_index) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    row["session_id"],
                    row.get("agent_id", "agent-1"),
                    row.get("parent_session_id", ""),
                    row.get("title", ""),
                    row.get("status", "ready"),
                    row.get("updated_at_ms"),
                    row.get("archived_at_ms"),
                    row.get("session_kind", "main"),
                    row.get("conversation_index_kind", ""),
                    row.get("hidden_from_index", 0),
                ),
            )
        for session_id, payload in runtime:
            connection.execute(
                "INSERT INTO session_runtime_state(session_id, payload_json) VALUES (?,?)",
                (session_id, _payload_text(payload)),
            )
        for session_id, payload in debug:
            connection.execute(
                "INSERT INTO session_debug_snapshots(session_id, payload_json) VALUES (?,?)",
                (session_id, _payload_text(payload)),
            )
        for session_id in turns:
            connection.execute(
                "INSERT INTO turns(turn_id, session_id) VALUES (?,?)",
                (f"turn-{session_id}", session_id),
            )
        for session_id in checkpoints:
            connection.execute(
                "INSERT INTO checkpoints(checkpoint_id, session_id) VALUES (?,?)",
                (f"checkpoint-{session_id}", session_id),
            )
        for session_id in projection_offsets:
            connection.execute(
                "INSERT INTO session_projection_offsets(session_id) VALUES (?)",
                (session_id,),
            )
        for index, session_id in enumerate(admissions):
            connection.execute(
                "INSERT INTO session_admissions(session_id, client_submission_id) VALUES (?,?)",
                (session_id, f"submission-{index}"),
            )
        for source_session_id, target_session_id in edges:
            connection.execute(
                "INSERT INTO session_edges(source_session_id, target_session_id, relation_kind) "
                "VALUES (?,?,?)",
                (source_session_id, target_session_id, "handoff"),
            )
        connection.commit()
    finally:
        connection.close()
    return db_path


def _write_tombstone(
    directory: Path,
    session_id: str,
    *,
    deleted_at: str | None = None,
    deleted: bool = True,
    schema_version: int = 1,
    raw: str | None = None,
) -> Path:
    marker = directory / ".session_deleted"
    if raw is not None:
        marker.write_text(raw, encoding="utf-8")
        return marker
    marker.write_text(
        json.dumps(
            {
                "schemaVersion": schema_version,
                "sessionId": session_id,
                "deleted": deleted,
                "deletedAt": deleted_at or _iso(NOW),
            }
        ),
        encoding="utf-8",
    )
    return marker


def _make_workspace(
    sessions_root: Path,
    session_id: str,
    *,
    mtime: float,
    files: dict | None = None,
    tombstone_sid: str | None = None,
    raw_tombstone: str | None = None,
) -> Path:
    directory = sessions_root / provider._safe_session_workspace_token(session_id)
    directory.mkdir(parents=True, exist_ok=True)
    contents = files if files is not None else {"turn_journal.jsonl": '{"event":"user_message"}\n'}
    for name, content in contents.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(str(content), encoding="utf-8")
    if tombstone_sid is not None:
        _write_tombstone(directory, tombstone_sid)
    if raw_tombstone is not None:
        _write_tombstone(directory, "", raw=raw_tombstone)
    _set_mtime(directory, mtime)
    return directory


def _write_agents(workspace_root: Path, direct_session_ids=()) -> Path:
    path = workspace_root / "agents" / "agents.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    agents = [
        {"agentId": f"agent-direct-{index}", "directSessionId": session_id}
        for index, session_id in enumerate(direct_session_ids)
    ]
    path.write_text(
        json.dumps({"schemaVersion": 1, "agents": agents}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def _write_task(runtime: Path, namespace: str, task_id: str, session_id: str) -> Path:
    path = runtime / namespace / "tasks" / f"{task_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"taskId": task_id, "sessionId": session_id}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(key)
            yield from _strings(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _strings(item)


def _assert_no_abs_path(payload, *paths: Path) -> None:
    needles = []
    for path in paths:
        text = str(path)
        needles.extend({text, os.path.normcase(text), text.replace("\\", "/")})
    for value in _strings(payload):
        folded = value.replace("\\", "/")
        for needle in needles:
            assert needle not in value, f"absolute path leaked: {value!r}"
            assert needle.replace("\\", "/") not in folded, f"absolute path leaked: {value!r}"


def _assert_public_no_abs_path(result: dict, *paths: Path) -> None:
    public = {
        "ok": result.get("ok"),
        "error": result.get("error"),
        "policy": result.get("policy"),
        "summary": result.get("summary"),
        "items": [
            {key: value for key, value in item.items() if key != "target"}
            for item in result.get("items", [])
        ],
    }
    _assert_no_abs_path(public, *paths)


def _assert_item_ids(result: dict) -> None:
    for item in result.get("items", []):
        assert ITEM_ID_RE.fullmatch(str(item.get("id") or "")), item.get("id")


def _by_id(result: dict) -> dict[str, dict]:
    return {item["id"]: item for item in result["items"]}


def _scan(env: SimpleNamespace, category: str, criteria: dict | None = None, **context_overrides) -> dict:
    criteria = criteria if criteria is not None else {"older_than_days": 7, "keep_newest": 0, "item_ids": None}
    return provider.scan(
        env.root,
        category,
        now=NOW,
        criteria=criteria,
        context=_context(env, **context_overrides),
    )


def _setup_live_archived(
    env: SimpleNamespace,
    session_id: str = "session-exec",
    *,
    title: str = "Archived exec",
    workspace_mtime: float = NOW - 20 * DAY,
) -> tuple[dict, Path, Path, Path]:
    workspace_root = env.data / "workspace"
    sessions_root = workspace_root / "sessions"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    _make_db(
        db_path,
        sessions=[
            _session(
                session_id,
                archived_at_ms=_ms(NOW - 30 * DAY),
                updated_at_ms=_ms(NOW - 28 * DAY),
                title=title,
            )
        ],
        runtime=[(session_id, _archived_payload())],
    )
    workspace = _make_workspace(sessions_root, session_id, mtime=workspace_mtime)
    result = provider.scan(
        env.root,
        "archived_sessions",
        now=NOW,
        criteria={"older_than_days": 0, "keep_newest": 0, "item_ids": None},
        context=_context(env),
    )
    assert result["ok"] is True
    item = _by_id(result)[f"archived-session:{session_id}"]
    assert item["eligible"] is True
    return item, workspace, sessions_root, db_path


def _stale_item(session_id: str = "session-stale") -> dict:
    return {
        "id": f"stale-session:{session_id}",
        "name": session_id,
        "source": f"workspace/chat/sessions/{session_id}",
        "sizeBytes": 0,
        "modifiedAt": NOW - 30 * DAY,
        "eligible": True,
        "protected": False,
        "reason": "stale_session_record",
        "detail": {},
        "target": {"session_id": session_id},
    }


def _patch_reparse_point(monkeypatch, target: Path) -> None:
    original = utils.is_reparse_point
    target_norm = os.path.normcase(os.path.abspath(str(target)))

    def fake(path):
        try:
            normalized = os.path.normcase(os.path.abspath(os.fspath(path)))
        except Exception:
            normalized = ""
        if normalized == target_norm:
            return True
        return original(path)

    monkeypatch.setattr(utils, "is_reparse_point", fake)


# ---------------------------------------------------------------------------
# archived_sessions
# ---------------------------------------------------------------------------


def test_archived_sessions_scan_and_quarantine_success(tmp_path):
    env = _make_env(tmp_path)
    workspace_root = env.data / "workspace"
    sessions_root = workspace_root / "sessions"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    active_id = "session-live"
    archived_id = "session-archived-old"
    payload = _archived_payload()
    debug_payload = {"trace": "sample"}
    _make_db(
        db_path,
        active_session_id=active_id,
        sessions=[
            _session(active_id, title="Live session"),
            _session(
                archived_id,
                archived_at_ms=_ms(NOW - 30 * DAY),
                updated_at_ms=_ms(NOW - 25 * DAY),
                title="Old archived session",
                agent_id="agent-acme",
            ),
        ],
        runtime=[(active_id, _archived_payload(status="active")), (archived_id, payload)],
        debug=[(archived_id, debug_payload)],
    )
    _write_agents(workspace_root, ())
    workspace = _make_workspace(
        sessions_root,
        archived_id,
        mtime=NOW - 12 * DAY,
        files={"turn_journal.jsonl": "journal-data"},
    )
    expected_size = _dir_bytes(workspace)
    expected_runtime_bytes = (
        len(_payload_text(payload).encode("utf-8"))
        + len(_payload_text(debug_payload).encode("utf-8"))
    )

    result = _scan(env, "archived_sessions")
    assert result["ok"] is True and result["error"] == ""
    assert result["policy"]
    _assert_public_no_abs_path(result, tmp_path, env.root, env.data, workspace_root)
    _assert_item_ids(result)
    assert result["summary"] == {
        "totalDirectorySessions": 2,
        "activeSessions": 1,
        "archivedDirectoryRecords": 1,
        "liveArchivedSessions": 1,
        "staleDirectoryRecords": 0,
        "hiddenArchived": 0,
        "testLikeArchived": 0,
        "protectedAgentDirectSessions": 0,
        "protectedTaskBoundSessions": 0,
        "tombstonedWorkspaces": 0,
        "workspaceBytes": expected_size,
    }
    items = _by_id(result)
    item = items[f"archived-session:{archived_id}"]
    assert item["name"] == archived_id
    assert item["source"] == f"workspace/chat/sessions/{archived_id}"
    assert item["sizeBytes"] == expected_size
    assert item["modifiedAt"] == pytest.approx(NOW - 12 * DAY)
    assert item["eligible"] is True
    assert item["protected"] is False
    assert item["reason"] == "archived_session_cleanup"
    detail = item["detail"]
    assert detail["sessionId"] == archived_id
    assert detail["title"] == "Old archived session"
    assert detail["archivedAt"] == _iso(NOW - 30 * DAY)
    assert detail["hidden"] is False
    assert detail["agentId"] == "agent-acme"
    assert detail["workspacePresent"] is True
    assert detail["workspaceBytes"] == expected_size
    assert detail["runtimeStateBytes"] == expected_runtime_bytes
    assert detail["testLike"] is False
    token = provider._safe_session_workspace_token(archived_id)
    assert item["target"] == {
        "session_id": archived_id,
        "workspace_token": token,
        "workspace_path": str(workspace),
        "sessions_root": str(sessions_root),
    }

    calls = []

    def delete_archived_session(session_id):
        calls.append(session_id)
        _write_tombstone(
            sessions_root / provider._safe_session_workspace_token(session_id),
            session_id,
        )
        return {"ok": True, "status": "deleted"}

    executed = provider.execute_item(
        env.root,
        "archived_sessions",
        item,
        now=NOW,
        context=_with_ops(env, delete_archived_session=delete_archived_session),
    )
    assert calls == [archived_id]
    assert executed["status"] == "quarantined"
    assert executed["releasedBytes"] == 0
    assert executed["quarantineBytes"] == item["sizeBytes"]
    assert executed["quarantineId"]
    assert executed["error"] == ""
    assert not workspace.exists()
    _assert_no_abs_path(executed, tmp_path, env.root, env.data, workspace_root)

    entries = [path for path in env.quarantine_root.iterdir() if path.is_dir()]
    assert len(entries) == 1
    manifest = json.loads((entries[0] / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sourceCategory"] == "archived_sessions"
    assert manifest["status"] == "quarantined"
    assert manifest["retentionDays"] == 7
    assert manifest["expiresAt"] == _iso(NOW + 7 * DAY)
    assert manifest["items"][0]["name"] == token
    assert os.path.normcase(manifest["items"][0]["originalPath"]) == os.path.normcase(
        str(workspace.absolute())
    )
    assert (entries[0] / "payload" / manifest["items"][0]["payloadName"]).is_dir()


def test_archived_sessions_hard_protections_and_summary(tmp_path):
    env = _make_env(tmp_path)
    workspace_root = env.data / "workspace"
    sessions_root = workspace_root / "sessions"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    archived_base = _ms(NOW - 30 * DAY)
    rows = [
        _session("session-mismatch", archived_at_ms=archived_base, title="Mismatch"),
        _session("session-active-bound", archived_at_ms=archived_base, title="Active bound"),
        _session("session-direct", archived_at_ms=archived_base, title="Direct"),
        _session("session-task", archived_at_ms=archived_base, title="Task bound"),
        _session("session-parent", archived_at_ms=archived_base, title="Parent"),
        _session("session-child-row", parent_session_id="session-parent", title="Child"),
        _session("session-ledger", archived_at_ms=archived_base, title="Ledger"),
        _session("session-busy", archived_at_ms=archived_base, status="running", title="Busy"),
        _session("session-unsafe", archived_at_ms=archived_base, title="Unsafe"),
        _session("session-no-time", archived_at_ms=0, updated_at_ms=0, title="No time"),
        _session(
            "session-clean",
            archived_at_ms=_ms(NOW - 30 * DAY),
            updated_at_ms=_ms(NOW - 28 * DAY),
            title="测试 连通性 smoke",
            hidden_from_index=1,
        ),
        _session("session-live", title="Live"),
    ]
    runtime = [
        (sid, _archived_payload())
        for sid in (
            "session-active-bound",
            "session-direct",
            "session-task",
            "session-parent",
            "session-ledger",
            "session-busy",
            "session-unsafe",
            "session-no-time",
            "session-clean",
        )
    ]
    runtime.append(("session-mismatch", _archived_payload(status="active")))
    _make_db(
        db_path,
        active_session_id="session-active-bound",
        sessions=rows,
        runtime=runtime,
        turns=["session-ledger"],
    )
    _write_agents(workspace_root, ["session-direct"])
    _write_task(env.runtime, "external_agents", "eat-task", "session-task")
    unsafe_path = sessions_root / provider._safe_session_workspace_token("session-unsafe")
    sessions_root.mkdir(parents=True, exist_ok=True)
    unsafe_path.write_bytes(b"not-a-directory")
    clean_workspace = _make_workspace(
        sessions_root,
        "session-clean",
        mtime=NOW - 20 * DAY,
        files={"turn_journal.jsonl": "clean journal"},
    )
    clean_size = _dir_bytes(clean_workspace)

    result = _scan(env, "archived_sessions", {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert result["ok"] is True and result["error"] == ""
    _assert_public_no_abs_path(result, tmp_path, env.root, env.data, workspace_root)
    _assert_item_ids(result)
    assert result["summary"] == {
        "totalDirectorySessions": 12,
        "activeSessions": 2,
        "archivedDirectoryRecords": 10,
        "liveArchivedSessions": 10,
        "staleDirectoryRecords": 0,
        "hiddenArchived": 1,
        "testLikeArchived": 1,
        "protectedAgentDirectSessions": 1,
        "protectedTaskBoundSessions": 1,
        "tombstonedWorkspaces": 0,
        "workspaceBytes": clean_size,
    }
    items = _by_id(result)
    assert len(items) == 10
    for session_id, reason in (
        ("session-mismatch", "archive_state_mismatch"),
        ("session-active-bound", "active_session"),
        ("session-direct", "agent_direct_session"),
        ("session-task", "task_bound_session"),
        ("session-parent", "has_child_sessions"),
        ("session-ledger", "has_ledger_rows"),
        ("session-busy", "session_busy"),
        ("session-unsafe", "unsafe_tree"),
        ("session-no-time", "modified_time_unknown"),
    ):
        item = items[f"archived-session:{session_id}"]
        assert item["protected"] is True, session_id
        assert item["eligible"] is False, session_id
        assert item["reason"] == reason, session_id
    clean = items["archived-session:session-clean"]
    assert clean["protected"] is False
    assert clean["eligible"] is True
    assert clean["reason"] == "archived_session_cleanup"
    assert clean["detail"]["testLike"] is True
    assert clean["detail"]["hidden"] is True
    assert clean["detail"]["workspacePresent"] is True
    assert clean["detail"]["workspaceBytes"] == clean_size


def test_test_like_heuristic_uses_word_boundaries_and_never_changes_eligibility(tmp_path):
    env = _make_env(tmp_path)
    workspace_root = env.data / "workspace"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    archived_ms = _ms(NOW - 30 * DAY)
    _make_db(
        db_path,
        sessions=[
            _session("session-latest", archived_at_ms=archived_ms, title="latest contest results"),
            _session("session-test", archived_at_ms=archived_ms, title="smoke test 123"),
            _session("session-chinese", archived_at_ms=archived_ms, title="连通性检查"),
        ],
        runtime=[
            ("session-latest", _archived_payload()),
            ("session-test", _archived_payload()),
            ("session-chinese", _archived_payload()),
        ],
    )
    result = _scan(env, "archived_sessions")
    assert result["ok"] is True and result["error"] == ""
    items = _by_id(result)
    latest = items["archived-session:session-latest"]
    assert latest["detail"]["testLike"] is False
    assert latest["eligible"] is True and latest["protected"] is False
    assert latest["reason"] == "archived_session_cleanup"
    test_item = items["archived-session:session-test"]
    assert test_item["detail"]["testLike"] is True
    assert test_item["eligible"] is True and test_item["protected"] is False
    assert test_item["reason"] == "archived_session_cleanup"
    chinese = items["archived-session:session-chinese"]
    assert chinese["detail"]["testLike"] is True
    assert chinese["eligible"] is True and chinese["protected"] is False
    assert chinese["reason"] == "archived_session_cleanup"
    assert result["summary"]["testLikeArchived"] == 2


def test_archived_workspace_unsafe_tree_and_scan_budget_protection(tmp_path, monkeypatch):
    env = _make_env(tmp_path)
    workspace_root = env.data / "workspace"
    sessions_root = workspace_root / "sessions"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    _make_db(
        db_path,
        sessions=[
            _session("session-reparse-ws", archived_at_ms=_ms(NOW - 30 * DAY), title="Reparse"),
            _session("session-budget-ws", archived_at_ms=_ms(NOW - 30 * DAY), title="Budget"),
        ],
        runtime=[
            ("session-reparse-ws", _archived_payload()),
            ("session-budget-ws", _archived_payload()),
        ],
    )
    reparse_ws = _make_workspace(sessions_root, "session-reparse-ws", mtime=NOW - 20 * DAY)
    budget_ws = _make_workspace(sessions_root, "session-budget-ws", mtime=NOW - 20 * DAY)
    _patch_reparse_point(monkeypatch, reparse_ws)

    original_size = utils.path_size_bytes
    budget_norm = os.path.normcase(os.path.abspath(str(budget_ws)))

    def failing_size(path, *args, **kwargs):
        if os.path.normcase(os.path.abspath(os.fspath(path))) == budget_norm:
            raise ValueError("scan_budget_exceeded")
        return original_size(path, *args, **kwargs)

    monkeypatch.setattr(utils, "path_size_bytes", failing_size)
    result = _scan(env, "archived_sessions")
    assert result["ok"] is True and result["error"] == ""
    items = _by_id(result)
    reparse_item = items["archived-session:session-reparse-ws"]
    assert reparse_item["protected"] is True and reparse_item["eligible"] is False
    assert reparse_item["reason"] == "unsafe_tree"
    assert reparse_item["detail"]["workspacePresent"] is True
    budget_item = items["archived-session:session-budget-ws"]
    assert budget_item["protected"] is True and budget_item["eligible"] is False
    assert budget_item["reason"] == "scan_budget_exceeded"
    assert budget_item["sizeBytes"] == 0
    assert result["summary"]["workspaceBytes"] == 0


# ---------------------------------------------------------------------------
# stale_session_records
# ---------------------------------------------------------------------------


def test_stale_session_records_scan_and_protections(tmp_path):
    env = _make_env(tmp_path)
    workspace_root = env.data / "workspace"
    sessions_root = workspace_root / "sessions"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    archived_base = _ms(NOW - 30 * DAY)
    sessions = [
        _session(
            "stale-plain",
            archived_at_ms=_ms(NOW - 30 * DAY),
            updated_at_ms=_ms(NOW - 29 * DAY),
            title="测试 record",
            hidden_from_index=1,
        ),
        _session(
            "stale-tombstoned",
            archived_at_ms=_ms(NOW - 32 * DAY),
            updated_at_ms=_ms(NOW - 31 * DAY),
            title="Tombstoned",
        ),
        _session(
            "stale-activity",
            archived_at_ms=_ms(NOW - 34 * DAY),
            title="Workspace activity",
        ),
        _session(
            "stale-mismatch",
            archived_at_ms=_ms(NOW - 35 * DAY),
            title="Mismatch tombstone",
        ),
        _session("stale-active", archived_at_ms=_ms(NOW - 36 * DAY), title="Active"),
        _session("stale-direct", archived_at_ms=_ms(NOW - 37 * DAY), title="Direct"),
        _session("stale-task", archived_at_ms=_ms(NOW - 38 * DAY), title="Task"),
        _session("stale-parent", archived_at_ms=_ms(NOW - 39 * DAY), title="Parent"),
        _session("stale-child-row", parent_session_id="stale-parent", title="Child"),
        _session("stale-ledger", archived_at_ms=_ms(NOW - 40 * DAY), title="Ledger"),
        _session(
            "stale-busy",
            archived_at_ms=_ms(NOW - 41 * DAY),
            status="queued",
            title="Busy",
        ),
        _session("stale-notime", archived_at_ms=0, updated_at_ms=0, title="No time"),
        _session("bad id!", archived_at_ms=archived_base, title="Invalid id"),
    ]
    _make_db(
        db_path,
        active_session_id="stale-active",
        sessions=sessions,
        debug=[("stale-plain", {"debug": "snapshot"})],
        edges=[("edge-source", "stale-ledger")],
    )
    _write_agents(workspace_root, ["stale-direct"])
    _write_task(env.runtime, "external_agents", "eat-stale", "stale-task")
    tombstoned_ws = _make_workspace(
        sessions_root,
        "stale-tombstoned",
        mtime=NOW - 20 * DAY,
        files={"turn_journal.jsonl": "tombstoned journal"},
        tombstone_sid="stale-tombstoned",
    )
    activity_ws = _make_workspace(
        sessions_root,
        "stale-activity",
        mtime=NOW - 18 * DAY,
        files={"turn_journal.jsonl": "still active"},
    )
    mismatch_ws = _make_workspace(
        sessions_root,
        "stale-mismatch",
        mtime=NOW - 17 * DAY,
        files={"turn_journal.jsonl": "other session"},
        tombstone_sid="other-session",
    )
    expected_workspace_bytes = _dir_bytes(tombstoned_ws) + _dir_bytes(activity_ws) + _dir_bytes(mismatch_ws)

    result = _scan(env, "stale_session_records")
    assert result["ok"] is True and result["error"] == ""
    _assert_public_no_abs_path(result, tmp_path, env.root, env.data, workspace_root)
    _assert_item_ids(result)
    assert result["summary"] == {
        "totalDirectorySessions": 12,
        "activeSessions": 1,
        "archivedDirectoryRecords": 11,
        "liveArchivedSessions": 0,
        "staleDirectoryRecords": 11,
        "hiddenArchived": 1,
        "testLikeArchived": 1,
        "protectedAgentDirectSessions": 1,
        "protectedTaskBoundSessions": 1,
        "tombstonedWorkspaces": 1,
        "workspaceBytes": expected_workspace_bytes,
    }
    items = _by_id(result)
    assert "stale-session:bad id!" not in items
    assert len(items) == 11
    plain = items["stale-session:stale-plain"]
    assert plain["eligible"] is True and plain["protected"] is False
    assert plain["reason"] == "stale_session_record"
    assert plain["sizeBytes"] == 0
    assert plain["modifiedAt"] == pytest.approx(NOW - 30 * DAY)
    assert plain["source"] == "workspace/chat/sessions/stale-plain"
    assert plain["target"] == {"session_id": "stale-plain"}
    assert plain["detail"] == {
        "sessionId": "stale-plain",
        "title": "测试 record",
        "archivedAt": _iso(NOW - 30 * DAY),
        "hidden": True,
        "agentId": "agent-1",
        "workspaceTombstoned": False,
        "hasDebugSnapshot": True,
        "testLike": True,
    }
    tombstoned = items["stale-session:stale-tombstoned"]
    assert tombstoned["eligible"] is True and tombstoned["protected"] is False
    assert tombstoned["reason"] == "stale_session_record"
    assert tombstoned["sizeBytes"] == 0
    assert tombstoned["modifiedAt"] == pytest.approx(NOW - 32 * DAY)
    assert tombstoned["detail"]["workspaceTombstoned"] is True
    assert tombstoned["detail"]["hasDebugSnapshot"] is False
    for session_id, reason in (
        ("stale-activity", "workspace_activity"),
        ("stale-mismatch", "workspace_activity"),
        ("stale-active", "active_session"),
        ("stale-direct", "agent_direct_session"),
        ("stale-task", "task_bound_session"),
        ("stale-parent", "has_child_sessions"),
        ("stale-ledger", "has_ledger_rows"),
        ("stale-busy", "session_busy"),
        ("stale-notime", "modified_time_unknown"),
    ):
        item = items[f"stale-session:{session_id}"]
        assert item["protected"] is True, session_id
        assert item["eligible"] is False, session_id
        assert item["reason"] == reason, session_id
        assert item["sizeBytes"] == 0
    assert items["stale-session:stale-activity"]["detail"]["workspaceTombstoned"] is False
    assert items["stale-session:stale-mismatch"]["detail"]["workspaceTombstoned"] is False


def test_stale_session_record_execute_purged_and_preserves_workspace(tmp_path):
    env = _make_env(tmp_path)
    workspace_root = env.data / "workspace"
    sessions_root = workspace_root / "sessions"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    _make_db(
        db_path,
        sessions=[
            _session(
                "stale-target",
                archived_at_ms=_ms(NOW - 30 * DAY),
                updated_at_ms=_ms(NOW - 29 * DAY),
                title="Stale target",
            )
        ],
    )
    workspace = _make_workspace(
        sessions_root,
        "stale-target",
        mtime=NOW - 20 * DAY,
        files={"turn_journal.jsonl": "must survive"},
        tombstone_sid="stale-target",
    )
    before_db = db_path.read_bytes()
    result = _scan(env, "stale_session_records")
    item = _by_id(result)["stale-session:stale-target"]
    assert item["eligible"] is True

    calls = []

    def purge_retired_session_record(session_id):
        calls.append(session_id)
        return {"ok": True, "status": "purged"}

    executed = provider.execute_item(
        env.root,
        "stale_session_records",
        item,
        now=NOW,
        context=_with_ops(env, purge_retired_session_record=purge_retired_session_record),
    )
    assert calls == ["stale-target"]
    assert executed == {
        "status": "deleted",
        "releasedBytes": 0,
        "quarantineBytes": 0,
        "quarantineId": "",
        "error": "",
        "detail": "",
    }
    assert workspace.exists()
    assert (workspace / "turn_journal.jsonl").read_text(encoding="utf-8") == "must survive"
    assert db_path.read_bytes() == before_db
    assert not env.quarantine_root.exists()


# ---------------------------------------------------------------------------
# Retention and item filters
# ---------------------------------------------------------------------------


def test_retention_keep_newest_age_and_item_ids_whitelist(tmp_path):
    env = _make_env(tmp_path)
    workspace_root = env.data / "workspace"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    rows = [
        _session("s-new", archived_at_ms=_ms(NOW - 1 * DAY), updated_at_ms=_ms(NOW - 1 * DAY)),
        _session("s-new2", archived_at_ms=_ms(NOW - 2 * DAY), updated_at_ms=_ms(NOW - 2 * DAY)),
        _session("s-old1", archived_at_ms=_ms(NOW - 10 * DAY), updated_at_ms=_ms(NOW - 10 * DAY)),
        _session("s-old2", archived_at_ms=_ms(NOW - 20 * DAY), updated_at_ms=_ms(NOW - 20 * DAY)),
        _session("s-old3", archived_at_ms=_ms(NOW - 30 * DAY), updated_at_ms=_ms(NOW - 30 * DAY)),
        _session("s-direct", archived_at_ms=_ms(NOW - 40 * DAY), updated_at_ms=_ms(NOW - 40 * DAY)),
    ]
    _make_db(db_path, sessions=rows)
    _write_agents(workspace_root, ["s-direct"])

    kept = provider.scan(
        env.root,
        "stale_session_records",
        now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 2, "item_ids": None},
        context=_context(env),
    )
    items = _by_id(kept)
    assert kept["ok"] is True
    assert items["stale-session:s-new"]["reason"] == "keep_newest"
    assert items["stale-session:s-new"]["protected"] is True
    assert items["stale-session:s-new"]["eligible"] is False
    assert items["stale-session:s-new2"]["reason"] == "keep_newest"
    assert items["stale-session:s-new2"]["protected"] is True
    for session_id in ("s-old1", "s-old2", "s-old3"):
        assert items[f"stale-session:{session_id}"]["eligible"] is True
        assert items[f"stale-session:{session_id}"]["protected"] is False
        assert items[f"stale-session:{session_id}"]["reason"] == "stale_session_record"
    assert items["stale-session:s-direct"]["protected"] is True
    assert items["stale-session:s-direct"]["reason"] == "agent_direct_session"

    recent = provider.scan(
        env.root,
        "stale_session_records",
        now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context=_context(env),
    )
    recent_items = _by_id(recent)
    for session_id in ("s-new", "s-new2"):
        assert recent_items[f"stale-session:{session_id}"]["protected"] is True
        assert recent_items[f"stale-session:{session_id}"]["eligible"] is False
        assert recent_items[f"stale-session:{session_id}"]["reason"] == "too_recent"
    for session_id in ("s-old1", "s-old2", "s-old3"):
        assert recent_items[f"stale-session:{session_id}"]["eligible"] is True

    selected = provider.scan(
        env.root,
        "stale_session_records",
        now=NOW,
        criteria={
            "older_than_days": 7,
            "keep_newest": 2,
            "item_ids": [
                "stale-session:s-new2",
                "stale-session:s-old1",
                "stale-session:s-old3",
                "stale-session:s-direct",
            ],
        },
        context=_context(env),
    )
    selected_items = _by_id(selected)
    assert selected_items["stale-session:s-new"]["protected"] is False
    assert selected_items["stale-session:s-new"]["eligible"] is False
    assert selected_items["stale-session:s-new"]["reason"] == "not_selected"
    assert selected_items["stale-session:s-new2"]["protected"] is True
    assert selected_items["stale-session:s-new2"]["eligible"] is False
    assert selected_items["stale-session:s-new2"]["reason"] == "keep_newest"
    assert selected_items["stale-session:s-old1"]["eligible"] is True
    assert selected_items["stale-session:s-old2"]["protected"] is False
    assert selected_items["stale-session:s-old2"]["eligible"] is False
    assert selected_items["stale-session:s-old2"]["reason"] == "not_selected"
    assert selected_items["stale-session:s-old3"]["eligible"] is True
    assert selected_items["stale-session:s-direct"]["protected"] is True
    assert selected_items["stale-session:s-direct"]["reason"] == "agent_direct_session"

    whitelist_age = provider.scan(
        env.root,
        "stale_session_records",
        now=NOW,
        criteria={
            "older_than_days": 7,
            "keep_newest": 0,
            "item_ids": ["stale-session:s-new", "stale-session:s-old1"],
        },
        context=_context(env),
    )
    whitelist_items = _by_id(whitelist_age)
    assert whitelist_items["stale-session:s-new"]["protected"] is True
    assert whitelist_items["stale-session:s-new"]["eligible"] is False
    assert whitelist_items["stale-session:s-new"]["reason"] == "too_recent"
    assert whitelist_items["stale-session:s-old1"]["eligible"] is True
    assert whitelist_items["stale-session:s-old2"]["reason"] == "not_selected"
    assert whitelist_items["stale-session:s-old2"]["protected"] is False
    assert whitelist_items["stale-session:s-new2"]["reason"] == "not_selected"
    assert whitelist_items["stale-session:s-direct"]["protected"] is True
    assert whitelist_items["stale-session:s-direct"]["eligible"] is False
    assert whitelist_items["stale-session:s-direct"]["reason"] == "agent_direct_session"


# ---------------------------------------------------------------------------
# Execute mapping and validation
# ---------------------------------------------------------------------------


def test_archived_execute_native_refusals_and_failures(tmp_path):
    env = _make_env(tmp_path)
    item, workspace, _sessions_root, _db_path = _setup_live_archived(env)

    missing = provider.execute_item(
        env.root, "archived_sessions", item, now=NOW, context=_context(env)
    )
    assert missing["status"] == "failed"
    assert missing["error"] == "native_project_operation_unavailable"
    not_dict = provider.execute_item(
        env.root, "archived_sessions", item, now=NOW, context=_context(env, project_ops=[])
    )
    assert not_dict["status"] == "failed"
    assert not_dict["error"] == "native_project_operation_unavailable"
    not_callable = provider.execute_item(
        env.root,
        "archived_sessions",
        item,
        now=NOW,
        context=_with_ops(env, delete_archived_session="not-callable"),
    )
    assert not_callable["status"] == "failed"
    assert not_callable["error"] == "native_project_operation_unavailable"

    def run_with(result=None, *, raises=False):
        def operation(_session_id):
            if raises:
                raise RuntimeError("simulated native failure")
            return result

        return provider.execute_item(
            env.root,
            "archived_sessions",
            item,
            now=NOW,
            context=_with_ops(env, delete_archived_session=operation),
        )

    refused = run_with({"ok": True, "status": "busy", "reason": "resource_busy"})
    assert refused["status"] == "skipped"
    assert refused["error"] == "resource_busy"
    assert refused["detail"] == "busy"
    refused = run_with({"ok": True, "status": "not_archived", "reason": "Bad Reason!"})
    assert refused["status"] == "skipped"
    assert refused["error"] == "native_operation_refused"
    assert refused["detail"] == "not_archived"
    refused = run_with({"ok": True, "status": "not_found"})
    assert refused["status"] == "skipped"
    assert refused["error"] == "native_operation_refused"
    refused = run_with({"ok": True, "status": "blocked", "reason": "agent_direct_session"})
    assert refused["status"] == "skipped"
    assert refused["error"] == "agent_direct_session"
    assert refused["detail"] == "blocked"

    failed = run_with({"ok": False, "error": "session_busy"})
    assert failed["status"] == "failed"
    assert failed["error"] == "session_busy"
    failed = run_with({"ok": False, "error": "Bad Error!"})
    assert failed["status"] == "failed"
    assert failed["error"] == "native_operation_failed"
    failed = run_with({"ok": False})
    assert failed["status"] == "failed"
    assert failed["error"] == "native_operation_failed"
    failed = run_with(["not", "a", "dict"])
    assert failed["status"] == "failed"
    assert failed["error"] == "native_operation_result_invalid"
    failed = run_with({"ok": True, "status": "weird"})
    assert failed["status"] == "failed"
    assert failed["error"] == "native_operation_result_invalid"
    raised = run_with(raises=True)
    assert raised["status"] == "failed"
    assert raised["error"] == "native_operation_failed"

    assert workspace.exists()
    assert not (workspace / ".session_deleted").exists()
    assert not env.quarantine_root.exists()


def test_archived_execute_tombstone_and_unsafe_workspace_failures(tmp_path, monkeypatch):
    env = _make_env(tmp_path)
    item, workspace, _sessions_root, _db_path = _setup_live_archived(env)

    def deleted_without_tombstone(_session_id):
        return {"ok": True, "status": "deleted"}

    context = _with_ops(env, delete_archived_session=deleted_without_tombstone)
    missing_tombstone = provider.execute_item(
        env.root, "archived_sessions", item, now=NOW, context=context
    )
    assert missing_tombstone["status"] == "failed"
    assert missing_tombstone["error"] == "workspace_not_marked_deleted"
    assert "session_deleted_workspace_not_quarantined" in missing_tombstone["detail"]
    assert workspace.exists()
    assert not env.quarantine_root.exists()

    _write_tombstone(workspace, "different-session")
    mismatched = provider.execute_item(
        env.root, "archived_sessions", item, now=NOW, context=context
    )
    assert mismatched["status"] == "failed"
    assert mismatched["error"] == "workspace_not_marked_deleted"
    assert "session_deleted_workspace_not_quarantined" in mismatched["detail"]
    assert workspace.exists()

    shutil.rmtree(workspace)
    workspace.write_bytes(b"not-a-directory")
    not_dir = provider.execute_item(
        env.root, "archived_sessions", item, now=NOW, context=context
    )
    assert not_dir["status"] == "failed"
    assert not_dir["error"] == "unsafe_tree"
    assert "session_deleted_workspace_not_quarantined" in not_dir["detail"]
    assert workspace.read_bytes() == b"not-a-directory"

    fresh_env = _make_env(tmp_path / "reparse")
    fresh_item, fresh_ws, _root, _db = _setup_live_archived(fresh_env)
    _write_tombstone(fresh_ws, "session-exec")
    _patch_reparse_point(monkeypatch, fresh_ws)
    reparse_result = provider.execute_item(
        fresh_env.root,
        "archived_sessions",
        fresh_item,
        now=NOW,
        context=_with_ops(
            fresh_env,
            delete_archived_session=lambda _sid: {"ok": True, "status": "deleted"},
        ),
    )
    assert reparse_result["status"] == "failed"
    assert reparse_result["error"] == "unsafe_tree"
    assert fresh_ws.exists()


def test_archived_execute_missing_workspace_and_quarantine_unavailable(tmp_path):
    env = _make_env(tmp_path)
    item, workspace, _sessions_root, _db_path = _setup_live_archived(env)
    shutil.rmtree(workspace)

    deleted_missing_ctx = _with_ops(
        env, delete_archived_session=lambda _sid: {"ok": True, "status": "deleted"}
    )
    deleted_missing_ctx["quarantine_root"] = None
    result = provider.execute_item(
        env.root, "archived_sessions", item, now=NOW, context=deleted_missing_ctx
    )
    assert result == {
        "status": "quarantined",
        "releasedBytes": 0,
        "quarantineBytes": 0,
        "quarantineId": "",
        "error": "",
        "detail": "",
    }

    env2 = _make_env(tmp_path / "already-deleted")
    item2, workspace2, _root2, _db2 = _setup_live_archived(env2)
    shutil.rmtree(workspace2)
    result2 = provider.execute_item(
        env2.root,
        "archived_sessions",
        item2,
        now=NOW,
        context=_with_ops(
            env2, delete_archived_session=lambda _sid: {"ok": True, "status": "already_deleted"}
        ),
    )
    assert result2["status"] == "skipped"
    assert result2["error"] == "already_deleted"
    assert result2["detail"] == "already_deleted"

    env3 = _make_env(tmp_path / "no-quarantine")
    item3, workspace3, _root3, _db3 = _setup_live_archived(env3)

    def write_tombstone_delete(session_id):
        _write_tombstone(workspace3, session_id)
        return {"ok": True, "status": "deleted"}

    context3 = _with_ops(env3, delete_archived_session=write_tombstone_delete)
    context3["quarantine_root"] = ""
    result3 = provider.execute_item(
        env3.root, "archived_sessions", item3, now=NOW, context=context3
    )
    assert result3["status"] == "failed"
    assert result3["error"] == "quarantine_unavailable"
    assert workspace3.exists()
    assert (workspace3 / ".session_deleted").exists()


def test_archived_execute_already_deleted_workspace_present_quarantines(tmp_path):
    env = _make_env(tmp_path)
    item, workspace, _sessions_root, _db_path = _setup_live_archived(env)
    _write_tombstone(workspace, "session-exec")

    result = provider.execute_item(
        env.root,
        "archived_sessions",
        item,
        now=NOW,
        context=_with_ops(
            env,
            delete_archived_session=lambda _sid: {"ok": True, "status": "already_deleted"},
        ),
    )
    assert result["status"] == "quarantined"
    assert result["quarantineBytes"] == item["sizeBytes"]
    assert result["quarantineId"]
    assert result["releasedBytes"] == 0
    assert not workspace.exists()
    entries = [path for path in env.quarantine_root.iterdir() if path.is_dir()]
    assert len(entries) == 1


def test_archived_execute_target_validation_and_protected_item(tmp_path):
    env = _make_env(tmp_path)
    item, workspace, _sessions_root, _db_path = _setup_live_archived(env)
    calls = []

    def record_delete(session_id):
        calls.append(session_id)
        return {"ok": True, "status": "busy", "reason": "busy"}

    context = _with_ops(env, delete_archived_session=record_delete)

    protected = copy.deepcopy(item)
    protected["protected"] = True
    protected["eligible"] = False
    protected["reason"] = "agent_direct_session"
    result = provider.execute_item(
        env.root, "archived_sessions", protected, now=NOW, context=context
    )
    assert result["status"] == "skipped"
    assert result["error"] == "agent_direct_session"

    not_eligible = copy.deepcopy(item)
    not_eligible["eligible"] = False
    not_eligible["reason"] = "keep_newest"
    result = provider.execute_item(
        env.root, "archived_sessions", not_eligible, now=NOW, context=context
    )
    assert result["status"] == "skipped"
    assert result["error"] == "keep_newest"

    for mutate in (
        lambda forged: forged["target"].__setitem__("workspace_path", str(env.root / "evil")),
        lambda forged: forged["target"].__setitem__("workspace_token", "wrong-token"),
        lambda forged: forged["target"].__setitem__("sessions_root", str(env.root / "sessions")),
        lambda forged: forged["target"].__setitem__("session_id", "bad id!"),
        lambda forged: forged.__setitem__("id", "archived-session:other-session"),
    ):
        forged = copy.deepcopy(item)
        mutate(forged)
        result = provider.execute_item(
            env.root, "archived_sessions", forged, now=NOW, context=context
        )
        assert result["status"] == "skipped"
        assert result["error"] == "invalid_target"
    assert calls == []
    assert workspace.exists()
    assert not env.quarantine_root.exists()


def test_archived_execute_quarantine_error_is_sanitized(tmp_path, monkeypatch):
    env = _make_env(tmp_path)
    item, workspace, _sessions_root, _db_path = _setup_live_archived(env)

    def write_tombstone_delete(session_id):
        _write_tombstone(workspace, session_id)
        return {"ok": True, "status": "deleted"}

    def failing_quarantine(**_kwargs):
        raise ValueError("quarantine_cross_device")

    monkeypatch.setattr(utils, "quarantine_paths", failing_quarantine)
    result = provider.execute_item(
        env.root,
        "archived_sessions",
        item,
        now=NOW,
        context=_with_ops(env, delete_archived_session=write_tombstone_delete),
    )
    assert result["status"] == "failed"
    assert result["error"] == "quarantine_cross_device"
    assert workspace.exists()


def test_stale_execute_status_mapping_and_failures(tmp_path):
    env = _make_env(tmp_path)
    item = _stale_item("session-stale")

    missing = provider.execute_item(
        env.root, "stale_session_records", item, now=NOW, context=_context(env)
    )
    assert missing["status"] == "failed"
    assert missing["error"] == "native_project_operation_unavailable"
    bad_ops = provider.execute_item(
        env.root, "stale_session_records", item, now=NOW, context=_context(env, project_ops=[])
    )
    assert bad_ops["status"] == "failed"
    assert bad_ops["error"] == "native_project_operation_unavailable"
    non_callable = provider.execute_item(
        env.root,
        "stale_session_records",
        item,
        now=NOW,
        context=_with_ops(env, purge_retired_session_record="nope"),
    )
    assert non_callable["status"] == "failed"
    assert non_callable["error"] == "native_project_operation_unavailable"

    def run_with(result=None, *, raises=False):
        def operation(_session_id):
            if raises:
                raise RuntimeError("simulated purge failure")
            return result

        return provider.execute_item(
            env.root,
            "stale_session_records",
            item,
            now=NOW,
            context=_with_ops(env, purge_retired_session_record=operation),
        )

    for status in ("purged", "already_missing"):
        result = run_with({"ok": True, "status": status})
        assert result == {
            "status": "deleted",
            "releasedBytes": 0,
            "quarantineBytes": 0,
            "quarantineId": "",
            "error": "",
            "detail": "",
        }

    for status in ("blocked", "not_found", "not_archived", "busy"):
        with_reason = run_with({"ok": True, "status": status, "reason": "some_reason"})
        assert with_reason["status"] == "skipped"
        assert with_reason["error"] == "some_reason"
        assert with_reason["detail"] == status
        without_reason = run_with({"ok": True, "status": status})
        assert without_reason["status"] == "skipped"
        assert without_reason["error"] == status
        assert without_reason["detail"] == status
        unsafe_reason = run_with({"ok": True, "status": status, "reason": "Bad Reason!"})
        assert unsafe_reason["status"] == "skipped"
        assert unsafe_reason["error"] == status

    failed = run_with({"ok": False, "error": "session_busy"})
    assert failed["status"] == "failed"
    assert failed["error"] == "session_busy"
    failed = run_with({"ok": False, "error": "Bad Error!"})
    assert failed["status"] == "failed"
    assert failed["error"] == "native_operation_failed"
    failed = run_with(["not", "a", "dict"])
    assert failed["status"] == "failed"
    assert failed["error"] == "native_operation_result_invalid"
    failed = run_with({"ok": True, "status": "deleted"})
    assert failed["status"] == "failed"
    assert failed["error"] == "native_operation_result_invalid"
    failed = run_with(raises=True)
    assert failed["status"] == "failed"
    assert failed["error"] == "native_operation_failed"

    protected = copy.deepcopy(item)
    protected["protected"] = True
    protected["eligible"] = False
    protected["reason"] = "task_bound_session"
    result = provider.execute_item(
        env.root, "stale_session_records", protected, now=NOW, context=_context(env)
    )
    assert result["status"] == "skipped"
    assert result["error"] == "task_bound_session"

    not_eligible = copy.deepcopy(item)
    not_eligible["eligible"] = False
    not_eligible["reason"] = "keep_newest"
    result = provider.execute_item(
        env.root, "stale_session_records", not_eligible, now=NOW, context=_context(env)
    )
    assert result["status"] == "skipped"
    assert result["error"] == "keep_newest"

    invalid_target = copy.deepcopy(item)
    invalid_target["target"] = {"session_id": "bad id!"}
    result = provider.execute_item(
        env.root, "stale_session_records", invalid_target, now=NOW, context=_context(env)
    )
    assert result["status"] == "skipped"
    assert result["error"] == "invalid_target"


# ---------------------------------------------------------------------------
# Fail-closed storage, registries and tasks
# ---------------------------------------------------------------------------


def test_scan_failure_codes(tmp_path):
    env = _make_env(tmp_path / "unknown")
    unknown = provider.scan(env.root, "other_category", now=NOW, criteria={}, context=_context(env))
    assert unknown["ok"] is False and unknown["error"] == "unknown_category"
    assert unknown["items"] == [] and unknown["summary"] == {}

    env_data = _make_env(tmp_path / "no-data")
    no_data = provider.scan(
        env_data.root,
        "archived_sessions",
        now=NOW,
        criteria={},
        context=_context(env_data, data=None),
    )
    assert no_data["ok"] is False and no_data["error"] == "storage_unavailable"
    assert no_data["items"] == [] and no_data["summary"] == {}
    blank_data = provider.scan(
        env_data.root,
        "archived_sessions",
        now=NOW,
        criteria={},
        context=_context(env_data, data="   "),
    )
    assert blank_data["ok"] is False and blank_data["error"] == "storage_unavailable"

    env_missing = _make_env(tmp_path / "missing-db")
    missing = provider.scan(
        env_missing.root, "archived_sessions", now=NOW, criteria={}, context=_context(env_missing)
    )
    assert missing["ok"] is False and missing["error"] == "session_store_missing"
    assert missing["items"] == [] and missing["summary"] == {}

    env_corrupt = _make_env(tmp_path / "corrupt-db")
    corrupt_db = env_corrupt.data / "workspace" / "chat" / "conversations.sqlite3"
    corrupt_db.parent.mkdir(parents=True, exist_ok=True)
    corrupt_db.write_bytes(b"not a sqlite database")
    corrupt = provider.scan(
        env_corrupt.root, "archived_sessions", now=NOW, criteria={}, context=_context(env_corrupt)
    )
    assert corrupt["ok"] is False and corrupt["error"] == "session_store_unreadable"
    assert corrupt["items"] == [] and corrupt["summary"] == {}

    env_table = _make_env(tmp_path / "missing-table")
    table_db = env_table.data / "workspace" / "chat" / "conversations.sqlite3"
    _make_db(table_db)
    connection = sqlite3.connect(str(table_db))
    try:
        connection.execute("DROP TABLE session_edges")
        connection.commit()
    finally:
        connection.close()
    table_missing = provider.scan(
        env_table.root, "archived_sessions", now=NOW, criteria={}, context=_context(env_table)
    )
    assert table_missing["ok"] is False
    assert table_missing["error"] == "session_store_unreadable"

    env_column = _make_env(tmp_path / "missing-column")
    column_db = env_column.data / "workspace" / "chat" / "conversations.sqlite3"
    column_db.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(column_db))
    try:
        connection.executescript(
            "CREATE TABLE sessions (session_id TEXT PRIMARY KEY, archived_at_ms INTEGER);"
        )
        connection.commit()
    finally:
        connection.close()
    column_missing = provider.scan(
        env_column.root, "archived_sessions", now=NOW, criteria={}, context=_context(env_column)
    )
    assert column_missing["ok"] is False
    assert column_missing["error"] == "session_store_unreadable"

    env_agents = _make_env(tmp_path / "bad-agents")
    agents_db = env_agents.data / "workspace" / "chat" / "conversations.sqlite3"
    _make_db(agents_db)
    agents_path = env_agents.data / "workspace" / "agents" / "agents.json"
    agents_path.parent.mkdir(parents=True, exist_ok=True)
    agents_path.write_text("{broken", encoding="utf-8")
    bad_agents = provider.scan(
        env_agents.root, "archived_sessions", now=NOW, criteria={}, context=_context(env_agents)
    )
    assert bad_agents["ok"] is False and bad_agents["error"] == "agent_registry_unreadable"
    assert bad_agents["items"] == [] and bad_agents["summary"] == {}

    env_tasks = _make_env(tmp_path / "bad-tasks")
    tasks_db = env_tasks.data / "workspace" / "chat" / "conversations.sqlite3"
    _make_db(tasks_db)
    task_path = env_tasks.runtime / "external_agents" / "tasks" / "eat-broken.json"
    task_path.parent.mkdir(parents=True, exist_ok=True)
    task_path.write_text("{broken", encoding="utf-8")
    bad_tasks = provider.scan(
        env_tasks.root, "archived_sessions", now=NOW, criteria={}, context=_context(env_tasks)
    )
    assert bad_tasks["ok"] is False and bad_tasks["error"] == "task_store_unreadable"
    assert bad_tasks["items"] == [] and bad_tasks["summary"] == {}


def test_missing_agents_file_is_treated_as_no_binding(tmp_path):
    env = _make_env(tmp_path)
    workspace_root = env.data / "workspace"
    sessions_root = workspace_root / "sessions"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    _make_db(
        db_path,
        sessions=[
            _session(
                "session-no-agents",
                archived_at_ms=_ms(NOW - 30 * DAY),
                updated_at_ms=_ms(NOW - 29 * DAY),
            )
        ],
        runtime=[("session-no-agents", _archived_payload())],
    )
    _make_workspace(sessions_root, "session-no-agents", mtime=NOW - 20 * DAY)
    (workspace_root / "agents").mkdir(parents=True, exist_ok=True)
    assert not (workspace_root / "agents" / "agents.json").exists()

    result = _scan(env, "archived_sessions")
    assert result["ok"] is True and result["error"] == ""
    item = _by_id(result)["archived-session:session-no-agents"]
    assert item["eligible"] is True
    assert item["protected"] is False


# ---------------------------------------------------------------------------
# Legacy project-local root
# ---------------------------------------------------------------------------


def test_legacy_root_scan_and_quarantine(tmp_path):
    env = _make_env(tmp_path)
    governed_db = env.data / "workspace" / "chat" / "conversations.sqlite3"
    _make_db(governed_db)
    legacy_workspace_root = env.root / "workspace"
    legacy_sessions_root = legacy_workspace_root / "sessions"
    legacy_db = legacy_workspace_root / "chat" / "conversations.sqlite3"
    legacy_id = "legacy-archived"
    _make_db(
        legacy_db,
        sessions=[
            _session(
                legacy_id,
                archived_at_ms=_ms(NOW - 30 * DAY),
                updated_at_ms=_ms(NOW - 28 * DAY),
                title="Legacy archived",
            )
        ],
        runtime=[(legacy_id, _archived_payload())],
    )
    _write_agents(legacy_workspace_root, ())
    workspace = _make_workspace(legacy_sessions_root, legacy_id, mtime=NOW - 20 * DAY)
    size = _dir_bytes(workspace)

    result = _scan(env, "archived_sessions")
    assert result["ok"] is True and result["error"] == ""
    _assert_public_no_abs_path(result, tmp_path, env.root, env.data, legacy_workspace_root)
    item = _by_id(result)[f"archived-session:{legacy_id}"]
    assert item["source"] == f"project-workspace/chat/sessions/{legacy_id}"
    assert item["eligible"] is True
    assert item["sizeBytes"] == size
    assert item["target"]["sessions_root"] == str(legacy_sessions_root)
    assert item["target"]["workspace_path"] == str(workspace)

    def delete_archived_session(session_id):
        _write_tombstone(
            legacy_sessions_root / provider._safe_session_workspace_token(session_id),
            session_id,
        )
        return {"ok": True, "status": "deleted"}

    executed = provider.execute_item(
        env.root,
        "archived_sessions",
        item,
        now=NOW,
        context=_with_ops(env, delete_archived_session=delete_archived_session),
    )
    assert executed["status"] == "quarantined"
    assert executed["quarantineBytes"] == size
    assert not workspace.exists()
    entries = [path for path in env.quarantine_root.iterdir() if path.is_dir()]
    assert len(entries) == 1
    manifest = json.loads((entries[0] / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sourceCategory"] == "archived_sessions"


def test_legacy_root_degrades_without_failing_governed(tmp_path):
    env = _make_env(tmp_path)
    workspace_root = env.data / "workspace"
    sessions_root = workspace_root / "sessions"
    db_path = workspace_root / "chat" / "conversations.sqlite3"
    _make_db(
        db_path,
        sessions=[
            _session(
                "governed-live",
                archived_at_ms=_ms(NOW - 30 * DAY),
                updated_at_ms=_ms(NOW - 28 * DAY),
            )
        ],
        runtime=[("governed-live", _archived_payload())],
    )
    _make_workspace(sessions_root, "governed-live", mtime=NOW - 20 * DAY)

    legacy_workspace_root = env.root / "workspace"
    legacy_sessions_root = legacy_workspace_root / "sessions"
    legacy_db = legacy_workspace_root / "chat" / "conversations.sqlite3"
    _make_db(
        legacy_db,
        sessions=[
            _session(
                "legacy-live",
                archived_at_ms=_ms(NOW - 30 * DAY),
                updated_at_ms=_ms(NOW - 28 * DAY),
            )
        ],
        runtime=[("legacy-live", _archived_payload())],
    )
    _make_workspace(legacy_sessions_root, "legacy-live", mtime=NOW - 20 * DAY)
    agents_path = legacy_workspace_root / "agents" / "agents.json"
    agents_path.parent.mkdir(parents=True, exist_ok=True)
    agents_path.write_text("{broken", encoding="utf-8")

    result = _scan(env, "archived_sessions")
    assert result["ok"] is True and result["error"] == ""
    assert "legacy" in result["policy"]
    _assert_public_no_abs_path(result, tmp_path, env.root, env.data, workspace_root)
    items = _by_id(result)
    assert items["archived-session:governed-live"]["eligible"] is True
    legacy = items["archived-session:legacy-live"]
    assert legacy["protected"] is True
    assert legacy["eligible"] is False
    assert legacy["reason"] == "agent_registry_unreadable"
    assert result["summary"]["liveArchivedSessions"] == 2

    env_missing = _make_env(tmp_path / "legacy-missing-db")
    governed_missing_db = env_missing.data / "workspace" / "chat" / "conversations.sqlite3"
    _make_db(
        governed_missing_db,
        sessions=[
            _session(
                "governed-only",
                archived_at_ms=_ms(NOW - 30 * DAY),
                updated_at_ms=_ms(NOW - 28 * DAY),
            )
        ],
        runtime=[("governed-only", _archived_payload())],
    )
    _make_workspace(
        env_missing.data / "workspace" / "sessions",
        "governed-only",
        mtime=NOW - 20 * DAY,
    )
    (env_missing.root / "workspace" / "sessions").mkdir(parents=True, exist_ok=True)
    missing_legacy = _scan(env_missing, "archived_sessions")
    assert missing_legacy["ok"] is True and missing_legacy["error"] == ""
    assert "legacy" in missing_legacy["policy"]
    items_missing = _by_id(missing_legacy)
    assert items_missing["archived-session:governed-only"]["eligible"] is True

    env_corrupt = _make_env(tmp_path / "legacy-corrupt-db")
    governed_corrupt_db = env_corrupt.data / "workspace" / "chat" / "conversations.sqlite3"
    _make_db(
        governed_corrupt_db,
        sessions=[
            _session(
                "governed-corrupt-legacy",
                archived_at_ms=_ms(NOW - 30 * DAY),
                updated_at_ms=_ms(NOW - 28 * DAY),
            )
        ],
        runtime=[("governed-corrupt-legacy", _archived_payload())],
    )
    _make_workspace(
        env_corrupt.data / "workspace" / "sessions",
        "governed-corrupt-legacy",
        mtime=NOW - 20 * DAY,
    )
    legacy_corrupt_db = env_corrupt.root / "workspace" / "chat" / "conversations.sqlite3"
    legacy_corrupt_db.parent.mkdir(parents=True, exist_ok=True)
    legacy_corrupt_db.write_bytes(b"not a database")
    corrupt_legacy = _scan(env_corrupt, "archived_sessions")
    assert corrupt_legacy["ok"] is True and corrupt_legacy["error"] == ""
    assert "legacy" in corrupt_legacy["policy"]
    assert _by_id(corrupt_legacy)["archived-session:governed-corrupt-legacy"]["eligible"] is True
