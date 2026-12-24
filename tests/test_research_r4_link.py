"""Real loopback sockets, no SSH or active workbench credentials."""

import contextlib
import http.client
import logging
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from config.models import ResearchR4RuntimeConfig
from core.web.routes.research_autodl import _worker_key
from core.web.services import research_r4_runtime as r4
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


def test_worker_key_is_never_echoed(tmp_path):
    worker_key = "b" * 64
    for name, value in (("link.key", "a" * 64), ("worker.key", worker_key)):
        (tmp_path / name).write_text(value, encoding="ascii")

    class Backend(BaseHTTPRequestHandler):
        def do_GET(self):
            body = (
                '{"controlToken":"' + "z" * 42 + '"}'
                if self.path == "/api/control-token"
                else worker_key
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

    with listen(Backend) as api, listen(link.handler(tmp_path, api)) as port:
        with contextlib.closing(
            http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        ) as connection:
            connection.request(
                "POST",
                link.BASE + "/autodl/jobs/job_1/claim",
                b"{}",
                {
                    link.CONTROL: "a" * 64,
                    link.WORKER: worker_key,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            body = response.read()
    assert response.status == 503
    assert worker_key.encode() not in body


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def _write_keys(directory):
    for name, value in (("link.key", "a" * 64), ("worker.key", "b" * 64)):
        (directory / name).write_text(value, encoding="ascii")


def test_msa2_link_config_defaults_and_bounds():
    assert ResearchR4RuntimeConfig().msa2_link_backend_port == 0
    assert (
        ResearchR4RuntimeConfig(
            enabled=True,
            team_ids=["dawn"],
            msa2_link_backend_port=8000,
        ).msa2_link_backend_port
        == 8000
    )
    for invalid in (-1, 65536):
        with pytest.raises(ValueError):
            ResearchR4RuntimeConfig(msa2_link_backend_port=invalid)


@pytest.mark.skipif(os.name != "nt", reason="Dawn msa2 relay is Windows-only")
def test_msa2_link_settings_gate_on_dawn_and_worker_key_path(tmp_path):
    worker = tmp_path / "worker.key"
    worker.write_text("b" * 64, encoding="ascii")

    def config(**overrides):
        values = {
            "enabled": True,
            "team_ids": ["dawn"],
            "worker_token_file": str(worker),
            "msa2_link_backend_port": 8000,
        }
        values.update(overrides)
        return ResearchR4RuntimeConfig(**values)

    assert r4._msa2_link_settings(config()) == (tmp_path, 8000)
    assert r4._msa2_link_settings(config(enabled=False)) is None
    assert r4._msa2_link_settings(config(team_ids=["other"])) is None
    assert r4._msa2_link_settings(config(team_ids=["dawn", "other"])) is None
    assert r4._msa2_link_settings(config(msa2_link_backend_port=0)) is None
    for invalid in ("worker.key", str(tmp_path / "link.key"), ""):
        with pytest.raises(ValueError):
            r4._msa2_link_settings(config(worker_token_file=invalid))


@pytest.mark.skipif(os.name != "nt", reason="Dawn msa2 relay is Windows-only")
def test_serve_terminates_inflight_ssh_and_closes_listener(tmp_path, monkeypatch):
    _write_keys(tmp_path)
    spawned = threading.Event()
    instances = []
    calls = []

    class Child:
        def __init__(self):
            self.returncode = None
            self.terminated = False
            self.wait_calls = []
            instances.append(self)
            spawned.set()

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = 0

        def wait(self, timeout=None):
            self.wait_calls.append(timeout)
            return self.returncode

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return Child()

    monkeypatch.setattr(link.subprocess, "Popen", fake_popen)
    stop = threading.Event()
    finished = {}

    def run():
        started = time.monotonic()
        link.serve(tmp_path, 8000, 19443, should_stop=stop.is_set)
        finished["elapsed"] = time.monotonic() - started

    thread = threading.Thread(target=run)
    thread.start()
    assert spawned.wait(2)
    assert calls
    stop.set()
    thread.join(2)
    assert not thread.is_alive()
    assert finished["elapsed"] < 1.5
    assert instances[0].terminated
    assert instances[0].wait_calls == [link._TERMINATE_TIMEOUT_SECONDS]
    args, kwargs = calls[0]
    remote = args[args.index("-R") + 1]
    assert remote.startswith("127.0.0.1:19443:127.0.0.1:")
    assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert "a" * 64 not in " ".join(args)
    assert "b" * 64 not in " ".join(args)
    local_port = int(remote.rsplit(":", 1)[1])
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", local_port), timeout=0.2)


@pytest.mark.skipif(os.name != "nt", reason="Dawn msa2 relay is Windows-only")
def test_serve_stops_during_reconnect_wait_without_waiting_15_seconds(
    tmp_path, monkeypatch
):
    _write_keys(tmp_path)
    exited = threading.Event()
    spawned = []

    class ExitedChild:
        def poll(self):
            exited.set()
            return 0

        def terminate(self):
            raise AssertionError("already exited")

        def wait(self, timeout=None):
            raise AssertionError("already reaped")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_popen(args, **kwargs):
        spawned.append(args)
        return ExitedChild()

    monkeypatch.setattr(link.subprocess, "Popen", fake_popen)
    stop = threading.Event()
    finished = {}

    def run():
        started = time.monotonic()
        link.serve(tmp_path, 8000, should_stop=stop.is_set)
        finished["elapsed"] = time.monotonic() - started

    thread = threading.Thread(target=run)
    thread.start()
    assert exited.wait(2)
    time.sleep(0.1)
    stop.set()
    thread.join(2)
    assert not thread.is_alive()
    assert finished["elapsed"] < 1.5
    assert len(spawned) == 1


@pytest.mark.skipif(os.name != "nt", reason="Dawn msa2 relay is Windows-only")
def test_serve_kills_stubborn_ssh_after_terminate_timeout(tmp_path, monkeypatch):
    _write_keys(tmp_path)
    spawned = threading.Event()
    instances = []

    class StubbornChild:
        def __init__(self):
            self.killed = False
            instances.append(self)
            spawned.set()

        def poll(self):
            return 0 if self.killed else None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            if not self.killed:
                raise subprocess.TimeoutExpired("ssh", timeout)
            return 0

        def kill(self):
            self.killed = True

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(link.subprocess, "Popen", lambda *a, **k: StubbornChild())
    stop = threading.Event()
    thread = threading.Thread(
        target=link.serve,
        args=(tmp_path, 8000),
        kwargs={"should_stop": stop.is_set},
    )
    thread.start()
    assert spawned.wait(2)
    stop.set()
    thread.join(2)
    assert not thread.is_alive()
    assert instances[0].killed


def _runtime_config(tmp_path, **overrides):
    worker = tmp_path / "worker.key"
    worker.write_text("b" * 64, encoding="ascii")
    values = {
        "enabled": True,
        "team_ids": ["dawn"],
        "worker_token_file": str(worker),
        "msa2_link_backend_port": 8000,
    }
    values.update(overrides)
    return ResearchR4RuntimeConfig(**values)


def test_serve_residents_hosts_link_and_stops_it(tmp_path, monkeypatch):
    config = _runtime_config(tmp_path)
    fleet_closed = []

    class Fleet:
        def __init__(self, _config):
            pass

        def close(self):
            fleet_closed.append(True)

    monkeypatch.setattr(r4, "load_config", lambda: config)
    monkeypatch.setattr(r4, "ResidentFleet", Fleet)
    invoked = threading.Event()
    seen = {}

    def fake_serve(directory, backend, remote, *, should_stop):
        seen.update(
            {
                "directory": directory,
                "backend": backend,
                "remote": remote,
                "stop": should_stop,
            }
        )
        invoked.set()
        while not should_stop():
            time.sleep(0.01)
        seen["stopped"] = True

    monkeypatch.setattr(link, "serve", fake_serve)
    stop = threading.Event()
    app = SimpleNamespace(state=SimpleNamespace(research_r4=None))
    thread = threading.Thread(
        target=r4.serve_residents,
        args=(app,),
        kwargs={"should_stop": stop.is_set},
    )
    thread.start()
    assert invoked.wait(2)
    assert seen["directory"] == tmp_path
    assert seen["backend"] == 8000
    assert seen["remote"] == 19443
    assert not seen["stop"]()
    assert isinstance(app.state.research_r4, Fleet)
    stop.set()
    thread.join(2)
    assert not thread.is_alive()
    assert seen["stopped"]
    assert fleet_closed == [True]
    assert app.state.research_r4 is None


def test_serve_residents_isolates_link_exception(tmp_path, monkeypatch, caplog):
    config = _runtime_config(tmp_path)
    fleet_closed = []

    class Fleet:
        def __init__(self, _config):
            pass

        def close(self):
            fleet_closed.append(True)

    monkeypatch.setattr(r4, "load_config", lambda: config)
    monkeypatch.setattr(r4, "ResidentFleet", Fleet)
    failed = threading.Event()

    def broken_serve(*args, **kwargs):
        failed.set()
        raise RuntimeError("b" * 64)

    monkeypatch.setattr(link, "serve", broken_serve)
    caplog.set_level(logging.WARNING, logger=r4.__name__)
    stop = threading.Event()
    app = SimpleNamespace(state=SimpleNamespace(research_r4=None))
    thread = threading.Thread(
        target=r4.serve_residents,
        args=(app,),
        kwargs={"should_stop": stop.is_set},
    )
    thread.start()
    assert failed.wait(2)
    time.sleep(0.1)
    assert thread.is_alive()
    assert isinstance(app.state.research_r4, Fleet)
    stop.set()
    thread.join(2)
    assert not thread.is_alive()
    assert fleet_closed == [True]
    assert app.state.research_r4 is None
    assert "RuntimeError" in caplog.text
    assert "b" * 64 not in caplog.text


def test_invalid_link_config_does_not_stop_resident_runtime(
    tmp_path, monkeypatch, caplog
):
    config = _runtime_config(tmp_path, worker_token_file=str(tmp_path / "link.key"))
    fleet_closed = []

    class Fleet:
        def __init__(self, _config):
            pass

        def close(self):
            fleet_closed.append(True)

    monkeypatch.setattr(r4, "load_config", lambda: config)
    monkeypatch.setattr(r4, "ResidentFleet", Fleet)
    invoked = []
    monkeypatch.setattr(link, "serve", lambda *a, **k: invoked.append(True))
    caplog.set_level(logging.WARNING, logger=r4.__name__)
    stop = threading.Event()
    app = SimpleNamespace(state=SimpleNamespace(research_r4=None))
    thread = threading.Thread(
        target=r4.serve_residents,
        args=(app,),
        kwargs={"should_stop": stop.is_set},
    )
    thread.start()
    _wait_until(lambda: "configuration rejected" in caplog.text)
    assert thread.is_alive()
    assert isinstance(app.state.research_r4, Fleet)
    stop.set()
    thread.join(2)
    assert not thread.is_alive()
    assert invoked == []
    assert fleet_closed == [True]
    assert app.state.research_r4 is None
