# -*- coding: utf-8 -*-
"""
网络搜索工具 - 基于 AutoGLM Web Search API

调用 AutoGLM Web Search 接口进行网络搜索，返回格式化的摘要和参考来源。

API 协议（参考 C:\\Users\\17533\\.agents\\skills\\autoglm-websearch\\SKILL.md）：
- Token:  GET http://127.0.0.1:53699/get_token  →  Bearer xxx
- Search: POST https://autoglm-api.zhipuai.cn/agentdr/v1/assistant/skills/web-search
- Headers: X-Auth-Appid=100003, X-Auth-TimeStamp, X-Auth-Sign(MD5)
- Body:    {"queries": [{"query": "<搜索词>"}]}
"""

from __future__ import annotations

import io
import ipaddress
import os
import json
import time
import hashlib
import base64
from contextlib import contextmanager
from contextvars import ContextVar
import html as html_lib
import re
import ssl
import threading
from urllib.parse import parse_qs, parse_qsl, quote_plus, unquote, urlencode, urljoin, urlparse
from typing import List, Dict, Any, Callable

import httpx

from core.infrastructure.url_guard import (
    validate_public_http_url as _guard_validate_public_http_url,
)


# ============================================================================
# API 常量 — 从环境变量读取，避免硬编码凭据
# ============================================================================

_APP_ID = os.environ.get("AUTOGLM_APP_ID", "")
_APP_KEY = os.environ.get("AUTOGLM_APP_KEY", "")
_API_URL = "https://autoglm-api.zhipuai.cn/agentdr/v1/assistant/skills/web-search"
_DEFAULT_TOKEN_URL = "http://127.0.0.1:53699/get_token"
_TOKEN_URL = os.environ.get("AUTOGLM_TOKEN_URL", _DEFAULT_TOKEN_URL).strip() or _DEFAULT_TOKEN_URL
_REQUEST_TIMEOUT = 30.0  # 秒
_TOKEN_TIMEOUT = 10.0  # 秒
_TOKEN_HEALTH_TIMEOUT = 1.0  # 秒；用于工具可见性健康检查，避免每轮 LLM 组装卡住
_TOKEN_HEALTH_CACHE_TTL = 15.0
_PUBLIC_SEARCH_URL = "https://www.bing.com/search"
_PUBLIC_SEARCH_TIMEOUT = 12.0
_PUBLIC_SEARCH_MAX_RESULTS = 20
_PUBLIC_RESULT_TRACKING_QUERY_KEYS = {
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "msclkid",
    "ref_src",
}
_PUBLIC_SEARCH_TIMEOUT_OVERRIDE: ContextVar[float | None] = ContextVar(
    "public_search_timeout_override",
    default=None,
)


@contextmanager
def bounded_public_search_timeout(timeout_seconds: float):
    """Apply a request-local timeout cap without changing direct-call defaults."""
    token = _PUBLIC_SEARCH_TIMEOUT_OVERRIDE.set(max(1.0, float(timeout_seconds)))
    try:
        yield
    finally:
        _PUBLIC_SEARCH_TIMEOUT_OVERRIDE.reset(token)



def _web_search_policy() -> tuple[bool, int, float]:
    """Return (search_enabled, max_results, timeout_seconds) from tools.web.

    Config failures keep search on with the historical defaults: a broken
    config must not silently disable a capability, and must not widen limits.
    """
    try:
        from config import get_config

        web = get_config().tools.web
        return (
            bool(web.search_enabled),
            max(1, int(web.max_search_results)),
            max(1.0, float(web.search_timeout)),
        )
    except Exception:
        return True, 10, 30.0
_WEB_FETCH_TIMEOUT = 30.0
_WEB_FETCH_MAX_BYTES = 2 * 1024 * 1024
# Repository/oa full texts are routinely larger than the HTML safety cap; the
# PDF path parses to bounded plain text (page limit), so it gets its own cap.
_WEB_FETCH_MAX_PDF_BYTES = 20 * 1024 * 1024
_WEB_FETCH_MAX_REDIRECTS = 5
_WEB_FETCH_MAX_PDF_PAGES = 200
# 常见多段公共后缀：同站（注册域）判定时需多保留一段，避免 bbc.co.uk 被压成 co.uk。
_MULTI_PART_PUBLIC_SUFFIXES = (
    "co.uk",
    "org.uk",
    "ac.uk",
    "gov.uk",
    "com.au",
    "net.au",
    "org.au",
    "co.jp",
    "ne.jp",
    "or.jp",
    "com.cn",
    "net.cn",
    "org.cn",
    "edu.cn",
)
# 浏览器式 UA：Wikimedia 等站点按 UA 形状拦截 "compatible; <tool>" 形式的机器人 UA，
# 工具身份不再写入 User-Agent，避免 web_fetch/公开搜索被反爬直接 403。
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
# 浏览器式 Accept/Accept-Language：部分站点（如 AIP/MDPI 之外的静态强校验点）会按
# 缺失或非浏览器形状的 Accept 头直接拒绝；与 UA 一起构成完整的浏览器请求形状。
_FETCH_ACCEPT_HEADER = "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8"
_FETCH_ACCEPT_LANGUAGE_HEADER = "en;q=0.9,zh;q=0.8"
# arXiv 对数据中心出口 IP 抓取 www/arxiv.org 的 /abs/、/pdf/ 页面有严格频控，
# 拦截页只剩导航文本。export.arxiv.org 是 arXiv 官方程序化访问镜像，同路径可用；
# 仅改写 GET 抓取路径，搜索阶段（providers/facade_helpers 的 export API 调用）不受影响。
_ARXIV_MIRROR_HOSTS = ("arxiv.org", "www.arxiv.org")
_ARXIV_EXPORT_HOST = "export.arxiv.org"
# EuropePMC REST 是全文抓取的反爬备援镜像（MDPI/OUP 403、PMC 连接失败、Frontiers
# 超时等形态的兜底原文来源）；两个端点是固定常量，天然公网，不经用户 URL 拼接。
_EUROPEPMC_REST_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
# 备援正文剥完至少要有这个量级才算成功，避免把空壳/错误页当原文回执。
_EUROPEPMC_MIN_TEXT_CHARS = 200
# 备援触发条件：403（出版方反爬）、连接失败、超时——都是「换个镜像可能就通」的形态；
# 404/其余 4xx-5xx 是终态性错误（契约见 _format_http_fetch_error），不备援。
_EUROPEPMC_FALLBACK_ERROR_PREFIXES = (
    "[错误] HTTP 403: ",
    "[错误] 无法连接到服务器: ",
    "[错误] 请求超时 (",
)
# doi.org 短链被跨域重定向安全策略拦停时也值得备援：该形态返回 [网页抓取] 回执，
# 而 doi.org 路径段本身就是可解析的 DOI。
_EUROPEPMC_CROSS_HOST_STOP_PREFIX = "[网页抓取] 目标发生跨主机重定向"
# URL 路径内的裸 DOI（slash 边界避免 v10.1234/ 这类版本子串误配）与 PMC ID 段。
_DOI_IN_PATH = re.compile(r"(?i)(?<=/)10\.\d{4,9}/[^\s\"'<>]+")
_PMC_ID_IN_PATH = re.compile(r"(?i)(?<=/)PMC\d+(?=/|$)")
# PMCID 只从这两个官方镜像域名提取，其他站点的 PMC 字样不当作标识符。
_PMC_ARTICLE_HOSTS = ("pmc.ncbi.nlm.nih.gov", "ebi.ac.uk")
_TOKEN_HEALTH_CACHE: dict[str, Any] = {"checkedAt": 0.0, "status": None, "refreshing": False}
_TOKEN_HEALTH_CACHE_LOCK = threading.Lock()
_SITE_QUERY_RE = re.compile(r"(?i)(?:^|[\s(])site:([A-Za-z0-9.-]+)")
_PUBLIC_SEARCH_STOPWORDS = {
    "about",
    "after",
    "analysis",
    "and",
    "before",
    "benchmark",
    "best",
    "code",
    "current",
    "docs",
    "for",
    "from",
    "how",
    "implementation",
    "latest",
    "news",
    "open",
    "or",
    "package",
    "paper",
    "preprint",
    "project",
    "repository",
    "review",
    "search",
    "site",
    "source",
    "study",
    "survey",
    "the",
    "to",
    "with",
}


class AutoGLMTokenServiceError(RuntimeError):
    """Structured failure raised when the local AutoGLM token dependency is unavailable."""

    def __init__(self, status: str, message: str, *, token_url: str = _TOKEN_URL, http_status: int | None = None):
        super().__init__(message)
        self.status = status
        self.token_url = token_url
        self.http_status = http_status

    def to_fields(self) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "dependency": "autoglm_token_service",
            "stage": "token_fetch",
            "status": self.status,
            "tokenUrl": self.token_url,
            "searchApiCalled": False,
        }
        if self.http_status is not None:
            fields["httpStatus"] = self.http_status
        return fields


# ============================================================================
# Token 获取
# ============================================================================

def _record_dependency_event(error: AutoGLMTokenServiceError) -> None:
    """Record token dependency failures without leaking token or full query text."""
    try:
        from core.web.services.runtime_scene_service import record_runtime_scene_event

        record_runtime_scene_event(
            "tool",
            "web_search",
            "tool.web_search.dependency_unavailable",
            message=f"web_search_tool dependency failed: {error.status}",
            level="warning",
            outcome="failed",
            fields=error.to_fields(),
            lifecycle=True,
        )
    except Exception:
        return


def _format_token_service_error(error: AutoGLMTokenServiceError) -> str:
    fields = error.to_fields()
    diagnostic = (
        "\n"
        f"依赖: {fields['dependency']}\n"
        f"阶段: {fields['stage']}\n"
        f"状态: {fields['status']}\n"
        f"tokenUrl: {fields['tokenUrl']}\n"
        f"searchApiCalled: {str(fields['searchApiCalled']).lower()}\n"
        "建议: 请先启动或恢复本地 AutoGLM token 服务；如果端口已变化，设置 AUTOGLM_TOKEN_URL。"
    )
    return f"[错误] {error}{diagnostic}"


def check_autoglm_token_service(*, timeout: float | None = None) -> dict[str, Any]:
    """Probe the configured local AutoGLM token service without returning the token."""
    try:
        token = _get_bearer_token(timeout=timeout)
    except AutoGLMTokenServiceError as error:
        return {
            "available": False,
            **error.to_fields(),
        }
    return {
        "available": True,
        "dependency": "autoglm_token_service",
        "stage": "token_fetch",
        "status": "available",
        "tokenUrl": _TOKEN_URL,
        "tokenPresent": bool(token),
    }


def _autoglm_availability_with_block_reason(status: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(status)
    if not normalized.get("available"):
        normalized["blockReason"] = (
            "AutoGLM token 服务不可用，web_search_tool 已临时禁用。"
            "请启动 http://127.0.0.1:53699/get_token 或设置 AUTOGLM_TOKEN_URL 后刷新。"
        )
    return normalized


def _refresh_autoglm_search_tool_availability() -> dict[str, Any]:
    status = check_autoglm_token_service(timeout=_TOKEN_HEALTH_TIMEOUT)
    status = _autoglm_availability_with_block_reason(status)
    with _TOKEN_HEALTH_CACHE_LOCK:
        _TOKEN_HEALTH_CACHE["checkedAt"] = time.monotonic()
        _TOKEN_HEALTH_CACHE["status"] = dict(status)
        _TOKEN_HEALTH_CACHE["refreshing"] = False
    return dict(status)


def _refresh_autoglm_search_tool_availability_in_background() -> None:
    try:
        _refresh_autoglm_search_tool_availability()
    except Exception:
        with _TOKEN_HEALTH_CACHE_LOCK:
            _TOKEN_HEALTH_CACHE["refreshing"] = False


def autoglm_search_tool_availability(*, force: bool = False) -> dict[str, Any]:
    """Return availability without blocking normal Agent construction on a health probe."""

    if force:
        with _TOKEN_HEALTH_CACHE_LOCK:
            _TOKEN_HEALTH_CACHE["refreshing"] = True
        try:
            return _refresh_autoglm_search_tool_availability()
        except Exception:
            with _TOKEN_HEALTH_CACHE_LOCK:
                _TOKEN_HEALTH_CACHE["refreshing"] = False
            raise

    now = time.monotonic()
    start_refresh = False
    with _TOKEN_HEALTH_CACHE_LOCK:
        cached = _TOKEN_HEALTH_CACHE.get("status")
        cache_age = now - float(_TOKEN_HEALTH_CACHE.get("checkedAt") or 0)
        if isinstance(cached, dict) and cache_age < _TOKEN_HEALTH_CACHE_TTL:
            return dict(cached)
        if not bool(_TOKEN_HEALTH_CACHE.get("refreshing")):
            _TOKEN_HEALTH_CACHE["refreshing"] = True
            start_refresh = True
        if isinstance(cached, dict):
            result = dict(cached)
        else:
            result = {
                "available": True,
                "dependency": "autoglm_token_service",
                "stage": "token_fetch",
                "status": "checking",
                "tokenUrl": _TOKEN_URL,
                "availabilityProvisional": True,
            }
    if start_refresh:
        threading.Thread(
            target=_refresh_autoglm_search_tool_availability_in_background,
            name="autoglm-token-health-refresh",
            daemon=True,
        ).start()
    return result


def is_autoglm_search_tool_available(*, force: bool = False) -> bool:
    return bool(autoglm_search_tool_availability(force=force).get("available"))


def _get_bearer_token(*, timeout: float | None = None) -> str:
    """从本地服务获取 Bearer token"""
    request_timeout = _TOKEN_TIMEOUT if timeout is None else timeout
    try:
        options: dict[str, Any] = {"timeout": request_timeout}
        endpoint = urlparse(_TOKEN_URL)
        host = endpoint.hostname or ""
        loopback = host == "localhost"
        if not loopback:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                pass
        if endpoint.scheme == "http" and loopback:
            # Plain loopback HTTP needs neither proxy discovery nor CA loading.
            # Keep certificate/hostname checks enabled and redirects disabled;
            # configured HTTPS and nonlocal endpoints retain HTTPX defaults.
            options.update(trust_env=False, verify=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
        with httpx.Client(**options) as client:
            response = client.get(_TOKEN_URL)
            response.raise_for_status()
            token = response.text.strip()
    except httpx.ConnectError as e:
        raise AutoGLMTokenServiceError(
            "unavailable",
            "本地 AutoGLM token 服务不可用，无法连接 "
            f"{_TOKEN_URL}。这一步发生在调用外网搜索 API 之前，"
            "因此当前不是外网搜索接口失败；请先启动或恢复本地 token 服务。"
        ) from e
    except httpx.TimeoutException as e:
        raise AutoGLMTokenServiceError(
            "timeout",
            "本地 AutoGLM token 服务响应超时，无法获取 token。"
            f"请检查 {_TOKEN_URL} 是否卡住或负载过高。"
        ) from e
    except httpx.HTTPStatusError as e:
        raise AutoGLMTokenServiceError(
            "http_error",
            "本地 AutoGLM token 服务返回错误状态："
            f"HTTP {e.response.status_code} {e.response.text[:200]}",
            http_status=e.response.status_code,
        ) from e
    except httpx.RequestError as e:
        raise AutoGLMTokenServiceError("request_error", f"本地 AutoGLM token 服务请求失败: {e}") from e
    except Exception as e:
        raise AutoGLMTokenServiceError("unknown_error", f"无法从本地服务获取 token: {type(e).__name__}: {e}") from e

    if not token:
        raise AutoGLMTokenServiceError("empty_token", "获取到的 token 为空")

    if not token.lower().startswith("bearer "):
        token = f"Bearer {token}"
    return token


# ============================================================================
# 签名生成
# ============================================================================

def _build_headers(token: str, query: str) -> Dict[str, str]:
    """构建带签名的请求头"""
    timestamp = str(int(time.time()))
    sign_data = f"{_APP_ID}&{timestamp}&{_APP_KEY}"
    sign = hashlib.md5(sign_data.encode("utf-8")).hexdigest()

    payload = json.dumps({"queries": [{"query": query}]}).encode("utf-8")

    return {
        "Authorization": token,
        "Content-Type": "application/json",
        "X-Auth-Appid": _APP_ID,
        "X-Auth-TimeStamp": timestamp,
        "X-Auth-Sign": sign,
    }, payload


# ============================================================================
# 响应解析
# ============================================================================

def _parse_response(data: Dict[str, Any]) -> List[Dict[str, str]]:
    """
    从 API 响应中提取搜索结果

    响应结构:
    {
      "code": 0,
      "msg": "SUCCESS",
      "data": {
        "results": [
          {
            "webPages": {
              "value": [
                {"name": "...", "url": "...", "snippet": "..."}
              ]
            }
          }
        ]
      }
    }
    """
    results: List[Dict[str, str]] = []

    try:
        results_list = data.get("data", {}).get("results", [])
        for result_item in results_list:
            web_pages = result_item.get("webPages", {})
            values = web_pages.get("value", [])
            for item in values:
                results.append({
                    "name": item.get("name", "无标题"),
                    "url": item.get("url", ""),
                    "snippet": item.get("snippet", ""),
                })
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"搜索响应结构异常：{type(exc).__name__}") from exc

    return results


def _clamp_int(value: int, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except Exception:
        parsed = default
    return max(minimum, min(parsed, maximum))


def _split_domain_list(value: str | None) -> list[str]:
    if not value:
        return []
    domains: list[str] = []
    for item in re.split(r"[\n,;]+", str(value)):
        normalized = item.strip().lower()
        normalized = normalized.removeprefix("http://").removeprefix("https://")
        normalized = normalized.split("/", 1)[0].strip(".")
        if normalized:
            domains.append(normalized)
    return list(dict.fromkeys(domains))


def _host_matches_domain(host: str, domain: str) -> bool:
    normalized_host = host.lower().strip(".")
    normalized_domain = domain.lower().strip(".")
    return normalized_host == normalized_domain or normalized_host.endswith(f".{normalized_domain}")


def _domain_filter_allows(url: str, *, allowed_domains: str = "", blocked_domains: str = "") -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    blocked = _split_domain_list(blocked_domains)
    if any(_host_matches_domain(host, domain) for domain in blocked):
        return False
    allowed = _split_domain_list(allowed_domains)
    return not allowed or any(_host_matches_domain(host, domain) for domain in allowed)


def _extract_site_query_domains(query: str) -> list[str]:
    domains: list[str] = []
    for match in _SITE_QUERY_RE.finditer(str(query or "")):
        domain = str(match.group(1) or "").strip().strip(".").lower()
        if not domain or "." not in domain:
            continue
        domains.append(domain)
    return list(dict.fromkeys(domains))


def _merge_allowed_domains(allowed_domains: str, query: str) -> str:
    domains = [*_split_domain_list(allowed_domains), *_extract_site_query_domains(query)]
    return ",".join(dict.fromkeys(domain for domain in domains if domain))


def _query_relevance_tokens(query: str) -> list[str]:
    text = re.sub(r"(?i)\bsite:[A-Za-z0-9.-]+", " ", str(query or ""))
    text = re.sub(r"https?://\S+", " ", text)
    tokens: list[str] = []
    for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", text.lower()):
        if token in _PUBLIC_SEARCH_STOPWORDS:
            continue
        if "." in token or token.isdigit():
            continue
        tokens.append(token)
    return list(dict.fromkeys(tokens))[:12]


def _quoted_search_phrases(query: str) -> list[str]:
    phrases: list[str] = []
    for phrase in re.findall(r"[\"“”']([^\"“”']{4,80})[\"“”']", str(query or "")):
        normalized = re.sub(r"\s+", " ", phrase).strip().lower()
        if normalized:
            phrases.append(normalized)
    return list(dict.fromkeys(phrases))[:5]


def _search_result_haystack(item: dict[str, str]) -> str:
    parsed = urlparse(item.get("url", ""))
    pieces = [
        item.get("name", ""),
        item.get("snippet", ""),
        parsed.hostname or "",
        parsed.path.replace("-", " ").replace("_", " "),
    ]
    return re.sub(r"\s+", " ", " ".join(pieces)).lower()


def _result_matches_query_relevance(item: dict[str, str], *, query: str) -> bool:
    haystack = _search_result_haystack(item)
    if not haystack:
        return False
    phrases = _quoted_search_phrases(query)
    if any(phrase in haystack for phrase in phrases):
        return True
    tokens = _query_relevance_tokens(query)
    if not tokens:
        return True
    hits = sum(1 for token in tokens if token in haystack)
    required = 1 if len(tokens) <= 2 else 2
    return hits >= required


def _format_public_search_quality_failure(
    query: str,
    *,
    reason: str,
    provider: str,
    parsed_count: int,
    domain_count: int,
    allowed_domains: str = "",
    blocked_domains: str = "",
) -> str:
    lines = [
        f"[搜索质量不足] 公开搜索未返回可采信的「{query}」结果。",
        f"原因: {reason}",
        f"来源: {provider}",
        f"解析结果数: {parsed_count}",
        f"域名过滤后: {domain_count}",
    ]
    if allowed_domains or blocked_domains:
        lines.append(f"域名过滤: allowed={allowed_domains or '*'}, blocked={blocked_domains or '-'}")
    lines.append("处理: 已丢弃低相关或违反域名约束的结果；请改写查询、指定 allowed_domains，或使用更可靠的学术/项目检索入口。")
    return "\n".join(lines)


def _validate_public_http_url(url: str) -> str:
    """出站 URL 字面量校验；策略统一收敛在 core.infrastructure.url_guard。

    保留本函数名作为模块内调用点与旧引用的稳定入口，不再复制判定逻辑。
    """
    return _guard_validate_public_http_url(url)


def _clean_html_fragment(fragment: str) -> str:
    text = re.sub(r"<script[^>]*>.*?</script>", " ", fragment, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _decode_search_result_url(url: str) -> str:
    candidate = html_lib.unescape(str(url or "").strip())
    if not candidate:
        return ""
    parsed = urlparse(candidate)
    if (not parsed.hostname or parsed.hostname.lower().endswith("bing.com")) and parsed.path.startswith("/ck/"):
        encoded = parse_qs(parsed.query).get("u", [""])[0]
        encoded = unquote(encoded)
        if encoded.startswith("a1"):
            encoded = encoded[2:]
        if encoded:
            try:
                padded = encoded + "=" * (-len(encoded) % 4)
                decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")
                if decoded.startswith(("http://", "https://")):
                    return decoded
            except Exception:
                pass
    return candidate


def _canonical_public_result_key(url: str) -> str:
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
        query_items = sorted(
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.lower().startswith("utm_")
            and key.lower() not in _PUBLIC_RESULT_TRACKING_QUERY_KEYS
        )
        query_suffix = f"?{urlencode(query_items)}" if query_items else ""
        return f"{host}{path}{query_suffix}"
    except Exception:
        return raw.split("#", 1)[0].rstrip("/").lower()


def _parse_public_search_html(document: str, *, max_results: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    blocks = re.findall(
        r"<li\b[^>]*class=[\"'][^\"']*\bb_algo\b[^\"']*[\"'][^>]*>(.*?)</li>",
        document,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if not blocks:
        blocks = re.findall(r"<h2\b[^>]*>.*?</h2>.*?(?=<h2\b|$)", document, flags=re.DOTALL | re.IGNORECASE)
    for block in blocks:
        anchor = re.search(r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", block, flags=re.DOTALL | re.IGNORECASE)
        if not anchor:
            continue
        url = _decode_search_result_url(anchor.group(1))
        if _validate_public_http_url(url):
            continue
        normalized_url = _canonical_public_result_key(url)
        if normalized_url in seen_urls:
            continue
        title = _clean_html_fragment(anchor.group(2)) or "无标题"
        snippet_match = re.search(r"<p\b[^>]*>(.*?)</p>", block, flags=re.DOTALL | re.IGNORECASE)
        snippet = _clean_html_fragment(snippet_match.group(1)) if snippet_match else ""
        results.append({"name": title, "url": url, "snippet": snippet})
        seen_urls.add(normalized_url)
        if len(results) >= max_results:
            break
    return results


def _format_search_results(
    query: str,
    results: list[dict[str, str]],
    *,
    provider: str,
    note: str = "",
) -> str:
    if not results:
        return f"[搜索] 未找到与「{query}」相关的结果\n来源: {provider}"

    snippets = [item.get("snippet", "") for item in results if item.get("snippet")]
    summary = f"关于「{query}」，通过 {provider} 搜索到 {len(results)} 条相关结果：\n\n"
    if snippets:
        summary += " | ".join(f"• {snippet[:150]}{'...' if len(snippet) > 150 else ''}" for snippet in snippets[:3])
        if len(snippets) > 3:
            summary += f"\n（另有 {len(snippets) - 3} 条相关结果）"
    else:
        summary += "搜索结果包含标题和链接，但无摘要信息。"
    if note:
        summary += f"\n\n{note}"

    sources = "\n\n**参考来源：**\n"
    for index, item in enumerate(results, 1):
        title = item.get("name") or "无标题"
        url = item.get("url") or ""
        snippet = item.get("snippet") or ""
        if url:
            sources += f"{index}. [{title}]({url})"
        else:
            sources += f"{index}. {title}"
        if snippet:
            sources += f"\n   - {snippet[:220]}{'...' if len(snippet) > 220 else ''}"
        sources += "\n"
    return summary + sources


def public_web_search(
    query: str,
    max_results: int = 10,
    allowed_domains: str = "",
    blocked_domains: str = "",
) -> str:
    """Use a keyless public search result page as a bounded no-quota fallback."""
    if not query or not query.strip():
        return "[错误] 搜索关键词不能为空"
    enabled, max_results_limit, request_timeout = _web_search_policy()
    if not enabled:
        return "[禁用] 网络搜索已在配置中关闭（tools.web.search_enabled=false）。"
    timeout_override = _PUBLIC_SEARCH_TIMEOUT_OVERRIDE.get()
    public_timeout = min(
        timeout_override if timeout_override is not None else _PUBLIC_SEARCH_TIMEOUT,
        request_timeout,
    )
    limit = _clamp_int(
        max_results,
        default=min(10, max_results_limit),
        minimum=1,
        maximum=min(_PUBLIC_SEARCH_MAX_RESULTS, max_results_limit),
    )
    search_url = f"{_PUBLIC_SEARCH_URL}?q={quote_plus(query.strip())}&count={limit}"
    guard_error = _guard_validate_public_http_url(search_url)
    if guard_error:
        # 固定搜索端点被改成内网/非法目标时 fail closed，不发请求。
        return f"[错误] {guard_error}: {search_url}"
    try:
        with httpx.Client(timeout=public_timeout, follow_redirects=True) as client:
            try:
                response = client.get(search_url, headers={"User-Agent": _USER_AGENT})
            except TypeError:
                response = client.get(search_url)
            response.raise_for_status()
            document = response.text
    except httpx.HTTPStatusError as exc:
        return f"[错误] 公开搜索页请求失败: HTTP {exc.response.status_code}"
    except httpx.TimeoutException:
        return f"[错误] 公开搜索页请求超时 ({public_timeout:g}s)"
    except httpx.RequestError as exc:
        return f"[错误] 公开搜索页请求失败: {exc}"
    except Exception as exc:
        return f"[错误] 公开搜索页解析失败: {type(exc).__name__}: {exc}"

    parsed_results = _parse_public_search_html(document, max_results=limit * 3)
    effective_allowed_domains = _merge_allowed_domains(allowed_domains, query)
    domain_filtered = [
        item
        for item in parsed_results
        if _domain_filter_allows(
            item.get("url", ""),
            allowed_domains=effective_allowed_domains,
            blocked_domains=blocked_domains,
        )
    ]
    results = [
        item
        for item in domain_filtered
        if _result_matches_query_relevance(item, query=query)
    ][:limit]
    if parsed_results and not results:
        reason = (
            "搜索结果违反 site/allowed_domains 域名约束"
            if effective_allowed_domains and not domain_filtered
            else "搜索结果标题、摘要和 URL 与查询关键词相关性不足"
        )
        return _format_public_search_quality_failure(
            query.strip(),
            reason=reason,
            provider="public_web_search",
            parsed_count=len(parsed_results),
            domain_count=len(domain_filtered),
            allowed_domains=effective_allowed_domains,
            blocked_domains=blocked_domains,
        )
    domain_note = ""
    if effective_allowed_domains or blocked_domains:
        domain_note = f"域名过滤: allowed={effective_allowed_domains or '*'}, blocked={blocked_domains or '-'}"
    return _format_search_results(query.strip(), results, provider="public_web_search", note=domain_note)


# ============================================================================
# 核心搜索函数
# ============================================================================

def web_search(query: str, max_results: int = 10) -> str:
    """
    执行网络搜索并返回格式化结果

    Args:
        query: 搜索关键词
        max_results: 最大返回结果数（默认 10）

    Returns:
        格式化字符串，包含搜索摘要和参考来源列表
    """
    if not query or not query.strip():
        return "[错误] 搜索关键词不能为空"

    # 0. 配置闸门：tools.web.search_enabled / search_timeout
    enabled, _max_results_limit, request_timeout = _web_search_policy()
    if not enabled:
        return "[禁用] 网络搜索已在配置中关闭（tools.web.search_enabled=false）。"
    # 1. 获取 token
    try:
        token = _get_bearer_token()
    except AutoGLMTokenServiceError as e:
        _record_dependency_event(e)
        return _format_token_service_error(e)

    # 2. 构建请求
    headers, payload = _build_headers(token, query.strip())

    # 3. 发起请求
    try:
        with httpx.Client(timeout=request_timeout) as client:
            response = client.post(_API_URL, headers=headers, content=payload)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as e:
        return f"[错误] HTTP 请求失败: {e.response.status_code} {e.response.text[:200]}"
    except httpx.RequestError as e:
        return f"[错误] 网络请求失败: {e}"
    except json.JSONDecodeError as e:
        return f"[错误] 响应 JSON 解析失败: {e}"

    # 4. 检查 API 返回码
    code = data.get("code", -1)
    if code != 0:
        msg = data.get("msg", "未知错误")
        return f"[错误] API 返回错误: code={code}, msg={msg}"

    # 5. 解析结果
    try:
        results = _parse_response(data)
    except ValueError as exc:
        return f"[错误] 搜索响应解析失败: {exc}"

    if not results:
        return f"[搜索] 未找到与「{query}」相关的结果"

    # 6. 限制结果数量并格式化
    limit = _clamp_int(max_results, default=10, minimum=1, maximum=50)
    return _format_search_results(query.strip(), results[:limit], provider="AutoGLM Web Search")


# ============================================================================
# 网页内容抓取
# ============================================================================

def _registrable_host(hostname: str) -> str:
    """Return the registrable domain (site key) for redirect same-site decisions.

    Covers a small allowlist of multi-part public suffixes; anything else falls
    back to the last two labels. Pure function, no network access.
    """
    host = str(hostname or "").strip().lower().strip(".")
    if not host:
        return ""
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    last_two = ".".join(labels[-2:])
    if last_two in _MULTI_PART_PUBLIC_SUFFIXES:
        return ".".join(labels[-3:])
    return last_two


def _read_response_text(response: httpx.Response) -> str:
    content_type = str(response.headers.get("content-type") or "").lower()
    if "pdf" in content_type:
        return _extract_pdf_text(response)
    if content_type and not any(
        marker in content_type
        for marker in ("text/", "html", "xml", "json", "javascript", "xhtml")
    ):
        return f"[错误] 不支持的内容类型: {content_type[:120]}"
    content = response.content
    if len(content) > _WEB_FETCH_MAX_BYTES:
        return f"[错误] 网页内容超过安全上限 {_WEB_FETCH_MAX_BYTES} bytes，已停止处理。"
    encoding = response.encoding or "utf-8"
    return content.decode(encoding, errors="replace")


def _extract_pdf_text(response: httpx.Response) -> str:
    """Extract plain text from a PDF response; never raises, returns [错误] strings on failure."""
    if len(response.content) > _WEB_FETCH_MAX_PDF_BYTES:
        return f"[错误] PDF 内容超过安全上限 {_WEB_FETCH_MAX_PDF_BYTES} bytes，已停止处理。"
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(response.content))
        total_pages = len(reader.pages)
        page_limit = min(total_pages, _WEB_FETCH_MAX_PDF_PAGES)
        parts: list[str] = []
        for page in reader.pages[:page_limit]:
            parts.append(page.extract_text() or "")
        text = "\n\n".join(parts).strip()
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"[:200]
        return f"[错误] PDF 文本提取失败: {reason}"
    if not text:
        return "[错误] PDF 无可提取文本（可能是扫描件）"
    if total_pages > page_limit:
        text = f"{text}\n\n[PDF 已截断至前 {page_limit} 页，共 {total_pages} 页]"
    return text


def _extract_plain_text(document: str) -> str:
    try:
        import trafilatura

        extracted = trafilatura.extract(
            document,
            include_comments=False,
            include_tables=True,
            favor_precision=True,
        )
        if extracted and extracted.strip():
            return re.sub(r"\n\s*\n\s*", "\n\n", extracted.strip())
    except Exception:
        pass

    text = re.sub(r"<!--.*?-->", " ", document, flags=re.DOTALL)
    text = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<noscript[^>]*>.*?</noscript>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|section|article|li|h[1-6]|tr)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*", "\n\n", text)
    return text.strip()


def _format_http_fetch_error(status_code: int, url: str) -> str:
    """Return the fetch error with a terminal hint that discourages retry spirals."""
    base = f"[错误] HTTP {status_code}: {url}"
    if status_code == 404:
        return f"{base} 目标不存在；重试相同或变体 URL 同样会失败，请改用其他来源或 search。"
    if status_code == 403:
        return f"{base} 该站点拒绝本工具访问（可能是反爬），勿重试同站 URL 变体；若上下文提供该来源的 DOI（doi.org）链接，可改用 DOI 链接抓取（会自动尝试 PMC 镜像备援）；否则请改用搜索摘要或其他域名。"
    return base


def _arxiv_article_https_url(url: str) -> str:
    """Keep the article and edition while upgrading legacy arXiv search URLs."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme == "http"
        and host in (*_ARXIV_MIRROR_HOSTS, _ARXIV_EXPORT_HOST)
        and parsed.port in {None, 80}
        and parsed.username is None
        and parsed.path.startswith(("/abs/", "/pdf/"))
    ):
        return parsed._replace(scheme="https", netloc=host).geturl()
    return url


def _arxiv_export_mirror_url(url: str) -> str:
    """Map arxiv.org /abs/ and /pdf/ GET fetches to the official export mirror.

    Pure function over the request URL: only the host is rewritten when the
    request targets an arXiv abstract/PDF page; every other URL (including
    arxiv.org listing/help paths and non-arXiv hosts) is returned unchanged.
    The search stage never goes through this helper.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if host not in _ARXIV_MIRROR_HOSTS:
        return url
    path = parsed.path or ""
    if not (path.startswith("/abs/") or path.startswith("/pdf/")):
        return url
    # TODO(arxiv): export 镜像在出口 IP 被频控时仍可能返回 429；如需进一步稳态，
    # 可在抓取层加带退避的单次重试，但不得滑向无界重试螺旋（与 _format_http_fetch_error 契约一致）。
    return parsed._replace(netloc=_ARXIV_EXPORT_HOST).geturl()


def _europepmc_fallback_eligible(error: str) -> bool:
    """Only anti-bot (403), connect-failure, timeout and stopped cross-host
    redirect errors are worth one mirror attempt; terminal errors are not."""
    if not error:
        return False
    if error.startswith(_EUROPEPMC_CROSS_HOST_STOP_PREFIX):
        return True
    return any(error.startswith(prefix) for prefix in _EUROPEPMC_FALLBACK_ERROR_PREFIXES)


def _europepmc_identifiers(url: str) -> tuple[str | None, str | None]:
    """Extract ``(doi, pmcid)`` from the request URL by pure regex; no network.

    doi.org / dx.doi.org treat the path segment as the DOI; other hosts only
    match a slash-bounded bare DOI inside the path. PMC IDs are only honored
    on the two official mirror hosts. Neither found → ``(None, None)`` and
    the caller keeps the original error.
    """
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except Exception:
        return None, None
    if host.startswith("www."):
        host = host[len("www."):]
    path = parsed.path or ""
    pmcid: str | None = None
    if host in _PMC_ARTICLE_HOSTS:
        pmcid_match = _PMC_ID_IN_PATH.search(path)
        if pmcid_match:
            pmcid = pmcid_match.group(0).upper()
    doi: str | None = None
    if host in ("doi.org", "dx.doi.org") and len(path) > 1:
        doi = unquote(path[1:]).strip().rstrip("/.,;:")
    else:
        doi_match = _DOI_IN_PATH.search(unquote(path))
        if doi_match:
            doi = doi_match.group(0).rstrip(".,;:")
    if doi and not re.match(r"(?i)^10\.\d{4,9}/", doi):
        doi = None
    return doi, pmcid


def _europepmc_normalize_pmcid(value: Any) -> str | None:
    """Validate a raw pmcid payload into canonical ``PMC<digits>`` form."""
    match = re.search(r"(?i)\bPMC\d+\b", str(value or ""))
    return match.group(0).upper() if match else None


def _europepmc_search_pmcid(doi: str) -> str | None:
    """Resolve a DOI to its PMCID via the EuropePMC search endpoint (one call)."""
    query = quote_plus(f'DOI:"{doi}"')
    search_url = f"{_EUROPEPMC_REST_BASE}/search?query={query}&format=json"
    with _open_web_fetch_client() as client:
        response = client.get(
            search_url,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
        )
        if response.status_code != 200:
            return None
        try:
            payload = response.json()
        except Exception:
            return None
    results = (((payload or {}).get("resultList") or {}).get("result")) or []
    if not isinstance(results, list) or not results:
        return None
    first = results[0] if isinstance(results[0], dict) else {}
    # 只认结果列表第一条且 pmcid 非空，避免低相关命中拿错原文。
    return _europepmc_normalize_pmcid(first.get("pmcid"))


def _europepmc_fetch_fulltext(pmcid: str) -> str | None:
    """Fetch and strip the EuropePMC full-text XML for ``pmcid``; bounded, never raises."""
    fulltext_url = f"{_EUROPEPMC_REST_BASE}/{pmcid}/fullTextXML"
    with _open_web_fetch_client() as client:
        response = client.get(
            fulltext_url,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/xml,text/xml,*/*"},
        )
        if response.status_code != 200:
            return None
        document = _read_response_text(response)
    if not isinstance(document, str) or document.startswith("[错误]"):
        return None
    text = _extract_plain_text(document)
    if len(text.strip()) < _EUROPEPMC_MIN_TEXT_CHARS:
        return None
    return text


def _europepmc_fulltext_mirror_text(url: str, error: str) -> str | None:
    """One bounded EuropePMC mirror attempt for a failed direct fetch.

    Trigger: the error is 403 / connect-failure / timeout / stopped cross-host
    redirect AND the request URL carries a DOI or PMC ID. Chain: PMCID direct
    (or DOI → search → PMCID) → fullTextXML → stripped plain text. Any failure
    returns ``None`` so the caller keeps the original error string verbatim;
    internal exceptions are swallowed so web_fetch never raises new shapes.
    """
    try:
        if not _europepmc_fallback_eligible(error):
            return None
        doi, pmcid = _europepmc_identifiers(url)
        if pmcid is None and doi:
            pmcid = _europepmc_search_pmcid(doi)
        if pmcid is None:
            return None
        return _europepmc_fetch_fulltext(pmcid)
    except Exception:
        return None


def _open_web_fetch_client() -> httpx.Client:
    """web_fetch 抓取用 client：接 operator 的 network.proxy_enabled/proxy_url。

    httpx 默认只读环境变量代理，不吃 config；语义对齐 core/research/providers.py
    的 _build_network_opener（启用且非空才挂代理）。config 导入放函数内延迟加载，
    避免循环依赖；config 不可用时按无代理处理，不阻断抓取。只服务 web_fetch
    抓取链路（含 EuropePMC 备援），搜索 backend 与 Bing 兜底不在范围内。
    """
    kwargs: dict[str, Any] = {"timeout": _WEB_FETCH_TIMEOUT, "follow_redirects": False}
    try:
        from config.settings import get_network_config

        network = get_network_config()
        if bool(getattr(network, "proxy_enabled", False)):
            proxy_url = str(getattr(network, "proxy_url", "") or "").strip()
            if proxy_url:
                kwargs["proxy"] = proxy_url
    except Exception:
        pass
    return httpx.Client(**kwargs)


def _fetch_with_same_site_redirects(
    url: str, *, url_validator: Callable[[str], str] | None = None,
) -> tuple[str, httpx.Response | None]:
    validate_url = url_validator or _validate_public_http_url
    current_url = url
    original_host = (urlparse(url).hostname or "").lower()
    original_site = _registrable_host(original_host)
    # 同一 URL 允许到达 2 次：同站 IdP 预授权链（article → idp/authorize → article）回跳的
    # 常常是原样 URL，中间跳设置的 cookie 会让第二次请求落到 200；第 3 次出现才判真实环路。
    visit_counts: dict[str, int] = {current_url: 1}
    try:
        with _open_web_fetch_client() as client:
            for _ in range(_WEB_FETCH_MAX_REDIRECTS + 1):
                validation_error = validate_url(current_url)
                if validation_error:
                    return f"[错误] {validation_error}: {current_url}", None
                try:
                    response = client.get(
                        current_url,
                        headers={
                            "User-Agent": _USER_AGENT,
                            "Accept": _FETCH_ACCEPT_HEADER,
                            "Accept-Language": _FETCH_ACCEPT_LANGUAGE_HEADER,
                        },
                    )
                except TypeError:
                    response = client.get(current_url)
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location", "")
                    if not location:
                        return f"[错误] 重定向响应缺少 Location: {current_url}", None
                    next_url = urljoin(current_url, location)
                    validation_error = validate_url(next_url)
                    if validation_error:
                        return f"[错误] 重定向目标被拒绝: {validation_error}: {next_url}", None
                    next_host = (urlparse(next_url).hostname or "").lower()
                    same_site = (
                        next_host == original_host
                        or _registrable_host(next_host) == original_site
                    )
                    if not same_site:
                        return (
                            "[网页抓取] 目标发生跨主机重定向，已按安全策略停止自动跟随。\n"
                            f"原 URL: {url}\n"
                            f"重定向目标: {next_url}\n"
                            "如确认该目标可信，请直接用 web_fetch_tool 抓取重定向后的 URL。",
                            None,
                        )
                    next_visits = visit_counts.get(next_url, 0) + 1
                    if next_visits > 2:
                        return f"[错误] 重定向循环: {next_url}", None
                    # 同一 httpx.Client 自带 cookie jar：跨请求携带中间跳（如 IdP authorize）设置的
                    # cookie，同站三跳（article → idp → article）即可落到 200。
                    visit_counts[next_url] = next_visits
                    current_url = next_url
                    continue
                response.raise_for_status()
                return current_url, response
            return f"[错误] 重定向次数超过上限 {_WEB_FETCH_MAX_REDIRECTS}: {url}", None
    except httpx.ConnectError:
        return f"[错误] 无法连接到服务器: {current_url}", None
    except httpx.TimeoutException:
        return f"[错误] 请求超时 ({_WEB_FETCH_TIMEOUT:g}s): {current_url}", None
    except httpx.HTTPStatusError as exc:
        return _format_http_fetch_error(exc.response.status_code, current_url), None
    except Exception as exc:
        return f"[错误] 请求失败: {type(exc).__name__}: {exc}", None


def web_fetch(url: str, max_chars: int = 8000, prompt: str = "", *,
              url_validator: Callable[[str], str] | None = None) -> str:
    """
    获取网页内容并返回纯文本

    Args:
        url: 要抓取的网页 URL
        max_chars: 最大返回字符数，默认 8000
        prompt: 可选聚焦提示词；不调用模型，只用于标注本次抓取关注点

    Returns:
        网页文本内容（已去除 HTML 标签）
    """
    if not url or not url.strip():
        return "[错误] URL 不能为空"

    url = url.strip()
    validation_error = (url_validator or _validate_public_http_url)(url)
    if validation_error:
        return f"[错误] {validation_error}: {url}"

    citation_origin = _arxiv_article_https_url(url)
    fetch_url = _arxiv_export_mirror_url(citation_origin)
    # Internal consumers may narrow outbound reads without changing the public
    # tool's existing URL policy. Validate every hop before any client request.
    final_url_or_error, response = (_fetch_with_same_site_redirects(fetch_url, url_validator=url_validator)
                                    if url_validator else _fetch_with_same_site_redirects(fetch_url))
    mirror_fallback = False
    if response is None:
        if url_validator is not None:
            # Strict API documentation reads do not fan out to scholarly mirrors.
            return final_url_or_error
        # 直接抓取失败且为 403/连接失败/超时/跨域重定向被停、URL 可解析出 DOI/PMCID 时，
        # 走一次 EuropePMC 镜像备援；备援任一步失败都返回 None → 原错误一字不改返回。
        mirrored_text = _europepmc_fulltext_mirror_text(url, final_url_or_error)
        if mirrored_text is None:
            return final_url_or_error
        text = mirrored_text
        mirror_fallback = True
        is_pdf = False
    else:
        is_pdf = "pdf" in str(response.headers.get("content-type") or "").lower()
        document_or_error = _read_response_text(response)
        if document_or_error.startswith("[错误]"):
            return document_or_error

        if is_pdf:
            # PDF 提取结果已是纯文本；trafilatura 对纯文本输入返回 None，跳过以免二次加工失真。
            text = document_or_error
        else:
            text = _extract_plain_text(document_or_error)

    limit = _clamp_int(max_chars, default=8000, minimum=500, maximum=50000)
    if len(text) > limit:
        text = text[:limit] + f"\n\n... [截断，原内容 {len(text)} 字符]"

    if not text:
        return f"[网页抓取] URL 内容为空: {final_url_or_error}"

    focus = f"\n关注点: {prompt.strip()[:240]}" if prompt and prompt.strip() else ""
    # Keep the citation on the original article when an official mirror
    # supplies its text. The Journal separately retains the requested URL.
    receipt_url = citation_origin if (fetch_url != citation_origin or mirror_fallback) else final_url_or_error
    prefix = f"[PDF 文本] {receipt_url}" if is_pdf else f"[网页内容] {receipt_url}"
    return f"{prefix}{focus}\n\n{text}"


# ============================================================================
# LangChain @tool 装饰器接口（供 Key_Tools.py 使用）
# ============================================================================

from langchain_core.tools import tool


@tool
def web_search_tool(query: str, max_results: int = 10) -> str:
    """
    网络搜索工具 - 基于 AutoGLM Web Search API。

    当需要获取实时信息、最新资讯、网络资料时使用此工具。
    支持联网搜索，返回网页摘要和参考来源链接。

    Args:
        query: 搜索关键词（必填），尽量具体以获得更准确的结果
        max_results: 最大返回结果数，默认 10，建议 5-20

    Returns:
        包含搜索摘要和参考来源链接的格式化字符串

    Example:
        web_search_tool(query="Python 异步编程 async await 最佳实践")
    """
    return web_search(query=query, max_results=max_results)
