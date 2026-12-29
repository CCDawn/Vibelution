"""Low-cost compression for the workbench's large, finite JSON catalogs."""

from __future__ import annotations

import re

from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

_CATALOG_PATHS = frozenset({"/api/sessions/bootstrap", "/api/agents", "/api/skills"})
# Starlette checks for the substring "gzip", even in an explicit opt-out.
_GZIP_DISABLED = re.compile(r"(?:^|,)\s*gzip\s*;\s*q\s*=\s*0(?:\.0*)?\s*(?:,|$)", re.I)


class CatalogGZipMiddleware(GZipMiddleware):
    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app, minimum_size=16 * 1024, compresslevel=1)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] == "GET"
            and scope["path"] in _CATALOG_PATHS
            and not _GZIP_DISABLED.search(Headers(scope=scope).get("accept-encoding", ""))
        ):
            await super().__call__(scope, receive, send)
            return
        await self.app(scope, receive, send)
