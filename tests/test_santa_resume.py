"""Formal results stay independent of rolling memory and blind controls."""

import os
from types import SimpleNamespace

from core.research.kaggle import santa, santa_cpp, santa_trials, study_store
from core.research.kaggle.channels import digest
from core.web.services.team_workflow.kaggle import (
    santa_recall,
    santa_research,
    santa_resume,
)
from tests.test_santa_authored import synthetic


def test_regular_result_outlives_recent_memory(tmp_path, monkeypatch):
    puzzles, winner = synthetic()
    cells = santa_cpp.programs(winner)
    cells[1] = '[["+",0,1,2],["*",0,1,3],["+",0,1,2]]'
    initial = santa_cpp.csv_bytes(cells)
    best, stats = santa_trials.compare(puzzles, initial, {"A": winner})
    ident = {
        "scope": {"teamId": "team"},
        "owner": "local",
        "snapshotId": "snapshot",
        "sourceId": "archive",
        "evaluator": santa.EVALUATOR,
    }
    recipe = {"radices": [2], "order": "asc", "reuse": True}
    files = {
        "puzzles.csv": puzzles,
        "best-0.csv": initial,
        "A-1.csv": winner,
        "best-1.csv": best,
    }

    def save(n, blind):
        folder = tmp_path / f"{n:032x}"
        folder.mkdir()
        view = santa_research.Status(
            source="dataset", runId=folder.name, status="completed", best=2000, round=1
        )
        record = {
            **ident,
            "view": view.model_dump(),
            "artifacts": {k: digest(v) for k, v in files.items()},
            "history": [{**stats, "round": 1, "verdict": "A", "plans": {"A": recipe}}],
        }
        if blind:
            record["director"] = {"blind": {"ids": [1, 2]}}
        for k, v in files.items():
            (folder / k).write_bytes(v)
        study_store.write(folder / "run.json", record)
        os.utime(folder, (n, n))
        return folder, record

    original, base = save(1, False)
    for i in range(2, 16):
        _, recent = save(i, True)
    study_store.write(tmp_path / "current.json", recent)
    monkeypatch.setattr(
        santa_research,
        "require_server_operator",
        lambda: SimpleNamespace(operator_id="local"),
    )
    scope = SimpleNamespace(model_dump=lambda: ident["scope"])
    current = santa_research._current(
        tmp_path, scope, SimpleNamespace(snapshotId="snapshot")
    )
    assert current.blindRows == 2 and current.formalBest == 2000
    assert (
        santa_research._current(
            tmp_path, scope, SimpleNamespace(snapshotId="other")
        ).formalBest
        is None
    )
    run = SimpleNamespace(
        home=tmp_path,
        folder=tmp_path / "next",
        record=ident.copy(),
        view=SimpleNamespace(source="dataset", roundLimit=3),
        check=lambda: None,
    )
    result = santa_recall.recall(run, puzzles, initial, 2001)
    assert santa.evaluate(puzzles, result).score == 2000
    assert run.record["resumedFrom"] == original.name and not run.record["recall"]
    for key in ident:
        assert (
            santa_resume.best(tmp_path, {**ident, key: "wrong"}, digest(puzzles))
            is None
        )
    assert santa_resume.best(tmp_path, ident, "wrong") is None
    for status in ("stopped", "failed", "running"):
        study_store.write(
            original / "run.json", {**base, "view": {**base["view"], "status": status}}
        )
        assert santa_resume.best(tmp_path, ident, digest(puzzles)) is None
    study_store.write(original / "run.json", base)
    assert santa_resume.best(tmp_path, ident, digest(puzzles))[0] == 2000
    (original / "best-1.csv").write_bytes(initial)
    assert santa_resume.best(tmp_path, ident, digest(puzzles)) is None
    assert santa_recall.recall(run, puzzles, initial, 2001) == initial
