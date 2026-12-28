"""Execute only the bundled CPU solver against a frozen local checkpoint."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from scripts.windowless_subprocess import no_window_subprocess_kwargs


def run(folder: Path, checkpoint: str, plan: dict, stopped) -> tuple[bytes, list[int]]:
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
    return data, [start, time.monotonic_ns()]


if __name__ == "__main__":
    import resource

    from .santa_solver import solve

    resource.setrlimit(resource.RLIMIT_CPU, (75, 76))
    resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
    root = Path(sys.argv[1])
    sys.stdout.buffer.write(
        solve(
            (root / "puzzles.csv").read_bytes(),
            (root / sys.argv[2]).read_bytes(),
            json.loads(sys.argv[3]),
        )
    )
