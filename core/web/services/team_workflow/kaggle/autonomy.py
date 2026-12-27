"""Single-writer local research controller. One durable intent per external action."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime

from core.infrastructure.atomic_io import atomic_write_json
from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.decisions import allocation
from core.research.kaggle import proposals
from core.web.services.research_batch_service import ResearchBatchError
from core.web.services.research_ledger_service import ResearchLedgerError

from ..research_runtime.operator_authorization import require_server_operator
from ..storage_durability import inter_process_lock
from . import campaigns, submission_store, trials

_TERMINAL = {"completed", "stopped"}


def _now():
    return datetime.now(UTC).isoformat()


class Research:
    """One bounded series at a time per campaign. No automatic submission."""

    def __init__(self, queue, model=proposals.propose):
        self.q = queue
        self.model = model
        self.folder = queue.root / "research"
        self.file = self.folder / "current.json"

    def _lock(self):
        return inter_process_lock(self.folder / "control", timeout_s=90)

    def status(self):
        campaigns._root(self.q.team, self.q.project, self.q.campaign)
        if not self.file.exists():
            return {"status": "idle", "revision": 0}
        saved = json.loads(self.file.read_bytes())
        state = saved["state"]
        if (
            saved["digest"] != sha256_hex(state)
            or state["campaignId"] != self.q.campaign
        ):
            raise campaigns.CampaignConflict("科研记录损坏或归属不符")
        return state

    def _save(self, s, event):
        s["revision"] += 1
        s["updatedAt"] = _now()
        s["events"].append(
            {"revision": s["revision"], "at": s["updatedAt"], "event": event}
        )
        atomic_write_json(
            self.file, {"state": s, "digest": sha256_hex(s)}, strict_replace=True
        )
        campaigns._event(
            self.q.campaign,
            event,
            "succeeded",
            runId=s["runId"],
            revision=s["revision"],
        )
        return s

    def start(self, snapshot_id, key, *, rounds=3, expected_revision=None):
        if (
            type(rounds) is not int
            or not 1 <= rounds <= 6
            or not key.strip()
            or len(key) > 128
        ):
            raise ValueError("轮数或幂等键无效")
        with self._lock():
            old = self.status()
            action = sha256_hex({"start": key})
            if old.get("action") == action:
                if (
                    old["snapshotId"] != snapshot_id
                    or old["budget"]["rounds"] != rounds
                ):
                    raise campaigns.CampaignConflict("同一操作不能更改授权")
                return old
            if expected_revision is not None and expected_revision != old["revision"]:
                raise campaigns.CampaignConflict("课题版本已变更")
            if old["status"] not in _TERMINAL | {"idle"}:
                raise campaigns.CampaignConflict("已有科研运行")
            if old.get("reservation"):
                # A stopped model call may still be returning. Its reply belongs
                # to the old grant, never to a newly authorized series.
                try:
                    with inter_process_lock(self.folder / "driver", timeout_s=0):
                        pass
                except BlockingIOError as exc:
                    raise campaigns.CampaignConflict("上一次模型调用仍在结束") from exc
            archive = self.folder / "archive"
            if (archive / (action + ".json")).exists():
                raise campaigns.CampaignConflict("旧运行已归档")
            view = self.q._view()
            campaigns._expect(view, snapshot_id)
            if not view.localScoring or not view.latest:
                raise ValueError("需要可复算的初始候选")
            if old["status"] != "idle":
                atomic_write_json(
                    archive / (old["action"] + ".json"), old, strict_replace=True
                )
            base = {
                "score": view.latest.score,
                "csvSha256": view.latest.csvSha256,
                "jobId": None,
            }
            incumbent = base
            if old.get("snapshotId") == snapshot_id and old.get("baseline") == base:
                incumbent = old["best"]
                trials.report(self.q, incumbent)
            now = time.time()
            state = {
                "teamId": self.q.team,
                "researchProjectId": self.q.project,
                "authorizedBy": require_server_operator().operator_id,
                "provider": proposals.PROVIDER,
                "action": action,
                "runId": "kg-" + uuid.uuid4().hex,
                "revision": old["revision"],
                "campaignId": view.campaignId,
                "snapshotId": snapshot_id,
                "scoringKey": view.snapshot.scoring_key,
                "direction": view.latest.direction,
                "status": "running",
                "reason": "",
                "startedAt": _now(),
                "baseline": base,
                "best": incumbent,
                "validation": "full",
                "events": [],
                "commands": {},
                "history": [],
                "pending": None,
                "reservation": None,
                "declined": [],
                "budget": {
                    "rounds": rounds,
                    "maxCalls": rounds + 1,
                    "calls": 0,
                    "inputTokens": 0,
                    "outputTokens": 0,
                    "deadline": now
                    + (rounds + 1) * (proposals.TIMEOUT + trials.SECONDS + 60),
                    "maxSolverSeconds": rounds * trials.SECONDS,
                    "reservedSeconds": 0,
                    "spentSeconds": 0,
                    "cpuNs": 0,
                    "unknownCpuJobs": 0,
                    "submissionLimit": 0,
                },
            }
            return self._save(state, "autonomy_started")

    def command(self, action, revision, key):
        if (
            action not in {"pause", "resume", "stop"}
            or not key.strip()
            or len(key) > 128
        ):
            raise ValueError("无效操作")
        with self._lock():
            s = self.status()
            if s["status"] == "idle":
                raise campaigns.CampaignConflict("尚未启动")
            prior = s["commands"].get(key)
            if prior:
                if prior != [action, revision]:
                    raise campaigns.CampaignConflict("命令标识冲突")
                return s
            if revision != s["revision"] or s["status"] in _TERMINAL:
                raise campaigns.CampaignConflict("版本已更新或运行已结束")
            if action == "resume" and s["status"] not in {"paused", "blocked"}:
                raise campaigns.CampaignConflict("运行未暂停")
            s["commands"][key] = [action, revision]
            if action == "stop":
                p = s["pending"]
                if p and p.get("jobId"):
                    job = self.q._job(p["jobId"])
                    if job["status"] in {"running", "queued"}:
                        self.q.cancel(job["jobId"])
                    else:
                        self.q.poll(job["jobId"])
                    if self.q._paths(job)[0].exists():
                        raise campaigns.CampaignConflict("作业回收尚未确认，请重新核对")
                    s["budget"]["spentSeconds"] += s["budget"]["reservedSeconds"]
                    s["budget"]["unknownCpuJobs"] += 1
                s["budget"]["reservedSeconds"] = 0
                s["interrupted"] = p
                s["pending"] = None
                s["status"] = "stopped"
                s["reason"] = "operator_stop"
            else:
                s["status"] = "paused" if action == "pause" else "running"
                s["reason"] = ""
            return self._save(s, "autonomy_" + action)

    def _halt(self, s, reason, *, blocked=False):
        if not blocked and s["pending"] and not s["pending"]["jobId"]:
            s["budget"]["reservedSeconds"] = 0
            s["interrupted"] = s["pending"]
            s["pending"] = None
        s["status"] = "blocked" if blocked else "completed"
        s["reason"] = reason
        return self._save(s, "autonomy_" + reason)

    def _guard(self, s):
        view = self.q._view()
        if (
            not view.localScoring
            or s["snapshotId"] != view.snapshotId
            or s["scoringKey"] != view.snapshot.scoring_key
            or not view.latest
            or s["baseline"]["csvSha256"] != view.latest.csvSha256
            or s["direction"] != view.latest.direction
        ):
            raise campaigns.CampaignConflict("验证版本或初始解已更新")

    def _evidence(self, s):
        history = s["history"]
        prior = [
            {
                k: r.get(k)
                for k in (
                    "round",
                    "jobId",
                    "outcome",
                    "failure",
                    "score",
                    "delta",
                    "changed",
                    "changedCount",
                    "diagnostic",
                    "targetDelta",
                    "cpuNs",
                    "unexpected",
                )
            }
            | {
                k: r["decision"][k]
                for k in (
                    "mechanism",
                    "prediction",
                    "targets",
                    "nextIfWin",
                    "nextIfLoss",
                )
            }
            for r in history
        ]
        report = trials.report(self.q, s["best"])
        data = {
            "round": len(history) + 1,
            "roundLimit": s["budget"]["rounds"],
            "bestScore": report.score,
            "solverSeconds": trials.SECONDS,
            "uncommittedShares": allocation(history),
            "history": prior,
            "last": prior[-1] if prior else None,
            "profile": trials.profile(report),
            "declined": s["declined"],
            "validation": s["validation"],
        }
        receipt = submission_store.feedback(self.q, s["scoringKey"])
        if receipt:
            data["officialFeedback"] = receipt
        data = json.loads(json.dumps(data))
        return {"id": sha256_hex({"run": s["runId"], "evidence": data}), **data}

    def _reserve(self, s):
        b = s["budget"]
        if (
            len(s["history"]) >= b["rounds"]
            or b["calls"] >= b["maxCalls"]
            or time.time() >= b["deadline"]
        ):
            return self._halt(s, "budget_exhausted")
        if len(s["history"]) >= 3 and all(
            r["outcome"] != "gain" for r in s["history"][-3:]
        ):
            return self._halt(s, "plateau")
        evidence = self._evidence(s)
        if (
            evidence.get("officialFeedback", {}).get("comparison")
            == "outside_tolerance"
        ):
            return self._halt(s, "score_discrepancy", blocked=True)
        b["calls"] += 1
        s["reservation"] = evidence
        self._save(s, "model_reserved")
        return evidence

    def _apply(self, evidence, decision, usage):
        with self._lock():
            s = self.status()
            if s.get("reservation") != evidence:
                raise campaigns.CampaignConflict("决策意图已改变")
            b = s["budget"]
            b["inputTokens"] += usage["input_tokens"]
            b["outputTokens"] += usage["output_tokens"]
            s["reservation"] = None
            if s["status"] == "stopped":
                return self._save(s, "decision_discarded")
            if decision.evidence != evidence["id"] or any(
                not 1 <= n <= 1000 for n in decision.targets
            ):
                return self._halt(s, "unbound_decision", blocked=True)
            plan = decision.model_dump(exclude={"solver"})
            if decision.purpose == "stop":
                s["stopDecision"] = plan
                return self._halt(s, "model_stop")
            code = trials.package(self.folder, decision.solver)
            if any(
                r["codeSha256"] == code and r["input"] == s["best"]["csvSha256"]
                for r in s["history"]
            ):
                s["declined"].append(
                    {
                        "mechanism": decision.mechanism,
                        "reason": "duplicate program and input",
                    }
                )
                return self._save(s, "proposal_declined")
            if time.time() + trials.SECONDS > b["deadline"]:
                return self._halt(s, "budget_exhausted")
            b["reservedSeconds"] = trials.SECONDS
            s["pending"] = {
                "round": evidence["round"],
                "decision": plan,
                "codeSha256": code,
                "input": s["best"]["csvSha256"],
                "seed": evidence["round"],
                "usage": usage,
                "evidence": evidence,
                "jobId": None,
                "before": s["best"]["score"],
                "plannedAt": _now(),
            }
            return self._save(s, "experiment_planned")

    def _advance(self, s):
        trial = s["pending"]
        b = s["budget"]
        if not trial["jobId"]:
            if (
                time.time() + trials.SECONDS > b["deadline"]
                or b["spentSeconds"] + b["reservedSeconds"] > b["maxSolverSeconds"]
            ):
                return self._halt(s, "budget_exhausted")
            job = trials.dispatch(self.q, self.folder, s)
            trial.update(
                jobId=job["jobId"],
                experimentId=job["experimentId"],
                started=time.time(),
            )
            return self._save(s, "experiment_dispatched")
        job = self.q.poll(trial["jobId"])
        if job["status"] == "running":
            return s
        assessment = trials.assess(self.q, s, job)
        trial.update(assessment, finishedAt=_now())
        b["spentSeconds"] += b["reservedSeconds"]
        b["reservedSeconds"] = 0
        b["cpuNs"] += assessment["cpuNs"] or 0
        b["unknownCpuJobs"] += int(assessment["cpuNs"] is None)
        feedback = submission_store.feedback(self.q, s["scoringKey"])
        if feedback and feedback["comparison"] == "outside_tolerance":
            trial["promotionBlocked"] = True
        elif assessment["outcome"] == "gain":
            s["best"] = {k: trial[k] for k in ("jobId", "score", "csvSha256")}
        if assessment["outcome"] != "failed":
            s["validation"] = trial["decision"]["validation"]
        s["history"].append(trial)
        s["pending"] = None
        return self._save(s, "experiment_assessed")

    def step(self):
        with inter_process_lock(self.folder / "driver", timeout_s=0):
            with self._lock():
                s = self.status()
                if s["status"] == "paused" and s["pending"] and s["pending"]["jobId"]:
                    return self._advance(s)
                if s["status"] != "running":
                    return s
                if s["pending"] and s["pending"]["jobId"]:
                    # P2 closes a stale job without promoting its output.
                    # Do not leave an occupied unit behind on snapshot changes.
                    return self._advance(s)
                self._guard(s)
                if s["pending"]:
                    return self._advance(s)
                if s["reservation"]:
                    s["reservation"] = None
                    return self._halt(s, "unknown_model_result", blocked=True)
                evidence = self._reserve(s)
                if s["status"] != "running":
                    return s
            try:
                decision, usage = self.model(evidence)
            except proposals.ModelUnavailable:
                with self._lock():
                    s = self.status()
                    s["reservation"] = None
                    if s["status"] == "stopped":
                        return self._save(s, "decision_discarded")
                    return self._halt(s, "model_unavailable", blocked=True)
            return self._apply(evidence, decision, usage)

    def drive(self):
        while True:
            try:
                state = self.step()
            except BlockingIOError:
                return
            except (
                ValueError,
                ResearchLedgerError,
                ResearchBatchError,
                OSError,
                campaigns.CampaignConflict,
            ):
                with self._lock():
                    s = self.status()
                    if s["status"] == "running":
                        self._halt(s, "verification_required", blocked=True)
                return
            draining = (
                state["status"] == "paused"
                and state["pending"]
                and state["pending"]["jobId"]
            )
            if state["status"] != "running" and not draining:
                return
            if state["pending"] and state["pending"]["jobId"]:
                time.sleep(0.35)
