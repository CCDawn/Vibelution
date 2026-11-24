# -*- coding: utf-8 -*-
"""连续运行期间上一代摘要的检查点覆盖回归。

turn_compression 在 compress() 返回之后才把「[上下文保留合同]」单行合同头拼到
检查点 payload 的摘要上；live 会话里 token_manager 写回的摘要 notice
（SystemMessage，「历史摘要:」正文）从不带头。于是检查点覆盖的精确匹配必须把
payload 开头的产品合同头剥掉再比较，否则上一代检查点覆盖的事件在连续运行里
永远不被下一代覆盖，旧事件残留回放、旧摘要被重复计入。
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, SystemMessage

from core.chat.conversation_ledger import (
    EVENT_ASSISTANT_MESSAGE,
    EVENT_USER_MESSAGE,
    append_conversation_event,
    conversation_model_messages_from_events,
    load_conversation_events,
)
from core.chat.context_compression_ledger import (
    append_context_compression_checkpoint,
    _projects_to_summary_input,
    _strip_retention_contract_summary_header,
)
from core.infrastructure import developer_sandbox
from core.infrastructure.runtime_input import build_chat_user_message, build_runtime_notice_message
from core.orchestration.turn_compression import (
    apply_retention_contract_summary,
    build_retention_contract_summary_header,
)


@pytest.fixture(autouse=True)
def isolate_developer_sandbox(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    config_path.write_text("[launcher]\ncontrol_port = 8765\n", encoding="utf-8")
    monkeypatch.setattr(developer_sandbox, "CONFIG_PATH", config_path)
    monkeypatch.setattr(developer_sandbox, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(developer_sandbox, "resolve_workspace_home", lambda *args, **kwargs: tmp_path / "workspace")
    status = developer_sandbox.get_developer_mode_status(config_path=config_path, project_root=tmp_path)
    developer_sandbox.update_developer_mode_status(
        False,
        base_hash=status["configHash"],
        config_path=config_path,
        project_root=tmp_path,
    )


def _product_header(session_id: str, generation: int) -> str:
    """用 turn_compression 的真实构建器拼产品合同头，不手写字面量。"""

    return build_retention_contract_summary_header(
        retention_contract={"sessionId": session_id},
        iteration=generation * 3,
        compression_generation=generation,
        before_tokens=9000 + generation,
        after_tokens=2000 + generation,
        context_input_hard_limit=100000,
        pairing={},
    )


def _product_summary(session_id: str, generation: int, raw_summary: str) -> str:
    """按 turn_compression.py 发布检查点的真实形态拼带头摘要 payload。"""

    return apply_retention_contract_summary(raw_summary, _product_header(session_id, generation))


def _summary_notice(raw_summary: str) -> SystemMessage:
    """token_manager 写回 live 会话的摘要 notice：不带头。"""

    return build_runtime_notice_message(f"历史摘要:\n{raw_summary}")


def _projected_messages(events):
    from core.chat.conversation_ledger import fold_active_events
    from core.chat.turn_journal import model_messages_from_events

    return model_messages_from_events(fold_active_events(events))


def _live_source_messages(projected):
    """按 test_conversation_ledger 的同一约定，把投影消息转回 live 消息对象。"""

    messages = []
    for message in projected:
        role = str(message.get("role") or "")
        if role == "user":
            messages.append(build_chat_user_message(str(message.get("content") or "")))
        elif role == "assistant":
            messages.append(AIMessage(content=str(message.get("content") or "")))
    return messages


def _run_two_generation_chain(tmp_path, session_id: str, *, headered_first_payload: bool) -> dict:
    """两代连续压缩链：返回第 1/2 代检查点与关键事件 id。

    第 1 代检查点 payload 可带头/不带头（对照 (c)）；live 里写回的摘要 notice
    始终不带头（产品事实）。第 2 代摘要输入包含第 1 代 notice（旧摘要并入新摘要，
    只计一次），发布后必须覆盖第 1 代检查点事件。
    """

    raw1 = "GEN1-RAW-SUMMARY 一代摘要正文（唯一标记 GEN1-MARKER）"
    raw2 = f"{raw1}\nGEN2-RAW-SUMMARY 二代补充正文"

    # 第 0 代历史：进入第 1 代摘要的普通对话事件。
    seed_user = append_conversation_event(
        tmp_path, session_id, "turn-gen0", EVENT_USER_MESSAGE,
        status="recorded", payload={"content": "SEED-REQUEST 最早的用户请求"},
    )
    seed_ai = append_conversation_event(
        tmp_path, session_id, "turn-gen0", EVENT_ASSISTANT_MESSAGE,
        status="completed", payload={"content": "SEED-ANSWER 最早的助手回答"},
    )

    # 第 1 代压缩：live 源 = 历史投影消息；摘要输入 = 全部；写回 notice(raw1)。
    live1 = _live_source_messages(_projected_messages(load_conversation_events(tmp_path, session_id)))
    payload_summary1 = (
        _product_summary(session_id, 1, raw1) if headered_first_payload else raw1
    )
    checkpoint1 = append_context_compression_checkpoint(
        tmp_path, session_id,
        turn_id="turn-gen1-compress", current_turn_id="turn-gen1-compress",
        summary=payload_summary1,
        level="standard", reason="context_pressure",
        before_tokens=9001, after_tokens=2001, iteration=3,
        summarized_messages=live1,
        source_messages=live1, retained_messages=[_summary_notice(raw1)],
    )
    assert checkpoint1 is not None
    assert {seed_user.event_id, seed_ai.event_id} <= set(checkpoint1.payload["coveredEventIds"])

    # 第 1 代 payload 带头与否的产品事实：带头 payload 里必有合同头，live notice 永不带头。
    if headered_first_payload:
        assert "[上下文保留合同]" in str(checkpoint1.payload.get("summary") or "")
    assert "[上下文保留合同]" not in _summary_notice(raw1).content

    # 连续运行（不重启）：第 2 代新事件追加，live = notice(raw1) + 新投影消息。
    turn2_user = append_conversation_event(
        tmp_path, session_id, "turn-gen2", EVENT_USER_MESSAGE,
        status="recorded", payload={"content": "TURN2-REQUEST 第二代新请求"},
    )
    turn2_ai = append_conversation_event(
        tmp_path, session_id, "turn-gen2", EVENT_ASSISTANT_MESSAGE,
        status="completed", payload={"content": "TURN2-ANSWER 第二代新回答"},
    )
    projected2 = _projected_messages(load_conversation_events(tmp_path, session_id))
    gen1_projection = [
        message for message in projected2
        if message.get("metadata", {}).get("eventId") == checkpoint1.event_id
    ]
    assert len(gen1_projection) == 1
    live2 = [_summary_notice(raw1)] + _live_source_messages(
        [message for message in projected2 if message.get("metadata", {}).get("eventId") != checkpoint1.event_id]
    )
    # 第 2 代摘要输入：第 1 代 notice + 新一代消息；旧摘要只进入这一个载体。
    summarized2 = [_summary_notice(raw1)] + _live_source_messages(
        [message for message in projected2 if message.get("metadata", {}).get("eventId") != checkpoint1.event_id]
    )

    checkpoint2 = append_context_compression_checkpoint(
        tmp_path, session_id,
        turn_id="turn-gen2-compress", current_turn_id="turn-gen2-compress",
        summary=_product_summary(session_id, 2, raw2),
        level="standard", reason="context_pressure",
        before_tokens=9002, after_tokens=2002, iteration=6,
        summarized_messages=summarized2,
        source_messages=live2, retained_messages=[_summary_notice(raw2)],
    )
    assert checkpoint2 is not None
    return {
        "checkpoint1": checkpoint1,
        "checkpoint2": checkpoint2,
        "raw1": raw1,
        "raw2": raw2,
        "turn2_ids": {turn2_user.event_id, turn2_ai.event_id},
    }


def test_consecutive_generation_checkpoint_covers_previous_summary_notice(tmp_path):
    """(a) 两代连续运行：第 2 代检查点必须覆盖第 1 代检查点事件。

    第 1 代 payload 带头、live notice 不带头；修复前精确匹配永远失配，
    第 1 代检查点事件不被覆盖，回放里永久残留。
    """

    session_id = "session-summary-notice-chain"
    chain = _run_two_generation_chain(tmp_path, session_id, headered_first_payload=True)
    checkpoint1, checkpoint2 = chain["checkpoint1"], chain["checkpoint2"]

    covered2 = set(checkpoint2.payload["coveredEventIds"])
    assert checkpoint1.event_id in covered2
    assert chain["turn2_ids"] <= covered2

    # 回放：第 1 代检查点事件被折叠，不再作为独立事件保留。
    events = load_conversation_events(tmp_path, session_id)
    replayed_ids = {event.event_id for event in events if event.event_type == "compaction_checkpoint"}
    messages = conversation_model_messages_from_events(events)
    checkpoint_messages = [
        message for message in messages
        if message.get("metadata", {}).get("kind") == "compaction_checkpoint"
    ]
    assert [message["metadata"]["eventId"] for message in checkpoint_messages] == [checkpoint2.event_id]
    contents = "\n".join(str(message.get("content") or "") for message in messages)
    # 第 2 代摘要可见；第 0 代与第 2 代的源事件已被折叠。
    assert "GEN2-RAW-SUMMARY" in contents
    assert "SEED-REQUEST" not in contents
    assert "TURN2-REQUEST" not in contents
    # 第 1 代检查点事件不再出现在覆盖后的回放事件里。
    from core.chat.context_compression_ledger import apply_context_compression_checkpoints

    applied = apply_context_compression_checkpoints(events)
    assert checkpoint1.event_id not in {event.event_id for event in applied}
    assert checkpoint2.event_id in {event.event_id for event in applied}
    assert replayed_ids == {checkpoint1.event_id, checkpoint2.event_id}


def test_previous_summary_is_counted_once_across_generations(tmp_path):
    """(b) 旧摘要只计一次：第 2 代摘要输入里第 1 代不再重复成为独立载体。

    修复前第 1 代检查点事件永不被覆盖：回放里第 1 代摘要作为独立消息残留，
    同时第 2 代 payload 又包含同一正文（重复计入）。修复后回放里
    GEN1-MARKER 正文恰好出现一次（只在第 2 代摘要内），且摘要消息只有一条。
    """

    session_id = "session-summary-counted-once"
    chain = _run_two_generation_chain(tmp_path, session_id, headered_first_payload=True)

    messages = conversation_model_messages_from_events(load_conversation_events(tmp_path, session_id))
    all_contents = "\n".join(str(message.get("content") or "") for message in messages)
    assert all_contents.count("GEN1-MARKER") == 1
    summary_messages = [
        message for message in messages
        if message.get("metadata", {}).get("kind") == "compaction_checkpoint"
    ]
    assert len(summary_messages) == 1
    # 第 1 代摘要正文只通过第 2 代摘要这一条载体到达模型。
    assert "GEN1-RAW-SUMMARY" in str(summary_messages[0].get("content") or "")
    assert chain["checkpoint1"].event_id in set(chain["checkpoint2"].payload["coveredEventIds"])


def test_headered_and_headerless_payloads_cover_identically(tmp_path):
    """(c) 带头与不带头两种第 1 代投影得到相同的覆盖结果。"""

    raw1 = "GEN1-RAW-SUMMARY 对照摘要正文"
    raw2 = f"{raw1}\nGEN2-RAW-SUMMARY 对照二代正文"
    covered = {}
    checkpoint_ids = {}
    notice_match = {}
    for label, headered in (("headered", True), ("headerless", False)):
        session_id = f"session-payload-{label}"
        append_conversation_event(
            tmp_path, session_id, "turn-gen0", EVENT_USER_MESSAGE,
            status="recorded", payload={"content": "SEED-REQUEST 对照请求"},
        )
        checkpoint1 = append_context_compression_checkpoint(
            tmp_path, session_id,
            turn_id="turn-gen1-compress", current_turn_id="turn-gen1-compress",
            summary=_product_summary(session_id, 1, raw1) if headered else raw1,
            level="standard", reason="context_pressure",
            before_tokens=9001, after_tokens=2001, iteration=3,
            summarized_messages=_live_source_messages(
                _projected_messages(load_conversation_events(tmp_path, session_id))
            ),
            source_messages=_live_source_messages(
                _projected_messages(load_conversation_events(tmp_path, session_id))
            ),
            retained_messages=[_summary_notice(raw1)],
        )
        assert checkpoint1 is not None
        checkpoint2 = append_context_compression_checkpoint(
            tmp_path, session_id,
            turn_id="turn-gen2-compress", current_turn_id="turn-gen2-compress",
            summary=_product_summary(session_id, 2, raw2),
            level="standard", reason="context_pressure",
            before_tokens=9002, after_tokens=2002, iteration=6,
            summarized_messages=[_summary_notice(raw1)],
            source_messages=[_summary_notice(raw1)],
            retained_messages=[_summary_notice(raw2)],
        )
        assert checkpoint2 is not None
        covered[label] = set(checkpoint2.payload["coveredEventIds"])
        checkpoint_ids[label] = checkpoint1.event_id
        assert checkpoint1.event_id in covered[label]
        projected = _projected_messages(load_conversation_events(tmp_path, session_id))
        gen1_projection = [
            message for message in projected
            if message.get("metadata", {}).get("eventId") == checkpoint1.event_id
        ]
        assert len(gen1_projection) == 1
        notice_match[label] = _projects_to_summary_input(
            gen1_projection[0], _summary_notice(raw1), exact_content=True,
        )
    # 两种投影形态覆盖结果一致：都只覆盖各自的第 1 代检查点事件，且 notice 精确匹配双双成立。
    assert covered["headered"] == {checkpoint_ids["headered"]}
    assert covered["headerless"] == {checkpoint_ids["headerless"]}
    assert notice_match["headered"] is True
    assert notice_match["headerless"] is True


def test_non_product_header_prefix_is_not_stripped(tmp_path):
    """(d) 只剥产品自己拼的那一种合同头，任意以相同文字开头的文本不剥。"""

    raw = "正文一句（非产品头）"
    real_header = _product_header("session-non-product", 1)
    # 产品头：完整结构尾，剥到正文。
    assert _strip_retention_contract_summary_header(f"{real_header}\n{raw}") == raw
    # 整条只有头（apply_retention_contract_summary 空摘要分支）。
    assert _strip_retention_contract_summary_header(real_header) == ""
    # 不带头原样返回。
    assert _strip_retention_contract_summary_header(raw) == raw
    assert _strip_retention_contract_summary_header("") == ""

    # 伪头：以合同头起始标记开头但缺产品结构尾的文本不剥。
    pseudo_cases = [
        "[上下文保留合同] 只有起始标记的普通正文",
        f"{real_header} | 多出来的尾巴\n{raw}",
        "[上下文保留合同] scope=x | compressionGeneration=abc | iteration=3"
        " | unresolvedToolCallIds=none | budget: before=1 after=1 hardLimit=2\n" + raw,
        real_header.replace(" | budget: before=9001 after=2001 hardLimit=100000", "") + f"\n{raw}",
        f"前置文字 {real_header}\n{raw}",
    ]
    for pseudo in pseudo_cases:
        assert _strip_retention_contract_summary_header(pseudo) == pseudo

    # 行为级：伪头 payload 与其 notice 载体按原样匹配（不因误剥而失配/误配）。
    pseudo_payload = pseudo_cases[3]  # 缺 budget 尾的伪头 + \n + 正文
    bare_body = pseudo_cases[3].split("\n", 1)[1]
    projected_pseudo = {
        "role": "assistant",
        "content": pseudo_payload,
        "metadata": {
            "kind": "compaction_checkpoint",
            "turnId": "turn-x",
            "eventId": "evt-pseudo",
        },
    }
    # 误剥会让 notice(bare_body) 命中；正确行为是不剥 → 以带头文本建形态，此处失配。
    assert _projects_to_summary_input(
        projected_pseudo, _summary_notice(bare_body), exact_content=True,
    ) is False
    # payload 原样（未剥）与其自身载体仍然匹配。
    assert _projects_to_summary_input(
        projected_pseudo, _summary_notice(pseudo_payload), exact_content=True,
    ) is True


def test_restart_recovery_provenance_matching_unchanged(tmp_path):
    """(e) 重启恢复路径：带 provenance 的摘要消息按 eventId 匹配，不比内容。"""

    session_id = "session-restart-provenance"
    raw = "GEN1-RAW-SUMMARY 重启恢复正文"
    checkpoint1 = append_context_compression_checkpoint(
        tmp_path, session_id,
        turn_id="turn-gen1-compress", current_turn_id="turn-gen1-compress",
        summary=_product_summary(session_id, 1, raw),
        level="standard", reason="context_pressure",
        before_tokens=9001, after_tokens=2001, iteration=3,
    )
    assert checkpoint1 is not None
    projected = _projected_messages(load_conversation_events(tmp_path, session_id))
    gen1_projection = [
        message for message in projected
        if message.get("metadata", {}).get("eventId") == checkpoint1.event_id
    ]
    assert len(gen1_projection) == 1

    def _restored_candidate(event_id: str, content: str) -> SystemMessage:
        return SystemMessage(
            content=content,
            additional_kwargs={
                "vibelution_compaction_checkpoint": {
                    "kind": "compaction_checkpoint",
                    "eventId": event_id,
                    "turnId": checkpoint1.turn_id,
                }
            },
        )

    # 恢复路径按 provenance eventId 命中，内容差异（含剥头语义）不影响结果。
    assert _projects_to_summary_input(
        gen1_projection[0],
        _restored_candidate(checkpoint1.event_id, "恢复后的任意投影文本"),
        exact_content=True,
    ) is True
    assert _projects_to_summary_input(
        gen1_projection[0],
        _restored_candidate(checkpoint1.event_id, raw),
        exact_content=True,
    ) is True
    # 指向其它事件的 provenance 不命中。
    assert _projects_to_summary_input(
        gen1_projection[0],
        _restored_candidate("evt-other", raw),
        exact_content=True,
    ) is False
    # 无 provenance 且内容失配的普通 system 消息不命中。
    assert _projects_to_summary_input(
        gen1_projection[0], SystemMessage(content="普通系统消息"), exact_content=True,
    ) is False
