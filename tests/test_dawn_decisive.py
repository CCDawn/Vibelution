"""Real control and ledger, with a stubbed worker and independent reviewer."""

from copy import deepcopy

import pytest

from core.research.workflow.dawn_continuation import digest, read
from core.research.workflow.dawn_decisive_data import make_cases
from scripts import research_dawn_continuation as cycle
from scripts import research_dawn_decisive as study
from tests.test_dawn_continuation import put, seed


def example(cases):
    def scores(symbol):
        return [float(k == symbol) for k in study.audit.LETTERS]

    fit = cases["fit"]
    test = cases["test"]
    return {
        "unchanged": 115,
        "updates": 32,
        "change": 1,
        "gradients": [[0.1, 0.1]] * 32,
        "fit": [r["id"] for r in fit],
        "test": [
            {
                "id": r["id"],
                "delta": 0.2,
                **{
                    k: scores(r["foil"] if k in ("wrong", "swapped") else r["gold"])
                    for k in study.audit.ARMS
                },
            }
            for r in test
        ],
        "history": [
            {"step": step, "scores": [[scores(r["gold"])] * 2 for r in fit]}
            for step in (0, 16, 32)
        ],
    }


@pytest.fixture
def stage(tmp_path, monkeypatch):
    team, ledger, folder, control, _ = seed(tmp_path)
    calls = []
    request = {
        "parent": read(team / "automation.json")["roundId"],
        "operation": "dawn-decisive-v1",
        "revision": 3,
        "batch": folder.name,
        "knowledge": "k",
        "evidence": "c" * 64,
    }
    pin = put(tmp_path / "dispatch/priority.json", **request)
    put(tmp_path / "dispatch/active-return.json", round="rnd_" + "f" * 32)
    assert control.handle(
        {
            "action": "guide",
            "guidance": study.GUIDANCE,
            "expectedRevision": 2,
            "requestId": "test",
        }
    )["ok"]
    cases = make_cases("test", set())
    monkeypatch.setattr(study, "design", lambda *_: ({}, cases))
    monkeypatch.setattr(cycle, "recent", lambda *_: [])
    monkeypatch.setattr(study.probe.worker, "installed", lambda *_: None)
    monkeypatch.setattr(
        study.probe, "prepare", lambda *_: ("fixed", {"program": "1" * 64})
    )
    monkeypatch.setattr(study.probe.worker, "idle", lambda *_: True)

    def review(folder, batch, child, revision, pin, out, check, *, sealed):
        assert sealed
        sha = digest((batch / "release.json").read_bytes())
        marker = out / f"preflight-{child}-{revision}-{sha}.json"
        if not marker.exists():
            calls.append("review")
            put(
                tmp_path / f"dispatch/control.db.reviews/{child}.{revision}.json",
                round=child,
                revision=revision,
                release=sha,
                agent="lead",
                review_agent="review",
                session="a",
                review_session="b",
                action="diagnose",
                classification="diagnose",
                verdict="accept",
                review="1" * 64,
                subject="2" * 64,
                evidence="3" * 64,
            )
            put(marker, action="diagnose")
        return read(marker)

    def execute(pin, child, program, sha):
        calls.append("execute")
        assert cycle.status(control)["active"] == child
        assert ledger.get_round(team_id="dawn", round_id=child)["status"] == "running"
        return {"source": sha, "round": child, **example(cases)}

    monkeypatch.setattr(cycle, "review_package", review)
    monkeypatch.setattr(study.probe.worker, "execute", execute)

    def run():
        return cycle.run(
            tmp_path,
            team,
            execute=True,
            adapter_pin="adapter",
            binding_pin="engine",
            priority_pin=pin,
        )

    return run, calls, team, control


def test_authorized_once(stage, monkeypatch):
    run, calls, team, control = stage
    child = run()["child"]
    assert run()["state"] == "release_reviewed"
    monkeypatch.setattr(study.probe.worker, "idle", lambda *_: False)
    assert run()["state"] == "waiting_idle_gpu"
    monkeypatch.setattr(study.probe.worker, "idle", lambda *_: True)
    assert run()["state"] == run()["state"] == "awaiting_review"
    assert calls == ["review", "execute"]
    assert cycle.status(control)["active"] is None
    assert read(team / "automation.json")["roundId"] == child
    exp = read(team / f"iteration-packages/{child}.json")["experiments"][0]
    assert exp["mode"] == "training" and "measurement.json" in {
        x["name"] for x in exp["entries"]
    }


def test_control_superseded(stage):
    run, calls, _, control = stage
    run()
    run()
    assert control.handle(
        {
            "action": "guide",
            "guidance": "changed",
            "expectedRevision": 3,
            "requestId": "change",
        }
    )["ok"]
    assert run()["state"] == "superseded"
    assert calls == ["review"]


def test_hold(stage, monkeypatch):
    run, calls, _, _ = stage
    run()
    monkeypatch.setattr(cycle, "review_package", lambda *a, **k: {"action": "hold"})
    assert run()["state"] == "review_hold"
    assert not calls


def test_lost_ack(stage, monkeypatch):
    run, calls, _, _ = stage
    run()
    run()

    def lose(*_):
        calls.append("lost")
        raise TimeoutError

    monkeypatch.setattr(study.probe.worker, "execute", lose)
    with pytest.raises(TimeoutError):
        run()
    assert run()["state"] == "reconcile"
    assert calls == ["review", "lost"]


def test_pins(stage, tmp_path):
    run, calls, _, _ = stage
    put(tmp_path / "dispatch/priority.json", operation="changed")
    with pytest.raises(ValueError, match="digest"):
        run()
    assert not calls


def test_recount():
    cases = make_cases("audit", set())
    data = example(cases)
    stats = study.audit.summarize(cases, data)
    assert stats["paired"]["right"] == {"net": 32, "wins": 32, "losses": 0, "p": 2**-31}
    assert stats["both"]["right"] == 32 and stats["stable"]["ctm"]
    assert study.audit.prediction([1, 1, 0, 0]) == "-"
    for key, bad in (
        ("unchanged", 114),
        ("change", 0),
        ("updates", 31),
        ("test", data["test"][:-1]),
        ("gradients", [[0, 0]] * 32),
    ):
        with pytest.raises(ValueError):
            study.audit.summarize(cases, {**data, key: bad})
    bad = deepcopy(data)
    bad["history"][-1]["scores"][1][0] = [0] * 4
    with pytest.raises(ValueError, match="premature"):
        study.audit.summarize(cases, bad)
    bad["test"][0]["right"][0] = float("nan")
    with pytest.raises(ValueError, match="scores"):
        study.audit.summarize(cases, bad)


def test_blind_payload(monkeypatch):
    worker = study.probe.worker
    monkeypatch.setattr(
        worker,
        "installed",
        lambda _: ("def run(mode,pr):\n pass\n" + worker.PROBE, None, {}),
    )
    code, _ = study.probe.prepare("pin", "child", make_cases("blind", set()))
    import ast

    request = ast.literal_eval(code.splitlines()[1].split("=", 1)[1])
    assert all(
        "gold" not in r and "foil" not in r and len(r["rightFacts"]) == 4
        for r in request["test"]
    )
    assert len(request["fit"]) == 8 and all(
        set(row) == {"gold", "id", "target"} for row in request["fit"]
    )


def test_review_checks_full_method_and_retains_other_warnings(monkeypatch):
    from types import SimpleNamespace

    from core.web.services import research_handoff

    path = "/api/teams/dawn/research-r3/handoff"
    small = {
        "stage": "drafted",
        "current": {"roundId": "p"},
        "next": {"roundId": "c", "objective": "…"},
        "knowledgeId": "k",
        "updatedAt": "t",
        "warnings": ["TEXT_TRUNCATED"],
        "truncated": True,
    }
    full = deepcopy(small)
    full["next"]["objective"] = (
        f"承接 k。{study.METHOD} 判负条件为预注册条件不满足即停。 仅登记草案，执行须独立审批。"
    )
    full.update(warnings=[], truncated=False)
    monkeypatch.setattr(
        research_handoff,
        "read_research_handoff",
        lambda team, review_objective=False: full if review_objective else small,
    )
    bridge = study.ReviewBridge(SimpleNamespace(api=lambda path: small))
    assert bridge.api(path) == full
    full["warnings"] = ["AUTOMATION_STALE"]
    with pytest.raises(ValueError):
        bridge.api(path)
    full["warnings"] = []
    full["next"]["objective"] += "!"
    with pytest.raises(ValueError):
        bridge.api(path)


@pytest.mark.parametrize(
    "reason", ["new_evidence_required", "review_hold", "evidence_reused"]
)
def test_only_incomplete_evidence_can_receive_one_supplement(
    tmp_path, monkeypatch, reason
):
    from types import SimpleNamespace

    batch = tmp_path / "batch"
    sha = put(batch / "release.json", round="child")
    out = tmp_path / "out"
    original = out / f"preflight-child-3-{sha}.json"
    put(
        original,
        child="child",
        release=sha,
        revision=3,
        action="return_main",
        reason=reason,
    )
    before = original.read_bytes()
    extra = {
        "observations": {
            "a": {"state": True, "solved": True},
            "b": {"state": False, "solved": False},
        }
    }
    monkeypatch.setattr(study, "step_six", lambda _: extra)
    monkeypatch.setattr(cycle, "installed_review", lambda *_: (None, None))
    monkeypatch.setattr(cycle, "recent", lambda *_: [])
    calls = []

    def prepare(*_):
        calls.append(True)
        assert svc.evidence != "old" and "1/1" in svc.brief
        return {"action": "hold", "reason_code": "review_hold"}

    svc = SimpleNamespace(brief="", evidence="old", prepare_release=prepare)
    monkeypatch.setattr(cycle, "review_session", lambda *a, **k: svc)
    for _ in range(2):
        result = cycle.review_package(
            tmp_path, batch, "child", 3, "pin", out, lambda: None, sealed=True
        )
        assert result["action"] in ("hold", "return_main")
    assert len(calls) == int(reason == "new_evidence_required")
    assert original.read_bytes() == before


def test_wire_proof_is_not_a_grant(tmp_path):
    batch = tmp_path / "batch"
    put(batch / "wire-audit/formal-route.json", route={"action": "diagnose"})
    with pytest.raises(ValueError, match="missing"):
        study.wire_review(batch, "child", 42, "sha")


def test_recorded_pair_stops_before_old_ticket(tmp_path):
    team, _, folder, control, _ = seed(tmp_path)
    hand = read(team / "automation.json")
    rid = hand["roundId"]
    assert control.handle(
        {
            "action": "guide",
            "guidance": study.GUIDANCE,
            "expectedRevision": 2,
            "requestId": "hold-state",
        }
    )["ok"]
    req = {
        "operation": "dawn-decisive-v1",
        "batch": "r999p-20261225",
        "revision": 1,
        "parent": "rnd_" + "c" * 32,
    }
    pin = put(tmp_path / "dispatch/priority.json", **req)
    put(tmp_path / "dispatch/active-return.json", round=req["parent"])
    cross = put(folder / "cross-check.json", request=req)
    manifest = put(
        folder / "release.json", round=rid, files={"cross-check.json": cross}
    )
    m = put(folder / "measurement.json", ok=True)
    post = put(folder / "post-result.json", measurement=m, direction={"action": "hold"})
    pkg = put(folder / "package-verified.json", **{"measurement.json": m})
    pins = {
        "release.json": manifest,
        "measurement.json": m,
        "package-verified.json": pkg,
        "post-result.json": post,
    }
    signoff = put(folder / "signoff.json", round=rid, pins=pins, summary="record")
    proof = put(
        folder / "evidence_receipt.json",
        round=rid,
        pins=pins,
        summary="record",
        promote=False,
        signoff=signoff,
    )
    put(
        folder / "kb-receipt.json", round=rid, knowledge=proof, retrieved=True, item="k"
    )
    put(
        folder / "schedule.json",
        round=rid,
        status="recorded",
        item="k",
        autoLaunch=False,
        nextAction="hold",
        digest=manifest,
    )

    def tick():
        return cycle.run(tmp_path, team, execute=True, priority_pin=pin)

    assert (
        tick()
        == tick()
        == {"state": "hold", "reason": "record_only", "child": rid, "knowledge": "k"}
    )
    assert (
        read(team / "automation.json") == hand
        and cycle.status(control)["revision"] == 3
    )
    put(team / "automation.json", **dict(hand, knowledgeId="wrong"))
    with pytest.raises(ValueError, match="unverified priority hold"):
        tick()
    put(team / "automation.json", **hand)
    assert control.handle(
        {
            "action": "guide",
            "guidance": "superseded",
            "expectedRevision": 3,
            "requestId": "later",
        }
    )["ok"]
    assert tick()["state"] == "waiting_return_ticket"
