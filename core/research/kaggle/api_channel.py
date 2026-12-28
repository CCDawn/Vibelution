"""Official Kaggle SDK channel. The caller owns authorization and the ledger."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

from scripts.windowless_subprocess import no_window_subprocess_kwargs

from . import api_worker
from .competition import SUPPORTED


class ApiUnavailable(RuntimeError):
    """The official channel could not verify the operation."""


def _command(profile: str) -> list[str]:
    worker = Path(api_worker.__file__).resolve()
    if profile == "laptop":
        # Only static worker source is embedded in the command. All inputs use stdin.
        code = base64.b64encode(worker.read_bytes()).decode("ascii")
        return [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "laptop",
            r"""& (Join-Path $env:APPDATA "uv\tools\kaggle\Scripts\python.exe") -I -c """
            + "'import base64; exec(base64.b64decode(''"
            + code
            + "''))'"
            + "; exit $LASTEXITCODE",
        ]
    cli = shutil.which("kaggle")
    if cli:
        python = (
            Path(cli).resolve().with_name("python.exe" if os.name == "nt" else "python")
        )
        if python.is_file():
            return [str(python), "-I", str(worker)]
    raise ApiUnavailable("Kaggle SDK environment unavailable")


class ApiChannel:
    name = "api"

    def __init__(self, profile: str = "local"):
        if profile not in {"local", "laptop"}:
            raise ValueError("Unsupported Kaggle API profile")
        self.profile = profile

    def _call(self, operation: str, slug: str, **fields: str) -> dict:
        if slug not in SUPPORTED:
            raise ValueError("Unsupported Kaggle competition")
        try:
            result = subprocess.run(
                _command(self.profile),
                input=json.dumps(dict(fields, operation=operation, slug=slug)).encode(
                    "ascii"
                ),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=180 if operation in {"submit", "download"} else 70,
                check=True,
                **no_window_subprocess_kwargs(),
            )
            limit = 4096
            if operation == "download":
                limit = ((api_worker.MAX_DOWNLOAD + 2) // 3) * 4 + 1024
            if len(result.stdout) <= limit:
                reply = json.loads(result.stdout)
                if isinstance(reply, dict) and "unavailable" not in reply:
                    return reply
        except (OSError, ValueError, subprocess.SubprocessError, ApiUnavailable):
            pass
        raise ApiUnavailable("Kaggle API operation could not be verified")

    def probe(self, slug: str) -> dict:
        reply = self._call("probe", slug)
        if (
            set(reply) != {"account", "entered", "remaining"}
            or not api_worker.valid_account(reply["account"])
            or type(reply["entered"]) is not bool
            or type(reply["remaining"]) is not int
            or reply["remaining"] < 0
            or (not reply["entered"] and reply["remaining"] != 0)
        ):
            raise ApiUnavailable("Kaggle account state could not be verified")
        return reply

    def submit(self, slug: str, raw: bytes, mark: str, *, account: str) -> str:
        api_worker.validate_submission(mark, account)
        if not isinstance(raw, bytes) or not 0 < len(raw) <= api_worker.MAX_SUBMISSION:
            raise ValueError("Invalid Kaggle submission size")
        try:
            reply = self._call(
                "submit",
                slug,
                data=base64.b64encode(raw).decode("ascii"),
                mark=mark,
                account=account,
            )
        except ApiUnavailable:
            return ""
        return api_worker.positive_ref(reply.get("ref"))

    def lookup(self, slug: str, mark: str) -> dict | None:
        api_worker.validate_mark(mark)
        reply = self._call("lookup", slug, mark=mark)
        if reply == {"found": False}:
            return None
        if (
            set(reply) != {"ref", "status", "score"}
            or not isinstance(reply["ref"], str)
            or not api_worker.positive_ref(reply["ref"])
            or reply["status"] not in ("complete", "pending", "error")
            or not isinstance(reply["score"], str)
        ):
            raise ApiUnavailable("Kaggle submission receipt could not be verified")
        return reply

    def download(
        self, slug: str, filename: str, *, account: str | None = None
    ) -> bytes:
        api_worker.validate_filename(filename)
        if account is None:
            reply = self._call("download", slug, filename=filename)
        else:
            if not api_worker.valid_account(account):
                raise ValueError("Invalid Kaggle account")
            reply = self._call("download", slug, filename=filename, account=account)
            if (
                set(reply) != {"data", "filename", "account", "size", "sha256"}
                or reply["filename"] != filename
                or not api_worker.valid_account(reply["account"])
                or reply["account"].casefold() != account.casefold()
                or type(reply["size"]) is not int
                or not 0 <= reply["size"] <= api_worker.MAX_DOWNLOAD
            ):
                raise ApiUnavailable("Kaggle download could not be verified")
        try:
            data = base64.b64decode(reply["data"], validate=True)
        except (KeyError, ValueError, TypeError):
            raise ApiUnavailable("Kaggle download could not be verified") from None
        if len(data) > api_worker.MAX_DOWNLOAD:
            raise ApiUnavailable("Kaggle download exceeds the supported size")
        if account is not None and (
            len(data) != reply["size"]
            or hashlib.sha256(data).hexdigest() != reply["sha256"]
        ):
            raise ApiUnavailable("Kaggle download could not be verified")
        return data

    def ranking(self, slug: str, team: str) -> dict:
        api_worker.validate_team(team)
        return self._call("ranking", slug, team=team)
