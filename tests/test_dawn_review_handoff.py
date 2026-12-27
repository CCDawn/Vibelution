"""The ordinary director must consume the review without resubmitting it."""

import json

import pytest

from scripts import research_dawn_continuation as director
from scripts import research_dawn_loop as loop
from tests.test_dawn_feedback import put
from tests.test_dawn_plan import DESIGN, setup_budget
from tests.test_dawn_recorded import snapshot


def reviewed(root, monkeypatch, decisions=("accept", "accept")):
    go, case, policy, provider, _ = setup_budget(root, monkeypatch, [DESIGN] * 3)
    scope = policy["firstDraft"]
    put(root / "dawn-p0/package-locations" / (scope["parent"] + ".json"), {})
    original = loop.native(root / scope["batch"], policy)
    provider.verdicts = iter(decisions)

    def collect(role, prompt):
        identity, answer = original(role, prompt)
        folder = (
            root / scope["batch"] / f"loop-{role}-{loop.digest(prompt.encode())[:24]}"
        )
        identity["request"] = put(
            folder / "request.json",
            {
                "source": identity["session"],
                "agent": identity["agent"],
                "content": prompt,
            },
        )
        put(
            folder / "accepted.json",
            {
                **identity,
                "answer": json.dumps(answer),
                "usage": {
                    "source": "provider_usage",
                    "totalTokens": 200,
                    "llmModelId": "test",
                },
            },
        )
        return identity, answer

    monkeypatch.setattr(loop, "native", lambda *_: collect)
    assert director.run(root, case["team"])["state"] == "waiting_review"
    result = go()
    monkeypatch.setattr(
        loop, "native", lambda *_: pytest.fail("must not request a new session")
    )
    return case, result, root / scope["batch"]


def test_director_hands_off_verified_review_once_without_issuing(tmp_path, monkeypatch):
    case, final, batch = reviewed(tmp_path, monkeypatch)
    before = snapshot(case)
    preview = director.run(tmp_path, case["team"])
    assert preview["state"] == "plan_reviewed"
    assert preview["nextAction"] == "prepare_execution_package"
    assert all(preview[k] is False for k in loop.BOUNDARY)
    assert all(
        preview[k] == final[k]
        for k in ("ticket", "review", "child", "attempt", "precheck")
    )
    status = tmp_path / "dispatch/continuation-status.json"
    assert (
        director.run(tmp_path, case["team"], execute=True)
        == preview
        == loop.read(status)
    )
    stamp = status.stat().st_mtime_ns
    assert director.run(tmp_path, case["team"], execute=True) == preview
    assert status.stat().st_mtime_ns == stamp
    assert snapshot(case) == before and not (batch / "issued.json").exists()
    # The review writer might have stopped after the immutable result.
    (tmp_path / "dispatch/loop-status.json").unlink()
    assert director.run(tmp_path, case["team"]) == preview
    assert not (tmp_path / "dispatch/loop-status.json").exists()


@pytest.mark.parametrize(
    "change", ["request", "answer", "status", "policy", "receipt", "final", "owner"]
)
def test_director_never_trusts_a_bad_review(tmp_path, monkeypatch, change):
    case, final, batch = reviewed(tmp_path, monkeypatch)
    before = snapshot(case)
    d = tmp_path / "dispatch"
    folder = d / "loop" / final["ticket"]
    if change == "owner":
        put(tmp_path / "r999-20260101/owner.json", {"round": final["child"]})
    elif change == "final":
        (folder / "final.json").unlink()
    else:
        path, key, value = {
            "request": (
                next(batch.glob("loop-lead-*/request.json")),
                "content",
                "other",
            ),
            "answer": (next(batch.glob("loop-review-*/accepted.json")), "answer", "{}"),
            "status": (d / "loop-status.json", "execution", True),
            "policy": (d / "loop-policy.json", "history", [{"plan": {}}]),
            "receipt": (folder / "reviewed-plan.json", "votes", []),
        }[change]
        put(path, {**loop.read(path), key: value})
    result = director.run(tmp_path, case["team"], execute=True)
    assert (
        result["state"] == "review_conflict"
        and result["nextAction"] == "check_receipts"
    )
    assert not result.get("execution") and snapshot(case) == before


@pytest.mark.parametrize(
    ("votes", "status"),
    [(["stop", "accept"], "safety_hold"), (["hold"] * 6, "revision_limit")],
)
def test_director_preserves_holds(tmp_path, monkeypatch, votes, status):
    case, _, _ = reviewed(tmp_path, monkeypatch, votes)
    result = director.run(tmp_path, case["team"], execute=True)
    assert result["state"] == status and result["execution"] is False
    assert result["nextAction"] not in ("review_plan", "prepare_execution_package")


def test_owner_arriving_during_review_takes_precedence(tmp_path, monkeypatch):
    case, final, _ = reviewed(tmp_path, monkeypatch)
    check = loop._check_delivery

    def verify(batch, role, *args):
        check(batch, role, *args)
        if role == "review":
            put(tmp_path / "r999-20260101/owner.json", {"round": final["child"]})

    monkeypatch.setattr(loop, "_check_delivery", verify)
    assert director.run(tmp_path, case["team"])["state"] == "review_conflict"
