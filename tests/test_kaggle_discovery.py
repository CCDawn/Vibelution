"""Same-data innovation tests. No account, external model or network."""

import sys
from dataclasses import replace

import pytest

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Foreground Linux budgets"
)

from core.research.kaggle import attrition, discovery
from core.research.kaggle import discovery_analysis as analysis
from core.research.kaggle import discovery_model as model
from core.research.kaggle import discovery_policy as policy
from core.research.kaggle.study_store import read, write
from tests.test_kaggle_study import fixture


def sample(tmp_path):
    path, snapshot = fixture(tmp_path)
    frame = attrition.load(path, snapshot, "official")
    rng = np.random.default_rng(12)
    cols = tuple(sorted(attrition.NUMBERS | attrition.CATEGORIES))
    x = rng.integers(0, 8, (len(frame.y), len(cols))).astype("f")
    x[:, 0] = frame.x[:, 0]
    return replace(frame, columns=cols, x=x), snapshot


def test_oof_blindness_and_holdout_isolation(tmp_path):
    frame, _ = sample(tmp_path)
    split = attrition.partition(frame, 137)
    path = [["grid", "age", "work_mode"], ["gap", "age", "job_level"]]
    p = model.Predictor(frame, split).predict(path)
    for fold in [0, 2]:
        y = frame.y.copy()
        y[split == fold] = 1 - y[split == fold]
        other = model.Predictor(replace(frame, y=y), split).predict(path)
        mask = np.ones(len(p), bool) if not fold else split[split != 0] == fold
        assert np.array_equal(p[mask], other[mask])
    assert np.isfinite(p).all()


@pytest.mark.parametrize(
    "bad",
    [
        ["grid", "age", "id"],
        ["grid", "age", "attrition"],
        ["run", "age"],
        ["gap", "work_mode", "age"],
        ["triple", "age", "age", "job_level"],
        ["grid", "job_level", "age"],
    ],
)
def test_reject_unsafe_or_semantic_duplicates(bad):
    with pytest.raises(ValueError):
        policy.check(bad, [["grid", "age", "job_level"]])


def test_model_controls_a_new_mechanism(tmp_path):
    frame, _ = sample(tmp_path)
    split = attrition.partition(frame, 137)
    runner = model.Predictor(frame, split)
    base = runner.predict([])
    for key in [
        ["detail", "age"],
        ["ratio", "age", "job_level"],
        ["product", "age", "job_level"],
        ["triple", "age", "job_level", "work_mode"],
    ]:
        assert not np.array_equal(base, runner.predict([key]))


def idea(recipe, parent="champion"):
    return {
        "parent": parent,
        "recipe": recipe,
        "mechanism": "交叉后误差降低",
        "falsifier": "两折不能超过对照则放弃",
    }


def answer(facts):
    assert not any(
        k in facts for k in ("confirm", "labels", "rows", "test", "url", "score")
    )
    i = facts["lastTrial"]
    first = [
        ["detail", "age"],
        ["ratio", "job_level", "age"],
        ["grid", "age", "work_mode"],
        ["triple", "age", "department", "job_level"],
        ["product", "age", "job_level"],
    ][i]
    return {
        "usage": {"input_tokens": 7, "output_tokens": 4},
        "plan": {
            "evidence": facts["id"],
            "previous": i,
            "revision": "根据此前误差选择",
            "alternative": "分组波动",
            "first": idea(first, "root" if i == 3 else "champion"),
            "second": idea(["gap", "age", "job_level"]),
        },
    }


def test_backup_and_bound_evidence():
    facts = {
        "lastTrial": 1,
        "id": "abc",
        "history": [{"recipe": ["detail", "age"]}],
        "mode": "invent",
    }
    raw = answer(facts)["plan"]
    raw["first"] = idea(["detail", "age"])
    assert policy.select(facts, raw) == (["gap", "age", "job_level"], "champion", 2)
    raw["second"] = idea(["grid", "id", "age"])
    with pytest.raises(ValueError, match="可执行"):
        policy.select(facts, raw)
    with pytest.raises(ValueError, match="当前实验"):
        policy.select(facts, {**raw, "previous": 0})


def test_gains_must_be_consistent():
    before = {"auc": 0.5, "folds": [0.5] * 3}
    assert not discovery.verdict(before, {"auc": 0.55, "folds": [0.8, 0.4, 0.45]})[
        "accepted"
    ]
    assert not discovery.verdict(before, {"auc": 0.500001, "folds": [0.500001] * 3})[
        "accepted"
    ]
    assert discovery.verdict(before, {"auc": 0.55, "folds": [0.7, 0.55, 0.4]})[
        "accepted"
    ]


def test_paired_seal_replay_no_resend(tmp_path):
    frame, snapshot = sample(tmp_path)
    root = tmp_path / "experiment"
    calls = []

    def propose(facts):
        assert not (root / "seal").exists() and not list(root.glob("confirm-*"))
        assert len(facts["history"]) == len(calls) % 5
        calls.append(facts["id"])
        return answer(facts)

    result = discovery.run(frame, snapshot, root, choose=propose)
    assert len(set(calls)) == 15
    assert result["submissions"] == 0 and result["protocol"]["submissionLimit"] == 0
    for group in result["development"]:
        assert len(group["results"]) == 3
        for arm in group["results"]:
            assert arm["cost"]["calls"] == (5 if arm["arm"] == "ai" else 0)
            assert len({policy.identity(t["recipe"]) for t in arm["history"]}) == 5
            chosen = [r for r in arm["history"] if r["accepted"]]
            assert arm["selected"] == (chosen[-1]["path"] if chosen else [])
    (root / "report.json").unlink()
    assert discovery.run(frame, snapshot, root, choose=None) == result
    summary = analysis.analyze(root, frame, snapshot)
    assert summary["audit"]["refitBatches"] == 51
    assert summary["innovation"]["attempts"] == 15
    assert summary["innovation"]["outsideSignalSpace"] == 9
    assert all(len(r["matched"]["history"]) == 5 for r in summary["pairs"])
    assert discovery.run(frame, snapshot, root, choose=None) == result
    path = root / "report.json"
    altered = read(path)
    altered["means"]["ai"] = 1.0
    write(path, altered)
    with pytest.raises(ValueError, match="原报告"):
        discovery.run(frame, snapshot, root, audit=True)
    write(path, result)
    data = root / "137-ai-0-fit" / "predictions.npy"
    with data.open("ab") as f:
        f.write(b"bad")
    with pytest.raises(ValueError, match="产物"):
        discovery.run(frame, snapshot, root, audit=True)


def test_unknown_model_outcome_is_not_retried(tmp_path):
    frame, snapshot = sample(tmp_path)
    path = tmp_path / "lost"

    def lost(_):
        raise TimeoutError("missing receipt")

    with pytest.raises(TimeoutError):
        discovery.run(frame, snapshot, path, choose=lost)
    with pytest.raises(RuntimeError, match="不重发"):
        discovery.run(frame, snapshot, path, choose=answer)
    assert not (path / "seal").exists()


def test_paired_intervals_ties_and_direction():
    y = np.array([1, 0, 0, 1, 1, 0])
    base = np.array([0.5, 0.5, 0.4, 0.3, 0.7, 0.8])
    alt = np.array([0.7, 0.4, 0.4, 0.4, 0.8, 0.5])
    assert analysis.paired(y, base, base) == {"delta": 0, "lower95": 0, "upper95": 0}

    def concordance(p):
        d = p[y == 1, None] - p[None, y == 0]
        return (d > 0) + 0.5 * (d == 0)

    diff = concordance(alt) - concordance(base)
    se = np.sqrt(sum(np.var(diff.mean(axis=i), ddof=1) / 3 for i in (0, 1)))
    pair = analysis.paired(y, alt, base)
    assert pair["delta"] == pytest.approx(diff.mean())
    assert pair["upper95"] == pytest.approx(diff.mean() + 1.95996398454 * se)
    assert pair["lower95"] == pytest.approx(-analysis.paired(y, base, alt)["upper95"])


def test_matching_restricts_fields_and_preserves_operator(tmp_path):
    frame, _ = sample(tmp_path)
    split = attrition.partition(frame, 137)
    ranking = model.Diagnostics(frame, split).rank(
        np.full(int((split != 0).sum()), 0.5)
    )
    for op in policy.ARITY:
        key = analysis.matched_recipe(op, ranking, set())
        policy.check(key, [])
        assert key[0] == op
        other = analysis.matched_recipe(op, ranking, {policy.identity(key)})
        assert policy.identity(other) != policy.identity(key)
