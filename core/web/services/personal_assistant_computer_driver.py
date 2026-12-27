"""Pinned Windows CUA adapter. Only background, explicitly addressed input.

Tokens belong to one driver snapshot. The service therefore resolves its own
short-lived element ids against a fresh snapshot before dispatching input.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import re
import os
from pathlib import Path
import secrets
import tempfile
import threading

import psutil

from config.paths import PROJECT_ROOT
from core.infrastructure.cua_driver_client import CuaDriverClient
from core.infrastructure.file_lock import locked_sidecar
from core.infrastructure.native_runtime import is_launcher_assistant_process
from vibelution_storage import (
    ProjectIdentityError, ProjectStorageMigrationStateError, resolve_active_project_storage_paths,
)
from .i18n import get_web_language, text_for


# Pinned Windows driver reports these successful background deliveries as
# text only. Never interpret arbitrary text or a refusal as an action receipt.
_DELIVERED = {
    "double_click": r"✅ (?:Posted|Injected) double-click to pid {pid} at ",
    "right_click": r"✅ (?:Posted|Injected) right-click to pid {pid} at ",
    "drag": r"✅ (?:Posted drag to pid|Sent drag via synthetic-pen injection on pid) {pid} ",
    "hotkey": r"✅ Pressed [^\r\n]+ on pid {pid} via ",
    "scroll": r"✅ Scrolled pid {pid} ",
    "set_value": r"✅ Set AXValue on \[\d+\] \(UIA ",
}


class ComputerBlocked(ValueError):
    def __init__(self, message: str, en: str | None = None):
        super().__init__(message)
        self.message_pair = (message, message if en is None else en)

    def __str__(self) -> str:
        return text_for(get_web_language(), zh=self.message_pair[0], en=self.message_pair[1])


def driver_binary(*, allow_installed=False) -> Path:
    if os.name != "nt":
        raise ComputerBlocked("电脑操作目前仅支持 Windows。", "Computer control currently supports Windows only.")
    raw = os.environ.get("VIBELUTION_COMPUTER_CUA_DRIVER", "")
    if not raw:
        data_home = os.environ.get("VIBELUTION_DATA_HOME", "")
        try:
            home = Path(data_home) if data_home else resolve_active_project_storage_paths(PROJECT_ROOT).data
        except (ProjectIdentityError, ProjectStorageMigrationStateError):
            raise ComputerBlocked("当前实例存储尚未就绪，请检查存储配置后重试。", "The current instance storage is not ready. Check the storage configuration and try again.") from None
        candidates = [home / "runtime" / "computer-cua-driver.json"] if home.is_absolute() else []
        legacy = os.environ.get("VIBELUTION_DESKTOP_CUA_CONFIG", "")
        if legacy:
            candidates.append(Path(legacy))
        elif home.is_absolute():
            candidates.append(home / "runtime" / "desktop-cua-scope.json")
        for config in candidates:
            if config.is_absolute() and config.is_file() and config.stat().st_size <= 16000:
                raw = str(json.loads(config.read_text(encoding="utf-8")).get("binaryPath") or "")
                if raw:
                    break
        # The Launcher has its own data root, so it cannot discover a driver
        # configured by an unrelated Workbench project. Reuse the fixed local
        # installation for the Launcher or an authorized desktop tool after its own
        # explicit configuration candidates. The MCP client verifies version.
        if not raw and not legacy and (allow_installed or is_launcher_assistant_process()):
            local_app_data = Path(os.environ.get("LOCALAPPDATA", ""))
            if local_app_data.is_absolute():
                raw = str(local_app_data / "Vibelution" / "Tools" / "cua-driver" / "0.36.0" / "cua-driver.exe")
    binary = Path(raw)
    if (not raw or not binary.is_absolute() or not binary.is_file()
            or binary.name.lower() != "cua-driver.exe" or binary.is_symlink()):
        raise ComputerBlocked("尚未配置固定版 cua-driver 0.36.0，请配置电脑操作驱动后重试。", "The pinned cua-driver 0.36.0 is not configured. Configure the computer control driver and try again.")
    return binary.resolve()


def process_identity(pid: int) -> tuple[float, str]:
    try:
        process = psutil.Process(pid)
        return process.create_time(), process.exe()
    except psutil.Error:
        raise ComputerBlocked("窗口进程已退出或不可访问，请重新选择窗口。", "The window process has exited or is inaccessible. Select the window again.") from None


def last_input_tick() -> int:
    """OS-wide human input signal. Background UIA/SendMessage does not inject it."""
    if os.name != "nt":
        raise ComputerBlocked("电脑操作目前仅支持 Windows。", "Computer control currently supports Windows only.")

    class LastInput(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    value = LastInput()
    value.cbSize = ctypes.sizeof(value)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(value)):
        raise ComputerBlocked("无法确认人工接管状态，已停止电脑输入。", "Manual takeover status could not be verified. Computer input has stopped.")
    return int(value.dwTime)


def desktop_lease():
    lock = Path(tempfile.gettempdir()) / "Vibelution-desktop-cua" / "control.lock"
    return locked_sidecar(lock, lock_path=lock, timeout=0)


class Connection:
    def __init__(self, checker, *, allow_installed=False):
        self.allow_installed = allow_installed
        self.checker = checker
        self.driver = None
        self.lease = None
        self.session = "assistant-window-" + secrets.token_hex(12)
        self._state = threading.Lock()
        self._retirement = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self._closing = False

    def create_client(self):
        binary = driver_binary(allow_installed=True) if self.allow_installed else driver_binary()
        return CuaDriverClient(binary, timeout_seconds=12)

    def __enter__(self):
        client = self.create_client()
        lease = desktop_lease()
        lease.__enter__()
        self.lease = lease
        self.driver = client
        return self

    def __exit__(self, *args):
        # Do not release the desktop lease unless owned input processes exited.
        # A close failure is propagated; the service retains this connection.
        with self._retirement:
            with self._state:
                self._closing = True
            if self.driver is not None:
                self.driver.close()
            # close() can precede an in-flight transport spawn publishing its
            # OwnedProcess. Keep the lease until that call has fully unwound,
            # then close again to positively retire the published owner.
            if not self._idle.wait(timeout=15):
                raise ComputerBlocked("输入调用尚未退出，继续保留桌面锁。", "The input call has not exited. The desktop lock is being retained.")
            if self.driver is not None:
                self.driver.close()
            if self.lease is not None:
                self.lease.__exit__(*args)
                self.lease = None

    def _call(self, name: str, arguments: dict):
        with self._state:
            if self._closing or not self._idle.is_set():
                raise ComputerBlocked("输入执行器已经停止或仍在执行。", "The input executor has stopped or is still running.")
            self._idle.clear()
        try:
            return self.driver.call(name, arguments, cancel_checker=self.checker)
        finally:
            self._idle.set()

    def rpc(self, name: str, *, accept_text: bool = False, **args):
        raw = self._call(name, {**args, "session": self.session})
        data = raw.get("structuredContent")
        if data is None and name in _DELIVERED and type(args.get("pid")) is int:
            blocks = raw.get("content")
            if isinstance(blocks, list) and len(blocks) == 1 and isinstance(blocks[0], dict):
                text = blocks[0].get("text")
                if (blocks[0].get("type") == "text" and isinstance(text, str) and len(text) < 1024
                        and re.match(_DELIVERED[name].format(pid=args["pid"]), text)):
                    data = {"verified": False, "effect": "unverifiable"}
        # The pinned Windows page(query_dom) reader returns MCP text only.
        # Do not reinterpret an absent structured action receipt as success.
        if data is None and accept_text and name == "page" and args.get("action") == "query_dom":
            blocks = raw.get("content", [])
            if isinstance(blocks, list) and blocks and all(
                    isinstance(block, dict) and block.get("type") == "text"
                    and isinstance(block.get("text"), str) for block in blocks):
                value = "\n".join(block["text"] for block in blocks)
                if len(value) <= 64000:
                    data = {"text": value}
        if (raw.get("isError") or not isinstance(data, dict) or data.get("isError")
                or data.get("ok") is False or data.get("refusal")
                or data.get("status") in {"refused", "blocked", "error"}
                or data.get("effect") == "refused" or data.get("error")):
            raise ComputerBlocked("驱动拒绝操作，可能检测到人工操作或不支持后台输入；没有自动重试或切换前台。", "The driver refused the action, possibly due to human activity or unsupported background input. No automatic retry or foreground switch was attempted.")
        return data, raw.get("content", [])

    def windows(self, *, on_screen_only: bool = False) -> list[dict]:
        data, _ = self.rpc("list_windows", on_screen_only=on_screen_only)
        return data.get("windows", [])

    def snapshot(self, window: dict, *, images: bool = False) -> dict:
        birth, executable = process_identity(window["pid"])
        if birth != window["birth"] or executable != window["executable"]:
            raise ComputerBlocked("窗口进程身份已变化，请重新观察。", "The window process identity has changed. Observe again.")
        matches = [row for row in self.windows() if row.get("pid") == window["pid"]
                   and row.get("window_id") == window["hwnd"]]
        if len(matches) != 1:
            raise ComputerBlocked("目标窗口已关闭，请重新观察。", "The target window has closed. Observe again.")
        data, content = self.rpc("get_window_state", pid=window["pid"], window_id=window["hwnd"],
                                 tree_format="elements", include_screenshot=images,
                                 max_elements=200, timeout_ms=3000)
        elements = data.get("elements")
        if not isinstance(elements, list):
            raise ComputerBlocked("窗口未提供可核对的控件信息。", "The window did not provide verifiable control information.")
        normalized = [{key: row.get(key) for key in ("role", "label", "value", "actions", "frame", "parent_index")}
                      for row in elements if isinstance(row, dict)]
        fingerprint = hashlib.sha256(json.dumps(normalized, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        incomplete = data.get("truncated") is True or data.get("degraded") is True or (
            isinstance(data.get("returned_element_count"), int)
            and isinstance(data.get("total_element_count"), int)
            and data["returned_element_count"] < data["total_element_count"])
        pictures = [block for block in content if isinstance(block, dict) and block.get("type") == "image"]
        if not pictures:
            pictures = [{"type": "image", "mimeType": row.get("mime_type"), "data": row.get("data_base64")}
                        for row in data.get("images", []) if isinstance(row, dict)]
        if images and data.get("screenshot_frame_valid") is False:
            raise ComputerBlocked("窗口截图未通过有效性检查，请重新观察。", "The window screenshot failed validation. Observe the window again.")
        snapshot_id = data.get("snapshot_id")
        capture = data.get("capture_id")
        return {"elements": elements, "fingerprint": fingerprint, "incomplete": incomplete, "images": pictures,
                "capture_id": capture if isinstance(capture, str) else "",
                "size": (data.get("screenshot_width"), data.get("screenshot_height")),
                "snapshot_id": snapshot_id if isinstance(snapshot_id, str) and snapshot_id else ""}

    def click_at(self, window: dict, x: int, y: int, capture_id: str = "") -> None:
        """Background pixel click at window-local screenshot coordinates.

        capture_id (when present) makes the driver admit x/y against the exact
        capture the caller read, so stale coordinates fail closed.
        """
        args = {"pid": window["pid"], "window_id": window["hwnd"], "delivery_mode": "background",
                "x": x, "y": y}
        if capture_id:
            args["capture_id"] = capture_id
        self.rpc("click", **args)

    def gesture(self, window: dict, action: str, x: int, y: int, to_x: int | None,
                to_y: int | None) -> None:
        if action not in {"right_click", "double_click", "drag"}:
            raise ComputerBlocked("手势或窗口画面凭据无效。", "Invalid gesture or window capture.")
        coordinates = (dict(from_x=x, from_y=y, to_x=to_x, to_y=to_y)
                       if action == "drag" else dict(x=x, y=y))
        self.rpc(action, pid=window["pid"], window_id=window["hwnd"],
                 delivery_mode="background", **coordinates)

    def hotkey(self, window: dict, keys: list[str]) -> None:
        self.rpc("hotkey", pid=window["pid"], window_id=window["hwnd"],
                 delivery_mode="background", keys=list(keys))

    def act(self, window: dict, action: str, element: dict | None, text: str) -> str | None:
        args = {"pid": window["pid"], "window_id": window["hwnd"], "delivery_mode": "background"}
        if action == "scroll":
            self.rpc("scroll", **args, direction=text, amount=3, by="line")
            return
        token = (element or {}).get("element_token")
        if not isinstance(token, str) or not token:
            raise ComputerBlocked("目标控件无法可靠定位，请重新观察。", "The target control could not be located reliably. Observe the window again.")
        if action == "click":
            self.rpc("click", **args, element_token=token)
        elif action in {"set_value", "type_text"}:
            if (str(element.get("role", "")).lower() not in {"edit", "textinput", "document"}
                    or "set_value" not in element.get("actions", [])):
                raise ComputerBlocked("仅允许设置可访问性接口支持的文本编辑控件。", "Only text editing controls supported by the accessibility interface can be set.")
            if action == "type_text":
                value = element.get("value")
                if not isinstance(value, str) or len(value) + len(text) > 8000:
                    raise ComputerBlocked("无法核对原有文本，不会按焦点盲目输入；可使用明确替换文本。", "The existing text could not be verified, so input will not be sent blindly to the focused control. Use explicit text replacement instead.")
                text = value + text
            self.rpc("set_value", **args, element_token=token, value=text)
            return text
        else:
            raise ComputerBlocked("不支持该电脑操作。", "This computer action is not supported.")
