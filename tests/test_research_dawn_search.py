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
    return dict(action="finish", refs=list(refs), finding="复用", risk="小样本", test="加入反例")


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


def test_single_native_session(monkeypatch):
    turns, created = [], []
    def api(path, body=None, key=None):
        if path == "/api/sessions":
            created.append(key)
            return {"id": "s1"}
        if body:
            turns.extend([{"id": str(len(turns)), "content": body["content"]}, {"id": "a"}])
            return {}
        return dict(id="s1", agentId="one", messages=list(turns))

    def check(view, sid, agent, prompt, model):
        assert len(view["messages"]) == 2 and view["messages"][0]["content"] == prompt
        assert (sid, agent, model) == ("s1", "one", "model")
        return dict(turn=str(len(turns)), usage={"totalTokens": 1},
                    answer=json.dumps(look() if len(turns) == 2 else done("K1", "P2")))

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
    result = native_lookup(v, "test", "proof", external=True)
    assert result["status"] == "sourced" and len(result["turns"]) == 2 and created == ["proof"]


def test_valid_multi_concept_query_and_citations_in_body():
    query = "prospective memory delayed intention spontaneous retrieval monitoring completed intention inhibition interruption"
    assert paper_query(query) == query
    reply = done("K1", "K1")
    reply["test"] = "中断实验参考P2，待验证"
    assert run(look(query), reply)["answer"]["refs"] == ["K1", "P2"]
    reply["risk"] = "未找到K99"
    with pytest.raises(ValueError, match="unknown inline"):
        run(look(query), reply)


def test_resume_one_planning_reply_without_resubmission(monkeypatch):
    messages = [{"id": "u", "metadata": {"clientSubmissionId": "req-0"}}, {"id": "a"}]
    def api(path, *args):
        assert path == "/api/sessions/resume" and not args
        return dict(id="resume", agentId="one", messages=messages)
    monkeypatch.setitem(sys.modules, "delivery", SimpleNamespace(accept_detail=lambda *a: dict(
        turn="t1", usage={"totalTokens": 1}, answer=json.dumps(done("K1")))))
    monkeypatch.setitem(sys.modules, "semantic_review", SimpleNamespace(parsed=lambda r: json.loads(r["answer"])))
    v = SimpleNamespace(s=SimpleNamespace(search_knowledge_items=lambda **kw: {"results": memory("")}),
                        api=api, verify_role=lambda _: None, reader="one", ds="model")
    assert native_lookup(v, "test", "req", resume_session="resume")["status"] == "reuse"
    with pytest.raises(ValueError, match="unrelated submission"):
        native_lookup(v, "test", "other", resume_session="resume")
    messages[1]["turnItems"] = [{"type": "tool_call"}]
    with pytest.raises(ValueError, match="unexpected tool"):
        native_lookup(v, "test", "req", resume_session="resume")
    messages.clear()
    with pytest.raises(ValueError, match="completed submission"):
        native_lookup(v, "test", "req", resume_session="resume")
