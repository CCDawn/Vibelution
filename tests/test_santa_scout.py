"""A four-member run exercises the existing driver and I3 sandbox with controlled replies."""

import json
from types import SimpleNamespace

import pytest

from core.research.kaggle import santa_protocol
from core.web.services.team_workflow.kaggle import (
    santa_director,
    santa_driver,
    santa_native,
    santa_research,
    santa_scout,
)
from tests.test_santa_authored import CODE, ISOLATED, answer, synthetic


def test_new_protocol_is_bound_to_task():
    response = {
        "A": {"order": "desc", "radices": [2, 5], "reuse": True},
        "B": {"order": "asc", "radices": [3], "reuse": False},
        "note": "有对照",
    }
    assert (
        santa_protocol.parse("engineer", json.dumps(response), task="pair") == response
    )
    with pytest.raises(ValueError):
        santa_protocol.parse("engineer", json.dumps(response))
    with pytest.raises(ValueError):
        santa_protocol.parse("method", json.dumps(response), task="pair")
    response["B"]["radices"] = [0]
    with pytest.raises(ValueError):
        santa_protocol.parse("engineer", json.dumps(response), task="pair")


def test_binding_does_not_require_reviewer(monkeypatch):
    native = santa_native.native_run

    def who(team, role):
        assert role != "reviewer"
        return role

    monkeypatch.setattr(native, "role_agent", who)
    monkeypatch.setattr(
        native, "bind", lambda team, agent, role, mode: {"agentId": agent}
    )
    assert set(santa_native.bindings("example", scouting=True)) == {
        "method",
        "engineer",
        "lead",
        "critic",
    }


@pytest.mark.serial
@ISOLATED
@pytest.mark.parametrize("variants", [False, True])
def test_scout_refresh_and_critic_without_fifth_agent(tmp_path, monkeypatch, variants):
    puzzles, programs = synthetic()
    settings = {
        "model": "gpt-6.3-astra",
        "effort": "xhigh",
        "goalBelow": 1,
        "netSearch": True,
        "authoring": True,
        "scouting": True,
        "brief": "test",
    }
    if variants:
        settings["variants"] = True
    view = santa_research.Status(source="dataset")
    view.agents = [a for a in view.agents if a.role != "reviewer"]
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
    cards = [
        {
            "id": "S1",
            "kind": "paper",
            "excerpt": "abstract test value",
            "title": "Paper",
            "url": "https://arxiv.org/abs/2004.03082",
        },
        {
            "id": "S2",
            "kind": "code",
            "excerpt": "fn get_cost()",
            "title": "Code",
            "url": "https://github.com/example/test",
        },
    ]
    monkeypatch.setattr(
        santa_scout.scout, "collect", lambda *args, **kw: {"sources": cards}
    )

    def lead(args, prompt, schema, stopped, *, timeout=300):
        assert timeout == (600 if "source" in schema["properties"] else 300)
        c = json.loads(prompt.splitlines()[-1])
        if "source" in schema["properties"]:
            i = view.round - 1
            assert c["research"]["round"] == [1, 1, 3][i]
            assert "excerpt" not in str(c["research"])
            programs = [
                CODE,
                CODE.replace("return", "if seed>0: return") + "\n return []",
                CODE.replace("return", "v=seed\n return"),
            ]
            if variants:
                assert c["profile"]["variantScreen"]["rows"] == 1000
                if i:
                    assert "fullStages" in c["lessons"][-1]["outcome"]
                programs[i] = programs[i].replace(
                    "seed):",
                    "seed):\n layout['counts'][0]+=1\n layout['counts'][1]+=1\n flag=layout['order']",
                )
            result = answer(programs[i])
            result.update(
                mechanism=["共享分支", "分配改写", "联立消除"][i],
                transform=["复用倍数", "结合分配", "跨目标共享"][i],
                nearest=c["lessons"][-1]["id"] if c["lessons"] else "first",
                adaptation="借鉴成本",
                basis="S1",
            )
        else:
            result = {
                "choice": "continue" if c.get("nextDirections") else "stop",
                "note": "对照",
                "falsifier": "净省",
                "evidence": c["facts"],
            }
        return json.dumps(result), {"usageKnown": True}

    def member(role, context, **kwargs):
        task = context["researchTask"]
        assert santa_protocol.prompt(role, context)
        if task == "inquiry":
            x = {"topic": context["topics"][0], "question": "能否共用"}
        elif task == "digest":
            x = {
                "paper": "S1",
                "paperQuote": "abstract test",
                "code": "S2",
                "codeQuote": "fn get_cost",
                "method": "方法",
                "limit": "限制",
                "transfer": "迁移",
                "contrast": "差别",
            }
        elif task == "pair":
            x = {k: {"radices": [2], "order": "asc", "reuse": k == "A"} for k in "AB"}
        else:
            x = {"challenge": "A", "verdict": "both" if view.round != 2 else "B"}
        return (
            santa_protocol.parse(role, json.dumps({**x, "note": "复核"}), task=task),
            {},
            "",
        )

    monkeypatch.setattr(santa_director, "_call", lead)
    monkeypatch.setattr(santa_native, "ask", member)
    santa_driver.execute(run, puzzles, programs)
    assert view.calls == 16 and view.best == 2000
    assert len(run.record["executions"]) == 5
    if variants:
        assert all(len(item["jobs"]) == 2 for item in run.record["executions"])
        assert all("抽样未晋级" in "".join(r.plans) for r in view.rounds)
    assert [r["round"] for r in run.record["reviews"]] == [1, 3]
    assert len({r["topic"] for r in run.record["reviews"]}) == 2
    assert not view.submissionEligible
    assert all("调研" in r.plans[0] for r in view.rounds)


@pytest.mark.parametrize(
    ("verdict", "note"),
    [
        ("both", "两臂仅搜索控制不同，应拒绝。预言合计零收益。"),
        ("none", "两路都应放行"),
        ("A", "reject A"),
    ],
)
def test_critic_cannot_issue_another_verdict_in_prose(verdict, note):
    result = {"challenge": "A", "verdict": verdict, "note": note}
    with pytest.raises(ValueError, match="理由"):
        santa_protocol.parse("critic", json.dumps(result), task="challenge")
    result["note"] = "共享假设与前次相近，若 B 缩短一题即推翻。"
    assert (
        santa_protocol.parse("critic", json.dumps(result), task="challenge") == result
    )
