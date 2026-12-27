"""P9 tests use synthetic examples only."""

import shutil
import sys

import pytest

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux study")

from core.research.kaggle import frontier_search as search


def test_source_is_data_and_duplicates_are_one_vote():
    def doc(ref):
        source = "np.bincount(code); base_margin = train; target_encoding(); pd.read_csv('submission.csv')"
        return search.evidence(
            ref, {"metadata": {"currentVersionNumber": 3}, "blob": {"source": source}}
        )

    record = doc("a/b")
    assert "margin" in record["signals"] and "source" not in record
    assert "margin" not in search.support([record, record])
    assert "margin" not in search.support([record, doc("b/c")])
    with pytest.raises(ValueError):
        doc("../../bin")


from core.research.kaggle import frontier as study9
from core.research.kaggle import frontier_blend as blend
from core.research.kaggle import frontier_models as models
from tests.test_kaggle_discovery import sample


def test_training_target_encoding_excludes_entire_inner_group():
    y = np.array([1, 0, 0, 1, 1, 0, 0, 0, 1, 1], dtype="b")
    # Last code occurs in validation only.
    key = np.array([0, 0, 1, 2, 3, 1, 2, 1, 2, 3, 0, 8])
    inner = np.arange(len(y)) % 5
    x, c = models.encode(key, y, inner)
    y2 = y.copy()
    y2[inner == 0] = 1 - y2[inner == 0]
    x2, _ = models.encode(key, y2, inner)
    assert np.array_equal(x[: len(y)][inner == 0], x2[: len(y)][inner == 0])
    assert x[-1] == 0 and c[-1] == 0 and x[-2] != x2[-2]


def test_simplex_stack_and_bad_weights():
    rng = np.random.default_rng(9)
    y = rng.integers(0, 2, 5000)
    data = rng.uniform(0.35, 0.65, (len(models.NAMES), len(y)))
    data[0] = np.where(y, 0.9, 0.1)
    state = blend.decide(data, y, np.arange(len(y)) % 3 + 1)
    w = list(state["weights"].values())
    assert sum(w) == pytest.approx(1) and min(w) >= 0 and w[0] > 0.95
    assert state["pick"] == "stack" and state["bestSingle"] == models.NAMES[0]
    with pytest.raises(ValueError):
        blend.combine(data, [1, -1] + [0] * (len(models.NAMES) - 2))


def test_source_scope_and_executable_text_ignored():
    rows = [
        {"ref": "bad/../../x"},
        {"ref": "person/stack"},
        {"ref": "person/stack"},
        {"ref": "a/b;cmd"},
    ]
    assert search.shortlist(rows) == ["person/stack"]
    import json

    text = json.dumps(
        {
            "cells": [
                {"cell_type": "markdown", "source": ["base_margin = None"]},
                {"cell_type": "code", "source": ["raise Exception('never execute')"]},
            ]
        }
    )
    meta = search.evidence(
        "a/good", {"metadata": {"currentVersionNumber": 1}, "blob": {"source": text}}
    )
    assert meta["signals"] == []
    with pytest.raises(ValueError):
        search._list("unknown")


def catalog():
    signals = ["hist", "encoding", "margin", "stack", "digits", "frequency", "joint"]
    rows = [
        {"ref": k + "/model", "digest": k * 64, "signals": signals, "version": 1}
        for k in ("a", "b")
    ]
    return {
        "competition": search.ATTRITION,
        "support": search.support(rows),
        "records": rows,
    }


@pytest.mark.skipif(not shutil.which("g++"), reason="Requires native compiler")
def test_isolate_fold_and_holdout_labels_and_thread_count(tmp_path):
    from dataclasses import replace

    frame, _ = sample(tmp_path)
    split = study9.attrition.partition(frame, 137)
    signals = catalog()["support"]
    for f in (0, 1):
        original = study9._fit(frame, split, f, signals, 137, 1)
        y = frame.y.copy()
        mask = (split == f) | (split == 0)
        y[mask] = 1 - y[mask]
        revised = study9._fit(replace(frame, y=y), split, f, signals, 137, 2)
        assert np.array_equal(original, revised)
        assert np.isfinite(original).all()


def synthetic_prior(tmp_path, frame, snapshot):
    from core.infrastructure.canonical_json import sha256_hex
    from core.research.kaggle import study_store

    f = tmp_path / "previous"
    f.mkdir()
    base = study9.discovery.protocol(frame, snapshot)
    prior = {
        "base": base,
        "arms": ["evolved", "classic"],
        "version": "attrition-evolution-v1",
    }
    groups = []
    results = []
    for seed in base["seeds"]:
        split = study9.attrition.partition(frame, seed)
        groups.append({"seed": seed, "split": study9.team_memory.signature(split)})
        path = f / f"confirm-{seed}"
        path.mkdir()
        scores = np.random.default_rng(seed).random((3, (split == 0).sum()))
        results.append({"seed": seed, "sha256": study9.study._save(path, scores)})
    study_store.write(
        f / "seal/request.json", {"scope": {"decisions": sha256_hex(groups)}}
    )
    path = f / "report.json"
    study_store.write(
        path,
        {
            "development": groups,
            "confirmation": results,
            "version": sha256_hex(prior),
            "protocol": prior,
            "scope": "offline",
            "submissions": 0,
        },
    )
    return path


@pytest.mark.skipif(not shutil.which("g++"), reason="Requires native compiler")
def test_pipeline_replay_and_drift(tmp_path):
    frame, snap = sample(tmp_path)
    prior = synthetic_prior(tmp_path, frame, snap)
    out = tmp_path / "new"
    args = (frame, snap, catalog(), prior, study9.digest(prior), out)
    result = study9.run(*args)
    assert result["submissions"] == 0 and len(result["confirmation"]) == 3
    assert all(
        row["scores"]["selected"] == row["scores"][g["pick"]]
        for g, row in zip(result["development"], result["confirmation"], strict=True)
    )
    replay = study9.run(*args, audit=True)
    assert (
        replay["means"] == result["means"]
        and replay["confirmation"]["refitBatches"] == 1
    )
    from core.research.kaggle import frontier_refine as refine

    f = out / "final/report.json"
    inputs = (frame, snap, f, study9.digest(f), tmp_path / "refinement")
    after = refine.run(*inputs)
    assert after["means"]["original"] == result["means"]["selected"]
    assert refine.run(*inputs, audit=True)["refitBatches"] == 4
    for d, c in zip(after["development"], after["confirmation"], strict=True):
        assert (
            c["scores"]["selected"]
            == c["scores"]["expanded" if d["accepted"] else "original"]
        )
        assert len(d["training"]["pairs"]) == 3
        assert len(d["weights"]) == 11
    args[2]["support"].pop("joint")
    with pytest.raises(ValueError):
        study9.run(*args)
    with pytest.raises(ValueError):
        study9.run(frame, snap, catalog(), prior, "bad", out)
    with (out / "final/confirm-all/predictions.npy").open("ab") as f:
        f.write(b"x")
    with pytest.raises(ValueError):
        study9.run(frame, snap, catalog(), prior, study9.digest(prior), out, audit=True)


def test_training_halves_find_injected_interaction():
    from core.research.kaggle import frontier_refine as refine

    rng = np.random.default_rng(250)
    rows = 5000
    x = rng.integers(0, 2, (6, rows + 12))
    raw = dict(zip("abcdef", x, strict=True))
    y = (x[0, :rows] != x[2, :rows]).astype("b")
    z = np.zeros(x.shape[1])
    pred, trace = refine.mine(raw, y, np.arange(rows), z, 21)
    assert trace[0]["pair"] == ["a", "c"]
    assert np.all((pred[:rows] > 0) == y)
    assert len(trace) <= 20
    assert not z.any()


@pytest.mark.skipif(not shutil.which("g++"), reason="Requires native compiler")
def test_refinement_does_not_learn_from_holdout(tmp_path):
    from dataclasses import replace

    from core.research.kaggle import frontier_refine as ref

    frame, _ = sample(tmp_path)
    split = study9.attrition.partition(frame, 139)
    y = frame.y.copy()
    y[split == 0] = 1 - y[split == 0]
    args = (split, 0, 139, catalog()["support"], 1)
    p, a = ref.fit(frame, *args)
    q, b = ref.fit(replace(frame, y=y), *args)
    assert a == b and np.array_equal(p, q)
