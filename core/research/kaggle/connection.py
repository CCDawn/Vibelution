"""The writer is opt-in, separate from the read profile and the solver."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from scripts.windowless_subprocess import no_window_subprocess_kwargs

from . import reader, squares


def configured() -> bool:
    writer = os.getenv("VIBELUTION_KAGGLE_WRITER")
    return writer in ("laptop", "local") and writer == os.getenv(
        "VIBELUTION_KAGGLE_READER", "local"
    )


class Unavailable(RuntimeError):
    """The account or response could not be verified."""


def _command(profile):
    worker = Path(__file__).with_name("account_worker.py")
    if profile == "laptop":
        # Only static module text goes in the command. No user input, files or secrets.
        # Windows PowerShell removes embedded double quotes from native argv.
        # Keep this standalone module single-quoted (checked by an AST parity test).
        code = worker.read_text(encoding="utf-8").replace('"', "'").replace("'", "''")
        return [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "laptop",
            r"""& (Join-Path $env:APPDATA "uv\tools\kaggle\Scripts\python.exe") -I -c '"""
            + code
            + "'",
        ]
    cli = shutil.which("kaggle")
    if profile != "local" or not cli:
        raise Unavailable
    python = (
        Path(cli).resolve().with_name("python.exe" if os.name == "nt" else "python")
    )
    if not python.is_file():
        raise Unavailable
    return [str(python), "-I", str(worker)]


def _call(profile, request):
    try:
        result = subprocess.run(
            _command(profile),
            input=json.dumps(request).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=180 if request["operation"] == "send" else 70,
            check=True,
            **no_window_subprocess_kwargs(),
        )
        if len(result.stdout) > 2048:
            raise Unavailable
        reply = json.loads(result.stdout)
        if not isinstance(reply, dict):
            raise Unavailable
        return reply
    except (ValueError, OSError, subprocess.SubprocessError):
        raise Unavailable from None


class Gateway:
    def __init__(self):
        if not configured():
            raise Unavailable
        self.profile = os.environ["VIBELUTION_KAGGLE_WRITER"]

    def check(self):
        snapshot = reader.fetch_snapshot(squares.SLUG)
        account = _call(self.profile, {"operation": "identity"}).get("account")
        if not isinstance(account, str) or not re.fullmatch("[0-9a-f]{64}", account):
            raise Unavailable
        return snapshot, account

    def _request(self, row, op, **extra):
        if (
            not configured()
            or self.profile != os.getenv("VIBELUTION_KAGGLE_WRITER")
            or row["slug"] != squares.SLUG
        ):
            raise Unavailable
        args = {k: row[k] for k in ("account", "intentId", "ref", "csvSha256")}
        return _call(self.profile, dict(args, operation=op, **extra))

    def send(self, row, raw):
        return self._request(row, "send", data=base64.b64encode(raw).decode("ascii"))

    def inspect(self, row):
        return self._request(row, "inspect")
