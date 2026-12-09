"""Static frontend response helpers for the Web workbench."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from html import escape
from pathlib import Path

from fastapi.responses import FileResponse, JSONResponse, Response


FRONTEND_BUILD_HINT = (
    "Run `npm install` and `npm run build` in `web/`, or use `bun run bun:build` "
    "for local auxiliary builds after dependencies are ready, then restart the server."
)
INDEX_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}
# Hash-named build output never changes under the same URL, so it can be cached
# for a year. Anything outside ``assets/`` keeps default validators only.
ASSET_CACHE_HEADERS = {
    "Cache-Control": "public, max-age=31536000, immutable",
}
# Identity of the release the served document came from. The page reads it at
# boot and compares it against /api/health's servingRelease, so "the backend
# switched but this tab is older" becomes a reload instead of a restart.
RELEASE_META_NAME = "vibelution-release"
RELEASE_META_PATTERN = re.compile(r"<head(\s[^>]*)?>", re.IGNORECASE)
HTML_OPEN_PATTERN = re.compile(r"<html(\s[^>]*)?>", re.IGNORECASE)
FALLBACK_RELEASE_ID = "fallback"
_RELEASE_NAME_PREFIX = "release-"


def is_immutable_asset_path(full_path: str) -> bool:
    """True when the request targets hash-named build output under ``assets/``."""
    return str(full_path or "").strip().lstrip("/").startswith("assets/")


def _static_file_response(path: Path, full_path: str) -> FileResponse:
    if is_immutable_asset_path(full_path):
        return FileResponse(path, headers=ASSET_CACHE_HEADERS)
    return FileResponse(path)


def looks_like_static_asset_request(full_path: str) -> bool:
    normalized = str(full_path or "").strip().lstrip("/")
    if not normalized:
        return False
    path = Path(normalized)
    return normalized.startswith("assets/") or bool(path.suffix)


def read_dist_build_key(web_dist: Path) -> str:
    """Build key recorded inside the served tree itself, empty when absent."""
    try:
        provenance = json.loads((Path(web_dist) / ".vibelution-build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return ""
    if not isinstance(provenance, dict):
        return ""
    return str(provenance.get("buildKey") or provenance.get("frontendBuildKey") or "").strip()


def resolve_index_release_id(web_dist: Path, serving_frontend: dict | None = None) -> str:
    """Identity of the document this dist serves: release name, buildKey, then fallback.

    A published release keeps its ``release-*`` name (matching health's
    ``servingRelease``). The legacy fallback tree has no release name, so its
    provenance buildKey identifies the actual bytes; with neither, the id
    degrades to ``fallback`` instead of pretending to know.
    """

    frontend = serving_frontend if isinstance(serving_frontend, dict) else {}
    release = str(frontend.get("release") or "").strip()
    if not release:
        name = Path(web_dist).name
        if name.startswith(_RELEASE_NAME_PREFIX):
            release = name
    if release:
        return release
    build_key = str(frontend.get("buildKey") or "").strip() or read_dist_build_key(web_dist)
    return build_key or FALLBACK_RELEASE_ID


def inject_release_meta(html: str, release_id: str) -> str:
    """Place the release identity meta right after ``<head>`` (or the closest open)."""

    meta = f'<meta name="{RELEASE_META_NAME}" content="{escape(str(release_id or ""), quote=True)}">'
    match = RELEASE_META_PATTERN.search(html)
    if match:
        position = match.end()
        return html[:position] + meta + html[position:]
    match = HTML_OPEN_PATTERN.search(html)
    if match:
        position = match.end()
        return html[:position] + f"<head>{meta}</head>" + html[position:]
    return meta + html


def _index_document_response(web_dist: Path, release_id: str = ""):
    index_path = web_dist / "index.html"
    if not release_id.strip():
        release_id = resolve_index_release_id(web_dist)
    try:
        html = index_path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        # An unreadable index must not turn a serving shell into a 500;
        # FileResponse keeps the previous behavior for that edge.
        return FileResponse(index_path, headers=INDEX_CACHE_HEADERS)
    document = inject_release_meta(html, release_id).encode("utf-8")
    return Response(
        document,
        media_type="text/html",
        headers={**INDEX_CACHE_HEADERS, "ETag": f'"{sha256(document).hexdigest()}"'},
    )


def web_index_response(web_dist: Path, release_id: str = ""):
    if web_dist.exists():
        return _index_document_response(web_dist, release_id)
    return _frontend_not_built_response()


def web_spa_fallback_response(full_path: str, web_dist: Path, release_id: str = ""):
    if full_path.startswith("api/"):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    if web_dist.exists():
        candidate = (web_dist / full_path).resolve()
        dist_root = web_dist.resolve()
        try:
            candidate.relative_to(dist_root)
        except ValueError:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if candidate.exists() and candidate.is_file():
            return _static_file_response(candidate, full_path)
        if looks_like_static_asset_request(full_path):
            retained = _retained_release_asset(full_path, web_dist)
            if retained is not None:
                return _static_file_response(retained, full_path)
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return _index_document_response(web_dist, release_id)
    return _frontend_not_built_response()


def _retained_release_asset(full_path: str, web_dist: Path) -> Path | None:
    # Open tabs keep loading hashed chunks from the build they started on. After
    # a restart pins a newer release, those exact files still exist in retained
    # sibling releases; serving them avoids a forced reload that aborts uploads.
    normalized = str(full_path or "").strip().lstrip("/")
    if not normalized.startswith("assets/"):
        return None
    releases_dir = web_dist.parent
    if not releases_dir.is_dir():
        return None
    releases_root = releases_dir.resolve()
    for release in releases_dir.iterdir():
        if not release.is_dir() or not release.name.startswith("release-"):
            continue
        release_root = release.resolve()
        try:
            release_root.relative_to(releases_root)
        except ValueError:
            continue
        candidate = (release_root / normalized).resolve()
        try:
            candidate.relative_to(release_root)
        except ValueError:
            continue
        if candidate.is_file():
            return candidate
    return None


def _frontend_not_built_response() -> JSONResponse:
    return JSONResponse(
        {
            "message": "Web frontend has not been built yet.",
            "next": FRONTEND_BUILD_HINT,
        },
        status_code=503,
    )
