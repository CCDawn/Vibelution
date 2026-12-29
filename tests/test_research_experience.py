"""Decision-only turns keep verified signals without sharing live author drafts."""

import json
from types import SimpleNamespace

import pytest

from core.research.autonomy import experience
from core.research.kaggle import santa_protocol, santa_trials, study_store
from core.web.services.team_workflow.kaggle import santa_recall


def test_recent_success_and_stall_survive_bounded_projection():
    rows = [{"gain": v, "id": i} for i, v in enumerate([20, -1, 0, 1, 3, 4, 6])]
    keep = experience.window(rows, limit=3)
    assert [r["id"] for r in keep] == [0, 2, 6]
    assert experience.window([{"gain": 1, "str": "大" * 128}], byte_limit=256) == []
    assert experience.window([]) == []
    assert experience.window(rows, limit=1) == rows[-1:]


def test_blind_choices_and_nested_recipes():
    choices = list("abcde")
    a, b = [experience.alternatives(choices, i) for i in (0, 1)]
    assert not set(a) & set(b) and sorted(a + b) == choices
    assert experience.alternatives(["last"], 1) == ["last"]
    recipe = {"radices": [2, 3, 5, 7], "order": "asc", "reuse": True}
    nested = dict(recipe, order="given", radices=[2, 3, 4, 5, 7, 8])
    signature = santa_trials.signature
    assert experience.redundant(signature(recipe), signature(nested))
    assert not experience.redundant(
        signature(recipe), signature(dict(nested, strategy="splice"))
    )
    with pytest.raises(ValueError):
        santa_protocol.parse(
            "method", json.dumps(dict(recipe, strategy="shell", note="no"))
        )


def test_compact_session_is_per_turn_and_requires_internal_workflow():
    from agent import AgentRuntime
    from core.web.services.session.worker import _is_research_decision
    from core.web.services.team_workflow.generic.native import _research_metadata

    source = {"user_message_source": "generic_team_workflow"}
    assert _research_metadata({}) is None
    assert not _is_research_decision(source)
    meta = _research_metadata({"compactResearch": True})
    assert _is_research_decision(dict(source, message_metadata=meta))
    assert not _is_research_decision(
        {"user_message_source": "raw", "message_metadata": meta}
    )
    agent = AgentRuntime.__new__(AgentRuntime)
    agent._get_mode_policy = lambda: SimpleNamespace(mode="chat")
    before = agent._excluded_system_prompt_sections_for_turn(stable_session_prompt=True)
    agent.set_research_decision_profile(True)
    reduced = agent._excluded_system_prompt_sections_for_turn(
        stable_session_prompt=True
    )
    assert "CODEBASE_MAP" in reduced and "MEMORY" in reduced
    assert {"SOUL", "COMMON", "AGENTS"}.isdisjoint(reduced)
    agent.set_research_decision_profile(False)
    assert (
        agent._excluded_system_prompt_sections_for_turn(stable_session_prompt=True)
        == before
    )


def test_prior_is_scoped_replayed_and_reconstructible(tmp_path):
    from core.research.kaggle import santa
    from core.research.kaggle.channels import digest

    # A two-step program computes 2 in a register and redundantly copies it.
    ids = santa._SCORED_IDS
    puzzles = (
        "id,starting_values,targets,value_limit,registers\n"
        + "".join(f"{i},[1],[2],9,48\n" for i in ids)
    ).encode()

    def programs(steps):
        raw = json.dumps(steps).replace('"', '""')
        return ("id,program\n" + "".join(f'{i},"{raw}"\n' for i in ids)).encode()

    initial = programs([["+", 0, 0, 1], ["*", 0, 1, 1]])
    candidate = programs([["+", 0, 0, 1]])
    best, stats = santa_trials.compare(puzzles, initial, {"A": candidate})
    scope = {
        "scope": {"teamId": "lab"},
        "owner": "owner",
        "snapshotId": "1",
        "sourceId": "demo",
        "evaluator": santa.EVALUATOR,
    }
    run = SimpleNamespace(
        home=tmp_path,
        folder=tmp_path / "new",
        record=scope.copy(),
        view=SimpleNamespace(source="proxy", roundLimit=3),
        check=lambda: None,
    )
    folder = tmp_path / ("a" * 32)
    folder.mkdir()
    files = {
        "best-0.csv": initial,
        "puzzles.csv": puzzles,
        "A-1.csv": candidate,
        "best-1.csv": best,
    }
    for name, data in files.items():
        (folder / name).write_bytes(data)
    recipe = {"radices": [3], "order": "desc", "reuse": True}
    record = dict(
        scope,
        view={
            "status": "completed",
            "source": "proxy",
            "runId": folder.name,
            "best": 1000,
        },
        artifacts={k: digest(v) for k, v in files.items()},
        history=[dict(stats, round=1, verdict="A", plans={"A": recipe, "B": recipe})],
    )
    path = folder / "run.json"
    study_store.write(path, record)

    def recall():
        return santa_recall.recall(run, puzzles, initial, 2000)

    assert recall() == best
    assert (
        run.record["recall"][0]["gain"] == 1000
        and run.record["resumedFrom"] == folder.name
    )
    for field in scope:
        study_store.write(path, dict(record, **{field: "other"}))
        assert recall() == initial and run.record["recall"] == []
    record["history"][0]["best"] = 50
    study_store.write(path, record)
    assert recall() == initial and not run.record["recall"]
    path.write_bytes(b"bad")
    assert recall() == initial and not run.record["recall"]


@pytest.mark.serial
def test_structured_decision_does_not_recall_chat_images(tmp_path, monkeypatch):
    from core.web.services import agent_directory_service, session_service
    from core.web.services.team_workflow.generic.native import _research_metadata
    from tests.helpers.web_chat_state import (
        _bind_seeded_session_agent,
        _seed_chat_state,
    )

    _seed_chat_state(tmp_path, task_status="done")
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _bind_seeded_session_agent(
        tmp_path,
        agent_directory_service.ensure_agent_for_session(
            "session-live", display_name="评审"
        ),
    )
    scheduled = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", scheduled.append)
    text = "对照上一轮结果，评审全图联合重构。"
    assert session_service._has_recent_image_attachment_reference(text)
    session_service.submit_session_message(
        "session-live",
        text,
        message_source="generic_team_workflow",
        message_metadata=_research_metadata({"compactResearch": True}),
        lightweight_response=True,
    )
    assert len(scheduled) == 1
    assert scheduled[0]["user_message"] == text
    assert not scheduled[0].get("attachments")
