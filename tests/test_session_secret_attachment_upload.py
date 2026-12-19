"""HTTP staging tests for personal-assistant session privacy attachments.

The workbench stages a user secret over ``POST
/api/sessions/{session_id}/attachments/secret``. Only personal-assistant
sessions are accepted; the plaintext goes straight into the in-process secret
store and never appears in a response, error body, or persisted session state.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.assistant_runtime import secret_attachments
from core.ui.chat_state import load_chat_state
from core.web.routes import sessions as session_routes
from core.web.services import agent_directory_service, session_service
from tests.helpers.web_chat_state import (
    _bind_seeded_submittable_agent,
    _reset_seeded_session_runtime,
    _seed_chat_state,
)

SECRET_PLAINTEXT = "sk-live-secret-XYZ"
SESSION_ID = "session-live"
SECRET_ID_PATTERN = re.compile(r"^sec_[A-Za-z0-9_-]{16,64}$")

_app = FastAPI()
_app.include_router(session_routes.router, prefix="/api")
client = TestClient(_app)


@pytest.fixture(autouse=True)
def _isolated_secret_store_and_runtime():
    secret_attachments._STORE.clear()
    yield
    secret_attachments._STORE.clear()
    _reset_seeded_session_runtime(SESSION_ID)


def _seed_pa_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pa: bool = True,
    conversation_overrides: dict | None = None,
) -> dict:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": SESSION_ID,
                "title": "个人助理会话",
                "updated_at": "2026-12-19T10:00:00",
                "last_turn_status": "ready",
                "messages": [],
                **dict(conversation_overrides or {}),
            }
        ],
    )
    agent = _bind_seeded_submittable_agent(tmp_path, session_id=SESSION_ID)
    if pa:
        agent_directory_service.update_agent_instance(
            agent["agentId"],
            metadata={"personalAssistantProfile": "personal_assistant_v1"},
        )
    return agent


def _post_secret(session_id: str = SESSION_ID, payload: object = None, *, content: bytes | str | None = None):
    if content is not None:
        return client.post(
            f"/api/sessions/{session_id}/attachments/secret",
            content=content.encode("utf-8") if isinstance(content, str) else content,
            headers={"Content-Type": "application/json"},
        )
    return client.post(
        f"/api/sessions/{session_id}/attachments/secret",
        json=payload,
    )


def _assert_no_secret_leak(response, *, plaintext: str = SECRET_PLAINTEXT) -> None:
    assert plaintext not in response.text
    assert "attachmentId" not in response.text
    assert secret_attachments._STORE == {}


def test_pa_session_stages_secret_with_value_free_response(tmp_path: Path, monkeypatch) -> None:
    _seed_pa_session(tmp_path, monkeypatch)
    state_before = json.dumps(load_chat_state(tmp_path), sort_keys=True, default=str)

    response = _post_secret(payload={"value": SECRET_PLAINTEXT, "label": "  中转站密钥  "})

    assert response.status_code == 201
    assert response.headers.get("cache-control") == "no-store"
    payload = response.json()
    assert set(payload) == {"attachmentId", "kind", "label"}
    assert payload["kind"] == "user_secret"
    assert payload["label"] == "中转站密钥"
    token = payload["attachmentId"]
    assert SECRET_ID_PATTERN.fullmatch(token)
    assert SECRET_PLAINTEXT not in response.text
    assert secret_attachments.peek_secret_attachment(token) == "secret"
    assert secret_attachments.secret_attachment_metadata(token) == {
        "attachmentId": token,
        "kind": "user_secret",
        "label": "中转站密钥",
    }
    assert secret_attachments.resolve_secret_attachment(token) == (SECRET_PLAINTEXT, "secret")
    # Staging is process-memory only: no session state mutation.
    state_after = json.dumps(load_chat_state(tmp_path), sort_keys=True, default=str)
    assert state_after == state_before


def test_pa_session_stages_secret_without_label(tmp_path: Path, monkeypatch) -> None:
    _seed_pa_session(tmp_path, monkeypatch)

    response = _post_secret(payload={"value": SECRET_PLAINTEXT})

    assert response.status_code == 201
    payload = response.json()
    assert set(payload) == {"attachmentId", "kind"}
    assert payload["kind"] == "user_secret"
    token = payload["attachmentId"]
    assert SECRET_ID_PATTERN.fullmatch(token)
    assert secret_attachments.secret_attachment_metadata(token) == {
        "attachmentId": token,
        "kind": "user_secret",
    }
    assert SECRET_PLAINTEXT not in response.text


def test_pa_session_omits_blank_label_after_normalization(tmp_path: Path, monkeypatch) -> None:
    _seed_pa_session(tmp_path, monkeypatch)

    response = _post_secret(payload={"value": SECRET_PLAINTEXT, "label": "   "})

    assert response.status_code == 201
    payload = response.json()
    assert set(payload) == {"attachmentId", "kind"}
    assert payload["kind"] == "user_secret"


def test_non_pa_session_is_rejected_without_issuing_token(tmp_path: Path, monkeypatch) -> None:
    _seed_pa_session(tmp_path, monkeypatch, pa=False)

    response = _post_secret(payload={"value": SECRET_PLAINTEXT})
    assert response.status_code in (403, 422)
    _assert_no_secret_leak(response)


@pytest.mark.parametrize(
    "marker",
    [
        {"read_only": True},
        {"readOnly": True},
        {"archive_state": {"status": "archived"}},
    ],
)
def test_read_only_or_archived_pa_session_is_rejected_without_issuing_token(
    tmp_path: Path,
    monkeypatch,
    marker: dict,
) -> None:
    _seed_pa_session(tmp_path, monkeypatch, conversation_overrides=marker)

    response = _post_secret(payload={"value": SECRET_PLAINTEXT})
    assert response.status_code == 422
    _assert_no_secret_leak(response)


def test_missing_session_is_rejected_without_issuing_token(tmp_path: Path, monkeypatch) -> None:
    _seed_pa_session(tmp_path, monkeypatch)

    response = _post_secret("missing-session", payload={"value": SECRET_PLAINTEXT})
    assert response.status_code == 404
    _assert_no_secret_leak(response)


@pytest.mark.parametrize(
    "content",
    [
        {"value": SECRET_PLAINTEXT, "secretKind": "api_key"},
        {"value": SECRET_PLAINTEXT, "extra": True},
        {"value": SECRET_PLAINTEXT, "label": "ok", "extra": 1},
        json.dumps([SECRET_PLAINTEXT]),
        json.dumps({"value": 7}),
        json.dumps({"value": None}),
        json.dumps({"value": True}),
        json.dumps({"label": "only label"}),
        json.dumps({"value": ""}),
        json.dumps({"value": "   "}),
        json.dumps({"value": SECRET_PLAINTEXT + "x" * secret_attachments.SECRET_MAX_VALUE_CHARS}),
        json.dumps({"value": SECRET_PLAINTEXT, "label": "x" * (secret_attachments.SECRET_MAX_LABEL_CHARS + 1)}),
        json.dumps({"value": SECRET_PLAINTEXT, "label": 7}),
        json.dumps({"value": SECRET_PLAINTEXT, "label": "bad\nlabel"}),
        json.dumps({"value": SECRET_PLAINTEXT, "label": "bad\x00label"}),
        json.dumps({"value": SECRET_PLAINTEXT, "label": "bad\x7flabel"}),
        '{"value": "' + SECRET_PLAINTEXT + '"',
        '{"value": "' + SECRET_PLAINTEXT + '", "value": "' + SECRET_PLAINTEXT + '"}',
    ],
)
def test_malformed_or_oversize_payload_is_rejected_without_leaking_value(
    tmp_path: Path,
    monkeypatch,
    content: object,
) -> None:
    _seed_pa_session(tmp_path, monkeypatch)

    if isinstance(content, str):
        response = _post_secret(content=content)
    else:
        response = _post_secret(payload=content)

    assert 400 <= response.status_code < 500
    assert response.status_code == 422
    _assert_no_secret_leak(response)


def test_oversized_body_is_rejected_without_leaking_value(tmp_path: Path, monkeypatch) -> None:
    _seed_pa_session(tmp_path, monkeypatch)
    body = '{"value":"' + SECRET_PLAINTEXT + '"}' + (" " * (64 * 1024))

    response = _post_secret(content=body)

    assert response.status_code == 413
    _assert_no_secret_leak(response)


def test_value_at_character_limit_is_accepted(tmp_path: Path, monkeypatch) -> None:
    _seed_pa_session(tmp_path, monkeypatch)
    value = "v" * secret_attachments.SECRET_MAX_VALUE_CHARS

    response = _post_secret(payload={"value": value})

    assert response.status_code == 201
    token = response.json()["attachmentId"]
    assert secret_attachments.peek_secret_attachment(token) == "secret"
    assert value not in response.text
