"""Real SQLite/control integration; transport and reviewer stay in the sandbox."""

from copy import deepcopy

import pytest

from core.research.workflow import dawn_diagnostic as audit
from core.research.workflow.dawn_continuation import canonical, digest, read
from scripts import research_dawn_binding as binding
from scripts import research_dawn_continuation as cycle
from tests.test_dawn_continuation import lead, put, seed


def result_for(cases):
    return {
        "values": [
            {
                "input": digest(row["arms"][arm]["target"].encode()),
                "base": [1, 2, 3, 4],
                "early": [4, 3, 2, 1],
            }
            for row in cases
            for arm in audit.ARMS
        ],
        "wire": True,
        "updates": 0,
        "unchanged": 115,
    }


@pytest.fixture
def stage(tmp_path, monkeypatch):
    team, ledger, _parent, _control, project = seed(tmp_path, hold=True)
    path = tmp_path / "dispatch/active-return.json"
    put(path, **read(path), kind="completed_training")
    calls = []

    def review(folder, proposal, revision, pin):
        calls.append("direction")
        return {
            "proposal": digest(canonical(proposal)),
            "revision": revision,
            "route": {
                "action": "diagnose",
                "agent": "a",
                "review_agent": "b",
                "session": "a1",
                "review_session": "b1",
                "branch": "step-binding",
                "assessment": {"classification": "diagnose"},
                "review_verdict": "accept",
            },
        }

    def release(folder, batch, child, revision, pin, out, check):
        sha = digest((batch / "release.json").read_bytes())
        marker = out / f"preflight-{child}-{revision}-{sha}.json"
        if not marker.exists():
            calls.append("release")
            put(
                tmp_path / f"dispatch/control.db.reviews/{child}.{revision}.json",
                round=child,
                revision=revision,
                release=sha,
                verdict="accept",
                classification="diagnose",
                action="diagnose",
                agent="lead",
                review_agent="other",
                session="x",
                review_session="y",
                review="1" * 64,
                subject="2" * 64,
                evidence="3" * 64,
            )
            put(marker, action="diagnose")
        return read(marker)

    facts = {
        "counts": {"keep": {"parsed": 47, "wrong": 13, "wrongButCorrect": 3}},
        "review": "a" * 64,
    }
    cases = audit.design(facts, set())

    def execute(pin, child, program, sha):
        calls.append("gpu")
        assert (
            _control.handle({"action": "status", "requestId": "status"})["active"]
            == child
        )
        assert ledger.get_round(team_id="dawn", round_id=child)["status"] == "running"
        return dict(result_for(cases), round=child, source=sha)

    monkeypatch.setattr(cycle, "scientific_review", review)
    monkeypatch.setattr(cycle, "review_package", release)
    monkeypatch.setattr(binding.audit, "verify", lambda *_: (facts, set()))
    monkeypatch.setattr(binding.worker, "installed", lambda *_: None)
    monkeypatch.setattr(
        binding.worker, "prepare", lambda *_: ("fixed", {"program": "f" * 64})
    )
    monkeypatch.setattr(binding.worker, "idle", lambda *_: True)
    monkeypatch.setattr(binding.worker, "execute", execute)

    def run():
        return cycle.run(
            tmp_path, team, execute=True, adapter_pin="review", binding_pin="worker"
        )

    return run, calls, team, ledger, project


def test_closed_loop(stage, monkeypatch):
    run, calls, team, ledger, _ = stage
    child = run()["child"]
    assert read(team / "automation.json")["nextRoundId"] == child
    assert run()["state"] == "release_reviewed"
    with monkeypatch.context() as m:
        m.setattr(binding.worker, "idle", lambda *_: False)
        assert run()["state"] == "waiting_idle_gpu"
    assert not ledger.list_experiments(team_id="dawn", round_id=child)
    result = run()
    assert result["state"] == "awaiting_review"
    current = read(team / "automation.json")
    assert current["roundId"] == child and current["stage"] == "review_ready"
    assert not current["knowledgeId"] and not current["nextRoundId"]
    public = read(team / f"iteration-packages/{child}.json")
    assert len(public["experiments"][0]["entries"]) == 8
    repeated = run()
    assert (
        repeated["state"] == result["state"] and repeated["result"] == result["result"]
    )
    assert calls == ["direction", "release", "gpu"]
    [exp] = ledger.list_experiments(team_id="dawn", round_id=child)
    assert exp["status"] == "awaiting_review" and exp["approvedBy"] != exp["proposedBy"]


def test_lost_ack(stage, monkeypatch):
    run, calls, *_ = stage
    run()
    run()

    def fail(*args):
        calls.append("lost")
        raise TimeoutError

    monkeypatch.setattr(binding.worker, "execute", fail)
    with pytest.raises(TimeoutError):
        run()
    assert run()["state"] == "reconcile"
    assert calls.count("lost") == 1


def test_external_draft(stage):
    run, calls, _, ledger, project = stage
    ledger.create_round(
        team_id="dawn",
        project_id=project,
        actor=lead,
        idempotency_key="external",
        title="other",
        objective="keep",
    )
    assert run()["state"] == "external_owner"
    assert calls == ["direction"]


def test_no_grant(stage, tmp_path):
    run, calls, *_ = stage
    run()
    run()
    receipt = next((tmp_path / "dispatch/control.db.reviews").glob("*.json"))
    receipt.unlink()
    with pytest.raises(ValueError, match="missing"):
        run()
    assert "gpu" not in calls


def test_mismatched_gold_and_nan():
    cases = audit.design({"audit": "one"}, set())
    result = result_for(cases)
    assert audit.summarize(cases, result)["clusters"] == 24
    changed = deepcopy(result)
    changed["values"][0]["base"][1] = float("nan")
    with pytest.raises(ValueError, match="logits"):
        audit.summarize(cases, changed)
    cases[0]["arms"]["critical"]["gold"] = "?"
    with pytest.raises(ValueError, match="label"):
        audit.summarize(cases, result)


def test_raw_cross_check():
    cases = audit.design({"audit": "case"}, set())
    questions = []
    details = []
    observations = []
    trace = {}
    arms = ["base", "early", "frozen", "one", "keep", "plain", "swapped"]
    for row in cases:
        i = row["id"]
        source = row["arms"]["original"]
        questions.append({**row, **source})
        answers = dict.fromkeys(arms, source["gold"])
        details.append({**questions[-1], "answers": answers, "cut": []})
        init = audit.truth(source["target"])[2]
        text = (
            "初始状态："
            + "、".join(x + y + "夹" for x, y in init.items())
            + "。\n最终答案："
            + source["gold"]
        )
        observations.append(
            {"id": i, "rows": {k: {"text": text, "eos": True} for k in arms}}
        )
        trace[i] = {k: {"init": True} for k in arms}
    m = {"details": details, "full": dict.fromkeys(arms, 48)}
    assert audit.recount(questions, observations, m, trace)["keep"]["correctBoth"] == 48
    trace[i]["keep"]["init"] = False
    with pytest.raises(ValueError, match="trace mismatch"):
        audit.recount(questions, observations, m, trace)
    observations[-1]["rows"]["keep"]["text"] = text[:-1] + "?"
    with pytest.raises(ValueError, match="raw answer"):
        audit.recount(questions, observations, m, trace)


def test_reject_release_prevents_claim(stage, monkeypatch):
    run, calls, *_ = stage
    run()
    monkeypatch.setattr(cycle, "review_package", lambda *_: {"action": "hold"})
    assert run()["state"] == "review_hold"
    assert "gpu" not in calls


def test_package_drift(stage, tmp_path):
    run, calls, *_ = stage
    run()
    run()
    [p] = tmp_path.glob("r999r-*/questions.json")
    put(p, cases=[])
    with pytest.raises(ValueError, match="conflict"):
        run()
    assert "gpu" not in calls


def test_incomplete_direction_cannot_launch():
    assert not binding.eligible(
        {"action": "diagnose", "review_verdict": "accept", "branch": "step-binding"}
    )
    assert binding.next_batch("r202c-20261226") == "r202d-20261226"
    assert binding.next_batch("r201z-20261226") == "r202a-20261226"


def test_exact_p_uses_clusters_not_individual_questions():
    examples = audit.design({"audit": "case"}, set())
    assert len(examples) == 48
    rows = result_for(examples)
    for i, case in enumerate(examples):
        for j, k in enumerate(audit.ARMS):
            scores = [0] * 4
            scores[audit.PEOPLE.index(case["arms"][k]["gold"])] = 1
            cell = rows["values"][3 * i + j]
            cell["early"] = scores
            cell["base"] = scores if k != "critical" else scores[-1:] + scores[:-1]
    actual = audit.summarize(examples, rows)
    assert actual["net"] == 48 and actual["p"] == 2 / 2**24 and actual["supported"]


def test_restart_after_submission_only_repairs_projection(stage, monkeypatch):
    run, calls, team, ledger, _ = stage
    child = run()["child"]
    run()

    def interrupted(*args):
        raise OSError("index unavailable")

    with monkeypatch.context() as m:
        m.setattr(binding, "publish_package", interrupted)
        with pytest.raises(OSError, match="index unavailable"):
            run()
    assert (
        ledger.list_experiments(team_id="dawn", round_id=child)[0]["status"]
        == "awaiting_review"
    )
    assert read(team / "automation.json")["stage"] == "drafted"
    assert run()["state"] == "awaiting_review"
    assert read(team / "automation.json")["roundId"] == child
    assert calls.count("gpu") == 1
