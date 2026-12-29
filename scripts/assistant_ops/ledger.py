"""Local assistant state. Never store message text, approval arguments or credentials."""

import json
import time
from datetime import UTC, datetime

import httpx

from .client import check, digest, ident


def now():
    return int(time.time())


class Ledger:
    def __init__(self, db):
        self.db = db
        db.execute(
            "CREATE TABLE IF NOT EXISTS records (kind TEXT, id TEXT, data TEXT, PRIMARY KEY(kind,id))"
        )

    def put(self, kind, key, data):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO records VALUES(?,?,?)",
                (kind, key, json.dumps(data)),
            )
        return data

    def get(self, kind, key):
        row = self.db.execute(
            "SELECT data FROM records WHERE kind=? AND id=?", (kind, key)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def rows(self, kind):
        return [
            json.loads(r[0])
            for r in self.db.execute(
                "SELECT data FROM records WHERE kind=? ORDER BY rowid", (kind,)
            )
        ]

    def mark(self, name, issue):
        old = self.get("watch", name)
        if old and old["issue"] == issue:
            return
        if issue or old:
            event = {"source": name, "issue": issue, "at": now()}
            self.put("watch", name, event)
            uid = digest([event, time.time_ns()])[:20]
            self.put("event", uid, dict(event, id=uid, acknowledged=False))

    def notes(self, kind, key, body, due=None):
        check(not self.get("note", ident(key)), "note_exists")
        if due:
            check(kind == "todo", "deadline_only_for_todo")
            dt = datetime.fromisoformat(due)
            check(dt.tzinfo is not None, "timezone_required")
            due = int(dt.timestamp())
        check(0 < len(body) <= 800, "invalid_note")
        return self.put(
            "note",
            key,
            {
                "key": key,
                "kind": kind,
                "text": body,
                "created": now(),
                "due": due,
                "done": False,
            },
        )

    def deadlines(self):
        for note in self.rows("note"):
            if note["due"] is not None:
                overdue = not note["done"] and note["due"] <= now()
                self.mark("todo/" + note["key"], "overdue" if overdue else "")

    def tracked(self):
        ids = set()
        for task in self.rows("task"):
            if not task.get("review"):
                ids.update(task.get("sessions", []))
        return ids

    def start(self, api, key, target, body, flow=None, revision=None):
        ident(key)
        check(len(key) <= 64, "key_too_long")
        signature = digest([target, body, flow, revision])
        row = self.get("task", key)
        if row:
            check(row["signature"] == signature, "task_key_conflict")
            return row
        row = {
            "key": key,
            "target": ident(target),
            "flow": flow,
            "signature": signature,
            "state": "uncertain",
            "changed": now(),
            "created": now(),
            "sessions": [],
        }
        if flow:
            ident(flow)
            check(
                isinstance(body, dict)
                and all(isinstance(v, str) for v in body.values()),
                "invalid_fields",
            )
        else:
            api.check_personal(target)
        check(api.health.get("firstMessageReady", True), "runtime_starting")
        self.put("task", key, row)
        try:
            self._submit(api, row, body, revision)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (400, 403, 404, 409, 422):
                row.update(state="rejected", error=exc.response.status_code)
                self.put("task", key, row)
                self.signal(row)
            raise
        row["state"] = "submitted"
        return self.put("task", key, row)

    def _submit(self, api, row, body, revision):
        key, target, flow = row["key"], row["target"], row["flow"]
        if flow:
            run = api.post(
                f"teams/{target}/workflows/{flow}/runs",
                {
                    "values": body,
                    "expectedRevision": revision,
                    "idempotencyKey": "pa-" + digest(key),
                },
            )
            check(run["teamId"] == target and run["flow"]["id"] == flow, "run_mismatch")
            row["run"] = ident(run["id"])
        else:

            def save(sid):
                row["sessions"] = [sid]
                self.put("task", key, row)

            row["turn"] = api.dispatch(target, key, body, save)

    def refresh(self, api, key, outputs=False):
        task = self.get("task", key)
        check(task, "unknown_task")
        items = []
        if (task.get("review") and not outputs) or task["state"] in (
            "uncertain",
            "rejected",
        ):
            return task, items
        prev = (task["state"], task.get("revision"))
        if task["flow"]:
            run = api.run(task["target"], task["run"])
            state = run["status"]
            task.update(
                revision=run["revision"],
                step=run["current"],
                sessions=[a["sessionId"] for a in run["attempts"] if a["sessionId"]],
            )
            if state == "completed" or (outputs and state == "waiting"):
                items = api.artifacts(run)
        else:
            state, items = api.session_state(task["sessions"][0], task["turn"])
        if task.get("review"):
            check(digest(items) == task["evidence"], "reviewed_output_changed")
            return task, items
        if state == "completed" and not items:
            state = "missing_output"
        if (state, task.get("revision")) != prev:
            task.update(state=state, changed=now())
        self.put("task", key, task)
        self.signal(task)
        return task, items

    def signal(self, task):
        state = task["state"]
        if state in ("running", "submitted"):
            issue = "no_status_change_30m" if now() - task["changed"] >= 1800 else ""
        else:
            issue = "review_needed" if state == "completed" else state
        self.mark("task/" + task["key"], "" if task.get("review") else issue)

    def review(self, api, key, expected, decision, reason):
        task, items = self.refresh(api, key, True)
        check(
            not task.get("review")
            and items
            and task["state"] == "completed"
            and digest(items) == expected
            and (decision != "accept" or all(len(x["content"]) <= 3000 for x in items)),
            "output_changed_or_missing",
        )
        check(len(reason) <= 500, "reason_too_long")
        task.update(review=decision, evidence=expected, reason=reason, reviewed=now())
        self.put("task", key, task)
        self.signal(task)
        return task

    def scan_approvals(self, api, sessions):
        # Legacy versions require one request per session. Recheck active,
        # changed and previously pending sessions every time, plus hourly sweeps.
        last = self.get("meta", "approval_scan") or {}
        full = not last or now() - last["full"] >= 3600
        stamps = {s["id"]: s.get("updatedAt") for s in sessions}
        pending = set(last.get("pending", []))
        candidates = [
            s
            for s in sessions
            if full
            or s["status"] != "ready"
            or s["id"] in pending
            or not stamps[s["id"]]
            or last["stamps"].get(s["id"]) != stamps[s["id"]]
        ]
        result = api.approvals(self.tracked(), candidates)
        if "fallback" in result["coverage"]:
            if not full:
                result["coverage"] = "active+changed+pending+tracked (hourly full scan)"
            self.put(
                "meta",
                "approval_scan",
                {
                    "full": now() if full else last["full"],
                    "stamps": stamps,
                    "pending": [a["sessionId"] for a in result["items"]],
                },
            )
        return result

    def patrol(self, api):
        errors = []
        for task in self.rows("task"):
            if task.get("review"):
                continue
            try:
                if task["state"] in ("uncertain", "rejected"):
                    self.signal(task)
                else:
                    self.refresh(api, task["key"])
            except (
                ValueError,
                KeyError,
                RuntimeError,
                OSError,
                httpx.HTTPError,
            ) as exc:
                errors.append(task["key"] + "/" + type(exc).__name__)
                self.mark("task/" + task["key"], "read_failed")
        sessions = api.sessions()
        approvals = self.scan_approvals(api, sessions)
        observed = {
            "approval/" + a["sessionId"] + "/" + a["requestId"]: "pending"
            for a in approvals["items"]
        }
        managed = self.tracked()
        for session in sessions:
            if session["id"] not in managed and session["status"] in (
                "failed",
                "needs_continue",
            ):
                observed["session/" + session["id"]] = session["status"]
        runtime = api.get("runtime-tasks", limit=200)
        for task in runtime["ended"]["items"]:
            if task["status"] in ("failed", "error", "timed_out"):
                observed["runtime/" + task["taskId"]] = task["status"]
        for task in runtime["running"]:
            if task.get("startedAt"):
                since = datetime.fromisoformat(task["startedAt"])
                if (datetime.now(UTC) - since).total_seconds() >= 3600:
                    observed["runtime/" + task["taskId"]] = "running_over_1h"
        for old in self.rows("watch"):
            if old["source"].startswith(("approval/", "runtime/", "session/")):
                observed.setdefault(old["source"], "")
        for name, issue in observed.items():
            self.mark(name, issue)
        report = {
            "at": now(),
            "version": api.health["runningVersion"],
            "sessions": len(sessions),
            "approvals": len(approvals["items"]),
            "coverage": approvals["coverage"],
            "running": len(runtime["running"]),
            "moreHistory": bool(runtime["ended"].get("nextCursor")),
            "errors": errors,
        }
        self.mark("platform", "partial" if errors else "")
        return self.put("meta", "last", report)
