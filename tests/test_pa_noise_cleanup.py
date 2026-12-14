"""The governed model action uses the whole-task cleanup service."""
import asyncio
import json

import pytest

from core.assistant_runtime import actions
from core.assistant_runtime.noise_cleanup import noise_cleanup
from core.assistant_runtime.task_cleanup import TaskCleanup
from core.web.services.local_assistant.management_approval import _risk
from tests.test_assistant_task_cleanup import scene  # noqa: F401


def bind_model_cleanup(scene, monkeypatch):
    dispatch = scene.service.dispatch
    monkeypatch.setattr(dispatch, "model_task_cleanup", TaskCleanup(
        dispatch, lambda: scene.identity, model_only=True), raising=False)
    return dispatch, {"agentId": scene.identity["agentId"], "sessionId": scene.identity["directSessionId"]}


@pytest.mark.anyio
async def test_governed_batch_deletes_proved_dispatch_and_rechecks_marker(scene, monkeypatch):
    dispatch, runtime = bind_model_cleanup(scene, monkeypatch)
    monkeypatch.setattr(dispatch, "project_ids", lambda: ["project-1"], raising=False)
    monkeypatch.setattr(dispatch, "_path", lambda dispatch_id: scene.path.with_name(dispatch_id + ".json"))
    monkeypatch.setattr(actions, "_binding", (dispatch, asyncio.get_running_loop(), None))
    monkeypatch.setattr(actions.action_tiers, "operator_tier_enabled", lambda: True)
    targets = scene.payload.model_dump()["targets"]
    targets.append({**targets[0], "dispatchId": "missing"})

    async def call(action, params, **kwargs):
        return await asyncio.to_thread(actions.execute_action, action, params, runtime=runtime, **kwargs)

    preview = await call("task_cleanup_preview", {"targets": targets})
    assert [item["status"] for item in preview["items"]] == ["ready", "blocked"]
    assert scene.client.calls == 0 and scene.path.exists()
    binding = preview["executeArguments"]
    assert _risk("task_cleanup", binding) == "destructive"
    assert _risk("task_cleanup_preview", {"targets": targets}) == "read"
    assert (await call("task_cleanup", binding))["status"] == "approval_required"
    cleaned = await call("task_cleanup", binding, governed=True)
    assert [item["status"] for item in cleaned["items"]] == ["deleted", "blocked"]
    assert cleaned["items"][0]["cleanupVerified"] is True
    assert cleaned["items"][0]["sourceCleanup"] == "deleted"
    assert "cleanupVerified" not in cleaned["items"][1]
    assert scene.client.calls == 1 and not scene.path.exists()
    confirmed = await call("task_cleanup_preview", {"targets": targets})
    assert confirmed["items"][0]["alreadyDeleted"] is True
    assert confirmed["items"][0]["sourceCleanup"] == "deleted"
    assert "executeArguments" not in confirmed


@pytest.mark.anyio
async def test_model_preview_cannot_reuse_card_token_or_another_session(scene, monkeypatch):
    dispatch, runtime = bind_model_cleanup(scene, monkeypatch)
    args = {"targets": scene.payload.model_dump()["targets"]}
    card = await scene.service.preview(scene.payload)
    result = await noise_cleanup(dispatch, {**args, "fingerprint": card["fingerprint"]}, runtime, execute=True)
    assert result["code"] == "TASK_CLEANUP_PREVIEW_EXPIRED"
    preview = await noise_cleanup(dispatch, args, runtime, execute=False)
    result = await noise_cleanup(dispatch, preview["executeArguments"],
                                 {**runtime, "sessionId": "another-session"}, execute=True)
    assert result["code"] == "TASK_CLEANUP_IDENTITY_CHANGED"
    assert scene.client.calls == 0 and scene.path.exists()


@pytest.mark.anyio
@pytest.mark.parametrize("wrong_source", [False, True])
async def test_model_does_not_hide_unconfirmed_or_other_session_dispatch(scene, monkeypatch, wrong_source):
    dispatch, runtime = bind_model_cleanup(scene, monkeypatch)
    if wrong_source:
        record = json.loads(scene.path.read_text())
        record["sourceRef"] = {"schemaVersion": 1, "agentId": runtime["agentId"], "sessionId": "another-session",
            "turnId": "turn-1", "eventId": "event-1", "start": 0, "end": 4, "contentHash": "a" * 64,
            "spanHash": "b" * 64, "selectorHash": "c" * 64}
        scene.path.write_text(json.dumps(record))
    else:
        async def blocked(**kwargs):
            return {"taskId": "eat-1", "status": "blocked", "fingerprint": "f" * 64,
                    "retained": [{"kind": "session", "reason": "session_shared_by_task"}]}

        monkeypatch.setattr(scene.client, "preview_task_cleanup", blocked)
    args = {"targets": scene.payload.model_dump()["targets"]}
    preview = await noise_cleanup(dispatch, args, runtime, execute=False)
    assert preview["items"][0]["status"] == "blocked"
    assert "executeArguments" not in preview
    assert scene.client.calls == 0 and scene.path.exists()


@pytest.mark.anyio
async def test_unreadable_completion_marker_never_confirms_cleanup(scene, monkeypatch):
    dispatch, runtime = bind_model_cleanup(scene, monkeypatch)
    targets = scene.payload.model_dump()["targets"]
    preview = await noise_cleanup(dispatch, {"targets": targets}, runtime, execute=False)

    def unavailable(*args, **kwargs):
        raise ValueError("cleanup_completion_unconfirmed")

    monkeypatch.setattr(dispatch.model_task_cleanup, "_completed_plan", unavailable)
    result = await noise_cleanup(dispatch, preview["executeArguments"], runtime, execute=True)
    item, = result["items"]
    assert item["status"] != "deleted" and not item.get("cleanupVerified")
    assert item["failures"] and scene.client.calls == 1 and not scene.path.exists()
