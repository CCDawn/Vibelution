"""Shared operator-side submission journal. Failover ends before the first write."""

from __future__ import annotations

import hashlib
import re
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from core.infrastructure.canonical_json import sha256_hex
from core.infrastructure.file_lock import cross_process_file_lock

from . import receipts, study_store


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def identity(name: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
        raise ValueError("需要明确指定 Kaggle 用户名")
    return digest(name.lower().encode())


@dataclass(frozen=True)
class Candidate:
    slug: str
    account: str  # digest only
    csvSha256: str
    scoringKey: str
    localScore: int
    deadline: str

    @property
    def approval(self):
        return sha256_hex(asdict(self))

    def preview(self):
        return {**asdict(self), "approval": self.approval}


def available(channels, slug, account_hash, *, sending):
    """Probe only. Never leak browser/API errors or select a different identity."""
    for name in ("api", "embedded", "desktop"):
        for channel in channels:
            if channel.name != name:
                continue
            try:
                state = channel.probe(slug)
                if identity(state["account"]) != account_hash:
                    continue
                if sending and (
                    state["entered"] is not True
                    or type(state["remaining"]) is not int
                    or state["remaining"] <= 1
                ):
                    continue
                yield channel
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                continue


def _ref(value):
    if type(value) in (str, int) and re.fullmatch(r"[1-9]\d{0,18}", str(value)):
        return int(value)
    return None


class Dispatch:
    def __init__(self, ledger: Path, channels):
        self.path = ledger
        self.channels = tuple(channels)

    def _read(self):
        rows = study_store.read(self.path) if self.path.exists() else {}
        if not isinstance(rows, dict) or any(
            k != r["intentId"]
            or r["status"] not in receipts.PENDING | receipts.SCORED | {"failed"}
            for k, r in rows.items()
        ):
            raise ValueError("提交账本异常，禁止重传")
        return rows

    def send_once(self, candidate, raw, account, approval):
        if (
            identity(account) != candidate.account
            or candidate.csvSha256 != digest(raw)
            or candidate.approval != approval
        ):
            raise PermissionError("授权与当前账号、计分依据或文件不符")
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with cross_process_file_lock(self.path, timeout=0):
            rows = self._read()
            for old in rows.values():
                if old["slug"] != candidate.slug:
                    continue
                if old["account"] != candidate.account:
                    raise PermissionError("同场比赛已绑定其他账号")
                if old["intentId"] == approval:
                    return old
                if old["status"] in receipts.PENDING | {"mismatch"}:
                    raise PermissionError("先核对未决回执或评分偏差")
                if old["csvSha256"] == candidate.csvSha256:
                    raise PermissionError("文件已发送")
                if (
                    old["status"] == "scored"
                    and old["localScore"] <= candidate.localScore
                ):
                    raise PermissionError("候选未改善历史已核验成绩")
            channel = next(
                available(
                    self.channels, candidate.slug, candidate.account, sending=True
                ),
                None,
            )
            if not channel:
                raise PermissionError("未找到已报名、身份相符且有剩余额度的通道")
            if (
                datetime.fromisoformat(candidate.deadline) - datetime.now(UTC)
            ).total_seconds() <= 900:
                raise PermissionError("距离截止不足 15 分钟")
            row = rows[approval] = {
                **asdict(candidate),
                "intentId": approval,
                "source": "official",
                "mark": "vbl-" + uuid.uuid4().hex + "-" + candidate.csvSha256[:16],
                "channel": channel.name,
                "at": time.time(),
                "ref": None,
                "status": "sending",
            }
            # Crash after this point, even before receiving a ref, requires lookup.
            study_store.write(self.path, rows)
            try:
                ref = _ref(
                    channel.submit(candidate.slug, raw, row["mark"], account=account)
                )
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                ref = None
            row.update(ref=ref, status="pending" if ref else "unknown")
            study_store.write(self.path, rows)
            return row

    def reconcile(self, approval, account):
        with cross_process_file_lock(self.path, timeout=0):
            rows = self._read()
            row = rows[approval]
            if identity(account) != row["account"]:
                raise PermissionError("回执账号不匹配")
            if row["status"] not in receipts.PENDING:
                return row
            for channel in available(
                self.channels, row["slug"], row["account"], sending=False
            ):
                try:
                    reply = channel.lookup(row["slug"], row["mark"])
                    if not reply:
                        continue
                    observed = receipts.settle(
                        row,
                        {**reply, "ref": _ref(reply["ref"])},
                        verified_mark=row["mark"]
                        if channel.name in ("embedded", "desktop")
                        and reply["ref"] == ""
                        else None,
                    )
                except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                    continue
                if observed["status"] == "unknown":
                    continue
                rows[approval] = {
                    **observed,
                    "checkedVia": channel.name,
                    "checkedAt": time.time(),
                }
                study_store.write(self.path, rows)
                return rows[approval]
            return {**row, "status": "unknown"}
