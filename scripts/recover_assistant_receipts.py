"""Explicit operator repair of retained historical flow references; never replay."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.assistant_runtime.management import ManagementAdapter
from core.assistant_runtime.migration_io import check_path, pinned_target_directory, validate_path
from core.assistant_runtime.receipt_recovery import FlowObservation, parameter_fingerprint, read_flow_observation
from core.infrastructure.atomic_io import atomic_write_json
from core.web.services.external_management.flow_contracts import FlowStart
from core.web.services.external_management.store import digest
from core.web.services.team_workflow.generic import service as workflows


def _json(value):
    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("ambiguous_json")
            result[key] = item
        return result
    return json.loads(value, object_pairs_hook=unique)


def _stamp(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _cleanup_candidate(project_root, request_id, candidate):
    """A hint supplies a point address; frozen native identity supplies proof."""
    from types import SimpleNamespace
    from config.public_config import CONFIG_PATH
    from core.assistant_runtime.receipt_recovery import _source_read_context
    from core.web.services.external_management.state_snapshot import ExistingStateSnapshot
    from core.web.services.team_workflow.generic.models import Flow
    subject = candidate.get("subjectId", "")
    if candidate.get("requestId") != request_id or not re.fullmatch(r"ops-[a-f0-9]{32}", subject):
        raise ValueError("cleanup_candidate_unconfirmed")
    query = FlowStart(team_id=candidate.get("teamId"), flow_id=candidate.get("flowId"), expectedRevision=1)
    key = digest([subject, "flow_start", request_id])
    native_key = "ops-flow-" + digest([str(project_root), "flow_start", key])
    run_id = "run-" + workflows.digest([query.flow_id, native_key])[:40]
    if candidate.get("runId") != run_id:
        raise ValueError("cleanup_candidate_unconfirmed")
    with _source_read_context(project_root):
        state = ExistingStateSnapshot(project_root, SimpleNamespace(CONFIG_PATH=CONFIG_PATH), pin_workspace=True)
        path = state.path("teams", query.team_id, "generic-workflows", "runs", run_id + ".json")
        check_path(path)
        raw = state.read_json(path, strict=True, max_bytes=2 * 1024 * 1024)
        flow = Flow.model_validate(raw.get("flow"))
        if (raw.get("id") != run_id or raw.get("teamId") != query.team_id or flow.id != query.flow_id
                or raw.get("status") not in {"completed", "failed", "stopped"}
                or raw.get("_createFingerprint") != workflows.digest([flow.id, flow.revision, raw.get("values")])):
            raise ValueError("cleanup_candidate_unconfirmed")
    return {"runId": run_id, "teamId": query.team_id, "flowId": query.flow_id}


def backfill_observations(profile, project_root, project_id, *, apply=False, cleanup_candidates=()):
    """Explicit upgrade before enabling patrol; never requires source access.

    Existing validated links and exact cleanup tombstones supply denial-only
    identities. Bad records stop migration; no missing evidence is called new.
    """
    from core.assistant_runtime.dispatch import DispatchService
    from core.assistant_runtime.management_discovery import _RequestReference
    from core.assistant_runtime.migration_io import strict_json
    root = Path(project_root).resolve()
    adapter = ManagementAdapter(Path(profile).resolve(), {project_id: root}, None)
    planned, unlinked = [], 0
    for folder, cleaned in ((adapter._root, False), (adapter._root / "cleanup_tombstones", True)):
        check_path(folder, missing_ok=True)
        try:
            info = folder.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("observation_backfill_unconfirmed")
        for path in folder.iterdir():  # Enumeration failures must not mean complete.
            if path.suffix != ".json":
                continue
            check_path(path)
            if path.stat().st_size > 64 * 1024:
                raise ValueError("observation_backfill_unconfirmed")
            raw = path.read_bytes()
            record = strict_json(raw)
            if not isinstance(record, dict) or type(record.get("schemaVersion")) is not int or record["schemaVersion"] != 1:
                raise ValueError("observation_backfill_unconfirmed")
            if cleaned:
                if (record.get("kind") != "team_run"
                        or not isinstance(record.get("projectId"), str)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", record["projectId"])
                        or not isinstance(record.get("projectBinding"), str)
                        or not re.fullmatch(r"[a-f0-9]{64}", record["projectBinding"])
                        or record.get("originAction") not in {"flow_start", "team_run"}
                        or not isinstance(record.get("requestId"), str)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", record["requestId"])):
                    raise ValueError("observation_backfill_unconfirmed")
                if record.get("projectId") != project_id or record.get("kind") != "team_run":
                    continue
                if record.get("projectBinding") != DispatchService._binding(root):
                    continue  # A previous root must never suppress the current root.
                action, request = record.get("originAction"), record.get("requestId")
                if action != "flow_start":
                    continue
                proof = record
                if any(record.get(key) is None for key in ("runId", "teamId", "flowId")):
                    candidates = [c for c in cleanup_candidates if c.get("requestId") == request]
                    if len(candidates) != 1:
                        raise ValueError("cleanup_candidate_required")
                    proof = _cleanup_candidate(root, request, candidates[0])
                    if any(record.get(key) is not None and record[key] != proof[key]
                           for key in ("runId", "teamId", "flowId")):
                        raise ValueError("cleanup_candidate_unconfirmed")
            else:
                record = adapter._read(path)
                if "flowObservation" not in record:
                    unlinked += int("reference" not in record)
                    continue
                ref = _RequestReference.model_validate(record.get("reference"))
                if ref.projectId != project_id:
                    continue
                action, request = ref.action, ref.requestId
                if action != "flow_start":
                    raise ValueError("observation_backfill_unconfirmed")
                proof = FlowObservation.model_validate(record["flowObservation"]).model_dump()
            if path.stem != adapter._key(project_id, action, request):
                raise ValueError("observation_backfill_unconfirmed")
            identity = tuple(proof.get(key) for key in ("runId", "teamId", "flowId"))
            if (not all(isinstance(value, str) for value in identity)
                    or not re.fullmatch(r"run-[a-f0-9]{40}", identity[0])
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", identity[1])
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", identity[2])):
                raise ValueError("observation_backfill_unconfirmed")
            planned.append((path, raw, identity))
    if apply:
        for path, raw, identity in planned:
            check_path(path)
            if path.read_bytes() != raw:
                raise ValueError("observation_backfill_source_changed")
            adapter.retain_runtime_observation(project_id, *identity)
    return {"applied": apply, "complete": True, "observations": len(planned), "unlinkedLegacy": unlinked}


def reconcile(profile, project_root, project_id, source_session, *, apply=False, backup_dir=None):
    """Journal text supplies candidates, frozen native identities supply proof."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", source_session):
        raise ValueError("invalid_source_session")
    profile, project_root = Path(profile).resolve(), Path(project_root).resolve()
    path = profile / "data/workspace/sessions" / source_session / "turn_journal.jsonl"
    check_path(path)
    before = _stamp(path)
    if before[2] > 64 * 1024 * 1024:
        raise ValueError("journal_budget_exceeded")
    raw = path.read_bytes()
    if not raw.endswith(b"\n") or _stamp(path) != before:
        raise ValueError("journal_changed_or_incomplete")
    subjects = sorted(set(re.findall(rb"ops-[a-f0-9]{32}\b", raw)))
    if len(subjects) > 128:
        raise ValueError("subject_candidate_budget_exceeded")
    adapter = ManagementAdapter(profile, {project_id: project_root}, None)
    rows, starts, events, previous, planned = {}, {}, set(), -1, {}
    for line in raw.splitlines():
        event = _json(line)
        if (event.get("sessionId") != source_session or event.get("eventId") in events
                or not isinstance(event.get("eventId"), str) or not event["eventId"]
                or type(event.get("sequence")) is not int or event["sequence"] <= previous):
            raise ValueError("journal_identity_invalid")
        previous = event["sequence"]
        events.add(event["eventId"])
        if len(events) > 30000:
            raise ValueError("journal_event_budget_exceeded")
        tool = event.get("payload", {}).get("toolCall", {})
        if tool.get("name") != "personal_assistant_manage_tool":
            continue
        args = tool.get("arguments")
        args = _json(args) if isinstance(args, str) else args
        if not isinstance(args, dict) or not isinstance(args.get("arguments_json"), str):
            continue
        arguments = _json(args["arguments_json"])
        action = args.get("action")
        if arguments.get("project_id") != project_id or action not in {"flow_start", "team_run"}:
            continue
        request_id = arguments.get("request_id")
        key = adapter._key(project_id, action, request_id)
        association_path = adapter._root / (key + ".json")
        if not association_path.exists():
            continue  # Recovery cannot create a new association or consume a new ID.
        call_id = tool.get("callId") or event.get("toolCallId")
        if not isinstance(call_id, str) or not call_id:
            continue
        call_key = event.get("turnId"), call_id
        if event["eventType"] == "tool_call_started":
            starts[call_key] = args
            continue
        if event["eventType"] != "tool_result" or starts.get(call_key) != args:
            continue
        original = adapter._read(association_path)
        parameters = {key: value for key, value in arguments.items() if key not in {"project_id", "request_id"}}
        if parameter_fingerprint(parameters) != original["fingerprint"]:
            continue
        result = _json(tool["result"])
        row = {"requestId": request_id, "action": action, "state": "unconfirmed"}
        rows[request_id] = row
        if action != "flow_start" or tool.get("status") != "done":
            row["sourceError"] = result.get("code", "SOURCE_NOT_CONFIRMED")
            continue
        ack = result.get("flow", {})
        if (result.get("projectId") != project_id or result.get("requestId") != request_id
                or result.get("action") != action or result.get("status") != "completed"
                or result.get("verified") is not True or ack.get("verified") is not True
                or ack.get("action") != action or ack.get("source") != "native-flow-definition"):
            continue
        parameters = FlowStart.model_validate(parameters).model_dump()
        proofs = []
        for candidate in subjects:
            subject = candidate.decode("ascii")
            request_key = digest([subject, action, request_id])
            native_key = "ops-flow-" + digest([str(project_root), action, request_key])
            run_id = "run-" + workflows.digest([parameters["flow_id"], native_key])[:40]
            if (ack.get("runId") != run_id or ack.get("teamId") != parameters["team_id"]
                    or ack.get("flowId") != parameters["flow_id"]):
                continue
            proof = FlowObservation(schemaVersion=1, subjectId=subject, runId=run_id,
                teamId=parameters["team_id"], flowId=parameters["flow_id"],
                expectedRevision=parameters["expectedRevision"], sourceSessionId=source_session,
                sourceEventId=event["eventId"]).model_dump(exclude_none=True)
            updated = {**original, "reference": {"projectId": project_id, "action": action, "requestId": request_id},
                       "flowObservation": proof}
            try:
                adapter._check_cleanup_fence(key)
                metadata = read_flow_observation(project_root, request_id, updated, verify=lambda: None)
            except Exception:
                row["sourceError"] = "NATIVE_SOURCE_UNAVAILABLE"
                continue
            if metadata["status"] not in {"completed", "failed", "stopped"}:
                continue  # This repair never adopts or resumes active execution.
            proof["attemptsFingerprint"] = metadata["_attemptsFingerprint"]
            try:
                result_view = read_flow_observation(project_root, request_id, updated, verify=lambda: None,
                                                    metadata_only=False)
            except Exception:
                result_view = {"status": "unavailable", "text": ""}
            proofs.append((updated, metadata, result_view))
        if len(proofs) != 1:
            continue
        updated, metadata, result_view = proofs[0]
        if key in planned and planned[key][1] != updated:
            raise ValueError("conflicting_start_proofs")
        planned[key] = original, updated
        row.update(state="reused" if original == updated else "recoverable", status=metadata["status"],
                   runId=metadata["runId"], current=metadata["current"], stepCount=metadata["stepCount"],
                   resultState=result_view["status"], resultChars=len(result_view["text"]),
                   resultSha256=hashlib.sha256(result_view["text"].encode()).hexdigest())
    if _stamp(path) != before:
        raise ValueError("journal_changed")
    if apply:
        if backup_dir is None:
            raise ValueError("backup_directory_required")
        backup_dir = validate_path(backup_dir)
        check_path(backup_dir, missing_ok=True)
        from core.infrastructure.branch_workspace import _resolve_git_common_dir
        allowed = [Path(tempfile.gettempdir()).resolve() / "Vibelution/assistant-receipt-recovery"]
        try:
            allowed.append(_resolve_git_common_dir(project_root)
                / "vibelution-cache/task-runtime/assistant-receipt-recovery")
        except (OSError, ValueError, RuntimeError):
            pass
        if not any(backup_dir.is_relative_to(root) for root in allowed):
            raise ValueError("backup_directory_not_task_owned")
        for key, (original, updated) in planned.items():
            association_path = adapter._root / (key + ".json")
            check_path(association_path)
            with adapter.association_lock(key):
                adapter._check_cleanup_fence(key)
                if adapter._read(association_path) != original or _stamp(path) != before:
                    raise ValueError("recovery_source_changed")
                metadata = read_flow_observation(project_root, updated["reference"]["requestId"],
                                                 updated, verify=lambda: None)
                if (metadata["status"] not in {"completed", "failed", "stopped"}
                        or metadata["_attemptsFingerprint"] != updated["flowObservation"]["attemptsFingerprint"]):
                    raise ValueError("native_recovery_source_changed")
                proof = updated["flowObservation"]
                adapter.retain_runtime_observation(project_id, proof["runId"], proof["teamId"], proof["flowId"])
                if original == updated:
                    continue  # Preserve the original pre-recovery backup on marker backfill.
                with pinned_target_directory(backup_dir, create=True):
                    backup = backup_dir / (key + ".json")
                    check_path(backup, missing_ok=True)
                    if backup.exists() and _json(backup.read_bytes()) != original:
                        raise ValueError("backup_conflict")
                    if not backup.exists():
                        atomic_write_json(backup, original, strict_replace=True)
                    adapter._check_cleanup_fence(key)
                    if adapter._read(association_path) != original or _stamp(path) != before:
                        raise ValueError("recovery_source_changed")
                    atomic_write_json(association_path, updated, strict_replace=True)
                rows[updated["reference"]["requestId"]]["state"] = "recovered"
    return {"applied": apply, "requests": list(rows.values()), "planned": len(planned)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--source-session")
    parser.add_argument("--backfill-observations", action="store_true",
                        help="Backfill existing links and cleanup markers before restoring automatic reports")
    parser.add_argument("--cleanup-candidates", type=Path,
                        help="Optional bounded JSON hints for tombstones lacking native run identities")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-dir", type=Path)
    args = parser.parse_args()
    try:
        if args.backfill_observations:
            candidates = []
            if args.cleanup_candidates is not None:
                check_path(args.cleanup_candidates)
                if args.cleanup_candidates.stat().st_size > 64 * 1024:
                    raise ValueError("cleanup_candidates_exceed_limit")
                candidates = _json(args.cleanup_candidates.read_bytes())
                if not isinstance(candidates, list) or len(candidates) > 128 or any(not isinstance(c, dict) for c in candidates):
                    raise ValueError("cleanup_candidates_invalid")
            result = backfill_observations(args.profile, args.project, args.project_id, apply=args.apply,
                                           cleanup_candidates=candidates)
        else:
            result = reconcile(args.profile, args.project, args.project_id, args.source_session,
                               apply=args.apply, backup_dir=args.backup_dir)
        print(json.dumps(result, ensure_ascii=False))
    except Exception as error:
        print(json.dumps({"ok": False, "error": type(error).__name__}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
