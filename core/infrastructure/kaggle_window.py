"""Short-lived Linux host for the operator's Kaggle app window.

No browser debugging, generic window IDs, clipboard, desktop capture or global
input. A workbench on the same display embeds the real child and sends only
geometry. A separate web viewer receives frames for that specific app only.
"""

from __future__ import annotations

import ctypes as c
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.infrastructure.linux_x11_pixels import X11
from scripts.windowless_subprocess import no_window_subprocess_kwargs

PROFILE = Path.home() / ".local/share/vibelution-server/dawn-chrome"


def windows():
    listing = subprocess.check_output(
        ["/usr/bin/wmctrl", "-lpx"], timeout=2, stderr=subprocess.DEVNULL
    )
    for line in listing.decode(errors="replace").splitlines():
        fields = line.split(None, 3)
        if len(fields) != 4 or not fields[2].isdecimal():
            continue
        xid, _, pid, description = fields
        if ".VibelutionDawn " not in description:
            continue
        proc = Path("/proc") / pid
        try:
            if (
                proc.stat().st_uid == os.getuid()
                and (proc / "exe").resolve() == Path("/opt/google/chrome/chrome")
                and os.readlink(PROFILE / "SingletonLock")
                == f"{os.uname().nodename}-{pid}"
            ):
                yield int(xid, 16), int(pid), description
        except OSError:
            continue


def app_class(slug):
    return f"www.kaggle.com__competitions_{slug}_rules.VibelutionDawn "


def find_app(slug):
    matches = [(x, p) for x, p, d in windows() if d.startswith(app_class(slug))]
    if len(matches) > 1:
        raise ValueError
    return matches[0] if matches else None


def open_app(slug):
    if not PROFILE.is_dir() or PROFILE.is_symlink():
        raise ValueError
    current = find_app(slug)
    if current:
        return current
    subprocess.Popen(
        [
            "/usr/bin/google-chrome",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={PROFILE}",
            "--class=VibelutionDawn",
            f"--app=https://www.kaggle.com/competitions/{slug}/rules",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        **no_window_subprocess_kwargs(),
    )
    for _ in range(60):
        time.sleep(0.12)
        current = find_app(slug)
        if current:
            return current
    raise ValueError


def activate(xid):
    subprocess.run(
        ["/usr/bin/wmctrl", "-ia", hex(xid)],
        timeout=2,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def emit(data):
    sys.stdout.buffer.write(len(data).to_bytes(4, "big") + data)
    sys.stdout.buffer.flush()


def read_packet():
    size = sys.stdin.buffer.read(1)
    if not size or not 1 <= size[0] <= 16:
        raise EOFError
    packet = sys.stdin.buffer.read(size[0])
    if len(packet) != size[0]:
        raise EOFError
    return packet


class App:
    def __init__(self, slug, view):
        from core.infrastructure.linux_atspi_driver import Activity

        self.x = X11(Activity())
        self.marker = f"Vibelution-Kaggle-{view}"
        # Chromium publishes document.title through the window manager asynchronously.
        for _ in range(10):
            matches = [x for x, _, d in windows() if self.marker in d]
            if len(matches) > 1:
                raise ValueError
            self.parent = matches[0] if matches else None
            if self.parent:
                break
            time.sleep(0.08)
        self.slug = slug
        self.xid, self.pid = open_app(slug)
        self.mounted = False
        self.last_rect = None
        self.lib = self.x.lib
        self.display = self.x.display
        pair = [c.c_void_p, c.c_ulong]
        self.lib.XReparentWindow.argtypes = [*pair, c.c_ulong, c.c_int, c.c_int]
        self.lib.XMoveResizeWindow.argtypes = [
            *pair,
            c.c_int,
            c.c_int,
            c.c_uint,
            c.c_uint,
        ]
        self.lib.XMapWindow.argtypes = pair
        self.lib.XUnmapWindow.argtypes = pair
        self.lib.XIconifyWindow.argtypes = [*pair, c.c_int]
        self.lib.XAddToSaveSet.argtypes = pair
        self.lib.XRemoveFromSaveSet.argtypes = pair

    def verify_parent(self):
        if [x for x, _, d in windows() if self.marker in d] != [self.parent]:
            raise ValueError
        if self.mounted and self.x._tree(self.xid)[0] != self.parent:
            raise ValueError

    def mount(self, packet):
        # Browser content fills the horizontal client area. Browser chrome
        # occupies the top, so align the workbench panel from the bottom.
        vw, vh, left, top, width, height = struct.unpack(">6H", packet[1:])
        if not (
            280 <= vw <= 10000
            and 160 <= vh <= 10000
            and top >= 38
            and left + width <= vw
            and top + height <= vh
            and width >= 200
            and height >= 100
        ):
            raise ValueError
        self.verify_parent()
        _, (_, _, pw, ph) = self.x._window(self.parent)
        scale = pw / vw
        x, y = round(left * scale), ph - round((vh - top) * scale)
        w, h = round(width * scale), round(height * scale)
        if y < 32 or x + w > pw + 1 or y + h > ph + 1 or w * h > 12_000_000:
            raise ValueError
        d, target = self.display, self.xid
        if not self.mounted:
            if find_app(self.slug) != (target, self.pid):
                raise ValueError
            # Chrome suppresses paints for an iconified (previously parked) app.
            activate(target)
            for _ in range(20):
                time.sleep(0.03)
                if self.x.focused(target):
                    break
            else:
                raise ValueError
            activate(self.parent)
            time.sleep(0.08)
            self.lib.XAddToSaveSet(d, target)
            self.lib.XReparentWindow(d, target, self.parent, x, y)
            self.mounted = True
        self.lib.XMoveResizeWindow(d, target, x, y, w, h)
        self.lib.XMapWindow(d, target)
        self.lib.XSync(d, False)
        self.verify_parent()
        emit(b"N")

    def close(self):
        if self.mounted:
            if self.x._tree(self.xid)[0] != self.parent:
                return
            self.lib.XUnmapWindow(self.display, self.xid)
            self.lib.XReparentWindow(self.display, self.xid, self.x.root, 10, 36)
            self.lib.XRemoveFromSaveSet(self.display, self.xid)
            self.lib.XMapWindow(self.display, self.xid)
            self.lib.XSync(self.display, False)
            time.sleep(0.1)
        if find_app(self.slug) == (self.xid, self.pid):
            self.lib.XIconifyWindow(self.display, self.xid, 0)
            self.lib.XSync(self.display, False)

    def remote(self, packet):
        # No target supplied by the web viewer. Losing focus revokes input.
        if not self.x.focused(self.xid) or self.x._window_pid(self.xid) != self.pid:
            raise ValueError
        window, rect = self.x._window(self.xid)
        if not window.is_visible() or rect[2] * rect[3] > 8_000_000:
            raise ValueError
        if packet == b"F":
            if find_app(self.slug) != (self.xid, self.pid):
                raise ValueError
            frame = self.x.gdk.pixbuf_get_from_window(window, 0, 0, *rect[2:])
            ok, data = frame.save_to_bufferv("jpeg", ["quality"], ["87"])
            if not ok or not self.x.focused(self.xid):
                raise ValueError
            self.last_rect = rect
            emit(data)
        elif rect != self.last_rect:
            raise ValueError
        elif packet.startswith(b"P"):
            x, y, button = struct.unpack(">HHB", packet[1:])
            if x >= rect[2] or y >= rect[3] or button not in (1, 4, 5):
                raise ValueError
            for kind in (6, 4, 5):
                self.x.send(
                    self.xid,
                    rect,
                    kind,
                    (x, y),
                    button if kind != 6 else 0,
                    1 << (7 + button) if kind == 5 else 0,
                )
        elif packet.startswith(b"K") and len(packet) == 2:
            code = packet[1]
            if code in (8, 9, 13, 127):
                key = (
                    self.lib.XKeysymToKeycode(
                        self.display, 0xFF00 + code if code != 127 else 0xFFFF
                    ),
                    0,
                )
            else:
                key = self.x.printable_keys(chr(code))[chr(code)]
            self.x.key(self.xid, key)
        else:
            raise ValueError

    def run(self):
        try:
            if not self.parent:
                activate(self.xid)
                time.sleep(0.2)
                emit(b"R")
            else:
                emit(b"L")
            while True:
                packet = read_packet()
                if self.parent:
                    if packet == b"H":
                        self.verify_parent()
                    elif packet.startswith(b"G"):
                        self.mount(packet)
                    else:
                        raise ValueError
                else:
                    self.remote(packet)
        finally:
            self.close()


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    slug, view = sys.argv[1:]
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,119}", slug) or not re.fullmatch(
        "[a-f0-9]{24}", view
    ):
        sys.exit(2)
    try:
        App(slug, view).run()
    except (OSError, EOFError, ValueError, subprocess.SubprocessError, struct.error):
        sys.exit(1)
