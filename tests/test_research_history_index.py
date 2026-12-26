import sqlite3
from contextlib import closing

import pytest
from pydantic import ValidationError

from core.web.services import research_history_index as history
from core.web.services.research_ledger_service import ResearchLedgerSchemaError


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    monkeypatch.setattr(history, "_path", lambda team: path)
    return path


def entry(
    n=13,
    *,
    team="alpha",
    source="fixture",
    title="Probe",
    summary="Observed",
):
    row = history.Record(
        number=n, title=title, level="located", roundIds=[], summary=summary,
        source=source, runs=1, files=1, checkpoints=0, logs=1,
    )
    detail = history.Details(teamId=team, number=n, runs=[
        history.Run(name="sample", files=[
            history.FileEntry(name="run.log", bytes=128, kind="log")
        ])
    ])
    return row, detail


def stored_row(db, number=13, team="alpha"):
    with closing(sqlite3.connect(db)) as connection:
        return connection.execute(
            "SELECT summary, details FROM history WHERE team=? AND number=?",
            (team, number),
        ).fetchone()


def test_history_read_only_missing_and_scoped(db):
    assert history.catalog("alpha").records == []
    assert not db.exists()
    history.register("alpha", [entry(), entry(19)])
    history.register("alpha", [entry()])
    assert [item.number for item in history.catalog("alpha").records] == [19, 13]
    assert not history.catalog("other").records
    assert not history.details("other", 13).runs
    assert history.details("alpha", 13) == entry()[1]
    assert "run.log" not in history.catalog("alpha").model_dump_json()


def test_batch_validation_before_write(db):
    row, detail = entry(4)
    with pytest.raises(ValueError, match="历史批次与汇总不一致"):
        history.register("alpha", [entry(), (row.model_copy(update={"files": 2}), detail)])
    with pytest.raises(ValueError, match="历史批次与汇总不一致"):
        history.register("other", [entry()])
    base_row, base_detail = entry()
    with pytest.raises(ValueError, match="批内冲突"):
        history.register("alpha", [
            (base_row, base_detail),
            (base_row.model_copy(update={"title": "Changed"}), base_detail),
        ])
    with pytest.raises(ValueError, match="来源冲突"):
        history.register("alpha", [entry(), entry(source="other")])
    assert not db.exists()
    with pytest.raises(ValidationError):
        history.FileEntry(name="../weights.pt", bytes=1, kind="checkpoint")


def test_duplicate_batch_is_idempotent(db):
    history.register("alpha", [entry(), entry()])
    assert history.catalog("alpha").records == [entry()[0]]
    assert history.details("alpha", 13) == entry()[1]


def test_same_source_update_and_repeat_are_idempotent(db):
    row, detail = entry(source="archive-a")
    history.register("alpha", [(row, detail)])
    before = stored_row(db)
    history.register("alpha", [(row, detail)])
    assert stored_row(db) == before

    updated_row = row.model_copy(update={"title": "Updated", "summary": "Revised"})
    updated_detail = detail.model_copy(update={"runs": [
        history.Run(name="sample", files=[
            history.FileEntry(name="run.log", bytes=256, kind="log")
        ])
    ]})
    history.register("alpha", [(updated_row, updated_detail)])
    assert history.catalog("alpha").records == [updated_row]
    assert history.details("alpha", 13) == updated_detail


def test_different_source_conflict_preserves_original(db):
    original_row, original_detail = entry(source="archive-a")
    history.register("alpha", [(original_row, original_detail)])
    before = stored_row(db)
    replacement_row, replacement_detail = entry(
        source="archive-b", title="Replacement", summary="Different"
    )
    with pytest.raises(ValueError, match=r"历史索引来源冲突.*alpha.*13.*archive-a.*archive-b"):
        history.register("alpha", [(replacement_row, replacement_detail)])
    assert stored_row(db) == before
    assert history.catalog("alpha").records == [original_row]
    assert history.details("alpha", 13) == original_detail

    provenance_row, provenance_detail = entry(source="archive-b")
    with pytest.raises(ValueError, match="历史索引来源冲突"):
        history.register("alpha", [(provenance_row, provenance_detail)])
    assert stored_row(db) == before


def test_same_number_is_independent_across_teams(db):
    alpha = entry(source="archive-a")
    beta = entry(team="beta", source="archive-b", summary="Beta observed")
    history.register("alpha", [alpha])
    history.register("beta", [beta])
    assert history.catalog("alpha").records == [alpha[0]]
    assert history.catalog("beta").records == [beta[0]]
    assert history.details("beta", 13) == beta[1]


def test_conflicting_batch_is_atomic(db):
    row13, detail13 = entry(source="archive-a")
    row14, detail14 = entry(14, source="archive-a")
    history.register("alpha", [(row13, detail13), (row14, detail14)])
    before13 = stored_row(db, 13)
    before14 = stored_row(db, 14)
    updated13 = row13.model_copy(update={"title": "Updated"})
    conflict14 = row14.model_copy(update={"source": "archive-b"})
    with pytest.raises(ValueError, match="来源冲突"):
        history.register("alpha", [
            (updated13, detail13),
            (conflict14, detail14),
            entry(15, source="archive-a"),
        ])
    assert stored_row(db, 13) == before13
    assert stored_row(db, 14) == before14
    assert stored_row(db, 15) is None
    assert [record.number for record in history.catalog("alpha").records] == [14, 13]


def test_mismatched_history_fails_closed(db):
    history.register("alpha", [entry()])
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute("UPDATE history SET details=?", (entry(14)[1].model_dump_json(),))
    with pytest.raises(ResearchLedgerSchemaError):
        history.details("alpha", 13)
