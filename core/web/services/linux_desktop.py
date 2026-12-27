"""Ordinary Agent adapter for local Linux X11 accessible controls.

Use the same lease, cancel-aware pipes and owned-process retirement as Cua.
The driver runs under the distribution's isolated Python for its GI bindings.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from core.infrastructure.cua_driver_client import (
    CuaDriverCancelledError,
    CuaDriverClient,
    CuaDriverError,
)

from .personal_assistant_computer_driver import (
    ComputerBlocked,
    Connection,
    process_identity,
)

_CONTROLS = {"click", "set_value", "type_text"}


def check_action(action, screenshot, steps):
    names = (
        [s.get("action") if isinstance(s, dict) else None for s in steps or []]
        if action == "sequence"
        else [action]
    )
    if screenshot or (action != "observe" and (not names or any(n not in _CONTROLS for n in names))):
        raise ComputerBlocked(
            "Linux 仅支持读取控件、点击按钮和编辑文本，可用 sequence。查看共享画面请使用 skydive_observe。",
            "Linux supports control inspection, button clicks and text edits, including sequences. "
            "Use skydive_observe for a shared image.",
        )


class LinuxClient(CuaDriverClient):
    server_identity = ("vibelution-atspi", "1")

    def launch_spec(self):
        keys = (
            "HOME",
            "DISPLAY",
            "XAUTHORITY",
            "XDG_RUNTIME_DIR",
            "XDG_SESSION_TYPE",
            "DBUS_SESSION_BUS_ADDRESS",
            "LANG",
            "LC_ALL",
        )
        env = {key: os.environ[key] for key in keys if key in os.environ}
        if (
            not re.fullmatch(r":[0-9]+(?:\.[0-9]+)?", env.get("DISPLAY", ""))
            or env.get("XDG_SESSION_TYPE", "x11") != "x11"
            or not env.get("DBUS_SESSION_BUS_ADDRESS", "").startswith(("unix:path=", "unix:abstract="))
        ):
            raise ComputerBlocked(
                "需要同一用户的本机 X11 桌面和会话总线。",
                "A local X11 session and session bus for the same user are required.",
            )
        # Never load third-party GTK modules or register the driver itself as a target.
        env.update(GDK_BACKEND="x11", NO_AT_BRIDGE="1", PATH="/usr/bin:/bin")
        return ["/usr/bin/python3", "-I", "-B", self._binary_path], env


class LinuxConnection(Connection):
    def create_client(self):
        return LinuxClient(
            Path(__file__).resolve().parents[2] / "infrastructure/linux_atspi_driver.py", timeout_seconds=8
        )

    def _request(self, name, **args):
        try:
            result = self._call(name, args)
        except CuaDriverCancelledError:
            raise
        except (CuaDriverError, OSError):
            raise ComputerBlocked(
                "Linux 控件驱动不可用或已超时。请检查系统 Python、AT-SPI、Wnck 和 X11。",
                "Linux driver unavailable or timed out. Check system Python, AT-SPI, Wnck and X11.",
            ) from None
        if result.get("status") == "manual":
            raise CuaDriverCancelledError("Manual takeover")
        if result.get("status") != "ok":
            raise ComputerBlocked(
                "无法确认 Linux 目标窗口、控件或操作结果。请重新观察，不要自动重试。",
                "Cannot confirm the Linux window, control or action. Observe again. Do not retry automatically.",
            )
        return result

    def windows(self):
        return self._request("windows")["windows"]

    def snapshot(self, window, *, images=False):
        if images or process_identity(window["pid"]) != (window["birth"], window["executable"]):
            raise ComputerBlocked(
                "窗口进程已变化或请求了不支持的截图。", "Process changed or screenshot unsupported."
            )
        return self._request("snapshot", pid=window["pid"], xid=window["hwnd"], title=window["title"])["snapshot"]

    def act(self, window, action, element, text):
        if (
            action not in _CONTROLS
            or not element
            or action not in element.get("actions", ())
            or process_identity(window["pid"]) != (window["birth"], window["executable"])
        ):
            raise ComputerBlocked(
                "目标控件不支持此操作或进程已变化。", "Unsupported control action or process changed."
            )
        expected = None
        if action != "click":
            expected = (element["value"] if action == "type_text" else "") + text
            if len(expected) > 8000:
                raise ComputerBlocked("输入后文本过长。", "Resulting text would be too long.")
        self._request(
            "act",
            pid=window["pid"],
            xid=window["hwnd"],
            title=window["title"],
            control=element["control_id"],
            action=action,
            value=expected,
        )
        return expected
