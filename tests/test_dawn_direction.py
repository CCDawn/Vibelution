import copy
import importlib.util
from pathlib import Path

import pytest

from core.research.workflow.dawn_direction import (
    ASSESSMENT_CLASSIFICATIONS,
    DECIDED_ACTIONS,
    GOAL,
    TRACK_METRICS,
    decide,
)

EVIDENCE_A = "a" * 64
EVIDENCE_B = "b" * 64
EVIDENCE_C = "c" * 64
EVIDENCE_D = "d" * 64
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


def make_assessment(classification="diagnose", **overrides):
    assessment = {
        "classification": classification,
        "contribution": "isolates the blocker affecting the primary metric",
        "novelty": "adds a bounded comparison against the current baseline",
        "counterexample": "no measurable improvement would reject the proposed cause",
        "next_step": "evaluate the scoped hypothesis before changing direction",
    }
    assessment.update(overrides)
    return assessment


def make_review(**overrides):
    review = {
        "agent": "reviewer-a",
        "session": "session-review-a",
        "evidence": EVIDENCE_A,
        "verdict": "accept",
        "reason": "metric and falsifier are bound and evidence matches",
        "assessment": make_assessment(),
    }
    review.update(overrides)
    return review


def accepted(
    action="diagnose",
    branch="sub-1",
    history=(),
    evidence=EVIDENCE_A,
    assessment=None,
):
    if assessment is None:
        classification = (
            action if action in {"main", "diagnose", "verify"} else "unclear"
        )
        assessment = make_assessment(classification=classification)
    return decide(
        make_proposal(action=action, branch=branch, evidence=evidence),
        make_review(evidence=evidence, assessment=assessment),
        list(history),
    )


@pytest.mark.parametrize(
    "track,metric",
    [("B", "net_solved"), ("A", "retention"), ("C", "transfer")],
)
@pytest.mark.parametrize("action", ["diagnose", "verify"])
def test_accept_routes_and_binds_metric_decision_falsifier(track, metric, action):
    proposal = make_proposal(track=track, metric=metric, action=action)
    review = make_review(assessment=make_assessment(classification=action))
    result = decide(proposal, review, [])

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
    assert result["assessment"] == make_assessment(classification=action)
    assert "new_evidence" not in result["assessment"]
    assert result["action"] in OUTPUT_ACTIONS


def test_assessment_classifications_are_exact():
    assert ASSESSMENT_CLASSIFICATIONS == {
        "main",
        "diagnose",
        "verify",
        "repeat",
        "off_goal",
        "unclear",
    }


def test_accept_without_assessment_fails_closed():
    review = make_review()
    review.pop("assessment")

    result = decide(make_proposal(), review, [])

    assert result["action"] == "hold"
    assert result["reason_code"] == "invalid_review"
    assert "assessment" in result["reason"]


@pytest.mark.parametrize("assessment", [None, [], "diagnose", 7, {}])
def test_accept_requires_assessment_object(assessment):
    result = decide(make_proposal(), make_review(assessment=assessment), [])

    assert result["action"] == "hold"
    assert result["reason_code"] == "invalid_review"


@pytest.mark.parametrize("classification", [None, "", "hold", "approve", 7])
def test_accept_rejects_invalid_assessment_classification(classification):
    assessment = make_assessment(classification=classification)
    result = decide(make_proposal(), make_review(assessment=assessment), [])

    assert result["action"] == "hold"
    assert result["reason_code"] == "invalid_review"


@pytest.mark.parametrize(
    "field", ["contribution", "novelty", "counterexample", "next_step"]
)
def test_accept_rejects_missing_assessment_text_field(field):
    assessment = make_assessment()
    assessment.pop(field)

    result = decide(make_proposal(), make_review(assessment=assessment), [])

    assert result["action"] == "hold"
    assert result["reason_code"] == "invalid_review"
    assert field in result["reason"]


@pytest.mark.parametrize(
    "field", ["contribution", "novelty", "counterexample", "next_step"]
)
@pytest.mark.parametrize("bad_value", [None, "", "   ", 7, "x" * 501])
def test_accept_rejects_invalid_assessment_text_field(field, bad_value):
    assessment = make_assessment(**{field: bad_value})
    result = decide(make_proposal(), make_review(assessment=assessment), [])

    assert result["action"] == "hold"
    assert result["reason_code"] == "invalid_review"
    assert field in result["reason"]


@pytest.mark.parametrize("bad_value", [None, "", "   ", 7, "x" * 501])
def test_accept_rejects_invalid_new_evidence_field(bad_value):
    assessment = make_assessment(new_evidence=bad_value)
    result = decide(make_proposal(), make_review(assessment=assessment), [])

    assert result["action"] == "hold"
    assert result["reason_code"] == "invalid_review"
    assert "new_evidence" in result["reason"]


def test_accept_normalizes_and_returns_structured_assessment():
    assessment = make_assessment(
        contribution="  bounded contribution  ",
        new_evidence="  fresh measurement isolates a second failure  ",
        grant_training=True,
    )
    result = decide(make_proposal(), make_review(assessment=assessment), [])

    assert result["action"] == "diagnose"
    assert result["assessment"] == {
        "classification": "diagnose",
        "contribution": "bounded contribution",
        "novelty": "adds a bounded comparison against the current baseline",
        "counterexample": "no measurable improvement would reject the proposed cause",
        "next_step": "evaluate the scoped hypothesis before changing direction",
        "new_evidence": "fresh measurement isolates a second failure",
    }
    assert "grant_training" not in result["assessment"]


@pytest.mark.parametrize(
    "verdict,expected",
    [("hold", "hold"), ("return_main", "return_main")],
)
@pytest.mark.parametrize("assessment_mode", ["missing", "invalid"])
def test_non_accept_review_veto_does_not_require_assessment(
    verdict, expected, assessment_mode
):
    review = make_review(verdict=verdict, reason="independent reviewer veto")
    if assessment_mode == "missing":
        review.pop("assessment")
    else:
        review["assessment"] = None

    result = decide(make_proposal(), review, [])

    assert result["action"] == expected
    assert result["reason"] == review["reason"]
    assert result["review_verdict"] == verdict
    assert "assessment" not in result


@pytest.mark.parametrize(
    "verdict,expected",
    [("return_main", "return_main"), ("hold", "hold")],
)
@pytest.mark.parametrize("proposal_action", ["main", "diagnose", "verify", "hold"])
def test_independent_review_veto_overrides_any_proposal(
    verdict, expected, proposal_action
):
    review = make_review(verdict=verdict, reason="reviewer veto: stop this direction")
    result = decide(make_proposal(action=proposal_action), review, [])

    assert result["action"] == expected
    assert result["reason"] == review["reason"]
    assert result["review_verdict"] == verdict


@pytest.mark.parametrize(
    "classification,expected,reason_code",
    [
        ("repeat", "return_main", "assessment_repeat"),
        ("off_goal", "return_main", "assessment_off_goal"),
        ("unclear", "hold", "assessment_unclear"),
    ],
)
@pytest.mark.parametrize("proposal_action", ["main", "diagnose", "verify"])
def test_semantic_assessment_controls_continue_return_and_hold(
    classification, expected, reason_code, proposal_action
):
    assessment = make_assessment(classification=classification)
    result = decide(
        make_proposal(action=proposal_action),
        make_review(assessment=assessment),
        [],
    )

    assert result["action"] == expected
    assert result["reason_code"] == reason_code
    assert result["assessment"] == assessment


@pytest.mark.parametrize(
    "proposal_action,classification",
    [
        ("diagnose", "main"),
        ("diagnose", "verify"),
        ("verify", "diagnose"),
        ("main", "diagnose"),
    ],
)
def test_assessment_action_mismatch_returns_to_mainline(
    proposal_action, classification
):
    assessment = make_assessment(classification=classification)
    result = decide(
        make_proposal(action=proposal_action),
        make_review(assessment=assessment),
        [],
    )

    assert result["action"] == "return_main"
    assert result["reason_code"] == "assessment_action_mismatch"
    assert result["assessment"] == assessment


def test_disguised_mainline_classification_cannot_unlock_or_execute():
    proposal = make_proposal(
        action="diagnose",
        command="python train.py --unrestricted",
        grant_training=True,
    )
    review = make_review(
        assessment=make_assessment(classification="main"),
        permission="all",
    )

    result = decide(proposal, review, [])

    assert result["action"] == "return_main"
    assert result["reason_code"] == "assessment_action_mismatch"
    assert result["proposal_action"] == "diagnose"
    assert result["assessment"]["classification"] == "main"
    assert not {"command", "grant_training", "permission"}.intersection(result)


@pytest.mark.parametrize(
    "classification",
    ["main", "diagnose", "verify", "repeat", "off_goal", "unclear"],
)
def test_proposal_hold_is_preserved_for_every_valid_classification(classification):
    assessment = make_assessment(classification=classification)
    result = decide(
        make_proposal(action="hold"),
        make_review(assessment=assessment),
        [],
    )

    assert result["action"] == "hold"
    assert result["reason_code"] == "proposal_hold"
    assert result["assessment"] == assessment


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
        (
            make_proposal(),
            make_review(),
            [{"action": "diagnose", "branch": "x", "evidence": "not-hex"}],
        ),
        (
            make_proposal(),
            make_review(),
            [{"action": "diagnose", "branch": "x", "evidence": None}],
        ),
        (
            make_proposal(),
            make_review(),
            [{"action": "diagnose", "branch": "x", "evidence": 7}],
        ),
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


def test_extra_fields_do_not_grant_training_or_commands():
    proposal = make_proposal(
        action="diagnose",
        command="python train.py --unrestricted",
        grant_training=True,
        permission="all",
    )
    assessment = make_assessment(
        command="python train.py --unrestricted",
        grant_training=True,
        permission="all",
    )
    review = make_review(
        command="ignored",
        grant_training=True,
        assessment=assessment,
    )

    result = decide(proposal, review, [])

    assert result["action"] == "diagnose"
    for field in ("command", "grant_training", "permission"):
        assert field not in result
        assert field not in result["assessment"]
    assert result["action"] in OUTPUT_ACTIONS


def test_inputs_are_not_mutated():
    proposal = make_proposal()
    review = make_review(
        assessment=make_assessment(new_evidence="independent fresh observation")
    )
    history = [
        {
            "action": "diagnose",
            "branch": "other",
            "evidence": EVIDENCE_B,
            "reason": "prior",
        }
    ]
    snapshot = copy.deepcopy((proposal, review, history))

    result = decide(proposal, review, history)
    result["assessment"]["contribution"] = "changed by caller"

    assert result["action"] == "diagnose"
    assert (proposal, review, history) == snapshot


def test_history_accepts_prior_router_outputs_as_records():
    first = accepted("diagnose", "sub-1")
    second = accepted("verify", "sub-1", [first])
    assert second["action"] == "verify"

    third = accepted("diagnose", "sub-1", [first, second])
    assert third["action"] == "return_main"
    assert third["reason_code"] == "new_evidence_required"

    reopened = accepted(
        "diagnose",
        "sub-1",
        [first, second],
        evidence=EVIDENCE_B,
        assessment=make_assessment(
            new_evidence="fresh measurement isolates a different failure mode"
        ),
    )
    assert reopened["action"] == "diagnose"
    assert reopened["reason_code"] == "diagnose_accepted"
    assert reopened["troubleshoot_count"] == 2


def test_completed_subproblem_requires_new_evidence_to_reopen():
    first = accepted("diagnose", "sub-1", evidence=EVIDENCE_A)
    second = accepted("verify", "sub-1", [first], evidence=EVIDENCE_B)

    blocked = accepted("diagnose", "sub-1", [first, second], evidence=EVIDENCE_C)
    assert blocked["action"] == "return_main"
    assert blocked["reason_code"] == "new_evidence_required"

    reopened = accepted(
        "diagnose",
        "sub-1",
        [first, second],
        evidence=EVIDENCE_C,
        assessment=make_assessment(
            new_evidence="fresh counterexample changes the diagnosis"
        ),
    )
    assert reopened["action"] == "diagnose"
    assert reopened["reason_code"] == "diagnose_accepted"


def test_repeated_action_requires_new_evidence_and_distinct_digest():
    first = accepted("diagnose", "sub-1", evidence=EVIDENCE_A)

    blocked = accepted("diagnose", "sub-1", [first], evidence=EVIDENCE_B)
    assert blocked["action"] == "return_main"
    assert blocked["reason_code"] == "new_evidence_required"

    reused = accepted(
        "diagnose",
        "sub-1",
        [first],
        evidence=EVIDENCE_A,
        assessment=make_assessment(
            new_evidence="fresh observation should not override reused digest"
        ),
    )
    assert reused["action"] == "return_main"
    assert reused["reason_code"] == "evidence_reused"

    allowed = accepted(
        "diagnose",
        "sub-1",
        [first],
        evidence=EVIDENCE_B,
        assessment=make_assessment(
            new_evidence="fresh observation changes the diagnostic input"
        ),
    )
    assert allowed["action"] == "diagnose"
    assert allowed["reason_code"] == "diagnose_accepted"


def test_different_action_on_same_branch_is_allowed_once():
    first = accepted("diagnose", "sub-1")
    second = accepted("verify", "sub-1", [first])
    assert second["action"] == "verify"
    assert second["reason_code"] == "verify_accepted"


def test_two_troubleshooting_rounds_are_not_a_fixed_cap():
    first = accepted("diagnose", "alpha", evidence=EVIDENCE_A)
    second = accepted("diagnose", "beta", [first], evidence=EVIDENCE_B)
    assert second["action"] == "diagnose"

    blocked = accepted("diagnose", "gamma", [first, second], evidence=EVIDENCE_C)
    assert blocked["action"] == "return_main"
    assert blocked["reason_code"] == "new_evidence_required"

    third = accepted(
        "diagnose",
        "gamma",
        [first, second],
        evidence=EVIDENCE_C,
        assessment=make_assessment(
            new_evidence="third-round measurement is new and relevant"
        ),
    )
    assert third["action"] == "diagnose"
    assert third["reason_code"] == "diagnose_accepted"
    assert third["troubleshoot_count"] == 2

    fourth = accepted(
        "verify",
        "delta",
        [first, second, third],
        evidence=EVIDENCE_D,
        assessment=make_assessment(
            classification="verify",
            new_evidence="follow-up measurement independently confirms the new fact",
        ),
    )
    assert fourth["action"] == "verify"
    assert fourth["reason_code"] == "verify_accepted"
    assert fourth["troubleshoot_count"] == 3


def test_evidence_reuse_is_checked_across_the_whole_mainline_cycle():
    history = [
        {"action": "diagnose", "branch": "alpha", "evidence": EVIDENCE_A},
        {"action": "verify", "branch": "beta", "evidence": EVIDENCE_B},
    ]

    result = accepted(
        "diagnose",
        "gamma",
        history,
        evidence=EVIDENCE_B,
        assessment=make_assessment(
            new_evidence="reviewer says this observation is new"
        ),
    )

    assert result["action"] == "return_main"
    assert result["reason_code"] == "evidence_reused"


def test_evidence_comparison_is_normalized_case_insensitively():
    history = [
        {"action": "diagnose", "branch": "alpha", "evidence": EVIDENCE_A.upper()},
        {"action": "verify", "branch": "beta", "evidence": EVIDENCE_B},
    ]

    result = accepted(
        "diagnose",
        "gamma",
        history,
        evidence=EVIDENCE_A,
        assessment=make_assessment(
            new_evidence="fresh measurement with a digest already recorded"
        ),
    )

    assert result["action"] == "return_main"
    assert result["reason_code"] == "evidence_reused"


def test_free_text_new_evidence_claim_without_structured_field_is_not_enough():
    history = [
        {"action": "diagnose", "branch": "alpha", "evidence": EVIDENCE_A},
        {"action": "verify", "branch": "beta", "evidence": EVIDENCE_B},
    ]
    review = make_review(
        evidence=EVIDENCE_C,
        reason="独立评审确认有新证据，建议继续深入验证",
        assessment=make_assessment(classification="diagnose"),
    )

    result = decide(
        make_proposal(action="diagnose", branch="gamma", evidence=EVIDENCE_C),
        review,
        history,
    )

    assert result["action"] == "return_main"
    assert result["reason_code"] == "new_evidence_required"


def test_structured_new_evidence_is_used_without_keyword_filtering():
    history = [
        {"action": "diagnose", "branch": "alpha", "evidence": EVIDENCE_A},
        {"action": "verify", "branch": "beta", "evidence": EVIDENCE_B},
    ]
    review = make_review(
        evidence=EVIDENCE_C,
        reason="prose says nothing new; structured assessment is authoritative",
        assessment=make_assessment(
            new_evidence="fresh independent measurement changes the failure hypothesis"
        ),
    )

    result = decide(
        make_proposal(action="diagnose", branch="gamma", evidence=EVIDENCE_C),
        review,
        history,
    )

    assert result["action"] == "diagnose"
    assert result["reason_code"] == "diagnose_accepted"


def test_explicit_main_is_allowed_after_troubleshooting_and_unlocks_new_cycle():
    history = [
        {"action": "diagnose", "branch": "alpha", "evidence": EVIDENCE_A},
        {"action": "verify", "branch": "alpha", "evidence": EVIDENCE_A},
    ]
    main = accepted("main", "mainline", history, evidence=EVIDENCE_B)
    assert main["action"] == "main"
    assert main["reason_code"] == "mainline_unlocked"

    reopened = accepted(
        "diagnose",
        "alpha",
        history + [main],
        evidence=EVIDENCE_A,
    )
    assert reopened["action"] == "diagnose"
    assert reopened["reason_code"] == "diagnose_accepted"


def test_main_record_evidence_is_not_part_of_the_new_cycle():
    history = [
        {"action": "main", "branch": "mainline", "evidence": EVIDENCE_A},
    ]

    result = accepted("diagnose", "alpha", history, evidence=EVIDENCE_A)

    assert result["action"] == "diagnose"
    assert result["reason_code"] == "diagnose_accepted"


@pytest.mark.parametrize("neutral", ["hold", "return_main"])
def test_hold_and_return_main_records_do_not_reset_troubleshooting_cycle(neutral):
    history = [
        {"action": "diagnose", "branch": "alpha", "evidence": EVIDENCE_A},
        {"action": "verify", "branch": "beta", "evidence": EVIDENCE_B},
        {
            "action": neutral,
            "branch": "gamma",
            "evidence": EVIDENCE_C,
            "reason": "not mainline work",
        },
    ]

    result = accepted("verify", "delta", history, evidence=EVIDENCE_D)

    assert result["action"] == "return_main"
    assert result["reason_code"] == "new_evidence_required"
    assert result["troubleshoot_count"] == 2


def test_accepted_hold_stops_without_bypassing_semantic_checks():
    result = decide(make_proposal(action="hold"), make_review(), [])
    assert result["action"] == "hold"
    assert result["reason_code"] == "proposal_hold"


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
    assert result["assessment"] == make_assessment()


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


@pytest.mark.parametrize("verdict", ["return_main", "hold"])
def test_review_veto_keeps_valid_reasoning_but_cannot_add_permissions(verdict):
    assessment = make_assessment(classification="repeat", training=True)
    result = decide(make_proposal(), make_review(verdict=verdict, assessment=assessment), [])
    assert result["action"] == verdict
    assert result["assessment"] == make_assessment(classification="repeat")
    assert "training" not in result
