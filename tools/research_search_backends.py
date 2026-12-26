"""No-key search backends for research-oriented agent tools."""

from __future__ import annotations

import os
import queue
import re
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

import httpx

from core.infrastructure.url_guard import validate_public_http_url
from tools.research_search_quality import filter_search_results

_HTTP_TIMEOUT_SECONDS = 10.0
_USER_AGENT = "Vibelution-ResearchSearch/1.0 no-key metadata search"
_OPENALEX_URL = "https://api.openalex.org/works"
_ARXIV_URL = "https://export.arxiv.org/api/query"
_GITHUB_REPOSITORY_SEARCH_URL = "https://api.github.com/search/repositories"
_GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"

# Public search providers must stay inside one small latency budget. Provider
# calls share a fixed concurrency cap so a slow backend cannot create a fresh
# thread per request or block a faster fallback indefinitely.
_PROVIDER_REQUEST_TIMEOUT_SECONDS = 3.0
_PROVIDER_COLLECTION_DEADLINE_SECONDS = 4.5
_PROVIDER_HEDGE_DELAY_SECONDS = 1.0
_PROVIDER_MAX_THREADS = 12
_PROVIDER_THREAD_SEMAPHORE = threading.BoundedSemaphore(_PROVIDER_MAX_THREADS)
_TRACKING_QUERY_KEYS = {
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "msclkid",
    "ref_src",
}

# 固定检索端点的出口常量断言：这些 URL 全部硬编码在模块内，若未来有人把
# 某个端点改成内网/非法目标，import 即失败（fail closed），而不是运行时静默
# 把检索流量打到内网。SearxNG 是环境变量入口，在调用时校验（见 searxng_search）。
for _FIXED_EGRESS_URL in (
    _OPENALEX_URL,
    _ARXIV_URL,
    _GITHUB_REPOSITORY_SEARCH_URL,
    _GOOGLE_NEWS_RSS_URL,
):
    _FIXED_EGRESS_ERROR = validate_public_http_url(_FIXED_EGRESS_URL)
    if _FIXED_EGRESS_ERROR:
        raise RuntimeError(
            f"research_search_backends 固定端点未通过出口校验: {_FIXED_EGRESS_URL}: {_FIXED_EGRESS_ERROR}"
        )
del _FIXED_EGRESS_URL, _FIXED_EGRESS_ERROR


def _provider_event(provider: str, status: str, *, result_count: int = 0, error: str = "") -> dict[str, Any]:
    payload: dict[str, Any] = {
        "provider": provider,
        "status": status,
        "resultCount": int(result_count),
    }
    if error:
        payload["error"] = str(error)[:240]
    return payload


def _guard_initial_url(url: str) -> None:
    """出站前置校验：初始 URL 必须过 url_guard，否则拒绝发请求。

    固定端点已由 import 期常量断言兜底；这里覆盖运行时拼装/环境变量入口
    （SearxNG）以及未来新增的调用点。httpx 默认不跟随重定向；需要跟随的
    固定可信宿主由调用方显式打开。环境变量入口在 searxng_search 层单独拒绝内网目标。
    """
    error = validate_public_http_url(url)
    if error:
        raise ValueError(f"egress guard rejected URL: {error}: {url}")


def _http_get_json(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    _guard_initial_url(url)
    with httpx.Client(timeout=timeout if timeout is not None else _HTTP_TIMEOUT_SECONDS) as client:
        response = client.get(url, params=params or {}, headers=headers or {"User-Agent": _USER_AGENT})
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {}


def _http_get_text(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    follow_redirects: bool = False,
    timeout: float | None = None,
) -> str:
    _guard_initial_url(url)
    # An empty params mapping replaces a query string already present on the URL.
    request: dict[str, Any] = {"headers": headers or {"User-Agent": _USER_AGENT}}
    if params:
        request["params"] = params
    with httpx.Client(
        timeout=timeout if timeout is not None else _HTTP_TIMEOUT_SECONDS,
        follow_redirects=follow_redirects,
    ) as client:
        response = client.get(url, **request)
        response.raise_for_status()
        return response.text


def _result(
    *,
    title: str,
    url: str,
    snippet: str = "",
    provider: str,
    source_type: str,
    **metadata: Any,
) -> dict[str, str]:
    payload: dict[str, str] = {
        "title": str(title or "").strip(),
        "url": str(url or "").strip(),
        "snippet": str(snippet or "").strip(),
        "provider": provider,
        "sourceType": source_type,
    }
    for key, value in metadata.items():
        if value not in (None, ""):
            payload[key] = str(value)
    return payload


def _openalex_abstract(item: dict[str, Any]) -> str:
    inverted = item.get("abstract_inverted_index")
    if not isinstance(inverted, dict):
        return ""
    words: dict[int, str] = {}
    for word, positions in inverted.items():
        for position in positions if isinstance(positions, list) else []:
            try:
                words[int(position)] = str(word)
            except (TypeError, ValueError):
                continue
    return " ".join(words[index] for index in sorted(words))[:700]


def openalex_paper_search(query: str, *, max_results: int) -> tuple[list[dict[str, str]], dict[str, Any]]:
    try:
        payload = _http_get_json(
            _OPENALEX_URL,
            params={
                "search": query,
                "per-page": str(max(1, min(int(max_results), 25))),
                "select": "id,doi,display_name,publication_year,primary_location,abstract_inverted_index",
            },
        )
    except Exception as exc:
        return [], _provider_event("openalex", "failed", error=f"{type(exc).__name__}: {exc}")
    items = payload.get("results") if isinstance(payload, dict) else []
    results: list[dict[str, str]] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        primary = item.get("primary_location") if isinstance(item.get("primary_location"), dict) else {}
        source = primary.get("source") if isinstance(primary.get("source"), dict) else {}
        landing_page_url = str(primary.get("landing_page_url") or item.get("doi") or item.get("id") or "").strip()
        results.append(
            _result(
                title=str(item.get("display_name") or ""),
                url=landing_page_url,
                snippet=_openalex_abstract(item) or str(source.get("display_name") or ""),
                provider="openalex",
                source_type="paper",
                doi=item.get("doi") or "",
                published=item.get("publication_year") or "",
                source=source.get("display_name") or "",
            )
        )
    return results, _provider_event("openalex", "ok", result_count=len(results))


def arxiv_paper_search(query: str, *, max_results: int) -> tuple[list[dict[str, str]], dict[str, Any]]:
    try:
        text = _http_get_text(
            _ARXIV_URL,
            params={
                "search_query": f"all:{query}",
                "start": "0",
                "max_results": str(max(1, min(int(max_results), 25))),
                "sortBy": "relevance",
                "sortOrder": "descending",
            },
        )
    except Exception as exc:
        return [], _provider_event("arxiv", "failed", error=f"{type(exc).__name__}: {exc}")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [], _provider_event("arxiv", "failed", error=f"ParseError: {exc}")
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    results: list[dict[str, str]] = []
    for entry in root.findall("atom:entry", ns):
        title = re.sub(r"\s+", " ", (entry.findtext("atom:title", default="", namespaces=ns) or "")).strip()
        summary = re.sub(r"\s+", " ", (entry.findtext("atom:summary", default="", namespaces=ns) or "")).strip()
        link = entry.findtext("atom:id", default="", namespaces=ns) or ""
        published = entry.findtext("atom:published", default="", namespaces=ns) or ""
        results.append(
            _result(
                title=title,
                url=link,
                snippet=summary[:700],
                provider="arxiv",
                source_type="paper",
                published=published[:10],
            )
        )
    return results, _provider_event("arxiv", "ok", result_count=len(results))


def searxng_search(query: str, *, max_results: int, category: str = "general") -> tuple[list[dict[str, str]], dict[str, Any]]:
    base_url = os.environ.get("VIBELUTION_SEARXNG_URL", "").strip().rstrip("/")
    if not base_url:
        return [], _provider_event("searxng", "skipped", error="VIBELUTION_SEARXNG_URL not configured")
    guard_error = validate_public_http_url(f"{base_url}/search")
    if guard_error:
        # 环境变量指向本机/内网/非法目标：按出口防护拒绝，不发起请求。
        return [], _provider_event(
            "searxng",
            "skipped",
            error=f"SearxNG URL rejected by egress guard: {guard_error}: {base_url}",
        )
    try:
        payload = _http_get_json(
            f"{base_url}/search",
            params={
                "q": query,
                "format": "json",
                "categories": category,
            },
            timeout=_PROVIDER_REQUEST_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        return [], _provider_event("searxng", "failed", error=f"{type(exc).__name__}: {exc}")
    items = payload.get("results") if isinstance(payload, dict) else []
    results = [
        _result(
            title=str(item.get("title") or ""),
            url=str(item.get("url") or ""),
            snippet=str(item.get("content") or ""),
            provider="searxng",
            source_type=category,
        )
        for item in items[:max_results] if isinstance(item, dict)
    ]
    return results, _provider_event("searxng", "ok", result_count=len(results))


def ddgs_search(query: str, *, max_results: int, kind: str = "text") -> tuple[list[dict[str, str]], dict[str, Any]]:
    try:
        try:
            from ddgs import DDGS
        except ImportError:
            from duckduckgo_search import DDGS  # type: ignore
    except Exception as exc:
        return [], _provider_event("ddgs", "skipped", error=f"{type(exc).__name__}: {exc}")
    try:
        try:
            searcher_context = DDGS(timeout=_PROVIDER_REQUEST_TIMEOUT_SECONDS)
        except TypeError:
            # Test doubles and older DDGS builds may not accept timeout=. The
            # collector deadline still bounds the wait on the caller side.
            searcher_context = DDGS()
        with searcher_context as searcher:
            if kind == "news" and hasattr(searcher, "news"):
                raw_items = list(searcher.news(query, max_results=max_results, safesearch="on"))
            else:
                raw_items = list(searcher.text(query, max_results=max_results, safesearch="on"))
    except Exception as exc:
        return [], _provider_event("ddgs", "failed", error=f"{type(exc).__name__}: {exc}")
    results = [
        _result(
            title=str(item.get("title") or item.get("heading") or ""),
            url=str(item.get("href") or item.get("url") or ""),
            snippet=str(item.get("body") or item.get("snippet") or item.get("excerpt") or ""),
            provider="ddgs",
            source_type=kind,
            published=item.get("date") or "",
        )
        for item in raw_items[:max_results] if isinstance(item, dict)
    ]
    return results, _provider_event("ddgs", "ok", result_count=len(results))


def github_project_search(query: str, *, max_results: int, language: str = "") -> tuple[list[dict[str, str]], dict[str, Any]]:
    query_text = query
    if language:
        query_text = f"{query_text} language:{language}"
    try:
        payload = _http_get_json(
            _GITHUB_REPOSITORY_SEARCH_URL,
            params={
                "q": query_text,
                "sort": "stars",
                "order": "desc",
                "per_page": str(max(1, min(int(max_results), 20))),
            },
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": _USER_AGENT,
            },
        )
    except Exception as exc:
        return [], _provider_event("github_public_rest", "failed", error=f"{type(exc).__name__}: {exc}")
    items = payload.get("items") if isinstance(payload, dict) else []
    results = [
        _result(
            title=str(item.get("full_name") or item.get("name") or ""),
            url=str(item.get("html_url") or ""),
            snippet=str(item.get("description") or ""),
            provider="github_public_rest",
            source_type="project",
            stars=item.get("stargazers_count") or "",
            language=item.get("language") or "",
        )
        for item in items[:max_results] if isinstance(item, dict)
    ]
    return results, _provider_event("github_public_rest", "ok", result_count=len(results))


def google_news_rss_search(
    query: str,
    *,
    max_results: int,
    locale: str = "en-US",
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    if str(locale or "").lower().startswith("zh"):
        edition = {"hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans"}
    else:
        edition = {"hl": "en-US", "gl": "US", "ceid": "US:en"}
    try:
        # Google News answers the first request with a 302. Without following
        # it, every news search misses the feed and falls through to the
        # domain-filtered public page.
        text = _http_get_text(
            f"{_GOOGLE_NEWS_RSS_URL}?{urlencode({'q': query, **edition})}",
            follow_redirects=True,
        )
    except Exception as exc:
        return [], _provider_event("google_news_rss", "failed", error=f"{type(exc).__name__}: {exc}")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [], _provider_event("google_news_rss", "failed", error=f"ParseError: {exc}")
    results: list[dict[str, str]] = []
    for item in root.findall("./channel/item")[:max_results]:
        results.append(
            _result(
                title=item.findtext("title", default="") or "",
                url=item.findtext("link", default="") or "",
                snippet=item.findtext("description", default="") or "",
                provider="google_news_rss",
                source_type="news",
                published=item.findtext("pubDate", default="") or "",
            )
        )
    return results, _provider_event("google_news_rss", "ok", result_count=len(results))


class _ProviderTask:
    """One bounded daemon worker; the global semaphore caps live provider threads."""

    def __init__(
        self,
        provider_name: str,
        provider_call: Any,
        completion_queue: queue.Queue["_ProviderTask"],
    ) -> None:
        self.provider_name = provider_name
        self.provider_call = provider_call
        self.completion_queue = completion_queue
        self.done = threading.Event()
        self.results: list[dict[str, Any]] = []
        self.provider_event: dict[str, Any] = _provider_event(provider_name, "unknown")

    def start(self) -> None:
        thread = threading.Thread(
            target=self._run,
            name=f"research-provider-{self.provider_name}"[:60],
            daemon=True,
        )
        thread.start()

    def _run(self) -> None:
        try:
            self.results, self.provider_event = _run_provider_call(
                self.provider_name,
                self.provider_call,
            )
        except BaseException as exc:
            self.results = []
            self.provider_event = _provider_event(
                self.provider_name,
                "failed",
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            self.done.set()
            _PROVIDER_THREAD_SEMAPHORE.release()
            self.completion_queue.put(self)


def collect_provider_results(
    query: str,
    providers: list[tuple[str, Any]],
    *,
    max_results: int,
    allowed_domains: str = "",
    blocked_domains: str = "",
    provider_deadline_seconds: float | None = None,
    hedge_delay_seconds: float | None = None,
) -> dict[str, Any]:
    try:
        limit = int(max_results)
    except (TypeError, ValueError):
        limit = 5
    provider_list = [
        (str(name or f"provider-{index}"), provider_call)
        for index, (name, provider_call) in enumerate(list(providers or []))
        if callable(provider_call)
    ]
    if limit <= 0 or not provider_list:
        return {
            "status": "failed",
            "query": query,
            "results": [],
            "rejected": [],
            "resultCount": 0,
            "rawResultCount": 0,
            "rejectedCount": 0,
            "duplicateCount": 0,
            "providers": [],
        }

    try:
        deadline_seconds = float(
            provider_deadline_seconds
            if provider_deadline_seconds is not None
            else _PROVIDER_COLLECTION_DEADLINE_SECONDS
        )
    except (TypeError, ValueError):
        deadline_seconds = _PROVIDER_COLLECTION_DEADLINE_SECONDS
    deadline_seconds = max(0.01, min(deadline_seconds, 60.0))
    try:
        hedge_seconds = float(
            hedge_delay_seconds
            if hedge_delay_seconds is not None
            else _PROVIDER_HEDGE_DELAY_SECONDS
        )
    except (TypeError, ValueError):
        hedge_seconds = _PROVIDER_HEDGE_DELAY_SECONDS
    hedge_seconds = max(0.0, min(hedge_seconds, deadline_seconds))

    raw_by_index: dict[int, list[dict[str, Any]]] = {}
    events_by_index: dict[int, dict[str, Any]] = {}
    active: dict[_ProviderTask, int] = {}
    completion_queue: queue.Queue[_ProviderTask] = queue.Queue()
    next_index = 0
    deadline = time.monotonic() + deadline_seconds
    next_hedge_at = time.monotonic() + hedge_seconds

    def _start_next() -> None:
        nonlocal next_index, next_hedge_at
        index = next_index
        next_index += 1
        provider_name, provider_call = provider_list[index]
        if not _PROVIDER_THREAD_SEMAPHORE.acquire(blocking=False):
            events_by_index[index] = _provider_event(
                provider_name,
                "skipped",
                error="provider thread budget exhausted",
            )
            return
        task = _ProviderTask(provider_name, provider_call, completion_queue)
        try:
            task.start()
        except Exception as exc:
            _PROVIDER_THREAD_SEMAPHORE.release()
            events_by_index[index] = _provider_event(
                provider_name,
                "failed",
                error=f"{type(exc).__name__}: {exc}",
            )
            return
        active[task] = index
        next_hedge_at = time.monotonic() + hedge_seconds

    timed_out = False
    while True:
        accepted, all_rejected, raw_total, duplicate_count = _aggregate_provider_results(
            query,
            provider_list,
            raw_by_index,
            max_results=limit,
            allowed_domains=allowed_domains,
            blocked_domains=blocked_domains,
        )
        if len(accepted) >= limit:
            break

        now = time.monotonic()
        if now >= deadline:
            timed_out = True
            break
        if next_index < len(provider_list) and (not active or now >= next_hedge_at):
            _start_next()
            continue
        if not active:
            if next_index >= len(provider_list):
                break
            continue

        wait_timeout = deadline - now
        if next_index < len(provider_list):
            wait_timeout = min(wait_timeout, max(0.0, next_hedge_at - now))
        try:
            task = completion_queue.get(timeout=max(0.0, wait_timeout))
        except queue.Empty:
            continue
        index = active.pop(task, None)
        if index is None:
            continue
        raw_by_index[index] = task.results
        events_by_index[index] = task.provider_event
        accepted, _, _, _ = _aggregate_provider_results(
            query,
            provider_list,
            raw_by_index,
            max_results=limit,
            allowed_domains=allowed_domains,
            blocked_domains=blocked_domains,
        )
        if len(accepted) < limit:
            # An empty/failed/low-quality source should immediately wake the
            # next fallback instead of waiting for another hedge interval.
            next_hedge_at = min(next_hedge_at, time.monotonic())

    for task, index in list(active.items()):
        provider_name, _ = provider_list[index]
        if not timed_out and task.done.is_set():
            raw_by_index[index] = task.results
            events_by_index[index] = task.provider_event
            continue
        if timed_out or time.monotonic() >= deadline:
            events_by_index[index] = _provider_event(
                provider_name,
                "failed",
                error=f"TimeoutError: provider collection exceeded {deadline_seconds:g}s deadline",
            )
        else:
            events_by_index[index] = _provider_event(
                provider_name,
                "skipped",
                error="stopped after sufficient accepted results",
            )

    accepted, all_rejected, raw_total, duplicate_count = _aggregate_provider_results(
        query,
        provider_list,
        raw_by_index,
        max_results=limit,
        allowed_domains=allowed_domains,
        blocked_domains=blocked_domains,
    )
    provider_events = [events_by_index[index] for index in sorted(events_by_index)]
    status = "ok" if accepted else ("degraded" if raw_total or provider_events else "failed")
    return {
        "status": status,
        "query": query,
        "results": accepted,
        "rejected": all_rejected[:20],
        "resultCount": len(accepted),
        "rawResultCount": raw_total,
        "rejectedCount": len(all_rejected),
        "duplicateCount": duplicate_count,
        "providers": provider_events,
    }


def _run_provider_call(
    provider_name: str,
    provider_call: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        raw_results, event = provider_call()
    except Exception as exc:
        return [], _provider_event(
            provider_name,
            "failed",
            error=f"{type(exc).__name__}: {exc}",
        )
    results = [item for item in list(raw_results or []) if isinstance(item, dict)]
    if isinstance(event, dict):
        normalized_event = dict(event)
    else:
        normalized_event = _provider_event(provider_name, "unknown")
    normalized_event["provider"] = provider_name
    normalized_event.setdefault("status", "unknown")
    normalized_event.setdefault("resultCount", len(results))
    return results, normalized_event


def _canonical_result_key(url: str) -> str:
    raw = str(url or "").strip()
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower().rstrip(".")
        if host.startswith("www."):
            host = host[4:]
        port = parsed.port
        if port and not ((parsed.scheme == "http" and port == 80) or (parsed.scheme == "https" and port == 443)):
            host = f"{host}:{port}"
        path = parsed.path or "/"
        if path != "/":
            path = path.rstrip("/")
        query_items = [
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_QUERY_KEYS
        ]
        query_items.sort()
        query_suffix = f"?{urlencode(query_items)}" if query_items else ""
        return f"{host}{path}{query_suffix}"
    except Exception:
        return raw.split("#", 1)[0].rstrip("/").lower()


def _normalize_provider_result(item: dict[str, Any], provider_name: str) -> dict[str, Any] | None:
    title = str(item.get("title") or "").strip()
    url = str(item.get("url") or "").strip()
    if not title or not url:
        return None
    normalized = {
        key: value
        for key, value in item.items()
        if key not in {"title", "url", "snippet", "provider", "sourceType", "domain", "qualityGate"}
    }
    normalized.update(
        {
            "title": title,
            "url": url,
            "snippet": str(item.get("snippet") or "").strip(),
            "provider": str(item.get("provider") or provider_name).strip() or provider_name,
            "sourceType": str(item.get("sourceType") or "").strip(),
        }
    )
    try:
        host = (urlparse(url).hostname or "").lower().rstrip(".")
    except Exception:
        host = ""
    if host:
        normalized["domain"] = host
    return normalized


def _aggregate_provider_results(
    query: str,
    provider_list: list[tuple[str, Any]],
    raw_by_index: dict[int, list[dict[str, Any]]],
    *,
    max_results: int,
    allowed_domains: str,
    blocked_domains: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, int]:
    candidates: list[dict[str, Any]] = []
    pre_rejected: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    raw_total = 0
    duplicate_count = 0
    for index, (provider_name, _) in enumerate(provider_list):
        for item in raw_by_index.get(index, []):
            normalized = _normalize_provider_result(item, provider_name)
            if normalized is None:
                continue
            raw_total += 1
            egress_error = validate_public_http_url(str(normalized.get("url") or ""))
            if egress_error:
                pre_rejected.append(
                    {
                        **normalized,
                        "qualityGate": {
                            "accepted": False,
                            "reasons": ["egress_rejected"],
                            "error": egress_error,
                        },
                    }
                )
                continue
            key = _canonical_result_key(str(normalized.get("url") or ""))
            if key in seen_keys:
                duplicate_count += 1
            seen_keys.add(key)
            candidates.append(normalized)
    # Filter every candidate before collapsing accepted duplicates. This lets a
    # later provider's richer title/snippet rescue the same URL if an earlier
    # provider emitted an insufficient snippet, while the first accepted copy
    # still wins when both are valid.
    filtered, rejected = filter_search_results(
        query,
        candidates,
        max_results=max(1, len(candidates)),
        allowed_domains=allowed_domains,
        blocked_domains=blocked_domains,
    )
    accepted: list[dict[str, Any]] = []
    accepted_keys: set[str] = set()
    for item in filtered:
        key = _canonical_result_key(str(item.get("url") or ""))
        if key in accepted_keys:
            continue
        accepted_keys.add(key)
        accepted.append(item)
        if len(accepted) >= max_results:
            break
    return (
        list(accepted),
        [*pre_rejected, *list(rejected)],
        raw_total,
        duplicate_count,
    )
