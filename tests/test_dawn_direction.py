import copy
import importlib.util
from pathlib import Path

import pytest

from core.research.workflow.dawn_direction import (
    DECIDED_ACTIONS,
    GOAL,
    MAX_CONSECUTIVE_TROUBLESHOOTING,
    TRACK_METRICS,
    decide,
)

EVIDENCE_A = "a" * 64
EVIDENCE_B = "b" * 64
OUTPUT_ACTIONS = DECIDED_ACTIONS


def make_proposal(**overrides):
    proposal = {
        "goal": GOAL,
        "track": "B",
        "metric": "net_solved",
        "action": "diagnose",
        "branch": "sub-1",
        "decision": "advance subproblem sub-1",
        "falsifier": "net_solved does not improve over the baseline after the change",
        "agent": "proposer-a",
        "session": "session-a",
        "evidence": EVIDENCE_A,
    }
    proposal.update(overrides)
    return proposal


def make_review(**overrides):
    review = {
        "agent": "reviewer-a",
        "session": "session-review-a",
        "evidence": EVIDENCE_A,
        "verdict": "accept",
        "reason": "metric and falsifier are bound and evidence matches",
    }
    review.update(overrides)
    return review


def accepted(action="diagnose", branch="sub-1", history=()):
    return decide(
        make_proposal(action=action, branch=branch),
        make_review(),
        list(history),
    )


@pytest.mark.parametrize(
    "track,metric",
    [("B", "net_solved"), ("A", "retention"), ("C", "transfer")],
)
@pytest.mark.parametrize("action", ["diagnose", "verify"])
def test_accept_routes_and_binds_metric_decision_falsifier(track, metric, action):
    proposal = make_proposal(track=track, metric=metric, action=action)
    result = decide(proposal, make_review(), [])

    assert result["action"] == action
    assert result["reason"]
    assert result["reason_code"] == f"{action}_accepted"
    assert result["goal"] == GOAL
    assert result["track"] == track
    assert result["metric"] == metric
    assert result["branch"] == "sub-1"
    assert result["decision"] == proposal["decision"]
    assert result["falsifier"] == proposal["falsifier"]
    assert result["evidence"] == EVIDENCE_A
    assert result["proposal_action"] == action
    assert result["review_verdict"] == "accept"
    assert result["action"] in OUTPUT_ACTIONS


def test_diagnose_then_verify_allows_then_returns_main_for_same_subproblem():
    first = accepted("diagnose", "sub-1")
    assert first["action"] == "diagnose"

    second = accepted("verify", "sub-1", [first])
    assert second["action"] == "verify"

    third = accepted("diagnose", "sub-1", [first, second])
    assert third["action"] == "return_main"
    assert third["reason_code"] == "same_subproblem_completed"

    fourth = accepted("verify", "sub-1", [first, second])
    assert fourth["action"] == "return_main"
    assert fourth["reason_code"] == "same_subproblem_completed"


def test_renamed_branch_cannot_evade_consecutive_troubleshooting_cap():
    assert MAX_CONSECUTIVE_TROUBLESHOOTING == 2
    first = accepted("diagnose", "alpha")
    second = accepted("verify", "beta", [first])
    assert second["action"] == "verify"

    third = accepted("diagnose", "gamma", [first, second])
    assert third["action"] == "return_main"
    assert third["reason_code"] == "troubleshooting_cap_reached"
    assert third["troubleshoot_count"] == MAX_CONSECUTIVE_TROUBLESHOOTING


def test_explicit_main_is_allowed_after_cap_and_unlocks_new_cycle():
    history = [
        {"action": "diagnose", "branch": "alpha"},
        {"action": "verify", "branch": "alpha"},
    ]
    main = decide(make_proposal(action="main", branch="mainline"), make_review(), history)
    assert main["action"] == "main"
    assert main["reason_code"] == "mainline_unlocked"

    reopened = accepted("diagnose", "alpha", history + [main])
    assert reopened["action"] == "diagnose"
    assert reopened["reason_code"] == "diagnose_accepted"


@pytest.mark.parametrize("neutral", ["hold", "return_main"])
def test_hold_and_return_main_records_do_not_reset_troubleshooting_budget(neutral):
    history = [
        {"action": "diagnose", "branch": "alpha"},
        {"action": "verify", "branch": "beta"},
        {"action": neutral, "branch": "gamma", "reason": "not mainline work"},
    ]
    result = accepted("verify", "delta", history)
    assert result["action"] == "return_main"
    assert result["reason_code"] == "troubleshooting_cap_reached"


def test_accepted_hold_stops_without_consuming_or_resetting_budget():
    result = decide(make_proposal(action="hold"), make_review(), [])
    assert result["action"] == "hold"
    assert result["reason_code"] == "proposal_hold"


@pytest.mark.parametrize(
    "verdict,expected",
    [("return_main", "return_main"), ("hold", "hold")],
)
@pytest.mark.parametrize("proposal_action", ["main", "diagnose", "verify", "hold"])
def test_independent_review_veto_overrides_any_proposal(verdict, expected, proposal_action):
    review = make_review(verdict=verdict, reason="reviewer veto: stop this direction")
    result = decide(make_proposal(action=proposal_action), review, [])
    assert result["action"] == expected
    assert result["reason"] == review["reason"]
    assert result["review_verdict"] == verdict


@pytest.mark.parametrize(
    "review_overrides,reason_code",
    [
        ({"agent": "proposer-a"}, "reviewer_not_independent"),
        ({"session": "session-a"}, "reviewer_not_independent"),
        ({"evidence": EVIDENCE_B}, "review_evidence_mismatch"),
    ],
)
def test_duplicate_identity_session_or_wrong_evidence_fails_closed(
    review_overrides, reason_code
):
    result = decide(make_proposal(), make_review(**review_overrides), [])
    assert result["action"] == "hold"
    assert result["reason_code"] == reason_code


@pytest.mark.parametrize(
    "proposal_overrides",
    [
        {"goal": "dawn-other"},
        {"track": "D"},
        {"track": "b"},
        {"metric": None},
        {"metric": ""},
        {"metric": "loss"},
        {"action": "train"},
        {"action": "run_shell"},
        {"branch": ""},
        {"branch": "has space"},
        {"branch": "x" * 65},
        {"decision": "   "},
        {"falsifier": ""},
        {"agent": ""},
        {"session": None},
        {"evidence": "a" * 63},
        {"evidence": "g" * 64},
    ],
)
def test_invalid_proposal_fields_fail_closed(proposal_overrides):
    result = decide(make_proposal(**proposal_overrides), make_review(), [])
    assert result["action"] == "hold"
    assert result["reason_code"] == "invalid_proposal"
    assert result["reason"]


@pytest.mark.parametrize(
    "review_overrides",
    [
        {"agent": ""},
        {"session": None},
        {"evidence": "a" * 63},
        {"evidence": "z" * 64},
        {"verdict": "approve"},
        {"verdict": "train"},
        {"reason": ""},
        {"reason": "   "},
    ],
)
def test_invalid_review_fields_fail_closed(review_overrides):
    result = decide(make_proposal(), make_review(**review_overrides), [])
    assert result["action"] == "hold"
    assert result["reason_code"] == "invalid_review"
    assert result["reason"]


def test_missing_primary_metric_names_the_missing_field():
    proposal = make_proposal()
    del proposal["metric"]
    result = decide(proposal, make_review(), [])
    assert result["action"] == "hold"
    assert "metric" in result["reason"]


@pytest.mark.parametrize(
    "proposal,review,history",
    [
        (None, make_review(), []),
        (make_proposal(), "accept", []),
        (make_proposal(), make_review(), None),
        (make_proposal(), make_review(), {"action": "main"}),
        (make_proposal(), make_review(), ["not-a-dict"]),
        (make_proposal(), make_review(), [{"action": "train", "branch": "x"}]),
        (make_proposal(), make_review(), [{"action": "diagnose"}]),
        (make_proposal(), make_review(), [{"action": "verify", "branch": ""}]),
        (make_proposal(), make_review(), [{"action": "diagnose", "branch": "bad branch"}]),
    ],
)
def test_malformed_shapes_fail_closed(proposal, review, history):
    result = decide(proposal, review, history)
    assert result["action"] == "hold"
    assert result["reason"]
    assert result["reason_code"] in {
        "invalid_proposal",
        "invalid_review",
        "invalid_history",
    }


def test_extra_proposal_fields_do_not_grant_training_or_commands():
    proposal = make_proposal(
        action="diagnose",
        command="python train.py --unrestricted",
        grant_training=True,
        permission="all",
    )
    result = decide(proposal, make_review(command="ignored"), [])
    assert result["action"] == "diagnose"
    assert "command" not in result
    assert "grant_training" not in result
    assert "permission" not in result
    assert result["action"] in OUTPUT_ACTIONS


def test_inputs_are_not_mutated():
    proposal = make_proposal()
    review = make_review()
    history = [{"action": "diagnose", "branch": "other", "reason": "prior"}]
    snapshot = copy.deepcopy((proposal, review, history))

    result = decide(proposal, review, history)

    assert result["action"] == "diagnose"
    assert (proposal, review, history) == snapshot


def test_history_accepts_prior_router_outputs_as_records():
    first = accepted("diagnose", "sub-1")
    second = accepted("verify", "sub-1", [first])
    third = accepted("diagnose", "sub-1", [first, second])
    assert third["action"] == "return_main"


def test_module_loads_standalone_from_file():
    path = (
        Path(__file__).resolve().parents[1]
        / "core"
        / "research"
        / "workflow"
        / "dawn_direction.py"
    )
    spec = importlib.util.spec_from_file_location("dawn_direction_standalone", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    result = module.decide(make_proposal(), make_review(), [])
    assert result["action"] == "diagnose"

def test_track_metric_mapping_is_exact():
    assert TRACK_METRICS == {
        "A": "retention",
        "B": "net_solved",
        "C": "transfer",
    }


@pytest.mark.parametrize(
    "track,metric,expected_metric",
    [
        ("A", "net_solved", "retention"),
        ("A", "transfer", "retention"),
        ("B", "retention", "net_solved"),
        ("B", "transfer", "net_solved"),
        ("C", "net_solved", "transfer"),
        ("C", "retention", "transfer"),
    ],
)
def test_track_and_primary_metric_mismatch_fails_closed(
    track, metric, expected_metric
):
    result = decide(make_proposal(track=track, metric=metric), make_review(), [])
    assert result["action"] == "hold"
    assert result["reason_code"] == "invalid_proposal"
    assert expected_metric in result["reason"]


@pytest.mark.parametrize("action", ["diagnose", "verify"])
def test_same_action_on_same_branch_cannot_repeat_in_one_cycle(action):
    first = accepted(action, "sub-1")
    assert first["action"] == action

    second = accepted(action, "sub-1", [first])
    assert second["action"] == "return_main"
    assert second["reason_code"] == "same_action_repeated"


def test_different_action_on_same_branch_is_allowed_once():
    first = accepted("diagnose", "sub-1")
    second = accepted("verify", "sub-1", [first])
    assert second["action"] == "verify"
    assert second["reason_code"] == "verify_accepted"


def test_same_action_on_renamed_branch_is_still_bounded_by_total_cap():
    first = accepted("diagnose", "alpha")
    second = accepted("diagnose", "beta", [first])
    assert second["action"] == "diagnose"

    third = accepted("diagnose", "gamma", [first, second])
    assert third["action"] == "return_main"
    assert third["reason_code"] == "troubleshooting_cap_reached"


@pytest.mark.parametrize("action", ["diagnose", "verify"])
def test_completed_subproblem_rule_takes_priority_over_duplicate_action(action):
    history = [
        {"action": "diagnose", "branch": "alpha"},
        {"action": "verify", "branch": "alpha"},
    ]
    result = accepted(action, "alpha", history)
    assert result["action"] == "return_main"
    assert result["reason_code"] == "same_subproblem_completed"


def test_total_cap_takes_priority_over_duplicate_action():
    history = [
        {"action": "diagnose", "branch": "alpha"},
        {"action": "verify", "branch": "beta"},
    ]
    result = accepted("verify", "beta", history)
    assert result["action"] == "return_main"
    assert result["reason_code"] == "troubleshooting_cap_reached"


def test_main_cycle_reset_allows_same_action_again_after_mainline():
    first = accepted("diagnose", "alpha")
    main = decide(
        make_proposal(action="main", branch="mainline"),
        make_review(),
        [first],
    )
    assert main["action"] == "main"

    again = accepted("diagnose", "alpha", [first, main])
    assert again["action"] == "diagnose"
    assert again["reason_code"] == "diagnose_accepted"
