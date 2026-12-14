"""Test the private settings surface against an isolated real grant store."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from core.assistant_runtime import action_tiers
from core.assistant_runtime.dispatch import DispatchService
from core.assistant_runtime.host import create_app
from tests.test_assistant_authorization_reduction import Harness

AUTH = {"Authorization": "Bearer test-only-project-permission"}
READ = "/api/assistant/project-permissions"
WRITE = READ + "/change"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    from core.web.services.team_workflow.research_runtime.operator_authorization import server_operator_scope

    owner = Harness(tmp_path / "store")
    writes = []

    class Client:
        async def diagnostics(self):
            return {"status": "healthy"}

        async def project_authorization(self):
            with server_operator_scope("operator-test", roles=("operator",)):
                return owner.service.authorization_status(owner.subject, owner.cap)

        async def management_action(self, *, action, request_id, parameters, **kwargs):
            writes.append((action, request_id))
            if action == "authorization_upgrade":
                return owner.upgrade(parameters["expected_scopes"], parameters["add_scopes"], request_id)
            assert action == "authorization_reduce"
            return owner.invoke(request_id=request_id, **parameters)

    client = Client()
    root = tmp_path / "project"
    root.mkdir()
    dispatch = DispatchService(tmp_path / "profile", {"p": root}, client_factory=lambda *a, **kw: client)
    monkeypatch.setattr(dispatch, "registered_project_roots", lambda: (root,))
    monkeypatch.setattr(action_tiers, "operator_tier_enabled", lambda: True)
    native = SimpleNamespace(bootstrap=lambda: {"assistant": {"agentId": "a", "directSessionId": "s"}},
                             shutdown=lambda: None)
    app = create_app(native=native, token="test-only-project-permission", dispatch=dispatch)
    with TestClient(app, base_url="http://127.0.0.1") as http:
        yield http, client, dispatch, writes


def test_project_setting_is_explicit_scoped_and_reversible(settings):
    http, _, _, writes = settings
    assert http.get("/api/assistant", headers=AUTH).json()["projectPermissionsVersion"] == 1
    assert http.post(READ, headers=AUTH, json={}).json() == {
        "projects": [{"projectId": "p", "name": "project"}], "operatorTierEnabled": True}
    initial = http.post(READ, headers=AUTH, json={"projectId": "p"})
    assert initial.headers["cache-control"] == "no-store"
    original = initial.json()
    assert set(original) == {"projectId", "scopes", "availableScopes", "version"}
    assert not writes
    update = {"projectId": "p", "version": original["version"], "add": True,
              "scopes": ["operations:read", "teams:run:blueprint"]}
    response = http.post(WRITE, headers=AUTH, json=update)
    assert response.status_code == 200, response.text
    added = response.json()
    assert added["scopes"] == sorted(original["scopes"] + update["scopes"])
    assert http.post(READ, headers=AUTH, json={"projectId": "p"}).json() == added
    assert http.post(WRITE, headers=AUTH, json=update).status_code == 409
    revert = {**update, "add": False, "version": added["version"]}
    restored = http.post(WRITE, headers=AUTH, json=revert).json()
    assert restored["scopes"] == original["scopes"]
    assert restored["version"] != original["version"]
    assert [action for action, _ in writes] == ["authorization_upgrade", "authorization_reduce"]


def test_bad_input_revoked_binding_and_last_scope_do_not_write(settings, monkeypatch):
    http, _, dispatch, writes = settings
    initial = http.post(READ, headers=AUTH, json={"projectId": "p"}).json()
    remove = {"projectId": "p", "version": initial["version"], "add": False, "scopes": initial["scopes"]}
    assert http.post(WRITE, json=remove).status_code == 401
    assert http.post(WRITE, json=remove, headers={**AUTH, "Origin": "https://invalid.example"}).status_code == 403
    for invalid in ({"add": 1}, {"scopes": ["unknown"]}, {"scopes": ["teams:read", "agents:read"]},
                    {"scopes": ["agents:read"] * 2}, {"subjectId": "foreign"}, {"version": "bad"}):
        assert http.post(WRITE, headers=AUTH, json={**remove, **invalid}).status_code == 422
    assert http.post(WRITE, headers=AUTH, json=remove).status_code == 409
    monkeypatch.setattr(action_tiers, "operator_tier_enabled", lambda: False)
    assert http.post(WRITE, headers=AUTH, json={**remove, "scopes": ["agents:read"]}).status_code == 409
    dispatch.suspend_projects()
    assert http.post(READ, headers=AUTH, json={}).status_code == 503
    assert http.post(WRITE, headers=AUTH, json=remove).status_code == 503
    assert not writes


def test_subject_rotation_in_writer_lock_and_uncertain_write(settings, monkeypatch):
    http, client, _, writes = settings
    initial = http.post(READ, headers=AUTH, json={"projectId": "p"}).json()
    update = {"projectId": "p", "version": initial["version"], "add": True, "scopes": ["operations:read"]}
    current = client.project_authorization
    calls = []

    async def rotated():
        result = await current()
        calls.append(1)
        if len(calls) > 1:
            result["subjectId"] = "another-subject"
        return result

    monkeypatch.setattr(client, "project_authorization", rotated)
    assert http.post(WRITE, headers=AUTH, json=update).status_code == 409
    assert not writes

    async def unknown(**kwargs):
        writes.append(kwargs["request_id"])
        return {"status": "unknown", "verified": False}

    monkeypatch.setattr(client, "project_authorization", current)
    monkeypatch.setattr(client, "management_action", unknown)
    assert http.post(WRITE, headers=AUTH, json=update).status_code == 503
    assert http.post(READ, headers=AUTH, json={"projectId": "p"}).json() == initial
    assert len(writes) == 1
