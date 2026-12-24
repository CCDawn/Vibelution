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


def entry(n=13):
    row = history.Record(number=n, title="Probe", level="located", roundIds=[],
                         summary="Observed", source="fixture", runs=1, files=1, checkpoints=0, logs=1)
    detail = history.Details(teamId="alpha", number=n, runs=[
        history.Run(name="sample", files=[history.FileEntry(name="run.log", bytes=128, kind="log")])
    ])
    return row, detail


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
    with pytest.raises(ValueError):
        history.register("alpha", [entry(), (row.model_copy(update={"files": 2}), detail)])
    with pytest.raises(ValueError):
        history.register("other", [entry()])
    with pytest.raises(ValueError):
        history.register("alpha", [entry(), entry()])
    assert not db.exists()
    with pytest.raises(ValidationError):
        history.FileEntry(name="../weights.pt", bytes=1, kind="checkpoint")


def test_mismatched_history_fails_closed(db):
    history.register("alpha", [entry()])
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute("UPDATE history SET details=?", (entry(14)[1].model_dump_json(),))
    with pytest.raises(ResearchLedgerSchemaError):
        history.details("alpha", 13)
