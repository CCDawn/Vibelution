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
from . import campaigns, council, evolution, native_run, submission_store, trials

_TERMINAL = {"completed", "stopped"}


def _now():
    return datetime.now(UTC).isoformat()


def decode_state(data: bytes, campaign: str):
    """Verify the run envelope shared by the controller and the monitor."""
    saved = json.loads(data)
    state = saved["state"]
    if saved["digest"] != sha256_hex(state) or state["campaignId"] != campaign:
        raise campaigns.CampaignConflict("科研记录损坏或归属不符")
    return state


class Research:
    """One bounded series at a time per campaign. No automatic submission."""

    def __init__(self, queue, model=proposals.propose):
        self.q = queue
        self.model = model
        self.folder = queue.root / "research"
        self.file = self.folder / "current.json"
        self.should_stop = lambda: False

    def _lock(self):
        return inter_process_lock(self.folder / "control", timeout_s=90)

    def status(self):
        campaigns._root(self.q.team, self.q.project, self.q.campaign)
        if not self.file.exists():
            return {"status": "idle", "revision": 0}
        return decode_state(self.file.read_bytes(), self.q.campaign)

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

    def start(
        self,
        snapshot_id,
        key,
        *,
        rounds=3,
        expected_revision=None,
        native_agent_id=None,
        team_mode=False,
        code_mode=False,
        evolution_mode=False,
    ):
        if (
            type(rounds) is not int
            or not 1 <= rounds <= 6
            or not key.strip()
            or len(key) > 128
        ):
            raise ValueError("轮数或幂等键无效")
        if evolution_mode and not code_mode:
            raise ValueError("算法进化需要自主编程授权")
        if code_mode and not team_mode:
            raise ValueError("自主编程需要团队授权")
        if team_mode and (self.q.team != native_run.TEAM_ID or rounds != 3):
            raise ValueError("团队实验仅限 Kaggle 团队三轮授权")
        if self.q.team == native_run.TEAM_ID and native_agent_id is None:
            native_agent_id = native_run.lead_agent(self.q.team)
        with self._lock():
            old = self.status()
            action = sha256_hex({"start": key})
            if old.get("action") == action:
                if (
                    old["snapshotId"] != snapshot_id
                    or old["budget"]["rounds"] != rounds
                    or ("council" in old) != team_mode
                    or (old.get("council", {}).get("mode") == "code") != code_mode
                    or bool(old.get("council", {}).get("evolution")) != evolution_mode
                    or old.get("nativeBinding", {}).get("agentId") != native_agent_id
                ):
                    raise campaigns.CampaignConflict("同一操作不能更改授权")
                return old
            if expected_revision is not None and expected_revision != old["revision"]:
                raise campaigns.CampaignConflict("课题版本已变更")
            if old["status"] not in _TERMINAL | {"idle"}:
                raise campaigns.CampaignConflict("已有科研运行")
            if old.get("nativeDecision"):
                raise campaigns.CampaignConflict("上一次原生任务仍待核对")
            binding = (
                native_run.bind(self.q.team, native_agent_id)
                if native_agent_id
                else None
            )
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
                "provider": native_run.PROVIDER if binding else proposals.PROVIDER,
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
            if binding:
                state.update(
                    nativeBinding=binding, nativeDecision=None, nativeAttempts=[]
                )
            if team_mode:
                council.initialize(state, old)
                if code_mode:
                    from . import algorithm

                    algorithm.initialize(state)
                    if evolution_mode:
                        evolution.initialize(state, old, self.folder)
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
            if (
                s["provider"] == native_run.PROVIDER
                and s["authorizedBy"] != require_server_operator().operator_id
            ):
                raise PermissionError("command_forbidden")
            prior = s["commands"].get(key)
            if prior:
                if prior != [action, revision]:
                    raise campaigns.CampaignConflict("命令标识冲突")
                return s
            if revision != s["revision"] or s["status"] in _TERMINAL:
                raise campaigns.CampaignConflict("版本已更新或运行已结束")
            if action == "resume" and s["status"] not in {"paused", "blocked"}:
                raise campaigns.CampaignConflict("运行未暂停")
            if action == "resume" and s["reason"] == "native_usage_unknown":
                raise campaigns.CampaignConflict("原生任务用量仍待核对")
            if action == "resume" and (s.get("nativeDecision") or {}).get(
                "cancelReason"
            ):
                raise campaigns.CampaignConflict("原生任务正在取消")
            s["commands"][key] = [action, revision]
            if action == "stop":
                p = s["pending"]
                for active in (p, s.pop("peer", None)):
                    if active and evolution.cancel(self.q, s, active):
                        s["budget"]["spentSeconds"] += trials.SECONDS
                        s["budget"]["unknownCpuJobs"] += 1
                if p and p.get("choice"):
                    evolution.mark_cancelled(s)
                s["budget"]["reservedSeconds"] = 0
                s["interrupted"] = p
                s["pending"] = None
                if s.get("nativeDecision"):
                    s["nativeDecision"]["cancelReason"] = "operator_stop"
                s["status"] = "stopped"
                s["reason"] = "operator_stop"
            else:
                s["status"] = "paused" if action == "pause" else "running"
                s["reason"] = ""
                if action == "resume" and (attempt := s.get("nativeDecision")):
                    attempt.pop("failure", None)
                    attempt["status"] = "running" if attempt["turnId"] else "reserved"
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
                    "verificationRunId",
                )
            }
            | (
                {"nativeTaskId": r["nativeReceipt"]["taskId"]}
                if r.get("nativeReceipt")
                else {}
            )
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
        if (
            s.get("council", {}).get("evolution")
            and s.get("controls")
            and s["controls"][-1].get("verificationRunId")
        ):
            reference = s["controls"][-1]
            data["profile"]["lastComparison"] = {
                "startingScore": reference["before"],
                "fixedScore": reference["score"],
                "bestCandidateScore": history[-1]["score"],
                "fixedImprovedPuzzles": reference.get("changed", [])[:16],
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
        if "council" in s:
            evidence = council.evidence(s, evidence)
        b["calls"] += 1
        s["reservation"] = evidence
        if s["provider"] == native_run.PROVIDER:
            s["nativeDecision"] = native_run.intent(s, evidence)
        self._save(s, "model_reserved")
        return evidence

    def _apply(self, evidence, decision, usage):
        with self._lock():
            s = self.status()
            return self._apply_locked(s, evidence, decision, usage)

    def _apply_locked(self, s, evidence, decision, usage, *, receipt=None):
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
        solver = decision.solver
        if evidence.get("mode") == "code":
            from core.research.kaggle.algorithm_driver import prepare

            solver = prepare(solver, decision.targets)
        code = trials.package(self.folder, solver)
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
            **({"arm": "adaptive"} if "council" in s else {}),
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
        if receipt is not None:
            s["pending"]["nativeReceipt"] = receipt
        if evidence.get("evolution"):
            evolution.plan(s, self.folder)
        return self._save(s, "experiment_planned")

    def _advance(self, s):
        trial = s["pending"]
        b = s["budget"]
        if s.get("peer") and not trial["jobId"]:
            return evolution.launch(self, s)
        recovered = None
        if not trial["jobId"] and trial.get("dispatchStarted"):
            recovered = native_run.find_dispatched_job(self.q, s)
            if recovered and recovered["status"] != "queued":
                trial.update(
                    jobId=recovered["jobId"], experimentId=recovered["experimentId"]
                )
                self._save(s, "experiment_dispatch_recovered")
        if not trial["jobId"]:
            if s["status"] == "paused":
                return s
            if (
                time.time() + trials.SECONDS > b["deadline"]
                or b["spentSeconds"] + b["reservedSeconds"] > b["maxSolverSeconds"]
            ):
                if recovered:
                    self.q.cancel(recovered["jobId"])
                return self._halt(s, "budget_exhausted")
            if s["provider"] == native_run.PROVIDER and not trial.get(
                "dispatchStarted"
            ):
                trial["dispatchStarted"] = True
                self._save(s, "experiment_dispatch_reserved")
            job = trials.dispatch(self.q, self.folder, s)
            trial.update(
                jobId=job["jobId"],
                experimentId=job["experimentId"],
                started=time.time(),
            )
            if trial.get("choice"):
                evolution.running(s, trial)
            return self._save(s, "experiment_dispatched")
        job = self.q.poll(trial["jobId"])
        if job["status"] == "running":
            return s
        if job["status"] == "succeeded" and s["provider"] == native_run.PROVIDER:
            from .verification_workflow import ensure_verified

            verification_run_id = ensure_verified(self.q, s, job)
            if verification_run_id is None:
                return s
            trial["verificationRunId"] = verification_run_id
        assessment = trials.assess(self.q, s, job)
        trial.update(assessment, finishedAt=_now())
        b["spentSeconds"] += trials.SECONDS
        b["reservedSeconds"] -= trials.SECONDS
        b["cpuNs"] += assessment["cpuNs"] or 0
        b["unknownCpuJobs"] += int(assessment["cpuNs"] is None)
        if trial.get("choice"):
            trial = evolution.collect(s, trial)
            if trial is None:
                return self._save(s, "candidate_assessed")
        if "council" in s:
            trial = council.pair(s, trial, self.folder)
            if trial is None:
                return self._save(s, "control_planned")
        feedback = submission_store.feedback(self.q, s["scoringKey"])
        if (
            s.get("council", {}).get("evolution")
            and s["controls"][-1]["outcome"] == "failed"
        ) or (feedback and feedback["comparison"] == "outside_tolerance"):
            trial["promotionBlocked"] = True
        elif trial["outcome"] == "gain":
            s["best"] = {k: trial[k] for k in ("jobId", "score", "csvSha256")}
        if trial["outcome"] != "failed":
            s["validation"] = trial["decision"]["validation"]
        s["history"].append(trial)
        s["pending"] = None
        return self._save(s, "experiment_assessed")

    def _close_native(self, s, receipt, decision, reason):
        attempt = s["nativeDecision"]
        cancellation = attempt.get("cancelReason")
        if "council" in s and not (reason or cancellation or s["status"] == "stopped"):
            try:
                decision = council.accept(s, decision)
            except (KeyError, ValueError):
                decision = None
                reason = "native_invalid_decision"
        outcome = "discarded" if cancellation else ("failed" if reason else "completed")
        receipt.update(status=outcome)
        if cancellation or reason:
            receipt["failure"] = cancellation or reason
        if decision is not None and not cancellation:
            receipt["decision"] = decision.model_dump(exclude={"solver"})
        s["nativeAttempts"].append(receipt)
        s["nativeDecision"] = None
        usage = {
            "input_tokens": receipt.get("inputTokens", 0),
            "output_tokens": receipt.get("outputTokens", 0),
        }
        if (
            "council" in s
            and not (cancellation or s["status"] == "stopped")
            and (
                (not reason and decision is None)
                or (reason == "native_invalid_decision" and council.retry(s, receipt))
            )
        ):
            s["budget"]["inputTokens"] += usage["input_tokens"]
            s["budget"]["outputTokens"] += usage["output_tokens"]
            s["reservation"] = None
            return self._save(s, "council_retry" if reason else "council_answer")
        if s["status"] == "stopped" or cancellation or reason:
            s["budget"]["inputTokens"] += usage["input_tokens"]
            s["budget"]["outputTokens"] += usage["output_tokens"]
            s["reservation"] = None
            if s["status"] == "stopped":
                return self._save(s, "decision_discarded")
            if receipt.get("usageKnown") is False:
                return self._halt(s, "native_usage_unknown", blocked=True)
            return self._halt(s, cancellation or reason, blocked=not cancellation)
        return self._apply_locked(s, s["reservation"], decision, usage, receipt=receipt)

    def _step_native(self, s):
        attempt = s["nativeDecision"]
        evidence = s["reservation"]
        if time.time() >= attempt["deadline"] and not attempt.get("cancelReason"):
            attempt["cancelReason"] = "budget_exhausted"
            self._save(s, "native_deadline_expired")
        cancelling = attempt.get("cancelReason")
        # Every create/submit is preceded by durable campaign intent. A paused
        # or cancelled intent only reads admission, even after a lost ACK.
        if not attempt["sessionId"] and not cancelling and s["status"] == "running":
            attempt["sessionId"] = native_run.create(attempt)
            self._save(s, "native_session_created")
        if not attempt["turnId"] and attempt["sessionId"]:
            if turn := native_run.lookup(attempt, evidence):
                attempt.update(turnId=turn, originTurnId=turn, status="running")
                self._save(s, "native_dispatch_recovered")
            elif not cancelling and s["status"] == "running":
                turn = native_run.submit(self.q.team, attempt, evidence)
                attempt.update(turnId=turn, originTurnId=turn, status="running")
                self._save(s, "native_dispatched")
        if not attempt["turnId"]:
            if cancelling:
                return self._close_native(s, native_run.project(attempt), None, "")
            return s
        result = native_run.snapshot(attempt)
        address = native_run.address(attempt, result)
        if any(attempt.get(key) != value for key, value in address.items()):
            attempt.update(address)
            self._save(s, "native_turn_recovered")
        if result.get("terminal"):
            decision, receipt, reason = native_run.settle(attempt, result)
            return self._close_native(s, receipt, decision, reason)
        if cancelling and attempt.get("stopRequestedTurn") != attempt["turnId"]:
            native_run.stop(attempt)
            attempt.update(stopRequestedTurn=attempt["turnId"], status="cancelling")
            self._save(s, "native_stop_requested")
        return s

    def _reconcile_native(self, s):
        try:
            if s["status"] == "running":
                self._guard(s)
            return self._step_native(s)
        except (ValueError, RuntimeError, OSError, campaigns.CampaignConflict) as exc:
            # Admission may have committed before reporting an error. Keep the
            # intent and original key for a later lookup or explicit stop.
            # Do not persist a half-settled model receipt if planning failed.
            s = self.status()
            attempt = s["nativeDecision"]
            attempt.update(
                status="blocked",
                failure=str(exc)
                if isinstance(exc, native_run.NativeDecisionError)
                else "native_verification_required",
            )
            if s["status"] == "stopped":
                return self._save(s, "native_stop_unconfirmed")
            return self._halt(s, attempt["failure"], blocked=True)

    def step(self):
        with inter_process_lock(self.folder / "driver", timeout_s=0):
            with self._lock():
                s = self.status()
                if s.get("nativeDecision") and s["status"] in {
                    "running",
                    "paused",
                    "stopped",
                }:
                    return self._reconcile_native(s)
                if (
                    s["status"] == "paused"
                    and s["pending"]
                    and (s["pending"]["jobId"] or s["pending"].get("dispatchStarted"))
                ):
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
                if s.get("nativeDecision"):
                    return self._reconcile_native(s)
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

    def drive(self, should_stop=lambda: False):
        while not should_stop():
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
                    if s["status"] == "running" or (
                        s["status"] == "paused" and s["provider"] == native_run.PROVIDER
                    ):
                        self._halt(s, "verification_required", blocked=True)
                return
            draining = (
                state["status"] == "paused"
                and state["pending"]
                and state["pending"]["jobId"]
            )
            attempt = state.get("nativeDecision") or {}
            native_draining = (
                state["status"] in {"paused", "stopped"}
                and attempt.get("turnId")
                and attempt.get("status") != "blocked"
            )
            if state["status"] != "running" and not draining and not native_draining:
                return
            if attempt or (state["pending"] and state["pending"]["jobId"]):
                time.sleep(0.35)
