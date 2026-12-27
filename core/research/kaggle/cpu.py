"""Detached Linux solver, with a read-only Python runtime and one output file."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from scripts.windowless_subprocess import no_window_subprocess_kwargs

from .squares import MAX_BYTES


class Limits(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    seconds: int = Field(default=60, ge=1, le=300)
    memoryMiB: int = Field(default=256, ge=64, le=512)


class Unavailable(Exception):
    """Never retry a solver outside its sandbox."""


class CapacityExceeded(Unavailable):
    """All host slots are reserved by other Kaggle jobs."""


@dataclass(frozen=True)
class State:
    status: str
    invocation: str = ""
    cpu_ns: int | None = None
    peak_bytes: int | None = None


def _run(program: str, *args: str) -> str:
    try:
        result = subprocess.run(
            ["/usr/bin/" + program, "--user", *args],
            check=True,
            timeout=12,
            text=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **no_window_subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unavailable("隔离执行服务不可用") from exc
    return result.stdout


def _check(unit: str) -> None:
    if not re.fullmatch(r"vibe-kg-[0-9a-f]{40}\.service", unit):
        raise ValueError("未知执行单元")


def inspect_unit(unit: str) -> State:
    _check(unit)
    fields = _run(
        "systemctl",
        "show",
        unit,
        "-p",
        "LoadState,SubState,Result,ExecMainStatus,ExecMainCode,InvocationID,CPUUsageNSec,MemoryPeak",
    )
    props = dict(line.split("=", 1) for line in fields.splitlines() if "=" in line)
    if props.get("LoadState") == "not-found":
        return State("missing")
    invocation = props.get("InvocationID", "")
    if not re.fullmatch("[a-f0-9]{32}", invocation):
        raise Unavailable("无法确认作业进程身份")
    result = props["Result"]
    if props["SubState"] == "failed":
        status = {
            "timeout": "timeout",
            "oom-kill": "resource_exhausted",
            "resources": "resource_exhausted",
        }.get(result, "solver_failed")
    elif props["SubState"] == "exited":
        status = (
            "done"
            if (result, props["ExecMainCode"], props["ExecMainStatus"])
            == ("success", "1", "0")
            else "solver_failed"
        )
    else:
        return State("running", invocation)

    def counter(key: str) -> int | None:
        value = props.get(key, "")
        return int(value) if value.isdecimal() and int(value) < 2**64 - 1 else None

    return State(status, invocation, counter("CPUUsageNSec"), counter("MemoryPeak"))


def stop(unit: str) -> None:
    state = inspect_unit(unit)
    if state.status != "missing":
        _run("systemctl", "stop", unit)
        if inspect_unit(unit).status != "missing":
            _run("systemctl", "reset-failed", unit)


def _command(unit: str, path: Path, limits: Limits) -> list[str]:
    properties = (
        "CPUQuota=100%",
        f"MemoryMax={limits.memoryMiB}M",
        "MemorySwapMax=0",
        "TasksMax=16",
        "OOMPolicy=kill",
        "KillMode=control-group",
        f"RuntimeMaxSec={limits.seconds}",
        "TimeoutStopSec=1",
        "NoNewPrivileges=yes",
        f"LimitFSIZE={MAX_BYTES}",
        "LimitCORE=0",
        "LimitNOFILE=128",
        "UMask=0077",
        "StandardOutput=null",
        "StandardError=null",
        "StandardInput=null",
    )
    args = [
        "--quiet",
        "--unit=" + unit,
        "--remain-after-exit",
        "--service-type=exec",
        "--expand-environment=no",
        *("--property=" + p for p in properties),
        "--",
        "/usr/bin/bwrap",
        "--unshare-all",
        "--unshare-user",
        "--disable-userns",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
    ]
    for name in (
        "/usr/bin/python3",
        "/usr/lib/python3.12",
        "/usr/lib/x86_64-linux-gnu",
        "/usr/lib64",
    ):
        args.extend(("--ro-bind", name, name))
    for name in ("solver.py", "layout.csv", "parameters.json", "submission.csv"):
        args.extend(
            (
                "--bind" if name == "submission.csv" else "--ro-bind",
                str(path / name),
                "/" + name,
            )
        )
    return args + [
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--size",
        "16777216",
        "--tmpfs",
        "/tmp",
        "--remount-ro",
        "/",
        "--",
        "/usr/bin/python3",
        "-ISB",
        "/solver.py",
    ]


def launch(unit: str, path: Path, limits: Limits) -> None:
    """Serialize admission across all projects of the same OS user."""
    _check(unit)
    if (
        sys.platform != "linux"
        or Path("/usr/bin/python3").resolve().name != "python3.12"
    ):
        raise Unavailable("需要 Linux 与系统 Python 3.12")
    import fcntl

    group = _run("systemctl", "show", "-p", "ControlGroup", "--value").strip()
    controllers = Path("/sys/fs/cgroup") / group.lstrip("/") / "cgroup.subtree_control"
    if not group or not {"cpu", "memory", "pids"} <= set(
        controllers.read_text().split()
    ):
        raise Unavailable("缺少作业资源控制器")
    with Path(f"/run/user/{os.getuid()}/vibe-kg-admission.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        active = _run(
            "systemctl",
            "list-units",
            "--no-legend",
            "--plain",
            "--state=activating,active,deactivating",
            "vibe-kg-*.service",
        )
        if len(active.splitlines()) >= 2:
            raise CapacityExceeded("当前主机的两个作业名额已用完")
        _run("systemd-run", *_command(unit, path.resolve(), limits))
