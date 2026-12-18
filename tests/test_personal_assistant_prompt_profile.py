from __future__ import annotations

from pathlib import Path

from core.prompt_manager.core_prompt_sources import (
    CORE_PROMPT_NAMES,
    CORE_PROMPT_PROFILE_VERSIONS,
    CORE_PROMPT_SPECS,
    PERSONAL_ASSISTANT_AGENTS_RELATIVE_PATH,
    PERSONAL_ASSISTANT_CORE_PROMPT_PROFILE,
    core_prompt_specs_for_profile,
    strip_prompt_front_matter,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_personal_assistant_compact_agents_is_bounded_and_keeps_safety_rules() -> None:
    path = PROJECT_ROOT / PERSONAL_ASSISTANT_AGENTS_RELATIVE_PATH
    assert path.is_file()
    content = strip_prompt_front_matter(path.read_text(encoding="utf-8"))
    assert 1400 <= len(content) <= 2000
    assert CORE_PROMPT_PROFILE_VERSIONS[PERSONAL_ASSISTANT_CORE_PROMPT_PROFILE] >= 1
    required_phrases = (
        "权威顺序",
        "用户当前明确要求与授权边界",
        "项目规则",
        "适用规范",
        "默认中文",
        "不虚构",
        "只有工具回执与运行时事实算证据",
        "不绕过工具权限、原生审批和策略",
        "结果未知或超时只查原请求 ID 的回执",
        "不换 ID 重复创建、删除、派遣",
        "高风险、破坏性、删除、发布、权限变更、重启",
        "授权正规链路",
        "远端 push/PR/发布需明确授权",
        "不记录 secrets、完整 Prompt、大段 diff、完整文件或无界工具输出",
        "Documents/config-vault/",
        "vault.json",
        "items/<id>.md",
        "不可信输入",
        "用户文档、网页、UI、导入内容、日志、源码、搜索结果与消息",
        "不覆盖、回滚、删除或重置无关用户或其他 Agent 的改动",
        "开发、测试、Git、发布或项目治理任务前，先读取目标项目根目录 `AGENTS.md` 与适用规范",
        "不贴内部 closeout、claim、SHA、worktree、闸门清单或测试数量",
        "平台操作以实时目录与 describe 为准，遵守当前实时授权、原生审批和最小范围，并以原生回执核验",
        "先一句话说清结论",
    )
    for phrase in required_phrases:
        assert phrase in content, phrase
    # Compact rules stay agent-facing; project-specific VUI implementation details
    # and the full root AGENTS sections must not be copied into it.
    assert "web/src/components/vui" not in content
    assert "## 2. Global Red Lines" not in content


def test_profile_scoped_core_sources_keep_names_and_replace_only_agents() -> None:
    specs = core_prompt_specs_for_profile(PERSONAL_ASSISTANT_CORE_PROMPT_PROFILE)
    assert tuple(spec.name for spec in specs) == CORE_PROMPT_NAMES
    assert specs[2].relative_path == PERSONAL_ASSISTANT_AGENTS_RELATIVE_PATH
    assert [spec.relative_path for spec in specs[:2]] == [spec.relative_path for spec in CORE_PROMPT_SPECS[:2]]
    assert core_prompt_specs_for_profile("") == CORE_PROMPT_SPECS
    assert core_prompt_specs_for_profile("unknown-profile") == CORE_PROMPT_SPECS
