"""One durable submission ledger per installation, outside any team's project."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager

from core.infrastructure.atomic_io import atomic_write_json
from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import receipts

from ..research_projects import formal_team_workspace_root
from ..research_runtime.operator_authorization import require_server_operator
from ..storage_durability import inter_process_lock
from . import campaigns


def ledger(teams_root):
    return teams_root.parent / "kaggle-submissions" / "v1.json"


def location(q):
    campaigns._root(q.team, q.project, q.campaign)
    return ledger(formal_team_workspace_root(q.team).parent)


def read(path):
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_bytes())
        rows = doc["intents"]
        if (
            not isinstance(rows, dict)
            or doc["digest"] != sha256_hex(rows)
            or any(row["intentId"] != key for key, row in rows.items())
        ):
            raise ValueError
        return rows
    except (ValueError, TypeError, KeyError) as exc:
        raise campaigns.CampaignConflict("提交记录损坏，禁止重传") from exc


def scope(q):
    return {"teamId": q.team, "researchProjectId": q.project, "campaignId": q.campaign}


def belongs(q, row):
    return all(row[k] == v for k, v in scope(q).items())


def owner(q, row):
    if not belongs(q, row) or row["operator"] != require_server_operator().operator_id:
        raise PermissionError("command_forbidden")


def public(row):
    return {
        k: row[k]
        for k in (
            "intentId",
            "status",
            "source",
            "jobId",
            "csvSha256",
            "snapshotId",
            "runId",
            "ref",
            "localScore",
            "publicScore",
            "comparison",
            "absoluteDifference",
            "displayUnit",
            "expiresAt",
            "updatedAt",
            "remainingBefore",
            "scoringKey",
        )
        if k in row
    }


def save(path, rows, row):
    previous = rows.get(row["intentId"], {})
    if previous.get("ref") and previous["ref"] != row.get("ref"):
        raise campaigns.CampaignConflict("远端编号不可替换")
    if row.get("ref") and any(
        x.get("ref") == row["ref"] and x["intentId"] != row["intentId"]
        for x in rows.values()
    ):
        raise campaigns.CampaignConflict("远端编号已有归属")
    if previous == row:
        return row
    now = time.time()
    row = {
        **row,
        "updatedAt": now,
        "events": [
            *previous.get("events", []),
            {"at": now, "status": row["status"], "ref": row.get("ref")},
        ],
    }
    rows[row["intentId"]] = row
    atomic_write_json(
        path, {"digest": sha256_hex(rows), "intents": rows}, strict_replace=True
    )
    campaigns._event(
        row["campaignId"],
        "submission_" + row["status"],
        "succeeded",
        intentId=row["intentId"],
        jobId=row["jobId"],
        ref=row.get("ref"),
    )
    return row


@contextmanager
def transaction(q):
    path = location(q)
    # atomic_write_json separately takes v1.json.lock for replacement.
    with inter_process_lock(path.parent / "transaction", timeout_s=30):
        yield path, read(path)


def feedback(q, scoring_key):
    relevant = [
        row
        for row in read(location(q)).values()
        if belongs(q, row)
        and row["source"] == "official"
        and row["scoringKey"] == scoring_key
        and row["status"] in receipts.SCORED
    ]
    return (
        receipts.feedback(max(relevant, key=lambda row: row["updatedAt"]))
        if relevant
        else None
    )
