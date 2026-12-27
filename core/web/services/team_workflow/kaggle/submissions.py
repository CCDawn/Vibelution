"""One explicit grant per verified Squares CSV. Only confirm may start an upload."""

from __future__ import annotations

import re
import time
from contextvars import copy_context
from threading import Thread

from core.research.kaggle import connection, receipts, squares

from ..research_runtime.operator_authorization import require_server_operator
from ..storage_durability import inter_process_lock
from . import campaigns, results
from . import submission_store as store
from .autonomy import Research
from .jobs import KaggleJobs

Conflict = campaigns.CampaignConflict


def _candidate(q, view, run, sha):
    state = run.status()
    best = state.get("best", {})
    if (
        not view.localScoring
        or state["status"] != "completed"
        or not best.get("jobId")
        or not view.latest
        or state["baseline"]["csvSha256"] != view.latest.csvSha256
        or state["snapshotId"] != view.snapshotId
        or state["scoringKey"] != view.snapshot.scoring_key
        or sha != best["csvSha256"]
        or best["score"] >= view.latest.score - 1e-12
    ):
        raise Conflict("需要本轮通过复核且严格改善的最佳候选")
    info, report = results.review(q.batch, q.ledger, q._job(best["jobId"]))
    if (
        info["reviewStatus"] != "accepted"
        or info["csvSha256"] != sha
        or report.score != best["score"]
        or info["snapshotId"] != view.snapshotId
        or info["scoringKey"] != state["scoringKey"]
        or info["campaignId"] != view.campaignId
        or report.direction != "minimize"
    ):
        raise Conflict("审批、文件或评分依据不匹配")
    raw = q.batch.read_artifact(
        team_id=q.team, job_id=best["jobId"], artifact_id=info["csvArtifactId"]
    )
    if squares.evaluate(raw) != report:
        raise Conflict("独立复算未通过")
    return {
        "runId": state["runId"],
        "revision": state["revision"],
        "snapshotId": view.snapshotId,
        "scoringKey": state["scoringKey"],
        "jobId": best["jobId"],
        "localScore": report.score,
        "csvSha256": sha,
        "rows": report.rows,
        "manifestHash": info["manifestHash"],
    }, raw


def _preflight(frozen, live):
    if live.slug != squares.SLUG or live.blockers():
        raise Conflict("未报名、已截止、额度不足或比赛资料不完整")
    if (
        live.scoring_key != frozen.scoring_key
        or live.pages.get("rules") != frozen.pages.get("rules")
        or live.files != frozen.files
        or live.deadline != frozen.deadline
    ):
        raise Conflict("比赛资料变化，请重新核对")
    now = time.time()
    if (
        not 0 <= now - live.observedAt.timestamp() < 120
        or live.deadline.timestamp() - now <= 900
        or not 1 < live.numAllowedNow <= live.dailyLimit
        or live.finalLimit < 1
    ):
        raise Conflict("预检过期，或需保留最后一次额度与截止前 15 分钟")


def _policy(rows, row):
    for old in rows.values():
        if (
            old["intentId"] == row["intentId"]
            or old["slug"] != row["slug"]
            or old["account"] != row["account"]
            or old["status"] == "revoked"
        ):
            continue
        if old["status"] == "prepared" and old["expiresAt"] <= time.time():
            continue
        if old["status"] in receipts.PENDING | {"prepared", "mismatch"}:
            raise Conflict("该比赛仍有未核清的授权、提交或分数差异")
        if old["csvSha256"] == row["csvSha256"]:
            raise Conflict("同一文件已登记，禁止跨轮重复提交")
        if (
            old["status"] == "scored"
            and old["scoringKey"] == row["scoringKey"]
            and old["localScore"] <= row["localScore"] + 1e-12
        ):
            raise Conflict("未超过已提交的本地最佳成绩")


def _lookup(q, rows, key, sha, snapshot_id):
    row = rows.get(key)
    if row:
        store.owner(q, row)
        if row["csvSha256"] != sha or row["snapshotId"] != snapshot_id:
            raise Conflict("不可复用其他候选的请求编号")
    return row


def _observe(q, row, reply):
    with store.transaction(q) as (path, rows):
        current = rows[row["intentId"]]
        store.owner(q, current)
        return store.save(path, rows, receipts.settle(current, reply))


def _reconcile(q, row):
    if row["status"] not in receipts.PENDING:
        return row
    try:
        reply = connection.Gateway().inspect(row)
    except (OSError, connection.Unavailable):
        reply = {"status": "unknown"}
    return _observe(q, row, reply)


def _stage(q, view, key, sha, confirm):
    if not connection.configured() or view.snapshot.slug != squares.SLUG:
        raise Conflict("真实提交未启用")
    # A preflight from an expired or already superseded run cannot grant a write.
    if confirm:
        with store.transaction(q) as (_, rows):
            grant = _lookup(q, rows, key, sha, view.snapshotId)
            if (
                not grant
                or grant["status"] != "prepared"
                or grant["expiresAt"] <= time.time()
            ):
                raise Conflict("预检失效或已撤回")
    try:
        gateway = connection.Gateway()
        live, account = gateway.check()
    except (OSError, connection.Unavailable) as exc:
        raise Conflict("无法核实参赛账号或额度") from exc
    run = Research(q)
    # Both P3 and P1 mutations are fenced while verifying the exact approved bytes.
    with run._lock(), inter_process_lock(q.root.parent / "update", timeout_s=70):
        current = q._view()
        campaigns._expect(current, view.snapshotId)
        _preflight(current.snapshot, live)
        candidate, raw = _candidate(q, current, run, sha)
        with store.transaction(q) as (path, rows):
            old = _lookup(q, rows, key, sha, view.snapshotId)
            _preflight(current.snapshot, live)
            if confirm:
                if (
                    not old
                    or old["status"] != "prepared"
                    or time.time() >= old["expiresAt"]
                ):
                    raise Conflict("预检失效或已撤回")
                if old["account"] != account or any(
                    old[k] != v for k, v in candidate.items()
                ):
                    raise Conflict("账号或候选已变更")
                row = {
                    **old,
                    "status": "sending",
                    "remainingBefore": live.numAllowedNow,
                }
            elif old:
                return old
            else:
                row = {
                    **store.scope(q),
                    **candidate,
                    "intentId": key,
                    "slug": live.slug,
                    "account": account,
                    "operator": require_server_operator().operator_id,
                    "source": "official",
                    "remainingBefore": live.numAllowedNow,
                    "status": "prepared",
                    "ref": None,
                    "expiresAt": time.time() + 300,
                }
            _policy(rows, row)
            row = store.save(path, rows, row)
    if not confirm:
        return row
    # Any interruption from this point consumes the intent. Re-entry can only read.
    try:
        reply = gateway.send(row, raw)
    except (OSError, connection.Unavailable):
        reply = {"status": "unknown"}
    row = _observe(q, row, reply)
    if row["status"] in receipts.PENDING:
        watch(q, row)
    return row


def command(q, action, snapshot_id, key, sha):
    if action == "simulate":
        view = q._view()
        campaigns._expect(view, snapshot_id)
        candidate = None
        if view.localScoring:
            run = Research(q)
            candidate, _ = _candidate(q, view, run, sha)
        return receipts.simulate(view.snapshot, candidate)
    if (
        action not in {"prepare", "confirm", "revoke", "reconcile"}
        or not re.fullmatch("[0-9a-f]{32}", key)
        or not re.fullmatch("[0-9a-f]{64}", sha)
    ):
        raise ValueError("提交动作或凭据不完整")
    path = store.location(q)
    with store.transaction(q) as (_, rows):
        old = _lookup(q, rows, key, sha, snapshot_id)
        if not old and action != "prepare":
            raise Conflict("请先预检")
        if old and (
            action == "prepare" or (action == "confirm" and old["status"] != "prepared")
        ):
            return store.public(old)
    with inter_process_lock(path.parent / key, timeout_s=240):
        with store.transaction(q) as (path, rows):
            row = _lookup(q, rows, key, sha, snapshot_id)
            if row and (
                action == "prepare"
                or (action == "confirm" and row["status"] != "prepared")
            ):
                return store.public(row)
            if action == "revoke":
                if row["status"] == "prepared":
                    row = store.save(path, rows, {**row, "status": "revoked"})
                return store.public(row)
        if action == "reconcile":
            return store.public(_reconcile(q, row))
        view = q._view()
        campaigns._expect(view, snapshot_id)
        return store.public(_stage(q, view, key, sha, action == "confirm"))


def list_records(q):
    view = q._view()
    rows = store.read(store.location(q))
    visible = [store.public(r) for r in rows.values() if store.belongs(q, r)]
    return {
        "configured": connection.configured() and view.localScoring,
        "records": sorted(visible, key=lambda r: r["updatedAt"], reverse=True),
    }


def watch(q, row):
    """Bounded polling owned by the service, independent of the tab."""

    def poll():
        try:
            with inter_process_lock(
                store.location(q).parent / (row["intentId"] + "-watch"), timeout_s=0
            ):
                for delay in (1, 5, 10, 20, 40, 60, 120, 240, 300, 600):
                    time.sleep(delay)
                    result = command(
                        q,
                        "reconcile",
                        row["snapshotId"],
                        row["intentId"],
                        row["csvSha256"],
                    )
                    if result["status"] not in receipts.PENDING:
                        break
        except (Conflict, OSError, ValueError, KeyError):
            return

    Thread(
        target=copy_context().run, args=(poll,), name="kaggle-receipt", daemon=True
    ).start()


def recover(teams_root, should_stop):
    if not connection.configured():
        return
    for row in store.read(store.ledger(teams_root)).values():
        if should_stop():
            return
        if (
            row["status"] in receipts.PENDING
            and row["operator"] == require_server_operator().operator_id
        ):
            try:
                q = KaggleJobs(
                    row["teamId"], row["researchProjectId"], row["campaignId"]
                )
                if store.location(q) == store.ledger(teams_root):
                    watch(q, row)
            except (OSError, ValueError, Conflict):
                continue
