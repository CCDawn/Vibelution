"""Bounded design changes on a signed Dawn draft, with real SQLite transitions."""

import json

import pytest

from scripts import research_dawn_loop as loop
from tests.test_dawn_loop import initial_draft
from tests.test_dawn_recorded import snapshot

LIMITS = {
    "streams": 2,
    "poolPerStream": 100,
    "maxPerStream": 400,
    "conditions": {
        k: "layout " + k for k in ("original", "joined", "split", "long", "short")
    },
    "metrics": {"tick": "first tick", "rate": "crossing rate"},
}
DESIGN = {
    "conditions": ["original", "joined"],
    "questionsPerStream": 100,
    "primary": "tick",
    "total": 400,
}


def setup_budget(root, monkeypatch, designs):
    go, case, policy, provider = initial_draft(root, monkeypatch)
    policy["firstDraft"]["reviewBudget"] = LIMITS
    pending = iter(designs)
    tasks = []

    def respondent(role, prompt):
        identity, answer = provider(role, prompt)
        if role == "author":
            tasks.append(json.loads(prompt.split("\n材料=", 1)[1])["data"])
            answer = {**answer, "design": next(pending)}
        return identity, answer

    monkeypatch.setattr(loop, "native", lambda *_: respondent)
    return go, case, policy, provider, tasks


def test_one_grant_covers_local_repair_panel_revision_and_replay(tmp_path, monkeypatch):
    changed = dict(
        DESIGN,
        questionsPerStream=80,
        conditions=list(LIMITS["conditions"]),
        primary="rate",
        total=800,
    )
    go, case, _policy, provider, tasks = setup_budget(
        tmp_path,
        monkeypatch,
        [dict(changed, questionsPerStream=81, total=810), DESIGN, changed],
    )
    before = snapshot(case)
    preview = go(False)
    assert preview["state"] == "prepare_plan" and not provider.calls
    result = go()
    assert result["ticket"] == preview["ticket"]
    assert result["state"] == "plan_reviewed" and result["attempt"] == 2
    assert provider.calls == [
        "author",
        "author",
        "lead",
        "review",
        "author",
        "lead",
        "review",
    ]
    assert tasks[1]["issues"] == tasks[0]["issues"] and tasks[1]["correction"]
    folder = tmp_path / "dispatch/loop" / result["ticket"]
    assert (folder / "precheck-1-1.json").is_file()
    last = loop.read(folder / "reviewed-plan.json")["subject"]
    assert last["author"]["answer"]["design"] == changed
    assert last["precheck"]["perStream"] == 400
    assert last["precheck"]["total"] == 800
    assert "80" in last["plan"]["sample"] and "800" in last["plan"]["budget"]
    assert "crossing rate" in last["plan"]["metrics"]
    assert "layout split" in last["plan"]["method"]
    assert all(result[k] is False for k in loop.BOUNDARY)
    assert go() == result == go(False) and provider.invocations == 7
    assert snapshot(case) == before


@pytest.mark.parametrize(
    "bad",
    [
        {"total": 1},
        {"total": 400.0},
        {"primary": "foreign"},
        {"questionsPerStream": True},
        {"questionsPerStream": 0},
        {"questionsPerStream": 101, "total": 404},
        {"conditions": ["original", "original"]},
        {"conditions": ["joined", "split"]},
        {"conditions": ["original", "unapproved"]},
        {"conditions": list(LIMITS["conditions"]), "total": 1000},
        {"tokenLimit": 128},
        {"training": True},
    ],
)
def test_bad_design_never_reaches_panel_or_spends_another_review(
    tmp_path, monkeypatch, bad
):
    invalid = {**DESIGN, **bad}
    go, case, _policy, provider, _tasks = setup_budget(
        tmp_path, monkeypatch, [invalid, invalid]
    )
    before = snapshot(case)
    result = go()
    assert result["state"] == "precheck_hold"
    assert go() == result and provider.calls == ["author", "author"]
    assert not list((tmp_path / "dispatch/loop").glob("*/reviewed-plan.json"))
    assert snapshot(case) == before


def test_prior_review_requires_same_unmodified_draft_and_holds(tmp_path, monkeypatch):
    go, case, policy, provider, tasks = setup_budget(
        tmp_path, monkeypatch, [DESIGN] * 4
    )
    provider.verdicts = iter(["hold"] * 6 + ["accept"] * 2)
    before = snapshot(case)
    old = go()
    assert old["state"] == "revision_limit"
    directory = tmp_path / "dispatch/loop" / old["ticket"]
    last = loop.read(directory / "revision-3.json")
    first = policy["firstDraft"]
    first["batch"] = "r302a-20261227"
    (tmp_path / first["batch"]).mkdir()
    ref = first["priorReview"] = {
        "ticket": old["ticket"],
        "final": loop.sha(old),
        "revision": loop.sha(last),
    }
    new = go()
    assert new["state"] == "plan_reviewed" and new["ticket"] != old["ticket"]
    assert tasks[-1]["issues"] == loop.hold_issues(last["votes"])
    assert loop.read(directory / "final.json") == old and snapshot(case) == before
    ref["revision"] = "0" * 64
    with pytest.raises(ValueError, match="digest mismatch"):
        go()
    assert provider.invocations == 12


def test_wrong_scope_and_stopped_draft_do_not_reopen(tmp_path, monkeypatch):
    go, _case, policy, provider, _ = setup_budget(tmp_path, monkeypatch, [DESIGN])
    provider.verdicts = iter(["stop", "accept"])
    old = go()
    directory = tmp_path / "dispatch/loop" / old["ticket"]
    last = loop.read(directory / "revision-1.json")
    policy["firstDraft"]["priorReview"] = {
        "ticket": old["ticket"],
        "final": loop.sha(old),
        "revision": loop.sha(last),
    }
    with pytest.raises(ValueError, match="not an exhausted"):
        go()
    policy["firstDraft"]["child"] = "rnd_" + "a" * 32
    assert go()["state"] == "superseded"
    assert provider.invocations == 3


def test_correction_keeps_original_issues_and_is_bound_to_exact_request(
    tmp_path, monkeypatch
):
    go, _case, _policy, provider, tasks = setup_budget(
        tmp_path, monkeypatch, [DESIGN, DESIGN]
    )
    provider.methods = iter(["旧方法仍写8格×16题", "paired comparison"])
    provider.verdicts = iter(["accept", "accept"])
    result = go()
    receipt = loop.read(
        tmp_path / "dispatch/loop" / result["ticket"] / "reviewed-plan.json"
    )
    task = receipt["subject"]["task"]
    assert tasks[1] == task
    assert task["correction"]["previousDesign"] == DESIGN
    assert receipt["subject"]["author"]["answer"]["subject"] == loop.sha(
        {"ticket": result["ticket"], "data": task}
    )
    assert provider.calls == ["author", "author", "lead", "review"]


@pytest.mark.parametrize(
    "invalid",
    [{"maxPerStream": 0}, {"streams": True}, {"metrics": {}}, {"execution": True}],
)
def test_budget_is_validated_before_any_call(tmp_path, monkeypatch, invalid):
    go, _, policy, provider, _ = setup_budget(tmp_path, monkeypatch, [])
    policy["firstDraft"]["reviewBudget"] = {**LIMITS, **invalid}
    with pytest.raises(ValueError):
        go()
    assert not provider.invocations


def test_replay_does_not_trust_changed_budget_report(tmp_path, monkeypatch):
    go, _, _, provider, _ = setup_budget(tmp_path, monkeypatch, [DESIGN])
    provider.verdicts = iter(["accept", "accept"])
    result = go()
    path = tmp_path / "dispatch/loop" / result["ticket"] / "final.json"
    result["precheck"]["total"] += 1
    path.write_bytes(loop.canonical(result))
    with pytest.raises(ValueError, match="invalid reviewed allocation"):
        go()
    assert provider.invocations == 3


def test_crash_before_final_reuses_design_and_both_decisions(tmp_path, monkeypatch):
    go, _, policy, provider = initial_draft(tmp_path, monkeypatch)
    policy["firstDraft"]["reviewBudget"] = LIMITS
    provider.verdicts = iter(["accept", "accept"])

    def respond(role, prompt):
        identity, answer = provider(role, prompt)
        if role == "author":
            answer = {**answer, "design": DESIGN}
        return identity, answer

    monkeypatch.setattr(loop, "native", lambda *_: respond)
    publish = loop.c.publish

    def interrupted(path, value, **kwargs):
        if path.name == "final.json":
            raise InterruptedError
        publish(path, value, **kwargs)

    monkeypatch.setattr(loop.c, "publish", interrupted)
    with pytest.raises(InterruptedError):
        go()
    monkeypatch.setattr(loop.c, "publish", publish)
    assert go()["state"] == "plan_reviewed"
    assert provider.calls == ["author", "lead", "review"]


@pytest.mark.parametrize("threshold", ["0.01", ".025", "０．００１"])
def test_probability_before_item_label_is_not_an_allocation(threshold):
    from scripts.research_dawn_plan import compile_design

    base = {"sample": "pool", "metrics": "paired", "budget": "fixed"}
    edits = {"method": f"报告 p1 < {threshold} 题占比和配对差"}
    _, checked = compile_design(base, edits, DESIGN, LIMITS)
    assert checked["total"] == DESIGN["total"]
    for count in ("16题", "8格", "分配 810 次评测"):
        with pytest.raises(ValueError, match="正文"):
            compile_design(
                base, {"method": edits["method"] + "，另加" + count}, DESIGN, LIMITS
            )
