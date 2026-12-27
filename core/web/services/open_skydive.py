"""Valen-Team Open Skydive v0.6.6 private MCP. Cua remains the only input driver."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

from core.infrastructure.cua_driver_client import CuaDriverClient, CuaDriverError, CuaDriverCancelledError
from .personal_assistant_computer_driver import ComputerBlocked, Connection

ACTIONS = frozenset({"skydive_observe", "skydive_mark", "skydive_arrow", "skydive_clear", "skydive_stop"})


def _blocked():
    raise ComputerBlocked("未收到 Open Skydive 的有效共享或操作回执。请检查 0.6.6 桌面端、本地 MCP 发现和共享状态。",
                          "No valid Open Skydive receipt. Check desktop 0.6.6, local MCP discovery and sharing.")


def _entry() -> Path:
    raw = os.environ.get("VIBELUTION_OPEN_SKYDIVE", "")
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    choices = [Path(raw)] if raw else [
        local / "Vibelution/Tools/open-skydive/0.6.6/Open Skydive.exe",
        local / "Programs/Open Skydive/Open Skydive.exe",
    ]
    for path in choices:
        if not path.is_absolute() or not path.is_file() or path.is_symlink():
            continue
        if (os.name == "nt" and path.name.casefold() == "open skydive.exe") or (
                path.name == "mcp.mjs" and path.parent.name == "desktop"):
            return path.resolve()
    raise ComputerBlocked("未配置 Open Skydive 0.6.6，请将 VIBELUTION_OPEN_SKYDIVE 指向原版程序或 desktop/mcp.mjs。",
                          "Configure VIBELUTION_OPEN_SKYDIVE with the original 0.6.6 executable or desktop/mcp.mjs.")


class OpenSkydiveClient(CuaDriverClient):
    server_identity = ("open-skydive", "0.6.6")

    def launch_spec(self):
        # Do not pass through endpoint/token overrides, model keys or injected Node options.
        keys = ("HOME", "PATH", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "SYSTEMROOT", "WINDIR",
                "TEMP", "TMP", "TMPDIR", "XDG_CONFIG_HOME", "LANG", "SYSTEMDRIVE", "PROGRAMFILES")
        env = {key: os.environ[key] for key in keys if key in os.environ}
        env.update(SKYDIVE_MCP_PRIVATE="1", SKYDIVE_MCP_BRIDGE_ONLY="1", DO_NOT_TRACK="1")
        if Path(self._binary_path).name == "mcp.mjs":
            node = shutil.which("node")
            if not node or not Path(node).is_absolute() or Path(node).name.lower() not in {"node", "node.exe"}:
                _blocked()
            return [node, self._binary_path], env
        return [self._binary_path, "--skydive-mcp"], env


def request(action, x=None, y=None, to_x=None, to_y=None):
    if action == "skydive_observe":
        return action, {}
    if action == "skydive_stop":
        return action, {"clear": True}
    if action not in ACTIONS:
        _blocked()
    item = {"name": action.removeprefix("skydive_")}
    if action != "skydive_clear":
        points = dict(x=x, y=y)
        if action == "skydive_arrow":
            points.update(x2=to_x, y2=to_y)
        if any(type(v) is not int or not 0 <= v <= 1000 for v in points.values()):
            raise ComputerBlocked("标注坐标应为 0–1000 的整数。", "Use integer coordinates from 0 to 1000.")
        item.update(points)
    return "skydive_annotate", {"actions": [item]}


def decode(action, raw):
    blocks = raw.get("content")
    if (raw.get("isError") or not isinstance(blocks, list)
            or len(blocks) != (2 if action == "skydive_observe" else 1)
            or not all(isinstance(block, dict) for block in blocks)):
        _blocked()
    last = blocks[-1]
    text = last.get("text")
    if last.get("type") != "text" or not isinstance(text, str) or len(text) > 16000:
        _blocked()
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        _blocked()
    if not isinstance(data, dict):
        _blocked()
    if action == "skydive_observe":
        privacy = data.get("privacy")
        if (data.get("source") != "bridge" or data.get("captureScope") != "desktop-shared"
                or not isinstance(privacy, dict) or privacy.get("paused") is not False
                or blocks[0].get("type") != "image" or data.get("mimeType") != blocks[0].get("mimeType")):
            _blocked()
        return [blocks[0]]
    if data.get("mode") != "live":
        _blocked()
    if action == "skydive_stop":
        if data.get("stopped") is not True:
            _blocked()
    elif type(data.get("count")) is not int or data["count"] != 1:
        _blocked()
    return []


class SkydiveConnection(Connection):
    def create_client(self):
        return OpenSkydiveClient(_entry(), timeout_seconds=12)

    def perform(self, action, *points):
        name, arguments = request(action, *points)
        try:
            return decode(action, self._call(name, arguments))
        except CuaDriverCancelledError:
            raise
        except (CuaDriverError, OSError):
            _blocked()
