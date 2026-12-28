"""Fixed Kaggle read operations. No dynamic shell fragments or account export."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

import httpx

from scripts.windowless_subprocess import no_window_subprocess_kwargs

from .competition import SUPPORTED, Snapshot, parse_snapshot
from .squares import SLUG

# Use the named competition option. The positional slug in "pages list" is
# parsed differently by CLI 2.2.5 and the newer subcommand parser.
_READS = {
    "list": ("list", "-s", SLUG, "--format", "json"),
    "files": ("files", SLUG, "--format", "json"),
    "pages": ("pages", "--competition", SLUG, "--content", "--format", "json"),
    "submission-limits": ("submission-limits", SLUG, "--json"),
}
_METRIC_API = "https://www.kaggle.com/api/v1/kernels/pull/metric/" + SLUG


def read_cli(profile: str, operation: str, slug: str = SLUG) -> dict | list | None:
    # Public discovery accepts validated competition links. Dataset and account
    # operations stay restricted to the reviewed competition list.
    public = operation in {"list", "pages"} and re.fullmatch(
        r"[a-z0-9][a-z0-9-]{0,119}", slug
    )
    if operation not in _READS or (slug not in SUPPORTED and not public):
        raise ValueError("未支持的读取操作")
    command = [
        "kaggle",
        "competitions",
        *(slug if item == SLUG else item for item in _READS[operation]),
    ]
    if profile == "laptop":
        # This profile is selected by the operator, never by the API caller.
        command = [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "laptop",
            '[Console]::OutputEncoding=[Text.Encoding]::UTF8; $env:PYTHONIOENCODING="utf-8"; '
            + " ".join(command)
            + "; exit $LASTEXITCODE",
        ]
    elif profile != "local":
        raise ValueError("未配置此 Kaggle 读取环境")
    try:
        result = subprocess.run(
            command,
            timeout=50,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            **no_window_subprocess_kwargs(),
        )
        if result.returncode or len(result.stdout) > 2_000_000:
            return None
        text = result.stdout.decode("utf-8-sig").strip()
        if text.startswith("Warning:"):
            text = text.partition("\n")[2]
        return json.loads(text)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        # CLI diagnostics may include private account or local environment data.
        return None


def read_metric() -> dict | None:
    """Hash the public scoring cell as data only. Never import or execute it."""
    try:
        with httpx.stream(
            "GET", _METRIC_API, timeout=15, follow_redirects=False
        ) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > 1_000_000:
                    return None
        payload = json.loads(data)
        cells = json.loads(payload["blob"]["source"])["cells"]
        (code,) = [cell["source"] for cell in cells if cell["cell_type"] == "code"]
        return {
            "version": payload["metadata"]["currentVersionNumber"],
            "sourceSha256": hashlib.sha256("".join(code).encode()).hexdigest(),
        }
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return None


def fetch_snapshot(slug: str, *, profile: str | None = None) -> Snapshot:
    if slug not in SUPPORTED:
        return parse_snapshot(slug, {})
    profile = profile or os.environ.get("VIBELUTION_KAGGLE_READER", "local")
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = {op: pool.submit(read_cli, profile, op, slug) for op in _READS}
        if slug == SLUG:
            jobs["metric"] = pool.submit(read_metric)
        return parse_snapshot(slug, {name: job.result() for name, job in jobs.items()})
