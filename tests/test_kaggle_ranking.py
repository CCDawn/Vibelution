"""CPU-only checks of ranking, cohort separation, and P11 replay."""

import sys
from dataclasses import replace
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux study")

from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import (
    attrition,
    frontier,
    mechanism,
    mechanism_risk,
    ranking,
    study,
    team_memory,
)
from core.research.kaggle import ranking_blend as blend
from core.research.kaggle import ranking_models as models
from core.research.kaggle.study_store import write
from tests.test_kaggle_discovery import sample


def test_pair_gradient_vs_exhaustive():
    rng = np.random.default_rng(41)
    z = rng.normal(size=67)
    z[0] = z[1]
    y = np.arange(len(z)) % 2

    def objective(x):
        return np.clip(
            0.5 + (x[y == 1, None] - x[y == 0]) / (2 * blend.BAND), 0, 1
        ).mean()

    g = blend.pair_gradient(z, y)
    for v in np.eye(len(z)):
        assert v @ g == pytest.approx(
            (objective(z + v * 1e-6) - objective(z - v * 1e-6)) / 2e-6, abs=1e-9
        )
    assert g.sum() == pytest.approx(0)
    with pytest.raises(ValueError):
        blend.pair_gradient(z, y * 0)


def test_quadratic_gradient():
    rng = np.random.default_rng(11)
    x = rng.normal(size=(52, 6))
    w = rng.normal(size=(6, 8)) * 0.2
    v = rng.normal(size=w.shape)
    y = np.arange(len(x)) % 2
    start = rng.normal(size=len(y))

    def loss(p):
        z = models._margin(x, p, start)[0]
        return np.mean(np.logaddexp(0, z) - y * z)

    assert (models.gradient(x, w, start, y) * v).sum() == pytest.approx(
        (loss(w + 1e-6 * v) - loss(w - 1e-6 * v)) / 2e-6
    )


def test_spikes_and_fold_labels(tmp_path):
    c = np.repeat(np.arange(5), [10, 10, 80, 10, 10])
    lift = models.spikes(np.r_[c, 5], len(c))
    assert lift[-1] == 0 and lift[22] > np.log(2)
    f, _ = sample(tmp_path)
    b = ranking.partitions(f)
    mask = b["fresh"] < 0
    for seed in mechanism.OLD:
        assert not (attrition.partition(f, seed)[mask] == 0).any()
    for key in ("study", "risk"):
        assert (b[key][mask] > 0).all()
    for group in np.unique(f.groups):
        assert np.unique(b["fresh"][f.groups == group]).size == 1
    split = np.maximum(0, b["fresh"])
    for fold in (0, 2):
        original, t = models.fit(f, split, fold, 42)
        y = f.y.copy()
        y[mask | (split == fold)] ^= 1
        new, u = models.fit(replace(f, y=y), split, fold, 42)
        np.testing.assert_array_equal(original, new)
        assert t == u


def test_anchor_fallback_and_rank_bound():
    rng = np.random.default_rng(57)
    y = rng.integers(0, 2, 600)
    matrix = rng.uniform(0.1, 0.9, (len(blend.NAMES), len(y)))
    z = blend.logits(matrix)
    rules = blend.learn(z, y)
    p = blend.apply(z, rules)
    base = mechanism_risk._predict(z[: blend.BASE], rules["p11"]["risk"])
    np.testing.assert_array_equal(base, p["p11"])
    for a, b in (("p11", "rank"), ("mixed", "mixed_rank")):
        change = np.log(p[a] / (1 - p[a])) - np.log(p[b] / (1 - p[b]))
        assert np.sqrt(np.mean(change**2)) <= 0.04000001
    tie = blend.decide(np.full_like(matrix, 0.5), y, np.arange(len(y)) % 3 + 1)
    assert tie["pick"] == "p11"


def _history(f, root):
    rng = np.random.default_rng(52)
    for name, blocks in ranking.partitions(f).items():
        if name == "fresh":
            continue
        folder = root / name
        spec = {
            "version": "attrition-risk-v1"
            if name == "risk"
            else "attrition-mechanism-v1",
            "submissionLimit": 0,
            "models": list(blend.NAMES[: blend.BASE]),
            "data": f.digest,
            "implementation": {
                "mechanism.py": frontier.digest(Path(mechanism.__file__))
            },
            "split": team_memory.signature(blocks),
        }
        if name == "risk":
            spec.update(
                parent=frontier.digest(root / "study/report.json"),
                source=frontier.digest(Path(mechanism_risk.__file__)),
            )
        a, b = [
            rng.uniform(0.2, 0.8, (blend.BASE, int(mask.sum())))
            for mask in [blocks > 0, blocks < 0]
        ]
        for job in ("oof", "confirm-models", "seal"):
            (folder / job).mkdir(parents=True)
        one = study._save(folder / "oof", a)
        two = study._save(folder / "confirm-models", b)
        rule = blend._fit(blend.frontier_refine._logits(a), f.y[blocks > 0])["risk"]
        p = mechanism_risk._predict(blend.frontier_refine._logits(b), rule)
        decision = {"pick": "risk", "risk": rule}
        write(
            folder / "seal/request.json",
            {"job": "sealed", "scope": {"decision": sha256_hex(decision), "oof": one}},
        )
        write(
            folder / "report.json",
            {
                "protocol": spec,
                "scope": "offline",
                "version": sha256_hex(spec),
                "submissions": 0,
                "seal": "sealed",
                "training": {"sha256": one},
                "artifact": {"sha256": two},
                "development": decision,
                "confirmation": {"scores": {"risk": attrition.auc(f.y[blocks < 0], p)}},
            },
        )
    return frontier.digest(root / "risk/report.json")


def test_offline_cycle(tmp_path):
    f, s = sample(tmp_path)
    parent = tmp_path / "prior"
    pin = _history(f, parent)
    out = tmp_path / "out"
    args = (f, s, parent, pin, out)
    with pytest.raises(ValueError, match="摘要"):
        ranking.run(f, s, parent, "wrong", out)
    result = ranking.run(*args, workers=3)
    assert not result["submissions"] and not list(out.rglob("*.csv"))
    assert result["fresh"]["rows"] == 25
    from core.research.kaggle import ensemble_attribution as attribution

    proof = attribution.analyze(f, s, parent, out, frontier.digest(out / "report.json"))
    assert set(proof["cohorts"]) == {"risk", "study", "fresh"}
    with pytest.raises(ValueError, match="摘要"):
        attribution.analyze(f, s, parent, out, "wrong")
    assert ranking.run(*args, audit=True)["refitBatches"] == 8
    with (out / "additional/predictions.npy").open("ab") as file:
        file.write(b"changed")
    with pytest.raises(ValueError, match="已改变"):
        ranking.run(*args, audit=True)


def test_rank_is_local_and_respects_translation():
    z = np.array([-3.0, -0.04, 0.07, 4.0])
    y = np.array([0, 1, 0, 1])
    g = blend.pair_gradient(z, y)
    assert g[0] == g[-1] == 0
    assert g[1] > 0 > g[2]
    np.testing.assert_allclose(g, blend.pair_gradient(z + 2, y))


def test_augmented_stack_with_clear_extra_signal():
    rng = np.random.default_rng(22)
    n = 1800
    y = rng.integers(0, 2, n)
    matrix = rng.uniform(0.45, 0.55, (len(blend.NAMES), n))
    matrix[-1] = np.where(y, 0.8, 0.2)
    decision = blend.decide(matrix, y, np.arange(n) % 3 + 1)
    assert decision["pick"] == "mixed"
    assert decision["verdict"]["mixed"]["foldWins"] == 3
    assert not decision["rankOverMixed"]["accepted"]
    with pytest.raises(ValueError):
        blend.decide(matrix[:-1], y, np.arange(n) % 3 + 1)


def test_fixed_contributions_symmetry_and_conservation():
    from core.research.kaggle import ensemble_attribution as attribution

    y = np.array([1, 0, 1, 0])
    base = np.zeros(len(y))
    delta = y - 0.5
    info = attribution.explain(y, base, {"a": delta, "b": delta, "noop": base})
    assert info["p11"] == 0.5 and info["mixed"] == 1
    assert info["contributions"] == {"a": 0.25, "b": 0.25, "noop": 0.0}
