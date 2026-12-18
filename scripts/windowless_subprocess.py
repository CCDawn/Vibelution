"""Shared Windows subprocess policy for console-free project automation."""

from __future__ import annotations

import os
import subprocess
from typing import Any

CREATE_NEW_PROCESS_GROUP = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
DETACHED_PROCESS = int(getattr(subprocess, "DETACHED_PROCESS", 0x00000008))


def _hidden_startupinfo_kwargs() -> dict[str, Any]:
    if not hasattr(subprocess, "STARTUPINFO"):
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= int(getattr(subprocess, "STARTF_USESHOWWINDOW", 0))
    startupinfo.wShowWindow = int(getattr(subprocess, "SW_HIDE", 0))
    return {"startupinfo": startupinfo}


def no_window_subprocess_kwargs(*, creationflags: int = 0) -> dict[str, Any]:
    """Return waitable subprocess kwargs that never allocate a visible console."""

    if os.name != "nt":
        return {}

    kwargs: dict[str, Any] = {}
    flags = int(creationflags or 0) | int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if flags:
        kwargs["creationflags"] = flags
    kwargs.update(_hidden_startupinfo_kwargs())
    return kwargs


def detached_process_flag_names(*, break_away_from_job: bool = True) -> tuple[str, ...]:
    """Return Windows creation flag names for detached background processes."""

    if os.name != "nt":
        return ()
    # MSDN: DETACHED_PROCESS ignores CREATE_NO_WINDOW; a detached service uses
    # DETACHED_PROCESS plus its own process group, optionally breaking away
    # from the parent job so a short-lived parent exit cannot reap the tree.
    names = ["DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP"]
    if break_away_from_job:
        names.append("CREATE_BREAKAWAY_FROM_JOB")
    return tuple(names)


def detached_process_kwargs(*, break_away_from_job: bool = True) -> dict[str, Any]:
    """Return Popen kwargs for a detached background process without stdio."""

    if os.name != "nt":
        return {"start_new_session": True}

    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    if break_away_from_job:
        flags |= CREATE_BREAKAWAY_FROM_JOB
    kwargs: dict[str, Any] = {"creationflags": flags}
    kwargs.update(_hidden_startupinfo_kwargs())
    return kwargs


def detached_no_console_popen_kwargs() -> dict[str, Any]:
    """Return Popen kwargs for a child that must outlive a short-lived parent CLI.

    Windows: DETACHED_PROCESS ignores CREATE_NO_WINDOW; keep hidden STARTUPINFO
    and break away from the parent's job so JSON CLI exit cannot reap the tree.
    """

    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    kwargs.update(detached_process_kwargs())
    return kwargs
