import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.web.routes.logs import router as logs_router
from core.web.services import runtime_scene_service
from core.web.services.runtime_scene import query as runtime_scene_query


def _write_scene(root: Path, project_root: Path, index: int) -> Path:
    started = datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=index)
    scene_id = f"scene-{index:02d}"
    scene_dir = root / f"{started.strftime('%Y%m%dT%H%M%SZ')}__{scene_id}"
    scene_dir.mkdir(parents=True)
    manifest = {
        "schema_version": 2,
        "runtime_scene_id": scene_id,
        "started_at": started.isoformat().replace("+00:00", "Z"),
        "ended_at": (started + timedelta(seconds=30)).isoformat().replace("+00:00", "Z"),
        "status": "stopped",
        "trigger": "internal-start",
        "project_root": str(project_root),
    }
    (scene_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return scene_dir


@pytest.mark.parametrize(
    ("delete_error", "remove_before_error", "expected_kept_count"),
    [
        (PermissionError, False, 11),
        (FileNotFoundError, True, 10),
    ],
)
def test_runtime_scene_list_read_does_not_prune_and_explicit_enforce_survives_delete_races(
    tmp_path,
    monkeypatch,
    delete_error,
    remove_before_error,
    expected_kept_count,
):
    runtime_scene_root = tmp_path / "logs" / "runtime_scenes"
    runtime_scene_root.mkdir(parents=True)
    oldest_scene = _write_scene(runtime_scene_root, tmp_path, 0)
    for index in range(1, 11):
        _write_scene(runtime_scene_root, tmp_path, index)

    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True)
    launcher_state_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)

    real_rmtree = shutil.rmtree
    delete_attempts: list[Path] = []

    def simulated_delete(path, *args, **kwargs):
        scene_path = Path(path)
        delete_attempts.append(scene_path)
        if remove_before_error:
            real_rmtree(scene_path, *args, **kwargs)
        raise delete_error("simulated concurrent retention failure")

    monkeypatch.setattr(
        runtime_scene_query,
        "shutil",
        SimpleNamespace(rmtree=simulated_delete),
    )
    warning_messages: list[str] = []
    monkeypatch.setattr(
        runtime_scene_query._debug_logger,
        "warning",
        lambda message: warning_messages.append(str(message)),
    )

    retention_results: list[dict] = []
    enforce = runtime_scene_query._enforce_runtime_scene_retention

    def capture_retention_result(*args, **kwargs):
        result = enforce(*args, **kwargs)
        retention_results.append(result)
        return result

    monkeypatch.setattr(
        runtime_scene_service,
        "_enforce_runtime_scene_retention",
        capture_retention_result,
    )

    app = FastAPI()
    app.include_router(logs_router, prefix="/api")
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/logs/runtime-scenes")

    assert response.status_code == 200, response.text
    assert len(response.json()) == 11
    assert delete_attempts == []
    assert retention_results == []
    assert oldest_scene.exists()

    result = runtime_scene_service._enforce_runtime_scene_retention()

    assert delete_attempts == [oldest_scene]
    assert result["deletedCount"] == 0
    assert result["deletedSceneIds"] == []
    assert result["keptCount"] == expected_kept_count
    assert oldest_scene.exists() is (not remove_before_error)
    assert len(warning_messages) == 1
    assert delete_error.__name__ in warning_messages[0]
    assert "=1" in warning_messages[0]
    assert "scene-00" not in warning_messages[0]


def test_runtime_scene_detail_and_content_support_external_storage_paths(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    runtime_scene_root = tmp_path / "external-storage" / "logs" / "runtime_scenes"
    runtime_scene_root.mkdir(parents=True)
    scene_dir = _write_scene(runtime_scene_root, project_root, 1)
    raw_dir = scene_dir / "raw"
    raw_dir.mkdir()
    (raw_dir / "backend.stdout.log").write_text("external scene log\n", encoding="utf-8")

    launcher_state_path = project_root / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True)
    launcher_state_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", project_root)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)
    monkeypatch.setattr(runtime_scene_service, "_runtime_scene_root", lambda: runtime_scene_root.resolve())

    app = FastAPI()
    app.include_router(logs_router, prefix="/api")
    with TestClient(app, raise_server_exceptions=False) as client:
        detail_response = client.get("/api/logs/runtime-scenes/scene-01")
        content_response = client.get(
            "/api/logs/runtime-scenes/scene-01/content",
            params={"path": "raw/backend.stdout.log"},
        )

    assert detail_response.status_code == 200, detail_response.text
    assert detail_response.json()["manifestPath"] == (scene_dir / "manifest.json").resolve().as_posix()
    assert content_response.status_code == 200, content_response.text
    assert content_response.json()["rootPath"] == scene_dir.resolve().as_posix()
    assert content_response.json()["content"].replace("\r\n", "\n") == "external scene log\n"


def test_read_jsonl_tail_rows_handles_short_file_and_bom(tmp_path):
    # Shorter than both chunk_bytes and max_rows, with UTF-8 BOM on line 1.
    short = tmp_path / "short.jsonl"
    short.write_bytes(
        b"\xef\xbb\xbf"
        + json.dumps({"seq": 1, "eventCode": "a"}).encode("utf-8")
        + b"\n"
        + json.dumps({"seq": 2, "eventCode": "b"}).encode("utf-8")
        + b"\n"
    )
    rows = runtime_scene_service._read_jsonl_tail_rows(short, 50, chunk_bytes=4096)
    assert [row["seq"] for row in rows] == [1, 2]

    # Single valid line without trailing newline.
    single = tmp_path / "single.jsonl"
    single.write_bytes(json.dumps({"seq": 7}).encode("utf-8"))
    assert [row["seq"] for row in runtime_scene_service._read_jsonl_tail_rows(single, 10, chunk_bytes=64)] == [7]

    # Empty file returns empty list.
    empty = tmp_path / "empty.jsonl"
    empty.write_bytes(b"")
    assert runtime_scene_service._read_jsonl_tail_rows(empty, 10) == []


def test_read_jsonl_tail_rows_skips_incomplete_last_line_without_losing_quota(tmp_path):
    path = tmp_path / "incomplete.jsonl"
    lines = [json.dumps({"seq": i, "eventCode": f"ev.{i}"}) for i in range(1, 11)]
    # Writer flushed a truncated JSON prefix with no trailing newline.
    raw = ("\n".join(lines) + '\n{"seq": 11, "eventCode": "trun').encode("utf-8")
    path.write_bytes(raw)

    rows = runtime_scene_service._read_jsonl_tail_rows(path, 4, chunk_bytes=32)
    assert [row["seq"] for row in rows] == [7, 8, 9, 10]


def test_read_jsonl_tail_rows_handles_chunk_spanning_and_overlong_lines(tmp_path):
    # 1. Valid line longer than chunk_bytes but within max_line_bytes is stitched intact.
    stitched = tmp_path / "stitched.jsonl"
    big_val = "x" * 200
    stitched.write_bytes(
        (
            json.dumps({"seq": 1})
            + "\n"
            + json.dumps({"seq": 2, "pad": big_val})
            + "\n"
            + json.dumps({"seq": 3})
            + "\n"
        ).encode("utf-8")
    )
    rows = runtime_scene_service._read_jsonl_tail_rows(stitched, 3, chunk_bytes=48, max_line_bytes=1024)
    assert [row["seq"] for row in rows] == [1, 2, 3]
    assert rows[1]["pad"] == big_val

    # 2. Single line exceeding max_line_bytes is skipped cleanly; surrounding rows survive.
    overlong = tmp_path / "overlong.jsonl"
    huge_line = json.dumps({"seq": 99, "pad": "y" * 600})
    overlong.write_bytes(
        (
            json.dumps({"seq": 1})
            + "\n"
            + json.dumps({"seq": 2})
            + "\n"
            + huge_line
            + "\n"
            + json.dumps({"seq": 3})
            + "\n"
        ).encode("utf-8")
    )
    rows = runtime_scene_service._read_jsonl_tail_rows(overlong, 3, chunk_bytes=64, max_line_bytes=200)
    assert [row["seq"] for row in rows] == [1, 2, 3]

    # 3. Overlong line at EOF without trailing newline is also skipped cleanly.
    overlong_eof = tmp_path / "overlong_eof.jsonl"
    overlong_eof.write_bytes(
        (json.dumps({"seq": 10}) + "\n" + json.dumps({"seq": 11}) + "\n" + huge_line).encode("utf-8")
    )
    rows = runtime_scene_service._read_jsonl_tail_rows(overlong_eof, 2, chunk_bytes=64, max_line_bytes=200)
    assert [row["seq"] for row in rows] == [10, 11]


def test_read_recent_scene_events_uses_tail_window_and_preserves_semantics(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    runtime_scene_root = tmp_path / "logs" / "runtime_scenes"
    runtime_scene_root.mkdir(parents=True)
    scene_dir = _write_scene(runtime_scene_root, project_root, 1)

    now = datetime(2026, 5, 1, 1, 0, tzinfo=timezone.utc)
    lines = []
    for idx in range(1, 25):
        ts = (now + timedelta(seconds=idx)).isoformat().replace("+00:00", "Z")
        lines.append(
            json.dumps(
                {
                    "ts": ts,
                    "component": "backend",
                    "seq": idx,
                    "event_code": f"llm.call.failed.{idx}",
                    "level": "error",
                    "fields": {"provider": "openai"},
                }
            )
        )
    (scene_dir / runtime_scene_service.TIMELINE_PATH).write_text("\n".join(lines) + "\n", encoding="utf-8")

    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", project_root)
    monkeypatch.setattr(runtime_scene_service, "_runtime_scene_root", lambda: runtime_scene_root.resolve())
    # Prove the full-file reader is never invoked by read_recent_scene_events.
    monkeypatch.setattr(
        runtime_scene_service,
        "_read_jsonl_file",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("full timeline read must not be called")),
    )

    result = runtime_scene_service.read_recent_scene_events(
        project_root,
        since=now,
        max_scenes=5,
        max_events_per_scene=5,
    )
    assert result["available"] is True
    assert result["scenesScanned"] == 1
    assert [item["eventCode"] for item in result["events"]] == [
        f"llm.call.failed.{idx}" for idx in range(20, 25)
    ]
    assert all(item["severity"] == "error" and item["provider"] == "openai" for item in result["events"])
