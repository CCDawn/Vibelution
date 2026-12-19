"""Repository-level purge of archived directory rows and orphan debug snapshots."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.chat.conversation_store import ConversationStore

ARCHIVED = "session-archived"
ACTIVE = "session-active"
OTHER = "session-other"


@pytest.fixture
def store(tmp_path: Path):
    opened = ConversationStore(tmp_path / "workspace" / "chat" / "conversations.sqlite3")
    opened.open()
    try:
        yield opened
    finally:
        opened.close()


def _create_agent(store: ConversationStore, agent_id: str = "agent-a") -> str:
    result = store.repository.create_agent(
        agent_id=agent_id,
        display_name=f"Agent {agent_id}",
        kind="assistant",
        config={"modelId": "test-model", "tools": ["read_file"]},
        source="test",
    ).result(timeout=5)
    return str(result["configRevisionId"])


def _create_session(
    store: ConversationStore,
    *,
    session_id: str,
    agent_id: str,
    revision: str,
    archived: bool = False,
    parent_session_id: str | None = None,
) -> None:
    store.repository.create_session(
        session_id=session_id,
        agent_id=agent_id,
        agent_config_revision_id=revision,
        title=session_id,
        parent_session_id=parent_session_id,
        archived=archived,
    ).result(timeout=5)


def _execute(store: ConversationStore, sql: str, parameters: tuple = ()) -> None:
    def mutate(unit_of_work):
        unit_of_work.sessions._connection.execute(sql, parameters)

    store.writer.submit(mutate, force_flush=True).result(timeout=5)


def _debug_snapshot_ids(store: ConversationStore) -> list[str]:
    with store.database.reader() as connection:
        rows = connection.execute(
            "SELECT session_id FROM session_debug_snapshots ORDER BY session_id"
        ).fetchall()
    return [str(row[0]) for row in rows]


def test_purge_archived_directory_session_missing_not_archived_and_purged(store: ConversationStore):
    revision = _create_agent(store)
    _create_session(
        store, session_id=ACTIVE, agent_id="agent-a", revision=revision, archived=False
    )
    _create_session(
        store, session_id=ARCHIVED, agent_id="agent-a", revision=revision, archived=True
    )
    _execute(
        store,
        "INSERT INTO session_debug_snapshots(session_id, payload_json, updated_at_ms) VALUES (?,?,?)",
        (ARCHIVED, '{"last_llm_payload_trace": {}}', 1),
    )
    _execute(
        store,
        "INSERT INTO session_debug_snapshots(session_id, payload_json, updated_at_ms) VALUES (?,?,?)",
        (OTHER, '{"last_prompt_assembly": {}}', 1),
    )

    missing = store.repository.purge_archived_directory_session("missing-session").result(
        timeout=5
    )
    assert missing == {"status": "missing"}

    not_archived = store.repository.purge_archived_directory_session(ACTIVE).result(
        timeout=5
    )
    assert not_archived == {"status": "not_archived"}
    assert store.repository.get_session(ACTIVE, include_archived=True) is not None

    purged = store.repository.purge_archived_directory_session(ARCHIVED).result(timeout=5)
    assert purged == {
        "status": "purged",
        "sessionId": ARCHIVED,
        "debugSnapshotsDeleted": 1,
    }
    assert store.repository.get_session(ARCHIVED, include_archived=True) is None
    assert store.repository.get_session(ACTIVE, include_archived=True) is not None
    assert _debug_snapshot_ids(store) == [OTHER]


@pytest.mark.parametrize(
    "dependency",
    [
        "runtime_state",
        "turn",
        "checkpoint",
        "projection_offset",
        "admission",
        "edge_source",
        "edge_target",
        "child_session",
    ],
)
def test_purge_archived_directory_session_refuses_dependents(
    store: ConversationStore, dependency: str
):
    revision = _create_agent(store)
    _create_session(
        store, session_id=ARCHIVED, agent_id="agent-a", revision=revision, archived=True
    )
    _create_session(
        store, session_id=OTHER, agent_id="agent-a", revision=revision, archived=False
    )
    if dependency == "runtime_state":
        store.repository.upsert_session_runtime_state(
            ARCHIVED, {"conversation_id": ARCHIVED, "title": "archived"}
        ).result(timeout=5)
    elif dependency == "turn":
        _execute(
            store,
            "INSERT INTO turns(turn_id, session_id, sequence, status, started_at_ms, updated_at_ms) "
            "VALUES (?,?,1,'running',1,1)",
            ("turn-1", ARCHIVED),
        )
    elif dependency == "checkpoint":
        _execute(
            store,
            "INSERT INTO checkpoints(checkpoint_id, session_id, trigger, snapshot_json, created_at_ms) "
            "VALUES (?,?,?,?,1)",
            ("checkpoint-1", ARCHIVED, "manual", "{}"),
        )
    elif dependency == "projection_offset":
        _execute(
            store,
            "INSERT INTO session_projection_offsets(session_id, journal_sequence, updated_at_ms) "
            "VALUES (?,0,1)",
            (ARCHIVED,),
        )
    elif dependency == "admission":
        _execute(
            store,
            "INSERT INTO session_admissions(session_id, client_submission_id, turn_id, agent_id, "
            "agent_config_revision_id, state, created_at_ms, updated_at_ms) "
            "VALUES (?,?,?,?,?, 'reserved', 1, 1)",
            (ARCHIVED, "submission-1", "turn-1", "agent-a", revision),
        )
    elif dependency == "edge_source":
        store.repository.link_sessions(
            source_session_id=ARCHIVED,
            target_session_id=OTHER,
            relation_kind="fork",
        ).result(timeout=5)
    elif dependency == "edge_target":
        store.repository.link_sessions(
            source_session_id=OTHER,
            target_session_id=ARCHIVED,
            relation_kind="handoff",
        ).result(timeout=5)
    elif dependency == "child_session":
        _create_session(
            store,
            session_id="session-child",
            agent_id="agent-a",
            revision=revision,
            archived=False,
            parent_session_id=ARCHIVED,
        )

    _execute(
        store,
        "INSERT INTO session_debug_snapshots(session_id, payload_json, updated_at_ms) VALUES (?,?,?)",
        (ARCHIVED, '{"last_llm_payload_trace": {}}', 1),
    )
    result = store.repository.purge_archived_directory_session(ARCHIVED).result(timeout=5)
    assert result == {"status": "referenced"}
    assert store.repository.get_session(ARCHIVED, include_archived=True) is not None
    assert _debug_snapshot_ids(store) == [ARCHIVED]
