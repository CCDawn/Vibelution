"""Index document carries the release identity meta for the layered freshness UI."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.web.app import create_app
from core.web.route_bootstrap import register_spa_routes
from core.web.static_spa import (
    FALLBACK_RELEASE_ID,
    RELEASE_META_NAME,
    inject_release_meta,
    resolve_index_release_id,
    web_index_response,
    web_spa_fallback_response,
)


def _seed_dist(tmp_path, release_name=""):
    dist_dir = tmp_path / (release_name or "web-dist")
    dist_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><head><title>app</title></head><body>app shell</body></html>",
        encoding="utf-8",
    )
    return dist_dir


def test_index_html_injects_release_meta_from_release_directory(tmp_path):
    dist = _seed_dist(tmp_path, release_name="release-8fb7a9925f")

    response = web_index_response(dist)

    assert response.status_code == 200
    assert f'<meta name="{RELEASE_META_NAME}" content="release-8fb7a9925f">' in response.body.decode("utf-8")
    # The meta lands inside <head>, before existing head content.
    assert response.body.decode("utf-8").index(f'<meta name="{RELEASE_META_NAME}"') < response.body.decode("utf-8").index("<title>")
    # Cache semantics stay untouched.
    assert response.headers["cache-control"] == "no-store, no-cache, must-revalidate, max-age=0"


def test_index_html_uses_serving_release_over_directory_name(tmp_path):
    dist = _seed_dist(tmp_path, release_name="release-on-disk-name")

    release_id = resolve_index_release_id(dist, {"release": "release-serving-meta", "buildKey": "key-1"})

    assert release_id == "release-serving-meta"


def test_fallback_tree_uses_provenance_build_key(tmp_path):
    dist = _seed_dist(tmp_path)
    (dist / ".vibelution-build.json").write_text('{"buildKey": "b1og2cal3ke4"}', encoding="utf-8")

    assert resolve_index_release_id(dist) == "b1og2cal3ke4"
    response = web_index_response(dist)
    assert f'content="b1og2cal3ke4"' in response.body.decode("utf-8")


def test_fallback_tree_without_any_identity_degrades_to_fallback(tmp_path):
    dist = _seed_dist(tmp_path)

    assert resolve_index_release_id(dist) == FALLBACK_RELEASE_ID
    response = web_index_response(dist)
    assert f'content="{FALLBACK_RELEASE_ID}"' in response.body.decode("utf-8")


def test_release_meta_escapes_attribute_content():
    html = inject_release_meta("<html><head></head></html>", 'x" onload="y')

    assert 'content="x&quot; onload=&quot;y"' in html


def test_inject_release_meta_without_head_tag_still_places_meta():
    html = inject_release_meta("<!doctype html><html><body>hi</body></html>", "release-x")

    assert html.startswith("<!doctype html><html><head>")
    assert f'<meta name="{RELEASE_META_NAME}" content="release-x">' in html

    prepended = inject_release_meta("<!doctype>", "release-x")
    assert prepended.startswith(f'<meta name="{RELEASE_META_NAME}" content="release-x">')


def test_spa_fallback_document_also_carries_release_meta(tmp_path):
    dist = _seed_dist(tmp_path, release_name="release-fall1back2")

    response = web_spa_fallback_response("chat", dist)

    assert response.status_code == 200
    assert f'<meta name="{RELEASE_META_NAME}" content="release-fall1back2">' in response.body.decode("utf-8")


def test_app_index_route_injects_serving_release_meta(tmp_path, monkeypatch):
    dist = _seed_dist(tmp_path, release_name="release-via-route01")
    # create_app pins the serving dist through build_serving_metadata before
    # route registration, so the pin must point at this tmp release.
    monkeypatch.setattr(
        "core.web.app.build_serving_metadata",
        lambda project_root, **kwargs: {
            "schemaVersion": 1,
            "apiContractVersion": "v1",
            "frontend": {"buildKey": "key-via-route01", "release": "release-via-route01", "dist": str(dist)},
            "backend": {"head": "", "dirty": False, "pid": 1, "startedAt": ""},
        },
    )
    monkeypatch.setattr("core.web.route_bootstrap._web_dist", lambda: dist)
    client = TestClient(create_app())

    response = client.get("/")
    assert response.status_code == 200
    assert f'<meta name="{RELEASE_META_NAME}" content="release-via-route01">' in response.text

    fallback = client.get("/chat")
    assert fallback.status_code == 200
    assert f'<meta name="{RELEASE_META_NAME}" content="release-via-route01">' in fallback.text


def test_index_response_without_release_meta_argument_resolves_itself(tmp_path):
    dist = _seed_dist(tmp_path)

    response = web_index_response(dist)
    assert f'<meta name="{RELEASE_META_NAME}"' in response.body.decode("utf-8")


def test_index_head_probe_matches_get_headers_without_a_body(tmp_path):
    dist = _seed_dist(tmp_path, release_name="release-head-probe")
    app = FastAPI()
    register_spa_routes(app, web_dist=dist)
    client = TestClient(app)

    document = client.get("/")
    probe = client.head("/")

    assert document.status_code == probe.status_code == 200
    assert probe.content == b""
    assert document.headers["etag"].startswith('"')
    assert document.headers["etag"].endswith('"')
    assert document.headers["content-length"] == str(len(document.content))
    for header in ("etag", "content-type", "content-length", "cache-control", "pragma", "expires"):
        assert probe.headers[header] == document.headers[header]


@pytest.mark.parametrize("changed_surface", ["html", "release"])
def test_index_etag_is_stable_until_served_document_changes(tmp_path, changed_surface):
    dist = _seed_dist(tmp_path)
    original = web_index_response(dist, "release-a")
    unchanged = web_spa_fallback_response("chat", dist, "release-a")

    assert original.body == unchanged.body
    assert original.headers["etag"] == unchanged.headers["etag"]

    if changed_surface == "html":
        index_path = dist / "index.html"
        index_path.write_text(index_path.read_text(encoding="utf-8").replace("app shell", "new shell"), encoding="utf-8")
        changed = web_index_response(dist, "release-a")
    else:
        changed = web_index_response(dist, "release-b")

    assert original.body != changed.body
    assert original.headers["etag"] != changed.headers["etag"]
    assert changed.headers["cache-control"] == original.headers["cache-control"]


def test_index_head_preserves_frontend_unavailable_status(tmp_path):
    dist = _seed_dist(tmp_path)
    app = FastAPI()
    register_spa_routes(app, web_dist=dist)
    dist.rename(tmp_path / "removed-dist")
    client = TestClient(app)

    document = client.get("/")
    probe = client.head("/")

    assert document.status_code == probe.status_code == 503
    assert probe.content == b""
    assert "etag" not in probe.headers
    assert probe.headers["content-length"] == document.headers["content-length"]


def test_legacy_probe_reports_only_a_ready_explicit_upgrade_on_the_same_page(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_RESTART_FROM_RELEASE", "release-before")
    app = FastAPI()
    register_spa_routes(app, web_dist=_seed_dist(tmp_path, "release-after"))
    client = TestClient(app)
    headers = {"Referer": "http://testserver/chat?session=example", "Sec-Fetch-Site": "same-origin"}
    warming = client.head("/", headers=headers)
    assert "etag" not in warming.headers and "set-cookie" not in warming.headers

    app.state.web_routes_registered = True
    app.state.web_shell_ready = True
    document = client.get("/", headers=headers)
    assert "set-cookie" not in document.headers
    assert "set-cookie" not in client.head("/").headers
    assert "set-cookie" not in client.head("/", headers={**headers, "Sec-Fetch-Site": "cross-site"}).headers
    assert "set-cookie" not in client.head("/", headers={**headers, "Referer": "http://testserver/"}).headers
    probe = client.head("/", headers=headers)
    assert probe.headers["etag"] == document.headers["etag"]
    marker = probe.headers["set-cookie"]
    assert "vibelution_lifecycle_operation=restart%3A" in marker
    assert "Max-Age=2" in marker and "Path=/chat;" in marker and "session" not in marker
    client.cookies.set("vibelution_lifecycle_operation", "restart", path="/")
    assert "set-cookie" not in client.head("/", headers=headers).headers
    client.cookies.clear()
    from types import SimpleNamespace

    monkeypatch.setattr("core.web.route_bootstrap.time", SimpleNamespace(monotonic=lambda: float("inf")))
    assert "set-cookie" not in client.head("/", headers=headers).headers


@pytest.mark.parametrize("source", ["", "release-after"])
def test_legacy_probe_leaves_normal_start_and_same_build_alone(tmp_path, monkeypatch, source):
    monkeypatch.setenv("VIBELUTION_RESTART_FROM_RELEASE", source)
    app = FastAPI()
    register_spa_routes(app, web_dist=_seed_dist(tmp_path, "release-after"))
    client = TestClient(app)
    probe = client.head("/", headers={"Referer": "http://testserver/chat", "Sec-Fetch-Site": "same-origin"})
    assert "etag" in probe.headers and "set-cookie" not in probe.headers
