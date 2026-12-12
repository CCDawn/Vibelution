"""Project-local evidence cards and cross-run research memory, never user chat memory."""

from __future__ import annotations

import hashlib
import itertools
import random
import re
import sqlite3
from contextlib import closing

from core.infrastructure.file_lock import cross_process_file_lock
from core.web.services.team_workflow.research_memory_context import (
    build_research_memory_context,
)

from .knowledge_base import ResearchKnowledgeBase
from .mentor_experiment import check_evidence
from .mentor_local import _read
from .models import ResearchDiscoverySession, ResearchSource
from .workflow.contracts import sha256_hex


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cards(dawn):
    result = {}
    for path in sorted((dawn / "evidence").glob("E-*.md")):
        if not re.fullmatch(r"E-\d{3}", path.stem):
            continue
        lines = path.read_text("utf-8-sig").splitlines()
        url = re.search(r"https://[^\s)）]+", "\n".join(lines))
        claim = next(
            (l for l in lines if l.startswith(("- 原文支持", "- 作者报告"))), ""
        )
        limit = next((l for l in lines if l.startswith("- 适用边界")), "")
        if not (url and claim and limit):
            raise ValueError(f"incomplete evidence {path.stem}")
        result[path.stem] = {
            "title": lines[0].lstrip("# "),
            "url": url.group(),
            "summary": claim[:220] + "\n" + limit[:160],
            "sha": sha(path),
        }
    if not result:
        raise ValueError("no Dawn evidence cards")
    return result


def index_cards(home, dawn):
    records = cards(dawn)
    path = home / "library" / (sha256_hex(records) + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    with cross_process_file_lock(path):
        if not path.exists():
            session = ResearchDiscoverySession(session_id="dawn-micro")
            sources = [
                ResearchSource(
                    source_id=k,
                    session_id=session.session_id,
                    search_run_id="local-cards",
                    kind="web" if "arxiv.org" not in v["url"] else "paper",
                    title=v["title"],
                    url=(dawn / "evidence" / (k + ".md")).as_uri(),
                    snippet=v["summary"],
                    reliability="normal",
                )
                for k, v in records.items()
            ]
            ResearchKnowledgeBase(path).ingest_sources(
                session=session, phase="local", sources=sources
            )
        kb = ResearchKnowledgeBase(path)
        rows = kb.payload(limit=len(records))["entries"]
        if len(rows) != len(records):
            raise ValueError("missing or duplicate indexed sources")
        for k, v in records.items():
            hits = [r for r in kb.payload(query=k)["entries"] if k in r["sourceIds"]]
            if (
                len(hits) != 1
                or hits[0]["summary"] != v["summary"]
                or hits[0]["title"] != v["title"]
                or hits[0]["url"] != (dawn / "evidence" / (k + ".md")).as_uri()
            ):
                raise ValueError(f"source index mismatch: {k}")
            v["summary"] = hits[0]["summary"]
    return records


def recall(home):
    root = home / "state"
    db = (root / "mentor-workflow.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(db, uri=True)) as conn:
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT run_id FROM workflow_runs WHERE workflow_id=? AND project_id='dawn' AND status='succeeded' ORDER BY created_at_ms",
                ("dawn-research-mentor",),
            )
        ]
    notes = []
    excluded = set()
    for rid in ids:
        s = _read(root, rid)
        if "finished" not in s or s["scope"].get("offline") or s["scope"].get("mode") == "agenda":
            continue
        for key, decision in s.items():
            if not key.endswith(".decision"):
                continue
            prefix = key.split(".")[0] + "."
            result = s[prefix + "executor"]
            review = s[prefix + "reviewer"]
            if s["scope"].get("mode") == "micro":
                from .mentor_micro import verify_result

                proposal = s[prefix + "mentor"]["answer"]
                measured = verify_result(home, rid, proposal, result)
                groups = measured.get("nuisance")
                if not groups:
                    pool = list(itertools.product(range(3, 9), repeat=4))
                    random.Random(measured["seed"]).shuffle(pool)
                    groups = pool[:48]
                excluded.update(tuple(g) for g in groups)
                evidence = result["evidence"]
                detail = {
                    **result["development"],
                    "task": proposal["task"],
                    "ticks": proposal["ticks"],
                    "graph": proposal["architecture"],
                    "perArm": 32,
                }
                topic = s[prefix + "mentor"]["answer"]["question"]
            else:
                check_evidence(result)
                evidence = result["result"]["receipt"]["evidenceHash"]
                metrics = result["artifact"].get(
                    "development_metrics", result["result"]["metrics"]
                )
                detail = {
                    k: v
                    for k, v in metrics.items()
                    if k
                    in (
                        "correct0",
                        "correct64",
                        "pairs",
                        "baseline_correct",
                        "candidate_correct",
                        "total",
                    )
                }
                topic = result["contract"]["method"]
            if review["evidence"] != evidence or decision["evidence"] != evidence:
                raise ValueError("misbound research memory")
            notes.append(
                {
                    "id": rid + "/" + prefix[:-1],
                    "topic": topic,
                    "ruling": decision["ruling"],
                    "evidence": evidence,
                    "development": detail,
                    "next": review["answer"]["next_question"][:140],
                }
            )
    plans = [
        {
            "planId": n["id"],
            "status": "needs_review",
            "notes": n["topic"],
            "experimentContract": {"experimentSignature": n["evidence"]},
        }
        for n in notes
        if n["ruling"] in ("veto", "negative")
    ]
    ctx = build_research_memory_context(
        stage_type="hypothesis", research_question="Dawn", plans=plans
    )
    return {
        "notes": notes[-8:],
        "negativeIds": [r["planId"] for r in ctx["negativeExperiments"]],
        "contextId": ctx["contextId"],
        "excluded": sorted(excluded),
    }


def sources_digest(dawn):
    files = [
        "dawn_core/micro_research.py",
        "dawn_core/ctm_core.py",
        "dawn_core/ctm_ling_stream.py",
        "dawn_core/ctm_ling_training.py",
        "dawn_core/streaming_native.py",
        "dawn_core/ctm_training_native.py",
        "tests/test_ctm_ling_stream.py",
        "tests/test_streaming_native.py",
    ]
    return sha256_hex({f: sha(dawn / f) for f in files})


def snapshot(home, dawn):
    return {
        "mode": "micro",
        "dawn": str(dawn),
        "source": sources_digest(dawn),
        "cards": index_cards(home, dawn),
        "memory": recall(home),
    }
