#!/usr/bin/env python3
"""Report which runtime layer (frontend/backend/desktop shell/assistant host) is behind and what to do.

Default (offline) mode reads the on-disk running-code fingerprint, the active
frontend release pointer and the repository state — no product process is
contacted.  ``--live`` asks the running workbench backend instead (resolved via
``vibelution_desktop_entry.py``, authenticated with the local control token,
which is never printed).  ``--json`` dumps the raw payload for tooling.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

CONTROL_TOKEN_HEADER = "X-Vibelution-Control-Token"

ACTION_LABELS = {
    "none": "无需动作",
    "reload_page": "刷新工作台页面即可生效",
    "restart_backend": "重启后端生效",
    "replace_shell": "更换桌面壳后生效",
    "reload_assistant_host": "重载个人助理生效",
}

# Assistant-host panel reasons are fixed codes; give them stable Chinese
# renderings so an unavailable panel explains itself instead of printing raw
# identifiers.
ASSISTANT_HOST_REASON_LABELS = {
    "host_not_running": "个人助理未在运行",
    "fingerprint_unreadable": "运行版本指纹不可读",
    "running_head_missing": "运行版本已被重写，需重载",
    "packaged_or_other_source": "打包版或非本仓库源码，无法判断",
}

VERDICT_LABELS = {
    "current": "各层均最新",
    "frontend_behind": "前端界面落后",
    "backend_behind": "后端代码落后",
    "backend_and_frontend_behind": "后端与前端均落后",
    "unknown": "无法确认",
}

_LIVE_TIMEOUT_SECONDS = 5.0
_RESOLVE_TIMEOUT_SECONDS = 15.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_offline_report(project_root: Path) -> dict[str, Any]:
    """Assemble the layered freshness payload from disk state only (read-only)."""
    from core.web.services.code_freshness import resolve_code_freshness

    freshness = resolve_code_freshness(project_root=project_root)
    return {
        "schemaVersion": 1,
        "mode": "offline",
        "projectRoot": str(project_root.resolve()),
        "generatedAt": _now_iso(),
        "freshness": freshness,
    }


def resolve_workbench_url(project_root: Path) -> str:
    """Resolve the running workbench address through the official desktop entry."""
    entry = PROJECT_ROOT / "scripts" / "vibelution_desktop_entry.py"
    result = subprocess.run(
        [sys.executable, str(entry), "--action", "resolve-workbench", "--output", "json"],
        cwd=str(project_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_RESOLVE_TIMEOUT_SECONDS,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"resolve-workbench failed: {(result.stderr or result.stdout).strip()[:200]}"
        )
    payload = json.loads(result.stdout or "{}")
    url = str(payload.get("workbenchUrl") or "").strip()
    if not url.startswith("http://127.0.0.1:") and not url.startswith("http://localhost:"):
        raise RuntimeError("resolve-workbench returned no loopback workbench URL")
    return url.rstrip("/")


def fetch_json(url: str, *, token: str = "", timeout: float = _LIVE_TIMEOUT_SECONDS) -> dict[str, Any]:
    headers = {CONTROL_TOKEN_HEADER: token} if token else {}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - loopback only
        return json.loads(response.read().decode("utf-8"))


def build_live_report(project_root: Path) -> dict[str, Any]:
    """Ask the running backend for its own freshness verdict.

    The control token is fetched only to authenticate the freshness read and is
    never copied into the returned report.
    """
    base_url = resolve_workbench_url(project_root)
    token_payload = fetch_json(f"{base_url}/api/control-token")
    token = str((token_payload or {}).get("controlToken") or "").strip()
    if not token:
        raise RuntimeError("control token endpoint returned no token")
    freshness = fetch_json(f"{base_url}/api/runtime/code-freshness", token=token)
    return {
        "schemaVersion": 1,
        "mode": "live",
        "projectRoot": str(project_root.resolve()),
        "workbenchUrl": base_url,
        "generatedAt": _now_iso(),
        "freshness": freshness,
    }


def render_layer_line(label: str, panel: dict[str, Any], layer: dict[str, Any]) -> str:
    """One human line for one layer: current / behind (how far) / unknown."""
    action = str(layer.get("action") or "none")
    if not panel.get("available", True):
        reason = str(panel.get("reason") or "")
        # Assistant-host reasons are fixed codes unique to that panel; map them
        # so an unavailable panel explains itself in plain language.
        reason = ASSISTANT_HOST_REASON_LABELS.get(reason, reason or "没有可用数据")
        return f"{label}：无法确认（{reason}）"
    if panel.get("reason") == "covered_by_desktop_shell":
        # Packaged host: its code updates with the desktop shell itself, so the
        # shell line above already answers "is it behind".
        return f"{label}：打包版随桌面壳更新（是否落后见桌面壳一行）"
    if action == "restart_backend":
        behind = panel.get("behindCount")
        behind_text = f"落后 {behind} 个提交" if isinstance(behind, int) and behind > 0 else "落后磁盘最新代码"
        return f"{label}：{behind_text}，需重启后端生效"
    if action == "replace_shell":
        return f"{label}：桌面壳不是最新（{panel.get('reason') or 'stale'}），需更换桌面壳生效"
    if action == "reload_assistant_host":
        behind_text = "运行版本已被重写" if panel.get("reason") == "running_head_missing" else "运行代码落后磁盘最新"
        return f"{label}：{behind_text}，需重载个人助理生效（桌面端会停止并重新启动个人助理）"
    if action == "reload_page":
        return (
            f"{label}：界面 release {panel.get('servingRelease') or '?'} 落后于 "
            f"{panel.get('activeRelease') or '?'}，刷新页面即可生效"
            "（运行中的工作台会自动切换）"
        )
    if action == "none" and layer.get("current"):
        return f"{label}：最新，无需动作"
    return f"{label}：{str(panel.get('reason') or '状态未知')}，建议动作：{ACTION_LABELS.get(action, action)}"


def render_human(report: dict[str, Any]) -> str:
    freshness = report.get("freshness") if isinstance(report.get("freshness"), dict) else {}
    mode_text = "在线（运行中的工作台）" if report.get("mode") == "live" else "离线（磁盘指纹与仓库状态）"
    verdict = str(freshness.get("verdict") or "unknown")
    lines = [
        f"代码新鲜度报告（{mode_text}）：总体——{VERDICT_LABELS.get(verdict, verdict)}",
    ]
    backend = freshness.get("backend") if isinstance(freshness.get("backend"), dict) else {}
    frontend = freshness.get("frontend") if isinstance(freshness.get("frontend"), dict) else {}
    shell = freshness.get("desktopShell") if isinstance(freshness.get("desktopShell"), dict) else {}
    assistant = freshness.get("assistantHost") if isinstance(freshness.get("assistantHost"), dict) else {}
    layers = freshness.get("layers") if isinstance(freshness.get("layers"), dict) else {}
    lines.append(render_layer_line("后端", backend, layers.get("backend") if isinstance(layers.get("backend"), dict) else {}))
    lines.append(render_layer_line("前端界面", frontend, layers.get("frontend") if isinstance(layers.get("frontend"), dict) else {}))
    lines.append(render_layer_line("桌面壳", shell, layers.get("desktopShell") if isinstance(layers.get("desktopShell"), dict) else {}))
    lines.append(render_layer_line("个人助理宿主", assistant, layers.get("assistantHost") if isinstance(layers.get("assistantHost"), dict) else {}))
    required = str(freshness.get("requiredAction") or "none")
    lines.append(f"总体建议：{ACTION_LABELS.get(required, required)}")
    if report.get("mode") == "live" and report.get("workbenchUrl"):
        lines.append(f"数据来源：{report['workbenchUrl']} 的运行中后端")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=PROJECT_ROOT)
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the raw payload instead of the human summary (never includes tokens).",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Ask the running workbench backend instead of reading disk state.",
    )
    args = parser.parse_args(argv)
    try:
        report = build_live_report(args.project) if args.live else build_offline_report(args.project)
    except (RuntimeError, OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        target = "运行中的工作台" if args.live else "磁盘状态"
        print(f"无法生成报告（{target}不可用）：{str(exc)[:200]}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_human(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
