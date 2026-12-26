from fastapi.testclient import TestClient

from core.assistant_runtime import dawn_control
from core.assistant_runtime.host import NativeFacade, create_app

TOKEN = "private-dawn-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _client(headers=AUTH):
    return TestClient(
        create_app(native=NativeFacade(None), token=TOKEN),
        base_url="http://127.0.0.1",
        headers=headers,
    )


def test_dawn_control_route_keeps_private_launcher_auth():
    assert _client(headers={}).post(
        "/api/assistant/dawn/control", json={"text": "/dawn status"}).status_code == 401
    assert _client(headers={**AUTH, "Origin": "https://evil.invalid"}).post(
        "/api/assistant/dawn/control", json={"text": "/dawn status"}).status_code == 403


def test_dawn_control_route_returns_visible_non_session_receipt(monkeypatch):
    seen = []

    def fake_handle(text, **kwargs):
        seen.append(text)
        return dawn_control.DawnLauncherResult(
            ok=True,
            message="Dawn 当前模式：自动，修订 3。",
            response={
                "ok": True, "revision": 3, "mode": "auto",
                "guidance": "", "active": None,
            },
        )

    monkeypatch.setattr(dawn_control, "handle_launcher_user_text", fake_handle)
    response = _client().post("/api/assistant/dawn/control", json={"text": "/dawn status"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "matched": True,
        "ok": True,
        "message": "Dawn 当前模式：自动，修订 3。",
        "response": {
            "ok": True, "revision": 3, "mode": "auto",
            "guidance": "", "active": None,
        },
        "stateUnknown": False,
    }
    assert seen == ["/dawn status"]


def test_dawn_control_route_refuses_ordinary_chat(monkeypatch):
    monkeypatch.setattr(dawn_control, "handle_launcher_user_text", lambda text, **kwargs: None)
    response = _client().post(
        "/api/assistant/dawn/control", json={"text": "这是一条普通聊天，不是 /dawn 指令"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "ASSISTANT_DAWN_COMMAND_REQUIRED"


def test_dawn_control_route_binds_revision_and_returns_visible_text(monkeypatch):
    calls = []

    class FakeTransport:
        def __call__(self, request):
            calls.append(dict(request))
            if request["action"] == "status":
                return {
                    "ok": True, "revision": 9, "mode": "manual",
                    "guidance": "", "active": "Dawn",
                }
            return {
                "ok": True, "revision": 10, "mode": "manual",
                "guidance": "先检查当前页面", "active": "Dawn",
            }

    monkeypatch.setattr(dawn_control, "SshDawnTransport", FakeTransport)
    response = _client().post(
        "/api/assistant/dawn/control", json={"text": "/dawn guide 先检查当前页面"})
    assert response.status_code == 200
    body = response.json()
    assert body["matched"] is True and body["ok"] is True
    assert "已发送指导" in body["message"] and "修订 10" in body["message"]
    assert body["response"]["guidance"] == "先检查当前页面"
    assert [call["action"] for call in calls] == ["status", "guide"]
    assert calls[1]["expectedRevision"] == 9
    assert calls[1]["guidance"] == "先检查当前页面"
    assert calls[0]["requestId"] != calls[1]["requestId"]


def test_dawn_control_route_rejects_extra_fields_and_query_parameters(monkeypatch):
    monkeypatch.setattr(
        dawn_control,
        "handle_launcher_user_text",
        lambda text, **kwargs: dawn_control.DawnLauncherResult(ok=False, message="bad"),
    )
    client = _client()
    assert client.post(
        "/api/assistant/dawn/control",
        json={"text": "/dawn status", "command": "rm -rf /"},
    ).status_code == 422
    assert client.post(
        "/api/assistant/dawn/control?project=other", json={"text": "/dawn status"}
    ).status_code == 422


def test_ordinary_message_and_guidance_routes_never_trigger_dawn_control(monkeypatch):
    from core.assistant_runtime import native

    seen = []

    def forbidden_control(*args, **kwargs):
        raise AssertionError("ordinary conversation route must not invoke Dawn control")

    monkeypatch.setattr(dawn_control, "handle_launcher_user_text", forbidden_control)
    monkeypatch.setattr(native, "submit", lambda *args, **kwargs: {
        "accepted": True, "turnId": "turn-1", "sessionId": "native-session",
        "clientSubmissionId": args[1],
    })
    monkeypatch.setattr(native, "guidance", lambda *args, **kwargs: {
        "accepted": True, "guidance": "queued",
    })
    client = _client()
    response = client.post(
        "/api/assistant/messages", json={"message": "/dawn pause", "requestId": "ordinary-1"})
    assert response.status_code == 200
    seen.append(response.json())
    response = client.post(
        "/api/assistant/guidance", json={"content": "/dawn takeover", "mode": "safe"})
    assert response.status_code == 202
    seen.append(response.json())
    assert seen[0]["turnId"] == "turn-1"
    assert seen[1]["accepted"] is True
