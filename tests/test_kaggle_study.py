"""P5. Offline only. No credentials, CLI calls or live data in the suite."""

import json
import sys
from datetime import UTC, datetime

import pytest

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="P5 study uses foreground Linux interval timers"
)

from core.research.kaggle import attrition as data
from core.research.kaggle import (
    competition,
    strategies,
    study,
    study_store,
    study_watch,
)


def fixture(tmp_path):
    rows = ["id,age,monthly_income,work_mode,attrition"]
    for i in range(240):
        rows.append(
            f"{i},{22 + i % 46},{i + 100},{i % 3},{int((i % 46) > 30 or i % 11 == 0)}"
        )
    rows.extend(["240,22,100,0,0", "241,22,100,0,1"])
    path = tmp_path / "train.csv"
    path.write_text("\n".join(rows) + "\n")
    slug = competition.ATTRITION
    snapshot = competition.Snapshot(
        slug=slug,
        url="https://www.kaggle.com/competitions/" + slug,
        observedAt=datetime.now(UTC),
        deadline=None,
        userHasEntered=True,
        numAllowedNow=0,
        dailyLimit=5,
        finalLimit=2,
        files=(competition.DataFile(name="train.csv", size=path.stat().st_size),),
        puzzleNumbers=(),
        pages={
            "rules": "test",
            "evaluation": "ROC curve id,attrition",
            "data-description": "train.csv",
        },
        metricVersion=None,
        metricSha256=None,
        localEvaluator=None,
    )
    return path, snapshot


def test_authority_and_scope(tmp_path):
    path, snap = fixture(tmp_path)
    with pytest.raises(ValueError):
        data.load(path, snap.model_copy(update={"userHasEntered": False}), "official")
    with pytest.raises(ValueError):
        data.load(path, snap, "reference")
    frame = data.load(path, snap, "official")
    assert "id" not in frame.columns and "attrition" not in frame.columns
    assert frame.groups[0] == frame.groups[-1] == frame.groups[-2]
    parts = data.partition(frame, 137)
    assert parts[0] == parts[-1] == parts[-2]
    assert set(parts) == {0, 1, 2, 3}
    assert np.array_equal(parts, data.partition(frame, 137))
    assert not np.array_equal(parts, data.partition(frame, 139))
    path.write_text(path.read_text().replace("0,22,100", "1,22,100", 1))
    with pytest.raises(ValueError):
        data.load(path, snap, "official")


def test_auc():
    y = np.array([0, 1, 0, 1])
    for p, value in [
        ([0, 1, 0, 1], 1),
        ([0, 0, 0, 0], 0.5),
        ([0, 0.5, 0.5, 1], 0.875),
        ([1, 0, 1, 0], 0),
    ]:
        assert data.auc(y, np.array(p)) == value
    for bad in [[1, 0, 2, 0], [0, np.nan, 0.5, 1], [1, 1]]:
        with pytest.raises(ValueError):
            data.auc(y, np.array(bad))
    with pytest.raises(ValueError):
        data.auc(y * 0, y)


def test_oof_blindness(tmp_path):
    frame = data.load(*fixture(tmp_path), "official")
    split = data.partition(frame, 77)
    original = data.predict(frame, split, "linear", confirm=False)
    frame.y[split == 0] ^= 1
    assert np.array_equal(original, data.predict(frame, split, "linear", confirm=False))
    assert len(original) == (split != 0).sum()
    hold = data.predict(frame, split, "linear", confirm=True)
    frame.y[split == 0] ^= 1
    assert np.array_equal(hold, data.predict(frame, split, "linear", confirm=True))
    with pytest.raises(ValueError):
        data.predict(frame, split, "unknown", confirm=True)


def choose(facts):
    assert "confirm" not in json.dumps(facts)
    return strategies.Choice(
        evidence=facts["id"],
        route=next(iter(facts["allowed"])),
        lastScore=facts["history"][-1]["auc"],
        hypothesis="过拟合",
        alternative="欠拟合",
        reason="对照前一轮",
        falsifier="未降低波动",
    ), {"input_tokens": 17, "output_tokens": 5}


def test_paired_runs_are_sealed_and_replayable(tmp_path):
    path, snap = fixture(tmp_path)
    frame = data.load(path, snap, "official")
    target = tmp_path / "results"
    args = (frame, snap, "official", target)

    def blind(facts):
        assert not (target / "seal" / "request.json").exists()
        return choose(facts)

    report = study.run(*args, choose=blind, model="fake")
    assert report["submissions"] == 0 and len(report["results"]) == 9
    assert len(report["pairedAdaptiveMinus"]) == 3
    for row in report["results"]:
        assert row["cost"]["calls"] == 2 and row["cost"]["input_tokens"] == 34
        assert row["cost"]["output_tokens"] == 10
        assert len(row["history"]) == 10 and len(set(row["jobs"])) == 8
        assert row["selectedOOF"] >= row["baseOOF"]
        assert len({r["route"] for r in row["history"]}) == 10
        if row["arm"] == "fixed":
            assert [data.ROUTES[r["route"]][0] for r in row["history"][1:4]] == [
                "linear",
                "curves",
                "bins",
            ]
        if row["arm"] == "single":
            assert {data.ROUTES[r["route"]][0] for r in row["history"][1:4]} == {
                "linear"
            }
    assert report == study.run(
        *args, choose=lambda *_: pytest.fail("duplicated"), model="fake"
    )
    with pytest.raises(ValueError, match="预算"):
        study.run(*args, choose=blind, model="changed")
    assert study_watch.inspect(target)["settled"] == 73
    watch = tmp_path / "watch.json"
    assert study_watch.tick(target, watch)["status"] == "observing"
    next(target.glob("*-fit-0/predictions.npy")).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="产物"):
        study_watch.tick(target, watch)
    assert study_store.read(watch)["status"] == "failed"
    with pytest.raises(ValueError, match="预测"):
        study.run(*args, choose=blind, model="fake")


def test_unknown_does_not_retry(tmp_path):
    j = study_store.Journal(tmp_path, {"test": True})
    with j.open():
        j.bind()
        with pytest.raises(ZeroDivisionError):
            j.step("lost", {}, lambda _: 1 / 0)
        with pytest.raises(RuntimeError, match="冻结"):
            j.step("lost", {}, lambda _: pytest.fail())
        with pytest.raises(ValueError):
            j.step("lost", {"different": True}, lambda _: pytest.fail())


def test_reconcile_receipt_without_reexecution(tmp_path, monkeypatch):
    j = study_store.Journal(tmp_path, {"test": True})
    original = study_store.write

    def crash(path, value):
        if path.name == "settled.json":
            raise InterruptedError
        return original(path, value)

    with j.open():
        j.bind()
        monkeypatch.setattr(study_store, "write", crash)
        with pytest.raises(InterruptedError):
            j.step("once", {}, lambda _: {"a": 1})
        monkeypatch.setattr(study_store, "write", original)
        first = j.step("once", {}, lambda _: pytest.fail())
        settled = tmp_path / "once" / "settled.json"
        proof = settled.read_bytes()
        assert first["value"] == {"a": 1}
        assert (
            first == j.step("once", {}, lambda _: pytest.fail())
            and proof == settled.read_bytes()
        )


def test_stale_and_invalid_choices_fail():
    ev = strategies.evidence(
        "key", "fixed", [{"route": "linear", "auc": 0.51, "outcome": "gain"}]
    )
    proposal, _ = choose(ev)
    for update in [
        {"route": "linear"},
        {"route": "fine"},
        {"evidence": "wrong"},
        {"lastScore": 0.5},
    ]:
        with pytest.raises(ValueError):
            strategies.validate(ev, proposal.model_copy(update=update))
    with pytest.raises(ValueError):
        strategies.evidence("key", "adaptive", ev["history"] * 3)


def test_timer_and_call_budget(tmp_path):
    import time

    with pytest.raises(TimeoutError), study_store.limits(0.02, 2):
        time.sleep(0.5)
    with pytest.raises(TimeoutError), study_store.limits(1, 0):
        pytest.fail()
    runner = study.Arm(
        study_store.Journal(tmp_path, {}), 1, "adaptive", np.array([0, 1])
    )
    runner.cost["calls"] = 2
    with pytest.raises(RuntimeError, match="模型调用"):
        runner.step("decision-4", {}, lambda _: pytest.fail())


def test_watch_does_not_claim_interrupted_observation(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(study_watch, "inspect", lambda _: {"version": "1"})
    time = SimpleNamespace(time=lambda: 100.0)
    monkeypatch.setattr(study_watch, "time", time)
    path = tmp_path / "watch.json"
    assert study_watch.tick(tmp_path, path)["status"] == "observing"
    time.time = lambda: 100.0 + study_watch.DURATION
    assert study_watch.tick(tmp_path, path)["status"] == "interrupted"
    assert study_watch.tick(tmp_path, path)["status"] == "interrupted"


def test_watch_duration_is_measured(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(study_watch, "inspect", lambda _: {"version": "1"})
    time = SimpleNamespace(time=lambda: 100.0)
    monkeypatch.setattr(study_watch, "time", time)
    monkeypatch.setattr(study_watch, "DURATION", 20)
    path = tmp_path / "watch.json"
    assert study_watch.tick(tmp_path, path)["status"] == "observing"
    time.time = lambda: 119.9
    assert study_watch.tick(tmp_path, path)["status"] == "observing"
    time.time = lambda: 120.0
    assert study_watch.tick(tmp_path, path)["status"] == "observed"


def test_link_blocks_before_transfer(tmp_path, monkeypatch):
    from core.research.kaggle import study_link

    _path, snap = fixture(tmp_path)
    monkeypatch.setattr(
        study_link.reader,
        "fetch_snapshot",
        lambda _: snap.model_copy(update={"userHasEntered": False}),
    )
    monkeypatch.setattr(study_link, "download", lambda *_: pytest.fail("no consent"))
    with pytest.raises(PermissionError):
        study_link.prepare(snap.url, tmp_path / "pack")
    with pytest.raises(ValueError):
        study_link.prepare("https://www.kaggle.com/competitions/no", tmp_path / "pack")


def test_link_freezes_snapshot_and_checks_archive(tmp_path, monkeypatch):
    import io
    import zipfile

    from core.research.kaggle import study_link

    path, snap = fixture(tmp_path)

    def archive(name):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(name, path.read_bytes())
        return buf.getvalue()

    def denied(*args):
        pytest.fail("rerun must be local")

    monkeypatch.setattr(study_link.reader, "fetch_snapshot", lambda _: snap)
    monkeypatch.setattr(study_link, "download", lambda: archive("../train.csv"))
    with pytest.raises(ValueError):
        study_link.prepare(snap.url, tmp_path / "bad")
    monkeypatch.setattr(study_link, "download", lambda: archive("train.csv"))
    folder = tmp_path / "pack"
    a, b = study_link.prepare(snap.url, folder)
    assert a.digest == data.load(path, snap, "official").digest and b == snap
    monkeypatch.setattr(study_link.reader, "fetch_snapshot", denied)
    monkeypatch.setattr(study_link, "download", denied)
    assert study_link.prepare(snap.url, folder)[0].digest == a.digest
    (folder / "train.csv").write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        study_link.prepare(snap.url, folder)


def test_reader_checks_account_again_and_only_fetches_training(tmp_path):
    from pathlib import Path
    from types import SimpleNamespace

    from core.research.kaggle import study_download

    path, snap = fixture(tmp_path)
    entry = SimpleNamespace(ref=snap.url, user_has_entered=False)
    calls = []

    def download(slug, name, **kwargs):
        calls.append((slug, name))
        (Path(kwargs["path"]) / name).write_bytes(path.read_bytes())

    api = SimpleNamespace(
        competitions_list=lambda **_: SimpleNamespace(competitions=[entry]),
        competition_download_file=download,
    )
    with pytest.raises(PermissionError):
        study_download.training_file(api)
    assert not calls
    entry.user_has_entered = True
    assert study_download.training_file(api) == path.read_bytes()
    assert calls == [(snap.slug, "train.csv")]


def test_audit_pair_counts_include_ties_without_dense_matrix():
    from core.research.kaggle import study_audit

    y = np.array([0, 1, 0, 1])
    assert study_audit.concordance(y, np.array([0.0, 0.5, 0.5, 1.0])) == 0.875
    assert (
        study_audit.concordance(np.tile(y, 40000), np.tile([0.0, 0.5, 0.5, 1.0], 40000))
        == 0.875
    )
    with pytest.raises(ValueError):
        study_audit.concordance(y, np.array([0.0, 1.0, np.nan, 0.0]))


def test_audit_is_read_only_and_rejects_drift(tmp_path, monkeypatch):
    from core.research.kaggle import study_audit

    path, snap = fixture(tmp_path)
    frame = data.load(path, snap, "official")
    folder = tmp_path / "result"
    report = study.run(frame, snap, "official", folder, choose=choose, model="test")
    frozen = study_watch.inspect(folder)
    original = data.predict
    monkeypatch.setattr(
        study, "run", lambda *_: pytest.fail("must not launch another study")
    )
    result = study_audit.audit(folder, frame, snap, workers=2)
    assert len(result["rows"]) == 9 and result["frozen"] == frozen
    assert {(r["seed"], r["arm"], r["final"]) for r in result["rows"]} == {
        (r["seed"], r["arm"], r["final"]) for r in report["results"]
    }
    assert study_watch.inspect(folder) == frozen
    with pytest.raises(ValueError, match="协议"):
        study_audit.audit(folder, frame, snap.model_copy(update={"numAllowedNow": 2}))
    monkeypatch.setattr(data, "predict", lambda *a, **kw: original(*a, **kw) * 0)
    with pytest.raises(ValueError, match="预测"):
        study_audit.audit(folder, frame, snap)
    monkeypatch.setattr(data, "predict", original)
    row = report["results"][0]
    row["cost"]["input_tokens"] += 1
    study_store.write(folder / "report.json", report)
    with pytest.raises(ValueError, match="成本"):
        study_audit.audit(folder, frame, snap)
    row["cost"]["input_tokens"] -= 1
    row["decisions"][0]["choice"]["route"] = "unknown"
    study_store.write(folder / "report.json", report)
    with pytest.raises(ValueError, match="决策"):
        study_audit.audit(folder, frame, snap)
    row["decisions"][0]["choice"]["route"] = row["history"][2]["route"]
    report["results"][0]["history"][0]["auc"] = 1.0
    study_store.write(folder / "report.json", report)
    with pytest.raises(ValueError, match="得分"):
        study_audit.audit(folder, frame, snap)
