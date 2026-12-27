"""P10 uses synthetic rows and no online operations."""

import sys

import pytest

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux study")
from core.research.kaggle import deep_models as dm


def test_density_rows_normalized_and_zero_context_backs_off():
    # Context 3 is empty in both classes.
    counts = np.array([[[20, 5], [4, 7], [0, 0]], [[2, 8], [7, 1], [0, 0]]])
    marginal, conditional = dm.distributions(counts)
    assert (conditional > 0).all()
    np.testing.assert_allclose(marginal.sum(axis=1), 1)
    np.testing.assert_allclose(conditional.sum(axis=2), 1)
    np.testing.assert_allclose(conditional[:, 2], marginal)
    assert conditional[1, 0, 1] > conditional[0, 0, 1]


@pytest.mark.parametrize("residual", [True, False])
def test_gradients(residual):
    rng = np.random.default_rng(33)
    x = rng.normal(size=(21, 4))
    y = rng.integers(0, 2, len(x))
    params = [
        rng.normal(size=shape) * 0.4
        for shape in ((4, 6), (6,), (6, 3), (3,), (3, 1), (1,))
    ]
    base = rng.normal(size=len(y))

    def loss():
        z = dm._forward(x, params, base, residual)[-1]
        return np.mean(np.logaddexp(0, z) - y * z)

    for p, g in zip(params, dm._gradient(x, y, params, base, residual), strict=True):
        v = rng.normal(size=p.shape)
        p += v * 1e-6
        high = loss()
        p -= v * 2e-6
        low = loss()
        p += v * 1e-6
        assert np.sum(g * v) == pytest.approx((high - low) / 2e-6, abs=1e-7)


def test_likelihood_uses_other_inner_folds_only():
    y = np.arange(40) % 2
    x = np.arange(45) % 3
    parent = np.arange(45) % 4
    inner = np.arange(40) % 5
    before = dm.likelihood(x, parent, y, inner)
    y[inner == 2] = 1 - y[inner == 2]
    after = dm.likelihood(x, parent, y, inner)
    omit = np.flatnonzero(inner == 2)
    assert np.array_equal(before[:, omit], after[:, omit])
    assert not np.array_equal(before[:, 40:], after[:, 40:])


def test_graph_is_a_forest():
    for vertex in dm.PARENTS:
        seen = set()
        while vertex in dm.PARENTS:
            assert vertex not in seen
            seen.add(vertex)
            vertex = dm.PARENTS[vertex]


def test_meta_promotion_and_prior_width():
    from core.research.kaggle import deep_blend as b

    rng = np.random.default_rng(2)
    w = {k: 1 / len(b.BASE) for k in b.BASE}
    folds = np.arange(600) % 3 + 1
    y = rng.integers(0, 2, len(folds))
    m = rng.uniform(0.4, 0.6, (len(b.ALL), len(folds)))
    m[b.ALL.index("mlp")] = np.where(y, 0.9, 0.1)
    z = b.logits(m)
    np.testing.assert_allclose(b._apply(z, w), b._apply(z[: len(b.BASE)], w))
    with pytest.raises(ValueError):
        b._apply(z[: len(b.BASE)], {"mlp": 1})
    d = b.decide(m, y, folds, w)
    assert "refit" in b.predict(m, d)
    assert d["verdict"]["plus_mlp"]["accepted"] and d["pick"] != "p9"
    assert "residual" not in d["weights"]["plus_density"]
    assert "residual" not in d["weights"]["plus_mlp"]
    assert b.decide(np.full_like(m, 0.4), y, folds, w)["pick"] == "p9"


def test_validation_labels_do_not_change_predictions(tmp_path):
    from dataclasses import replace

    from core.research.kaggle import attrition, deep
    from tests.test_kaggle_discovery import sample

    frame, _ = sample(tmp_path)
    split = attrition.partition(frame, 137)
    for fold in [0, 2]:
        y = frame.y.copy()
        change = (split == 0) | (split == fold)
        y[change] = 1 - y[change]
        a = deep._fit(frame, split, fold, 137)
        b = deep._fit(replace(frame, y=y), split, fold, 137)
        assert np.array_equal(a, b) and a.shape == (5, int((split == fold).sum()))
        assert np.isfinite(a).all()


def test_complete_replay_and_tamper(tmp_path):
    import shutil

    if not shutil.which("g++"):
        pytest.skip("Generating a P9 fixture requires the P9 compiler")
    from core.research.kaggle import deep, frontier
    from core.research.kaggle import frontier_refine as ref
    from tests.test_kaggle_discovery import sample
    from tests.test_kaggle_frontier import catalog, synthetic_prior

    frame, snap = sample(tmp_path)
    p8 = synthetic_prior(tmp_path, frame, snap)
    p9 = tmp_path / "p9"
    frontier.run(frame, snap, catalog(), p8, frontier.digest(p8), p9 / "study")
    first = p9 / "study/final/report.json"
    prev = ref.run(frame, snap, first, frontier.digest(first), p9 / "refinement")
    out = tmp_path / "deep" / "study"
    pin = frontier.digest(p9 / "refinement/report.json")
    args = (frame, snap, p9, pin, out)
    with pytest.raises(ValueError):
        deep.run(frame, snap, p9, "broken", out)
    result = deep.run(*args)
    assert result["means"]["p9"] == prev["means"]["selected"]
    assert result["submissions"] == 0
    for d, c in zip(result["development"], result["confirmation"], strict=True):
        assert c["scores"]["selected"] == c["scores"][d["pick"]]
    proof = deep.run(*args, audit=True)
    assert result["means"] == proof["means"]
    assert proof["confirmation"]["refitBatches"] == 1
    assert all(g["refitBatches"] == 1 for g in proof["development"])
    from core.research.kaggle import deep_density

    dargs = (
        frame,
        snap,
        p9,
        out.parent,
        frontier.digest(out / "final/report.json"),
        tmp_path / "copula",
    )
    density = deep_density.run(*dargs)
    for k in ["independent", "conditional"]:
        assert density["means"][k] == result["means"][k]
    assert density["means"]["p10"] == result["means"]["selected"]
    assert deep_density.run(*dargs, audit=True)["refitBatches"] == 4
    with (out / "137/oof/predictions.npy").open("ab") as f:
        f.write(b"changed")
    with pytest.raises(ValueError):
        deep.run(*args, audit=True)


def test_copula_generalization_and_single_dimension():
    from core.research.kaggle.deep_density import correction

    rng = np.random.default_rng(333)
    x = rng.normal(size=1000)
    fit = np.stack([x, x + rng.normal(size=len(x)) * 0.1], axis=1)
    points = np.array([[1.0, 1.0], [1.0, -1.0]])
    assert correction(fit, points)[0] > correction(fit, points)[1]
    assert np.all(correction(fit[:, :1], points[:, :1]) == 0)
