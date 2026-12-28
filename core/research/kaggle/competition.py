"""Versioned, read-only competition observations. No submission authority."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict

from core.infrastructure.canonical_json import sha256_hex

from . import squares

_ORIGIN = "https://www.kaggle.com/competitions/"
ATTRITION = "playground-series-s6e12"
SANTA = "santa-2026"
SUPPORTED = {squares.SLUG, ATTRITION, SANTA}
METRIC_URL = "https://www.kaggle.com/code/metric/" + squares.SLUG
_PAGE_NAMES = {"rules", "description", "timeline", "evaluation", "data-description"}


def parse_link(url: str) -> str:
    if len(url) > 2048 or re.search(r"[\x00-\x20\\\x7f]", url):
        raise ValueError("无效的比赛链接")
    parsed = urlsplit(url)
    match = re.fullmatch(
        r"/(?:competitions|c)/([a-z0-9][a-z0-9-]{0,119})(?:/[a-zA-Z0-9_-]+)*/?",
        parsed.path,
    )
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() not in {"kaggle.com", "www.kaggle.com"}
        or not match
    ):
        raise ValueError("请使用 Kaggle 官方比赛链接")
    return match[1]


class DataFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    size: int
    creationDate: str | None = None


class Snapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: str
    url: str
    observedAt: AwareDatetime
    deadline: AwareDatetime | None
    userHasEntered: bool | None
    numAllowedNow: int | None
    dailyLimit: int | None
    finalLimit: int | None
    files: tuple[DataFile, ...]
    puzzleNumbers: tuple[int, ...]
    pages: dict[str, str]
    metricVersion: int | None
    metricSha256: str | None
    localEvaluator: str | None

    @property
    def localScoring(self) -> bool:
        return (
            self.slug == squares.SLUG
            and self.localEvaluator == squares.EVALUATOR
            and self.puzzleNumbers == tuple(squares.PUZZLES)
            and self.metricVersion == squares.METRIC_VERSION
            and self.metricSha256 == squares.SOURCE_SHA256
            and METRIC_URL in self.pages.get("evaluation", "")
        )

    @property
    def scoring_key(self) -> str:
        """Keep scores comparable when only the account state or quota changes."""
        return sha256_hex(
            {
                "slug": self.slug,
                "puzzles": self.puzzleNumbers,
                "version": self.metricVersion,
                "source": self.metricSha256,
                "evaluation": self.pages.get("evaluation"),
                "data": self.pages.get("data-description"),
                "evaluator": self.localEvaluator,
            }
        )

    def blockers(self, now: datetime | None = None) -> list[str]:
        if self.slug not in SUPPORTED:
            return ["unsupported"]
        issues = []
        if self.deadline is None:
            issues.append("deadline_unknown")
        elif self.deadline <= (now or datetime.now(UTC)):
            issues.append("closed")
        if self.userHasEntered is not True:
            issues.append(
                "account_unknown" if self.userHasEntered is None else "not_entered"
            )
        if not self.files:
            issues.append("files_unavailable")
        if "rules" not in self.pages:
            issues.append("rules_unavailable")
        required = (
            _PAGE_NAMES if self.slug == squares.SLUG else _PAGE_NAMES - {"description"}
        )
        if required - self.pages.keys():
            issues.append("pages_incomplete")
        if (
            self.numAllowedNow is None
            or self.dailyLimit is None
            or self.finalLimit is None
        ):
            issues.append("limits_unknown")
        elif self.numAllowedNow == 0:
            issues.append("quota_exhausted")
        if self.slug == ATTRITION:
            issues.append("hidden_labels")
        elif self.slug == SANTA:
            if not {"puzzles.csv", "sample_submission.csv"} <= {
                f.name for f in self.files
            }:
                issues.append("puzzles_unavailable")
        elif not self.localScoring:
            issues.append(
                "metric_unavailable" if self.metricVersion is None else "metric_changed"
            )
        return issues


def _deadline(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return (
                parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
            )
        except (ValueError, OverflowError):
            pass
    return None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _limit(rules: str, pattern: str) -> int | None:
    match = re.search(pattern, rules, re.IGNORECASE)
    return int(match[1]) if match else None


def parse_snapshot(slug: str, source: dict) -> Snapshot:
    """Only retain fields used by the competition. Never render page content as HTML."""
    url = _ORIGIN + slug
    if slug not in SUPPORTED:
        source = {}

    def records(key: str) -> list[dict]:
        value = source.get(key)
        return (
            [row for row in value if isinstance(row, dict)]
            if isinstance(value, list)
            else []
        )

    entries = [item for item in records("list") if item.get("ref") == url]
    entry = entries[0] if len(entries) == 1 else {}
    entered = entry.get("userHasEntered")
    pages = {}
    for item in records("pages"):
        name, body = str(item.get("name")).lower(), item.get("content")
        if (
            (name in _PAGE_NAMES or (slug == SANTA and name == "prizes"))
            and isinstance(body, str)
            and body.strip()
            and len(body) <= 250_000
        ):
            pages[name] = body
    files = tuple(
        DataFile.model_validate(item)
        for item in records("files")
        if (
            item.get("name") == "sample_submission.csv"
            or (
                slug == SANTA
                and item.get("name") in ("puzzles.csv", "practice_puzzles.csv")
            )
            or (slug == ATTRITION and item.get("name") in ("train.csv", "test.csv"))
        )
        and _count(item.get("size")) is not None
        and isinstance(item.get("creationDate"), (str, type(None)))
    )
    limits = source.get("submission-limits")
    metric = source.get("metric")
    rules = pages.get("rules", "")
    digest = metric.get("sourceSha256") if isinstance(metric, dict) else None
    return Snapshot(
        slug=slug,
        url=url,
        observedAt=datetime.now(UTC),
        deadline=_deadline(entry.get("deadline")),
        userHasEntered=entered if type(entered) is bool else None,
        numAllowedNow=_count(limits.get("numAllowedNow"))
        if isinstance(limits, dict)
        else None,
        dailyLimit=_limit(
            rules,
            r"maximum of (?:\w+ \()?(\d{1,6})\)? (?:submissions?|entries) per day",
        ),
        finalLimit=_limit(
            rules, r"select up to (?:\w+ \()?(\d{1,6})\)? final submissions?"
        ),
        files=files,
        pages=pages,
        puzzleNumbers=tuple(squares.PUZZLES) if slug == squares.SLUG else (),
        localEvaluator=squares.EVALUATOR if slug == squares.SLUG else None,
        metricVersion=_count(metric.get("version"))
        if isinstance(metric, dict)
        else None,
        metricSha256=digest
        if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest)
        else None,
    )
