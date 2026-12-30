"""Compile once, run with separate immutable inputs. Both stages run inside isolated CPU units."""

import tempfile
import time
from pathlib import Path
from uuid import uuid4

from . import sandbox

# Entrypoints and filesystem mounts are owned by the host, never by the author.
_BUILD = """
import shutil, subprocess
with open('/diagnostic','wb') as log:
    subprocess.run(['/usr/bin/g++','-std=c++20','-O2','-fmax-errors=4','/solver.cpp',
                    '-o','/tmp/solver'], stdout=log,stderr=log,check=True)
shutil.copyfile('/tmp/solver','/result')
"""
_RUN = """
import subprocess
with open('/input','rb') as src,open('/result','wb') as dst,open('/diagnostic','wb') as log:
    subprocess.run(['/solver'],stdin=src,stdout=dst,stderr=log,check=True)
"""


def _stage(files, stopped, seconds, *, build, slots=2):
    limits = sandbox.Limits(seconds=seconds, memoryMiB=512)
    unit = "vibe-kg-" + uuid4().hex + uuid4().hex[:8] + ".service"
    args = sandbox.command(unit, limits)
    mounts = [
        "/usr/bin/python3",
        "/usr/lib/python3.12",
        "/usr/lib/x86_64-linux-gnu",
        "/usr/lib64",
    ]
    if build:
        mounts.extend(
            (
                "/usr/bin/g++",
                "/usr/bin/as",
                "/usr/bin/ld",
                "/usr/lib/gcc",
                "/usr/libexec/gcc",
                "/usr/include",
            )
        )
    for name in mounts:
        args.extend(("--ro-bind", name, name))
    with tempfile.TemporaryDirectory(prefix="research-cpp-") as folder:
        root = Path(folder)
        for name, data in files.items():
            item = root / name
            item.write_bytes(data)
            item.chmod(0o500 if name == "solver" else 0o400)
            args.extend(("--ro-bind", str(item), "/" + name))
        for name in ("result", "diagnostic"):
            item = root / name
            item.touch(mode=0o600)
            args.extend(("--bind", str(item), "/" + name))
        args.extend(
            (
                "--symlink",
                "usr/lib",
                "/lib",
                "--symlink",
                "usr/lib64",
                "/lib64",
                "--setenv",
                "PATH",
                "/usr/bin",
                "--size",
                "67108864",
                "--tmpfs",
                "/tmp",
                "--remount-ro",
                "/",
                "--",
                "/usr/bin/python3",
                "-ISB",
                "-c",
                _BUILD if build else _RUN,
            )
        )
        if stopped():
            raise InterruptedError
        sandbox.launch(unit, args, slots=slots)
        try:
            deadline = time.monotonic() + seconds + 15
            while True:
                if stopped():
                    raise InterruptedError
                state = sandbox.inspect_unit(unit)
                if state.status == "done":
                    break
                if state.status != "running" or time.monotonic() > deadline:
                    with (root / "diagnostic").open("rb") as stream:
                        message = stream.read(1600).decode(errors="replace")
                    raise ValueError(
                        ("编译" if build else "运行")
                        + state.status
                        + " "
                        + " ".join(message.split())
                    )
                time.sleep(0.2)
            result = root / "result"
            if result.stat().st_size > 16 << 20 or (
                build and not result.stat().st_size
            ):
                raise ValueError("无有效产物或超过大小上限")
            return result.read_bytes(), {
                "invocation": state.invocation,
                "cpuNs": state.cpu_ns,
                "peakBytes": state.peak_bytes,
            }
        finally:
            sandbox.stop(unit)


def compile_cpp(source: str, stopped):
    data = source.encode()
    if not data or len(data) > 128 * 1024:
        raise ValueError("C++ 源码为空或超过 128 KiB")
    return _stage({"solver.cpp": data}, stopped, 60, build=True)


def execute(binary: bytes, data: bytes, stopped, *, seconds=180, slots=2):
    if not binary or len(binary) > 16 << 20 or len(data) > 64 << 20:
        raise ValueError("程序或输入大小无效")
    return _stage(
        {"solver": binary, "input": data}, stopped, seconds, build=False, slots=slots
    )


def revision(parent: str, answer: str) -> str:
    """Apply nonoverlapping inclusive line edits to the exact previous body."""
    if len(answer.encode()) > 128 * 1024:
        raise ValueError("程序回复超过 128 KiB")
    if not answer.startswith("@@ "):
        return answer
    original = parent.splitlines(keepends=True)
    result = []
    cursor = 0
    for block in ("\n" + answer).split("\n@@ ")[1:]:
        header, _, text = block.partition("\n")
        try:
            first, last = map(int, header.split(":"))
        except ValueError as exc:
            raise ValueError("补丁头要求 @@ 起行:终行") from exc
        if not cursor < first <= last <= len(original):
            raise ValueError("补丁越界或重叠，请按原文行号递增替换")
        result.extend(original[cursor : first - 1])
        if text:
            result.append(text.rstrip("\n") + "\n")
        cursor = last
    result.extend(original[cursor:])
    source = "".join(result)
    if not source.strip() or len(source.encode()) > 128 * 1024:
        raise ValueError("编辑后源码为空或超过 128 KiB")
    return source
