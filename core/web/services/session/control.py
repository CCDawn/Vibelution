"""Session turn stop / interrupt control helpers.

Claim scope: request_stop_session_turn, interrupted snapshot persistence, and
related paused/stopped turn result builders.

Agent purge/archive/child/inbox/cli lifecycle lives in ``agent_sessions.py``.
Late-bound facade keeps monkeypatches stable.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import json

from core.chat.turn_journal import TERMINAL_EVENTS, latest_turn_sequence
from core.runtime_manager.work_run_status import resolve_work_run_activity

from .admission_lock import session_foreign_work_run_block


_RUNTIME_STOP_REASONS = frozenset({"electron_user_restart", "electron_user_close", "runtime_shutdown"})
# Restart reasons stay continuable after the fact; close and shutdown are
# operator decisions, so they never enter the restart-resume marker.
_RESTART_RESUME_REASONS = frozenset({"electron_user_restart"})
_CURRENT_STOP_SNAPSHOT_SOURCE = "persist_interrupted_snapshot"
_SUPERSEDED_STOP_SNAPSHOT_SOURCE = "persist_superseded_interrupted_snapshot"

# ---------------------------------------------------------------------------
# 停止收尾总上界 watchdog（stop settlement watchdog）与停止阶段登记
# ---------------------------------------------------------------------------
# 停止是设计内的多阶段异步协作：stop 登记（fast_ack）→ worker 在 provider
# HTTP abort（仅 Chat 流）或下一个协作检查点才观察到停止；长工具执行期间
# 没有检查点；teardown 还有 TOOL_QUIESCENCE_WAIT_BUDGET_SECONDS=10.0 的兜底
# 等待。整条链此前没有任何一段维护「停止必须完成」的总 deadline。本 watchdog
# 只做最后一道兜底：优雅路径（检查点 / provider abort）永远优先，到点仍未
# settle 才升级为强制收尾，且仅作用于已经明确登记了 stopRequested 的轮次
# （正常慢模型、长 thinking 与此完全无关——计时起点是 stopRequested，不是
# 轮次开始）。
#
# 阈值量级依据：25s ≈ 2.5 倍 tool quiescence 预算（10s），显著大于「检查点
# 间隔 + provider abort 延迟 + 10s teardown」的正常最坏路径（不与优雅收尾
# 赛跑），又把用户的最坏等待压在可感知的有限上界内。0 或负值显式禁用
# （供运维/测试关闭）。覆盖用 VIBELUTION_STOP_SETTLEMENT_WATCHDOG_SECONDS。
STOP_SETTLEMENT_WATCHDOG_SECONDS = 25.0
_STOP_SETTLEMENT_WATCHDOG_ENV = "VIBELUTION_STOP_SETTLEMENT_WATCHDOG_SECONDS"
# watchdog 轮询间隔：秒级总上界不需要更细的粒度，同时让测试里的 fake 时钟
# 推进能在一个真实 tick 内被观察到。
_STOP_SETTLEMENT_WATCHDOG_TICK_SECONDS = 0.25

# 停止阶段常量：写入进程内阶段登记（_SESSION_STOP_STAGES），并由 detail
# 投影以 ``stopStages`` 透出（见 projection._build_session_detail_from_summary）。
# 这是既有 stop 状态字段（stopRequested/stopRequestedAt/stopReason）的相邻
# 扩展，不新增第二套事件通道。
SESSION_STOP_STAGE_REQUESTED = "requested"
SESSION_STOP_STAGE_PROVIDER_ABORTED = "provider_aborted"
SESSION_STOP_STAGE_TOOLS_CANCELLED = "tools_cancelled"
SESSION_STOP_STAGE_SNAPSHOT_PERSISTED = "snapshot_persisted"
SESSION_STOP_STAGE_STOP_OBSERVED = "stop_observed"
SESSION_STOP_STAGE_FORCED = "forced"

# 防无界增长：单轮阶段条目上限（真实链路 ≤ 6 条，上限只为兜底）。
_SESSION_STOP_STAGE_MAX_ENTRIES = 32

_STOP_STAGE_LOCK = threading.Lock()
# (session_id, turn_id) -> [stage entry]；settle 时由 _clear_session_stop_stages
# 释放（worker finally / 排队路径 / 强制收尾都会走）。
_SESSION_STOP_STAGES: dict[tuple[str, str], list[dict[str, Any]]] = {}

_ARMED_STOP_WATCHDOGS_LOCK = threading.Lock()
_ARMED_STOP_WATCHDOGS: set[tuple[str, str]] = set()

# 测试用时钟缝隙：watchdog 的 deadline 与轮询比较统一走这里，测试以 fake
# 时钟替换本符号即可推进/回拨时间轴。
_MONOTONIC = time.monotonic

_LOGGER = logging.getLogger(__name__)

#: Public read-only view of the runtime stop reasons. Lifecycle-stop recovery
#: sweeps (knowledge sideflow dead-turn gate) import this to recognize turns
#: killed by a workbench restart/close — those are machine-recoverable, while
#: an operator stop writes the ``user_stops`` chat signal instead (the two
#: paths are mutually exclusive). Do not mutate; it backs ``_RUNTIME_STOP_REASONS``.
RUNTIME_STOP_REASONS = _RUNTIME_STOP_REASONS

# 收割窗口上下文：进程级模块状态（非线程本地、非 contextvars）。user_close
# 的并行收割在新线程里执行各 owner 停止器，域内组件（资料搜集等）可能在任意
# 线程对会话回合发起无 stop_reason 的停止请求；只有模块级状态才能让整条收割
# 链路共享同一个窗口。栈结构支持嵌套（内层退出恢复外层值）。
_RUNTIME_STOP_REASON_LOCK = threading.Lock()
_ACTIVE_RUNTIME_STOP_REASONS: list[str] = []


def active_runtime_stop_reason() -> str:
    """当前收割窗口注入的运行时停止原因；空串表示没有活跃收割上下文。"""
    with _RUNTIME_STOP_REASON_LOCK:
        return _ACTIVE_RUNTIME_STOP_REASONS[-1] if _ACTIVE_RUNTIME_STOP_REASONS else ""


def _push_runtime_stop_reason(reason: str) -> None:
    with _RUNTIME_STOP_REASON_LOCK:
        _ACTIVE_RUNTIME_STOP_REASONS.append(str(reason or "").strip())


def _pop_runtime_stop_reason() -> None:
    with _RUNTIME_STOP_REASON_LOCK:
        if _ACTIVE_RUNTIME_STOP_REASONS:
            _ACTIVE_RUNTIME_STOP_REASONS.pop()


@contextmanager
def runtime_stop_reason_context(reason: str):
    """收割窗口上下文：窗口内无显式 stop_reason 的停止请求继承收割原因。

    退休收割（重启/关闭）触发的进程内停止请求可能不带 stop_reason，若按
    操作者默认文案处理，被杀回合会被永久误标为用户停止（写 ``user_stops``
    信号），证据门随对其 fail-closed。收割是进程级状态：进入窗口后，任何
    无显式原因的停止都继承这里的机器可识别原因，走 ``runtime_stop_requested``
    生命周期事件路径。Nesting-safe：内层退出恢复外层值。
    """
    normalized = str(reason or "").strip()
    _push_runtime_stop_reason(normalized)
    try:
        yield normalized
    finally:
        _pop_runtime_stop_reason()


def _stopped_turn_message(reason: str, *, lang: str, queued: bool = False) -> str:
    s = _service()
    if reason == "electron_user_restart":
        return s.text_for(
            lang,
            zh="本轮因工作台重启中断，尚未开始执行。" if queued else "本轮因工作台重启中断。",
            en="This turn was interrupted by a workbench restart before it started." if queued else "This turn was interrupted by a workbench restart.",
        )
    if reason in {"electron_user_close", "runtime_shutdown"}:
        return s.text_for(
            lang,
            zh="本轮因工作台关闭中断，尚未开始执行。" if queued else "本轮因工作台关闭中断。",
            en="This turn was interrupted by workbench shutdown before it started." if queued else "This turn was interrupted by workbench shutdown.",
        )
    return s.text_for(
        lang,
        zh="本轮已按请求停止，尚未开始执行。" if queued else "本轮已按请求停止。",
        en="This turn was stopped before it started." if queued else "This turn was stopped as requested.",
    )


def _turn_pause_boundary_marker(reason: str, *, lang: str) -> str:
    """Replay marker for a turn that paused at a step boundary.

    The journal replays ``payload.marker`` verbatim as the turn_interrupted
    system message, so this text is the resume instruction the model sees
    after the restart. It must tell the model the in-flight calls finished
    and the pending tool calls never started.
    """

    s = _service()
    return s.text_for(
        lang,
        zh=(
            "<turn_interrupted>\n"
            "上一轮因工作台重启在步骤边界暂停：进行中的模型调用与工具调用已安全完成，"
            "已记录的待执行工具调用尚未开始执行。继续时基于上文已完成的工具结果衔接任务，"
            "不要重复已经完成的工具调用。\n"
            "</turn_interrupted>"
        ),
        en=(
            "<turn_interrupted>\n"
            "The previous turn paused at a step boundary for a workbench restart: "
            "in-flight model and tool calls finished safely, and the recorded pending "
            "tool calls were never started. Continue from the tool results above and "
            "do not repeat completed tool calls.\n"
            "</turn_interrupted>"
        ),
    )


def _get_turn_control_pause_reason(controller: Any | None) -> str:
    """Pending boundary-pause reason for one turn; empty when none applies.

    Stop keeps absolute priority: while a stop is requested the pause is
    never reported, so the agent's stop-first check cannot be shadowed by a
    stale pause request.
    """

    s = _service()
    if controller is None:
        return ""
    snapshot = controller.snapshot()
    if snapshot.get("stopRequested") or not snapshot.get("pauseRequested"):
        return ""
    return str(snapshot.get("pauseReason") or "").strip()


def request_pause_session_turn(
    session_id: str,
    *,
    reason: str = "",
    expected_turn_id: str = "",
) -> bool:
    """Ask the active turn to pause at its next run_loop step boundary.

    This is the cooperative half of the operator-restart harvest: the running
    worker finishes its in-flight model call / tool call and then settles the
    turn through the existing stopped path. It never aborts streams or tools
    and never arms the stop settlement watchdog. Queued turns for the session
    are cancelled immediately so a settled turn cannot hand the worker to a
    queued turn mid-restart. Restart-resume markers are written here (same as
    ``request_stop_session_turn``) so the marker no longer depends on which
    path settles the turn.

    Returns True when a pause request is now pending on the live turn.
    """

    s = _service()
    conversation_id = str(session_id or "").strip()
    if not conversation_id or not s._is_session_running(conversation_id):
        return False
    controller = s._get_session_turn_control(conversation_id)
    if controller is None:
        return False
    normalized_expected_turn_id = str(expected_turn_id or "").strip()
    if normalized_expected_turn_id and normalized_expected_turn_id != controller.turn_id:
        return False
    accepted = controller.request_pause(str(reason or "").strip())
    # 排队轮照旧取消：暂停只作用于当前活动轮，排队的轮不允许在重启窗口里
    # 接管 worker。与 stop 的排队取消共用同一登记点。
    try:
        s._cancel_queued_session_turn(conversation_id, str(controller.turn_id or ""))
    except Exception:
        pass
    normalized_reason = str(reason or "").strip()
    if accepted and normalized_reason in _RESTART_RESUME_REASONS:
        try:
            s.append_restart_resume_pending(conversation_id, str(controller.turn_id or ""))
        except Exception:
            pass
    return accepted


def apply_session_turn_pause_settlement(
    session_id: str,
    result: Any,
    *,
    turn_control: Any | None = None,
    turn_id: str = "",
) -> None:
    """Fold an agent-reported boundary pause into the stopped result.

    The agent records ``turn_pause`` metadata when it unwound at a step
    boundary. The worker calls this right after the agent returns and before
    any stop observation: if a stop has since been requested the pause is
    dropped (the worker's stop path owns the turn), otherwise the result gains
    the ``pause`` payload the persist path embeds into the terminal event, and
    the pre-existing restart stop reason so the recovery candidate and retry
    budget keep hitting the same keys as a hard restart stop.
    """

    s = _service()
    if not isinstance(result, dict):
        return
    controller = turn_control if turn_control is not None else s._get_session_turn_control(session_id)
    normalized_turn_id = str(
        turn_id
        or (str(getattr(controller, "turn_id", "") or "") if controller is not None else "")
    ).strip()
    if s._get_turn_control_stop_reason(controller) or s._get_session_stop_reason(session_id):
        return
    raw_pause = result.get("turn_pause")
    if not isinstance(raw_pause, dict) or not raw_pause:
        return
    reason = str(
        raw_pause.get("reason")
        or (str(getattr(controller, "pause_reason", "") or "") if controller is not None else "")
        or "electron_user_restart"
    ).strip()
    lang = s.get_web_language()
    write_intent = False
    model_selection: dict[str, Any] | None = None
    try:
        from .startup_recovery import interrupted_turn_resume_intent

        intent = interrupted_turn_resume_intent(
            s._load_session_conversation_events_cached(session_id),
            turn_id=normalized_turn_id,
        )
        if isinstance(intent, dict):
            write_intent = bool(intent.get("writeIntent"))
            raw_selection = intent.get("modelSelection")
            if isinstance(raw_selection, dict):
                model_selection = dict(raw_selection)
    except Exception:  # noqa: BLE001 - resume metadata must never break settlement
        write_intent = False
        model_selection = None
    try:
        pending_ids = [
            str(item or "").strip()
            for item in list(raw_pause.get("pendingToolCallIds") or [])
            if str(item or "").strip()
        ]
        iteration = max(0, int(raw_pause.get("iteration") or 0))
    except Exception:  # noqa: BLE001
        pending_ids = []
        iteration = 0
    result["pause"] = {
        "reason": reason,
        "iteration": iteration,
        "pendingToolCallIds": pending_ids,
        "writeIntent": write_intent,
        "modelSelection": model_selection,
        "originalPromptTurnId": normalized_turn_id,
        "pausedAt": s._now_timestamp(),
        "marker": _turn_pause_boundary_marker(reason, lang=lang),
    }
    if not str(result.get("stop_reason") or result.get("stopReason") or "").strip():
        result["stop_reason"] = reason
    result["stop_requested"] = True


def _service():
    from core.web.services import session_service

    return session_service


def _record_session_stop_stage(
    session_id: str,
    turn_id: str,
    stage: str,
    **fields: Any,
) -> None:
    """登记一次停止链路阶段（requested / provider_aborted / ... / forced）。

    进程内阶段登记只服务投影读取（``stopStages``），不承载任何控制流；
    写入失败绝不影响停止本身。settle 时整体清除。
    """

    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    normalized_stage = str(stage or "").strip()
    if not normalized_session_id or not normalized_turn_id or not normalized_stage:
        return
    try:
        timestamp = _service()._now_timestamp()
    except Exception:
        timestamp = ""
    entry: dict[str, Any] = {"stage": normalized_stage, "at": timestamp}
    for key, value in fields.items():
        if value is not None:
            entry[str(key)] = value
    with _STOP_STAGE_LOCK:
        entries = _SESSION_STOP_STAGES.setdefault(
            (normalized_session_id, normalized_turn_id), []
        )
        if len(entries) < _SESSION_STOP_STAGE_MAX_ENTRIES:
            entries.append(entry)


def _session_stop_stages_for_projection(session_id: str, turn_id: str) -> list[dict[str, Any]]:
    """detail 投影读取当前停止轮次的阶段列表（只读副本）。"""

    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    if not normalized_session_id or not normalized_turn_id:
        return []
    with _STOP_STAGE_LOCK:
        entries = _SESSION_STOP_STAGES.get((normalized_session_id, normalized_turn_id))
        return [dict(entry) for entry in list(entries or [])]


def _clear_session_stop_stages(session_id: str, turn_id: str) -> None:
    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    if not normalized_session_id or not normalized_turn_id:
        return
    with _STOP_STAGE_LOCK:
        _SESSION_STOP_STAGES.pop((normalized_session_id, normalized_turn_id), None)


def build_session_stop_breakdown(session_id: str, turn_id: str) -> dict[str, Any]:
    """分段耗时视图：把已登记的停止阶段换算成相邻阶段的时间差。

    只读观测，不参与任何控制流。阶段登记本身已带 ``at`` 时间戳，这里补的是
    人在复盘时真正想知道的那层——「点击停止 → provider 中止 → 工具退出 →
    终态」每一段各花了多久，而不是只有一串时刻。
    """

    entries = _session_stop_stages_for_projection(session_id, turn_id)
    if not entries:
        return {}
    parsed: list[tuple[str, float, dict[str, Any]]] = []
    for entry in entries:
        raw = str(entry.get("at") or "").strip()
        if not raw:
            continue
        try:
            moment = datetime.fromisoformat(raw).timestamp()
        except ValueError:
            continue
        parsed.append((str(entry.get("stage") or "").strip(), moment, dict(entry)))
    if not parsed:
        return {}
    segments = [
        {
            "from": previous_stage,
            "to": stage,
            "ms": max(0, int(round((moment - previous_moment) * 1000))),
        }
        for (previous_stage, previous_moment, _), (stage, moment, _) in zip(parsed, parsed[1:])
    ]
    return {
        "sessionId": str(session_id or "").strip(),
        "turnId": str(turn_id or "").strip(),
        "stageCount": len(parsed),
        "totalMs": max(0, int(round((parsed[-1][1] - parsed[0][1]) * 1000))),
        "segments": segments,
        "stages": [
            {
                **{key: value for key, value in entry.items() if key not in {"stage", "at"}},
                "stage": stage,
                "at": entry.get("at"),
            }
            for stage, _moment, entry in parsed
        ],
    }


def log_session_stop_breakdown(session_id: str, turn_id: str) -> None:
    """轮次 settle 前落一条停止分段耗时日志。

    观测失败绝不影响停止收尾：调用方与这里都做兜底吞异常。日志先于阶段清除
    执行，否则进程内登记一清，这段数据就再也拿不到了。
    """

    try:
        breakdown = build_session_stop_breakdown(session_id, turn_id)
        if not breakdown:
            return
        _LOGGER.info(
            "session_stop_breakdown %s",
            json.dumps(breakdown, ensure_ascii=False, sort_keys=True),
        )
    except Exception:
        return


def _stop_settlement_watchdog_seconds() -> float:
    raw = os.environ.get(_STOP_SETTLEMENT_WATCHDOG_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            return STOP_SETTLEMENT_WATCHDOG_SECONDS
        return value
    return STOP_SETTLEMENT_WATCHDOG_SECONDS


def _stop_turn_settled(session_id: str, controller: Any) -> bool:
    """停止轮次是否已经 settle（终态落定、不再需要 watchdog）。

    三个等价信号任一成立即视为 settle：控制器已释放给用户（排队路径）；
    回合控制登记里已不是同一个控制器对象（worker finally 清理或新轮次
    接管）；运行标记已清除。任何读取异常按 fail-closed 处理为已 settle，
    避免 watchdog 在坏控制器上误升级。
    """

    s = _service()
    try:
        snapshot = controller.snapshot()
    except Exception:
        return True
    if bool(snapshot.get("releasedToUser")):
        return True
    try:
        if s._get_session_turn_control(session_id) is not controller:
            return True
    except Exception:
        return True
    try:
        if not s._is_session_running(session_id):
            return True
    except Exception:
        pass
    return False


def _arm_stop_settlement_watchdog(
    session_id: str,
    controller: Any,
    *,
    turn_id: str,
    lang: str,
) -> None:
    """为已登记 stopRequested 的轮次武装停止收尾 watchdog。

    只在「stop 已登记、settle 归 worker 所有」的路径武装（排队路径同步
    settle，不需要 watchdog）。同一 (session, turn) 只武装一次；重复点击
    停止不会叠加 watchdog。
    """

    budget_seconds = _stop_settlement_watchdog_seconds()
    if budget_seconds <= 0:
        return
    key = (str(session_id or "").strip(), str(turn_id or "").strip())
    if not key[0] or not key[1]:
        return
    with _ARMED_STOP_WATCHDOGS_LOCK:
        if key in _ARMED_STOP_WATCHDOGS:
            return
        _ARMED_STOP_WATCHDOGS.add(key)
    try:
        threading.Thread(
            target=_stop_settlement_watchdog_loop,
            args=(session_id, controller),
            kwargs={
                "turn_id": turn_id,
                "budget_seconds": budget_seconds,
                "lang": lang,
                "key": key,
            },
            name=f"session-stop-watchdog-{key[0]}",
            daemon=True,
        ).start()
    except Exception:
        with _ARMED_STOP_WATCHDOGS_LOCK:
            _ARMED_STOP_WATCHDOGS.discard(key)


def _stop_settlement_watchdog_loop(
    session_id: str,
    controller: Any,
    *,
    turn_id: str,
    budget_seconds: float,
    lang: str,
    key: tuple[str, str],
) -> None:
    """有界等待停止 settle；到点仍未 settle 才升级强制收尾。"""

    try:
        deadline = _MONOTONIC() + budget_seconds
        while True:
            if _stop_turn_settled(session_id, controller):
                return
            if _MONOTONIC() >= deadline:
                _force_settle_stopped_turn(
                    session_id,
                    controller,
                    turn_id=turn_id,
                    budget_seconds=budget_seconds,
                    lang=lang,
                )
                return
            time.sleep(_STOP_SETTLEMENT_WATCHDOG_TICK_SECONDS)
    finally:
        with _ARMED_STOP_WATCHDOGS_LOCK:
            _ARMED_STOP_WATCHDOGS.discard(key)


def _force_settle_stopped_turn(
    session_id: str,
    controller: Any,
    *,
    turn_id: str,
    budget_seconds: float,
    lang: str,
) -> None:
    """watchdog 到点后的强制收尾（仅限用户已明确请求停止的轮次）。

    升级动作按既有机制复用：再次置位 stop event 唤醒 provider abort /
    命令等待者；快照走既有 `_persist_session_interrupted_snapshot`（保住
    部分输出）；bookkeeping 与 worker 终局同构（清运行标记、释放控制器、
    发布 detail）。worker 若在之后才自然结束，其结果会被既有的
    not-current / terminal-event 双守卫丢弃，不会覆盖强制快照。
    每一步独立兜底：强制收尾绝不允许抛异常逃出后台线程。
    """

    s = _service()
    if _stop_turn_settled(session_id, controller):
        return
    try:
        snapshot = controller.snapshot()
    except Exception:
        return
    if not bool(snapshot.get("stopRequested")):
        return
    _record_session_stop_stage(
        session_id,
        turn_id,
        SESSION_STOP_STAGE_FORCED,
        watchdogSeconds=round(float(budget_seconds), 3),
    )
    try:
        s._record_session_turn_lifecycle_event(
            session_id,
            "stop_watchdog_forced",
            turn_id=turn_id,
            outcome="forced",
            fields={
                "watchdogSeconds": round(float(budget_seconds), 3),
                "stopRequestedAt": str(snapshot.get("stopRequestedAt") or ""),
            },
        )
    except Exception:
        _LOGGER.warning("Stop watchdog lifecycle event failed (%s).", session_id)
    # 再次置位：覆盖「事件在极端路径下被消费后未再触发 provider abort」的
    # 残余等待者；幂等。
    stop_event = getattr(controller, "stop_event", None)
    if isinstance(stop_event, threading.Event):
        try:
            stop_event.set()
        except Exception:
            pass
    forced_snapshot = dict(snapshot)
    forced_snapshot["stopForced"] = True
    try:
        s._persist_session_interrupted_snapshot(
            session_id,
            forced_snapshot,
            lang=lang,
        )
    except Exception as exc:
        _LOGGER.warning(
            "Stop watchdog forced snapshot failed (%s): %s", session_id, type(exc).__name__
        )
    try:
        s._set_session_running(session_id, False, turn_id=turn_id)
    except Exception:
        _LOGGER.warning("Stop watchdog running-flag settle failed (%s).", session_id)
    try:
        controller.mark_released_to_user()
    except Exception:
        pass
    try:
        s._clear_session_turn_control(session_id, turn_id=turn_id)
    except Exception:
        pass
    try:
        s._publish_session_detail_snapshot(session_id)
    except Exception:
        pass


def request_stop_session_turn(
    session_id: str,
    *,
    expected_turn_id: str = "",
    fast_ack: bool = False,
    cascade: bool = True,
    stop_reason: str = "",
    freeze_queue: bool = False,
) -> dict:
    """Order stop identity, optional queue hold and settlement against admission.

    The plain stop button freezes follow-ups before waking the worker. Internal
    lifecycle stops and send-now retain their existing queue policy. The same
    admission boundary also fences an idle read against a concurrent new turn.
    """
    s = _service()
    with s._session_submit_admit_lock(str(session_id or "").strip()):
        return _request_stop_session_turn_locked(
            session_id, expected_turn_id=expected_turn_id, fast_ack=fast_ack,
            cascade=cascade, stop_reason=stop_reason, freeze_queue=freeze_queue,
        )


def _latest_turn_admission(s: Any, events: list[Any], *, turn_id: str = "") -> Any | None:
    return next(
        (event for event in reversed(events) if event.turn_id
         and (not turn_id or event.turn_id == turn_id)
         and event.event_type in {s.EVENT_USER_MESSAGE, s.EVENT_TURN_STARTED}),
        None,
    )


def _request_stop_session_turn_locked(
    session_id: str,
    *,
    expected_turn_id: str = "",
    fast_ack: bool = False,
    cascade: bool = True,
    stop_reason: str = "",
    freeze_queue: bool = False,
) -> dict:
    """Interrupt the active web chat turn after optional identity validation.

    Interactive HTTP callers always provide ``expected_turn_id``. Trusted
    internal shutdown paths may omit it to retain explicit stop-current
    behavior.

    ``stop_reason`` is reserved for trusted internal lifecycle callers. Public
    stop requests keep the existing operator-stop reason and signal.

    Signal the controller before any hydration. With ``fast_ack`` the
    running-turn stop is acknowledged without rebuilding session detail: the
    worker owns the stopped snapshot and publishes it once it observes the
    request (provider abort or the next cooperative checkpoint), so the HTTP
    response no longer scales with transcript size or projection congestion.
    Internal callers keep the hydrated-detail response by default.

    With ``cascade`` (the default) the active descendant task subtree — child
    sessions and background tasks registered under this session in the unified
    runtime task registry — is stopped and sealed so late completions cannot
    wake the settled turn. A session without active descendants behaves
    exactly as before.
    """
    s = _service()

    lang = s.get_web_language()
    conversation_id = str(session_id or "").strip()
    if not conversation_id:
        raise s.SessionNotFoundError(s.text_for(lang, zh="未找到当前会话。", en="Session not found."))

    normalized_expected_turn_id = str(expected_turn_id or "").strip()

    def stale_stop_error():
        return s.SessionBusyError(s.text_for(
            lang,
            zh="停止请求对应的轮次已不是当前运行轮次，请刷新后重试。",
            en="The requested turn is no longer the active turn. Refresh and try again.",
        ))

    running = s._is_session_running(conversation_id)
    controller = s._get_session_turn_control(conversation_id)
    controller_was_restored = False
    restored_ledger_sequence = None
    if running and controller is None:
        # Worker cleanup is independent of admission. Recheck the registry
        # before recovering a controller, and never re-register a finished turn.
        with s._RUNNING_SESSIONS_LOCK:
            running = conversation_id in s._RUNNING_SESSION_IDS
            active_turn_id = s._SESSION_ACTIVE_TURN_IDS.get(conversation_id)
        if running:
            if not active_turn_id or (normalized_expected_turn_id and normalized_expected_turn_id != active_turn_id):
                raise stale_stop_error()
            # Admission stays locked, but worker cleanup may run during I/O.
            # Read the native boundary before publishing a recovered controller.
            try:
                journal_sequence = latest_turn_sequence(s.PROJECT_ROOT, conversation_id, strict=True)
            except (OSError, ValueError) as exc:
                raise s.SessionBusyError(s.text_for(
                    lang,
                    zh="暂时无法读取会话记录，请稍后重试停止。",
                    en="The session journal is temporarily unreadable. Try stopping again shortly.",
                )) from exc
            with s._RUNNING_SESSIONS_LOCK:
                running = conversation_id in s._RUNNING_SESSION_IDS
                if running:
                    if s._SESSION_ACTIVE_TURN_IDS.get(conversation_id) != active_turn_id:
                        raise stale_stop_error()
                    controller = s._get_session_turn_control(conversation_id)
                    if controller is None:
                        controller = s._create_session_turn_control(conversation_id, turn_id=active_turn_id)
                        controller_was_restored = True
                        restored_ledger_sequence = journal_sequence
                    elif controller.turn_id != active_turn_id:
                        raise stale_stop_error()
        if controller_was_restored:
            s._record_missing_session_turn_control_recovery(
                conversation_id, controller.turn_id, reused_active_run=True,
            )
    if not running and controller is not None and controller.snapshot().get("releasedToUser"):
        controller = None
    if controller is not None and normalized_expected_turn_id and normalized_expected_turn_id != controller.turn_id:
        raise stale_stop_error()
    queued_turn_cancelled = False
    if not running:
        # 发送到 running 标记之间有一个窗口：消息已经落盘、turn 已经进调度
        # 队列，但会话还没被标记 running。此时只回读 detail 会让停止请求
        # 完全失效——排队 turn 没被取消，worker 空出来照样开跑。先取消
        # 排队 turn。公开请求只取消其目标轮次；无身份的 trusted stop-current
        # 才保留旧的全取消行为。当前 admission 锁阻止新轮次在首读后插入。
        latest_turn_id = ""
        if normalized_expected_turn_id:
            events = s._load_session_conversation_events_cached(conversation_id)
            latest_turn_id = getattr(_latest_turn_admission(s, events), "turn_id", "")
            if (latest_turn_id and latest_turn_id != normalized_expected_turn_id
                    and any(event.turn_id == normalized_expected_turn_id for event in events)):
                raise stale_stop_error()
            if freeze_queue and session_foreign_work_run_block(s, conversation_id, latest_turn_id)[0]:
                raise stale_stop_error()
        queued_turn_cancelled = s._cancel_queued_session_turn(conversation_id, normalized_expected_turn_id)
        if not queued_turn_cancelled:
            if latest_turn_id and latest_turn_id != normalized_expected_turn_id:
                raise stale_stop_error()
            detail = s.get_session_detail(conversation_id)
            if detail is None:
                raise s.SessionNotFoundError(s.text_for(lang, zh="未找到当前会话。", en="Session not found."))
            return detail

    if freeze_queue:
        from .queued_turns import set_session_queue_hold

        set_session_queue_hold(
            conversation_id,
            turn_id=normalized_expected_turn_id or (controller.turn_id if controller is not None else ""),
        )
    if controller is None:
        return {
            "id": conversation_id,
            "currentPhase": "stopped",
            "stopRequested": True,
            "queuedTurnCancelled": True,
        }

    # 原因解析：显式 stop_reason 永远优先；为空且收割窗口活跃且其值属于
    # 运行时停止原因集合 → 继承收割原因（机器可识别，走 runtime 生命周期
    # 事件路径）；两者皆无 → 维持操作者默认文案与 user_stops 信号现状。
    normalized_stop_reason = str(stop_reason or "").strip()
    if not normalized_stop_reason:
        harvest_reason = active_runtime_stop_reason()
        if harvest_reason in _RUNTIME_STOP_REASONS:
            normalized_stop_reason = harvest_reason
    controller.request_stop(
        normalized_stop_reason or s.text_for(
            lang,
            zh="操作者请求停止当前轮。",
            en="The operator requested this turn to stop.",
        )
    )
    stop_snapshot = controller.snapshot()
    if restored_ledger_sequence is not None:
        stop_snapshot["restoredLedgerSequence"] = restored_ledger_sequence
    stop_turn_id = str(stop_snapshot.get("turnId") or controller.turn_id)
    # 停止阶段：请求已登记（fast_ack 与水合路径共用这一步）。
    _record_session_stop_stage(conversation_id, stop_turn_id, SESSION_STOP_STAGE_REQUESTED)
    effective_reason = str(stop_snapshot.get("stopReason") or "").strip()
    if cascade:
        # Explicit cancel of this turn closes the whole descendant subtree:
        # stop each active descendant task and seal its completion
        # notifications so a late return can never wake the settled turn.
        # Failures inside the cascade never fail the user-facing stop.
        try:
            _cascade_stop_descendant_runtime_tasks(
                conversation_id, turn_id=stop_turn_id,
                stop_reason=effective_reason if effective_reason in _RUNTIME_STOP_REASONS else "",
            )
        except Exception:
            pass
    queued_turn_cancelled = queued_turn_cancelled or s._cancel_queued_session_turn(
        conversation_id,
        stop_turn_id,
    )
    if effective_reason in _RUNTIME_STOP_REASONS:
        s._record_session_turn_lifecycle_event(
            conversation_id, "runtime_stop_requested", turn_id=stop_turn_id,
            outcome="requested", fields={"source": effective_reason, "stopReason": effective_reason},
        )
        if effective_reason in _RESTART_RESUME_REASONS:
            # Single write point: every shutdown path that interrupts a turn
            # for a restart reason lands here, so startup recovery gets the
            # same marker whether the stop came from a daemon command, the
            # operator restart harvest, or a runtime shutdown.
            s.append_restart_resume_pending(conversation_id, stop_turn_id)
    else:
        s._record_chat_next_state_signal(
            session_id=conversation_id,
            turn_id=stop_turn_id,
            source="user",
            kind="user_stops",
            polarity="negative",
            mode="directive",
            related_event_code="conversation.user_stop_requested",
            summary=s.text_for(
                lang,
                zh="用户请求停止当前对话轮次。",
                en="The user requested the current chat turn to stop.",
            ),
            metadata={
                "stopReason": stop_snapshot.get("stopReason") or "",
                "stopRequestedAt": stop_snapshot.get("stopRequestedAt") or "",
            },
        )
    if queued_turn_cancelled or controller_was_restored:
        # 内存收尾必须同步：前端要立刻可以再发送，停止阶段也要立刻释放。
        s._set_session_running(conversation_id, False, turn_id=controller.turn_id)
        controller.mark_released_to_user()
        # 排队路径同步 settle：阶段登记随终态一并释放，不留给投影。
        _clear_session_stop_stages(conversation_id, stop_turn_id)
        if fast_ack:
            # 中断快照落盘与投影发布会随 transcript 规模线性变慢，而交互式
            # stop 已经拿到停止确认；落盘交给后台线程，HTTP 不再等投影重建。
            _persist_interrupted_snapshot_async(
                s, conversation_id, stop_snapshot, lang=lang
            )
            return {
                "id": conversation_id,
                "currentPhase": "stopping",
                "stopRequested": True,
                "stopRequestedAt": str(stop_snapshot.get("stopRequestedAt") or ""),
                "activeTurnId": str(stop_snapshot.get("turnId") or controller.turn_id),
            }
        s._persist_session_interrupted_snapshot(
            conversation_id,
            stop_snapshot,
            lang=lang,
        )
    else:
        # settle 归 worker 所有（provider abort 或下一个协作检查点）：武装
        # 停止收尾 watchdog 作为总上界兜底。fast_ack 语义不变——这里只是
        # 后台登记，不改变 202 响应的内容与时序。
        _arm_stop_settlement_watchdog(
            conversation_id,
            controller,
            turn_id=stop_turn_id,
            lang=lang,
        )
        if fast_ack:
            # The controller has the stop request; acknowledge before the
            # worker persists and publishes the authoritative stopped snapshot.
            return {
                "id": conversation_id,
                "currentPhase": "stopping",
                "stopRequested": True,
                "stopRequestedAt": str(stop_snapshot.get("stopRequestedAt") or ""),
                "activeTurnId": str(stop_snapshot.get("turnId") or controller.turn_id),
            }
    next_detail = s.get_session_detail(conversation_id)
    if next_detail is not None:
        s._publish_session_detail_snapshot(conversation_id, detail=next_detail)
        return next_detail
    s._publish_session_detail_snapshot(conversation_id)
    return {
        "id": conversation_id,
        "currentPhase": "stopping",
        "stopRequested": True,
        "activeTurnId": str(stop_snapshot.get("turnId") or controller.turn_id),
    }


def _persist_interrupted_snapshot_async(
    s: Any, session_id: str, snapshot: dict[str, Any], *, lang: str
) -> None:
    """Persist a stopped snapshot off the stop request's critical path.

    ``_persist_session_interrupted_snapshot`` rewrites the transcript snapshot
    and republishes the session projection, both of which grow with transcript
    size. An interactive stop already holds its acknowledgement, so the write
    runs on a daemon thread. The persistence path settles the stopped turn
    even if another turn has since taken ownership of the session.
    """

    def _run() -> None:
        try:
            s._persist_session_interrupted_snapshot(session_id, snapshot, lang=lang)
        except Exception:  # noqa: BLE001 - stop was already acknowledged
            _LOGGER.warning(
                "Interrupted snapshot persist failed for %s", session_id
            )

    threading.Thread(
        target=_run, name="session-stop-persist", daemon=True
    ).start()


def _cascade_stop_descendant_runtime_tasks(
    session_id: str, *, turn_id: str, stop_reason: str = "",
) -> list[dict[str, Any]]:
    """Stop and seal the active descendant task subtree of one session.

    The registry owns the ledger: targets are collected breadth-first via
    ``parentSessionId`` (child-session tasks recurse into their own session
    id, cycle-safe, depth-capped). Each target is sealed before it is stopped
    so its own settle-time return notification is already sealed when it
    fires. Child sessions go through the single-session stop primitive with
    ``cascade=False`` — their own subtree is already part of the collected
    list — while other task kinds get a ledger stop intent (no native worker
    cancel API exists for them yet). Every stopped task is annotated with
    ``cascadeStop`` audit fields and the whole manifest is reported to the
    caller for the session lifecycle event.
    """

    from .. import cli_agent_task_kernel, runtime_task_registry as runtime_tasks

    s = _service()
    root_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    if not root_session_id:
        return []
    store = runtime_tasks.default_store()
    targets = store.collect_cascade_targets(root_session_id)
    owner_session_depths = {root_session_id: 0}
    for target in targets:
        if target.get("kind") == runtime_tasks.KIND_CHILD_SESSION:
            owner_session_depths[str(target.get("taskId") or "").strip()] = int(target.get("cascadeDepth") or 0) + 1
    report: list[dict[str, Any]] = []
    for target in targets:
        task_id = str(target.get("taskId") or "").strip()
        kind = str(target.get("kind") or "").strip()
        entry: dict[str, Any] = {
            "taskId": task_id,
            "kind": kind,
            "cascadeDepth": target.get("cascadeDepth"),
            "stopResult": "",
            "sealed": False,
            "error": "",
        }
        try:
            store.seal_and_request_stop(
                task_id,
                reason=runtime_tasks.SEAL_REASON_PARENT_TURN_CANCELLED,
                turn_id=normalized_turn_id,
                cascaded_from=root_session_id,
                initiator="user",
            )
            entry["sealed"] = True
            if kind == runtime_tasks.KIND_CHILD_SESSION:
                request_stop_session_turn(task_id, cascade=False, stop_reason=stop_reason)
                entry["stopResult"] = "session_stop_requested"
            else:
                entry["stopResult"] = "stop_intent_recorded"
        except Exception as exc:
            entry["error"] = type(exc).__name__
        report.append(entry)
    report.extend(cli_agent_task_kernel.seal_cli_agent_task_notifications(
        owner_session_depths, turn_id=normalized_turn_id, cascaded_from=root_session_id,
    ))
    if not report:
        return []
    try:
        s._record_session_turn_lifecycle_event(
            root_session_id,
            "descendant_cascade_stop",
            turn_id=normalized_turn_id,
            outcome="requested",
            fields={
                "cascadedFrom": root_session_id,
                "targetCount": len(report),
                "targets": report,
            },
        )
    except Exception:
        pass
    return report


def _persist_session_interrupted_snapshot(
    session_id: str,
    stop_snapshot: dict[str, Any],
    *,
    lang: str,
) -> None:
    s = _service()
    reason = str(stop_snapshot.get("stopReason") or "").strip()
    turn_id = str(stop_snapshot.get("turnId") or "").strip()
    if not turn_id:
        raise ValueError("Interrupted snapshot requires a native turn ID.")
    with s._session_submit_admit_lock(session_id):
        events = s._load_session_conversation_events_cached(session_id)
        terminal = next(
            (event for event in reversed(events) if event.turn_id == turn_id and event.event_type in TERMINAL_EVENTS),
            None,
        )
        if terminal is not None and (
            terminal.event_type != s.EVENT_TURN_INTERRUPTED or terminal.status != "stopped"
            or terminal.source not in {_CURRENT_STOP_SNAPSHOT_SOURCE, _SUPERSEDED_STOP_SNAPSHOT_SOURCE}
        ):
            # A newer backend may already own the per-session checkpoint.
            s._clear_session_live_output_memory(session_id, turn_id=turn_id)
            return

        controller = s._get_session_turn_control(session_id)
        active_turn_id = s._current_session_turn_id(session_id)
        latest_admission = _latest_turn_admission(s, events)
        latest_turn_id = getattr(latest_admission, "turn_id", "")
        journal_has_other_turn = bool(latest_turn_id and latest_turn_id != turn_id)
        restored_ledger_sequence = stop_snapshot.get("restoredLedgerSequence")
        if (
            journal_has_other_turn and isinstance(restored_ledger_sequence, int)
            and latest_admission.sequence <= restored_ledger_sequence
            and _latest_turn_admission(s, events, turn_id=turn_id) is None
        ):
            # For a recovered turn without its own admission event, records
            # already present when its registry entry was proven are history.
            journal_has_other_turn = False
        other_turn_owns_session = any(
            identity and identity != turn_id
            for identity in (getattr(controller, "turn_id", ""), active_turn_id)
        ) or journal_has_other_turn
        # A foreign backend publishes its work-run during admission, before
        # a proactive turn's TURN_STARTED event may become visible.
        if (terminal is not None and terminal.source == _SUPERSEDED_STOP_SNAPSHOT_SOURCE) or other_turn_owns_session or (
            not active_turn_id and session_foreign_work_run_block(s, session_id, latest_turn_id)[0]
        ):
            if terminal is None:
                terminal = _append_interrupted_snapshot_terminal(
                    s, session_id, turn_id, stop_snapshot, reason=reason or "user_stop",
                    summary=_stopped_turn_message(reason, lang=lang), source=_SUPERSEDED_STOP_SNAPSHOT_SOURCE,
                )
            _persist_interrupted_snapshot_work_run(s, session_id, terminal)
            # Only this process's overlay belongs to the superseded turn.
            # The newer owner may already have written the shared checkpoint.
            s._clear_session_live_output_memory(session_id, turn_id=turn_id)
            _record_session_stop_stage(
                session_id, turn_id, SESSION_STOP_STAGE_SNAPSHOT_PERSISTED, outcome="superseded",
            )
            return
        previous_assistant = next(
            (event for event in reversed(events) if event.turn_id == turn_id
             and event.event_type == s.EVENT_ASSISTANT_MESSAGE and event.source == _CURRENT_STOP_SNAPSHOT_SOURCE),
            None,
        )
        _persist_current_interrupted_snapshot(
            s, session_id, turn_id, stop_snapshot,
            reason=reason, lang=lang, terminal=terminal, previous_assistant=previous_assistant,
        )


def _append_interrupted_snapshot_terminal(
    s: Any,
    session_id: str,
    turn_id: str,
    stop_snapshot: dict[str, Any],
    *,
    reason: str,
    summary: str,
    source: str,
    queued_before_worker: bool = False,
) -> Any:
    terminal = s._append_session_conversation_event(
        session_id,
        turn_id,
        s.EVENT_TURN_INTERRUPTED,
        status="stopped",
        payload={
            "reason": reason,
            "marker": s.TURN_INTERRUPTED_MARKER,
            "summary": summary,
            **({"stopForced": True} if bool(stop_snapshot.get("stopForced")) else {}),
            **({"queuedBeforeWorker": True} if queued_before_worker else {}),
        },
        source=source,
    )
    if terminal is None:
        raise RuntimeError(f"Interrupted snapshot did not append a terminal event for {turn_id}.")
    return terminal


def _persist_interrupted_snapshot_work_run(s: Any, session_id: str, terminal: Any) -> None:
    # The Journal is authoritative. A retry of our own stop terminal may fill
    # a missing or still-active WorkRun projection and preserves other verdicts.
    existing = s._WORK_RUN_STORE.load_snapshot("chat_turn", terminal.turn_id)
    if existing and resolve_work_run_activity(existing)["outcome"]:
        return
    s._persist_chat_turn_work_run(
        session_id=session_id,
        turn_id=terminal.turn_id,
        status="stopped",
        summary=str(terminal.payload.get("summary") or ""),
        finished_at=terminal.timestamp,
        updated_at=terminal.timestamp,
    )


def _persist_current_interrupted_snapshot(
    s: Any,
    session_id: str,
    turn_id: str,
    stop_snapshot: dict[str, Any],
    *,
    reason: str,
    lang: str,
    terminal: Any | None,
    previous_assistant: Any | None,
) -> None:
    live_state = s._snapshot_session_live_output(session_id)
    if getattr(live_state, "turn_id", "") != turn_id:
        live_state = None
    live_content = s._sanitize_message_content("assistant", getattr(live_state, "content", ""))
    live_thought = s._sanitize_thought_text(getattr(live_state, "thought", ""))
    live_tools = s._normalize_message_tool_calls(getattr(live_state, "tool_calls", []))
    live_feedback_events = s._extract_chat_feedback_events(
        {"feedback_events": getattr(live_state, "feedback_events", [])}, final_status="stopped",
    )
    live_mental = s._normalize_mental_snapshot(getattr(live_state, "mental_snapshot", None))
    queued_before_worker = (
        str(getattr(live_state, "stage", "") or "").strip().lower() == "queued"
        and not live_thought and not live_tools and live_mental is None
    )

    if terminal is not None:
        queued_before_worker = bool(terminal.payload.get("queuedBeforeWorker")) or (
            not previous_assistant and terminal.payload.get("reason") == "queued_before_worker_start"
        )
    elif previous_assistant is not None:
        # An earlier attempt committed the assistant output before its terminal.
        queued_before_worker = False

    stop_text = _stopped_turn_message(reason, lang=lang) + s.text_for(
        lang,
        zh="可发送“继续”恢复这次未完成的任务。",
        en=' Send "continue" to resume the unfinished task.',
    )
    summary = f"{live_content}\n\n{stop_text}".strip() if live_content else stop_text
    if queued_before_worker:
        summary = _stopped_turn_message(reason, lang=lang, queued=True)

    if previous_assistant is not None:
        payload = previous_assistant.payload
        summary = str(payload.get("content") or summary)
        live_thought = str(payload.get("thought") or "")
        live_tools = s._normalize_message_tool_calls(payload.get("toolCalls"))
        live_feedback_events = s._normalize_message_feedback_events(payload.get("feedbackEvents"))
        live_mental = s._normalize_mental_snapshot(payload.get("mentalSnapshot"))
    if terminal is not None:
        summary = str(terminal.payload.get("summary") or summary)
        reason = str(terminal.payload.get("reason") or reason)

    # Read runtime history before appending the stop reply so the continuation
    # builder sees each assistant message once, including on a retry.
    messages = s._session_ledger_visible_messages(session_id, for_runtime=True)
    assistant_entry = None
    if not queued_before_worker:
        assistant_entry = s._make_chat_message(
            "assistant", summary, live_tools, thought=live_thought,
            feedback_events=live_feedback_events, mental_snapshot=live_mental,
            metadata={"turnId": turn_id},
        )
        if previous_assistant is None and terminal is None:
            s._append_session_reasoning_item_if_needed(
                session_id, turn_id, live_thought, source=_CURRENT_STOP_SNAPSHOT_SOURCE,
            )
            s._append_missing_canonical_result_items(session_id, turn_id, assistant_entry)
            assistant = s._append_session_conversation_event(
                session_id,
                turn_id,
                s.EVENT_ASSISTANT_MESSAGE,
                status="stopped",
                payload={
                    "content": summary,
                    "thought": live_thought,
                    "toolCalls": live_tools,
                    "feedbackEvents": live_feedback_events,
                    **({"mentalSnapshot": live_mental} if live_mental else {}),
                },
                source=_CURRENT_STOP_SNAPSHOT_SOURCE,
            )
            if assistant is None:
                raise RuntimeError(f"Interrupted snapshot did not append assistant output for {turn_id}.")

    if terminal is None:
        terminal = _append_interrupted_snapshot_terminal(
            s, session_id, turn_id, stop_snapshot, summary=summary,
            reason=reason or ("queued_before_worker_start" if queued_before_worker else "user_stop"),
            source=_CURRENT_STOP_SNAPSHOT_SOURCE, queued_before_worker=queued_before_worker,
        )

    stopped_at = (
        str(stop_snapshot.get("stopRequestedAt") or "").strip() if queued_before_worker else ""
    ) or terminal.timestamp
    state_updated = False
    next_active_task = None
    with s._CHAT_STATE_LOCK:
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, session_id)
        if conversation is not None and conversation.get("last_turn_terminal_turn_id") != turn_id:
            if queued_before_worker:
                conversation["runtime_notices"] = s._append_session_runtime_notice(
                    conversation.get("runtime_notices") or conversation.get("runtimeNotices") or [],
                    {
                        "kind": "turn_stopped",
                        "level": "info",
                        "message": summary,
                        "timestamp": stopped_at,
                        "source": "conversation.turn_stopped_before_start",
                        "turnId": turn_id,
                        "previousStatus": "queued",
                    },
                )
            else:
                stopped_result = {
                    "status": "stopped",
                    "summary": summary,
                    "raw_output": summary,
                    "thought": live_thought,
                    "stop_requested": True,
                    "stop_reason": reason,
                    "outcome": "progress",
                    "recommended_next_action": s.text_for(
                        lang,
                        zh="发送“继续”以恢复停止前的现场。",
                        en='Send "continue" to resume from the stopped point.',
                    ),
                    "tool_call_count": len(live_tools),
                    "tool_trace": live_tools,
                    "feedback_events": live_feedback_events,
                }
                previous_task = s._normalize_session_active_task(
                    conversation.get("active_task") or conversation.get("activeTask")
                )
                history = messages if previous_assistant is not None else [*messages, assistant_entry]
                next_active_task = s._build_session_active_task(
                    session_id, stopped_result, history, existing_task=previous_task,
                )
                s._set_or_clear_session_active_task(conversation, next_active_task)
                conversation.pop("messages", None)
            # An idle session can have an explicitly stopped terminal outcome.
            conversation["last_turn_status"] = "ready"
            conversation["last_turn_terminal_turn_id"] = turn_id
            conversation["last_turn_terminal_reason"] = s._terminal_reason_for_turn("ready", stop_requested=True)
            conversation["updated_at"] = stopped_at
            s.save_session_chat_state(s.PROJECT_ROOT, session_id, conversation)
            state_updated = True

    _persist_interrupted_snapshot_work_run(s, session_id, terminal)
    s._clear_session_live_output(session_id, turn_id=turn_id)
    if state_updated and queued_before_worker:
        s._record_session_turn_lifecycle_event(
            session_id, "queued_stop_not_persisted", turn_id=turn_id, outcome="stopped",
            fields={"reason": "queued_before_worker_start", "messageCount": len(messages)},
        )
    elif state_updated and assistant_entry is not None:
        s._record_session_cycle_message(
            session_id, assistant_entry, event="assistant_interrupted", status="stopped", active_task=next_active_task,
        )
    _record_session_stop_stage(
        session_id, turn_id, SESSION_STOP_STAGE_SNAPSHOT_PERSISTED,
        outcome="queued" if queued_before_worker else "persisted",
    )


def _append_stale_turn_interruption_if_session_inactive(
    session_id: str,
    turn_id: str,
    *,
    reason: str,
) -> Any | None:
    """Close a stale ledger turn only while no live turn can become active.

    Session detail hydration may start reconciliation just before a new submit
    marks the same session active.  Serialize the final liveness check with the
    running-session transition so reconciliation can never terminate that new
    turn after observing an older process-local snapshot.
    """
    s = _service()

    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    with s._RUNNING_SESSIONS_LOCK:
        if (
            normalized_session_id in s._RUNNING_SESSION_IDS
            or str(s._SESSION_ACTIVE_TURN_IDS.get(normalized_session_id) or "").strip()
        ):
            return None
        return s.append_conversation_event(
            s.PROJECT_ROOT,
            normalized_session_id,
            normalized_turn_id,
            s.EVENT_TURN_INTERRUPTED,
            status="interrupted",
            payload={
                "reason": str(reason or "process_restarted").strip() or "process_restarted",
                "marker": s.TURN_INTERRUPTED_MARKER,
            },
            source="session_service",
        )


def _build_auto_continue_paused_result(
    result: Any,
    visible_result: dict[str, Any] | None,
    turn_count: int,
    *,
    pause_reason: str = "internal_auto_continue_not_authorized",
    status: str = "needs_continue",
    fallback_visible: str = "",
    internal_auto_continue_blocked: bool = True,
    reached_limit: bool = False,
) -> Any:
    s = _service()
    if not isinstance(result, dict):
        return result
    merged = s._merge_continuation_visible_result(dict(result), visible_result)
    visible = s._visible_reply_summary_candidate(merged) if isinstance(merged, dict) else ""
    if not visible:
        visible = fallback_visible or "本轮还没有形成最终回答，已保留当前执行进度；发送“继续”可衔接上一轮继续。"
    paused = dict(merged)
    metadata = dict(paused.get("metadata") or {}) if isinstance(paused.get("metadata"), dict) else {}
    metadata.update(
        {
            "continuation_turn_count": turn_count,
            "internal_auto_continue_blocked": bool(internal_auto_continue_blocked),
            "continuation_pause_reason": str(pause_reason or "").strip() or "internal_auto_continue_not_authorized",
        }
    )
    if reached_limit:
        metadata["continuation_limit_reached"] = True
    else:
        metadata.pop("continuation_limit_reached", None)
    paused["metadata"] = metadata
    paused["status"] = str(status or "").strip() or "needs_continue"
    paused["outcome"] = "progress"
    paused["task_outcome"] = "progress"
    paused["recommended_next_action"] = paused.get("recommended_next_action") or "继续当前会话目标并汇总已有工具结果。"
    paused["summary"] = visible
    paused["raw_output"] = visible
    return paused


def _build_stopped_turn_result(reason: str) -> dict[str, Any]:
    return {
        "status": "stopped",
        "summary": "",
        "raw_output": "",
        "stop_requested": True,
        "stop_reason": str(reason or "").strip(),
        "tool_call_count": 0,
        "tool_trace": [],
    }
