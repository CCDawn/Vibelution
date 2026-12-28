"""Short-lived X11 driver. Only the parent owns the desktop lease and approvals.

Run with isolated system Python for GI. No socket listener, clipboard, focus
requests, global mouse/keyboard injection, arbitrary D-Bus calls or shell.
"""

from __future__ import annotations

import ctypes as c
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import gi

gi.require_version("Atspi", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("Wnck", "3.0")
from gi.repository import Atspi, GLib, Gtk, Wnck

MAX_NODES = 200
State = Atspi.StateType
Role = Atspi.Role


class IdleInfo(c.Structure):
    _fields_ = [
        ("window", c.c_ulong),
        ("state", c.c_int),
        ("kind", c.c_int),
        ("until", c.c_ulong),
        ("idle", c.c_ulong),
        ("mask", c.c_ulong),
    ]


class Activity:
    """Compare elapsed idle time, without observing any keys, buttons or positions."""

    def __init__(self):
        x = c.CDLL("libX11.so.6")
        x.XOpenDisplay.restype = c.c_void_p
        x.XDefaultRootWindow.argtypes = [c.c_void_p]
        x.XDefaultRootWindow.restype = c.c_ulong
        self.display = x.XOpenDisplay(None)
        if not self.display:
            raise ValueError
        self.root = x.XDefaultRootWindow(self.display)
        self.query = c.CDLL("libXss.so.1").XScreenSaverQueryInfo
        self.query.argtypes = [c.c_void_p, c.c_ulong, c.POINTER(IdleInfo)]
        self.initial = self._last_input()

    def _last_input(self):
        info = IdleInfo()
        start = time.monotonic()
        if not self.query(self.display, self.root, c.byref(info)) or time.monotonic() - start > 0.05:
            raise ValueError
        return start - info.idle / 1000

    def changed(self):
        return abs(self._last_input() - self.initial) > 0.005


def _sync():
    loop = GLib.MainContext.default()
    for _ in range(128):
        if not loop.pending():
            break
        loop.iteration(False)
    screen = Wnck.Screen.get_default()
    screen.force_update()
    return screen


def clients():
    screen = _sync()
    for w in screen.get_windows()[:256]:
        pid, title = w.get_pid(), (w.get_name() or "").strip()
        if pid <= 0 or not title or len(title) > 240 or w.is_minimized() or w.is_skip_tasklist():
            continue
        if screen.get_active_workspace() and not w.is_visible_on_workspace(screen.get_active_workspace()):
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid != os.getuid():
                continue
        except OSError:
            continue
        yield {"pid": pid, "title": title, "window_id": w.get_xid(), "is_on_screen": True}


def windows():
    # Controls must uniquely identify the same process on both buses.
    visible = {}
    for w in clients():
        visible.setdefault((w["pid"], w["title"]), []).append(w["window_id"])
    desktop = Atspi.get_desktop(0)
    desktop.clear_cache()
    matches = {}
    for index in range(min(desktop.get_child_count(), 256)):
        try:
            app = desktop.get_child_at_index(index)
            pid = app.get_process_id()
            if not any(key[0] == pid for key in visible):
                continue
            app.clear_cache()
            for i in range(min(app.get_child_count(), 128)):
                node = app.get_child_at_index(i)
                node.clear_cache()
                key = (pid, (node.get_name() or "").strip())
                if (
                    key in visible
                    and node.app.bus_name == app.app.bus_name
                    and node.get_state_set().contains(State.SHOWING)
                ):
                    matches.setdefault(key, []).append(node)
        except (GLib.Error, AttributeError):
            continue
    for (pid, title), nodes in matches.items():
        ids = visible[pid, title]
        if len(nodes) == len(ids) == 1:
            try:
                app_name = Path(f"/proc/{pid}/exe").resolve(strict=True).name
            except OSError:
                continue
            yield (
                {"pid": pid, "title": title, "window_id": ids[0], "is_on_screen": True, "app_name": app_name},
                nodes[0],
            )


def _identity(node):
    return node.app.bus_name + ":" + node.path


def _button_action(node):
    if node.get_action_iface():
        for index in range(min(node.get_n_actions(), 10)):
            if node.get_action_name(index).casefold() in ("press", "click"):
                return index
    return None


def snapshot(args):
    matched = [
        (w, n)
        for w, n in windows()
        if (w["pid"], w["window_id"], w["title"]) == (args["pid"], args["xid"], args["title"])
    ]
    if len(matched) != 1:
        raise ValueError
    window, root = matched[0]
    if window.get("app_name") in {"chrome", "chromium", "chromium-browser"}:
        from linux_browser_fields import web_snapshot

        return web_snapshot(window, root, Atspi)
    elements, controls = [], {}
    pending = [(root, 0)]
    visited = set()
    while pending and len(visited) < MAX_NODES:
        node, depth = pending.pop()
        if node is None or depth > 24 or node.app.bus_name != root.app.bus_name or _identity(node) in visited:
            raise ValueError
        visited.add(_identity(node))
        node.clear_cache()
        role, state = node.get_role(), node.get_state_set()
        if role in (Role.PASSWORD_TEXT, Role.TERMINAL) or not state.contains(State.SHOWING):
            continue
        if not state.contains(State.VISIBLE) or state.contains(State.DEFUNCT):
            continue
        is_text = role in (Role.TEXT, Role.ENTRY)
        button = role in (Role.PUSH_BUTTON, Role.TOGGLE_BUTTON, Role.CHECK_BOX, Role.RADIO_BUTTON)
        if is_text or button or role in (Role.LABEL, Role.STATIC):
            identity = _identity(node)
            row = {
                "control_id": identity,
                "element_token": identity,
                "role": role.value_nick,
                "label": (node.get_name() or "")[:240],
                "actions": [],
            }
            enabled = state.contains(State.ENABLED) and state.contains(State.SENSITIVE)
            press = None
            if is_text and node.get_text_iface():
                count = Atspi.Text.get_character_count(node)
                if 0 <= count <= 8000:
                    row["value"] = Atspi.Text.get_text(node, 0, count)
                    if (
                        enabled
                        and state.contains(State.EDITABLE)
                        and not state.contains(State.READ_ONLY)
                        and node.get_editable_text_iface()
                        and isinstance(row["value"], str)
                    ):
                        row["actions"] = ["set_value", "type_text"]
            elif button and enabled:
                press = _button_action(node)
                if press is not None:
                    row["actions"] = ["click"]
                    row["checked"] = state.contains(State.CHECKED)
            elements.append(row)
            controls[identity] = (row, node, press)
        count = node.get_child_count()
        if count < 0 or count + len(pending) + len(visited) > MAX_NODES:
            raise ValueError
        pending.extend((node.get_child_at_index(i), depth + 1) for i in reversed(range(count)))
    if pending:
        raise ValueError
    key = json.dumps([window, _identity(root), elements], sort_keys=True).encode()
    return {
        "elements": elements,
        "incomplete": False,
        "images": [],
        "fingerprint": hashlib.sha256(key).hexdigest(),
    }, controls


class Driver:
    def __init__(self):
        self.expected = None
        self.activity = Activity()
        self.pixels = None

    def call(self, name, args):
        if name in ("pixel_windows", "pixel_snapshot", "pixel_action"):
            self.expected = None
            if name == "pixel_windows":
                return {"status": "ok", "windows": list(clients())}
            from linux_x11_pixels import ManualTakeover, PixelSession

            try:
                if self.pixels is None:
                    self.pixels = PixelSession(self.activity, clients)
                if name == "pixel_snapshot":
                    return {"status": "ok", "snapshot": self.pixels.snapshot(args)}
                self.pixels.act(args)
                return {"status": "ok"}
            except ManualTakeover:
                return {"status": "manual"}
            except (GLib.Error, ValueError, OSError):
                return {"status": "pixels_blocked"}
        self.pixels = None
        if name == "windows":
            return {"status": "ok", "windows": [w for w, _ in windows()]}
        if name == "snapshot":
            snap, _ = snapshot(args)
            self.expected = snap["fingerprint"]
            return {"status": "ok", "snapshot": snap}
        if name not in ("act", "browser_scroll") or not self.expected:
            raise ValueError
        expected, self.expected = self.expected, None
        fresh, controls = snapshot(args)
        if fresh["fingerprint"] != expected:
            raise ValueError
        if name == "browser_scroll":
            from linux_x11_pixels import ManualTakeover, PixelSession

            if fresh.get("modality") != "chromium_document":
                raise ValueError
            try:
                PixelSession(self.activity, clients).scroll_document(args, fresh["viewport"])
                return {"status": "ok"}
            except ManualTakeover:
                return {"status": "manual"}
        row, node, press = controls[args["control"]]
        if args["action"] not in row["actions"]:
            raise ValueError
        if self.activity.changed():
            return {"status": "manual"}
        if args["action"] == "click":
            accepted = Atspi.Action.do_action(node, press)
            # Qt queues an animated press. Wait for delivery, never re-click.
            time.sleep(0.16)
        else:
            value = args["value"]
            if not isinstance(value, str) or len(value) > 8000 or "\x00" in value:
                raise ValueError
            if fresh.get("modality") == "chromium_document":
                from linux_browser_fields import (
                    SuggestionPending,
                    field_suggestion,
                    fill,
                )
                from linux_x11_pixels import X11, ManualTakeover

                x11 = X11(self.activity)
                xid = args["xid"]
                rect = x11.target(xid)[1]

                def suggestion(pid, bounds):
                    return pid == args["pid"] and field_suggestion(node, Atspi, pid, bounds)

                def check_target():
                    screen = _sync()
                    active = screen.get_active_window()
                    if (
                        not active
                        or active.get_xid() != xid
                        or active.get_pid() != args["pid"]
                        or active.get_name() != args["title"]
                        or not x11.focused(xid)
                    ):
                        raise ValueError
                    if self.activity.changed():
                        raise ManualTakeover
                    if x11.target(xid, suggestion=suggestion)[1] != rect:
                        raise ValueError

                def guard():
                    # The popup follows the caret. X11 and AT-SPI publish its
                    # new coordinates separately. Never type during a mismatch.
                    deadline = time.monotonic() + 0.18
                    while True:
                        try:
                            return check_target()
                        except SuggestionPending:
                            if time.monotonic() >= deadline:
                                raise
                            time.sleep(0.012)

                try:
                    fill(node, args, row["value"], Atspi, x11, guard)
                    return {"status": "ok"}
                except ManualTakeover:
                    return {"status": "manual"}
                except (GLib.Error, ValueError, OSError):
                    return {"status": "field_blocked"}
            accepted = Atspi.EditableText.set_text_contents(node, value)
        return {"status": "ok" if accepted else "unconfirmed"}


def main():
    Gtk.init([])
    Atspi.init()
    Atspi.set_timeout(650, 1200)
    driver = Driver()
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        if method == "notifications/initialized":
            continue
        try:
            if method == "initialize":
                result = {"serverInfo": {"name": "vibelution-atspi", "version": "1"}}
            elif method == "tools/call":
                params = request["params"]
                result = driver.call(params["name"], params["arguments"])
            else:
                raise ValueError
        except (GLib.Error, ValueError, KeyError, TypeError, IndexError, AttributeError, OSError):
            result = {"status": "blocked"}
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
