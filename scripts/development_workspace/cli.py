"""Small command surface; background work never opens a console on Windows."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import catalog, sync, view


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="双机开发资料与记忆工作台")
    p.add_argument("--root", required=True, type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--remote", required=True)
    init.add_argument("--device", required=True)
    sub.add_parser("sync")
    watch = sub.add_parser("watch")
    watch.add_argument("--interval", type=float, default=20)
    sub.add_parser("render")
    sub.add_parser("status")
    intake = sub.add_parser("import-file")
    intake.add_argument("--source", required=True, type=Path)
    intake.add_argument("--project", required=True)
    intake.add_argument("--category", default="需求与原型", choices=sorted(catalog.CATEGORIES))
    progress = sub.add_parser("progress")
    for arg in ("id", "project", "title", "status", "summary", "next-step", "executor"):
        progress.add_argument("--" + arg, required=True)
    progress.add_argument("--evidence", action="append", required=True)
    resolve = sub.add_parser("resolve")
    resolve.add_argument("--path", required=True)
    resolve.add_argument("--choice", choices=("local", "remote", "edited"), required=True)
    readers = sub.add_parser("install-reader")
    readers.add_argument("--file", required=True, type=Path)
    return p


def run_cycle(root: Path) -> dict:
    catalog.collect_projects(root)
    result = sync.sync_once(root)
    view.render(root)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    root = args.root.expanduser().absolute()
    try:
        if args.command == "init":
            result = sync.initialize(root, args.remote, args.device)
            view.render(root)
        elif args.command == "sync":
            result = run_cycle(root)
        elif args.command == "watch":
            interval = max(10, min(args.interval, 300))
            while True:
                try:
                    run_cycle(root)
                except (OSError, ValueError, KeyError, TypeError, sync.SyncError):
                    # Do not put Git output, paths from untrusted input, or user
                    # document text into a background process log. The sync
                    # engine alone owns its state, including recovery fields.
                    try:
                        failure = root / ".workspace" / "worker-error.json"
                        sync.read_file(failure)
                        sync.write_json(failure, {"status": "error", "message": "cycle_failed", "updatedAt": catalog.now()})
                        view.render(root)
                    except (OSError, ValueError, KeyError, TypeError, sync.SyncError):
                        time.sleep(interval)
                        continue  # Retry even when the page cannot be written.
                time.sleep(interval)
        elif args.command == "render":
            result = {"status": "rendered", "path": str(view.render(root))}
        elif args.command == "status":
            result = sync.get_status(root)
        elif args.command == "import-file":
            result = catalog.import_file(root, args.source, args.project, args.category)
            view.render(root)
        elif args.command == "progress":
            result = catalog.record_progress(root, task_id=args.id, project=args.project, title=args.title,
                status=args.status, summary=args.summary, next_step=args.next_step,
                evidence=args.evidence, executor=args.executor)
            view.render(root)
        elif args.command == "resolve":
            result = sync.resolve(root, args.path, args.choice)
            view.render(root)
        else:
            result = catalog.append_reader_entry(args.file, root)
        if sys.stdout is not None:
            print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("status") not in {"error", "offline", "conflict"} else 1
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError, TypeError, sync.SyncError):
        if sys.stderr is not None:
            print('{"status":"error","message":"workspace_command_failed"}', file=sys.stderr)
        return 1
