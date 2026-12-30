"""Resolve one project-bound management store across supported runtime cutovers."""
import json
from pathlib import Path

from core.assistant_runtime.migration_io import check_path


def management_home(project_root: Path, *, active_paths=None) -> Path:
    from vibelution_storage import resolve_active_project_storage_paths, resolve_project_storage_paths

    canonical = resolve_project_storage_paths(project_root)
    active = active_paths if active_paths is not None else resolve_active_project_storage_paths(project_root)
    if active_paths is not None and active.project_root != project_root:
        raise ValueError("Management storage belongs to another project")
    # The legacy-to-canonical transition is performed by the existing
    # quiesced, verified storage migration, including management receipts.
    runtime = active.runtime if active.runtime == project_root / ".runtime" else canonical.runtime
    if active_paths is not None and runtime != active.runtime:
        from core.infrastructure.server_workbench import server_workbench
        server = server_workbench(project_root)
        if server:
            deployed = resolve_project_storage_paths(project_root, projects_home=server.home / "projects")
            if active.runtime != deployed.runtime or active.data != server.home / "state/data":
                raise ValueError("Management storage does not match the running service")
            runtime = deployed.runtime
    path = runtime / "external_management"
    try:
        path.lstat()
    except FileNotFoundError:
        return path
    check_path(path)
    if not path.is_dir():
        raise ValueError("Invalid management store")
    return path


def migrated_management_subject_exists(paths, subject_path: Path) -> bool:
    """Verify that this subject's file was in the completed storage transfer.

    The current file may legitimately have newer reductions or upgrades. Its
    native proof chain remains authoritative and is validated by the caller.
    """
    from vibelution_storage import storage_migration_state_path

    try:
        marker = json.loads(storage_migration_state_path(paths).read_text(encoding="utf-8"))
        manifest = Path(marker["manifestPath"])
        if manifest.parent != paths.instance_home / "migrations" or manifest.suffix != ".jsonl":
            return False
        check_path(manifest)
        relative = subject_path.relative_to(paths.runtime)
        source = paths.project_root / ".runtime" / relative
        with manifest.open(encoding="utf-8") as stream:
            for line in stream:
                entry = json.loads(line)
                if (entry.get("category") == "runtime"
                        and entry.get("relative_path") == relative.as_posix()
                        and Path(entry["source"]) == source
                        and Path(entry["destination"]) == subject_path):
                    return True
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return False
