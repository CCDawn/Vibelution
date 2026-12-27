"""Host-only verification and review references for a single campaign."""

from __future__ import annotations

import hashlib
import json

from core.infrastructure.canonical_json import canonical_json, sha256_hex
from core.research.kaggle import cpu, squares
from core.web.services.research_batch_service import ResearchBatchArtifactError

OUTPUTS = {"submission.csv": "text/csv", "evaluation.json": "application/json"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def covered(report: squares.Evaluation) -> list[int]:
    return [n for n, side in enumerate(report.sides, 1) if side is not None]


def validate_spec(job, experiment):
    spec = job["spec"]
    plan = spec["config"]
    if (
        job["approvalEvidence"]["source"] != "research_ledger_service.get_experiment"
        or spec["experimentSpecDigest"] != experiment["specDigest"]
        or experiment["specDigest"] != sha256_hex(plan)
        or experiment["spec"] != plan
        or spec["baseCheckpointHash"] != plan["initialLayoutSha256"]
        or spec["codeCommit"] != "sha256:" + plan["codeSha256"]
    ):
        raise ValueError("作业与审批记录不匹配")
    return plan


def _binding(job):
    plan = job["spec"]["config"]
    return {
        "jobId": job["jobId"],
        "experimentId": job["experimentId"],
        "specHash": job["specHash"],
        "epoch": job["fencingEpoch"],
        "metricVersion": squares.METRIC_VERSION,
        "metricSha256": squares.SOURCE_SHA256,
        **{
            k: plan[k]
            for k in (
                "campaignId",
                "snapshotId",
                "scoringKey",
                "initialLayoutSha256",
                "codeSha256",
                "mode",
                "parentJobId",
                "seed",
            )
        },
    }


def publish(batch, job, fence, data: bytes, state: cpu.State):
    report = squares.evaluate(data)
    if not set(job["spec"]["config"]["covered"]).issubset(covered(report)):
        raise squares.CandidateError("候选缺少原布局的题目")
    record = canonical_json(
        {
            **_binding(job),
            "invocation": state.invocation,
            "cpuNs": state.cpu_ns,
            "peakBytes": state.peak_bytes,
            "evaluation": report.model_dump(mode="json"),
        }
    ).encode()
    for kind, source in (("submission.csv", data), ("evaluation.json", record)):
        item = batch.publish_artifact(
            **fence,
            kind=kind,
            media_type=OUTPUTS[kind],
            source=source,
            expected_sha256=digest(source),
        )
        if (
            item["leaseId"] != fence["lease_id"]
            or item["fencingEpoch"] != fence["fencing_epoch"]
        ):
            raise ResearchBatchArtifactError("产物来自旧租约")
    return batch.complete_job(**fence)


def verified(batch, job):
    if job["status"] != "succeeded":
        raise ValueError("无已完成的作业")
    scope = {"team_id": job["teamId"], "job_id": job["jobId"]}
    manifest = batch.get_artifact_manifest(**scope)
    artifacts = {item["kind"]: item for item in manifest["artifacts"]}
    if artifacts.keys() != OUTPUTS.keys() or any(
        item["specHash"] != job["specHash"]
        or item["fencingEpoch"] != job["fencingEpoch"]
        or item["mediaType"] != OUTPUTS[kind]
        or item["workerId"] != job["workerId"]
        for kind, item in artifacts.items()
    ):
        raise ResearchBatchArtifactError("产物清单不匹配")
    raw = batch.read_artifact(
        **scope, artifact_id=artifacts["evaluation.json"]["artifactId"]
    )
    record = json.loads(raw)
    report = squares.Evaluation.model_validate(record.pop("evaluation"))
    if (
        report.csvSha256 != artifacts["submission.csv"]["sha256"]
        or report.evaluator != squares.EVALUATOR
        or any(record.get(k) != v for k, v in _binding(job).items())
    ):
        raise ResearchBatchArtifactError("评分记录与作业不匹配")
    receipt = {
        **record,
        "evaluator": report.evaluator,
        "source": report.source,
        "score": report.score,
        "csvSha256": report.csvSha256,
        "rows": report.rows,
        "accepted": report.accepted,
        "missing": report.missing,
        "invalid": report.invalid,
        "manifestHash": manifest["manifestHash"],
        "evaluationSha256": digest(raw),
        "csvArtifactId": artifacts["submission.csv"]["artifactId"],
    }
    return receipt, report


def review(batch, ledger, job):
    receipt, report = verified(batch, job)
    sync = job["ledgerSync"]["submit"]
    experiment = ledger.get_experiment(
        team_id=job["teamId"], experiment_id=job["experimentId"]
    )
    validate_spec(job, experiment)
    if sync["status"] != "synced" or experiment["status"] not in {
        "awaiting_review",
        "reviewed",
        "accepted",
    }:
        raise ValueError("没有可用的送审记录")
    events = ledger.list_events(
        team_id=job["teamId"],
        aggregate_type="experiment",
        aggregate_id=job["experimentId"],
    )
    if not any(
        e["eventId"] == sync["eventId"]
        and e["eventType"] == "experiment.submitted_for_review"
        for e in events
    ):
        raise ValueError("送审事件不匹配")
    return {
        **receipt,
        "eventId": sync["eventId"],
        "reviewStatus": experiment["status"],
    }, report
