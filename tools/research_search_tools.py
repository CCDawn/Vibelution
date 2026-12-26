# -*- coding: utf-8 -*-
"""No-quota web research helpers for source discovery agents."""

from __future__ import annotations

import threading
from concurrent.futures import Future
from contextvars import copy_context

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

from core.web.services import agent_directory_service
from core.web.services.financial_research.as_of import active_cutoff, on_or_before
from core.web.services.team_workflow.source_collection import search_execution
from tools import research_search_backends
from tools.web_search_tool import bounded_public_search_timeout, public_web_search

_MAX_BATCH_QUERIES = 8
_MAX_WORKERS = 4
_MAX_RESULTS_PER_QUERY = 10
_BATCH_PROVIDER_DEADLINE_SECONDS = 3.0
_BATCH_PUBLIC_SEARCH_TIMEOUT_SECONDS = 4.0

_PAPER_DOMAINS = (
    "arxiv.org",
    "openreview.net",
    "aclanthology.org",
    "paperswithcode.com",
    "pubmed.ncbi.nlm.nih.gov",
)
_PROJECT_DOMAINS = (
    "github.com",
    "gitlab.com",
    "pypi.org",
    "npmjs.com",
    "readthedocs.io",
)
_NEWS_DOMAINS = (
    "reuters.com",
    "apnews.com",
    "bbc.com",
    "theverge.com",
    "technologyreview.com",
)
# Public Chinese finance pages for CJK topics. The English list above drops
# A-share hits before the quality gate can keep them.
_CN_NEWS_DOMAINS = (
    "eastmoney.com",
    "finance.sina.com.cn",
    "sina.com.cn",
    "stcn.com",
    "cs.com.cn",
    "cninfo.com.cn",
    "sse.com.cn",
    "szse.cn",
    "10jqka.com.cn",
)
_CJK_TOPIC_RE = re.compile(r"[\u3400-\u9fff]")


def _clamp_int(value: int, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except Exception:
        parsed = default
    return max(minimum, min(parsed, maximum))


def _parse_items(value: str, *, max_items: int = _MAX_BATCH_QUERIES) -> list[str]:
    raw = str(value or "").strip()
    if not raw:
        return []
    parsed: object | None = None
    if raw.startswith(("[", "{")):
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = None
    if isinstance(parsed, dict):
        source = parsed.get("queries") or parsed.get("items") or parsed.get("urls") or []
        values = source if isinstance(source, list) else [source]
    elif isinstance(parsed, list):
        values = parsed
    else:
        delimiter = r"[\n;]+"
        if "\n" not in raw and ";" not in raw and "," in raw:
            delimiter = r"[,]+"
        values = re.split(delimiter, raw)

    items: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = str(item or "").strip()
        if not text:
            continue
        if text in seen:
            continue
        items.append(text)
        seen.add(text)
        if len(items) >= max_items:
            break
    return items


def _domain_query(domains: tuple[str, ...] | list[str]) -> str:
    normalized = [domain.strip().lower() for domain in domains if str(domain or "").strip()]
    if not normalized:
        return ""
    return " (" + " OR ".join(f"site:{domain}" for domain in normalized) + ")"


def _merge_domains(defaults: tuple[str, ...], include_domains: str) -> list[str]:
    result = list(defaults)
    for item in _parse_items(include_domains, max_items=8):
        domain = item.removeprefix("http://").removeprefix("https://").split("/", 1)[0].strip().lower()
        if domain and domain not in result:
            result.append(domain)
    return result


_MAX_BATCH_RENDER_CHARS = 12_000


def _render_batch_result(title: str, rows: list[tuple[str, str]]) -> str:
    if not rows:
        return "[错误] 未提供有效搜索词"
    low_quality_count = sum(1 for _, result in rows if str(result or "").strip().startswith("[搜索质量不足]"))
    error_count = sum(1 for _, result in rows if str(result or "").strip().startswith("[错误]"))
    if low_quality_count == len(rows):
        prefix = f"[搜索质量不足] {title} 全部查询都未返回可采信结果。共执行 {len(rows)} 个查询。"
    elif error_count == len(rows):
        prefix = f"[错误] {title} 的 {len(rows)} 个查询全部失败。"
    elif low_quality_count or error_count:
        prefix = f"[搜索质量不足] {title} 共执行 {len(rows)} 个查询，低质量 {low_quality_count} 个，失败 {error_count} 个。"
    else:
        prefix = f"[{title}] 共执行 {len(rows)} 个查询。"
    parts = [prefix]
    rendered = len(prefix)
    seen_rows: set[tuple[str, str]] = set()
    omitted = 0
    for index, (query, result) in enumerate(rows, 1):
        row_key = (str(query or "").strip(), str(result or "").strip())
        if row_key in seen_rows:
            continue
        seen_rows.add(row_key)
        block = f"\n## {index}. {query}\n{result}"
        if rendered + len(block) > _MAX_BATCH_RENDER_CHARS:
            omitted = len(rows) - index + 1
            break
        parts.append(block)
        rendered += len(block)
    if omitted:
        parts.append(
            f"\n[输出截断] 为控制上下文预算，本批另有 {omitted} 个查询的结果未展示；"
            "结构化搜索小票已持久化绑定，可通过 artifacts read-back 获取完整记录。"
        )
    return "\n".join(parts)


def _render_provider_payload(title: str, payload: dict) -> str:
    query = str(payload.get("query") or "").strip()
    providers = [
        f"{item.get('provider')}:{item.get('status')}({item.get('resultCount', 0)})"
        for item in list(payload.get("providers") or [])
        if isinstance(item, dict)
    ]
    results = [item for item in list(payload.get("results") or []) if isinstance(item, dict)]
    duplicate_count = _clamp_int(
        payload.get("duplicateCount"),
        default=0,
        minimum=0,
        maximum=1_000_000,
    )
    duplicate_note = f"; duplicateCount={duplicate_count}" if duplicate_count else ""
    if not results:
        return (
            f"[搜索质量不足] {title} 未返回可采信结果。"
            f"providerTrace={'; '.join(providers) or 'none'}; "
            f"rawResultCount={payload.get('rawResultCount', 0)}; "
            f"rejectedCount={payload.get('rejectedCount', 0)}{duplicate_note}; "
            f"query={query}"
        )
    parts = [
        f"[{title}] 找到 {len(results)} 条可采信结果。"
        f"providerTrace={'; '.join(providers) or 'none'}; "
        f"rejectedCount={payload.get('rejectedCount', 0)}{duplicate_note}"
    ]
    for index, result in enumerate(results, 1):
        title_text = str(result.get("title") or result.get("url") or "Untitled").strip()
        url = str(result.get("url") or "").strip()
        snippet = str(result.get("snippet") or "").strip()
        provider = str(result.get("provider") or "").strip()
        metadata = []
        for key in ("sourceType", "domain", "published", "doi", "stars", "language", "source"):
            value = str(result.get(key) or "").strip()
            if value:
                metadata.append(f"{key}={value}")
        parts.append(f"\n{index}. [{title_text}]({url})")
        if provider or metadata:
            parts.append(f"   - provider={provider}{'; ' + '; '.join(metadata) if metadata else ''}")
        if snippet:
            parts.append(f"   - {snippet[:500]}")
    return "\n".join(parts)


# HTTP timeouts are per operation. DNS resolution or several redirects can outlast
# the budget. A caller may stop waiting, but the slot is held until the I/O ends.
_PUBLIC_FALLBACK_SLOTS = threading.BoundedSemaphore(_MAX_WORKERS)


def _bounded_public_fallback(**kwargs) -> str:
    if not _PUBLIC_FALLBACK_SLOTS.acquire(blocking=False):
        return "[错误] 公开搜索繁忙，请稍后重试"
    future: Future[str] = Future()
    timeout = _BATCH_PUBLIC_SEARCH_TIMEOUT_SECONDS
    context = copy_context()

    def run():
        try:
            with bounded_public_search_timeout(timeout):
                future.set_result(public_web_search(**kwargs))
        except Exception as exc:
            future.set_exception(exc)
        finally:
            _PUBLIC_FALLBACK_SLOTS.release()

    try:
        threading.Thread(target=context.run, args=(run,), name="public-search-fallback", daemon=True).start()
    except RuntimeError:
        _PUBLIC_FALLBACK_SLOTS.release()
        raise
    try:
        return future.result(timeout=timeout)
    except TimeoutError:
        return f"[错误] 公开搜索页总等待超时 ({timeout:g}s)"


def _provider_or_legacy_web_search(
    query: str,
    *,
    max_results: int,
    allowed_domains: str = "",
    blocked_domains: str = "",
    formal_receipt_required: bool = False,
) -> tuple[str, dict | None]:
    payload = research_search_backends.collect_provider_results(
        query,
        [
            ("searxng", lambda: research_search_backends.searxng_search(query, max_results=max_results)),
            ("ddgs", lambda: research_search_backends.ddgs_search(query, max_results=max_results)),
        ],
        max_results=max_results,
        allowed_domains=allowed_domains,
        blocked_domains=blocked_domains,
        provider_deadline_seconds=_BATCH_PROVIDER_DEADLINE_SECONDS,
    )
    if payload.get("results"):
        return _render_provider_payload("批量公开搜索", payload), payload
    if formal_receipt_required:
        return _render_provider_payload("批量公开搜索", payload), payload
    return _bounded_public_fallback(
        query=query,
        max_results=max_results,
        allowed_domains=allowed_domains,
        blocked_domains=blocked_domains,
    ), None


def _run_searches(
    queries: list[str],
    *,
    max_results_per_query: int,
    allowed_domains: str = "",
    blocked_domains: str = "",
    max_workers: int = _MAX_WORKERS,
    receipt_context: dict | None = None,
    tool_call_id: str = "",
    parent_query_id: str = "",
) -> list[tuple[str, str]]:
    limit = _clamp_int(max_results_per_query, default=5, minimum=1, maximum=_MAX_RESULTS_PER_QUERY)
    workers = _clamp_int(max_workers, default=_MAX_WORKERS, minimum=1, maximum=_MAX_WORKERS)
    if not queries:
        return []
    rows: list[tuple[str, str] | None] = [None] * len(queries)

    def _search_one(query: str) -> str:
        binding = None
        if receipt_context is not None:
            from core.web.services.team_workflow.source_collection.search_execution import (
                bind_formal_search_query,
            )

            binding = bind_formal_search_query(receipt_context, query, **(
                {"parent_query_id": parent_query_id} if parent_query_id else {}
            ))
        rendered, provider_payload = _provider_or_legacy_web_search(
            query=query,
            max_results=limit,
            allowed_domains=allowed_domains,
            blocked_domains=blocked_domains,
            formal_receipt_required=receipt_context is not None,
        )
        if receipt_context is not None:
            if not isinstance(provider_payload, dict) or binding is None:
                raise RuntimeError("formal source search did not return a structured provider payload")
            from core.web.services.team_workflow.source_collection.search_execution import (
                append_bound_tool_search_receipts,
            )

            append_bound_tool_search_receipts(
                receipt_context,
                binding=binding,
                provider_payload=provider_payload,
                tool_call_id=tool_call_id,
            )
        return rendered

    with ThreadPoolExecutor(max_workers=min(workers, len(queries)), thread_name_prefix="research-search") as pool:
        futures = {pool.submit(_search_one, query): index for index, query in enumerate(queries)}
        for future in as_completed(futures):
            index = futures[future]
            query = queries[index]
            try:
                rows[index] = (query, future.result())
            except Exception as exc:
                if receipt_context is not None:
                    for pending in futures:
                        if pending is not future:
                            pending.cancel()
                    raise RuntimeError(
                        f"formal source search receipt failed for query: {query}: {exc}"
                    ) from exc
                rows[index] = (query, f"[错误] 查询失败但批量任务继续: {type(exc).__name__}: {exc}")
    return [row for row in rows if row is not None]


def batch_web_search(
    queries: str,
    max_results_per_query: int = 5,
    allowed_domains: str = "",
    blocked_domains: str = "",
    max_workers: int = _MAX_WORKERS,
    parent_query_id: str = "",
) -> str:
    """Run several public web searches concurrently and keep failures isolated."""
    parsed_queries = _parse_items(queries)
    receipt_context = search_execution.resolve_bound_source_search_context(
        agent_directory_service.current_agent_runtime()
    )
    tool_call_id = ""
    if receipt_context is not None:
        tool_call_id = "search-call-" + hashlib.sha256(
            "|".join(
                [
                    str(receipt_context.get("sessionId") or ""),
                    str(receipt_context.get("turnId") or ""),
                    json.dumps(parsed_queries, ensure_ascii=False, separators=(",", ":")),
                ]
            ).encode("utf-8", errors="replace")
        ).hexdigest()[:24]
    rows = _run_searches(
        parsed_queries,
        max_results_per_query=max_results_per_query,
        allowed_domains=allowed_domains,
        blocked_domains=blocked_domains,
        max_workers=max_workers,
        receipt_context=receipt_context,
        tool_call_id=tool_call_id,
        parent_query_id=parent_query_id,
    )
    return _render_batch_result("批量公开搜索", rows)


def paper_search(topic: str, max_results: int = 8, year_hint: str | int = "", include_domains: str = "", parent_query_id: str = "") -> str:
    """Search public paper pages without paid scholarly APIs."""
    topic_text = str(topic or "").strip()
    if not topic_text:
        return "[错误] 论文搜索主题不能为空"
    # 模型常把 year_hint 传成 int（如 1984）；入口先归一成字符串再做拼接，
    # 避免类型差异让这条免额度的论文检索入口被弃用。
    year_text = str(year_hint or "").strip()
    domains = _merge_domains(_PAPER_DOMAINS, include_domains)
    year = f" {year_text}" if year_text else ""
    provider_query = f"{topic_text}{year}".strip()
    receipt_context = search_execution.resolve_bound_source_search_context(
        agent_directory_service.current_agent_runtime()
    )
    binding = None
    if receipt_context is not None:
        binding = search_execution.bind_formal_search_query(
            receipt_context, provider_query, parent_query_id=parent_query_id,
        )
    provider_payload = research_search_backends.collect_provider_results(
        provider_query,
        [
            ("openalex", lambda: research_search_backends.openalex_paper_search(provider_query, max_results=max_results)),
            ("arxiv", lambda: research_search_backends.arxiv_paper_search(provider_query, max_results=max_results)),
            ("searxng", lambda: research_search_backends.searxng_search(provider_query, max_results=max_results, category="science")),
            ("ddgs", lambda: research_search_backends.ddgs_search(provider_query, max_results=max_results)),
        ],
        max_results=max_results,
    )
    if receipt_context is not None and binding is not None:
        call_id = "paper-call-" + hashlib.sha256(json.dumps([
            receipt_context["sessionId"], receipt_context["turnId"], provider_query,
        ], ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
        search_execution.append_bound_tool_search_receipts(
            receipt_context, binding=binding, provider_payload=provider_payload,
            tool_call_id=call_id, tool_name="paper_search_tool",
        )
        return _render_provider_payload("论文公开搜索", provider_payload)
    if provider_payload.get("results"):
        return _render_provider_payload("论文公开搜索", provider_payload)
    query = f'{topic_text} paper OR preprint OR benchmark OR survey{year}{_domain_query(domains)}'
    return public_web_search(query=query, max_results=max_results, allowed_domains=",".join(domains))


def project_search(topic: str, max_results: int = 8, language: str = "", include_domains: str = "") -> str:
    """Search public project/package/repository pages without GitHub or package registry APIs."""
    topic_text = str(topic or "").strip()
    if not topic_text:
        return "[错误] 项目搜索主题不能为空"
    domains = _merge_domains(_PROJECT_DOMAINS, include_domains)
    language_hint = f" {str(language).strip()}" if str(language or "").strip() else ""
    provider_query = f"{topic_text}{language_hint}".strip()
    provider_payload = research_search_backends.collect_provider_results(
        provider_query,
        [
            ("github_public_rest", lambda: research_search_backends.github_project_search(provider_query, max_results=max_results, language=str(language or "").strip())),
            ("searxng", lambda: research_search_backends.searxng_search(provider_query, max_results=max_results)),
            ("ddgs", lambda: research_search_backends.ddgs_search(provider_query, max_results=max_results)),
        ],
        max_results=max_results,
    )
    if provider_payload.get("results"):
        return _render_provider_payload("项目公开搜索", provider_payload)
    query = f'{topic_text}{language_hint} open source project repository package docs{_domain_query(domains)}'
    return public_web_search(query=query, max_results=max_results, allowed_domains=",".join(domains))


def news_search(topic: str, max_results: int = 8, date_hint: str = "") -> str:
    """Search current public news pages without NewsAPI or quota-backed providers."""
    topic_text = str(topic or "").strip()
    if not topic_text:
        return "[错误] 新闻搜索主题不能为空"
    cutoff = active_cutoff(date_hint)
    hint = str(date_hint or "").strip()
    if cutoff is not None:
        date_part = f" {cutoff.isoformat()}"
    elif hint:
        date_part = f" {hint}"
    else:
        date_part = " 2026"
    provider_query = f"{topic_text}{date_part}".strip()
    chinese = bool(_CJK_TOPIC_RE.search(topic_text))
    locale = "zh-CN" if chinese else "en-US"
    domains = _CN_NEWS_DOMAINS if chinese else _NEWS_DOMAINS

    def eligible_news(fetch):
        # A page of future or undated items must not satisfy the collection
        # limit and prevent the next provider from returning historical news.
        def fetch_filtered():
            rows, event = fetch()
            eligible = [row for row in rows if on_or_before(row.get("published"), cutoff)]
            return eligible, {**event, "cutoffDropped": len(rows) - len(eligible)}

        return fetch_filtered if cutoff is not None else fetch

    providers = [
        ("google_news_rss", lambda: research_search_backends.google_news_rss_search(provider_query, max_results=max_results, locale=locale)),
        ("searxng", lambda: research_search_backends.searxng_search(provider_query, max_results=max_results, category="news")),
        ("ddgs", lambda: research_search_backends.ddgs_search(provider_query, max_results=max_results, kind="news")),
    ]
    provider_payload = research_search_backends.collect_provider_results(
        provider_query,
        [(name, eligible_news(fetch)) for name, fetch in providers],
        max_results=max_results,
    )
    if cutoff is not None:
        results = [
            item
            for item in list(provider_payload.get("results") or [])
            if isinstance(item, dict)
        ]
        kept = []
        dropped = sum(event.get("cutoffDropped", 0) for event in provider_payload.get("providers", []))
        for item in results:
            if on_or_before(item.get("published"), cutoff):
                kept.append(item)
            else:
                dropped += 1
        if not kept:
            return (
                f"[分析日截断] 新闻公开搜索没有不晚于 {cutoff.isoformat()} 的可核验发布日期。"
                f"更晚或缺少发布日期的 {dropped} 条未作为依据。"
            )
        rendered = _render_provider_payload(
            "新闻公开搜索",
            {**provider_payload, "results": kept},
        )
        if dropped:
            rendered += (
                f"\n[分析日截断] 分析日期 {cutoff.isoformat()}；"
                f"已略过 {dropped} 条更晚或缺少发布日期的结果。"
            )
        return rendered
    if provider_payload.get("results"):
        return _render_provider_payload("新闻公开搜索", provider_payload)
    if chinese:
        query = f"{topic_text}{date_part}{_domain_query(domains)}"
    else:
        query = f"{topic_text} news latest analysis{date_part}{_domain_query(domains)}"
    return public_web_search(query=query, max_results=max_results, allowed_domains=",".join(domains))


def search_summarize_sources(search_outputs: str, max_sources: int = 20) -> str:
    """Extract and deduplicate source links from prior search output."""
    limit = _clamp_int(max_sources, default=20, minimum=1, maximum=50)
    text = str(search_outputs or "")
    if not text.strip():
        return "[错误] 搜索结果内容不能为空"

    link_pattern = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)|(?<!\()(?P<bare>https?://[^\s)>\"]+)")
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    for match in link_pattern.finditer(text):
        title = (match.group(1) or "").strip()
        url = (match.group(2) or match.group("bare") or "").strip().rstrip(".,;")
        if not url:
            continue
        parsed = urlparse(url)
        key = f"{parsed.scheme}://{parsed.netloc.lower()}{parsed.path}".rstrip("/")
        if not parsed.netloc or key in seen:
            continue
        sources.append(
            {
                "title": title or parsed.netloc,
                "url": url,
                "domain": parsed.netloc.lower(),
            }
        )
        seen.add(key)
        if len(sources) >= limit:
            break

    if not sources:
        return "[来源整理] 未从输入中识别出 URL。"
    return json.dumps(
        {
            "status": "ok",
            "sourceCount": len(sources),
            "sources": sources,
        },
        ensure_ascii=False,
        indent=2,
    )
