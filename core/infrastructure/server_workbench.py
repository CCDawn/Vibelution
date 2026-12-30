"""Observe the Linux service only for its own registered release checkout."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import psutil

from core.infrastructure.no_console_git import run_git


PINNED_RELEASE_HEAD_ENV = "VIBELUTION_PINNED_RELEASE_HEAD"


@dataclass(frozen=True)
class ServerWorkbench:
    home: Path
    pid: int
    port: int
    revision: str
    config: Path


def _verified_pinned_checkout(root: Path, user_home: Path, revision: str) -> bool:
    expected_common = user_home / "dev-projects/Vibelution-dev/.git"
    # Use the checkout's own metadata with original Git objects and ancestry.
    env = {
        "PATH": os.defpath,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_GRAFT_FILE": os.devnull,
        "GIT_NO_REPLACE_OBJECTS": "1",
    }

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return run_git(args, cwd=root, timeout=2, env=env)

    marker = root / ".git"
    if marker.is_symlink() or not marker.is_file() or expected_common.resolve(strict=True) != expected_common:
        return False
    identity = git("rev-parse", "--path-format=absolute", "--show-toplevel",
                   "--absolute-git-dir", "--git-common-dir", "HEAD")
    if identity.returncode != 0:
        return False
    top, worktree_git, common, head = identity.stdout.splitlines()
    git_dir = Path(worktree_git)
    if (top != str(root) or common != str(expected_common) or head != revision
            or git_dir.parent != expected_common / "worktrees" or git_dir.resolve(strict=True) != git_dir):
        return False
    backlink = git_dir / "gitdir"
    if backlink.is_symlink() or backlink.read_text(encoding="utf-8").strip() != str(marker):
        return False

    original = git("rev-parse", "--disambiguate=" + root.name[5:])
    if original.returncode != 0:
        return False
    anchor = original.stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", anchor):
        return False
    original_commit = git("rev-parse", "--verify", f"{anchor}^{{commit}}")
    return (original_commit.returncode == 0 and original_commit.stdout.strip() == anchor
            and git("merge-base", "--is-ancestor", anchor, revision).returncode == 0)


def server_workbench(root: Path) -> ServerWorkbench | None:
    user_home = Path.home()
    home = user_home / ".local/share/vibelution-server"
    if (sys.platform != "linux" or root.parent != home / "releases"
            or not re.fullmatch(r"vibe-[a-f0-9]{9,40}", root.name)):
        return None
    from vibelution_storage import resolve_project_storage_paths

    try:
        if root.resolve(strict=True) != root:
            return None
        pid = int(subprocess.check_output(
            ["/usr/bin/systemctl", "--user", "show", "vibelution-workbench.service",
             "--property=MainPID", "--value"], timeout=1, stderr=subprocess.DEVNULL))
        if pid <= 0:
            return None
        proc = psutil.Process(pid)
        if Path(proc.cwd()) != root:
            return None
        args = proc.cmdline()
        if not any(arg in ("scripts/web_workbench.py", str(root / "scripts/web_workbench.py")) for arg in args):
            return None
        port = int(args[args.index("--port") + 1])
        if args[args.index("--host") + 1] != "127.0.0.1" or not 0 < port <= 65535:
            return None
        paths = resolve_project_storage_paths(root, projects_home=home / "projects")
        marker = paths.runtime / "running-code-fingerprint.json"
        fp = json.loads(marker.read_text(encoding="utf-8"))
        revision = fp["runningHead"]
        if (fp["projectRoot"] != str(root) or fp["pid"] != pid
                or fp["createTime"] != proc.create_time()
                or not re.fullmatch("[a-f0-9]{40}", revision)):
            return None
        if not any(c.status == psutil.CONN_LISTEN and c.laddr == ("127.0.0.1", port)
                   for c in proc.net_connections(kind="tcp")):
            return None
        with (home / "runtime.env").open(encoding="utf-8") as stream:
            settings = dict(line.rstrip().split("=", 1) for line in stream if line.startswith(
                ("VIBELUTION_CONFIG_PATH=", "VIBELUTION_PROJECTS_HOME=", "VIBELUTION_DATA_HOME=")))
        config = Path(settings["VIBELUTION_CONFIG_PATH"])
        if (config.resolve(strict=True).parent != home / "operator" or config.is_symlink()
                or settings["VIBELUTION_PROJECTS_HOME"] != str(home / "projects")
                or settings["VIBELUTION_DATA_HOME"] != str(home / "state/data")):
            return None
        if not revision.startswith(root.name[5:]):
            if fp.get("pinnedReleaseHead") != revision or not _verified_pinned_checkout(root, user_home, revision):
                return None
        return ServerWorkbench(home, pid, port, revision, config)
    except (OSError, RuntimeError, ValueError, KeyError, IndexError, TypeError,
            subprocess.SubprocessError, psutil.Error):
        return None
