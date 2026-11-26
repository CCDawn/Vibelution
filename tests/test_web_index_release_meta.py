"""Index document carries the release identity meta for the layered freshness UI."""

from fastapi.testclient import TestClient

from core.web.app import create_app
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
