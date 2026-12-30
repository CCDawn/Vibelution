"""Observe the Linux service only for its own registered release checkout."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import psutil


@dataclass(frozen=True)
class ServerWorkbench:
    home: Path
    pid: int
    port: int
    revision: str
    config: Path


def server_workbench(root: Path) -> ServerWorkbench | None:
    home = Path.home() / ".local/share/vibelution-server"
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
                or not re.fullmatch("[a-f0-9]{40}", revision)
                or not revision.startswith(root.name[5:])):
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
        return ServerWorkbench(home, pid, port, revision, config)
    except (OSError, RuntimeError, ValueError, KeyError, IndexError, TypeError,
            subprocess.SubprocessError, psutil.Error):
        return None
