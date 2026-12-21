from pathlib import Path

import pytest

from core.prompt_manager.core_prompt_sources import (
    PERSONAL_ASSISTANT_CORE_PROMPT_PROFILE,
    load_core_prompt_bundle,
)


@pytest.mark.parametrize("profile", ["", PERSONAL_ASSISTANT_CORE_PROMPT_PROFILE])
def test_private_knowledge_guidance_reaches_chat_and_assistant(profile):
    bundle = load_core_prompt_bundle(Path(__file__).resolve().parents[1], profile=profile)
    common = next(source["content"] for source in bundle["sources"] if source["name"] == "COMMON")
    assert common in bundle["content"]
    for tool in (
        "write_agent_private_knowledge_tool",
        "search_agent_private_memory_tool",
        "read_knowledge_item_tool",
    ):
        assert tool in common
    assert "跨会话" in common and "主动查重" in common
    assert "情景记忆" in common and "临时信息" in common
    assert "禁止留存" in common and "成功回执" in common
