"""Process-local ConversationStore lifecycle for the live session directory.

The store is the session-index control plane. Turn transcripts stay in
``turn_journal.jsonl``. This module never imports historical conversations.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from core.chat.conversation_store import ConversationStore


logger = logging.getLogger(__name__)

_RUNTIME_LOCK = threading.RLock()
_READY = threading.Event()
_READY.set()
_LEGACY_DISCARD_IN_PROGRESS = threading.Event()
_STORE: ConversationStore | None = None
_PROJECT_ROOT: Path | None = None
_STATUS: SessionDirectoryRuntimeStatus | None = None
_GENERATION = 0
STARTING_WAIT_SECONDS = 30.0
# List/query may briefly hold a first request so one that races the store
# publish returns real data instead of an artificial empty page. The store is
# measured to publish ~8s after lifespan, so no sub-8s wait converts the very
# first boot-racing request; this bound only wins for requests arriving near
# readiness while staying far below the 30s STARTING_WAIT_SECONDS hang. The
# bootstrap payload's ``directoryReady`` bit is the primary gate; this is the
# backstop for callers that bypass it.
LIST_QUERY_STARTUP_WAIT_SECONDS = 1.5
# Boot-time store bootstrap runs alongside route-module imports; the previous
# 5s writer/import timeouts turned that contention into a dead directory store
# (observed as ``Session directory store failed to start (TimeoutError)``).
DIRECTORY_BOOTSTRAP_TIMEOUT_SECONDS = 30.0
DIRECTORY_BUSY_TIMEOUT_MS = 5000


@dataclass(frozen=True)
class SessionDirectoryRuntimeStatus:
    """Bounded startup result; it never includes session content or local paths."""

    status: str
    schema_version: int = 0
    discarded_legacy: bool = False
    discarded_session_count: int = 0
    imported_agent_count: int = 0
    migrated_legacy: bool = False
    migrated_session_count: int = 0
    migration_backup_created: bool = False
    degraded_reasons: tuple[str, ...] = ()
    error_type: str = ""


def conversation_store_path(project_root: Path) -> Path:
    from core.infrastructure import developer_sandbox

    return developer_sandbox.sandboxed_workspace_path(
        Path(project_root),
        "chat",
        "conversations.sqlite3",
    )


def is_directory_store_open() -> bool:
    with _RUNTIME_LOCK:
        return bool(_STORE is not None and getattr(_STORE, "_open", False))


def is_directory_ready() -> bool:
    """True unless the runtime is mid-startup; unknown or idle counts as ready.

    First-paint consumers read this from the bootstrap payload to hold the
    session index until the store can answer with real data instead of the
    startup empty page. Every terminal phase (ready/degraded/failed/stopped)
    opens the gate so a broken startup can never wedge the frontend forever.
    """

    with _RUNTIME_LOCK:
        status = _STATUS
    return status is None or status.status != "starting"


def is_legacy_discard_in_progress() -> bool:
    return _LEGACY_DISCARD_IN_PROGRESS.is_set()


def directory_store_project_root() -> Path | None:
    with _RUNTIME_LOCK:
        return _PROJECT_ROOT


def get_open_directory_store() -> ConversationStore | None:
    with _RUNTIME_LOCK:
        if _STORE is None or not getattr(_STORE, "_open", False):
            return None
        return _STORE


@dataclass(frozen=True)
class SessionDirectoryStorePin:
    """An existing publication identity, without opening or owning its store."""

    store: ConversationStore
    project_root: Path
    generation: int


def pin_open_directory_store(project_root: Path) -> SessionDirectoryStorePin | None:
    """Observe one project/store/generation binding under the lifecycle lock."""
    root = Path(project_root).resolve()
    with _RUNTIME_LOCK:
        if _STORE is None or not getattr(_STORE, "_open", False):
            return None
        if _PROJECT_ROOT != root:
            raise ValueError("Directory store project binding mismatch")
        return SessionDirectoryStorePin(_STORE, root, _GENERATION)


def directory_store_pin_is_current(pin: SessionDirectoryStorePin) -> bool:
    """Check for close/reopen or root changes after a read-only observation."""
    with _RUNTIME_LOCK:
        return (_STORE is pin.store and _PROJECT_ROOT == pin.project_root
                and _GENERATION == pin.generation and bool(getattr(_STORE, "_open", False)))


def current_directory_runtime_status() -> SessionDirectoryRuntimeStatus | None:
    with _RUNTIME_LOCK:
        return _STATUS


def should_skip_directory_runtime_for_pytest() -> bool:
    import os
    import sys

    return bool(os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules)


def begin_directory_startup() -> int:
    """Mark the directory as starting so list/query wait instead of reading JSON."""

    global _GENERATION, _STATUS
    with _RUNTIME_LOCK:
        _GENERATION += 1
        generation = _GENERATION
        _STATUS = SessionDirectoryRuntimeStatus(status="starting")
        _READY.clear()
        return generation


def _generation_is_current(generation: int) -> bool:
    with _RUNTIME_LOCK:
        return generation == _GENERATION


def _discard_published_store(store: ConversationStore, *, timeout: float) -> None:
    """Detach and close this store only if it is still the published instance."""

    global _STORE, _PROJECT_ROOT
    with _RUNTIME_LOCK:
        if _STORE is not store:
            return
        _STORE = None
        _PROJECT_ROOT = None
    store.close(timeout=timeout)


def wait_for_directory_startup(*, timeout: float | None = None) -> str:
    """Return the runtime phase after waiting out an in-flight startup.

    ``starting`` means the wait timed out and callers must not fall back to
    ``chat_state`` (that would flash discarded sessions).
    """

    with _RUNTIME_LOCK:
        status = _STATUS
    if status is None or status.status != "starting":
        return status.status if status is not None else "idle"
    _READY.wait(STARTING_WAIT_SECONDS if timeout is None else timeout)
    with _RUNTIME_LOCK:
        status = _STATUS
    if status is None:
        return "idle"
    return status.status


def _run_startup_stage(
    stage: str,
    generation: int,
    operation: Callable[[], Any],
    *,
    skipped: bool = False,
) -> Any:
    """Run one startup stage and emit bounded, content-free timing events."""

    started_at = perf_counter()
    base_fields = {"stage": stage, "generation": generation}
    _record(
        f"session_directory.runtime.stage.{stage}.started",
        outcome="started",
        fields=base_fields,
    )
    if skipped:
        _record(
            f"session_directory.runtime.stage.{stage}.finished",
            outcome="skipped",
            fields={**base_fields, "durationMs": max(0, int((perf_counter() - started_at) * 1000))},
        )
        return None
    try:
        result = operation()
    except Exception as exc:  # noqa: BLE001 - preserve the stage error for startup failure handling
        _record(
            f"session_directory.runtime.stage.{stage}.finished",
            outcome="failed",
            level="warning",
            fields={
                **base_fields,
                "durationMs": max(0, int((perf_counter() - started_at) * 1000)),
                "errorType": type(exc).__name__,
            },
        )
        raise
    _record(
        f"session_directory.runtime.stage.{stage}.finished",
        outcome="completed",
        fields={
            **base_fields,
            "durationMs": max(0, int((perf_counter() - started_at) * 1000)),
        },
    )
    return result


def _fail_directory_startup(
    generation: int,
    exc: Exception,
    *,
    store: ConversationStore | None,
) -> SessionDirectoryRuntimeStatus:
    """Fail only the active generation and keep cleanup errors secondary."""

    global _STORE, _PROJECT_ROOT, _STATUS
    cleanup_store: ConversationStore | None = None
    with _RUNTIME_LOCK:
        current_generation = generation == _GENERATION
        store_is_published = store is not None and _STORE is store
        if current_generation:
            cleanup_store = store if store is not None else _STORE
            if cleanup_store is not None and _STORE is cleanup_store:
                _STORE = None
                _PROJECT_ROOT = None
        elif store is not None and not store_is_published:
            cleanup_store = store
    cleanup_error_type = ""
    if cleanup_store is not None:
        try:
            cleanup_store.close()
        except Exception as cleanup_exc:  # noqa: BLE001 - cleanup must not replace the startup cause
            cleanup_error_type = type(cleanup_exc).__name__

    status = SessionDirectoryRuntimeStatus(
        status="failed",
        error_type=type(exc).__name__,
    )
    with _RUNTIME_LOCK:
        if generation != _GENERATION:
            current = False
        else:
            if _STORE is store:
                _STORE = None
                _PROJECT_ROOT = None
            _STATUS = status
            _READY.set()
            current = True
    if not current:
        return SessionDirectoryRuntimeStatus(status="superseded")

    if cleanup_error_type:
        logger.warning(
            "Session directory store failed to start (%s; cleanup %s).",
            type(exc).__name__,
            cleanup_error_type,
        )
    else:
        logger.warning("Session directory store failed to start (%s).", type(exc).__name__)
    fields = {"errorType": type(exc).__name__}
    if cleanup_error_type:
        fields["cleanupErrorType"] = cleanup_error_type
    _record(
        "session_directory.runtime.failed",
        outcome="failed",
        level="warning",
        fields=fields,
    )
    return status


def _publish_directory_store(
    generation: int,
    project_root: Path,
    store: ConversationStore,
) -> bool:
    global _STORE, _PROJECT_ROOT
    with _RUNTIME_LOCK:
        if generation != _GENERATION:
            return False
        _STORE = store
        _PROJECT_ROOT = project_root
        return True


def _close_startup_store_safely(store: ConversationStore) -> None:
    try:
        store.close(timeout=5)
    except Exception as exc:  # noqa: BLE001 - superseded cleanup cannot fail the newer startup
        logger.debug("Superseded session directory store cleanup failed (%s).", type(exc).__name__)


def initialize_session_directory_runtime(
    *,
    project_root: Path,
    migrate_legacy_chat_state: bool = True,
    attach_only: bool = False,
    generation: int | None = None,
) -> SessionDirectoryRuntimeStatus:
    """Open the production directory store for one project root.

    Tests must pass an isolated ``project_root``. This function does not fall
    back to the operator Documents tree when the caller omits a root.

    In an independent research process, attach_only requires the existing
    directory and skips agent import, legacy migration and direct-session restore.

    Bootstrap order matters: the store is published as soon as ``open``
    succeeds, and the agent import / legacy migration / direct-session restore
    steps run afterwards as best effort; their exceptions degrade the runtime
    status instead of taking the directory read path down. Stage elapsed times
    are diagnostic only, and the ready status is published after these hooks
    finish.
    """

    global _STORE, _PROJECT_ROOT, _STATUS
    if generation is None:
        generation = begin_directory_startup()
    store: ConversationStore | None = None
    try:
        def import_conversation_store():
            from core.chat.conversation_store import ConversationStore

            return ConversationStore

        ConversationStoreClass = _run_startup_stage(
            "conversation_store_import",
            generation,
            import_conversation_store,
        )
        root = _run_startup_stage(
            "project_root_resolve",
            generation,
            lambda: Path(project_root).resolve(),
        )
        with _RUNTIME_LOCK:
            if generation != _GENERATION:
                return SessionDirectoryRuntimeStatus(status="superseded")
            previous_store = _STORE
            _STORE = None
            _PROJECT_ROOT = None
        if previous_store is None:
            _run_startup_stage(
                "previous_store_close",
                generation,
                lambda: None,
                skipped=True,
            )
        else:
            _run_startup_stage(
                "previous_store_close",
                generation,
                lambda: previous_store.close(timeout=5),
            )

        if not _generation_is_current(generation):
            return SessionDirectoryRuntimeStatus(status="superseded")
        store_path = _run_startup_stage(
            "store_path_resolve",
            generation,
            lambda: conversation_store_path(root),
        )
        if attach_only and not store_path.is_file():
            raise FileNotFoundError("Existing session directory required")
        store = _run_startup_stage(
            "store_construction",
            generation,
            lambda: ConversationStoreClass(
                store_path,
                busy_timeout_ms=DIRECTORY_BUSY_TIMEOUT_MS,
            ),
        )
        if not _generation_is_current(generation):
            _close_startup_store_safely(store)
            return SessionDirectoryRuntimeStatus(status="superseded")
        metadata = _run_startup_stage(
            "store_open",
            generation,
            lambda: store.open(writer_timeout=DIRECTORY_BOOTSTRAP_TIMEOUT_SECONDS),
        )

        # Publish the usable store before best-effort bootstrap steps so list and
        # query reads never queue behind agent import or legacy migration.
        published = _run_startup_stage(
            "store_publish",
            generation,
            lambda: _publish_directory_store(generation, root, store),
        )
        if not published:
            _close_startup_store_safely(store)
            return SessionDirectoryRuntimeStatus(status="superseded")
    except Exception as exc:  # noqa: BLE001 - every pre-open failure becomes a terminal state
        return _fail_directory_startup(generation, exc, store=store)

    imported_agent_count = 0
    migrated_legacy = False
    migrated_session_count = 0
    migration_backup_created = False
    degraded_reasons: list[str] = []
    try:
        if not _generation_is_current(generation):
            _discard_published_store(store, timeout=5)
            return SessionDirectoryRuntimeStatus(status="superseded")
        imported_agent_count = _run_startup_stage(
            "agent_import",
            generation,
            lambda: _import_agent_snapshots(store, root),
            skipped=attach_only,
        ) or 0
    except Exception as exc:  # noqa: BLE001 - degrade, never fail the read path
        degraded_reasons.append(f"agent_import:{type(exc).__name__}")
        logger.warning(
            "Session directory agent import degraded (%s).",
            type(exc).__name__,
        )
    if migrate_legacy_chat_state and not attach_only:
        try:
            if not _generation_is_current(generation):
                _discard_published_store(store, timeout=5)
                return SessionDirectoryRuntimeStatus(status="superseded")
            (
                migrated_legacy,
                migrated_session_count,
                migration_backup_created,
            ) = _run_startup_stage(
                "legacy_migration",
                generation,
                lambda: _migrate_legacy_chat_state_once(store, root),
            )
        except Exception as exc:  # noqa: BLE001 - degrade, never fail the read path
            degraded_reasons.append(f"legacy_migration:{type(exc).__name__}")
            logger.warning(
                "Session directory legacy migration degraded (%s).",
                type(exc).__name__,
            )
    else:
        _run_startup_stage(
            "legacy_migration",
            generation,
            lambda: None,
            skipped=True,
        )
    try:
        if not _generation_is_current(generation):
            _discard_published_store(store, timeout=5)
            return SessionDirectoryRuntimeStatus(status="superseded")
        _run_startup_stage(
            "direct_session_restore",
            generation,
            lambda: _restore_missing_personal_direct_sessions(root),
            skipped=attach_only,
        )
    except Exception as exc:  # noqa: BLE001 - degrade, never fail the read path
        degraded_reasons.append(f"direct_restore:{type(exc).__name__}")
        logger.warning(
            "Session directory direct-session restore degraded (%s).",
            type(exc).__name__,
        )

    status = SessionDirectoryRuntimeStatus(
        status="degraded" if degraded_reasons else "ready",
        schema_version=int(metadata.get("schemaVersion") or 0),
        imported_agent_count=imported_agent_count,
        migrated_legacy=migrated_legacy,
        migrated_session_count=migrated_session_count,
        migration_backup_created=migration_backup_created,
        degraded_reasons=tuple(degraded_reasons),
    )
    if degraded_reasons:
        _record(
            "session_directory.runtime.degraded",
            outcome="degraded",
            level="warning",
            fields={
                "schemaVersion": status.schema_version,
                "importedAgentCount": imported_agent_count,
                "migratedLegacy": migrated_legacy,
                "migratedSessionCount": migrated_session_count,
                "degradedReasons": list(degraded_reasons),
            },
        )
    else:
        _record(
            "session_directory.runtime.ready",
            outcome="started",
            fields={
                "schemaVersion": status.schema_version,
                "importedAgentCount": imported_agent_count,
                "migratedLegacy": migrated_legacy,
                "migratedSessionCount": migrated_session_count,
                "migrationBackupCreated": migration_backup_created,
            },
        )
    with _RUNTIME_LOCK:
        if generation != _GENERATION or _STORE is not store:
            published = False
        else:
            _STATUS = status
            _READY.set()
            published = True
    if not published:
        _discard_published_store(store, timeout=5)
        return SessionDirectoryRuntimeStatus(status="superseded")
    return status


def shutdown_session_directory_runtime(*, timeout: float = 5, mark_stopped: bool = True) -> None:
    global _GENERATION, _STORE, _PROJECT_ROOT, _STATUS
    with _RUNTIME_LOCK:
        _GENERATION += 1
        store = _STORE
        _STORE = None
        _PROJECT_ROOT = None
        if mark_stopped:
            if _STATUS is not None:
                _STATUS = SessionDirectoryRuntimeStatus(status="stopped")
            _READY.set()
    if store is not None:
        store.close(timeout=timeout)


def _import_agent_snapshots(store: ConversationStore, project_root: Path) -> int:
    from core.chat.conversation_store import LegacyAgentConfigImporter
    from core.web.services import agent_directory_service

    if agent_directory_service.PROJECT_ROOT != project_root:
        agent_directory_service.PROJECT_ROOT = project_root
    registry_path = agent_directory_service.registry_path()
    if not registry_path.exists():
        return 0
    result = LegacyAgentConfigImporter(store.repository).import_file(
        registry_path,
        timeout=DIRECTORY_BOOTSTRAP_TIMEOUT_SECONDS,
    )
    return int(result.get("created") or 0) + int(result.get("revised") or 0) + int(
        result.get("reused") or 0
    )


def _migrate_legacy_chat_state_once(
    store: ConversationStore,
    project_root: Path,
) -> tuple[bool, int, bool]:
    """Import legacy JSON once without deleting sessions or turn journals."""

    from core.chat.conversation_store import LegacyChatStateImporter
    from core.ui.chat_state import chat_state_path, formal_chat_state_path

    existing_count = store.repository.get_existing_chat_state_session_count()
    if existing_count is not None:
        return False, existing_count, False
    source_path = chat_state_path(project_root)
    if not source_path.exists() and source_path != formal_chat_state_path(project_root):
        source_path = formal_chat_state_path(project_root)
    _LEGACY_DISCARD_IN_PROGRESS.set()
    try:
        if source_path.exists():
            result = LegacyChatStateImporter(store.repository).import_file(
                source_path,
                project_root=project_root,
            )
            count = int(result.get("conversationCount") or 0)
            backup_created = bool(result.get("backupPath"))
        else:
            result = store.repository.replace_chat_state(
                {
                    "version": 1,
                    "active_conversation_id": "",
                    "updated_at": "",
                    "conversations": [],
                }
            ).result(timeout=DIRECTORY_BOOTSTRAP_TIMEOUT_SECONDS)
            count = int(result.get("conversationCount") or 0)
            backup_created = False
        _record(
            "session_directory.legacy.migrated",
            outcome="completed",
            fields={
                "migratedSessionCount": count,
                "backupCreated": backup_created,
            },
        )
        return True, count, backup_created
    finally:
        _LEGACY_DISCARD_IN_PROGRESS.clear()


def _restore_missing_personal_direct_sessions(project_root: Path) -> int:
    """Bind empty personal chat Agents to a Store-backed direct session.

    Team-private Agents stay with system-team bootstrap. This must not call
    ``get_session_detail``; ``ensure_agent_direct_session`` returns a lightweight
    payload after the cutover.
    """

    from core.web.services import agent_directory_service
    from core.web.services import session_service as session_svc

    if agent_directory_service.PROJECT_ROOT != project_root:
        agent_directory_service.PROJECT_ROOT = project_root
    previous_root = session_svc.PROJECT_ROOT
    session_svc.PROJECT_ROOT = project_root
    restored = 0
    try:
        state = agent_directory_service.load_state()
        hidden_kinds = {
            agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT,
            agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN,
        }
        for agent in state.get("agents") or []:
            if not isinstance(agent, dict):
                continue
            if str(agent.get("status") or "active").strip().lower() == "archived":
                continue
            if str(agent.get("directSessionId") or "").strip():
                continue
            agent_id = str(agent.get("agentId") or "").strip()
            if not agent_id:
                continue
            metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
            kind = str(
                agent.get("conversationIndexKind") or metadata.get("conversationIndexKind") or ""
            ).strip()
            if kind in hidden_kinds:
                continue
            primary_mode = str(agent.get("primaryMode") or "").strip().lower()
            role_key = str(agent.get("roleKey") or "").strip()
            if primary_mode not in {"", "chat"} or role_key:
                continue
            try:
                session_svc.ensure_agent_direct_session(
                    agent_id=agent_id,
                    title=str(agent.get("displayName") or "").strip(),
                    created_by="session_directory_direct_restore",
                    conversation_index_kind=(
                        kind or agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
                    ),
                )
                restored += 1
            except Exception as exc:  # noqa: BLE001 - one Agent must not block directory startup
                logger.debug(
                    "Session directory skipped restoring a personal direct session (%s).",
                    type(exc).__name__,
                )
    except Exception as exc:  # noqa: BLE001 - restore is best effort after store startup
        logger.warning(
            "Session directory could not restore missing personal direct sessions (%s).",
            type(exc).__name__,
        )
        restored = 0
    finally:
        session_svc.PROJECT_ROOT = previous_root
    if restored:
        _record(
            "session_directory.runtime.directs_restored",
            outcome="completed",
            fields={"restoredCount": restored},
        )
    return restored


def _record(
    event_code: str,
    *,
    outcome: str,
    level: str = "info",
    fields: dict[str, Any] | None = None,
) -> None:
    try:
        record_runtime_scene_event(
            "conversation",
            "session_directory",
            event_code,
            level=level,
            outcome=outcome,
            message="Session directory store lifecycle event.",
            fields=fields or {},
            lifecycle=True,
            # Stage pairs remain durable component evidence. A successful
            # sub-step must not start a package scan alongside initial reads;
            # readiness and warning/failure events retain normal projection.
            refresh_package_if_due=not (
                event_code.startswith("session_directory.runtime.stage.")
                and level == "info" and outcome in {"started", "completed", "skipped"}
            ),
        )
    except Exception as exc:  # noqa: BLE001 - diagnostics must not change directory state
        logger.debug("Session directory runtime-scene event failed: %s", type(exc).__name__)


def record_runtime_scene_event(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Resolve runtime-scene diagnostics only after directory work starts."""

    from ..runtime_scene_service import record_runtime_scene_event as record_event

    return record_event(*args, **kwargs)
