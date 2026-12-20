"""Guide and queue follow-ups share one session journal fact."""

from __future__ import annotations

import threading
from pathlib import Path

from core.chat.conversation_ledger import (
    EVENT_TURN_STEER,
    EVENT_USER_MESSAGE,
    load_conversation_events,
)
from core.chat.turn_journal import EVENT_TURN_STEER as JOURNAL_TURN_STEER
from core.chat.turn_journal import (
    MODEL_VISIBLE_EVENT_TYPES,
    TURN_PHASE_OUT_OF_BAND,
    model_visible_messages_from_events,
    turn_event_phase,
)
from core.web.services import session_service
from core.web.services.session import queued_turns, submit
from tests.test_session_submit import _seed_submittable_sessions


def test_turn_steer_is_out_of_band_and_not_model_visible() -> None:
    assert turn_event_phase(JOURNAL_TURN_STEER) == TURN_PHASE_OUT_OF_BAND
    assert JOURNAL_TURN_STEER not in MODEL_VISIBLE_EVENT_TYPES


def test_open_turn_guide_stays_one_model_visible_message(tmp_path: Path, monkeypatch) -> None:
    from core.chat.conversation_ledger import EVENT_TURN_STARTED, append_conversation_event

    session_id = "session-guidance-open"
    turn_id = "turn-open"
    guidance = "check the queue contract"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _session_id: None)
    _seed_submittable_sessions(tmp_path, [session_id])
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        visible_in_model=False,
    )

    class _OpenTurnControl:
        turn_id = "turn-open"
        guidance_event = threading.Event()

        def snapshot(self) -> dict:
            return {
                "turnId": turn_id,
                "releasedToUser": False,
                "stopRequested": False,
                "stopRequestedAt": "",
                "stopReason": "",
            }

        turn_id = "turn-open"

    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _session_id: _OpenTurnControl())
    monkeypatch.setattr(session_service, "_is_session_running", lambda _session_id: True)
    monkeypatch.setattr(session_service, "get_session_detail", lambda _session_id, **_kwargs: {
        "messages": [{
            "role": "assistant",
            "turnId": turn_id,
            "turnItems": [{"type": "agent_message", "itemId": "native-answer", "text": "开头🌟"}],
        }],
    })

    for _ in range(2):
        result = submit.submit_session_guidance(session_id, guidance, mode="safe", client_submission_id="retry-1")
        assert result["guidanceDelivery"] == "guide"

    assert _OpenTurnControl.guidance_event.is_set()

    events = load_conversation_events(tmp_path, session_id)
    steer_events = [event for event in events if event.event_type == EVENT_TURN_STEER]
    assert [(event.payload.get("delivery"), event.payload.get("disposition")) for event in steer_events] == [
        ("guide", "admitted"),
    ]
    user_copies = [
        event
        for event in events
        if event.event_type == EVENT_USER_MESSAGE and event.payload.get("content") == guidance
    ]
    assert len(user_copies) == 1
    assert user_copies[0].payload["metadata"]["steerId"] == steer_events[0].payload["steerId"]
    assert user_copies[0].payload["metadata"]["clientSubmissionId"] == (
        f"steer:{steer_events[0].payload['steerId']}"
    )
    # The controller's event cuts the native item; stable order decides the split.
    assert "guidanceAnchor" not in user_copies[0].payload["metadata"]
    assert session_service.list_session_queued_turns(session_id) == []
    visible = [
        item
        for item in model_visible_messages_from_events(events)
        if str(item.get("content") or "") == guidance
    ]
    assert len(visible) == 1


def test_event_controller_signals_after_journal_before_detail_projection(
    tmp_path: Path, monkeypatch
) -> None:
    from core.chat.conversation_ledger import EVENT_TURN_STARTED, append_conversation_event

    session_id = "session-guidance-event-order"
    turn_id = "turn-event-order"
    guidance = "signal before projecting old history"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _session_id: None)
    _seed_submittable_sessions(tmp_path, [session_id])
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        visible_in_model=False,
    )

    class _RecordingEvent:
        def __init__(self) -> None:
            self.is_set_flag = False
            self.journal_events_at_signal: list[str] = []

        def set(self) -> None:
            self.journal_events_at_signal = [
                event.event_type for event in load_conversation_events(tmp_path, session_id)
            ]
            self.is_set_flag = True

        def is_set(self) -> bool:
            return self.is_set_flag

    recorded_event = _RecordingEvent()

    class _OpenTurnControl:
        turn_id = "turn-event-order"
        guidance_event = recorded_event

        def snapshot(self) -> dict:
            return {
                "turnId": turn_id,
                "releasedToUser": False,
                "stopRequested": False,
                "stopRequestedAt": "",
                "stopReason": "",
            }

    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _session_id: _OpenTurnControl())
    monkeypatch.setattr(session_service, "_is_session_running", lambda _session_id: True)

    detail_calls: list[dict] = []
    published_details: list[tuple[str, dict]] = []
    original_publish = session_service._publish_session_detail_snapshot

    def capture_publish(target: str, *, detail=None) -> None:
        published_details.append((target, detail))
        original_publish(target, detail=detail)

    def build_detail(_session_id: str, *_args, **_kwargs) -> dict:
        assert recorded_event.is_set(), "detail was built before the guide signal"
        assert EVENT_TURN_STEER in recorded_event.journal_events_at_signal
        assert EVENT_USER_MESSAGE in recorded_event.journal_events_at_signal
        detail_calls.append(dict(_kwargs))
        return {
            "id": session_id,
            "messages": [{
                "role": "assistant",
                "turnId": turn_id,
                "turnItems": [{"type": "agent_message", "itemId": "native-answer", "text": "开头🌟"}],
            }],
        }

    monkeypatch.setattr(session_service, "get_session_detail", build_detail)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", capture_publish)

    result = submit.submit_session_guidance(session_id, guidance, mode="safe")

    assert result["guidanceDelivery"] == "guide"
    assert detail_calls == [{"message_limit": 10, "transcript_scope": "window"}]
    assert len(published_details) == 1
    assert published_details[0][0] == session_id
    assert published_details[0][1]["messages"] is result["messages"]
    events = load_conversation_events(tmp_path, session_id)
    steer_events = [event for event in events if event.event_type == EVENT_TURN_STEER]
    assert [(event.payload.get("delivery"), event.payload.get("disposition")) for event in steer_events] == [
        ("guide", "admitted"),
    ]
    user_copies = [
        event
        for event in events
        if event.event_type == EVENT_USER_MESSAGE and event.payload.get("content") == guidance
    ]
    assert len(user_copies) == 1
    assert "guidanceAnchor" not in user_copies[0].payload["metadata"]


def test_guide_receipt_single_bounded_window_keeps_older_history(
    tmp_path: Path, monkeypatch
) -> None:
    from core.chat.conversation_ledger import (
        EVENT_ASSISTANT_MESSAGE,
        EVENT_TURN_STARTED,
        append_conversation_event,
    )

    session_id = "session-guidance-window"
    turn_id = "turn-guidance-window"
    guidance = "show only the live window"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _session_id: None)
    _seed_submittable_sessions(tmp_path, [session_id])
    for index in range(1, 8):
        history_turn_id = f"turn-history-{index}"
        append_conversation_event(
            tmp_path,
            session_id,
            history_turn_id,
            EVENT_USER_MESSAGE,
            status="recorded",
            payload={"content": f"history question {index}"},
        )
        append_conversation_event(
            tmp_path,
            session_id,
            history_turn_id,
            EVENT_ASSISTANT_MESSAGE,
            status="completed",
            payload={"content": f"history answer {index}"},
        )
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        visible_in_model=False,
    )

    class _OpenTurnControl:
        turn_id = "turn-guidance-window"
        guidance_event = threading.Event()

        def snapshot(self) -> dict:
            return {
                "turnId": self.turn_id,
                "releasedToUser": False,
                "stopRequested": False,
                "stopRequestedAt": "",
                "stopReason": "",
            }

    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _session_id: _OpenTurnControl())
    monkeypatch.setattr(session_service, "_is_session_running", lambda _session_id: True)

    real_get_detail = session_service.get_session_detail
    detail_calls: list[dict] = []

    def tracking_get_detail(target: str, *args, **kwargs):
        detail_calls.append({"target": target, **kwargs})
        return real_get_detail(target, *args, **kwargs)

    published_details: list[tuple[str, dict]] = []
    real_publish = session_service._publish_session_detail_snapshot

    def tracking_publish(target: str, *, detail=None) -> None:
        published_details.append((target, detail))
        real_publish(target, detail=detail)

    monkeypatch.setattr(session_service, "get_session_detail", tracking_get_detail)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", tracking_publish)

    result = submit.submit_session_guidance(session_id, guidance, mode="safe")

    assert result["guidanceDelivery"] == "guide"
    assert str(result.get("id") or result.get("sessionId") or "") == session_id
    assert detail_calls == [{
        "target": session_id,
        "message_limit": 10,
        "transcript_scope": "window",
    }]
    assert len(published_details) == 1
    assert published_details[0][0] == session_id
    assert published_details[0][1]["messages"] is result["messages"]
    assert len(result["messages"]) == 10

    window = result["messageWindow"]
    assert window["hasEarlier"] is True
    assert window["oldestMessageIndex"] > 1
    earlier = real_get_detail(
        session_id,
        message_limit=10,
        before_message_index=window["oldestMessageIndex"],
        transcript_scope="window",
    )
    assert earlier is not None
    assert any(message.get("content") == "history question 1" for message in earlier["messages"])
    assert any(
        event.event_type == EVENT_USER_MESSAGE
        and event.payload.get("content") == "history question 1"
        for event in load_conversation_events(tmp_path, session_id)
    )


def test_busy_queue_admission_and_promotion_share_one_steer_id(tmp_path: Path, monkeypatch) -> None:
    session_id = "session-queue-steer"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _session_id: None)
    _seed_submittable_sessions(tmp_path, [session_id])

    class _BusyTurn:
        turn_id = "turn-busy"

        def snapshot(self) -> dict:
            return {
                "turnId": "turn-busy",
                "releasedToUser": False,
                "stopRequested": False,
                "stopRequestedAt": "",
                "stopReason": "",
            }

    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _session_id: _BusyTurn())

    row = queued_turns.enqueue_session_queued_turn(
        session_id,
        content="send this next",
        attachments=[],
        references=[],
        mental_model_enabled=None,
        runtime_status_enabled=None,
        turn_mode="",
        write_intent=None,
        client_submission_id="client-queue-1",
    )
    admitted = [
        event
        for event in load_conversation_events(tmp_path, session_id)
        if event.event_type == EVENT_TURN_STEER
    ]
    assert len(admitted) == 1
    assert admitted[0].payload["steerId"] == row["id"]
    assert admitted[0].payload["delivery"] == "queue"
    assert admitted[0].payload["disposition"] == "admitted"
    assert admitted[0].payload["targetTurnId"] == "turn-busy"
    assert admitted[0].visible_in_model is False

    receipt = submit._append_initial_session_journal_markers(
        session_id=session_id,
        turn_id="turn-next",
        client_submission_id="client-queue-1",
        agent={"agentId": "agent-a"},
        conversation={"title": session_id},
        source="queued_turn",
        leases=["readonly_chat"],
        user_payload={
            "content": "send this next",
            "metadata": {"clientSubmissionId": "client-queue-1"},
        },
        turn_steer_promotion={"steerId": row["id"], "delivery": "queue"},
    )

    events = load_conversation_events(tmp_path, session_id)
    promotions = [
        event
        for event in events
        if event.event_type == EVENT_TURN_STEER and event.payload.get("disposition") == "promoted"
    ]
    assert len(promotions) == 1
    assert promotions[0].turn_id == "turn-next"
    assert promotions[0].payload["steerId"] == row["id"]
    assert "content" not in promotions[0].payload
    assert promotions[0].correlation_id == "client-queue-1"
    assert receipt["journalEventId"]
    visible = model_visible_messages_from_events(events)
    assert [item.get("content") for item in visible if item.get("content") == "send this next"] == [
        "send this next",
    ]

    submit._append_initial_session_journal_markers(
        session_id=session_id,
        turn_id="turn-next",
        client_submission_id="client-queue-1",
        agent={"agentId": "agent-a"},
        conversation={"title": session_id},
        source="queued_turn",
        leases=["readonly_chat"],
        user_payload={
            "content": "send this next",
            "metadata": {"clientSubmissionId": "client-queue-1"},
        },
        turn_steer_promotion={"steerId": row["id"], "delivery": "queue"},
    )
    repeated = [
        event
        for event in load_conversation_events(tmp_path, session_id)
        if event.event_type == EVENT_TURN_STEER and event.payload.get("disposition") == "promoted"
    ]
    assert len(repeated) == 1

def test_guide_message_carries_delivery_metadata_and_injection_identity(tmp_path: Path, monkeypatch) -> None:
    from core.chat.conversation_ledger import EVENT_TURN_STARTED, append_conversation_event
    from core.web.services.session import turn_steer

    session_id = "session-guidance-delivery"
    turn_id = "turn-delivery"
    guidance = "carry the delivery marker"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _session_id: None)
    _seed_submittable_sessions(tmp_path, [session_id])
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        visible_in_model=False,
    )

    class _OpenTurnControl:
        turn_id = "turn-delivery"

        def snapshot(self) -> dict:
            return {
                "turnId": turn_id,
                "releasedToUser": False,
                "stopRequested": False,
                "stopRequestedAt": "",
                "stopReason": "",
            }

    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _session_id: _OpenTurnControl())
    monkeypatch.setattr(session_service, "_is_session_running", lambda _session_id: True)
    live_prefix = "旧流🌟"
    monkeypatch.setattr(session_service, "get_session_detail", lambda _session_id, **_kwargs: {
        "messages": [{
            "role": "assistant",
            "turnId": turn_id,
            "turnItems": [{"type": "agent_message", "itemId": "legacy-answer", "text": live_prefix}],
        }],
    })
    submit.submit_session_guidance(session_id, guidance, mode="safe")

    events = load_conversation_events(tmp_path, session_id)
    user_copies = [
        event
        for event in events
        if event.event_type == EVENT_USER_MESSAGE and event.payload.get("content") == guidance
    ]
    assert len(user_copies) == 1
    assert user_copies[0].payload["metadata"]["turnSteerDelivery"] == "guide"
    # A legacy controller keeps one item open, so the UTF-16 boundary stays required.
    assert user_copies[0].payload["metadata"]["guidanceAnchor"] == {
        "itemId": "legacy-answer",
        "offset": len(live_prefix.encode("utf-16-le")) // 2,
    }

    drained = turn_steer.drain_guidance_events(session_id, turn_id, events, set())
    assert len(drained) == 1
    assert drained[0]["text"] == guidance
    assert drained[0]["injectedMessageId"] == "guidance-" + user_copies[0].payload["metadata"]["steerId"]


def test_settled_turn_falls_back_undrained_guide_to_queue(tmp_path: Path, monkeypatch) -> None:
    from core.chat.conversation_ledger import (
        EVENT_TURN_COMPLETED,
        EVENT_TURN_STARTED,
        append_conversation_event,
    )
    from core.web.services.session import turn_steer

    session_id = "session-guidance-fallback"
    turn_id = "turn-fallback"
    guidance = "do not lose this steer"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _session_id: None)
    _seed_submittable_sessions(tmp_path, [session_id])
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        visible_in_model=False,
    )

    class _OpenTurnControl:
        turn_id = "turn-fallback"

        def snapshot(self) -> dict:
            return {
                "turnId": turn_id,
                "releasedToUser": False,
                "stopRequested": False,
                "stopRequestedAt": "",
                "stopReason": "",
            }

    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _session_id: _OpenTurnControl())
    monkeypatch.setattr(session_service, "_is_session_running", lambda _session_id: True)
    submit.submit_session_guidance(session_id, guidance, mode="safe")
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_COMPLETED,
        status="completed",
        visible_in_model=False,
    )

    # A failed write cannot turn the display into a false delivery receipt.
    with monkeypatch.context() as patch:
        def fail_enqueue(*args, **kwargs):
            raise OSError("queue unavailable")

        patch.setattr(session_service, "enqueue_session_queued_turn", fail_enqueue)
        assert turn_steer.fallback_pending_guides_to_queue(
            session_id, turn_id, load_conversation_events(tmp_path, session_id),
        ) == 0
    assert not any(
        event.payload.get("disposition") == "delivery_changed"
        for event in load_conversation_events(tmp_path, session_id)
    )
    moved = turn_steer.fallback_pending_guides_to_queue(
        session_id,
        turn_id,
        load_conversation_events(tmp_path, session_id),
    )
    assert moved == 1
    rows = session_service.list_session_queued_turns(session_id)
    assert [row.get("content") for row in rows] == [guidance]
    events = load_conversation_events(tmp_path, session_id)
    assert not any(row.get("content") == guidance for row in model_visible_messages_from_events(events))
    display = turn_steer.restore_guidance_display_messages(model_visible_messages_from_events(events), events)
    assert [row.get("content") for row in display].count(guidance) == 1
    events = load_conversation_events(tmp_path, session_id)
    changed = [
        event
        for event in events
        if event.event_type == EVENT_TURN_STEER
        and event.payload.get("disposition") == "delivery_changed"
    ]
    assert len(changed) == 1
    assert changed[0].payload["delivery"] == "queue"
    assert changed[0].payload["fromDelivery"] == "guide"

def test_promoted_guide_reports_promoted_state(tmp_path: Path, monkeypatch) -> None:
    from core.chat.conversation_ledger import EVENT_TURN_STARTED, append_conversation_event
    from core.web.services.session import turn_steer

    session_id = "session-guidance-promoted"
    turn_id = "turn-promoted"
    guidance = "promote this guide"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _session_id: None)
    _seed_submittable_sessions(tmp_path, [session_id])
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_STARTED,
        status="running",
        visible_in_model=False,
    )

    class _OpenTurnControl:
        turn_id = "turn-promoted"

        def snapshot(self) -> dict:
            return {
                "turnId": turn_id,
                "releasedToUser": False,
                "stopRequested": False,
                "stopRequestedAt": "",
                "stopReason": "",
            }

    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda _session_id: _OpenTurnControl())
    monkeypatch.setattr(session_service, "_is_session_running", lambda _session_id: True)
    submit.submit_session_guidance(session_id, guidance, mode="safe")
    events = load_conversation_events(tmp_path, session_id)
    steer_id = next(event.payload["steerId"] for event in events if event.event_type == EVENT_TURN_STEER)
    turn_steer.record_promoted(
        session_id,
        steer_id=steer_id,
        turn_id=turn_id,
        delivery="queue",
    )
    events = load_conversation_events(tmp_path, session_id)
    metadata = turn_steer.guidance_metadata_from_events(events)
    guide_ids = [
        event.event_id
        for event in events
        if event.event_type == EVENT_USER_MESSAGE and event.payload.get("content") == guidance
    ]
    assert len(guide_ids) == 1
    row = metadata[guide_ids[0]]
    assert row["guidanceState"] == "promoted"
    assert row["guidanceDelivery"] == "queue"
