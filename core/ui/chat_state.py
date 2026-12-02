# -*- coding: utf-8 -*-
"""chat 模式的轻量状态落盘与恢复。"""

from __future__ import annotations

import contextvars
import copy
import json
import shutil
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any, Callable

from core.infrastructure import developer_sandbox
from core.infrastructure.file_lock import cross_process_file_lock
from core.chat.session_catalog import (
    CATALOG_GLOBAL_DIRTY_SESSION_ID,
    notify_session_catalog_dirty,
)
from core.logging import debug as _debug_logger
from core.orchestration.output_boundary import (
    sanitize_assistant_thought_text,
    sanitize_assistant_visible_text,
)


CHAT_STATE_VERSION = 1
DEFAULT_CHAT_CONVERSATION_ID = "default"
DEFAULT_CHAT_CONVERSATION_TITLE = "默认对话"
UNFINISHED_SESSION_RUNTIME_STATUSES = frozenset({"queued", "running", "stopping"})
# The transaction body legitimately holds the lock across bounded store
# budgets (a 5s writer result plus a 5s store close) that stretch on a loaded
# machine, and the pre-helper implementation blocked without any bound. 180s
# keeps the old patience for slow-but-alive holders while a truly hung holder
# still surfaces as TimeoutError (pytest's 300s per-test cap backstops tests).
_CHAT_STATE_LOCK_TIMEOUT_SECONDS = 180.0

# --- Session runtime read cache -------------------------------------------------
#
# ``load_session_chat_state`` backs per-turn reads (worker perception-source
# detection, collaboration-mode load, prompt-snapshot reuse, thinking-budget
# scope, persist paths). A chat turn issues several of these reads between
# writes, and each uncached read opens a store reader plus a SQLite query and
# JSON decode. The cache is validated by a (write epoch, store file signature)
# pair:
#
# * epoch: bumped by every write issued through this module, so same-process
#   write-then-read sequences never observe a stale row even if the OS file
#   timestamps lag the commit.
# * signature: (mtime_ns, size) of the SQLite main db and its WAL sidecar,
#   stat'ed BEFORE the repository read and re-stat'ed after it. Only a read
#   bracketed by two identical signatures may populate the cache, so any
#   committed write (this process or an external one using the cross-process
#   lock, which changes the db or WAL files) forces a reload, and a standalone
#   store's open/checkpoint/close churn can never be mistaken for a stable
#   state. Entries therefore can only miss unnecessarily, never return a stale
#   payload. Outside a live/borrowed store each read opens a fresh store, so
#   the cache is effectively active only where it pays off: the service process
#   (live directory store) and explicit ``borrow_chat_state_store`` blocks.
#
# Callers mutate returned dicts (read-modify-write through save_session_chat_state),
# so hits return a deep copy of the cached payload; misses cache a deep copy
# and return the repository object unchanged. Rows are small (~1 KB) because
# transcripts live in the conversation ledger, not in the runtime row.
_SESSION_STATE_READ_CACHE_LOCK = threading.Lock()
_SESSION_STATE_READ_CACHE: dict[tuple[str, str], tuple[int, tuple[tuple[int, int], ...], dict[str, Any] | None]] = {}
_SESSION_STATE_READ_CACHE_MAX_ENTRIES = 256
_CHAT_STATE_WRITE_EPOCH = 0


def chat_state_path(project_root: Path) -> Path:
    return developer_sandbox.sandboxed_workspace_path(project_root, "chat", "chat_state.json")


def formal_chat_state_path(project_root: Path) -> Path:
    return developer_sandbox.formal_workspace_path(project_root, "chat", "chat_state.json")


def chat_state_lock_path(project_root: Path) -> Path:
    return chat_state_path(project_root).with_name(".chat_state.lock")


@contextmanager
def chat_state_transaction(
    project_root: Path, *, timeout: float | None = _CHAT_STATE_LOCK_TIMEOUT_SECONDS,
):
    """Serialize chat-state load/mutate/save sequences across threads and processes.

    The shared helper keeps the historical ``.chat_state.lock`` sidecar and adds
    a bounded wait plus the seed-after-lock discipline: seeding the lock byte
    before taking the OS lock let two first-time writers race a write into the
    byte range the other process had already locked, which Windows surfaces as
    ``PermissionError``.
    """

    with cross_process_file_lock(
        chat_state_path(project_root),
        lock_path=chat_state_lock_path(project_root),
        timeout=timeout,
    ):
        yield


def normalize_chat_tool_calls(value: Any) -> list[str | dict[str, Any]]:
    tool_calls: list[str | dict[str, Any]] = []
    for item in list(value or []):
        name = ""
        if isinstance(item, dict):
            function_block = item.get("function") or {}
            if not isinstance(function_block, dict):
                function_block = {}
            name = str(
                item.get("name")
                or item.get("tool_name")
                or item.get("toolName")
                or function_block.get("name")
                or ""
            ).strip()
            if name:
                normalized: dict[str, Any] = {"name": name}
                for key in (
                    "callId",
                    "id",
                    "tool_call_id",
                    "toolCallId",
                    "status",
                    "summary",
                    "arguments",
                    "args",
                    "argKeys",
                    "result",
                    "resultPreview",
                    "result_preview",
                    "resultType",
                    "result_type",
                    "resultLength",
                    "result_length",
                    "error",
                    "durationMs",
                    "duration_ms",
                    "durationSeconds",
                    "duration_seconds",
                    "elapsedSeconds",
                    "timeoutSeconds",
                    "timeout_seconds",
                    "tracePath",
                    "trace_path",
                ):
                    if key in item:
                        normalized[key] = item[key]
                tool_calls.append(normalized)
                continue
        else:
            name = str(item or "").strip()
        if name:
            tool_calls.append(name)
    return tool_calls


# Mirror of the document store's accepted extension set
# (core/web/services/session/document_attachments.py). Kept as a local literal
# because core/ui must not import web service modules.
_CHAT_ATTACHMENT_DOCUMENT_KINDS = frozenset({"document", "user_document"})
_CHAT_ATTACHMENT_IMAGE_EXTENSIONS = frozenset({
    "png", "jpg", "jpeg", "webp", "gif", "bmp", "svg", "avif", "heic", "heif", "ico", "tif", "tiff",
})
_CHAT_ATTACHMENT_DOCUMENT_EXTENSIONS = frozenset({
    "md", "markdown", "txt", "text",
    "csv", "tsv", "json", "jsonl", "yaml", "yml", "xml", "html", "htm",
    "py", "pyw", "ipynb", "ts", "tsx", "js", "jsx", "mjs", "cjs",
    "css", "scss", "less", "sql", "sh", "bash", "zsh", "ps1", "bat",
    "r", "rmd", "rb", "php", "java", "kt", "swift", "c", "h", "cc",
    "cpp", "hpp", "cs", "go", "rs", "scala", "pl", "lua", "dart",
    "toml", "ini", "cfg", "conf", "log", "srt", "vtt", "bib", "tex", "sty",
    "pdf", "rtf", "epub", "odt", "ods", "odp", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
})
_CHAT_ATTACHMENT_DOCUMENT_CONTENT_TYPES = frozenset({
    "application/pdf",
    "application/json",
    "application/xml",
    "application/rtf",
    "application/epub+zip",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.spreadsheet",
    "application/vnd.oasis.opendocument.presentation",
})


def _chat_attachment_url_extension(url: str) -> str:
    path = str(url or "").split("?", 1)[0].split("#", 1)[0]
    filename = path.rsplit("/", 1)[-1]
    if "." not in filename:
        return ""
    return filename.rsplit(".", 1)[-1].strip().lower()


def _classify_chat_attachment_kind(raw_kind: str, content_type: str, url: str) -> str:
    kind = str(raw_kind or "").strip()
    normalized_kind = kind.lower()
    if normalized_kind:
        return kind
    normalized_type = str(content_type or "").split(";", 1)[0].strip().lower()
    extension = _chat_attachment_url_extension(url)
    if normalized_type.startswith("image/"):
        return "user_image"
    if extension in _CHAT_ATTACHMENT_IMAGE_EXTENSIONS:
        return "user_image"
    if normalized_type.startswith("text/") or normalized_type in _CHAT_ATTACHMENT_DOCUMENT_CONTENT_TYPES:
        return "user_document"
    if extension in _CHAT_ATTACHMENT_DOCUMENT_EXTENSIONS:
        return "user_document"
    return "user_image"


def _is_chat_attachment_document_kind(kind: str) -> bool:
    return str(kind or "").strip().lower() in _CHAT_ATTACHMENT_DOCUMENT_KINDS


def normalize_chat_attachments(value: Any) -> list[dict[str, Any]]:
    attachments: list[dict[str, Any]] = []
    for item in list(value or []):
        if not isinstance(item, dict):
            continue
        artifact_id = str(item.get("artifactId") or item.get("artifact_id") or "").strip()
        url = str(item.get("url") or item.get("imageUrl") or item.get("image_url") or "").strip()
        content_type = str(item.get("contentType") or item.get("content_type") or "").strip()
        if not artifact_id and not url:
            continue
        kind = _classify_chat_attachment_kind(str(item.get("kind") or ""), content_type, url)
        image_url = str(item.get("imageUrl") or item.get("image_url") or "").strip()
        if _is_chat_attachment_document_kind(kind):
            image_url = ""
        elif not image_url:
            image_url = url
        normalized: dict[str, Any] = {
            "artifactId": artifact_id,
            "filename": str(item.get("filename") or artifact_id or "").strip(),
            "url": url,
            "imageUrl": image_url,
            "downloadUrl": str(item.get("downloadUrl") or item.get("download_url") or url).strip(),
            "contentType": content_type,
            "sizeBytes": int(item.get("sizeBytes") or item.get("size_bytes") or 0),
            "kind": kind,
            "status": str(item.get("status") or "ready").strip() or "ready",
        }
        artifact_path = str(item.get("artifactPath") or item.get("artifact_path") or "").strip()
        if artifact_path:
            normalized["artifactPath"] = artifact_path
        attachments.append(normalized)
    return attachments


def normalize_chat_references(value: Any) -> list[dict[str, Any]]:
    references: list[dict[str, Any]] = []
    for item in list(value or []):
        if not isinstance(item, dict):
            continue
        session_id = str(item.get("sessionId") or item.get("session_id") or "").strip()
        if not session_id:
            continue
        reference_id = str(item.get("referenceId") or item.get("reference_id") or f"session:{session_id}").strip()
        normalized: dict[str, Any] = {
            "referenceId": reference_id,
            "kind": str(item.get("kind") or "session").strip() or "session",
            "sessionId": session_id,
            "title": str(item.get("title") or session_id).strip(),
            "agentId": str(item.get("agentId") or item.get("agent_id") or "").strip(),
            "agentCode": str(item.get("agentCode") or item.get("agent_code") or "").strip(),
            "agentDisplayName": str(item.get("agentDisplayName") or item.get("agent_display_name") or "").strip(),
            "summary": str(item.get("summary") or "").strip(),
            "createdAt": str(item.get("createdAt") or item.get("created_at") or "").strip(),
        }
        references.append(normalized)
    return references


def normalize_chat_message(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    role = str(item.get("role") or "").strip().lower()
    if role not in {"user", "assistant"}:
        return None
    raw_content = str(item.get("content") or "").strip()
    raw_thought = str(item.get("thought") or "").strip()
    if role == "assistant":
        content = sanitize_assistant_visible_text(raw_content)
        thought = sanitize_assistant_thought_text(raw_thought)
    else:
        content = raw_content
        thought = raw_thought
    mental_snapshot = item.get("mental_snapshot")
    if mental_snapshot is None:
        mental_snapshot = item.get("mentalSnapshot")
    tool_calls = normalize_chat_tool_calls(item.get("tool_calls") or item.get("toolCalls") or item.get("tools") or [])
    feedback_events = item.get("feedback_events") or item.get("feedbackEvents") or []
    if not isinstance(feedback_events, list):
        feedback_events = []
    attachments = normalize_chat_attachments(item.get("attachments") or item.get("imageAttachments") or [])
    metadata = item.get("metadata")
    references = normalize_chat_references(item.get("references") or (metadata if isinstance(metadata, dict) else {}).get("sessionReferences") or [])
    if role == "user" and not content and not attachments and not references:
        return None
    if role == "assistant" and not content and not thought and not isinstance(mental_snapshot, dict) and not tool_calls:
        return None
    timestamp = str(item.get("timestamp") or "").strip() or datetime.now().isoformat(timespec="seconds")
    normalized: dict[str, Any] = {
        "role": role,
        "content": content,
        "timestamp": timestamp,
    }
    if thought:
        normalized["thought"] = thought
    if isinstance(mental_snapshot, dict) and mental_snapshot:
        normalized["mental_snapshot"] = dict(mental_snapshot)
    if tool_calls:
        normalized["tool_calls"] = tool_calls
    if feedback_events:
        normalized["feedback_events"] = [dict(event) for event in feedback_events if isinstance(event, dict)]
    if attachments:
        normalized["attachments"] = attachments
    if references:
        normalized["references"] = references
    if isinstance(metadata, dict) and metadata:
        normalized["metadata"] = dict(metadata)
    return normalized


def normalize_chat_messages(items: Any) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for item in list(items or []):
        normalized = normalize_chat_message(item)
        if normalized is not None:
            messages.append(normalized)
    return messages


def load_chat_state(project_root: Path) -> dict[str, Any]:
    """Load the canonical compatibility document from ConversationStore.

    ``chat_state.json`` is consulted only when the SQLite root row does not
    exist yet, in which case it is transactionally imported with a timestamped
    backup. Normal runtime reads never parse the legacy JSON file.
    """

    with chat_state_transaction(project_root):
        with _chat_state_repository(project_root) as repository:
            payload = repository.get_chat_state()
            if payload:
                return payload
            path = _legacy_chat_state_source_path(project_root)
            if path is None:
                return {}
            if _import_legacy_chat_state(repository, project_root, path):
                return repository.get_chat_state()
            return {}


class LegacyChatStateImportFailure(Exception):
    """The legacy import failed and the compatibility backup was attempted."""


def _import_legacy_chat_state(
    repository: Any, project_root: Path, path: Path, *, raise_on_error: bool = False,
) -> bool:
    from core.chat.conversation_store import LegacyChatStateImporter

    try:
        LegacyChatStateImporter(repository).import_file(path, project_root=project_root)
    except (OSError, ValueError) as exc:
        _backup_corrupt_chat_state(path, exc)
        _bump_chat_state_write_epoch()
        if raise_on_error:
            raise LegacyChatStateImportFailure from exc
        return False
    _bump_chat_state_write_epoch()
    return True


def save_chat_state(
    project_root: Path,
    state: dict[str, Any],
    *,
    archive_session_id: str = "",
    expected_state_revision: int | None = None,
) -> None:
    with chat_state_transaction(project_root):
        cleaned, _changed = _drop_legacy_chat_state_messages(state, project_root=project_root)
        normalized_archive_session_id = str(archive_session_id or "").strip()
        with _chat_state_repository(project_root) as repository:
            if normalized_archive_session_id:
                combined = repository.archive_session_and_replace_chat_state(
                    session_id=normalized_archive_session_id,
                    state=cleaned,
                    expected_state_revision=expected_state_revision,
                ).result(timeout=5)
                result = dict(combined.get("chatState") or {})
            else:
                result = repository.replace_chat_state(
                    cleaned,
                    expected_state_revision=expected_state_revision,
                ).result(timeout=5)
        revision = int(result.get("stateRevision") or 0)
        cleaned["state_revision"] = revision
        notify_session_catalog_dirty(
            project_root,
            CATALOG_GLOBAL_DIRTY_SESSION_ID,
            f"state:{revision}",
        )
        _bump_chat_state_write_epoch()


def mutate_chat_state(
    project_root: Path,
    mutate: Callable[[dict[str, Any]], Any],
    *,
    expected_state_revision: int | None = None,
) -> dict[str, Any]:
    """Atomically read-modify-write the chat state inside one store transaction.

    ``mutate`` receives the current document and runs on the writer thread;
    it must be deterministic, must not submit other store work, and must not
    block for a long time. Concurrent updates are never overwritten because
    every mutation reads the freshest revision inside the transaction.
    """

    with chat_state_transaction(project_root):
        with _chat_state_repository(project_root) as repository:
            result = repository.update_chat_state(
                mutate,
                expected_state_revision=expected_state_revision,
            ).result(timeout=5)
        revision = int(result.get("stateRevision") or 0)
        notify_session_catalog_dirty(
            project_root,
            CATALOG_GLOBAL_DIRTY_SESSION_ID,
            f"state:{revision}",
        )
        _bump_chat_state_write_epoch()
        return result


def _conversation_store_signature(project_root: Path) -> tuple[tuple[int, int], ...]:
    """Stat the conversation store db + WAL sidecar for read-cache validation."""

    from core.web.services.session import directory_runtime

    db_path = directory_runtime.conversation_store_path(Path(project_root))
    entries: list[tuple[int, int]] = []
    for candidate in (db_path, db_path.with_name(f"{db_path.name}-wal")):
        try:
            stat = candidate.stat()
        except OSError:
            entries.append((-1, -1))
            continue
        entries.append((int(stat.st_mtime_ns), int(stat.st_size)))
    return tuple(entries)


def clear_session_chat_state_cache() -> None:
    """Drop all cached session runtime rows (tests, forced refresh)."""

    with _SESSION_STATE_READ_CACHE_LOCK:
        _SESSION_STATE_READ_CACHE.clear()


def chat_state_write_epoch() -> int:
    """Return the process-wide chat-state write epoch.

    Every chat-state write bumps it, so callers that memoize a derived read can
    key their cache on the epoch instead of re-reading the store.
    """

    with _SESSION_STATE_READ_CACHE_LOCK:
        return _CHAT_STATE_WRITE_EPOCH


def _bump_chat_state_write_epoch() -> None:
    """Invalidate the session read cache after any chat-state write."""

    global _CHAT_STATE_WRITE_EPOCH
    with _SESSION_STATE_READ_CACHE_LOCK:
        _CHAT_STATE_WRITE_EPOCH += 1
        _SESSION_STATE_READ_CACHE.clear()


def load_session_chat_state(project_root: Path, session_id: str) -> dict[str, Any] | None:
    """Load one session runtime row without assembling the compatibility document."""

    normalized = str(session_id or "").strip()
    if not normalized:
        return None
    cache_key = (str(project_root), normalized)
    # The signature must be captured BEFORE the repository read: pairing a
    # payload with a post-read signature could cache a stale row under a fresh
    # signature, while the reverse pairing is only ever a wasted miss. A second
    # stat after the read guards against writes (or a standalone store's
    # open/checkpoint/close churn) racing the load: only a read bracketed by
    # two identical signatures may populate the cache.
    signature_before = _conversation_store_signature(Path(project_root))
    with _SESSION_STATE_READ_CACHE_LOCK:
        read_epoch = _CHAT_STATE_WRITE_EPOCH
        cached = _SESSION_STATE_READ_CACHE.get(cache_key)
        if (
            cached is not None
            and cached[0] == _CHAT_STATE_WRITE_EPOCH
            and cached[1] == signature_before
        ):
            return copy.deepcopy(cached[2])
    with _chat_state_repository(project_root) as repository:
        payload = repository.get_session_runtime_state(normalized)
    signature_after = _conversation_store_signature(Path(project_root))
    with _SESSION_STATE_READ_CACHE_LOCK:
        if (
            signature_after == signature_before
            and _CHAT_STATE_WRITE_EPOCH == read_epoch
            and _SESSION_STATE_READ_CACHE.get(cache_key) is cached
        ):
            # Refresh a signature-invalidated entry too. A competing read or
            # write owns any replacement made since this read began.
            while (
                cache_key not in _SESSION_STATE_READ_CACHE
                and len(_SESSION_STATE_READ_CACHE) >= _SESSION_STATE_READ_CACHE_MAX_ENTRIES
            ):
                _SESSION_STATE_READ_CACHE.pop(next(iter(_SESSION_STATE_READ_CACHE), None), None)
            _SESSION_STATE_READ_CACHE[cache_key] = (
                read_epoch,
                signature_before,
                copy.deepcopy(payload),
            )
    return payload


def list_session_runtime_ids(project_root: Path) -> list[str]:
    """List session runtime ids without assembling conversation payloads."""

    with _chat_state_repository(project_root) as repository:
        return list(repository.list_session_runtime_ids())


def list_unfinished_session_runtime_ids(project_root: Path) -> list[str]:
    """Find repair candidates from native metadata, retrying a missed legacy import."""

    with _chat_state_repository(project_root) as repository:
        if repository.get_existing_chat_state_session_count() is None:
            path = _legacy_chat_state_source_path(project_root)
            if path is not None:
                with chat_state_transaction(project_root):
                    if repository.get_existing_chat_state_session_count() is None:
                        _import_legacy_chat_state(repository, project_root, path, raise_on_error=True)
        session_ids = repository.list_session_runtime_ids()
        states = repository.get_session_terminal_states(session_ids)
    return [
        session_id for session_id in session_ids
        if states.get(session_id, {}).get("last_turn_status", "").strip().lower()
        in UNFINISHED_SESSION_RUNTIME_STATUSES
    ]


def list_orphan_session_runtime_rows(project_root: Path) -> list[dict[str, Any]]:
    """List chat-state rows the directory projection does not carry.

    Each row is a candidate only; the caller still has to prove the session
    holds no workspace files and no message body before deleting it.
    """

    with _chat_state_repository(project_root) as repository:
        return list(repository.list_orphan_runtime_rows())


def delete_session_runtime_rows(project_root: Path, session_ids: list[str]) -> int:
    """Delete chat-state rows the caller proved unreachable."""

    targets = [str(session_id or "").strip() for session_id in session_ids]
    targets = [session_id for session_id in targets if session_id]
    if not targets:
        return 0
    with _chat_state_repository(project_root) as repository:
        return int(repository.delete_session_runtime_rows(targets).result(timeout=30))


def load_active_conversation_id(project_root: Path) -> str:
    """Load the workspace active session id without assembling conversations."""

    with _chat_state_repository(project_root) as repository:
        return str(repository.get_active_session_id() or "").strip()


def save_session_chat_state(
    project_root: Path,
    session_id: str,
    conversation: dict[str, Any],
    *,
    activate: bool = False,
) -> None:
    """Persist one session runtime row without rewriting sibling sessions."""

    normalized = str(session_id or "").strip()
    if not normalized:
        raise ValueError("Session runtime state requires a session id.")
    cleaned, _changed = _drop_legacy_chat_state_messages(
        {"conversations": [dict(conversation)]},
        project_root=project_root,
    )
    conversations = cleaned.get("conversations") if isinstance(cleaned, dict) else []
    payload = dict(conversations[0]) if conversations and isinstance(conversations[0], dict) else dict(conversation)
    payload.setdefault("conversation_id", normalized)
    payload.setdefault("conversationId", normalized)
    with chat_state_transaction(project_root):
        with _chat_state_repository(project_root) as repository:
            result = repository.upsert_session_runtime_state(
                normalized,
                payload,
                activate=activate,
            ).result(timeout=5)
    revision = int((result or {}).get("stateRevision") or 0)
    notify_session_catalog_dirty(
        project_root,
        normalized,
        f"state:{revision}",
    )
    if activate:
        notify_session_catalog_dirty(
            project_root,
            CATALOG_GLOBAL_DIRTY_SESSION_ID,
            f"state:{revision}",
        )
    _bump_chat_state_write_epoch()


def save_session_chat_states(
    project_root: Path,
    conversations: list[dict[str, Any]],
    *,
    activate_session_id: str = "",
) -> None:
    """Persist a lifecycle batch with one store open, transaction and wait."""
    if not conversations:
        return
    cleaned, _changed = _drop_legacy_chat_state_messages(
        {"conversations": [dict(row) for row in conversations]}, project_root=project_root,
    )
    rows = cleaned["conversations"]
    with chat_state_transaction(project_root):
        with _chat_state_repository(project_root) as repository:
            result = repository.upsert_session_runtime_states(
                rows, activate_session_id=activate_session_id,
            ).result(timeout=5)
    revision = int((result or {}).get("stateRevision") or 0)
    for session_id in result.get("sessionIds") or []:
        notify_session_catalog_dirty(project_root, session_id, f"state:{revision}")
    if activate_session_id:
        notify_session_catalog_dirty(project_root, CATALOG_GLOBAL_DIRTY_SESSION_ID, f"state:{revision}")
    _bump_chat_state_write_epoch()


_BORROWED_CHAT_STATE_STORE: contextvars.ContextVar[tuple[Path, Any] | None] = (
    contextvars.ContextVar("vibelution_borrowed_chat_state_store", default=None)
)


@contextmanager
def borrow_chat_state_store(project_root: Path):
    """Reuse one conversation store across repeated session reads in this call.

    A live directory store for the same root is reused and left open.
    Otherwise one standalone store stays open until the block exits.
    Nested calls for the same root share that store. A different root
    opens its own store and restores the outer one afterwards.
    """

    from core.web.services.session import directory_runtime

    root = Path(project_root).resolve()
    current = _BORROWED_CHAT_STATE_STORE.get()
    if current is not None and current[0] == root:
        yield current[1]
        return

    live = directory_runtime.get_open_directory_store()
    if live is not None and directory_runtime.directory_store_project_root() == root:
        token = _BORROWED_CHAT_STATE_STORE.set((root, live))
        try:
            yield live
        finally:
            _BORROWED_CHAT_STATE_STORE.reset(token)
        return

    from core.chat.conversation_store import ConversationStore

    standalone = ConversationStore(directory_runtime.conversation_store_path(root))
    standalone.open()
    token = _BORROWED_CHAT_STATE_STORE.set((root, standalone))
    try:
        yield standalone
    finally:
        _BORROWED_CHAT_STATE_STORE.reset(token)
        standalone.close()


@contextmanager
def borrow_session_project_chat_state():
    """Borrow the store for the session service's current project root."""

    from core.web.services import session_service

    with borrow_chat_state_store(session_service.PROJECT_ROOT):
        yield


def borrowing_session_chat_state(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Keep one chat-state store open for the whole call, including nested reads."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with borrow_session_project_chat_state():
            return fn(*args, **kwargs)

    return wrapper


@contextmanager
def _chat_state_repository(project_root: Path):
    """Yield the process store repository or a bounded standalone store."""

    from core.web.services.session import directory_runtime

    root = Path(project_root).resolve()
    borrowed = _BORROWED_CHAT_STATE_STORE.get()
    if borrowed is not None and borrowed[0] == root:
        yield borrowed[1].repository
        return

    store = directory_runtime.get_open_directory_store()
    if store is not None and directory_runtime.directory_store_project_root() == root:
        yield store.repository
        return

    from core.chat.conversation_store import ConversationStore

    standalone = ConversationStore(directory_runtime.conversation_store_path(root))
    standalone.open()
    try:
        yield standalone.repository
    finally:
        standalone.close()


def _legacy_chat_state_source_path(project_root: Path) -> Path | None:
    path = chat_state_path(project_root)
    if not path.exists() and path != formal_chat_state_path(project_root):
        path = formal_chat_state_path(project_root)
    return path if path.exists() else None


def _drop_legacy_chat_state_messages(
    state: dict[str, Any],
    *,
    project_root: Path | None = None,
) -> tuple[dict[str, Any], bool]:
    if not isinstance(state, dict):
        return {}, True
    changed = False
    cleaned = dict(state)
    conversations = cleaned.get("conversations")
    if isinstance(conversations, list):
        cleaned_conversations: list[Any] = []
        for item in conversations:
            if not isinstance(item, dict):
                cleaned_conversations.append(item)
                continue
            conversation = dict(item)
            if "messages" not in conversation:
                cleaned_conversations.append(conversation)
                continue
            if project_root is None:
                cleaned_conversations.append(conversation)
                continue
            try:
                materialized = _materialize_legacy_messages_into_ledger(project_root, conversation)
            except Exception as exc:
                _debug_logger.warning(
                    f"[ChatState] legacy message materialize failed: {type(exc).__name__}: {exc}"
                )
                cleaned_conversations.append(conversation)
                continue
            if not materialized:
                cleaned_conversations.append(conversation)
                continue
            conversation.pop("messages", None)
            conversation.pop("legacy_messages_preserved", None)
            conversation.pop("legacyMessagesPreserved", None)
            changed = True
            cleaned_conversations.append(conversation)
        if changed:
            cleaned["conversations"] = cleaned_conversations
    return cleaned, changed


def _conversation_session_id(conversation: dict[str, Any]) -> str:
    return str(
        conversation.get("conversation_id")
        or conversation.get("conversationId")
        or conversation.get("id")
        or ""
    ).strip()


def _materialize_legacy_messages_into_ledger(project_root: Path, conversation: dict[str, Any]) -> bool:
    session_id = _conversation_session_id(conversation)
    if not session_id:
        return False
    from core.chat.conversation_ledger import (
        EVENT_ASSISTANT_MESSAGE,
        EVENT_USER_MESSAGE,
        append_conversation_event,
        load_conversation_events,
    )

    turn_id = "legacy-chat-state-import"
    existing = load_conversation_events(Path(project_root), session_id)
    legacy_existing = [
        event
        for event in existing
        if event.turn_id == turn_id
        and event.source == "legacy_chat_state_import"
        and event.source_kind == "legacy_import"
        and event.event_type in {EVENT_USER_MESSAGE, EVENT_ASSISTANT_MESSAGE}
    ]
    raw_messages = conversation.get("messages")
    if not isinstance(raw_messages, list):
        return bool(existing) and not legacy_existing

    expected: list[tuple[str, str, str]] = []
    for item in raw_messages:
        if not isinstance(item, dict):
            return False
        role = str(item.get("role") or "").strip().lower()
        if role not in {"user", "assistant"}:
            return False
        content = str(item.get("content") or "")
        event_type = EVENT_USER_MESSAGE if role == "user" else EVENT_ASSISTANT_MESSAGE
        expected.append((event_type, content, str(item.get("timestamp") or "").strip()))

    if existing and not legacy_existing:
        # A canonical ledger already owns this session. Never let the leftover
        # blob overwrite or append behind it.
        return True
    if len(legacy_existing) != len(existing) or len(legacy_existing) > len(expected):
        # A partial legacy prefix mixed with other facts is ambiguous. Keep the
        # source blob so an operator can reconcile it without losing messages.
        return False

    declared_total: int | None = None
    complete_markers = bool(legacy_existing)
    marker_prefix = "legacy-chat-state-import:"
    for position, event in enumerate(legacy_existing, start=1):
        marker = str(event.correlation_id or "")
        if not marker.startswith(marker_prefix):
            complete_markers = False
            break
        try:
            ordinal_text, total_text = marker.removeprefix(marker_prefix).split("/", 1)
            ordinal = int(ordinal_text)
            total = int(total_text)
        except (TypeError, ValueError):
            complete_markers = False
            break
        if (
            ordinal != position
            or total < position
            or (declared_total is not None and total != declared_total)
        ):
            complete_markers = False
            break
        declared_total = total
    if complete_markers and declared_total is not None:
        if len(legacy_existing) == declared_total:
            # This ledger already completed an earlier import. A leftover blob
            # reappearing later must not replace or extend canonical history.
            return True
        if declared_total != len(expected):
            return False

    for index, event in enumerate(legacy_existing):
        expected_type, expected_content, expected_timestamp = expected[index]
        if event.event_type != expected_type or str(event.payload.get("content") or "") != expected_content:
            return False
        if expected_timestamp and event.timestamp != expected_timestamp:
            return False

    for index, (event_type, content, timestamp) in enumerate(
        expected[len(legacy_existing):],
        start=len(legacy_existing),
    ):
        append_conversation_event(
            Path(project_root),
            session_id,
            turn_id,
            event_type,
            status="recorded" if event_type == EVENT_USER_MESSAGE else "completed",
            payload={"content": content},
            source="legacy_chat_state_import",
            timestamp=timestamp,
            correlation_id=f"legacy-chat-state-import:{index + 1}/{len(expected)}",
            source_kind="legacy_import",
        )
    return True


def _backup_corrupt_chat_state(path: Path, exc: Exception) -> None:
    if not path.exists():
        return
    backup_path = path.with_name(f"{path.name}.corrupt.{int(time.time() * 1000)}.json")
    try:
        shutil.copy2(path, backup_path)
        _debug_logger.warning(
            f"[ChatState] chat_state load failed; corrupt file backed up to {backup_path}: {type(exc).__name__}: {exc}"
        )
    except OSError as backup_exc:
        _debug_logger.warning(
            f"[ChatState] chat_state load failed and corrupt backup failed for {path}: "
            f"{type(exc).__name__}: {exc}; backup_error={type(backup_exc).__name__}: {backup_exc}"
        )


def get_active_chat_conversation(state: dict[str, Any]) -> dict[str, Any]:
    conversation_id = str(state.get("active_conversation_id") or DEFAULT_CHAT_CONVERSATION_ID).strip()
    conversations = state.get("conversations")
    if not isinstance(conversations, list):
        return {
            "conversation_id": conversation_id or DEFAULT_CHAT_CONVERSATION_ID,
            "title": DEFAULT_CHAT_CONVERSATION_TITLE,
            "active_task": None,
            "updated_at": "",
        }
    for item in conversations:
        if not isinstance(item, dict):
            continue
        if str(item.get("conversation_id") or "").strip() == conversation_id:
            return {
                "conversation_id": conversation_id,
                "title": str(item.get("title") or DEFAULT_CHAT_CONVERSATION_TITLE),
                "active_task": item.get("active_task") if isinstance(item.get("active_task"), dict) else None,
                "updated_at": str(item.get("updated_at") or ""),
            }
    return {
        "conversation_id": conversation_id or DEFAULT_CHAT_CONVERSATION_ID,
        "title": DEFAULT_CHAT_CONVERSATION_TITLE,
        "active_task": None,
        "updated_at": "",
    }


def build_chat_state(
    messages: list[dict[str, Any]] | None = None,
    *,
    conversation_id: str = DEFAULT_CHAT_CONVERSATION_ID,
    title: str = DEFAULT_CHAT_CONVERSATION_TITLE,
    active_task: dict[str, Any] | None = None,
) -> dict[str, Any]:
    updated_at = datetime.now().isoformat(timespec="seconds")
    return {
        "version": CHAT_STATE_VERSION,
        "active_conversation_id": conversation_id,
        "updated_at": updated_at,
        "conversations": [
            {
                "conversation_id": conversation_id,
                "title": title,
                "updated_at": updated_at,
                "active_task": dict(active_task or {}) if isinstance(active_task, dict) and active_task else None,
                "conversation_index_kind": "user_chat",
                "conversationIndexKind": "user_chat",
            }
        ],
    }
