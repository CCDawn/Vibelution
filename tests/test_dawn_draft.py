import copy

import pytest

from scripts.research_dawn_draft import validate_reviews

TARGET_RELEASE = "a" * 64
OTHER_RELEASE = "b" * 64


def _review(agent, session, **overrides):
    review = {
        "agent": agent,
        "session": session,
        "verdict": "accept",
        "release": TARGET_RELEASE,
        "reason": "independent review completed",
    }
    review.update(overrides)
    return review


def _reviews():
    return (
        _review("lead-agent", "lead-session"),
        _review("reviewer-agent", "reviewer-session"),
    )


def _assert_rejected(lead, reviewer):
    original = copy.deepcopy((lead, reviewer))
    with pytest.raises(ValueError):
        validate_reviews(lead, reviewer, TARGET_RELEASE)
    assert (lead, reviewer) == original


def test_validate_reviews_accepts_two_distinct_accepting_reviews():
    lead, reviewer = _reviews()
    original = copy.deepcopy((lead, reviewer))

    validate_reviews(lead, reviewer, TARGET_RELEASE)

    assert (lead, reviewer) == original


@pytest.mark.parametrize("role", ["lead", "reviewer"])
def test_validate_reviews_rejects_hold_verdict(role):
    lead, reviewer = _reviews()
    reviews = {"lead": lead, "reviewer": reviewer}
    reviews[role]["verdict"] = "hold"

    _assert_rejected(lead, reviewer)


@pytest.mark.parametrize("role", ["lead", "reviewer"])
@pytest.mark.parametrize("field", ["agent", "session", "verdict", "release", "reason"])
def test_validate_reviews_rejects_missing_field(role, field):
    lead, reviewer = _reviews()
    reviews = {"lead": lead, "reviewer": reviewer}
    del reviews[role][field]

    _assert_rejected(lead, reviewer)


@pytest.mark.parametrize("role", ["lead", "reviewer"])
@pytest.mark.parametrize("field", ["agent", "session"])
def test_validate_reviews_rejects_shared_identity(role, field):
    lead, reviewer = _reviews()
    reviews = {"lead": lead, "reviewer": reviewer}
    other = reviewer if role == "lead" else lead
    reviews[role][field] = other[field]

    _assert_rejected(lead, reviewer)


@pytest.mark.parametrize("role", ["lead", "reviewer"])
@pytest.mark.parametrize("field", ["agent", "session", "reason"])
@pytest.mark.parametrize("value", ["", "   "])
def test_validate_reviews_rejects_blank_text_fields(role, field, value):
    lead, reviewer = _reviews()
    reviews = {"lead": lead, "reviewer": reviewer}
    reviews[role][field] = value

    _assert_rejected(lead, reviewer)


@pytest.mark.parametrize("role", ["lead", "reviewer"])
@pytest.mark.parametrize(
    "release",
    [OTHER_RELEASE, "a" * 63, "A" * 64, "g" * 64],
)
def test_validate_reviews_rejects_wrong_or_malformed_release(role, release):
    lead, reviewer = _reviews()
    reviews = {"lead": lead, "reviewer": reviewer}
    reviews[role]["release"] = release

    _assert_rejected(lead, reviewer)


@pytest.mark.parametrize("field", ["agent", "session"])
def test_normalized_same_identity(field):
    a, b = _reviews()
    b[field] = " " + a[field].upper() + " "
    _assert_rejected(a, b)


@pytest.mark.parametrize("field", ["training", "rental", "promote", "autoLaunch"])
def test_no_permission_in_draft(field):
    from scripts import research_dawn_draft as runner

    proposal = {
        "title": "r202u · interrupt-resume-flag",
        "action": "main",
        "training": False,
        "rental": False,
        "promote": False,
        "autoLaunch": False,
    }
    proposal[field] = True
    with pytest.raises(ValueError, match="permission"):
        runner.design(proposal, {"batch": "r202u-20261227"}, "", "", "")


@pytest.mark.parametrize(
    "mode,active,revision",
    [
        ("paused", None, 10),
        ("auto", "other", 10),
        ("auto", None, 11),
        ("manual", None, 10),
    ],
)
def test_pause_or_revision_drift_blocks_issue(
    tmp_path, monkeypatch, mode, active, revision
):
    from scripts import research_dawn_draft as runner

    monkeypatch.setattr(
        runner.cycle,
        "status",
        lambda _: {"mode": mode, "active": active, "revision": revision},
    )
    with pytest.raises(ValueError, match="control"):
        runner.guard(None, {"active": None, "revision": 10}, tmp_path / "unused", {})


def test_no_dispatch_after_uncertain_issue(tmp_path):
    from scripts import research_dawn_draft as runner

    manifest = {"round": "child", "revision": 2, "source": "a" * 64}
    runner.cycle.publish(
        tmp_path / "issued.json",
        {
            "child": "child",
            "revision": 2,
            "source": "a" * 64,
            "release": runner.digest(runner.canonical(manifest)),
        },
    )
    assert (
        runner.collect(
            tmp_path, tmp_path, tmp_path, None, manifest, [], {}, None, None, {}
        )
        == "reconcile"
    )


@pytest.mark.parametrize(
    "text,stop,expected",
    [
        ("五。乙拿着粉夹。", "eos", True),
        ("二加三等于五。\n粉夹在乙手中。", "eos", True),
        ("乙拿着粉夹。五。", "eos", False),
        ("五。用户问谁？乙拿着粉夹。", "eos", False),
        ("五。甲拿着粉夹。", "eos", False),
        ("五。乙拿着粉夹。", "limit", False),
        ("五。乙拿着灰夹。", "eos", False),
        ("五。乙没有拿粉夹。", "eos", False),
    ],
)
def test_order_and_artifacts(text, stop, expected):
    from scripts.dawn_interrupt_probe import grade

    case = {"gold": "乙", "color": "粉"}
    assert grade({"text": text, "stop": stop}, case)["both"] is expected


def test_score_requires_all_pairs_and_controls():
    from scripts.dawn_interrupt_probe import score

    def arm(text, gate=False):
        return {
            "first": "a" * 64,
            "tokens": 6,
            "text": text,
            "gate": gate,
            "stop": "eos",
        }

    cases = [{"id": str(i), "gold": "乙", "color": "粉"} for i in range(60)]
    rows = [
        {
            "id": case["id"],
            "steps": 2,
            "halt": 0.9,
            "plain": [arm("乙拿着粉夹。"), arm("乙拿着粉夹。")],
            "done": [arm("五。"), arm("五。"), arm("五。乙拿着粉夹。", True)],
            "empty": [arm("五。"), arm("五。")],
            "test": [
                arm("五。"),
                arm("五。乙拿着粉夹。", True),
                arm("五。乙拿着粉夹。", True),
                arm("五。"),
            ],
        }
        for case in cases
    ]
    data = {"rows": rows}
    assert score(data, cases)["threshold"]
    rows[1]["done"][1]["gate"] = True
    assert not score(data, cases)["threshold"]
    rows.pop()
    with pytest.raises(ValueError, match="incomplete"):
        score(data, cases)


def test_bad_launch_rejected():
    from scripts.research_dawn_draft import verify_launch

    with pytest.raises(ValueError, match="launch"):
        verify_launch(
            {"name": "eval1", "sha": "b" * 64, "pid": 9}, {"source": "c" * 64}
        )


def test_internal_state_consume_real_eos_only(tmp_path):
    import dataclasses
    import runpy

    from scripts.dawn_interrupt_probe import STATE_FIELDS

    path = tmp_path / "state.py"
    path.write_text(
        "from __future__ import annotations\nimport dataclasses\n@dataclasses.dataclass(frozen=True)\nclass WorkingState:\n"
        + STATE_FIELDS,
        encoding="utf-8",
    )
    env = runpy.run_path(str(path))
    state = env["WorkingState"]()
    assert state.route("on", "now") == (False, "now")
    waiting = dataclasses.replace(state, pending=True, saved="prior")
    assert waiting.emit(9, 2).route("on", "now") == (True, "prior")
    assert waiting.route("off", "now") == (False, "now")
    sent = waiting.emit(2, 2)
    assert sent.route("on", "now") == (False, "now")
    assert sent.route("always", "now") == (True, "prior")


@pytest.mark.parametrize(
    "wins,losses,p",
    [(0, 0, 1), (7, 0, 0.015625), (0, 7, 0.015625), (6, 0, 0.03125), (7, 7, 1)],
)
def test_exact_test_frozen_cutoff(wins, losses, p):
    from scripts.dawn_interrupt_probe import exact_sign

    assert exact_sign(wins, losses) == p
