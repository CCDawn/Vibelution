from __future__ import annotations

import os
import re
import sys
import time

import psutil
import pytest

from core.web.services import cli_agent_terminal_service as terminal_service

pytestmark = [
    pytest.mark.serial,
    pytest.mark.skipif(not terminal_service.supports_posix_terminal(), reason="POSIX PTY required"),
]


@pytest.fixture
def start_terminal(monkeypatch, tmp_path):
    monkeypatch.setattr(terminal_service, "SESSION_STATE_DIR", tmp_path / "sessions")
    monkeypatch.setattr(terminal_service.cli_agent_service, "_record_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(terminal_service.cli_agent_task_kernel, "ingest_terminal_output", lambda *args: None)
    monkeypatch.setattr(terminal_service.cli_agent_task_kernel, "mark_terminal_closed", lambda *args, **kwargs: None)
    runtimes = []

    def start(command):
        process, transport = terminal_service._spawn_terminal_process(
            [sys.executable, "-c", command], cwd=str(tmp_path), rows=24, cols=80,
        )
        runtime = terminal_service._TerminalRuntime(
            state={
                "terminalSessionId": "posix-pty-test",
                "rows": 24,
                "cols": 80,
                "status": "running",
                "transport": transport,
            },
            process=process,
            transport=transport,
            transcript_path=tmp_path / "transcript.txt",
            session_id_regex="",
        )
        runtimes.append(runtime)
        runtime.start()
        assert transport == "posix-pty"
        return runtime

    yield start

    for runtime in runtimes:
        if not runtime._process_retired:
            runtime.stop()
            assert runtime.wait_stopped(time.monotonic() + 5)


def _wait_for_output(runtime, pattern):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if runtime.transcript_path.exists():
            match = re.search(pattern, runtime.transcript_path.read_text(encoding="utf-8"))
            if match:
                return match
        time.sleep(0.02)
    pytest.fail(f"Terminal did not emit the expected output: {pattern}")


def test_posix_cli_gets_controlling_tty_and_handles_resize_and_input(monkeypatch, start_terminal):
    monkeypatch.setenv("TERM", "dumb")
    runtime = start_terminal(
        "import os, signal, sys, termios, time\n"
        "tty = os.open('/dev/tty', os.O_RDWR)\n"
        "assert os.tcgetpgrp(tty) == os.getpgrp()\n"
        "assert all(os.isatty(fd) for fd in (0, 1, 2))\n"
        "signal.signal(signal.SIGWINCH, lambda *_: print('RESIZED', termios.tcgetwinsize(tty), flush=True))\n"
        "print('READY', termios.tcgetwinsize(tty), os.environ['TERM'], flush=True)\n"
        "line = sys.stdin.readline().strip()\n"
        "assert line == '你好'\n"
        "fragment = b'\\x1b[32m' + line.encode()\n"
        "os.write(1, fragment[:6])\n"
        "time.sleep(0.2)\n"
        "os.write(1, fragment[6:] + b'\\x1b[0m\\n')\n"
    )

    _wait_for_output(runtime, r"READY \(24, 80\) xterm-256color")
    assert os.environ["TERM"] == "dumb"
    runtime.resize(37, 121)
    _wait_for_output(runtime, r"RESIZED \(37, 121\)")
    runtime.send_input("你好\r")
    _wait_for_output(runtime, "\x1b\\[32m你好\x1b\\[0m")
    runtime.reader_thread.join(timeout=5)
    runtime.lifecycle_thread.join(timeout=5)
    assert not runtime.reader_thread.is_alive()
    assert not runtime.lifecycle_thread.is_alive()
    assert runtime.state["status"] == "exited"
    assert runtime.process._process.returncode == 0
    assert runtime.process._master == -1


@pytest.mark.parametrize("explicit_stop", [False, True])
def test_posix_terminal_retires_background_job_group(explicit_stop, start_terminal):
    child_code = (
        "import os, signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "signal.signal(signal.SIGHUP, signal.SIG_IGN); "
        "print(f'CHILD {os.getpid()} GROUP {os.getpgrp()}', flush=True); "
        "time.sleep(60)"
    )
    runtime = start_terminal(
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}], process_group=0)\n"
        "sys.stdin.readline()\n"
    )
    child_marker = _wait_for_output(runtime, r"CHILD (\d+) GROUP (\d+)")
    child_pid, child_pgid = map(int, child_marker.groups())
    root_pid = runtime.process._process.pid
    child = psutil.Process(child_pid)
    assert child_pid == child_pgid != root_pid
    assert os.getsid(child_pid) == root_pid

    if explicit_stop:
        assert runtime.stop()
        assert runtime.wait_stopped(time.monotonic() + 5)
    else:
        runtime.send_input("\r")
        runtime.reader_thread.join(timeout=5)
        runtime.lifecycle_thread.join(timeout=5)

    assert runtime.state["status"] == ("stopped" if explicit_stop else "exited")
    assert not runtime.reader_thread.is_alive()
    assert not runtime.lifecycle_thread.is_alive()
    assert not psutil.pid_exists(root_pid)
    try:
        # Reaping orphaned children belongs to the host's init process.
        assert child.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        pass
    assert runtime.process._master == -1
