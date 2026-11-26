"""Periodic frontend auto-switch: repoint the serving release without a restart.

After a frontend-only merge, ``scripts/task_closeout.py`` publishes a fresh
active release (``_publish_post_merge_frontend_build``) but the running
backend keeps serving the release it pinned at startup.  This module owns the
runtime side of closing that gap automatically:

A small forever-loop started from ``web_workbench_lifespan`` wakes up every
``CHECK_INTERVAL_SECONDS``, cheaply probes whether the pinned serving release
differs from the active release pointer (two small file reads), and only then
calls :func:`core.web.services.frontend_switch.switch_frontend_to_active_release`
— which re-runs the full triple safety gate (build-source commits recorded,
no ``backend`` bucket change since the running commit, target release
complete) and rolls back on any failure.  When the gate refuses, the loop
does nothing: that state genuinely needs a backend restart.

Safety contract:

- The same ``(serving, target)`` pair switches at most once per process.
- A failed or refused attempt backs off for ``FAILURE_RETRY_INTERVAL_SECONDS``
  before the next attempt, so a persistent refusal never turns into a hot
  retry loop.
- The first pass waits ``INITIAL_DELAY_SECONDS`` after startup so route
  mounting, the startup fingerprint write and the first UI volley settle
  before any switch is considered.
- The runtime-scene event carries only the switch status and the two release
  identifiers — never paths, tokens, or any other environment detail.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from core.web.services.code_freshness import read_running_code_fingerprint
from core.web.services.frontend_switch import (
    SWITCH_STATUS_ALREADY_CURRENT,
    SWITCH_STATUS_SWITCHED,
    switch_frontend_to_active_release,
)

logger = logging.getLogger(__name__)

# Startup grace: route mount, the startup fingerprint snapshot and the first
# UI request volley all settle before the first switch is even considered.
INITIAL_DELAY_SECONDS = 120.0
# Steady-state period between staleness probes.  The probe itself is two small
# file reads; 300s keeps a merged-and-published release at most ~5 minutes away
# from an open workbench without any meaningful idle cost.
CHECK_INTERVAL_SECONDS = 300.0
# Minimum gap between a refused/failed switch attempt and the next one.  The
# refusal states are genuinely "needs a restart" verdicts, so retrying sooner
# only burns the safety-gate's git reads.
FAILURE_RETRY_INTERVAL_SECONDS = 600.0

SCENE_COMPONENT = "frontend_auto_switch"
SCENE_PHASE = "periodic_check"
SCENE_EVENT_SWITCHED = "switched"

# Result statuses of one probe pass (this module's own vocabulary, distinct
# from the switch function's statuses carried through in ``switch``).
PASS_STATUS_IDLE = "idle"  # serving == active (or unknown): nothing to do
PASS_STATUS_SKIPPED_PAIR = "skipped_already_switched"
PASS_STATUS_BACKOFF = "backoff"
PASS_STATUS_SWITCH = "switch"  # delegate switched; result in ``switch``
PASS_STATUS_REFUSED = "refused"  # safety gate refused; restart is the safe path
PASS_STATUS_ERROR = "error"


def _default_monotonic() -> float:
    return time.monotonic()


@dataclass
class FrontendAutoSwitchState:
    """Per-process memory behind the at-most-once / backoff contract."""

    switched_pairs: set[tuple[str, str]] = field(default_factory=set)
    last_failure_at: float | None = None
    last_failure_reason: str = ""

    def failure_backoff_active(
        self, *, failure_retry_interval: float, clock: Callable[[], float]
    ) -> bool:
        if self.last_failure_at is None:
            return False
        return (clock() - self.last_failure_at) < float(failure_retry_interval)

    def record_failure(self, reason: str, *, clock: Callable[[], float]) -> None:
        self.last_failure_at = clock()
        self.last_failure_reason = str(reason or "")


def read_serving_and_active_release(project_root: Path | str) -> tuple[str, str]:
    """Cheap probe: pinned serving release vs active release pointer.

    Two small file reads (fingerprint JSON + active pointer JSON); empty
    strings mean "unknown" and the caller treats that as nothing to do — the
    switch function's own gate is the authority for the real decision.
    """
    root = Path(project_root)
    fingerprint = read_running_code_fingerprint(root) or {}
    serving = str(fingerprint.get("servingFrontendRelease") or "").strip()
    active = ""
    try:
        from core.launcher.frontend_build import active_release_path

        pointer = json.loads(active_release_path(root).read_text(encoding="utf-8"))
        if isinstance(pointer, dict):
            active = str(pointer.get("release") or "").strip()
    except (OSError, ValueError, TypeError, ImportError):
        active = ""
    return serving, active


def _record_switched_scene_event(*, from_release: str, to_release: str) -> None:
    """Best-effort runtime-scene record; only status and release identifiers."""
    from core.web.services.runtime_scene.record import record_runtime_scene_event_quietly

    record_runtime_scene_event_quietly(
        SCENE_COMPONENT,
        SCENE_PHASE,
        SCENE_EVENT_SWITCHED,
        message="frontend serving release auto-switched to the active release",
        level="info",
        outcome="success",
        fields={
            "status": SWITCH_STATUS_SWITCHED,
            "fromRelease": from_release,
            "toRelease": to_release,
            "trigger": "periodic_check",
        },
    )


def auto_switch_once(
    *,
    app: Any,
    project_root: Path | str,
    state: FrontendAutoSwitchState | None = None,
    clock: Callable[[], float] = _default_monotonic,
) -> dict[str, Any]:
    """One probe + maybe switch.  Never raises; failures come back as payloads.

    This is the unit-testable body of the periodic loop: a fake ``app`` plus a
    temporary project root drive it without touching any real product state.
    """
    root = Path(project_root)
    resolved_state = state if state is not None else FrontendAutoSwitchState()
    serving_release, active_release = read_serving_and_active_release(root)
    if not serving_release or not active_release or serving_release == active_release:
        return {
            "status": PASS_STATUS_IDLE,
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    if (serving_release, active_release) in resolved_state.switched_pairs:
        # At-most-once per pair.  Normally unreachable (a successful switch
        # rewrites the fingerprint so the probe goes quiet), but it also guards
        # the failed-fingerprint-persistence path from re-switching.
        return {
            "status": PASS_STATUS_SKIPPED_PAIR,
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    if resolved_state.failure_backoff_active(
        failure_retry_interval=FAILURE_RETRY_INTERVAL_SECONDS, clock=clock
    ):
        return {
            "status": PASS_STATUS_BACKOFF,
            "servingRelease": serving_release,
            "activeRelease": active_release,
            "lastFailureReason": resolved_state.last_failure_reason,
        }
    try:
        result = switch_frontend_to_active_release(app=app, project_root=root)
    except Exception as exc:  # noqa: BLE001 - a probe pass must never break the loop
        resolved_state.record_failure(f"{type(exc).__name__}: {exc}", clock=clock)
        logger.warning(
            "frontend auto-switch attempt failed (%s: %s); will retry after backoff",
            type(exc).__name__,
            str(exc)[:200],
        )
        return {
            "status": PASS_STATUS_ERROR,
            "servingRelease": serving_release,
            "activeRelease": active_release,
            "reason": f"{type(exc).__name__}: {exc}",
        }
    status = str(result.get("status") or "")
    if status == SWITCH_STATUS_SWITCHED:
        switched_from = str(result.get("switchedFrom") or serving_release)
        resolved_state.switched_pairs.add((switched_from, active_release))
        resolved_state.last_failure_at = None
        resolved_state.last_failure_reason = ""
        logger.info(
            "frontend auto-switch moved the serving release %s -> %s "
            "(no backend restart needed; refresh the page to pick it up)",
            switched_from,
            active_release,
        )
        _record_switched_scene_event(from_release=switched_from, to_release=active_release)
        return {
            "status": PASS_STATUS_SWITCH,
            "switch": result,
            "servingRelease": active_release,
            "activeRelease": active_release,
            "switchedFrom": switched_from,
        }
    if status == SWITCH_STATUS_ALREADY_CURRENT:
        # The probe reads the fingerprint file; the switch gate reads the
        # in-memory pinned state.  In-memory wins: nothing to move.
        return {
            "status": PASS_STATUS_IDLE,
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    # restart_required / unavailable: the safety gate refused.  Nothing is
    # mutated by definition, but the next attempt waits out the backoff.
    reason = str(result.get("reason") or "")
    resolved_state.record_failure(reason, clock=clock)
    logger.info(
        "frontend auto-switch refused (%s); a backend restart is the safe path "
        "for this state; next attempt after backoff",
        reason or status,
    )
    return {
        "status": PASS_STATUS_REFUSED,
        "switch": result,
        "servingRelease": serving_release,
        "activeRelease": active_release,
        "reason": reason,
    }


def resolve_auto_switch_project_root() -> Path:
    """Same resolution as the startup fingerprint writer (workspace root first)."""
    return Path(
        str(os.environ.get("VIBELUTION_WORKSPACE_ROOT") or Path(__file__).resolve().parents[3])
    ).resolve()


async def run_frontend_auto_switch_forever(
    *,
    app: Any,
    project_root: Path | str | None = None,
    startup_jobs: Any = None,
    initial_delay: float = INITIAL_DELAY_SECONDS,
    interval: float = CHECK_INTERVAL_SECONDS,
    pytest_guard: Callable[[], bool] | None = None,
) -> None:
    """Forever loop: probe every ``interval`` seconds, switch when safe.

    Skipped entirely under pytest (same guard family as the other lifespan
    loops); unit tests drive :func:`auto_switch_once` directly instead.
    """
    from core.web.services.session.directory_runtime import should_skip_directory_runtime_for_pytest

    guard = pytest_guard if pytest_guard is not None else should_skip_directory_runtime_for_pytest
    if guard():
        return
    root = Path(project_root) if project_root is not None else resolve_auto_switch_project_root()
    state = FrontendAutoSwitchState()
    await asyncio.sleep(max(0.01, float(initial_delay)))
    iteration = 0
    while True:
        try:
            if startup_jobs is None:
                await asyncio.to_thread(
                    auto_switch_once, app=app, project_root=root, state=state
                )
            else:
                iteration += 1
                await startup_jobs.run_sync(
                    f"frontend-auto-switch-{iteration}",
                    auto_switch_once,
                    app=app,
                    project_root=root,
                    state=state,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad pass must not kill the loop
            logger.warning(
                "frontend auto-switch pass failed (%s); continuing.", type(exc).__name__
            )
        await asyncio.sleep(max(0.01, float(interval)))


__all__ = [
    "CHECK_INTERVAL_SECONDS",
    "FAILURE_RETRY_INTERVAL_SECONDS",
    "FrontendAutoSwitchState",
    "INITIAL_DELAY_SECONDS",
    "PASS_STATUS_BACKOFF",
    "PASS_STATUS_ERROR",
    "PASS_STATUS_IDLE",
    "PASS_STATUS_REFUSED",
    "PASS_STATUS_SKIPPED_PAIR",
    "PASS_STATUS_SWITCH",
    "SCENE_COMPONENT",
    "auto_switch_once",
    "read_serving_and_active_release",
    "resolve_auto_switch_project_root",
    "run_frontend_auto_switch_forever",
]
