"""Four-member, evidence-led authoring. The host owns all public retrieval."""

from __future__ import annotations

import json

from core.research.autonomy import scout

from . import santa_lab

# Public search vocabulary and fallback reading. No solver or private task data.
_TOPICS = {
    "e-graph extraction": (
        "2408.17042",
        ("egraphs-good/extraction-gym", "src/extract/faster_greedy_dag.rs", 35, 85),
    ),
    "equality saturation": (
        "2004.03082",
        ("egraphs-good/egg", "src/extract.rs", 258, 301),
    ),
    "common subexpression elimination": (
        "2408.17042",
        ("egraphs-good/extraction-gym", "src/extract/faster_greedy_dag.rs", 92, 133),
    ),
    "term rewriting": ("2004.03082", ("egraphs-good/egg", "src/extract.rs", 239, 276)),
}


def needed(record):
    reviews = record.get("reviews", [])
    return scout.due(record["history"], reviews[-1]["round"] if reviews else 0)


def prepare(run, context, ask, store):
    """Refresh on a real stall, otherwise use the most recent verified evidence."""
    view, record = run.view, run.record
    reviews = record.setdefault("reviews", [])
    role = next(a for a in view.agents if a.role == "method")
    if needed(record):
        view.phase = "design"
        role.note = "调研 · 形成检索问题"
        public = record.get("publicReference") or {}
        inquiry = {
            "researchTask": "inquiry",
            "topics": [q for q in _TOPICS if not any(r["topic"] == q for r in reviews)],
            "previousDecision": context["previousDecision"],
            "historySummary": [
                [m["mechanism"], m["stage"], m.get("outcome")]
                for m in santa_lab.memory(record)[-6:]
            ],
            "competition": {
                "dataset": public.get("dataset"),
                "control": public.get("steps"),
                "best": view.best,
            },
        }
        choice = ask(run, {"method": inquiry})["method"]
        topic = choice["topic"]
        if topic not in inquiry["topics"]:
            raise ValueError("调研主题未获授权或已使用")
        role.status, role.note = "running", "检索论文与源码 · " + topic
        run.save()
        reference, implementation = _TOPICS[topic]
        evidence = scout.collect(
            topic, reference=reference, implementation=implementation, check=run.check
        )
        name = f"research-{view.round}.json"
        store(
            run, name, json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode()
        )
        sources = evidence["sources"]
        if not {"paper", "code"} <= {x["kind"] for x in sources}:
            view.reason = "调研来源不足，未取得可核验的论文摘要和实现"
            raise ValueError(view.reason)
        role.note = "调研 · 核对论文、源码和既往失败"
        digest = ask(
            run,
            {
                "method": {
                    **inquiry,
                    "researchTask": "digest",
                    "inquiry": choice,
                    "sources": sources,
                }
            },
        )["method"]
        citations = scout.cited(digest, sources)
        reviews.append(
            {
                "round": view.round,
                "topic": topic,
                "question": choice["question"],
                "sources": citations,
                "findings": {
                    k: digest[k] for k in ("method", "transfer", "limit", "contrast")
                },
                "artifact": name,
                "call": view.calls,
            }
        )
    review = reviews[-1]
    role.status = "done"
    role.note = (
        (
            "已核查论文与源码"
            if review["round"] == view.round
            else f"复用第{review['round']}轮调研"
        )
        + " · "
        + review["findings"]["method"]
    )
    context["research"] = {
        k: review[k] for k in ("round", "topic", "question", "sources", "findings")
    }
    run.save()


def experiment(run, common, design, ask):
    engineer = {
        **common,
        "researchTask": "pair",
        "direction": {"A": design["method"], "B": design["engineer"]},
    }
    paired = common["profile"].get("pairedStart")
    pair = ask(run, {"engineer": engineer})["engineer"]
    plans = {
        k: dict(strategy="authored", **pair[k], note=pair["note"]) for k in ("A", "B")
    }
    if paired or design.get("engine"):
        plans["B"] = plans["A"].copy()
    run.view.phase = "review"
    review = ask(
        run, {"critic": {**common, "researchTask": "challenge", "plans": plans}}
    )
    return plans, review, review["critic"]["verdict"]


def label(review):
    sources = " · ".join(
        f"{card['id']} {card['title']} {card['url']}" for card in review["sources"]
    )
    return f"第{review['round']}轮调研 · {sources} · {review['findings']['method']} · 局限：{review['findings']['limit']}"
