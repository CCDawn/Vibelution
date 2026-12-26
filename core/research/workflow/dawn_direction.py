"""Pure decision router for Dawn continuous research directions.

``decide`` binds a proposal to its primary metric, the decision it may
change, and a falsifier, then requires an independent review from a different
agent and session on the same evidence.  Accepted reviews must carry a
structured semantic assessment.  Each track has one primary metric: A binds
retention, B binds net_solved, and C binds transfer.

After a completed diagnosis/verification, a repeated action, or two or more
troubleshooting records in one mainline cycle, another troubleshooting action
requires an explicit ``new_evidence`` assessment and a proposal evidence
digest not already recorded in that cycle.  Only an accepted ``main`` action
starts a new cycle.

The function is deterministic, side-effect free, and returns only bounded
routing actions.  It never grants training, launches work, or executes
commands.  Invalid input fails closed with ``action="hold"``.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

GOAL = "dawn-continuous-v1"
TRACK_METRICS = {
    "A": "retention",
    "B": "net_solved",
    "C": "transfer",
}
TRACKS = frozenset(TRACK_METRICS)
METRICS = frozenset(TRACK_METRICS.values())
PROPOSAL_ACTIONS = frozenset({"main", "diagnose", "verify", "hold"})
REVIEW_VERDICTS = frozenset({"accept", "return_main", "hold"})
DECIDED_ACTIONS = PROPOSAL_ACTIONS | frozenset({"return_main"})
TROUBLESHOOTING_ACTIONS = frozenset({"diagnose", "verify"})
ASSESSMENT_CLASSIFICATIONS = frozenset(
    {"main", "diagnose", "verify", "repeat", "off_goal", "unclear"}
)
ASSESSMENT_TEXT_FIELDS = ("contribution", "novelty", "counterexample", "next_step")
ASSESSMENT_TEXT_LIMIT = 500

_EVIDENCE_PATTERN = re.compile(r"[0-9a-fA-F]{64}")


def _text(value: Any, *, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit:
        return None
    return text


def _short_id(value: Any) -> str | None:
    text = _text(value, limit=64)
    if text is None or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return None
    return text


def _evidence(value: Any) -> str | None:
    if not isinstance(value, str) or _EVIDENCE_PATTERN.fullmatch(value) is None:
        return None
    return value.lower()


def _normalize_proposal(proposal: Any) -> tuple[dict[str, str] | None, str | None]:
    if not isinstance(proposal, Mapping):
        return None, "proposal must be an object"
    if proposal.get("goal") != GOAL:
        return None, f"goal must be {GOAL}"
    track = proposal.get("track")
    if not isinstance(track, str) or track not in TRACKS:
        return None, "invalid track"
    metric = proposal.get("metric")
    if not isinstance(metric, str) or not metric.strip():
        return None, "missing primary metric"
    if metric not in METRICS:
        return None, "invalid primary metric"
    if metric != TRACK_METRICS[track]:
        return None, f"track {track} requires primary metric {TRACK_METRICS[track]}"
    action = proposal.get("action")
    if not isinstance(action, str) or action not in PROPOSAL_ACTIONS:
        return None, "invalid action"
    branch = _short_id(proposal.get("branch"))
    if branch is None:
        return None, "invalid branch"
    decision = _text(proposal.get("decision"), limit=2000)
    if decision is None:
        return None, "missing decision"
    falsifier = _text(proposal.get("falsifier"), limit=2000)
    if falsifier is None:
        return None, "missing falsifier"
    agent = _text(proposal.get("agent"), limit=200)
    if agent is None:
        return None, "missing agent"
    session = _text(proposal.get("session"), limit=200)
    if session is None:
        return None, "missing session"
    evidence = _evidence(proposal.get("evidence"))
    if evidence is None:
        return None, "evidence must be 64 hex characters"
    return {
        "goal": GOAL,
        "track": track,
        "metric": metric,
        "action": action,
        "branch": branch,
        "decision": decision,
        "falsifier": falsifier,
        "agent": agent,
        "session": session,
        "evidence": evidence,
    }, None


def _normalize_assessment(
    assessment: Any,
) -> tuple[dict[str, str] | None, str | None]:
    if not isinstance(assessment, Mapping):
        return None, "assessment must be an object"
    classification = assessment.get("classification")
    if (
        not isinstance(classification, str)
        or classification not in ASSESSMENT_CLASSIFICATIONS
    ):
        return None, "invalid assessment classification"
    normalized = {"classification": classification}
    for field in ASSESSMENT_TEXT_FIELDS:
        value = _text(assessment.get(field), limit=ASSESSMENT_TEXT_LIMIT)
        if value is None:
            return None, f"missing or invalid assessment {field}"
        normalized[field] = value
    if "new_evidence" in assessment:
        new_evidence = _text(
            assessment.get("new_evidence"), limit=ASSESSMENT_TEXT_LIMIT
        )
        if new_evidence is None:
            return None, "invalid assessment new_evidence"
        normalized["new_evidence"] = new_evidence
    return normalized, None


def _normalize_review(
    review: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(review, Mapping):
        return None, "review must be an object"
    agent = _text(review.get("agent"), limit=200)
    if agent is None:
        return None, "missing agent"
    session = _text(review.get("session"), limit=200)
    if session is None:
        return None, "missing session"
    evidence = _evidence(review.get("evidence"))
    if evidence is None:
        return None, "evidence must be 64 hex characters"
    verdict = review.get("verdict")
    if not isinstance(verdict, str) or verdict not in REVIEW_VERDICTS:
        return None, "invalid verdict"
    reason = _text(review.get("reason"), limit=2000)
    if reason is None:
        return None, "missing reason"
    normalized: dict[str, Any] = {
        "agent": agent,
        "session": session,
        "evidence": evidence,
        "verdict": verdict,
        "reason": reason,
    }
    if verdict == "accept" and "assessment" not in review:
        return None, "missing review assessment"
    if "assessment" in review:
        assessment, error = _normalize_assessment(review["assessment"])
        if assessment is not None:
            normalized["assessment"] = assessment
        elif verdict == "accept":
            return None, error or "invalid assessment"
    return normalized, None


def _normalize_history(
    history: Any,
) -> tuple[list[dict[str, str | None]] | None, str | None]:
    if not isinstance(history, list):
        return None, "history must be a list"
    records: list[dict[str, str | None]] = []
    for index, entry in enumerate(history):
        if not isinstance(entry, Mapping):
            return None, f"history[{index}] must be an object"
        action = entry.get("action")
        if not isinstance(action, str) or action not in DECIDED_ACTIONS:
            return None, f"history[{index}] has invalid action"
        raw_branch = entry.get("branch")
        branch: str | None = None
        if raw_branch is not None:
            branch = _short_id(raw_branch)
            if branch is None:
                return None, f"history[{index}] has invalid branch"
        if action in TROUBLESHOOTING_ACTIONS and branch is None:
            return None, f"history[{index}] missing branch"
        evidence: str | None = None
        if "evidence" in entry:
            evidence = _evidence(entry.get("evidence"))
            if evidence is None:
                return None, f"history[{index}] has invalid evidence"
        records.append({"action": action, "branch": branch, "evidence": evidence})
    return records, None


def _history_state(
    history: list[dict[str, str | None]],
) -> tuple[int, frozenset[str], dict[str, frozenset[str]], frozenset[str]]:
    cycle_start = 0
    for index, entry in enumerate(history):
        if entry["action"] == "main":
            cycle_start = index + 1
    count = 0
    actions_by_branch: dict[str, set[str]] = {}
    for entry in history[cycle_start:]:
        action = entry["action"]
        if action not in TROUBLESHOOTING_ACTIONS:
            continue
        count += 1
        branch = entry["branch"]
        if branch is not None:
            actions_by_branch.setdefault(branch, set()).add(action)
    completed = frozenset(
        branch
        for branch, actions in actions_by_branch.items()
        if {"diagnose", "verify"} <= actions
    )
    seen_actions = {
        branch: frozenset(actions) for branch, actions in actions_by_branch.items()
    }
    recorded_evidence = frozenset(
        entry["evidence"]
        for entry in history[cycle_start:]
        if entry["evidence"] is not None
    )
    return count, completed, seen_actions, recorded_evidence


def _hold(reason_code: str, reason: str) -> dict[str, Any]:
    return {"action": "hold", "reason": reason, "reason_code": reason_code}


def _bound(
    action: str,
    reason: str,
    reason_code: str,
    prop: dict[str, str],
    rev: Mapping[str, Any],
    **extra: Any,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "action": action,
        "reason": reason,
        "reason_code": reason_code,
        "goal": prop["goal"],
        "track": prop["track"],
        "metric": prop["metric"],
        "branch": prop["branch"],
        "decision": prop["decision"],
        "falsifier": prop["falsifier"],
        "evidence": prop["evidence"],
        "proposal_action": prop["action"],
        "agent": prop["agent"],
        "session": prop["session"],
        "review_agent": rev["agent"],
        "review_session": rev["session"],
        "review_verdict": rev["verdict"],
    }
    assessment = rev.get("assessment")
    if assessment is not None:
        result["assessment"] = dict(assessment)
    result.update(extra)
    return result


def decide(proposal: dict, review: dict, history: list[dict]) -> dict:
    """Route one Dawn research proposal after an independent review.

    Args:
        proposal: mapping with ``goal``, ``track``, ``metric``, ``action``,
            ``branch``, ``decision``, ``falsifier``, ``agent``, ``session``,
            and ``evidence`` (64 hex characters).
        review: independent review mapping with ``agent``, ``session``,
            ``evidence``, ``verdict`` (accept, return_main, or hold), and
            ``reason``.  When ``verdict`` is ``accept``, ``assessment`` is a
            mapping with ``classification`` in main, diagnose, verify, repeat,
            off_goal, or unclear; non-empty short strings for ``contribution``,
            ``novelty``, ``counterexample``, and ``next_step``; and an optional
            non-empty ``new_evidence`` string.
        history: prior routed records in chronological order.  Each mapping
            needs an ``action`` in DECIDED_ACTIONS; diagnose and verify
            records also need a ``branch``.  An optional ``evidence`` digest is
            used to detect reuse within the cycle.  Only records after the
            latest ``main`` belong to the current mainline cycle.

    Returns:
        A mapping with ``action`` and ``reason``, plus binding fields for
        communication and ``reason_code`` for machine handling.  The action
        is always one of main, diagnose, verify, hold, or return_main.
    """
    prop, error = _normalize_proposal(proposal)
    if error is not None or prop is None:
        return _hold("invalid_proposal", f"invalid proposal: {error}")
    rev, error = _normalize_review(review)
    if error is not None or rev is None:
        return _hold("invalid_review", f"invalid review: {error}")
    records, error = _normalize_history(history)
    if error is not None or records is None:
        return _hold("invalid_history", f"invalid history: {error}")

    if rev["agent"].casefold() == prop["agent"].casefold():
        return _bound(
            "hold",
            "reviewer must be a different agent from the proposer",
            "reviewer_not_independent",
            prop,
            rev,
        )
    if rev["session"].casefold() == prop["session"].casefold():
        return _bound(
            "hold",
            "reviewer must use a different session from the proposer",
            "reviewer_not_independent",
            prop,
            rev,
        )
    if rev["evidence"] != prop["evidence"]:
        return _bound(
            "hold",
            "review evidence does not match the proposal evidence",
            "review_evidence_mismatch",
            prop,
            rev,
        )

    if rev["verdict"] == "hold":
        return _bound("hold", rev["reason"], "review_hold", prop, rev)
    if rev["verdict"] == "return_main":
        return _bound("return_main", rev["reason"], "review_return_main", prop, rev)

    action = prop["action"]
    if action == "hold":
        return _bound("hold", "proposal requested hold", "proposal_hold", prop, rev)

    assessment = rev["assessment"]
    classification = assessment["classification"]
    if classification == "unclear":
        return _bound(
            "hold",
            "independent assessment is unclear; hold this direction",
            "assessment_unclear",
            prop,
            rev,
        )
    if classification in {"repeat", "off_goal"}:
        return _bound(
            "return_main",
            f"independent assessment classified the proposal as {classification}; return to mainline",
            f"assessment_{classification}",
            prop,
            rev,
        )
    if classification != action:
        return _bound(
            "return_main",
            f"assessment classification {classification} does not match proposal action {action}; return to mainline",
            "assessment_action_mismatch",
            prop,
            rev,
        )
    if action == "main":
        return _bound("main", "mainline unlocked", "mainline_unlocked", prop, rev)

    count, completed, branch_actions, recorded_evidence = _history_state(records)
    needs_new_evidence = (
        prop["branch"] in completed
        or action in branch_actions.get(prop["branch"], ())
        or count >= 2
    )
    if needs_new_evidence:
        if "new_evidence" not in assessment:
            return _bound(
                "return_main",
                "independent review must record new_evidence after prior diagnosis, a repeated action, or at least two troubleshooting steps; return to mainline",
                "new_evidence_required",
                prop,
                rev,
                troubleshoot_count=count,
            )
        if prop["evidence"] in recorded_evidence:
            return _bound(
                "return_main",
                "proposal evidence reuses evidence already recorded in this mainline cycle; return to mainline",
                "evidence_reused",
                prop,
                rev,
                troubleshoot_count=count,
            )
    return _bound(
        action,
        f"{action} accepted",
        f"{action}_accepted",
        prop,
        rev,
        troubleshoot_count=count,
    )
