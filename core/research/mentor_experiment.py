"""Bounded CPU research methods. No code, path or device supplied by a model."""

from __future__ import annotations

import re
from collections import Counter
from math import comb

from .experiment_adapters.dispatcher import ExperimentDispatcher
from .experiment_adapters.protocol import (
    ControlledLocator,
    ExperimentContract,
    phase_result,
)
from .workflow.contracts import ResearchScopeEnvelope, sha256_hex
from .workflow.contracts.research_scope import scope_hash_for, scope_locators_for


def paired_metrics(data):
    """Recompute paired effects from anonymous, matched 0/64 tick observations."""
    for key in ("checkpoint", "source"):
        if not re.fullmatch("[a-f0-9]{64}", data[key]):
            raise ValueError("missing input digest")
    rows = data["pairs"]
    variants = ("original", "changed", "no_evidence")
    if not 1 <= len(rows) <= 3000:
        raise ValueError("invalid sample count")
    keys = set()
    totals = Counter()
    for row in rows:
        group, variant, *bits = row
        if (type(group) is not int or variant not in variants or (group, variant) in keys
                or len(bits) != 6 or any(type(b) is not bool for b in bits)):
            raise ValueError("invalid pair")
        keys.add((group, variant))
        a, b, cap_a, cap_b, first, answer = bits
        totals.update(correct0=a, correct64=b, gain=b and not a, loss=a and not b,
                      capped0=cap_a, capped64=cap_b, first_changed=first, text_changed=answer,
                      cap_to_eos=cap_a and not cap_b, eos_to_cap=cap_b and not cap_a)
    if len(keys) != len({k[0] for k in keys}) * 3:
        raise ValueError("incomplete triplets")
    n = totals["cap_to_eos"] + totals["eos_to_cap"]
    low = min(totals["cap_to_eos"], totals["eos_to_cap"])
    # Exact paired test concerns truncation only. Triplet dependence limits inference.
    p = min(1.0, 2 * sum(comb(n, i) for i in range(low + 1)) / (2 ** n))
    cap_delta = Counter()
    for group, _, _, _, cap_a, cap_b, *_ in rows:
        cap_delta[group] += int(cap_b) - int(cap_a)
    return dict(totals, pairs=len(rows), cap_exact_p=round(p, 6),
                groups=len(cap_delta), fewer_caps=sum(d < 0 for d in cap_delta.values()),
                more_caps=sum(d > 0 for d in cap_delta.values()))


class MentorExperiment:
    adapterId = "mentor_evidence"
    methodId = "mentor_evidence"
    adapterVersion = "1.0.0"

    def __init__(self, data, parent):
        self.data = data
        self.parent = parent
        self.artifact = None

    def prepare(self, scope, contract, locator):
        return phase_result("ok", plan=contract.to_dict())

    def validate(self, scope, contract, locator, *, prepared):
        plan = prepared["plan"]
        if (not scope.is_dev_or_platform() or plan["dataHash"] != sha256_hex(self.data)
                or plan["parentHash"] != sha256_hex(self.parent)
                or plan["method"] not in {"paired", "linear", "gated", "residual"}
                or plan["rate"] not in (0.02, 0.08, 0.2)):
            return phase_result("failed", reason="unapproved method, parent or input")
        return phase_result("ok")

    def execute(self, scope, contract, locator, *, prepared, validated):
        plan = prepared["plan"]
        if plan["method"] == "paired":
            body = {"metrics": paired_metrics(self.data), "checkpoint": None}
            # Include the actual matched flags for small audits, never prompt or answer text.
            if len(self.data["pairs"]) <= 24:
                body["matched"] = {
                    "fields": "group,variant,correct0,correct64,cap0,cap64,first_changed,text_changed",
                    "rows": sorted(self.data["pairs"]), "source": self.data["source"],
                }
        else:
            from .mentor_probe import probe
            body = probe(architecture=plan["method"], rate=plan["rate"], parent=self.parent)
        return phase_result("ok", body=body)

    def collect(self, scope, contract, locator, *, executed):
        return phase_result("ok", body=executed["body"])

    def evaluate(self, scope, contract, locator, *, collected):
        body = collected["body"]
        self.artifact = body
        return phase_result("ok", metrics=body["metrics"], digest=sha256_hex(body))

    def emit_receipt(self, scope, contract, locator, *, evaluated):
        digest = evaluated["digest"]
        return phase_result("ok", metrics=evaluated["metrics"], evidenceHash=sha256_hex(
            [scope.scopeHash, contract.contentHash, digest]), artifactCount=1, logBytes=0,
            payload={"artifactDigest": digest}, boundaries=["no_process", "no_gpu", "no_network"])


def execute(run_id, number, proposal, data, parent):
    identity = {"program": "dawn", "theme": "recall", "campaign": run_id,
                "question": f"round-{number}", "branch": "research", "agent_id": "executor"}
    workflow = "dawn-research-mentor"
    digest = scope_hash_for(**identity, workflow=workflow, mode="platform")
    locations = scope_locators_for(**identity, scope_hash=digest)
    agent = identity.pop("agent_id")
    scope = ResearchScopeEnvelope.from_dict(dict(identity, agentId=agent, workflow=workflow,
                                                   mode="platform", scopeHash=digest, **locations))
    adapter = MentorExperiment(data, parent)
    contract = ExperimentContract.from_payload({
        "planId": f"{run_id}-{number}", "teamId": "dawn", "experimentMethod": adapter.methodId,
        "method": proposal["method"], "rate": proposal["rate"],
        "proposalDigest": sha256_hex(proposal), "dataHash": sha256_hex(data),
        "parentHash": sha256_hex(parent),
    })
    result = ExperimentDispatcher(adapters=[adapter]).dispatch(
        scope=scope, contract=contract, locator=ControlledLocator("offline", "mentor"),
        adapter_id=adapter.adapterId).to_dict()
    if result["outcome"] != "completed":
        raise RuntimeError(result["message"][:250])
    return {"result": result, "artifact": adapter.artifact, "contract": contract.to_dict()}


def check_evidence(bundle):
    result, artifact, contract = bundle["result"], bundle["artifact"], bundle["contract"]
    digest = sha256_hex([result["scopeHash"], sha256_hex(contract), sha256_hex(artifact)])
    if (result["outcome"] != "completed" or result["contractHash"] != sha256_hex(contract)
            or digest != result["receipt"]["evidenceHash"] or result["metrics"] != artifact["metrics"]):
        raise ValueError("receipt does not match the assessed artifact")
    if contract["method"] == "paired":
        return "analysis_only"
    m = artifact["metrics"]
    if (m["candidate_correct"] <= max(m["baseline_correct"], m["parent_correct"])
            or m["old_correct"] < m["parent_old_correct"]):
        return "veto"
    return "eligible"
