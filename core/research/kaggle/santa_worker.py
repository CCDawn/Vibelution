"""Execute only the bundled CPU solver against a frozen local checkpoint."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

from scripts.windowless_subprocess import no_window_subprocess_kwargs


def run(
    folder: Path,
    checkpoint: str,
    plan: dict,
    stopped,
    *,
    value_digest=None,
    evidence=None,
) -> tuple[bytes, list[int]]:
    if stopped():
        raise InterruptedError
    start = time.monotonic_ns()
    with subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-m",
            "core.research.kaggle.santa_worker",
            str(folder),
            checkpoint,
            json.dumps(plan, separators=(",", ":")),
            value_digest or "",
            "1" if evidence is not None else "0",
        ],
        cwd=Path(__file__).resolve().parents[3],
        env={"PYTHONUTF8": "1"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **no_window_subprocess_kwargs(),
    ) as process:
        try:
            while True:
                if stopped():
                    raise InterruptedError
                if time.monotonic_ns() - start > 90_000_000_000:
                    raise TimeoutError
                try:
                    data, _ = process.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode or not data or len(data) > 64 * 1024 * 1024:
            raise ValueError("Santa 求解未完成")
    if evidence is not None:
        head, _, data = data.partition(b"\n")
        if not data or len(head) > 2048:
            raise ValueError("缺失搜索计数")
        report = json.loads(head)
        if not isinstance(report, dict) or any(
            type(v) is not int or v < 0 for v in report.values()
        ):
            raise ValueError("非法搜索计数")
        evidence.update(report)
    return data, [start, time.monotonic_ns()]


def _bank(root, expected):
    if not expected:
        return None
    path = root / "values.json"
    if path.is_symlink() or path.stat().st_size > 4 << 20:
        raise ValueError("无效的多解文件")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("多解文件摘要不一致")
    return json.loads(raw)["rows"]


if __name__ == "__main__":
    import resource

    from .santa_solver import solve

    resource.setrlimit(resource.RLIMIT_CPU, (75, 76))
    resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
    root = Path(sys.argv[1])
    report = {} if sys.argv[5:] == ["1"] else None
    data = solve(
        (root / "puzzles.csv").read_bytes(),
        (root / sys.argv[2]).read_bytes(),
        json.loads(sys.argv[3]),
        bank=_bank(root, sys.argv[4]),
        evidence=report,
    )
    if report is not None:
        sys.stdout.buffer.write(json.dumps(report).encode() + b"\n")
    sys.stdout.buffer.write(data)
