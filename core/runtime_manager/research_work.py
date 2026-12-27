"""Read-only lifecycle evidence. Never start a worker or settle a research lease."""

from __future__ import annotations

import hashlib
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
                key = hashlib.sha256(f"{team}\0{rid}".encode()).hexdigest()[:24]
                items.append({"kind": "research_round", "runId": key, "status": "running"})
    except Exception:
        # Keep a blocking marker for lifecycle consumers. UIs render it as
        # uncertainty, never as another running task or a raw exception.
        if not items or items[0]["kind"] != _UNKNOWN["kind"]:
            items.insert(0, _UNKNOWN.copy())
    return items
