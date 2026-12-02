"""code_freshness_report CLI: offline/live payloads, human rendering, no token leaks."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import scripts.code_freshness_report as report


SECRET_TOKEN = "tok-secret-123"


def _synthetic_freshness() -> dict:
    return {
        "schemaVersion": 1,
        "verdict": "backend_and_frontend_behind",
        "requiredAction": "restart_backend",
        "backend": {
            "available": True,
            "behind": True,
            "behindCount": 3,
            "restartRequired": True,
            "reason": "",
        },
        "frontend": {
            "available": True,
            "stale": True,
            "servingRelease": "release-old",
            "activeRelease": "release-new",
            "reason": "serving release differs from active release",
        },
        "desktopShell": {
            "schemaVersion": 1,
            "available": True,
            "stale": False,
            "current": True,
            "reason": "current",
        },
        "assistantHost": {
            "available": True,
            "reason": None,
            "stale": True,
            "runningHead": "hosthead000001",
            "currentHead": "currenthead0001",
            "sourceRoot": "/repo",
            "pid": 4321,
            "startedAt": "2026-01-01T00:00:00+00:00",
            "observedAt": "2026-01-02T00:00:00+00:00",
            "changedPathCounts": {"assistant_host": 1, "backend": 0},
        },
        "layers": {
            "frontend": {"current": False, "action": "reload_page"},
            "backend": {"current": False, "action": "restart_backend"},
            "desktopShell": {"current": True, "action": "none"},
            "assistantHost": {"current": False, "action": "reload_assistant_host"},
        },
    }


def test_render_human_names_layers_and_actions() -> None:
    text = report.render_human({"mode": "offline", "freshness": _synthetic_freshness()})
    assert "后端：落后 3 个提交，需重启后端生效" in text
    assert "release-old 落后于 release-new" in text
    assert "刷新页面即可生效" in text
    assert "桌面壳：最新" in text
    assert "个人助理宿主：运行代码落后磁盘最新，需重载个人助理生效" in text
    assert "总体建议：重启后端生效" in text


def test_render_human_names_assistant_host_reload_as_total_advice() -> None:
    freshness = _synthetic_freshness()
    freshness["requiredAction"] = "reload_assistant_host"
    freshness["layers"]["backend"] = {"current": True, "action": "none"}
    freshness["backend"] = {**freshness["backend"], "restartRequired": False, "behind": False, "behindCount": 0}
    text = report.render_human({"mode": "offline", "freshness": freshness})
    assert "总体建议：重载个人助理生效" in text


def test_render_human_reports_unavailable_assistant_host_in_plain_language() -> None:
    freshness = {
        "verdict": "unknown",
        "requiredAction": "none",
        "assistantHost": {"available": False, "reason": "host_not_running", "stale": False},
        "layers": {"assistantHost": {"current": True, "action": "none"}},
    }
    text = report.render_human({"mode": "offline", "freshness": freshness})
    assert "个人助理宿主：无法确认（个人助理未在运行）" in text


def test_render_human_packaged_assistant_host_defers_to_shell_line() -> None:
    freshness = {
        "verdict": "current",
        "requiredAction": "none",
        "assistantHost": {
            "available": True,
            "reason": "covered_by_desktop_shell",
            "stale": False,
            "runningHead": None,
            "pid": 4321,
            "startedAt": "2026-01-01T00:00:00+00:00",
            "observedAt": "2026-01-02T00:00:00+00:00",
            "changedPathCounts": {"assistant_host": 0, "backend": 0},
        },
        "layers": {"assistantHost": {"current": True, "action": "none"}},
    }
    text = report.render_human({"mode": "offline", "freshness": freshness})
    assert "个人助理宿主：打包版随桌面壳更新（是否落后见桌面壳一行）" in text
    assert "个人助理宿主：无法确认" not in text


def test_render_human_reports_unavailable_panels() -> None:
    freshness = {
        "verdict": "unknown",
        "requiredAction": "none",
        "backend": {"available": False, "reason": "no_running_fingerprint"},
        "frontend": {"available": False, "reason": "no_provenance"},
        "desktopShell": {"available": False, "reason": "packaged_shell_missing"},
        "layers": {},
    }
    text = report.render_human({"mode": "offline", "freshness": freshness})
    layer_lines = [line for line in text.splitlines() if line.startswith(("后端", "前端界面", "桌面壳"))]
    assert len(layer_lines) == 3
    assert all("无法确认" in line for line in layer_lines)
    assert "总体——无法确认" in text
    assert "总体建议：无需动作" in text


def test_build_offline_report_on_project_without_data(tmp_path: Path) -> None:
    payload = report.build_offline_report(tmp_path)
    assert payload["mode"] == "offline"
    freshness = payload["freshness"]
    # No fingerprint and no git repository: every layer degrades to unknown.
    assert freshness["verdict"] == "unknown"
    text = report.render_human(payload)
    assert "无法确认" in text


def test_build_live_report_authenticates_and_omits_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_headers: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server contract
            if self.path == "/api/control-token":
                body = json.dumps({"header": "X-Vibelution-Control-Token", "controlToken": SECRET_TOKEN})
                self._respond(200, body)
                return
            if self.path == "/api/runtime/code-freshness":
                seen_headers.append(self.headers.get("X-Vibelution-Control-Token") or "")
                if seen_headers[-1] != SECRET_TOKEN:
                    self._respond(403, {"detail": "unauthorized"})
                    return
                self._respond(200, json.dumps(_synthetic_freshness()))
                return
            self._respond(404, "{}")

        def _respond(self, code: int, payload: str) -> None:
            data = payload.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args) -> None:  # keep test output quiet
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        monkeypatch.setattr(report, "resolve_workbench_url", lambda _root: base)
        payload = report.build_live_report(tmp_path)
    finally:
        server.shutdown()
        server.server_close()

    assert payload["mode"] == "live"
    assert payload["workbenchUrl"] == base
    assert payload["freshness"]["verdict"] == "backend_and_frontend_behind"
    assert seen_headers == [SECRET_TOKEN], "the freshness read must carry the control token"
    # The token authenticates the read but never surfaces in the report.
    assert SECRET_TOKEN not in json.dumps(payload, ensure_ascii=False)
    assert SECRET_TOKEN not in report.render_human(payload)


def test_resolve_workbench_url_accepts_only_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeCompleted:
        def __init__(self, stdout: str) -> None:
            self.returncode = 0
            self.stdout = stdout
            self.stderr = ""

    monkeypatch.setattr(
        report.subprocess,
        "run",
        lambda *args, **kwargs: FakeCompleted(
            json.dumps({"schemaVersion": 1, "workbenchUrl": "http://example.com:8000/", "backendPort": 8000})
        ),
    )
    with pytest.raises(RuntimeError):
        report.resolve_workbench_url(Path("."))


def test_main_offline_json_roundtrip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = report.main(["--project", str(tmp_path), "--json"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "offline"
    assert SECRET_TOKEN not in json.dumps(payload)


def test_main_live_reports_unreachable_workbench(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def failing_resolve(_root: Path) -> str:
        raise RuntimeError("workbench not running")

    monkeypatch.setattr(report, "resolve_workbench_url", failing_resolve)
    exit_code = report.main(["--project", str(tmp_path), "--live"])
    assert exit_code == 1
    err = capsys.readouterr().err
    assert "运行中的工作台" in err
    assert SECRET_TOKEN not in err


def test_main_offline_human_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = report.main(["--project", str(tmp_path)])
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "代码新鲜度报告" in out
    assert "后端" in out and "前端界面" in out and "桌面壳" in out
    assert "个人助理宿主" in out
