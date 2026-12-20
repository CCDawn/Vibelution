#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PromptManager 测试

测试 core/prompt_manager/ 重构后的功能：
- SystemPromptSection 章节定义
- PromptManager 单例与注册
- build() 返回 SystemPrompt 元组
- 章节级缓存
- 静/动态边界标记
- 向后兼容函数
"""

import pytest
import sys
import os
import json
from unittest.mock import patch

from core.prompt_manager import (
    SystemPrompt,
    SystemPromptSection,
    as_system_prompt,
    SYSTEM_PROMPT_DYNAMIC_BOUNDARY,
    SystemPromptCache,
    PromptManager,
    get_prompt_manager,
    split_sys_prompt_prefix,
    to_string,
)
from core.prompt_manager.assembly_resolver import PromptAssemblyContext
from core.prompt_manager.provider_adapters import runtime_goal_capabilities
from core.orchestration.runtime_goal import RuntimeGoalPacket


LEGACY_PROMPT_TOOL_MARKERS = {
    "`read_file`",
    "`list_directory`",
    "`check_python_syntax`",
    "`create_file`",
    "`execute_shell_command`",
    "`run_powershell`",
    "`run_batch`",
    "`find_definitions_tool`",
    "`find_function_calls_tool`",
    "`get_file_entities`",
    "`get_file_entities_tool`",
    "`list_file_entities_tool`",
    "`get_code_entity_tool`",
    "`python_symbol_tool`",
}


class TestSystemPromptSection:
    """SystemPromptSection 数据类测试"""

    def test_section_creation(self):
        section = SystemPromptSection(
            name="TEST",
            priority=10,
            description="测试章节",
            compute=lambda: "test content",
            cache_break=False,
        )
        assert section.name == "TEST"
        assert section.priority == 10
        assert section.cache_break is False
        assert section.compute() == "test content"

    def test_section_default_values(self):
        section = SystemPromptSection(name="MINIMAL", compute=lambda: None)
        assert section.name == "MINIMAL"
        assert section.priority == 50
        assert section.cache_break is False
        assert section.description == ""
        assert section.required is False

    def test_section_frozen(self):
        """SystemPromptSection 是 frozen dataclass"""
        section = SystemPromptSection(name="FROZEN", compute=lambda: "x")
        with pytest.raises(Exception):
            section.name = "CHANGED"


class TestSystemPrompt:
    """SystemPrompt 品牌类型测试"""

    def test_as_system_prompt(self):
        sp = as_system_prompt(["part1", "part2"])
        assert isinstance(sp, tuple)
        assert len(sp) == 2
        assert sp[0] == "part1"

    def test_to_string(self):
        sp = as_system_prompt(["a", "b", "c"])
        assert to_string(sp) == "a\n\nb\n\nc"

    def test_to_string_skips_boundary(self):
        sp = as_system_prompt(["static", SYSTEM_PROMPT_DYNAMIC_BOUNDARY, "dynamic"])
        result = to_string(sp)
        assert SYSTEM_PROMPT_DYNAMIC_BOUNDARY not in result
        assert "static" in result
        assert "dynamic" in result


def test_system_prompt_contains_external_input_discipline():
    pm = PromptManager()
    sp = pm.build(include=["SOUL"])
    result = to_string(sp)

    assert "外部输入是任务、约束和证据来源" in result
    assert "不臆测用户的心理、动机、情绪或人格" in result
    assert "当前目标、已知事实、未知项、允许动作和完成证据" in result


def test_system_prompt_includes_configured_user_profile(monkeypatch):
    monkeypatch.setattr(
        "config.public_config.load_public_config",
        lambda: {
            "user_profile": {
                "display_name": "Vibe Owner",
                "bio": "Maintains the Vibelution workbench.",
                "preferences": ["Prefer concise Chinese summaries", "Always mention validation"],
                "avatar_preset": "codex",
                "avatar_image_path": "workspace/user_avatars/avatar-test.png",
            }
        },
    )

    pm = PromptManager()
    result = to_string(pm.build(include=["SOUL"]))

    assert "## 用户画像" in result
    assert "用户显示名: Vibe Owner" in result
    assert "用户背景: Maintains the Vibelution workbench." in result
    assert "Prefer concise Chinese summaries" in result
    assert "Always mention validation" in result
    assert "avatar_preset" not in result
    assert "avatar_image_path" not in result
    assert "avatar-test.png" not in result
    assert "用户头像" not in result


def test_codebase_map_task_view_reuses_signature_cache(tmp_path, monkeypatch):
    from core.prompt_manager import codebase_map_builder as builder

    source = tmp_path / "core" / "demo.py"
    source.parent.mkdir(parents=True)
    source.write_text('"""demo module"""\n', encoding="utf-8")
    goal = {"value": "demo"}
    collect_calls = 0
    impact_calls = []

    def collect_python_files(project_root):
        nonlocal collect_calls
        collect_calls += 1
        return [source]

    with builder._task_focused_view_cache_lock:
        builder._task_focused_view_cache.clear()

    monkeypatch.setattr(builder, "_get_prompt_runtime_context", lambda: (goal["value"], ""))
    monkeypatch.setattr(builder, "_collect_python_files", collect_python_files)
    monkeypatch.setattr(
        builder,
        "_scan_file",
        lambda path: {"docstring": "demo module", "imports": [], "line_count": 1},
    )
    def impact(*args, **kwargs):
        impact_calls.append(1)
        return ""
    monkeypatch.setattr(builder, "_build_impact_chain_view", impact)

    first = builder._build_task_focused_view(tmp_path, "## 子系统概览\n- demo\n")
    second = builder._build_task_focused_view(tmp_path, "## 子系统概览\n- demo\n")
    goal["value"] = "changed demo"
    third = builder._build_task_focused_view(tmp_path, "## 子系统概览\n- demo\n")

    assert "core/demo.py" in first
    assert second == first
    assert third
    # Inventory/version checks remain live; unchanged tasks skip derived work.
    assert collect_calls == 3
    assert len(impact_calls) == 2


def _seed_prompt_runtime_scene(project_root, scene_id="scene-prompt"):
    scene_dir = project_root / "logs" / "runtime_scenes" / f"20260518T120000Z__{scene_id}"
    (scene_dir / "raw").mkdir(parents=True, exist_ok=True)
    (scene_dir / "events").mkdir(parents=True, exist_ok=True)
    manifest = {
        "runtime_scene_id": scene_id,
        "project_root": str(project_root),
        "started_at": "2026-05-18T12:00:00Z",
        "ended_at": "2026-05-18T12:03:00Z",
        "status": "failed",
        "result": "startup_failed",
        "trigger": "start",
    }
    (scene_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    events = [
        {
            "runtime_scene_id": scene_id,
            "ts": "2026-05-18T12:00:00Z",
            "component": "frontend",
            "phase": "build",
            "event_code": "frontend.build.started",
            "level": "info",
            "outcome": "observed",
            "message": "frontend build started",
        },
        {
            "runtime_scene_id": scene_id,
            "ts": "2026-05-18T12:00:10Z",
            "component": "frontend",
            "phase": "build",
            "event_code": "frontend.build.failed",
            "level": "error",
            "outcome": "failed",
            "message": "TypeScript build failed",
            "raw_refs": [{"path": "raw/frontend.build.log", "tail_lines": 80}],
        },
    ]
    (scene_dir / "timeline.jsonl").write_text(
        "\n".join(json.dumps(event, ensure_ascii=False) for event in events),
        encoding="utf-8",
    )
    (scene_dir / "raw" / "frontend.build.log").write_text(
        "SECRET_RAW_LOG_BODY should not enter prompt\n",
        encoding="utf-8",
    )
    return scene_dir


class TestSystemPromptCache:
    """章节级缓存测试"""

    def test_get_set(self):
        cache = SystemPromptCache()
        assert cache.get("A") is None
        cache.set("A", "value_a")
        assert cache.get("A") == "value_a"

    def test_has(self):
        cache = SystemPromptCache()
        assert not cache.has("X")
        cache.set("X", "val")
        assert cache.has("X")

    def test_invalidate_single(self):
        cache = SystemPromptCache()
        cache.set("A", "val_a")
        cache.set("B", "val_b")
        cache.invalidate("A")
        assert not cache.has("A")
        assert cache.has("B")

    def test_invalidate_all(self):
        cache = SystemPromptCache()
        cache.set("A", "val_a")
        cache.set("B", "val_b")
        cache.invalidate()
        assert not cache.has("A")
        assert not cache.has("B")

    def test_hit_miss_stats(self):
        cache = SystemPromptCache()
        cache.get("A")  # miss
        cache.set("A", "val")
        cache.get("A")  # hit
        cache.get("A")  # hit
        stats = cache.stats
        assert stats["hits"] == 2
        assert stats["misses"] == 1


class TestPromptManager:
    """PromptManager 核心类测试"""

    def test_singleton_pattern(self):
        pm1 = get_prompt_manager()
        pm2 = get_prompt_manager()
        assert pm1 is pm2

    def test_section_registration(self):
        pm = PromptManager()
        initial_count = len(pm._sections)

        custom = SystemPromptSection(
            name="CUSTOM", priority=5, compute=lambda: "custom content"
        )
        pm.register(custom)
        assert "CUSTOM" in pm._sections
        assert len(pm._sections) == initial_count + 1

        # 覆盖注册
        new_section = SystemPromptSection(
            name="CUSTOM", priority=99, compute=lambda: "new content"
        )
        pm.register(new_section)
        assert pm._sections["CUSTOM"].priority == 99

    def test_section_unregistration(self):
        pm = PromptManager()
        pm.register(SystemPromptSection(name="TO_REMOVE", compute=lambda: None))
        assert "TO_REMOVE" in pm._sections
        pm.unregister("TO_REMOVE")
        assert "TO_REMOVE" not in pm._sections

    def test_list_sections(self):
        pm = PromptManager()
        sections = pm.list_sections()
        names = [s["name"] for s in sections]
        assert "COMMON" in names
        assert "SOUL" in names
        assert "AGENTS" in names
        assert "RUNTIME_GOAL" in names
        assert "SPEC_DIGEST" in names
        assert "GIT_MEMORY" in names
        assert "RUNTIME_LOG_INDEX" in names
        assert "SESSION_TASK" in names and "DELEGATION_RULES" not in names
        assert "CONFIG_AWARENESS" in names
        assert "LANGUAGE_AWARENESS" in names
        assert "GIT_RULES" in names
        # 按 priority 排序
        priorities = [s["priority"] for s in sections]
        assert priorities == sorted(priorities)

    def test_get_status(self):
        pm = PromptManager()
        status = pm.get_status()
        assert "static_root" in status
        assert "dynamic_root" in status
        assert "registered_sections" in status
        assert "prompt_mode" in status
        assert "last_build_summary" in status
        assert len(status["registered_sections"]) >= 5

    def test_required_sections_cannot_be_excluded(self):
        pm = PromptManager()
        sp = pm.build(exclude=["COMMON", "SOUL", "AGENTS"])
        result = to_string(sp)
        assert "# Vibelution 通用 Agent 基座" in result
        assert "# Vibelution Agent 灵魂" in result
        assert "# Vibelution Agent Rules" in result

    def test_frozen_session_snapshot_can_replace_only_three_core_sections(self):
        pm = PromptManager()
        result = to_string(
            pm.build(
                exclude=["COMMON", "SOUL", "AGENTS", "RUNTIME_GOAL"],
                frozen_core_sections=["COMMON", "SOUL", "AGENTS", "RUNTIME_GOAL"],
            )
        )
        names = [item["name"] for item in pm.get_last_index()]

        assert "COMMON" not in names
        assert "SOUL" not in names
        assert "AGENTS" not in names
        assert "RUNTIME_GOAL" in names
        assert "# Vibelution Agent Rules" not in result


class TestBuildAPI:
    """build() API 测试"""

    def test_build_default(self):
        pm = PromptManager()
        pm.update_state_memory("## 下一轮短期约束\n- 先补观测，再继续推理。")
        sp = pm.build()
        assert isinstance(sp, tuple)  # SystemPrompt 是 tuple
        result = to_string(sp)
        assert isinstance(result, str)
        assert len(result) > 0
        assert "## 当前运行目标包" not in result
        assert "# Vibelution 通用 Agent 基座" in result
        assert "# Vibelution Agent 灵魂" in result
        assert "# Vibelution Agent Rules" in result
        assert "## SPEC 运行时摘要" in result
        assert "# SPEC 开发流程规范" not in result
        assert "## 语言状态" in result
        assert "## 你的记忆与状态" in result
        assert "## 任务协作" in result
        assert "先补观测，再继续推理" in result

    def test_default_build_includes_runtime_log_index_without_raw_content(self, tmp_path, monkeypatch):
        from core.web.services import runtime_scene_service

        _seed_prompt_runtime_scene(tmp_path)
        monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)

        pm = PromptManager()
        sp = pm.build()
        result = to_string(sp)
        names = [item["name"] for item in pm.get_last_index()]

        assert "RUNTIME_LOG_INDEX" in names
        assert "## RUNTIME_LOG_INDEX" in result
        assert "logs/runtime_scenes/20260518T120000Z__scene-prompt" in result
        assert "frontend.build.failed" in result
        assert "SECRET_RAW_LOG_BODY" not in result

    def test_build_with_memory_params(self):
        pm = PromptManager()
        sp = pm.build(
            include=["SOUL", "SPEC", "MEMORY"],
            core_context="学会了优化代码",
            current_goal="改进性能",
        )
        result = to_string(sp)
        assert isinstance(result, str)
        assert "优化代码" in result

    def test_default_build_prunes_heavy_code_map_until_relevant(self):
        """CODEBASE_MAP 是重型代码认知组件，默认启动不应触发代码库扫描。"""
        pm = PromptManager()
        sp = pm.build()
        result = to_string(sp)
        assert "# Vibelution Agent Rules" in result
        assert "## SPEC 运行时摘要" in result
        selected_names = [s.name for s in pm._select_sections(include=None, exclude=None)]
        assert "CODEBASE_MAP" not in selected_names
        assert "GIT_RULES" in selected_names
        assert "## 配置自感知" not in result
        assert "## 当前环境" not in result

    def test_goal_can_reenable_relevant_optional_sections(self):
        pm = PromptManager()
        sp = pm.build(
            current_goal="先检查 config 配置和 git 提交策略，再判断 provider 是否有问题",
        )
        result = to_string(sp)
        assert "## Git 提交规则" in result
        assert "## 配置自感知" in result

    def test_broad_orient_goal_keeps_three_core_prompts_by_default(self):
        pm = PromptManager()
        sp = pm.build(current_goal="开始自主进化")
        result = to_string(sp)
        assert "# Vibelution 通用 Agent 基座" in result
        assert "# Vibelution Agent 灵魂" in result
        assert "# Vibelution Agent Rules" in result

    def test_absolute_probe_path_does_not_reenable_env_info_by_itself(self):
        pm = PromptManager()
        sp = pm.build(
            current_goal=r"调用 write_file_tool 写入 C:\temp\demo\tests\probe.py，然后立即重启，不要扩散",
        )
        result = to_string(sp)
        assert "## 当前环境" not in result

    def test_state_memory_config_path_does_not_reenable_config_awareness_by_itself(self):
        pm = PromptManager()
        sp = pm.build(
            current_goal="继续完成重启闭环，不要扩散",
            state_memory="### 收束状态\n- 当前状态：准备验证\n- 范围已冻结：config.harness.toml\n",
        )
        result = to_string(sp)
        assert "## 配置自感知" not in result

    def test_windows_local_path_and_close_word_do_not_false_positive_config_or_env(self):
        pm = PromptManager()
        sp = pm.build(
            current_goal=(
                r"调用 write_file_tool 写入 C:\Users\me\AppData\Local\Temp\probe.py，"
                r"然后调用 close_evolution_transaction_tool 关账"
            ),
        )
        result = to_string(sp)
        assert "## 配置自感知" not in result
        assert "## 当前环境" not in result

    def test_architecture_goal_can_reenable_codebase_map(self):
        pm = PromptManager()
        sp = pm.build(
            current_goal="先审查 prompt 拼接架构、模块边界和整体调用链",
        )
        result = to_string(sp)
        assert "## 当前任务局部地图" in result

    def test_prompt_rule_goal_does_not_reenable_retired_full_spec(self):
        pm = PromptManager()
        sp = pm.build(
            current_goal="继续优化 prompt 拼接规则，并审查 SPEC 规范是否需要拆分",
        )
        result = to_string(sp)
        assert "# Vibelution Agent Rules" in result
        assert "# SPEC 开发流程规范" not in result

    def test_readonly_log_diagnosis_prunes_code_map(self):
        """只读日志诊断不应为了 CODEBASE_MAP 触发代码库扫描。"""
        pm = PromptManager()
        sp = pm.build(
            current_goal="分析 log_info/conversation_20260511_162502.jsonl 中子 agent 为什么会超时，只做诊断，不要修改代码。",
            core_context="目标锚点：log_info/conversation_20260511_162502.jsonl",
        )
        selected_names = [s.name for s in pm._select_sections(include=None, exclude=None)]
        assert "CODEBASE_MAP" not in selected_names
        assert "GIT_RULES" in selected_names
        assert "SPEC" in selected_names or "SPEC" not in [s.name for s in pm._sections.values()]
        result = to_string(sp)
        assert "## 当前环境" not in result

    def test_build_include_filter(self):
        pm = PromptManager()
        sp = pm.build(include=["SOUL", "SPEC"])
        result = to_string(sp)
        assert isinstance(result, str)
        assert len(result) > 0

    def test_explicit_include_keeps_optional_section(self):
        pm = PromptManager()
        sp = pm.build(include=["SOUL", "CONFIG_AWARENESS", "GIT_RULES", "ENV_INFO"])
        result = to_string(sp)
        assert "## 配置自感知" in result
        assert "## Git 提交规则" in result
        assert "## 当前环境" in result

    def test_tools_index_is_not_injected_as_prompt_text(self):
        pm = PromptManager()
        sp = pm.build(include=["TOOLS_INDEX"])
        result = to_string(sp)

        assert "## 工具索引" not in result
        assert "`clean_workspace_debris_tool`" not in result
        assert "工具错误是可观察反馈" not in result
        assert "参数错误时按返回的必填/可选参数和示例修正后重试" not in result
        assert "安全、权限、停止和事务类拦截属于硬边界" not in result
        # `read_file_tool` 含有旧名 `read_file` 的前缀；先摘掉现行工具名再检查旧索引。
        indexed = result.replace("`read_file_tool`", "")
        for marker in LEGACY_PROMPT_TOOL_MARKERS:
            assert marker not in indexed

    def test_env_info_includes_windows_shell_discipline(self):
        pm = PromptManager()
        sp = pm.build(include=["ENV_INFO"])
        result = to_string(sp)

        if "操作系统: Windows" not in result:
            pytest.skip("当前测试运行环境不是 Windows")

        assert "Shell 方言" in result
        assert "/dev/null" in result
        assert "Select-Object" in result
        assert "`cmd /c`" in result
        assert "grep_search_tool" in result

    def test_build_exclude_filter(self):
        pm = PromptManager()
        sp = pm.build(exclude=["MEMORY", "TOOLS_INDEX", "ENV_INFO"])
        result = to_string(sp)
        assert isinstance(result, str)
        # 被排除的组件不应出现
        assert "核心智慧摘要" not in result
        assert "工具手册索引" not in result
        assert "当前时间" not in result

    def test_build_include_and_exclude(self):
        pm = PromptManager()
        sp = pm.build(
            include=["SOUL", "TASK_CHECKLIST", "SPEC"],
            exclude=["MEMORY"],
        )
        result = to_string(sp)
        assert isinstance(result, str)
        assert "## 语言状态" in result

    def test_protected_floor_survives_include_override(self):
        pm = PromptManager()
        sp = pm.build(include=["SOUL"])
        result = to_string(sp)
        assert "# Vibelution 通用 Agent 基座" in result
        assert "## 语言状态" in result
        assert "## 你的记忆与状态" not in result or isinstance(result, str)
        names = [item["name"] for item in pm.get_last_index()]
        for name in ["COMMON", "RUNTIME_GOAL", "SOUL", "SPEC_DIGEST", "MEMORY", "GIT_MEMORY", "RUNTIME_LOG_INDEX", "SESSION_TASK", "LANGUAGE_AWARENESS"]:
            assert name in names

    def test_runtime_goal_packet_renders_unified_agent_context(self):
        pm = PromptManager()
        packet = RuntimeGoalPacket(
            goal="修复对话区提示词拼接",
            source="对话入口",
            objective_type="user_request",
            allow_auto_continue=False,
            allow_file_writes=True,
            allow_git_commit=True,
            allow_evolution_transaction=False,
            allow_subagents=True,
            completion_standard="完成当前请求并保留会话连续性。",
            forbidden_actions=("不要切换成另一个 agent。",),
        )

        pm.set_runtime_goal_packet(packet)
        sp = pm.build(include=["SOUL"])
        result = to_string(sp)
        names = [item["name"] for item in pm.get_last_index()]

        assert "## 当前运行目标包" in result
        assert "统一主体: 当前运行者始终是同一个 Vibelution agent" in result
        assert "目标来源: 对话入口" in result
        assert "目标类型: user_request" in result
        assert "当前目标: 修复对话区提示词拼接" in result
        assert "COMMON" in names
        assert "RUNTIME_GOAL" in names

    def test_goal_without_code_context_blocks_codebase_map_through_resolver(self):
        pm = PromptManager()
        packet = RuntimeGoalPacket(
            goal="只解释当前日志",
            source="只读诊断入口",
            objective_type="readonly_diagnosis",
            allow_auto_continue=False,
            allow_file_writes=False,
            allow_git_commit=False,
            allow_evolution_transaction=False,
            allow_subagents=False,
            completion_standard="只返回诊断结论。",
        )

        pm.set_runtime_goal_packet(packet)
        sp = pm.build(
            include=["CODEBASE_MAP", "GIT_RULES", "SOUL"],
            assembly_context=PromptAssemblyContext(
                context_window=128_000,
                capabilities=frozenset(runtime_goal_capabilities(packet)),
            ),
        )
        result = to_string(sp)
        manifest = pm.get_last_assembly_manifest()
        decisions = {item["key"]: item["decision"] for item in manifest["segments"]}

        assert decisions["CODEBASE_MAP"] == "blocked"
        assert decisions["GIT_RULES"] == "blocked"
        assert "## 当前运行目标包" in result
        assert "代码库上下文: 不允许" in result
        assert "# Vibelution Agent 灵魂" in result

    def test_goal_with_code_context_keeps_codebase_map_allowed(self):
        pm = PromptManager()
        packet = RuntimeGoalPacket(
            goal="审查 prompt 拼接架构和调用链",
            source="代码 Agent",
            objective_type="user_request",
            allow_auto_continue=True,
            allow_file_writes=True,
            allow_git_commit=False,
            allow_evolution_transaction=False,
            allow_subagents=False,
            allow_code_context=True,
            completion_standard="返回架构审查结果。",
        )

        pm.set_runtime_goal_packet(packet)
        pm.build(
            include=["CODEBASE_MAP", "SOUL"],
            assembly_context=PromptAssemblyContext(
                context_window=128_000,
                capabilities=frozenset(runtime_goal_capabilities(packet)),
            ),
        )
        manifest = pm.get_last_assembly_manifest()
        decisions = {item["key"]: item["decision"] for item in manifest["segments"]}

        assert decisions["CODEBASE_MAP"] != "blocked"

    def test_runtime_goal_capabilities_projection(self):
        readonly = RuntimeGoalPacket(
            goal="只解释当前日志",
            source="只读诊断入口",
            objective_type="readonly_diagnosis",
            allow_auto_continue=False,
            allow_file_writes=False,
            allow_git_commit=False,
            allow_evolution_transaction=False,
            allow_subagents=False,
            completion_standard="只返回诊断结论。",
        )
        code_agent = RuntimeGoalPacket(
            goal="审查代码",
            source="代码 Agent",
            objective_type="user_request",
            allow_auto_continue=True,
            allow_file_writes=True,
            allow_git_commit=False,
            allow_evolution_transaction=False,
            allow_subagents=False,
            allow_code_context=True,
            completion_standard="返回结果。",
        )

        assert runtime_goal_capabilities(None) == ("code_context", "git_workflow")
        assert runtime_goal_capabilities(readonly) == ()
        assert runtime_goal_capabilities(code_agent) == ("code_context",)

    def test_build_subagent_prompt_is_thin_and_structured(self):
        pm = PromptManager()
        result = pm.build_subagent_prompt(
            task_type="diagnose",
            goal="分析最近一轮日志里为什么重复调用工具",
            scope={"log": "log_info/demo.jsonl"},
            constraints={"max_steps": 4, "max_output_chars": 1200},
            deliverables=["status", "summary", "findings", "evidence", "recommended_next_action", "confidence"],
            context_pack="- 最近阻塞: duplicate_search",
        )
        assert "## 子 Agent 基座" in result
        assert "## 语言状态" in result
        assert "当前默认表达语言：中文" in result
        assert "## 主 Agent 任务指令" in result
        assert "## 最小上下文" in result
        assert "## 输出要求" in result
        assert "log_info/demo.jsonl" in result
        assert "完整 `SOUL`" not in result
        assert "不要尝试 `cli_tool`" in result
        assert "禁止跳读" in result
        assert "ToolPolicy 已授权" in result
        assert "`grep_search_tool`" not in result
        assert "`code_symbol_tool`" not in result
        assert "`read_file_tool`" not in result

    def test_build_subagent_prompt_includes_role_contract(self):
        pm = PromptManager()
        result = pm.build_subagent_prompt(
            task_type="summarize",
            goal="总结当前已有证据",
            scope={"recent_blockers": ["a", "b"]},
            constraints={"readonly": True},
            deliverables=["status", "summary", "findings", "evidence", "recommended_next_action", "confidence"],
            context_pack="- 最近验证: pytest 通过",
        )
        assert "你的当前系统角色: 证据压缩器。" in result
        assert "你的存在目的: 把已存在的局部证据压缩成低熵结论" in result
        assert "你负责的工作:" in result
        assert "你不负责的工作:" in result
        assert "输出形态: 返回压缩后的结论、关键证据、剩余缺口与建议的下一步。" in result

    def test_build_subagent_prompt_reuses_language_awareness_section(self):
        pm = PromptManager()
        pm.register(SystemPromptSection(
            name="LANGUAGE_AWARENESS",
            compute=lambda: "## 语言状态\n- 使用测试语言习惯",
            cache_break=True,
            priority=37,
        ))
        result = pm.build_subagent_prompt(
            task_type="inspect",
            goal="验证子 agent 语言提示词来源",
        )
        assert "## 语言状态" in result
        assert "使用测试语言习惯" in result
        assert "当前默认表达语言：中文" not in result

    def test_build_empty_include(self):
        pm = PromptManager()
        sp = pm.build(include=[])
        result = to_string(sp)
        assert isinstance(result, str)
        # 空 include = 无章节被选中，但仍有索引/指南文本
        assert isinstance(sp, tuple)

    def test_build_returns_system_prompt_tuple(self):
        pm = PromptManager()
        sp = pm.build(include=["SOUL"])
        assert isinstance(sp, tuple)
        # 每个元素都是字符串
        for part in sp:
            assert isinstance(part, str)

    def test_build_contains_boundary_marker(self):
        """包含动态章节时应有边界标记"""
        pm = PromptManager()
        sp = pm.build(include=["SOUL", "ENV_INFO"])
        # SOUL 是静态，ENV_INFO 是动态，之间应有边界标记
        parts = list(sp)
        assert SYSTEM_PROMPT_DYNAMIC_BOUNDARY in parts

    def test_cache_prefix_dynamic_sections_stay_before_boundary(self):
        sections = [
            SystemPromptSection(
                name="VOLATILE_EARLY",
                priority=5,
                compute=lambda: "current goal",
                cache_break=True,
            ),
            SystemPromptSection(
                name="STATIC",
                priority=10,
                compute=lambda: "static foundation",
                cache_break=False,
            ),
            SystemPromptSection(
                name="STABLE_DYNAMIC",
                priority=20,
                compute=lambda: "stable dynamic agent facts",
                cache_break=True,
                cache_prefix=True,
            ),
            SystemPromptSection(
                name="VOLATILE_DYNAMIC",
                priority=30,
                compute=lambda: "current task and logs",
                cache_break=True,
            ),
        ]

        from core.prompt_manager.builder import get_system_prompt

        build_result = get_system_prompt(sections, SystemPromptCache())
        static_parts, dynamic_parts = split_sys_prompt_prefix(build_result.prompt)

        assert any("static foundation" in part for part in static_parts)
        assert any("stable dynamic agent facts" in part for part in static_parts)
        assert not any("current goal" in part for part in static_parts)
        assert not any("current task and logs" in part for part in static_parts)
        assert any("current goal" in part for part in dynamic_parts)
        assert any("current task and logs" in part for part in dynamic_parts)
        assert build_result.section_results[2].cache_prefix is True


class TestCompatibilityFunctions:
    """向后兼容函数测试"""

    def test_to_string_on_system_prompt(self):
        pm = PromptManager()
        sp = pm.build(include=["SOUL", "AGENTS"])
        result = to_string(sp)
        assert isinstance(result, str)
        assert len(result) > 0
        assert "# Vibelution Agent 灵魂" in result
        assert "# Vibelution Agent Rules" in result


class TestCache:
    """章节级缓存测试"""

    def test_invalidate_single_cache(self):
        pm = PromptManager()
        pm.build(include=["SOUL"])
        pm.invalidate_cache("SOUL")
        assert not pm._section_cache.has("SOUL")

    def test_invalidate_all_cache(self):
        pm = PromptManager()
        pm.build(include=["SOUL", "AGENTS"])
        pm.invalidate_cache()
        assert len(pm._section_cache.stats["cached_sections"]) == 0

    def test_cache_hit(self):
        pm = PromptManager()
        pm.build(include=["SOUL", "AGENTS"])
        stats = pm.get_cache_stats()
        # 静态章节应在缓存中
        assert "SOUL" in stats["cached_sections"]
        assert "AGENTS" in stats["cached_sections"]

    def test_cache_invalidated_by_state_memory(self):
        pm = PromptManager()
        pm.build(include=["SOUL"])
        stats_before = pm.get_cache_stats()

        pm.update_state_memory("新的状态记忆")
        stats_after = pm.get_cache_stats()
        # MEMORY 缓存应被清除
        assert "MEMORY" not in stats_after["cached_sections"]

    def test_update_state_memory_skips_duplicate_persist(self, monkeypatch):
        pm = PromptManager()
        calls = []

        monkeypatch.setattr(pm, "_persist_state_memory", lambda text: calls.append(text))

        pm.update_state_memory("  相同状态  ")
        pm.update_state_memory("相同状态")

        assert calls == ["相同状态"]

    def test_update_state_memory_can_skip_persist_for_runtime_only_update(self, monkeypatch):
        pm = PromptManager()
        calls = []

        monkeypatch.setattr(pm, "_persist_state_memory", lambda text: calls.append(text))

        pm.update_state_memory("运行时状态", persist=False)

        assert pm.state_memory == "运行时状态"
        assert calls == []

    def test_clear_state_memory_can_skip_persist_for_runtime_reset(self, tmp_path):
        pm = PromptManager(enable_workspace=True)
        pm._dynamic_root = tmp_path
        pm.state_memory = "运行时状态"
        pm._last_persisted_state_memory = "运行时状态"
        state_file = tmp_path / "STATE_MEMORY.md"
        state_file.write_text("运行时状态", encoding="utf-8")

        pm.clear_state_memory(persist=False)

        assert pm.state_memory == ""
        assert state_file.read_text(encoding="utf-8") == "运行时状态"

    def test_task_checklist_is_dynamic_not_cached(self):
        pm = PromptManager()
        section = pm._sections["TASK_CHECKLIST"]
        assert section.cache_break is True

    def test_build_computes_dynamic_section_only_once(self):
        pm = PromptManager()
        calls = {"count": 0}

        def compute():
            calls["count"] += 1
            return "## 动态测试\n- hello"

        pm.register(SystemPromptSection(
            name="DYNAMIC_TEST",
            compute=compute,
            cache_break=True,
            priority=39,
        ))

        pm.build(include=["DYNAMIC_TEST"])
        assert calls["count"] == 1

    def test_last_index_uses_actual_build_content(self):
        pm = PromptManager()
        pm.register(SystemPromptSection(
            name="INDEX_TEST",
            compute=lambda: "abc",
            cache_break=True,
            priority=39,
        ))
        pm.build(include=["INDEX_TEST"])
        index = {item["name"]: item for item in pm.get_last_index()}
        assert index["INDEX_TEST"]["length"] == 3
        assert index["INDEX_TEST"]["is_empty"] is False

    def test_build_status_records_omitted_codebase_map(self):
        """默认启动省略 CODEBASE_MAP，日志摘要应暴露这个高价值省时点。"""
        pm = PromptManager()
        pm.build()
        summary = pm.get_status()["last_build_summary"]
        assert summary["prompt_mode"] in {"orient", "diagnose", "delegate", "execute", "verify"}
        assert "CODEBASE_MAP" in summary["omitted_heavy_sections"]
        assert "SPEC" not in summary["omitted_heavy_sections"]
        assert "GIT_RULES" not in summary["omitted_heavy_sections"]

    def test_build_logs_prompt_summary(self, monkeypatch):
        pm = PromptManager()
        calls = []

        class FakeLogger:
            @staticmethod
            def log_debug(tag, message, level="INFO"):
                calls.append((tag, message, level))

        monkeypatch.setattr("core.logging.unified_logger.logger", FakeLogger())
        pm.build()

        assert calls, "构建后应记录 prompt_build 摘要"
        tag, message, level = calls[-1]
        assert tag == "prompt_build"
        assert "mode=" in message
        assert "omitted_heavy=" in message
        assert level == "INFO"

    def test_build_summary_records_optional_inclusion_reasons(self):
        pm = PromptManager()
        pm.build(current_goal="请检查 config.toml 中的 provider 与 api key 配置")
        summary = pm.get_status()["last_build_summary"]
        reasons = summary.get("optional_inclusion_reasons") or {}
        assert "CONFIG_AWARENESS" in reasons
        assert reasons["CONFIG_AWARENESS"].startswith("goal:")

    def test_api_diagnosis_goal_does_not_enable_config_awareness_by_bare_api_token(self):
        pm = PromptManager()
        with (
            patch("core.infrastructure.agent_session.get_session_state") as mock_get_session_state,
            patch("config.get_config") as mock_get_config,
        ):
            mock_get_session_state.return_value.get_attention_snapshot.return_value = {
                "diagnostic_phase": "observe",
                "feedback_loop_ready": True,
                "active_delegation": {},
                "convergence_state": "narrowing",
            }
            mock_get_config.return_value.diagnose_config.return_value = {
                "warnings": ["non-blocking config warning"],
                "blocking_issues": ["openai provider 缺少可用 API Key"],
            }
            sp = pm.build(current_goal="诊断 /api/sessions 响应慢，只读日志")

        result = to_string(sp)
        summary = pm.get_status()["last_build_summary"]
        reasons = summary.get("optional_inclusion_reasons") or {}
        assert "## 配置自感知" not in result
        assert "CONFIG_AWARENESS" not in reasons


class TestLoadFunctions:
    """章节加载函数测试"""

    def test_soul_section_compute(self):
        pm = PromptManager()
        soul = pm._sections.get("SOUL")
        assert soul is not None, "SOUL 章节应已注册"
        content = soul.compute()
        assert isinstance(content, str)
        assert len(content) > 0
        assert "SOUL 定义我是谁" in content
        assert "不扩大权限" in content

    def test_env_info_section_compute(self):
        pm = PromptManager()
        env = pm._sections.get("ENV_INFO")
        assert env is not None, "ENV_INFO 章节应已注册"
        content = env.compute()
        assert content is not None
        assert "当前时间" in content
        assert "项目根目录" in content

    def test_config_awareness_section_compute(self):
        pm = PromptManager()
        section = pm._sections.get("CONFIG_AWARENESS")
        assert section is not None, "CONFIG_AWARENESS 章节应已注册"
        content = section.compute()
        assert content is not None
        assert "## 配置自感知" in content
        assert "当前身份" in content
        assert "关键来源" in content
        assert "工具能力面" in content
        assert "config_shell_enabled" in content

    def test_language_awareness_section_compute(self):
        pm = PromptManager()
        section = pm._sections.get("LANGUAGE_AWARENESS")
        assert section is not None, "LANGUAGE_AWARENESS 章节应已注册"
        content = section.compute()
        assert content is not None
        assert "## 语言状态" in content
        assert "当前默认表达语言：中文" in content

    def test_session_task_section_compute(self):
        content = PromptManager()._sections["SESSION_TASK"].compute()
        assert "dispatch_task_tool" in content and "wait_task_tool" in content
        assert "create_child_session_tool" not in content

    def test_session_task_section_describes_bidirectional_task_communication(self):
        content = PromptManager()._sections["SESSION_TASK"].compute()
        assert "agent_message_tool(target_session=来源ID, thread_id=任务ID" in content
        assert "dispatch_task_tool(task_id=原ID" in content
        assert "wake_target=false" in content
        assert "最终结果由任务登记表自动回传一次" in content
        assert "不要用 `agent_message_tool` 重复发送最终结果" in content
        assert "finish_task_tool" in content

    def test_session_file_references_section_compute(self):
        pm = PromptManager()
        section = pm._sections.get("SESSION_FILE_REFERENCES")
        assert section is not None, "SESSION_FILE_REFERENCES 章节应已注册"
        content = section.compute()
        assert content is not None
        assert "## 文件与链接引用" in content
        # ZCode desktop 场景措辞对齐：Markdown 链接形态 + 绝对路径或工作区段。
        assert "本地文件引用一律输出为 Markdown 链接" in content
        assert "[report.html](C:/workspace/output/report.html)" in content
        assert "绝对路径" in content
        assert "工作区目录段" in content
        assert "[预览](http://127.0.0.1:8080)" in content
        # 静态章节：内容跨轮字节稳定，可进前缀缓存。
        assert section.cache_break is False
        assert section.cache_prefix is True
        assert section.required is False

    def test_session_file_references_survives_default_include_via_protected_floor(self):
        # default_components 不列本章节时（operator config 与 Pydantic 默认都
        # 不含它），受保护楼层应把它补回；被显式排除时应让位（agent 侧按模式
        # 排除非聊天回合）。
        pm = PromptManager()
        sp = pm.build()
        assert "## 文件与链接引用" in to_string(sp)
        sp_excluded = pm.build(exclude=["SESSION_FILE_REFERENCES"])
        assert "## 文件与链接引用" not in to_string(sp_excluded)

    def test_spec_digest_section_compute(self):
        pm = PromptManager()
        section = pm._sections.get("SPEC_DIGEST")
        assert section is not None, "SPEC_DIGEST 章节应已注册"
        content = section.compute()
        assert content is not None
        assert "## SPEC 运行时摘要" in content
        assert "工具顺序" in content
        assert "code_symbol_tool" in content or "结构化工具" in content
        assert "cli_tool" in content
        assert "record_learning 只在形成可复用经验或踩坑规律时写入" in content
        assert "同一 HEAD" in content
        assert "不重复执行" in content

    def test_runtime_log_index_section_compute_uses_runtime_scene_summaries(self, tmp_path, monkeypatch):
        from core.web.services import runtime_scene_service

        _seed_prompt_runtime_scene(tmp_path, scene_id="scene-section")
        monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)

        pm = PromptManager()
        section = pm._sections.get("RUNTIME_LOG_INDEX")
        assert section is not None, "RUNTIME_LOG_INDEX 章节应已注册"
        content = section.compute()

        assert content is not None
        assert "## RUNTIME_LOG_INDEX" in content
        assert "logs/runtime_scenes/20260518T120000Z__scene-section" in content
        assert "frontend.build.failed" in content
        assert "SECRET_RAW_LOG_BODY" not in content

    def test_nonexistent_section_returns_none(self):
        section = SystemPromptSection(
            name="NONEXISTENT",
            compute=lambda: None,
        )
        assert section.compute() is None

    def test_task_checklist_refreshes_between_builds(self):
        pm = PromptManager()
        with patch("core.orchestration.task_planner.get_task_manager") as mock_get_task_manager:
            class FakeTaskManager:
                def __init__(self):
                    self.calls = 0

                def get_active_tasks(self):
                    self.calls += 1
                    return f"任务版本 {self.calls}"

            mock_get_task_manager.return_value = FakeTaskManager()
            first = to_string(pm.build(include=["TASK_CHECKLIST"]))
            second = to_string(pm.build(include=["TASK_CHECKLIST"]))

        assert "任务版本 1" in first
        assert "任务版本 2" in second


class TestCurrentGoal:
    """current_goal 内存持有测试"""

    def test_current_goal_default_empty(self):
        pm = PromptManager()
        assert pm.get_current_goal() == ""

    def test_update_current_goal(self):
        pm = PromptManager()
        pm.update_current_goal("完成单元测试")
        assert pm.get_current_goal() == "完成单元测试"

    def test_current_goal_in_build(self):
        pm = PromptManager()
        pm.update_current_goal("探索代码库")
        sp = pm.build(include=["SOUL", "MEMORY"])
        result = to_string(sp)
        assert "探索代码库" in result

    def test_current_goal_no_file_fallback(self):
        pm = PromptManager()
        # 不设置 current_goal，build 不应从文件读取
        sp = pm.build(include=["SOUL", "MEMORY"])
        result = to_string(sp)
        # 没有 goal 时 MEMORY section 不渲染 goal 行
        assert "本世代核心目标" not in result or "待定" not in result

    def test_current_goal_cache_invalidation(self):
        pm = PromptManager()
        pm.update_current_goal("目标A")
        pm.build(include=["SOUL", "MEMORY"])
        pm.update_current_goal("目标B")
        sp = pm.build(include=["SOUL", "MEMORY"])
        result = to_string(sp)
        assert "目标B" in result

    def test_current_goal_param_overrides_memory(self):
        pm = PromptManager()
        pm.update_current_goal("内存目标")
        sp = pm.build(include=["SOUL", "MEMORY"], current_goal="参数目标")
        result = to_string(sp)
        assert "参数目标" in result

    def test_current_goal_empty_string_not_updated(self):
        pm = PromptManager()
        pm.update_current_goal("有效目标")
        pm.update_current_goal("")  # 空字符串不应覆盖
        assert pm.get_current_goal() == "有效目标"

    def test_diagnostic_runtime_does_not_route_prompt_mode(self):
        pm = PromptManager()
        with patch("core.infrastructure.agent_session.get_session_state") as mock_get_session_state:
            mock_get_session_state.return_value.get_attention_snapshot.return_value = {
                "diagnostic_phase": "observe",
                "feedback_loop_ready": True,
                "active_delegation": {},
                "convergence_state": "narrowing",
            }
            sp = pm.build(include=["SOUL", "MEMORY"], current_goal="定位阻塞")
            result = to_string(sp)

        assert "定位阻塞" in result
        assert pm.get_status()["prompt_mode"] == "orient"


class TestSectionPriority:
    """章节优先级排序测试"""

    def test_sections_sorted_by_priority(self):
        pm = PromptManager()
        sections = pm.list_sections()
        priorities = [s["priority"] for s in sections]
        assert priorities == sorted(priorities)

    def test_priority_order_in_output(self):
        pm = PromptManager()
        sp = pm.build(include=["SOUL", "GIT_RULES", "SPEC"])
        result = to_string(sp)

        soul_pos = result.find("绝对生存法则") if "绝对生存法则" in result else result.find("铁律")
        git_rules_pos = result.find("## Git 提交规则")
        spec_pos = result.find("开发流程") if "开发流程" in result else result.find("SPEC")

        if soul_pos != -1 and git_rules_pos != -1:
            assert soul_pos < git_rules_pos, "SOUL (p10) 应在 GIT_RULES (p38) 之前"
        if git_rules_pos != -1 and spec_pos != -1:
            assert git_rules_pos < spec_pos, "GIT_RULES (p38) 应在 SPEC (p65) 之前"
        if soul_pos != -1 and spec_pos != -1:
            assert soul_pos < spec_pos, "SOUL (p10) 应在 SPEC (p65) 之前"

    def test_config_awareness_priority_order(self):
        pm = PromptManager()
        sp = pm.build(include=["GIT_MEMORY", "CONFIG_AWARENESS", "LANGUAGE_AWARENESS", "GIT_RULES"])
        result = to_string(sp)
        static_parts, dynamic_parts = split_sys_prompt_prefix(sp)

        git_memory_pos = result.find("Git") if "Git" in result else result.find("脏区")
        config_awareness_pos = result.find("## 配置自感知")
        language_awareness_pos = result.find("## 语言状态")
        git_rules_pos = result.find("## Git 提交规则")

        if git_memory_pos != -1 and config_awareness_pos != -1:
            assert git_memory_pos < config_awareness_pos, "GIT_MEMORY (p35) 应在 CONFIG_AWARENESS (p36) 之前"
        if config_awareness_pos != -1 and language_awareness_pos != -1:
            assert any("## 语言状态" in part for part in static_parts)
            assert any("## 配置自感知" in part for part in dynamic_parts)
        if language_awareness_pos != -1 and git_rules_pos != -1:
            assert language_awareness_pos < git_rules_pos, "LANGUAGE_AWARENESS (p37) 应在 GIT_RULES (p38) 之前"


class TestConfigDrivenSections:
    """配置驱动的静态章节测试"""

    @staticmethod
    def _make_config(name, path, priority=50, required=False, cache_break=False, description=""):
        """创建模拟 SectionConfig 对象（Pydantic 模型 duck-type）。"""
        class MockCfg:
            def __init__(self):
                self.name = name
                self.path = path
                self.priority = priority
                self.required = required
                self.cache_break = cache_break
                self.description = description
        return MockCfg()

    def test_create_sections_from_config_objects(self):
        """通过 create_default_sections 传入 config 列表创建静态章节。"""
        from core.prompt_manager.sections import create_default_sections
        from pathlib import Path

        project_root = Path(__file__).parent.parent
        static_root = project_root / "core" / "core_prompt"
        dynamic_root = project_root / "workspace" / "prompts"

        configs = [
            self._make_config("COMMON", "core/core_prompt/COMMON.md", priority=8, required=True, description="通用纪律"),
            self._make_config("SOUL", "core/core_prompt/SOUL.md", priority=10, required=True, description="稳定身份"),
            self._make_config("AGENTS", "AGENTS.md", priority=12, required=True, description="项目规则"),
        ]

        sections = create_default_sections(
            static_root, dynamic_root, project_root,
            section_configs=configs,
        )
        names = {s.name for s in sections}
        assert "COMMON" in names
        assert "SOUL" in names
        assert "AGENTS" in names
        # 动态章节仍应存在
        assert "TASK_CHECKLIST" in names
        assert "CODEBASE_MAP" in names
        assert "LANGUAGE_AWARENESS" in names
        assert "SESSION_TASK" in names
        assert "GIT_RULES" in names
        assert "ENV_INFO" in names

    def test_codebase_map_section_uses_own_prompt_manager_build_context(self, monkeypatch):
        from core.prompt_manager import codebase_map_builder
        from core.prompt_manager.sections import make_codebase_map_section
        from core.prompt_manager.types import BuildContext

        captured = {}

        def fake_get_codebase_map(*, force_refresh=False, current_goal=None, state_memory=None):
            captured.update(
                force_refresh=force_refresh,
                current_goal=current_goal,
                state_memory=state_memory,
            )
            return "agent-local map"

        monkeypatch.setattr(codebase_map_builder, "get_codebase_map", fake_get_codebase_map)
        context = BuildContext(
            current_goal="baseline self-edit goal",
            state_memory="baseline local state",
        )

        section = make_codebase_map_section(context)

        assert section.compute() == "agent-local map"
        assert section.cache_break is True
        assert captured == {
            "force_refresh": False,
            "current_goal": "baseline self-edit goal",
            "state_memory": "baseline local state",
        }

    def test_missing_file_not_registered(self):
        """配置指向不存在的文件时不注册该章节。"""
        from core.prompt_manager.sections import create_default_sections
        from pathlib import Path

        project_root = Path(__file__).parent.parent
        static_root = project_root / "core" / "core_prompt"
        dynamic_root = project_root / "workspace" / "prompts"

        configs = [
            self._make_config("GHOST", "core/core_prompt/NOT_EXISTS.md"),
        ]

        sections = create_default_sections(
            static_root, dynamic_root, project_root,
            section_configs=configs,
        )
        names = {s.name for s in sections}
        assert "GHOST" not in names, "不存在的文件不应注册章节"

    def test_empty_configs_still_registers_three_core_sections(self):
        """operator config 为空时三核心仍由代码保护注册。"""
        from core.prompt_manager.sections import create_default_sections
        from pathlib import Path

        project_root = Path(__file__).parent.parent
        static_root = project_root / "core" / "core_prompt"
        dynamic_root = project_root / "workspace" / "prompts"

        sections = create_default_sections(
            static_root, dynamic_root, project_root,
            section_configs=[],
        )
        names = {s.name for s in sections}
        assert {"COMMON", "SOUL", "AGENTS"} <= names
        assert "SPEC" not in names
        # 动态章节存在
        assert "TASK_CHECKLIST" in names
        assert "SESSION_TASK" in names
        assert "ENV_INFO" in names

    def test_missing_required_core_fails_closed(self, tmp_path):
        """三核心任一缺失时不能静默注册不完整基座。"""
        from core.prompt_manager.core_prompt_sources import CorePromptSourceError
        from core.prompt_manager.sections import create_default_sections

        core_root = tmp_path / "core" / "core_prompt"
        core_root.mkdir(parents=True)
        (core_root / "COMMON.md").write_text("COMMON", encoding="utf-8")
        (core_root / "SOUL.md").write_text("SOUL", encoding="utf-8")

        with pytest.raises(CorePromptSourceError) as exc_info:
            create_default_sections(
                core_root,
                tmp_path / "workspace" / "prompts",
                tmp_path,
                section_configs=[],
            )

        assert exc_info.value.missing_names == ("AGENTS",)

    def test_config_cannot_override_protected_core_metadata(self):
        """operator config 不能降低或改写三核心元信息。"""
        from core.prompt_manager.sections import create_default_sections
        from pathlib import Path

        project_root = Path(__file__).parent.parent
        static_root = project_root / "core" / "core_prompt"
        dynamic_root = project_root / "workspace" / "prompts"

        configs = [
            self._make_config("SOUL", "core/core_prompt/SOUL.md",
                              priority=99, required=True, description="自定义"),
        ]

        sections = create_default_sections(
            static_root, dynamic_root, project_root,
            section_configs=configs,
        )
        soul = next((s for s in sections if s.name == "SOUL"), None)
        assert soul is not None
        assert soul.priority == 10
        assert soul.required is True
        assert soul.description == "稳定身份、价值倾向与自我进化动力"

    def test_front_matter_is_not_runtime_source_of_truth(self, tmp_path):
        """Markdown 文件头不会覆盖 config/registry 中的 section 元信息。"""
        from core.prompt_manager.sections import make_file_section

        prompt_file = tmp_path / "PROMPT.md"
        prompt_file.write_text(
            "---\n"
            "name: WRONG\n"
            "priority: 999\n"
            "required: false\n"
            "description: should_not_win\n"
            "---\n"
            "\n"
            "# Real body\n",
            encoding="utf-8",
        )

        section = make_file_section(
            "RIGHT",
            prompt_file,
            priority=12,
            required=True,
            description="config_wins",
        )

        assert section.name == "RIGHT"
        assert section.priority == 12
        assert section.required is True
        assert section.description == "config_wins"
        assert section.compute() == "# Real body"

    def test_git_rules_section_summarizes_workflow(self):
        from core.prompt_manager.sections import make_git_rules_section
        from pathlib import Path

        project_root = Path(__file__).parent.parent
        section = make_git_rules_section(project_root)
        content = section.compute()

        assert content is not None
        assert "## Git 提交规则" in content
        assert "模板:" in content
        assert "反模式:" in content
        assert "Git 不是普通版本控制" not in content

    def test_git_rules_section_missing_file_degrades_cleanly(self, tmp_path):
        from core.prompt_manager.sections import make_git_rules_section

        section = make_git_rules_section(tmp_path)
        assert section.compute() is None


class TestFallbackDefaults:
    def test_fallback_defaults_include_stability_sections(self):
        pm = PromptManager()
        with patch("config.get_config", side_effect=RuntimeError("boom")):
            fallback = pm._load_default_sections_from_config()

        assert fallback == [
            "COMMON",
            "SOUL",
            "AGENTS",
            "PROTOCOL_ADAPTER",
            "RUNTIME_GOAL",
            "USER_PROFILE",
            "SPEC_DIGEST",
            "GIT_MEMORY",
            "RUNTIME_LOG_INDEX",
            "SESSION_TASK",
            "MEMORY",
            "LANGUAGE_AWARENESS",
            "CONFIG_AWARENESS",
            "ENV_INFO",
        ]


def _make_intent_alignment_packet(**overrides):
    """构造 IntentAlignmentPacket 测试投影（dict 形态，设计 §4.2 schema）。"""
    packet = {
        "schemaVersion": 1,
        "status": "clarifying",
        "confirmedRequirements": [
            {
                "point": "只改前端展示层，不动接口契约",
                "settledAt": "第 2 轮",
                "evidence": "后端别动",
            }
        ],
        "openQuestions": [
            {
                "id": "q2",
                "question": "表格数据超过一屏时要分页还是虚拟滚动？",
                "impactFork": "不问则布局与数据层实现直接分叉",
                "options": ["分页", "虚拟滚动", "你定"],
                "askedAt": None,
            }
        ],
        "clarifyHistory": [
            {
                "questionId": "q1",
                "question": "改哪部分？",
                "answer": "只动展示层",
                "settledAs": "改动范围仅 web/src/table",
            }
        ],
        "gate": {
            "action": "ask",
            "confidence": 0.7,
            "decidedBy": "rules",
            "reason": "规则预筛命中缺失量纲信号，交由本轮自判",
        },
        "budget": {"questionsAskedThisSession": 1, "maxQuestionsPerTurn": 3},
    }
    packet.update(overrides)
    return packet


class TestIntentAlignmentSection:
    """INTENT_ALIGNMENT 章节：注册、注入、渲染与注册集纪律（表 B1-B8）"""

    def test_b1_registered_and_empty_state_renders_none(self):
        pm = PromptManager()
        section = pm._sections.get("INTENT_ALIGNMENT")
        assert section is not None, "INTENT_ALIGNMENT 章节应已注册"
        # 元信息照 §4.5.1：priority 19、动态、不进缓存前缀、可 exclude、无能力位。
        assert section.priority == 19
        assert section.cache_break is True
        assert section.cache_prefix is False
        assert section.required is False
        assert section.capability_requirements == ()
        # packet 未注入 → compute 返回 None（空态零 token）。
        assert section.compute() is None

        pm.set_intent_alignment_packet(_make_intent_alignment_packet())
        content = section.compute()
        assert content is not None
        assert "## 意图对齐" in content
        assert "待澄清问题" in content

    def test_b1_aligned_packet_without_open_questions_renders_none(self):
        pm = PromptManager()
        pm.set_intent_alignment_packet({"status": "aligned", "openQuestions": []})
        assert pm._sections.get("INTENT_ALIGNMENT").compute() is None

    def test_b2_order_between_runtime_goal_and_task_checklist(self):
        pm = PromptManager()
        pm.set_runtime_goal_packet(
            RuntimeGoalPacket(
                goal="运行目标锚点A",
                source="对话入口",
                objective_type="user_request",
                allow_auto_continue=False,
                allow_file_writes=True,
                allow_git_commit=False,
                allow_evolution_transaction=False,
                allow_subagents=False,
                completion_standard="验证排序。",
                forbidden_actions=(),
            )
        )
        pm.set_intent_alignment_packet(_make_intent_alignment_packet())
        with patch("core.orchestration.task_planner.get_task_manager") as mock_tm:
            class FakeTaskManager:
                def get_active_tasks(self):
                    return "## 任务清单锚点"

            mock_tm.return_value = FakeTaskManager()
            result = to_string(
                pm.build(
                    include=[
                        "RUNTIME_GOAL",
                        "INTENT_ALIGNMENT",
                        "USER_PROFILE",
                        "TASK_CHECKLIST",
                    ]
                )
            )

        goal_pos = result.find("运行目标锚点A")
        intent_pos = result.find("## 意图对齐")
        task_pos = result.find("任务清单锚点")
        assert goal_pos != -1 and intent_pos != -1 and task_pos != -1
        assert goal_pos < intent_pos, "INTENT_ALIGNMENT 应位于 RUNTIME_GOAL 之后"
        assert intent_pos < task_pos, "INTENT_ALIGNMENT 应位于 TASK_CHECKLIST 之前"

    def test_b3_protected_floor_survives_and_exclude_wins(self):
        pm = PromptManager()
        pm.set_intent_alignment_packet(_make_intent_alignment_packet())
        default_text = to_string(pm.build())
        assert "## 意图对齐" in default_text
        excluded_text = to_string(pm.build(exclude=["INTENT_ALIGNMENT"]))
        assert "## 意图对齐" not in excluded_text

    def test_b4_packet_refresh_between_builds(self):
        pm = PromptManager()
        pm.set_intent_alignment_packet(_make_intent_alignment_packet())
        first = to_string(pm.build(include=["INTENT_ALIGNMENT"]))

        settled_v2 = _make_intent_alignment_packet(
            openQuestions=[],
            clarifyHistory=[
                {
                    "questionId": "q1",
                    "question": "改哪部分？",
                    "answer": "只动展示层",
                    "settledAs": "改动范围仅 web/src/table",
                },
                {
                    "questionId": "q2",
                    "question": "表格数据超过一屏时要分页还是虚拟滚动？",
                    "answer": "虚拟滚动",
                    "settledAs": "长列表用虚拟滚动",
                },
            ],
        )
        pm.set_intent_alignment_packet(settled_v2)
        second = to_string(pm.build(include=["INTENT_ALIGNMENT"]))

        assert "表格数据超过一屏时要分页还是虚拟滚动" in first
        assert "长列表用虚拟滚动" not in first
        assert "长列表用虚拟滚动" in second
        second_open_region = second.split("待澄清问题", 1)[1].split("澄清历史", 1)[0]
        assert "分页还是虚拟滚动" not in second_open_region

    def test_b5_intent_alignment_lands_in_dynamic_parts(self):
        pm = PromptManager()
        pm.set_intent_alignment_packet(_make_intent_alignment_packet())
        sp = pm.build(include=["INTENT_ALIGNMENT"])
        static_parts, dynamic_parts = split_sys_prompt_prefix(sp)
        assert not any("## 意图对齐" in part for part in static_parts)
        assert any("## 意图对齐" in part for part in dynamic_parts)

    def test_b6_registered_in_floor_but_not_fallback(self):
        # 注册集第 7 条自查：注册前已 grep——既有 floor 断言均为子集式成员
        # 断言（test_protected_floor_survives_include_override 等），无精确
        # 集合断言需要同步；fallback 全量断言（TestFallbackDefaults）不受影响。
        pm = PromptManager()
        assert "INTENT_ALIGNMENT" in pm._PROTECTED_FLOOR_SECTIONS
        assert "INTENT_ALIGNMENT" not in pm._FALLBACK_DEFAULT_SECTIONS

    def test_b8_settled_question_not_reasked_in_open_region(self):
        pm = PromptManager()
        packet = _make_intent_alignment_packet(
            openQuestions=[
                {
                    "id": "q3",
                    "question": "需要支持导出 Excel 吗？",
                    "impactFork": "决定是否引入导出依赖",
                    "options": [],
                    "askedAt": None,
                }
            ],
        )
        pm.set_intent_alignment_packet(packet)
        content = pm._sections.get("INTENT_ALIGNMENT").compute()
        assert content is not None
        assert "禁止重复追问" in content
        assert "改动范围仅 web/src/table" in content
        open_region = content.split("待澄清问题", 1)[1].split("澄清历史", 1)[0]
        assert "改哪部分" not in open_region
        assert "需要支持导出 Excel 吗" in open_region


# ═══════════════════════════════════════════════════════════════════════════════
# 跨轮稳定段渲染缓存（指纹键控）
# ═══════════════════════════════════════════════════════════════════════════════


def _make_stable_goal_packet(goal: str, max_calls: int = 12) -> RuntimeGoalPacket:
    return RuntimeGoalPacket(
        goal=goal,
        source="test",
        objective_type="execute",
        allow_auto_continue=False,
        allow_file_writes=False,
        allow_git_commit=False,
        allow_evolution_transaction=False,
        allow_subagents=False,
        completion_standard="证据闭合即收束",
        max_calls_per_turn=max_calls,
    )


def _patch_section_compute(pm: PromptManager, name: str):
    """把指定章节的 compute 替换为带调用计数的原 compute，返回计数列表。"""
    import threading as _threading
    from dataclasses import replace as _dc_replace

    section = pm._sections[name]
    calls: list[int] = []
    lock = _threading.Lock()
    original_compute = section.compute

    def counting_compute():
        with lock:
            calls.append(1)
        return original_compute()

    pm._sections[name] = _dc_replace(section, compute=counting_compute)
    return calls


class TestStableSectionRenderCache:
    """跨轮稳定段指纹缓存：命中等价、输入失效、并发安全、有界容量"""

    def test_second_build_hits_and_is_byte_identical(self):
        pm = PromptManager()
        pm.set_runtime_goal_packet(_make_stable_goal_packet("验证稳定段缓存命中"))
        pm.set_intent_alignment_packet(_make_intent_alignment_packet())
        goal_calls = _patch_section_compute(pm, "RUNTIME_GOAL")
        intent_calls = _patch_section_compute(pm, "INTENT_ALIGNMENT")

        first = to_string(pm.build())
        assert pm.last_build_stable_cache["all_hit"] is False
        assert set(pm.last_build_stable_cache["miss_sections"]) >= {
            "RUNTIME_GOAL",
            "INTENT_ALIGNMENT",
        }

        second = to_string(pm.build())
        assert second == first, "命中产物必须与全量重建逐字节相同"
        assert pm.last_build_stable_cache["all_hit"] is True
        assert "RUNTIME_GOAL" in pm.last_build_stable_cache["hit_sections"]
        assert "INTENT_ALIGNMENT" in pm.last_build_stable_cache["hit_sections"]
        # 命中轮不再触发底层 compute（第三轮仍命中，计数不增长）
        third = to_string(pm.build())
        assert third == first
        assert len(goal_calls) == 1
        assert len(intent_calls) == 1

    def test_input_change_invalidates_only_affected_section(self):
        pm = PromptManager()
        pm.set_runtime_goal_packet(_make_stable_goal_packet("目标甲"))
        first = to_string(pm.build())
        assert "目标甲" in first

        pm.set_runtime_goal_packet(_make_stable_goal_packet("目标乙"))
        second = to_string(pm.build())
        assert "目标乙" in second and "目标甲" not in second
        stats = pm.last_build_stable_cache
        assert "RUNTIME_GOAL" in stats["miss_sections"]
        assert "INTENT_ALIGNMENT" in stats["hit_sections"]

        third = to_string(pm.build())
        assert third == second
        assert pm.last_build_stable_cache["all_hit"] is True

    def test_spec_digest_invalidates_on_budget_change(self):
        pm = PromptManager()
        pm.set_runtime_goal_packet(_make_stable_goal_packet("预算不变", max_calls=12))
        pm.build()
        pm.build()
        assert "SPEC_DIGEST" in pm.last_build_stable_cache["hit_sections"]

        pm.set_runtime_goal_packet(_make_stable_goal_packet("预算不变", max_calls=7))
        pm.build()
        assert "SPEC_DIGEST" in pm.last_build_stable_cache["miss_sections"]

    def test_unkeyable_packet_bypasses_cache_without_breaking_build(self):
        pm = PromptManager()
        pm.set_runtime_goal_packet(object())
        result = to_string(pm.build())
        stats = pm.last_build_stable_cache
        # 不可投影 packet：RUNTIME_GOAL/SPEC_DIGEST 不进缓存（宁可不缓存）
        assert "RUNTIME_GOAL" not in stats["hit_sections"]
        assert "RUNTIME_GOAL" not in stats["miss_sections"]
        assert result  # 构建本身不受影响

    def test_mixed_variable_segments_stay_byte_equivalent(self):
        """变量段（MEMORY）不进缓存键也不破坏命中段的字节等价。"""
        from core.web.services import runtime_scene_service

        fixed_scene_index = "## 最近运行场景\n- scene-1"
        pm = PromptManager()
        fresh_pm = PromptManager()
        state_a = "### 状态记忆\n- 轮次A 的状态"
        state_b = "### 状态记忆\n- 轮次B 的状态，内容不同"

        with patch.object(
            runtime_scene_service,
            "build_runtime_scene_prompt_index",
            return_value=fixed_scene_index,
        ):
            pm.set_runtime_goal_packet(_make_stable_goal_packet("混排等价验证"))
            fresh_pm.set_runtime_goal_packet(_make_stable_goal_packet("混排等价验证"))

            turn_a_cached = to_string(pm.build(state_memory=state_a))
            turn_a_fresh = to_string(fresh_pm.build(state_memory=state_a))
            assert turn_a_cached == turn_a_fresh

            turn_b_cached = to_string(pm.build(state_memory=state_b))
            turn_b_fresh = to_string(fresh_pm.build(state_memory=state_b))
            assert turn_b_cached == turn_b_fresh
            assert turn_a_cached != turn_b_cached  # 变量段真实生效

            # 变量段变化不拖垮稳定段：稳定段在缓存管理器内持续命中
            assert "RUNTIME_GOAL" in pm.last_build_stable_cache["hit_sections"]
            assert pm.last_build_stable_cache["miss_sections"] == []

    def test_concurrent_same_key_builds_are_safe_and_identical(self):
        import threading

        pm = PromptManager()
        pm.set_runtime_goal_packet(_make_stable_goal_packet("并发同键构建"))
        goal_calls = _patch_section_compute(pm, "RUNTIME_GOAL")

        barrier = threading.Barrier(4)
        results: list[str] = []
        errors: list[Exception] = []
        results_lock = threading.Lock()

        def worker():
            try:
                barrier.wait(timeout=10)
                text = to_string(pm.build())
                with results_lock:
                    results.append(text)
            except Exception as exc:  # pragma: no cover - 汇集到断言
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        assert errors == []
        assert len(results) == 4
        assert len(set(results)) == 1, "并发同键构建产物必须逐字节一致"
        # 缓存竞态允许重复 compute，但结果确定；后续构建必须全命中
        assert len(goal_calls) <= 4
        pm.build()
        assert pm.last_build_stable_cache["all_hit"] is True

    def test_invalidate_cache_clears_stable_render_cache(self):
        pm = PromptManager()
        pm.set_runtime_goal_packet(_make_stable_goal_packet("失效链路验证"))
        pm.build()
        pm.build()
        assert pm.last_build_stable_cache["all_hit"] is True

        pm.invalidate_cache()  # 全部清除，含稳定段缓存
        goal_calls = _patch_section_compute(pm, "RUNTIME_GOAL")
        pm.build()
        assert "RUNTIME_GOAL" in pm.last_build_stable_cache["miss_sections"]
        assert len(goal_calls) == 1

    def test_registry_change_bumps_fingerprint_generation(self):
        pm = PromptManager()
        pm.set_runtime_goal_packet(_make_stable_goal_packet("注册代数验证"))
        pm.build()
        pm.build()
        assert pm.last_build_stable_cache["all_hit"] is True
        generation_before = pm._registry_generation

        pm.register(
            SystemPromptSection(
                name="EXTRA_TEST",
                compute=lambda: "- 额外章节",
                priority=95,
            )
        )
        assert pm._registry_generation == generation_before + 1
        pm.build()
        # 注册代数变化 → 指纹变化 → 必须重算，不允许旧指纹命中
        assert pm.last_build_stable_cache["all_hit"] is False


class TestStableSectionRenderCacheUnit:
    """StableSectionRenderCache 数据结构级行为"""

    def test_lru_capacity_eviction(self):
        from core.prompt_manager.prompt_manager import StableSectionRenderCache

        cache = StableSectionRenderCache(capacity=2)
        hit, _ = cache.get(("A", "fp"))
        assert hit is False
        cache.put(("A", "fp"), "a")
        cache.put(("B", "fp"), "b")
        hit_a, value_a = cache.get(("A", "fp"))
        assert hit_a and value_a == "a"
        cache.put(("C", "fp"), "c")  # 容量满，淘汰最旧的 ("B", "fp")
        hit_b, _ = cache.get(("B", "fp"))
        assert hit_b is False
        hit_c, value_c = cache.get(("C", "fp"))
        assert hit_c and value_c == "c"
        stats = cache.stats()
        assert stats["entries"] == 2 and stats["capacity"] == 2


class TestSourceFingerprintMemo:
    """_source_fingerprint_digest 身份备忘录：命中字节等价、变异失效、LRU、monkeypatch 敏感"""

    @staticmethod
    def _full_digest(source):
        from core.prompt_manager import prompt_manager as pm_mod

        return pm_mod._fingerprint_digest(pm_mod._project_cache_input(source))

    def test_same_object_hits_with_byte_identical_digest(self):
        from core.prompt_manager.prompt_manager import _SourceFingerprintMemo

        memo = _SourceFingerprintMemo()
        packet = _make_stable_goal_packet("同对象命中")
        first = memo.digest_for(packet)
        assert first == self._full_digest(packet)
        second = memo.digest_for(packet)
        assert second == first, "同对象命中返回的 digest 必须与全量计算逐位一致"
        stats = memo.stats()
        assert stats["hits"] == 1 and stats["misses"] == 1

    def test_replaced_object_misses_with_new_digest(self):
        import dataclasses

        from core.prompt_manager.prompt_manager import _SourceFingerprintMemo

        memo = _SourceFingerprintMemo()
        packet_a = _make_stable_goal_packet("目标甲")
        packet_b = dataclasses.replace(packet_a, goal="目标乙")
        digest_a = memo.digest_for(packet_a)
        digest_b = memo.digest_for(packet_b)
        assert digest_a == self._full_digest(packet_a)
        assert digest_b == self._full_digest(packet_b)
        assert digest_b != digest_a, "内容变化的 packet 必须产出新指纹"
        stats = memo.stats()
        assert stats["misses"] == 2 and stats["hits"] == 0

    def test_mutable_graph_never_serves_stale_digest(self):
        from core.prompt_manager.prompt_manager import _SourceFingerprintMemo

        memo = _SourceFingerprintMemo()
        packet = {"goal": "v1", "items": ["a", "b"]}
        first = memo.digest_for(packet)
        assert first == self._full_digest(packet)
        packet["goal"] = "v2"  # 原地变异
        second = memo.digest_for(packet)
        assert second == self._full_digest(packet), "变异后必须反映新内容"
        assert second != first
        assert memo.stats()["hits"] == 0, "可变图不入身份备忘录，不允许 stale 命中"

    def test_lru_capacity_eviction_recomputes_same_value(self):
        from core.prompt_manager.prompt_manager import _SourceFingerprintMemo

        memo = _SourceFingerprintMemo(capacity=1)
        packet_a = _make_stable_goal_packet("甲")
        packet_b = _make_stable_goal_packet("乙")
        digest_a = memo.digest_for(packet_a)
        memo.digest_for(packet_b)  # 淘汰 packet_a
        assert memo.stats()["entries"] == 1
        digest_a_again = memo.digest_for(packet_a)  # 被淘汰 → 重算
        assert digest_a_again == digest_a, "淘汰重算必须与原值逐位一致"
        stats = memo.stats()
        assert stats["misses"] == 3 and stats["hits"] == 0

    def test_monkeypatched_digest_fn_bypasses_memo(self, monkeypatch):
        from core.prompt_manager import prompt_manager as pm_mod

        memo = pm_mod._SourceFingerprintMemo()
        packet = _make_stable_goal_packet("patch 敏感")
        baseline = memo.digest_for(packet)
        assert baseline == self._full_digest(packet)

        monkeypatch.setattr(
            pm_mod, "_fingerprint_digest", lambda projection: "patched-digest"
        )
        assert memo.digest_for(packet) == "patched-digest", (
            "callable 被替换后不得用旧值命中"
        )
        monkeypatch.undo()
        assert memo.digest_for(packet) == self._full_digest(packet)

    def test_unprojectable_source_stays_none_and_not_cached(self):
        from core.prompt_manager.prompt_manager import _SourceFingerprintMemo

        memo = _SourceFingerprintMemo()
        assert memo.digest_for(object()) is None
        assert memo.digest_for(object()) is None
        assert memo.digest_for(None) == self._full_digest(None)
        assert memo.stats()["entries"] == 1  # None 可投影且身份稳定

    def test_stable_section_fingerprints_byte_equivalent_via_memo(self):
        from core.prompt_manager import prompt_manager as pm_mod

        pm = PromptManager()
        pm.set_runtime_goal_packet(_make_stable_goal_packet("端到端等价"))
        fingerprints = pm._stable_section_fingerprints()
        packet = pm.get_runtime_goal_packet()
        assert fingerprints["RUNTIME_GOAL"] == (
            "v1",
            pm._registry_generation,
            self._full_digest(packet),
        )
        again = pm._stable_section_fingerprints()
        assert again == fingerprints, "命中路径指纹必须与首算逐位一致"
        assert pm_mod._FINGERPRINT_MEMO.stats()["hits"] >= 1
