"""One writer per local study. A reserved action is never blindly repeated."""

from __future__ import annotations

import json
import os
import signal
import time
from contextlib import contextmanager
from pathlib import Path

from core.infrastructure.atomic_io import atomic_write_json
from core.infrastructure.canonical_json import sha256_hex
from core.infrastructure.file_lock import cross_process_file_lock


def cpu_seconds():
    usage = os.times()
    return time.process_time() + usage.children_user + usage.children_system


@contextmanager
def limits(seconds, cpu):
    """Only the foreground Linux study CLI owns the timers, never a server worker."""
    if seconds <= 0 or cpu <= 0:
        raise TimeoutError("研究预算不足")

    def exhausted(_signum, _frame):
        raise TimeoutError("研究执行预算到期")

    timers = [
        (signal.SIGALRM, signal.ITIMER_REAL, seconds),
        (signal.SIGPROF, signal.ITIMER_PROF, cpu),
    ]
    restore = []
    try:
        for sig, timer, remaining in timers:
            if signal.getitimer(timer)[0]:
                raise RuntimeError("独立进程已有计时器")
            restore.append((sig, timer, signal.signal(sig, exhausted)))
            signal.setitimer(timer, remaining)
        yield
    finally:
        for sig, timer, old in reversed(restore):
            signal.setitimer(timer, 0)
            signal.signal(sig, old)


def write(path, value):
    atomic_write_json(
        path, {"data": value, "digest": sha256_hex(value)}, strict_replace=True
    )


def read(path):
    doc = json.loads(path.read_bytes())
    if doc["digest"] != sha256_hex(doc["data"]):
        raise ValueError("研究记录已破损")
    return doc["data"]


class Journal:
    """Caller keeps the study lock. Each job has one reservation and at most one receipt."""

    def __init__(self, folder: Path, protocol: dict):
        self.path = folder
        self.key = sha256_hex(protocol)
        self.protocol = protocol

    def open(self):
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return cross_process_file_lock(self.path / "writer", timeout=0)

    def bind(self):
        path = self.path / "protocol.json"
        if path.exists():
            if read(path) != self.protocol:
                raise ValueError(
                    "数据、验证、模型或预算已改变，请另建实验并重新验证基线"
                )
        elif (
            any(self.path.glob("*/request.json"))
            or (self.path / "report.json").exists()
        ):
            raise ValueError("缺少原始协议，禁止重新执行")
        else:
            write(path, self.protocol)

    def step(self, name, scope, call):
        identity = sha256_hex({"version": self.key, "name": name, "scope": scope})
        folder = self.path / name
        folder.mkdir(mode=0o700, exist_ok=True)
        intent = folder / "request.json"
        receipt = folder / "receipt.json"
        final = folder / "settled.json"
        if not intent.exists():
            if (
                receipt.exists()
                or final.exists()
                or (folder / "failure.json").exists()
                or (folder / "predictions.npy").exists()
            ):
                raise ValueError("缺少预留记录")
            req = {
                "job": identity,
                "pid": os.getpid(),
                "started": time.time(),
                "scope": scope,
            }
            write(intent, req)
            start = time.monotonic()
            cpu = cpu_seconds()
            try:
                payload = call(folder)
            except Exception as exc:
                write(
                    folder / "failure.json",
                    {
                        "job": identity,
                        "error": type(exc).__name__,
                        "elapsed": time.monotonic() - start,
                        "cpu": cpu_seconds() - cpu,
                    },
                )
                raise
            write(
                receipt,
                {
                    "job": identity,
                    "request": sha256_hex(req),
                    "value": payload,
                    "elapsed": time.monotonic() - start,
                    "cpu": cpu_seconds() - cpu,
                    "finished": time.time(),
                },
            )
        req = read(intent)
        if req["job"] != identity or req["scope"] != scope:
            raise ValueError("请求与当前作用域不一致")
        if not receipt.exists():
            raise RuntimeError(f"{name} 已预留且缺少回执，冻结待核查，不重发")
        result = read(receipt)
        if result["job"] != identity or result["request"] != sha256_hex(req):
            raise ValueError("作业回执不匹配")
        if not final.exists():
            write(
                final,
                {
                    "job": identity,
                    "receipt": sha256_hex(result),
                    "at": time.time(),
                    "pid": os.getpid(),
                    "recovered": req["pid"] != os.getpid(),
                },
            )
        done = read(final)
        if done["receipt"] != sha256_hex(result) or done["job"] != identity:
            raise ValueError("结算记录与回执不一致")
        return result
