import pytest

from core.research.kaggle import study_store
from core.web.services.team_workflow.kaggle import santa_director as director


def registered(tmp_path):
    scope = {
        "teamId": "kaggle-research",
        "campaignId": "a",
        "researchProjectId": "kaggle-santa-2026",
    }
    meta = {
        "scope": scope,
        "snapshotId": "f" * 64,
        "owner": "alice",
        "sourceId": "c" * 64,
    }
    policy = dict(
        **meta,
        model="gpt-6.3-astra",
        effort="xhigh",
        goalBelow=123000,
        brief="只计严格缩短。",
    )
    return meta, policy


def test_scoped_director_is_opt_in_and_bound_to_dataset(tmp_path):
    meta, policy = registered(tmp_path)
    assert director.policy(tmp_path, meta) is None
    file = tmp_path / "director.json"
    study_store.write(file, policy)
    file.chmod(0o600)
    assert director.policy(tmp_path, meta)["effort"] == "xhigh"
    for bad in (
        dict(meta, owner="bob"),
        dict(meta, sourceId="z"),
        dict(meta, scope={}),
    ):
        with pytest.raises(ValueError):
            director.policy(tmp_path, bad)
    file.chmod(0o644)
    with pytest.raises(ValueError):
        director.policy(tmp_path, meta)


def test_pinned_cli_and_safe_failure():
    args = director.command("gpt-6.3-astra", "xhigh")
    assert "gpt-6.3-astra" in args and 'model_reasoning_effort="xhigh"' in args
    assert (
        "read-only" in args
        and "--ignore-user-config" in args
        and "--ephemeral" in args
        and args[-1] == "-"
    )
    for bad in (
        b"",
        b'{"type":"error"}',
        b'{"type":"item.completed","item":{"type":"command_execution"}}',
    ):
        with pytest.raises(ValueError):
            director.decode(bad)


def test_no_fallback_if_director_disagrees_or_fails(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from core.web.services.team_workflow.kaggle import santa_driver, santa_native

    _, policy = registered(tmp_path)

    def wrong(*_args, **_kwargs):
        raise AssertionError("native lead should not run")

    monkeypatch.setattr(santa_native, "ask", wrong)
    run = SimpleNamespace(stopped=lambda: False, record={"director": policy})
    context = {
        "facts": {"tested": ["A"], "samples": 1000, "worse": 0, "improved": 0},
        "profile": {},
    }
    reply = {
        "note": "止损",
        "falsifier": "有收益",
        "choice": "stop",
        "evidence": {**context["facts"], "improved": 5},
    }
    monkeypatch.setattr(director, "_call", lambda *_: (json.dumps(reply), {}))
    assert (
        santa_driver._dispatch(run, "lead", context, 1)[2] == "director_invalid_reply"
    )
    reply.update(choice="continue", evidence=context["facts"])
    assert (
        santa_driver._dispatch(run, "lead", context, 2)[2] == "director_invalid_reply"
    )
    reply.update(choice="stop")
    assert santa_driver._dispatch(run, "lead", context, 3)[0] == reply

    def missing(*args):
        raise FileNotFoundError()

    monkeypatch.setattr(director, "_call", missing)
    assert santa_driver._dispatch(run, "lead", context, 4)[2] == "director_unavailable"


def test_director_assigns_blind_arms_then_decides_from_replay(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from core.research.kaggle import santa_trials
    from core.web.services.team_workflow.kaggle import (
        santa_driver,
        santa_native,
        santa_research,
    )

    puzzles, programs = santa_trials.proxy()
    _, settings = registered(tmp_path)
    run = SimpleNamespace(
        home=tmp_path,
        folder=tmp_path / "round",
        view=santa_research.Status(source="dataset", roundLimit=1),
        scope=SimpleNamespace(teamId="test"),
        bindings={},
        record={"director": settings, "calls": [], "history": []},
        check=lambda: None,
        stopped=lambda: False,
        save=lambda: None,
    )
    run.folder.mkdir()
    seen = []

    def call(args, prompt, schema, stopped):
        if "family" in schema["properties"]:
            seen.append("design")
            answer = {
                "family": "classic",
                "method": "试小基数",
                "engineer": "尝试不同的目标遍历",
                "note": "测试顺序",
                "falsifier": "无收益",
            }
        else:
            seen.append("decide")
            facts = json.loads(prompt.splitlines()[-1])
            assert "costSeconds" in facts and facts["facts"]["samples"] == 1000
            answer = {
                "choice": "stop",
                "note": "停止",
                "falsifier": "有收益",
                "evidence": facts["facts"],
            }
        return json.dumps(answer), {"usageKnown": True}

    def member(role, context, **kwargs):
        seen.append(role)
        if role in ("method", "engineer"):
            assert ("试小基数" in context["direction"]) == (role == "method")
            assert ("不同的目标" in context["direction"]) == (role == "engineer")
        item = {
            "method": {"radices": [7], "order": "asc", "reuse": True},
            "engineer": {"radices": [13], "order": "desc", "reuse": True},
            "critic": {"challenge": "A"},
            "reviewer": {"verdict": "both"},
        }[role]
        return {**item, "note": "复核"}, {}, ""

    monkeypatch.setattr(director, "_call", call)
    monkeypatch.setattr(santa_native, "ask", member)
    monkeypatch.setattr(
        santa_driver.santa_worker, "run", lambda *args: (programs, [10, 100])
    )
    santa_driver.execute(run, puzzles, programs)
    assert (
        seen[0] == "design"
        and seen[-1] == "decide"
        and set(seen[1:5]) == {"method", "engineer", "reviewer", "critic"}
    )
    assert run.view.calls == 6 and run.view.rounds[0].choice == "stop"
    assert run.record["history"][0]["design"]["note"] == "测试顺序"


def test_director_freezes_control_before_both_independent_answers(
    tmp_path, monkeypatch
):
    import json
    from types import SimpleNamespace

    from core.web.services.team_workflow.kaggle import santa_driver

    _, policy = registered(tmp_path)
    controls = {"radices": [3, 5, 7], "order": "desc", "reuse": True}
    plan = {
        "family": "paired",
        "method": "仅重连",
        "engineer": "添加新连接值",
        "note": "匹配对照",
        "falsifier": "无严格改善",
        "controls": controls,
    }
    monkeypatch.setattr(director, "_call", lambda *_: (json.dumps(plan), {}))
    context = {"families": ["paired", "stop"]}
    assert director.ask(policy, context, lambda: False, 1)[0] == plan
    run = SimpleNamespace(
        record={"recall": [], "history": []}, view=SimpleNamespace(reason=None)
    )
    common = {"profile": {"jointRows": 1, "jointSearch": True}, "history": []}
    requests = []

    def respond(run, ctx):
        requests.append(ctx)
        return {
            role: {
                **director.paired_plan(plan, role),
                "note": "实测",
                "reuse": role == "method" or len(requests) > 1,
            }
            for role in ctx
        }

    monkeypatch.setattr(santa_driver, "_ask", respond)
    recipes = santa_driver._propose(run, common, plan)
    assert recipes["A"]["strategy"] == "joint" and recipes["B"]["strategy"] == "bridge"
    assert list(requests[1]) == ["engineer"]
    for row in recipes.values():
        assert all(row[k] == x for k, x in controls.items())
    controls["radices"] = [False, 3]
    assert (
        director.ask(policy, context, lambda: False, 1)[2] == "director_invalid_reply"
    )


def test_no_experimental_features_or_pre_turn_errors_in_director_stream():
    import json

    args = director.command("gpt-6.3-astra", "xhigh")
    assert "--enable" not in args and "skip_host_skill_discovery" not in args
    events = [
        {"type": "thread.started", "thread_id": "design"},
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "{}", "id": "item_0"},
        },
        {"type": "turn.completed", "usage": {"input_tokens": 42, "output_tokens": 10}},
    ]

    def encode():
        return "\n".join(json.dumps(event) for event in events).encode()

    output, usage = director.decode(encode())
    assert output == "{}" and usage["inputTokens"] == 42
    events.insert(
        1,
        {
            "type": "item.completed",
            "item": {"type": "error", "message": "unexpected startup error"},
        },
    )
    with pytest.raises(ValueError):
        director.decode(encode())


def test_timeout_is_distinct_from_unavailable_and_stopping(tmp_path, monkeypatch):
    _, policy = registered(tmp_path)

    def expired(*args):
        raise TimeoutError

    monkeypatch.setattr(director, "_call", expired)
    facts = {"facts": {}, "profile": {}}
    reply, receipt, reason = director.ask(policy, facts, lambda: False, 1)
    assert reply is None and reason == receipt["failure"] == "director_timeout"
    assert not receipt["usageKnown"]
    with pytest.raises(InterruptedError):
        director.ask(policy, facts, lambda: True, 2)


def test_extended_code_budget_still_kills_expired_child(monkeypatch):
    from unittest.mock import MagicMock

    child = MagicMock(pid=54)
    child.__enter__.return_value = child
    child.poll.return_value = None
    child.communicate.side_effect = director.subprocess.TimeoutExpired("test", 0.5)
    monkeypatch.setattr(director.subprocess, "Popen", lambda *args, **kwargs: child)
    times = iter([10, 311, 610])
    monkeypatch.setattr(director, "time", MagicMock(monotonic=lambda: next(times)))
    killed = []
    monkeypatch.setattr(director.os, "killpg", lambda pid, sig: killed.append(pid))
    with pytest.raises(TimeoutError):
        director._call([], "test", {}, lambda: False, timeout=600)
    child.communicate.assert_called_once_with(b"test", timeout=0.5)
    assert killed == [54]


def test_run_policy_is_local_and_never_changes_default(tmp_path):
    from core.infrastructure.canonical_json import sha256_hex

    meta, default = registered(tmp_path)
    path = tmp_path / "director.json"
    study_store.write(path, default)
    path.chmod(0o600)
    saved = path.read_bytes()
    policy = {**default, "brief": "one batch"}
    pin = sha256_hex(policy)
    target = tmp_path / f"director-{pin}.json"
    study_store.write(target, policy)
    target.chmod(0o600)
    assert director.policy(tmp_path, meta, pin)["brief"] == "one batch"
    assert director.policy(tmp_path, meta)["brief"] == default["brief"]
    study_store.write(target, default)
    for key in (pin, "a" * 64, "../director", ""):
        with pytest.raises(ValueError):
            director.policy(tmp_path, meta, key)
    assert path.read_bytes() == saved
