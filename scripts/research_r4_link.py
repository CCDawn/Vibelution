"""Dawn-only relay. The workbench control token never goes to the leased machines or msa2."""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import re
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CONTROL = "X-Vibelution-Control-Token"
WORKER = "X-MSA2-Worker-Token"
BASE = "/api/teams/dawn/research-r4"
JOBS = re.compile(
    re.escape(BASE)
    + r"/autodl/jobs/[A-Za-z0-9][A-Za-z0-9._:-]{0,63}/(claim|heartbeat|submit|fail)"
)
MAX_BYTES = 512 * 1024
REMOTE_HOST = "127.0.0.1"
REMOTE_PORT = 19443
_POLL_INTERVAL_SECONDS = 0.05
_RECONNECT_DELAY_SECONDS = 15.0
_TERMINATE_TIMEOUT_SECONDS = 3.0


def _get_key(path):
    value = Path(path).read_text("ascii").strip()
    if not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("invalid relay key")
    return value


def _request(port, method, path, body=None, headers=None):
    with contextlib.closing(
        http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    ) as connection:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read(MAX_BYTES + 1)
        if (
            len(data) > MAX_BYTES
            or response.getheader("Content-Type", "").split(";")[0]
            != "application/json"
        ):
            raise ValueError("unexpected response")
        return response.status, data


def forward(port, path, data, worker_key):
    status, response = _request(port, "GET", "/api/control-token")
    if status != 200:
        raise ValueError("unavailable")
    key = json.loads(response)["controlToken"]
    if not isinstance(key, str) or len(key) < 16:
        raise ValueError("invalid control session")
    headers = {CONTROL: key, "Content-Type": "application/json"}
    if worker_key:
        headers[WORKER] = worker_key
    status, result = _request(
        port, "GET" if data is None else "POST", path, data, headers
    )
    if status != 200:
        # Never forward validation input echoes, upstream diagnostic traces or redirects.
        return (
            status if status in {400, 403, 404, 409, 422, 503} else 502
        ), b'{"error":"request rejected"}'
    if key.encode() in result or (worker_key and worker_key.encode() in result):
        raise ValueError("sensitive response")
    return status, result


def handler(directory, port):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *args):
            pass

        def respond(self, status, body=b"{}"):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != BASE + "/resident":
                return self.respond(404)
            self.dispatch(None, False)

        def do_POST(self):
            worker = bool(JOBS.fullmatch(self.path))
            if not worker and self.path != BASE + "/autodl/quote-request":
                return self.respond(404)
            length = self.headers.get_all("Content-Length") or []
            if (
                len(length) != 1
                or not re.fullmatch("[0-9]{1,5}", length[0])
                or self.headers.get("Transfer-Encoding")
                or self.headers.get_content_type() != "application/json"
                or not 0 < int(length[0]) <= 65536
            ):
                return self.respond(400)
            body = self.rfile.read(int(length[0]))
            if len(body) != int(length[0]):
                return self.respond(400)
            self.dispatch(body, worker)

        def dispatch(self, data, worker):
            try:

                def valid(header, name):
                    values = self.headers.get_all(header) or []
                    return len(values) == 1 and secrets.compare_digest(
                        values[0].encode(), _get_key(directory / name).encode()
                    )

                if not valid(CONTROL, "link.key") or (
                    worker and not valid(WORKER, "worker.key")
                ):
                    return self.respond(403)
                result = forward(
                    port,
                    self.path,
                    data,
                    _get_key(directory / "worker.key") if worker else None,
                )
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                http.client.HTTPException,
            ):
                return self.respond(503)
            self.respond(*result)

    return Handler


def _stop_child(child) -> None:
    if child.poll() is not None:
        return
    try:
        child.terminate()
    except OSError:
        pass
    try:
        child.wait(timeout=_TERMINATE_TIMEOUT_SECONDS)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        child.kill()
    except OSError:
        pass
    child.wait(timeout=_TERMINATE_TIMEOUT_SECONDS)


def _wait_reconnect(should_stop: Callable[[], bool]) -> None:
    deadline = time.monotonic() + _RECONNECT_DELAY_SECONDS
    while not should_stop():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(_POLL_INTERVAL_SECONDS, remaining))


def serve(directory, backend, remote=REMOTE_PORT, should_stop=None):
    stop = should_stop or (lambda: False)
    if os.name != "nt":
        raise RuntimeError("research_r4_link is Windows-only")
    directory = Path(directory).resolve(strict=True)
    ssh = Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe"
    for name in ("link.key", "worker.key"):
        _get_key(directory / name)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler(directory, backend)) as server:
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": _POLL_INTERVAL_SECONDS},
            daemon=True,
        )
        started = False
        args = [
            str(ssh),
            "-NT",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=3",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "ForwardAgent=no",
            "-o",
            "ForwardX11=no",
            "-R",
            f"{REMOTE_HOST}:{remote}:127.0.0.1:{server.server_port}",
            "msa2",
        ]
        try:
            thread.start()
            started = True
            while not stop():
                # No remote shell and no workbench port forwarding. Reconnect after suspend.
                with subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                ) as child:
                    try:
                        while child.poll() is None and not stop():
                            time.sleep(_POLL_INTERVAL_SECONDS)
                    finally:
                        _stop_child(child)
                if stop():
                    break
                _wait_reconnect(stop)
        finally:
            if started:
                server.shutdown()
                thread.join(timeout=_TERMINATE_TIMEOUT_SECONDS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", required=True)
    parser.add_argument("--backend", type=int, required=True)
    parser.add_argument("--remote", type=int, default=REMOTE_PORT)
    args = parser.parse_args()
    serve(args.directory, args.backend, args.remote)
