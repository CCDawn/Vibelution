"""Team knowledge owner inbox and central source promotion.

Claim scope: owner source governance, collect/list/review inbox, central
promotion/dedupe, central list, and direct-ingest after accept.
Late-binds ``team_knowledge_service`` for store, permissions, and remaining facade APIs.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from core.chat.chat_task_types import trim_lines


def _service():
    from core.web.services import team_knowledge_service

    return team_knowledge_service


def _find_idempotent_source_record(
    sources: list[dict[str, Any]],
    idempotency_record: dict[str, str],
) -> dict[str, Any] | None:
    return next(
        (
            item
            for item in sources
            if isinstance(item, dict)
            and isinstance(item.get("_idempotency"), dict)
            and str(item["_idempotency"].get("scopeHash") or "") == idempotency_record["scopeHash"]
        ),
        None,
    )


def _best_effort_rmtree(path_value: Any) -> None:
    """Best-effort staging cleanup; orphan tolerance never gets worse than leaving the tree."""
    if not path_value:
        return
    s = _service()
    try:
        shutil.rmtree(s._extended_fs_path(Path(path_value)), ignore_errors=True)
    except OSError:
        pass


_INTERNAL_SOURCE_FIELDS = {
    "_idempotency",
    "_sessionAttachmentCollectorAgentId",
    "_teamStewardPackProposerAgentId",
}


def _public_source(source: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in source.items() if key not in _INTERNAL_SOURCE_FIELDS}


def _session_attachment_idempotency_record(
    *,
    owner: dict[str, Any],
    actor_agent_id: str,
    session_id: str,
    attachment_id: str,
    idempotency_key: str,
    file_hash: str,
    filename: str,
    content_type: str,
    attachment_kind: str,
    title: str,
    summary: str,
) -> dict[str, str] | None:
    normalized_key = str(idempotency_key or "").strip()
    if not normalized_key:
        return None
    if len(normalized_key) > 200 or any(ord(char) < 32 or ord(char) == 127 for char in normalized_key):
        raise _service().TeamKnowledgeError("Idempotency-Key must contain at most 200 printable characters.")

    def digest(value: dict[str, Any]) -> str:
        encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    key_hash = hashlib.sha256(normalized_key.encode("utf-8")).hexdigest()
    scope_hash = digest(
        {
            "ownerType": owner["ownerType"],
            "ownerId": owner["ownerId"],
            "actorAgentId": actor_agent_id,
            "idempotencyKeyHash": key_hash,
        }
    )
    request_fingerprint = digest(
        {
            "ownerType": owner["ownerType"],
            "ownerId": owner["ownerId"],
            "actorAgentId": actor_agent_id,
            "sessionId": session_id,
            "attachmentId": attachment_id,
            "sourceHash": file_hash,
            "filename": filename,
            "contentType": content_type,
            "attachmentKind": attachment_kind,
            "title": title,
            "summary": summary,
        }
    )
    return {"scopeHash": scope_hash, "requestFingerprint": request_fingerprint}


def _source_collection_idempotency_record(
    *,
    owner: dict[str, Any],
    actor_agent_id: str,
    idempotency_key: str,
    source_type: str,
    source_ref: dict[str, Any],
    original_content: str,
    original_filename: str,
    source_created_at: str,
    captured_by: str,
    source_hash: str,
    evidence_range: dict[str, Any],
    title: str,
    summary: str,
    local_file_paths: list[Any],
) -> dict[str, str] | None:
    normalized_key = str(idempotency_key or "").strip()
    if not normalized_key:
        return None
    if len(normalized_key) > 200 or any(ord(char) < 32 or ord(char) == 127 for char in normalized_key):
        raise _service().TeamKnowledgeError("Idempotency-Key must contain at most 200 printable characters.")

    s = _service()
    key_hash = hashlib.sha256(normalized_key.encode("utf-8")).hexdigest()
    scope_hash = hashlib.sha256(
        json.dumps(
            {
                "ownerType": owner["ownerType"],
                "ownerId": owner["ownerId"],
                "actorAgentId": actor_agent_id,
                "idempotencyKeyHash": key_hash,
            },
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    local_copy_fingerprints: list[dict[str, Any]] = []
    for raw_item in list(local_file_paths or [])[: s.MAX_LOCAL_SOURCE_COPIES]:
        spec = raw_item if isinstance(raw_item, dict) else {"path": raw_item}
        resolved = s._resolve_copyable_local_file(spec.get("path") or spec.get("sourcePath") or spec.get("filePath"))
        local_copy_fingerprints.append(
            {
                "candidateId": s._safe_token(spec.get("candidateId") or spec.get("sourceId") or "", default="", max_length=96),
                "title": trim_lines(str(spec.get("title") or (resolved.name if resolved else "")), max_lines=1).strip(),
                "filename": s._safe_source_filename(resolved.name, default="source.bin") if resolved else "",
                "sha256": s._sha256_local_file(resolved) if resolved else "",
                "originRef": trim_lines(str(spec.get("originRef") or ""), max_lines=1).strip()[:240],
            }
        )

    request_payload = {
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "actorAgentId": actor_agent_id,
        "sourceType": source_type,
        "sourceRef": source_ref,
        "originalContentHash": hashlib.sha256(str(original_content or "").encode("utf-8")).hexdigest(),
        "originalFilename": original_filename,
        "sourceCreatedAt": source_created_at,
        "capturedBy": captured_by,
        "sourceHash": source_hash,
        "evidenceRange": evidence_range,
        "title": title,
        "summary": summary,
        "localCopies": local_copy_fingerprints,
    }
    request_fingerprint = hashlib.sha256(
        json.dumps(request_payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {"scopeHash": scope_hash, "requestFingerprint": request_fingerprint}


def update_owner_source_governance(
    owner_type: str,
    owner_id: str,
    *,
    local_steward_agent_ids: list[str] | None = None,
    actor_agent_id: str = "",
) -> dict[str, Any]:
    """Configure owner-local source stewards for the owner inbox."""

    s = _service()
    owner = s._require_owner_context(owner_type, owner_id)
    actor_id = str(actor_agent_id or "").strip()
    if not s._can_configure_owner_source_governance(owner, actor_id):
        raise s.TeamKnowledgePermissionError("Agent is not allowed to configure this source governance scope.")
    now = s.utc_now_iso()
    payload = {
        "schemaVersion": s.SCHEMA_VERSION,
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "teamId": owner["ownerId"] if owner["ownerType"] == "team" else "",
        "agentId": owner["ownerId"] if owner["ownerType"] == "agent" else "",
        "localStewardAgentIds": s._unique_strings(local_steward_agent_ids or []),
        "updatedByAgentId": actor_id,
        "updatedAt": now,
    }
    with s._LOCK:
        s._write_json(s._owner_source_governance_path(owner), payload)
        s._append_audit(owner, "knowledge.source_governance.updated", payload, actor_agent_id=actor_id)
    s._record_event(
        "knowledge.source_governance.updated",
        owner,
        "",
        actor_agent_id=actor_id,
        fields={"localStewardCount": len(payload["localStewardAgentIds"])},
    )
    return payload


def ensure_owner_source_review_grant(owner_type: str, owner_id: str, agent_id: str) -> dict[str, Any]:
    """Idempotently grant one agent owner-source review permission for an owner.

    Server-authoritative ensure used by the trusted knowledge-ingestion gate
    (source collection writeback auto-ingestion): it deliberately skips the
    ``_can_configure_owner_source_governance`` check, mirroring
    ``ensure_knowledge_base_review_grant`` on the knowledge-base side. This only
    adds the named agent to this owner's ``localStewardAgentIds`` (preserving
    existing entries, deduplicated); it never widens REVIEW_ROLES or any other
    owner's governance scope.
    """
    s = _service()
    owner = s._require_owner_context(owner_type, owner_id)
    normalized_agent_id = str(agent_id or "").strip()
    if not normalized_agent_id:
        raise s.TeamKnowledgePermissionError("Agent identity is required to grant owner source review.")
    # 读-判-合并-写必须整体持锁：锁外读 governance 再锁内整体覆盖写，
    # 并发 ensure 会让后写者覆盖先写者（丢失另一条 steward 授权）。
    with s._LOCK:
        existing = s._source_governance_for_owner(owner)
        steward_ids = list(existing.get("localStewardAgentIds") or [])
        if normalized_agent_id in steward_ids:
            return {
                "schemaVersion": existing.get("schemaVersion") or s.SCHEMA_VERSION,
                "ownerType": owner["ownerType"],
                "ownerId": owner["ownerId"],
                "teamId": owner["ownerId"] if owner["ownerType"] == "team" else "",
                "agentId": owner["ownerId"] if owner["ownerType"] == "agent" else "",
                "localStewardAgentIds": steward_ids,
                "updatedByAgentId": "",
                "updatedAt": str(existing.get("updatedAt") or ""),
            }
        steward_ids.append(normalized_agent_id)
        now = s.utc_now_iso()
        payload = {
            "schemaVersion": s.SCHEMA_VERSION,
            "ownerType": owner["ownerType"],
            "ownerId": owner["ownerId"],
            "teamId": owner["ownerId"] if owner["ownerType"] == "team" else "",
            "agentId": owner["ownerId"] if owner["ownerType"] == "agent" else "",
            "localStewardAgentIds": s._unique_strings(steward_ids),
            "updatedByAgentId": normalized_agent_id,
            "updatedAt": now,
        }
        s._write_json(s._owner_source_governance_path(owner), payload)
        s._append_audit(owner, "knowledge.source_governance.updated", payload, actor_agent_id=normalized_agent_id)
    s._record_event(
        "knowledge.source_governance.updated",
        owner,
        "",
        actor_agent_id=normalized_agent_id,
        fields={"localStewardCount": len(payload["localStewardAgentIds"])},
    )
    return payload


def collect_source_to_inbox(
    owner_type: str,
    owner_id: str,
    *,
    source_type: str,
    source_ref: dict[str, Any] | None = None,
    original_content: str = "",
    original_filename: str = "",
    source_created_at: str = "",
    captured_by: str = "",
    source_hash: str = "",
    evidence_range: dict[str, Any] | None = None,
    title: str = "",
    summary: str = "",
    actor_agent_id: str = "",
    local_file_paths: list[Any] | None = None,
    _minimal_audit: bool = False,
    _idempotency: dict[str, str] | None = None,
    _idempotency_key: str = "",
    _session_attachment_collector_agent_id: str = "",
    _team_steward_pack_proposer_agent_id: str = "",
) -> dict[str, Any]:
    """Stage raw source material inside the owning Team/Agent workspace."""

    s = _service()
    owner = s._require_owner_context(owner_type, owner_id)
    actor_id = str(actor_agent_id or captured_by or "").strip()
    if not s._can_collect_owner_source(owner, actor_id):
        raise s.TeamKnowledgePermissionError("Agent is not allowed to collect sources for this owner.")
    normalized_type = str(source_type or "").strip()
    if normalized_type not in s.SOURCE_TYPES:
        raise s.TeamKnowledgeError(f"Unsupported source type: {source_type}")
    normalized_ref = s._bounded_dict(source_ref if isinstance(source_ref, dict) else {})
    if normalized_type == "team_chat_refinement":
        if str(owner.get("ownerType") or "") != "team":
            raise s.TeamKnowledgeError("team_chat_refinement sources require a Team owner.")
        s._validate_team_chat_source(owner["team"], normalized_ref)
    safe_title = trim_lines(title or normalized_type, max_lines=1).strip()
    safe_summary = trim_lines(summary or "", max_lines=16).strip()
    safe_content = str(original_content or "")
    normalized_hash = trim_lines(
        source_hash or s._source_hash_with_content(normalized_ref, safe_title, safe_summary, safe_content),
        max_lines=1,
    ).strip()
    safe_source_created_at = trim_lines(source_created_at or "", max_lines=1).strip()
    safe_captured_by = trim_lines(captured_by or actor_id or "user", max_lines=1).strip()
    safe_filename = s._safe_source_filename(original_filename, default=f"{normalized_type}.txt")
    normalized_evidence_range = s._bounded_dict(evidence_range if isinstance(evidence_range, dict) else {})
    if _idempotency_key:
        if _idempotency:
            raise s.TeamKnowledgeError("Pass either an idempotency key or an idempotency record, not both.")
        _idempotency = _source_collection_idempotency_record(
            owner=owner,
            actor_agent_id=actor_id,
            idempotency_key=_idempotency_key,
            source_type=normalized_type,
            source_ref=normalized_ref,
            original_content=safe_content,
            original_filename=safe_filename,
            source_created_at=safe_source_created_at,
            captured_by=safe_captured_by,
            source_hash=normalized_hash,
            evidence_range=normalized_evidence_range,
            title=safe_title,
            summary=safe_summary,
            local_file_paths=list(local_file_paths or []),
        )
    idempotency_record = (
        {
            "scopeHash": str(_idempotency["scopeHash"]),
            "requestFingerprint": str(_idempotency["requestFingerprint"]),
        }
        if isinstance(_idempotency, dict) and _idempotency.get("scopeHash") and _idempotency.get("requestFingerprint")
        else None
    )
    trusted_attachment_collector_id = str(_session_attachment_collector_agent_id or "").strip()
    if trusted_attachment_collector_id:
        if trusted_attachment_collector_id != actor_id:
            raise s.TeamKnowledgePermissionError("The session attachment collector must match the authorized actor.")
    trusted_steward_pack_proposer_id = str(_team_steward_pack_proposer_agent_id or "").strip()
    if trusted_steward_pack_proposer_id:
        if owner["ownerType"] != "team":
            raise s.TeamKnowledgeError("The Team steward-pack proposer marker requires a Team owner.")
        if trusted_steward_pack_proposer_id != actor_id:
            raise s.TeamKnowledgePermissionError("The Team steward-pack proposer must match the authorized actor.")

    with s._LOCK:
        sources = s._read_jsonl(s._owner_source_index_path(owner))
        if idempotency_record:
            existing = _find_idempotent_source_record(sources, idempotency_record)
            if existing is not None:
                old_record = existing.get("_idempotency") if isinstance(existing.get("_idempotency"), dict) else {}
                if str(old_record.get("requestFingerprint") or "") != idempotency_record["requestFingerprint"]:
                    raise s.TeamKnowledgeIdempotencyConflictError(
                        "Idempotency-Key was already used for a different source inbox request."
                    )
                # Return the persisted record as-is so a retry cannot reset a review decision.
                return _public_source(existing)
        inbox_source_id = s._new_event_id("inboxsrc")

    # Heavy staging I/O (original file write, per-copy sha256, copy2) runs
    # outside the shared write lock: the target directory is isolated by the
    # freshly allocated inbox_source_id and the registry is only mutated after
    # staging has fully succeeded, under the commit lock below.
    try:
        original_path = s._write_owner_inbox_source_file(
            owner,
            inbox_source_id,
            original_filename=original_filename,
            original_content=safe_content,
            source_ref=normalized_ref,
            title=safe_title,
            summary=safe_summary,
        )
        local_copies = s._stage_local_source_copies(
            owner,
            inbox_source_id,
            local_file_paths or [],
        )
    except Exception:
        _best_effort_rmtree(s._owner_inbox_source_dir(owner, inbox_source_id))
        raise
    if local_copies:
        normalized_ref["localCopies"] = local_copies

    with s._LOCK:
        sources = s._read_jsonl(s._owner_source_index_path(owner))
        if idempotency_record:
            existing = _find_idempotent_source_record(sources, idempotency_record)
            if existing is not None:
                old_record = existing.get("_idempotency") if isinstance(existing.get("_idempotency"), dict) else {}
                # A concurrent request holding the same key won the registration
                # race while this request staged; drop this attempt's orphan
                # staging tree (isolated by its unique inbox_source_id).
                _best_effort_rmtree(s._owner_inbox_source_dir(owner, inbox_source_id))
                if str(old_record.get("requestFingerprint") or "") != idempotency_record["requestFingerprint"]:
                    raise s.TeamKnowledgeIdempotencyConflictError(
                        "Idempotency-Key was already used for a different source inbox request."
                    )
                # Return the persisted record as-is so a retry cannot reset a review decision.
                return _public_source(existing)
        now = s.utc_now_iso()
        source = {
            "schemaVersion": s.SCHEMA_VERSION,
            "inboxSourceId": inbox_source_id,
            "ownerType": owner["ownerType"],
            "ownerId": owner["ownerId"],
            "teamId": owner["ownerId"] if owner["ownerType"] == "team" else "",
            "agentId": owner["ownerId"] if owner["ownerType"] == "agent" else "",
            "sourceType": normalized_type,
            "sourceRef": normalized_ref,
            "sourceCreatedAt": safe_source_created_at,
            "capturedBy": safe_captured_by,
            "capturedAt": now,
            "sourceHash": normalized_hash,
            "evidenceRange": normalized_evidence_range,
            "title": safe_title,
            "summary": safe_summary,
            "originalFilename": safe_filename,
            "originalPath": s._project_relative_path(original_path),
            "localCopies": local_copies,
            "status": "pending",
            "curationStatus": "owner_inbox",
            "centralSourceId": "",
            "dedupeStatus": "",
            "reviewedAt": "",
            "reviewedByAgentId": "",
            "resolutionNote": "",
            "updatedAt": now,
        }
        if idempotency_record:
            source["_idempotency"] = idempotency_record
        if trusted_attachment_collector_id:
            source["_sessionAttachmentCollectorAgentId"] = trusted_attachment_collector_id
        if trusted_steward_pack_proposer_id:
            source["_teamStewardPackProposerAgentId"] = trusted_steward_pack_proposer_id
        sources.append(source)
        s._write_jsonl(s._owner_source_index_path(owner), sources)
        s._rewrite_owner_source_review_queue_locked(owner, sources)
        audit_payload = {"status": "pending"} if _minimal_audit else source
        s._append_audit(owner, "knowledge.source_inbox.collected", audit_payload, actor_agent_id=actor_id)
    s._record_event(
        "knowledge.source_inbox.collected",
        owner,
        "",
        actor_agent_id=actor_id,
        fields=(
            {"localCopyCount": len(local_copies)}
            if _minimal_audit
            else {
                "inboxSourceId": inbox_source_id,
                "sourceType": normalized_type,
                "localCopyCount": len(local_copies),
            }
        ),
    )
    return _public_source(source)


def collect_session_attachment_to_inbox(
    owner_type: str,
    owner_id: str,
    *,
    session_id: str,
    attachment_id: str,
    actor_agent_id: str,
    title: str = "",
    summary: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    """Copy one ready attachment from the actor's own session into owner Inbox.

    The caller supplies identifiers only. Local paths are resolved from the
    session attachment registry and never accepted from the request body.
    This only creates a pending Inbox source; a reviewer still controls
    promotion to central and formal knowledge.
    """

    s = _service()
    started_at = time.perf_counter()
    owner = s._require_owner_context(owner_type, owner_id)
    normalized_actor_id = str(actor_agent_id or "").strip()
    normalized_session_id = str(session_id or "").strip()
    normalized_attachment_id = str(attachment_id or "").strip()
    normalized_idempotency_key = str(idempotency_key or "").strip()
    if not normalized_session_id or not normalized_attachment_id:
        raise s.TeamKnowledgeError("sessionId and attachmentId are required for session attachment ingestion.")
    if len(normalized_idempotency_key) > 200 or any(
        ord(char) < 32 or ord(char) == 127 for char in normalized_idempotency_key
    ):
        raise s.TeamKnowledgeError("Idempotency-Key must contain at most 200 printable characters.")
    if not s._can_collect_owner_source(owner, normalized_actor_id):
        raise s.TeamKnowledgePermissionError("Agent is not allowed to collect sources for this owner.")
    authorized_at = time.perf_counter()

    from core.web.services import session_service
    from core.web.services.session import document_attachments, image_attachments

    try:
        session_agent_id = session_service._session_agent_id_snapshot(normalized_session_id)
    except session_service.SessionNotFoundError as exc:
        raise s.TeamKnowledgeNotFoundError("Session not found.") from exc
    if session_agent_id != normalized_actor_id:
        raise s.TeamKnowledgePermissionError("Only the Agent bound to the session can stage its attachments.")
    with session_service._CHAT_STATE_LOCK:
        conversation = session_service.load_session_chat_state(
            session_service.PROJECT_ROOT,
            normalized_session_id,
        )
        attachment = session_service._find_session_attachment_metadata(
            conversation,
            normalized_attachment_id,
        )
    if not attachment or str(attachment.get("artifactId") or "").strip() != normalized_attachment_id:
        raise s.TeamKnowledgeNotFoundError("Session attachment not found.")
    attachment_kind = str(attachment.get("kind") or "").strip().lower()
    attachment_status = str(attachment.get("status") or "").strip().lower()
    if attachment_kind not in {"user_document", "user_image"} or attachment_status not in {"", "ready"}:
        raise s.TeamKnowledgeError("Only ready user-uploaded session attachments can be staged.")

    artifact_id = normalized_attachment_id
    filename = s._safe_source_filename(
        attachment.get("filename") or artifact_id,
        default="session-attachment.bin",
    )
    content_type = str(attachment.get("contentType") or "").split(";", 1)[0].strip().lower()
    is_document = document_attachments.is_document_attachment(attachment)
    try:
        if is_document:
            attachment_path, _resolved_content_type = document_attachments.resolve_session_document_artifact(
                normalized_session_id,
                artifact_id,
            )
            size_limit = document_attachments.SESSION_DOCUMENT_MAX_BYTES
            extension = Path(artifact_id).suffix.lower().lstrip(".")
        else:
            attachment_path, _resolved_content_type = image_attachments.resolve_session_image_artifact(
                normalized_session_id,
                artifact_id,
            )
            size_limit = session_service._SESSION_USER_IMAGE_MAX_BYTES
            extension = Path(artifact_id).suffix.lower().lstrip(".")
    except FileNotFoundError as exc:
        raise s.TeamKnowledgeNotFoundError("Session attachment not found.") from exc
    attachment_resolved_at = time.perf_counter()
    try:
        file_size = attachment_path.stat().st_size
        if file_size <= 0 or file_size > size_limit:
            raise s.TeamKnowledgeError("Session attachment exceeds the supported ingestion size.")
        file_bytes = attachment_path.read_bytes()
    except OSError as exc:
        raise s.TeamKnowledgeNotFoundError("Session attachment could not be read.") from exc
    file_hash = "sha256:" + hashlib.sha256(file_bytes).hexdigest()
    content_read_at = time.perf_counter()
    safe_title = trim_lines(title or filename, max_lines=1).strip()
    safe_summary = trim_lines(summary or "", max_lines=16).strip()
    idempotency_record = _session_attachment_idempotency_record(
        owner=owner,
        actor_agent_id=normalized_actor_id,
        session_id=normalized_session_id,
        attachment_id=artifact_id,
        idempotency_key=normalized_idempotency_key,
        file_hash=file_hash,
        filename=filename,
        content_type=content_type,
        attachment_kind=attachment_kind,
        title=safe_title,
        summary=safe_summary,
    )
    origin_ref = f"session_attachment:{normalized_session_id}:{artifact_id}"[:240]
    def stage_source() -> tuple[dict[str, Any], float]:
        try:
            extracted_text = (
                document_attachments.extract_document_text(file_bytes, extension=extension)
                if is_document
                else ""
            )
        except ValueError as exc:
            raise s.TeamKnowledgeError(str(exc)) from exc
        extracted_text = str(extracted_text or "").replace("\r\n", "\n").replace("\r", "\n")
        max_text_chars = 200_000
        truncated_chars = max(0, len(extracted_text) - max_text_chars)
        safe_content = extracted_text[:max_text_chars]
        source_ref = {
            "note": f"Session attachment: {filename}",
            "sourceKind": "session_attachment",
            "sessionId": normalized_session_id,
            "attachmentId": artifact_id,
            "originalFilename": filename,
            "contentType": content_type,
            "attachmentKind": attachment_kind,
            "contentTrust": "untrusted_source_material",
            "documentHash": file_hash,
            "extractedTextSha256": "sha256:" + hashlib.sha256(safe_content.encode("utf-8")).hexdigest(),
            "textTruncated": bool(truncated_chars),
            "truncatedCharacters": truncated_chars,
        }
        body_filename = (
            f"{Path(filename).stem}.extracted.txt"
            if safe_content and extension == "pdf"
            else filename if safe_content else "session-attachment.json"
        )
        source = collect_source_to_inbox(
            owner["ownerType"],
            owner["ownerId"],
            source_type="manual_user_entry",
            source_ref=source_ref,
            original_content=safe_content,
            original_filename=body_filename,
            source_hash=file_hash,
            title=safe_title,
            summary=safe_summary,
            actor_agent_id=normalized_actor_id,
            local_file_paths=[
                {
                    "path": str(attachment_path),
                    "title": filename,
                    "originRef": origin_ref,
                }
            ],
            _minimal_audit=True,
            _idempotency=idempotency_record,
            _session_attachment_collector_agent_id=normalized_actor_id,
        )
        return source, time.perf_counter()

    lock_wait_started_at = time.perf_counter()
    existing: dict[str, Any] | None = None
    idempotency_outcome = "created"
    lock_acquired_at = lock_wait_started_at
    if idempotency_record:
        with s._LOCK:
            lock_acquired_at = time.perf_counter()
            sources = s._read_jsonl(s._owner_source_index_path(owner))
            existing = _find_idempotent_source_record(sources, idempotency_record)
    staged: dict[str, Any]
    if existing is not None:
        old_record = existing.get("_idempotency") if isinstance(existing.get("_idempotency"), dict) else {}
        idempotency_outcome = (
            "replayed"
            if str(old_record.get("requestFingerprint") or "") == idempotency_record["requestFingerprint"]
            else "conflict"
        )
        staged = _public_source(existing)
        collected_at = time.perf_counter()
    else:
        # Document text extraction and inbox staging run outside the shared
        # write lock (PDF extraction is heavy CPU/IO); the reentrant
        # ``collect_source_to_inbox`` performs its own locked admission —
        # including the same-key replay re-check — and the registration.
        staged, collected_at = stage_source()
    phase_timings_ms = {
        "ownerAuthorization": round((authorized_at - started_at) * 1000, 3),
        "sessionAndAttachmentResolve": round((attachment_resolved_at - authorized_at) * 1000, 3),
        "attachmentRead": round((content_read_at - attachment_resolved_at) * 1000, 3),
        "lockWait": round((lock_acquired_at - lock_wait_started_at) * 1000, 3),
        "inboxCollection": round((collected_at - content_read_at) * 1000, 3),
        "total": round((collected_at - started_at) * 1000, 3),
    }
    if idempotency_outcome == "conflict":
        s._record_event(
            "knowledge.source_inbox.attachment_idempotency_conflict",
            owner,
            "",
            actor_agent_id=normalized_actor_id,
            fields={"idempotencyOutcome": idempotency_outcome, "phaseTimingsMs": phase_timings_ms},
        )
        raise s.TeamKnowledgeIdempotencyConflictError(
            "Idempotency-Key was already used for a different session attachment source request."
        )
    if idempotency_outcome == "replayed":
        s._record_event(
            "knowledge.source_inbox.attachment_idempotency_replayed",
            owner,
            "",
            actor_agent_id=normalized_actor_id,
            fields={"idempotencyOutcome": idempotency_outcome, "phaseTimingsMs": phase_timings_ms},
        )
        return staged
    s._record_event(
        "knowledge.source_inbox.attachment_staged",
        owner,
        "",
        actor_agent_id=normalized_actor_id,
        fields={"idempotencyOutcome": "created" if idempotency_record else "unkeyed", "phaseTimingsMs": phase_timings_ms},
    )
    return staged


def list_owner_source_inbox(
    owner_type: str,
    owner_id: str,
    *,
    agent_id: str = "",
    status: str = "",
) -> dict[str, Any]:
    s = _service()
    owner = s._require_owner_context(owner_type, owner_id)
    actor_id = str(agent_id or "").strip()
    if not s._can_read_owner_source_inbox(owner, actor_id):
        raise s.TeamKnowledgePermissionError("Agent is not allowed to read this owner source inbox.")
    normalized_status = str(status or "").strip().lower()
    if normalized_status and normalized_status not in s.SOURCE_INBOX_STATUSES:
        raise s.TeamKnowledgeError(f"Unsupported source inbox status: {status}")
    sources = s._read_jsonl(s._owner_source_index_path(owner))
    if normalized_status:
        sources = [item for item in sources if str(item.get("status") or "") == normalized_status]
    sources.sort(key=lambda item: str(item.get("updatedAt") or item.get("capturedAt") or ""), reverse=True)
    return {
        "schemaVersion": s.SCHEMA_VERSION,
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "teamId": owner["ownerId"] if owner["ownerType"] == "team" else "",
        "agentId": owner["ownerId"] if owner["ownerType"] == "agent" else "",
        "actorAgentId": actor_id,
        "summary": s._source_inbox_summary(sources),
        "sources": [_public_source(item) for item in sources],
        "updatedAt": s.utc_now_iso(),
    }


def _read_staged_document_content(owner: dict[str, Any], source: dict[str, Any]) -> str:
    """Read only a verified session-document snapshot inside this owner Inbox."""
    s = _service()
    source_ref = source.get("sourceRef") if isinstance(source.get("sourceRef"), dict) else {}
    if (
        not source.get("_sessionAttachmentCollectorAgentId")
        or source_ref.get("sourceKind") != "session_attachment"
        or source_ref.get("attachmentKind") != "user_document"
        or source_ref.get("textTruncated") is not False
    ):
        raise s.TeamKnowledgeError("source_document requires a complete staged session document.")
    expected_hash = str(source_ref.get("extractedTextSha256") or "")
    if not expected_hash.startswith("sha256:") or len(expected_hash) != 71:
        raise s.TeamKnowledgeError("Document snapshot has no text checksum; stage the attachment again.")
    filename = str(source.get("originalFilename") or "")
    if not filename or s._safe_source_filename(filename, default="source.txt") != filename:
        raise s.TeamKnowledgeError("Invalid document snapshot filename.")
    source_dir = s._owner_inbox_source_dir(owner, str(source.get("inboxSourceId") or ""))
    # Resolve from the trusted owner directory, never from a caller-provided path.
    # Keep the owner path lexical: resolving its parents would trust a
    # symlink/junction that redirects the owner's sources into another folder.
    expected_dir = source_dir.absolute()
    expected_path = expected_dir / filename
    try:
        stored_path = s._project_path_from_relative(str(source.get("originalPath") or ""))
        resolved_path = stored_path.resolve(strict=True)
        if resolved_path != expected_path or stored_path.is_symlink():
            raise s.TeamKnowledgeError("Document snapshot path is outside its owner Inbox.")
        max_chars = s.MAX_FORMAL_KNOWLEDGE_CONTENT_CHARS
        if resolved_path.stat().st_size > max_chars * 4:
            raise s.TeamKnowledgeError(f"Knowledge content must not exceed {max_chars} characters.")
        with s._extended_fs_path(resolved_path).open(encoding="utf-8") as handle:
            content = handle.read(max_chars + 1)
    except s.TeamKnowledgeError:
        raise
    except (OSError, ValueError, UnicodeError) as exc:
        raise s.TeamKnowledgeError("Document snapshot could not be read safely.") from exc
    normalized_content = s._normalize_formal_knowledge_content(content)
    if not normalized_content:
        raise s.TeamKnowledgeError("Document snapshot contains no knowledge text.")
    actual_hash = "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()
    if actual_hash != expected_hash:
        raise s.TeamKnowledgeError("Document snapshot checksum mismatch; stage the attachment again.")
    return normalized_content


def review_owner_inbox_source(
    owner_type: str,
    owner_id: str,
    inbox_source_id: str,
    *,
    decision: str,
    reviewed_by_agent_id: str = "",
    resolution_note: str = "",
    duplicate_of: str = "",
    ingest_on_accept: bool = False,
    knowledge_base_id: str = "",
    knowledge_title: str = "",
    knowledge_summary: str = "",
    knowledge_content: str = "",
    knowledge_content_mode: str = "authored",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Resolve one owner inbox source and optionally direct-ingest it as formal knowledge."""

    s = _service()
    owner = s._require_owner_context(owner_type, owner_id)
    reviewer_id = str(reviewed_by_agent_id or "").strip()
    if not s._can_review_owner_source(owner, reviewer_id):
        raise s.TeamKnowledgePermissionError("Agent is not allowed to review this owner source inbox.")
    normalized_decision = s._normalize_source_review_decision(decision)
    normalized_content_mode = str(knowledge_content_mode or "authored").strip().lower()
    if normalized_content_mode not in {"authored", "source_document"}:
        raise s.TeamKnowledgeError("Unsupported knowledge content mode.")
    if normalized_content_mode == "source_document" and str(knowledge_content or ""):
        raise s.TeamKnowledgeError("source_document cannot include caller-written knowledgeContent.")
    wants_direct_ingest = bool(
        ingest_on_accept
        or str(knowledge_base_id or "").strip()
        or str(knowledge_content or "").strip()
        or str(knowledge_title or "").strip()
        or normalized_content_mode == "source_document"
    )
    if wants_direct_ingest and normalized_decision != "accepted":
        raise s.TeamKnowledgeError("Direct ingestion is only supported for accepted source reviews.")
    now = s.utc_now_iso()
    direct_ingestion: dict[str, Any] | None = None
    normalized_knowledge_content = ""
    staged_central: dict[str, Any] | None = None
    target_base: dict[str, Any] | None = None

    def _assert_source_reviewable(current: dict[str, Any]) -> None:
        current_status = str(current.get("status") or "")
        if current_status not in {"pending", "needs_more_context"}:
            raise s.TeamKnowledgeError("Only pending or needs_more_context inbox sources can be reviewed.")
        protected_collector_id = str(current.get("_sessionAttachmentCollectorAgentId") or "").strip()
        if (
            owner["ownerType"] == "team"
            and protected_collector_id
            and reviewer_id == protected_collector_id
        ):
            raise s.TeamKnowledgePermissionError(
                "A Team Agent cannot review their own staged session attachment source."
            )
        protected_steward_pack_proposer_id = str(current.get("_teamStewardPackProposerAgentId") or "").strip()
        if (
            owner["ownerType"] == "team"
            and protected_steward_pack_proposer_id
            and reviewer_id == protected_steward_pack_proposer_id
        ):
            raise s.TeamKnowledgePermissionError(
                "A Team Agent cannot review their own staged steward-pack source."
            )

    # --- Admission lock: status, self-review protection, and direct-ingestion
    # target permissions all complete inside the shared write lock, before any
    # promotion work runs (fxl-0026: permission checks must not move after
    # promotion).
    with s._LOCK:
        sources = s._read_jsonl(s._owner_source_index_path(owner))
        source = s._find_by_id(sources, "inboxSourceId", inbox_source_id)
        if not source:
            raise s.TeamKnowledgeNotFoundError("Inbox source not found.")
        _assert_source_reviewable(source)
        if wants_direct_ingest:
            target_owner, target_base = s._require_base_with_owner(knowledge_base_id)
            target_owner = s._coerce_owner_context(target_owner)
            if target_owner["ownerType"] != owner["ownerType"] or target_owner["ownerId"] != owner["ownerId"]:
                raise s.TeamKnowledgePermissionError(
                    "Direct ingestion target knowledge base must belong to the reviewed owner."
                )
            if not s._is_global_knowledge_steward(reviewer_id):
                s._require_permission(target_owner, target_base, reviewer_id, "review")
            # Creating the downstream source artifact also requires propose.
            # Reject before central promotion rather than leaving a partial review.
            s._require_permission(target_owner, target_base, reviewer_id, "propose")
            if str(target_base.get("status") or "active") != "active":
                raise s.TeamKnowledgeError("An archived knowledge base cannot receive proposals.")
        # Speculative staging plan: for accepted decisions, peek the central
        # hash dedupe under the lock so hashes already centrally promoted skip
        # the lock-free staging round. The authoritative dedupe re-check stays
        # inside the commit lock in _promote_owner_source_to_central_locked.
        central_staging_id = ""
        if normalized_decision == "accepted":
            source_hash = str(source.get("sourceHash") or "").strip()
            if not source_hash:
                raise s.TeamKnowledgeError("Inbox source requires sourceHash before central promotion.")
            s._assert_central_source_write_allowed()
            if not s._find_central_source_by_hash_locked(source_hash):
                central_staging_id = s._new_event_id("csrc")

    # --- Lock-free validation and staging. Staged inbox files are immutable
    # snapshots, so reading and hashing them cannot race a concurrent writer.
    if wants_direct_ingest:
        normalized_knowledge_content = (
            _read_staged_document_content(owner, source)
            if normalized_content_mode == "source_document"
            else s._normalize_formal_knowledge_content(knowledge_content)
        )
        if not normalized_knowledge_content:
            raise s.TeamKnowledgeError("Direct ingestion requires knowledgeContent.")
        s._tk_financial.validate_financial_source(
            target_base,
            str(source.get("sourceType") or ""),
            source.get("sourceRef") if isinstance(source.get("sourceRef"), dict) else {},
            content=normalized_knowledge_content,
        )
    if central_staging_id:
        staged_central = _stage_central_source_payload(owner, source, central_staging_id)

    central_source: dict[str, Any] | None = None
    promotion: dict[str, Any] | None = None
    # --- Commit lock: re-validate the source — a concurrent review may have
    # resolved it while this request staged outside the lock (double-review
    # guard) — then apply the decision and registration atomically.
    with s._LOCK:
        sources = s._read_jsonl(s._owner_source_index_path(owner))
        source = s._find_by_id(sources, "inboxSourceId", inbox_source_id)
        if not source:
            raise s.TeamKnowledgeNotFoundError("Inbox source not found.")
        _assert_source_reviewable(source)
        if normalized_decision == "accepted":
            central_source, promotion = s._promote_owner_source_to_central_locked(
                owner,
                source,
                reviewer_id=reviewer_id,
                resolution_note=resolution_note,
                staged_central=staged_central,
            )
            source["status"] = "accepted"
            source["curationStatus"] = "central_curated"
            source["centralSourceId"] = central_source["centralSourceId"]
            source["dedupeStatus"] = str(promotion.get("dedupeStatus") or "")
            if wants_direct_ingest:
                direct_ingestion = s._direct_ingest_accepted_source_locked(
                    owner,
                    source,
                    central_source,
                    reviewer_id=reviewer_id,
                    knowledge_base_id=knowledge_base_id,
                    knowledge_title=knowledge_title,
                    knowledge_summary=knowledge_summary,
                    knowledge_content=normalized_knowledge_content,
                    tags=tags,
                    now=now,
                )
                source["curationStatus"] = "formal_knowledge"
                source["knowledgeBaseId"] = direct_ingestion["knowledgeBaseId"]
                source["knowledgeItemId"] = direct_ingestion["item"]["knowledgeItemId"]
        elif normalized_decision == "duplicate":
            central_source = s._resolve_duplicate_central_source_locked(source, duplicate_of=duplicate_of)
            promotion = s._append_owner_ref_for_central_source_locked(
                owner,
                source,
                central_source,
                reviewer_id=reviewer_id,
                decision="duplicate",
                resolution_note=resolution_note,
                dedupe_status="explicit_duplicate",
            )
            source["status"] = "duplicate"
            source["curationStatus"] = "central_curated"
            source["centralSourceId"] = central_source["centralSourceId"]
            source["dedupeStatus"] = "explicit_duplicate"
        elif normalized_decision == "rejected":
            source["status"] = "rejected"
            source["curationStatus"] = "owner_rejected"
            source["dedupeStatus"] = ""
            s._append_jsonl(s._owner_source_rejected_path(owner), {**source, "reviewedAt": now, "reviewedByAgentId": reviewer_id})
        else:
            source["status"] = "needs_more_context"
            source["curationStatus"] = "owner_inbox"
            source["dedupeStatus"] = ""
        source["reviewedAt"] = now
        source["reviewedByAgentId"] = reviewer_id
        source["resolutionNote"] = trim_lines(resolution_note or "", max_lines=6).strip()
        source["updatedAt"] = now
        s._write_jsonl(s._owner_source_index_path(owner), sources)
        s._rewrite_owner_source_review_queue_locked(owner, sources)
        s._append_audit(owner, "knowledge.source_inbox.reviewed", source, actor_agent_id=reviewer_id)
    if direct_ingestion and direct_ingestion.get("item"):
        try:
            from .semantic import sync_reviewed_item

            direct_ingestion["semanticIndex"] = sync_reviewed_item(
                direct_ingestion["scopedKnowledgeBaseId"],
                direct_ingestion["item"],
                agent_id=reviewer_id,
            )
        except Exception:
            # The canonical review and item writes are already complete. Keep
            # indexing failure visible without turning a committed ingestion
            # into a failed review response.
            direct_ingestion["semanticIndex"] = {"status": "failed", "reason": "index_sync_failed"}
    s._record_event(
        "knowledge.source_inbox.reviewed",
        owner,
        "",
        actor_agent_id=reviewer_id,
        fields={
            "inboxSourceId": str(inbox_source_id or "").strip(),
            "decision": normalized_decision,
            "centralSourceId": str((central_source or {}).get("centralSourceId") or ""),
            "directIngestionStatus": str((direct_ingestion or {}).get("status") or ""),
            "knowledgeItemId": str(((direct_ingestion or {}).get("item") or {}).get("knowledgeItemId") or ""),
        },
    )
    return {
        "schemaVersion": s.SCHEMA_VERSION,
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "source": _public_source(source),
        "centralSource": central_source,
        "promotion": promotion,
        "directIngestion": direct_ingestion,
        "updatedAt": s.utc_now_iso(),
    }


def review_owner_inbox_sources_bulk(
    owner_type: str,
    owner_id: str,
    *,
    inbox_source_ids: list[str] | None,
    decision: str,
    reviewed_by_agent_id: str = "",
    resolution_note: str = "",
) -> dict[str, Any]:
    """Bulk-accept or bulk-reject owner inbox sources; failures report per item.

    Mirrors the rating-suggestion bulk review shape: one owner permission check
    up front, then each source resolves through the single-item authority so
    dedupe, promotion, and audit trails stay canonical. Direct ingestion is
    intentionally not supported in bulk (single-item only). Re-running the same
    batch is idempotent: already-reviewed sources come back as ``skipped`` with
    reason ``not_reviewable`` instead of failing.
    """

    s = _service()
    owner = s._require_owner_context(owner_type, owner_id)
    reviewer_id = str(reviewed_by_agent_id or "").strip()
    if not s._can_review_owner_source(owner, reviewer_id):
        raise s.TeamKnowledgePermissionError("Agent is not allowed to review this owner source inbox.")
    normalized_decision = s._normalize_source_review_decision(decision)
    if normalized_decision not in {"accepted", "rejected"}:
        raise s.TeamKnowledgeError("Bulk source review decision must be accepted or rejected.")
    normalized_ids = s._unique_strings(inbox_source_ids or [])
    if not normalized_ids:
        raise s.TeamKnowledgeError("At least one inbox source id is required.")

    reviewed: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for inbox_source_id in normalized_ids:
        try:
            result = review_owner_inbox_source(
                owner_type,
                owner_id,
                inbox_source_id,
                decision=normalized_decision,
                reviewed_by_agent_id=reviewer_id,
                resolution_note=resolution_note,
            )
        except s.TeamKnowledgeNotFoundError:
            skipped.append({"inboxSourceId": inbox_source_id, "reason": "not_found"})
        except s.TeamKnowledgePermissionError as exc:
            skipped.append({"inboxSourceId": inbox_source_id, "reason": "permission_denied", "detail": str(exc)})
        except s.TeamKnowledgeError:
            # Not reviewable anymore (already resolved by a concurrent pass),
            # corrupted source, or staging failure — report and keep going.
            skipped.append({"inboxSourceId": inbox_source_id, "reason": "not_reviewable"})
        else:
            reviewed.append(result)
    s._record_event(
        "knowledge.source_inbox.bulk_reviewed",
        owner,
        "",
        actor_agent_id=reviewer_id,
        fields={
            "decision": normalized_decision,
            "reviewedCount": len(reviewed),
            "skippedCount": len(skipped),
        },
    )
    return {
        "schemaVersion": s.SCHEMA_VERSION,
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "decision": normalized_decision,
        "reviewed": reviewed,
        "skipped": skipped,
        "summary": {
            "requestedCount": len(normalized_ids),
            "reviewedCount": len(reviewed),
            "skippedCount": len(skipped),
        },
        "updatedAt": s.utc_now_iso(),
    }


def create_source_artifact_from_central_source(
    knowledge_base_id: str,
    central_source_id: str,
    *,
    actor_agent_id: str = "",
    evidence_range: dict[str, Any] | None = None,
    title: str = "",
    summary: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    s = _service()
    owner, base = s._require_base_with_owner(knowledge_base_id)
    s._require_permission(owner, base, actor_agent_id, "propose")
    central_source, owner_ref = s._require_central_source_for_owner(owner, central_source_id, actor_agent_id=actor_agent_id)
    source_ref = s._bounded_dict(central_source.get("sourceRef") if isinstance(central_source.get("sourceRef"), dict) else {})
    source_ref.update({
        "centralSourceId": central_source["centralSourceId"],
        "centralPath": central_source.get("centralPath") or "",
        "sourceHash": central_source.get("sourceHash") or "",
        "originalOwnerType": owner_ref.get("ownerType") or central_source.get("originOwnerType") or "",
        "originalOwnerId": owner_ref.get("ownerId") or central_source.get("originOwnerId") or "",
        "originalPath": owner_ref.get("originalPath") or central_source.get("originOriginalPath") or "",
    })
    local_copies = [
        item
        for item in list(central_source.get("localCopies") or source_ref.get("localCopies") or [])
        if isinstance(item, dict)
    ][: s.MAX_LOCAL_SOURCE_COPIES]
    if local_copies:
        source_ref["localCopies"] = local_copies
    return s.create_source_artifact(
        knowledge_base_id,
        source_type=str(central_source.get("sourceType") or "manual_user_entry"),
        source_ref=source_ref,
        source_created_at=str(central_source.get("sourceCreatedAt") or ""),
        captured_by=actor_agent_id,
        source_hash=str(central_source.get("sourceHash") or ""),
        evidence_range=evidence_range,
        title=title or str(central_source.get("title") or ""),
        summary=summary or str(central_source.get("summary") or ""),
        actor_agent_id=actor_agent_id,
        central_source_id=central_source["centralSourceId"],
        inbox_source_id=str(owner_ref.get("inboxSourceId") or ""),
        idempotency_key=idempotency_key,
    )


def list_central_sources(
    *,
    agent_id: str = "",
    owner_type: str = "",
    owner_id: str = "",
    internal: bool = False,
) -> dict[str, Any]:
    """List accepted central source records visible to the actor."""

    s = _service()
    normalized_actor = str(agent_id or "").strip()
    normalized_owner_type = s._normalize_owner_type(owner_type)
    normalized_owner_id = str(owner_id or "").strip()
    registry = s._read_jsonl(s._central_source_registry_path())
    owner_refs = s._read_jsonl(s._central_owner_refs_path())
    visible_owner_refs = [
        ref
        for ref in owner_refs
        if s._central_owner_ref_visible(ref, normalized_actor, internal=internal)
        and (not normalized_owner_type or str(ref.get("ownerType") or "") == normalized_owner_type)
        and (not normalized_owner_id or str(ref.get("ownerId") or "") == normalized_owner_id)
    ]
    visible_source_ids = {str(ref.get("centralSourceId") or "") for ref in visible_owner_refs if str(ref.get("centralSourceId") or "").strip()}
    if internal or s._is_global_knowledge_steward(normalized_actor):
        visible_source_ids.update(str(source.get("centralSourceId") or "") for source in registry if str(source.get("centralSourceId") or ""))
    sources = [source for source in registry if str(source.get("centralSourceId") or "") in visible_source_ids]
    sources.sort(key=lambda item: str(item.get("updatedAt") or item.get("acceptedAt") or ""), reverse=True)
    return {
        "schemaVersion": s.SCHEMA_VERSION,
        "agentId": normalized_actor,
        "ownerType": normalized_owner_type,
        "ownerId": normalized_owner_id,
        "summary": {"centralSourceCount": len(sources), "ownerRefCount": len(visible_owner_refs)},
        "centralSources": sources,
        "ownerRefs": visible_owner_refs,
        "updatedAt": s.utc_now_iso(),
    }


def _direct_ingest_accepted_source_locked(
    owner_value: dict[str, Any],
    source: dict[str, Any],
    central_source: dict[str, Any],
    *,
    reviewer_id: str,
    knowledge_base_id: str,
    knowledge_title: str,
    knowledge_summary: str,
    knowledge_content: str,
    tags: list[str] | None,
    now: str,
) -> dict[str, Any]:
    s = _service()
    owner = s._coerce_owner_context(owner_value)
    target_owner, base = s._require_base_with_owner(knowledge_base_id)
    target_owner = s._coerce_owner_context(target_owner)
    if target_owner["ownerType"] != owner["ownerType"] or target_owner["ownerId"] != owner["ownerId"]:
        raise s.TeamKnowledgePermissionError("Direct ingestion target knowledge base must belong to the reviewed owner.")
    if not s._can_review_owner_source(owner, reviewer_id):
        raise s.TeamKnowledgePermissionError("Agent is not allowed to direct-ingest this owner source.")
    if not s._is_global_knowledge_steward(reviewer_id):
        s._require_permission(target_owner, base, reviewer_id, "review")
    normalized_title = trim_lines(knowledge_title or source.get("title") or central_source.get("title") or "", max_lines=1).strip()
    normalized_summary = trim_lines(
        knowledge_summary or source.get("summary") or central_source.get("summary") or "",
        max_lines=6,
    ).strip()
    normalized_content = s._normalize_formal_knowledge_content(knowledge_content)
    if not normalized_title:
        raise s.TeamKnowledgeError("Direct ingestion requires knowledgeTitle or source title.")
    if not normalized_content:
        raise s.TeamKnowledgeError("Direct ingestion requires knowledgeContent.")

    scoped_base_id = s._owner_scoped_knowledge_base_id(owner, base["knowledgeBaseId"])
    source_artifact = s.create_source_artifact_from_central_source(
        scoped_base_id,
        str(central_source.get("centralSourceId") or ""),
        actor_agent_id=reviewer_id,
        title=normalized_title,
        summary=normalized_summary,
    )
    financial_tags = s._tk_financial.validate_financial_proposal(
        owner,
        base,
        [source_artifact["sourceArtifactId"]],
        normalized_content,
    )
    batch = {
        "batchId": s._new_event_id("kbatch"),
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "teamId": owner["ownerId"] if owner["ownerType"] == "team" else "",
        "agentId": owner["ownerId"] if owner["ownerType"] == "agent" else "",
        "knowledgeBaseId": base["knowledgeBaseId"],
        "proposalIds": [],
        "sourceArtifactIds": [source_artifact["sourceArtifactId"]],
        "centralSourceIds": [str(central_source.get("centralSourceId") or "")],
        "reviewedByAgentId": reviewer_id,
        "appliedAt": now,
        "status": "applied",
        "ingestionMode": "source_review_direct",
    }
    item = {
        "knowledgeItemId": s._new_event_id("kitem"),
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "teamId": owner["ownerId"] if owner["ownerType"] == "team" else "",
        "agentId": owner["ownerId"] if owner["ownerType"] == "agent" else "",
        "knowledgeBaseId": base["knowledgeBaseId"],
        "batchId": batch["batchId"],
        "sourceArtifactIds": [source_artifact["sourceArtifactId"]],
        "centralSourceIds": [str(central_source.get("centralSourceId") or "")],
        "title": normalized_title,
        "summary": normalized_summary,
        "content": normalized_content,
        "tags": s._unique_strings(s._tk_financial.merge_financial_tags(financial_tags, tags))[:24],
        "importanceLevel": "medium",
        "confidence": 0.75,
        "stability": "evolving",
        "scope": "team" if owner["ownerType"] == "team" else "agent",
        "reviewPriority": "normal",
        "createdAt": now,
        "updatedAt": now,
        "reviewedAt": now,
        "appliedAt": now,
        "reviewedByAgentId": reviewer_id,
        "markedBy": "",
        "markedAt": "",
        "markingReason": "",
        "ingestionMode": "source_review_direct",
    }
    source_revisions = s._tk_lifecycle.require_active_sources(
        owner,
        base,
        [source_artifact["sourceArtifactId"]],
    )
    item = s._tk_lifecycle.decorate_revision_item(
        item,
        {"sourceLifecycleRevisions": source_revisions},
    )
    s._append_jsonl(s._batches_path_for_owner(owner), batch)
    s._append_jsonl(s._items_path_for_owner(owner), item)
    s._append_audit(owner, "knowledge.item.direct_ingested", item, actor_agent_id=reviewer_id)
    s._record_event(
        "knowledge.item.direct_ingested",
        owner,
        base["knowledgeBaseId"],
        actor_agent_id=reviewer_id,
        fields={
            "sourceArtifactId": source_artifact["sourceArtifactId"],
            "centralSourceId": str(central_source.get("centralSourceId") or ""),
            "knowledgeItemId": item["knowledgeItemId"],
            "ingestionMode": "source_review_direct",
        },
    )
    return {
        "schemaVersion": s.SCHEMA_VERSION,
        "status": "ingested",
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "teamId": owner["ownerId"] if owner["ownerType"] == "team" else "",
        "agentId": owner["ownerId"] if owner["ownerType"] == "agent" else "",
        "knowledgeBaseId": base["knowledgeBaseId"],
        "scopedKnowledgeBaseId": scoped_base_id,
        "sourceArtifact": source_artifact,
        "batch": batch,
        "item": item,
        "updatedAt": now,
    }


def _normalize_source_review_decision(decision: str) -> str:
    s = _service()
    normalized = str(decision or "").strip().lower().replace("-", "_")
    aliases = {
        "accept": "accepted",
        "approve": "accepted",
        "approved": "accepted",
        "reject": "rejected",
        "more_context": "needs_more_context",
        "need_more_context": "needs_more_context",
        "needs_more": "needs_more_context",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized not in s.SOURCE_REVIEW_DECISIONS:
        raise s.TeamKnowledgeError("Source review decision must be accepted, rejected, duplicate, or needs_more_context.")
    return normalized


def _write_owner_inbox_source_file(
    owner_value: Any,
    inbox_source_id: str,
    *,
    original_filename: str,
    original_content: str,
    source_ref: dict[str, Any],
    title: str,
    summary: str,
) -> Path:
    s = _service()
    owner = s._coerce_owner_context(owner_value)
    default_filename = "source.txt" if str(original_content or "") else "source.json"
    filename = s._safe_source_filename(original_filename, default=default_filename)
    source_dir = s._owner_inbox_source_dir(owner, inbox_source_id)
    path = source_dir / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    write_path = s._extended_fs_path(path)
    if str(original_content or ""):
        write_path.write_text(str(original_content), encoding="utf-8", newline="")
    else:
        write_path.write_text(
            json.dumps(
                {
                    "schemaVersion": s.SCHEMA_VERSION,
                    "sourceRef": s._bounded_dict(source_ref),
                    "title": title,
                    "summary": summary,
                    "capturedAt": s.utc_now_iso(),
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    return path


def _promote_owner_source_to_central_locked(
    owner_value: Any,
    source: dict[str, Any],
    *,
    reviewer_id: str,
    resolution_note: str,
    staged_central: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    s = _service()
    owner = s._coerce_owner_context(owner_value)
    source_hash = str(source.get("sourceHash") or "").strip()
    if not source_hash:
        raise s.TeamKnowledgeError("Inbox source requires sourceHash before central promotion.")
    s._assert_central_source_write_allowed()
    existing = s._find_central_source_by_hash_locked(source_hash)
    dedupe_status = "reused" if existing else "created"
    if existing:
        central_source = existing
        if staged_central:
            # A concurrent promotion registered the same hash while this
            # review staged outside the lock; drop the orphan staging tree
            # (best-effort, never touches the winner's registered snapshot).
            _best_effort_rmtree(staged_central.get("stagingDir"))
    else:
        now = s.utc_now_iso()
        if staged_central:
            # Commit the lock-free staged snapshot: one same-volume
            # ``os.replace`` from the staging sibling into the final
            # per-source directory, then register under this lock.
            central_source_id = str(staged_central.get("centralSourceId") or "")
            snapshot_sha256 = str(staged_central.get("snapshotSha256") or "")
            central_path = _commit_staged_central_source(s, staged_central)
        else:
            central_source_id = s._new_event_id("csrc")
            snapshot_sha256 = ""
            central_path = s._copy_or_write_central_source_file(owner, source, central_source_id)
        source_dir = central_path.parent
        local_copies = s._relocate_local_copies_to_central(
            list(source.get("localCopies") or []),
            source_dir,
        )
        source_ref = s._bounded_dict(source.get("sourceRef") if isinstance(source.get("sourceRef"), dict) else {})
        if local_copies:
            source_ref["localCopies"] = local_copies
        if not snapshot_sha256:
            snapshot_sha256 = hashlib.sha256(central_path.read_bytes()).hexdigest()
        central_source = {
            "schemaVersion": s.SCHEMA_VERSION,
            "centralSourceId": central_source_id,
            "status": "active",
            "sourceHash": source_hash,
            "sourceType": str(source.get("sourceType") or ""),
            "sourceRef": source_ref,
            "sourceCreatedAt": str(source.get("sourceCreatedAt") or ""),
            "title": trim_lines(str(source.get("title") or ""), max_lines=1).strip(),
            "summary": trim_lines(str(source.get("summary") or ""), max_lines=16).strip(),
            "centralPath": s._project_relative_path(central_path),
            "snapshotYear": central_path.parent.parent.name,
            "snapshotFilename": central_path.name,
            "snapshotSha256": snapshot_sha256,
            "localCopies": local_copies,
            "originOwnerType": owner["ownerType"],
            "originOwnerId": owner["ownerId"],
            "originInboxSourceId": str(source.get("inboxSourceId") or ""),
            "originOriginalPath": str(source.get("originalPath") or ""),
            "acceptedByAgentId": reviewer_id,
            "acceptedAt": now,
            "updatedAt": now,
        }
        registry = s._read_jsonl(s._central_source_registry_path())
        registry.append(central_source)
        s._write_jsonl(s._central_source_registry_path(), registry)
    promotion = s._append_owner_ref_for_central_source_locked(
        owner,
        source,
        central_source,
        reviewer_id=reviewer_id,
        decision="accepted",
        resolution_note=resolution_note,
        dedupe_status=dedupe_status,
    )
    return central_source, promotion


def _resolve_duplicate_central_source_locked(source: dict[str, Any], *, duplicate_of: str) -> dict[str, Any]:
    s = _service()
    normalized_duplicate_of = str(duplicate_of or "").strip()
    central_source = s._find_central_source_by_id_locked(normalized_duplicate_of) if normalized_duplicate_of else {}
    if not central_source:
        central_source = s._find_central_source_by_hash_locked(str(source.get("sourceHash") or "").strip())
    if not central_source:
        raise s.TeamKnowledgeError("Duplicate source review requires duplicateOf or an existing central source with the same sourceHash.")
    return central_source


def _append_owner_ref_for_central_source_locked(
    owner_value: Any,
    source: dict[str, Any],
    central_source: dict[str, Any],
    *,
    reviewer_id: str,
    decision: str,
    resolution_note: str,
    dedupe_status: str,
) -> dict[str, Any]:
    s = _service()
    s._assert_central_source_write_allowed()
    owner = s._coerce_owner_context(owner_value)
    central_source_id = str(central_source.get("centralSourceId") or "").strip()
    inbox_source_id = str(source.get("inboxSourceId") or "").strip()
    now = s.utc_now_iso()
    refs = s._read_jsonl(s._central_owner_refs_path())
    for ref in refs:
        if (
            str(ref.get("centralSourceId") or "") == central_source_id
            and str(ref.get("ownerType") or "") == owner["ownerType"]
            and str(ref.get("ownerId") or "") == owner["ownerId"]
            and str(ref.get("inboxSourceId") or "") == inbox_source_id
        ):
            return {
                "promotionId": str(ref.get("promotionId") or ""),
                "ownerRefId": str(ref.get("ownerRefId") or ""),
                "centralSourceId": central_source_id,
                "dedupeStatus": "existing_owner_ref",
                "decision": str(ref.get("decision") or decision),
            }
    owner_ref_id = s._new_event_id("srcown")
    promotion_id = s._new_event_id("srcprom")
    ref = {
        "schemaVersion": s.SCHEMA_VERSION,
        "ownerRefId": owner_ref_id,
        "promotionId": promotion_id,
        "centralSourceId": central_source_id,
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "teamId": owner["ownerId"] if owner["ownerType"] == "team" else "",
        "agentId": owner["ownerId"] if owner["ownerType"] == "agent" else "",
        "inboxSourceId": inbox_source_id,
        "originalPath": str(source.get("originalPath") or ""),
        "sourceHash": str(source.get("sourceHash") or ""),
        "decision": decision,
        "dedupeStatus": dedupe_status,
        "reviewedByAgentId": reviewer_id,
        "resolutionNote": trim_lines(resolution_note or "", max_lines=6).strip(),
        "createdAt": now,
        "updatedAt": now,
    }
    refs.append(ref)
    s._write_jsonl(s._central_owner_refs_path(), refs)
    promotion = {
        "schemaVersion": s.SCHEMA_VERSION,
        "promotionId": promotion_id,
        "ownerRefId": owner_ref_id,
        "centralSourceId": central_source_id,
        "ownerType": owner["ownerType"],
        "ownerId": owner["ownerId"],
        "inboxSourceId": inbox_source_id,
        "decision": decision,
        "dedupeStatus": dedupe_status,
        "reviewedByAgentId": reviewer_id,
        "createdAt": now,
    }
    s._append_jsonl(s._central_promotion_log_path(), promotion)
    return promotion


def _central_source_snapshot_layout(source: dict[str, Any], central_source_id: str) -> Path:
    """Resolve the final per-source directory (year bucket + central id) for a central snapshot."""
    s = _service()
    accepted_at = str(source.get("reviewedAt") or source.get("capturedAt") or s.utc_now_iso())
    year = s._safe_token(accepted_at[:4], default="undated", max_length=16)
    return (
        s._central_source_accepted_dir() / year / s._safe_token(central_source_id, default="source", max_length=128)
    )


def _stage_central_source_payload(
    owner_value: Any,
    source: dict[str, Any],
    central_source_id: str,
) -> dict[str, Any]:
    """Stage the central source snapshot outside the shared write lock.

    The staging directory is a sibling of the final per-source directory inside
    the accepted tree (same volume), so the in-lock commit reduces to one
    ``os.replace``. The central registry stays untouched until that commit. A
    staging failure cleans the staging directory best-effort and re-raises.
    """
    s = _service()
    s._assert_central_source_write_allowed()
    owner = s._coerce_owner_context(owner_value)
    final_dir = _central_source_snapshot_layout(source, central_source_id)
    staging_dir = final_dir.parent / f"{final_dir.name}.staging-{s._new_event_id('stage')}"
    staging_dir.mkdir(parents=True, exist_ok=False)
    try:
        original_path = s._project_path_from_relative(str(source.get("originalPath") or ""))
        filename = s._safe_source_filename(str(source.get("originalFilename") or ""), default="source.txt")
        target_path = staging_dir / filename
        copied_original = False
        if original_path and original_path.exists() and original_path.is_file():
            shutil.copy2(s._extended_fs_path(original_path), s._extended_fs_path(target_path))
            copied_original = True
            attachments_src = original_path.parent / "attachments"
            if attachments_src.is_dir():
                shutil.copytree(
                    s._extended_fs_path(attachments_src),
                    s._extended_fs_path(staging_dir / "attachments"),
                    dirs_exist_ok=True,
                )
        if not copied_original:
            target_path.write_text(
                json.dumps(
                    {
                        "schemaVersion": s.SCHEMA_VERSION,
                        "ownerType": owner["ownerType"],
                        "ownerId": owner["ownerId"],
                        "inboxSourceId": source.get("inboxSourceId") or "",
                        "sourceType": source.get("sourceType") or "",
                        "sourceRef": source.get("sourceRef") or {},
                        "title": source.get("title") or "",
                        "summary": source.get("summary") or "",
                        "sourceHash": source.get("sourceHash") or "",
                    },
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        snapshot_sha256 = hashlib.sha256(s._extended_fs_path(target_path).read_bytes()).hexdigest()
    except Exception:
        _best_effort_rmtree(staging_dir)
        raise
    return {
        "centralSourceId": central_source_id,
        "stagingDir": staging_dir,
        "finalDir": final_dir,
        "centralFilename": filename,
        "snapshotSha256": snapshot_sha256,
    }


def _commit_staged_central_source(s: Any, staged: dict[str, Any]) -> Path:
    """Atomically move a lock-free staged central snapshot into its final position."""
    staging_dir = Path(staged["stagingDir"])
    final_dir = Path(staged["finalDir"])
    filename = str(staged.get("centralFilename") or "")
    if not filename:
        raise s.TeamKnowledgeError("Staged central source snapshot is missing its filename.")
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    # Same-volume directory rename (extended-length paths on Windows); the
    # freshly allocated centralSourceId guarantees the final directory does
    # not exist yet, so the snapshot appears atomically at its registry path.
    os.replace(s._extended_fs_path(staging_dir), s._extended_fs_path(final_dir))
    return final_dir / filename


def _copy_or_write_central_source_file(owner_value: Any, source: dict[str, Any], central_source_id: str) -> Path:
    """Stage and atomically publish one central snapshot (kept as one step)."""
    s = _service()
    staged = _stage_central_source_payload(owner_value, source, central_source_id)
    return _commit_staged_central_source(s, staged)


def _require_central_source_for_owner(
    owner_value: Any,
    central_source_id: str,
    *,
    actor_agent_id: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    s = _service()
    owner = s._coerce_owner_context(owner_value)
    central_source = s._find_central_source_by_id_locked(central_source_id)
    if not central_source:
        raise s.TeamKnowledgeNotFoundError("Central source not found.")
    if str(central_source.get("status") or "active") not in s.CENTRAL_SOURCE_STATUSES:
        raise s.TeamKnowledgeError("Central source status is invalid.")
    if str(central_source.get("status") or "active") != "active":
        raise s.TeamKnowledgePermissionError("Central source is not active.")
    refs = [
        ref
        for ref in s._read_jsonl(s._central_owner_refs_path())
        if str(ref.get("centralSourceId") or "") == str(central_source.get("centralSourceId") or "")
        and str(ref.get("ownerType") or "") == owner["ownerType"]
        and str(ref.get("ownerId") or "") == owner["ownerId"]
    ]
    if refs:
        return central_source, refs[0]
    if s._is_global_knowledge_steward(str(actor_agent_id or "").strip()):
        return central_source, {}
    raise s.TeamKnowledgePermissionError("Central source is not linked to this owner.")


def _central_owner_ref_visible(ref: dict[str, Any], agent_id: str, *, internal: bool = False) -> bool:
    s = _service()
    if internal:
        return True
    normalized_agent_id = str(agent_id or "").strip()
    if s._is_global_knowledge_steward(normalized_agent_id):
        return True
    owner = s._owner_context(str(ref.get("ownerType") or ""), str(ref.get("ownerId") or ""))
    return s._can_read_owner_source_inbox(owner, normalized_agent_id)


def _stage_local_source_copies(
    owner_value: Any,
    inbox_source_id: str,
    local_file_paths: list[Any],
) -> list[dict[str, Any]]:
    """Copy obtainable local files into the inbox source attachments directory."""

    s = _service()
    copies: list[dict[str, Any]] = []
    seen_hashes: set[str] = set()
    attachments_dir = s._owner_inbox_source_dir(owner_value, inbox_source_id) / "attachments"
    for raw_item in list(local_file_paths or [])[: s.MAX_LOCAL_SOURCE_COPIES]:
        spec = raw_item if isinstance(raw_item, dict) else {"path": raw_item}
        resolved = s._resolve_copyable_local_file(spec.get("path") or spec.get("sourcePath") or spec.get("filePath"))
        if resolved is None:
            continue
        digest = s._sha256_local_file(resolved)
        if not digest or digest in seen_hashes:
            continue
        candidate_id = s._safe_token(spec.get("candidateId") or spec.get("sourceId") or "", default="", max_length=96)
        filename = s._safe_source_filename(resolved.name, default="source.bin")
        dest_name = f"{candidate_id}-{filename}" if candidate_id else filename
        dest_path = attachments_dir / dest_name
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s._extended_fs_path(resolved), s._extended_fs_path(dest_path))
        seen_hashes.add(digest)
        copy_record = {
            "candidateId": candidate_id,
            "title": trim_lines(str(spec.get("title") or resolved.name), max_lines=1).strip(),
            "filename": dest_name,
            "inboxPath": s._project_relative_path(dest_path),
            "sha256": digest,
            "byteSize": int(resolved.stat().st_size),
            "kind": "local_file",
        }
        origin_ref = trim_lines(str(spec.get("originRef") or ""), max_lines=1).strip()
        if origin_ref:
            copy_record["originRef"] = origin_ref[:240]
        else:
            copy_record["originalPath"] = s._project_relative_path(resolved)
        copies.append(copy_record)
        if len(copies) >= s.MAX_LOCAL_SOURCE_COPIES:
            break
    return copies


def _relocate_local_copies_to_central(
    copies: list[Any],
    source_dir: Path,
) -> list[dict[str, Any]]:
    s = _service()
    relocated: list[dict[str, Any]] = []
    for item in list(copies or [])[: s.MAX_LOCAL_SOURCE_COPIES]:
        if not isinstance(item, dict):
            continue
        payload = dict(item)
        filename = str(item.get("filename") or "").strip()
        dest = source_dir / "attachments" / filename if filename else Path()
        if dest.exists() and dest.is_file():
            payload["centralPath"] = s._project_relative_path(dest)
        relocated.append(payload)
    return relocated


def _is_copyable_local_path_text(value: Any) -> bool:
    """Reject URLs and UNC/network paths before any filesystem probe."""

    text = str(value or "").strip()
    if not text:
        return False
    lowered = text.lower()
    if lowered.startswith(("http://", "https://", "ftp://", "file://")):
        return False
    if text.startswith(("\\\\", "//")):
        return False
    return True


def _resolve_copyable_local_file(value: Any) -> Path | None:
    s = _service()
    text = str(value or "").strip()
    if not _is_copyable_local_path_text(text):
        return None
    candidate = Path(text)
    if not candidate.is_absolute():
        mapped = s._project_path_from_relative(text)
        candidate = mapped if mapped and str(mapped) else s._project_root() / text
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    if not resolved.is_file():
        return None
    try:
        size = resolved.stat().st_size
    except OSError:
        return None
    if size <= 0 or size > s.MAX_LOCAL_SOURCE_COPY_BYTES:
        return None
    return resolved


def _sha256_local_file(path: Path) -> str:
    s = _service()
    digest = hashlib.sha256()
    try:
        with s._extended_fs_path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()
