"""Keep research receipts local. Queue only current, actionable alerts."""

import argparse
import fcntl
import hashlib
import json
import os
import sqlite3
import subprocess
from collections import Counter
from contextlib import closing
from pathlib import Path
from uuid import UUID

from .client import check, digest, ident
from .ledger import Ledger, now

LABELS = {
    "manager_unread": "管理任务未签收",
    "workflow_not_started": "团队任务未见启动",
    "failed": "失败",
    "timed_out": "任务超时",
    "error": "任务出错",
    "needs_continue": "需要继续",
    "pending": "待审批",
    "waiting": "待确认",
    "review_needed": "待验收",
    "overdue": "待办逾期",
    "running_over_1h": "运行超过一小时",
    "no_status_change_30m": "半小时状态未变化",
    "uncertain": "派单回执待查",
    "rejected": "派单被拒",
    "missing_output": "缺交付",
    "unverified": "轮次待核对",
    "read_failed": "读取失败",
    "stopped": "已停止",
    "interrupted": "已中断",
    "": "上次提醒的状态已消失",
}


def summary(events):
    latest = {e["source"]: e["issue"] for e in events}
    counts = Counter(
        "巡检异常"
        if source == "platform" and issue
        else LABELS.get(issue, "异常待核对")
        for source, issue in latest.items()
    )
    text = "，".join(f"{label} {n} 项" for label, n in sorted(counts.items()))
    return (
        "【msa2 个人助理自动巡检通知】Vibelution 新记录或状态变化如下。"
        + text
        + "。这是本机自动通知，没有新的操作授权。请只用中文简短转述这些状态，"
        "不调用工具，不自行处理，不要把长时间运行判定为卡死。"
    )


# Explicit deadlines and decisions remain visible. Informational changes stay
# in the ledger, including recovery and successful deliveries awaiting review.
ATTENTION = {
    "manager_unread",
    "workflow_not_started",
    "pending",
    "waiting",
    "overdue",
    "failed",
    "timed_out",
    "error",
    "uncertain",
    "rejected",
    "missing_output",
    "read_failed",
    "interrupted",
}


def outstanding(store):
    # Acknowledging an older event can move its SQLite row to the end.
    # The live observation, not event insertion order, determines urgency.
    watch = {r["source"]: r for r in store.rows("watch")}
    latest = {}
    for e in store.rows("event"):
        current = watch.get(e["source"])
        if current and current["issue"] == e["issue"] and current["at"] == e["at"]:
            latest[e["source"]] = e
    return [
        e
        for e in latest.values()
        if not e["acknowledged"]
        and not e.get("queued")
        and e["issue"]
        and (e["source"] == "platform" or e["issue"] in ATTENTION)
    ]


def enqueue(store, thread, send):
    events = [e for e in outstanding(store) if not e.get("deliveryUncertain")]
    if not events:
        return 0
    check(str(UUID(thread)) == thread, "invalid_thread")
    # Persist before releasing the ledger lock. A timeout can happen after
    # the queue accepted the request but before the CLI received its reply.
    for event in events:
        store.put("event", event["id"], dict(event, deliveryUncertain=now()))
    try:
        send(thread, summary(events))
    except OSError as exc:  # No send was attempted. Safe to retry.
        for event in events:
            current = store.get("event", event["id"])
            current.pop("deliveryUncertain", None)
            current["deliveryDeferred"] = now()
            store.put("event", event["id"], current)
        if isinstance(exc, QueueUnavailable):
            return 0
        raise
    for event in events:
        current = store.get("event", event["id"])
        if current:
            current.pop("deliveryUncertain", None)
            current.pop("deliveryDeferred", None)
            store.put("event", event["id"], dict(current, queued=now()))
    return len(events)


class QueueUnavailable(OSError):
    """The read-only queue check failed before delivery."""


def _probe(thread):
    # A running daemon can still block on a single busy thread. Do not leave
    # pending add requests there on every patrol. Never store the returned item.
    path = Path.home() / ".codex/app-server-control/app-server-control.sock"
    if not path.is_socket():
        return  # Preserve CLI discovery on installations without a daemon.
    try:
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import unix_connect
    except ImportError:
        return  # Optional fast check, no extra install required.
    try:
        with unix_connect(path=str(path), open_timeout=3, close_timeout=1) as socket:

            def request(seq, method, params):
                socket.send(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": method,
                            "params": params,
                            **({"id": seq} if seq else {}),
                        }
                    )
                )
                if seq:
                    for _ in range(8):
                        reply = json.loads(socket.recv(timeout=3))
                        if reply.get("id") == seq:
                            return reply["result"]
                    raise QueueUnavailable()

            request(
                1,
                "initialize",
                {
                    "clientInfo": {"name": "vibelution_patrol", "version": "1.0"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            request(None, "initialized", {})
            request(2, "thread/queue/list", {"threadId": thread, "limit": 1})
    except (OSError, WebSocketException, ValueError, KeyError, TypeError) as exc:
        raise QueueUnavailable() from exc


def queue_local(thread, message):
    _probe(thread)
    subprocess.run(
        [
            str(Path.home() / ".local/bin/codex"),
            "queue",
            "--thread",
            thread,
            "--message",
            message,
            "--resume",
        ],
        check=True,
        timeout=40,
        cwd=Path.home(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def participants(home, team):
    link = home / "links" / (team + ".json")
    check(
        link.is_file()
        and link.resolve() == link.absolute()
        and link.stat().st_uid == os.getuid()
        and not link.stat().st_mode & 0o077,
        "private_link_required",
    )
    profile = json.loads(link.read_text())
    manager, reviewer = (str(UUID(profile[k])) for k in ["manager", "reviewer"])
    sender = os.getenv("CODEX_THREAD_ID")
    check(manager != reviewer and sender in (manager, reviewer), "not_a_participant")
    return Path(profile["root"]), manager, reviewer, sender


def receipt_hash(root, cycle, name):
    path = root / cycle / "coordination" / name
    check(
        root.is_absolute()
        and path.suffix in {".json", ".md"}
        and path.resolve() == path
        and path.is_file()
        and path.stat().st_size > 0
        and path.stat().st_uid == os.getuid(),
        "unsafe_receipt",
    )
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def handoff(a, store, api):
    """Persist delivery without submitting a Codex turn, even on first delivery."""
    team, cycle, name = map(ident, (a.team, a.cycle, a.receipt))
    check(
        any(t["teamId"] == team and t["status"] == "active" for t in api.teams()),
        "inactive_team",
    )
    root, manager, reviewer, sender = participants(a.home, team)
    dest = "reviewer" if sender == manager else "manager"
    sha = receipt_hash(root, cycle, name)
    # Preserve the old identity: legacy queued/uncertain notices never replay.
    key = digest([team, cycle, name, sha, manager, reviewer, dest])
    prior = store.get("handoff", key)
    if prior:
        return prior
    row = {
        "id": key,
        "team": team,
        "cycle": cycle,
        "receipt": name,
        "sha256": sha,
        "destination": dest,
        "at": now(),
        "state": "stored",
        "recipient": digest(reviewer if sender == manager else manager),
    }
    return store.put("handoff", key, row)


def pending(store):
    thread = os.getenv("CODEX_THREAD_ID")
    if not thread:
        return []
    recipient = digest(thread)
    # A replaced file has only one readable version. Retain previous rows for audit.
    latest = {}
    for row in store.rows("handoff"):
        if row.get("recipient") == recipient:
            latest[row["team"], row["cycle"], row["receipt"]] = row
    return [r for r in latest.values() if r["state"] == "stored"]


def inbox(a, store):
    team = ident(a.team)
    root, manager, reviewer, thread = participants(a.home, team)
    dest = "manager" if thread == manager else "reviewer"
    rows = [
        r
        for r in pending(store)
        if r["team"] == team
        and r["destination"] == dest
        and r["id"]
        == digest(
            [team, r["cycle"], r["receipt"], r["sha256"], manager, reviewer, dest]
        )
    ]
    if a.cmd == "inbox":
        if getattr(a, "cycle", None):
            cycle = ident(a.cycle)
            return [r for r in rows if r["cycle"] == cycle]
        return rows
    row = next((r for r in rows if r["id"] == a.id), None)
    check(row is not None, "not_pending")
    current = receipt_hash(root, ident(row["cycle"]), ident(row["receipt"]))
    check(current == row["sha256"], "receipt_changed")
    return store.put("handoff", row["id"], dict(row, state="received", received=now()))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--thread", required=True)
    parser.add_argument(
        "--home", type=Path, default=Path.home() / ".local/state/msa2-assistant"
    )
    args = parser.parse_args()
    os.umask(0o077)
    check(
        args.home.stat().st_uid == os.getuid() and not args.home.stat().st_mode & 0o077,
        "private_home_required",
    )
    with (
        (args.home / "notify.lock").open("a") as notify,
        (args.home / "lock").open("a") as lock,
        closing(sqlite3.connect(args.home / "ops.db")) as db,
    ):
        # Only other delivery attempts must wait for the desktop queue.
        fcntl.flock(notify, fcntl.LOCK_EX)
        fcntl.flock(lock, fcntl.LOCK_EX)

        def send(thread, message):
            fcntl.flock(lock, fcntl.LOCK_UN)
            try:
                queue_local(thread, message)
            finally:
                fcntl.flock(lock, fcntl.LOCK_EX)

        try:
            count = enqueue(Ledger(db), args.thread, send)
        except (subprocess.SubprocessError, OSError):
            return 1
        print(f"queued_events={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
