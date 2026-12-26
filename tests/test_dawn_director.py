import pytest

from core.research.workflow.dawn_control import DawnControl
from core.research.workflow.dawn_director import (
    Choice,
    Evidence,
    Operation,
    advance,
    status,
)


@pytest.fixture
def plan(tmp_path):
    control = DawnControl(tmp_path / "dispatch.db")
    src = Evidence("retain prior ability", "is correction causal?", "r1", ("signed-observation",))
    return control, src


def decide(src, guidance, names):
    return Choice(names[0], src.key(), "isolate component", "no loss after reset")


def command(control, action, **extra):
    revision = status(control)["revision"]
    response = control.handle(dict(action=action, requestId=f"op-{revision}", expectedRevision=revision, **extra))
    assert response["ok"]
    return response["mode"]


def test_reconnect_without_duplicate_and_operator_precedence(plan):
    control, src = plan
    issued = []
    complete = set()
    options = {"probe": Operation(issued.append, complete.__contains__)}
    assert advance(control, src, options, decide) == "pending"
    assert command(control, "pause") == "pausing"
    recovered = DawnControl(control.path)
    assert advance(recovered, src, options, None) == "pending"
    assert command(recovered, "takeover") == "taking_over"
    complete.add(issued[0])
    assert advance(recovered, src, options, None) == "verified"
    assert advance(control, src, options, None) == "manual"
    assert command(control, "return") == "auto"
    assert advance(control, src, options, decide) == "recorded"
    assert len(issued) == 1


def test_no_restart_on_lost_receipt_or_goal_change(plan):
    control, src = plan

    def lost(key):
        raise TimeoutError

    options = {"diagnose": Operation(lost, lambda key: False)}
    with pytest.raises(TimeoutError):
        advance(control, src, options, decide)
    assert advance(control, src, options, None) == "pending"
    changed = Evidence("other", src.question, src.revision, src.refs)
    assert advance(control, changed, options, None) == "unresolved"


def test_replanning_uses_human_guidance_and_rejects_stale_decision(plan):
    control, src = plan
    issued = []
    options = {"review": Operation(issued.append, issued.__contains__)}

    def intervene(*args):
        command(control, "guide", guidance="review first")
        return decide(*args)

    assert advance(control, src, options, intervene) == "superseded"
    assert not issued

    def verify(e, guidance, names):
        assert guidance == "review first"
        return decide(e, guidance, names)

    assert advance(control, src, options, verify) == "verified"


@pytest.mark.parametrize("candidate,ctx,why,stop", [
    ("train", True, "reason", "falsifier"),
    ("probe", False, "reason", "falsifier"),
    ("probe", True, "reason", ""),
])
def test_drift_guard(plan, candidate, ctx, why, stop):
    control, src = plan
    options = {"probe": Operation(None, lambda key: False)}
    with pytest.raises(ValueError):
        advance(control, src, options, lambda *_: Choice(candidate, src.key() if ctx else "stale", why, stop))
    assert status(control)["active"] is None


def test_reject_unsafe_operation_even_when_suggested_by_lead(plan):
    control, src = plan
    with pytest.raises(ValueError):
        advance(control, src, {"purchase": Operation(None, None)}, decide)
    with pytest.raises(ValueError):
        Evidence("goal", "question", "r", ()).key()
