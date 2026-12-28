"""The interactive view is restricted to one local control operator and one app."""

import json
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient

from core.infrastructure import kaggle_window as window
from core.web.routes.team_workflows.kaggle import router
from core.web.services.team_workflow.kaggle import inline_browser as inline

URL = "https://www.kaggle.com/competitions/santa-2026"
VIEW = "1a" * 12
ORIGIN = "http://127.0.0.1:18782"
PATH = "/api/kaggle/server-browser/view"


@pytest.fixture
def service(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    drive = AsyncMock()
    monkeypatch.setattr(inline, "_drive", drive)
    monkeypatch.setattr(inline.control, "get_control_token", lambda: "fixture")
    return app, drive


def open_view(app, fields, origin=ORIGIN, peer="127.0.0.1", path=PATH):
    client = TestClient(app, base_url=ORIGIN, client=(peer, 8080))
    with client.websocket_connect(
        ORIGIN.replace("http:", "ws:") + path, headers={"origin": origin}
    ) as ws:
        ws.send_text(json.dumps(fields))
        ws.receive_bytes()


def test_view_connects_only_to_named_competition(service):
    app, drive = service
    with pytest.raises(WebSocketDisconnect):
        open_view(app, {"url": URL + "/data", "auth": "fixture", "view": VIEW})
    drive.assert_awaited_once()
    assert drive.await_args.args[1:] == ("santa-2026", VIEW)


@pytest.mark.parametrize(
    "fields",
    [
        {"auth": "bad"},
        {"view": "-"},
        {"window": 1},
        {"profile": "another"},
        {"url": "http://localhost/path"},
        {"url": "https://example.org/c/test"},
    ],
)
def test_rejects_invalid_parameters(service, fields):
    app, drive = service
    with pytest.raises(WebSocketDisconnect):
        open_view(app, {"url": URL, "auth": "fixture", "view": VIEW, **fields})
    drive.assert_not_awaited()


@pytest.mark.parametrize(
    "options",
    [
        {"origin": "https://example.org"},
        {"origin": ""},
        {"origin": "http://localhost:18782"},
        {"peer": "192.0.2.1"},
        {"path": PATH + "?anything=1"},
    ],
)
def test_view_is_loopback_same_origin_only(service, options):
    app, drive = service
    with pytest.raises(WebSocketDisconnect):
        open_view(app, {"url": URL, "auth": "fixture", "view": VIEW}, **options)
    drive.assert_not_awaited()


def test_generic_tabs_cannot_be_used_as_apps(monkeypatch):
    items = [
        (10, 1, "google-chrome (/path).VibelutionDawn host Login or Register | Kaggle")
    ]
    monkeypatch.setattr(window, "windows", lambda: iter(items))
    assert window.find_app("santa-2026") is None
    items.append((11, 1, window.app_class("santa-2026") + "host Santa 2026 | Kaggle"))
    assert window.find_app("santa-2026") == (11, 1)
    assert window.find_app("different") is None
    items.append((12, 1, items[-1][2]))
    with pytest.raises(ValueError):
        window.find_app("santa-2026")


def test_native_mode_rejects_input_and_restores_window(monkeypatch):
    app = object.__new__(window.App)
    app.parent = 99
    closed = []
    monkeypatch.setattr(app, "close", lambda: closed.append(True))
    monkeypatch.setattr(window, "emit", lambda _: None)
    monkeypatch.setattr(window, "read_packet", lambda: b"F")
    with pytest.raises(ValueError):
        app.run()
    assert closed == [True]
