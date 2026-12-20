"""Team-configuration guidance reaches the live personal-assistant prompt."""

from __future__ import annotations

import pytest

from core.agent_plugins import runtime_extensions
from core.assistant_runtime import patrol
from core.infrastructure import native_runtime
from core.web.services import agent_directory_service as directory
from core.web.services import personal_assistant_service as personal
from tests.test_personal_assistant_dialogue_access import dialogue_service
from tests.test_personal_assistant_service import finance_env, personal_env


@pytest.mark.parametrize("launcher", [False, True])
def test_team_configuration_guidance_is_injected_each_turn_without_rewriting_profile(
    personal_env, dialogue_service, monkeypatch, launcher
):
    row = personal.create_personal_assistant()["assistant"]
    current = directory.get_agent(row["agentId"])["taskProfile"]
    assert personal.TEAM_CONFIGURATION_GUIDANCE not in current["responsibilities"]
    directory.update_agent_instance(
        row["agentId"],
        task_profile={
            **current,
            "responsibilities": "用户自定义职责，保持不变",
        },
    )
    saved = directory.get_agent(row["agentId"])["taskProfile"]
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: launcher)
    monkeypatch.setattr(patrol, "owner", lambda: None)

    for run_id in ("existing-assistant-turn", "next-assistant-turn"):
        segments = runtime_extensions.build_agent_plugin_prompt_segments(
            row["agentId"],
            session_id=row["directSessionId"],
            run_id=run_id,
        )
        block = next(
            segment["block"]
            for segment in segments
            if segment["key"] == "personal_assistant_dialogue"
        )
        assert personal.TEAM_CONFIGURATION_GUIDANCE in block

    for clause in (
        "空库首提",
        "提案与审批分人",
        "逐项写明对照定义、基线方向、样本/数量/顺序、原协议窗口阈值、来源位置与退化限制",
        "缺证标待核验，不替换基线",
        "验收失败不自动停止，无明确依据时各项独立报告",
        "逐人读职责全文交叉核对，冲突须披露，未获授权不擅改成员",
        "保存后回读全文",
    ):
        assert clause in block
    if not launcher:
        assert len(block) < 1750

    assert directory.get_agent(row["agentId"])["taskProfile"] == saved
    assert saved["responsibilities"] == "用户自定义职责，保持不变"
    assert personal.TEAM_CONFIGURATION_GUIDANCE not in personal.TASK["responsibilities"]


def test_team_configuration_guidance_is_not_injected_for_ordinary_agent(
    personal_env, dialogue_service, monkeypatch
):
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr(patrol, "owner", lambda: None)

    segments = runtime_extensions.build_agent_plugin_prompt_segments(
        personal_env["owner"], session_id="finance-owner-test"
    )

    assert all(
        personal.TEAM_CONFIGURATION_GUIDANCE not in segment.get("block", "")
        for segment in segments
    )
