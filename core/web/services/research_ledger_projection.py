"""Read-only projection of the real R3 research ledger for the live team view.

The projection reads the same team-scoped SQLite ledger produced by the R1/R3
research services. It never initializes storage, never writes, and only exposes
bounded identifiers, titles, statuses, stage actors and review summaries.
Raw experiment specs, artifact references, event payloads and credentials are not selected.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from core.infrastructure.developer_sandbox import formal_workspace_path
from core.web.services import research_r3_runtime
from core.web.services.research_ledger_service import (
    _FINAL_DECISIONS,
    _REVIEW_VERDICTS,
    ResearchLedgerSchemaError,
    Role,
)
from core.web.services.research_ledger_service import (
    SCHEMA_VERSION as LEDGER_SCHEMA_VERSION,
)
from core.web.services.team_workflow.storage_ids import safe_storage_component

MAX_PROJECTS = 100
MAX_ROUNDS_PER_PROJECT = 100
MAX_EXPERIMENTS_PER_ROUND = 200
MAX_TOTAL_ROUNDS = 1_000
MAX_TOTAL_EXPERIMENTS = 3_000

MAX_ID_CHARS = 128
MAX_TITLE_CHARS = 300
MAX_OBJECTIVE_CHARS = 4_000
MAX_REVIEW_SUMMARY_CHARS = 4_000
MAX_STATUS_CHARS = 64
MAX_TIMESTAMP_CHARS = 64

MAX_AUTOMATION_BYTES = 8 * 1024
_AUTOMATION_FILENAME = "automation.json"
_AUTOMATION_FIELDS = frozenset(
    {
        "teamId",
        "roundId",
        "stage",
        "updatedAt",
        "knowledgeId",
        "nextRoundId",
        "completedLanes",
        "totalLanes",
    }
)
_AUTOMATION_STAGES = frozenset(
    {
        "collecting",
        "verified",
        "reviewing",
        "review_ready",
        "recorded",
        "drafted",
        "blocked",
    }
)
_AUTOMATION_KNOWLEDGE_PATTERN = re.compile(r"kitem-[0-9a-f]{12}")
_UTC_TIMESTAMP_PATTERN = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})"
    r"(?:\.(\d{1,9}))?(?:Z|\+00:00)$"
)

_LEDGER_TABLES = frozenset(
    {
        "research_projects",
        "research_rounds",
        "experiment_specs",
        "ledger_events",
        "outbox_messages",
        "idempotency_records",
    }
)
_BUSY_TIMEOUT_SECONDS = 1.0

_EXPERIMENT_ACTOR_COLUMNS = (
    ("proposed", "proposed_by", "proposed_role", "proposed_at"),
    ("approved", "approved_by", "approved_role", "approved_at"),
    ("executed", "executed_by", "executed_role", "started_at"),
    ("submitted", "submitted_by", "submitted_role", "submitted_at"),
    ("reviewed", "reviewed_by", "reviewed_role", "reviewed_at"),
    ("decided", "decided_by", "decided_role", "decided_at"),
)
_ACTOR_ROLES = frozenset(role.value for role in Role)


def resolve_research_ledger_database_path(
    team_id: str, *, config: Any | None = None
) -> Path:
    """Resolve the real R3 ledger path without creating any directories."""

    normalized_team = str(team_id or "").strip()
    if not normalized_team:
        raise ValueError("team_id 不能为空")
    selected = (
        config
        if config is not None
        else research_r3_runtime.load_research_r3_runtime_config()
    )
    team_component = safe_storage_component(normalized_team, fallback="team")
    return research_teams_root(selected) / team_component / "research_r3" / "ledger.sqlite3"


def research_teams_root(selected: Any) -> Path:
    """Resolve the same team namespace for workflow and lifecycle reads."""
    project_root = Path(research_r3_runtime.PROJECT_ROOT).resolve()
    raw_data_dir = str(getattr(selected, "data_dir", "") or "").strip()
    if raw_data_dir:
        data_base = Path(raw_data_dir).expanduser()
        if not data_base.is_absolute():
            data_base = formal_workspace_path(project_root) / data_base
        data_base = data_base.resolve(strict=False)
    else:
        data_base = formal_workspace_path(project_root).resolve(strict=False)
    return data_base / "teams"


def resolve_r4_enabled(team_id: str, research_r4: Any | None) -> bool:
    """Report R4 availability from this process's runtime and team whitelist."""

    if research_r4 is None:
        return False
    config = getattr(research_r4, "config", None)
    if config is None or not bool(getattr(config, "enabled", False)):
        return False
    team_ids = getattr(config, "team_ids", None) or ()
    if isinstance(team_ids, (str, bytes)):
        return False
    try:
        return str(team_id or "").strip() in team_ids
    except TypeError:
        return False


def _text(value: Any, *, limit: int) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        return ""
    text = value if isinstance(value, str) else str(value)
    return text[:limit] if len(text) > limit else text


def _ledger_file_ready(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate automation key")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("invalid automation constant")


def _valid_utc_timestamp(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    match = _UTC_TIMESTAMP_PATTERN.fullmatch(value)
    if match is None:
        return None
    try:
        datetime(
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)),
            int(match.group(5)),
            int(match.group(6)),
            int(((match.group(7) or "") + "000000")[:6]),
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None
    return value


def _load_automation_payload(path: Path) -> dict[str, Any] | None:
    try:
        path_info = path.lstat()
    except OSError:
        return None
    if (
        not stat.S_ISREG(path_info.st_mode)
        or path_info.st_size > MAX_AUTOMATION_BYTES
    ):
        return None
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        handle = os.fdopen(descriptor, "rb")
    except OSError:
        os.close(descriptor)
        return None
    try:
        with handle:
            opened = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_size > MAX_AUTOMATION_BYTES
            ):
                return None
            raw = handle.read(MAX_AUTOMATION_BYTES + 1)
    except OSError:
        return None
    if not raw or len(raw) > MAX_AUTOMATION_BYTES:
        return None
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None
    if not isinstance(payload, dict) or set(payload) != _AUTOMATION_FIELDS:
        return None
    return payload


def _read_automation(
    connection: sqlite3.Connection, team_id: str, database_path: Path
) -> dict[str, Any] | None:
    payload = _load_automation_payload(
        database_path.parent / _AUTOMATION_FILENAME
    )
    if payload is None:
        return None
    if not isinstance(payload["teamId"], str) or payload["teamId"] != team_id:
        return None
    stage = payload["stage"]
    if not isinstance(stage, str) or stage not in _AUTOMATION_STAGES:
        return None
    updated_at = _valid_utc_timestamp(payload["updatedAt"])
    if updated_at is None:
        return None
    knowledge_id = payload["knowledgeId"]
    if not isinstance(knowledge_id, str) or not (
        knowledge_id == ""
        or _AUTOMATION_KNOWLEDGE_PATTERN.fullmatch(knowledge_id) is not None
    ):
        return None
    round_id = payload["roundId"]
    next_round_id = payload["nextRoundId"]
    if (
        not isinstance(round_id, str)
        or not round_id
        or len(round_id) > MAX_ID_CHARS
        or not isinstance(next_round_id, str)
        or len(next_round_id) > MAX_ID_CHARS
    ):
        return None
    completed_lanes = payload["completedLanes"]
    total_lanes = payload["totalLanes"]
    if type(completed_lanes) is not int or type(total_lanes) is not int:
        return None
    if not (0 <= completed_lanes <= total_lanes <= 128):
        return None
    rows = connection.execute(
        "SELECT id, project_id FROM research_rounds "
        "WHERE team_id=? AND (id=? OR id=?)",
        (team_id, round_id, next_round_id or round_id),
    ).fetchall()
    round_projects = {
        row[0]: _text(row[1], limit=MAX_ID_CHARS)
        for row in rows
        if isinstance(row[0], str)
    }
    if round_id not in round_projects:
        return None
    if (
        next_round_id
        and round_projects.get(next_round_id) != round_projects[round_id]
    ):
        return None
    return {
        "teamId": team_id,
        "roundId": round_id,
        "stage": stage,
        "updatedAt": updated_at,
        "knowledgeId": knowledge_id,
        "nextRoundId": next_round_id,
        "completedLanes": completed_lanes,
        "totalLanes": total_lanes,
    }


def _open_readonly_snapshot(path: Path, *, timeout: float = _BUSY_TIMEOUT_SECONDS) -> sqlite3.Connection:
    uri_path = quote(path.resolve().as_posix(), safe="/:")
    connection = sqlite3.connect(
        f"file:{uri_path}?mode=ro",
        uri=True,
        timeout=timeout,
        isolation_level=None,
    )
    connection.row_factory = sqlite3.Row
    try:
        connection.execute(
            f"PRAGMA busy_timeout={int(timeout * 1000)}"
        )
        connection.execute("PRAGMA query_only=ON")
    except BaseException:
        connection.close()
        raise
    return connection


def _verify_schema(connection: sqlite3.Connection) -> None:
    row = connection.execute("PRAGMA user_version").fetchone()
    if row is None or int(row[0]) != LEDGER_SCHEMA_VERSION:
        raise ResearchLedgerSchemaError("科研账本数据库模式版本不受支持")
    tables = {
        str(item[0])
        for item in connection.execute(
            "SELECT name FROM sqlite_schema "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    if not _LEDGER_TABLES.issubset(tables):
        raise ResearchLedgerSchemaError("科研账本数据库缺少必要的表")


def _load_projects(
    connection: sqlite3.Connection, team_id: str
) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT id, title FROM research_projects "
        "WHERE team_id=? ORDER BY updated_at DESC, rowid DESC LIMIT ?",
        (team_id, MAX_PROJECTS),
    ).fetchall()
    projects: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        project_id = _text(row["id"], limit=MAX_ID_CHARS)
        if not project_id or project_id in seen:
            continue
        seen.add(project_id)
        projects.append(
            {
                "projectId": project_id,
                "title": _text(row["title"], limit=MAX_TITLE_CHARS),
                "rounds": [],
            }
        )
    return projects


def _load_rounds(
    connection: sqlite3.Connection,
    team_id: str,
    projects_by_id: dict[str, dict[str, Any]],
) -> dict[str, tuple[str, dict[str, Any]]]:
    rows = connection.execute(
        "SELECT project_id, id, title, objective, status, updated_at "
        "FROM research_rounds WHERE team_id=? "
        "ORDER BY updated_at DESC, rowid DESC LIMIT ?",
        (team_id, MAX_TOTAL_ROUNDS),
    ).fetchall()
    rounds_by_id: dict[str, tuple[str, dict[str, Any]]] = {}
    counts: dict[str, int] = {}
    for row in rows:
        project_id = _text(row["project_id"], limit=MAX_ID_CHARS)
        project = projects_by_id.get(project_id)
        if project is None or counts.get(project_id, 0) >= MAX_ROUNDS_PER_PROJECT:
            continue
        round_id = _text(row["id"], limit=MAX_ID_CHARS)
        if not round_id or round_id in rounds_by_id:
            continue
        entry = {
            "roundId": round_id,
            "title": _text(row["title"], limit=MAX_TITLE_CHARS),
            "objective": _text(row["objective"], limit=MAX_OBJECTIVE_CHARS),
            "status": _text(row["status"], limit=MAX_STATUS_CHARS),
            "updatedAt": _text(row["updated_at"], limit=MAX_TIMESTAMP_CHARS),
            "experiments": [],
        }
        project["rounds"].append(entry)
        rounds_by_id[round_id] = (project_id, entry)
        counts[project_id] = counts.get(project_id, 0) + 1
    return rounds_by_id


def _experiment_actors(
    row: sqlite3.Row, stages: list[tuple[str, str, str, str]]
) -> list[dict[str, str]]:
    actors: list[dict[str, str]] = []
    for stage, actor_column, role_column, time_column in stages:
        actor_id = row[actor_column]
        role = row[role_column]
        at = _valid_utc_timestamp(row[time_column])
        if (
            isinstance(actor_id, str)
            and 0 < len(actor_id) <= MAX_ID_CHARS
            and actor_id == actor_id.strip()
            and role in _ACTOR_ROLES
            and at is not None
        ):
            actors.append({"stage": stage, "actorId": actor_id, "role": role, "at": at})
    return actors


def _load_experiments(
    connection: sqlite3.Connection,
    team_id: str,
    rounds_by_id: dict[str, tuple[str, dict[str, Any]]],
) -> None:
    # Older ledgers may lack some evidence columns. Only select complete actor
    # triplets and known result columns from the fixed allowlist.
    columns = {
        row["name"]
        for row in connection.execute(
            "SELECT name FROM pragma_table_info('experiment_specs')"
        )
    }
    stages = [
        (stage, actor, role, at)
        for stage, actor, role, at in _EXPERIMENT_ACTOR_COLUMNS
        if {actor, role, at} <= columns
    ]
    fields = ["project_id", "round_id", "id", "title", "status", "review_summary"]
    for _, actor, role, at in stages:
        fields.extend((actor, role, at))
    fields.extend(field for field in ("review_verdict", "decision") if field in columns)
    rows = connection.execute(
        f"SELECT {', '.join(fields)} FROM experiment_specs WHERE team_id=? "
        "ORDER BY updated_at DESC, rowid DESC LIMIT ?",
        (team_id, MAX_TOTAL_EXPERIMENTS),
    ).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        round_id = _text(row["round_id"], limit=MAX_ID_CHARS)
        owner = rounds_by_id.get(round_id)
        if owner is None:
            continue
        project_id, round_entry = owner
        if _text(row["project_id"], limit=MAX_ID_CHARS) != project_id:
            continue
        if counts.get(round_id, 0) >= MAX_EXPERIMENTS_PER_ROUND:
            continue
        experiment_id = _text(row["id"], limit=MAX_ID_CHARS)
        if not experiment_id:
            continue
        verdict = row["review_verdict"] if "review_verdict" in columns else None
        decision = row["decision"] if "decision" in columns else None
        round_entry["experiments"].append(
            {
                "experimentId": experiment_id,
                "title": _text(row["title"], limit=MAX_TITLE_CHARS),
                "status": _text(row["status"], limit=MAX_STATUS_CHARS),
                "actors": _experiment_actors(row, stages),
                "reviewVerdict": verdict if verdict in _REVIEW_VERDICTS else None,
                "decision": decision if decision in _FINAL_DECISIONS else None,
                "reviewSummary": _text(
                    row["review_summary"], limit=MAX_REVIEW_SUMMARY_CHARS
                ),
            }
        )
        counts[round_id] = counts.get(round_id, 0) + 1


def _read_snapshot(
    team_id: str, r4_enabled: bool, database_path: Path
) -> dict[str, Any]:
    automation: dict[str, Any] | None = None
    connection = _open_readonly_snapshot(database_path)
    try:
        connection.execute("BEGIN")
        try:
            _verify_schema(connection)
            projects = _load_projects(connection, team_id)
            projects_by_id = {
                project["projectId"]: project for project in projects
            }
            rounds_by_id = _load_rounds(connection, team_id, projects_by_id)
            _load_experiments(connection, team_id, rounds_by_id)
            automation = _read_automation(connection, team_id, database_path)
        finally:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
    finally:
        connection.close()
    result: dict[str, Any] = {
        "teamId": team_id,
        "r4Enabled": r4_enabled,
        "projects": projects,
    }
    if automation is not None:
        result["automation"] = automation
    return result


def read_research_workflow(
    team_id: str,
    *,
    research_r4: Any | None = None,
    config: Any | None = None,
) -> dict[str, Any]:
    """Return the bounded live workflow tree for one confirmed team."""

    normalized_team = str(team_id or "").strip()
    if not normalized_team:
        raise ValueError("team_id 不能为空")
    r4_enabled = resolve_r4_enabled(normalized_team, research_r4)
    empty = {"teamId": normalized_team, "r4Enabled": r4_enabled, "projects": []}
    database_path = resolve_research_ledger_database_path(
        normalized_team, config=config
    )
    try:
        if not _ledger_file_ready(database_path):
            return empty
        return _read_snapshot(normalized_team, r4_enabled, database_path)
    except sqlite3.OperationalError as error:
        if not _ledger_file_ready(database_path):
            return empty
        raise ResearchLedgerSchemaError("科研账本只读快照不可用") from error
    except sqlite3.DatabaseError as error:
        raise ResearchLedgerSchemaError("科研账本只读快照不可用") from error
