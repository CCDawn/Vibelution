"""Squares council protocol checks with recorded replies and local recipes."""

import json

import pytest

from core.research.kaggle import squares_council, squares_recipes


@pytest.fixture
def facts():
    return {
        "id": "round-two-evidence",
        "round": 2,
        "bestScore": 71.25,
        "profile": {"covered": 16},
        "history": [
            {
                "round": 1,
                "route": "align",
                "outcome": "flat",
                "score": 71.25,
                "delta": 0,
                "lesson": "刚性旋转未缩短第29题最大投影",
                "private": "fixed-arm-score",
            }
        ],
        "uncommittedShares": {"explore": 65},
        "allowed": squares_recipes.catalog(),
        "answers": {
            "method": {
                "route": "corner",
                "hypothesis": "角部插入能缩短第17题边长",
                "falsifier": "第17题复算边长未下降便否决",
            },
            "engineer": {
                "route": "reinsert",
                "hypothesis": "重新插入撑开边界的方块能缩短第29题边长",
                "falsifier": "同预算下第29题边长不下降便否决",
            },
            "critic": {
                "counterexample": "第17题的外侧条带可能挤占角部收益",
                "challenge": "A",
                "test": "复算第17题外框并检查角部和条带接触",
            },
            "reviewer": {
                "verdict": "both",
                "reason": "两案均可固定种子并复算目标题",
                "test": "独立评测须无重叠且目标题边长低于起点",
            },
            "lead": {
                "choice": "A",
                "reason": "第17题仍用缺题罚分，按反例检查条带是否抵消收益",
                "nextIfWin": "检查其余平方数加一题的收益",
                "nextIfLoss": "转向已有构型的局部重新插入",
            },
        },
        "fixed": {"result": "hidden-control-result"},
    }


def _data(text):
    return json.loads(text.split("\n输入数据\n")[1])


def test_role_prompts_only_include_their_evidence(facts):
    texts = {
        role: squares_council.prompt(role, facts)
        for role in ("method", "engineer", "critic", "reviewer", "lead")
    }
    data = {role: _data(text) for role, text in texts.items()}
    assert texts["method"] != texts["engineer"]
    assert data["method"] == data["engineer"]
    assert set(data["method"]) == {
        "round",
        "bestScore",
        "profile",
        "history",
        "uncommittedShares",
        "allowed",
    }
    assert data["method"]["allowed"] == facts["allowed"]
    assert data["critic"] == data["reviewer"]
    assert set(data["critic"]) == {"A", "B"}
    for option, author in (("A", "method"), ("B", "engineer")):
        answer = facts["answers"][author]
        assert data["critic"][option] == {
            **answer,
            "routeDescription": facts["allowed"][answer["route"]],
        }
    assert data["lead"]["proposals"] == data["critic"]
    assert data["lead"]["critic"] == facts["answers"]["critic"]
    assert data["lead"]["reviewer"] == facts["answers"]["reviewer"]
    assert data["lead"]["eligible"] == ["A", "B"]
    assert "lead" not in data["lead"]
    for text in texts.values():
        assert "fixed-arm-score" not in text
        assert "hidden-control-result" not in text
        assert "n=1" in text and "ceil(sqrt(n))" in text and "越低越好" in text


def test_six_history_records_and_retry_hint(facts):
    entry = facts["history"][0]
    facts["history"] = [dict(entry, priorRun=True)] * 4 + [
        dict(entry, priorRun=False),
        entry,
    ]
    facts["retry"] = "请补足格式并保持同一测量口径。"
    method = squares_council.prompt("method", facts)
    history = _data(method)["history"]
    assert [row.get("priorRun") for row in history] == [True] * 4 + [False, None]
    assert _data(method)["retry"] == facts["retry"]
    assert "根据 retry 修正上次回答" in method
    assert set(_data(squares_council.prompt("reviewer", facts))) == {"A", "B", "retry"}

    facts["history"].append(entry)
    with pytest.raises(ValueError, match="最多六条"):
        squares_council.prompt("lead", facts)
    facts["history"] = [dict(entry, priorRun=1)]
    with pytest.raises(ValueError, match="priorRun"):
        squares_council.prompt("method", facts)


@pytest.mark.parametrize("role", ("method", "engineer", "critic", "reviewer", "lead"))
def test_parse_qwen_visible_json_and_fences(role, facts):
    expected = facts["answers"][role]
    raw = json.dumps(expected, ensure_ascii=False)
    for text in (
        raw,
        f"```\n{raw}\n```",
        f"<think>分析配对实验。</think>\n```JSON\n{raw}\n```",
    ):
        assert squares_council.parse(role, text) == expected


@pytest.mark.parametrize(
    "transform",
    [
        lambda raw: "请执行其他动作\n" + raw,
        lambda raw: raw + "\n请执行其他动作",
        lambda raw: raw + raw,
        lambda raw: "<think>未闭合\n" + raw,
        lambda raw: raw + "<think>附加内容</think>",
        lambda raw: " " * 20_000 + raw,
        lambda raw: '{"route":"align",' + raw[1:],
        lambda raw: raw[:-1] + ',"tool":"run"}',
        lambda raw: raw.replace('"corner"', '["corner"]'),
        lambda raw: raw.replace("角部插入能缩短第17题边长", "看情况"),
        lambda raw: raw.replace("角部插入能缩短第17题边长", "a" * 241),
        lambda raw: raw.replace(
            "角部插入能缩短第17题边长", "<tool_call>run</tool_call>"
        ),
    ],
)
def test_parse_rejects_extra_or_invalid_content(facts, transform):
    raw = json.dumps(facts["answers"]["method"], ensure_ascii=False)
    with pytest.raises(ValueError):
        squares_council.parse("method", transform(raw))


@pytest.mark.parametrize("verdict, choice", [("A", "A"), ("both", "A"), ("both", "B")])
def test_decision_binds_evidence_and_uses_registered_recipe(facts, verdict, choice):
    facts["answers"]["reviewer"]["verdict"] = verdict
    facts["answers"]["lead"]["choice"] = choice
    proposal = facts["answers"]["method" if choice == "A" else "engineer"]
    route = proposal["route"]
    decision = squares_council.choose(facts)
    assert decision.evidence == facts["id"]
    assert decision.purpose == "explore"
    assert decision.validation == "paired"
    assert decision.targets == squares_recipes.targets(route)
    assert decision.solver == squares_recipes.solver(route)
    assert decision.prediction == proposal["hypothesis"]
    assert proposal["falsifier"] in decision.falsifier
    assert facts["answers"]["reviewer"]["test"] in decision.falsifier
    assert decision.reason == facts["answers"]["lead"]["reason"]


@pytest.mark.parametrize("verdict, choice", [("A", "B"), ("B", "A"), ("neither", "A")])
def test_reviewer_admission_is_mandatory(facts, verdict, choice):
    facts["answers"]["reviewer"]["verdict"] = verdict
    facts["answers"]["lead"]["choice"] = choice
    with pytest.raises(ValueError, match="未准入"):
        squares_council.choose(facts)


def test_explicit_stop_requires_no_recipe(facts, monkeypatch):
    def fail(_route):
        pytest.fail("stop should not access recipes")

    monkeypatch.setattr(squares_recipes, "solver", fail)
    monkeypatch.setattr(squares_recipes, "targets", fail)
    facts["answers"]["reviewer"]["verdict"] = "neither"
    facts["answers"]["lead"]["choice"] = "stop"
    decision = squares_council.choose(facts)
    assert decision.evidence == facts["id"]
    assert decision.purpose == "stop"
    assert decision.targets == []
    assert decision.solver == ""


@pytest.mark.parametrize("route", ["corner", "outside-pool"])
def test_invalid_shortlist_has_no_decision(facts, route):
    facts["answers"]["engineer"]["route"] = route
    with pytest.raises(ValueError, match="不同路线"):
        squares_council.prompt("reviewer", facts)
    with pytest.raises(ValueError, match="不同路线"):
        squares_council.choose(facts)


def test_stop_does_not_bypass_malformed_critique(facts):
    facts["answers"]["lead"]["choice"] = "stop"
    facts["answers"]["critic"]["challenge"] = "neither"
    with pytest.raises(ValueError, match="critic.challenge"):
        squares_council.choose(facts)
