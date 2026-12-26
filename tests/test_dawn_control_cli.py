from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from core.research.workflow.dawn_control import DawnControl

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI = REPO_ROOT / "scripts" / "research_dawn_control.py"
REQUIRED_KEYS = {"ok", "revision", "mode", "guidance", "active"}


def _json_line(payload: dict) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def _run_cli(
    db: Path | None,
    raw: bytes,
    *extra: str,
) -> tuple[int, dict, bytes]:
    command = [sys.executable, str(CLI)]
    if db is not None:
        command.extend(["--db", str(db)])
    command.extend(extra)
    process = subprocess.run(
        command,
        input=raw,
        capture_output=True,
        check=False,
        cwd=REPO_ROOT,
        timeout=20,
    )
    lines = process.stdout.decode("utf-8").splitlines()
    assert len(lines) == 1
    return process.returncode, json.loads(lines[0]), process.stderr


def test_cli_status_default_is_read_only_and_mutations_need_operator_flag(
    tmp_path: Path,
) -> None:
    db = tmp_path / "control.sqlite3"

    code, status, stderr = _run_cli(
        db, _json_line({"action": "status", "requestId": "cli-status"})
    )
    assert code == 0
    assert stderr == b""
    assert status == {
        "ok": True,
        "revision": 0,
        "mode": "auto",
        "guidance": "",
        "active": None,
    }
    assert not db.exists()

    pause_payload = {
        "action": "pause",
        "requestId": "cli-pause",
        "expectedRevision": 0,
    }
    code, denied, stderr = _run_cli(db, _json_line(pause_payload))
    assert code != 0
    assert stderr == b""
    assert REQUIRED_KEYS <= denied.keys()
    assert denied["ok"] is False
    assert denied["error"] == "control_disabled"
    assert not db.exists()

    guide_payload = {
        "action": "guide",
        "requestId": "cli-guide-denied",
        "expectedRevision": 0,
        "guidance": "不能由模型直接注入",
    }
    code, denied_guide, _ = _run_cli(db, _json_line(guide_payload))
    assert code != 0 and denied_guide["error"] == "control_disabled"
    assert not db.exists()

    code, paused, stderr = _run_cli(
        db, _json_line(pause_payload), "--allow-control"
    )
    assert code == 0
    assert stderr == b""
    assert paused["ok"] is True
    assert paused["mode"] == "paused"
    assert paused["revision"] == 1
    assert db.exists()

    guide = {
        "action": "guide",
        "requestId": "cli-guide",
        "expectedRevision": 1,
        "guidance": "先检查安全点",
    }
    code, guided, _ = _run_cli(db, _json_line(guide), "--allow-control")
    assert code == 0
    assert guided["mode"] == "paused"
    assert guided["guidance"] == "先检查安全点"
    assert guided["revision"] == 2

    code, resumed, _ = _run_cli(
        db,
        _json_line(
            {"action": "resume", "requestId": "cli-resume", "expectedRevision": 2}
        ),
        "--allow-control",
    )
    assert code == 0
    assert resumed["mode"] == "auto"
    assert resumed["guidance"] == "先检查安全点"
    assert resumed["revision"] == 3

    code, stale, _ = _run_cli(
        db,
        _json_line(
            {"action": "resume", "requestId": "cli-stale", "expectedRevision": 0}
        ),
        "--allow-control",
    )
    assert code != 0
    assert stale["ok"] is False
    assert stale["error"] == "stale_revision"
    assert stale["revision"] == 3

    code, scoped, _ = _run_cli(
        db,
        _json_line(
            {
                "action": "pause",
                "requestId": "cli-project",
                "expectedRevision": 3,
                "project": "other",
            }
        ),
        "--allow-control",
    )
    assert code != 0
    assert scoped["ok"] is False
    assert scoped["error"] == "unsupported_field"
    assert _run_cli(
        db, _json_line({"action": "status", "requestId": "cli-check"})
    )[1]["revision"] == 3


def test_cli_reconnect_flow_and_transport_rejections(tmp_path: Path) -> None:
    db = tmp_path / "control.sqlite3"
    code, paused, _ = _run_cli(
        db,
        _json_line({"action": "pause", "requestId": "c1", "expectedRevision": 0}),
        "--allow-control",
    )
    assert code == 0 and paused["mode"] == "paused"
    code, resumed, _ = _run_cli(
        db,
        _json_line({"action": "resume", "requestId": "c2", "expectedRevision": 1}),
        "--allow-control",
    )
    assert code == 0 and resumed["mode"] == "auto" and resumed["revision"] == 2

    control = DawnControl(db)
    assert control.claim("batch-cli", 2) is True

    code, claimed, _ = _run_cli(
        db, _json_line({"action": "status", "requestId": "cli-claimed"})
    )
    assert code == 0
    assert claimed["mode"] == "auto"
    assert claimed["active"] == "batch-cli"
    assert claimed["revision"] == 3

    code, pausing, _ = _run_cli(
        db,
        _json_line({"action": "pause", "requestId": "c3", "expectedRevision": 3}),
        "--allow-control",
    )
    assert code == 0
    assert pausing["mode"] == "pausing"
    assert pausing["active"] == "batch-cli"
    assert pausing["revision"] == 4

    assert control.finish("batch-cli") is True
    code, safe, _ = _run_cli(
        db, _json_line({"action": "status", "requestId": "cli-safe"})
    )
    assert code == 0
    assert safe["mode"] == "paused"
    assert safe["active"] is None
    assert safe["revision"] == 5

    code, manual, _ = _run_cli(
        db,
        _json_line({"action": "takeover", "requestId": "c4", "expectedRevision": 5}),
        "--allow-control",
    )
    assert code == 0 and manual["mode"] == "manual" and manual["revision"] == 6
    code, returned, _ = _run_cli(
        db,
        _json_line({"action": "return", "requestId": "c5", "expectedRevision": 6}),
        "--allow-control",
    )
    assert code == 0 and returned["mode"] == "auto" and returned["revision"] == 7

    missing = tmp_path / "missing.sqlite3"
    code, invalid_utf8, _ = _run_cli(missing, b"\xff\n")
    assert code != 0 and invalid_utf8["error"] == "invalid_utf8"
    assert not missing.exists()

    multiline = b'{"action":"status","requestId":"a"}\n{"action":"status","requestId":"b"}\n'
    code, invalid_lines, _ = _run_cli(missing, multiline)
    assert code != 0 and invalid_lines["error"] == "invalid_json"
    assert not missing.exists()

    duplicate = b'{"action":"status","requestId":"a","requestId":"b"}\n'
    code, duplicate_key, _ = _run_cli(missing, duplicate)
    assert code != 0 and duplicate_key["error"] == "invalid_json"
    assert not missing.exists()

    code, non_object, _ = _run_cli(missing, b"[]\n")
    assert code != 0 and non_object["error"] == "invalid_request"
    assert not missing.exists()

    code, nan_value, _ = _run_cli(
        missing, b'{"action":"status","requestId":"a","expectedRevision":NaN}\n'
    )
    assert code != 0 and nan_value["error"] == "invalid_json"
    assert not missing.exists()

    code, eof_line, _ = _run_cli(
        missing,
        b'{"action":"status","requestId":"eof"}',
    )
    assert code == 0 and eof_line["ok"] is True and not missing.exists()

    code, no_db, _ = _run_cli(
        None, _json_line({"action": "status", "requestId": "no-db"})
    )
    assert code != 0
    assert no_db["ok"] is False
    assert no_db["error"] == "invalid_arguments"


@pytest.mark.parametrize("action,extra", [([], ()), ({}, ("--allow-control",))])
def test_cli_non_string_action_returns_json_error(
    tmp_path: Path, action: object, extra: tuple[str, ...]
) -> None:
    db = tmp_path / "control.sqlite3"
    code, response, stderr = _run_cli(
        db,
        _json_line({"action": action, "requestId": "bad-action"}),
        *extra,
    )
    assert code == 2
    assert stderr == b""
    assert response["ok"] is False
    assert response["error"] == "unsupported_action"
    assert response["mode"] == "auto"
    assert not db.exists()


def test_emit_without_writable_stdout_raises_runtime_error(monkeypatch) -> None:
    from scripts import research_dawn_control as cli

    class Sink:
        pass

    monkeypatch.setattr(cli.sys, "stdout", Sink())
    with pytest.raises(RuntimeError, match="stdout write failed"):
        cli._emit({"ok": False})
