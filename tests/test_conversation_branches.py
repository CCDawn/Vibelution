import pytest

from core.chat import conversation_branches
from core.chat.conversation_branches import (
    BranchNode,
    analyze_conversation_branches,
    resolve_active_user_node_id,
    resolve_head_target,
    sibling_node_ids,
    stamp_branch_metadata,
    visible_messages_with_branch_info,
)
from core.chat.turn_journal import (
    EVENT_ASSISTANT_MESSAGE,
    EVENT_BRANCH_REBASE,
    EVENT_USER_MESSAGE,
    TurnJournalEvent,
    fold_active_events,
    model_visible_messages_from_events,
)


def _event(
    event_id: str,
    turn_id: str,
    sequence: int,
    event_type: str,
    *,
    payload: dict | None = None,
    parent_event_id: str = "",
) -> TurnJournalEvent:
    return TurnJournalEvent(
        schema_version=1,
        event_id=event_id,
        session_id="session-branches",
        turn_id=turn_id,
        sequence=sequence,
        event_type=event_type,
        status="recorded" if event_type == EVENT_USER_MESSAGE else "completed",
        timestamp="",
        source="test",
        payload=dict(payload or {}),
        parent_event_id=parent_event_id,
    )


def _rebase(
    event_id: str,
    sequence: int,
    from_event_id: str,
    *,
    operation: str = "edit",
    branch_id: str = "branch-1",
    turn_id: str = "turn-3",
) -> TurnJournalEvent:
    return TurnJournalEvent(
        schema_version=1,
        event_id=event_id,
        session_id="session-branches",
        turn_id=turn_id,
        sequence=sequence,
        event_type=EVENT_BRANCH_REBASE,
        status="recorded",
        timestamp="",
        source="test",
        payload={
            "operation": operation,
            "branchId": branch_id,
            "fromEventId": from_event_id,
            "replacedTurnIds": [],
        },
        parent_event_id=from_event_id,
        visible_in_model=False,
        projection_kind="session_branch_rebase",
    )


def _main_fixture() -> list[TurnJournalEvent]:
    return [
        _event("event-u1", "turn-1", 1, EVENT_USER_MESSAGE, payload={"content": "原始需求"}),
        _event("event-a1", "turn-1", 2, EVENT_ASSISTANT_MESSAGE, payload={"content": "原始回答"}),
        _event("event-u2", "turn-2", 3, EVENT_USER_MESSAGE, payload={"content": "后续追问"}),
        _event("event-a2", "turn-2", 4, EVENT_ASSISTANT_MESSAGE, payload={"content": "后续回答"}),
    ]


def _edit_branch_fixture() -> list[TurnJournalEvent]:
    return [
        *_main_fixture(),
        _rebase("event-rebase-1", 5, "event-a1", operation="edit"),
        _event("event-u2b", "turn-3", 6, EVENT_USER_MESSAGE, payload={"content": "编辑后的需求"}),
        _event("event-a2b", "turn-3", 7, EVENT_ASSISTANT_MESSAGE, payload={"content": "新回答"}),
    ]


def _regenerate_branch_fixture() -> list[TurnJournalEvent]:
    return [
        *_main_fixture(),
        _rebase("event-rebase-1", 5, "event-a1", operation="regenerate", branch_id="branch-regen"),
        _event("event-u2b", "turn-3", 6, EVENT_USER_MESSAGE, payload={"content": "后续追问"}),
        _event("event-a2b", "turn-3", 7, EVENT_ASSISTANT_MESSAGE, payload={"content": "重答"}),
    ]


def _double_regenerate_fixture() -> list[TurnJournalEvent]:
    return [
        *_main_fixture(),
        _rebase(
            "event-rebase-1",
            5,
            "event-a1",
            operation="regenerate",
            branch_id="branch-regen-1",
            turn_id="turn-3",
        ),
        _event("event-u2b", "turn-3", 6, EVENT_USER_MESSAGE, payload={"content": "后续追问"}),
        _event("event-a2b", "turn-3", 7, EVENT_ASSISTANT_MESSAGE, payload={"content": "重答-1"}),
        _rebase(
            "event-rebase-2",
            8,
            "event-a1",
            operation="regenerate",
            branch_id="branch-regen-2",
            turn_id="turn-4",
        ),
        _event("event-u2c", "turn-4", 9, EVENT_USER_MESSAGE, payload={"content": "后续追问"}),
        _event("event-a2c", "turn-4", 10, EVENT_ASSISTANT_MESSAGE, payload={"content": "重答-2"}),
    ]


def test_branch_view_marks_active_path_and_leaf():
    events = _main_fixture()

    view = analyze_conversation_branches(events)

    assert view.active_node_ids == ("event-u1", "event-a1", "event-u2", "event-a2")
    assert view.active_leaf_id == "event-a2"
    assert view.active_branch_id == "main"
    assert view.nodes["event-a2"].parent_node_id == "event-u2"
    assert view.nodes["event-u1"].parent_node_id == ""
    assert view.root_node_ids == ("event-u1",)
    assert all(node.active for node in view.nodes.values())


def test_edit_branch_creates_user_message_siblings():
    events = _edit_branch_fixture()

    view = analyze_conversation_branches(events)

    assert view.active_leaf_id == "event-a2b"
    assert view.active_branch_id == "branch-1"
    assert view.nodes["event-u2"].active is False
    assert view.nodes["event-u2b"].active is True
    assert sibling_node_ids(view, "event-u2b") == ("event-u2", "event-u2b")
    assert view.nodes["event-u2"].child_node_ids == ("event-a2",)
    assert view.nodes["event-u2b"].child_node_ids == ("event-a2b",)
    assert sibling_node_ids(view, "event-a2") == ("event-a2",)
    assert sibling_node_ids(view, "event-a2b") == ("event-a2b",)
    assert view.nodes["event-a2b"].parent_node_id == "event-u2b"


def test_regenerate_alias_groups_assistant_siblings_under_one_user_node():
    events = _regenerate_branch_fixture()

    view = analyze_conversation_branches(events)

    assert view.node_id_by_event["event-u2b"] == "event-u2"
    assert view.active_node_ids == ("event-u1", "event-a1", "event-u2", "event-a2b")
    assert view.active_leaf_id == "event-a2b"
    assert view.active_branch_id == "branch-regen"
    assert sibling_node_ids(view, "event-a2b") == ("event-a2", "event-a2b")
    assert sibling_node_ids(view, "event-a2") == ("event-a2", "event-a2b")
    assert view.nodes["event-a2"].active is False
    assert view.nodes["event-a2b"].active is True
    assert view.default_leaf_ids["event-u2"] == "event-a2b"
    assert view.default_leaf_ids["event-a2"] == "event-a2"


def test_double_regenerate_collapses_alias_chain_into_one_user_node():
    events = _double_regenerate_fixture()

    view = analyze_conversation_branches(events)
    messages, active_leaf_id, active_branch_id = visible_messages_with_branch_info(events)

    assert view.node_id_by_event["event-u2b"] == "event-u2"
    assert view.node_id_by_event["event-u2c"] == "event-u2"
    assert view.active_node_ids == ("event-u1", "event-a1", "event-u2", "event-a2c")
    assert active_leaf_id == "event-a2c"
    assert active_branch_id == "branch-regen-2"
    assert sibling_node_ids(view, "event-a2c") == ("event-a2", "event-a2b", "event-a2c")

    user_node_id = [message["nodeId"] for message in messages if message["role"] == "user"][-1]
    assert user_node_id == "event-u2"
    assert resolve_active_user_node_id(view, user_node_id) == user_node_id
    assert resolve_active_user_node_id(view, "event-u2b") == "event-u2"
    assert resolve_active_user_node_id(view, "event-a2c") == "event-u2"


def test_head_select_switches_active_path_back_to_superseded_branch():
    events = [
        *_regenerate_branch_fixture(),
        _rebase("event-head-1", 8, "event-a2", operation="head_select", turn_id="turn-2"),
    ]

    view = analyze_conversation_branches(events)

    assert view.active_node_ids == ("event-u1", "event-a1", "event-u2", "event-a2")
    assert view.active_leaf_id == "event-a2"
    assert view.active_branch_id == "main"
    assert view.nodes["event-a2b"].active is False
    assert [event.event_id for event in fold_active_events(events)] == [
        "event-u1",
        "event-a1",
        "event-u2",
        "event-a2",
    ]


def test_resolve_head_target_prefers_branch_default_leaf_and_reports_active():
    events = _regenerate_branch_fixture()
    view = analyze_conversation_branches(events)

    event_id, already_active = resolve_head_target(view, "event-u2")
    assert event_id == "event-a2b"
    assert already_active is True

    back_events = [
        *events,
        _rebase("event-head-1", 8, "event-a2", operation="head_select", turn_id="turn-2"),
    ]
    back_view = analyze_conversation_branches(back_events)
    assert resolve_head_target(back_view, "event-u2") == ("event-a2b", False)
    assert resolve_head_target(back_view, "event-a2") == ("event-a2", True)
    assert resolve_head_target(back_view, "event-missing") == ("", False)


def test_resolve_active_user_node_maps_assistant_and_rejects_off_path():
    events = _regenerate_branch_fixture()
    view = analyze_conversation_branches(events)

    assert resolve_active_user_node_id(view, "event-a2b") == "event-u2"
    assert resolve_active_user_node_id(view, "event-u2b") == "event-u2"
    assert resolve_active_user_node_id(view, "event-a2") == ""
    assert resolve_active_user_node_id(view, "event-missing") == ""


@pytest.mark.parametrize(
    "guidance_kinds",
    [("user_guidance",), ("user_interrupt_guidance",), ("user_guidance", "user_interrupt_guidance")],
)
def test_resolve_active_user_node_skips_same_turn_guidance(guidance_kinds):
    events = [
        _event("event-original", "turn-guided", 1, EVENT_USER_MESSAGE, payload={"content": "original request"}),
        *[
            _event(
                f"event-guide-{index}",
                "turn-guided",
                index + 2,
                EVENT_USER_MESSAGE,
                payload={"content": "guidance", "metadata": {"kind": kind}},
            )
            for index, kind in enumerate(guidance_kinds)
        ],
        _event("event-answer", "turn-guided", len(guidance_kinds) + 2, EVENT_ASSISTANT_MESSAGE, payload={"content": "answer"}),
    ]
    view = analyze_conversation_branches(events)

    assert resolve_active_user_node_id(view, "event-answer") == "event-original"
    for index in range(len(guidance_kinds)):
        guide_id = f"event-guide-{index}"
        assert resolve_active_user_node_id(view, guide_id) == "event-original"
        assert view.nodes[guide_id].role == "user"
    assert view.nodes["event-answer"].parent_node_id == f"event-guide-{len(guidance_kinds) - 1}"
    assert view.active_node_ids == tuple(event.event_id for event in events)
    messages, _leaf, _branch = visible_messages_with_branch_info(events)
    user_messages = [message for message in messages if message["role"] == "user"]
    assert user_messages[0]["content"] == "original request"
    assert [message["metadata"]["kind"] for message in user_messages[1:]] == list(guidance_kinds)


def test_branch_node_keeps_legacy_positional_constructor():
    node = BranchNode("user", "user", "", (), "main", "turn-1", "user", 1, True)
    assert node.message_kind == ""


@pytest.mark.parametrize("select_old_branch", [False, True])
def test_guidance_request_resolution_keeps_active_branch_boundary(select_old_branch):
    events = [
        _event("event-u0", "turn-0", 1, EVENT_USER_MESSAGE, payload={"content": "previous request"}),
        _event("event-a0", "turn-0", 2, EVENT_ASSISTANT_MESSAGE, payload={"content": "previous answer"}),
        _event("event-u1", "turn-1", 3, EVENT_USER_MESSAGE, payload={"content": "original request"}),
        _event("event-g1", "turn-1", 4, EVENT_USER_MESSAGE, payload={"content": "safe guide", "metadata": {"kind": "user_guidance"}}),
        _event("event-a1", "turn-1", 5, EVENT_ASSISTANT_MESSAGE, payload={"content": "old answer"}),
        _rebase("event-edit", 6, "event-a0", operation="edit", turn_id="turn-2"),
        _event("event-u2", "turn-2", 7, EVENT_USER_MESSAGE, payload={"content": "edited request"}),
        _event("event-g2", "turn-2", 8, EVENT_USER_MESSAGE, payload={"content": "interrupt guide", "metadata": {"kind": "user_interrupt_guidance"}}),
        _event("event-a2", "turn-2", 9, EVENT_ASSISTANT_MESSAGE, payload={"content": "new answer"}),
    ]
    if select_old_branch:
        events.append(_rebase("event-select", 10, "event-a1", operation="head_select", turn_id="turn-1"))
    view = analyze_conversation_branches(events)
    active_index, inactive_index = (1, 2) if select_old_branch else (2, 1)

    for kind in ("u", "g", "a"):
        assert resolve_active_user_node_id(view, f"event-{kind}{active_index}") == f"event-u{active_index}"
        assert resolve_active_user_node_id(view, f"event-{kind}{inactive_index}") == ""
    assert resolve_active_user_node_id(view, "event-a0") == "event-u0"


def test_visible_messages_carry_branch_metadata():
    events = _regenerate_branch_fixture()

    messages, active_leaf_id, active_branch_id = visible_messages_with_branch_info(events)

    assert active_leaf_id == "event-a2b"
    assert active_branch_id == "branch-regen"
    by_node = {message.get("nodeId"): message for message in messages}
    assert set(by_node) == {"event-u1", "event-a1", "event-u2", "event-a2b"}
    user_branch = by_node["event-u2"]["branch"]
    assert user_branch["siblingCount"] == 1
    assert user_branch["siblingIndex"] == 1
    assistant_branch = by_node["event-a2b"]["branch"]
    assert assistant_branch["branchId"] == "branch-regen"
    assert assistant_branch["parentNodeId"] == "event-u2"
    assert assistant_branch["siblingCount"] == 2
    assert assistant_branch["siblingIndex"] == 2
    assert assistant_branch["siblingNodeIds"] == ["event-a2", "event-a2b"]
    assert assistant_branch["active"] is True


def test_visible_messages_without_rebase_keep_single_siblings():
    events = _main_fixture()

    messages, active_leaf_id, _branch_id = visible_messages_with_branch_info(events)

    assert active_leaf_id == "event-a2"
    assert [message.get("nodeId") for message in messages] == [
        "event-u1",
        "event-a1",
        "event-u2",
        "event-a2",
    ]
    assert all(message["branch"]["siblingCount"] == 1 for message in messages)


@pytest.mark.parametrize("events", [
    [],
    _main_fixture(),
    _edit_branch_fixture(),
    _regenerate_branch_fixture(),
    _double_regenerate_fixture(),
    [*_main_fixture(), _rebase("pick", 5, "event-a1", operation="head_select")],
    [*_main_fixture(), _rebase("unknown", 5, "bad", operation="future")],
    [*_main_fixture(), _event("", "t", 5, EVENT_USER_MESSAGE, payload={"content": "missing id"})],
    [*_main_fixture(), _event("event-a1", "t", 5, EVENT_USER_MESSAGE, payload={"content": "duplicate"})],
    [
        _event("start", "a", 1, "turn_started"),
        _event("pending", "a", 2, "assistant_partial", payload={"content": "still running"}),
        _event("hidden", "b", 3, "tool_call_started"),
        _event("next", "b", 4, EVENT_USER_MESSAGE, payload={"content": "question"}),
    ],
])
def test_visible_messages_match_full_branch_view(events):
    view = analyze_conversation_branches(events)
    expected = stamp_branch_metadata(model_visible_messages_from_events(events), view)
    assert visible_messages_with_branch_info(iter(events)) == (expected, view.active_leaf_id, view.active_branch_id)


def test_linear_history_replays_once_without_building_branch_nodes(monkeypatch):
    from core.chat import turn_journal

    replay = turn_journal._model_visible_messages_from_events
    calls = []

    def count_replay(events, **kwargs):
        calls.append(len(events))
        return replay(events, **kwargs)

    monkeypatch.setattr(turn_journal, "_model_visible_messages_from_events", count_replay)
    monkeypatch.setattr(conversation_branches, "BranchNode", lambda **kw: pytest.fail("unexpected branch graph"))
    messages, leaf, branch = visible_messages_with_branch_info(_main_fixture())
    assert calls == [4]
    assert (leaf, branch) == ("event-a2", "main")
    assert [m["branch"]["parentNodeId"] for m in messages] == ["", "event-u1", "event-a1", "event-u2"]


def test_branch_view_tolerates_empty_and_unknown_events():
    assert analyze_conversation_branches([]).active_leaf_id == ""

    events = [*_main_fixture(), _rebase("event-head-1", 5, "event-missing", operation="head_select")]

    view = analyze_conversation_branches(events)

    assert view.active_leaf_id == "event-a2"


def test_long_linear_session_does_not_overflow_recursion():
    import sys
    import threading

    events = list(_main_fixture())
    sequence = 5
    for index in range(800):
        events.append(_event(f"event-u{index+3}", f"turn-{index+3}", sequence, EVENT_USER_MESSAGE, payload={"content": f"问题{index}"}))
        sequence += 1
        events.append(_event(f"event-a{index+3}", f"turn-{index+3}", sequence, EVENT_ASSISTANT_MESSAGE, payload={"content": f"回答{index}"}))
        sequence += 1

    previous_limit = sys.getrecursionlimit()
    holder: dict = {}

    def run() -> None:
        # Long-lived assistant sessions chain past the interpreter default
        # recursion limit; the recursive default_leaf walk raised
        # RecursionError there and failed the whole turn projection.
        sys.setrecursionlimit(1000)
        try:
            holder["view"] = analyze_conversation_branches(events)
            holder["messages"], holder["leaf"], _ = visible_messages_with_branch_info(events)
        finally:
            sys.setrecursionlimit(previous_limit)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()

    assert holder["leaf"] == f"event-a{800 + 2}"
    assert holder["view"].active_leaf_id == holder["leaf"]
    assert len(holder["messages"]) == 1604
