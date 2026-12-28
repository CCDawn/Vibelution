"""Launcher-assigned names for branch instances and window titles.

Main stays ``main``. Other checkouts keep the full Git branch as
``branch+<name>`` so Launcher, tray, and status bar stay recognizable.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Any

MAIN_SHORT_NAME = "main"
BRANCH_NAME_PREFIX = "branch+"
RETIRED_NAME_PREFIX = "retired+"


def workbench_window_title(short_name: str, *, path: str = "", branch: str = "", head: str = "") -> str:
    """Display the environment without repurposing branch names or instance IDs."""
    name = _clean_short_name(short_name) or MAIN_SHORT_NAME
    root = PurePosixPath(path.replace("\\", "/"))
    if name == MAIN_SHORT_NAME:
        return "Vibelution 开发工作台" if root.name.casefold() == "vibelution-dev" else "Vibelution 工作台"

    # The server pins a detached checkout under releases/vibe-<commit>.
    # Detached task checkouts and branches named like a release stay test windows.
    if branch == "detached" and root.parent.name == "releases" and name.startswith(BRANCH_NAME_PREFIX):
        release = re.fullmatch(r"vibe-([0-9a-f]{7,12})", root.name)
        if release and head.startswith(release[1]):
            return "Vibelution 工作台"
    return "Vibelution 测试工作台"


def launcher_window_title(short_name: str) -> str:
    return "Vibelution 启动管理"


def instance_short_name_base(
    *,
    kind: str = "",
    branch: str = "",
    path_name: str = "",
) -> str:
    normalized_kind = str(kind or "").strip().lower()
    if normalized_kind == "main":
        return MAIN_SHORT_NAME
    label = _branch_label(branch)
    if not label or label.lower() == "detached":
        # Pool-external ids carry a normalized path fallback; never decode the
        # id for display. Fall back to the checkout's leaf directory name.
        label = _branch_label(path_name) or "detached"
    if normalized_kind == "retired":
        return f"{RETIRED_NAME_PREFIX}{label}"
    return f"{BRANCH_NAME_PREFIX}{label}"


def assign_instance_display_names(items: Iterable[dict[str, Any]]) -> None:
    used: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").replace("\\", "/").rstrip("/")
        path_name = path.rsplit("/", 1)[-1] if path else ""
        base = instance_short_name_base(
            kind=str(item.get("kind") or ""),
            branch=str(item.get("branch") or ""),
            path_name=path_name,
        )
        name = base
        suffix = 2
        while name in used:
            name = f"{base}-{suffix}"
            suffix += 1
        used.add(name)
        item["shortName"] = name
        item["workbenchTitle"] = workbench_window_title(
            name, path=path, branch=str(item.get("branch") or ""), head=str(item.get("head") or ""),
        )
        item["launcherTitle"] = launcher_window_title(name)


def current_instance_display(items: Iterable[dict[str, Any]]) -> dict[str, str]:
    current = next((item for item in items if isinstance(item, dict) and item.get("current")), None)
    if current and current.get("shortName"):
        return {
            "shortName": str(current["shortName"]),
            "workbenchTitle": str(current.get("workbenchTitle") or workbench_window_title(str(current["shortName"]))),
            "launcherTitle": str(current.get("launcherTitle") or launcher_window_title(str(current["shortName"]))),
        }
    return {
        "shortName": MAIN_SHORT_NAME,
        "workbenchTitle": workbench_window_title(MAIN_SHORT_NAME),
        "launcherTitle": launcher_window_title(MAIN_SHORT_NAME),
    }


def _branch_label(value: str) -> str:
    text = str(value or "").strip().replace("\\", "/")
    if text.startswith("refs/heads/"):
        text = text.removeprefix("refs/heads/")
    return text.strip("/")


def _clean_short_name(value: str) -> str:
    return str(value or "").strip()
