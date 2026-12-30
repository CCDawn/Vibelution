"""Run with python -m scripts.assistant_ops --help."""

import argparse
import fcntl
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import httpx

from .client import Platform, check, digest, ident, pick
from .ledger import Ledger, now


def arguments():
    parser = argparse.ArgumentParser(description="msa2 个人助理 · 工作台管理")
    parser.add_argument(
        "--home", type=Path, default=Path.home() / ".local/state/msa2-assistant"
    )
    commands = parser.add_subparsers(dest="cmd", required=True)
    for name in [
        "health",
        "agents",
        "teams",
        "sessions",
        "runtime",
        "approvals",
        "tasks",
        "notes",
        "patrol",
        "santa-tick",
        "alerts",
        "report",
    ]:
        commands.add_parser(name)
    for spec in (
        "init port root",
        "santa-arm campaign run batches",
        "santa-cancel run",
        "flows team",
        "team-config team",
        "handoff team cycle receipt",
        "inbox team",
        "received team id",
        "member-receipt team agent session turn",
        "assign key agent",
        "team-run key team flow revision",
        "team-order key team cycle receipt flow revision",
        "stop key turn",
        "status key",
        "proof session turn",
        "reconcile session turn replacement accepted_turn evidence",
        "result key",
        "review key evidence decision",
        "command key revision action",
        "decide session request revision decision",
        "done key",
        "ack id",
    ):
        name, *fields = spec.split()
        sub = commands.add_parser(name)
        for field in fields:
            sub.add_argument(field)
        if name == "inbox":
            sub.add_argument("--cycle", help="只查指定轮次")
            sub.add_argument(
                "--wait", type=int, default=0, help="最多等待秒数，0 到 600"
            )
        if name == "assign":
            sub.add_argument("--replaces", help="明确补做的原任务键，验收通过才关联")
        if name == "reconcile":
            sub.add_argument(
                "--accepted",
                action="store_true",
                help="仅在核实同一任务的补做与验收依据后使用",
            )
        if name in ("command", "decide", "stop"):
            sub.add_argument(
                "--confirmed",
                action="store_true",
                help="仅在用户明确确认本次操作后使用",
            )
    note = commands.add_parser("note")
    note.add_argument("kind", choices=("decision", "todo"))
    note.add_argument("key")
    note.add_argument("--due", help="ISO 8601 时间，带时区")
    return parser.parse_args()


def body():
    value = sys.stdin.read(16001).strip()
    check(0 < len(value) <= 16000, "invalid_input_size")
    return value


def operate(a, store, api):
    cmd = a.cmd
    if cmd == "santa-tick":
        from .continuation import tick

        return tick(store, api)
    if cmd == "health":
        return pick(api.health, "runningVersion status routesReady workspaceRoot")
    if cmd in ("agents", "teams", "sessions"):
        return getattr(api, cmd)()
    if cmd == "runtime":
        rows = api.get("runtime-tasks", limit=200)
        return {
            "more": bool(rows["ended"].get("nextCursor")),
            "items": [
                pick(x, "taskId parentSessionId status kind startedAt endedAt")
                for x in rows["running"] + rows["ended"]["items"]
            ],
        }
    if cmd == "proof":
        state, items = api.session_state(ident(a.session), ident(a.turn))
        check(state == "completed" and items, "replacement_not_verified")
        return {"session": a.session, "turn": a.turn, "evidence": digest(items)}
    if cmd == "reconcile":
        check(a.accepted, "acceptance_required")
        return store.reconcile(
            api, a.session, a.turn, a.replacement, a.accepted_turn, a.evidence, body()
        )
    if cmd == "approvals":
        return api.approvals(store.tracked(api))
    if cmd == "decide":
        check(a.confirmed, "confirmation_required")
        receipt = api.decide(a.session, a.request, a.revision, a.decision)
        return store.put(
            "audit", digest(receipt), dict(receipt, at=now(), action=a.decision)
        )
    if cmd == "handoff":
        from .notice import handoff

        return handoff(a, store, api)
    if cmd == "member-receipt":
        return api.member_receipt(a.team, a.agent, a.session, a.turn)
    if cmd == "team-config":
        return api.team_config(a.team)
    if cmd == "flows":
        flows = api.get(f"teams/{ident(a.team)}/workflows")["flows"]
        return [
            dict(
                pick(f, "id revision name"),
                fields=[pick(x, "id label required kind") for x in f["fields"]],
            )
            for f in flows
        ]
    if cmd == "assign":
        return store.start(api, a.key, a.agent, body(), replaces=a.replaces)
    if cmd == "team-order":
        from .orders import dispatch

        return dispatch(a, store, api, json.loads(body()))
    if cmd == "team-run":
        return store.start(
            api, a.key, a.team, json.loads(body()), a.flow, int(a.revision)
        )
    if cmd in ("status", "result"):
        task, items = store.refresh(api, a.key, cmd == "result")
        if cmd == "status":
            return task
        return {
            "task": task,
            "evidence": digest(items) if items else None,
            "untrustedOutputs": [
                dict(i, content=i["content"][:3000], truncated=len(i["content"]) > 3000)
                for i in items
            ],
        }
    if cmd == "stop":
        task = store.get("task", a.key)
        check(
            a.confirmed
            and task
            and not task.get("review")
            and task.get("turn") == a.turn,
            "confirmation_or_turn_mismatch",
        )
        receipt = api.stop(task["sessions"][0], a.turn)
        return store.put(
            "audit",
            digest([a.key, a.turn]),
            dict(receipt, key=a.key, action="stop", at=now()),
        )
    if cmd == "command":
        check(
            a.confirmed and a.action in ("stop", "confirm", "retry", "revise"),
            "confirmation_required",
        )
        task, _ = store.refresh(api, a.key)
        check(
            task.get("run")
            and not task.get("review")
            and task["revision"] == int(a.revision),
            "revision_mismatch",
        )
        payload = {"expectedRevision": task["revision"], "action": a.action}
        if a.action == "revise":
            payload["reason"] = body()
        receipt = api.post(
            f"teams/{ident(task['target'])}/workflow-runs/{ident(task['run'])}/commands",
            payload,
        )
        check(
            receipt["id"] == task["run"] and receipt["teamId"] == task["target"],
            "receipt_mismatch",
        )
        audit = {
            "key": a.key,
            "action": a.action,
            "revision": task["revision"],
            "at": now(),
        }
        store.put("audit", digest(audit), audit)
        return store.refresh(api, a.key)[0]
    if cmd == "review":
        check(a.decision in ("accept", "reject"), "invalid_review")
        return store.review(api, a.key, a.evidence, a.decision, body())
    if cmd == "patrol":
        from .orders import patrol_orders

        result = store.patrol(api)
        patrol_orders(store)
        return result
    raise ValueError("unknown_action")


def execute(a, store):
    cmd = a.cmd
    if cmd in ("santa-arm", "santa-cancel"):
        from .continuation import arm, cancel

        if cmd == "santa-cancel":
            return cancel(store, a.run)
        return arm(store, a.campaign, a.run, int(a.batches), json.loads(body()))
    if cmd in ("inbox", "received"):
        from .notice import inbox

        return inbox(a, store)
    if cmd in ("notes", "tasks"):
        return store.rows(cmd[:-1])
    if cmd == "note":
        return store.notes(a.kind, a.key, body(), a.due)
    if cmd == "done":
        note = store.get("note", a.key)
        check(note and note["kind"] == "todo", "unknown_todo")
        row = store.put("note", a.key, dict(note, done=True, closed=now()))
        store.deadlines()
        return row
    if cmd == "ack":
        event = store.get("event", a.id)
        check(event, "unknown_alert")
        return store.put("event", a.id, dict(event, acknowledged=True))
    if cmd in ("alerts", "report"):
        last = store.get("meta", "last")
        result = {
            "last": last,
            "stale": not last or now() - last["at"] > 900,
            "alerts": [e for e in store.rows("event") if not e["acknowledged"]],
        }
        if cmd == "report":
            from .notice import outstanding, pending
            from .orders import report

            result.update(
                notifications=outstanding(store),
                continuation=store.get("continuation", "santa"),
                orders=report(store),
                pendingHandoffs=len(pending(store)),
                active=[e for e in store.rows("watch") if e["issue"]],
                tasks=store.rows("task"),
                notes=store.rows("note"),
                audit=store.rows("audit")[-30:],
                resolutions=store.rows("resolution"),
            )
        return result
    config = store.get("meta", "config")
    if cmd == "init":
        check(not config and Path(a.root).is_absolute(), "profile_exists_or_bad_path")
        config = {"port": int(a.port), "root": str(Path(a.root).resolve())}
    check(config and 0 < config["port"] <= 65535, "unconfigured")
    if cmd == "patrol":
        store.deadlines()
    with httpx.Client(
        base_url=f"http://127.0.0.1:{config['port']}/api/",
        trust_env=False,
        follow_redirects=False,
        timeout=30,
    ) as http:
        api = Platform(
            http, config["root"], follow_workbench=cmd != "init", patrol=cmd == "patrol"
        )
        if cmd == "init":
            return store.put("meta", "config", config)
        if api.root != config["root"]:
            store.put("meta", "config", dict(config, root=api.root))
        return operate(a, store, api)


def main():
    os.umask(0o077)
    a = arguments()
    a.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(
        a.home.stat().st_uid == os.getuid() and not a.home.stat().st_mode & 0o077,
        "private_home_required",
    )
    with (
        (a.home / "lock").open("a") as lock,
        closing(sqlite3.connect(a.home / "ops.db")) as db,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX)
        store = Ledger(db)
        try:
            if a.cmd == "inbox":
                check(0 <= a.wait <= 600, "invalid_wait")
                deadline = time.monotonic() + a.wait
            result = execute(a, store)
            while a.cmd == "inbox" and not result and time.monotonic() < deadline:
                # Do not hold the writer lock while a peer is delivering a receipt.
                fcntl.flock(lock, fcntl.LOCK_UN)
                time.sleep(max(0, min(1, deadline - time.monotonic())))
                fcntl.flock(lock, fcntl.LOCK_EX)
                result = execute(a, store)
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            httpx.HTTPError,
            OSError,
            sqlite3.Error,
        ) as exc:
            error = type(exc).__name__
            if isinstance(exc, httpx.HTTPStatusError):
                error = "http_" + str(exc.response.status_code)
            if (
                type(exc) is ValueError
                and str(exc).replace("_", "").isalpha()
                and len(str(exc)) < 50
            ):
                error = str(exc)
            if a.cmd == "patrol":
                store.mark("platform", error)
            print(json.dumps({"error": error}))
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    sys.exit(main())
