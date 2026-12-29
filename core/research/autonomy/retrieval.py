"""Rank the same hand-written public fixture with each lexical scorer."""

import re
from collections import Counter
from math import log, log1p, sqrt

BASELINE = "raw-tf"
CANDIDATES = ("bm25", "tf-idf", "term-overlap")
SOURCE = "内置公开小样例 · 文档检索 v1"
DIRECTION = "maximize"
METRIC_NAME = "MRR@5"
UNIT = ""

_DOCUMENTS = (
    "The cache dashboard tracks cache hit rate, cache size and cache entries.",
    "Cache eviction uses least recently accessed entries when memory fills.",
    "The backup scheduler records backup jobs, backup sizes and job dates.",
    "To restore a backup, extract the archive and verify the recovered files.",
    "The event catalog lists index fields, index aliases and search index names.",
    "Rebuild the search index after changing the tokenizer or stemming rules.",
    "The field guide lists bee species by wings, color and size.",
    "During pollination, bees carry pollen between flowers as they collect nectar.",
    "A rain gauge records rainfall in millimeters.",
    "Gauge readings are logged hourly during rainfall and checked against the weather station.",
    "The seed catalog stores seed IDs, seed origins and seed arrival dates.",
    "Store seeds in a dry cool place to preserve germination rates.",
)
_QUERIES = (
    ("cache eviction", 1),
    ("backup restore", 3),
    ("search index tokenizer", 5),
    ("bee species wings", 6),
    ("gauge rainfall millimeters", 8),
    ("seed germination", 11),
)
SAMPLE_COUNT = len(_QUERIES)
_TOKEN = r"[a-z0-9]+"
_CUTOFF = 5
_K1 = 1.2
_B = 0.75


def protocol() -> dict:
    return {
        "documents": _DOCUMENTS,
        "queriesAndRelevantDocumentIndices": _QUERIES,
        "tokenization": {"lowercase": True, "pattern": _TOKEN},
        "ranking": "positive score descending, original document order on ties",
        "cutoff": _CUTOFF,
        "scorers": {
            "raw-tf": "sum of term frequencies for distinct query terms",
            "term-overlap": "count of distinct query terms present",
            "tf-idf": "cosine of raw TF times smoothed IDF vectors",
            "bm25": {"k1": _K1, "b": _B},
        },
    }


def measure(method: str) -> tuple[float, tuple[int, ...]]:
    documents = [Counter(re.findall(_TOKEN, text.lower())) for text in _DOCUMENTS]
    lengths = [sum(document.values()) for document in documents]
    average_length = sum(lengths) / len(lengths)
    frequencies = Counter(term for document in documents for term in document)
    idf = {
        term: 1 + log((len(documents) + 1) / (count + 1))
        for term, count in frequencies.items()
    }
    bm25_idf = {
        term: log1p((len(documents) - count + 0.5) / (count + 0.5))
        for term, count in frequencies.items()
    }

    ranks = []
    for query, relevant in _QUERIES:
        term_counts = Counter(re.findall(_TOKEN, query.lower()))

        # The common query-vector norm can be omitted when comparing document scores.
        def score(document_index: int, term_counts=term_counts) -> float:
            document = documents[document_index]
            if method == "raw-tf":
                return sum(document[term] for term in term_counts)
            if method == "term-overlap":
                return sum(term in document for term in term_counts)
            if method == "tf-idf":
                norm = sqrt(
                    sum((count * idf[term]) ** 2 for term, count in document.items())
                )
                return (
                    sum(
                        count * document[term] * idf[term] ** 2
                        for term, count in term_counts.items()
                        if term in document
                    )
                    / norm
                )
            if method == "bm25":
                normalization = _K1 * (
                    1 - _B + _B * lengths[document_index] / average_length
                )
                return sum(
                    bm25_idf[term]
                    * document[term]
                    * (_K1 + 1)
                    / (document[term] + normalization)
                    for term in term_counts
                    if term in document
                )
            raise ValueError("未知检索评分方法")

        scores = [score(index) for index in range(len(documents))]
        ranked = sorted(
            (index for index, value in enumerate(scores) if value > 0),
            key=lambda index: (-scores[index], index),
        )[:_CUTOFF]
        ranks.append(ranked.index(relevant) + 1 if relevant in ranked else 0)

    return sum(1 / rank for rank in ranks if rank) / SAMPLE_COUNT, tuple(ranks)
