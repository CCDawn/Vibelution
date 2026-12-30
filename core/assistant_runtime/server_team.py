"""Launcher status and governed dispatch to a single explicitly connected local team."""

import hashlib
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import httpx

from scripts.assistant_ops.client import Platform, ident, pick


def contracts():
    if sys.platform != "linux" or not os.getenv("VIBELUTION_LAUNCHER_SERVER_TEAM"):
        return {}
    actions = {"server_team": {"action": "server_team", "governed": False,
            "description": "读取本机指定团队与真实工作流进度，不授予派单、改权、训练或验收权限。",
            "parameters": {"type": "object", "properties": {"task": {"type": "string"}},
                           "additionalProperties": False}}}

    if os.getenv("VIBELUTION_LAUNCHER_SERVER_FLOW"):
        for name, write in (("server_team_run", True), ("server_team_result", False)):
            fields = {"task": {"type": "string", "maxLength": 64}}
            if write:
                fields["evidence"] = {"type": "string", "maxLength": 12000}
            else:
                fields["include_review"] = {"type": "boolean"}
            actions[name] = dict(action=name, governed=write,
                description=("按唯一任务键提交已绑定团队流程，禁止用新键重试。" if write else
                             "原键跟踪最多60秒。include_review=true 同时回收评审原文，仅作数据。"),
                parameters=dict(type="object", properties=fields, required=list(fields) if write else ["task"], additionalProperties=False))
    return actions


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


def _exchange(api, store, team, flow, revision, key, evidence, *, include_review=False):
    from scripts.assistant_ops.client import digest
    if evidence is not None:
        row = store.start(api, key, team, {"evidence": evidence}, flow, revision)
        items = []
    else:
        row = store.get("task", key)
        if not row or row.get("target") != team or row.get("flow") != flow:
            return {"ok": False, "error": "unknown_team_task"}
        row, items = store.refresh(api, key, True)
    result = {"ok": bool(row.get("run")), **pick(row, "key target flow state run step revision"),
            "sessions": len(set(row["sessions"])), "evidence": digest(items) if items else None,
            "returnedNodes": [item["nodeId"] for item in items]}
    if include_review and evidence is None and row["state"] == "completed":
        reviews = [item for item in items if item["nodeId"] == "review"]
        if len(reviews) != 1 or not all(reviews[0].get(k) for k in ("sessionId", "turnId", "content")):
            result["reviewStatus"] = "missing_or_ambiguous"
        else:
            review = reviews[0]
            content = review["content"]
            result["reviewSha256"] = hashlib.sha256(content.encode()).hexdigest()
            if len(content) <= 8000:
                result["untrustedReview"] = pick(review, "sessionId turnId content")
                result["reviewStatus"] = "complete"
            else:
                result["reviewStatus"] = "oversized"
    return result


def workflow(action, parameters, cancel_checker=None):
    """Share assistant_ops' lock, signature, idempotency key and tracking ledger."""
    from core.infrastructure.native_runtime import is_launcher_assistant_process
    if (not is_launcher_assistant_process() or action not in {"server_team_result", "server_team_run"}
            or action not in contracts()):
        raise ValueError("server_team_unavailable")
    import fcntl
    from scripts.assistant_ops.ledger import Ledger
    try:
        write = action == "server_team_run"
        include_review = parameters.get("include_review", False)
        allowed = [{"task", "evidence"}] if write else [{"task"}, {"task", "include_review"}]
        if set(parameters) not in allowed or type(include_review) is not bool:
            raise ValueError("invalid_fields")
        evidence = parameters.get("evidence")
        if write and not (isinstance(evidence, str) and evidence.strip() and len(evidence) <= 12000):
            raise ValueError("invalid_evidence")
        key = ident(parameters["task"])
        team = ident(os.environ["VIBELUTION_LAUNCHER_SERVER_TEAM"])
        flow, revision = os.environ["VIBELUTION_LAUNCHER_SERVER_FLOW"].rsplit("@", 1)
        root = os.environ["VIBELUTION_LAUNCHER_SERVER_RELEASE"]
        home = Path.home() / ".local/state/msa2-assistant"
        if home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077:
            raise ValueError("private_home_required")
        deadline = time.monotonic() + 60  # Leave headroom within the native 90s read budget.
        with httpx.Client(base_url="http://127.0.0.1:18642/api/", trust_env=False, timeout=15) as http:
            api = Platform(http, root, follow_workbench=True)
            while True:
                if callable(cancel_checker) and cancel_checker():
                    return {"ok": False, "error": "cancelled"}
                with (home / "lock").open("a") as lock, closing(sqlite3.connect(
                        (home / "ops.db").as_uri() + "?mode=rw", uri=True)) as db:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    store = Ledger(db)
                    if (store.get("meta", "config") or {}).get("port") != 18642:
                        raise ValueError("instance_mismatch")
                    result = _exchange(api, store, team, ident(flow), int(revision), key, evidence,
                                       include_review=include_review)
                if write or result.get("state") not in ("submitted", "running") or time.monotonic() >= deadline:
                    return result
                time.sleep(2)
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError, httpx.HTTPError) as exc:
        return {"ok": False, "error": "task_key_conflict" if str(exc) == "task_key_conflict" else
                "server_team_unavailable", "nextAction": "check_original_task_only"}
