"""Platform cleanup log-file provider tests (category: log_files)."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.assistant_runtime import platform_cleanup_logs as logs_provider
from core.assistant_runtime import platform_cleanup_utils as utils

NOW = 1_800_000_000.0
DAY = 86400.0
HOUR = 3600.0
ITEM_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    state = SimpleNamespace(
        tmp=tmp_path,
        root=root,
        logs=root / "logs",
        runtime=root / ".runtime",
        data=root / "data",
    )
    state.context = {
        "root": state.root,
        "logs": state.logs,
        "runtime": state.runtime,
        "data": state.data,
    }
    return state


def _write(path: Path, *, mtime: float = NOW - 40 * DAY, content: bytes | str = b"log-data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    else:
        path.write_bytes(content)
    os.utime(path, (mtime, mtime))
    return path


def _scan(env, criteria: dict | None = None, *, now: float = NOW, context: dict | None = None) -> dict:
    return logs_provider.scan(
        env.root,
        "log_files",
        now=now,
        criteria=criteria
        if criteria is not None
        else {"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context=env.context if context is None else context,
    )


def _expected_id(root_key: str, relative_path: str) -> str:
    digest = hashlib.sha256(relative_path.encode("utf-8")).hexdigest()[:24]
    return f"log:{root_key}:{digest}"


def _by_source(result: dict) -> dict[str, dict]:
    return {item["source"]: item for item in result["items"]}


def _forge_item(root_key: str, relative_path: str, **overrides) -> dict:
    item = {
        "id": _expected_id(root_key, relative_path),
        "name": relative_path,
        "source": f"forged/{relative_path}",
        "sizeBytes": 0,
        "modifiedAt": NOW - 40 * DAY,
        "eligible": True,
        "protected": False,
        "reason": "old_log_file",
        "detail": {},
        "target": {"root_key": root_key, "relative_path": relative_path},
    }
    item.update(overrides)
    return item


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(key)
            yield from _strings(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _strings(value)


def _assert_no_abs_path(payload, *paths: Path) -> None:
    needles = set()
    for path in paths:
        text = str(path)
        needles.update({text, os.path.normcase(text), text.replace("\\", "/")})
    for value in _strings(payload):
        folded = value.replace("\\", "/")
        for needle in needles:
            assert needle not in value, f"absolute path leaked: {value!r}"
            assert needle.replace("\\", "/") not in folded, f"absolute path leaked: {value!r}"


def _patch_reparse_point(monkeypatch, target: Path):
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
    return fake


# ---------------------------------------------------------------------------
# Contract and scan discovery
# ---------------------------------------------------------------------------


def test_category_contract_and_unknown_category(env):
    assert logs_provider.CATEGORIES == ("log_files",)

    missing = logs_provider.scan(
        env.root,
        "not_a_log_category",
        now=NOW,
        criteria={},
        context=env.context,
    )
    assert missing["ok"] is False
    assert missing["error"] == "unknown_category"
    assert missing["items"] == []
    assert missing["policy"] == ""
    assert missing["summary"]["totalFiles"] == 0

    wrong = logs_provider.execute_item(
        env.root,
        "not_a_log_category",
        {},
        now=NOW,
        context=env.context,
    )
    assert wrong["status"] == "failed"
    assert wrong["error"] == "unknown_category"
    non_dict = logs_provider.execute_item(
        env.root,
        "log_files",
        "not-a-dict",
        now=NOW,
        context=env.context,
    )
    assert non_dict["status"] == "skipped"
    assert non_dict["error"] == "invalid_item"


def test_scan_discovers_allowed_roots_and_skips_non_logs_and_excluded_dirs(env):
    _write(env.logs / "conversations" / "conversation_x.jsonl", content=b"conv")
    _write(
        env.logs / "conversations" / "payloads" / "20261114_174238" / "turn_1_external_request.txt",
        content=b"payload",
    )
    _write(
        env.logs / "conversations" / "payloads" / "20261114_174238" / "sub" / "debug.log",
        content=b"debug",
    )
    _write(env.logs / "conversations" / "payloads" / "20261114_174238" / "debug.json", content=b"{}")
    _write(env.logs / "conversations" / "payloads" / "20261114_174238" / "notes.md", content="# notes")

    _write(env.logs / "backend.log", content=b"top")
    _write(env.logs / "app" / "worker.log", content=b"worker")
    _write(env.logs / "a" / "b" / "c" / "deep_ok.log", content=b"depth3")
    _write(env.logs / "a" / "b" / "c" / "d" / "too_deep.log", content=b"depth4")
    _write(env.logs / "state.json", content=b"{}")
    _write(env.logs / "app" / "daemon.lock", content=b"lock")
    _write(env.logs / "db.sqlite3", content=b"sqlite")
    _write(env.logs / ".hidden.log", content=b"hidden")
    _write(env.logs / "app" / ".hidden_dir" / "inner.log", content=b"hidden-dir")
    _write(env.logs / "runtime_scenes" / "scene-1" / "events.jsonl", content=b"{}\n")
    _write(env.logs / "runtime_scenes" / "scene-1" / "payload.log", content=b"scene")
    _write(env.logs / "runtime_scenes" / "role.log", content=b"scene")

    _write(env.runtime / "launcher" / "backend.stdout.log", content=b"live")
    _write(env.runtime / "launcher" / "backend.stdout.log.1", content=b"rotated")
    _write(env.runtime / "launcher" / "sub" / "nested.log", content=b"nested")
    _write(env.runtime / "launcher" / "state.json", content=b"{}")
    _write(env.runtime / "launcher" / ".hidden.log", content=b"hidden")

    _write(env.runtime / "launcher-logs" / "desktop-entry-python.log", content=b"live")
    _write(env.runtime / "launcher-logs" / "old-entry.log", content=b"old")

    _write(env.runtime / "runtime-manager" / "events.jsonl", content=b"live")
    _write(env.runtime / "runtime-manager" / "daemon.out", content=b"live")
    _write(env.runtime / "runtime-manager" / "daemon.err", content=b"live")
    _write(env.runtime / "runtime-manager" / "old.log", content=b"old")
    _write(env.runtime / "runtime-manager" / "state.json", content=b"{}")
    _write(env.runtime / "runtime-manager" / "results" / "cmd.json", content=b"{}")
    _write(env.runtime / "runtime-manager" / "results" / "old.log", content=b"not-scanned")
    _write(env.runtime / "runtime-manager" / "work_runs" / "chat" / "runs" / "x.log", content=b"not-scanned")
    _write(
        env.runtime / "runtime-manager" / "hot-restart" / "failure-packages" / "x.log",
        content=b"not-scanned",
    )
    _write(env.runtime / "runtime-manager" / "stable-backups" / "x.log", content=b"not-scanned")

    _write(env.data / "workspace" / "logs" / "top.log", content=b"top")
    _write(env.data / "workspace" / "logs" / "transcripts" / "session" / "turn.md", content="# turn")
    _write(
        env.data / "workspace" / "logs" / "transcripts" / "session" / "turn.jsonl",
        content=b"{}\n",
    )
    _write(
        env.data / "workspace" / "logs" / "transcripts" / "session" / "notes.txt",
        content=b"txt-not-allowed",
    )
    _write(env.data / "workspace" / "logs" / "other" / "notes.md", content="# other")
    _write(env.data / "workspace" / "logs" / "transcripts" / ".hidden.md", content="# hidden")
    _write(env.data / "workspace" / "logs" / "a" / "b" / "c" / "d" / "x.log", content=b"depth4")
    _write(
        env.data / "workspace" / "logs" / "a" / "b" / "c" / "d" / "e" / "too_deep.log",
        content=b"depth5",
    )

    result = _scan(env)
    assert result["ok"] is True
    assert result["error"] == ""
    items = result["items"]
    sources = {item["source"] for item in items}

    expected_sources = {
        "logs/conversations/conversation_x.jsonl",
        "logs/conversations/payloads/20261114_174238/turn_1_external_request.txt",
        "logs/conversations/payloads/20261114_174238/sub/debug.log",
        "logs/backend.log",
        "logs/app/worker.log",
        "logs/a/b/c/deep_ok.log",
        ".runtime/launcher/backend.stdout.log",
        ".runtime/launcher/backend.stdout.log.1",
        ".runtime/launcher/sub/nested.log",
        ".runtime/launcher-logs/desktop-entry-python.log",
        ".runtime/launcher-logs/old-entry.log",
        ".runtime/runtime-manager/events.jsonl",
        ".runtime/runtime-manager/daemon.out",
        ".runtime/runtime-manager/daemon.err",
        ".runtime/runtime-manager/old.log",
        "workspace/logs/top.log",
        "workspace/logs/transcripts/session/turn.md",
        "workspace/logs/transcripts/session/turn.jsonl",
        "workspace/logs/a/b/c/d/x.log",
    }
    assert sources == expected_sources

    forbidden_parts = (
        "runtime_scenes",
        "debug.json",
        "notes.md",
        "too_deep.log",
        "state.json",
        "daemon.lock",
        "db.sqlite3",
        ".hidden",
        "results/",
        "work_runs/",
        "hot-restart/",
        "stable-backups/",
        "notes.txt",
        "other/notes.md",
    )
    for source in sources:
        for token in forbidden_parts:
            assert token not in source, (token, source)

    by_source = _by_source(result)
    direct = by_source["logs/conversations/conversation_x.jsonl"]
    assert direct["name"] == "conversation_x.jsonl"
    assert direct["id"] == _expected_id("logs_conversations", "conversation_x.jsonl")
    assert direct["target"] == {
        "root_key": "logs_conversations",
        "relative_path": "conversation_x.jsonl",
    }
    assert direct["detail"]["rootKey"] == "logs_conversations"
    assert direct["detail"]["group"] == "logs/conversations"

    payload = by_source[
        "logs/conversations/payloads/20261114_174238/turn_1_external_request.txt"
    ]
    payload_rel = "payloads/20261114_174238/turn_1_external_request.txt"
    assert payload["name"] == payload_rel
    assert payload["id"] == _expected_id("logs_conversations", payload_rel)
    assert payload["target"] == {"root_key": "logs_conversations", "relative_path": payload_rel}
    assert payload["detail"]["group"] == "logs/conversations/payloads"
    nested_debug = by_source[
        "logs/conversations/payloads/20261114_174238/sub/debug.log"
    ]
    assert nested_debug["detail"]["group"] == "logs/conversations/payloads"

    rotated = by_source[".runtime/launcher/backend.stdout.log.1"]
    assert rotated["name"] == "backend.stdout.log.1"
    assert rotated["id"] == _expected_id("runtime_launcher", "backend.stdout.log.1")
    assert rotated["detail"]["group"] == ".runtime/launcher"

    transcript = by_source["workspace/logs/transcripts/session/turn.md"]
    assert transcript["name"] == "transcripts/session/turn.md"
    assert transcript["id"] == _expected_id("workspace_logs", "transcripts/session/turn.md")
    assert transcript["detail"]["group"] == "workspace/logs/transcripts/session"
    assert by_source["workspace/logs/top.log"]["detail"]["group"] == "workspace/logs"
    assert by_source["logs/app/worker.log"]["detail"]["group"] == "logs/app"

    for item in items:
        assert ITEM_ID_PATTERN.fullmatch(item["id"]), item["id"]
        assert item["id"].startswith("log:")
        assert not item["name"].startswith("/")
        assert "\\" not in item["name"]
        assert set(item["target"]) == {"root_key", "relative_path"}
        assert item["sizeBytes"] > 0
        assert isinstance(item["detail"], dict)
        assert isinstance(item["modifiedAt"], float)

    summary = result["summary"]
    assert summary["totalFiles"] == len(items)
    assert summary["totalBytes"] == sum(item["sizeBytes"] for item in items)
    _assert_no_abs_path(result, env.tmp, env.root, env.logs, env.runtime, env.data)


def test_live_basenames_are_hard_protected_and_rotated_copies_are_candidates(env):
    live_payload = b"live-log"
    candidate_payload = b"rotated-log"
    launcher_live = (
        "backend.stdout.log",
        "backend.stderr.log",
        "launcher-control.log",
        "desktop-shell-refresh.log",
        "native-launcher-entry.log",
        "native-entry-sync.log",
        "electron-supervisor-events.jsonl",
    )
    live_sources = []
    for name in launcher_live:
        _write(env.runtime / "launcher" / name, mtime=NOW - 100 * DAY, content=live_payload)
        live_sources.append(f".runtime/launcher/{name}")
    _write(
        env.runtime / "launcher" / "sub" / "launcher-control.log",
        mtime=NOW - 100 * DAY,
        content=live_payload,
    )
    live_sources.append(".runtime/launcher/sub/launcher-control.log")
    _write(
        env.runtime / "launcher" / "backend.stdout.log.1",
        mtime=NOW - 100 * DAY,
        content=candidate_payload,
    )
    _write(
        env.runtime / "launcher" / "backend.stdout.log.2",
        mtime=NOW - 100 * DAY,
        content=candidate_payload,
    )

    _write(
        env.runtime / "launcher-logs" / "desktop-entry-python.log",
        mtime=NOW - 100 * DAY,
        content=live_payload,
    )
    live_sources.append(".runtime/launcher-logs/desktop-entry-python.log")
    _write(
        env.runtime / "launcher-logs" / "desktop-entry-python.log.1",
        mtime=NOW - 100 * DAY,
        content=candidate_payload,
    )
    _write(
        env.runtime / "launcher-logs" / "old-entry.log",
        mtime=NOW - 100 * DAY,
        content=candidate_payload,
    )

    for name in ("events.jsonl", "daemon.out", "daemon.err"):
        _write(env.runtime / "runtime-manager" / name, mtime=NOW - 100 * DAY, content=live_payload)
        live_sources.append(f".runtime/runtime-manager/{name}")
        _write(
            env.runtime / "runtime-manager" / f"{name}.1",
            mtime=NOW - 100 * DAY,
            content=candidate_payload,
        )
    _write(env.runtime / "runtime-manager" / "old.log", mtime=NOW - 100 * DAY, content=candidate_payload)

    # Same basenames in other roots are not hardcoded live names.
    _write(env.logs / "events.jsonl", mtime=NOW - 100 * DAY, content=candidate_payload)
    _write(env.logs / "daemon.out", mtime=NOW - 100 * DAY, content=candidate_payload)
    _write(
        env.logs / "conversations" / "events.jsonl",
        mtime=NOW - 100 * DAY,
        content=candidate_payload,
    )

    result = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert result["ok"] is True
    by_source = _by_source(result)

    for source in live_sources:
        item = by_source[source]
        assert item["protected"] is True, source
        assert item["eligible"] is False, source
        assert item["reason"] == "live_log_file", source
        assert item["sizeBytes"] == len(live_payload), source

    candidate_sources = [
        ".runtime/launcher/backend.stdout.log.1",
        ".runtime/launcher/backend.stdout.log.2",
        ".runtime/launcher-logs/desktop-entry-python.log.1",
        ".runtime/launcher-logs/old-entry.log",
        ".runtime/runtime-manager/events.jsonl.1",
        ".runtime/runtime-manager/daemon.out.1",
        ".runtime/runtime-manager/daemon.err.1",
        ".runtime/runtime-manager/old.log",
        "logs/events.jsonl",
        "logs/daemon.out",
        "logs/conversations/events.jsonl",
    ]
    for source in candidate_sources:
        item = by_source[source]
        assert item["protected"] is False, source
        assert item["eligible"] is True, source
        assert item["reason"] == "old_log_file", source
        assert item["sizeBytes"] == len(candidate_payload), source

    assert "logs/runtime_scenes/scene-1/events.jsonl" not in by_source
    summary = result["summary"]
    assert summary["liveProtectedFiles"] == len(live_sources)
    assert summary["liveProtectedBytes"] == len(live_sources) * len(live_payload)
    assert summary["totalFiles"] == len(result["items"])
    _assert_no_abs_path(result, env.tmp, env.root, env.logs, env.runtime, env.data)


def test_keep_newest_is_per_group_and_live_files_do_not_consume_slots(env):
    _write(env.logs / "conversations" / "conversation_new.jsonl", mtime=NOW - 30 * DAY)
    _write(env.logs / "conversations" / "conversation_mid.jsonl", mtime=NOW - 40 * DAY)
    _write(env.logs / "conversations" / "conversation_old.jsonl", mtime=NOW - 50 * DAY)
    _write(env.logs / "conversations" / "payloads" / "new.txt", mtime=NOW - 30 * DAY)
    _write(env.logs / "conversations" / "payloads" / "old.txt", mtime=NOW - 50 * DAY)
    _write(env.logs / "a.log", mtime=NOW - 30 * DAY)
    _write(env.logs / "b.log", mtime=NOW - 40 * DAY)
    _write(
        env.data / "workspace" / "logs" / "transcripts" / "session" / "a.md",
        mtime=NOW - 30 * DAY,
    )
    _write(
        env.data / "workspace" / "logs" / "transcripts" / "session" / "b.md",
        mtime=NOW - 40 * DAY,
    )
    _write(env.runtime / "launcher" / "backend.stdout.log", mtime=NOW - 100 * DAY)
    _write(env.runtime / "launcher" / "old-new.log", mtime=NOW - 30 * DAY)
    _write(env.runtime / "launcher" / "old-old.log", mtime=NOW - 45 * DAY)

    result = _scan(env, {"older_than_days": 7, "keep_newest": 1, "item_ids": None})
    assert result["ok"] is True
    by_source = _by_source(result)

    keep_sources = [
        "logs/conversations/conversation_new.jsonl",
        "logs/conversations/payloads/new.txt",
        "logs/a.log",
        "workspace/logs/transcripts/session/a.md",
        ".runtime/launcher/old-new.log",
    ]
    for source in keep_sources:
        item = by_source[source]
        assert item["protected"] is True, source
        assert item["eligible"] is False, source
        assert item["reason"] == "keep_newest", source

    live = by_source[".runtime/launcher/backend.stdout.log"]
    assert live["protected"] is True
    assert live["eligible"] is False
    assert live["reason"] == "live_log_file"

    eligible_sources = [
        "logs/conversations/conversation_mid.jsonl",
        "logs/conversations/conversation_old.jsonl",
        "logs/conversations/payloads/old.txt",
        "logs/b.log",
        "workspace/logs/transcripts/session/b.md",
        ".runtime/launcher/old-old.log",
    ]
    for source in eligible_sources:
        item = by_source[source]
        assert item["protected"] is False, source
        assert item["eligible"] is True, source
        assert item["reason"] == "old_log_file", source

    # Older-than-days boundary and too-recent protection with keep_newest=0.
    _write(env.logs / "conversations" / "recent.log", mtime=NOW - 7 * DAY + HOUR)
    _write(env.logs / "conversations" / "boundary.log", mtime=NOW - 7 * DAY - HOUR)
    age_scan = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert age_scan["ok"] is True
    age_items = _by_source(age_scan)
    recent = age_items["logs/conversations/recent.log"]
    assert recent["protected"] is True
    assert recent["eligible"] is False
    assert recent["reason"] == "too_recent"
    boundary = age_items["logs/conversations/boundary.log"]
    assert boundary["protected"] is False
    assert boundary["eligible"] is True
    assert boundary["reason"] == "old_log_file"


def test_item_ids_whitelist_does_not_exempt_protection_or_age(env):
    _write(env.logs / "conversations" / "a.jsonl", mtime=NOW - 40 * DAY)
    _write(env.logs / "conversations" / "b.jsonl", mtime=NOW - 40 * DAY)
    _write(env.logs / "conversations" / "recent.jsonl", mtime=NOW - DAY)
    _write(env.runtime / "launcher" / "backend.stdout.log", mtime=NOW - 40 * DAY)

    baseline = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert baseline["ok"] is True
    base_items = _by_source(baseline)
    live_id = base_items[".runtime/launcher/backend.stdout.log"]["id"]
    a_id = base_items["logs/conversations/a.jsonl"]["id"]
    recent_id = base_items["logs/conversations/recent.jsonl"]["id"]

    selected = _scan(
        env,
        {"older_than_days": 7, "keep_newest": 0, "item_ids": [live_id, a_id, recent_id]},
    )
    assert selected["ok"] is True
    items = _by_source(selected)

    live = items[".runtime/launcher/backend.stdout.log"]
    assert live["protected"] is True
    assert live["eligible"] is False
    assert live["reason"] == "live_log_file"

    a_item = items["logs/conversations/a.jsonl"]
    assert a_item["protected"] is False
    assert a_item["eligible"] is True
    assert a_item["reason"] == "old_log_file"

    recent = items["logs/conversations/recent.jsonl"]
    assert recent["protected"] is True
    assert recent["eligible"] is False
    assert recent["reason"] == "too_recent"

    b_item = items["logs/conversations/b.jsonl"]
    assert b_item["protected"] is False
    assert b_item["eligible"] is False
    assert b_item["reason"] == "not_selected"


# ---------------------------------------------------------------------------
# Summary and policy
# ---------------------------------------------------------------------------


def test_summary_groups_totals_policy_and_no_absolute_paths(env):
    _write(env.logs / "conversations" / "c1.jsonl", content=b"a" * 10)
    _write(env.logs / "conversations" / "payloads" / "p1.txt", content=b"b" * 30)
    _write(env.logs / "root.log", content=b"c" * 20)
    _write(env.runtime / "launcher" / "backend.stdout.log", content=b"d" * 5)
    _write(env.data / "workspace" / "logs" / "transcripts" / "s1.md", content=b"e" * 40)

    result = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert result["ok"] is True
    summary = result["summary"]
    assert set(summary) == {
        "totalFiles",
        "totalBytes",
        "liveProtectedFiles",
        "liveProtectedBytes",
        "groups",
    }
    assert summary["totalFiles"] == 5
    assert summary["totalBytes"] == 105
    assert summary["liveProtectedFiles"] == 1
    assert summary["liveProtectedBytes"] == 5
    assert summary["groups"] == [
        {
            "group": "workspace/logs/transcripts",
            "files": 1,
            "bytes": 40,
            "liveProtectedFiles": 0,
            "liveProtectedBytes": 0,
        },
        {
            "group": "logs/conversations/payloads",
            "files": 1,
            "bytes": 30,
            "liveProtectedFiles": 0,
            "liveProtectedBytes": 0,
        },
        {
            "group": "logs",
            "files": 1,
            "bytes": 20,
            "liveProtectedFiles": 0,
            "liveProtectedBytes": 0,
        },
        {
            "group": "logs/conversations",
            "files": 1,
            "bytes": 10,
            "liveProtectedFiles": 0,
            "liveProtectedBytes": 0,
        },
        {
            "group": ".runtime/launcher",
            "files": 1,
            "bytes": 5,
            "liveProtectedFiles": 1,
            "liveProtectedBytes": 5,
        },
    ]

    policy = result["policy"]
    assert "只清理允许日志根内的旧日志文件" in policy
    assert "活动日志" in policy and "硬保护" in policy
    assert "runtime_scenes" in policy and "不在此重复" in policy
    assert "不跟随链接" in policy and "重解析点" in policy
    assert "非日志状态文件" in policy
    assert "keep_newest=0" in policy and "older_than_days=7" in policy
    _assert_no_abs_path(result, env.tmp, env.root, env.logs, env.runtime, env.data)


def test_summary_groups_are_capped_at_32(env):
    for index in range(35):
        _write(env.logs / f"g{index:02d}" / "f.log", content=b"x" * (index + 1))

    result = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert result["ok"] is True
    summary = result["summary"]
    assert summary["totalFiles"] == 35
    assert len(summary["groups"]) == 32
    # Largest bytes first when sizes differ.
    assert summary["groups"][0]["group"] == "logs/g34"
    assert summary["groups"][0]["bytes"] == 35
    assert summary["groups"][-1]["group"] == "logs/g03"
    assert all(group["files"] == 1 for group in summary["groups"])


# ---------------------------------------------------------------------------
# Execute
# ---------------------------------------------------------------------------


def test_execute_deletes_candidate_and_returns_released_bytes(env):
    old_log = _write(
        env.logs / "conversations" / "old.jsonl",
        content=b"x" * 123,
        mtime=NOW - 40 * DAY,
    )
    rotated = _write(
        env.runtime / "launcher" / "backend.stdout.log.1",
        content=b"r" * 7,
        mtime=NOW - 40 * DAY,
    )
    result = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    by_source = _by_source(result)

    item = by_source["logs/conversations/old.jsonl"]
    assert item["eligible"] is True
    executed = logs_provider.execute_item(
        env.root,
        "log_files",
        item,
        now=NOW,
        context=env.context,
    )
    assert executed == {
        "status": "deleted",
        "releasedBytes": 123,
        "quarantineBytes": 0,
        "quarantineId": "",
        "error": "",
        "detail": "",
    }
    assert not old_log.exists()

    # Only target is trusted for deletion; top-level display fields are ignored.
    rotated_item = dict(by_source[".runtime/launcher/backend.stdout.log.1"])
    rotated_item["name"] = "forged-name"
    rotated_item["source"] = "forged/source"
    rotated_executed = logs_provider.execute_item(
        env.root,
        "log_files",
        rotated_item,
        now=NOW,
        context=env.context,
    )
    assert rotated_executed["status"] == "deleted"
    assert rotated_executed["releasedBytes"] == 7
    assert not rotated.exists()


def test_execute_rejects_invalid_items_paths_and_non_log_targets(env):
    old_log = _write(env.logs / "conversations" / "old.jsonl", mtime=NOW - 40 * DAY)
    escaped = _write(env.root / "escaped.log", content=b"escaped", mtime=NOW - 40 * DAY)
    absolute = _write(env.tmp / "outside.log", content=b"outside", mtime=NOW - 40 * DAY)
    state_file = _write(env.logs / "state.json", content=b"{}", mtime=NOW - 40 * DAY)
    scene_log = _write(
        env.logs / "runtime_scenes" / "scene" / "manifest.log",
        content=b"scene",
        mtime=NOW - 40 * DAY,
    )

    def _assert_skipped(item: dict, *paths: Path) -> dict:
        executed = logs_provider.execute_item(
            env.root,
            "log_files",
            item,
            now=NOW,
            context=env.context,
        )
        assert executed["status"] == "skipped", executed
        assert executed["error"], executed
        assert executed["releasedBytes"] == 0
        for path in paths:
            assert path.exists(), path
        return executed

    # Mismatched item id (valid format, wrong hash).
    valid = _forge_item("logs_conversations", "old.jsonl")
    mismatched = dict(valid)
    mismatched["id"] = "log:logs_conversations:" + "0" * 24
    _assert_skipped(mismatched, old_log)

    # Path traversal.
    traversal = _forge_item("logs", "../escaped.log")
    _assert_skipped(traversal, escaped)

    # Absolute path (POSIX or Windows style).
    absolute_text = str(absolute).replace("\\", "/")
    absolute_item = _forge_item("logs", absolute_text)
    _assert_skipped(absolute_item, absolute)

    # Backslash, dot segment, control characters, hidden file.
    for relative in ("sub\\x.log", "./old.jsonl", "old\x01.jsonl", ".hidden.jsonl"):
        _assert_skipped(_forge_item("logs_conversations", relative), old_log)

    # Invalid root key.
    invalid_root = _forge_item("unknown_root", "old.jsonl")
    _assert_skipped(invalid_root, old_log)

    # Malformed target.
    malformed = dict(valid)
    malformed["target"] = str(old_log)
    _assert_skipped(malformed, old_log)
    missing_key = dict(valid)
    missing_key["target"] = {"root_key": "logs_conversations"}
    _assert_skipped(missing_key, old_log)

    # Non-log state file and files owned by other roots/classes are refused.
    _assert_skipped(_forge_item("logs", "state.json"), state_file)
    _assert_skipped(_forge_item("logs", "runtime_scenes/scene/manifest.log"), scene_log)
    _assert_skipped(
        _forge_item("logs", "conversations/old.jsonl"),
        old_log,
    )


def test_execute_forged_live_file_is_refused_and_missing_file_is_skipped(env):
    live_file = _write(
        env.runtime / "runtime-manager" / "events.jsonl",
        content=b"live-events",
        mtime=NOW - 40 * DAY,
    )
    forged_live = _forge_item(
        "runtime_manager",
        "events.jsonl",
        protected=False,
        eligible=True,
        reason="old_log_file",
    )
    live_result = logs_provider.execute_item(
        env.root,
        "log_files",
        forged_live,
        now=NOW,
        context=env.context,
    )
    assert live_result["status"] == "skipped"
    assert live_result["error"] in {"protected", "live_log_file"}
    assert live_result["detail"] == "live_log_file" or live_result["error"] == "live_log_file"
    assert live_result["releasedBytes"] == 0
    assert live_file.read_bytes() == b"live-events"

    # Scanned live item is also refused.
    scanned = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    scanned_live = _by_source(scanned)[".runtime/runtime-manager/events.jsonl"]
    assert scanned_live["protected"] is True
    scanned_result = logs_provider.execute_item(
        env.root,
        "log_files",
        scanned_live,
        now=NOW,
        context=env.context,
    )
    assert scanned_result["status"] == "skipped"
    assert scanned_result["releasedBytes"] == 0
    assert live_file.exists()

    # Missing file after scanning.
    gone = _write(env.logs / "conversations" / "gone.jsonl", mtime=NOW - 40 * DAY)
    scan_gone = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    gone_item = _by_source(scan_gone)["logs/conversations/gone.jsonl"]
    gone.unlink()
    missing_result = logs_provider.execute_item(
        env.root,
        "log_files",
        gone_item,
        now=NOW,
        context=env.context,
    )
    assert missing_result["status"] == "skipped"
    assert missing_result["error"] == "already_missing"
    assert missing_result["releasedBytes"] == 0

    # Missing allowed root also reports already_missing.
    missing_root = _forge_item("workspace_logs", "absent.log")
    missing_root_result = logs_provider.execute_item(
        env.root,
        "log_files",
        missing_root,
        now=NOW,
        context={
            "root": env.root,
            "logs": env.logs,
            "runtime": env.runtime,
            "data": env.tmp / "missing-data",
        },
    )
    assert missing_root_result["status"] == "skipped"
    assert missing_root_result["error"] == "already_missing"


def test_reparse_point_links_and_hardlinks_are_refused(env, monkeypatch):
    target = _write(env.logs / "conversations" / "old.jsonl", mtime=NOW - 40 * DAY)

    # Scan marks a reparse-point log entry protected instead of traversing it.
    _patch_reparse_point(monkeypatch, target)
    linked_scan = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert linked_scan["ok"] is True
    linked_item = _by_source(linked_scan)["logs/conversations/old.jsonl"]
    assert linked_item["protected"] is True
    assert linked_item["eligible"] is False
    assert linked_item["reason"] == "unsafe_resource_link"
    assert linked_item["sizeBytes"] == 0

    executed = logs_provider.execute_item(
        env.root,
        "log_files",
        linked_item,
        now=NOW,
        context=env.context,
    )
    assert executed["status"] == "skipped"
    assert executed["error"] == "unsafe_resource_link"
    assert executed["releasedBytes"] == 0
    assert target.exists()

    # Forged eligible item pointing at a reparse target is refused too.
    forged = _forge_item("logs_conversations", "old.jsonl")
    forged_result = logs_provider.execute_item(
        env.root,
        "log_files",
        forged,
        now=NOW,
        context=env.context,
    )
    assert forged_result["status"] == "skipped"
    assert forged_result["error"] == "unsafe_resource_link"
    assert target.exists()

    # Directory reparse points are not entered during scan and refused on execute.
    ancestor_dir = env.logs / "conversations" / "sub"
    nested = _write(ancestor_dir / "nested.log", mtime=NOW - 40 * DAY)
    monkeypatch.undo()
    _patch_reparse_point(monkeypatch, ancestor_dir)
    blocked_scan = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert blocked_scan["ok"] is True
    assert "logs/conversations/sub/nested.log" not in _by_source(blocked_scan)
    forged_nested = _forge_item("logs_conversations", "sub/nested.log")
    nested_result = logs_provider.execute_item(
        env.root,
        "log_files",
        forged_nested,
        now=NOW,
        context=env.context,
    )
    assert nested_result["status"] == "skipped"
    assert nested_result["error"] == "unsafe_resource_link"
    assert nested.exists()
    monkeypatch.undo()

    # Hardlinked log files are protected and never deleted.
    original = _write(env.logs / "conversations" / "original.jsonl", mtime=NOW - 40 * DAY)
    hardlink = env.logs / "conversations" / "hardlink.jsonl"
    try:
        os.link(original, hardlink)
    except OSError:
        pytest.skip("hardlinks are not supported on this filesystem")
    hard_scan = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert hard_scan["ok"] is True
    hard_item = _by_source(hard_scan)["logs/conversations/hardlink.jsonl"]
    assert hard_item["protected"] is True
    assert hard_item["eligible"] is False
    assert hard_item["reason"] == "shared_resource_hardlink"
    hard_executed = logs_provider.execute_item(
        env.root,
        "log_files",
        hard_item,
        now=NOW,
        context=env.context,
    )
    assert hard_executed["status"] == "skipped"
    assert hard_executed["error"] == "shared_resource_hardlink"
    assert original.exists() and hardlink.exists()


# ---------------------------------------------------------------------------
# Missing roots, scan budget, fail-closed and stat edge cases
# ---------------------------------------------------------------------------


def test_missing_roots_return_ok_with_empty_items(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    missing_context = {
        "root": root,
        "logs": tmp_path / "missing" / "logs",
        "runtime": tmp_path / "missing" / ".runtime",
        "data": tmp_path / "missing" / "data",
    }
    result = logs_provider.scan(
        root,
        "log_files",
        now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context=missing_context,
    )
    assert result["ok"] is True
    assert result["error"] == ""
    assert result["items"] == []
    assert result["policy"]
    assert result["summary"] == {
        "totalFiles": 0,
        "totalBytes": 0,
        "liveProtectedFiles": 0,
        "liveProtectedBytes": 0,
        "groups": [],
    }

    none_result = logs_provider.scan(
        root,
        "log_files",
        now=NOW,
        criteria={},
        context={"root": root, "logs": None, "runtime": None, "data": None},
    )
    assert none_result["ok"] is True
    assert none_result["items"] == []
    assert none_result["summary"]["totalFiles"] == 0

    # Empty base directories without any allowed root also scan clean.
    (root / "logs").mkdir()
    (root / ".runtime").mkdir()
    (root / "data").mkdir()
    empty_context = {
        "root": root,
        "logs": root / "logs",
        "runtime": root / ".runtime",
        "data": root / "data",
    }
    empty = logs_provider.scan(
        root,
        "log_files",
        now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context=empty_context,
    )
    assert empty["ok"] is True
    assert empty["items"] == []

    # Missing sibling roots do not block an existing root from scanning.
    _write(root / "logs" / "conversations" / "only.jsonl", mtime=NOW - 40 * DAY)
    partial = logs_provider.scan(
        root,
        "log_files",
        now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context={
            "root": root,
            "logs": root / "logs",
            "runtime": None,
            "data": root / "missing-data",
        },
    )
    assert partial["ok"] is True
    assert [item["source"] for item in partial["items"]] == [
        "logs/conversations/only.jsonl"
    ]


def test_scan_budget_and_unreadable_or_linked_roots_fail_closed(env, monkeypatch):
    for name in ("a.jsonl", "b.jsonl", "c.jsonl"):
        _write(env.logs / "conversations" / name, mtime=NOW - 40 * DAY)
    monkeypatch.setattr(logs_provider, "MAX_SCAN_FILES", 2)
    budget = _scan(env)
    assert budget["ok"] is False
    assert budget["error"] == "scan_budget_exceeded"
    assert budget["items"] == []
    assert budget["summary"]["totalFiles"] == 0
    monkeypatch.undo()

    # A non-directory at an allowed root location fails closed.
    env2_root = env.tmp / "project-file-root"
    env2_root.mkdir()
    (env2_root / "logs").mkdir()
    (env2_root / "logs" / "conversations").write_text("not a directory", encoding="utf-8")
    env2 = SimpleNamespace(
        tmp=env.tmp,
        root=env2_root,
        logs=env2_root / "logs",
        runtime=env2_root / ".runtime",
        data=env2_root / "data",
        context={
            "root": env2_root,
            "logs": env2_root / "logs",
            "runtime": env2_root / ".runtime",
            "data": env2_root / "data",
        },
    )
    unreadable = _scan(env2)
    assert unreadable["ok"] is False
    assert unreadable["error"] == "log_root_unreadable"
    assert unreadable["items"] == []
    assert unreadable["summary"]["totalFiles"] == 0

    # A reparse point at an allowed root fails closed.
    env3_root = env.tmp / "project-linked-root"
    env3_root.mkdir()
    _write(env3_root / "logs" / "conversations" / "old.jsonl", mtime=NOW - 40 * DAY)
    env3 = SimpleNamespace(
        tmp=env.tmp,
        root=env3_root,
        logs=env3_root / "logs",
        runtime=env3_root / ".runtime",
        data=env3_root / "data",
        context={
            "root": env3_root,
            "logs": env3_root / "logs",
            "runtime": env3_root / ".runtime",
            "data": env3_root / "data",
        },
    )
    _patch_reparse_point(monkeypatch, env3.logs / "conversations")
    linked = _scan(env3)
    assert linked["ok"] is False
    assert linked["error"] == "unsafe_storage_root"
    assert linked["items"] == []
    monkeypatch.undo()

    # A reparse point at the base log root also fails closed.
    _patch_reparse_point(monkeypatch, env3.logs)
    base_linked = _scan(env3)
    assert base_linked["ok"] is False
    assert base_linked["error"] == "unsafe_storage_root"


def test_scan_protects_stat_failure_and_unknown_modified_time(env, monkeypatch):
    unknown_path = _write(
        env.logs / "conversations" / "unknown.log",
        content=b"12345",
        mtime=NOW - 40 * DAY,
    )
    broken_path = _write(
        env.logs / "conversations" / "broken.log",
        content=b"abc",
        mtime=NOW - 40 * DAY,
    )
    original_lstat = logs_provider._lstat
    unknown_norm = os.path.normcase(os.path.abspath(str(unknown_path)))
    broken_norm = os.path.normcase(os.path.abspath(str(broken_path)))

    def fake_lstat(path):
        normalized = os.path.normcase(os.path.abspath(str(path)))
        if normalized == unknown_norm:
            info = original_lstat(path)
            return SimpleNamespace(
                st_mode=info.st_mode,
                st_size=info.st_size,
                st_mtime=float("nan"),
                st_nlink=info.st_nlink,
            )
        if normalized == broken_norm:
            raise OSError("simulated stat failure")
        return original_lstat(path)

    monkeypatch.setattr(logs_provider, "_lstat", fake_lstat)
    result = _scan(env, {"older_than_days": 7, "keep_newest": 0, "item_ids": None})
    assert result["ok"] is True
    items = _by_source(result)

    unknown = items["logs/conversations/unknown.log"]
    assert unknown["protected"] is True
    assert unknown["eligible"] is False
    assert unknown["reason"] == "modified_time_unknown"
    assert unknown["modifiedAt"] == 0.0
    assert unknown["sizeBytes"] == 5

    broken = items["logs/conversations/broken.log"]
    assert broken["protected"] is True
    assert broken["eligible"] is False
    assert broken["reason"] == "scan_error"
    assert broken["modifiedAt"] == 0.0
    assert broken["sizeBytes"] == 0

    assert result["summary"]["totalFiles"] == 2
    assert result["summary"]["totalBytes"] == 5
