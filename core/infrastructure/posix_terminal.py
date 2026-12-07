"""POSIX controlling terminal and process-session ownership for interactive CLIs."""

from __future__ import annotations

import codecs
import errno
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import threading
import time


def supports_posix_terminal() -> bool:
    return os.name == "posix" and hasattr(os, "waitid") and hasattr(os, "WNOWAIT") and hasattr(select, "poll")


class PosixTerminal:
    def __init__(self, master: int) -> None:
        self._master = master
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._io_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._session_stopped = False
        self.read_finished = False
        self._process: subprocess.Popen
        self._vibelution_terminal_process_owner = self

    @classmethod
    def spawn(cls, args: list[str], *, cwd: str, env: dict[str, str], rows: int, cols: int) -> PosixTerminal:
        import termios

        from .owned_process import OwnedProcess

        master, slave = os.openpty()
        try:
            os.set_blocking(master, False)
            termios.tcsetwinsize(slave, (rows, cols))
            terminal = cls(master)
            # OwnedProcess establishes a new session. Set its controlling TTY
            # after spawn to avoid preexec_fn in the threaded web backend.
            owner = OwnedProcess.spawn(
                [sys.executable, "-I", "-S", str(Path(__file__).resolve()), *args],
                cwd=cwd,
                env=env,
                stdin=slave,
                stdout=slave,
                stderr=slave,
            )
            terminal._process = owner.process
            return terminal
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)

    def isalive(self) -> bool:
        try:
            # Keep the exited leader reappable until session cleanup, so its
            # PID cannot be reused as the ID of an unrelated session.
            return os.waitid(os.P_PID, self._process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None
        except ChildProcessError:
            return False

    def read(self) -> str:
        while True:
            with self._io_lock:
                if self._master < 0 or self.read_finished:
                    return ""
                if not self._ready(select.POLLIN, 50):
                    if self.isalive():
                        return ""
                    if not self._ready(select.POLLIN, 0):
                        self.read_finished = True
                        return self._decoder.decode(b"", final=True)
                try:
                    chunk = os.read(self._master, 65536)
                except BlockingIOError:
                    return ""
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    # Linux returns EIO when the last PTY slave closes.
                    chunk = b""
                self.read_finished = not chunk
                decoded = self._decoder.decode(chunk, final=self.read_finished)
            if decoded or not chunk:
                return decoded

    def _ready(self, events: int, timeout_ms: int) -> bool:
        poll = select.poll()
        poll.register(self._master, events)
        return bool(poll.poll(timeout_ms))

    def write(self, data: str) -> None:
        remaining = memoryview(data.encode("utf-8"))
        with self._write_lock:
            deadline = time.monotonic() + 1.0
            while remaining:
                with self._io_lock:
                    if self._master < 0:
                        raise BrokenPipeError("Terminal is closed")
                    if self._ready(select.POLLOUT, 50):
                        try:
                            remaining = remaining[os.write(self._master, remaining):]
                        except BlockingIOError:
                            pass
                if remaining and time.monotonic() >= deadline:
                    raise TimeoutError("Terminal input could not be written before the deadline")

    def setwinsize(self, rows: int, cols: int) -> None:
        import termios

        with self._io_lock:
            if self._master >= 0:
                termios.tcsetwinsize(self._master, (rows, cols))

    def request_stop(self) -> bool:
        if self._stop_lock.acquire(blocking=False):
            try:
                if not self._session_stopped:
                    try:
                        os.killpg(self._process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            finally:
                self._stop_lock.release()
        return True

    def wait_until_stopped(self, deadline: float) -> bool:
        import psutil

        if not self._stop_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            return False
        try:
            force_at = min(deadline, time.monotonic() + 0.25)
            empty_scan = False
            while not self._session_stopped:
                leader_exited = not self.isalive()
                signal_number = signal.SIGKILL if time.monotonic() >= force_at else signal.SIGTERM
                # Job-control shells may create more groups in the same
                # session. Stop those too, even if the CLI leader already exited.
                active = False
                for pid in psutil.pids():
                    try:
                        if os.getsid(pid) != self._process.pid:
                            continue
                        process = psutil.Process(pid)
                        if os.getsid(pid) != self._process.pid or process.status() == psutil.STATUS_ZOMBIE:
                            continue
                        active = True
                        process.send_signal(signal_number)
                    except (ProcessLookupError, psutil.NoSuchProcess):
                        continue
                # A member can fork and exit during one PID snapshot. Check
                # again after an empty scan, with the leader already exited.
                if leader_exited and not active and empty_scan:
                    self._process.wait(timeout=0)
                    self._session_stopped = True
                    break
                empty_scan = leader_exited and not active
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                time.sleep(min(0.02, remaining))
            return True
        finally:
            self._stop_lock.release()

    def close(self, deadline: float) -> bool:
        if not self._session_stopped or not self._io_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            return False
        try:
            if self._master >= 0:
                os.close(self._master)
                self._master = -1
            return True
        finally:
            self._io_lock.release()


if __name__ == "__main__":
    import fcntl
    import termios

    try:
        fcntl.ioctl(sys.stdin.fileno(), termios.TIOCSCTTY, 0)
        for kind in (signal.SIGPIPE, signal.SIGXFSZ):
            signal.signal(kind, signal.SIG_DFL)
        os.execvpe(sys.argv[1], sys.argv[1:], os.environ)
    except OSError:
        sys.stderr.write("POSIX terminal could not launch its command.\n")
        raise SystemExit(1) from None
