"""Isolated API tests with the same ledger and package producer as the round route."""

import sqlite3

from core.web.services import team_knowledge_service
from core.web.services.team_workflow.generic import native
from tests.test_research_round_package import (
    _baseline, _create_round_tree, _write_package, env,  # noqa: F401
)


def search(env, **body):
    return env.client.post(f"/api/teams/{env.team_id}/research-r3/evidence", json=body)


def decide(env, tree, index, status):
    with sqlite3.connect(env.db_path) as db:
        db.execute("UPDATE experiment_specs SET status=?,title=?,review_summary=? WHERE id=?",
                   (status, "温度校准", "独立复验", tree.experiment_ids[index]))


def test_empty_and_bad_inputs(env):
    assert search(env).json()["items"] == []
    assert not env.db_path.exists()
    assert search(env, page=-1).status_code == 422
    assert search(env, query="x" * 241).status_code == 422
    assert search(env, internal=True).status_code == 422


def test_scope_conflicts_late_manifest_and_reconciliation(env):
    tree = _create_round_tree(env.db_path, env.team_id, experiment_count=3)
    other = _create_round_tree(env.db_path, "other-team")
    decide(env, tree, 0, "rejected")
    decide(env, tree, 1, "accepted")
    response = search(env, query="复验")
    assert response.status_code == 200, response.text
    assert "PACKAGE_SECRET" not in response.text and other.round_id not in response.text
    rows = response.json()["items"]
    assert len(rows) == 2
    assert all(r["planned"] == 3 and r["decided"] == 2 and r["conflicting"] for r in rows)
    assert all(r["entries"] == 0 for r in rows)
    assert search(env, query="%").json()["items"] == []
    assert len(search(env, mode="suggest", query="重新验证温度校准效果").json()["items"]) == 2
    assert not search(env, mode="suggest", query="无关").json()["items"]
    assert len(search(env, mode="rejected").json()["items"]) == 1
    path = _write_package(env, tree.round_id, _baseline(env, tree.round_id, tree.experiment_ids[0]))
    assert search(env, mode="rejected").json()["items"][0]["entries"] == 1
    assert search(env, query=tree.experiment_ids[1]).json()["items"][0]["entries"] == 0
    path.write_text("{}")
    assert search(env, mode="rejected").json()["items"][0]["entries"] == 0


def test_paging_and_no_premature_reuse(env):
    tree = _create_round_tree(env.db_path, env.team_id, experiment_count=9)
    a, b = (search(env, page=i).json() for i in (0, 1))
    assert a["hasMore"] and not b["hasMore"]
    assert {r["experimentId"] for r in a["items"] + b["items"]} == set(tree.experiment_ids)
    assert search(env, query="Package", mode="suggest").json()["items"] == []


def test_governed_knowledge_only(env, monkeypatch):
    calls = []

    def lookup(**kw):
        calls.append(kw)
        hit = dict(ownerType="team", ownerId=env.team_id, teamId=env.team_id, knowledgeBaseId="base",
                   knowledgeItemId="item", revision=2, title="结论", summary="已复验", body="NEVER_SHOW")
        return {"results": [hit, dict(hit, ownerId="another"), dict(hit, ownerType="agent")]}

    monkeypatch.setattr(team_knowledge_service, "search_knowledge_items", lookup)
    args = dict(query="温度校准", mode="suggest", agentId="member")
    assert search(env, **args).json()["knowledgeUnavailable"]
    assert not calls
    monkeypatch.setattr(native, "validate_owner", lambda team, agent: None)
    response = search(env, **args)
    assert "NEVER_SHOW" not in response.text
    assert [k["revision"] for k in response.json()["knowledge"]] == [2]
    assert calls[0]["private_memory_enabled"] is False and calls[0]["team_id"] == env.team_id
    assert calls[0]["agent_id"] == "member" and calls[0]["search_mode"] == "bm25"
