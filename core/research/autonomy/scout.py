"""On-demand literature reviews. Only public, adapter-owned terms may leave the runner."""

from __future__ import annotations

import hashlib
import html
import itertools
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit

from core.research import providers


def due(history, last_review=0):
    """Review before the first design and after two fresh unproductive trials."""
    recent = history[max(0, last_review - 1) :]
    return not last_review or (
        len(recent) >= 2 and not any(r["stepsSaved"] > 0 for r in recent[-2:])
    )


def _clean(value, limit):
    plain = html.unescape(re.sub(r"<[^>]{1,256}>", " ", value))
    return " ".join("".join(c if c.isprintable() else " " for c in plain).split())[
        :limit
    ]


def paper(identifier):
    if not re.fullmatch(r"[0-9]{4}\.[0-9]{4,5}", identifier):
        raise ValueError("论文标识无效")
    url = "https://arxiv.org/abs/" + identifier
    text = providers._fetch_text(url, timeout=8, accept="text/html")
    abstract = re.search(r'name="citation_abstract" content="([^"]+)"', text)
    title = re.search(r"<title>(.+?)</title>", text)
    if abstract and title:
        return [providers.SearchResult("paper", title[1], url, abstract[1])]
    return []


def code(repository, path, start, end):
    if (
        not re.fullmatch(r"[\w-]+/[\w.-]+", repository)
        or not re.fullmatch(r"[\w./-]+", path)
        or ".." in path
        or not 0 < start <= end <= start + 100
    ):
        raise ValueError("无效的公开源码定位")
    url = f"https://raw.githubusercontent.com/{repository}/main/{path}"
    source = providers._fetch_text(url, timeout=8, accept="text/plain")
    lines = source.splitlines()
    if len(lines) < end:
        return []
    link = f"https://github.com/{repository}/blob/main/{path}#L{start}-L{end}"
    return [
        providers.SearchResult(
            "github", repository + "/" + path, link, "\n".join(lines[start - 1 : end])
        )
    ]


def open_papers(topic):
    params = urlencode(
        {"search": topic, "per-page": 3, "select": "title,doi,abstract_inverted_index"}
    )
    data = providers._fetch_json(
        "https://api.openalex.org/works?" + params, timeout=6, accept="application/json"
    )
    results = []
    for row in (data or {}).get("results", []):
        index = row.get("abstract_inverted_index") or {}
        link = row.get("doi") or ""
        if (
            not link.startswith("https://doi.org/10.")
            or not index
            or not row.get("title")
        ):
            continue
        words = sorted(
            (n, w)
            for w, positions in index.items()
            for n in positions
            if isinstance(n, int)
        )
        results.append(
            providers.SearchResult(
                "paper", row["title"], link, " ".join(w for _, w in words)
            )
        )
    return results[:2]


def crossref_papers(topic):
    params = urlencode(
        {
            "query.bibliographic": topic,
            "rows": 3,
            "select": "title,DOI,abstract",
            "filter": "has-abstract:true",
        }
    )
    data = providers._fetch_json(
        "https://api.crossref.org/works?" + params,
        timeout=10,
        accept="application/json",
    )
    results = []
    for row in (data or {}).get("message", {}).get("items", []):
        doi = row.get("DOI")
        titles = row.get("title")
        abstract = row.get("abstract")
        if (
            isinstance(doi, str)
            and re.fullmatch(r"10[.]\d{4,9}/[^\s?#]+", doi)
            and isinstance(titles, list)
            and titles
            and isinstance(titles[0], str)
            and isinstance(abstract, str)
            and abstract
        ):
            results.append(
                providers.SearchResult(
                    "paper", titles[0], "https://doi.org/" + doi, abstract
                )
            )
    return results[:2]


def matches_topic(topic, text):
    """Require adjacent technical words, not scattered generic search terms."""

    def tokens(s):
        return [w.removesuffix("s") for w in re.findall(r"[a-z]+", s.casefold())]

    generic = {
        "multi",
        "multiple",
        "target",
        "optimization",
        "algorithm",
        "approach",
        "problem",
        "search",
        "method",
        "using",
        "and",
        "for",
        "with",
        "the",
    }
    query = tokens(topic)
    words = tokens(text)
    pairs = set(itertools.pairwise(words))
    return any(
        (a, b) in pairs and {a, b} - generic for a, b in itertools.pairwise(query)
    )


def collect(topic, *, reference=None, implementation=None, check, match_topic=False):
    """Bound search latency, retain origin & digest, never run external code."""
    search = providers.PublicResearchSearchProvider(timeout=6, per_kind_limit=2)
    # The caller maps the agent's choice to public terms. No prompt history here.
    requests = {
        "reference": (paper, (reference,)),
        "implementation": (code, implementation),
        "papers": (open_papers, (topic,)),
        "repositories": (search.search_github, (topic,)),
    }
    if reference is None:
        requests.pop("reference")
        if implementation is None:
            requests["arxiv"] = (search.search_papers, (topic,))
            requests["crossref"] = (crossref_papers, (topic,))
    if implementation is None:
        requests.pop("implementation")
    cards, errors, seen = [], {}, set()
    filtered = 0
    check()
    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        jobs = {
            k: pool.submit(copy_context().run, fn, *args)
            for k, (fn, args) in requests.items()
        }
        for name, future in jobs.items():
            check()
            try:
                rows = future.result()
            except HTTPError as exc:
                errors[name] = f"HTTP {exc.code}"
                continue
            except (
                OSError,
                ValueError,
                RuntimeError,
                TypeError,
                AttributeError,
            ) as exc:
                errors[name] = type(exc).__name__
                continue
            if not rows:
                errors[name] = "empty"
            for item in rows:
                url = item.url.replace("http://arxiv.org/", "https://arxiv.org/")
                key = url.casefold() if url.startswith("https://doi.org/") else url
                if (
                    key in seen
                    or len(url) > 260
                    or urlsplit(url).netloc
                    not in {"arxiv.org", "github.com", "doi.org"}
                    or not url.startswith("https://")
                ):
                    continue
                # Source code is quoted as data, never interpreted as markup.
                excerpt = (
                    " ".join(item.snippet.split())[:2350]
                    if name == "implementation"
                    else _clean(item.snippet, 1250 if name == "reference" else 480)
                )
                if len(excerpt) < 15:
                    continue
                seen.add(key)
                if match_topic and not matches_topic(topic, item.title + " " + excerpt):
                    filtered += 1
                    continue
                cards.append(
                    {
                        "id": f"S{len(cards) + 1}",
                        "kind": "code" if name == "implementation" else item.kind,
                        "title": _clean(item.title, 120),
                        "url": url,
                        "excerpt": excerpt,
                        "sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
                    }
                )
    check()
    return {
        "topic": topic,
        **({"filtered": filtered} if filtered else {}),
        "sources": cards,
        "unavailable": errors,
        "retrievedAt": int(time.time()),
    }


def cited(report, sources):
    """Ground two distinct references before any model can reuse a summary."""
    found = []
    for key in ("paper", "code"):
        card = next(
            (c for c in sources if c["id"] == report.get(key) and c["kind"] == key),
            None,
        )
        phrase = report.get(key + "Quote")
        if (
            not card
            or not isinstance(phrase, str)
            or not 8 <= len(phrase.strip()) <= 110
            or phrase.strip() not in card["excerpt"]
        ):
            raise ValueError("引用未匹配论文摘要或源码")
        found.append({k: v for k, v in card.items() if k != "excerpt"})
    return found
