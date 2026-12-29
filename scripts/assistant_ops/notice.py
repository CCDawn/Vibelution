"""Queue one data-minimized reminder per group of assistant events on this host."""

import argparse
import fcntl
import os
import sqlite3
import subprocess
from collections import Counter
from contextlib import closing
from pathlib import Path
from uuid import UUID

from .client import check
from .ledger import Ledger, now

LABELS = {
    "failed": "失败",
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


def enqueue(store, thread, send):
    events = [
        e for e in store.rows("event") if not e["acknowledged"] and not e.get("queued")
    ]
    if not events:
        return 0
    check(str(UUID(thread)) == thread, "invalid_thread")
    send(thread, summary(events))
    for event in events:
        store.put("event", event["id"], dict(event, queued=now()))
    return len(events)


def queue_local(thread, message):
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
        (args.home / "lock").open("a") as lock,
        closing(sqlite3.connect(args.home / "ops.db")) as db,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            count = enqueue(Ledger(db), args.thread, queue_local)
        except (subprocess.SubprocessError, OSError):
            return 1
        print(f"queued_events={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
