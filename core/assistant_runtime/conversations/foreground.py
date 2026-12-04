"""Physical-input gate and short Win32 foreground leases for observed windows."""

from __future__ import annotations

import ctypes
import os
import secrets
import struct
import threading
import time
import uuid
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass

_LOCK_IDLE_SECONDS = 30
_BATCH_CHARACTERS = 8
_KEYBOARD_INJECTED = 0x10
_MOUSE_INJECTED = 0x01
_HOOK_TIMEOUT = 3


class ForegroundError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class WindowIdentity:
    hwnd: int
    pid: int

    def __post_init__(self):
        if any(type(value) is not int or value <= 0 for value in (self.hwnd, self.pid)):
            raise ForegroundError("FOREGROUND_TARGET_INVALID")


class HumanInputMonitor:
    """Track time and generation only. An uncertain monitor grants no lease."""

    def __init__(self, backend=None, *, clock=time.monotonic, idle_seconds: float = _LOCK_IDLE_SECONDS):
        self.backend = backend if backend is not None else Win32Backend()
        self.clock = clock
        self.idle_seconds = max(_LOCK_IDLE_SECONDS, idle_seconds)
        self._activity = (0, clock())
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._lifecycle = threading.Lock()
        self._thread = None
        self._running = False
        self._hook_failed = False

    def _input(self, injected: bool) -> None:
        if not injected:
            self._activity = (self._activity[0] + 1, self.clock())

    def _armed(self) -> None:
        # No evidence about idle time from before both hooks were installed.
        self._activity = (self._activity[0], self.clock())
        self._running = True
        self._ready.set()

    def _run(self) -> None:
        try:
            self.backend.run_hooks(self._input, self._armed, self._stopping)
        except (ForegroundError, OSError):
            self._hook_failed = True
        finally:
            self._running = False
            self._ready.set()

    def start(self) -> None:
        with self._lifecycle:
            if self._stopping.is_set():
                raise ForegroundError("FOREGROUND_HOOK_UNAVAILABLE")
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="pa-human-input", daemon=True)
                self._thread.start()
            if not self._ready.wait(_HOOK_TIMEOUT) or not self._running:
                self._stopping.set()
                self._thread.join(_HOOK_TIMEOUT)
                raise ForegroundError("FOREGROUND_HOOK_UNAVAILABLE")

    def close(self) -> None:
        with self._lifecycle:
            self._stopping.set()
            if self._thread is not None:
                self._thread.join(_HOOK_TIMEOUT)
                if self._thread.is_alive():
                    raise ForegroundError("FOREGROUND_HOOK_SHUTDOWN_TIMEOUT")
            if self._hook_failed:
                raise ForegroundError("FOREGROUND_HOOK_UNAVAILABLE")

    def snapshot(self) -> tuple[int, float]:
        if not self._running or self._stopping.is_set():
            raise ForegroundError("FOREGROUND_HOOK_UNAVAILABLE")
        generation, last = self._activity
        return generation, max(0.0, self.clock() - last)


class ForegroundLease:
    """Perform bounded inputs only while the caller owns the desktop lock."""

    def __init__(self, monitor: HumanInputMonitor, identity: WindowIdentity, checker, *,
                 cancelled=lambda: False):
        self.monitor = monitor
        self.backend = monitor.backend
        self.identity = identity
        self.checker = checker
        self.cancelled = cancelled
        self.restored = False
        self._entered = False
        self._generation = None
        self._original = None
        self._cursor = None
        self._input_focus = None

    def _guard(self) -> None:
        if self.cancelled():
            raise ForegroundError("FOREGROUND_CANCELLED")
        if not self.checker():
            raise ForegroundError("FOREGROUND_LOCK_REQUIRED")
        if self.monitor.snapshot()[0] != self._generation:
            raise ForegroundError("FOREGROUND_HUMAN_TAKEOVER")

    def _check_window(self, expected: WindowIdentity) -> None:
        if self.backend.foreground() != expected:
            raise ForegroundError("FOREGROUND_TARGET_CHANGED")
        self._guard()

    def check(self) -> None:
        if not self._entered:
            raise ForegroundError("FOREGROUND_LEASE_REQUIRED")
        self._check_window(self.identity)

    def __enter__(self) -> ForegroundLease:
        if self._entered:
            raise ForegroundError("FOREGROUND_LEASE_REENTRANT")
        self.restored = False
        self._generation, idle_seconds = self.monitor.snapshot()
        if idle_seconds < self.monitor.idle_seconds:
            raise ForegroundError("FOREGROUND_HUMAN_ACTIVE")
        self._guard()
        if self.backend.identity(self.identity.hwnd) != self.identity:
            raise ForegroundError("FOREGROUND_TARGET_CHANGED")
        self._original = self.backend.foreground()
        if self._original is None:
            raise ForegroundError("FOREGROUND_TARGET_CHANGED")
        self._cursor = self.backend.cursor()
        self._check_window(self._original)
        if self._original != self.identity and not self.backend.activate(
                self.identity, lambda: self._check_window(self._original)):
            raise ForegroundError("FOREGROUND_ACTIVATION_DENIED")
        self._check_window(self.identity)
        self._entered = True
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        try:
            self.check()
            if self._original != self.identity and not self.backend.activate(self._original, self.check):
                return
            self.restored = self.backend.restore_cursor(
                *self._cursor, authorize=lambda: self._check_window(self._original))
        except ForegroundError:
            # A lost gate means the user or another window owns the desktop.
            pass
        finally:
            self._entered = False
            self._generation = None

    def click(self, x: int, y: int) -> None:
        if type(x) is not int or type(y) is not int:
            raise ForegroundError("FOREGROUND_TARGET_INVALID")
        self.check()
        self.backend.click(self.identity, x, y, self.check)
        self.check()

    @contextmanager
    def editor_focus(self, editor):
        self.check()
        with self.backend.editor_focus(self.identity, editor) as verify:
            self._input_focus = verify
            try:
                self._authorize_input()
                yield
            finally:
                self._input_focus = None

    def _authorize_input(self):
        self.check()
        if self._input_focus is not None:
            self._input_focus()
        self.check()

    def type_text(self, text: str) -> None:
        if not isinstance(text, str) or "\x00" in text:
            raise ForegroundError("FOREGROUND_INPUT_INVALID")
        try:
            text.encode("utf-16-le")
        except UnicodeError:
            raise ForegroundError("FOREGROUND_INPUT_INVALID") from None
        self.check()
        for index in range(0, len(text), _BATCH_CHARACTERS):
            batch = text[index:index + _BATCH_CHARACTERS].encode("utf-16-le")
            self.check()
            units = tuple(unit for (unit,) in struct.iter_unpack("<H", batch))
            self.backend.type_units(units, self._authorize_input)
            self.check()

    def press_enter(self) -> None:
        self.check()
        self.backend.press_enter(self._authorize_input)
        self.check()  # A successful submit can replace the editor node.


# Windows SDK layouts. No Win32 library is loaded merely by importing this module.
_SIZE_T = ctypes.c_size_t
_SSIZE_T = ctypes.c_ssize_t


class _KeyboardHook(ctypes.Structure):
    _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", _SIZE_T)]


class _MouseHook(ctypes.Structure):
    _fields_ = [("point", wintypes.POINT), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", _SIZE_T)]


class _KeyboardInput(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", _SIZE_T)]


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", _SIZE_T)]


class _InputValue(ctypes.Union):
    _fields_ = [("keyboard", _KeyboardInput), ("mouse", _MouseInput)]


class _Input(ctypes.Structure):
    _anonymous_ = ("value",)
    _fields_ = [("kind", wintypes.DWORD), ("value", _InputValue)]


class _Guid(ctypes.Structure):
    _fields_ = [('bytes', ctypes.c_ubyte * 16)]

    @classmethod
    def parse(cls, value):
        return cls.from_buffer_copy(uuid.UUID(value).bytes_le)


class _EditorFocus:
    """One exact UIA Edit reference, used and released on the calling thread.

    IUIAutomation2 inherits the SDK IUIAutomation vtable. Use Automation8's
    bounded connection/transaction timeouts; there is no unverified fallback.
    No document text, clipboard contents, or password values are requested.
    """
    def __init__(self, identity, editor):
        self.identity, self.editor = identity, editor
        self.automation, self.expected = ctypes.c_void_p(), ctypes.c_void_p()
        self.initialized = False

    @staticmethod
    def _method(pointer, slot, result, *arguments):
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *arguments)(table[slot])

    @classmethod
    def _call(cls, pointer, slot, *arguments, types=()):
        if cls._method(pointer, slot, ctypes.c_long, *types)(pointer, *arguments) < 0:
            raise ForegroundError('FOREGROUND_EDITOR_UNVERIFIED')

    @classmethod
    def _release(cls, pointer):
        if pointer.value:
            cls._method(pointer, 2, wintypes.ULONG)(pointer)
            pointer.value = None

    def __enter__(self):
        self.ole = ctypes.WinDLL('ole32')
        self.strings = ctypes.WinDLL('oleaut32')
        self.ole.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        self.ole.CoInitializeEx.restype = ctypes.c_long
        self.ole.CoUninitialize.argtypes = []
        self.ole.CoUninitialize.restype = None
        self.ole.CoCreateInstance.argtypes = [ctypes.POINTER(_Guid), ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p)]
        self.ole.CoCreateInstance.restype = ctypes.c_long
        self.strings.SysStringLen.argtypes = [ctypes.c_void_p]
        self.strings.SysStringLen.restype = wintypes.UINT
        self.strings.SysFreeString.argtypes = [ctypes.c_void_p]
        self.strings.SysFreeString.restype = None
        try:
            if self.ole.CoInitializeEx(None, 0) < 0:  # COINIT_MULTITHREADED
                raise ForegroundError('FOREGROUND_EDITOR_UNVERIFIED')
            self.initialized = True
            clsid = _Guid.parse('e22ad333-b25f-460c-83d0-0581107395c9')
            iid = _Guid.parse('34723aff-0c9d-49d0-9896-7ab52df8cd8a')
            if self.ole.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid),
                                         ctypes.byref(self.automation)) < 0:
                raise ForegroundError('FOREGROUND_EDITOR_UNVERIFIED')
            for slot in (61, 63):
                self._call(self.automation, slot, 1000, types=(wintypes.DWORD,))
            self._call(self.automation, 8, ctypes.byref(self.expected),
                       types=(ctypes.POINTER(ctypes.c_void_p),))
            values = []
            for slot in (20, 21, 26, 35):  # process, control type, keyboard focus, password
                value = ctypes.c_int()
                self._call(self.expected, slot, ctypes.byref(value), types=(ctypes.POINTER(ctypes.c_int),))
                values.append(value.value)
            name, rect = ctypes.c_void_p(), wintypes.RECT()
            try:
                self._call(self.expected, 23, ctypes.byref(name), types=(ctypes.POINTER(ctypes.c_void_p),))
                length = self.strings.SysStringLen(name)
                label = ctypes.wstring_at(name, length) if name and length <= 512 else None
            finally:
                self.strings.SysFreeString(name)
            self._call(self.expected, 43, ctypes.byref(rect), types=(ctypes.POINTER(wintypes.RECT),))
            frame = self.editor.get('frame') or {}
            actual = {'x': rect.left, 'y': rect.top, 'w': rect.right - rect.left, 'h': rect.bottom - rect.top}
            if (values != [self.identity.pid, 50004, 1, 0] or label != self.editor.get('label')
                    or any(actual[key] != frame.get(key) for key in actual)):
                raise ForegroundError('FOREGROUND_EDITOR_UNVERIFIED')
            return self.check
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def check(self):
        current, same = ctypes.c_void_p(), wintypes.BOOL()
        try:
            self._call(self.automation, 8, ctypes.byref(current), types=(ctypes.POINTER(ctypes.c_void_p),))
            self._call(self.automation, 3, self.expected, current, ctypes.byref(same),
                       types=(ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL)))
            if not same.value:
                raise ForegroundError('FOREGROUND_EDITOR_CHANGED')
        finally:
            self._release(current)

    def __exit__(self, *args):
        self._release(self.expected)
        self._release(self.automation)
        if self.initialized:
            self.ole.CoUninitialize()
            self.initialized = False


class Win32Backend:
    def __init__(self):
        if os.name != "nt":
            raise ForegroundError("FOREGROUND_PLATFORM_UNAVAILABLE")
        self._tag = secrets.randbits(31) | 0x80000000
        try:
            self._user = ctypes.WinDLL("user32", use_last_error=True)
            self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            self._hook_type = ctypes.WINFUNCTYPE(_SSIZE_T, ctypes.c_int, _SIZE_T, _SSIZE_T)
            self._bind_functions()
        except (AttributeError, OSError):
            raise ForegroundError("FOREGROUND_PLATFORM_UNAVAILABLE") from None

    def _bind_functions(self) -> None:
        handle, boolean, uint, dword = wintypes.HANDLE, wintypes.BOOL, wintypes.UINT, wintypes.DWORD
        pointer = ctypes.POINTER
        functions = [
            (self._kernel.GetModuleHandleW, handle, wintypes.LPCWSTR),
            (self._user.SetWindowsHookExW, handle, ctypes.c_int, self._hook_type, handle, dword),
            (self._user.UnhookWindowsHookEx, boolean, handle),
            (self._user.CallNextHookEx, _SSIZE_T, handle, ctypes.c_int, _SIZE_T, _SSIZE_T),
            (self._user.PeekMessageW, boolean, pointer(wintypes.MSG), handle, uint, uint, uint),
            (self._user.DispatchMessageW, _SSIZE_T, pointer(wintypes.MSG)),
            (self._user.MsgWaitForMultipleObjects, dword, dword, pointer(handle), boolean, dword, dword),
            (self._user.GetForegroundWindow, handle),
            (self._user.GetWindowThreadProcessId, dword, handle, pointer(dword)),
            (self._user.SetForegroundWindow, boolean, handle),
            (self._user.GetPhysicalCursorPos, boolean, pointer(wintypes.POINT)),
            (self._user.SetPhysicalCursorPos, boolean, ctypes.c_int, ctypes.c_int),
            (self._user.WindowFromPhysicalPoint, handle, wintypes.POINT),
            (self._user.GetAncestor, handle, handle, uint),
            (self._user.SetThreadDpiAwarenessContext, handle, handle),
            (self._user.GetSystemMetrics, ctypes.c_int, ctypes.c_int),
            (self._user.GetAsyncKeyState, ctypes.c_short, ctypes.c_int),
            (self._user.SendInput, uint, uint, pointer(_Input), ctypes.c_int),
        ]
        for function, return_type, *arguments in functions:
            function.argtypes = arguments
            function.restype = return_type

    def run_hooks(self, on_input, on_ready, stopping: threading.Event) -> None:
        broken = False

        def callback(layout, injected_flag):
            @self._hook_type
            def hook(code, event, data):
                nonlocal broken
                try:
                    if code == 0 and data:
                        flags = ctypes.cast(data, ctypes.POINTER(layout)).contents.flags
                        on_input(bool(flags & injected_flag))
                except Exception:
                    broken = True
                    stopping.set()
                return self._user.CallNextHookEx(None, code, event, data)

            return hook

        hooks = (
            (13, callback(_KeyboardHook, _KEYBOARD_INJECTED)),
            (14, callback(_MouseHook, _MOUSE_INJECTED)),
        )
        handles = []
        module = self._kernel.GetModuleHandleW(None)
        if not module:
            raise ForegroundError("FOREGROUND_HOOK_UNAVAILABLE")
        try:
            for kind, proc in hooks:
                handle = self._user.SetWindowsHookExW(kind, proc, module, 0)
                if not handle:
                    raise ForegroundError("FOREGROUND_HOOK_UNAVAILABLE")
                handles.append(handle)
            on_ready()
            message = wintypes.MSG()
            while not stopping.is_set():
                if self._user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                    if message.message == 0x0012:  # WM_QUIT
                        return
                    self._user.DispatchMessageW(ctypes.byref(message))
                elif self._user.MsgWaitForMultipleObjects(0, None, False, 50, 0x04FF) == 0xFFFFFFFF:
                    raise ForegroundError("FOREGROUND_HOOK_UNAVAILABLE")
        finally:
            unhooked = [self._user.UnhookWindowsHookEx(handle) for handle in reversed(handles)]
            if broken or not all(unhooked):
                raise ForegroundError("FOREGROUND_HOOK_UNAVAILABLE")

    def identity(self, hwnd: int) -> WindowIdentity | None:
        pid = wintypes.DWORD()
        if hwnd and self._user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value:
            return WindowIdentity(hwnd, pid.value)
        return None

    def foreground(self) -> WindowIdentity | None:
        return self.identity(self._user.GetForegroundWindow())

    def activate(self, identity: WindowIdentity, authorize) -> bool:
        if self.identity(identity.hwnd) != identity:
            return False
        authorize()
        return bool(self._user.SetForegroundWindow(identity.hwnd))

    def cursor(self) -> tuple[int, int]:
        point = wintypes.POINT()
        if not self._user.GetPhysicalCursorPos(ctypes.byref(point)):
            raise ForegroundError("FOREGROUND_CURSOR_UNAVAILABLE")
        return point.x, point.y

    def restore_cursor(self, x: int, y: int, *, authorize) -> bool:
        authorize()
        return bool(self._user.SetPhysicalCursorPos(x, y))

    @contextmanager
    def _physical_metrics(self):
        previous = self._user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        if not previous:
            raise ForegroundError("FOREGROUND_CURSOR_UNAVAILABLE")
        try:
            yield tuple(self._user.GetSystemMetrics(metric) for metric in (76, 77, 78, 79))
        finally:
            self._user.SetThreadDpiAwarenessContext(previous)

    def click(self, identity: WindowIdentity, x: int, y: int, authorize) -> None:
        with self._physical_metrics() as (left, top, width, height):
            if not (0 < width <= 65536 and 0 < height <= 65536
                    and left <= x < left + width and top <= y < top + height):
                raise ForegroundError("FOREGROUND_TARGET_INVALID")
            hwnd = self._user.WindowFromPhysicalPoint(wintypes.POINT(x, y))
            root = self._user.GetAncestor(hwnd, 2) if hwnd else None  # GA_ROOT
            if self.identity(root) != identity or self.foreground() != identity:
                raise ForegroundError("FOREGROUND_TARGET_CHANGED")
            dx = ((x - left) * 65536 + 32768) // width
            dy = ((y - top) * 65536 + 32768) // height
            self._send((
                _Input(kind=0, mouse=_MouseInput(dx, dy, 0, 0xC001, 0, self._tag)),
                _Input(kind=0, mouse=_MouseInput(0, 0, 0, 0x0002, 0, self._tag)),
                _Input(kind=0, mouse=_MouseInput(0, 0, 0, 0x0004, 0, self._tag)),
            ), authorize)

    def _key(self, vk: int, scan: int, flags: int) -> _Input:
        return _Input(kind=1, keyboard=_KeyboardInput(vk, scan, flags, 0, self._tag))

    @staticmethod
    def editor_focus(identity, editor):
        return _EditorFocus(identity, editor)

    def type_units(self, units: tuple[int, ...], authorize) -> None:
        self._send(tuple(self._key(0, unit, flags) for unit in units for flags in (0x04, 0x06)), authorize)

    def press_enter(self, authorize) -> None:
        self._send((self._key(0x0D, 0, 0), self._key(0x0D, 0, 0x02)), authorize)

    def _send(self, events: tuple[_Input, ...], authorize) -> None:
        # A physically held modifier/button could reinterpret this batch.
        if any(self._user.GetAsyncKeyState(key) < 0 for key in (1, 2, 4, 0x10, 0x11, 0x12, 0x5B, 0x5C)):
            raise ForegroundError("FOREGROUND_HUMAN_ACTIVE")
        inputs = (_Input * len(events))(*events)
        authorize()
        if self._user.SendInput(len(events), inputs, ctypes.sizeof(_Input)) != len(events):
            raise ForegroundError("FOREGROUND_INPUT_INCOMPLETE")
