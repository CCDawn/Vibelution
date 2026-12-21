"""Team knowledge store: paths, JSONL IO, owner context, and id helpers.

Claim scope: knowledge roots, inbox/central paths, JSON/JSONL helpers,
owner context coercion, bases-state load/save, and pure id utilities.
Late-binds ``team_knowledge_service`` for PROJECT_ROOT, schema, errors, and locks.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from core.chat.chat_task_types import trim_lines

from . import read_cache


_READ_DIAGNOSTICS: ContextVar[dict[str, dict[str, int]] | None] = ContextVar(
    "knowledge_jsonl_read_diagnostics", default=None
)
_REGISTRY_IO_LOCK = threading.RLock()
_REGISTRY_READ_ATTEMPTS = 3


@contextmanager
def capture_jsonl_read_diagnostics():
    """Collect read counts within this context without retaining knowledge content."""
    diagnostics: dict[str, dict[str, int]] = {}
    token = _READ_DIAGNOSTICS.set(diagnostics)
    try:
        yield diagnostics
    finally:
        _READ_DIAGNOSTICS.reset(token)


def _record_read_diagnostics(path: Path, *, corrupt_lines: int = 0, read_errors: int = 0) -> None:
    diagnostics = _READ_DIAGNOSTICS.get()
    if diagnostics is not None:
        diagnostics[str(path)] = {"corruptLineCount": corrupt_lines, "readErrorCount": read_errors}


def _service():
    from core.web.services import team_knowledge_service

    return team_knowledge_service


def _iter_existing_knowledge_roots() -> list[Path]:
    s = _service()
    workspace_root = s._route_team_knowledge_workspace_path(seed=True)
    roots: list[Path] = []
    for parent in (workspace_root / "teams", workspace_root / "agents"):
        if not parent.exists():
            continue
        for path in sorted(parent.glob("*/knowledge/knowledge_bases.json")):
            roots.append(path.parent)
    return roots


def _validate_knowledge_bases_payload(payload: Any) -> dict[str, Any]:
    """Reject malformed registries before they are read as empty or rewritten."""
    s = _service()
    if not isinstance(payload, dict):
        raise s.TeamKnowledgeRegistryError(
            "Knowledge base registry is invalid: top-level JSON must be an object.",
            error_code="knowledge_registry_invalid",
        )
    if "knowledgeBases" not in payload or not isinstance(payload["knowledgeBases"], list):
        raise s.TeamKnowledgeRegistryError(
            "Knowledge base registry is invalid: knowledgeBases must be a list.",
            error_code="knowledge_registry_invalid",
        )
    if any(not isinstance(item, dict) for item in payload["knowledgeBases"]):
        raise s.TeamKnowledgeRegistryError(
            "Knowledge base registry is invalid: every knowledgeBases entry must be an object.",
            error_code="knowledge_registry_invalid",
        )
    if "schemaVersion" in payload:
        schema_version = payload["schemaVersion"]
        if type(schema_version) is not int or schema_version != s.SCHEMA_VERSION:
            raise s.TeamKnowledgeRegistryError(
                "Knowledge base registry is invalid: unsupported schemaVersion.",
                error_code="knowledge_registry_invalid",
            )
    if "updatedAt" in payload and not isinstance(payload["updatedAt"], str):
        raise s.TeamKnowledgeRegistryError(
            "Knowledge base registry is invalid: updatedAt must be a string.",
            error_code="knowledge_registry_invalid",
        )
    return payload


def _registry_unreadable_message() -> str:
    return "Knowledge base registry is unreadable; restore access to knowledge_bases.json and retry."


def _read_registry_text_stable(path: Path) -> tuple[str | None, tuple[int, int] | None]:
    """Read registry text only when its stat signature stays stable across the read."""
    s = _service()
    for _ in range(_REGISTRY_READ_ATTEMPTS):
        try:
            before = path.stat()
        except FileNotFoundError:
            return None, None
        except OSError as exc:
            raise s.TeamKnowledgeRegistryError(
                _registry_unreadable_message(),
                error_code="knowledge_registry_unreadable",
            ) from exc
        signature = (int(before.st_mtime_ns), int(before.st_size))
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None, None
        except UnicodeDecodeError as exc:
            raise s.TeamKnowledgeRegistryError(
                "Knowledge base registry is corrupted: invalid UTF-8.",
                error_code="knowledge_registry_corrupt",
            ) from exc
        except OSError as exc:
            raise s.TeamKnowledgeRegistryError(
                _registry_unreadable_message(),
                error_code="knowledge_registry_unreadable",
            ) from exc
        try:
            after = path.stat()
        except FileNotFoundError:
            return None, None
        except OSError as exc:
            raise s.TeamKnowledgeRegistryError(
                _registry_unreadable_message(),
                error_code="knowledge_registry_unreadable",
            ) from exc
        if (int(after.st_mtime_ns), int(after.st_size)) == signature:
            return text, signature
    raise s.TeamKnowledgeRegistryError(
        "Knowledge base registry changed while being read; retry after the writer finishes.",
        error_code="knowledge_registry_unstable",
    )


def _read_parsed_knowledge_bases_payload(path: Path, *, use_cache: bool = True) -> dict[str, Any] | None:
    """Parse ``knowledge_bases.json`` with stat-signature memoization.

    Only a genuinely missing file returns ``None``. Corrupt, structurally
    invalid, and unreadable registries raise ``TeamKnowledgeRegistryError`` so callers
    cannot mistake them for an empty registry and overwrite them on create.
    ``use_cache=False`` is for read-modify-write flows: it must observe the
    on-disk registry instead of a previously memoized payload.
    """

    s = _service()
    with _REGISTRY_IO_LOCK:
        if use_cache:
            try:
                with path.open("rb") as handle:
                    opened = os.fstat(handle.fileno())
            except FileNotFoundError:
                read_cache.invalidate_knowledge_read_cache(path)
                return None
            except OSError as exc:
                read_cache.invalidate_knowledge_read_cache(path)
                raise s.TeamKnowledgeRegistryError(
                    _registry_unreadable_message(),
                    error_code="knowledge_registry_unreadable",
                ) from exc
            signature = (int(opened.st_mtime_ns), int(opened.st_size))
            cached = read_cache.cached_json_payload(path, signature)
            if cached is not None:
                try:
                    _validate_knowledge_bases_payload(cached)
                except Exception:
                    read_cache.invalidate_knowledge_read_cache(path)
                    raise
                return cached
        try:
            text, signature = _read_registry_text_stable(path)
            if text is None:
                read_cache.invalidate_knowledge_read_cache(path)
                return None
            try:
                payload = json.loads(text)
            except (json.JSONDecodeError, RecursionError, ValueError) as exc:
                raise s.TeamKnowledgeRegistryError(
                    "Knowledge base registry is corrupted: invalid JSON.",
                    error_code="knowledge_registry_corrupt",
                ) from exc
            _validate_knowledge_bases_payload(payload)
        except Exception:
            read_cache.invalidate_knowledge_read_cache(path)
            raise
        if signature is not None:
            read_cache.store_json_payload(path, signature, payload)
        return read_cache.defensive_json_payload(payload)


def _load_knowledge_bases_state_from_path(path: Path) -> dict[str, Any]:
    s = _service()
    payload = _read_parsed_knowledge_bases_payload(path)
    if payload is None:
        return {"schemaVersion": s.SCHEMA_VERSION, "updatedAt": "", "knowledgeBases": []}
    schema_version = payload.get("schemaVersion")
    if schema_version is None:
        schema_version = s.SCHEMA_VERSION
    return {
        "schemaVersion": schema_version,
        "updatedAt": str(payload.get("updatedAt") or ""),
        "knowledgeBases": [dict(item) for item in payload["knowledgeBases"]],
    }


def _load_bases_state_for_owner(owner_value: Any, *, fresh: bool = False) -> dict[str, Any]:
    s = _service()
    path = s._knowledge_bases_path_for_owner(s._coerce_owner_context(owner_value))
    payload = _read_parsed_knowledge_bases_payload(path, use_cache=not fresh)
    if payload is None:
        return {"schemaVersion": s.SCHEMA_VERSION, "updatedAt": s.utc_now_iso(), "knowledgeBases": []}
    payload.setdefault("schemaVersion", s.SCHEMA_VERSION)
    payload.setdefault("updatedAt", "")
    return payload


def _load_bases_state(team_id: str, *, fresh: bool = False) -> dict[str, Any]:
    s = _service()
    return s._load_bases_state_for_owner(s._owner_context("team", team_id), fresh=fresh)


def _source_governance_for_owner(owner_value: Any) -> dict[str, Any]:
    s = _service()
    owner = s._coerce_owner_context(owner_value)
    path = s._owner_source_governance_path(owner)
    if not path.exists():
        return {
            "schemaVersion": s.SCHEMA_VERSION,
            "ownerType": owner["ownerType"],
            "ownerId": owner["ownerId"],
            "localStewardAgentIds": [],
            "updatedAt": "",
        }
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    return {
        "schemaVersion": int(payload.get("schemaVersion") or s.SCHEMA_VERSION),
        "ownerType": str(payload.get("ownerType") or owner["ownerType"]),
        "ownerId": str(payload.get("ownerId") or owner["ownerId"]),
        "localStewardAgentIds": s._unique_strings(payload.get("localStewardAgentIds") or []),
        "updatedAt": str(payload.get("updatedAt") or ""),
    }


def _save_bases_state_for_owner(owner_value: Any, state: dict[str, Any]) -> None:
    s = _service()
    _validate_knowledge_bases_payload(state)
    s._write_json(s._knowledge_bases_path_for_owner(s._coerce_owner_context(owner_value)), state)


def _save_bases_state(team_id: str, state: dict[str, Any]) -> None:
    s = _service()
    s._save_bases_state_for_owner(s._owner_context("team", team_id), state)


def _append_audit(owner_value: Any, action: str, payload: dict[str, Any], *, actor_agent_id: str = "") -> None:
    s = _service()
    owner = s._coerce_owner_context(owner_value)
    s._append_jsonl(
        s._audit_path_for_owner(owner),
        {
            "auditId": s._new_event_id("kaudit"),
            "action": action,
            "actorAgentId": str(actor_agent_id or "").strip(),
            "createdAt": s.utc_now_iso(),
            "payload": {
                "ownerType": payload.get("ownerType") or owner.get("ownerType"),
                "ownerId": payload.get("ownerId") or owner.get("ownerId"),
                "teamId": payload.get("teamId"),
                "agentId": payload.get("agentId"),
                "knowledgeBaseId": payload.get("knowledgeBaseId") or payload.get("targetKnowledgeBaseId"),
                "sourceArtifactId": payload.get("sourceArtifactId"),
                "inboxSourceId": payload.get("inboxSourceId"),
                "centralSourceId": payload.get("centralSourceId"),
                "proposalId": payload.get("proposalId"),
                "batchId": payload.get("batchId"),
                "knowledgeItemId": payload.get("knowledgeItemId"),
                "status": payload.get("status"),
            },
        },
    )


def _find_by_id(items: list[dict[str, Any]], key: str, value: str) -> dict[str, Any] | None:
    s = _service()
    normalized = str(value or "").strip()
    for item in items:
        if isinstance(item, dict) and str(item.get(key) or "").strip() == normalized:
            return item
    return None


def _bounded_dict(payload: dict[str, Any]) -> dict[str, Any]:
    s = _service()
    return {str(key)[:80]: value for key, value in list(payload.items())[:40]}


def _source_hash(source_ref: dict[str, Any], title: str, summary: str) -> str:
    s = _service()
    text = json.dumps({"sourceRef": source_ref, "title": title, "summary": summary}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _source_hash_with_content(source_ref: dict[str, Any], title: str, summary: str, original_content: str) -> str:
    s = _service()
    payload = {
        "sourceRef": source_ref,
        "title": title,
        "summary": summary,
        "originalContent": original_content,
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _find_central_source_by_hash_locked(source_hash: str) -> dict[str, Any]:
    s = _service()
    normalized_hash = str(source_hash or "").strip()
    if not normalized_hash:
        return {}
    for source in s._read_jsonl(s._central_source_registry_path()):
        if str(source.get("sourceHash") or "").strip() == normalized_hash:
            return source
    return {}


def _find_central_source_by_id_locked(central_source_id: str) -> dict[str, Any]:
    s = _service()
    normalized_id = str(central_source_id or "").strip()
    if not normalized_id:
        return {}
    for source in s._read_jsonl(s._central_source_registry_path()):
        if str(source.get("centralSourceId") or "").strip() == normalized_id:
            return source
    return {}


def _rewrite_owner_source_review_queue_locked(owner_value: Any, sources: list[dict[str, Any]]) -> None:
    s = _service()
    pending_sources = [
        source
        for source in sources
        if str(source.get("status") or "") in {"pending", "needs_more_context"}
    ]
    s._write_jsonl(s._owner_source_review_queue_path(owner_value), pending_sources)


def _source_inbox_summary(sources: list[dict[str, Any]]) -> dict[str, Any]:
    s = _service()
    status_counts = {status: 0 for status in sorted(s.SOURCE_INBOX_STATUSES)}
    for source in sources:
        status = str(source.get("status") or "")
        if status in status_counts:
            status_counts[status] += 1
    return {
        "sourceCount": len(sources),
        "pendingSourceCount": status_counts.get("pending", 0),
        "acceptedSourceCount": status_counts.get("accepted", 0),
        "rejectedSourceCount": status_counts.get("rejected", 0),
        "duplicateSourceCount": status_counts.get("duplicate", 0),
        "needsMoreContextSourceCount": status_counts.get("needs_more_context", 0),
        "statusCounts": status_counts,
    }


def _extended_fs_path(path: Path) -> Path:
    """Return a Windows extended-length path for filesystem-only copy/write."""

    resolved = Path(path).resolve()
    if os.name != "nt":
        return resolved
    value = str(resolved)
    if value.startswith("\\\\?\\"):
        return resolved
    if value.startswith("\\\\"):
        return Path(f"\\\\?\\UNC\\{value[2:]}")
    return Path(f"\\\\?\\{value}")


def _safe_source_filename(value: Any, *, default: str) -> str:
    s = _service()
    raw = Path(str(value or "")).name.strip()
    if not raw:
        raw = default
    safe = s._SAFE_ID_FRAGMENT.sub("-", raw).strip(".-_")
    if not safe:
        safe = default
    if "." not in safe and "." in default:
        safe = f"{safe}{Path(default).suffix}"
    return safe[:180]


def _project_relative_path(path: Path) -> str:
    s = _service()
    resolved = path.resolve()
    workspace_root = s._route_team_knowledge_workspace_path(seed=True).resolve()
    try:
        return f"workspace/{resolved.relative_to(workspace_root).as_posix()}"
    except (OSError, ValueError):
        pass
    try:
        return resolved.relative_to(s._project_root().resolve()).as_posix()
    except (OSError, ValueError):
        return str(path)


def _project_path_from_relative(value: str) -> Path:
    s = _service()
    text = str(value or "").strip()
    if not text:
        return Path()
    candidate = Path(text)
    if candidate.parts and candidate.parts[0].lower() == "workspace":
        return s._route_team_knowledge_workspace_path(*candidate.parts[1:], seed=True)
    if not candidate.is_absolute():
        candidate = s._project_root() / candidate
    workspace_root = s._route_team_knowledge_workspace_path(seed=True).resolve()
    try:
        candidate.resolve().relative_to(workspace_root)
        return candidate
    except (OSError, ValueError):
        pass
    try:
        candidate.resolve().relative_to(s._project_root().resolve())
    except (OSError, ValueError):
        return Path()
    return candidate


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    s = _service()
    if not path.exists():
        return []
    # Parsed rows are memoized per (mtime_ns, size); retrieval re-scans and
    # re-scores on every call, only the file PARSE is shared. Served rows are
    # per-item dict copies so mutation flows (patch-then-rewrite) cannot leak
    # into later reads, and any write drops the entry eagerly.
    signature = read_cache.jsonl_signature(path)
    if signature is not None:
        cached_items = read_cache.cached_jsonl(path, signature)
        if cached_items is not None:
            _record_read_diagnostics(path, corrupt_lines=read_cache.cached_jsonl_corrupt_lines(path, signature) or 0)
            return cached_items
    items: list[dict[str, Any]] = []
    # 逐行容错：半写行/坏字节只丢该行，绝不把整份 index 读成空列表
    # （读空 + 全量重写的组合曾让一条坏输入静默清空 inbox registry）。
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        _record_read_diagnostics(path, read_errors=1)
        return items
    corrupt_lines = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except (json.JSONDecodeError, RecursionError, ValueError):
            corrupt_lines += 1
            continue
        if isinstance(payload, dict):
            items.append(payload)
        else:
            corrupt_lines += 1
    _record_read_diagnostics(path, corrupt_lines=corrupt_lines)
    if signature is not None:
        read_cache.store_jsonl(path, signature, items, corrupt_lines=corrupt_lines)
        # Serve a copy, not the freshly cached objects: patch-then-rewrite
        # callers must not mutate the memoized rows even on the miss path.
        return read_cache.defensive_jsonl_rows(items)
    return items


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        # Serialize the swap with registry cache reads and drop the parsed-read
        # memo on both sides so a concurrent reader cannot repopulate stale data.
        with _REGISTRY_IO_LOCK:
            read_cache.invalidate_knowledge_read_cache(path)
            os.replace(temp_path, path)
            read_cache.invalidate_knowledge_read_cache(path)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def _write_jsonl(path: Path, items: list[dict[str, Any]]) -> None:
    # ensure_ascii=True：surrogate 等不可编码字符被转义，从根上免疫
    # UnicodeEncodeError（原 write_text 是先截断原文件再编码，坏输入会清空整份文件）。
    text = "".join(json.dumps(item, ensure_ascii=True, sort_keys=True) + "\n" for item in items if isinstance(item, dict))
    _atomic_write_text(path, text)


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    s = _service()
    read_cache.invalidate_knowledge_read_cache(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    s = _service()
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n")


def _read_team_graph_reference(team_id: str) -> dict[str, Any] | None:
    """Read one Team identity/membership projection without Team repair."""

    s = _service()
    normalized_id = str(team_id or "").strip()
    if not normalized_id:
        return None
    try:
        payload = s.team_service.list_team_graph_references(include_archived=True)
    except Exception:
        return None
    for candidate in list(payload.get("teams") or []) if isinstance(payload, dict) else []:
        if (
            isinstance(candidate, dict)
            and str(candidate.get("teamId") or "").strip() == normalized_id
        ):
            return candidate
    return None


def _owner_context(
    owner_type: str,
    owner_id: str,
    *,
    team: dict[str, Any] | None = None,
    agent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    s = _service()
    normalized_type = s._normalize_owner_type(owner_type) or "team"
    normalized_id = str(owner_id or "").strip()
    payload: dict[str, Any] = {
        "ownerType": normalized_type,
        "ownerId": normalized_id,
        "team": team if isinstance(team, dict) else {},
        "agent": agent if isinstance(agent, dict) else {},
    }
    if normalized_type == "team" and not payload["team"] and normalized_id:
        payload["team"] = _read_team_graph_reference(normalized_id) or {
            "teamId": normalized_id,
            "name": "",
        }
    if normalized_type == "agent" and not payload["agent"] and normalized_id:
        try:
            payload["agent"] = s.agent_directory_service.get_agent(normalized_id) or {"agentId": normalized_id}
        except Exception:
            payload["agent"] = {"agentId": normalized_id}
    return payload


def _coerce_owner_context(value: Any) -> dict[str, Any]:
    s = _service()
    if isinstance(value, dict) and str(value.get("ownerType") or "").strip() in s.KNOWLEDGE_OWNER_TYPES:
        raw_type = str(value.get("ownerType") or "")
        return s._owner_context(
            raw_type,
            str(value.get("ownerId") or value.get("teamId") or value.get("agentId") or ""),
            team=value.get("team") if isinstance(value.get("team"), dict) else (value if raw_type == "team" else None),
            agent=value.get("agent") if isinstance(value.get("agent"), dict) else (value if raw_type == "agent" else None),
        )
    if isinstance(value, dict) and str(value.get("teamId") or "").strip():
        return s._owner_context("team", str(value.get("teamId") or ""), team=value)
    if isinstance(value, dict) and str(value.get("agentId") or "").strip():
        return s._owner_context("agent", str(value.get("agentId") or ""), agent=value)
    return s._owner_context("team", str(value or ""))


def _normalize_owner_type(owner_type: Any) -> str:
    s = _service()
    normalized = str(owner_type or "").strip().lower()
    if not normalized:
        return ""
    if normalized not in s.KNOWLEDGE_OWNER_TYPES:
        raise s.TeamKnowledgeError(f"Unsupported knowledge owner type: {owner_type}")
    return normalized


def _iter_knowledge_owners(
    *,
    agent_id: str = "",
    include_archived: bool = True,
    include_all_agents: bool = False,
) -> list[dict[str, Any]]:
    s = _service()
    owners: list[dict[str, Any]] = []
    normalized_agent_id = str(agent_id or "").strip()
    if normalized_agent_id:
        agent = s.agent_directory_service.get_agent(normalized_agent_id, include_archived=include_archived)
        if agent:
            owners.append(s._owner_context("agent", normalized_agent_id, agent=agent))
    elif include_all_agents:
        for agent in s.agent_directory_service.list_agents(include_archived=include_archived):
            agent_id_value = str(agent.get("agentId") or "").strip()
            if agent_id_value:
                owners.append(s._owner_context("agent", agent_id_value, agent=agent))
    for team in s.team_service.list_teams_compact(include_archived=include_archived).get("teams") or []:
        team_id = str(team.get("teamId") or "").strip()
        if team_id:
            owners.append(s._owner_context("team", team_id, team=team))
    return owners


def _knowledge_root(team_id: str) -> Path:
    s = _service()
    return s._route_team_knowledge_workspace_path(
        "teams",
        s._safe_token(team_id, default="team", max_length=96),
        "knowledge",
    )


def _knowledge_root_for_owner(owner_value: Any) -> Path:
    s = _service()
    owner = s._coerce_owner_context(owner_value)
    owner_type = str(owner.get("ownerType") or "team")
    owner_id = str(owner.get("ownerId") or "").strip()
    if owner_type == "agent":
        return s._route_team_knowledge_workspace_path(
            "agents",
            s._safe_token(owner_id, default="agent", max_length=128),
            "knowledge",
        )
    return s._knowledge_root(owner_id)


def _knowledge_bases_path_for_owner(owner_value: Any) -> Path:
    s = _service()
    return s._knowledge_root_for_owner(owner_value) / "knowledge_bases.json"


def _knowledge_bases_path(team_id: str) -> Path:
    s = _service()
    return s._knowledge_root(team_id) / "knowledge_bases.json"


def _source_artifacts_path_for_owner(owner_value: Any) -> Path:
    s = _service()
    return s._knowledge_root_for_owner(owner_value) / "source_artifacts.jsonl"


def _source_artifacts_path(team_id: str) -> Path:
    s = _service()
    return s._knowledge_root(team_id) / "source_artifacts.jsonl"


def _owner_source_governance_path(owner_value: Any) -> Path:
    s = _service()
    return s._knowledge_root_for_owner(owner_value) / "source_governance.json"


def _owner_inbox_root_for_owner(owner_value: Any) -> Path:
    s = _service()
    return s._knowledge_root_for_owner(owner_value) / "inbox"


def _owner_inbox_source_dir(owner_value: Any, inbox_source_id: str) -> Path:
    s = _service()
    safe_id = s._safe_token(inbox_source_id, default="source", max_length=128)
    return s._owner_inbox_root_for_owner(owner_value) / "sources" / safe_id


def _owner_source_index_path(owner_value: Any) -> Path:
    s = _service()
    return s._owner_inbox_root_for_owner(owner_value) / "source_index.jsonl"


def _owner_source_review_queue_path(owner_value: Any) -> Path:
    s = _service()
    return s._owner_inbox_root_for_owner(owner_value) / "review_queue.jsonl"


def _owner_source_rejected_path(owner_value: Any) -> Path:
    s = _service()
    return s._owner_inbox_root_for_owner(owner_value) / "rejected.jsonl"


def _proposals_path_for_owner(owner_value: Any) -> Path:
    s = _service()
    return s._knowledge_root_for_owner(owner_value) / "refinement_proposals.jsonl"


def _proposals_path(team_id: str) -> Path:
    s = _service()
    return s._knowledge_root(team_id) / "refinement_proposals.jsonl"


def _batches_path_for_owner(owner_value: Any) -> Path:
    s = _service()
    return s._knowledge_root_for_owner(owner_value) / "batches.jsonl"


def _batches_path(team_id: str) -> Path:
    s = _service()
    return s._knowledge_root(team_id) / "batches.jsonl"


def _items_path_for_owner(owner_value: Any) -> Path:
    s = _service()
    return s._knowledge_root_for_owner(owner_value) / "items.jsonl"


def _items_path(team_id: str) -> Path:
    s = _service()
    return s._knowledge_root(team_id) / "items.jsonl"


def _audit_path_for_owner(owner_value: Any) -> Path:
    s = _service()
    return s._knowledge_root_for_owner(owner_value) / "audit.jsonl"


def _audit_path(team_id: str) -> Path:
    s = _service()
    return s._knowledge_root(team_id) / "audit.jsonl"


def _rating_suggestions_path_for_owner(owner_value: Any) -> Path:
    s = _service()
    return s._knowledge_root_for_owner(owner_value) / "rating_suggestions.jsonl"


def _rating_suggestions_path(team_id: str) -> Path:
    s = _service()
    return s._knowledge_root(team_id) / "rating_suggestions.jsonl"


def _developer_sandbox_module():
    s = _service()
    from core.infrastructure import developer_sandbox

    return developer_sandbox


def _route_team_knowledge_workspace_path(*parts: str, intent: str = "state", seed: bool = True) -> Path:
    s = _service()
    return s._developer_sandbox_module().route_workspace_path(
        s._project_root(),
        "team_knowledge",
        *parts,
        intent=intent,
        seed=seed,
    )


def _assert_central_source_write_allowed() -> None:
    s = _service()
    from core.infrastructure.native_runtime import is_launcher_assistant_process

    # A live assistant owns only its profile. In developer mode its notes,
    # registry and index stay in the same sandbox. Offline project imports
    # retain the original promotion restriction and cannot seed that sandbox.
    intent = "central_promotion"
    if is_launcher_assistant_process():
        from core.assistant_runtime import native

        if native._STARTED and not native._OFFLINE_MIGRATION:
            intent = "state"
    s._route_team_knowledge_workspace_path("knowledge", "sources", intent=intent, seed=False)


def _central_knowledge_root() -> Path:
    s = _service()
    return s._route_team_knowledge_workspace_path("knowledge", intent="state", seed=True)


def _central_sources_root() -> Path:
    s = _service()
    return s._central_knowledge_root() / "sources"


def _central_source_accepted_dir() -> Path:
    s = _service()
    return s._central_sources_root() / "accepted"


def _central_source_registry_root() -> Path:
    s = _service()
    return s._central_sources_root() / "registry"


def _central_source_registry_path() -> Path:
    s = _service()
    return s._central_source_registry_root() / "source_registry.jsonl"


def _central_owner_refs_path() -> Path:
    s = _service()
    return s._central_source_registry_root() / "owner_refs.jsonl"


def _central_promotion_log_path() -> Path:
    s = _service()
    return s._central_source_registry_root() / "promotion_log.jsonl"


def _project_root() -> Path:
    s = _service()
    root = Path(s.PROJECT_ROOT).resolve()
    return root.parent if root.name.lower() == "workspace" else root


def _sync_roots() -> None:
    s = _service()
    if s.team_service.PROJECT_ROOT != s.PROJECT_ROOT:
        s.team_service.PROJECT_ROOT = s.PROJECT_ROOT
    if s.chat_room_service.PROJECT_ROOT != s.PROJECT_ROOT:
        s.chat_room_service.PROJECT_ROOT = s.PROJECT_ROOT
    if s.agent_directory_service.PROJECT_ROOT != s.PROJECT_ROOT:
        s.agent_directory_service.PROJECT_ROOT = s.PROJECT_ROOT


def _safe_token(value: Any, *, default: str, max_length: int) -> str:
    s = _service()
    text = str(value or "").strip()
    if not text:
        return default
    text = s._SAFE_ID_FRAGMENT.sub("-", text).strip(".-_")
    return (text or default)[:max_length]


def _owner_scoped_knowledge_base_id(owner_value: Any, knowledge_base_id: str) -> str:
    s = _service()
    owner = s._coerce_owner_context(owner_value)
    owner_type = s._safe_token(owner.get("ownerType"), default="", max_length=32)
    owner_id = s._safe_token(owner.get("ownerId"), default="", max_length=128)
    base_id = s._safe_token(knowledge_base_id, default="", max_length=128)
    if owner_type and owner_id and base_id:
        return f"{owner_type}:{owner_id}:{base_id}"
    return base_id


def _parse_owner_scoped_knowledge_base_id(value: Any) -> tuple[str, str, str]:
    s = _service()
    normalized = str(value or "").strip()
    parts = normalized.split(":", 2)
    if len(parts) == 3 and parts[0].strip() in s.KNOWLEDGE_OWNER_TYPES and parts[1].strip() and parts[2].strip():
        owner_type = s._safe_token(parts[0], default="", max_length=32)
        owner_id = s._safe_token(parts[1], default="", max_length=128)
        base_id = s._safe_token(parts[2], default="", max_length=128)
        return owner_type, owner_id, base_id
    return "", "", s._safe_token(normalized, default="", max_length=128)


def _new_id(prefix: str, existing_ids: set[str], name: str) -> str:
    s = _service()
    base = f"{prefix}-{s._safe_token(name, default=prefix, max_length=42).lower()}"
    candidate = base
    index = 2
    while candidate in existing_ids:
        candidate = f"{base}-{index}"
        index += 1
    return candidate


def _new_event_id(prefix: str) -> str:
    s = _service()
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _unique_strings(values: Any) -> list[str]:
    s = _service()
    raw = [values] if isinstance(values, str) else list(values or [])
    result: list[str] = []
    for item in raw:
        text = trim_lines(str(item or ""), max_lines=1).strip()
        if text and text not in result:
            result.append(text)
    return result
