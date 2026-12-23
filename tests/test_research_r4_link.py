"""Real loopback sockets, no SSH or active workbench credentials."""

import contextlib
import http.client
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from core.web.routes.research_autodl import _worker_key
from scripts import research_r4_link as link


@contextlib.contextmanager
def listen(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}
        )
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(2)


@pytest.fixture
def proxy(tmp_path):
    upstream = "z" * 42
    calls = []

    class Backend(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/control-token":
                body = ('{"controlToken":"' + upstream + '"}').encode()
            else:
                calls.append(
                    (
                        self.path,
                        self.headers.get(link.CONTROL),
                        self.headers.get(link.WORKER),
                    )
                )
                body = b'{"ok":true}'
                if self.path.endswith("/submit"):
                    body = upstream.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

    for name, key in (("link.key", "a" * 64), ("worker.key", "b" * 64)):
        (tmp_path / name).write_text(key, encoding="ascii")
    with listen(Backend) as api, listen(link.handler(tmp_path, api)) as port:

        def send(path, method="POST", worker="", control="a" * 64):
            with contextlib.closing(
                http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            ) as connection:
                connection.request(
                    method,
                    path,
                    b"{}",
                    {
                        link.CONTROL: control,
                        link.WORKER: worker,
                        "Content-Type": "application/json",
                    },
                )
                response = connection.getresponse()
                assert upstream.encode() not in response.read()
                return response.status

        yield send, calls


def test_dawn_only_and_no_control_bootstrap(proxy):
    send, calls = proxy
    for path in (
        "/api/control-token",
        link.BASE + "/resident/start",
        link.BASE + "/autodl/authorize",
        link.BASE + "/autodl/jobs/../claim",
        link.BASE.replace("dawn", "other") + "/autodl/quote-request",
    ):
        assert send(path, worker="b" * 64) == 404
        assert send(path, "GET") == 404
    assert send(link.BASE + "/resident", "GET", control="x" * 64) == 403
    assert not calls
    assert send(link.BASE + "/resident", "GET") == 200
    assert send(link.BASE + "/autodl/quote-request") == 200
    assert all(row[1:] == ("z" * 42, None) for row in calls)


def test_protected_job_requests_and_rotation(proxy, tmp_path):
    send, calls = proxy
    url = link.BASE + "/autodl/jobs/job_1/"
    assert send(url + "claim") == 403
    assert send(url + "heartbeat", worker="b" * 64) == 200
    assert calls[-1][1:] == ("z" * 42, "b" * 64)
    assert send(url + "submit", worker="b" * 64) == 503
    key = tmp_path / "worker.key"
    key.write_text("c" * 64, encoding="ascii")
    assert _worker_key(key) == "c" * 64
    assert send(url + "fail", worker="b" * 64) == 403
    assert send(url + "fail", worker="c" * 64) == 200
    key.unlink()
    assert send(url + "claim", worker="c" * 64) == 503
    assert _worker_key(key) == _worker_key(Path("relative")) == ""
