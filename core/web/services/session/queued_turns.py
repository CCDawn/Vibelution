"""Server-side queued user turns for one session (Codex thread/queue parity).

Claim scope: persist, edit, remove, project, and drain user turns that a client
accepted while the session still had an active turn.

Queued turns live in the conversation state so they survive reloads and backend
restarts. They carry resolved attachment metadata (never filesystem ``path``) so
the projection can render thumbnails without re-reading the workspace.

Late-bound facade keeps monkeypatches stable.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from core.web.services.session.timebase import parse_timestamp_utc
from .turn_model_parameters import capture_model_parameters
from .accepted_prompt_config import capture_accepted_prompt_config

QUEUED_TURN_STATE_KEY = "queued_turns"
# User-stop queue hold (ZCode full-stop parity): an explicit stop freezes the
# session's queued rows — they survive, stay editable, and never auto-drain
# until the user acts on the session again (new message, queue edit, or
# send-now promote). Machine notices keep enqueueing under a hold and drain
# once it clears. Internal lifecycle stops and send-now itself do not hold.
QUEUED_TURN_HOLD_KEY = "queued_turn_hold"
BRANCH_GENERATION_KEY = "branchGeneration"
MAX_QUEUED_TURNS_PER_SESSION = 20
MAX_RUNTIME_NOTICES_PER_SESSION = 20
# Conservative ceiling on rows merged into ONE model turn for any drain run
# that merges child returns (a mixed run, or a run of subagent returns); it
# keeps interleaved background and child-session results from blowing up a
# single turn's context. Pure ``task_notification`` runs keep the historical
# unbounded behavior (they stay bounded only by the session notice cap).
MAX_NOTICE_BATCH_PER_TURN = 8
DRAINED_TURN_MESSAGE_SOURCE = "queued_turn"
DRAINED_NOTICE_BATCH_SOURCE = "queued_notice_batch"
DRAINED_CONTROL_NOTICE_SOURCE = "queued_turn_control_notice"
KIND_USER = "user"
KIND_TASK_NOTIFICATION = "task_notification"
KIND_SUBAGENT_MESSAGE = "subagent_message"
KIND_CONTROL_NOTICE = "control_notice"
RUNTIME_NOTICE_KINDS = frozenset({KIND_TASK_NOTIFICATION, KIND_SUBAGENT_MESSAGE})
# Machine-queued rows that carry branchGeneration fencing and share the
# session notice cap. Control notices additionally drain journal-only: they
# record a user decision without starting a model turn.
MACHINE_NOTICE_KINDS = RUNTIME_NOTICE_KINDS | {KIND_CONTROL_NOTICE}

# A claim normally settles within seconds: the submit either accepts the turn,
# keeps the row queued on a busy race, or fails it into "blocked". Only a
# process crash between claim and settle leaves a row in "starting" forever,
# and selection only takes "queued" rows, so such a row would never drain
# again. Ten minutes is far above any legitimate claim->settle window, so a
# reset at that age cannot race a live claim, while the zombie row is
# recovered on the next drain instead of blocking the queue permanently.
STARTING_CLAIM_STALE_SECONDS = 600
STARTING_RETRY_TIMER_MARGIN_SECONDS = 0.1

_DRAIN_LOCK = threading.Lock()
_DRAINING_SESSIONS: set[str] = set()
_STARTING_RETRY_LOCK = threading.Lock()
_PENDING_STARTING_RETRIES: dict[str, tuple[str, threading.Timer]] = {}

# Self-continuation guard: a drain that finishes one unit while rows remain
# may schedule the next drain itself (turn settlement only covers units that
# opened a model turn). The rolling per-session window bounds any pathological
# repeat — e.g. a row that keeps bouncing off a busy race — after which the
# next drain waits for a natural trigger (enqueue, edit, settle, stale retry).
_DRAIN_CONTINUATION_LOCK = threading.Lock()
_DRAIN_SELF_CONTINUATIONS: dict[str, tuple[float, int]] = {}
MAX_DRAIN_SELF_CONTINUATIONS_PER_WINDOW = 16
DRAIN_SELF_CONTINUATION_WINDOW_SECONDS = 60.0


def _service():
    from core.web.services import session_service

    return session_service


def _new_queued_turn_id() -> str:
    return f"queued-{uuid.uuid4().hex[:12]}"


def _normalize_queued_attachments(items: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in list(items or []):
        if not isinstance(item, dict):
            continue
        artifact_id = str(item.get("artifactId") or "").strip()
        if not artifact_id:
            continue
        row = {key: value for key, value in item.items() if key != "path"}
        row["artifactId"] = artifact_id
        rows.append(row)
    return rows


def _normalize_queued_references(items: Any) -> list[dict[str, Any]]:
    return [dict(item) for item in list(items or []) if isinstance(item, dict)]


def _row_kind(item: dict[str, Any]) -> str:
    kind = str(item.get("kind") or KIND_USER).strip() or KIND_USER
    if kind in MACHINE_NOTICE_KINDS or kind == KIND_USER:
        return kind
    return KIND_USER


def _row_generation(item: dict[str, Any]) -> int | None:
    if "branchGeneration" not in item or item.get("branchGeneration") in (None, ""):
        return None
    try:
        return max(0, int(item.get("branchGeneration")))
    except (TypeError, ValueError):
        return None


def branch_generation_from_conversation(conversation: dict[str, Any] | None) -> int:
    """Current rewind generation stored on the conversation, or 0."""

    if not isinstance(conversation, dict):
        return 0
    try:
        return max(0, int(conversation.get(BRANCH_GENERATION_KEY) or 0))
    except (TypeError, ValueError):
        return 0


def _notice_is_stale(row: dict[str, Any], current_generation: int) -> bool:
    if _row_kind(row) not in MACHINE_NOTICE_KINDS:
        return False
    generation = _row_generation(row)
    return generation is not None and generation != current_generation


def session_queued_turn_rows(conversation: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Normalized queued-turn rows for one conversation, in queue order."""

    if not isinstance(conversation, dict):
        return []
    raw = conversation.get(QUEUED_TURN_STATE_KEY)
    if not isinstance(raw, list):
        return []
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        queued_turn_id = str(item.get("id") or "").strip()
        if not queued_turn_id:
            continue
        row = {key: value for key, value in item.items() if key != "path"}
        row["id"] = queued_turn_id
        row["position"] = index + 1
        row["kind"] = _row_kind(item)
        row["status"] = str(item.get("status") or "queued").strip() or "queued"
        row["content"] = str(item.get("content") or "")
        row["attachments"] = _normalize_queued_attachments(item.get("attachments"))
        row["references"] = _normalize_queued_references(item.get("references"))
        row["modelSelection"] = (
            dict(item.get("modelSelection"))
            if isinstance(item.get("modelSelection"), dict) and item.get("modelSelection")
            else None
        )
        generation = _row_generation(item)
        if generation is None:
            row.pop("branchGeneration", None)
        else:
            row["branchGeneration"] = generation
        rows.append(row)
    return rows


def list_session_queued_turns(session_id: str) -> list[dict[str, Any]]:
    """Read-only projection helper: queued turns of one session."""

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return []
    conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
    return session_queued_turn_rows(conversation)


def _write_queued_turn_rows(
    s: Any,
    session_id: str,
    conversation: dict[str, Any],
    rows: list[dict[str, Any]],
) -> None:
    if rows:
        conversation[QUEUED_TURN_STATE_KEY] = rows
    else:
        conversation.pop(QUEUED_TURN_STATE_KEY, None)
    conversation["updated_at"] = s._now_timestamp()
    s.save_session_chat_state(s.PROJECT_ROOT, session_id, conversation)


def _session_queue_hold(conversation: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(conversation, dict):
        return None
    hold = conversation.get(QUEUED_TURN_HOLD_KEY)
    return hold if isinstance(hold, dict) and hold else None


def session_queue_hold_active(session_id: str) -> bool:
    """True while an explicit user stop holds this session's queue."""

    s = _service()
    normalized = str(session_id or "").strip()
    if not normalized:
        return False
    conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized)
    return _session_queue_hold(conversation) is not None


def session_queue_hold_marker(conversation: dict[str, Any] | None) -> dict[str, Any] | None:
    """Read-only projection helper: the active ``queued_turn_hold`` marker.

    Detail projections read the conversation dict they already hold instead of
    reloading state. The marker is {reason, turnId, heldAt} while an explicit
    user stop freezes the session's queued rows, else None.
    """

    return _session_queue_hold(conversation)


def set_session_queue_hold(session_id: str, *, turn_id: str, reason: str = "user_stop") -> None:
    """Freeze the session's queued rows after an explicit user stop."""

    s = _service()
    normalized = str(session_id or "").strip()
    if not normalized:
        return
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized)
        if conversation is None:
            return
        conversation[QUEUED_TURN_HOLD_KEY] = {
            "reason": str(reason or "").strip(),
            "turnId": str(turn_id or "").strip(),
            "heldAt": s._now_timestamp(),
        }
        conversation["updated_at"] = s._now_timestamp()
        s.save_session_chat_state(s.PROJECT_ROOT, normalized, conversation)


def clear_session_queue_hold_in_conversation(conversation: dict[str, Any], s: Any) -> bool:
    """Drop the hold marker inside a caller-owned locked state write.

    Returns True when a hold was present; the caller's own save (e.g.
    ``_write_queued_turn_rows``) persists the removal.
    """

    if _session_queue_hold(conversation) is None:
        return False
    conversation.pop(QUEUED_TURN_HOLD_KEY, None)
    conversation["updated_at"] = s._now_timestamp()
    return True


def enqueue_session_queued_turn(
    session_id: str,
    *,
    content: str,
    attachments: list[dict[str, Any]],
    references: list[dict[str, Any]],
    mental_model_enabled: bool | None,
    runtime_status_enabled: bool | None,
    turn_mode: str,
    write_intent: bool | None,
    client_submission_id: str,
    client_submission_fingerprint: str = "",
    client_submission_fingerprint_base: str = "",
    model_selection: dict[str, Any] | None = None,
    model_parameters: dict[str, Any] | None = None,
    lang: str = "",
    steer_id: str = "",
    retarget_from_turn_id: str = "",
) -> dict[str, Any]:
    """Append one validated user turn to the session queue (idempotent per submission id)."""

    s = _service()
    lang = str(lang or "").strip() or s.get_web_language()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        raise s.SessionNotFoundError(
            s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
        )
    normalized_client_submission_id = str(client_submission_id or "").strip()
    requested_steer_id = str(steer_id or "").strip()
    created = False
    with s._session_submit_admit_lock(normalized_session_id), s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if conversation is None:
            raise s.SessionNotFoundError(
                s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
            )
        s._ensure_session_mutable(normalized_session_id, conversation=conversation)
        rows = session_queued_turn_rows(conversation)
        if normalized_client_submission_id:
            for row in rows:
                if str(row.get("clientSubmissionId") or "").strip() == normalized_client_submission_id:
                    expected_fingerprint = str(client_submission_fingerprint or "").strip()
                    stored_fingerprint = str(row.get("clientSubmissionFingerprint") or "").strip()
                    if expected_fingerprint and expected_fingerprint != stored_fingerprint:
                        raise s.SessionValidationError(
                            s.text_for(
                                lang,
                                zh="此提交标识已用于不同内容，请使用新的提交标识重试。",
                                en="This submission id was already used for different content. Retry with a new submission id.",
                            )
                        )
                    return row
        if requested_steer_id:
            for row in rows:
                if str(row.get("id") or "").strip() == requested_steer_id:
                    return row
        user_count = sum(1 for row in rows if _row_kind(row) == KIND_USER)
        if user_count >= MAX_QUEUED_TURNS_PER_SESSION:
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh=f"排队消息最多 {MAX_QUEUED_TURNS_PER_SESSION} 条，请等前面的消息发出后再添加。",
                    en=f"At most {MAX_QUEUED_TURNS_PER_SESSION} messages can wait in the queue; wait for the earlier ones to send.",
                )
            )
        row = {
            "id": requested_steer_id or _new_queued_turn_id(),
            "kind": KIND_USER,
            "clientSubmissionId": normalized_client_submission_id,
            "content": str(content or ""),
            "attachments": _normalize_queued_attachments(attachments),
            "references": _normalize_queued_references(references),
            "mentalModelEnabled": mental_model_enabled,
            "runtimeStatusEnabled": runtime_status_enabled,
            "turnMode": str(turn_mode or ""),
            "writeIntent": write_intent,
            # Per-turn model override rides the queue row so a turn submitted
            # while busy still runs on the model the user pinned for it.
            "modelSelection": (
                {key: value for key, value in dict(model_selection).items() if value}
                if isinstance(model_selection, dict) and model_selection
                else None
            ),
            "modelParameters": dict(model_parameters) if model_parameters else capture_model_parameters(s, conversation),
            "clientSubmissionFingerprint": str(client_submission_fingerprint or "").strip(),
            "clientSubmissionFingerprintBase": str(client_submission_fingerprint_base or "").strip(),
            "status": "queued",
            "createdAt": s._now_timestamp(),
            "updatedAt": s._now_timestamp(),
        }
        prompt_reference = capture_accepted_prompt_config(
            s, normalized_session_id, conversation,
            submission_id=normalized_client_submission_id or row["id"],
        )
        if prompt_reference is not None:
            row["acceptedPromptConfig"] = prompt_reference
        # Sending a new message is an explicit user action: it resumes a queue
        # an earlier stop froze. Machine notices enqueue elsewhere and must
        # not lift the hold on their own.
        clear_session_queue_hold_in_conversation(conversation, s)
        _write_queued_turn_rows(s, normalized_session_id, conversation, [*rows, row])
        created = True
    if created and _row_kind(row) == KIND_USER:
        # Queue storage owns delivery. Publish the change only after the row
        # exists and before scheduling a worker that could promote it.
        _record_queued_turn_steer_admission(s, normalized_session_id, row, retarget_from_turn_id)
        # waitsForPerson pendingQuestion one-time consumption: an accepted
        # queued person message counts as the person answering. Consumption
        # happens on arrival, not on drain — drained rows journal under the
        # machine-shaped "queued_turn" source, so the submit-side raw hook
        # can never see them. Idempotent and best-effort; the rail's kill
        # switch skips the hook entirely.
        from core.web.services.session.managed_continuation import waits_for_person_rail_enabled
        from . import pending_question

        if waits_for_person_rail_enabled():
            try:
                pending_question.consume_session_pending_question(normalized_session_id)
            except Exception:  # noqa: BLE001 - consumption must never fail the enqueue
                pass
    s._publish_session_detail_snapshot(normalized_session_id)
    s._schedule_session_queued_turn_drain(normalized_session_id)
    row["position"] = len(rows) + 1
    return row


def _record_queued_turn_steer_admission(
    s: Any, session_id: str, row: dict[str, Any], retarget_from_turn_id: str = "",
) -> None:
    """Journal the queue admission. A journal failure leaves the row in place."""

    from . import turn_steer

    target_turn_id = ""
    try:
        controller = s._get_session_turn_control(session_id)
        if controller is not None:
            target_turn_id = str(getattr(controller, "turn_id", "") or "").strip()
    except Exception:
        target_turn_id = ""
    try:
        if retarget_from_turn_id:
            turn_steer.record_delivery_changed(
                session_id, steer_id=row["id"], turn_id=retarget_from_turn_id,
                target_turn_id=retarget_from_turn_id, content=str(row.get("content") or ""),
            )
            return
        turn_steer.record_admitted(
            session_id,
            steer_id=str(row.get("id") or "").strip(),
            delivery=turn_steer.DELIVERY_QUEUE,
            turn_id=target_turn_id or str(row.get("id") or "").strip(),
            target_turn_id=target_turn_id,
            content=str(row.get("content") or ""),
        )
    except Exception as exc:
        try:
            s.record_runtime_scene_event(
                "conversation",
                "turn_steer_admission_failed",
                "conversation.turn_steer.admission_failed",
                level="warning",
                outcome="failed",
                message="The queued turn was stored, but its admission event was not.",
                fields={
                    "sessionId": session_id,
                    "steerId": str(row.get("id") or "").strip(),
                    "errorType": type(exc).__name__,
                },
            )
        except Exception:
            pass


def _clear_send_now_flag(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key != "sendNow"}


def update_session_queued_turn(
    session_id: str,
    queued_turn_id: str,
    *,
    content: str | None = None,
    position: int | None = None,
    status: str | None = None,
    lang: str = "",
) -> list[dict[str, Any]]:
    """Edit one queued turn (text, queue position, and/or pause state) without starting it.

    ``status`` toggles one row between "queued" and "paused". Pausing requires a
    "queued" row (a "blocked" row must go through the edit-retry path, and a
    "starting" row is being sent). Resuming is only valid for a "paused" row and
    re-queues it at the tail, so a resumed message cannot jump ahead of items
    that were enqueued or steered while it was held.
    """

    s = _service()
    lang = str(lang or "").strip() or s.get_web_language()
    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(queued_turn_id or "").strip()
    if not normalized_session_id or not normalized_turn_id:
        raise s.SessionValidationError(
            s.text_for(lang, zh="请选择要修改的排队消息。", en="Choose a queued message to update.")
        )
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if conversation is None:
            raise s.SessionNotFoundError(
                s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
            )
        s._ensure_session_mutable(normalized_session_id, conversation=conversation)
        rows = session_queued_turn_rows(conversation)
        index = next((i for i, row in enumerate(rows) if row["id"] == normalized_turn_id), -1)
        if index < 0:
            raise s.SessionValidationError(
                s.text_for(lang, zh="该排队消息已不在队列中。", en="That queued message is no longer in the queue.")
            )
        row = rows[index]
        if _row_kind(row) != KIND_USER:
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh="这条是系统回传，不能编辑或暂停；可以撤回。",
                    en="This queued item is a system return and cannot be edited or paused; you can withdraw it.",
                )
            )
        if row["status"] == "starting":
            # claim→submit 窗口内 submit 消费的是 claim 时的快照，此时编辑会被
            # 静默丢弃（用户以为改成功了）；明确拒绝。crash 遗留的 stale
            # starting 行由 _reset_stale_starting_rows 恢复为可编辑。
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh="该排队消息正在发送，暂不能编辑；请等它发出后再发修改版。",
                    en="That queued message is being sent and cannot be edited; wait for it to go out, then send a corrected version.",
                )
            )
        requested_status = str(status or "").strip().lower() or None
        if requested_status is not None and requested_status not in ("queued", "paused"):
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh="排队消息只能暂停或恢复。",
                    en="A queued message can only be paused or resumed.",
                )
            )
        current_status = str(row.get("status") or "queued")
        recapture_prompt = content is not None
        if requested_status == "paused" and current_status != "queued":
            # A "blocked" row must go through the edit-retry path; a "starting"
            # row was already rejected above.
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh="发送失败的排队消息不能暂停；编辑后会自动重试。",
                    en="A failed queued message cannot be paused; edit it to retry.",
                )
            )
        if requested_status == "queued" and current_status != "paused":
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh="该排队消息没有暂停，无需恢复。",
                    en="That queued message is not paused.",
                )
            )
        if current_status == "blocked" and requested_status is None:
            from . import submit

            dispatch_id = str(row.get("dispatchClientSubmissionId") or row.get("clientSubmissionId") or "").strip()
            retry_state = submit._queued_submission_retry_state(
                s, session_id=normalized_session_id, client_submission_id=dispatch_id,
            )
            if retry_state == "unknown":
                raise s.SessionValidationError(s.text_for(
                    lang,
                    zh="无法确认上次发送已经失败，请先查看该轮状态；为避免重复发送，暂不能重试。",
                    en="The previous submission is not confirmed failed. Check its turn status before retrying to avoid duplicate sends.",
                ))
            if retry_state == "failed":
                row["dispatchClientSubmissionId"] = f"queue-retry-{uuid.uuid4().hex}"
                row["modelParameters"] = capture_model_parameters(s, conversation)
                recapture_prompt = True
        if content is not None:
            next_content = str(content or "").strip()
            if not next_content and not row["attachments"]:
                raise s.SessionValidationError(
                    s.text_for(
                        lang,
                        zh="排队消息不能改成空内容，请保留文字或图片。",
                        en="A queued message cannot become empty; keep text or an image.",
                    )
                )
            row["content"] = str(content or "")
            fingerprint_base = str(row.get("clientSubmissionFingerprintBase") or "").strip()
            if fingerprint_base:
                from . import submit

                row["dispatchClientSubmissionFingerprint"] = submit._session_submission_fingerprint_from_base(
                    row["content"],
                    fingerprint_base,
                )
        if recapture_prompt:
            prompt_reference = capture_accepted_prompt_config(
                s, normalized_session_id, conversation,
                submission_id=str(row.get("dispatchClientSubmissionId") or row.get("clientSubmissionId") or row["id"]),
            )
            if prompt_reference is not None:
                row["acceptedPromptConfig"] = prompt_reference
        if requested_status == "paused":
            row["status"] = "paused"
            # A paused row never drains, so a pending send-now pin is stale.
            row = _clear_send_now_flag(row)
        elif requested_status == "queued":
            row["status"] = "queued"
        elif current_status != "paused":
            # Editing a blocked turn is an explicit retry: it becomes drainable
            # again. Editing a paused turn keeps it paused.
            row["status"] = "queued"
        row["lastError"] = ""
        row["updatedAt"] = s._now_timestamp()
        rows[index] = row
        if requested_status == "queued":
            # Resume re-queues at the tail; an explicit position never rides
            # along with a status flip.
            if index != len(rows) - 1:
                rows.pop(index)
                rows.append(row)
        elif position is not None:
            target = max(0, min(len(rows) - 1, int(position) - 1))
            if target != index:
                # An explicit reorder supersedes a pending send-now pin.
                row = _clear_send_now_flag(row)
                rows.pop(index)
                rows.insert(target, row)
        # Any explicit queue edit resumes a queue an earlier stop froze.
        clear_session_queue_hold_in_conversation(conversation, s)
        _write_queued_turn_rows(s, normalized_session_id, conversation, rows)
        normalized_rows = session_queued_turn_rows(conversation)
    s._publish_session_detail_snapshot(normalized_session_id)
    s._schedule_session_queued_turn_drain(normalized_session_id)
    return normalized_rows


def remove_session_queued_turn(
    session_id: str,
    queued_turn_id: str,
    *,
    lang: str = "",
) -> list[dict[str, Any]]:
    """Withdraw one queued turn."""

    s = _service()
    lang = str(lang or "").strip() or s.get_web_language()
    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(queued_turn_id or "").strip()
    if not normalized_session_id or not normalized_turn_id:
        raise s.SessionValidationError(
            s.text_for(lang, zh="请选择要撤回的排队消息。", en="Choose a queued message to withdraw.")
        )
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if conversation is None:
            raise s.SessionNotFoundError(
                s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
            )
        s._ensure_session_mutable(normalized_session_id, conversation=conversation)
        rows = session_queued_turn_rows(conversation)
        remaining = [row for row in rows if row["id"] != normalized_turn_id]
        if len(remaining) == len(rows):
            raise s.SessionValidationError(
                s.text_for(lang, zh="该排队消息已不在队列中。", en="That queued message is no longer in the queue.")
            )
        if any(row["id"] == normalized_turn_id and row["status"] == "starting" for row in rows):
            raise s.SessionBusyError(
                s.text_for(lang, zh="该消息正在发送，请稍后再试。", en="That message is starting; try again shortly.")
            )
        _write_queued_turn_rows(s, normalized_session_id, conversation, remaining)
        normalized_rows = session_queued_turn_rows(conversation)
    s._publish_session_detail_snapshot(normalized_session_id)
    s._schedule_session_queued_turn_drain(normalized_session_id)
    return normalized_rows


def cancel_session_queued_turn(
    session_id: str,
    queue_id: str,
    *,
    expected_state_revision: int,
    expected_metadata: dict[str, Any],
) -> dict[str, Any]:
    """Withdraw exactly one observed pre-Turn item without resuming its queue.

    Management callers supply the native metadata fact, never model-provided
    expectations. Existing UI removal keeps its historical projection/drain.
    """
    from core.chat.conversation_store.repository import (
        ChatStateRevisionConflictError,
        SessionQueueControlConflictError,
    )
    from core.ui import chat_state
    from . import directory_runtime

    s = _service()
    with s._CHAT_STATE_LOCK:
        pin = directory_runtime.pin_open_directory_store(s.PROJECT_ROOT)
        if pin is None:
            raise s.SessionBusyError("Session queue store is unavailable.")
        # Reuse native mutability checks; only this Session may be hydrated.
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, session_id)
        s._ensure_session_mutable(session_id, conversation=conversation)
        if not directory_runtime.directory_store_pin_is_current(pin):
            raise s.SessionBusyError("Session queue store changed.")
        try:
            result = pin.store.repository.cancel_session_queued_turn_metadata(
                session_id=session_id, queue_id=queue_id,
                expected_state_revision=expected_state_revision,
                expected_metadata=expected_metadata, updated_at=s._now_timestamp(),
            # A Future timeout does not cancel a queued writer mutation. Keep
            # the CHAT lock until commit/rejection and cache invalidation, so
            # another read/save cannot resurrect a subsequently deleted row.
            ).result()
        except (ChatStateRevisionConflictError, SessionQueueControlConflictError) as exc:
            raise s.SessionBusyError(str(exc)) from exc
        # Same cache epoch and catalog notification as save_session_chat_state;
        # subsequent locked load/mutate/save cannot resurrect the removed row.
        chat_state._bump_chat_state_write_epoch()
        chat_state.notify_session_catalog_dirty(
            s.PROJECT_ROOT, session_id, f"state:{result['stateRevision']}",
        )
        return result


def _rollback_send_now_promotion(
    s: Any,
    session_id: str,
    queued_turn_id: str,
    *,
    original_index: int,
) -> None:
    """Best-effort undo of a send-now promotion (row back to its old slot).

    The caller is about to surface the stop failure anyway, so rollback errors
    are swallowed: the row stays pinned at the head, which the next successful
    drain still resolves in queue order.
    """

    if original_index < 0:
        return
    try:
        with s._CHAT_STATE_LOCK:
            conversation = s.load_session_chat_state(s.PROJECT_ROOT, session_id)
            if conversation is None:
                return
            rows = session_queued_turn_rows(conversation)
            index = next((i for i, row in enumerate(rows) if row["id"] == queued_turn_id), -1)
            if index < 0 or not rows[index].get("sendNow"):
                return
            restored = _clear_send_now_flag(rows.pop(index))
            restored["updatedAt"] = s._now_timestamp()
            rows.insert(min(max(0, original_index), len(rows)), restored)
            _write_queued_turn_rows(s, session_id, conversation, rows)
    except Exception:  # noqa: BLE001 - rollback is best effort
        return
    s._publish_session_detail_snapshot(session_id)


def send_now_session_queued_turn(
    session_id: str,
    queued_turn_id: str,
    *,
    expected_turn_id: str = "",
    lang: str = "",
    _skip_stop: bool = False,
) -> dict[str, Any]:
    """Promote one queued user turn to the head and stop the running turn.

    Codex ``sendQueuedNow`` parity: the promoted row keeps its persisted queue
    entry (status stays ``queued``) so a crash between promotion and submission
    cannot drop the message, and the existing drain claims the head row first
    once the stop settles. Promotion never touches the scheduler queue, so the
    stop path's own cancel of the active turn cannot drop it. A failed or
    identity-rejected stop rolls the row back to its original slot. Repeating
    the call for the already promoted row is a no-op.

    The assistant's observed-idle adapter may skip stop after proving idle
    under admission and holding that lock through this call. This preserves
    scheduler-deferred proactive entries, which an idle wildcard stop cancels.
    """

    s = _service()
    lang = str(lang or "").strip() or s.get_web_language()
    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(queued_turn_id or "").strip()
    if not normalized_session_id or not normalized_turn_id:
        raise s.SessionValidationError(
            s.text_for(lang, zh="请选择要立即发送的排队消息。", en="Choose a queued message to send now.")
        )
    original_index = -1
    promoted = False
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if conversation is None:
            raise s.SessionNotFoundError(
                s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
            )
        s._ensure_session_mutable(normalized_session_id, conversation=conversation)
        rows = session_queued_turn_rows(conversation)
        index = next((i for i, row in enumerate(rows) if row["id"] == normalized_turn_id), -1)
        if index < 0:
            raise s.SessionValidationError(
                s.text_for(lang, zh="该排队消息已不在队列中。", en="That queued message is no longer in the queue.")
            )
        row = rows[index]
        if _row_kind(row) != KIND_USER:
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh="这条是系统回传，不能立即发送；它会随队列自动处理。",
                    en="This queued item is a system return and cannot be sent now; the queue handles it automatically.",
                )
            )
        if row["status"] == "starting":
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh="该排队消息正在发送，无需立即发送。",
                    en="That queued message is already being sent.",
                )
            )
        if row["status"] == "paused":
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh="该排队消息已暂停；恢复后再立即发送。",
                    en="That queued message is paused; resume it before sending now.",
                )
            )
        if row["status"] != "queued":
            raise s.SessionValidationError(
                s.text_for(
                    lang,
                    zh="发送失败的排队消息不能立即发送；编辑后会自动重试。",
                    en="A failed queued message cannot be sent now; edit it to retry.",
                )
            )
        if row.get("sendNow"):
            # Idempotent: an earlier call already promoted this row and asked
            # for the stop; repeating must not re-stop or re-pin another row.
            return {"queuedTurns": rows, "stopRequested": False}
        original_index = index
        promoted_row = {**_clear_send_now_flag(row), "sendNow": True, "updatedAt": s._now_timestamp()}
        # Only one row may carry the pin: promoting a new row releases the
        # previous one back to plain queue order (it keeps its current slot).
        rows = [_clear_send_now_flag(pinned) if pinned.get("sendNow") else pinned for pinned in rows]
        rows.pop(index)
        rows.insert(0, promoted_row)
        # Send-now explicitly wants the head row to run after the stop, so it
        # also resumes a queue an earlier stop froze.
        clear_session_queue_hold_in_conversation(conversation, s)
        _write_queued_turn_rows(s, normalized_session_id, conversation, rows)
        promoted = True
        normalized_rows = session_queued_turn_rows(conversation)
    if promoted:
        s._publish_session_detail_snapshot(normalized_session_id)
        try:
            if not _skip_stop:
                s.request_stop_session_turn(
                    normalized_session_id,
                    expected_turn_id=str(expected_turn_id or "").strip(),
                    fast_ack=True,
                )
        except Exception:
            _rollback_send_now_promotion(
                s,
                normalized_session_id,
                normalized_turn_id,
                original_index=original_index,
            )
            raise
        # Safety net for the already-idle race: if the running turn settled
        # between promotion and stop, nothing else schedules the drain that
        # submits the head row. While still stopping this claim is a no-op.
        s._schedule_session_queued_turn_drain(normalized_session_id)
    return {"queuedTurns": normalized_rows, "stopRequested": promoted}


def session_branch_generation(session_id: str) -> int:
    """Read the session's current rewind generation. Missing sessions are 0."""

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return 0
    conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
    return branch_generation_from_conversation(conversation)


def advance_session_branch_generation(session_id: str, *, publish: bool = True) -> int:
    """Move the session to the next rewind generation and drop stale notices.

    User-authored queued turns stay. Background-task, child-session, and
    control notices stamped with an older generation are removed, including
    ones that arrive after the rewind. Callers that already publish a session
    snapshot pass ``publish=False`` so a later failure does not emit an extra
    snapshot.
    """

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return 0
    generation = 0
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if conversation is None:
            return 0
        generation = branch_generation_from_conversation(conversation) + 1
        conversation[BRANCH_GENERATION_KEY] = generation
        rows = [
            row
            for row in session_queued_turn_rows(conversation)
            if not _notice_is_stale(row, generation)
        ]
        _write_queued_turn_rows(s, normalized_session_id, conversation, rows)
    if publish:
        s._publish_session_detail_snapshot(normalized_session_id)
    return generation


def enqueue_session_runtime_notice(
    session_id: str,
    *,
    kind: str,
    content: str,
    source_id: str,
    branch_generation: int | None = None,
    task_id: str = "",
    tool_name: str = "",
    child_session_id: str = "",
    lang: str = "",
) -> dict[str, Any]:
    """Append one background or child-session notice to the session queue.

    ``branch_generation`` is the generation captured when the work started.
    A mismatch with the session's current generation drops the notice instead
    of queueing it. The same ``source_id`` is idempotent.
    """

    s = _service()
    lang = str(lang or "").strip() or s.get_web_language()
    normalized_session_id = str(session_id or "").strip()
    normalized_kind = str(kind or "").strip()
    normalized_source_id = str(source_id or "").strip()
    text = str(content or "").strip()
    if normalized_kind not in RUNTIME_NOTICE_KINDS:
        raise s.SessionValidationError(
            s.text_for(lang, zh="未知的系统回传类型。", en="Unknown system return kind.")
        )
    if not normalized_session_id:
        raise s.SessionNotFoundError(
            s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
        )
    if not normalized_source_id or not text:
        raise s.SessionValidationError(
            s.text_for(lang, zh="系统回传缺少内容或来源。", en="A system return needs text and a source id.")
        )
    stamped_generation: int | None
    if branch_generation is None:
        stamped_generation = None
    else:
        try:
            stamped_generation = max(0, int(branch_generation))
        except (TypeError, ValueError):
            stamped_generation = None
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if conversation is None:
            raise s.SessionNotFoundError(
                s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
            )
        s._ensure_session_mutable(normalized_session_id, conversation=conversation)
        current_generation = branch_generation_from_conversation(conversation)
        if stamped_generation is not None and stamped_generation != current_generation:
            return {
                "id": "",
                "kind": normalized_kind,
                "status": "dropped",
                "dropped": "stale_branch",
                "sourceId": normalized_source_id,
                "branchGeneration": current_generation,
            }
        rows = session_queued_turn_rows(conversation)
        for row in rows:
            if str(row.get("sourceId") or "").strip() == normalized_source_id:
                return row
        notice_count = sum(1 for row in rows if _row_kind(row) in MACHINE_NOTICE_KINDS)
        if notice_count >= MAX_RUNTIME_NOTICES_PER_SESSION:
            return {
                "id": "",
                "kind": normalized_kind,
                "status": "dropped",
                "dropped": "queue_full",
                "sourceId": normalized_source_id,
                "branchGeneration": current_generation,
            }
        row = {
            "id": _new_queued_turn_id(),
            "kind": normalized_kind,
            "sourceId": normalized_source_id,
            "content": text,
            "attachments": [],
            "references": [],
            "status": "queued",
            "branchGeneration": current_generation if stamped_generation is None else stamped_generation,
            "taskId": str(task_id or "").strip(),
            "toolName": str(tool_name or "").strip(),
            "childSessionId": str(child_session_id or "").strip(),
            "createdAt": s._now_timestamp(),
            "updatedAt": s._now_timestamp(),
        }
        # waitsForPerson held marker (batch 4): a machine notice admitted while
        # the session holds its floor for a person is stamped at admission and
        # kept — never dropped, never duplicated (sourceId idempotency already
        # guards replays). The drain gate stays the enforcing second barrier;
        # the marker only makes the held state auditable on the row, mirroring
        # the queued_turn_hold shape, under the same chat-state lock.
        from core.web.services.session.managed_continuation import (
            session_waits_for_person,
            waits_for_person_rail_enabled,
        )

        if (
            waits_for_person_rail_enabled()
            and not s._is_session_running(normalized_session_id)
            and session_waits_for_person(s, normalized_session_id, conversation=conversation)
        ):
            row["held"] = {"reason": "waiting_for_person", "heldAt": s._now_timestamp()}
        _write_queued_turn_rows(s, normalized_session_id, conversation, [*rows, row])
    s._publish_session_detail_snapshot(normalized_session_id)
    s._schedule_session_queued_turn_drain(normalized_session_id)
    row["position"] = len(rows) + 1
    return row


def _session_task_return_source_id(task_id: str, turn_id: str) -> str:
    return f"session-task-return:{str(task_id or '').strip()}:{str(turn_id or '').strip()}"


def enqueue_session_task_result(
    session_id: str,
    *,
    task_id: str,
    turn_id: str,
    content: str,
    branch_generation: int | None = None,
    lang: str = "",
) -> dict[str, Any]:
    """Queue one ordinary dispatch-task result onto its source session.

    This shares the existing runtime-notice queue, cap, drain path and branch
    fencing.  The per-task/per-turn source id keeps duplicate settle callbacks
    idempotent without changing the legacy child-session return receipts.
    """

    normalized_task_id = str(task_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    return enqueue_session_runtime_notice(
        session_id,
        kind=KIND_TASK_NOTIFICATION,
        content=content,
        source_id=_session_task_return_source_id(normalized_task_id, normalized_turn_id),
        branch_generation=branch_generation,
        task_id=normalized_task_id,
        lang=lang,
    )


def consume_session_task_result(session_id: str, *, task_id: str, turn_id: str) -> bool:
    """Drop an accepted task return only while it is still waiting to start."""

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    normalized_task_id = str(task_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    if not normalized_session_id or not normalized_task_id or not normalized_turn_id:
        return False
    source_id = _session_task_return_source_id(normalized_task_id, normalized_turn_id)
    removed = False
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if conversation is None:
            return False
        rows = session_queued_turn_rows(conversation)
        remaining = [
            row for row in rows
            if not (
                row["status"] == "queued"
                and row["kind"] == KIND_TASK_NOTIFICATION
                and str(row.get("sourceId") or "").strip() == source_id
            )
        ]
        if len(remaining) != len(rows):
            _write_queued_turn_rows(s, normalized_session_id, conversation, remaining)
            removed = True
    if removed:
        s._publish_session_detail_snapshot(normalized_session_id)
    return removed


def _sealed_child_return_drop(child_session_id: str, turn_id: str) -> dict[str, Any] | None:
    """Drop a child return whose notifications were sealed, without waking the parent.

    The seal is written by the cascade stop when the owning parent turn was
    explicitly cancelled. A return arriving afterwards goes through the same
    dropped shape as the stale-branch channel (``dropped=sealed``) and never
    touches the parent queue, so a settled turn is not woken. Registry
    unavailability fails open (behave as unsealed), mirroring the fencing
    philosophy: the drop decision needs a readable ledger.
    """

    try:
        from .. import runtime_task_registry as runtime_tasks

        store = runtime_tasks.default_store()
        if not store.is_notification_sealed(child_session_id):
            return None
    except Exception:
        return None
    dropped_at = datetime.now(timezone.utc).isoformat()
    try:
        store.update_task(
            child_session_id,
            lambda state: {
                **state,
                "lastNotificationDrop": {
                    "dropped": "sealed",
                    "at": dropped_at,
                    "turnId": str(turn_id or "").strip(),
                },
            },
        )
        store.mark_task_terminal(
            child_session_id,
            status="canceled",
            reason="notification_sealed",
        )
    except Exception:
        pass
    return {
        "id": "",
        "kind": KIND_SUBAGENT_MESSAGE,
        "status": "dropped",
        "dropped": "sealed",
        "sourceId": f"child-return:{child_session_id}:{turn_id}",
        "childSessionId": child_session_id,
    }


def enqueue_session_control_notice(
    session_id: str,
    *,
    content: str,
    source_id: str,
    branch_generation: int | None = None,
    lang: str = "",
) -> dict[str, Any]:
    """Queue one control-only user decision row (journal-only on drain).

    GUI actions that resolve while a turn is busy (for example a direct start
    recorded from a panel) append a ``control_notice`` row instead of sending
    a message. The row keeps queue order and, on drain, only appends a
    ``user_message`` journal event with ``visible_in_model`` disabled: the
    decision stays audit-visible in the session journal but never enters
    model prompt history and never starts a model turn. Generation fencing
    and the session notice cap match runtime notices, so a rewind drops a
    control notice recorded against an older branch.
    """

    s = _service()
    lang = str(lang or "").strip() or s.get_web_language()
    normalized_session_id = str(session_id or "").strip()
    normalized_source_id = str(source_id or "").strip()
    text = str(content or "").strip()
    if not normalized_session_id:
        raise s.SessionNotFoundError(
            s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
        )
    if not normalized_source_id or not text:
        raise s.SessionValidationError(
            s.text_for(lang, zh="控制记录缺少内容或来源。", en="A control notice needs text and a source id.")
        )
    stamped_generation: int | None
    if branch_generation is None:
        stamped_generation = None
    else:
        try:
            stamped_generation = max(0, int(branch_generation))
        except (TypeError, ValueError):
            stamped_generation = None
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if conversation is None:
            raise s.SessionNotFoundError(
                s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
            )
        s._ensure_session_mutable(normalized_session_id, conversation=conversation)
        current_generation = branch_generation_from_conversation(conversation)
        if stamped_generation is not None and stamped_generation != current_generation:
            return {
                "id": "",
                "kind": KIND_CONTROL_NOTICE,
                "status": "dropped",
                "dropped": "stale_branch",
                "sourceId": normalized_source_id,
                "branchGeneration": current_generation,
            }
        rows = session_queued_turn_rows(conversation)
        for row in rows:
            if str(row.get("sourceId") or "").strip() == normalized_source_id:
                return row
        notice_count = sum(1 for row in rows if _row_kind(row) in MACHINE_NOTICE_KINDS)
        if notice_count >= MAX_RUNTIME_NOTICES_PER_SESSION:
            return {
                "id": "",
                "kind": KIND_CONTROL_NOTICE,
                "status": "dropped",
                "dropped": "queue_full",
                "sourceId": normalized_source_id,
                "branchGeneration": current_generation,
            }
        row = {
            "id": _new_queued_turn_id(),
            "kind": KIND_CONTROL_NOTICE,
            "sourceId": normalized_source_id,
            "content": text,
            "attachments": [],
            "references": [],
            "status": "queued",
            "branchGeneration": current_generation if stamped_generation is None else stamped_generation,
            "createdAt": s._now_timestamp(),
            "updatedAt": s._now_timestamp(),
        }
        _write_queued_turn_rows(s, normalized_session_id, conversation, [*rows, row])
    s._publish_session_detail_snapshot(normalized_session_id)
    s._schedule_session_queued_turn_drain(normalized_session_id)
    row["position"] = len(rows) + 1
    return row


def notify_parent_session_of_child_return(session_id: str, *, turn_id: str) -> dict[str, Any] | None:
    """Queue a child session's finished turn onto its parent, once per turn."""

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    if not normalized_session_id or not normalized_turn_id:
        return None
    conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
    if not isinstance(conversation, dict):
        return None
    if str(conversation.get("session_kind") or conversation.get("sessionKind") or "").strip() != "child":
        return None
    parent_id = str(
        conversation.get("parent_session_id") or conversation.get("parentSessionId") or ""
    ).strip()
    if not parent_id or parent_id == normalized_session_id:
        return None
    sealed_drop = _sealed_child_return_drop(normalized_session_id, normalized_turn_id)
    if sealed_drop is not None:
        return sealed_drop
    title = str(conversation.get("task_title") or conversation.get("title") or "子对话").strip() or "子对话"
    summary = ""
    try:
        messages = s._session_ledger_visible_messages(normalized_session_id)
    except (OSError, ValueError, TypeError, RuntimeError):
        messages = []
    for item in reversed(list(messages or [])):
        if not isinstance(item, dict):
            continue
        if str(item.get("role") or "").strip().lower() != "assistant":
            continue
        summary = s.trim_lines(item.get("content") or "", max_lines=12)
        if summary:
            break
    lines = [f"子对话已返回：{title}"]
    if summary:
        lines.append(summary)
    lines.append("请吸收这个结果后再决定要不要继续。不要重复启动同一个子对话。")
    origin = conversation.get("originBranchGeneration")
    if origin in (None, ""):
        origin_generation = None
    else:
        try:
            origin_generation = max(0, int(origin))
        except (TypeError, ValueError):
            origin_generation = None
    try:
        queued = enqueue_session_runtime_notice(
            parent_id,
            kind=KIND_SUBAGENT_MESSAGE,
            content="\n".join(lines),
            source_id=f"child-return:{normalized_session_id}:{normalized_turn_id}",
            branch_generation=origin_generation,
            child_session_id=normalized_session_id,
        )
    except (s.SessionNotFoundError, s.SessionValidationError):
        return None
    # Bookkeeping only: mirror the child's terminal return into the unified
    # runtime task registry. The existing fencing above is untouched, and a
    # registry failure never changes the notice outcome.
    try:
        from .. import runtime_task_registry as runtime_tasks

        store = runtime_tasks.default_store()
        snapshot = store.get_task(normalized_session_id)
        if snapshot:
            dropped = str((queued or {}).get("dropped") or "")
            if dropped == "stale_branch":
                terminal_status = "dropped"
            else:
                # A child turn the user (or model) explicitly stopped did not
                # complete: it was interrupted. Mirror the real terminal
                # outcome instead of stamping "completed" over a stop (the
                # turn journal already carries stopped_by_user for this turn).
                stopped_return = str(
                    snapshot.get("stopInitiator") or ""
                ).strip().lower() in runtime_tasks.STOP_INITIATORS or _child_turn_interrupted(
                    conversation, normalized_turn_id
                )
                terminal_status = "stopped" if stopped_return else "completed"
            store.mark_task_terminal(
                normalized_session_id,
                status=terminal_status,
                reason=(
                    "child_session_return_stopped"
                    if terminal_status == "stopped"
                    else "child_session_return"
                ),
            )
    except Exception:
        pass
    return queued


def _child_turn_interrupted(conversation: dict[str, Any], turn_id: str) -> bool:
    """True when the child's settled turn was interrupted by a user stop.

    Reads the terminal anchor the worker persisted at settlement time
    (``last_turn_terminal_turn_id`` / ``last_turn_terminal_reason``); the
    turn-id match keeps a stale stop from an earlier turn from mislabeling a
    later, genuinely completed return.
    """

    terminal_turn_id = str(
        conversation.get("last_turn_terminal_turn_id")
        or conversation.get("lastTurnTerminalTurnId")
        or ""
    ).strip()
    if not turn_id or terminal_turn_id != turn_id:
        return False
    terminal_reason = str(
        conversation.get("last_turn_terminal_reason")
        or conversation.get("lastTurnTerminalReason")
        or ""
    ).strip().lower()
    return terminal_reason == "stopped_by_user"


def _reset_stale_starting_rows(s: Any, rows: list[dict[str, Any]]) -> bool:
    """Reset rows stuck in "starting" beyond ``STARTING_CLAIM_STALE_SECONDS``.

    Returns True when at least one row was reset back to "queued" (with a
    refreshed ``updatedAt``). Rows whose ``updatedAt`` is missing or
    unparseable are treated as stale: the claim path always writes a fresh
    timestamp, so an unreadable one cannot belong to a live claim. The caller
    owns locking and persistence; this helper only mutates ``rows``.
    """

    now = datetime.now(timezone.utc)
    changed = False
    for index, row in enumerate(rows):
        if row["status"] != "starting":
            continue
        updated = parse_timestamp_utc(row.get("updatedAt"))
        if updated is not None and (now - updated).total_seconds() < STARTING_CLAIM_STALE_SECONDS:
            continue
        rows[index] = {**row, "status": "queued", "updatedAt": s._now_timestamp()}
        changed = True
    return changed


def _claim_next_queued_turn(session_id: str) -> dict[str, Any] | None:
    """Mark the first drainable queued turn as starting; None when nothing may start.

    The item stays in the queue until its turn is actually accepted, so a failed
    or rejected start never drops a user message.
    """

    s = _service()
    reset_stale = False
    item: dict[str, Any] | None = None
    with s._session_submit_admit_lock(session_id), s._CHAT_STATE_LOCK:
        if s._is_session_running(session_id):
            return None
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, session_id)
        if conversation is None:
            return None
        rows = session_queued_turn_rows(conversation)
        # Recover rows abandoned in "starting" by a crash between claim and
        # settle before selecting; otherwise they would never drain again.
        reset_stale = _reset_stale_starting_rows(s, rows)
        if reset_stale:
            _write_queued_turn_rows(s, session_id, conversation, rows)
        index = next((i for i, row in enumerate(rows) if row["status"] == "queued"), -1)
        if index >= 0:
            item = rows[index]
            rows[index] = {**item, "status": "starting", "updatedAt": s._now_timestamp()}
            _write_queued_turn_rows(s, session_id, conversation, rows)
    if item is not None or reset_stale:
        s._publish_session_detail_snapshot(session_id)
    return item


def _claim_drain_batch(session_id: str) -> list[dict[str, Any]]:
    """Claim the next drainable unit: one user, control, or notice run.

    A run of queued machine notices (``task_notification`` and
    ``subagent_message`` in any mix) leaves together so one model turn absorbs
    the whole run; a real user row always cuts the run and keeps its own turn.
    A run that merges child returns (any run that is not pure
    ``task_notification``) is capped at ``MAX_NOTICE_BATCH_PER_TURN`` rows —
    pure ``task_notification`` runs keep the historical unbounded behavior —
    and stale notices are removed before selection. ``control_notice`` rows
    never join a run: they drain one at a time as journal-only records.
    """

    s = _service()
    claimed: list[dict[str, Any]] = []
    changed = False
    with s._session_submit_admit_lock(session_id), s._CHAT_STATE_LOCK:
        if s._is_session_running(session_id):
            return []
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, session_id)
        if conversation is None:
            return []
        rows = session_queued_turn_rows(conversation)
        if _reset_stale_starting_rows(s, rows):
            changed = True
        current_generation = branch_generation_from_conversation(conversation)
        kept: list[dict[str, Any]] = []
        for row in rows:
            if row["status"] != "starting" and _notice_is_stale(row, current_generation):
                changed = True
                continue
            kept.append(row)
        rows = kept
        from core.web.services.external_agent.approval_binding import is_external_session
        external_session = is_external_session(conversation)
        index = next((
            i for i, row in enumerate(rows)
            if row["status"] == "queued"
            and (not external_session or _row_kind(row) == KIND_USER)
        ), -1)
        if index >= 0:
            end = index + 1
            if _row_kind(rows[index]) in RUNTIME_NOTICE_KINDS:
                while (
                    end < len(rows)
                    and rows[end]["status"] == "queued"
                    and _row_kind(rows[end]) in RUNTIME_NOTICE_KINDS
                ):
                    end += 1
                window = rows[index:end]
                # Only a pure task_notification run keeps the historical
                # unbounded behavior; any run that merges child returns
                # (mixed or subagent-only) is capped per turn.
                if {_row_kind(row) for row in window} != {KIND_TASK_NOTIFICATION}:
                    end = index + min(len(window), max(1, MAX_NOTICE_BATCH_PER_TURN))
            claimed = [dict(row) for row in rows[index:end]]
            claimed_at = s._now_timestamp()
            for offset in range(index, end):
                rows[offset] = {**rows[offset], "status": "starting", "updatedAt": claimed_at}
            changed = True
        if changed:
            _write_queued_turn_rows(s, session_id, conversation, rows)
    if changed:
        s._publish_session_detail_snapshot(session_id)
    return claimed


def _settle_claimed_queued_turn(
    session_id: str,
    queued_turn_id: str,
    *,
    error: Exception | None,
    keep_queued: bool,
) -> None:
    s = _service()
    changed = False
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, session_id)
        if conversation is None:
            return
        rows = session_queued_turn_rows(conversation)
        for index, row in enumerate(rows):
            if row["id"] != queued_turn_id:
                continue
            if error is None and not keep_queued:
                rows.pop(index)
            else:
                rows[index] = {
                    **row,
                    "status": "queued" if keep_queued else "blocked",
                    "lastError": "" if keep_queued else s.trim_lines(str(error), max_lines=2),
                    "updatedAt": s._now_timestamp(),
                }
            changed = True
            break
        if changed:
            _write_queued_turn_rows(s, session_id, conversation, rows)
    if changed:
        s._publish_session_detail_snapshot(session_id)


def _journal_control_notice_row(session_id: str, row: dict[str, Any]) -> None:
    """Append a control notice's user decision to the journal, model-invisible.

    The event is a ``user_message`` with ``visible_in_model`` disabled, so the
    action stays audit-visible in the session journal while
    ``model_visible_messages_from_events`` keeps it out of prompt history. No
    model turn starts; the queued row is the only queue artifact.
    """

    s = _service()
    s._append_session_conversation_event(
        session_id,
        str(row.get("id") or "").strip(),
        s.EVENT_USER_MESSAGE,
        status="recorded",
        payload={
            "content": str(row.get("content") or ""),
            "attachments": [],
            "references": [],
            "metadata": {
                "kind": KIND_CONTROL_NOTICE,
                "sourceId": str(row.get("sourceId") or ""),
            },
        },
        source=DRAINED_CONTROL_NOTICE_SOURCE,
        visible_in_model=False,
    )


def _drain_self_continuation_allowed(session_id: str) -> bool:
    """Consume one slot of the session's rolling self-continuation window."""

    now = time.monotonic()
    with _DRAIN_CONTINUATION_LOCK:
        window_start, count = _DRAIN_SELF_CONTINUATIONS.get(session_id, (now, 0))
        if now - window_start >= DRAIN_SELF_CONTINUATION_WINDOW_SECONDS:
            window_start, count = now, 0
        count += 1
        _DRAIN_SELF_CONTINUATIONS[session_id] = (window_start, count)
        return count <= MAX_DRAIN_SELF_CONTINUATIONS_PER_WINDOW


def _session_has_queued_drainable_rows(session_id: str) -> bool:
    """True when at least one ``queued`` row is still waiting to drain."""

    s = _service()
    try:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, session_id)
    except Exception:  # noqa: BLE001 - unreadable state must not turn a drain into a crash
        return False
    if not isinstance(conversation, dict):
        return False
    return any(row.get("status") == "queued" for row in session_queued_turn_rows(conversation))


def _schedule_session_queued_turn_drain_continuation(session_id: str) -> None:
    """Continue the drain when this unit ended without a settle-driven wake.

    Turn settlement stays the primary driver for units that started a model
    turn. This covers the ones it cannot see: control notices (journal-only),
    and busy bounce-backs whose raced turn already settled. A still-running
    session is skipped on purpose — its own settle hook owns the next drain,
    so self-continuing there would only spin against the running claim. The
    rolling-window cap is the backstop for any remaining repetition.
    """

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return
    try:
        if s._is_session_running(normalized_session_id):
            return
        if not _session_has_queued_drainable_rows(normalized_session_id):
            return
    except Exception:  # noqa: BLE001 - continuation is best effort
        return
    if not _drain_self_continuation_allowed(normalized_session_id):
        return
    s._schedule_session_queued_turn_drain(normalized_session_id)


def drain_session_queued_turns(session_id: str) -> bool:
    """Start the next queued turn once the session is idle.

    Single-flight per session: settlement can fire this from several cleanup
    paths, and only one of them may turn the queue head into a real turn.
    """

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return False
    if session_queue_hold_active(normalized_session_id):
        # A held queue never auto-drains: the user stopped this session on
        # purpose and rows must wait for an explicit user action (new message,
        # queue edit, or send-now) to clear the hold.
        return False
    with _DRAIN_LOCK:
        if normalized_session_id in _DRAINING_SESSIONS:
            return False
        _DRAINING_SESSIONS.add(normalized_session_id)
    external_blocked = False
    person_blocked = False
    try:
        # Keep the claim valid until submit/settlement, including cross-process TTL recovery.
        with s._session_submit_admit_lock(normalized_session_id):
            # Stop may have frozen the queue while this drain was waiting for
            # admission. The preliminary check alone cannot authorize a claim.
            if session_queue_hold_active(normalized_session_id):
                return False
            from core.web.services.external_agent.approval_binding import is_external_session
            conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
            if is_external_session(conversation):
                rows = session_queued_turn_rows(conversation)
                if not any(
                    row.get("status") == "queued" and _row_kind(row) == KIND_USER
                    for row in rows
                ):
                    # Machine queue sources lack the external task's permission
                    # profile. Leave those rows untouched for explicit recovery;
                    # ordinary user rows may drain normally.
                    external_blocked = True
                    return False
            from core.web.services.session.managed_continuation import (
                runtime_notice_head_blocked_waiting_for_person,
            )
            if runtime_notice_head_blocked_waiting_for_person(s, normalized_session_id):
                # waitsForPerson rail: the session holds its floor for a person
                # (batch-4 anchor semantics — a person-driven resumable pause
                # with no person message after it, or an unconsumed
                # pendingQuestion). A machine notice run must not pull it up;
                # held-marked rows stay queued for the person's next action.
                # User-row and control-notice heads are never gated (explicit
                # user intent / journal-only records).
                person_blocked = True
                return False
            batch = _claim_drain_batch(normalized_session_id)
            if not batch:
                return False
            head = batch[0]
            kind = _row_kind(head)
            if kind == KIND_CONTROL_NOTICE:
                queued_turn_id = str(head.get("id") or "").strip()
                try:
                    _journal_control_notice_row(normalized_session_id, head)
                except Exception as exc:  # noqa: BLE001 - a control row must fail visibly
                    _settle_claimed_queued_turn(
                        normalized_session_id,
                        queued_turn_id,
                        error=exc,
                        keep_queued=False,
                    )
                else:
                    _settle_claimed_queued_turn(
                        normalized_session_id,
                        queued_turn_id,
                        error=None,
                        keep_queued=False,
                    )
                return True
            queued_turn_ids = [str(item.get("id") or "") for item in batch if str(item.get("id") or "").strip()]
            batch_kinds: list[str] = []
            for item in batch:
                item_kind = _row_kind(item)
                if item_kind not in batch_kinds:
                    batch_kinds.append(item_kind)
            if kind == KIND_TASK_NOTIFICATION and batch_kinds == [KIND_TASK_NOTIFICATION]:
                content = "\n\n".join(
                    str(item.get("content") or "").strip()
                    for item in batch
                    if str(item.get("content") or "").strip()
                )
                message_source = KIND_TASK_NOTIFICATION
                message_metadata = {
                    "kind": KIND_TASK_NOTIFICATION,
                    "sourceIds": [str(item.get("sourceId") or "") for item in batch],
                    "taskIds": [str(item.get("taskId") or "") for item in batch if str(item.get("taskId") or "").strip()],
                }
                submit_kwargs = {
                    "write_intent": False,
                    "message_metadata": message_metadata,
                }
            elif kind == KIND_SUBAGENT_MESSAGE and len(batch) == 1:
                content = str(head.get("content") or "")
                message_source = KIND_SUBAGENT_MESSAGE
                submit_kwargs = {
                    "write_intent": False,
                    "message_metadata": {
                        "kind": KIND_SUBAGENT_MESSAGE,
                        "sourceId": str(head.get("sourceId") or ""),
                        "childSessionId": str(head.get("childSessionId") or ""),
                    },
                }
            elif kind in RUNTIME_NOTICE_KINDS:
                # Mixed machine-notice run: task results and child returns are
                # both background bookkeeping, so they report in one model turn,
                # keeping queue order. ``merged_kinds`` audits which kinds rode
                # together.
                content = "\n\n".join(
                    str(item.get("content") or "").strip()
                    for item in batch
                    if str(item.get("content") or "").strip()
                )
                message_source = DRAINED_NOTICE_BATCH_SOURCE
                message_metadata = {
                    "kind": DRAINED_NOTICE_BATCH_SOURCE,
                    "merged_kinds": batch_kinds,
                    "sourceIds": [str(item.get("sourceId") or "") for item in batch],
                    "taskIds": [str(item.get("taskId") or "") for item in batch if str(item.get("taskId") or "").strip()],
                    "childSessionIds": [
                        str(item.get("childSessionId") or "")
                        for item in batch
                        if str(item.get("childSessionId") or "").strip()
                    ],
                }
                submit_kwargs = {
                    "write_intent": False,
                    "message_metadata": message_metadata,
                }
            else:
                content = str(head.get("content") or "")
                message_source = DRAINED_TURN_MESSAGE_SOURCE
                drained_model_selection = head.get("modelSelection")
                submit_kwargs = {
                    "client_submission_id": str(head.get("dispatchClientSubmissionId") or head.get("clientSubmissionId") or ""),
                    "_client_submission_fingerprint": str(head.get("dispatchClientSubmissionFingerprint") or head.get("clientSubmissionFingerprint") or ""),
                    "_client_submission_fingerprint_base": str(head.get("clientSubmissionFingerprintBase") or ""),
                    "attachment_ids": [
                        str(attachment.get("artifactId") or "")
                        for attachment in list(head.get("attachments") or [])
                        if str(attachment.get("artifactId") or "").strip()
                    ],
                    "references": [
                        dict(reference)
                        for reference in list(head.get("references") or [])
                        if isinstance(reference, dict)
                    ],
                    "mental_model_enabled": head.get("mentalModelEnabled"),
                    "runtime_status_enabled": head.get("runtimeStatusEnabled"),
                    "turn_mode": str(head.get("turnMode") or ""),
                    "write_intent": head.get("writeIntent"),
                    "model_selection": (
                        dict(drained_model_selection)
                        if isinstance(drained_model_selection, dict) and drained_model_selection
                        else None
                    ),
                    "_model_parameters_snapshot": head.get("modelParameters"),
                    "_accepted_prompt_config_ref": (
                        head.get("acceptedPromptConfig") if isinstance(head.get("acceptedPromptConfig"), dict)
                        else {"invalid": True} if "acceptedPromptConfig" in head else None
                    ),
                    "_accepted_prompt_submission_id": str(
                        head.get("dispatchClientSubmissionId") or head.get("clientSubmissionId") or head.get("id") or ""
                    ),
                    "_accepted_prompt_config_source": "legacy_queue_drain",
                    "turn_steer_promotion": {
                        "steerId": str(head.get("id") or "").strip(),
                        "delivery": "queue",
                    },
                }
            try:
                s.submit_session_message(
                    normalized_session_id,
                    content,
                    message_source=message_source,
                    **submit_kwargs,
                )
            except s.SessionLeaseConflictError as exc:
                # A lease conflict outlives turn settlement (the holder is
                # another run), so bouncing the row back would retry forever
                # with the cause invisible. Fail it into "blocked" with the
                # localized reason, matching the direct path's preflight
                # rejection; editing the row makes it drainable again.
                for queued_turn_id in queued_turn_ids:
                    _settle_claimed_queued_turn(
                        normalized_session_id,
                        queued_turn_id,
                        error=exc,
                        keep_queued=False,
                    )
            except s.SessionBusyError:
                # Another turn won the race: keep the item queued for the next settle.
                for queued_turn_id in queued_turn_ids:
                    _settle_claimed_queued_turn(
                        normalized_session_id,
                        queued_turn_id,
                        error=None,
                        keep_queued=True,
                    )
            except Exception as exc:  # noqa: BLE001 - a queued turn must fail visibly
                for queued_turn_id in queued_turn_ids:
                    _settle_claimed_queued_turn(
                        normalized_session_id,
                        queued_turn_id,
                        error=exc,
                        keep_queued=False,
                    )
            else:
                for queued_turn_id in queued_turn_ids:
                    _settle_claimed_queued_turn(
                        normalized_session_id,
                        queued_turn_id,
                        error=None,
                        keep_queued=False,
                    )
            return True
    finally:
        with _DRAIN_LOCK:
            _DRAINING_SESSIONS.discard(normalized_session_id)
        # Unconditional: an enqueue whose schedule raced this drain's
        # [empty-claim -> finally-discard] window was silently dropped by the
        # single-flight set, and machine rows on an idle session have no
        # settle hook to wake the queue later. The continuation self-filters
        # (running sessions, no drainable rows) and is rolling-window capped,
        # so scheduling even after an empty claim is safe. Only after leaving
        # the single-flight set: an earlier schedule would be dropped by it.
        # Blocked drains skip the reschedule like external sessions do:
        # rescheduling a permanently-gated head would only spin the window;
        # the person's next action re-triggers a fresh drain.
        if not external_blocked and not person_blocked:
            _schedule_session_queued_turn_drain_continuation(normalized_session_id)


def schedule_session_queued_turn_drain(session_id: str) -> None:
    """Queue a drain on the shared session executor (never blocks settlement)."""

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return
    try:
        s._SESSION_EXECUTOR.submit(s._drain_session_queued_turns, normalized_session_id)
    except Exception:  # noqa: BLE001 - shutdown or saturated executor: next settle retries
        return


def schedule_session_queued_turn_stale_retry(session_id: str, *, updated_at: str) -> bool:
    """Schedule one bounded retry for a fresh ``starting`` claim.

    Startup recovery can encounter a claim that has not reached its stale TTL
    yet. The immediate drain correctly leaves it alone; this one-shot timer
    rechecks at the claim's expiry, with at most one pending timer per session.
    """

    normalized_session_id = str(session_id or "").strip()
    normalized_updated_at = str(updated_at or "").strip()
    claimed_at = parse_timestamp_utc(normalized_updated_at)
    if not normalized_session_id or claimed_at is None:
        return False
    expires_at = claimed_at + timedelta(seconds=STARTING_CLAIM_STALE_SECONDS)
    delay_seconds = (expires_at - datetime.now(timezone.utc)).total_seconds()
    if delay_seconds <= 0:
        return False

    with _STARTING_RETRY_LOCK:
        pending = _PENDING_STARTING_RETRIES.get(normalized_session_id)
        if pending is not None:
            pending_updated_at, pending_timer = pending
            if pending_updated_at == normalized_updated_at:
                return False
            pending_claimed_at = parse_timestamp_utc(pending_updated_at)
            if pending_claimed_at is not None:
                pending_expires_at = pending_claimed_at + timedelta(seconds=STARTING_CLAIM_STALE_SECONDS)
                if pending_expires_at <= expires_at:
                    return False
            pending_timer.cancel()

        timer = threading.Timer(
            delay_seconds + STARTING_RETRY_TIMER_MARGIN_SECONDS,
            _retry_stale_starting_queue_drain,
            args=(normalized_session_id, normalized_updated_at),
        )
        timer.daemon = True
        _PENDING_STARTING_RETRIES[normalized_session_id] = (normalized_updated_at, timer)
        try:
            timer.start()
        except Exception:  # noqa: BLE001 - timer creation failure leaves next natural drain available
            if _PENDING_STARTING_RETRIES.get(normalized_session_id) == (normalized_updated_at, timer):
                _PENDING_STARTING_RETRIES.pop(normalized_session_id, None)
            return False
    return True


def _retry_stale_starting_queue_drain(session_id: str, scheduled_updated_at: str) -> None:
    normalized_session_id = str(session_id or "").strip()
    normalized_updated_at = str(scheduled_updated_at or "").strip()
    if not normalized_session_id:
        return
    with _STARTING_RETRY_LOCK:
        pending = _PENDING_STARTING_RETRIES.get(normalized_session_id)
        if pending is None or pending[0] != normalized_updated_at:
            return
        _PENDING_STARTING_RETRIES.pop(normalized_session_id, None)

    s = _service()
    try:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
        if conversation is None:
            return
        rows = s._session_queued_turn_rows(conversation)
    except Exception:  # noqa: BLE001 - a later queue trigger can retry after transient state reads
        return

    now = datetime.now(timezone.utc)
    stale_starting_found = False
    fresh_timestamps: list[tuple[datetime, str]] = []
    for row in rows:
        if str(row.get("status") or "") != "starting":
            continue
        timestamp = str(row.get("updatedAt") or "").strip()
        claimed_at = parse_timestamp_utc(timestamp)
        if claimed_at is None or (now - claimed_at).total_seconds() >= STARTING_CLAIM_STALE_SECONDS:
            stale_starting_found = True
            continue
        fresh_timestamps.append((claimed_at, timestamp))

    if stale_starting_found:
        s._schedule_session_queued_turn_drain(normalized_session_id)
    if fresh_timestamps:
        _claimed_at, earliest_updated_at = min(fresh_timestamps, key=lambda item: item[0])
        schedule_session_queued_turn_stale_retry(
            normalized_session_id,
            updated_at=earliest_updated_at,
        )
