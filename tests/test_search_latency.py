from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import httpx

from tools import research_search_backends, research_search_tools, web_search_tool


def _ok_event(provider: str, count: int) -> dict:
    return {"provider": provider, "status": "ok", "resultCount": count}


def _paper(title: str, url: str, **extra: str) -> dict[str, str]:
    return {
        "title": title,
        "url": url,
        "snippet": "Predictive coding cortical hierarchy evidence.",
        "provider": "test-provider",
        "sourceType": "paper",
        **extra,
    }


def _bing_html(*items: tuple[str, str, str]) -> str:
    blocks = [
        f'<li class="b_algo"><h2><a href="{url}">{title}</a></h2><p>{snippet}</p></li>'
        for title, url, snippet in items
    ]
    return "<html><body><ol>" + "\n".join(blocks) + "</ol></body></html>"


def _provider_threads() -> list[threading.Thread]:
    return [
        thread
        for thread in threading.enumerate()
        if thread.name.startswith("research-provider") and thread.is_alive()
    ]


def _wait_for_provider_threads_to_finish(timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while _provider_threads() and time.monotonic() < deadline:
        time.sleep(0.01)


def test_slow_provider_falls_back_before_deadline() -> None:
    release_slow = threading.Event()
    slow_started = threading.Event()

    def slow_provider():
        slow_started.set()
        release_slow.wait(1.0)
        return (
            [_paper("Slow result", "https://arxiv.org/abs/2401.00001")],
            _ok_event("slow", 1),
        )

    def fast_provider():
        time.sleep(0.005)
        return (
            [_paper("Fast result", "https://arxiv.org/abs/2401.00002")],
            _ok_event("fast", 1),
        )

    try:
        started_at = time.perf_counter()
        payload = research_search_backends.collect_provider_results(
            "predictive coding cortical hierarchy",
            [("slow", slow_provider), ("fast", fast_provider)],
            max_results=1,
            provider_deadline_seconds=0.5,
            hedge_delay_seconds=0.01,
        )
        elapsed = time.perf_counter() - started_at
        assert slow_started.is_set()
    finally:
        release_slow.set()
        _wait_for_provider_threads_to_finish()

    assert elapsed < 0.12
    assert [item["title"] for item in payload["results"]] == ["Fast result"]
    assert payload["providers"][0]["provider"] == "slow"
    assert payload["providers"][0]["status"] == "skipped"
    assert payload["providers"][1]["status"] == "ok"


def test_first_provider_wins_when_it_satisfies_limit() -> None:
    second_called = False

    def first_provider():
        return (
            [_paper("Primary result", "https://arxiv.org/abs/2401.00011")],
            _ok_event("first", 1),
        )

    def second_provider():
        nonlocal second_called
        second_called = True
        return (
            [_paper("Secondary result", "https://arxiv.org/abs/2401.00012")],
            _ok_event("second", 1),
        )

    payload = research_search_backends.collect_provider_results(
        "predictive coding cortical hierarchy",
        [("first", first_provider), ("second", second_provider)],
        max_results=1,
        provider_deadline_seconds=0.2,
        hedge_delay_seconds=0.05,
    )

    assert second_called is False
    assert payload["results"][0]["title"] == "Primary result"
    assert payload["providers"] == [_ok_event("first", 1)]


def test_failed_provider_isolated_and_next_provider_used() -> None:
    def failed_provider():
        raise RuntimeError("upstream exploded")

    def fallback_provider():
        return (
            [_paper("Fallback result", "https://arxiv.org/abs/2401.00003")],
            _ok_event("fallback", 1),
        )

    payload = research_search_backends.collect_provider_results(
        "predictive coding cortical hierarchy",
        [("failed", failed_provider), ("fallback", fallback_provider)],
        max_results=1,
        provider_deadline_seconds=0.3,
        hedge_delay_seconds=0.2,
    )

    assert payload["results"][0]["title"] == "Fallback result"
    assert payload["providers"][0]["status"] == "failed"
    assert "RuntimeError: upstream exploded" in payload["providers"][0]["error"]
    assert payload["providers"][1]["status"] == "ok"


def test_low_quality_provider_wakes_fallback_immediately() -> None:
    def low_quality_provider():
        return (
            [_paper("高考志愿填报 专业目录", "https://arxiv.org/abs/9999.99999")],
            _ok_event("low-quality", 1),
        )

    def fallback_provider():
        return (
            [_paper("Relevant result", "https://arxiv.org/abs/2401.00013")],
            _ok_event("fallback", 1),
        )

    started_at = time.perf_counter()
    payload = research_search_backends.collect_provider_results(
        "predictive coding cortical hierarchy",
        [("low-quality", low_quality_provider), ("fallback", fallback_provider)],
        max_results=1,
        provider_deadline_seconds=0.3,
        hedge_delay_seconds=1.0,
    )
    elapsed = time.perf_counter() - started_at

    assert elapsed < 0.12
    assert payload["results"][0]["title"] == "Relevant result"
    assert payload["rejectedCount"] == 1


def test_low_quality_domain_filter_dedupe_and_source_metadata() -> None:
    first_results = [
        _paper(
            "Predictive coding cortical hierarchy",
            "https://arxiv.org/abs/2401.00001/?utm_source=bing#top",
            provider="public_web_search",
        ),
        _paper("高考志愿填报 专业目录", "https://arxiv.org/abs/9999.99999"),
        _paper("Off-domain repository", "https://github.com/example/repo"),
    ]
    second_results = [
        _paper(
            "Predictive coding cortical hierarchy duplicate",
            "https://www.arxiv.org/abs/2401.00001",
            provider="ddgs",
        ),
        _paper(
            "Predictive coding cortical hierarchy second",
            "https://arxiv.org/abs/2401.00002",
            provider="ddgs",
        ),
    ]

    payload = research_search_backends.collect_provider_results(
        "predictive coding cortical hierarchy",
        [
            ("public_web_search", lambda: (first_results, _ok_event("public_web_search", 3))),
            ("ddgs", lambda: (second_results, _ok_event("ddgs", 2))),
        ],
        max_results=5,
        allowed_domains="arxiv.org",
        provider_deadline_seconds=0.3,
        hedge_delay_seconds=0.01,
    )

    assert [item["url"] for item in payload["results"]] == [
        "https://arxiv.org/abs/2401.00001/?utm_source=bing#top",
        "https://arxiv.org/abs/2401.00002",
    ]
    assert payload["results"][0]["provider"] == "public_web_search"
    assert payload["results"][0]["domain"] == "arxiv.org"
    assert payload["results"][0]["sourceType"] == "paper"
    assert payload["results"][0]["qualityGate"]["accepted"] is True
    assert payload["duplicateCount"] == 1
    assert payload["rejectedCount"] == 2
    reasons = {
        reason
        for item in payload["rejected"]
        for reason in item.get("qualityGate", {}).get("reasons", [])
    }
    assert "low_quality_context_terms" in reasons
    assert "domain_rejected" in reasons


def test_rejected_duplicate_can_be_rescued_by_later_valid_metadata() -> None:
    duplicate_url = "https://arxiv.org/abs/2401.00014"
    payload = research_search_backends.collect_provider_results(
        "predictive coding cortical hierarchy",
        [
            (
                "first",
                lambda: (
                    [_paper("高考志愿填报 专业目录", duplicate_url, provider="first")],
                    _ok_event("first", 1),
                ),
            ),
            (
                "second",
                lambda: (
                    [_paper("Predictive coding cortical hierarchy", duplicate_url, provider="second")],
                    _ok_event("second", 1),
                ),
            ),
        ],
        max_results=1,
        provider_deadline_seconds=0.3,
        hedge_delay_seconds=0.01,
    )

    assert payload["results"][0]["provider"] == "second"
    assert payload["results"][0]["domain"] == "arxiv.org"
    assert payload["duplicateCount"] == 1
    assert payload["rejectedCount"] == 1


def test_all_providers_timeout_stays_bounded() -> None:
    release = threading.Event()

    def blocking_provider():
        release.wait(1.0)
        return [_paper("Late", "https://arxiv.org/abs/2401.00004")], _ok_event("late", 1)

    try:
        started_at = time.perf_counter()
        payload = research_search_backends.collect_provider_results(
            "predictive coding cortical hierarchy",
            [("slow-a", blocking_provider), ("slow-b", blocking_provider)],
            max_results=1,
            provider_deadline_seconds=0.03,
            hedge_delay_seconds=0.0,
        )
        elapsed = time.perf_counter() - started_at
    finally:
        release.set()
        _wait_for_provider_threads_to_finish()

    assert elapsed < 0.12
    assert payload["resultCount"] == 0
    assert [item["status"] for item in payload["providers"]] == ["failed", "failed"]
    assert all("TimeoutError" in item["error"] for item in payload["providers"])


def test_zero_limit_empty_and_non_callable_providers_fail_closed() -> None:
    called = False

    def provider():
        nonlocal called
        called = True
        return [_paper("Result", "https://arxiv.org/abs/2401.00005")], _ok_event("p", 1)

    zero_limit = research_search_backends.collect_provider_results(
        "predictive coding",
        [("p", provider)],
        max_results=0,
    )
    no_providers = research_search_backends.collect_provider_results(
        "predictive coding",
        [("missing", None)],
        max_results=3,
    )

    assert called is False
    assert zero_limit["status"] == "failed"
    assert zero_limit["resultCount"] == 0
    assert no_providers["status"] == "failed"
    assert no_providers["providers"] == []


def test_stalled_calls_use_fixed_provider_thread_pool() -> None:
    _wait_for_provider_threads_to_finish()
    release = threading.Event()
    payloads: list[dict] = []

    def stalled():
        release.wait(1.0)
        return [], _ok_event("stalled", 0)

    try:
        for _ in range(research_search_backends._PROVIDER_MAX_THREADS + 4):
            payloads.append(
                research_search_backends.collect_provider_results(
                    "predictive coding",
                    [("stalled", stalled)],
                    max_results=1,
                    provider_deadline_seconds=0.01,
                )
            )
        active_provider_threads = _provider_threads()
        assert len(active_provider_threads) <= research_search_backends._PROVIDER_MAX_THREADS
        assert any(
            event.get("error") == "provider thread budget exhausted"
            for payload in payloads
            for event in payload["providers"]
        )
    finally:
        release.set()
        _wait_for_provider_threads_to_finish()


def test_general_batch_falls_back_after_slow_providers(monkeypatch) -> None:
    release = threading.Event()
    fallback_calls: list[dict] = []

    monkeypatch.setattr(
        research_search_tools.search_execution,
        "resolve_bound_source_search_context",
        lambda _runtime: None,
    )
    monkeypatch.setattr(research_search_tools, "_BATCH_PROVIDER_DEADLINE_SECONDS", 0.03)
    monkeypatch.setattr(research_search_backends, "_PROVIDER_HEDGE_DELAY_SECONDS", 0.0)

    def slow_provider(*_args, **_kwargs):
        release.wait(1.0)
        return (
            [_paper("Too late", "https://arxiv.org/abs/2401.00006")],
            _ok_event("slow", 1),
        )

    def fake_public_web_search(**kwargs):
        fallback_calls.append(kwargs)
        return "公开搜索页快速回退结果"

    monkeypatch.setattr(research_search_backends, "searxng_search", slow_provider)
    monkeypatch.setattr(research_search_backends, "ddgs_search", slow_provider)
    monkeypatch.setattr(research_search_tools, "public_web_search", fake_public_web_search)

    try:
        started_at = time.perf_counter()
        rendered = research_search_tools.batch_web_search(
            "predictive coding cortical hierarchy",
            max_results_per_query=1,
            allowed_domains="arxiv.org",
            blocked_domains="spam.example",
            max_workers=1,
        )
        elapsed = time.perf_counter() - started_at
    finally:
        release.set()
        _wait_for_provider_threads_to_finish()

    assert elapsed < 0.12
    assert "公开搜索页快速回退结果" in rendered
    assert len(fallback_calls) == 1
    assert fallback_calls[0]["allowed_domains"] == "arxiv.org"
    assert fallback_calls[0]["blocked_domains"] == "spam.example"


def test_general_batch_caps_public_fallback_timeout_per_request(monkeypatch) -> None:
    seen: list[float | None] = []
    real_public_search = research_search_tools.public_web_search

    class FakeClient:
        def __init__(self, *_args, **kwargs):
            seen.append(kwargs.get("timeout"))

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, headers=None):
            return httpx.Response(
                200,
                request=httpx.Request("GET", url),
                text=_bing_html(
                    (
                        "Predictive coding cortical hierarchy",
                        "https://arxiv.org/abs/2401.00009",
                        "Predictive coding cortical hierarchy evidence.",
                    )
                ),
            )

    monkeypatch.setattr(
        research_search_tools.search_execution,
        "resolve_bound_source_search_context",
        lambda _runtime: None,
    )
    monkeypatch.setattr(
        research_search_backends,
        "searxng_search",
        lambda *_args, **_kwargs: ([], {"provider": "searxng", "status": "skipped"}),
    )
    monkeypatch.setattr(
        research_search_backends,
        "ddgs_search",
        lambda *_args, **_kwargs: ([], {"provider": "ddgs", "status": "failed"}),
    )
    monkeypatch.setattr(research_search_tools, "public_web_search", real_public_search)
    monkeypatch.setattr(web_search_tool, "_web_search_policy", lambda: (True, 10, 30.0))
    monkeypatch.setattr(web_search_tool, "_guard_validate_public_http_url", lambda _url: "")
    monkeypatch.setattr(web_search_tool.httpx, "Client", FakeClient)

    rendered = research_search_tools.batch_web_search(
        "predictive coding cortical hierarchy",
        max_results_per_query=1,
        max_workers=1,
    )

    assert seen == [research_search_tools._BATCH_PUBLIC_SEARCH_TIMEOUT_SECONDS]
    assert "Predictive coding cortical hierarchy" in rendered
    assert web_search_tool._PUBLIC_SEARCH_TIMEOUT_OVERRIDE.get() is None

    web_search_tool.public_web_search("predictive coding cortical hierarchy", max_results=1)
    assert seen[-1] == web_search_tool._PUBLIC_SEARCH_TIMEOUT


def test_formal_batch_keeps_structured_receipt_and_skips_public_fallback(monkeypatch) -> None:
    context = {"sessionId": "session-1", "turnId": "turn-1"}
    persisted: list[dict] = []
    monkeypatch.setattr(
        research_search_tools.search_execution,
        "resolve_bound_source_search_context",
        lambda _runtime: context,
    )
    monkeypatch.setattr(
        research_search_tools.agent_directory_service,
        "current_agent_runtime",
        lambda: {},
    )
    monkeypatch.setattr(
        research_search_tools.search_execution,
        "bind_formal_search_query",
        lambda _context, query, **_kwargs: {
            "assignment": {"assignmentId": "assignment-1"},
            "query": {"queryId": "query-1", "query": query, "perspective": "mechanism"},
        },
    )
    monkeypatch.setattr(
        research_search_tools.search_execution,
        "append_bound_tool_search_receipts",
        lambda _context, **kwargs: persisted.append(kwargs) or ["evt-1"],
    )
    monkeypatch.setattr(
        research_search_backends,
        "searxng_search",
        lambda *_args, **_kwargs: ([], {"provider": "searxng", "status": "skipped"}),
    )
    monkeypatch.setattr(
        research_search_backends,
        "ddgs_search",
        lambda *_args, **_kwargs: (
            [_paper("Formal result", "https://arxiv.org/abs/2401.00007", provider="ddgs")],
            _ok_event("ddgs", 1),
        ),
    )
    monkeypatch.setattr(
        research_search_tools,
        "public_web_search",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("formal receipts must not use the general public fallback")
        ),
    )

    rendered = research_search_tools.batch_web_search(
        '["predictive coding cortical hierarchy"]',
        max_results_per_query=1,
        max_workers=1,
    )

    assert "Formal result" in rendered
    assert len(persisted) == 1
    provider_payload = persisted[0]["provider_payload"]
    assert [item["provider"] for item in provider_payload["providers"]] == ["searxng", "ddgs"]
    assert provider_payload["results"][0]["url"] == "https://arxiv.org/abs/2401.00007"
    assert provider_payload["results"][0]["domain"] == "arxiv.org"
    assert persisted[0]["tool_call_id"].startswith("search-call-")


def test_formal_batch_timeout_still_persists_receipt_without_public_fallback(monkeypatch) -> None:
    context = {"sessionId": "session-1", "turnId": "turn-1"}
    persisted: list[dict] = []
    release = threading.Event()

    monkeypatch.setattr(
        research_search_tools.search_execution,
        "resolve_bound_source_search_context",
        lambda _runtime: context,
    )
    monkeypatch.setattr(
        research_search_tools.agent_directory_service,
        "current_agent_runtime",
        lambda: {},
    )
    monkeypatch.setattr(
        research_search_tools.search_execution,
        "bind_formal_search_query",
        lambda _context, query, **_kwargs: {
            "assignment": {"assignmentId": "assignment-1"},
            "query": {"queryId": "query-1", "query": query, "perspective": "mechanism"},
        },
    )
    monkeypatch.setattr(
        research_search_tools.search_execution,
        "append_bound_tool_search_receipts",
        lambda _context, **kwargs: persisted.append(kwargs) or ["evt-1"],
    )
    monkeypatch.setattr(research_search_tools, "_BATCH_PROVIDER_DEADLINE_SECONDS", 0.03)
    monkeypatch.setattr(research_search_backends, "_PROVIDER_HEDGE_DELAY_SECONDS", 0.0)

    def slow_provider(*_args, **_kwargs):
        release.wait(1.0)
        return [], _ok_event("slow", 0)

    monkeypatch.setattr(research_search_backends, "searxng_search", slow_provider)
    monkeypatch.setattr(research_search_backends, "ddgs_search", slow_provider)
    monkeypatch.setattr(
        research_search_tools,
        "public_web_search",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("formal receipts must not use the general public fallback")
        ),
    )

    try:
        started_at = time.perf_counter()
        rendered = research_search_tools.batch_web_search(
            '["predictive coding cortical hierarchy"]',
            max_results_per_query=1,
            max_workers=1,
        )
        elapsed = time.perf_counter() - started_at
    finally:
        release.set()
        _wait_for_provider_threads_to_finish()

    assert elapsed < 0.12
    assert rendered.startswith("[搜索质量不足]")
    assert len(persisted) == 1
    provider_payload = persisted[0]["provider_payload"]
    assert provider_payload["resultCount"] == 0
    assert [item["provider"] for item in provider_payload["providers"]] == ["searxng", "ddgs"]
    assert [item["status"] for item in provider_payload["providers"]] == ["failed", "failed"]
    assert all("TimeoutError" in item["error"] for item in provider_payload["providers"])
    assert persisted[0]["tool_call_id"].startswith("search-call-")


def test_provider_render_reports_duplicate_count_and_domain() -> None:
    rendered = research_search_tools._render_provider_payload(
        "批量公开搜索",
        {
            "query": "predictive coding",
            "results": [
                _paper(
                    "Predictive coding cortical hierarchy",
                    "https://arxiv.org/abs/2401.00015",
                    domain="arxiv.org",
                )
            ],
            "rejectedCount": 2,
            "duplicateCount": 3,
            "providers": [_ok_event("ddgs", 1)],
        },
    )

    assert "rejectedCount=2; duplicateCount=3" in rendered
    assert "domain=arxiv.org" in rendered


def test_public_search_parser_dedupes_canonical_url_variants() -> None:
    document = _bing_html(
        (
            "Agent paper",
            "https://www.arxiv.org:443/abs/2401.00008/?utm_source=bing&b=2&a=1#top",
            "Agent paper snippet.",
        ),
        (
            "Agent paper duplicate",
            "https://arxiv.org/abs/2401.00008?a=1&b=2&gclid=test",
            "Agent paper duplicate snippet.",
        ),
        (
            "Agent paper second",
            "https://arxiv.org/abs/2401.00010",
            "Agent paper second snippet.",
        ),
    )

    results = web_search_tool._parse_public_search_html(document, max_results=5)

    assert [item["name"] for item in results] == ["Agent paper", "Agent paper second"]
    assert results[0]["url"].startswith("https://www.arxiv.org:443/")


def test_searxng_provider_passes_bounded_request_timeout(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_get_json(url, *, params=None, headers=None, timeout=None):
        seen.update({"url": url, "timeout": timeout})
        return {"results": []}

    monkeypatch.setenv("VIBELUTION_SEARXNG_URL", "https://searx.example.org")
    monkeypatch.setattr(research_search_backends, "_http_get_json", fake_get_json)

    results, event = research_search_backends.searxng_search("bounded search", max_results=2)

    assert results == []
    assert event["status"] == "ok"
    assert seen["timeout"] == research_search_backends._PROVIDER_REQUEST_TIMEOUT_SECONDS


def test_ddgs_provider_passes_bounded_timeout_when_supported(monkeypatch) -> None:
    seen: list[object] = []

    class TimeoutDDGS:
        def __init__(self, *, timeout=None):
            seen.append(timeout)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def text(self, query, **kwargs):
            seen.append((query, kwargs))
            return []

    monkeypatch.setitem(sys.modules, "ddgs", SimpleNamespace(DDGS=TimeoutDDGS))

    results, event = research_search_backends.ddgs_search("bounded search", max_results=2)

    assert results == []
    assert event["status"] == "ok"
    assert seen == [
        research_search_backends._PROVIDER_REQUEST_TIMEOUT_SECONDS,
        ("bounded search", {"max_results": 2, "safesearch": "on"}),
    ]


def test_malformed_provider_rows_are_ignored_without_breaking_valid_results() -> None:
    def noisy_provider():
        return (
            [
                None,
                {"title": "", "url": "https://arxiv.org/abs/2401.00016"},
                _paper("Valid result", "https://arxiv.org/abs/2401.00017"),
            ],
            None,
        )

    payload = research_search_backends.collect_provider_results(
        "predictive coding cortical hierarchy",
        [("noisy", noisy_provider)],
        max_results=2,
        provider_deadline_seconds=0.2,
    )

    assert [item["title"] for item in payload["results"]] == ["Valid result"]
    assert payload["rawResultCount"] == 1
    assert payload["providers"][0]["provider"] == "noisy"
    assert payload["providers"][0]["status"] == "unknown"



def test_public_fallback_stops_waiting_even_if_transport_hangs(monkeypatch):
    release = threading.Event()
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(research_search_tools, "_PUBLIC_FALLBACK_SLOTS", slots)
    monkeypatch.setattr(research_search_tools, "_BATCH_PUBLIC_SEARCH_TIMEOUT_SECONDS", 0.04)
    monkeypatch.setattr(research_search_tools, "public_web_search", lambda **_: release.wait(2))
    try:
        assert "总等待超时" in research_search_tools._bounded_public_fallback(query="x")
        assert "繁忙" in research_search_tools._bounded_public_fallback(query="y")
    finally:
        release.set()
    assert slots.acquire(timeout=1)


def test_news_cutoff_does_not_stop_after_full_page_of_future_results(monkeypatch):
    from datetime import date

    monkeypatch.setattr(research_search_tools, "active_cutoff", lambda hint: date(2024, 12, 31))

    def provider(source, published):
        return lambda *args, **kwargs: (
            [_paper("Predictive coding " + source, "https://example.org/" + source, published=published)],
            _ok_event(source, 1),
        )

    monkeypatch.setattr(research_search_backends, "google_news_rss_search", provider("future", "2025-01-02"))
    monkeypatch.setattr(research_search_backends, "searxng_search", provider("history", "2024-12-27"))
    monkeypatch.setattr(research_search_backends, "ddgs_search", provider("undated", ""))
    result = research_search_tools.news_search("Predictive coding", max_results=1)
    assert "https://example.org/history" in result
    assert "https://example.org/future" not in result
    assert "已略过 1 条" in result
