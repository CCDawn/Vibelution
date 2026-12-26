"""Bounded source metadata shared by retrieval and unified search."""

from typing import Any

from core.chat.chat_task_types import trim_lines


def source_trust_summaries(value: Any) -> list[dict[str, str]]:
    summaries = []
    for source in list(value or [])[:6]:
        if not isinstance(source, dict):
            continue
        source_summary = {
            key: trim_lines(str(source.get(key) or ""), max_lines=1).strip()[:160]
            for key in ("sourceArtifactId", "centralSourceId", "sourceType")
            if str(source.get(key) or "").strip()
        }
        content_trust = trim_lines(str(source.get("contentTrust") or ""), max_lines=1).strip()[:80]
        if content_trust:
            source_summary["contentTrust"] = content_trust
        if source_summary:
            summaries.append(source_summary)
    return summaries
