"""A team's historical evidence catalog. This never creates live experiment runs."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core.web.services.research_ledger_projection import resolve_research_ledger_database_path
from core.web.services.research_ledger_service import ResearchLedgerSchemaError


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Label = Annotated[str, Field(min_length=1, max_length=192, pattern=r"^[^/\\:\x00-\x1f]+$")]
RoundId = Annotated[str, Field(pattern=r"^rnd_[0-9a-f]{32}$")]


class FileEntry(_Record):
    name: Label
    kind: Literal["config", "code", "data", "log", "metrics", "checkpoint", "receipt"]
    bytes: int = Field(ge=0, le=2**53 - 1)


class Run(_Record):
    name: Label
    files: list[FileEntry] = Field(max_length=10000)


class Record(_Record):
    number: int = Field(ge=1, le=999999)
    title: str = Field(max_length=140)
    summary: str = Field(max_length=400)
    source: str = Field(max_length=180)
    level: Literal["indexed", "located", "documented", "mention", "missing"]
    roundIds: list[RoundId] = Field(max_length=100)
    runs: int = Field(ge=0)
    files: int = Field(ge=0)
    checkpoints: int = Field(ge=0)
    logs: int = Field(ge=0)


class Catalog(_Record):
    teamId: str
    records: list[Record]


class Details(_Record):
    teamId: str
    number: int
    runs: list[Run] = Field(max_length=1000)


def _path(team_id: str) -> Path:
    return resolve_research_ledger_database_path(team_id).with_name("history.sqlite3")


def _query(team_id: str, number: int | None) -> list[str]:
    path = _path(team_id)
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        return []
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            if number is None:
                rows = db.execute(
                    "SELECT summary FROM history WHERE team=? AND length(summary)<=8192 "
                    "ORDER BY number DESC LIMIT 2000", (team_id,),
                )
            else:
                rows = db.execute(
                    "SELECT details FROM history WHERE team=? AND number=? "
                    "AND length(details)<=4194304 LIMIT 1", (team_id, number),
                )
            return [item[0] for item in rows]
    except sqlite3.Error as error:
        raise ResearchLedgerSchemaError("历史实验索引读取失败") from error


def catalog(team_id: str) -> Catalog:
    try:
        rows = [Record.model_validate_json(raw) for raw in _query(team_id, None)]
        return Catalog(teamId=team_id, records=rows)
    except ValidationError as error:
        raise ResearchLedgerSchemaError("历史目录格式无效") from error


def details(team_id: str, number: int) -> Details:
    raw = _query(team_id, number)
    if not raw:
        return Details(teamId=team_id, number=number, runs=[])
    try:
        item = Details.model_validate_json(raw[0])
    except ValidationError as error:
        raise ResearchLedgerSchemaError("历史批次格式无效") from error
    if item.teamId != team_id or item.number != number:
        raise ResearchLedgerSchemaError("历史批次归属不符")
    return item


def _validated_entry(team_id: str, row: Record, detail: Details) -> tuple[str, str]:
    files = [entry for run in detail.runs for entry in run.files]
    if (
        detail.teamId != team_id or detail.number != row.number
        or row.runs != len(detail.runs) or row.files != len(files)
        or row.logs != sum(entry.kind == "log" for entry in files)
        or row.checkpoints != sum(entry.kind == "checkpoint" for entry in files)
        or (row.level == "indexed") != bool(row.roundIds)
        or (row.level == "located") != (bool(files) and not row.roundIds)
    ):
        raise ValueError("历史批次与汇总不一致")
    body = detail.model_dump_json()
    if len(body.encode()) > 4194304:
        raise ValueError("单轮目录超出上限")
    return row.model_dump_json(), body


def register(team_id: str, records: list[tuple[Record, Details]]) -> None:
    """Internal import only. Validate all rows and conflicts before committing."""
    prepared: dict[int, tuple[Record, Details, str, str]] = {}
    for row, detail in records:
        summary, body = _validated_entry(team_id, row, detail)
        previous = prepared.get(row.number)
        if previous is not None:
            previous_row, previous_detail, _, _ = previous
            if previous_row.source != row.source:
                raise ValueError(
                    f"历史索引来源冲突（批内）：团队 {team_id!r} 第 {row.number} 号记录"
                    f"同时来自来源 {previous_row.source!r} 和 {row.source!r}"
                )
            if previous_row != row or previous_detail != detail:
                raise ValueError(
                    f"历史索引批内冲突：团队 {team_id!r} 第 {row.number} 号记录内容不一致"
                )
            continue
        prepared[row.number] = (row, detail, summary, body)
    path = _path(team_id)
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("索引路径异常")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS history (team TEXT, number INTEGER, "
                   "summary TEXT NOT NULL, details TEXT NOT NULL, PRIMARY KEY(team,number))")
        packed = []
        for number, (row, _, summary, body) in prepared.items():
            existing = db.execute(
                "SELECT summary, details FROM history WHERE team=? AND number=?",
                (team_id, number),
            ).fetchone()
            if existing is None:
                packed.append((team_id, number, summary, body))
                continue
            try:
                current = Record.model_validate_json(existing[0])
            except ValidationError as error:
                raise ValueError(
                    f"历史索引现有记录格式无效：团队 {team_id!r} 第 {number} 号记录"
                ) from error
            if current.source != row.source:
                raise ValueError(
                    f"历史索引来源冲突：团队 {team_id!r} 第 {number} 号记录已由来源 "
                    f"{current.source!r} 登记，拒绝来源 {row.source!r} 覆盖"
                )
            if existing[0] == summary and existing[1] == body:
                continue
            packed.append((team_id, number, summary, body))
        if packed:
            db.executemany(
                "INSERT INTO history VALUES (?,?,?,?) ON CONFLICT(team,number) DO UPDATE "
                "SET summary=excluded.summary,details=excluded.details", packed,
            )
