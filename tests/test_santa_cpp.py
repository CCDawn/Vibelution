"""Native runner and existing team gate, using real isolated compilation on synthetic data."""

import json
from types import SimpleNamespace

import pytest

from core.research.autonomy import native, scout
from core.research.kaggle import santa, santa_cpp, santa_protocol
from core.web.services.team_workflow.kaggle import (
    santa_director,
    santa_driver,
    santa_native,
    santa_research,
)
from tests.test_santa_authored import ISOLATED, synthetic

pytestmark = pytest.mark.serial


@ISOLATED
def test_native_compiler_separation_and_cancellation():
    with pytest.raises(InterruptedError):
        native.compile_cpp("int main(){}", lambda: True)
    with pytest.raises(ValueError, match="编译"):
        native.compile_cpp("int main(){ typo }", lambda: False)
    binary, _ = native.compile_cpp(
        """
    #include <iostream>
    #include <fstream>
    int main(){
        if(std::ifstream("/solver.cpp") || std::ifstream("/usr/bin/g++"))return 3;
        int x;std::cin>>x;std::cout<<x*2;
    }
    """,
        lambda: False,
    )
    assert native.execute(binary, b"14", lambda: False)[0] == b"28"
    with pytest.raises(InterruptedError):
        native.execute(binary, b"14", lambda: True)


def test_corrupt_program_rejected(monkeypatch):
    puzzles, base = synthetic()
    rows = santa_cpp.dataset(puzzles, base)
    monkeypatch.setattr(native, "execute", lambda *a, **kw: (b"1 1 + 0 1 58\n", {}))
    with pytest.raises(ValueError, match="register"):
        santa_cpp.evaluate(
            b"test",
            {1: rows[1]},
            "A",
            {"reuse": True, "order": "asc", "radices": [2]},
            lambda: False,
            pilot=True,
        )
    best, _, counts, *_ = santa_cpp.evaluate(
        b"test",
        {1: rows[1]},
        "A",
        {"reuse": True, "order": "asc", "radices": [2]},
        lambda: False,
    )
    assert best[1] == rows[1][1]
    assert counts["invalid"] == 1 and counts["saved"] == 0


@ISOLATED
def test_real_sample_debug_ties_and_single_target_savings(tmp_path, monkeypatch):
    puzzles, base = synthetic()
    cells = santa_cpp.programs(base)
    cells[1] = '[["+",0,1,2],["*",0,1,3],["+",0,1,2]]'
    cells[2] = cells[1]
    base = santa_cpp.csv_bytes(cells)
    cells[2] = '[["+",0,1,2],["*",0,1,3]]'
    peer = santa_cpp.csv_bytes(cells)
    sha = santa_cpp.digest(peer)
    (tmp_path / f"public-{sha}.csv").write_bytes(peer)
    view = santa_research.Status(source="dataset", roundLimit=2)
    view.agents = [x for x in view.agents if x.role != "reviewer"]
    settings = {
        "model": "gpt-6.3-astra",
        "effort": "xhigh",
        "goalBelow": 1,
        "brief": "test",
        "netSearch": True,
        "authoring": True,
        "scouting": True,
        "cpp": True,
        "peer": {
            "dataset": "sample/example/versions/1",
            "sha256": sha,
            "license": "Apache 2.0",
        },
        "focusRows": 32,
    }
    run = SimpleNamespace(
        home=tmp_path,
        folder=tmp_path / "trial",
        view=view,
        record={"director": settings, "calls": [], "history": []},
        scope=SimpleNamespace(teamId="test"),
        bindings={},
        check=lambda: None,
        save=lambda: None,
        stopped=lambda: False,
    )
    run.folder.mkdir()

    def collect(topic, **kw):
        assert topic == "register allocation"
        return {
            "sources": [
                {
                    "id": "S1",
                    "title": "test",
                    "url": "https://example.org",
                    "excerpt": "test",
                }
            ],
            "unavailable": {},
        }

    monkeypatch.setattr(scout, "collect", collect)

    def lead(args, prompt, schema, stopped, *, timeout=300):
        ctx = json.loads(prompt.splitlines()[-1])
        if ctx.get("nativeTask") == "survey":
            reply = {
                "query": "register allocation",
                "note": "测试",
                "sample": "1",
                "contrast": "2",
            }
        elif ctx.get("nativeTask") == "code":
            assert ctx["examples"][0]["targets"] == [5, 6]
            second = ctx["examples"][1]
            assert (
                len(second["base"]) == 3
                and len(second["peer"]) == len(second["current"]) == 2
            )
            assert ctx["focusRows"] == 32
            if view.round == 2:
                assert second["tie"] and second["tie"] != second["current"]
            if view.round == 1 and "debug" not in ctx:
                code = "invalid C++"
            else:
                if view.round == 1:
                    assert "编译" in ctx["debug"]["error"]
                    assert "priorSource:1:" in ctx["debug"]["error"]
                    assert ctx["priorSource"] == "1: invalid C++"
                    assert "source" not in ctx["debug"]
                else:
                    assert ctx["priorSource"] and ctx["priorResults"]["A"]["ties"] == 31
                code = """Program solve(const Puzzle& p){
                    if(!p.pilot && p.cases!=32) abort();
                    if(p.base.size()==3) return Program(p.base.begin(),p.base.begin()+2);
                    if(!p.tie.empty()) return p.tie;
                    auto t=p.base; swap(t[0],t[1]);return t;
                }"""
            if view.round == 1 and "debug" in ctx:
                code = "@@ 1:1\n" + code
            if view.round == 2:
                code = "@@ 4:4\n                    if(!p.tie.empty()) return p.tie;"
            reply = {
                "source": code,
                "note": "删冗余",
                "mechanism": "删除",
                "method": "A",
                "engineer": "B",
                "basis": "S1",
                "adaptation": "实验",
                "falsifier": "无改善",
            }
        else:
            reply = {
                "choice": "continue" if view.round == 1 else "stop",
                "note": "核对",
                "falsifier": "净省步",
                "evidence": ctx["facts"],
            }
        return json.dumps(reply), {"usageKnown": True}

    def member(role, context, **kw):
        task = context["researchTask"]
        assert santa_protocol.prompt(role, context)
        if task == "literature":
            data = {"method": "S1", "limit": "仅摘要"}
        elif task == "pair":
            data = {
                k: {"radices": [2], "order": "asc", "reuse": k == "A"} for k in "AB"
            }
        else:
            data = {"verdict": "both", "challenge": "A"}
        return (
            santa_protocol.parse(role, json.dumps({**data, "note": "测试"}), task=task),
            {},
            "",
        )

    monkeypatch.setattr(santa_director, "_call", lead)
    monkeypatch.setattr(santa_native, "ask", member)
    santa_driver.execute(run, puzzles, base)
    assert view.calls == 13 and view.best == 2000 and not view.submissionEligible
    assert len(run.record["executions"]) == 4
    assert (
        santa.evaluate(puzzles, (run.folder / "tie-A-1.csv").read_bytes()).score == 2000
    )
    assert run.record["history"][0]["design"]["repairs"] == 1
    assert run.record["builds"][1]["parent"] == santa_cpp.digest(b"invalid C++")
    assert run.record["builds"][1]["incremental"]
    assert view.baseline == 2001
    assert run.record["history"][1]["design"]["incremental"]
    for arm in "AB":
        metrics = run.record["history"][1]["native"][arm]
        assert metrics["receivedTies"] == 31 and metrics["searched"] == 32


def test_revision_uses_immutable_coordinates():
    base = "first\nsecond\nthird\n"
    assert native.revision(base, "@@ 1:1\nx\ny\n@@ 3:3\nz") == "x\ny\nsecond\nz\n"
    assert native.revision(base, "@@ 2:2\n") == "first\nthird\n"
    for invalid in ("@@ 0:1", "@@ 2:3\na\n@@ 3:3\nb", "@@ 4:4", "@@ x"):
        with pytest.raises(ValueError):
            native.revision(base, invalid)


def test_pinned_seed_and_rejected_digest(tmp_path):
    from core.web.services.team_workflow.kaggle import santa_cpp_lab

    data = b"Program solve(const Puzzle& p){return p.base;}"
    sha = santa_cpp.digest(data)
    path = tmp_path / f"native-{sha}.cpp"
    path.write_bytes(data)
    run = SimpleNamespace(
        home=tmp_path, record={"history": [], "director": {"seedSha256": sha}}
    )
    assert santa_cpp_lab._parent(run) == data.decode()
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="摘要"):
        santa_cpp_lab._parent(run)


def test_paired_relay_rotates_and_filters_stale_cells():
    from core.web.services.team_workflow.kaggle import santa_cpp_lab as lab

    ties = {"A": {1: "[2]"}, "B": {1: "[3]"}}
    assert lab._relay(1, "[1]", ties, 1) == "[2]"
    assert lab._relay(1, "[1]", ties, 2) == "[3]"
    assert lab._relay(1, "[3]", ties, 2) == "[2]"
    assert lab._relay(1, "[3,4]", ties, 2) == "[]"
    assert lab._relay(1, "[1]", {"A": ties["A"]}, 2) == "[2]"


def test_blind_scope_rejects_conflicting_inputs():
    scope = {"ids": [1, 2], "sha256": "a" * 64}
    for bad in [
        {"peer": {}},
        {"seedSha256": "a" * 64},
        {"focusRows": 2},
        *[
            {"blind": {**scope, "ids": ids}}
            for ids in ([1], [1, 1], [1, True], [1, 1001])
        ],
    ]:
        with pytest.raises(ValueError, match="盲测"):
            santa_director.blind_ids({"cpp": True, "blind": scope, **bad})


@ISOLATED
def test_blind_pair_isolated_and_shortens_only_from_tie(tmp_path, monkeypatch):
    from core.web.services.team_workflow.kaggle import santa_recall

    puzzles, base = synthetic()
    cells = santa_cpp.programs(base)
    cells[1] = '[["+",0,1,2],["*",0,1,3],["+",0,1,2]]'
    base = santa_cpp.csv_bytes(cells)
    view = santa_research.Status(source="dataset", roundLimit=2)
    view.agents = [x for x in view.agents if x.role != "reviewer"]
    settings = {
        "model": "gpt-6.3-astra",
        "effort": "xhigh",
        "brief": "test",
        "goalBelow": 1,
        "netSearch": True,
        "authoring": True,
        "scouting": True,
        "cpp": True,
        "blind": {"ids": [1, 3], "sha256": santa_cpp.digest(base)},
    }
    run = SimpleNamespace(
        home=tmp_path,
        folder=tmp_path,
        view=view,
        record={"director": settings, "calls": [], "history": []},
        scope=SimpleNamespace(teamId="test"),
        bindings={},
        check=lambda: None,
        save=lambda: None,
        stopped=lambda: False,
    )

    def fail(*args, **kwargs):
        pytest.fail("blind isolation")

    monkeypatch.setattr(scout, "collect", fail)
    monkeypatch.setattr(santa_recall, "recall", fail)
    monkeypatch.setattr(santa_recall, "value_bank", fail)

    def lead(args, prompt, schema, stopped, *, timeout=300):
        ctx = json.loads(prompt.splitlines()[-1])
        if ctx.get("nativeTask") == "survey":
            assert ctx["cases"].keys() == {"1", "3"} and len(ctx["cases"]["1"]) == 3
            reply = {
                "query": "register allocation",
                "sample": "1",
                "contrast": "3",
                "note": "测试",
            }
        elif ctx.get("nativeTask") == "code":
            assert all("peer" not in x and "base" not in x for x in ctx["examples"])
            assert ("priorSource" in ctx) == (view.round == 2)
            source = (
                """Program solve(const Puzzle& p){
                if(!p.peer.empty() || !p.tie.empty() || p.cases!=2)abort();
                auto t=p.base;swap(t[0],t[1]);return t;
            }"""
                if view.round == 1
                else """Program solve(const Puzzle& p){
                if(p.arm!='A'|| !p.reuse || !p.tie.empty() || p.cases!=2)abort();
                auto r=slp::decode(p,p.base);
                auto bad=r;bad[5]={'+',5,3};
                if(!slp::emit(p,bad).empty() || slp::calc('/',3,2,8))abort();
                return p.base[0].op=='*'? slp::emit(p,r): Program{};
            }"""
            )
            reply = {
                "source": source,
                "note": "测试",
                "mechanism": "重建",
                "method": "相同",
                "engineer": "相同",
                "basis": "P",
                "adaptation": "测试",
                "falsifier": "无改善",
            }
        else:
            reply = {
                "choice": "continue" if view.round == 1 else "stop",
                "note": "核对",
                "falsifier": "净省步",
                "evidence": ctx["facts"],
            }
        return json.dumps(reply), {"usageKnown": True}

    def member(role, context, **kw):
        task = context["researchTask"]
        if task == "literature":
            assert [s["id"] for s in context["sources"]] == ["P"]
            data = {"method": "P", "limit": "仅统计"}
        elif task == "pair":
            data = {
                k: {"radices": [2], "order": "asc", "reuse": k == "A"} for k in "AB"
            }
        else:
            if view.round == 2:
                assert context["plans"]["A"] == context["plans"]["B"]
            data = {"verdict": "both", "challenge": "A"}
        return (
            santa_protocol.parse(role, json.dumps({**data, "note": "测试"}), task=task),
            {},
            "",
        )

    monkeypatch.setattr(santa_director, "_call", lead)
    monkeypatch.setattr(santa_native, "ask", member)
    with pytest.raises(ValueError, match="摘要"):
        santa_driver.execute(run, puzzles, synthetic()[1])
    santa_driver.execute(run, puzzles, base)
    assert view.baseline == 2001 and view.best == 2000 and not view.submissionEligible
    a, b = (run.record["history"][1]["native"][k] for k in "AB")
    assert a["saved"] == a["receivedTies"] == 0 and b["receivedTies"] == 2
    assert b["improved"] == [1] and b["saved"] == 1
    assert santa_cpp.programs((tmp_path / "best-2.csv").read_bytes())[2] == cells[2]


def test_diagnostics_only_translate_candidate_lines():
    from core.web.services.team_workflow.kaggle import santa_cpp_lab as lab

    offset = santa_cpp.HEADER.count("\n")
    error = (
        f"/solver.cpp:{offset + 2}:1: error solver.cpp:1:2: /solver.cpp:{offset + 3}:1:"
    )
    assert (
        lab._diagnostic(error, "a\nb")
        == f"priorSource:2:1: error solver.cpp:1:2: /solver.cpp:{offset + 3}:1:"
    )
