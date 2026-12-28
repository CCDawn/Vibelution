"""One interactive Kaggle application window, bound to a local operator."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sys
from pathlib import Path

from fastapi import WebSocket, WebSocketDisconnect

from core.research.kaggle.competition import parse_link
from core.web import control
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    local_control_operator,
)
from core.web.services.team_workflow.research_runtime.operator_permissions import (
    operator_has_privileged_role,
)
from scripts.windowless_subprocess import no_window_subprocess_kwargs

_exclusive = asyncio.Lock()
_DRIVER = Path(__file__).resolve().parents[4] / "infrastructure" / "kaggle_window.py"


def _same_origin(socket: WebSocket) -> bool:
    host = socket.headers.get("host", "")
    scheme = "https" if socket.scope["scheme"] == "wss" else "http"
    return bool(
        socket.client
        and socket.client.host in {"127.0.0.1", "::1"}
        and re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", host)
        and socket.headers.get("origin") == f"{scheme}://{host}"
        and not socket.scope.get("query_string")
        and operator_has_privileged_role(local_control_operator().roles)
    )


def _handshake(raw: str) -> tuple[str, str]:
    if len(raw) > 2560:
        raise ValueError
    payload = json.loads(raw)
    if not isinstance(payload, dict) or set(payload) != {"auth", "url", "view"}:
        raise ValueError
    if not all(isinstance(v, str) and v.isascii() for v in payload.values()):
        raise ValueError
    if not secrets.compare_digest(payload["auth"], control.get_control_token()):
        raise ValueError
    if not re.fullmatch("[a-f0-9]{24}", payload["view"]):
        raise ValueError
    return parse_link(payload["url"]), payload["view"]


async def _drive(socket: WebSocket, slug: str, view: str) -> None:
    if not sys.platform.startswith("linux") or not os.getenv("DISPLAY"):
        raise ValueError
    process = await asyncio.create_subprocess_exec(
        "/usr/bin/python3",
        "-I",
        "-B",
        str(_DRIVER),
        slug,
        view,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={
            k: os.environ[k]
            for k in (
                "HOME",
                "PATH",
                "LANG",
                "DISPLAY",
                "XAUTHORITY",
                "XDG_RUNTIME_DIR",
                "DBUS_SESSION_BUS_ADDRESS",
            )
            if k in os.environ
        },
        **no_window_subprocess_kwargs(),
    )
    assert process.stdin and process.stdout
    writer, reader = process.stdin, process.stdout

    async def receive():
        while True:
            packet = await asyncio.wait_for(socket.receive_bytes(), timeout=15)
            if not 0 < len(packet) <= 16:
                raise ValueError
            writer.write(bytes([len(packet)]) + packet)
            await writer.drain()

    async def send():
        while True:
            length = int.from_bytes(await reader.readexactly(4), "big")
            if not 0 < length <= 4 * 1024 * 1024:
                raise ValueError
            await socket.send_bytes(await reader.readexactly(length))

    tasks = [asyncio.create_task(fn()) for fn in (receive, send)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED, timeout=1800)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        try:
            await asyncio.wait_for(process.wait(), timeout=2)
        except TimeoutError:
            if process.returncode is None:
                process.kill()
            await process.wait()


async def serve(socket: WebSocket):
    if not _same_origin(socket):
        await socket.close(code=1008)
        return
    await socket.accept()
    code = 1008
    try:
        # Authenticate in the first frame, never in the URL or a loggable subprotocol.
        slug, view = _handshake(
            await asyncio.wait_for(socket.receive_text(), timeout=6)
        )
        if _exclusive.locked():
            code = 1013
        else:
            async with _exclusive:
                code = 1011
                await _drive(socket, slug, view)
    except (
        WebSocketDisconnect,
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        RecursionError,
    ):
        pass
    finally:
        try:
            await socket.close(code=code)
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
