"""Repair registered research-task projections outside read-only request paths."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.infrastructure import developer_sandbox
from . import runtime_task_registry, session_service
from .team_workflow import research_project_agent_tasks as tasks

logger = logging.getLogger(__name__)

# 反查不到账本依据的注册表行超过该年龄后按 stale 收口；环境变量可覆盖，
# 解析失败或非正值回退默认（镜像 work_run_store.STALE_SNAPSHOT_GRACE 的常量风格）。
STALE_GRACE_ENV_VAR = "VIBELUTION_RUNTIME_TASK_STALE_GRACE_HOURS"
DEFAULT_STALE_GRACE_HOURS = 24.0


@dataclass(frozen=True)
class _BusinessTaskLookup:
    """账本反查结果；只有 absent_confirmed 可作为 stale 收口依据。"""

    located: dict[str, Any] | None = None
    absent_confirmed: bool = False


def _stale_grace_hours() -> float:
    raw = str(os.environ.get(STALE_GRACE_ENV_VAR) or "").strip()
    if raw:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 0.0
        if value > 0:
            return value
    return DEFAULT_STALE_GRACE_HOURS


def _parse_iso_utc(raw: str) -> datetime | None:
    normalized = str(raw or "").strip().replace("Z", "+00:00")
    if not normalized:
        return None
    try:
        stamp = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _row_exceeds_stale_grace(snapshot: dict[str, Any]) -> bool:
    """行龄 = now -（updatedAt，缺失时依次回退 startedAt / createdAt）。

    时间戳全部无法解析时保守视为未超龄：没有年龄证据就不收口。
    """

    deadline = datetime.now(timezone.utc) - timedelta(hours=_stale_grace_hours())
    for key in ("updatedAt", "startedAt", "createdAt"):
        stamp = _parse_iso_utc(str(snapshot.get(key) or ""))
        if stamp is not None:
            return stamp < deadline
    return False


def _research_task_store_scan_root() -> Path:
    """兜底扫描的 teams 根，与 research_project_agent_tasks._store_path 同一布局。"""

    return developer_sandbox.formal_workspace_path(session_service.PROJECT_ROOT, "teams")


def _subdirectories(path: Path) -> list[Path]:
    # Path.glob silently skips inaccessible directories. Only a missing
    # directory is proof that it contains no ledger.
    try:
        with os.scandir(path) as entries:
            return sorted(Path(entry.path) for entry in entries if entry.is_dir())
    except FileNotFoundError:
        return []


def _scan_research_task_store_for_task(
    task_id: str,
) -> tuple[dict[str, Any] | None, bool]:
    """绑定缺失时按 taskId 精确扫描各团队账本文件（纯读，不新造路径逻辑）。

    布局镜像 ``research_projects.resolve_research_project_workspace_root``：
    ``teams/<team>/research_projects/<project>/workspace/<store>``，legacy
    默认项目直接落在 ``teams/<team>/<store>``。第二个返回值表示扫描是否完整；
    任一候选文件读取失败时返回 False，避免把暂时异常当成“账本不存在”。
    """

    normalized = str(task_id or "").strip()
    if not normalized:
        return None, False
    try:
        base = _research_task_store_scan_root()
        teams = _subdirectories(base)
        file_name = tasks.TASK_STORE_FILE_NAME
        paths = [
            project / "workspace" / file_name
            for team in teams
            for project in _subdirectories(team / "research_projects")
        ]
        paths.extend(team / file_name for team in teams)
    except Exception:
        return None, False
    scan_complete = True
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            scan_complete = False
            continue
        if not isinstance(payload, dict):
            scan_complete = False
            continue
        raw_tasks = payload.get("tasks")
        if not isinstance(raw_tasks, list):
            scan_complete = False
            continue
        for item in raw_tasks:
            if not isinstance(item, dict) or not str(item.get("taskId") or "").strip():
                scan_complete = False
                continue
            if str(item.get("taskId") or "").strip() != normalized:
                continue
            try:
                normalized_task = tasks._normalize_task(item)
            except Exception:
                scan_complete = False
                continue
            from core.web.services.team_workflow.research_projects import (
                LEGACY_PROJECT_ID,
            )

            parts = path.relative_to(base).parts
            return {
                "teamId": parts[0],
                "researchProjectId": (
                    parts[2] if len(parts) >= 4 else LEGACY_PROJECT_ID
                ),
                "task": normalized_task,
            }, scan_complete
    return None, scan_complete


def _business_store_is_readable_for_absence(
    team_id: str, project_id: str,
) -> bool:
    """目标账本未返回任务时，再确认该文件本身可读且结构有效。"""

    try:
        path = tasks._store_path(team_id, project_id)
        try:
            path.stat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(payload, dict):
        return False
    raw_tasks = payload.get("tasks")
    return isinstance(raw_tasks, list)


def _read_canonical_business_task(
    team_id: str, project_id: str, task_id: str,
) -> dict[str, Any] | None:
    """Read one canonical task, isolating unrelated malformed sibling entries."""

    try:
        domain = tasks._read_store(team_id, project_id)
    except Exception:
        domain = None
    if domain is not None:
        return next(
            (
                item
                for item in domain["tasks"]
                if str(item.get("taskId") or "").strip() == task_id
            ),
            None,
        )
    try:
        path = tasks._store_path(team_id, project_id)
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    raw_tasks = payload.get("tasks")
    if not isinstance(raw_tasks, list):
        return None
    for item in raw_tasks:
        if not isinstance(item, dict):
            continue
        if str(item.get("taskId") or "").strip() != task_id:
            continue
        try:
            return tasks._normalize_task(item)
        except Exception:
            return None
    return None


def _lookup_business_task_for_row(snapshot: dict[str, Any]) -> _BusinessTaskLookup:
    """按 taskId 反查业务账本，并区分已确认缺失与暂时读取异常。"""

    task_id = str(snapshot.get("taskId") or "").strip()
    if not task_id:
        return _BusinessTaskLookup()
    team_id = str(snapshot.get("teamId") or "")
    project_id = str(snapshot.get("researchProjectId") or "")
    lookup_error = False
    if not (team_id and project_id):
        try:
            row = session_service.load_session_chat_state(
                session_service.PROJECT_ROOT,
                str(snapshot.get("sourceSessionId") or ""),
            ) or {}
            binding = row.get("experiment_binding") or row.get("experimentBinding") or {}
            team_id = str(binding.get("teamId") or "")
            project_id = str(binding.get("researchProjectId") or "")
        except Exception:
            lookup_error = True
    located: dict[str, Any] | None = None
    if team_id and project_id:
        try:
            with tasks._TASK_LOCK:
                domain = tasks._read_store(team_id, project_id)
            matched = next(
                (
                    item
                    for item in domain["tasks"]
                    if str(item.get("taskId") or "").strip() == task_id
                ),
                None,
            )
            if matched is not None:
                located = {
                    "teamId": team_id,
                    "researchProjectId": project_id,
                    "task": matched,
                }
            elif not _business_store_is_readable_for_absence(team_id, project_id):
                lookup_error = True
        except Exception:
            lookup_error = True
    if located is None:
        scanned, scan_complete = _scan_research_task_store_for_task(task_id)
        if scanned is not None:
            located = scanned
        if not scan_complete:
            lookup_error = True
    return _BusinessTaskLookup(
        located=located,
        absent_confirmed=located is None and not lookup_error,
    )


def _closeout_registered_research_task_rows(
    store: runtime_task_registry.RuntimeTaskStore,
    *,
    should_stop: Callable[[], bool],
    unresolved_reasons: dict[str, str],
    row_snapshots: dict[str, dict[str, Any]],
    lookup_results: dict[str, _BusinessTaskLookup],
) -> tuple[int, int]:
    """先收口扫描：账本已终态且不再需要 session reconcile 的行立即落终态。

    只处理 kind=research_task 的 active 行，其他 kind 一律不动。账本仍在
    跑、或仍可能被 session 真相升级裁决（incomplete / turn 未终态）的行保
    留给既有实验绑定对账；只有确认账本缺失的行使用 ledger_not_found，
    暂时读取异常与身份不符分别保留其他未决原因。
    """

    checked = repaired = 0
    for snapshot in store.active_task_states():
        if should_stop():
            break
        if snapshot.get("kind") != runtime_task_registry.KIND_RESEARCH_TASK:
            continue
        task_id = str(snapshot.get("taskId") or "").strip()
        if not task_id:
            continue
        row_snapshots[task_id] = snapshot
        lookup = _lookup_business_task_for_row(snapshot)
        lookup_results[task_id] = lookup
        located = lookup.located
        if located is None:
            unresolved_reasons[task_id] = (
                "ledger_not_found" if lookup.absent_confirmed else "ledger_lookup_error"
            )
            continue
        business = located["task"]
        business_status = str(business.get("status") or "")
        if not runtime_task_registry.is_terminal_status(business_status):
            continue  # 账本仍在跑，交给既有对账流程。
        if tasks._task_needs_session_reconciliation(business):
            continue  # 仍可能被 session 真相升级，保留给 reconcile。
        if runtime_task_registry.is_terminal_status(str(snapshot.get("status") or "")):
            continue
        if not tasks._registry_row_accepts_business_terminal(
            snapshot, str(business.get("sessionId") or "")
        ):
            unresolved_reasons[task_id] = "identity_mismatch"
            continue
        try:
            with tasks._TASK_LOCK:
                if should_stop():
                    break
                current_row = store.get_task(task_id) or {}
                if not current_row or current_row != snapshot:
                    continue
                current_business = _read_canonical_business_task(
                    located["teamId"], located["researchProjectId"], task_id,
                )
                if current_business is None or current_business != business:
                    continue
                if (
                    not runtime_task_registry.is_terminal_status(
                        str(current_business.get("status") or "")
                    )
                    or tasks._task_needs_session_reconciliation(current_business)
                    or runtime_task_registry.is_terminal_status(
                        str(current_row.get("status") or "")
                    )
                    or not tasks._registry_row_accepts_business_terminal(
                        current_row, str(current_business.get("sessionId") or "")
                    )
                ):
                    continue
                tasks._publish_runtime_task_status(
                    located["teamId"], located["researchProjectId"], current_business,
                )
                landed = store.get_task(task_id) or {}
                if landed and not runtime_task_registry.is_terminal_status(
                    str(landed.get("status") or "")
                ):
                    # _publish_runtime_task_status 内部已兜底一次；这里再核对，
                    # 仍非终态则直写业务终态。
                    tasks._backstop_registry_row_terminal(
                        store, located["teamId"], located["researchProjectId"],
                        current_business, landed,
                    )
        except Exception:
            unresolved_reasons[task_id] = "closeout_error"
            continue
        final_row = store.get_task(task_id) or {}
        if final_row and runtime_task_registry.is_terminal_status(
            str(final_row.get("status") or "")
        ):
            checked += 1
            repaired += 1
            tasks._service()._record_workflow_event(
                "research_project_agent_task_registry_recovered",
                located["teamId"],
                fields={"researchProjectId": located["researchProjectId"],
                        "checked": 1, "closeout": True},
                outcome="accepted",
            )
    return checked, repaired


def _mark_stale_unresolved_rows(
    store: runtime_task_registry.RuntimeTaskStore,
    *,
    unresolved_reasons: dict[str, str],
    row_snapshots: dict[str, dict[str, Any]],
    should_stop: Callable[[], bool],
) -> int:
    """仅将确认缺少账本且超过宽限期的僵尸行按 stale 收口。"""

    staled = 0
    for task_id, reason in sorted(unresolved_reasons.items()):
        if should_stop():
            break
        if reason != "ledger_not_found":
            continue
        snapshot = row_snapshots.get(task_id)
        if snapshot is None or not _row_exceeds_stale_grace(snapshot):
            continue
        current = store.get_task(task_id) or {}
        if not current or runtime_task_registry.is_terminal_status(
            str(current.get("status") or "")
        ):
            continue  # 行已被其他路径收口，不得用 stale 覆盖既有终态。
        try:
            lookup = _lookup_business_task_for_row(snapshot)
        except Exception as exc:
            logger.warning(
                "Runtime research task stale recheck failed (taskId=%s, %s).",
                task_id, type(exc).__name__,
            )
            continue
        if lookup.located is not None or not lookup.absent_confirmed:
            continue
        try:
            landed = store.mark_task_terminal(
                task_id,
                status="stale",
                reason="registry_stale_reconcile",
                precondition=lambda row, expected=snapshot: row == expected,
            )
        except Exception as exc:
            logger.warning(
                "Runtime research task stale close-out failed (taskId=%s, %s).",
                task_id, type(exc).__name__,
            )
            continue
        if landed:
            staled += 1
            logger.warning(
                "Runtime research task row closed as stale (taskId=%s, "
                "unresolved=%s, graceHours=%s).",
                task_id, reason, _stale_grace_hours(),
            )
    return staled


def reconcile_registered_research_tasks_once(
    *, should_stop: Callable[[], bool] = lambda: False, rebuild_index: bool = False,
) -> dict[str, int]:
    """Use the active index, exact task identity, Journal and existing business verdict.

    Legacy registry rows recover their project pointer from the bound Session's
    experiment binding. No title matching, guessed success or Session mutation.
    """
    store = runtime_task_registry.default_store()
    if should_stop():
        return {"checked": 0, "repaired": 0, "unresolved": 0}
    if rebuild_index:
        store.reconcile_index()
    unresolved_reasons: dict[str, str] = {}
    row_snapshots: dict[str, dict[str, Any]] = {}
    business_lookups: dict[str, _BusinessTaskLookup] = {}
    # 先收口：账本已终态的存量僵尸行立即落终态，不依赖实验绑定对账
    # 是否把它们纳入 reconcile 目标集。
    checked, repaired = _closeout_registered_research_task_rows(
        store, should_stop=should_stop,
        unresolved_reasons=unresolved_reasons, row_snapshots=row_snapshots,
        lookup_results=business_lookups,
    )
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for snapshot in store.active_task_states():
        if should_stop():
            break
        if snapshot.get("kind") != runtime_task_registry.KIND_RESEARCH_TASK:
            continue
        task_id = str(snapshot.get("taskId") or "").strip()
        if not task_id:
            continue
        lookup = business_lookups.get(task_id)
        if lookup is None or row_snapshots.get(task_id) != snapshot:
            lookup = _lookup_business_task_for_row(snapshot)
            business_lookups[task_id] = lookup
            row_snapshots[task_id] = snapshot
        if lookup.located is None:
            unresolved_reasons[task_id] = (
                "ledger_not_found" if lookup.absent_confirmed else "ledger_lookup_error"
            )
            continue
        team_id = str(lookup.located.get("teamId") or "")
        project_id = str(lookup.located.get("researchProjectId") or "")
        if not (team_id and project_id):
            unresolved_reasons[task_id] = "binding_missing"
            continue
        groups.setdefault((team_id, project_id), []).append(snapshot)

    for (team_id, project_id), snapshots in groups.items():
        if should_stop():
            break
        try:
            # Verify pointers against the business store before any reconcile.
            with tasks._TASK_LOCK:
                if should_stop():
                    break
                domain = tasks._read_store(team_id, project_id)
                matched = [task for task in domain["tasks"] if any(
                    task.get("taskId") == row.get("taskId")
                    and task.get("sessionId") == row.get("sourceSessionId")
                    and (not row.get("sourceTurnId")
                         or row["sourceTurnId"] == (task.get("turn") or {}).get("turnId"))
                    for row in snapshots
                )]
                matched_task_ids = {task.get("taskId") for task in matched}
                for row in snapshots:
                    row_id = str(row.get("taskId") or "").strip()
                    if row_id in matched_task_ids:
                        continue
                    unresolved_reasons[row_id] = "business_identity_mismatch"
                if not matched:
                    continue
                checked += len(matched)
                if should_stop():
                    break
                tasks.reconcile_research_project_agent_task_statuses(
                    team_id, project_id, should_stop=should_stop,
                )
                latest = tasks._read_store(team_id, project_id)
                matched_ids = {task["taskId"] for task in matched}
                for task in latest["tasks"]:
                    if should_stop():
                        break
                    if task.get("taskId") in matched_ids:
                        # Also repairs a crash after business commit but before
                        # registry publication, including already terminal tasks.
                        tasks._publish_runtime_task_status(team_id, project_id, task)
                for task_id in matched_ids:
                    unresolved_reasons.pop(task_id, None)
                group_repaired = sum(
                    (store.get_task(row["taskId"]) or {}).get("status") != row.get("status")
                    for row in snapshots if row.get("taskId") in matched_ids
                )
                repaired += group_repaired
            if group_repaired:
                tasks._service()._record_workflow_event(
                    "research_project_agent_task_registry_recovered", team_id,
                    fields={"researchProjectId": project_id, "checked": len(matched)},
                    outcome="accepted",
                )
        except Exception as exc:
            for row in snapshots:
                unresolved_reasons[str(row.get("taskId") or "").strip()] = "group_error"
            logger.warning("Research task recovery deferred (%s).", type(exc).__name__)
    repaired += _mark_stale_unresolved_rows(
        store, unresolved_reasons=unresolved_reasons,
        row_snapshots=row_snapshots, should_stop=should_stop,
    )
    # 反查不到账本依据的行不再无声吞掉：带 taskId 与原因留一条 warning。
    if unresolved_reasons:
        logger.warning(
            "Research task reconciliation left %d registry row(s) unresolved: %s",
            len(unresolved_reasons),
            "; ".join(
                f"{task_id or '(anonymous)'}={reason}"
                for task_id, reason in sorted(unresolved_reasons.items())
            ),
        )
    return {"checked": checked, "repaired": repaired, "unresolved": len(unresolved_reasons)}


async def run_research_task_recovery(
    *, startup_jobs: Any, session_recovery: Any, interval_seconds: float = 30.0,
) -> None:
    """Reattach authorized competition controllers once, then reconcile task records."""
    await asyncio.shield(session_recovery)
    if not startup_jobs.should_stop():
        try:
            from .team_workflow.kaggle.control import recover_active

            await startup_jobs.run_sync(
                "kaggle-controller-recovery", recover_active,
                teams_root=_research_task_store_scan_root(), should_stop=startup_jobs.should_stop,
            )
        except (OSError, RuntimeError, ValueError, ImportError) as exc:
            logger.warning("Kaggle recovery unavailable (%s).", type(exc).__name__)
    if not startup_jobs.should_stop():
        try:
            from .team_workflow.kaggle.santa_data import recover_active as recover_downloads

            await startup_jobs.run_sync(
                "kaggle-download-recovery", recover_downloads,
                teams_root=_research_task_store_scan_root(), should_stop=startup_jobs.should_stop,
            )
        except (OSError, RuntimeError, ValueError, ImportError) as exc:
            logger.warning("Santa data recovery unavailable (%s).", type(exc).__name__)
    iteration = 0
    while not startup_jobs.should_stop():
        try:
            iteration += 1
            await startup_jobs.run_sync(
                f"research-task-reconcile-{iteration}",
                reconcile_registered_research_tasks_once,
                should_stop=startup_jobs.should_stop,
                rebuild_index=iteration % 10 == 1,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Research task recovery will retry (%s).", type(exc).__name__)
        await asyncio.sleep(max(0.01, interval_seconds))
