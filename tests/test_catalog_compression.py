"""Verify compression through the real middleware stack, including the control guard."""

from fastapi.testclient import TestClient
import pytest
from starlette.responses import Response

from core.web.app import create_app
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token

CATALOG = {"items": ["工作台目录" * 2000]}


@pytest.fixture(scope="module")
def client():
    app = create_app()
    app.state.web_routes_registered = True

    @app.get("/api/sessions/bootstrap")
    @app.get("/api/skills")
    @app.get("/api/agents")
    @app.get("/api/agents/config-workspace")
    @app.post("/api/agents")
    def catalog(small: bool = False):
        return {"items": []} if small else CATALOG

    @app.get("/api/sessions/example/events")
    def events():
        return Response("data: hello\n\n" * 2000, media_type="text/event-stream")

    # No lifespan: the test supplies the routes and needs no running services.
    return TestClient(app, base_url="http://127.0.0.1", headers={CONTROL_TOKEN_HEADER: get_control_token()})


@pytest.mark.parametrize("path", ["/api/sessions/bootstrap", "/api/agents", "/api/skills"])
def test_catalog_compression_is_negotiated_and_lossless(client, path):
    response = client.get(path, headers={"Accept-Encoding": "gzip, deflate"})
    assert response.headers["content-encoding"] == "gzip"
    assert "accept-encoding" in response.headers["vary"].lower()
    assert int(response.headers["content-length"]) < len(response.content)
    assert response.json() == CATALOG

    for encoding in ("identity", "br, gzip;q=0.00"):
        plain = client.get(path, headers={"Accept-Encoding": encoding})
        assert "content-encoding" not in plain.headers
        assert plain.content == response.content


def test_small_reads_writes_streams_and_other_routes_bypass_compression(client):
    for method, path in (
        ("GET", "/api/sessions/bootstrap?small=true"),
        ("GET", "/api/agents/config-workspace"),
        ("GET", "/api/sessions/example/events"),
        ("POST", "/api/agents"),
    ):
        response = client.request(method, path, headers={"Accept-Encoding": "gzip"})
        assert response.status_code == 200
        assert "content-encoding" not in response.headers

    denied = client.get("/api/agents", headers={CONTROL_TOKEN_HEADER: "", "Accept-Encoding": "gzip"})
    assert denied.status_code == 403
    assert "content-encoding" not in denied.headers
