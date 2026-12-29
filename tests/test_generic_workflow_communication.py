"""Task discovery uses this run's receipts rather than ordinary role chats."""
from __future__ import annotations

import copy
import json

import pytest

from core.web.services.team_workflow.generic import service, store
from core.web.services.team_workflow.generic.communication import task_roster
from tests.test_generic_workflow_binding import bound_env, source_run, fail_source
from tests.test_generic_team_workflows import env, tick, save, start, command


def roster_from_prompt(prompt):
    return json.loads(prompt.split("TaskRoster（", 1)[1].split("\n", 1)[1].split("\n", 1)[0])


def test_repair_developer_receives_four_roles_and_exact_same_run_sessions(bound_env):
    agents_before = copy.deepcopy(bound_env.agents)
    source = fail_source(bound_env, source_run(bound_env, maxAttempts=1))
    child = tick(service.get_run("team-a", source["recovery"]["repairRunId"]))
    director = child["attempts"][-1]
    bound_env.sessions.finish(director, content="director result")
    child = tick(child, 2)
    developer = child["attempts"][-1]
    roster = roster_from_prompt(bound_env.sessions.submitted[-1][1])
    assert roster["runId"] == child["id"]
    assert roster["sourceRunId"] == source["id"]
    assert {item["role"]: item["agentId"] for item in roster["roles"]} == {
        "assistant": "assistant", "director": "director", "developer": "developer", "reviewer": "reviewer"}
    peers = {item["agentId"]: item for item in roster["participants"]}
    assert peers["director"]["sessionId"] == director["sessionId"]
    assert peers["director"]["turnId"] == director["turnId"]
    assert peers["director"]["addressState"] == "historical"
    assert peers["developer"]["sessionId"] == developer["sessionId"]
    assert peers["developer"]["addressState"] == "current"
    assert peers["reviewer"]["addressState"] == "unaddressable"
    assert peers["reviewer"]["sessionId"] == ""
    assert bound_env.agents == agents_before  # Discovery never grants tools.


def test_roster_excludes_other_runs_inputs_transcripts_and_superseded_attempts(bound_env):
    source = source_run(bound_env)
    record = store.read(store.path("team-a", "runs", source["id"]))
    old = record["attempts"][-1]
    old.update(status="failed", sessionId="old-session")
    latest = {**old, "number": 2, "key": "latest-key", "sessionId": "latest-session", "status": "dispatching"}
    record["attempts"].append(latest)
    record["values"]["subject"] = "private-input"
    record["unrelatedRun"] = {"sessionId": "foreign-session"}
    result = task_roster(record, record["flow"]["steps"][1])
    encoded = json.dumps(result)
    assert "latest-session" in encoded and "latest-key" in encoded
    assert all(value not in encoded for value in ["old-session", "foreign-session", "private-input", "原任务"])
    assert len(result["participants"]) == 1


def test_roster_rejects_receipt_owned_by_a_different_agent(bound_env):
    source = source_run(bound_env)
    record = store.read(store.path("team-a", "runs", source["id"]))
    record["attempts"][-1]["agentId"] = "reviewer"
    with pytest.raises(ValueError, match="owner"):
        task_roster(record, record["flow"]["steps"][1])


def test_owned_output_has_task_address_but_unowned_output_does_not(bound_env):
    run = source_run(bound_env)
    record = store.read(store.path("team-a", "runs", run["id"]))
    work = record["flow"]["steps"][1]
    work["kind"] = "output"
    roster = task_roster(record, work)
    assert len(roster["participants"]) == 1
    assert roster["participants"][0]["sessionId"] == record["attempts"][-1]["sessionId"]
    work["owner"] = ""
    assert task_roster(record, work)["participants"] == []


def test_pre_upgrade_dispatch_prompt_stays_byte_identical(bound_env):
    run = source_run(bound_env)
    record = store.read(store.path("team-a", "runs", run["id"]))
    step = record["flow"]["steps"][1]
    record.pop("_taskRosterVersion")
    prompt = service._prompt(record, step)
    assert "TaskRoster（" not in prompt
    assert prompt.endswith(json.dumps({"values": record["values"], "previousResults": [],
                                       "previousVersion": None}, ensure_ascii=False))
    record["_taskRosterVersion"] = 1
    assert "TaskRoster（" in service._prompt(record, step)


def test_pre_upgrade_persisted_dispatch_hash_can_resume_without_new_roster(env, monkeypatch):
    from core.web.services.team_workflow.generic import native

    save()
    run = tick(start())
    target = store.path("team-a", "runs", run["id"])
    record = store.read(target)
    record.pop("_taskRosterVersion")
    store.write(target, record)
    submit = native.submit

    def interrupted(*args):
        raise OSError("simulated transport interruption")

    monkeypatch.setattr(native, "submit", interrupted)
    run = tick(run)
    old_hash = run["attempts"][-1]["promptHash"]
    assert old_hash and run["status"] == "failed"
    monkeypatch.setattr(native, "submit", submit)
    run = tick(command(run, "retry"))
    assert run["attempts"][-1]["turnId"]
    assert run["attempts"][-1]["promptHash"] == old_hash
    assert "TaskRoster（" not in env.sessions.submitted[-1][1]


def _payload(env):
    return json.loads(env.sessions.submitted[-1][1].splitlines()[-1])


def _with_output(env):
    from tests.test_generic_team_workflows import definition

    flow = definition()
    flow["steps"][-1].update(owner="agent-a", instruction="归纳处理结果")
    save(flow)
    return tick(start(), 2)


def test_long_delivery_and_review_are_identifiable_excerpts_on_revision(env):
    from tests.test_generic_team_workflows import handoff_flow

    env.teams["team-a"]["members"].append({"agentId": "agent-b"})
    save(handoff_flow())
    run = tick(start(), 2)
    delivery = "开头" + "甲" * 6200 + "不应出现的中段" + "乙" * 6200 + "末尾失败记录"
    feedback = "复核依据" + "丙" * 12000 + "末尾否决"
    env.sessions.finish(run["attempts"][-1], content=delivery)
    run = tick(run, 2)
    item, = _payload(env)["previousResults"]
    assert item["content"].startswith("开头") and item["content"].endswith("末尾失败记录")
    assert len(item["content"]) == 12000 and "不应出现的中段" not in item["content"]
    assert (item["label"], item["agentId"], item["attemptNumber"]) == ("处理", "agent-a", 1)
    assert item["omittedChars"] == len(delivery) - len(item["content"].replace("【中间内容已省略】", ""))
    review = run["attempts"][-1]
    env.sessions.finish(review, content=feedback)
    run = tick(run, 2)
    run = tick(service.command_run("team-a", run["id"], {
        "action": "revise", "reason": "保留反例", "expectedRevision": run["revision"]}))
    data = _payload(env)
    assert data["previousVersion"] == item
    assert data["reviewFeedback"].startswith("复核依据") and data["reviewFeedback"].endswith("末尾否决")
    assert len(data["reviewFeedback"]) == 12000
    assert data["reviewSource"]["turnId"] == review["turnId"]
    assert data["reviewSource"]["omittedChars"] > 0
    assert "省略" in env.sessions.submitted[-1][1].split("以下JSON")[0]
    assert [a["content"] for a in service.artifacts("team-a", run["id"])["artifacts"]] == [delivery, feedback]
    assert "末尾否决" not in store.path("team-a", "runs", run["id"]).read_text()


@pytest.mark.parametrize("change", [{"assistantTurnId": "unrelated"}, {"terminal": False},
                                    {"terminalStatus": "failed"}, {"assistantText": " "}])
def test_ordinary_output_blocks_unverifiable_revision_instead_of_reusing_old_draft(env, change):
    run = _with_output(env)
    env.sessions.finish(run["attempts"][-1], content="old")
    run = tick(command(tick(run, 2), "revise"))
    second = run["attempts"][-1]
    env.sessions.finish(second, content="new")
    run = tick(run, 2)
    env.sessions.turns[second["key"]].update(change)
    run = tick(command(run, "confirm"))
    assert run["status"] == "failed" and "交接回执" in run["error"]
    assert len(env.sessions.submitted) == 2


def test_handoff_window_skips_older_sessions_and_preserves_exact_limit(env):
    from tests.test_generic_team_workflows import definition

    flow = definition()
    flow["steps"][1:2] = [dict(flow["steps"][1], id=f"node-{n}") for n in range(10)]
    save(flow)
    run = tick(start(), 2)
    for index in range(9):
        env.sessions.finish(run["attempts"][-1], content=str(index) * 12000)
        run = tick(run)
        if index == 8:
            del env.sessions.turns[run["attempts"][0]["key"]]
        run = tick(run)
    assert run["attempts"][-1]["turnId"]
    data = _payload(env)
    assert data["omittedNodeIds"] == ["node-0"]
    assert [i["content"] for i in data["previousResults"]] == [str(i) * 12000 for i in range(1, 9)]
    assert all(not item.get("omittedChars") for item in data["previousResults"])


def test_existing_roster_run_keeps_original_prefix_and_prompt_hash(env):
    run = _with_output(env)
    target = store.path("team-a", "runs", run["id"])
    record = store.read(target)
    record.pop("_handoffVersion", None)
    store.write(target, record)
    first = run["attempts"][-1]
    env.sessions.finish(first, content="甲" * 12000 + "尾注")
    run = tick(command(tick(run, 2), "confirm"))
    data = {"values": run["values"], "previousResults": [
        {"nodeId": "work", "sessionId": first["sessionId"], "turnId": first["turnId"], "content": "甲" * 12000}
    ], "previousVersion": None}
    prompt = env.sessions.submitted[-1][1]
    assert prompt.endswith(json.dumps(data, ensure_ascii=False))
    assert service.digest(prompt) == run["attempts"][-1]["promptHash"]


def test_unavailable_source_does_not_authorize_new_consumer_attempt(env, monkeypatch):
    from core.web.services.team_workflow.generic import native

    run = _with_output(env)
    env.sessions.finish(run["attempts"][-1])
    run = tick(run, 2)

    def missing(attempt):
        raise native.SessionUnavailable("source missing", safe_new_attempt=True)

    monkeypatch.setattr(native, "snapshot", missing)
    run = tick(command(run, "confirm"))
    assert run["status"] == "failed" and "work" in run["error"]
    assert len(env.sessions.submitted) == 1
    record = store.read(store.path("team-a", "runs", run["id"]))
    assert "_retryDisposition" not in record
    assert record["attempts"][-1]["status"] == "dispatching"


def test_revised_output_only_reads_latest_and_retries_same_dispatch(env, monkeypatch):
    from core.web.services.team_workflow.generic import native

    run = _with_output(env)
    first = run["attempts"][-1]
    env.sessions.finish(first, content="旧稿")
    run = tick(command(tick(run, 2), "revise"))
    env.sessions.finish(run["attempts"][-1], content="新稿" + "甲" * 12000 + "失败")
    run = tick(run, 2)
    del env.sessions.turns[first["key"]]

    def interrupted(attempt, prompt):
        env.sessions.submit(attempt, prompt)
        raise OSError("interrupted after commit")

    monkeypatch.setattr(native, "submit", interrupted)
    run = tick(command(run, "confirm"))
    assert run["status"] == "failed"
    digest = run["attempts"][-1]["promptHash"]
    monkeypatch.setattr(native, "submit", env.sessions.submit)
    run = tick(command(run, "retry"))
    assert run["attempts"][-1]["promptHash"] == digest and run["attempts"][-1]["turnId"]
    assert len(env.sessions.submitted) == 3
    item, = _payload(env)["previousResults"]
    assert item["content"].startswith("新稿") and item["content"].endswith("失败")
    assert item["attemptNumber"] == 2
