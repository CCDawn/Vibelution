"""Single-window X11 frames and addressed mouse events. No global input or focus changes."""

from __future__ import annotations

import base64
import ctypes as c
import hashlib
import json
import signal
import time

_WHEEL = {"up": 4, "down": 5, "left": 6, "right": 7}
_Window = c.c_ulong
_Display = c.c_void_p
_WindowList = c.POINTER(_Window)
_PRESS, _RELEASE, _MOTION = 4, 5, 6
_BUTTON_PRESS, _BUTTON_RELEASE, _POINTER_MOTION = 1 << 2, 1 << 3, 1 << 6
_BUTTON1_MOTION, _BUTTON_MOTION = 1 << 8, 1 << 13


class _MouseEvent(c.Structure):
    # XButtonEvent and XMotionEvent have identical layouts through state.
    # The motion hint and its padding are zero, and XEvent is 24 longs.
    _fields_ = [
        ("type", c.c_int),
        ("serial", c.c_ulong),
        ("send_event", c.c_int),
        ("display", _Display),
        ("window", _Window),
        ("root", _Window),
        ("subwindow", _Window),
        ("time", c.c_ulong),
        ("x", c.c_int),
        ("y", c.c_int),
        ("x_root", c.c_int),
        ("y_root", c.c_int),
        ("state", c.c_uint),
        ("button", c.c_uint),
        ("same_screen", c.c_int),
    ]


class _Event(c.Union):
    _fields_ = [("mouse", _MouseEvent), ("pad", c.c_long * 24)]


class X11:
    def __init__(self, activity):
        import gi

        gi.require_version("GdkX11", "3.0")
        from gi.repository import Gdk, GdkX11

        self.gdk = Gdk
        self.lookup = GdkX11.X11Window.foreign_new_for_display
        self.display, self.root = activity.display, activity.root
        self.lib = c.CDLL("libX11.so.6")
        self.lib.XQueryTree.argtypes = [
            _Display,
            _Window,
            _WindowList,
            _WindowList,
            c.POINTER(_WindowList),
            c.POINTER(c.c_uint),
        ]
        self.lib.XFree.argtypes = [c.c_void_p]
        self.lib.XSendEvent.argtypes = [_Display, _Window, c.c_int, c.c_long, c.POINTER(_Event)]
        self.lib.XSync.argtypes = [_Display, c.c_int]
        self.lib.XKeysymToKeycode.argtypes = [_Display, c.c_ulong]
        self.lib.XKeysymToKeycode.restype = c.c_ubyte
        self.lib.XkbKeycodeToKeysym.argtypes = [_Display, c.c_ubyte, c.c_int, c.c_int]
        self.lib.XkbKeycodeToKeysym.restype = c.c_ulong
        self.lib.XGetInputFocus.argtypes = [_Display, _WindowList, c.POINTER(c.c_int)]

    def focused(self, xid):
        window, revert = _Window(), c.c_int()
        self.lib.XGetInputFocus(self.display, c.byref(window), c.byref(revert))
        return window.value == xid

    def printable_keys(self, text):
        # Look up every key before touching the field. No layout remapping,
        # shortcuts, control characters or global key events.
        if not 1 <= len(text) <= 128 or not text.isascii() or not text.isprintable():
            raise ValueError
        keys = {}
        for ch in set(text):
            code = self.lib.XKeysymToKeycode(self.display, ord(ch))
            for shift in (0, 1):
                if code and self.lib.XkbKeycodeToKeysym(self.display, code, 0, shift) == ord(ch):
                    keys[ch] = code, shift
                    break
            else:
                raise ValueError
        return keys

    def key(self, xid, mapping):
        code, shift = mapping
        if not self.focused(xid):
            raise ValueError
        # XKeyEvent has the same layout as XButtonEvent through same_screen.
        for kind, mask in ((2, 1), (3, 2)):
            ev = _Event(
                mouse=_MouseEvent(
                    kind,
                    0,
                    1,
                    self.display,
                    xid,
                    self.root,
                    0,
                    int(time.monotonic() * 1000) & 0xFFFFFFFF,
                    0,
                    0,
                    0,
                    0,
                    shift,
                    code,
                    1,
                )
            )
            if not self.lib.XSendEvent(self.display, xid, False, mask, c.byref(ev)):
                raise ValueError
        self.lib.XSync(self.display, False)

    def _above(self, xid):
        # Include window-manager frames and override-redirect popups. XQueryTree
        # orders siblings bottom to top. Never read another window's pixels.
        child = xid
        for _ in range(12):
            parent, _ = self._tree(child)
            if not parent:
                raise ValueError
            _, siblings = self._tree(parent)
            yield from siblings[siblings.index(child) + 1 :]
            if parent == self.root:
                return
            child = parent
        raise ValueError

    def _tree(self, xid):
        root, parent, children, count = _Window(), _Window(), _WindowList(), c.c_uint()
        if not self.lib.XQueryTree(
            self.display, xid, c.byref(root), c.byref(parent), c.byref(children), c.byref(count)
        ):
            raise ValueError
        try:
            if root.value != self.root or count.value > 4096:
                raise ValueError
            return parent.value, children[: count.value] if count.value else []
        finally:
            if children:
                self.lib.XFree(children)

    def _window(self, xid):
        if not xid or xid == self.root:
            raise ValueError
        window = self.lookup(self.gdk.Display.get_default(), xid)
        if not window or window.get_scale_factor() != 1:
            raise ValueError
        ok, x, y = window.get_origin()
        if not ok:
            raise ValueError
        return window, (x, y, window.get_width(), window.get_height())

    def _window_pid(self, xid):
        # Gdk.property_get cannot marshal the returned storage in PyGObject.
        atom = c.c_ulong
        self.lib.XInternAtom.argtypes = [_Display, c.c_char_p, c.c_int]
        self.lib.XInternAtom.restype = atom
        prop = self.lib.XInternAtom(self.display, b"_NET_WM_PID", True)
        if not prop:
            raise ValueError
        self.lib.XGetWindowProperty.argtypes = [
            _Display, _Window, atom, c.c_long, c.c_long, c.c_int, atom,
            c.POINTER(atom), c.POINTER(c.c_int), c.POINTER(c.c_ulong),
            c.POINTER(c.c_ulong), c.POINTER(c.c_void_p),
        ]
        kind, fmt, count, extra, data = atom(), c.c_int(), c.c_ulong(), c.c_ulong(), c.c_void_p()
        cardinal = 6  # XA_CARDINAL. Format 32 is returned as native longs by Xlib.
        status = self.lib.XGetWindowProperty(
            self.display, xid, prop, 0, 1, False, cardinal,
            c.byref(kind), c.byref(fmt), c.byref(count), c.byref(extra), c.byref(data),
        )
        try:
            if status or not data or (kind.value, fmt.value, count.value, extra.value) != (cardinal, 32, 1, 0):
                raise ValueError
            return c.cast(data, c.POINTER(c.c_ulong))[0]
        finally:
            if data:
                self.lib.XFree(data)

    def target(self, xid, *, suggestion=None):
        window, rect = self._window(xid)
        x, y, width, height = rect
        screen = self.gdk.get_default_root_window()
        if (
            not window.is_visible()
            or min(x, y) < 0
            or min(width, height) < 1
            or width * height > 12_000_000
            or x + width > screen.get_width()
            or y + height > screen.get_height()
        ):
            raise ValueError
        for sibling in self._above(xid):
            other, (left, top, w, h) = self._window(sibling)
            if other.is_visible() and left < x + width and top < y + height and left + w > x and top + h > y:
                if (
                    suggestion is None
                    or other.get_type_hint() != self.gdk.WindowTypeHint.NOTIFICATION
                    or not suggestion(self._window_pid(sibling), (left, top, w, h))
                ):
                    raise ValueError
                suggestion = None  # A second overlay always blocks.
        return window, rect

    def png(self, window, rect):
        pixbuf = self.gdk.pixbuf_get_from_window(window, 0, 0, *rect[2:])
        if not pixbuf or (pixbuf.get_width(), pixbuf.get_height()) != rect[2:]:
            raise ValueError
        ok, data = pixbuf.save_to_bufferv("png", [], [])
        if not ok or not data or len(data) > 4 * 1024 * 1024:
            raise ValueError
        return data

    def send(self, xid, rect, kind, point, button, state):
        mask = {_PRESS: _BUTTON_PRESS, _RELEASE: _BUTTON_RELEASE, _MOTION: _POINTER_MOTION}[kind]
        if kind == _MOTION and state:
            mask |= _BUTTON1_MOTION | _BUTTON_MOTION
        x, y = point
        event = _Event(
            mouse=_MouseEvent(
                kind,
                0,
                1,
                self.display,
                xid,
                self.root,
                0,
                int(time.monotonic() * 1000) & 0xFFFFFFFF,
                x,
                y,
                rect[0] + x,
                rect[1] + y,
                state,
                button,
                1,
            )
        )
        if not self.lib.XSendEvent(self.display, xid, False, mask, c.byref(event)):
            raise ValueError
        self.lib.XSync(self.display, False)


class ManualTakeover(Exception):
    pass


class PixelSession:
    def __init__(self, activity, clients):
        self.activity = activity
        self.clients = clients
        self.x11 = X11(activity)
        self.expected = None

    def _target(self, args):
        key = args["pid"], args["xid"], args["title"]
        if sum((w["pid"], w["window_id"], w["title"]) == key for w in self.clients()) != 1:
            raise ValueError
        return self.x11.target(args["xid"])

    def _frame(self, args):
        window, rect = self._target(args)
        data = self.x11.png(window, rect)
        if self._target(args)[1] != rect:
            raise ValueError
        identity = json.dumps([args["pid"], args["xid"], args["title"], rect]).encode()
        return rect, data, hashlib.sha256(identity + data).hexdigest()

    def snapshot(self, args):
        self.expected = None
        rect, data, digest = self._frame(args)
        self.expected = digest
        return {
            "fingerprint": digest,
            "capture_id": digest,
            "size": list(rect[2:]),
            "incomplete": False,
            "modality": "x11_window_screenshot",
            "elements": [],
            "images": [{"type": "image", "mimeType": "image/png", "data": base64.b64encode(data).decode("ascii")}],
        }

    def act(self, args):
        expected, self.expected = self.expected, None
        action = args["action"]
        if (
            not expected
            or args["capture"] != expected
            or action not in ("click_at", "right_click", "double_click", "drag", "scroll")
        ):
            raise ValueError
        rect, _, digest = self._frame(args)
        if digest != expected:
            raise ValueError
        start = args["x"], args["y"]
        wheel = None
        if action == "scroll":
            wheel = _WHEEL.get(args.get("direction"))
            if not wheel:
                raise ValueError
            if start == (None, None):
                start = rect[2] // 2, rect[3] // 2
        end = (args["to_x"], args["to_y"]) if action == "drag" else None
        for point in (start, end):
            if point and any(type(v) is not int or not 0 <= v < limit for v, limit in zip(point, rect[2:])):
                raise ValueError
        if start == end:
            raise ValueError

        ticks = 3 if wheel else (2 if action == "double_click" else 1)
        self._deliver(args, rect, start, end, wheel or (3 if action == "right_click" else 1), ticks)

    def _deliver(self, args, rect, start, end, button, ticks):
        def stop(*_):
            raise SystemExit

        previous = signal.signal(signal.SIGTERM, stop)
        try:
            for _ in range(ticks):
                self._stroke(args, rect, start, end, button)
                time.sleep(0.035)
        finally:
            signal.signal(signal.SIGTERM, previous)

    def scroll_document(self, args, viewport):
        """Only a wheel gesture inside a freshly matched web document. No model coordinates."""
        _, rect = self._target(args)
        x, y, width, height = viewport
        direction = args["direction"]
        if (direction not in ("up", "down") or min(width, height) <= 0
                or x < rect[0] or y < rect[1] or x + width > rect[0] + rect[2]
                or y + height > rect[1] + rect[3] or not self.x11.focused(args["xid"])):
            raise ValueError
        point = x + width // 2 - rect[0], y + height // 2 - rect[1]
        self._deliver(args, rect, point, None, _WHEEL[direction], 3)

    def _stroke(self, args, rect, start, end, button):
        def guard():
            if self._target(args)[1] != rect:
                raise ValueError
            if self.activity.changed():
                raise ManualTakeover

        xid = args["xid"]
        guard()
        self.x11.send(xid, rect, _MOTION, start, 0, 0)
        guard()
        point = start
        state = 1 << (7 + button) if button <= 5 else 0
        try:
            self.x11.send(xid, rect, _PRESS, start, button, 0)
            time.sleep(0.02)
            if end:
                for i in range(1, 21):
                    guard()
                    point = tuple(round(a + (b - a) * i / 20) for a, b in zip(start, end))
                    self.x11.send(xid, rect, _MOTION, point, 0, state)
                    time.sleep(0.016)
            guard()
        finally:
            # Also on cancellation or takeover. Never finish at a new endpoint.
            self.x11.send(xid, rect, _RELEASE, point, button, state)
