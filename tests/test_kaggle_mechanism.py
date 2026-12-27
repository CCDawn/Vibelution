"""New cohorts, fold isolation, differential attribution and sealed replay."""

import sys
from dataclasses import replace
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux study")

from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import attrition, discovery, frontier, mechanism
from core.research.kaggle import mechanism_blend as blend
from core.research.kaggle import mechanism_features as features
from core.research.kaggle.study_store import write
from tests.test_kaggle_discovery import sample


def test_new_holdout_and_duplicate_isolation(tmp_path):
    data, _ = sample(tmp_path)
    blocks = mechanism.partition(data)
    assert set(blocks) == {-3, -2, -1, 1, 2, 3}
    assert np.array_equal(mechanism.partition(data), blocks)
    for seed in mechanism.OLD:
        assert np.all(attrition.partition(data, seed)[blocks < 0] != 0)
    for key in np.unique(data.groups):
        assert np.unique(blocks[data.groups == key]).size == 1


def test_association_and_unseen():
    x = np.arange(101) % 2
    y = x.copy()
    y[-1] = 31
    score, lift = features._joint(x, y, 100)
    assert score > 0 and lift[0, 0] > 0 > lift[0, 1]
    assert lift[0, 31] == 0


def test_blind_fold(tmp_path):
    frame, _ = sample(tmp_path)
    split = np.maximum(mechanism.partition(frame), 0)
    for f in [0, 1]:
        orig, trace = mechanism._fit(frame, split, f, "mechanism", 1)
        target = frame.y.copy()
        target[(split == 0) | (split == f)] ^= 1
        pred, after = mechanism._fit(replace(frame, y=target), split, f, "mechanism", 1)
        np.testing.assert_array_equal(pred, orig)
        assert trace == after


def test_adaptive_regime_and_decomposition():
    rng = np.random.default_rng(3)
    y = rng.integers(0, 2, 12000)
    flags = rng.integers(0, 2, len(y)).astype(bool)
    p = rng.uniform(0.45, 0.55, (len(blend.NAMES), len(y)))
    p[-2] = np.where(flags, y, 1 - y) * 0.8 + 0.1
    p[-1] = 1 - p[-2]
    decision = blend.decide(p, flags, y, np.arange(len(y)) % 3 + 1)
    assert decision["pick"] == "adaptive"
    out, groups = blend.predict(p, flags, decision)
    assert set(groups) == {0, 1, 2, 3}
    s = mechanism._score(y, out, groups)
    assert s["scores"]["selected"] > 0.99
    assert sum(r["p10ErrorMass"] for r in s["attribution"]) == pytest.approx(
        1 - s["scores"]["p10"]
    )
    assert (
        blend.decide(np.full_like(p, 0.4), flags, y, np.arange(len(y)) % 3 + 1)["pick"]
        == "p10"
    )


def _parent(path, frame, snap):
    folder = Path(mechanism.__file__).parent
    files = [
        "deep_models",
        "deep_blend",
        "frontier",
        "frontier_refine",
        "frontier_blend",
        "discovery_analysis",
        "team_study",
        "team_memory",
        "deep",
    ]
    plan = {
        "base": discovery.protocol(frame, snap),
        "version": "attrition-deep-v1",
        "models": list(mechanism.deep_blend.ALL),
        "implementation": {
            k + ".py": frontier.digest(folder / (k + ".py")) for k in files
        },
    }
    groups = [{"seed": s, "pick": "plus_mlp"} for s in mechanism.OLD]
    (path / "seal").mkdir(parents=True)
    write(path / "seal/request.json", {"scope": {"decisions": sha256_hex(groups)}})
    write(
        path / "report.json",
        {
            "scope": "offline",
            "submissions": 0,
            "version": sha256_hex(plan),
            "protocol": plan,
            "development": groups,
        },
    )
    return path / "report.json"


def test_run_audit_and_tamper(tmp_path):
    frame, snap = sample(tmp_path)
    prior = _parent(tmp_path / "p10", frame, snap)
    output = tmp_path / "study"
    with pytest.raises(ValueError, match="摘要"):
        mechanism.run(frame, snap, prior, "wrong", output)
    args = (frame, snap, prior, frontier.digest(prior), output)
    report = mechanism.run(*args, workers=2)
    assert report["submissions"] == 0 and not list(output.rglob("*.csv"))
    assert sum(b["rows"] for b in report["blocks"]) == report["confirmation"]["rows"]
    assert mechanism.run(*args, audit=True)["refitBatches"] == 2
    from core.research.kaggle import mechanism_risk as risk

    first = output / "report.json"
    follow = (*args[:4], first, frontier.digest(first), tmp_path / "follow")
    one = mechanism.partition(frame)
    two = risk.partition(frame, one)
    assert not np.any((one < 0) & (two < 0))
    assert all(
        not np.any((attrition.partition(frame, s) == 0) & (two < 0))
        for s in mechanism.OLD
    )
    result = risk.run(*follow, workers=3)
    assert "risk-p10" in result["confirmation"]["paired"]
    assert risk.run(*follow, audit=True)["refitBatches"] == 2
    with (output / "oof/predictions.npy").open("ab") as file:
        file.write(b"changed")
    with pytest.raises(ValueError, match="已改变"):
        mechanism.run(*args, audit=True)


def test_matched_anchor_and_risk_gate():
    from core.research.kaggle import deep_blend
    from core.research.kaggle import mechanism_risk as risk

    rng = np.random.default_rng(64)
    p = rng.uniform(0.05, 0.95, (len(blend.NAMES), 2000))
    y = rng.integers(0, 2, p.shape[1])
    z, spread = blend._inputs(p)
    rule = blend.learn(z, spread, np.zeros_like(y, dtype=bool), y)
    parent = np.full((len(deep_blend.ALL), len(y)), 0.5)
    for k, values in zip(blend.BASE, p[: len(blend.BASE)], strict=True):
        parent[deep_blend.ALL.index(k)] = values
    expected = deep_blend._learn(deep_blend.logits(parent), y, blend.BASE)
    np.testing.assert_allclose(
        rule["p10"], [expected[k] for k in blend.BASE], atol=1e-10
    )
    for r in rule["local"]:
        if not r["rows"]:
            np.testing.assert_array_equal(r["weights"], rule["static"])
    trained = risk._learn(z, y, rule["static"])
    same = np.tile(np.linspace(-3, 3, 7), (len(z), 1))
    np.testing.assert_allclose(risk._predict(same, trained), 1 / (1 + np.exp(-same[0])))
    assert np.isfinite(risk._predict(z, trained)).all()
