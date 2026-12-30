import pytest

from core.research.autonomy import scout


def test_due_only_after_two_new_unproductive_rounds():
    zero, gain = {"stepsSaved": 0}, {"stepsSaved": 1}
    assert scout.due([])
    assert not scout.due([zero], 1)
    assert scout.due([zero, zero], 1)
    assert not scout.due([gain, zero], 1)
    assert not scout.due([zero, zero, zero], 3)


def test_evidence_needs_both_types_and_exact_extracts(monkeypatch):
    def read(url, **kwargs):
        if "arxiv.org" in url:
            return '<title>Study</title><meta name="citation_abstract" content="abstract goes here">'
        return "def example():\n    return 5"

    def down(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(scout.providers, "_fetch_text", read)
    monkeypatch.setattr(scout.providers, "_fetch_json", down)
    ev = scout.collect(
        "public",
        reference="2004.03082",
        implementation=("a/b", "sample.py", 1, 2),
        check=lambda: None,
    )
    assert set(ev["unavailable"]) == {"papers", "repositories"}
    proof = {
        "paper": "S1",
        "code": "S2",
        "paperQuote": "abstract goes",
        "codeQuote": "def example",
    }
    cards = ev["sources"]
    assert all("excerpt" not in d for d in scout.cited(proof, cards))
    for wrong in ({"paper": "S2"}, {"codeQuote": "not in source"}, {"paper": "S3"}):
        with pytest.raises(ValueError):
            scout.cited({**proof, **wrong}, cards)
    with pytest.raises(ValueError):
        scout.code("a/b", "../file", 1, 10)
    with pytest.raises(ValueError):
        scout.paper("https://example.invalid")


def test_search_inverts_openalex_abstract(monkeypatch):
    row = {
        "title": "Known work",
        "doi": "https://doi.org/10.1111/example",
        "abstract_inverted_index": {"again": [1], "check": [2, 0]},
    }
    monkeypatch.setattr(
        scout.providers, "_fetch_json", lambda *args, **kwargs: {"results": [row]}
    )
    assert scout.open_papers("graph")[0].snippet == "check again check"


def test_open_query_keeps_arxiv_when_primary_services_throttle(monkeypatch):
    def throttle(*args, **kwargs):
        raise OSError("rate limit")

    def feed(url, **kwargs):
        assert "export.arxiv.org/api/query" in url
        assert "all%3Acompiler+optimization" in url
        return """<feed xmlns="http://www.w3.org/2005/Atom">
        <entry><id>http://arxiv.org/abs/2401.12345</id><title>Study</title>
        <summary>Study on compiler optimization</summary></entry></feed>"""

    monkeypatch.setattr(scout.providers, "_fetch_json", throttle)
    monkeypatch.setattr(scout.providers, "_fetch_text", feed)
    ev = scout.collect("compiler optimization", check=lambda: None)
    assert set(ev["unavailable"]) == {"papers", "repositories", "crossref"}
    (card,) = ev["sources"]
    assert card["kind"] == "paper"
    assert card["url"] == "https://arxiv.org/abs/2401.12345"


def test_crossref_keeps_doi_and_deduplicates_openalex(monkeypatch):
    def service(url, **kwargs):
        if "api.openalex.org" in url:
            return {
                "results": [
                    {
                        "title": "Study",
                        "doi": "https://doi.org/10.1234/ABC",
                        "abstract_inverted_index": {"Published abstract": [0]},
                    }
                ]
            }
        if "api.crossref.org" in url:
            assert "query.bibliographic=compiler+optimization" in url
            return {
                "message": {
                    "items": [
                        {
                            "title": ["Title"],
                            "DOI": doi,
                            "abstract": "<jats:p>Study on register usage</jats:p>",
                        }
                        for doi in ["10.1234/abc", "10.4321/xyz", "https://example.org"]
                    ]
                }
            }
        raise scout.HTTPError(url, 429, "limit", {}, None)

    monkeypatch.setattr(scout.providers, "_fetch_json", service)
    monkeypatch.setattr(scout.providers, "_fetch_text", lambda *a, **kw: "")
    ev = scout.collect("compiler optimization", check=lambda: None)
    assert ev["unavailable"]["repositories"] == "HTTP 429"
    assert [x["url"] for x in ev["sources"]] == [
        "https://doi.org/10.1234/ABC",
        "https://doi.org/10.4321/xyz",
    ]
    assert ev["sources"][1]["excerpt"] == "Study on register usage"


def test_filter_disambiguates_technical_phrases():
    topic = "multi target addition chain optimization"
    assert scout.matches_topic(
        topic, "Efficient addition chains for multiple constants"
    )
    assert not scout.matches_topic(
        topic, "The challenges of multi-target lead optimization"
    )
    assert not scout.matches_topic(
        topic, "Multi target risk measurement and portfolio optimization"
    )
    assert scout.matches_topic(
        "register allocation", "Register-allocation with live ranges"
    )
