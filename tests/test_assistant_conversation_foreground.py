from __future__ import annotations

import ctypes
import os
import threading
from contextlib import contextmanager

import pytest

from core.assistant_runtime.conversations.foreground import (
    ForegroundError,
    ForegroundLease,
    HumanInputMonitor,
    Win32Backend,
    WindowIdentity,
    _Input,
    _KeyboardHook,
    _MouseHook,
)


BEFORE = WindowIdentity(101, 1001)
TARGET = WindowIdentity(202, 2002)
OTHER = WindowIdentity(303, 3003)


class FakeDesktop:
    def __init__(self):
        self.windows = {window.hwnd: window for window in (BEFORE, TARGET, OTHER)}
        self.focus = BEFORE
        self.pointer = (19, 23)
        self.events = []
        self.unhooked = threading.Event()
        self.after_type = None
        self.before_click = None
        self.allow_activate = True
        self.physical = None
        self.editor_matches = True

    def run_hooks(self, on_input, on_ready, stopping):
        self.physical = on_input
        on_ready()
        stopping.wait()
        self.unhooked.set()

    def identity(self, hwnd):
        return self.windows.get(hwnd)

    def foreground(self):
        return self.focus

    def activate(self, identity, authorize):
        authorize()
        self.events.append(("activate", identity))
        if self.allow_activate:
            self.focus = identity
        return self.allow_activate

    def cursor(self):
        return self.pointer

    def restore_cursor(self, x, y, *, authorize):
        authorize()
        self.pointer = (x, y)
        self.events.append(("restore-pointer", x, y))
        return True

    def click(self, identity, x, y, authorize):
        if self.before_click is not None:
            self.before_click()
        authorize()
        assert self.focus == identity
        self.events.append(("click", x, y))
        self.pointer = (x, y)
        self.physical(True)

    def type_units(self, units, authorize):
        authorize()
        self.events.append(("type", units))
        self.physical(True)
        if self.after_type is not None:
            self.after_type()

    def press_enter(self, authorize):
        authorize()
        self.events.append(("enter",))
        self.physical(True)

    @contextmanager
    def editor_focus(self, identity, editor):
        def check():
            if not self.editor_matches:
                raise ForegroundError('FOREGROUND_EDITOR_CHANGED')
        check()
        yield check


@pytest.fixture
def desktop_monitor():
    desktop = FakeDesktop()
    now = [100.0]
    monitor = HumanInputMonitor(desktop, clock=lambda: now[0], idle_seconds=1)
    monitor.start()
    try:
        yield desktop, monitor, now
    finally:
        monitor.close()


def test_conservative_idle_ignores_injection_and_awaits_real_input(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    now[0] = 129.0
    with pytest.raises(ForegroundError, match="HUMAN_ACTIVE"):
        with ForegroundLease(monitor, TARGET, lambda: True):
            pytest.fail("input before the conservative window")
    assert desktop.events == []
    desktop.physical(False)
    now[0] = 158.0
    desktop.physical(True)
    assert monitor.snapshot() == (1, 29.0)
    with pytest.raises(ForegroundError, match="HUMAN_ACTIVE"):
        with ForegroundLease(monitor, TARGET, lambda: True):
            pytest.fail("input before idle recovered from real activity")
    now[0] = 159.0
    with ForegroundLease(monitor, TARGET, lambda: True):
        pass
    assert desktop.focus == BEFORE


def test_denied_or_closed_lease_cannot_type_even_when_target_is_foreground(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    desktop.focus = TARGET
    lease = ForegroundLease(monitor, TARGET, lambda: True)
    with pytest.raises(ForegroundError, match="HUMAN_ACTIVE"):
        with lease:
            pytest.fail("a new monitor grants no lease")
    with pytest.raises(ForegroundError, match="LEASE_REQUIRED"):
        lease.press_enter()
    now[0] += 30
    with lease:
        pass
    with pytest.raises(ForegroundError, match="LEASE_REQUIRED"):
        lease.press_enter()
    assert desktop.events == [("restore-pointer", 19, 23)]


def test_recoverable_read_error_restores_focus_when_human_has_not_taken_over(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    now[0] += 30
    with pytest.raises(RuntimeError, match="read failed"):
        with ForegroundLease(monitor, TARGET, lambda: True):
            raise RuntimeError("read failed")
    assert desktop.focus == BEFORE and desktop.pointer == (19, 23)


def test_exact_target_unicode_batches_and_normal_restore(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    now[0] += 30
    lease = ForegroundLease(monitor, TARGET, lambda: True)
    with lease:
        lease.click(42, 84)
        lease.type_text("abcdefg😀xyz")
        lease.press_enter()
        assert desktop.focus == TARGET
        assert desktop.pointer == (42, 84)
    assert desktop.events == [
        ("activate", TARGET), ("click", 42, 84),
        ("type", (*map(ord, "abcdefg"), 0xD83D, 0xDE00)),
        ("type", tuple(map(ord, "xyz"))),
        ("enter",), ("activate", BEFORE), ("restore-pointer", 19, 23),
    ]
    assert lease.restored and desktop.focus == BEFORE and desktop.pointer == (19, 23)
    assert monitor.snapshot()[0] == 0


def test_human_takeover_stops_next_batch_and_never_restores(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    now[0] += 30

    def takeover():
        desktop.pointer = (-40, 56)
        desktop.physical(False)

    desktop.after_type = takeover
    lease = ForegroundLease(monitor, TARGET, lambda: True)
    with pytest.raises(ForegroundError, match="HUMAN_TAKEOVER"):
        with lease:
            lease.type_text("123456789abcdefghij")
            pytest.fail("the first human input must stop the remainder and enter")
    assert desktop.events == [("activate", TARGET), ("type", tuple(map(ord, "12345678")))]
    assert desktop.focus == TARGET and desktop.pointer == (-40, 56) and not lease.restored


def test_same_window_editor_focus_loss_stops_remaining_text_and_enter(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    now[0] += 30
    desktop.after_type = lambda: setattr(desktop, 'editor_matches', False)
    with pytest.raises(ForegroundError, match='EDITOR_CHANGED'):
        with ForegroundLease(monitor, TARGET, lambda: True) as lease:
            with lease.editor_focus({'label': 'composer'}):
                lease.type_text('123456789 more private text')
                lease.press_enter()
    typed = [event for event in desktop.events if event[0] == 'type']
    assert typed == [('type', tuple(map(ord, '12345678')))]
    assert not any(event[0] == 'enter' for event in desktop.events)
    assert desktop.focus == BEFORE


def test_editor_focus_is_rechecked_immediately_before_enter(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    now[0] += 30
    with ForegroundLease(monitor, TARGET, lambda: True) as lease:
        with lease.editor_focus({'label': 'composer'}):
            desktop.editor_matches = False
            with pytest.raises(ForegroundError, match='EDITOR_CHANGED'):
                lease.press_enter()
    assert not any(event[0] in {'type', 'enter'} for event in desktop.events)


def test_user_takeover_during_click_preflight_prevents_injection(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    now[0] += 30
    desktop.before_click = lambda: desktop.physical(False)
    with pytest.raises(ForegroundError, match="HUMAN_TAKEOVER"):
        with ForegroundLease(monitor, TARGET, lambda: True) as lease:
            lease.click(42, 84)
    assert desktop.events == [("activate", TARGET)]


def test_focus_change_pid_reuse_and_refused_activation_have_no_input(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    now[0] += 30
    desktop.windows[TARGET.hwnd] = WindowIdentity(TARGET.hwnd, 3003)
    with pytest.raises(ForegroundError, match="TARGET_CHANGED"):
        with ForegroundLease(monitor, TARGET, lambda: True):
            pytest.fail("same hwnd with wrong pid")
    assert desktop.events == []

    desktop.windows[TARGET.hwnd] = TARGET
    desktop.allow_activate = False
    with pytest.raises(ForegroundError, match="ACTIVATION_DENIED"):
        with ForegroundLease(monitor, TARGET, lambda: True):
            pytest.fail("activation refused by Windows")
    assert desktop.events == [("activate", TARGET)] and desktop.focus == BEFORE

    desktop.allow_activate = True
    desktop.events.clear()
    with pytest.raises(ForegroundError, match="TARGET_CHANGED"):
        with ForegroundLease(monitor, TARGET, lambda: True) as lease:
            desktop.focus = OTHER
            lease.press_enter()
    assert desktop.events == [("activate", TARGET)] and desktop.focus == OTHER


def test_lost_lock_cancellation_and_closed_monitor_fail_closed(desktop_monitor):
    desktop, monitor, now = desktop_monitor
    now[0] += 30
    with pytest.raises(ForegroundError, match="LOCK_REQUIRED"):
        with ForegroundLease(monitor, TARGET, lambda: False):
            pytest.fail("activation without the desktop lock")
    assert desktop.events == []

    cancelled = [False]
    with pytest.raises(ForegroundError, match="CANCELLED"):
        with ForegroundLease(monitor, TARGET, lambda: True, cancelled=lambda: cancelled[0]) as lease:
            cancelled[0] = True
            lease.type_text("do not send")
    assert desktop.events == [("activate", TARGET)]

    monitor.close()
    assert desktop.unhooked.is_set()
    assert not monitor._thread.is_alive()
    with pytest.raises(ForegroundError, match="HOOK_UNAVAILABLE"):
        monitor.snapshot()


def test_hook_start_failure_never_grants_input(monkeypatch):
    desktop = FakeDesktop()

    def fail(*args):
        raise OSError("hook install refused")

    monkeypatch.setattr(desktop, "run_hooks", fail)
    monitor = HumanInputMonitor(desktop)
    with pytest.raises(ForegroundError, match="HOOK_UNAVAILABLE"):
        monitor.start()
    assert not monitor._thread.is_alive()
    with pytest.raises(ForegroundError, match="HOOK_UNAVAILABLE"):
        monitor.snapshot()
    with pytest.raises(ForegroundError, match="HOOK_UNAVAILABLE"):
        monitor.close()


@pytest.mark.skipif(os.name != "nt", reason="Win32 callback ABI")
def test_sampled_hook_keeps_only_injection_flag_and_unhooks_both(monkeypatch):
    backend = Win32Backend()
    stopping = threading.Event()
    sampled = []
    released = []
    callbacks = {}
    forwarded = []

    class MockWin32:
        def SetWindowsHookExW(self, kind, callback, module, thread):
            callbacks[kind] = callback
            return kind

        def UnhookWindowsHookEx(self, handle):
            released.append(handle)
            return True

        def CallNextHookEx(self, handle, code, event, payload):
            forwarded.append(code)
            return 97

        def PeekMessageW(self, *args):
            for kind, packet, mask in ((13, _KeyboardHook(), 0x10), (14, _MouseHook(), 0x01)):
                for code, flags in ((0, 0), (0, mask), (-1, 0)):
                    packet.flags = flags
                    assert callbacks[kind](code, 1, ctypes.addressof(packet)) == 97
            stopping.set()
            return False

        def MsgWaitForMultipleObjects(self, *args):
            return 0

    monkeypatch.setattr(backend, "_user", MockWin32())
    backend.run_hooks(sampled.append, lambda: None, stopping)
    assert sampled == [False, True, False, True]
    assert forwarded == [0, 0, -1, 0, 0, -1]
    assert released == [14, 13]


@pytest.mark.skipif(os.name != "nt", reason="Win32 input ABI")
def test_win32_unicode_event_layout_tag_and_partial_send(monkeypatch):
    backend = Win32Backend()
    sent = []

    class MockWin32:
        def GetAsyncKeyState(self, key):
            return 0

        def SendInput(self, count, inputs, size):
            assert size == ctypes.sizeof(_Input)
            sent.extend((packet.kind, packet.keyboard.vk, packet.keyboard.scan,
                         packet.keyboard.flags, packet.keyboard.extra) for packet in inputs)
            return count - 1

    monkeypatch.setattr(backend, "_user", MockWin32())
    with pytest.raises(ForegroundError, match="INPUT_INCOMPLETE"):
        backend.type_units((0xD83D, 0xDE00), lambda: None)
    assert sent == [
        (1, 0, unit, flags, backend._tag)
        for unit in (0xD83D, 0xDE00) for flags in (0x04, 0x06)
    ]

@pytest.mark.skipif(os.name != "nt", reason="Win32 input ABI")
def test_click_checks_physical_hit_target_before_tagged_virtual_screen_input(monkeypatch):
    from contextlib import nullcontext

    backend = Win32Backend()
    hit_root = [OTHER.hwnd]
    sent = []
    authorized = []

    class MockWin32:
        def WindowFromPhysicalPoint(self, point):
            assert (point.x, point.y) == (-5, 500)
            return 501

        def GetAncestor(self, hwnd, flag):
            assert (hwnd, flag) == (501, 2)
            return hit_root[0]

        def GetAsyncKeyState(self, key):
            return 0

        def SendInput(self, count, inputs, size):
            sent.extend((item.kind, item.mouse.flags, item.mouse.dx, item.mouse.dy, item.mouse.extra)
                        for item in inputs)
            return count

    windows = {window.hwnd: window for window in (TARGET, OTHER)}
    monkeypatch.setattr(backend, "_user", MockWin32())
    monkeypatch.setattr(backend, "_physical_metrics", lambda: nullcontext((-1920, 0, 3840, 1080)))
    monkeypatch.setattr(backend, "identity", windows.get)
    monkeypatch.setattr(backend, "foreground", lambda: TARGET)
    authorize = lambda: authorized.append(True)

    with pytest.raises(ForegroundError, match="TARGET_CHANGED"):
        backend.click(TARGET, -5, 500, authorize)
    assert sent == authorized == []

    hit_root[0] = TARGET.hwnd
    backend.click(TARGET, -5, 500, authorize)
    assert authorized == [True]
    assert [(kind, flag, tag) for kind, flag, _, _, tag in sent] == [
        (0, 0xC001, backend._tag), (0, 0x0002, backend._tag), (0, 0x0004, backend._tag),
    ]
    _, _, dx, dy, _ = sent[0]
    assert (dx * 3840 // 65536 - 1920, dy * 1080 // 65536) == (-5, 500)
