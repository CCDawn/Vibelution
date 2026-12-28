import json
import sys
from types import SimpleNamespace

import pytest

from scripts.research_dawn_search import investigate, native_lookup, paper_query


def memory(query):
    return [dict(knowledgeItemId="k1", title="旧对照", content="未触发", revision=2)]


def search(provider, query):
    item = dict(title="Trial", metadata=dict(doi="10.1111/Example"),
                summary="<p>Readout</p>", qualitySignals=dict(hasAbstract=True))
    return {"results": [item, {**item, "metadata": {"doi": "10.1111/no"},
                                "qualitySignals": {"hasAbstract": False}}]}


def look(public="output monitoring"):
    return dict(action="search", internal="输出监控", public=public, gap="何时算完成")


def done(*refs):
    fit = {ref: dict(relation="supports", reason="摘要比较了输出监控条件") for ref in refs if ref.startswith("P")}
    return dict(action="finish", refs=list(refs), finding="复用", risk="小样本",
                test="加入反例", paperFit=fit)


def run(*steps, provider=search, external=True):
    iterator = iter(steps)
    return investigate("pending", memory, lambda prompt: next(iterator),
                       search=provider, external=external)


def test_no_repeat_search_for_sufficient_history():
    assert run(done("K1"), provider=lambda *_: pytest.fail(), external=False)["status"] == "reuse"
    with pytest.raises(ValueError, match="skipped"):
        run(done("K1"))


def test_two_sources_one_abstract():
    result = run(look(), done("K1", "P2"))
    assert list(result["evidence"]) == ["K1", "P2"]
    assert result["evidence"]["P2"]["excerpt"] == "Readout"
    assert result["evidence"]["P2"]["ref"] == "https://doi.org/10.1111/example"
    assert result["evidence"]["P2"]["scope"] == "abstract"
    assert result["history"][1]["found"] == ["P2"]


def test_one_follow_up_and_evidence_gap():
    result = run(look(), look("memory control"), done("K1"), provider=lambda *_: {"error": "offline"})
    assert result["status"] == "gap"
    assert set(result["history"][2]["providers"].values()) == {"failed"}
    with pytest.raises(ValueError, match="duplicate"):
        run(look(), look())
    with pytest.raises(ValueError, match="budget"):
        run(look(), look("memory control"), look("memory update"))
    with pytest.raises(ValueError, match="unknown citation"):
        run(look(), done("K1", "P9"))


@pytest.mark.parametrize("q", ["localhost:421", "http://host", "a\ninternal", "Dawn plans", "user@host", ""])
def test_no_raw_external_inputs(q):
    with pytest.raises(ValueError):
        paper_query(q)


@pytest.mark.parametrize("bad_form", [
    {"public": "https://private.invalid"},
    {"public": None},
    {"public": "one two three four five six seven"},
    {"gap": None},
    {"internal": " "},
    {"internal": ["invalid"]},
])
def test_search_form_correction_precedes_recall_and_provider_calls(bad_form):
    events = []
    initial = {**look(), "internal": "invalid draft phrase", "gap": "invalid draft claim", **bad_form}
    replies = iter([initial, look(), done("P2")])

    def ask(prompt):
        events.append("ask")
        assert "private.invalid" not in prompt and "invalid draft" not in prompt
        return next(replies)

    def recall(query):
        events.append(("recall", query))
        return memory(query)

    def provider(name, query):
        events.append(("provider", query))
        return search(name, query)

    result = investigate("test", recall, ask, search=provider)
    assert result["status"] == "sourced"
    assert events == [
        ("recall", "test"), "ask", "ask", ("recall", look()["internal"]),
        ("provider", "output monitoring"), ("provider", "output monitoring"), "ask",
    ]


@pytest.mark.parametrize(("correction", "error"), [
    (look("https://private.invalid"), "short public academic terms"),
    ({"action": "hold"}, "correction stopped"),
])
def test_invalid_correction_or_hold_never_queries(correction, error):
    with pytest.raises(ValueError, match=error):
        run({"action": "search"}, correction, provider=lambda *_: pytest.fail("unexpected egress"))


def test_form_correction_is_used_once_even_across_queries():
    queries = []

    def provider(_, query):
        queries.append(query)
        return {"results": []}

    with pytest.raises(ValueError, match="missing search purpose"):
        run({"action": "search"}, look(), {**look("memory control"), "gap": None}, provider=provider)
    assert queries == ["output monitoring", "output monitoring"]


def test_operator_hold_can_stop_form_correction():
    def guard():
        raise ValueError("operator hold")

    def ask(prompt):
        assert "重新填写" not in prompt
        return {"action": "search"}

    with pytest.raises(ValueError, match="operator hold"):
        investigate("test", memory, ask, check=guard, search=lambda *_: pytest.fail("unexpected egress"))


@pytest.mark.parametrize("correct_form", [False, True])
def test_single_native_session_feeds_decision_and_replays(monkeypatch, tmp_path, correct_form):
    turns, created = [], []
    replies = iter(([look("https://private.invalid")] if correct_form else []) + [look(), done("K1", "P2")])
    def api(path, body=None, key=None):
        if path == "/api/sessions":
            created.append(key)
            return {"id": "s1"}
        if body:
            turns.extend([{"id": str(len(turns)), "content": body["content"],
                           "metadata": {"clientSubmissionId": body["clientSubmissionId"]}}, {"id": "a"}])
            return {}
        return dict(id="s1", agentId="one", messages=list(turns))

    def check(view, sid, agent, prompt, model):
        assert len(view["messages"]) == 2 and view["messages"][0]["content"] == prompt
        assert (sid, agent, model) == ("s1", "one", "model")
        return dict(turn=str(len(turns)), usage={"totalTokens": 1},
                    answer=json.dumps(next(replies)))

    monkeypatch.setitem(sys.modules, "delivery", SimpleNamespace(accept_detail=check))
    monkeypatch.setitem(sys.modules, "semantic_review", SimpleNamespace(parsed=lambda r: json.loads(r["answer"])))
    from core.web.services.team_workflow.source_collection import search_execution

    monkeypatch.setattr(search_execution, "_execute_source_collection_query",
                        lambda data, **kw: search(kw["provider"], data["query"]))
    def recall(**kw):
        assert kw["team_id"] == "dawn" and not kw["private_memory_enabled"]
        return {"results": memory(kw["query"])}
    v = SimpleNamespace(s=SimpleNamespace(search_knowledge_items=recall), api=api,
                        verify_role=lambda _: None, reader="one", ds="model")
    from scripts import research_dawn_astra as astra

    calls = []
    def advice(role, subject, packet, choices, *_):
        source = packet["facts"]["researchSearch"]["sources"]
        assert source["K1"]["revision"] == 2 and source["P2"]["excerpt"] == "Readout"
        calls.append(role)
        return dict(role=role, model=astra.MODEL, session=role, subject=subject, decision="run",
                    choice="diagnose", revision=packet["revision"], review={k: "test" for k in astra._REVIEW})

    monkeypatch.setattr(astra, "_advice", advice)
    state = dict(mode="auto", active=None, revision=3, guidance="goal")
    facts = {"result": "seal"}
    kwargs = dict(receipt_dir=tmp_path / "receipts", check=lambda: None, external=not correct_form)
    result = astra.counsel_with_search(v, state, facts, "test", "proof", **kwargs)
    assert result["research"]["status"] == "sourced"
    assert len(result["research"]["turns"]) == 2 + correct_form
    assert astra.direction(state, result["facts"], result["votes"]) == "diagnose"
    assert astra.direction(state, facts, result["votes"]) == "hold"

    assert astra.counsel_with_search(v, state, facts, "test", "proof", **kwargs) == result
    assert sorted(calls) == ["launcher", "manager"] and created == ["proof"]
    assert [turn["metadata"]["clientSubmissionId"] for turn in turns[::2]] == [
        f"proof-{i}" for i in range(2 + correct_form)
    ]

    with pytest.raises(ValueError, match="binding changed"):
        astra.counsel_with_search(v, dict(state, revision=4), facts, "test", "proof", **kwargs)
    receipt = kwargs["receipt_dir"] / "proof.json"
    receipt.write_text(receipt.read_text().replace("Readout", "Changed"))
    with pytest.raises(ValueError, match="receipt changed"):
        astra.counsel_with_search(v, state, facts, "test", "proof", **kwargs)


def test_valid_multi_concept_query_and_citations_in_body():
    query = "prospective memory delayed intention spontaneous retrieval monitoring completed intention inhibition interruption"
    assert paper_query(query) == query
    with pytest.raises(ValueError, match="six public"):
        run(look(query), look(query), provider=lambda *_: pytest.fail("unexpected egress"))
    reply = done("K1", "K1")
    reply["test"] = "中断实验参考P2，待验证"
    with pytest.raises(ValueError, match="unassessed paper"):
        run(look("prospective memory"), reply)
    reply["paperFit"] = done("P2")["paperFit"]
    assert run(look("prospective memory"), reply)["answer"]["refs"] == ["K1", "P2"]
    reply["risk"] = "未找到K99"
    with pytest.raises(ValueError, match="unknown inline"):
        run(look("prospective memory"), reply)


def test_resume_one_planning_reply_without_resubmission(monkeypatch):
    messages = [{"id": "u", "metadata": {"clientSubmissionId": "req-0"}}, {"id": "a"}]
    def api(path, *args):
        assert path == "/api/sessions/resume" and not args
        return dict(id="resume", agentId="one", messages=messages)

    prompt = []
    def accept(view, sid, agent, content, model):
        prompt[:] = [content] if not prompt else prompt
        messages[0]["content"] = prompt[0]
        return dict(turn="t1", usage={"totalTokens": 1}, answer=json.dumps(done("K1")))

    monkeypatch.setitem(sys.modules, "delivery", SimpleNamespace(accept_detail=accept))
    monkeypatch.setitem(sys.modules, "semantic_review", SimpleNamespace(parsed=lambda r: json.loads(r["answer"])))
    v = SimpleNamespace(s=SimpleNamespace(search_knowledge_items=lambda **kw: {"results": memory("")}),
                        api=api, verify_role=lambda _: None, reader="one", ds="model")
    assert native_lookup(v, "test", "req", resume_session="resume")["status"] == "reuse"
    with pytest.raises(ValueError, match="unbound reader submission"):
        native_lookup(v, "different question", "req", resume_session="resume")
    with pytest.raises(ValueError, match="unrelated submission"):
        native_lookup(v, "test", "other", resume_session="resume")
    messages[1]["turnItems"] = [{"type": "tool_call"}]
    with pytest.raises(ValueError, match="unexpected tool"):
        native_lookup(v, "test", "req", resume_session="resume")
    messages.clear()
    with pytest.raises(ValueError, match="completed submission"):
        native_lookup(v, "test", "req", resume_session="resume")


def test_unrelated_review_citation_requires_a_second_search():
    unrelated = done("K1", "P2")
    unrelated["paperFit"]["P2"] = dict(relation="insufficient", reason="综述没有对照或相关现象")
    result = run(look(), unrelated, look("prospective memory"), unrelated)
    assert result["status"] == "gap"
    assert [step["public"] for step in result["history"][1:]] == [
        "output monitoring", "prospective memory",
    ]


def test_follow_up_can_recover_when_only_new_paper_applies():
    unrelated = done("P2")
    unrelated["paperFit"]["P2"] = dict(relation="insufficient", reason="综述没有对照")

    def papers(provider, query):
        result = search(provider, query)
        if query == "prospective memory":
            result["results"][0]["metadata"]["doi"] = "10.1111/second"
        return result

    relevant = done("P3")
    relevant["paperFit"]["P3"] = dict(relation="contradicts", reason="中断后未观察到监控效应")
    result = run(look(), unrelated, look("prospective memory"), relevant, provider=papers)
    assert result["status"] == "sourced"
    assert result["answer"]["refs"] == ["P3"]
    assert result["evidence"]["P3"]["ref"] == "https://doi.org/10.1111/second"



def test_recent_paper_filters_use_existing_transports(monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from core.web.services.team_workflow.source_collection import search_execution
    from scripts.research_dawn_search import public_search

    filters = []
    def fetch(url, *, headers, provider):
        query = parse_qs(urlsplit(url).query)
        filters.append(query["filter"][0])
        assert "output monitoring" in (query.get("search") or query["query"])
        return b'{}'

    monkeypatch.setattr(search_execution, "_source_collection_provider_cooldown_error", lambda _: None)
    monkeypatch.setattr(search_execution, "_source_collection_rate_limited_http_get", fetch)
    for provider in ("openalex_api", "crossref_rest_api"):
        assert public_search(provider, "output monitoring")["results"] == []
    assert filters[0].startswith("from_publication_date:")
    assert filters[1] == "from-pub-date:" + filters[0].split(":")[1]
