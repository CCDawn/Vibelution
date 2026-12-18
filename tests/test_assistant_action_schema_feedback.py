"""Bounded field-level feedback for assistant action schema validation failures."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from core.assistant_runtime import actions
from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions


class _Dispatch:
    def project_ids(self):
        return ("test-project",)


@contextmanager
def _bound_actions():
    service = _Dispatch()
    loop = asyncio.new_event_loop()
    bind_actions(service, loop)
    try:
        yield service
    finally:
        unbind_actions(service)
        loop.close()


def _action_error(action, parameters):
    with _bound_actions():
        with pytest.raises(ValueError) as failed:
            execute_action(action, parameters)
    return str(failed.value)


def test_missing_required_field_reports_path_and_keeps_prefix():
    message = _action_error("receipt", {})
    assert message.startswith("Action parameters do not match describe schema；字段 dispatch_id: ")
    assert "Field required" in message
    assert "missing" in message


def test_type_and_enum_errors_report_field_and_reason():
    enum_message = _action_error("dispatch_preflight", {
        "project_id": "test-project", "agent_id": "agent-1", "permission_profile": "admin",
    })
    assert enum_message.startswith("Action parameters do not match describe schema；")
    assert "字段 permission_profile: Input should be 'read_only' or 'workspace_write'" in enum_message
    assert "literal_error" in enum_message

    type_message = _action_error("receipt", {"dispatch_id": "dispatch-1", "wait_for_result_seconds": "15"})
    assert "字段 wait_for_result_seconds: Input should be a valid integer" in type_message
    assert "int_type" in type_message


def test_feedback_never_echoes_input_values():
    secret = "sk-live-SECRET-TOKEN-123456789"
    invalid_enum = "SECRET_ENUM_VALUE_42"
    message = _action_error("dispatch_preflight", {
        "project_id": "test-project",
        "agent_id": secret,
        "permission_profile": invalid_enum,
        "api_key": secret,
    })
    assert secret not in message and "sk-live" not in message
    assert invalid_enum not in message
    assert "permission_profile" in message and "api_key" in message


def test_nested_list_field_path_is_formatted():
    message = _action_error("authorization_status", {
        "project_id": "test-project", "actions": ["team_list", "BAD NAME"],
    })
    assert "字段 actions[1]:" in message


class _ManyFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_1: str
    field_2: str
    field_3: str
    field_4: str
    field_5: str
    field_6: str
    field_7: str


def test_more_than_five_errors_are_truncated():
    with pytest.raises(ValidationError) as failed:
        _ManyFields.model_validate({})
    message = actions._schema_validation_error_message("Action parameters do not match describe schema", failed.value)
    for index in range(1, 6):
        assert f"字段 field_{index}:" in message
    assert "field_6" not in message and "field_7" not in message
    assert "另有 2 项未列出" in message


class _FakeValidationError:
    def __init__(self, errors=None, error=None):
        self._errors = errors
        self._error = error
        self.kwargs = None

    def errors(self, **kwargs):
        self.kwargs = kwargs
        if self._error is not None:
            raise self._error
        return self._errors


def test_malformed_or_empty_error_details_fall_back_to_prefix():
    prefix = "Action parameters do not match describe schema"
    for errors in ([], {}, None, ["bad"], [{"loc": ("field",)}]):
        fake = _FakeValidationError(errors=errors)
        assert actions._schema_validation_error_message(prefix, fake) == prefix
        assert fake.kwargs == {"include_url": False, "include_input": False}
    raised = _FakeValidationError(error=RuntimeError("errors unavailable"))
    assert actions._schema_validation_error_message(prefix, raised) == prefix


def test_feedback_bounds_long_fields_messages_and_total_length():
    prefix = "Action parameters do not match describe schema"
    fake = _FakeValidationError(errors=[{
        "loc": ("f" * 500, 0, "x" * 500),
        "type": "t" * 500,
        "msg": "m" * 5000,
    }])
    message = actions._schema_validation_error_message(prefix, fake)
    assert message.startswith(prefix + "；字段 ")
    assert len(message) <= len(prefix) + 1 + actions._SCHEMA_FEEDBACK_MAX_TOTAL_CHARS
    assert "f" * 130 not in message
    assert "m" * 210 not in message
    assert "t" * 50 not in message


def test_index_validation_feedback_reports_fields_and_keeps_prefix():
    message = _action_error("index", {"query": "x" * 65, "limit": 99, "extra": "SECRET"})
    assert message.startswith("Index parameters do not match describe(index) schema；")
    assert "字段 query: String should have at most 64 characters" in message
    assert "字段 limit: Input should be less than or equal to 12" in message
    assert "SECRET" not in message

    strict_message = _action_error("index", {"offset": True})
    assert strict_message.startswith("Index parameters do not match describe(index) schema；")
    assert "字段 offset: Input should be a valid integer" in strict_message
