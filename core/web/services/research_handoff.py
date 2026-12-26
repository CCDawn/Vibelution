"""Compact read-only research handoff projection for assistant consumption.

This service composes the bounded R3 workflow projection with the verified
round package reader. It never initializes storage, mutates a ledger, or reads
raw experiment specs, artifact contents, paths, or credentials.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from core.web.services import research_ledger_projection, research_round_package

STAGE_UNBOUND = "unbound"

MAX_EXPERIMENTS = 8
MAX_TEAM_ID_CHARS = 256
MAX_ID_CHARS = 128
MAX_TITLE_CHARS = 240
MAX_STATUS_CHARS = 64
MAX_OBJECTIVE_CHARS = 500
MAX_REVIEW_SUMMARY_CHARS = 600
MAX_TIMESTAMP_CHARS = 64
MAX_KNOWLEDGE_ID_CHARS = 64

WARNING_AUTOMATION_UNBOUND = "AUTOMATION_UNBOUND"
WARNING_CURRENT_ROUND_UNAVAILABLE = "CURRENT_ROUND_UNAVAILABLE"
WARNING_NEXT_ROUND_UNBOUND = "NEXT_ROUND_UNBOUND"
WARNING_NEXT_ROUND_UNAVAILABLE = "NEXT_ROUND_UNAVAILABLE"
WARNING_NEXT_ROUND_CONFLICT = "NEXT_ROUND_CONFLICT"
WARNING_AUTOMATION_STALE = "AUTOMATION_STALE"
WARNING_STAGE_STATUS_CONFLICT = "STAGE_STATUS_CONFLICT"
WARNING_PACKAGE_UNAVAILABLE = "PACKAGE_UNAVAILABLE"
WARNING_EXPERIMENTS_TRUNCATED = "EXPERIMENTS_TRUNCATED"
WARNING_TEXT_TRUNCATED = "TEXT_TRUNCATED"

WARNING_CODES: tuple[str, ...] = (
    WARNING_AUTOMATION_UNBOUND,
    WARNING_CURRENT_ROUND_UNAVAILABLE,
    WARNING_NEXT_ROUND_UNBOUND,
    WARNING_NEXT_ROUND_UNAVAILABLE,
    WARNING_NEXT_ROUND_CONFLICT,
    WARNING_AUTOMATION_STALE,
    WARNING_STAGE_STATUS_CONFLICT,
    WARNING_PACKAGE_UNAVAILABLE,
    WARNING_EXPERIMENTS_TRUNCATED,
    WARNING_TEXT_TRUNCATED,
)

_AUTOMATION_STAGES = frozenset(
    {
        "collecting",
        "verified",
        "reviewing",
        "review_ready",
        "recorded",
        "drafted",
        "blocked",
    }
)
_AUTOMATION_FIELDS = frozenset(
    {
        "teamId",
        "roundId",
        "stage",
        "updatedAt",
        "knowledgeId",
        "nextRoundId",
        "completedLanes",
        "totalLanes",
    }
)
_KNOWLEDGE_ID_PATTERN = re.compile(r"kitem-[0-9a-f]{12}")
_ADVANCED_AUTOMATION_STAGES = frozenset(
    {"verified", "reviewing", "review_ready", "recorded", "drafted"}
)
_UNEXECUTED_ROUND_STATUSES = frozenset({"draft", "ready"})
_TRAILING_HASH_PATTERN = re.compile(
    r"(?:\s|^)(?:复核\s+)?[(\[]?(?:(?:sha(?:[-_]?(?:1|224|256|384|512))|md5)[:=]\s*)?"
    r"[0-9a-f]{32,}[)\]]?\s*$",
    re.IGNORECASE,
)
_CRITERIA_PATTERN = re.compile(
    r"(?:判据|标准|阈值|验收|通过条件|失败条件|停止条件|"
    r"criteria?|criterion|acceptance|threshold|requirements?|"
    r"pass(?:ing)?\s+conditions?|fail(?:ure)?\s+conditions?|"
    r">=|<=|≥|≤)",
    re.IGNORECASE,
)
_TEXT_ELISION = " … "


def _normalize_team_id(team_id: Any) -> str:
    if not isinstance(team_id, str):
        raise TypeError("team_id 必须是字符串")
    normalized = team_id.strip()
    if (
        not normalized
        or len(normalized) > MAX_TEAM_ID_CHARS
        or not normalized.isprintable()
        or any(character.isspace() for character in normalized)
    ):
        raise ValueError("team_id 无效")
    return normalized


def _parse_utc_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > MAX_TIMESTAMP_CHARS:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    try:
        return parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _normalize_automation(raw: Any, team_id: str) -> dict[str, Any] | None:
    if type(raw) is not dict or set(raw) != _AUTOMATION_FIELDS:
        return None
    if raw["teamId"] != team_id:
        return None
    round_id = raw["roundId"]
    next_round_id = raw["nextRoundId"]
    stage = raw["stage"]
    updated_at = raw["updatedAt"]
    knowledge_id = raw["knowledgeId"]
    completed_lanes = raw["completedLanes"]
    total_lanes = raw["totalLanes"]
    if (
        not isinstance(round_id, str)
        or not round_id
        or len(round_id) > MAX_ID_CHARS
        or not isinstance(next_round_id, str)
        or len(next_round_id) > MAX_ID_CHARS
        or not isinstance(stage, str)
        or stage not in _AUTOMATION_STAGES
        or _parse_utc_timestamp(updated_at) is None
        or not isinstance(knowledge_id, str)
        or len(knowledge_id) > MAX_KNOWLEDGE_ID_CHARS
        or (
            knowledge_id
            and _KNOWLEDGE_ID_PATTERN.fullmatch(knowledge_id) is None
        )
        or type(completed_lanes) is not int
        or type(total_lanes) is not int
        or not (0 <= completed_lanes <= total_lanes <= 128)
    ):
        return None
    return {
        "teamId": team_id,
        "roundId": round_id,
        "stage": stage,
        "updatedAt": updated_at,
        "knowledgeId": knowledge_id,
        "nextRoundId": next_round_id,
        "completedLanes": completed_lanes,
        "totalLanes": total_lanes,
    }


def _strip_trailing_hashes(text: str) -> str:
    cleaned = text.strip()
    while cleaned:
        match = _TRAILING_HASH_PATTERN.search(cleaned)
        if match is None:
            break
        cleaned = cleaned[: match.start()].rstrip()
    return cleaned


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。！？；;])\s*|(?<=[.!?])\s+", text)
    return [part.strip() for part in parts if part.strip()]


def _clip_around_criterion(segment: str, limit: int) -> str:
    if len(segment) <= limit:
        return segment
    match = _CRITERIA_PATTERN.search(segment)
    if match is None:
        if limit == 1:
            return "…"
        return f"{segment[: limit - 1].rstrip()}…"
    budget = max(1, limit - 4)
    before = min(match.start(), budget // 3)
    start = max(0, match.start() - before)
    end = min(len(segment), start + budget)
    if end - start < budget:
        start = max(0, end - budget)
    inner = segment[start:end].strip()
    prefix = "… " if start > 0 else ""
    suffix = " …" if end < len(segment) else ""
    clipped = f"{prefix}{inner}{suffix}"
    return clipped if len(clipped) <= limit else clipped[:limit]


def _join_edges(text: str, head_length: int, tail_length: int) -> str:
    head = text[:head_length].rstrip()
    tail = text[-tail_length:].lstrip() if tail_length > 0 else ""
    parts = [part for part in (head, tail) if part]
    return _TEXT_ELISION.join(parts)


def _bounded_preserve_tail(text: str, limit: int) -> str:
    available = limit - (2 * len(_TEXT_ELISION))
    if available < 24:
        head_length = available // 2
        return _join_edges(text, head_length, available - head_length)

    baseline_head = available // 3
    baseline_tail = available - baseline_head
    baseline_head_text = text[:baseline_head]
    baseline_tail_text = text[-baseline_tail:] if baseline_tail > 0 else ""
    max_core = max(24, (available * 2) // 5)
    candidates: list[str] = []
    for segment in _split_sentences(text):
        if _CRITERIA_PATTERN.search(segment) is None:
            continue
        piece = _clip_around_criterion(segment, max_core)
        if piece in baseline_head_text or piece in baseline_tail_text:
            continue
        if any(piece in existing or existing in piece for existing in candidates):
            continue
        candidates.append(piece)

    selected: list[str] = []
    used = 0
    for piece in candidates:
        separator_length = 3 if selected else 0
        room = max_core - used - separator_length
        if room < 16:
            break
        if len(piece) > room:
            piece = _clip_around_criterion(piece, room)
        if not piece or any(
            piece in existing or existing in piece for existing in selected
        ):
            continue
        selected.append(piece)
        used += separator_length + len(piece)

    if selected:
        remaining = available - used
        head_length = remaining // 3
        tail_length = remaining - head_length
        head = text[:head_length].rstrip()
        tail = text[-tail_length:].lstrip() if tail_length > 0 else ""
        selected = [
            piece
            for piece in selected
            if piece not in head and piece not in tail
        ]
        core_block = " | ".join(selected)
        if core_block:
            return _TEXT_ELISION.join(
                part for part in (head, core_block, tail) if part
            )
    return _join_edges(text, baseline_head, baseline_tail)


def _bounded_text(
    value: Any,
    limit: int,
    *,
    preserve_tail: bool,
    strip_hashes: bool = False,
) -> tuple[str, bool]:
    if not isinstance(value, str):
        return "", False
    text = "".join(
        character if character.isprintable() else " " for character in value
    )
    if strip_hashes:
        text = _strip_trailing_hashes(text)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text, False
    if limit <= 0:
        return "", True
    if limit == 1:
        return "…", True
    if preserve_tail and limit >= len(_TEXT_ELISION) + 4:
        bounded = _bounded_preserve_tail(text, limit)
        if len(bounded) <= limit:
            return bounded, True
    return f"{text[: limit - 1].rstrip()}…", True


def _bounded_identifier(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > limit or not text.isprintable():
        return ""
    return text


def _ordered_warnings(codes: list[str]) -> list[str]:
    selected = set(codes)
    return [code for code in WARNING_CODES if code in selected]


def _empty_package() -> dict[str, Any]:
    return {
        "available": False,
        "entries": 0,
        "logs": 0,
        "checkpoints": 0,
        "references": 0,
    }


def _unbound(team_id: str, extra_warnings: list[str] | None = None) -> dict[str, Any]:
    warnings = [WARNING_AUTOMATION_UNBOUND, *(extra_warnings or [])]
    return {
        "teamId": team_id,
        "stage": STAGE_UNBOUND,
        "updatedAt": "",
        "current": None,
        "next": None,
        "knowledgeId": "",
        "completedLanes": 0,
        "totalLanes": 0,
        "experiments": [],
        "package": _empty_package(),
        "warnings": _ordered_warnings(warnings),
        "truncated": False,
    }


def _workflow_rounds(
    workflow: dict[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    projects = workflow.get("projects")
    if not isinstance(projects, list):
        return []
    result: list[tuple[str, dict[str, Any]]] = []
    for project in projects:
        if not isinstance(project, dict):
            continue
        project_id = _bounded_identifier(project.get("projectId"), MAX_ID_CHARS)
        rounds = project.get("rounds")
        if not project_id or not isinstance(rounds, list):
            continue
        for round_item in rounds:
            if isinstance(round_item, dict):
                result.append((project_id, round_item))
    return result


def _round_matches(
    rounds: list[tuple[str, dict[str, Any]]], round_id: str
) -> list[tuple[str, dict[str, Any]]]:
    return [
        (project_id, candidate)
        for project_id, candidate in rounds
        if _bounded_identifier(candidate.get("roundId"), MAX_ID_CHARS) == round_id
    ]


def _has_newer_round(
    rounds: list[tuple[str, dict[str, Any]]],
    project_id: str,
    automation_time: datetime,
) -> bool:
    for candidate_project_id, candidate in rounds:
        if candidate_project_id != project_id:
            continue
        updated_at = _parse_utc_timestamp(candidate.get("updatedAt"))
        if updated_at is not None and updated_at > automation_time:
            return True
    return False


def _read_package_counts(
    team_id: str,
    round_id: str,
    *,
    config: Any | None,
) -> tuple[dict[str, Any], bool]:
    try:
        package = research_round_package.read_research_round_package(
            team_id,
            round_id,
            config=config,
        )
        if (
            not isinstance(package, dict)
            or package.get("teamId") != team_id
            or package.get("roundId") != round_id
        ):
            return _empty_package(), False
        experiments = package.get("experiments")
        if not isinstance(experiments, list):
            return _empty_package(), False
        entries = 0
        logs = 0
        checkpoints = 0
        references = 0
        for experiment in experiments:
            if not isinstance(experiment, dict):
                return _empty_package(), False
            package_entries = experiment.get("entries")
            if not isinstance(package_entries, list):
                return _empty_package(), False
            for entry in package_entries:
                if not isinstance(entry, dict):
                    return _empty_package(), False
                entries += 1
                if entry.get("kind") == "log":
                    logs += 1
                elif entry.get("kind") == "checkpoint":
                    checkpoints += 1
                if entry.get("storage") == "reference":
                    references += 1
        return (
            {
                "available": True,
                "entries": entries,
                "logs": logs,
                "checkpoints": checkpoints,
                "references": references,
            },
            True,
        )
    except Exception:  # noqa: BLE001 - an optional package must not expose error details
        return _empty_package(), False


def _project_experiments(
    raw_experiments: Any,
) -> tuple[list[dict[str, str]], int, bool]:
    if not isinstance(raw_experiments, list):
        return [], 0, False
    inspected = raw_experiments[:MAX_EXPERIMENTS]
    projected: list[dict[str, str]] = []
    text_truncated = False
    for raw in inspected:
        if not isinstance(raw, dict):
            continue
        experiment_id = _bounded_identifier(
            raw.get("experimentId"), MAX_ID_CHARS
        )
        if not experiment_id:
            continue
        title, title_cut = _bounded_text(
            raw.get("title"),
            MAX_TITLE_CHARS,
            preserve_tail=False,
            strip_hashes=True,
        )
        status, status_cut = _bounded_text(
            raw.get("status"),
            MAX_STATUS_CHARS,
            preserve_tail=False,
        )
        review_summary, summary_cut = _bounded_text(
            raw.get("reviewSummary"),
            MAX_REVIEW_SUMMARY_CHARS,
            preserve_tail=True,
            strip_hashes=True,
        )
        text_truncated = text_truncated or title_cut or status_cut or summary_cut
        projected.append(
            {
                "experimentId": experiment_id,
                "title": title,
                "status": status,
                "reviewSummary": review_summary,
            }
        )
    return projected, len(raw_experiments), text_truncated


def read_research_handoff(
    team_id: str,
    *,
    research_r4: Any | None = None,
    config: Any | None = None,
    review_objective: bool = False,
) -> dict[str, Any]:
    """Keep the HTTP summary compact. Internal reviewers can read the ledger objective."""

    normalized_team = _normalize_team_id(team_id)
    workflow = research_ledger_projection.read_research_workflow(
        normalized_team,
        research_r4=research_r4,
        config=config,
    )
    if not isinstance(workflow, dict) or workflow.get("teamId") != normalized_team:
        raise ValueError("workflow team mismatch")
    automation = _normalize_automation(workflow.get("automation"), normalized_team)
    if automation is None:
        return _unbound(normalized_team)

    warnings: list[str] = []
    rounds = _workflow_rounds(workflow)
    current_matches = _round_matches(rounds, automation["roundId"])
    if len(current_matches) != 1:
        return _unbound(
            normalized_team,
            [WARNING_CURRENT_ROUND_UNAVAILABLE],
        )
    project_id, current_round = current_matches[0]

    next_round: dict[str, Any] | None = None
    next_round_id = automation["nextRoundId"]
    if not next_round_id:
        warnings.append(WARNING_NEXT_ROUND_UNBOUND)
    elif next_round_id == automation["roundId"]:
        warnings.append(WARNING_NEXT_ROUND_CONFLICT)
    else:
        next_matches = [
            candidate
            for candidate_project_id, candidate in _round_matches(
                rounds, next_round_id
            )
            if candidate_project_id == project_id
        ]
        if not next_matches:
            warnings.append(WARNING_NEXT_ROUND_UNAVAILABLE)
        elif len(next_matches) > 1:
            warnings.append(WARNING_NEXT_ROUND_CONFLICT)
        else:
            next_round = next_matches[0]

    automation_time = _parse_utc_timestamp(automation["updatedAt"])
    # The watcher records whole seconds, while the ledger writes milliseconds.
    # A write in that same second cannot be ordered against the watcher's receipt.
    if automation_time is not None and "." not in automation["updatedAt"]:
        automation_time = automation_time.replace(microsecond=999999)
    if automation_time is not None and _has_newer_round(
        rounds, project_id, automation_time
    ):
        warnings.append(WARNING_AUTOMATION_STALE)

    current_status, status_cut = _bounded_text(
        current_round.get("status"),
        MAX_STATUS_CHARS,
        preserve_tail=False,
    )
    if (
        current_status in _UNEXECUTED_ROUND_STATUSES
        and automation["stage"] in _ADVANCED_AUTOMATION_STAGES
    ):
        warnings.append(WARNING_STAGE_STATUS_CONFLICT)

    current_title, current_title_cut = _bounded_text(
        current_round.get("title"),
        MAX_TITLE_CHARS,
        preserve_tail=False,
        strip_hashes=True,
    )
    current_out = {
        "roundId": automation["roundId"],
        "title": current_title,
        "status": current_status,
    }

    text_truncated = status_cut or current_title_cut
    next_out: dict[str, str] | None = None
    if next_round is not None:
        next_status, next_status_cut = _bounded_text(
            next_round.get("status"),
            MAX_STATUS_CHARS,
            preserve_tail=False,
        )
        next_title, next_title_cut = _bounded_text(
            next_round.get("title"),
            MAX_TITLE_CHARS,
            preserve_tail=False,
            strip_hashes=True,
        )
        next_objective, objective_cut = _bounded_text(
            next_round.get("objective"),
            research_ledger_projection.MAX_OBJECTIVE_CHARS
            if review_objective
            else MAX_OBJECTIVE_CHARS,
            preserve_tail=True,
            strip_hashes=True,
        )
        text_truncated = (
            text_truncated
            or next_status_cut
            or next_title_cut
            or objective_cut
        )
        next_out = {
            "roundId": next_round_id,
            "title": next_title,
            "status": next_status,
            "objective": next_objective,
        }

    experiments, total_experiments, experiments_text_cut = _project_experiments(
        current_round.get("experiments")
    )
    text_truncated = text_truncated or experiments_text_cut
    experiments_truncated = total_experiments > MAX_EXPERIMENTS
    if experiments_truncated:
        warnings.append(WARNING_EXPERIMENTS_TRUNCATED)
    if text_truncated:
        warnings.append(WARNING_TEXT_TRUNCATED)

    package, package_available = _read_package_counts(
        normalized_team,
        automation["roundId"],
        config=config,
    )
    if not package_available:
        warnings.append(WARNING_PACKAGE_UNAVAILABLE)

    return {
        "teamId": normalized_team,
        "stage": automation["stage"],
        "updatedAt": automation["updatedAt"],
        "current": current_out,
        "next": next_out,
        "knowledgeId": automation["knowledgeId"],
        "completedLanes": automation["completedLanes"],
        "totalLanes": automation["totalLanes"],
        "experiments": experiments,
        "package": package,
        "warnings": _ordered_warnings(warnings),
        "truncated": experiments_truncated or text_truncated,
    }
