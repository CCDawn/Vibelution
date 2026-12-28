"""Ordinary Agent adapter for local Linux X11 controls and window pixels.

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
_PIXELS = {"click_at", "right_click", "double_click", "drag", "scroll"}


# Pixel views do not have AT-SPI's terminal/password role filters.
_PRIVATE_APPS = frozenset(
    {
        "konsole",
        "gnome-terminal-server",
        "xfce4-terminal",
        "xterm",
        "alacritty",
        "kitty",
        "wezterm-gui",
        "foot",
        "tilix",
        "kgx",
        "ptyxis",
        "keepassxc",
        "1password",
        "bitwarden",
        "polkit-kde-authentication-agent-1",
        "polkit-gnome-authentication-agent-1",
        "kscreenlocker_greet",
    }
)


def check_action(action, screenshot, steps):
    if action in {"observe", "browser"} or (action in _PIXELS and not screenshot):
        return
    names = (
        [s.get("action") if isinstance(s, dict) else None for s in steps or []]
        if action == "sequence"
        else [action]
    )
    if screenshot or not names or any(n not in _CONTROLS for n in names):
        raise ComputerBlocked(
            "Linux 支持控件操作及单独的像素点击、拖拽和滚动。像素操作请先用 observe 和 screenshot=true 观察窗口。",
            "Linux supports controls and standalone pixel gestures. "
            "Observe the target with screenshot=true before each pixel gesture.",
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
        env.update(GDK_BACKEND="x11", GDK_SCALE="1", NO_AT_BRIDGE="1", PATH="/usr/bin:/bin")
        return ["/usr/bin/python3", "-I", "-B", self._binary_path], env


class LinuxConnection(Connection):
    def __init__(self, checker, *, allow_installed=False, pixels=False):
        super().__init__(checker, allow_installed=allow_installed)
        self.pixels = pixels
        self.capture = None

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
        if result.get("status") == "field_blocked":
            raise ComputerBlocked(
                "请核对网页焦点和字段内容，输入可能未完成。Chrome 仅支持 1–128 个可打印 ASCII 字符，请先重新观察。",
                "Check field focus and contents. Input may be partial. Chrome supports 1–128 printable ASCII characters.",
            )
        if result.get("status") == "pixels_blocked":
            raise ComputerBlocked(
                "窗口被遮挡、位置或画面改变、超出屏幕或不支持定向输入。请核对窗口并重新截图，不要盲目重放。",
                "Window covered, moved, changed, off screen or unsupported. Check the target and observe again.",
            )
        if result.get("status") != "ok":
            raise ComputerBlocked(
                "无法确认 Linux 目标窗口、控件或操作结果。请重新观察，不要自动重试。",
                "Cannot confirm the Linux window, control or action. Observe again. Do not retry automatically.",
            )
        return result

    def windows(self):
        return self._request("pixel_windows" if self.pixels else "windows")["windows"]

    @staticmethod
    def _target(window):
        if process_identity(window["pid"]) != (window["birth"], window["executable"]):
            raise ComputerBlocked("窗口进程已变化。", "Window process changed.")
        return {"pid": window["pid"], "xid": window["hwnd"], "title": window["title"]}

    def snapshot(self, window, *, images=False):
        self.capture = None
        app = Path(window["executable"]).name.lower()
        if images and (app in _PRIVATE_APPS or app.startswith("pinentry")):
            raise ComputerBlocked("不能读取此类敏感窗口的画面。", "This sensitive window cannot be captured.")
        snap = self._request("pixel_snapshot" if images else "snapshot", **self._target(window))["snapshot"]
        if images:
            self.capture = snap["capture_id"]
        return snap

    def click_at(self, window, x, y, capture_id):
        if not capture_id or capture_id != self.capture:
            raise ComputerBlocked("窗口画面已失效。", "Window image expired.")
        self.gesture(window, "click_at", x, y, None, None)

    def gesture(self, window, action, x, y, to_x, to_y, *, direction=None):
        capture, self.capture = self.capture, None
        if action not in _PIXELS or not capture:
            raise ComputerBlocked("像素操作需要新的窗口截图。", "A fresh window screenshot is required.")
        self._request(
            "pixel_action",
            **self._target(window),
            action=action,
            capture=capture,
            x=x,
            y=y,
            to_x=to_x,
            to_y=to_y,
            direction=direction,
        )

    def browser_scroll(self, window, direction):
        self._request("browser_scroll", **self._target(window), direction=direction)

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
