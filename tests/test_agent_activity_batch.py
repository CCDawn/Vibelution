from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from config.models import AppConfig
from core.chat.conversation_store import ConversationStore
from core.web.services import agent_plugin_service, session_service
from core.web.services.session import directory_bridge


@pytest.fixture(autouse=True)
def _reset_companion_activity_caches():
    agent_plugin_service._reset_companion_activity_rows_cache_for_tests()
    agent_plugin_service._reset_companion_activity_stamp_cache_for_tests()
    yield
    agent_plugin_service._reset_companion_activity_rows_cache_for_tests()
    agent_plugin_service._reset_companion_activity_stamp_cache_for_tests()


def _patch_activity_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        agent_plugin_service,
        "_companion_terminal_activity_stamp",
        lambda session_id: f"stamp:{session_id}",
    )


def test_companion_activity_batches_exact_session_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_query_sessions(**kwargs):
        calls.append(dict(kwargs))
        return {
            "items": [
                {
                    "agentId": "agent-c",
                    "id": "session-c",
                    "status": "running",
                    "taskSummary": "整理花房",
                    "updatedAt": "2026-08-27T09:03:00Z",
                },
                {
                    "agentId": "agent-a",
                    "id": "session-a",
                    "status": "ready",
                    "updatedAt": "2026-08-27T09:01:00Z",
                },
                {
                    "agentId": "agent-b",
                    "id": "session-b",
                    "status": "ready",
                    "lastTurnStatus": "completed",
                    "updatedAt": "2026-08-27T09:02:00Z",
                },
                {
                    "agentId": "agent-other",
                    "id": "session-other",
                    "status": "ready",
                },
            ],
        }

    monkeypatch.setattr(session_service, "query_sessions", fake_query_sessions)
    _patch_activity_stamp(monkeypatch)

    result = agent_plugin_service._native_session_activity_by_id(
        [
            {"agentId": "agent-c", "directSessionId": "session-c"},
            {"agentId": "agent-a", "directSessionId": "session-a"},
            {"agentId": "agent-b", "directSessionId": "session-b"},
        ]
    )

    # Three exact visible hits collapse the per-companion baseline (3 calls)
    # into one batch query.
    assert calls == [
        {
            "limit": 100,
            "session_ids": ["session-c", "session-a", "session-b"],
        }
    ]
    assert result == {
        "session-a": {
            "id": "session-a",
            "status": "ready",
            "updatedAt": "2026-08-27T09:01:00Z",
            "activityStamp": "stamp:session-a",
        },
        "session-b": {
            "id": "session-b",
            "status": "ready",
            "lastTurnStatus": "completed",
            "updatedAt": "2026-08-27T09:02:00Z",
            "activityStamp": "stamp:session-b",
        },
        "session-c": {
            "id": "session-c",
            "status": "running",
            "taskSummary": "整理花房",
            "updatedAt": "2026-08-27T09:03:00Z",
            "activityStamp": "stamp:session-c",
        },
    }


def test_companion_activity_uses_bounded_batches_for_many_companions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_query_sessions(**kwargs):
        calls.append(dict(kwargs))
        return {
            "items": [
                {
                    "agentId": f"agent-{session_id}",
                    "id": session_id,
                    "status": "ready",
                }
                for session_id in kwargs["session_ids"]
            ]
        }

    monkeypatch.setattr(session_service, "query_sessions", fake_query_sessions)
    _patch_activity_stamp(monkeypatch)

    companions = [
        {
            "agentId": f"agent-session-{index:03d}",
            "directSessionId": f"session-{index:03d}",
        }
        for index in range(101)
    ]
    result = agent_plugin_service._native_session_activity_by_id(companions)

    # 101 companions stay O(N / batch limit): two batch calls instead of 101
    # per-companion reads.
    assert [len(call["session_ids"]) for call in calls] == [100, 1]
    assert all(call["limit"] == 100 for call in calls)
    assert len(result) == 101



def test_companion_activity_falls_back_only_for_batch_misses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_query_sessions(**kwargs):
        calls.append(dict(kwargs))
        if "session_ids" in kwargs:
            return {
                "items": [
                    {
                        "agentId": "agent-a",
                        "id": "session-a",
                        "status": "ready",
                    },
                    {
                        "agentId": "agent-wrong",
                        "id": "session-b",
                        "status": "running",
                        "taskSummary": "wrong owner must be ignored",
                    },
                ]
            }
        if kwargs.get("agent_id") == "agent-b":
            return {
                "items": [
                    {
                        "agentId": "agent-b",
                        "id": "session-b",
                        "status": "ready",
                        "taskSummary": "scoped fallback",
                    }
                ]
            }
        return {"items": []}

    monkeypatch.setattr(session_service, "query_sessions", fake_query_sessions)
    _patch_activity_stamp(monkeypatch)

    result = agent_plugin_service._native_session_activity_by_id(
        [
            {"agentId": "agent-a", "directSessionId": "session-a"},
            {"agentId": "agent-b", "directSessionId": "session-b"},
            {"agentId": "agent-missing", "directSessionId": "session-missing"},
        ]
    )

    # Prior global-page path paid 1 + 3 calls here. Exact-id batching pays
    # 1 batch + only the 2 unresolved Agent-scoped fallbacks.
    assert calls == [
        {
            "limit": 100,
            "session_ids": ["session-a", "session-b", "session-missing"],
        },
        {"limit": 1, "agent_id": "agent-b"},
        {"limit": 1, "agent_id": "agent-missing"},
    ]
    assert set(result) == {"session-a", "session-b"}
    assert result["session-b"]["taskSummary"] == "scoped fallback"
    assert result["session-b"]["activityStamp"] == "stamp:session-b"
    assert "session-missing" not in result


def test_companion_activity_batch_exception_degrades_to_scoped_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_query_sessions(**kwargs):
        calls.append(dict(kwargs))
        if "session_ids" in kwargs:
            raise RuntimeError("directory query unavailable")
        if kwargs.get("agent_id") == "agent-a":
            return {
                "items": [
                    {
                        "agentId": "agent-a",
                        "id": "session-a",
                        "status": "ready",
                    }
                ]
            }
        raise OSError("scoped query unavailable")

    monkeypatch.setattr(session_service, "query_sessions", fake_query_sessions)
    _patch_activity_stamp(monkeypatch)

    result = agent_plugin_service._native_session_activity_by_id(
        [
            {"agentId": "agent-a", "directSessionId": "session-a"},
            {"agentId": "agent-b", "directSessionId": "session-b"},
        ]
    )

    assert result == {
        "session-a": {
            "id": "session-a",
            "status": "ready",
            "activityStamp": "stamp:session-a",
        }
    }
    assert calls == [
        {"limit": 100, "session_ids": ["session-a", "session-b"]},
        {"limit": 1, "agent_id": "agent-a"},
        {"limit": 1, "agent_id": "agent-b"},
    ]


def test_query_sessions_forwards_normalized_session_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_query_session_summaries(**kwargs):
        captured.update(kwargs)
        return {
            "items": [{"id": "session-a"}],
            "nextCursor": "",
            "totalEstimate": 1,
        }

    monkeypatch.setattr(session_service, "get_config", lambda: AppConfig())
    monkeypatch.setattr(
        session_service,
        "_record_session_list_query_event",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        directory_bridge,
        "query_session_summaries",
        fake_query_session_summaries,
    )

    payload = session_service.query_sessions(
        limit=10,
        session_ids=["session-a", "session-a", ""],
    )

    assert captured["limit"] == 10
    assert captured["session_ids"] == ("session-a",)
    assert payload["items"] == [{"id": "session-a"}]


def test_query_sessions_session_ids_filter_canonical_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session_service, "get_config", lambda: AppConfig())
    monkeypatch.setattr(
        session_service,
        "_record_session_list_query_event",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        directory_bridge,
        "query_session_summaries",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        session_service,
        "_get_cached_session_query_sessions",
        lambda **_kwargs: [
            {"id": "session-a", "agentId": "agent-a"},
            {"id": "session-b", "agentId": "agent-b"},
        ],
    )

    payload = session_service.query_sessions(
        limit=10,
        session_ids=["session-b"],
    )

    assert [item["id"] for item in payload["items"]] == ["session-b"]
    assert payload["totalEstimate"] == 1


def test_directory_bridge_exact_id_query_uses_repository_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    class _Repository:
        def list_directory_page(self, **kwargs):
            calls.append(dict(kwargs))
            requested = set(kwargs["session_ids"])
            rows = [
                {"sessionId": "session-b", "agentId": "agent-a"},
                {"sessionId": "session-a", "agentId": "agent-a"},
            ]
            return {
                "rows": [row for row in rows if row["sessionId"] in requested],
                "nextCursor": "",
                "total": len(requested),
            }

    store = SimpleNamespace(repository=_Repository())
    monkeypatch.setattr(
        directory_bridge.directory_runtime,
        "wait_for_directory_startup",
        lambda *, timeout: "ready",
    )
    monkeypatch.setattr(
        directory_bridge.directory_runtime,
        "get_open_directory_store",
        lambda: store,
    )
    monkeypatch.setattr(
        directory_bridge,
        "_chat_state_directory_overlay",
        lambda: ("", {}),
    )
    monkeypatch.setattr(
        directory_bridge,
        "_session_runtime_status_snapshot",
        lambda: {},
    )
    monkeypatch.setattr(
        directory_bridge,
        "_summary_from_directory_row",
        lambda row, **_kwargs: {"id": row["sessionId"]},
    )
    monkeypatch.setattr(
        directory_bridge,
        "_filter_user_directory_summaries",
        lambda items, include_hidden: items,
    )
    monkeypatch.setattr(
        directory_bridge,
        "_with_terminal_states",
        lambda items, *, store: items,
    )
    monkeypatch.setattr(
        directory_bridge,
        "_merge_agent_directory_stub_summaries",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Exact-id batches must leave misses to Agent fallback")
        ),
    )

    payload = directory_bridge.query_session_summaries(
        limit=10,
        agent_by_id={},
        session_ids=["session-b", "session-a", "session-b"],
    )

    assert calls[0]["session_ids"] == ("session-b", "session-a")
    assert calls[0]["include_hidden"] is False
    assert [item["id"] for item in payload["items"]] == ["session-b", "session-a"]
    assert payload["nextCursor"] == ""


def test_directory_page_session_id_filter_keeps_visibility_rules(
    tmp_path: Path,
) -> None:
    store = ConversationStore(tmp_path / "workspace" / "chat" / "conversations.sqlite3")
    store.open()
    try:
        created = store.repository.create_agent(
            agent_id="agent-a",
            display_name="Agent A",
            kind="assistant",
            config={"modelId": "gpt-5.6-luna", "tools": ["read_file"]},
            source="test",
        ).result(timeout=3)
        revision = str(created["configRevisionId"])
        for session_id, hidden, archived in (
            ("session-visible", False, False),
            ("session-hidden", True, False),
            ("session-archived", False, True),
            ("session-other", False, False),
        ):
            store.repository.upsert_directory_session(
                session_id=session_id,
                agent_id="agent-a",
                agent_config_revision_id=revision,
                title=session_id,
                hidden_from_index=hidden,
                archived=archived,
            ).result(timeout=3)

        visible_page = store.repository.list_directory_page(
            session_ids=[
                "session-visible",
                "session-hidden",
                "session-archived",
                "session-missing",
            ],
            limit=10,
        )
        assert [row["sessionId"] for row in visible_page["rows"]] == ["session-visible"]
        assert visible_page["total"] == 1

        hidden_page = store.repository.list_directory_page(
            session_ids=["session-visible", "session-hidden", "session-archived"],
            include_hidden=True,
            limit=10,
        )
        assert {row["sessionId"] for row in hidden_page["rows"]} == {
            "session-visible",
            "session-hidden",
        }
    finally:
        store.close()


def test_conflicting_bindings_do_not_share_a_preview():
    from core.web.services.agent_plugin_service import _native_session_activity_by_id

    assert _native_session_activity_by_id([
        {"agentId": "first", "directSessionId": "duplicate"},
        {"agentId": "second", "directSessionId": "duplicate"},
    ]) == {}
