"""Read-only operator projection for a single explicitly connected local team."""

import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import httpx

from scripts.assistant_ops.client import Platform, ident, pick


def contracts():
    if sys.platform != "linux" or not os.getenv("VIBELUTION_LAUNCHER_SERVER_TEAM"):
        return {}
    return {"server_team": {"action": "server_team", "governed": False,
            "description": "读取本机指定团队与真实工作流进度，不授予派单、改权、训练或验收权限。",
            "parameters": {"type": "object", "properties": {"task": {"type": "string"}},
                           "additionalProperties": False}}}


def _project(api, team, task):
    data = api.team_config(team)
    if data["team"]["teamId"] != team:
        raise ValueError("team_mismatch")
    result = {"ok": True, "version": data["version"], "team": pick(data["team"], "teamId name status"),
              "members": [pick(m, "displayName role status model missing") for m in data["members"]],
              "flows": [pick(f, "id name revision") for f in data["flows"]]}
    if task:
        run = api.run(team, task["run"])
        result["workflow"] = {**pick(run, "id status current revision"),
                              "sessions": len({a["sessionId"] for a in run["attempts"] if a.get("sessionId")}),
                              "task": task["key"], "flow": task["flow"]}
    return result


def read(parameters):
    from core.infrastructure.native_runtime import is_launcher_assistant_process
    if not is_launcher_assistant_process() or not contracts() or set(parameters) - {"task"}:
        raise ValueError("server_team_unavailable")
    try:
        team = ident(os.environ["VIBELUTION_LAUNCHER_SERVER_TEAM"])
        task = None
        if "task" in parameters:
            key = ident(parameters["task"])
            path = Path.home() / ".local/state/msa2-assistant/ops.db"
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("SELECT data FROM records WHERE kind='task' AND id=?", (key,)).fetchone()
            task = json.loads(row[0]) if row else None
            if not task or task.get("key") != key or task.get("target") != team or not task.get("flow"):
                return {"ok": False, "error": "unknown_team_task"}
        root = os.environ["VIBELUTION_LAUNCHER_SERVER_RELEASE"]
        with httpx.Client(base_url="http://127.0.0.1:18642/api/", trust_env=False, timeout=12) as http:
            return _project(Platform(http, root, follow_workbench=True), team, task)
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError, httpx.HTTPError):
        return {"ok": False, "error": "server_team_unavailable"}
