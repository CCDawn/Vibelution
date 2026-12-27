"""P8 synthetic experiments, no external tools or private data."""

from __future__ import annotations

import sys

import pytest

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Linux foreground study"
)

from core.research.kaggle import attrition, discovery_model
from core.research.kaggle import evolution_memory as memory
from core.research.kaggle import evolution_model as model
from tests.test_kaggle_discovery import sample


def test_new_learner_does_not_see_labels_outside_training_fold(tmp_path):
    frame, _ = sample(tmp_path)
    split = attrition.partition(frame, 137)
    path = [["detail", "age"]]
    key = ["grid", "age", "work_mode"]
    update = {
        "recipe": key,
        "partition": "risk",
        "loss": "brier",
        "steps": ["center", "trust"],
    }
    engine = model.Engine(frame, split, path)
    original = discovery_model.Predictor(frame, split).predict(path + [key])
    assert np.array_equal(engine.predict([model.classic(key)]), original)
    revised = engine.predict([update])
    assert np.isfinite(revised).all() and not np.array_equal(original, revised)
    for f in [0, 2]:
        from dataclasses import replace

        y = frame.y.copy()
        y[split == f] = 1 - y[split == f]
        other = model.Engine(replace(frame, y=y), split, path).predict([update])
        idx = split[split != 0] == f if f else slice(None)
        assert np.array_equal(revised[idx], other[idx])


def test_rules_count_unique_interventions_not_repeated_votes():
    def item(i, recipe, delta):
        return {"ref": str(i), "recipe": recipe, "delta": delta, "accepted": delta > 0}

    one = item(1, ["grid", "age", "job_level"], 0.0002)
    rules = memory.distill([one, one, item(2, ["grid", "age", "work_mode"], -0.0001)])
    age = next(r for r in rules if r["term"] == "field:age")
    assert age["support"] == 2 and age["wins"] == 1 and age["counterexample"] == "2"
    assert age["direction"] == "mixed"


def propose(facts):
    from core.research.kaggle import evolution_policy as policy

    used = facts["parent"] + [e["program"]["recipe"] for e in facts["measured"]]
    choices = [["detail", f] for f in facts["numeric"] if ["detail", f] not in used]
    i = 2 * policy.ROLES.index(facts["role"])

    def program(n):
        return {
            "recipe": choices[n],
            "loss": "robust",
            "partition": "risk",
            "steps": ["center", "soft"],
        }

    return {
        "plan": {
            "evidence": facts["id"],
            "first": program(i),
            "second": program(i + 1),
            "hypothesis": "减少尾部噪声",
            "falsifier": "验证三折不增益",
        },
        "usage": {"input_tokens": 80, "output_tokens": 44},
    }


def test_three_generations_replay(tmp_path):
    from hashlib import sha256

    from core.research.kaggle import discovery, evolution, team_study
    from tests.test_kaggle_discovery import answer
    from tests.test_kaggle_team_study import fake

    frame, snap = sample(tmp_path)
    old = tmp_path / "old"
    discovery.run(frame, snap, old, choose=answer)
    parent = old / "report.json"
    team = tmp_path / "team"
    prior = team_study.run(
        frame, snap, parent, sha256(parent.read_bytes()).hexdigest(), team, choose=fake
    )
    path = team / "final/report.json"
    pin = sha256(path.read_bytes()).hexdigest()
    out = tmp_path / "evolve"
    report = evolution.run(frame, snap, path, pin, out, choose=propose)
    assert report["means"]["p7"] == prior["means"]["team"]
    assert report["submissions"] == 0
    audit = evolution.run(frame, snap, path, pin, out, audit=True, choose=None)
    from core.research.kaggle import evolution_audit

    matched = evolution_audit.matched_steps(frame, out)
    assert len(matched["rows"]) == 15 and matched["distinctRules"] == 1
    assert audit["originalCalls"] == 27 and audit["auditCalls"] == 0
    assert all(c["arms"]["evolved"]["synthesized"] == 5 for c in audit["trace"])
    assert all(c["refitBatches"] == 26 for c in audit["refits"])
    assert evolution.run(frame, snap, path, pin, out, choose=None) == report


def test_role_evidence_ignores_shared_copies_and_can_change_duties():
    from core.research.kaggle import evolution_policy as policy

    trials = [
        {"source": 1, "path": [["detail", key]], "delta": -0.00009, "accepted": False}
        for key in ["age", "job_level"]
    ]
    role = {
        "arm": "team",
        "history": trials,
        "decisions": [{"role": "builder"}, {"role": "challenger"}],
    }
    credits = memory.roles(
        {
            "seed": 137,
            "results": [role, {**role, "arm": "fixed"}, {**role, "arm": "positive"}],
        }
    )
    assert len(credits["challenger"]) == 2
    state = {"credits": credits}
    assert policy.profile(state, "challenger", [], "static")["task"] == "default"
    assert policy.profile(state, "challenger", [], "evolved")["task"] == "repair"
    gains = [
        {"role": "challenger", "delta": 0.0002, "accepted": True} for _ in range(4)
    ]
    assert policy.profile(state, "challenger", gains, "evolved")["task"] == "extend"


@pytest.mark.parametrize(
    "bad",
    [
        {"steps": ["trust", "trust"]},
        {"steps": []},
        {"steps": ["eval"]},
        {"recipe": ["detail", "attrition"]},
        {"partition": "unseen"},
        {"loss": "execute"},
        {"code": "no code accepted"},
    ],
)
def test_reject_non_programs(bad):
    with pytest.raises(ValueError):
        model.check(
            {
                "recipe": ["detail", "age"],
                "partition": "plain",
                "loss": "newton",
                "steps": ["trust"],
                **bad,
            }
        )


def test_instruction_order_and_empty_training_cells():
    logits = np.array([-0.6, 0.2, -0.2, 0.1, -0.1, 0.3, 0.0])
    y = np.array([1, 1, 0, 0, 0, 0])
    bins = np.array([0, 0, 1, 1, 1, 1, 2])
    first, second = logits.copy(), logits.copy()
    for z, steps in [(first, ["trust", "center"]), (second, ["center", "trust"])]:
        model._apply(
            z,
            y,
            bins,
            {
                "recipe": ["detail", "age"],
                "partition": "plain",
                "loss": "robust",
                "steps": steps,
            },
        )
        assert z[-1] == 0
    assert not np.array_equal(first, second)


def test_algorithm_credit_requires_improvement_over_both_comparators():
    from core.research.kaggle.evolution_audit import _credit

    win = {"accepted": True, "delta": 0.00009, "foldWins": 2}
    loss = {"accepted": False, "delta": -0.00002, "foldWins": 1}
    row = {
        "role": "builder",
        "parent": "p",
        "trial": 1,
        "rule": "r",
        "program": {"recipe": ["detail", "age"], "steps": ["center"]},
    }
    fallback = {**row, "role": "signal", "program": {"steps": []}}
    cases = [
        (row, win, win, loss),
        ({**row, "trial": 2}, loss, loss, win),
        ({**row, "trial": 3}, win, loss, win),
        (fallback, win, win, loss),
    ]
    library = _credit(137, "split", cases)
    assert [e["algorithmCredit"] for e in library["evidence"]] == [False, False, True]
    profile = library["algorithmProfiles"]["builder"]
    assert profile["support"] == 3 and profile["wins"] == 1
    assert profile["task"] == "repair"
