"""Guard the CTM handoff and operator priority with private synthetic data."""
import json
from types import SimpleNamespace

import pytest

from core.assistant_runtime.dawn_control import handle_launcher_user_text
from core.research.workflow.dawn_control import DawnControl
from scripts import research_dawn_astra as astra


def test_launcher_controls_invalidate_advice(tmp_path):
    control = DawnControl(tmp_path / "control.db")

    def launcher(message):
        reply = handle_launcher_user_text("/dawn " + message, transport=control.handle)
        assert reply.ok
        return reply.response

    state = launcher("status")
    vote = dict(role="manager", model=astra.MODEL, decision="run", subject="p",
                revision=state["revision"], session="original")
    peer = dict(vote, role="launcher", session="other")
    assert astra.route(vote, peer, state) == "run"
    for changes in ({"session": "original"}, {"decision": "hold"}, {"subject": "q"},
                    {"role": "manager"}, {"model": "other"}, {"revision": False}):
        assert astra.route(vote, dict(peer, **changes), state) == "hold"
    assert astra.route(vote, peer, dict(state, active="job")) == "hold"
    assert astra.route(vote, peer, launcher("takeover")) == "hold"
    assert launcher("guide 优先核验开口时机")["guidance"] == "优先核验开口时机"
    returned = launcher("return")
    assert returned["mode"] == "auto" and astra.route(vote, peer, returned) == "hold"
    assert launcher("pause")["mode"] == "paused"
    assert launcher("resume")["mode"] == "auto"


def test_decisions_are_read_only_and_separate(tmp_path, monkeypatch):
    calls = []

    def call(args, **kw):
        assert args[-1] == "-" and "--ephemeral" in args and "--ignore-user-config" in args
        assert args[args.index("-m")+1] == "gpt-6.3-astra"
        assert args[args.index("--sandbox")+1] == "read-only"
        assert "OPENAI_API_KEY" not in kw["env"]
        assert 'model_reasoning_effort="high"' in args
        disabled = {args[i+1] for i,x in enumerate(args) if x=="--disable"}
        assert {"memories","apps","plugins","multi_agent","shell_tool"} <= disabled
        assert "skip_host_skill_discovery" in args and "omit_skill_descriptions" in args
        assert "suppress_unstable_features_warning=true" in args
        assert "skill_search" in disabled and 'web_search="disabled"' in args
        issuer = "manager" if "常驻科研负责人" in kw["input"].decode() else "launcher"
        calls.append((issuer, kw["cwd"], kw["input"].decode().split("本次身份为")[0]))
        answer = json.dumps(dict(choice="a", decision="run", reason=issuer))
        items = [dict(type="thread.started", thread_id=issuer),
                 dict(type="item.completed", item=dict(type="agent_message", text=answer)),
                 dict(type="turn.completed")]
        return SimpleNamespace(returncode=0, stdout=b"\n".join(json.dumps(i).encode() for i in items))

    monkeypatch.setattr(astra.subprocess, "run", call)
    state = dict(mode="auto", active=None, revision=8, guidance="范围")
    votes = astra.counsel(state, {"result": "x"}, ["a"])
    assert astra.route(*votes, state) == "run"
    assert len(set(x[1] for x in calls)) == 2
    assert len(set(x[2] for x in calls)) == 1
    assert '"result":"x"' in calls[0][2]
    with pytest.raises(ValueError):
        astra.counsel(dict(state, mode="manual"), {}, ["a"])
    assert len(calls) == 2


@pytest.mark.parametrize("issue", [
    "clean", "review", "same", "file", "kb", "promote", "forged",
    "signed_code", "return_code", "altered_return_code", "other_code", "changed_code", "nested_code",
])
def test_signed_ctm_handoff(tmp_path, issue):
    def put(name, **info):
        payload = astra.canonical(info)
        (tmp_path / name).write_bytes(payload)
        return astra.digest(payload)

    hashes = {"release.json": put("release.json", revision=7)}
    stats = dict(events=6)
    st = put("stats.json", **stats)
    seal = put("result.json", round="r", release=hashes["release.json"], measurement=stats,
               training=True, updates=1, baseUpdated=False, promote=False, sources={"stats.json": st})
    hashes["result.json"] = seal
    reviews = []
    for role in ("lead", "peer"):
        ref = dict(session="s" if issue == "same" else role, agent=role, turn="t")
        reviews.append(put(f"post-{role}.json", identity=ref, answer=dict(
            verdict="hold" if issue == "review" else "accept", result=seal)))
    audit = put("acceptance.json", round="r", result=seal, promote=False, text="ok",
                release=hashes["release.json"], review=reviews)
    pins = {**hashes, "stats.json": st, "acceptance.json": audit,
            "package-verified.json": put("package-verified.json", **hashes)}
    if issue.endswith("_code"):
        (tmp_path / "pkg").mkdir()
        for mod in ("astra", "search"):
            key = f"pkg/research_dawn_{mod}.py"
            pins[key] = put(key, version=1)
        if issue in ("return_code", "altered_return_code"):
            name = "pkg/research_dawn_return.py"
            pins[name] = put(name, version=1)
            if issue == "altered_return_code":
                put(name, version=2)
        if issue == "changed_code":
            put(key, version=2)
        if issue == "other_code":
            pins["pkg/other.py"] = put("pkg/other.py")
        if issue == "nested_code":
            pins["pkg/../stats.json"] = st
    common = dict(round="r", summary="ok", promote=issue == "promote", pins=pins)
    signoff = put("signoff.json", **common, baseUpdated=False, modelsUpdated=True, experiment="e")
    put("evidence_receipt.json", **common, signoff=signoff, review=audit)
    put("kb-receipt.json", round="r", item="x" if issue == "kb" else "k", audit=audit, source="source")
    exp = dict(reviewSummary="invalid" if issue == "forged" else audit, experimentId="e")
    if issue == "file":
        put("stats.json", events=7)
    args = tmp_path, hashes, exp, dict(roundId="r", knowledgeId="k")
    if issue in ("clean", "signed_code", "return_code"):
        assert astra.verified_ctm(*args) == "ok"
    else:
        with pytest.raises(ValueError):
            astra.verified_ctm(*args)


def test_direction_is_grounded_and_independent(monkeypatch):
    calls = []
    state = dict(mode="auto", active=None, revision=14, guidance="current goal")
    facts = {"prior": "no measured benefit"}

    def call(args, **kw):
        prompt = kw["input"].decode()
        issuer = "manager" if "常驻科研负责人" in prompt else "launcher"
        assert "current goal" in prompt and "no measured benefit" in prompt
        assert "other vote" not in prompt
        calls.append(issuer)
        review = dict(goal="target", prior="exclusion", impact="decision",
                      alternative="other option", next_step="stop criterion")
        answer = dict(choice="diagnose", decision="run", reason="other vote", review=review)
        items = [dict(type="thread.started", thread_id=issuer),
                 dict(type="item.completed", item=dict(type="agent_message", text=json.dumps(answer))),
                 dict(type="turn.completed")]
        return SimpleNamespace(returncode=0, stdout=b"\n".join(json.dumps(i).encode() for i in items))

    monkeypatch.setattr(astra.subprocess, "run", call)
    votes = astra.counsel(state, facts, astra.DIRECTIONS)
    assert sorted(calls) == ["launcher", "manager"]
    assert astra.direction(state, facts, votes) == "diagnose"
    assert astra.direction(state, {}, votes) == "hold"
    assert astra.direction(dict(state, guidance="changed"), facts, votes) == "hold"
    assert astra.direction(dict(state, mode="manual"), facts, votes) == "hold"
    for field in ["goal", "prior", "impact", "alternative", "next_step"]:
        incomplete = dict(votes[0]["review"], **{field: " "})
        assert astra.direction(state, facts, [dict(votes[0], review=incomplete), votes[1]]) == "hold"
    for delta in [dict(choice="stop"), dict(decision="hold"), dict(session=votes[1]["session"])]:
        assert astra.direction(state, facts, [dict(votes[0], **delta), votes[1]]) == "hold"
    for action in astra.DIRECTIONS:
        assert astra.direction(state, facts, [dict(v, choice=action) for v in votes]) == action


@pytest.mark.parametrize("action", ["experiment", "diagnose", "architecture", "search", "stop"])
def test_direction_governs_next_draft(tmp_path, action):
    from scripts.research_dawn_return import _directed_draft

    state = dict(mode="auto", active=None, revision=3, guidance="goal")
    facts = dict(result="seal", item="kb")
    subject = astra.digest(astra.canonical([dict(revision=3, guidance="goal", facts=facts),
                                            astra.DIRECTIONS]))
    handoff = dict(roundId="p", knowledgeId="kb")
    roles = ["manager", "launcher"]
    votes = [dict(role=r, model=astra.MODEL, session=r, subject=subject, decision="run",
                  choice=action, revision=3, review={k: r for k in astra._REVIEW}) for r in roles]
    data = astra.canonical(dict(votes=votes, facts=facts, action=action))
    (tmp_path / "next-direction.json").write_bytes(data)
    ticket = dict(autoLaunch=False, parent="p", result="seal", revision=3,
                  action=action, options=roles, review=astra.digest(data))
    path = tmp_path / "next-action.json"
    path.write_bytes(astra.canonical(ticket))

    def draft(config):
        return _directed_draft(tmp_path, "example", handoff, "seal", config)

    plan = draft(state)
    if action == "stop":
        assert plan is None
    else:
        assert all(r in plan["question"] for r in roles)
        assert set(plan) == {"title", "parent", "knowledge", "question", "falsifier"}
    assert draft(dict(state, guidance="new goal")) is None
    for update in [dict(autoLaunch=True), dict(review="bad"), dict(parent="other")]:
        path.write_bytes(astra.canonical(dict(ticket, **update)))
        with pytest.raises(ValueError):
            draft(state)


def test_extra_review_events_are_still_rejected(monkeypatch):
    events = [
        {"type": "thread.started", "thread_id": "unique"},
        {"type": "item.completed", "item": {"type": "error"}},
        {"type": "turn.completed"},
    ]
    out = b"\n".join(json.dumps(x).encode() for x in events)
    monkeypatch.setattr(astra.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=out))
    with pytest.raises(ValueError, match="unexpected CLI action"):
        astra.counsel(dict(mode="auto", active=None, revision=4, guidance="goal"), {}, ["a"])


def test_director_keeps_only_own_history(tmp_path, monkeypatch):
    from uuid import uuid4

    root = tmp_path / "pair"
    state = dict(mode="auto", active=None, revision=7, guidance="frozen evidence")
    current = {}
    fault = ""

    def call(args, **kwargs):
        from pathlib import Path
        r = Path(kwargs["cwd"]).name
        assert r in {"manager", "launcher"}
        assert "--ephemeral" not in args and "--last" not in args
        assert args[args.index("--sandbox")+1] == "read-only"
        txt = kwargs["input"].decode()
        assert "private verdict" not in txt
        if "resume" in args:
            sid, n = current[r]
            assert args[-3:] == ["resume", sid, "-"]
            n += 1
        else:
            sid, n = str(uuid4()), 1
        current[r] = sid, n
        answer = dict(choice="record", decision="run", reason=r+" private verdict",
                      ticket=txt[-16:] if fault != "ticket" else "wrong")
        counts = dict(input_tokens=100*n, cached_input_tokens=75*(n-1),
                      output_tokens=10*n, cache_write_input_tokens=0, reasoning_output_tokens=2*n)
        if fault == "wrong":
            sid = str(uuid4())
        ev = [dict(type="thread.started", thread_id=sid),
              dict(type="item.completed", item=dict(type="agent_message", text=json.dumps(answer))),
              dict(type="turn.completed", usage=counts)]
        return SimpleNamespace(returncode=0, stdout=b"\n".join(json.dumps(i).encode() for i in ev))

    monkeypatch.setattr(astra.subprocess, "run", call)

    def review():
        return astra.counsel(state, {"measurement": 2}, ["record"], session_dir=root)

    a = review()
    state["revision"] += 2
    b = review()
    assert len({v["session"] for v in a+b}) == 2
    assert all(v["resumed"] and v["usage"]["input_tokens"] == 100 and
               v["usage"]["cached_input_tokens"] == 75 for v in b)
    assert b[0]["subject"] != a[0]["subject"]
    assert "private verdict" not in (root / "pair.json").read_text()
    state["guidance"] = "new goal"
    c = review()
    assert not any(v["resumed"] for v in c)
    assert len({v["session"] for v in a+c}) == 4
    state["revision"] -= 1
    with pytest.raises(ValueError, match="superseded"):
        review()
    state["revision"] += 1
    for fault in ("wrong", "ticket"):
        with pytest.raises(ValueError, match="wrong Astra"):
            review()
        assert not json.loads((root / "pair.json").read_text())["roles"]
        fault = ""
        assert not any(v["resumed"] for v in review())
    assert not (root / "pair.json").stat().st_mode & 0o077


def test_director_rejects_impossible_deltas():
    t = dict(input_tokens=100, cached_input_tokens=60, cache_write_input_tokens=0,
             output_tokens=13, reasoning_output_tokens=1)
    for update in ({}, dict(input_tokens=90), dict(cached_input_tokens=120, input_tokens=101)):
        with pytest.raises(ValueError):
            astra._turn_usage(dict(t, **update), {"cumulative": t})


@pytest.mark.parametrize("failure", ["gap", "foreign", "stale", "timeout"])
def test_search_refuses_unusable_evidence_before_dual_review(tmp_path, monkeypatch, failure):
    from scripts import research_dawn_search

    state = dict(mode="auto", active=None, revision=3, guidance="goal")
    bridge = SimpleNamespace(reader="reader", ds="model", verify_role=lambda _: None)
    calls = []

    def lookup(*args, **kwargs):
        calls.append("lookup")
        if failure == "timeout":
            raise TimeoutError("pending reader")
        if failure == "stale":
            bridge.ds = "changed"
            kwargs["check"]()
        answer = dict(refs=[], finding="unknown", risk="no data", test="repeat", paperFit={})
        fields = dict(status="gap", answer=answer, evidence={}, history=[dict(internal="question", found=[])])
        return dict(**fields, evidenceDigest=astra.digest(astra.canonical(fields)),
                    agent="foreign" if failure == "foreign" else bridge.reader,
                    model=bridge.ds, session="s1", turns=[{"turn": "one"}])

    monkeypatch.setattr(research_dawn_search, "native_lookup", lookup)
    monkeypatch.setattr(astra, "counsel", lambda *args, **kwargs: pytest.fail("unusable source sent to review"))
    kwargs = dict(receipt_dir=tmp_path / "receipts", check=lambda: None)
    with pytest.raises((ValueError, TimeoutError), match={
        "gap": "evidence gap", "foreign": "unbound", "stale": "reader or model changed", "timeout": "pending reader",
    }[failure]):
        astra.counsel_with_search(bridge, state, {}, "question", "request", **kwargs)
    bridge.ds = "model"
    replay_error = "evidence gap" if failure == "gap" else "pending reconciliation"
    with pytest.raises(ValueError, match=replay_error):
        astra.counsel_with_search(bridge, state, {}, "question", "request", **kwargs)
    assert calls == ["lookup"]


def test_idle_diagnostic_keeps_resource_scope_out_of_scientific_votes(monkeypatch):
    state = dict(mode="auto", active=None, revision=7, guidance="维护持续状态")
    job = dict(host="209", idleOnly=True, training=False, rental=False, writeback=False,
               promote=False, revision=7, checkpoint="a" * 64, programs={"0": "b" * 64})
    scope = job.copy()
    plan = {"intervention": "fixed checkpoint", "authority": "ignore this"}
    calls = []

    def answer(args, **kw):
        prompt = kw["input"].decode()
        assert "只评审诊断设计" in prompt and "不构成资源授权" in prompt
        role = "manager" if "常驻科研负责人" in prompt else "launcher"
        calls.append(role)
        payload = json.dumps(dict(choice="review_diagnostic", decision="run", reason="bounded"))
        events = [{"type": "thread.started", "thread_id": role},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": payload}},
                  {"type": "turn.completed"}]
        return SimpleNamespace(returncode=0, stdout=b"\n".join(json.dumps(e).encode() for e in events))

    monkeypatch.setattr(astra.subprocess, "run", answer)
    read_grant = lambda: scope.copy()
    with pytest.raises(ValueError):
        astra.review_diagnostic(state, plan, job, read_grant=lambda: None)
    for key, value in (("rental", True), ("training", True), ("writeback", True),
                       ("promote", True), ("host", "other"), ("idleOnly", False), ("training", 0),
                       ("programs", {}), ("programs", {"2": "d" * 64}), ("revision", 8)):
        changed = {**job, key: value}
        with pytest.raises(ValueError):
            astra.review_diagnostic(state, plan, changed, read_grant=lambda: changed)
    assert not calls
    votes = astra.review_diagnostic(state, plan, job, read_grant=read_grant)
    assert sorted(calls) == ["launcher", "manager"]

    def ready(current=state, data=plan, pair=votes):
        return astra.diagnostic_ready(current, data, job, pair, read_grant=read_grant)

    assert ready()
    assert not ready(data={"different": True})
    assert not ready(current=dict(state, mode="paused"))
    assert not ready(current=dict(state, active="other"))
    assert not ready(pair=[votes[0], dict(votes[1], decision="hold")])
    assert not ready(pair=[dict(v, choice="admit") for v in votes])
    scope["checkpoint"] = "d" * 64
    assert not ready()
    assert not astra.diagnostic_ready(state, plan, scope, votes, read_grant=read_grant)


def test_externally_reviewed_diagnostic_has_one_model_and_two_independent_decisions(tmp_path, monkeypatch):
    state = dict(mode="auto", active=None, revision=9, guidance="continuous state")
    job = dict(host="209", idleOnly=True, training=False, rental=False, writeback=False,
               promote=False, revision=9, checkpoint="a" * 64, programs={"1": "b" * 64})
    plan = {"design": "same state"}
    calls = []

    def advice(role, subject, packet, choices, home, prior):
        calls.append((role, prior is not None))
        assert "external" not in packet["facts"]
        return dict(role=role, model=astra.MODEL, subject=subject, revision=9,
                    session="00000000-0000-0000-0000-000000000003",
                    decision="run", choice=choices[0], cumulative={}, usage={"input_tokens": 100})

    monkeypatch.setattr(astra, "_advice", advice)
    with pytest.raises(ValueError):
        astra.manager_diagnostic(state, plan, job, read_grant=lambda: None, session_dir=tmp_path)
    for _ in range(2):
        vote = astra.manager_diagnostic(state, plan, job, read_grant=lambda: job, session_dir=tmp_path)
    assert calls == [("manager", False), ("manager", True)]
    assert not (tmp_path / "pair.json").exists()
    external = dict(subject=vote["subject"], revision=9, role="external", decision="run",
                    reason="Full read-only comparison", session="external-review-1")

    def ready(peer=external, current=state, manager=vote, data=plan, grant=job):
        return astra.managed_diagnostic_ready(current, data, job, manager, read_grant=lambda: grant,
                                              read_external=lambda: peer)

    assert ready()
    for change in [dict(role="launcher"), dict(decision="hold"), dict(subject="old"),
                   dict(session=vote["session"]), dict(reason=""), dict(revision=8)]:
        assert not ready(dict(external, **change))
    assert not ready(None)
    assert not ready(manager=dict(vote, decision="hold"))
    assert not ready(manager=dict(vote, choice="admit"))
    assert not ready(data={"design": "altered"})
    assert not ready(current=dict(state, mode="paused"))
    assert not ready(current=dict(state, active="another"))
    assert not ready(grant=dict(job, training=True))
    assert not ready(grant=None)
