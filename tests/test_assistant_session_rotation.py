"""Tests for personal assistant bootstrap direct-session rotation and handoff."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.agent_plugins import runtime_extensions
from core.agent_plugins.personal_affairs.service import PersonalAffairsService
from core.agent_plugins.personal_assistant_dialogue import (
    PERSONAL_ASSISTANT_DIALOGUE_RUNTIME_EXTENSION as dialogue_extension,
)
from core.chat.turn_journal import (
    EVENT_COMPACTION_CHECKPOINT,
    EVENT_TURN_COMPLETED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    append_turn_event,
    turn_journal_path,
)
from core.web.services import agent_directory_service as directory
from core.web.services import personal_assistant_service as personal
from core.web.services import personal_assistant_session_rotation as rotation
from core.web.services import session_service
from core.web.services.agent_directory import episodic_memory
from core.web.services.session import tool_approvals
from core.web.services.session.queued_turns import QUEUED_TURN_STATE_KEY
from core.web.services.session_archive_service import conversation_is_archived
from tests.test_personal_assistant_dialogue_access import dialogue_service
from tests.test_personal_assistant_service import finance_env, personal_env

_ = (finance_env, personal_env, dialogue_service)


def _write_journal_lines(project_root: Path, session_id: str, rows: list[dict]) -> Path:
    path = turn_journal_path(project_root, session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for index, row in enumerate(rows, start=1):
            payload = {
                "schemaVersion": 1,
                "eventId": row.get("eventId") or f"evt-{index}",
                "sessionId": session_id,
                "turnId": row.get("turnId") or f"turn-{index}",
                "sequence": row.get("sequence") or index,
                "timestamp": row.get("timestamp") or "2026-11-01T00:00:00+00:00",
                "eventType": row["eventType"],
                "status": row.get("status") or "",
                "source": row.get("source") or "test",
                "visibleInModel": True,
                "payload": row.get("payload") or {},
            }
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return path


def _seed_settled_checkpoints(
    project_root: Path,
    session_id: str,
    *,
    count: int,
    summary: str = "近期完成了目录整理并保留待跟进项。",
    created_at: str = "2026-11-25T00:00:00+00:00",
    last_at: str = "2026-12-01T12:00:00+00:00",
) -> Path:
    rows: list[dict] = [
        {
            "turnId": "turn-0",
            "timestamp": created_at,
            "eventType": EVENT_TURN_STARTED,
            "payload": {},
        },
        {
            "turnId": "turn-0",
            "timestamp": created_at,
            "eventType": EVENT_TURN_COMPLETED,
            "payload": {},
        },
    ]
    for idx in range(1, count + 1):
        rows.append(
            {
                "turnId": f"turn-{idx}",
                "timestamp": last_at,
                "eventType": EVENT_COMPACTION_CHECKPOINT,
                "status": "checkpointed",
                "payload": {"summary": f"{summary} (#{idx})"},
            }
        )
    rows.append(
        {
            "turnId": "turn-final",
            "timestamp": last_at,
            "eventType": EVENT_TURN_STARTED,
            "payload": {},
        }
    )
    rows.append(
        {
            "turnId": "turn-final",
            "timestamp": last_at,
            "eventType": EVENT_TURN_COMPLETED,
            "payload": {},
        }
    )
    return _write_journal_lines(project_root, session_id, rows)


# ---------------------------------------------------------------------------
# 1. Pure decision function & threshold boundaries & kill switch
# ---------------------------------------------------------------------------


def test_evaluate_session_rotation_threshold_boundaries():
    thresholds = rotation.RotationThresholds(
        max_compressions_per_session=20,
        compression_headroom=3,
        ledger_bytes_threshold=20 * 1024 * 1024,
        session_age_days_threshold=14.0,
        inactivity_days_threshold=None,
    )

    # Just below every threshold -> False
    below = rotation.evaluate_session_rotation(
        compression_count=16,
        ledger_bytes=20 * 1024 * 1024 - 1,
        session_age_days=13.99,
        days_since_last_activity=30.0,
        thresholds=thresholds,
        enabled=True,
    )
    assert below.should_rotate is False
    assert below.reasons == ()

    # Exact compression boundary (cap - 3 == 17) -> True
    at_comp = rotation.evaluate_session_rotation(
        compression_count=17,
        ledger_bytes=1024,
        session_age_days=1.0,
        days_since_last_activity=0.1,
        thresholds=thresholds,
        enabled=True,
    )
    assert at_comp.should_rotate is True
    assert at_comp.reasons == ("compression_near_cap",)

    # Exact ledger bytes boundary (20 MiB) -> True
    at_bytes = rotation.evaluate_session_rotation(
        compression_count=0,
        ledger_bytes=20 * 1024 * 1024,
        session_age_days=1.0,
        days_since_last_activity=0.1,
        thresholds=thresholds,
        enabled=True,
    )
    assert at_bytes.should_rotate is True
    assert at_bytes.reasons == ("ledger_bytes_exceeded",)

    # Exact session age boundary (14 days) -> True
    at_age = rotation.evaluate_session_rotation(
        compression_count=0,
        ledger_bytes=1024,
        session_age_days=14.0,
        days_since_last_activity=0.1,
        thresholds=thresholds,
        enabled=True,
    )
    assert at_age.should_rotate is True
    assert at_age.reasons == ("session_age_exceeded",)

    # Optional inactivity threshold when explicitly configured
    with_inactivity = rotation.RotationThresholds(inactivity_days_threshold=7.0)
    at_inactive = rotation.evaluate_session_rotation(
        compression_count=0,
        ledger_bytes=100,
        session_age_days=7.0,
        days_since_last_activity=7.0,
        thresholds=with_inactivity,
        enabled=True,
    )
    assert at_inactive.should_rotate is True
    assert at_inactive.reasons == ("inactivity_exceeded",)

    # Multiple thresholds hit at once -> all reasons recorded
    all_hit = rotation.evaluate_session_rotation(
        compression_count=19,
        ledger_bytes=25 * 1024 * 1024,
        session_age_days=21.0,
        days_since_last_activity=10.0,
        thresholds=with_inactivity,
        enabled=True,
    )
    assert all_hit.should_rotate is True
    assert set(all_hit.reasons) == {
        "compression_near_cap",
        "ledger_bytes_exceeded",
        "session_age_exceeded",
        "inactivity_exceeded",
    }


def test_rotation_kill_switch_env_and_pure_gate():
    assert rotation.is_session_rotation_enabled({}) is True
    assert rotation.is_session_rotation_enabled({rotation.ROTATION_ENABLED_ENV: "1"}) is True
    assert rotation.is_session_rotation_enabled({rotation.ROTATION_ENABLED_ENV: "true"}) is True
    assert rotation.is_session_rotation_enabled({rotation.ROTATION_ENABLED_ENV: "0"}) is False
    assert rotation.is_session_rotation_enabled({rotation.ROTATION_ENABLED_ENV: "false"}) is False
    assert rotation.is_session_rotation_enabled({rotation.ROTATION_ENABLED_ENV: "off"}) is False

    disabled = rotation.evaluate_session_rotation(
        compression_count=20,
        ledger_bytes=50 * 1024 * 1024,
        session_age_days=60.0,
        days_since_last_activity=20.0,
        enabled=False,
    )
    assert disabled.should_rotate is False
    assert disabled.enabled is False
    assert disabled.reasons == ()


def test_bounded_tail_metrics_extracts_head_created_at_and_tail_checkpoint(tmp_path):
    session_id = "sess-bounded-tail"
    created_at = "2026-11-01T00:00:00+00:00"
    last_at = "2026-12-01T00:00:00+00:00"
    padding = "x" * 12000
    rows = [
        {"turnId": "t0", "timestamp": created_at, "eventType": EVENT_TURN_STARTED, "payload": {}},
        {"turnId": "t0", "timestamp": created_at, "eventType": EVENT_USER_MESSAGE, "payload": {"content": padding}},
        {"turnId": "t0", "timestamp": created_at, "eventType": EVENT_TURN_COMPLETED, "payload": {}},
        {
            "turnId": "t1",
            "timestamp": last_at,
            "eventType": EVENT_COMPACTION_CHECKPOINT,
            "payload": {"summary": "最近一次检查点摘要内容"},
        },
        {"turnId": "t2", "timestamp": last_at, "eventType": EVENT_TURN_COMPLETED, "payload": {}},
    ]
    _write_journal_lines(tmp_path, session_id, rows)

    now = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)
    metrics = rotation.read_session_rotation_metrics(
        tmp_path,
        session_id,
        conversation={},
        now=now,
        tail_limit_bytes=8192,
    )
    assert metrics.tail_truncated is True
    assert metrics.compression_count == 1
    assert metrics.latest_compression_summary == "最近一次检查点摘要内容"
    assert metrics.session_age_days == pytest.approx(31.0, abs=0.05)
    assert metrics.days_since_last_activity == pytest.approx(1.0, abs=0.05)


# ---------------------------------------------------------------------------
# 2. Bootstrap rotation success, handoff sources & degradation, metadata
# ---------------------------------------------------------------------------


def test_bootstrap_rotation_creates_new_session_archives_old_and_writes_handoff(personal_env):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    agent_id = assistant["agentId"]
    old_session_id = assistant["directSessionId"]

    old_journal = _seed_settled_checkpoints(
        root,
        old_session_id,
        count=17,
        summary="上一阶段确认了迁移节奏与权限边界",
    )
    affairs = PersonalAffairsService(
        root,
        agent_loader=lambda aid, include_archived=False: directory.get_agent(
            aid, include_archived=include_archived
        ),
    )
    affairs.add_item(agent_id, kind="todo", title="核对本周发布清单", due_at="2026-12-03T09:00:00+00:00")
    episodic_memory.append_episodic_event(agent_id, kind="preference", text="回答尽量先给结论再展开细节")
    episodic_memory.append_episodic_event(agent_id, kind="note", text="普通笔记不应冒充偏好")

    dispatches = [
        {
            "dispatchId": "disp-active-1",
            "title": "巡检构建日志",
            "receipt": {"status": "running"},
        },
        {
            "dispatchId": "disp-done-2",
            "title": "已完成任务不应出现",
            "receipt": {"status": "succeeded"},
        },
    ]

    result = rotation.rotate_personal_assistant_direct_session(
        list_dispatches=lambda: dispatches,
        now=datetime(2026, 12, 2, 8, 0, 0, tzinfo=timezone.utc),
    )

    assert result["rotated"] is True
    new_session_id = result["sessionId"]
    assert new_session_id and new_session_id != old_session_id
    assert result["previousSessionId"] == old_session_id
    assert "compression_near_cap" in result["reasons"]

    # Agent pointer and bounded metadata updated atomically
    updated_agent = directory.get_agent(agent_id, include_archived=True)
    assert updated_agent["directSessionId"] == new_session_id
    meta = updated_agent["metadata"]
    assert meta["previousDirectSessionIds"] == [old_session_id]
    assert meta["lastDirectSessionRotatedAt"] == result["rotatedAt"]
    assert meta["directSessionRotation"]["previousSessionId"] == old_session_id
    assert meta["directSessionRotation"]["currentSessionId"] == new_session_id

    # Old session is NEVER deleted: preserved on disk and archived read-only + hidden
    assert old_journal.is_file()
    old_row = session_service.load_session_chat_state(root, old_session_id)
    assert old_row is not None
    assert conversation_is_archived(old_row) is True
    assert session_service._conversation_is_read_only(old_row) is True
    assert old_row.get("hidden_from_index") is True
    assert old_row.get("conversation_index_kind") == directory.CONVERSATION_INDEX_KIND_HIDDEN

    # New session is active, writable, owned by the assistant
    new_row = session_service.load_session_chat_state(root, new_session_id)
    assert new_row is not None
    assert conversation_is_archived(new_row) is False
    assert session_service._conversation_is_read_only(new_row) is False
    assert personal._owns_session(updated_agent, new_row) is True
    assert personal.get_personal_assistant()["assistant"]["directSessionId"] == new_session_id

    # Handoff archive exists, is <= 2KB UTF-8, and contains all 4 sources + archive notice
    handoff = rotation.load_session_handoff(root, agent_id)
    assert handoff is not None
    assert handoff["sessionId"] == new_session_id
    assert handoff["previousSessionId"] == old_session_id
    summary = handoff["summary"]
    assert len(summary.encode("utf-8")) <= rotation.HANDOFF_MAX_BYTES
    assert old_session_id in summary
    assert "核对本周发布清单" in summary
    assert "disp-active-1" in summary and "巡检构建日志" in summary
    assert "disp-done-2" not in summary
    assert "回答尽量先给结论再展开细节" in summary
    assert "上一阶段确认了迁移节奏与权限边界" in summary
    assert handoff["sourceStatus"] == {
        "affairs": "ok",
        "dispatches": "ok",
        "preferences": "ok",
        "compressionSummary": "ok",
    }


@pytest.mark.parametrize("failing_source", ["affairs", "dispatches", "preferences", "compression"])
def test_handoff_summary_degrades_gracefully_per_missing_source(personal_env, monkeypatch, failing_source):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    agent_id = assistant["agentId"]
    old_session_id = assistant["directSessionId"]

    if failing_source == "affairs":
        monkeypatch.setattr(
            rotation,
            "_collect_open_affairs",
            lambda _aid, _root: ([], "unavailable"),
        )
    if failing_source == "preferences":
        monkeypatch.setattr(
            episodic_memory,
            "list_episodic_events",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("memory store offline")),
        )

    def _list_dispatches():
        if failing_source == "dispatches":
            raise RuntimeError("dispatch service offline")
        return [{"dispatchId": "d-1", "title": "跟踪任务", "receipt": {"status": "queued"}}]

    summary, status = rotation.collect_rotation_handoff_summary(
        agent_id,
        old_session_id,
        project_root=root,
        latest_compression_summary="" if failing_source == "compression" else "最近摘要",
        compression_unavailable=(failing_source == "compression"),
        list_dispatches=_list_dispatches,
    )
    assert len(summary.encode("utf-8")) <= rotation.HANDOFF_MAX_BYTES
    assert old_session_id in summary
    expected_key = {
        "affairs": "affairs",
        "dispatches": "dispatches",
        "preferences": "preferences",
        "compression": "compressionSummary",
    }[failing_source]
    assert status[expected_key] == "unavailable"
    assert "（暂不可用）" in summary


def test_handoff_summary_enforces_2kb_utf8_ceiling_on_oversized_inputs():
    summary = rotation.build_rotation_handoff_summary(
        previous_session_id="sess-very-old-12345",
        open_affairs=[
            {"kind": "todo", "title": f"超长待办事项标题{i}-" + ("整理文档" * 20), "dueAt": "2026-12-10"}
            for i in range(10)
        ],
        active_dispatches=[
            {"dispatchId": f"dispatch-{i}", "title": "跨项目复杂任务" * 15, "receipt": {"status": "running"}}
            for i in range(10)
        ],
        user_preferences=["长期偏好说明" * 30 for _ in range(10)],
        latest_compression_summary="非常长的历史压缩检查点摘要内容" * 80,
    )
    assert len(summary.encode("utf-8")) <= rotation.HANDOFF_MAX_BYTES
    assert "sess-very-old-12345" in summary


def test_previous_direct_session_ids_metadata_is_bounded(personal_env):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    agent_id = assistant["agentId"]
    old_session_id = assistant["directSessionId"]

    seeded_history = [f"hist-{idx}" for idx in range(rotation.MAX_PREVIOUS_DIRECT_SESSION_IDS + 5)]
    directory.update_agent_instance(agent_id, metadata={"previousDirectSessionIds": seeded_history})
    _seed_settled_checkpoints(root, old_session_id, count=18)

    result = rotation.rotate_personal_assistant_direct_session()
    assert result["rotated"] is True
    updated = directory.get_agent(agent_id, include_archived=True)
    prev_ids = updated["metadata"]["previousDirectSessionIds"]
    assert len(prev_ids) == rotation.MAX_PREVIOUS_DIRECT_SESSION_IDS
    assert prev_ids[-1] == old_session_id


# ---------------------------------------------------------------------------
# 3. Skip rotation: below threshold, disabled, busy, offline migration
# ---------------------------------------------------------------------------


def test_no_rotation_when_below_thresholds(personal_env):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    old_session_id = assistant["directSessionId"]
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
    _seed_settled_checkpoints(
        root,
        old_session_id,
        count=2,
        created_at=(now - timedelta(days=2)).isoformat(),
        last_at=(now - timedelta(hours=1)).isoformat(),
    )

    result = rotation.rotate_personal_assistant_direct_session(now=now)
    assert result["rotated"] is False
    assert result["reason"] == "below_threshold"
    assert personal.get_personal_assistant()["assistant"]["directSessionId"] == old_session_id


def test_no_rotation_when_kill_switch_disabled(personal_env, monkeypatch):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    old_session_id = assistant["directSessionId"]
    _seed_settled_checkpoints(root, old_session_id, count=19)
    monkeypatch.setenv(rotation.ROTATION_ENABLED_ENV, "0")

    result = rotation.rotate_personal_assistant_direct_session()
    assert result["rotated"] is False
    assert result["reason"] == "rotation_disabled"
    assert personal.get_personal_assistant()["assistant"]["directSessionId"] == old_session_id


def test_no_rotation_when_offline_migration_read_only(personal_env):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    old_session_id = assistant["directSessionId"]
    _seed_settled_checkpoints(root, old_session_id, count=19)

    result = rotation.rotate_personal_assistant_direct_session(offline_migration=True)
    assert result["rotated"] is False
    assert result["reason"] == "offline_migration_read_only"
    assert personal.get_personal_assistant()["assistant"]["directSessionId"] == old_session_id


@pytest.mark.parametrize("busy_mode", ["running_turn", "open_journal_turn", "pending_approval", "queued_turn"])
def test_no_rotation_when_direct_session_is_not_idle(personal_env, monkeypatch, busy_mode):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    old_session_id = assistant["directSessionId"]
    _seed_settled_checkpoints(root, old_session_id, count=18)

    if busy_mode == "running_turn":
        monkeypatch.setattr(session_service, "_is_session_running", lambda sid: sid == old_session_id)
    elif busy_mode == "open_journal_turn":
        append_turn_event(
            root,
            old_session_id,
            "turn-still-open",
            EVENT_TURN_STARTED,
            payload={"agentId": assistant["agentId"]},
        )
    elif busy_mode == "pending_approval":
        monkeypatch.setattr(
            tool_approvals,
            "list_tool_approval_requests",
            lambda _sid: [{"requestId": "req-1", "status": "pending"}],
        )
    elif busy_mode == "queued_turn":
        conv = session_service.load_session_chat_state(root, old_session_id)
        conv[QUEUED_TURN_STATE_KEY] = [{"id": "q-1", "kind": "user", "content": "等待执行"}]
        session_service.save_session_chat_state(root, old_session_id, conv)

    result = rotation.rotate_personal_assistant_direct_session()
    assert result["rotated"] is False
    assert result["reason"] == "session_not_idle"
    assert personal.get_personal_assistant()["assistant"]["directSessionId"] == old_session_id


# ---------------------------------------------------------------------------
# 4. Rollback on any failure after creating the new session
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fail_stage", ["after_create", "after_handoff", "after_pointer_switch"])
def test_rotation_failure_rolls_back_pointer_metadata_handoff_and_empty_session(personal_env, fail_stage):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    agent_id = assistant["agentId"]
    old_session_id = assistant["directSessionId"]
    _seed_settled_checkpoints(root, old_session_id, count=18)

    created_ids: list[str] = []

    def _boom(new_sid: str) -> None:
        created_ids.append(new_sid)
        raise RuntimeError(f"injected failure at {fail_stage}")

    hooks = {}
    if fail_stage == "after_create":
        hooks["after_create_session_hook"] = _boom
    elif fail_stage == "after_handoff":
        hooks["after_handoff_hook"] = _boom
    else:
        hooks["after_pointer_switch_hook"] = _boom

    with pytest.raises(RuntimeError, match=fail_stage):
        rotation.rotate_personal_assistant_direct_session(**hooks)

    assert len(created_ids) == 1
    rolled_back_sid = created_ids[0]

    # Pointer & metadata restored to pre-rotation state
    agent_after = directory.get_agent(agent_id, include_archived=True)
    assert agent_after["directSessionId"] == old_session_id
    assert "previousDirectSessionIds" not in (agent_after.get("metadata") or {})
    assert "lastDirectSessionRotatedAt" not in (agent_after.get("metadata") or {})

    # Newly created empty session removed; old session stays active & unarchived
    assert session_service.load_session_chat_state(root, rolled_back_sid) is None
    old_row = session_service.load_session_chat_state(root, old_session_id)
    assert old_row is not None
    assert conversation_is_archived(old_row) is False
    assert session_service._conversation_is_read_only(old_row) is False

    # Handoff file cleaned up
    assert rotation.load_session_handoff(root, agent_id) is None
    # Assistant stays usable
    assert personal.get_personal_assistant()["assistant"]["directSessionId"] == old_session_id


def test_bootstrap_wrapper_catches_failure_and_keeps_assistant_usable(personal_env, monkeypatch):
    assistant = personal.create_personal_assistant()["assistant"]
    old_session_id = assistant["directSessionId"]
    monkeypatch.setattr(
        rotation,
        "rotate_personal_assistant_direct_session",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("unexpected failure")),
    )

    outcome = rotation.maybe_rotate_personal_assistant_session_on_bootstrap()
    assert outcome["rotated"] is False
    assert outcome["rolledBack"] is True
    assert personal.get_personal_assistant()["assistant"]["directSessionId"] == old_session_id


# ---------------------------------------------------------------------------
# 5. Dialogue plugin volatile handoff injection (assistant-only, first N turns, stops on compression)
# ---------------------------------------------------------------------------


def test_handoff_prompt_injected_for_assistant_first_6_turns_then_stops(personal_env, dialogue_service):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    agent_id = assistant["agentId"]
    old_session_id = assistant["directSessionId"]
    _seed_settled_checkpoints(root, old_session_id, count=18, summary="保留交接上下文")

    rotated = rotation.rotate_personal_assistant_direct_session()
    assert rotated["rotated"] is True
    new_session_id = rotated["sessionId"]

    # Turns 1..6 receive the volatile handoff segment (re-calling same run_id is idempotent)
    for idx in range(1, 7):
        segs = runtime_extensions.build_agent_plugin_prompt_segments(
            agent_id, session_id=new_session_id, run_id=f"turn-{idx}"
        )
        handoff_segs = [s for s in segs if s["key"] == "personal_assistant_session_handoff"]
        assert len(handoff_segs) == 1
        assert handoff_segs[0]["placement"] == "volatile_turn"
        assert handoff_segs[0]["stability"] == "turn_dynamic"
        assert handoff_segs[0]["trust"] == "derived_runtime"
        assert old_session_id in handoff_segs[0]["block"]

    # Re-evaluating turn-6 (e.g. second tool iteration in same turn) still injects
    repeat_segs = runtime_extensions.build_agent_plugin_prompt_segments(
        agent_id, session_id=new_session_id, run_id="turn-6"
    )
    assert any(s["key"] == "personal_assistant_session_handoff" for s in repeat_segs)

    # Turn 7 stops injecting
    turn7_segs = runtime_extensions.build_agent_plugin_prompt_segments(
        agent_id, session_id=new_session_id, run_id="turn-7"
    )
    assert not any(s["key"] == "personal_assistant_session_handoff" for s in turn7_segs)

    # Old archived session never receives the handoff prompt
    old_segs = runtime_extensions.build_agent_plugin_prompt_segments(
        agent_id, session_id=old_session_id, run_id="turn-old"
    )
    assert old_segs == []


def test_handoff_prompt_stops_after_first_compression_in_new_session(personal_env, dialogue_service):
    root = personal_env["root"]
    assistant = personal.create_personal_assistant()["assistant"]
    agent_id = assistant["agentId"]
    old_session_id = assistant["directSessionId"]
    _seed_settled_checkpoints(root, old_session_id, count=18)

    rotated = rotation.rotate_personal_assistant_direct_session()
    new_session_id = rotated["sessionId"]

    # Turn 1 injects
    segs_before = runtime_extensions.build_agent_plugin_prompt_segments(
        agent_id, session_id=new_session_id, run_id="turn-1"
    )
    assert any(s["key"] == "personal_assistant_session_handoff" for s in segs_before)

    # New session records its first compaction checkpoint -> immediately stops injecting on Turn 2
    append_turn_event(
        root,
        new_session_id,
        "turn-1",
        EVENT_COMPACTION_CHECKPOINT,
        status="checkpointed",
        payload={"summary": "新会话首次压缩"},
    )
    segs_after = runtime_extensions.build_agent_plugin_prompt_segments(
        agent_id, session_id=new_session_id, run_id="turn-2"
    )
    assert not any(s["key"] == "personal_assistant_session_handoff" for s in segs_after)


# ---------------------------------------------------------------------------
# 6. Ordinary Agent zero-diff & native bootstrap ordering before identity freeze
# ---------------------------------------------------------------------------


def test_ordinary_agent_receives_zero_handoff_and_is_untouched_by_rotation(
    personal_env, dialogue_service, monkeypatch
):
    root = personal_env["root"]
    ordinary_agent_id = personal_env["owner"]
    ordinary_before = directory.get_agent(ordinary_agent_id)

    assistant = personal.create_personal_assistant()["assistant"]
    _seed_settled_checkpoints(root, assistant["directSessionId"], count=18)
    rotated = rotation.rotate_personal_assistant_direct_session()
    assert rotated["rotated"] is True

    # Ordinary agent record and directSessionId are completely unchanged
    assert directory.get_agent(ordinary_agent_id)["directSessionId"] == ordinary_before["directSessionId"]

    # Ordinary agent prompt assembly never reads handoff store
    monkeypatch.setattr(
        rotation,
        "build_handoff_prompt_segment",
        lambda *_a, **_kw: pytest.fail("ordinary agent must never query assistant handoff"),
    )
    assert dialogue_extension.build_prompt_segments(
        ordinary_agent_id,
        session_id=str(ordinary_before.get("directSessionId") or "ordinary-session"),
        run_id="ordinary-turn-1",
    ) == []


def test_native_bootstrap_rotates_before_freezing_identity_and_skips_in_offline_mode(
    tmp_path, monkeypatch
):
    from core.assistant_runtime import native

    calls: list[str] = []
    fake_runtime = SimpleNamespace(
        directory_store_project_root=lambda: None,
        initialize_session_directory_runtime=lambda **_kw: SimpleNamespace(status="ready"),
        shutdown_session_directory_runtime=lambda **_kw: None,
    )
    fake_sessions = SimpleNamespace(
        PROJECT_ROOT=tmp_path.resolve(),
        begin_session_service_lifecycle=lambda: {"opened": True},
        shutdown_session_service=lambda **_kw: {"closed": True},
        default_session_llm_bindings=dict,
        SessionNotFoundError=RuntimeError,
    )
    fake_directory = SimpleNamespace(
        PROJECT_ROOT=tmp_path.resolve(),
        get_agent=lambda _aid: None,
    )

    state = {"session_id": "sess-old"}

    def _get_pa():
        return {"assistant": {"agentId": "pa-1", "directSessionId": state["session_id"]}}

    def _create_pa(*, upgrade_default_policy: bool = True):
        calls.append(f"create:{upgrade_default_policy}")
        return _get_pa()

    def _rotate(*, list_dispatches=None, offline_migration: bool = False):
        calls.append(f"rotate:started={native._STARTED}:sid={native._SESSION_ID}:offline={offline_migration}")
        state["session_id"] = "sess-new"
        return {
            "rotated": True,
            "assistant": {"agentId": "pa-1", "directSessionId": "sess-new"},
        }

    fake_personal = SimpleNamespace(
        get_personal_assistant=_get_pa,
        create_personal_assistant=_create_pa,
        maybe_rotate_personal_assistant_session_on_bootstrap=_rotate,
    )

    monkeypatch.setattr(native, "assistant_native_root", lambda: tmp_path.resolve())
    monkeypatch.setattr(native, "_configure_tool_budgets", lambda: None)
    monkeypatch.setattr(native, "_services", lambda: (fake_directory, fake_personal, fake_sessions, fake_runtime))
    monkeypatch.setattr(native, "_STARTED", False)
    monkeypatch.setattr(native, "_SESSION_ID", "")
    monkeypatch.setattr(native, "_AGENT_ID", "")
    monkeypatch.setattr(native, "_OFFLINE_MIGRATION", False)
    monkeypatch.setattr(
        "core.web.services.session.startup_recovery.recover_interrupted_session_turns_on_startup",
        lambda **_kw: None,
    )

    # Normal bootstrap: rotates BEFORE _SESSION_ID / _STARTED are frozen
    projected = native.bootstrap(tmp_path.resolve(), list_dispatches=lambda: [])
    assert projected["assistant"]["directSessionId"] == "sess-new"
    assert native._SESSION_ID == "sess-new"
    assert native._AGENT_ID == "pa-1"
    assert "rotate:started=False:sid=:offline=False" in calls

    # Reset and verify offline migration NEVER calls rotation
    calls.clear()
    state["session_id"] = "sess-old"
    monkeypatch.setattr(native, "_STARTED", False)
    monkeypatch.setattr(native, "_SESSION_ID", "")
    monkeypatch.setattr(native, "_AGENT_ID", "")
    monkeypatch.setattr(native, "_OFFLINE_MIGRATION", False)

    offline_projected = native.bootstrap_for_offline_migration(tmp_path.resolve())
    assert offline_projected["assistant"]["directSessionId"] == "sess-old"
    assert native._SESSION_ID == "sess-old"
    assert not any(item.startswith("rotate:") for item in calls)
