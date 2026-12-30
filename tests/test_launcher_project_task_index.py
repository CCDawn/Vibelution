import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.assistant_runtime.project_task_cards import read_project_index
from tests.test_launcher_assistant_runtime_operations import env, native_run, research

OWNER = {"agentId": "assistant", "directSessionId": "assistant-session"}


def fixture(count=4):
    ids = tuple(f"project-{i}" for i in range(count))
    calls = []

    async def active(key, *, offset, limit):
        calls.append(key)
        return dict(projectId=key, untrustedContent=True, source="native-active-task-index",
                    coverage="active index only; may omit active tasks; total counts indexed tasks only, not all active tasks or project health",
                    indexCompleteness="unknown", offset=offset, total=9, nextOffset=1,
                    tasks=[dict(taskId="task-1", kind="session_task", status="running", summary="Session task",
                                startedAt="", updatedAt="2026-12-28T01:00:00Z")])

    return SimpleNamespace(project_ids=lambda: ids, _project_read_binding=lambda key: (1, Path("/private") / key),
                           _authorize_receipt_observation=lambda key, scope: "existing" if scope == "tasks:read" else None,
                           management=SimpleNamespace(active_tasks=active)), calls


def test_other_project_failure_and_missing_permission_are_not_idle_or_retried():
    dispatch, calls = fixture()
    read = dispatch.management.active_tasks

    def permit(key, scope):
        assert scope == "tasks:read"
        if key == "project-1":
            error = PermissionError("private")
            error.code = "SUBJECT_DENIED"
            raise error
        return "current"

    async def active(key, **params):
        row = await read(key, **params)
        if key == "project-2":
            row["projectId"] = "project-1"
        if key == "project-3":
            row["tasks"][0]["summary"] = "private"
        return row

    dispatch._authorize_receipt_observation = permit
    dispatch.management.active_tasks = active
    rows = asyncio.run(read_project_index(dispatch, OWNER)).model_dump()
    assert [p["state"] for p in rows["projects"]] == ["ready", "not_authorized", "unavailable", "unavailable"]
    assert sorted(calls) == ["project-0", "project-2", "project-3"]
    assert rows["projects"][0]["index"]["total"] == 9
    assert "private" not in json.dumps(rows)


def test_bounded_pages_and_replaced_registration():
    dispatch, calls = fixture(15)
    assert len(asyncio.run(read_project_index(dispatch, OWNER)).projects) == 12
    assert len(asyncio.run(read_project_index(dispatch, OWNER, 12)).projects) == 3
    assert len(set(calls)) == len(calls) == 15
    dispatch.project_ids = iter([("x",), ()]).__next__
    with pytest.raises(ValueError, match="changed"):
        asyncio.run(read_project_index(dispatch, OWNER))


def test_revocation_during_read_discards_the_row():
    dispatch, _ = fixture(1)
    grants = iter(["old", "new"])
    dispatch._authorize_receipt_observation = lambda *args: next(grants)
    row = asyncio.run(read_project_index(dispatch, OWNER)).projects[0]
    assert row.index is None and row.state == "unavailable"


def test_private_host_closes_route_and_rechecks_owner():
    from fastapi.testclient import TestClient
    from core.assistant_runtime.host import create_app

    dispatch, calls = fixture(1)
    native = SimpleNamespace(assistant=dict(OWNER), identity=lambda: {"assistant": OWNER})
    client = TestClient(create_app(native=native, token="test-only-synthetic-fixture", dispatch=dispatch), base_url="http://127.0.0.1")
    path = "/api/assistant/project-tasks"
    assert client.get(path).status_code == 401
    client.headers["Authorization"] = "Bearer test-only-synthetic-fixture"
    assert client.get("/api/assistant").json()["projectTasksVersion"] == 1
    for query in ["?offset=-1", "?offset=1&offset=2", "?projectId=other"]:
        assert client.get(path + query).status_code == 422
    assert not calls
    response = client.get(path)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert response.json()["assistant"] == OWNER
    read = dispatch.management.active_tasks

    async def switch(*args, **kwargs):
        native.assistant["agentId"] = "other"
        return await read(*args, **kwargs)

    dispatch.management.active_tasks = switch
    assert client.get(path).status_code == 503


def test_snapshot_uses_current_verified_run_and_bounded_anonymous_roles():
    from core.assistant_runtime.project_task_cards import read_team_snapshot
    from tests.test_assistant_runtime_team_patrol import Management
    dispatch, _ = fixture()
    dispatch.management = Management()
    receipt = dispatch.management.results["request-1"]
    run = receipt["teamRun"]
    run.update(status="waiting", attemptCount=25, attemptsTruncated=True, goal="private",
               attempts=[dict(agentId="private", status="completed", sessionId="private")] * 19 +
                        [dict(agentId="worker", status="waiting", sessionId="session-2")])

    def preview():
        return asyncio.run(read_team_snapshot(dispatch, OWNER, "project-a", "request-1", "run-1"))

    result = preview()
    assert "private" not in result.model_dump_json()
    assert result.attemptCount == 25 and result.attemptsTruncated and len(result.roles) == 2
    assert result.roles[-1].sessionId == "session-2"
    for target, key, value in [(run, "runId", "stale"), (run, "attemptsTruncated", False),
                               (receipt, "verified", False), (run, "attempts", [])]:
        previous, target[key] = target[key], value
        with pytest.raises(ValueError):
            preview()
        target[key] = previous
    dispatch.management.rows.clear()
    with pytest.raises(ValueError):
        preview()


def _inventory(project, kind):
    op = dict(kind=kind, teamId="team", flowId="flow", resourceId="run-1", status="running",
              revision="2", commands=["stop"], progressFingerprint="a" * 64)
    return dict(projectId=project, untrustedContent=True, snapshot="b" * 64, operations=[op],
                offset=0, total=1, nextOffset=None, complete=True,
                coverage=[dict(source=kind, state="available", complete=True)])


def test_project_activity_exposes_only_bound_progress_with_independent_coverage():
    dispatch, _ = fixture(1)

    async def runtime(key, operation, *, kind, **query):
        assert operation == "list" and query == dict(state="active", offset=0, limit=3)
        page = _inventory(key, kind)
        if kind == "team_run":
            page.update(total=7, nextOffset=1)
        return page

    async def research(key, **query):
        assert query == dict(team_id="team", flow_id="flow", run_id="run-1", expected_revision="2")
        return dict(projectId=key, untrustedContent=True, snapshot="c" * 64, complete=True, commands=[],
                    operation=_inventory(key, "research_run")["operations"][0],
                    nodes=[dict(nodeId="analysis", nodeRunId="private", attempt=3, status="running", commands=[])],
                    humanTasks=[], nodeOffset=0, nodeTotal=1, nextNodeOffset=None, humanTaskOffset=0,
                    humanTaskTotal=0, nextHumanTaskOffset=None)

    dispatch.management.runtime = runtime
    dispatch.management.research = research
    dispatch._authorize_receipt_observation = lambda key, scope: scope
    project = asyncio.run(read_project_index(dispatch, OWNER)).projects[0]
    team, study = project.runs
    assert team.state == "partial" and team.total == 7 and len(team.items) == 1
    assert study.state == "ready" and study.items[0].nodeId == "analysis" and study.items[0].attempt == 3
    assert "private" not in project.model_dump_json() and "commands" not in project.model_dump_json()


@pytest.mark.parametrize("case", ["denied", "revoked", "other_project", "other_source", "wrong_revision"])
def test_project_runs_do_not_erase_dispatch_index_or_reuse_stale_details(case):
    dispatch, _ = fixture(1)
    requested = []

    def permit(key, scope):
        if scope == "operations:read" and (case == "denied" or case == "revoked" and requested):
            error = PermissionError("private")
            error.code = "SCOPE_DENIED"
            raise error
        return scope

    async def runtime(key, operation, kind, **params):
        requested.append(kind)
        return _inventory("other" if case == "other_project" else key, "team_run" if case == "other_source" else kind)

    async def research(key, **query):
        page = _inventory(key, "research_run")
        page["operations"][0]["revision"] = "3"
        return dict(projectId=key, untrustedContent=True, snapshot="c" * 64, complete=True, commands=[],
                    operation=page["operations"][0], humanTasks=[], nodeOffset=0, nodeTotal=1, nextNodeOffset=None,
                    nodes=[dict(nodeId="private", nodeRunId="private", attempt=1, status="running", commands=[])],
                    humanTaskOffset=0, humanTaskTotal=0, nextHumanTaskOffset=None)

    dispatch._authorize_receipt_observation = permit
    dispatch.management.runtime = runtime
    dispatch.management.research = research
    project = asyncio.run(read_project_index(dispatch, OWNER)).projects[0]
    assert project.state == "ready" and "private" not in project.model_dump_json()
    study = project.runs[1]
    if case == "denied":
        assert not requested
    if case == "wrong_revision":
        assert study.state == "ready" and not study.items[0].nodeId
    else:
        assert not study.items
        assert study.state == ("not_authorized" if case in {"denied", "revoked"} else "unavailable")


def test_real_workflow_and_research_inventory_are_read_only(env, research):
    from core.web.services.external_management import research_control, runtime_operations

    path = native_run(env)
    before = path.read_bytes()
    version = research.harness.store.get_run("run-test").run_version
    dispatch, _ = fixture(1)
    dispatch._authorize_receipt_observation = lambda key, scope: scope

    async def runtime(key, operation, **params):
        return dict(projectId=key, **runtime_operations.read_operations(env.gateway, params))

    async def detail(key, **params):
        return dict(projectId=key, **research_control.read(env.gateway, params))

    dispatch.management.runtime = runtime
    dispatch.management.research = detail
    project = asyncio.run(read_project_index(dispatch, OWNER)).projects[0]
    team, study = project.runs
    assert team.items[0].status == "waiting" and team.items[0].runId == "run-a"
    assert study.items[0].runId == "run-test" and study.items[0].pending is not None
    assert "SECRET" not in project.model_dump_json()
    assert path.read_bytes() == before and version == research.harness.store.get_run("run-test").run_version
