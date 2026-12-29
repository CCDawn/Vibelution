"""Read the formal Squares research record without opening a job queue."""

from __future__ import annotations

import math
import re

from core.research.kaggle import competition, squares
from core.web.services.team.kaggle_research import TEAM_ID

from ..research_projects import ResearchProjectNotFoundError
from . import campaigns, control, native_run, workspace
from .autonomy import decode_state

_RECORD_LIMIT = 4 * 1024 * 1024
_ROUNDS = 6
_RECEIPTS = 24
_TEXT_LIMIT = 240
_RUN_STATUS = {"idle", "running", "paused", "completed", "blocked", "stopped"}
_RECEIPT_STATUS = {
    "reserved",
    "running",
    "blocked",
    "cancelling",
    "completed",
    "failed",
    "discarded",
}
_ANSWERS = {
    "method": ("route", "hypothesis", "falsifier"),
    "engineer": ("route", "hypothesis", "falsifier"),
    "critic": ("counterexample", "challenge", "test"),
    "reviewer": ("verdict", "reason", "test"),
    "lead": ("choice", "reason", "nextIfWin", "nextIfLoss"),
}
_DECISION = ("question", "observation", "mechanism", "reason")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+Z-]{1,30}")
_RESULT = ("score", "delta", "outcome")
_UNSAFE_TEXT = re.compile(
    r"```|<\s*/?\s*(?:think|code|script)\b|https?://|"
    r"\b(?:api[_ -]?key|authorization|password|passwd|secret|token)\s*[:=]|"
    r"\b(?:sk-[\w-]{12,}|bearer\s+\S+)|\b(?:def|class)\s+\w+\s*\(",
    re.IGNORECASE,
)


def _unlinked(path):
    if path.resolve() != path.absolute():
        raise campaigns.CampaignConflict("监控记录路径不符合要求")


def _scope_root(team, project, campaign):
    if team != TEAM_ID or project != f"kaggle-{squares.SLUG}":
        raise ResearchProjectNotFoundError("Squares research project not found.")
    root = campaigns._root(team, project, campaign)
    workspace._active_team()
    for relative in (
        "campaign.json",
        "snapshots",
        "evaluations",
        "candidates",
        "cpu/research/current.json",
    ):
        _unlinked(root / relative)

    view = campaigns._read(root, team, project)
    if (
        view.snapshot.slug != squares.SLUG
        or competition.parse_link(view.snapshot.url) != squares.SLUG
    ):
        raise ValueError("此课题未绑定 Squares in Squares")
    return root


def _pick(row, fields):
    # Fields projected as scalars must never carry nested record data.
    result = {}
    for key in fields:
        if key not in row:
            continue
        value = row[key]
        if key in {"score", "delta", "before", "startScore"}:
            if value is not None and (
                type(value) not in (int, float) or not math.isfinite(value)
            ):
                raise ValueError("invalid measurement")
        elif key in {"round", "revision"}:
            if type(value) is not int:
                raise ValueError("invalid count")
        elif key in {"thinking", "evolution"}:
            if type(value) is not bool:
                raise ValueError("invalid flag")
        elif not isinstance(value, str) or not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,80}", value
        ):
            continue
        result[key] = value
    return result


def _short(value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value.isprintable() or _UNSAFE_TEXT.search(value):
        return ""
    if len(value) > _TEXT_LIMIT:
        return value[: _TEXT_LIMIT - 1] + "…"
    return value


def _text_fields(row, fields):
    return {key: _short(row[key]) for key in fields if key in row}


def _trial(row):
    return {
        **_pick(row, ("round", "before", *_RESULT)),
        "decision": _text_fields(row["decision"], _DECISION),
    }


def _receipt(row):
    result = {
        **_pick(row, ("round",)),
        "status": row["status"] if row.get("status") in _RECEIPT_STATUS else "unknown",
    }
    if row.get("role") in native_run.ROLES:
        result["role"] = row["role"]
    return result


def _council_round(row):
    result = {
        **_pick(row, ("round", "winner")),
        **_text_fields(row, ("route", "fixedRoute", "lesson")),
        "answers": {
            role: _text_fields(row["answers"][role], fields)
            for role, fields in _ANSWERS.items()
            if role in row["answers"]
        },
    }
    for arm in ("adaptive", "fixed"):
        if arm in row:
            result[arm] = _pick(row[arm], _RESULT)
    if "candidates" in row:
        result["candidates"] = {
            choice: _pick(row["candidates"][choice], ("status", *_RESULT))
            for choice in ("A", "B")
            if choice in row["candidates"]
        }
    return result


def _project(state):
    view = control._project({**state, "history": state.get("history", [])[-_ROUNDS:]})
    result = {
        **_pick(view, ("status", "revision", "thinking", "runId", "provider")),
        "history": [_trial(row) for row in view["history"]],
        "pending": _trial(view["pending"]) if view["pending"] else None,
    }
    if view.get("reason") and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", view["reason"]):
        result["reason"] = view["reason"]
    if view.get("updatedAt") and _DATE.fullmatch(view["updatedAt"]):
        result["updatedAt"] = view["updatedAt"]
    if "baseline" in view:
        result["baseline"] = _pick(view["baseline"], ("score",))
    if "best" in view:
        result["best"] = _pick(view["best"], ("score",))
    if "stopDecision" in view:
        result["stopDecision"] = _text_fields(view["stopDecision"], _DECISION)
    if "nativeDecision" in view:
        result["nativeDecision"] = (
            _receipt(view["nativeDecision"]) if view["nativeDecision"] else None
        )
        result["nativeReceipts"] = [
            _receipt(row) for row in view["nativeReceipts"][-_RECEIPTS:]
        ]
    if "council" in view:
        panel = view["council"]
        result["council"] = {
            **_pick(panel, ("mode", "evolution", "startScore")),
            **_text_fields(panel, ("phase",)),
            "rounds": [_council_round(row) for row in panel["rounds"][-_ROUNDS:]],
        }
    return result


def get(team, project, campaign):
    root = _scope_root(team, project, campaign)
    path = root / "cpu" / "research" / "current.json"
    try:
        with path.open("rb") as stream:
            data = stream.read(_RECORD_LIMIT + 1)
    except FileNotFoundError:
        return _project({"status": "idle", "revision": 0})
    try:
        if len(data) > _RECORD_LIMIT:
            raise ValueError("oversized")
        state = decode_state(data, campaign)
        if (state["teamId"], state["researchProjectId"]) != (team, project):
            raise ValueError("scope mismatch")
        if state["status"] not in _RUN_STATUS or type(state["revision"]) is not int:
            raise ValueError("invalid status")
        return _project(state)
    except (
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        raise campaigns.CampaignConflict("科研记录损坏或归属不符") from exc
