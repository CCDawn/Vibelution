"""Native archived-Agent purge service behavior for platform cleanup."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from core.web.services import session_service
from core.web.services.local_assistant import platform_cleanup_native


class _FakeAgentDirectoryError(ValueError):
    pass


class _FakeAgentNotFoundError(_FakeAgentDirectoryError):
    pass


def _install_agent_routes(
    monkeypatch,
    *,
    agents=None,
    load_state_error=None,
    ensure_error=None,
    purge_error=None,
    purge_result=None,
    directory_service=None,
):
    state = SimpleNamespace(agents=list(agents or []))
    calls = SimpleNamespace(ensure=[], purge=[])

    def load_state():
        if load_state_error is not None:
            raise load_state_error
        return {"agents": list(state.agents)}

    def ensure_agent_purge_allowed(agent_id):
        calls.ensure.append(agent_id)
        if ensure_error is not None:
            raise ensure_error

    def agent_purge(agent_id):
        calls.purge.append(agent_id)
        if purge_error is not None:
            raise purge_error
        if purge_result is not None:
            return purge_result
        return {
            "agentId": agent_id,
            "workspaceDeleted": True,
            "deletedPaths": ["workspace/agents/agent-1"],
            "skippedPaths": [],
        }

    fake_directory = directory_service or SimpleNamespace(load_state=load_state)
    fake = SimpleNamespace(
        agent_directory_service=fake_directory,
        ensure_agent_purge_allowed=ensure_agent_purge_allowed,
        agent_purge=agent_purge,
        AgentDirectoryError=_FakeAgentDirectoryError,
        AgentNotFoundError=_FakeAgentNotFoundError,
        HTTPException=HTTPException,
        session_service=session_service,
    )
    import core.web.routes as routes_package

    monkeypatch.setattr(routes_package, "agents", fake, raising=False)
    return fake, state, calls


def _archived_record(agent_id="agent-1", *, config_revision=4):
    return {
        "agentId": agent_id,
        "status": "archived",
        "configRevision": config_revision,
        "workspacePath": "workspace/agents/agent-1",
    }


def _assert_no_secret_or_path(payload, *needles):
    text = json.dumps(payload, ensure_ascii=False)
    for needle in needles:
        assert str(needle) not in text


@pytest.mark.parametrize("bad_id", ["", " agent-1", "bad/id", "a" * 161, "../agent", None])
def test_purge_archived_agent_validates_agent_id(monkeypatch, bad_id):
    _fake, _state, calls = _install_agent_routes(monkeypatch)
    result = platform_cleanup_native.purge_archived_agent(bad_id)
    assert result == {
        "schemaVersion": 1,
        "ok": True,
        "status": "blocked",
        "reason": "validation_failed",
    }
    assert calls.ensure == [] and calls.purge == []


@pytest.mark.parametrize("bad_revision", [True, False, 0, -1, "4", 4.0, [4]])
def test_purge_archived_agent_rejects_invalid_expected_revision(monkeypatch, bad_revision):
    _fake, _state, calls = _install_agent_routes(
        monkeypatch, agents=[_archived_record()]
    )
    result = platform_cleanup_native.purge_archived_agent(
        "agent-1", expected_config_revision=bad_revision
    )
    assert result["ok"] is True
    assert result["status"] == "blocked"
    assert result["reason"] == "validation_failed"
    assert calls.purge == []


def test_purge_archived_agent_not_found_and_not_archived(monkeypatch):
    _fake, _state, calls = _install_agent_routes(monkeypatch, agents=[])
    missing = platform_cleanup_native.purge_archived_agent("agent-1")
    assert missing == {
        "schemaVersion": 1,
        "ok": True,
        "status": "not_found",
        "agentId": "agent-1",
    }
    assert calls.ensure == [] and calls.purge == []

    active = _archived_record()
    active["status"] = "active"
    _fake, _state, calls = _install_agent_routes(monkeypatch, agents=[active])
    result = platform_cleanup_native.purge_archived_agent("agent-1")
    assert result["status"] == "not_archived"
    assert calls.purge == []


def test_purge_archived_agent_uses_read_only_state_without_get_agent(monkeypatch):
    def unexpected_get_agent(*args, **kwargs):
        raise AssertionError("get_agent must not trigger read-repair writes")

    directory_service = SimpleNamespace(
        load_state=lambda: {"agents": [_archived_record()]},
        get_agent=unexpected_get_agent,
    )
    _fake, _state, calls = _install_agent_routes(
        monkeypatch, directory_service=directory_service
    )
    result = platform_cleanup_native.purge_archived_agent("agent-1")
    assert result["status"] == "purged"
    assert calls.purge == ["agent-1"]


def test_purge_archived_agent_protected_mapping(monkeypatch):
    _fake, _state, calls = _install_agent_routes(
        monkeypatch,
        agents=[_archived_record()],
        ensure_error=_FakeAgentDirectoryError("Protected core Agent cannot be purged."),
    )
    result = platform_cleanup_native.purge_archived_agent("agent-1")
    assert result == {
        "schemaVersion": 1,
        "ok": True,
        "status": "protected",
        "agentId": "agent-1",
    }
    assert calls.purge == []


def test_purge_archived_agent_directory_error_classification(monkeypatch):
    for error, expected_status, expected_reason in (
        (_FakeAgentDirectoryError("Only archived Agents can be permanently deleted."), "not_archived", None),
        (_FakeAgentDirectoryError("unexpected broker detail C:/private"), "blocked", "agent_purge_rejected"),
    ):
        _fake, _state, calls = _install_agent_routes(
            monkeypatch, agents=[_archived_record()], ensure_error=error
        )
        result = platform_cleanup_native.purge_archived_agent("agent-1")
        assert result["ok"] is True
        assert result["status"] == expected_status
        if expected_reason is not None:
            assert result["reason"] == expected_reason
        assert calls.purge == []
        _assert_no_secret_or_path(result, "private", "broker")


def test_purge_archived_agent_config_revision_cas(monkeypatch):
    _fake, _state, calls = _install_agent_routes(
        monkeypatch, agents=[_archived_record(config_revision=4)]
    )
    changed = platform_cleanup_native.purge_archived_agent(
        "agent-1", expected_config_revision=3
    )
    assert changed == {
        "schemaVersion": 1,
        "ok": True,
        "status": "blocked",
        "reason": "config_revision_changed",
        "agentId": "agent-1",
    }
    assert calls.purge == []

    missing_revision = _archived_record()
    missing_revision.pop("configRevision")
    _fake, _state, calls = _install_agent_routes(monkeypatch, agents=[missing_revision])
    missing = platform_cleanup_native.purge_archived_agent(
        "agent-1", expected_config_revision=4
    )
    assert missing["reason"] == "config_revision_changed"
    assert calls.purge == []


def test_purge_archived_agent_success_returns_only_safe_fields(monkeypatch):
    _fake, _state, calls = _install_agent_routes(
        monkeypatch, agents=[_archived_record(config_revision=4)]
    )
    result = platform_cleanup_native.purge_archived_agent(
        "agent-1", expected_config_revision=4
    )
    assert result == {
        "schemaVersion": 1,
        "ok": True,
        "status": "purged",
        "agentId": "agent-1",
        "workspaceDeleted": True,
    }
    assert calls.ensure == ["agent-1"]
    assert calls.purge == ["agent-1"]
    assert "deletedPaths" not in result
    _assert_no_secret_or_path(result, "workspace/agents", "deletedPaths")


def test_purge_archived_agent_omits_non_bool_workspace_flag(monkeypatch):
    _fake, _state, _calls = _install_agent_routes(
        monkeypatch,
        agents=[_archived_record()],
        purge_result={"agentId": "agent-1", "workspaceDeleted": "yes"},
    )
    result = platform_cleanup_native.purge_archived_agent("agent-1")
    assert result == {
        "schemaVersion": 1,
        "ok": True,
        "status": "purged",
        "agentId": "agent-1",
    }


@pytest.mark.parametrize(
    ("status_code", "detail", "expected_status", "expected_reason", "expected_ok"),
    [
        (404, "Agent not found", "not_found", None, True),
        (409, "Agent busy", "busy", "busy", True),
        (422, "Protected core Agent cannot be purged.", "blocked", "protected", True),
        (422, "Only archived Agents can be permanently deleted.", "blocked", "not_archived", True),
        (422, "Agent workspace path contains a symlink or reparse point.", "blocked", "unsafe_workspace", True),
        (422, "Agent workspace path rejected", "blocked", "workspace_rejected", True),
        (422, "some busy direct session", "blocked", "busy", True),
        (422, "unrecognized failure", "blocked", "purge_rejected", True),
        (500, "internal detail C:/private", "failed", None, False),
    ],
)
def test_purge_archived_agent_maps_http_errors(
    monkeypatch,
    status_code,
    detail,
    expected_status,
    expected_reason,
    expected_ok,
):
    _fake, _state, _calls = _install_agent_routes(
        monkeypatch,
        agents=[_archived_record()],
        purge_error=HTTPException(status_code=status_code, detail=detail),
    )
    result = platform_cleanup_native.purge_archived_agent("agent-1")
    assert result["schemaVersion"] == 1
    assert result["ok"] is expected_ok
    assert result["status"] == expected_status
    if expected_reason is not None:
        assert result["reason"] == expected_reason
    if not expected_ok:
        assert result["error"] == "agent_purge_failed"
    _assert_no_secret_or_path(result, "internal detail", "C:/private")


def test_purge_archived_agent_maps_native_exception_types(monkeypatch):
    _fake, _state, _calls = _install_agent_routes(
        monkeypatch,
        agents=[_archived_record()],
        ensure_error=_FakeAgentNotFoundError("Agent not found: agent-1"),
    )
    assert platform_cleanup_native.purge_archived_agent("agent-1")["status"] == "not_found"

    _fake, _state, _calls = _install_agent_routes(
        monkeypatch,
        agents=[_archived_record()],
        purge_error=session_service.SessionBusyError("secret busy text"),
    )
    busy = platform_cleanup_native.purge_archived_agent("agent-1")
    assert busy["status"] == "busy" and busy["reason"] == "busy"
    _assert_no_secret_or_path(busy, "secret")

    _fake, _state, _calls = _install_agent_routes(
        monkeypatch,
        agents=[_archived_record()],
        purge_error=session_service.SessionValidationError("secret validation text"),
    )
    validation = platform_cleanup_native.purge_archived_agent("agent-1")
    assert validation["status"] == "blocked"
    assert validation["reason"] == "validation_failed"
    _assert_no_secret_or_path(validation, "secret")


def test_purge_archived_agent_hides_unexpected_exceptions(monkeypatch):
    _fake, _state, _calls = _install_agent_routes(
        monkeypatch,
        agents=[_archived_record()],
        purge_error=RuntimeError("secret C:/private/agent path"),
    )
    result = platform_cleanup_native.purge_archived_agent("agent-1")
    assert result == {
        "schemaVersion": 1,
        "ok": False,
        "status": "failed",
        "error": "agent_purge_failed",
    }
    _assert_no_secret_or_path(result, "secret", "private")

    _fake, _state, _calls = _install_agent_routes(
        monkeypatch,
        load_state_error=RuntimeError("secret registry C:/private"),
    )
    read_failure = platform_cleanup_native.purge_archived_agent("agent-1")
    assert read_failure == result
    _assert_no_secret_or_path(read_failure, "secret", "private")
