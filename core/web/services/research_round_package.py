"""Read-only experiment package index for a team-scoped R3 round.

The package file is a bounded metadata sidecar beside the real research
ledger. It contains no artifact contents, log bodies, raw experiment inputs,
or filesystem paths. Every listed experiment is verified against the team's
read-only ledger snapshot before the index is returned.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from pathlib import Path
from typing import Any

from core.web.services import research_ledger_projection
from core.web.services.research_ledger_service import (
    ResearchLedgerNotFoundError,
    ResearchLedgerSchemaError,
)

MAX_PACKAGE_BYTES = 128 * 1024
MAX_NAME_CHARS = 128
PACKAGE_DIRECTORY = "iteration-packages"
SAFE_NOT_FOUND_DETAIL = "实验包不存在或尚未入库"

_SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SAFE_NAME_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_-]*([.][A-Za-z0-9_-]+)*$"
)
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

_PACKAGE_KEYS = frozenset({"teamId", "roundId", "experiments"})
_EXPERIMENT_KEYS = frozenset({"experimentId", "mode", "entries"})
_ENTRY_KEYS = frozenset({"kind", "name", "sha256", "bytes", "storage"})
_MODES = frozenset({"training", "evaluation"})
_KINDS = frozenset(
    {"config", "code", "data", "log", "metrics", "checkpoint", "receipt"}
)
_STORAGES = frozenset({"local", "reference"})


class ResearchRoundPackageNotFoundError(ResearchLedgerNotFoundError):
    """The package is missing, invalid, unsafe, or not owned by the ledger."""

    def __init__(self) -> None:
        super().__init__(SAFE_NOT_FOUND_DETAIL)


def _not_found() -> ResearchRoundPackageNotFoundError:
    return ResearchRoundPackageNotFoundError()


def _normalize_team_id(team_id: Any) -> str:
    if not isinstance(team_id, str):
        raise _not_found()
    normalized = team_id.strip()
    if (
        not normalized
        or len(normalized) > 256
        or any(ord(character) < 32 for character in normalized)
    ):
        raise _not_found()
    return normalized


def _normalize_round_id(round_id: Any) -> str:
    if not isinstance(round_id, str):
        raise _not_found()
    normalized = round_id.strip()
    if _SAFE_ID_PATTERN.fullmatch(normalized) is None:
        raise _not_found()
    return normalized


def _is_junction(path: Path) -> bool:
    checker = getattr(path, "is_junction", None)
    if checker is None:
        return False
    try:
        return bool(checker())
    except OSError:
        return True


def _require_safe_directory(path: Path) -> None:
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISDIR(info.st_mode)
        or _is_junction(path)
    ):
        raise _not_found()


def _require_safe_ledger(database_path: Path) -> None:
    """Reject linked ledger paths without creating or opening storage."""

    _require_safe_directory(database_path.parent.parent)
    _require_safe_directory(database_path.parent)
    info = database_path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_size <= 0
        or _is_junction(database_path)
    ):
        raise _not_found()
    if not research_ledger_projection._ledger_file_ready(database_path):
        raise _not_found()


def _resolve_package_path(database_path: Path, round_id: str) -> Path:
    ledger_directory = database_path.parent
    iteration_directory = ledger_directory / PACKAGE_DIRECTORY
    _require_safe_directory(iteration_directory)
    package_path = iteration_directory / f"{round_id}.json"
    info = package_path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_size > MAX_PACKAGE_BYTES
        or _is_junction(package_path)
    ):
        raise _not_found()

    resolved_ledger_directory = ledger_directory.resolve(strict=True)
    resolved_iteration_directory = iteration_directory.resolve(strict=True)
    resolved_package_path = package_path.resolve(strict=True)
    if (
        resolved_iteration_directory.name != PACKAGE_DIRECTORY
        or resolved_iteration_directory.parent != resolved_ledger_directory
    ):
        raise _not_found()
    if (
        resolved_package_path.name != package_path.name
        or resolved_package_path.parent != resolved_iteration_directory
    ):
        raise _not_found()
    return package_path


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate package key")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("invalid package constant")


def _load_package_payload(path: Path) -> Any:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = os.open(path, flags)
    try:
        handle = os.fdopen(descriptor, "rb")
    except OSError:
        os.close(descriptor)
        raise
    with handle:
        opened = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_size <= 0
            or opened.st_size > MAX_PACKAGE_BYTES
        ):
            raise _not_found()
        raw = handle.read(MAX_PACKAGE_BYTES + 1)
    if len(raw) != opened.st_size or len(raw) > MAX_PACKAGE_BYTES:
        raise _not_found()
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_reject_duplicate_json_keys,
        parse_constant=_reject_json_constant,
    )


def _valid_experiment_id(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 128


def _valid_name(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= MAX_NAME_CHARS
        and _SAFE_NAME_PATTERN.fullmatch(value) is not None
    )


def _validate_entry(raw: Any) -> dict[str, Any]:
    if type(raw) is not dict or set(raw) != _ENTRY_KEYS:
        raise _not_found()
    kind = raw["kind"]
    name = raw["name"]
    sha256 = raw["sha256"]
    size_bytes = raw["bytes"]
    storage = raw["storage"]
    if not isinstance(kind, str) or kind not in _KINDS:
        raise _not_found()
    if not _valid_name(name):
        raise _not_found()
    if not isinstance(sha256, str) or _SHA256_PATTERN.fullmatch(sha256) is None:
        raise _not_found()
    if size_bytes is not None and (
        type(size_bytes) is not int or size_bytes < 0
    ):
        raise _not_found()
    if not isinstance(storage, str) or storage not in _STORAGES:
        raise _not_found()
    return {
        "kind": kind,
        "name": name,
        "sha256": sha256,
        "bytes": size_bytes,
        "storage": storage,
    }


def _validate_package(
    raw: Any, *, team_id: str, round_id: str
) -> dict[str, Any]:
    if type(raw) is not dict or set(raw) != _PACKAGE_KEYS:
        raise _not_found()
    if raw["teamId"] != team_id or raw["roundId"] != round_id:
        raise _not_found()
    raw_experiments = raw["experiments"]
    if type(raw_experiments) is not list:
        raise _not_found()

    experiments: list[dict[str, Any]] = []
    seen_experiments: set[tuple[str, str]] = set()
    for raw_experiment in raw_experiments:
        if (
            type(raw_experiment) is not dict
            or set(raw_experiment) != _EXPERIMENT_KEYS
        ):
            raise _not_found()
        experiment_id = raw_experiment["experimentId"]
        mode = raw_experiment["mode"]
        raw_entries = raw_experiment["entries"]
        if not _valid_experiment_id(experiment_id):
            raise _not_found()
        if not isinstance(mode, str) or mode not in _MODES:
            raise _not_found()
        experiment_key = (experiment_id, mode)
        if experiment_key in seen_experiments:
            raise _not_found()
        seen_experiments.add(experiment_key)
        if type(raw_entries) is not list:
            raise _not_found()

        entries: list[dict[str, Any]] = []
        seen_entries: set[tuple[str, str]] = set()
        for raw_entry in raw_entries:
            entry = _validate_entry(raw_entry)
            entry_key = (entry["kind"], entry["name"])
            if entry_key in seen_entries:
                raise _not_found()
            seen_entries.add(entry_key)
            entries.append(entry)
        experiments.append(
            {
                "experimentId": experiment_id,
                "mode": mode,
                "entries": entries,
            }
        )
    return {
        "teamId": team_id,
        "roundId": round_id,
        "experiments": experiments,
    }


def _verify_package_ownership(
    database_path: Path,
    team_id: str,
    round_id: str,
    experiment_ids: list[str],
) -> None:
    connection = research_ledger_projection._open_readonly_snapshot(database_path)
    try:
        connection.execute("BEGIN")
        try:
            research_ledger_projection._verify_schema(connection)
            round_row = connection.execute(
                "SELECT r.project_id FROM research_rounds AS r "
                "JOIN research_projects AS p "
                "ON p.team_id = r.team_id AND p.id = r.project_id "
                "WHERE r.team_id=? AND r.id=? LIMIT 1",
                (team_id, round_id),
            ).fetchone()
            if round_row is None:
                raise _not_found()
            experiment_rows = connection.execute(
                "SELECT id FROM experiment_specs "
                "WHERE team_id=? AND project_id=? AND round_id=?",
                (team_id, round_row["project_id"], round_id),
            ).fetchall()
            owned_experiment_ids = {row["id"] for row in experiment_rows}
            if not set(experiment_ids).issubset(owned_experiment_ids):
                raise _not_found()
        finally:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
    finally:
        connection.close()


def read_research_round_package(
    team_id: str,
    round_id: str,
    *,
    config: Any | None = None,
) -> dict[str, Any]:
    """Return a verified, metadata-only experiment package index for one round."""

    try:
        normalized_team = _normalize_team_id(team_id)
        normalized_round = _normalize_round_id(round_id)
        database_path = (
            research_ledger_projection.resolve_research_ledger_database_path(
                normalized_team,
                config=config,
            )
        )
        _require_safe_ledger(database_path)
        package_path = _resolve_package_path(database_path, normalized_round)
        raw_package = _load_package_payload(package_path)
        package = _validate_package(
            raw_package,
            team_id=normalized_team,
            round_id=normalized_round,
        )
        experiment_ids = [
            str(experiment["experimentId"])
            for experiment in package["experiments"]
        ]
        _verify_package_ownership(
            database_path,
            normalized_team,
            normalized_round,
            experiment_ids,
        )
        return package
    except ResearchRoundPackageNotFoundError:
        raise
    except (
        OSError,
        sqlite3.Error,
        ResearchLedgerSchemaError,
        ValueError,
        TypeError,
        UnicodeError,
        RecursionError,
        RuntimeError,
    ):
        raise _not_found() from None
