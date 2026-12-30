"""Legacy Kaggle Python profile. Share admission and limits with native runs."""

from pathlib import Path

from core.research.autonomy import sandbox
from core.research.autonomy.sandbox import (
    CapacityExceeded,
    Limits,
    State,
    Unavailable,
    inspect_unit,
    stop,
)

__all__ = [
    "CapacityExceeded",
    "Limits",
    "State",
    "Unavailable",
    "inspect_unit",
    "launch",
    "stop",
]


def _command(unit: str, path: Path, limits: Limits) -> list[str]:
    args = sandbox.command(unit, limits)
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
    sandbox.launch(unit, _command(unit, path.resolve(), limits))
