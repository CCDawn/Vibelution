"""P7 uses synthetic frames and scripted inferences, never a live account."""

from __future__ import annotations

import sys

import pytest

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Foreground Linux budgets"
)

from core.research.kaggle import team_memory as memory
from core.research.kaggle import team_policy as policy
from core.research.kaggle import team_study
from tests.test_kaggle_discovery import sample


def test_retrieval_is_scoped_and_failure_selective():
    cards = [
        {"accepted": True, "delta": 0.001, "recipe": ["detail", "age"]},
        {"accepted": False, "delta": -0.0002, "recipe": ["grid", "job_level", "age"]},
    ]
    assert memory.retrieve(cards, "cold", []) == []
    assert memory.retrieve(cards, "positive", []) == cards[:1]
    assert memory.retrieve(cards, "team", []) == cards


def test_dynamic_budget_changes_actual_choice():
    queue = {
        0: [["detail", "age"]],
        1: [["detail", "job_level"]],
        2: [["detail", "engagement_score"]],
    }
    history = [
        {
            "source": i,
            "recipe": ["detail", n],
            "delta": 0.0003 if i == 1 else -0.0001,
            "accepted": i == 1,
        }
        for i, n in enumerate(["burnout_score", "performance_rating", "monthly_income"])
    ]
    fixed = policy.allocate(queue, history, [], [], fixed=True)
    live = policy.allocate(queue, history, [], [], fixed=False)
    assert fixed["source"] == 0 and live["source"] == 1
    assert live["recipe"] == queue[1][0]


def fake(facts):
    i = (
        len(facts["pilots"])
        if facts["role"] == "solo"
        else policy.ROLES.index(facts["role"])
    )
    fields = [
        ["age", "job_level", "training_hours"],
        ["monthly_income", "burnout_score", "engagement_score"],
        ["years_at_company", "performance_rating", "commute_minutes"],
    ][i]
    return {
        "plan": {
            "evidence": facts["id"],
            "reason": "折外残差待验证",
            "falsifier": "两折不增益",
            **{
                k: ["detail", f]
                for k, f in zip(("first", "second", "third"), fields, strict=True)
            },
        },
        "usage": {"input_tokens": 5, "output_tokens": 3},
    }


def test_complete_experiment_and_reuse(tmp_path):
    import hashlib

    from core.research.kaggle import attrition, discovery
    from core.research.kaggle.study_store import read, write
    from tests.test_kaggle_discovery import answer

    frame, snapshot = sample(tmp_path)
    old = tmp_path / "p6"
    discovery.run(frame, snapshot, old, choose=answer)
    prior = old / "report.json"
    pin = hashlib.sha256(prior.read_bytes()).hexdigest()
    folder = tmp_path / "p7"
    with pytest.raises(ValueError, match="摘要"):
        team_study.run(frame, snapshot, prior, "bad", folder, choose=fake)
    result = team_study.run(frame, snapshot, prior, pin, folder, choose=fake)
    assert result["submissions"] == 0
    proof = team_study.run(frame, snapshot, prior, pin, folder, choose=None, audit=True)
    assert proof["originalCalls"] == 36 and proof["auditCalls"] == 0
    assert len(proof["refits"]) == 3 and proof["final"]["refitBatches"] == 3
    base = discovery.protocol(frame, snapshot)
    splits = {s: attrition.partition(frame, s) for s in base["seeds"]}
    again = folder / "final/report.json"
    newpin = hashlib.sha256(again.read_bytes()).hexdigest()
    cards = memory.load(again, newpin, base, splits)
    assert all(cards.values())
    splits[137] = splits[139]
    with pytest.raises(ValueError, match="分组"):
        memory.load(again, newpin, base, splits)
    assert team_study.run(frame, snapshot, prior, pin, folder, choose=None) == result
    seal = folder / "final/seal/request.json"
    changed = read(seal)
    changed["scope"]["decisions"] = "changed"
    write(seal, changed)
    with pytest.raises(ValueError):
        team_study.run(frame, snapshot, prior, pin, folder, audit=True, choose=None)


def test_invalid_proposals_and_blind_role_boundaries():
    with pytest.raises(ValueError, match="独立"):
        policy.context("v", "challenger", [], [], {}, [{"leak": 1}], [])
    facts = policy.context("v", "builder", [], [], {"path": [], "auc": 0.6}, [], [])
    raw = fake(facts)
    assert policy.validate(raw, facts)["role"] == "builder"
    with pytest.raises(ValueError, match="过期"):
        policy.validate(raw, {**facts, "id": "different"})
    for field in ("first", "second", "third"):
        raw["plan"][field] = ["detail", "attrition"]
    with pytest.raises(ValueError, match="合规"):
        policy.validate(raw, facts)


def test_failure_depends_on_parent_and_exact_retry():
    recipe = ["grid", "job_level", "age"]
    miss = {"recipe": recipe, "parent": [], "accepted": False}
    assert memory.relation([miss], ["grid", "age", "job_level"], []) == "recheck-miss"
    assert memory.relation([miss], recipe, [["detail", "age"]]) == "changed-parent"
    assert memory.relation([], recipe, []) == "unseen-in-context"
    with pytest.raises(ValueError, match="晋级"):
        memory.card(
            {
                "path": [recipe],
                "recipe": recipe,
                "accepted": True,
                "delta": -0.03,
                "foldWins": 0,
            },
            "bad",
        )


def test_no_duplicate_or_extra_trial():
    recipe = ["grid", "job_level", "age"]
    history = [{"recipe": recipe, "source": 0, "accepted": False, "delta": -0.01}]
    ranking = [{"recipe": recipe}, {"recipe": ["detail", "job_level"]}]
    action = policy.allocate(
        {1: [["grid", "age", "job_level"]]}, history, [], ranking, fixed=False
    )
    assert action["source"] == -1 and action["recipe"] == ranking[1]["recipe"]
    with pytest.raises(ValueError, match="耗尽"):
        policy.allocate({}, history * 5, [], ranking, fixed=False)
