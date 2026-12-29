"""Read-only lifecycle evidence. Never start a worker or settle a research lease."""

from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import closing
from pathlib import Path

# Absence is normal before a project uses research. An unreadable database
# must keep automatic restarts waiting, even if other teams are idle.
_UNKNOWN = {"kind": "research_unavailable", "runId": "research", "status": "unknown"}


def _exists(path: Path) -> bool:
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def _active_rounds(directory: Path, team: str, deadline: float) -> set[str]:
    from core.web.services.research_ledger_projection import _open_readonly_snapshot, _verify_schema

    ledger = directory / "ledger.sqlite3"
    batch = directory / "batch.sqlite3"
    jobs = set()
    if _exists(batch):
        with closing(_open_readonly_snapshot(batch, timeout=0.1)) as db:
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            jobs = {row[0] for row in db.execute(
                "SELECT experiment_id FROM research_batch_jobs WHERE team_id=? AND status='running'", (team,)
            )}
    if not _exists(ledger):
        if jobs:
            raise ValueError("Active batch without a ledger")
        return set()
    with closing(_open_readonly_snapshot(ledger, timeout=0.1)) as db:
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        db.execute("BEGIN")
        _verify_schema(db)
        # Do not page through the workflow UI or fetch any titles/specs.
        rounds = {row[0] for row in db.execute(
            "SELECT id FROM research_rounds WHERE team_id=? AND status IN ('running','reviewing') "
            "UNION SELECT round_id FROM experiment_specs WHERE team_id=? AND status IN ('running','awaiting_review')",
            (team, team),
        )}
        for job in jobs:
            if time.monotonic() > deadline:
                raise TimeoutError
            row = db.execute("SELECT round_id FROM experiment_specs WHERE team_id=? AND id=?", (team, job)).fetchone()
            if not row:
                raise ValueError("Unresolved batch experiment")
            rounds.add(row[0])
        return rounds


def _round_key(team: str, rid: str) -> str:
    return hashlib.sha256(f"{team}\0{rid}".encode()).hexdigest()[:24]


def research_activity() -> list[dict[str, str]]:
    """One blocking item per team/round, including externally driven Dawn rounds."""
    items: list[dict[str, str]] = []
    try:
        from core.web.services import research_ledger_projection as projection
        from core.web.services.research_r3_runtime import load_research_r3_runtime_config
        from core.web.services.team_workflow.storage_ids import safe_storage_component

        config = load_research_r3_runtime_config()
        root = projection.research_teams_root(config)
        if not _exists(root):
            return [_UNKNOWN.copy()] if config.enabled else []
        # team_ids controls worker startup, not all teams whose ledger exists.
        teams = {safe_storage_component(t, fallback="team"): t for t in config.team_ids}
        if config.enabled and (not teams or any(
            not _exists(root / name / "research_r3" / "ledger.sqlite3") for name in teams
        )):
            items.append(_UNKNOWN.copy())
        deadline = time.monotonic() + 0.6
        for path in sorted(root.iterdir()):
            if time.monotonic() > deadline:
                raise TimeoutError
            if path.name.startswith(".") or not path.is_dir():
                continue
            directory = path / "research_r3"
            if not _exists(directory):
                continue
            if path.is_symlink() or directory.is_symlink() or any(
                (directory / name).is_symlink() for name in ("ledger.sqlite3", "batch.sqlite3")
            ):
                raise ValueError("Unexpected research path")
            team = teams.get(path.name, path.name)
            for rid in sorted(_active_rounds(directory, team, deadline)):
                key = _round_key(team, rid)
                items.append({"kind": "research_round", "runId": key, "status": "running"})
    except Exception:
        # Keep a blocking marker for lifecycle consumers. UIs render it as
        # uncertainty, never as another running task or a raw exception.
        if not items or items[0]["kind"] != _UNKNOWN["kind"]:
            items.insert(0, _UNKNOWN.copy())
    return items

def independent_rounds(directory: Path, team: str, executor: str) -> set[str]:
    """Only positively identified external executions, never leases or pending reviews."""
    from core.web.services.research_ledger_projection import _open_readonly_snapshot, _verify_schema

    ledger, batch = directory / "ledger.sqlite3", directory / "batch.sqlite3"
    if not executor or not ledger.is_file() or any(
        p.is_symlink() for p in (directory.parent, directory, ledger, batch)
    ):
        return set()
    if _exists(batch):
        with closing(_open_readonly_snapshot(batch, timeout=0.1)) as db:
            if db.execute(
                "SELECT 1 FROM research_batch_jobs WHERE team_id=? AND status='running' LIMIT 1",
                (team,),
            ).fetchone():
                return set()
    with closing(_open_readonly_snapshot(ledger, timeout=0.1)) as db:
        _verify_schema(db)
        rows = db.execute(
            """SELECT r.id FROM research_rounds r
               JOIN experiment_specs e ON e.team_id=r.team_id AND e.round_id=r.id
               WHERE r.team_id=? AND r.status='running'
                 AND e.status IN ('running','awaiting_review')
               GROUP BY r.id
               HAVING COUNT(*)=SUM(CASE WHEN e.status='running' AND e.executed_by=?
                                         AND e.executed_role='executor' THEN 1 ELSE 0 END)""",
            (team, executor),
        )
        return {_round_key(team, row[0]) for row in rows}


def workbench_blockers(items: list[dict]) -> list[dict]:
    """Keep activity visible. Only a server-declared external owner can survive restart."""
    owners = os.getenv("VIBELUTION_EXTERNAL_RESEARCH_EXECUTORS", "")
    if not owners or not any(row.get("kind") == "research_round" for row in items):
        return items
    try:
        from core.web.services import research_ledger_projection as projection
        from core.web.services import research_r3_runtime as runtime
        from core.web.services.team_workflow.storage_ids import safe_storage_component

        config = runtime.load_research_r3_runtime_config()
        if config.enabled or runtime.get_active_research_r3_runtime() is not None:
            return items
        independent = set()
        root = projection.research_teams_root(config)
        for team, executor in json.loads(owners).items():
            if not team or not isinstance(executor, str) or safe_storage_component(team, fallback="") != team:
                return items
            independent.update(independent_rounds(root / team / "research_r3", team, executor))
        return [
            row for row in items
            if row.get("kind") != "research_round" or row.get("runId") not in independent
        ]
    except Exception:
        return items
