import os
import copy
import hashlib
import json
import sys
import time
import threading
import traceback
import re
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any
from uuid import uuid4
from collections.abc import Mapping
# 添加项目根目录到 Python 路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ============================================================================
# 导入配置
# ============================================================================
from config import AppConfig
from config.settings import get_config

# ============================================================================
# 导入日志模块
# ============================================================================
from core.logging.logger import debug as _debug_logger
from core.logging.unified_logger import logger
from core.logging.setup import setup_logging, print_evolution_time as _print_evolution_time_core

# ============================================================================
# 导入核心模块（Core First）
# ============================================================================
from core.infrastructure.state import AgentState, get_state_manager
from core.infrastructure.event_bus import get_event_bus
from core.infrastructure.tool_result import truncate_result  # noqa: F401
from core.infrastructure.tool_result import (
    compact_tool_output_for_diagnosis,
    infer_result_from_tool_outputs,
    RuntimeToolMetadata,
)
from core.infrastructure.security import get_security_validator
from core.infrastructure.agent_session import get_session_state
from core.infrastructure.tool_executor import get_tool_executor
from core.infrastructure.git_memory import get_git_memory_service
from core.infrastructure.llm_utils import (
    build_cacheable_system_prefix_message,
    build_dynamic_system_context_message,
    build_system_message,
    extend_system_message_cacheable_prefix,
    is_dynamic_system_context_message,
    is_volatile_system_context_message,
    MAX_CONSECUTIVE_FAILURES,
    parse_tool_args,
    plan_llm_recovery,
)
from core.orchestration.turn_status_bar import (
    build_turn_status_bar_message,
    collect_turn_status_snapshot,
    strip_turn_status_bar_messages,
    upsert_turn_status_bar_message,
)
from core.orchestration.verify_on_stop import reset_verify_on_stop_turn, take_verify_finish
from core.orchestration.context_input_metering import estimate_context_input_tokens
from core.runtime_status_flags import is_runtime_status_inject_enabled
from core.infrastructure.cli_utils import create_config_from_args, parse_args, should_launch_workbench
from core.infrastructure.boot_pipeline import (
    configure_console_encoding,
    initialize_ui_for_run,
    run_agent_main,
    run_preflight_doctor,
    set_ui_test_mode,
)

# LangChain 核心组件
from langchain_core.messages import AIMessage, AIMessageChunk, SystemMessage, ToolMessage

from core.infrastructure.runtime_input import (
    build_chat_user_message,
    build_chat_user_multimodal_message,
    build_chat_guidance_message,
    build_external_request_message,
    build_runtime_notice_message,
)
from core.evaluation.chat_dataset_capture import ChatDatasetCaptureService
from core.evaluation.chat_segmenter import ChatTurnRecord
from core.chat.chat_result_contract import build_chat_coding_result_contract
from core.chat.microcompact import (
    apply_micro_compact_projection,
    empty_micro_compact_state,
    micro_compact_trigger_tokens,
)
from core.chat.microcompact_anchor import (
    estimate_tokens_with_anchor,
    load_provider_usage_anchor,
)
from core.chat.model_messages import normalize_model_messages
from core.orchestration.output_boundary import sanitize_assistant_visible_text
from core.orchestration.cache_diagnostics import (
    build_llm_usage_from_observation,
    build_runtime_cache_composition,
    build_runtime_context_composition,
)

from core.llm import (
    LLMError,
    LLMInvocationContext,
    discover_model,
    doctor_llm_profile,
    doctor_model_library,
    get_llm_client,
    invoke_llm,
    stream_llm,
)
from core.llm.client import (
    MAX_OUTPUT_TOKENS_OVERRIDE_METADATA_KEY,
    current_llm_status_context,
    llm_cancel_context,
)
from core.llm.answer_channel_guard import build_answer_channel_guard
from core.llm.invocation import invoke_llm_outcome, run_streaming_llm_outcome
from core.llm.legacy_xml_tool_decoder import canonical_outcome_from_message, canonicalize_legacy_xml_outcome
from core.llm.semantic_messages import InvocationScope
from core.llm.payload_builder import prompt_cache_partition_scope
from core.llm.agent_runtime import (
    AGENT_LLM_SLOT_MENTAL_MODEL,
    AGENT_LLM_SLOT_SUBAGENT_EXECUTION,
    AGENT_LLM_SLOT_SUMMARY,
    AgentLlmResolutionError,
    normalize_agent_llm_bindings,
    resolve_agent_llm,
)


# A supervised Judge only returns a compact evidence-based verdict.  Its output
# budget stays local to that turn, so operator model profiles remain unchanged.
SUPERVISED_JUDGE_MAX_OUTPUT_TOKENS = 8_192

# 导入工具
from tools import Key_Tools
from tools.token_manager import (
    EnhancedTokenCompressor,
    estimate_messages_tokens,
    estimate_messages_tokens_for_threshold,
    estimate_messages_tokens_with_tool_payloads,
    estimate_tokens_precise,
    is_compression_requested,
    compression_request_source,
    consume_compression_request,
    request_compression,
)
# Provider context-limit recovery: one retry per turn, bounded per session.
_MAX_PROVIDER_CONTEXT_COMPRESSION_RETRIES = 2
# 会话级 LLM 路由 fallback 粘性（C4）：一次 send 内生效的 fallback 切换在本
# agent runtime 会话内跨 send 保持，后续 send 起始即直发 fallback，不再逐
# send 重烧主路由重试预算。fallback 连续成功送满该阈值后的下一个 send 回到
# 主路由做恢复探测：主路由已恢复则粘性复位完成，仍故障则一次重试预算后重新
# 切换。粘性是会话内存状态，不跨重启持久化（journal 只做审计镜像）。
_LLM_ROUTE_FALLBACK_RECOVERY_PROBE_SENDS = 10
# Send-path timing anchors (TTFT dark zone). C-preflight anchors (seed/
# todo-restore/status-bar/threshold/llm-log + loop head/guidance/compression
# gate) ride agent.llm_preflight.completed; route-side anchors (reconcile/
# invoke-prep + E-segment invoke prep) lag by one send and ride the dedicated
# agent.llm_send.route_timing tail event — runtime scene events cap fields at
# MAX_TELEMETRY_FIELD_ITEMS (24), which the combined key set would overflow.
# The final send's unreported values are flushed by agent.llm_send.final_timing
# at turn end.
_TURN_SEND_TIMING_ANCHOR_KEYS = frozenset(
    {
        "seedHistoryMs",
        "todoRestoreMs",
        "turnStatusBarMs",
        "thresholdEstimateMs",
        "llmRequestLogMs",
        "iterationHeadMs",
        "guidanceRebindMs",
        "compressionGateMs",
        "preflightTelemetryMs",
        "reconcileMs",
        "ledgerLoadMs",
        "invokePrepMs",
        "invokeSetupMs",
        "llmRouteBindMs",
        "invocationContextMs",
        "routeCaptureMs",
        "llmRouteAttemptEventMs",
        "streamHandoffMs",
    }
)
# Anchors measured before the send-gate telemetry block; they ride the same
# send's agent.llm_preflight.completed event (≤24 fields with the base fields).
_TURN_SEND_PREFLIGHT_ANCHOR_KEYS = frozenset(
    {
        "seedHistoryMs",
        "todoRestoreMs",
        "turnStatusBarMs",
        "thresholdEstimateMs",
        "llmRequestLogMs",
        "iterationHeadMs",
        "guidanceRebindMs",
        "compressionGateMs",
    }
)
# Anchors measured after the preflight event of the send they describe
# (reconcile + invoke-side prep); they lag one send on
# agent.llm_send.route_timing and flush via final_timing on the last send.
_TURN_SEND_ROUTE_ANCHOR_KEYS = frozenset(
    {
        "reconcileMs",
        "ledgerLoadMs",
        "invokePrepMs",
        "invokeSetupMs",
        "llmRouteBindMs",
        "invocationContextMs",
        "routeCaptureMs",
        "llmRouteAttemptEventMs",
        "streamHandoffMs",
        "preflightTelemetryMs",
    }
)
from tools.compression_strategy import (
    CompressionLevel,
    CompressionStrategy,
    CompressionThresholds,
    get_compression_strategy,
)
from tools.memory_tools import get_current_goal
from tools.rebirth_tools import handle_restart_request  # noqa: F401


# 导入 CLI UI
from core.ui.cli_ui import get_ui, ui_error
from core.ui.workbench import AgentWorkbenchShell
from core.ui.token_display import print_tokens
from core.prompt_manager import (
    build_restart_focus_state_memory,
    build_state_memory_key,
    compose_state_memory,
    get_prompt_manager,
    to_string,
)
from core.prompt_manager.core_prompt_sources import CORE_PROMPT_NAMES
from core.prompt_manager.provider_adapters import (
    build_prompt_assembly_context,
    build_protocol_adapter_section,
    runtime_goal_capabilities,
    client_supports_tool_calling,
)
from core.prompt_manager.task_analyzer import get_task_analyzer
from core.orchestration.evolution_lifecycle import (
    is_full_evolution_goal,
    is_restart_focused_goal,
)
from core.orchestration.agent_modes import (
    AgentMode,
    ModePolicy,
    normalize_agent_mode,
    resolve_mode_policy,
)
from core.orchestration.runtime_goal import build_runtime_goal_packet
from core.orchestration.round_state import RoundStateController
from core.orchestration.response_processor import ResponseProcessor, ResponseProcessingResult
from core.orchestration.response_surface import ResponseSurfaceController
from core.orchestration.turn_outcome import LifecycleDecision, TurnOutcomeController
from core.orchestration.tool_lifecycle import ToolLifecycleBridge
from core.orchestration.context_engine import build_agent_context
from core.orchestration.subagent_roles import extract_subagent_primary_goal
from core.llm.reasoning_extractor import (
    ThinkTagStreamParser,
    extract_reasoning_text,
    strip_think_tag_reasoning,
)
from core.infrastructure.mental_model import get_mental_model
from core.infrastructure.feature_gate import resolve_feature_decision
from core.mental_model_flags import is_mental_model_enabled

# 导入宠物系统
from core.pet_system import get_pet_system

# 进化测试提示
EVOLUTION_TEST_PROMPT = "制定重启任务，然后对重启任务打勾，然后运行 `trigger_self_restart_tool` 重启你自己。"

from core.orchestration.agent_runtime_bindings import (
    SUBAGENT_RESULT_MARKER,
    _CORE_CHAT_TOOL_NAMES,
    _SAFE_LLM_ERROR_DIAGNOSTIC_DETAIL_KEYS,
    _SESSION_CHAT_PROMPT_GOAL,
    _STALL_SIGNAL_THRESHOLDS,
    _TOOL_SURFACE_GROUPS,
    _agent_api_key_diagnostic,
    _can_reuse_initial_prompt,
    _can_reuse_system_prompt,
    _compact_one_line,
    _context_compression_trigger_source,
    _format_missing_api_key_error,
    _format_tool_result_replacement_summary,
    _llm_effective_route_id,
    _llm_effective_route_identity,
    _llm_route_trace_fields,
    _message_content,
    _message_role,
    _normalize_goal_from_chat_history,
    _provider_rejected_responses_continuation,
    _record_agent_scene_event,
    _record_agent_tool_surface_event as _record_agent_tool_surface_event_core,
    _record_llm_route_success as _record_llm_route_success_core,
    _reset_stall_signal_reported,
    _runtime_agent_binding_from_env,
    _runtime_agent_llm_bindings_from_env,
    _runtime_mental_model_override_from_env,
    _safe_llm_error_diagnostic_details,
    _safe_turn_runtime_metadata,
    _stall_signal_threshold_events,
    _turn_runtime_from_env,
)
from core.orchestration.turn_carryover import (
    deserialize_turn_messages,
    serialize_turn_message,
    serialize_turn_messages,
)
from core.orchestration.turn_compression import (
    STOP_REASON_EMERGENCY_COMPRESSION,
    STOP_REASON_ITERATION_LIMIT,
    build_context_compression_notice,
    compress_turn_messages,
    evaluate_context_budget_preflight,
)
from core.orchestration.turn_diagnostics import (
    build_llm_invocation_context,
    publish_llm_retry_status,
    record_turn_cache_diagnostics,
    report_round_state_stall_signals,
)
from core.orchestration.tool_authorization_binding import (
    guard_restart_focus_tool,
    hidden_tool_call_message,
    is_tool_visible_to_agent,
    materialize_authorized_tools,
    resolve_turn_authorization,
    restart_allowed_tool_names,
)
from core.orchestration import dev_tool_lazy_loading
from core.orchestration.turn_message_assembly import (
    TurnJournalReplayError,
    assemble_prepared_turn_messages,
    canonical_compaction_checkpoint_kwargs,
    current_turn_has_journal_conversation_layer,
    insert_pending_volatile_context_messages,
    ledger_conversation_fingerprint_for_messages,
    normalize_seeded_tool_calls,
    reconcile_chat_messages_with_ledger,
    refresh_system_prefix_on_messages,
    replay_current_turn_messages,
    sanitize_seeded_chat_content,
)
from core.orchestration.turn_llm_adapter import (
    AgentLlmTurnHooks,
    invoke_agent_llm_turn,
)
from core.orchestration.turn_stop_signal import bind_stop_probe


def _record_llm_route_success(*args, **kwargs):
    # Removal: drop when tests stop patching agent._record_agent_scene_event.
    if "recorder" not in kwargs:
        kwargs["recorder"] = _record_agent_scene_event
    return _record_llm_route_success_core(*args, **kwargs)


def _record_agent_tool_surface_event(*args, **kwargs):
    # Removal: drop when tests stop patching agent._record_agent_scene_event.
    if "recorder" not in kwargs:
        kwargs["recorder"] = _record_agent_scene_event
    return _record_agent_tool_surface_event_core(*args, **kwargs)


class TurnStopRequested(Exception):
    """Raised when the active single turn received a web stop request."""


class TurnGuidanceRequested(TurnStopRequested):
    """Raised when mid-stream operator guidance must cut the model stream."""


TURN_GUIDANCE_CANCEL_REASON = "guidance_requested"


class TurnPauseRequested(Exception):
    """Raised at a run_loop step boundary when a boundary pause is pending.

    Unlike a stop, a pause is never observed inside a model call or a tool
    call: only the run_loop boundaries raise it, so in-flight provider
    streams and tool executions always finish before the turn pauses.
    """

# ============================================================================
# Agent Runtime 主类
# ============================================================================

class AgentRuntime:
    """
    聊天、监督进化与自主进化共用的 Agent 运行时

    使用 ReAct 风格的执行内核，由 ModePolicy 决定上下文与模式分派。
    仅 self_evolution 模式允许 run() 连续自主运行。
    """

    def __init__(
        self,
        config: Optional[AppConfig] = None,
        mode: Optional[str] = None,
        workspace_path: Optional[str] = None,
        runtime_agent_binding: Optional[Dict[str, Any]] = None,
    ) -> None:
        """初始化 Agent 实例"""
        self._owned_llm_clients: Dict[int, Any] = {}
        self._owned_llm_clients_lock = threading.RLock()
        self._llm_close_lock = threading.Lock()
        self._agent_llm_client_cache: Dict[tuple[str, str, str], Any] = {}
        self._base_llm_client_cache_key: tuple[str, str, str] | None = None
        self.config = config or get_config()
        self.runtime_agent_binding = _runtime_agent_binding_from_env(runtime_agent_binding)
        self._runtime_agent_llm_resolution = None
        self._apply_runtime_agent_profile_binding()
        self._apply_runtime_agent_llm_slot_binding()
        self.name = self.config.agent.name
        self.mode = normalize_agent_mode(mode or getattr(self.config.agent, "default_mode", None))
        self.mode_policy = resolve_mode_policy(self.mode, self.config)

        # API Key 检查
        self.api_key = self.config.get_api_key()
        if not self.api_key:
            provider = self.config.llm.get_provider(role="primary")
            if provider.requires_api_key:
                diagnostic = _agent_api_key_diagnostic(self.config)
                _record_agent_scene_event(
                    "startup",
                    "agent.api_key.missing",
                    message="Agent startup blocked because the selected LLM route has no API key.",
                    level="error",
                    outcome="failed",
                    fields={
                        **diagnostic,
                        "agentId": str(self.runtime_agent_binding.get("agentId") or "").strip(),
                        "requestedLlmSlot": str(self.runtime_agent_binding.get("llmSlot") or "dialogue").strip()
                        or "dialogue",
                    },
                )
                raise ValueError(_format_missing_api_key_error(diagnostic))
        self.config.set_api_key(self.api_key or "")

        # 创建主要工具
        llm_facing_tools = Key_Tools.create_llm_facing_tools()
        authorization_report = self._resolve_tool_authorization(llm_facing_tools)
        self.key_tools = self._materialize_authorized_tools(llm_facing_tools, authorization_report)
        self._tool_authorization_decision_fingerprint = str(
            getattr(getattr(authorization_report, "decision", None), "decision_fingerprint", "") or ""
        ).strip()
        self.key_tool_maps = {tool.name for tool in self.key_tools}
        self._key_tool_map = {
            tool.name: tool for tool in self.key_tools if getattr(tool, "name", "")
        }
        _record_agent_tool_surface_event(sorted(self.key_tool_maps))
        # Only the Launcher personal assistant delays DEV_TOOLS schemas, and only
        # when the loader tool is actually authorized. Ordinary agents,
        # session agents, knowledge stewards and Workbench assistants keep the
        # exact prior binding behavior.
        self._lazy_dev_tools_enabled = bool(
            dev_tool_lazy_loading.lazy_dev_tool_loading_enabled()
            and dev_tool_lazy_loading.LAUNCHER_DEV_TOOLBOX_TOOL_NAME in self.key_tool_maps
        )
        self._bound_llm_cache: Dict[str, Any] = {}
        self._context_compression_policy: Dict[str, Any] = {}
        self._compression_strategy: Optional[CompressionStrategy] = None

        # 模型动态发现
        self._effective_max_token_limit = self._init_model_discovery()
        self._apply_runtime_agent_context_compression_policy()
        # LLM 初始化（使用工厂）
        self._init_llm()
        # Token 压缩器
        self._init_token_compressor()
        # Prompt 管理器
        self.prompt_manager = get_prompt_manager()

        # 全局状态
        self.global_recent_actions = []
        self.global_consecutive_count = 0
        self._self_modified = False
        self.start_time = datetime.now()

        # 压缩追踪
        self._compression_count_this_turn = 0
        self._last_compression_iteration = 0
        self._compression_min_iteration_gap = 2
        # Provider context-limit recovery: one compression retry per turn,
        # bounded across the session so a provider that keeps rejecting the
        # compressed context cannot replay forever.
        self._context_compression_retry_used = False
        self._provider_context_compression_retries = 0

        # 网络退避追踪
        self._last_turn_failed = False
        self._consecutive_failed_turns = 0

        # 工作区域
        project_root = os.path.dirname(os.path.abspath(__file__))
        from core.infrastructure.native_runtime import is_launcher_assistant_process, assistant_native_root
        if is_launcher_assistant_process():
            project_root = str(assistant_native_root())
        self.project_root = project_root
        if workspace_path:
            candidate_workspace = Path(workspace_path)
            if not candidate_workspace.is_absolute():
                candidate_workspace = Path(project_root) / candidate_workspace
            self.workspace_path = str(candidate_workspace.resolve())
        else:
            workspace_dir = getattr(self.config.agent, 'workspace', 'workspace')
            self.workspace_path = os.path.join(project_root, workspace_dir)
        os.makedirs(self.workspace_path, exist_ok=True)

        # 核心组件
        self.state_manager = get_state_manager()
        self.event_bus = get_event_bus()
        self.tool_executor = get_tool_executor()
        set_cancel_checker = getattr(self.tool_executor, "set_cancel_checker", None)
        if callable(set_cancel_checker):
            set_cancel_checker(self._current_turn_stop_reason, owner=self)
        self.security_validator = get_security_validator(project_root)
        self.git_memory = get_git_memory_service()
        self.tool_lifecycle = ToolLifecycleBridge(
            tool_executor_execute=self.tool_executor.execute,
            tool_guard=self._guard_tool_execution,
            tool_result_observer=self._remember_tool_output,
            runtime_metadata_observer=self._remember_runtime_tool_metadata,
            post_close_action_pending=self._expects_restart_after_transaction_close,
            self_modified=self._self_modified,
        )
        self.response_processor = ResponseProcessor()

        # 心智模型（元认知引擎 — 必须在 EventBus 之后初始化）
        self.mental_model = get_mental_model(workspace_root=self.workspace_path)
        mental_model_decision = resolve_feature_decision(
            "mental_model",
            config=self.config,
        )
        _record_agent_scene_event(
            "startup",
            "agent.feature.decision",
            message="已解析心智模型可信配置。",
            fields=mental_model_decision.log_fields(),
        )
        if mental_model_decision.effective_enabled:
            self.mental_model.set_shared_llm(
                self._get_llm_for_agent_slot(
                    AGENT_LLM_SLOT_MENTAL_MODEL,
                    disable_tools=True,
                )
                or self.llm_with_tools
            )

        self._system_prompt_written = False
        self._last_runtime_state_memory = ""
        self._last_runtime_state_memory_key = ""
        self._carryover_state_memory = ""
        self._pending_lifecycle_action: Optional[str] = None
        self._last_llm_error_category: Optional[str] = None
        self._last_llm_error_retryable: bool = False
        self._last_llm_recovery_action: Optional[str] = None
        self._last_llm_error_message: str = ""
        self._last_llm_error_details: Dict[str, Any] = {}
        self._last_llm_failure_attempts: int = 0
        self._last_llm_failure_max_attempts: int = 0
        self._last_visible_response_text: str = ""
        self._last_response_tool_calls: int = 0
        self._recent_tool_outputs: List[str] = []
        self._recent_tool_records: List[Dict[str, Any]] = []
        self._active_goal: str = ""
        self._active_turn_messages: Optional[List[Any]] = None
        self._active_turn_goal: str = ""
        self._active_turn_identity: str = ""
        self._active_turn_terminal: bool = False
        self._pending_static_context_blocks: List[str] = []
        self._pending_runtime_context_blocks: List[str] = []
        self._pending_volatile_context_blocks: List[str] = []
        self._runtime_context_seeded_by_host: bool = False
        self._core_prompt_snapshot_seeded_by_host: bool = False
        self._chat_provider_replay_state = None
        self._llm_route_fallback_profile = ""
        self._llm_route_fallback_success_streak = 0
        self._llm_route_fallback_probe_pending = False
        self._ledger_conversation_fingerprint: str = ""
        self._single_turn_mode_active: bool = False
        self._last_turn_metadata: Dict[str, Any] = {}
        self._turn_interrupt_checker = None
        self._turn_pause_checker = None
        self._turn_pending_tool_call_ids: List[str] = []
        self._turn_guidance_provider = None
        self._mental_model_enabled_override: Optional[bool] = None
        self._runtime_status_enabled_override: Optional[bool] = None
        if self._mental_model_enabled_override is not None:
            _record_agent_scene_event(
                "startup",
                "agent.mental_model.supervised_override_applied",
                message="监督运行按本轮策略覆盖心智模型开关。",
                fields={
                    "enabled": bool(self._mental_model_enabled_override),
                    "supervisedRole": self.runtime_agent_binding.get("supervisedRole", ""),
                    "agentId": self.runtime_agent_binding.get("agentId", ""),
                },
            )
        self._chat_turn_records: List[ChatTurnRecord] = []
        self._active_supervised_case_id: str = ""
        self._pending_supervised_case_id: Optional[str] = None
        self.chat_dataset_capture = ChatDatasetCaptureService(
            project_root=Path(self.project_root),
            config=self.config,
        )
        self._load_previous_session_constraints()

    def _apply_runtime_agent_profile_binding(self) -> None:
        profile_id = str(self.runtime_agent_binding.get("profileId") or "").strip()
        if not profile_id or profile_id == "primary":
            return
        if profile_id not in self.config.llm.profiles:
            _record_agent_scene_event(
                "startup",
                "agent.runtime_profile_binding_missing",
                message="运行时 Agent profile 绑定未找到，继续使用 primary profile。",
                fields={
                    "agentId": self.runtime_agent_binding.get("agentId", ""),
                    "agentProfileId": profile_id,
                    "supervisedRole": self.runtime_agent_binding.get("supervisedRole", ""),
                    "agentWorkspacePath": self.runtime_agent_binding.get("workspacePath", ""),
                },
            )
            return
        self.config = copy.deepcopy(self.config)
        selected = copy.deepcopy(self.config.llm.profiles[profile_id])
        selected.profile_id = "primary"
        self.config.llm.profiles["primary"] = selected
        _record_agent_scene_event(
            "startup",
            "agent.runtime_profile_bound",
            message="运行时 Agent profile 已映射为本次 primary profile。",
            fields={
                "agentId": self.runtime_agent_binding.get("agentId", ""),
                "agentProfileId": profile_id,
                "supervisedRole": self.runtime_agent_binding.get("supervisedRole", ""),
                "agentWorkspacePath": self.runtime_agent_binding.get("workspacePath", ""),
            },
        )

    def _apply_runtime_agent_llm_slot_binding(self) -> None:
        agent_id = str(self.runtime_agent_binding.get("agentId") or "").strip()
        llm_slot = str(self.runtime_agent_binding.get("llmSlot") or "").strip()
        profile_id = str(self.runtime_agent_binding.get("profileId") or "").strip()
        if not agent_id:
            return
        if not llm_slot and profile_id and profile_id != "primary":
            return
        requested_slot = llm_slot or "dialogue"
        try:
            from core.web.services import agent_directory_service

            agent = agent_directory_service.get_agent_parameter_snapshot(agent_id, include_archived=False)
            agent = self._agent_with_runtime_llm_binding_snapshot(agent)
            if not llm_slot:
                bindings = agent.get("llmBindings") if isinstance(agent, dict) else {}
                dialogue_binding = bindings.get("dialogue") if isinstance(bindings, dict) else None
                if not isinstance(dialogue_binding, dict) or not str(dialogue_binding.get("modelId") or "").strip():
                    _record_agent_scene_event(
                        "startup",
                        "agent.runtime_llm_dialogue_binding_skipped",
                        message="运行时 Agent 未声明 dialogue LLM 绑定，保留当前 primary profile。",
                        fields={
                            "agentId": agent_id,
                            "requestedLlmSlot": requested_slot,
                            "supervisedRole": self.runtime_agent_binding.get("supervisedRole", ""),
                            "agentWorkspacePath": self.runtime_agent_binding.get("workspacePath", ""),
                        },
                    )
                    return
            resolved = resolve_agent_llm(
                agent,
                requested_slot,
                config=self.config,
                fallback_to_dialogue=False,
            )
        except Exception as exc:
            _record_agent_scene_event(
                "startup",
                "agent.runtime_llm_slot_binding_failed",
                message="运行时 Agent LLM 绑定解析失败，已阻止启动以避免回退到错误模型。",
                level="error",
                outcome="failed",
                fields={
                    "agentId": agent_id,
                    "requestedLlmSlot": requested_slot,
                    "explicitLlmSlot": bool(llm_slot),
                    "errorType": type(exc).__name__,
                    "errorPreview": str(exc)[:300],
                    "supervisedRole": self.runtime_agent_binding.get("supervisedRole", ""),
                    "agentWorkspacePath": self.runtime_agent_binding.get("workspacePath", ""),
                },
            )
            if isinstance(exc, AgentLlmResolutionError):
                raise
            raise AgentLlmResolutionError(
                f"Runtime Agent LLM slot binding failed for {agent_id}:{requested_slot}: {exc}"
            ) from exc
        self.config = resolved.config or self.config
        self._runtime_agent_llm_resolution = resolved
        _record_agent_scene_event(
            "startup",
            "agent.runtime_llm_slot_bound",
            message="运行时 Agent LLM 已映射为本次 primary profile。",
            fields={
                **resolved.log_fields(),
                "explicitLlmSlot": bool(llm_slot),
                "supervisedRole": self.runtime_agent_binding.get("supervisedRole", ""),
                "agentWorkspacePath": self.runtime_agent_binding.get("workspacePath", ""),
            },
        )

    def _agent_with_runtime_llm_binding_snapshot(self, agent: Any) -> Dict[str, Any]:
        env_bindings = normalize_agent_llm_bindings(self.runtime_agent_binding.get("llmBindings"))
        if not env_bindings:
            return agent if isinstance(agent, dict) else {}
        payload = copy.deepcopy(agent) if isinstance(agent, dict) else {}
        existing_bindings = normalize_agent_llm_bindings(payload.get("llmBindings"))
        payload["llmBindings"] = {**existing_bindings, **env_bindings}
        payload["agentId"] = str(payload.get("agentId") or self.runtime_agent_binding.get("agentId") or "").strip()
        requested_slot = str(self.runtime_agent_binding.get("llmSlot") or "dialogue").strip() or "dialogue"
        _record_agent_scene_event(
            "startup",
            "agent.runtime_llm_env_binding_applied",
            message="运行时 Agent 使用本次监督快照补齐 LLM 绑定。",
            fields={
                "agentId": payload.get("agentId", ""),
                "requestedLlmSlot": requested_slot,
                "envBindingSlots": sorted(env_bindings.keys()),
                "registryAgentPresent": isinstance(agent, dict) and bool(agent),
                "supervisedRole": self.runtime_agent_binding.get("supervisedRole", ""),
                "agentWorkspacePath": self.runtime_agent_binding.get("workspacePath", ""),
            },
        )
        return payload

    def set_mental_model_enabled_override(self, enabled: Optional[bool]) -> None:
        """Override mental-model activity for this agent instance."""

        self._mental_model_enabled_override = None if enabled is None else bool(enabled)

    def set_turn_status_tail_config(self, config: Optional[dict] = None) -> None:
        """Session-level Turn Status Bar composition (blocks/limits)."""
        try:
            from core.orchestration.turn_status_tail_config import normalize_turn_status_tail_config

            self._turn_status_tail_config = normalize_turn_status_tail_config(config)
        except Exception:
            self._turn_status_tail_config = None

    def set_turn_status_tail_context(
        self,
        *,
        session_id: str = "",
        agent_id: str = "",
        task: str = "",
        worktree: str = "",
        cache_hint: Optional[dict] = None,
    ) -> None:
        """Identity / task context for optional tail sections (not secrets)."""
        self._turn_status_tail_context = {
            "session_id": str(session_id or "").strip(),
            "agent_id": str(agent_id or "").strip(),
            "task": str(task or "").strip(),
            "worktree": str(worktree or "").strip(),
            "cache_hint": dict(cache_hint) if isinstance(cache_hint, dict) else None,
        }

    def set_session_token_budget(self, *, used: int = 0, total: int = 0) -> None:
        """Session token-fuse counters for the Turn Status Bar payload.

        The worker owns the cumulative session-token counter and refreshes
        these values before every continuation-loop invocation so each
        iteration's status-bar payload carries the freshest used/total pair.
        """
        try:
            self._session_token_budget = {
                "used": max(0, int(used or 0)),
                "total": max(0, int(total or 0)),
            }
        except (TypeError, ValueError):
            self._session_token_budget = {"used": 0, "total": 0}

    def set_runtime_status_enabled_override(self, enabled: Optional[bool]) -> None:
        """Override runtime-status inject for this agent instance / turn request."""

        self._runtime_status_enabled_override = None if enabled is None else bool(enabled)

    def set_turn_structured_output_contract(self, contract: Any = None) -> None:
        """Bind or clear one server-owned strict final-output contract."""

        self._turn_structured_output_contract = contract

    def is_runtime_status_inject_enabled_for_turn(self) -> bool:
        override = getattr(self, "_runtime_status_enabled_override", None)
        agent = None
        try:
            from core.web.services.agent_directory_service import current_agent_runtime

            runtime = current_agent_runtime() or {}
            agent = runtime.get("agent") if isinstance(runtime.get("agent"), dict) else runtime
        except Exception:
            agent = None
        return is_runtime_status_inject_enabled(
            agent=agent if isinstance(agent, dict) else None,
            requested=override,
        )

    def _llm_identity_for_status(self) -> tuple[str, str, str]:
        model_name = ""
        provider = ""
        profile_id = ""
        try:
            llm_config = self.config.llm
            profile = llm_config.get_profile(role="primary") if hasattr(llm_config, "get_profile") else None
            if profile is not None:
                model_name = str(getattr(profile, "model", "") or "").strip()
                profile_id = str(getattr(profile, "profile_id", "") or getattr(profile, "id", "") or "").strip()
                provider_obj = getattr(profile, "provider", None)
                if provider_obj is not None:
                    provider = str(
                        getattr(provider_obj, "provider_id", "")
                        or getattr(provider_obj, "name", "")
                        or provider_obj
                        or ""
                    ).strip()
            if not model_name:
                model_name = str(getattr(llm_config, "model_name", "") or "").strip()
        except Exception:
            pass
        return model_name, provider, profile_id

    def _apply_turn_status_bar(self, messages: list, *, iteration: int = 0) -> list:
        """Upsert live turn status (budget + optional mental) after the full message trail.

        Must not sit before the current user: a rewritten mid-list status bar severs
        DeepSeek automatic prefix cache so prior tool results never become hits.
        Session may select which tail sections append (git brief/paths, clock, …).
        """

        if not self.is_runtime_status_inject_enabled_for_turn():
            return strip_turn_status_bar_messages(messages)
        model_name, provider, profile_id = self._llm_identity_for_status()
        tool_policy = None
        try:
            from core.web.services.agent_directory_service import current_agent_runtime

            runtime = current_agent_runtime() or {}
            tool_policy = runtime.get("toolPolicy") if isinstance(runtime.get("toolPolicy"), dict) else None
        except Exception:
            tool_policy = None
        mental_enabled = self.is_mental_model_enabled_for_turn()
        # Session token fuse (used = cumulative session tokens, total = the
        # circuit-breaker line); the worker refreshes it before every
        # continuation-loop invocation so each iteration's bar stays fresh.
        token_budget_payload = None
        token_budget = getattr(self, "_session_token_budget", None)
        if isinstance(token_budget, dict):
            try:
                token_budget_payload = {
                    "used": max(0, int(token_budget.get("used") or 0)),
                    "total": max(0, int(token_budget.get("total") or 0)),
                }
            except (TypeError, ValueError):
                token_budget_payload = None
        snapshot = collect_turn_status_snapshot(
            iteration=iteration,
            model=model_name,
            provider=provider,
            profile_id=profile_id,
            tool_policy=tool_policy,
            mental_enabled=mental_enabled,
            mental_model=self.mental_model if mental_enabled else None,
            token_budget=token_budget_payload,
        )
        tail_config = getattr(self, "_turn_status_tail_config", None)
        tail_ctx = getattr(self, "_turn_status_tail_context", None)
        if not isinstance(tail_ctx, dict):
            tail_ctx = {}
        include_git = False
        try:
            from core.orchestration.turn_status_tail_config import (
                BLOCK_GIT_BRIEF,
                BLOCK_GIT_PATHS,
                block_enabled,
                normalize_turn_status_tail_config,
            )

            cfg = normalize_turn_status_tail_config(tail_config)
            include_git = block_enabled(cfg, BLOCK_GIT_BRIEF) or block_enabled(cfg, BLOCK_GIT_PATHS)
        except Exception:
            cfg = tail_config
            include_git = False
        recent_tools: list[str] = []
        try:
            from core.authorization.tool_authorization_service import current_execution_authorization

            auth = current_execution_authorization()
            recent = getattr(auth, "recent_tool_names", None) or getattr(auth, "tool_names", None)
            if isinstance(recent, (list, tuple)):
                recent_tools = [str(item).strip() for item in recent if str(item).strip()]
        except Exception:
            recent_tools = []
        try:
            from core.orchestration.turn_status_bar import collect_turn_status_tail_extras

            extras = collect_turn_status_tail_extras(
                session_id=str(tail_ctx.get("session_id") or ""),
                agent_id=str(tail_ctx.get("agent_id") or snapshot.agent_id or ""),
                task=str(tail_ctx.get("task") or ""),
                recent_tools=recent_tools,
                include_git=include_git,
                cache_hint=tail_ctx.get("cache_hint") if isinstance(tail_ctx.get("cache_hint"), dict) else None,
                worktree=str(tail_ctx.get("worktree") or ""),
            )
        except Exception:
            extras = {}
        if token_budget_payload is not None:
            # Keep the same facts available on the extras payload for tail
            # sections; the snapshot copy above feeds the budget renderer.
            extras["token_budget"] = dict(token_budget_payload)
        return upsert_turn_status_bar_message(
            messages,
            build_turn_status_bar_message(snapshot, config=cfg, extras=extras),
        )
    def is_mental_model_enabled_for_turn(self) -> bool:
        override = getattr(self, "_mental_model_enabled_override", None)
        return resolve_feature_decision(
            "mental_model",
            config=self.config,
            requested=override,
        ).effective_enabled

    def _init_model_discovery(self):
        """解析模型 max 上下文窗口并派生压缩预算。

        禁止静默 32k/16k 兜底：窗口未知时直接失败，避免隐藏错误窗口。
        预算走版本化合同（hard = window − min(模型输出预留, 20,480)），
        不再砍半窗口。
        """
        primary_profile_id = self.config.llm.get_role_profile_id("primary")
        doctor = doctor_llm_profile(self.config, primary_profile_id)
        for warning in doctor.warnings:
            _debug_logger.warning(warning, tag="LLM")
        if doctor.errors:
            for item in doctor.errors:
                _debug_logger.error(item, tag="LLM")
        # 模型库全量体检：primary 之外的全部 enabled pinned model 条目用同一套
        # 字段组合校验。问题只记 warning 聚合日志，不阻塞启动——一个坏模型
        # 不许拖死整个产品；换模型时会由运行时闸门拒绝该条目。
        # 体检自身异常也只降级为日志，绝不成为新的启动失败点。
        try:
            primary_profile = self.config.llm.get_profile(primary_profile_id)
            skip_model_refs = {str(primary_profile.model_ref or "").strip()}
            primary_entry_id, _primary_entry = self.config.llm.get_model_library_entry_for_profile(primary_profile)
            if primary_entry_id:
                skip_model_refs.add(str(primary_entry_id).strip())
            library_findings = doctor_model_library(
                self.config,
                skip_model_refs={ref for ref in skip_model_refs if ref},
            )
            for finding in library_findings:
                label = finding.get("modelRef") or finding.get("modelId") or "unknown"
                for item in finding.get("errors", []):
                    _debug_logger.warning(f"[模型库体检] {label}: {item}", tag="LLM")
                for item in finding.get("warnings", []):
                    _debug_logger.warning(f"[模型库体检] {label}: {item}", tag="LLM")
            if library_findings:
                _debug_logger.warning(
                    f"模型库体检发现 {len(library_findings)} 个条目存在问题（见上方明细）；"
                    "这些问题不阻塞启动，但选中对应模型切换时会被拒绝。",
                    tag="LLM",
                )
        except Exception as exc:
            _debug_logger.warning(f"模型库全量体检跳过（不影响启动）：{exc}", tag="LLM")
        self.model_info = discover_model(self.config, primary_profile_id)
        context_window = int(getattr(self.model_info, "context_window", 0) or 0)
        if context_window <= 0:
            model_name = str(getattr(self.model_info, "model", "") or "").strip() or "unknown"
            message = (
                f"模型 max 上下文窗口未配置（禁止默认兜底）。"
                f"profile={primary_profile_id} model={model_name}。"
                f"请在设置中为该模型/供应商填写 context_window，或先运行模型发现写入后再启动。"
            )
            _debug_logger.error(message, tag="LLM")
            raise RuntimeError(message)
        self._context_window_limit = context_window
        # Compression budget follows the versioned contract (industry shape,
        # mirrors Claude Code / ZCode auto-compact): the input hard limit is
        # window minus the model's own output reservation capped at 20,480 —
        # never a half-window guess. The legacy ``window * 0.5`` derivation is
        # retired; an unknown window still fails loud above. The derivation
        # stays in this runtime attribute and is never written back into
        # ``self.config.context_compression``: the loaded config is operator-owned
        # state shared with other readers, and silent in-place rewrites lose the
        # TOML provenance.
        try:
            from core.web.services.team.challenge_cup_context_policy import (
                challenge_cup_context_budget,
            )

            budget = challenge_cup_context_budget(
                context_window=context_window,
                reserved_max_output_tokens=(
                    int(getattr(self.model_info, "max_output_tokens", 0) or 0) or None
                ),
            )
            self._effective_max_token_limit = max(
                1, int(budget["effectiveInputHardLimit"])
            )
        except ValueError:
            # Degenerate tiny window (smaller than the output reserve plus the
            # trigger pad): budget every token to input rather than fail
            # startup; the ratio-based trigger fallback stays usable.
            self._effective_max_token_limit = max(1, int(context_window))
        try:
            from core.pet_system import get_pet_system
            get_pet_system().update_context_window(self._context_window_limit)
        except Exception:
            pass
        return self._effective_max_token_limit

    def _apply_runtime_agent_context_compression_policy(self) -> None:
        """Apply the bound Agent's context-compression policy to this runtime instance."""

        agent_id = str(self.runtime_agent_binding.get("agentId") or "").strip()
        if not agent_id:
            return
        try:
            from core.web.services import agent_directory_service

            agent = agent_directory_service.get_agent_parameter_snapshot(agent_id, include_archived=False)
            if not isinstance(agent, dict) or not agent:
                return
            policy = agent_directory_service.effective_agent_context_compression_policy(
                agent,
                self.config.context_compression,
                context_window_limit=int(getattr(self, "_context_window_limit", 0) or 0),
                reserved_max_output_tokens=int(
                    getattr(getattr(self, "model_info", None), "max_output_tokens", 0) or 0
                ),
            )
        except Exception as exc:
            _record_agent_scene_event(
                "startup",
                "agent.context_compression_policy_failed",
                message="运行时 Agent 上下文压缩策略解析失败，继续使用全局策略。",
                level="warning",
                outcome="fallback",
                fields={
                    "agentId": agent_id,
                    "errorType": type(exc).__name__,
                    "errorPreview": str(exc)[:300],
                },
            )
            return

        self.config = copy.deepcopy(self.config)
        cc = self.config.context_compression
        effective_limit = int(policy.get("effectiveTokenLimit") or getattr(cc, "max_token_limit", 0) or 0)
        if effective_limit > 0:
            cc.max_token_limit = effective_limit
            self._effective_max_token_limit = effective_limit
        # An unmaterialized policy means "not configured yet", never "compression
        # denied": the feature gate reads context_compression.enabled, so writing
        # False here would silently disable compression for this runtime.
        if str(policy.get("mode") or "") != "unmaterialized":
            cc.enabled = bool(policy.get("enabled", getattr(cc, "enabled", True)))
        max_compressions = policy.get("maxCompressionsPerSession")
        cc.max_compressions_per_session = int(
            max_compressions
            if max_compressions is not None
            else getattr(cc, "max_compressions_per_session", 20) or 20
        )
        levels = policy.get("levels") if isinstance(policy.get("levels"), dict) else {}
        for key in ("light", "standard", "deep", "emergency"):
            if key in levels:
                setattr(cc.levels, key, float(levels[key]))
        summary_chars = policy.get("summaryChars") if isinstance(policy.get("summaryChars"), dict) else {}
        for key in ("light", "standard", "deep", "emergency"):
            if key in summary_chars:
                setattr(cc.summary_chars, key, int(summary_chars[key]))
        preservation = policy.get("preservation") if isinstance(policy.get("preservation"), dict) else {}
        if "keepAiMessages" in preservation:
            cc.preservation.keep_ai_messages = int(preservation.get("keepAiMessages") or 0)
        if "preserveErrors" in preservation:
            cc.preservation.preserve_errors = bool(preservation.get("preserveErrors"))
        if "extractKeyDecisions" in preservation:
            cc.preservation.extract_key_decisions = bool(preservation.get("extractKeyDecisions"))

        self._context_compression_policy = dict(policy)
        # Versioned budget contract (policy v3+): explicit compression trigger,
        # hard input limit and post-compression target override the legacy
        # ratio derivation. Agents without the explicit fields keep the
        # contract-derived fallback above.
        explicit_trigger = int(policy.get("compressionTriggerTokenLimit") or 0)
        post_target = int(policy.get("postCompressionTargetTokenLimit") or 0)
        self._context_compression_trigger_tokens = max(0, explicit_trigger)
        self._post_compression_target_tokens = max(0, post_target)
        self._context_input_hard_limit = (
            max(0, int(policy.get("effectiveTokenLimit") or 0))
            if explicit_trigger > 0 and post_target > 0
            else 0
        )
        keep_ai_messages = (policy.get("preservation") or {}).get("keepAiMessages")
        if keep_ai_messages is None:
            keep_ai_messages = getattr(cc.preservation, "keep_ai_messages", 5) or 5
        self._compression_strategy = CompressionStrategy(
            CompressionThresholds(
                light_threshold=float(getattr(cc.levels, "light", 0.6)),
                standard_threshold=float(getattr(cc.levels, "standard", 0.8)),
                deep_threshold=float(getattr(cc.levels, "deep", 0.9)),
                emergency_threshold=float(getattr(cc.levels, "emergency", 0.95)),
            ),
            summary_chars=dict(policy.get("summaryChars") or {}),
            keep_ai_messages=int(keep_ai_messages),
            preserve_errors=bool((policy.get("preservation") or {}).get("preserveErrors", getattr(cc.preservation, "preserve_errors", True))),
            extract_key_decisions=bool(
                (policy.get("preservation") or {}).get(
                    "extractKeyDecisions",
                    getattr(cc.preservation, "extract_key_decisions", True),
                )
            ),
        )
        _record_agent_scene_event(
            "startup",
            "agent.context_compression_policy_applied",
            message="运行时 Agent 上下文压缩策略已应用。",
            fields={
                "agentId": agent_id,
                "policyMode": str(policy.get("mode") or "inherit"),
                "policySource": str(policy.get("source") or "global"),
                "enabled": bool(getattr(cc, "enabled", True)),
                "effectiveTokenLimit": self._effective_max_token_limit,
                "contextWindowLimit": int(getattr(self, "_context_window_limit", 0) or 0),
            },
        )

    def _automatic_context_compression_threshold(self) -> float:
        levels = getattr(getattr(self.config, "context_compression", None), "levels", None)
        try:
            threshold = float(getattr(levels, "standard", CompressionThresholds().standard_threshold))
        except (TypeError, ValueError):
            threshold = CompressionThresholds().standard_threshold
        return min(1.0, max(0.01, threshold))

    def _automatic_context_compression_threshold_tokens(self) -> int:
        explicit_trigger = int(getattr(self, "_context_compression_trigger_tokens", 0) or 0)
        if explicit_trigger > 0:
            return explicit_trigger
        return int(
            max(1, int(self._effective_max_token_limit))
            * self._automatic_context_compression_threshold()
        )

    def _estimate_context_input_tokens(self, messages: list, threshold: int | None = None) -> int:
        client = getattr(self, "_base_llm", None) or getattr(self, "llm_with_tools", None)
        route = getattr(client, "protocol_route", None)
        preserve_reasoning = getattr(getattr(route, "compat", None), "reasoning_roundtrip", False) is True
        return estimate_context_input_tokens(
            messages, threshold=threshold, preserve_reasoning_content=preserve_reasoning,
            exact_estimator=estimate_messages_tokens,
            threshold_estimator=estimate_messages_tokens_for_threshold,
        )

    def _should_automatically_compress(self, current_tokens: int) -> bool:
        return max(0, int(current_tokens)) > self._automatic_context_compression_threshold_tokens()

    def _micro_compact_enabled(self) -> bool:
        """Master switch for the micro-compaction tier.

        The tier is a sub-tier of context compression, so the shared
        ``context_compression`` feature decision gates it in addition to its
        own operator flag.
        """

        try:
            compression_decision = resolve_feature_decision(
                "context_compression",
                config=self.config,
            )
            if not compression_decision.effective_enabled:
                return False
        except Exception:
            return False
        cc = getattr(self.config, "context_compression", None)
        return bool(getattr(cc, "micro_compact_enabled", True))

    def _micro_compact_trigger_tokens(self) -> int:
        """Micro line: min(full trigger * 0.9, full trigger - 2000); 0 disables."""

        return micro_compact_trigger_tokens(
            self._automatic_context_compression_threshold_tokens()
        )

    def _micro_compact_settings(self) -> Dict[str, Any]:
        cc = getattr(self.config, "context_compression", None)
        return {
            "keep_recent_groups": int(
                getattr(cc, "micro_compact_keep_recent_groups", 5) or 5
            ),
            "min_savings_tokens": int(
                getattr(cc, "micro_compact_min_savings_tokens", 256) or 256
            ),
            "tool_whitelist": list(getattr(cc, "micro_compact_tool_whitelist", []) or []),
        }

    def _micro_compact_gate_metering(
        self,
        messages: list,
        *,
        fallback_tokens: int,
        trigger_tokens: int,
    ) -> tuple[int, Dict[str, Any]]:
        """Hybrid metering for the micro-compaction trigger gate.

        Anchors on the latest committed provider usage for this conversation
        (usage ledger, strictly read-only) and only locally estimates the
        messages produced after the last committed assistant. Any failure or
        missing anchor falls back to the pure estimate — behaviorally
        identical to the pre-anchor tier. The returned audit dict carries
        ``tokenSource`` (``estimate`` / ``provider_usage`` / ``anchor+estimate``)
        into the micro-compaction decision record.
        """

        try:
            conversation_id = str(
                (_turn_runtime_from_env() or {}).get("sessionId") or ""
            ).strip()
            anchor = load_provider_usage_anchor(
                conversation_id=conversation_id,
                session_id=conversation_id,
            )
            tokens, metering = estimate_tokens_with_anchor(
                messages,
                anchor=anchor,
                fallback_tokens=fallback_tokens,
                incremental_estimate=lambda slice_messages: self._estimate_context_input_tokens(
                    slice_messages,
                    trigger_tokens,
                ),
            )
            return max(0, int(tokens)), metering
        except Exception:
            return max(0, int(fallback_tokens or 0)), {"tokenSource": "estimate"}

    def _apply_micro_compact_messages(
        self,
        messages: list,
        *,
        iteration: int,
        estimated_tokens: int,
        trigger_tokens: int,
        metering: Optional[Dict[str, Any]] = None,
    ) -> tuple[list, Dict[str, Any]]:
        """Apply the read-time micro-compaction projection to live turn messages.

        Ledger stays untouched; the projection only rewrites old whitelisted
        tool-result contents, so the next turn rebuilds the same view from the
        ledger via the context assembler. The gate's hybrid metering audit
        (``tokenSource``) rides on the returned decision state.
        """

        settings = self._micro_compact_settings()
        session_id = str((_turn_runtime_from_env() or {}).get("sessionId") or "").strip()
        try:
            projected, state = apply_micro_compact_projection(
                messages,
                session_id=session_id,
                keep_recent_groups=settings["keep_recent_groups"],
                min_savings_tokens=settings["min_savings_tokens"],
                tool_whitelist=settings["tool_whitelist"],
            )
        except Exception as exc:
            state = empty_micro_compact_state()
            state["rollbackReason"] = "projection_failed"
            state["tokenMetering"] = dict(metering or {"tokenSource": "estimate"})
            _record_agent_scene_event(
                "llm",
                "agent.context_micro_compact.failed",
                message="微压缩投影执行失败，本轮直接按原上下文继续。",
                level="warning",
                outcome="fallback",
                fields={
                    "iteration": iteration,
                    "errorType": type(exc).__name__,
                    "errorPreview": str(exc)[:300],
                },
            )
            return messages, state
        state["tokenMetering"] = dict(metering or {"tokenSource": "estimate"})
        common_fields = {
            "iteration": iteration,
            "triggerTokens": max(0, int(trigger_tokens or 0)),
            "estimatedTokens": max(0, int(estimated_tokens or 0)),
            "tokenSource": str(
                (metering or {}).get("tokenSource") or "estimate"
            ),
            "clearedGroups": int(state.get("clearedGroups") or 0),
            "clearedResults": int(state.get("clearedResults") or 0),
            "tokensSaved": int(state.get("tokensSaved") or 0),
            "keptRecentGroups": int(state.get("keptRecentGroups") or 0),
            "rollbackReason": str(state.get("rollbackReason") or ""),
        }
        if state.get("applied"):
            _record_agent_scene_event(
                "llm",
                "agent.context_micro_compact.applied",
                message="微压缩已清除白名单工具的旧工具结果。",
                fields=common_fields,
            )
        else:
            _record_agent_scene_event(
                "llm",
                "agent.context_micro_compact.skipped",
                message="微压缩未产生足够节省，整体跳过。",
                fields=common_fields,
            )
        return projected, state

    def micro_compact_assembly_kwargs(self, history_messages: Any) -> Optional[Dict[str, Any]]:
        """Seed-path micro-compaction decision for the context assembler.

        Returns assembler kwargs only when the seedable history alone already
        sits at or above the micro-compaction trigger line; the full model
        input (system prefix, runtime context, current user message) is
        strictly larger, so the model-call gate faces the same pressure.
        Returns ``None`` when the tier is off or there is no pressure, so the
        seed path never pays the projection cost speculatively.
        """

        try:
            if not self._micro_compact_enabled():
                return None
            micro_trigger = self._micro_compact_trigger_tokens()
            if micro_trigger <= 0:
                return None
            candidate = list(history_messages or [])
            if not candidate:
                return None
            # Seed/ledger replay messages carry tool call/result payloads in
            # ``tool_calls`` with an empty ``content``; a content-only estimate
            # collapses to the text-only tail for tool-heavy sessions and the
            # gate never sees real pressure. Meter on the same basis as the
            # assembled model input.
            estimate = estimate_messages_tokens_with_tool_payloads(candidate, micro_trigger)
            if estimate < micro_trigger:
                return None
        except Exception:
            return None
        settings = self._micro_compact_settings()
        return {
            "micro_compact_old_tool_results": True,
            "micro_compact_keep_recent_groups": settings["keep_recent_groups"],
            "micro_compact_min_savings_tokens": settings["min_savings_tokens"],
            "micro_compact_tool_whitelist": settings["tool_whitelist"],
        }

    def _context_budget_retention_contract(self) -> Dict[str, Any]:
        """Bounded scope fields pinned into every compression summary header."""

        binding = getattr(self, "runtime_agent_binding", {}) or {}
        turn_runtime = _turn_runtime_from_env() or {}
        policy = getattr(self, "_context_compression_policy", {}) or {}
        contract: Dict[str, Any] = {}
        for key in ("researchProjectId", "projectId", "workflowId", "runId", "stageTaskId"):
            value = str(binding.get(key) or turn_runtime.get(key) or "").strip()
            if value:
                contract[key] = value
        for key, source_name in (
            ("sessionId", "directSessionId"),
            ("agentId", "agentId"),
        ):
            value = str(
                turn_runtime.get(key)
                or binding.get(source_name)
                or ""
            ).strip()
            if value:
                contract[key] = value
        role_key = str(binding.get("roleKey") or binding.get("role") or "").strip()
        if role_key:
            contract["roleKey"] = role_key
        policy_version = int(policy.get("policyVersion") or 0)
        if policy_version > 0:
            contract["policyVersion"] = policy_version
        return contract

    def _context_budget_preflight_guard(
        self,
        *,
        estimated_tokens: int,
        iteration: int,
        message_count: int,
    ) -> bool:
        """Fail-closed hard input-limit gate before any model invocation."""

        hard_limit = int(getattr(self, "_context_input_hard_limit", 0) or 0)
        decision = evaluate_context_budget_preflight(
            estimated_tokens=estimated_tokens,
            context_input_hard_limit=hard_limit,
        )
        if not decision["exhausted"]:
            return False
        _record_agent_scene_event(
            "llm",
            "agent.context_budget_exhausted",
            message="Estimated context exceeds the hard input limit; model call blocked (context_budget_exhausted).",
            level="error",
            outcome="blocked",
            fields={
                "iteration": iteration,
                "estimatedTokens": decision["estimatedTokens"],
                "contextInputHardLimit": decision["hardLimit"],
                "messageCount": message_count,
                "guardReason": decision["guardReason"],
            },
        )
        try:
            get_ui().add_log(
                f"[上下文预算] 估算输入 {decision['estimatedTokens']} tokens 超过硬上限 "
                f"{decision['hardLimit']}，本轮不再调用模型（context_budget_exhausted）。",
                "ERROR",
            )
        except Exception:
            pass
        # The hard gate must leave a structured, prompt-free diagnostic:
        # without it the turn fell into the generic
        # ``agent_turn_failed_without_diagnostics`` fallback and was
        # misclassified as a runtime failure.
        self._record_turn_failure_diagnostic(
            category="context_error",
            reason_code="context_budget_exhausted",
            reason_summary="上下文预算超出硬上限",
            reason_detail=(
                "估算输入 tokens 超过硬上限，模型调用被前置闸拒绝；"
                "请压缩会话上下文或为新任务改用新会话后重试"
                "（context_budget_exhausted）。"
            ),
            chain_stage="llm_preflight",
            event_code="agent.context_budget_exhausted",
            retryable=False,
            recovery_action="compress_context_or_new_session",
            fields={
                "iteration": iteration,
                "estimatedTokens": decision["estimatedTokens"],
                "contextInputHardLimit": decision["hardLimit"],
                "messageCount": message_count,
                "guardReason": decision["guardReason"],
            },
        )
        return True

    def _init_llm(self):
        """初始化统一 LLM client。"""
        key = self._agent_llm_client_identity(role="primary", profile_id=None, config=self.config)
        llm = self._get_or_create_agent_llm_client_by_key(
            key, factory=lambda: get_llm_client(role="primary", config=self.config),
        )
        self._base_llm_client_cache_key = key
        self._base_llm = llm
        initial_tools = list(self.key_tools)
        if self._dev_tool_lazy_loading_active():
            # The default bind never carries delayed DEV_TOOLS schemas; loaded
            # subsets are rebound per active set in _resolve_llm_for_current_mode.
            initial_tools = dev_tool_lazy_loading.filter_inactive_lazy_dev_tools(
                initial_tools, ("", "", "")
            )
        self.llm_with_tools = llm.bind_tools(initial_tools)
        self._bound_llm_cache = {"default": self.llm_with_tools}

    @staticmethod
    def _agent_llm_client_identity(
        *,
        role: str,
        profile_id: str | None,
        config: Any,
    ) -> tuple[str, str, str]:
        llm_config = getattr(config, "llm", None)
        resolved_profile = str(profile_id or "").strip()
        if not resolved_profile:
            resolve_role = getattr(llm_config, "get_role_profile_id", None)
            if callable(resolve_role):
                try:
                    resolved_profile = str(resolve_role(role) or "").strip()
                except Exception:
                    resolved_profile = ""
        snapshot: Any = llm_config
        if hasattr(llm_config, "model_dump"):
            try:
                snapshot = llm_config.model_dump(mode="json")
            except (TypeError, ValueError):
                try:
                    snapshot = llm_config.model_dump()
                except Exception:
                    snapshot = repr(llm_config)
        elif hasattr(llm_config, "dict"):
            try:
                snapshot = llm_config.dict()
            except Exception:
                snapshot = repr(llm_config)
        elif isinstance(llm_config, dict):
            snapshot = llm_config
        try:
            encoded = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, default=str)
        except Exception:
            encoded = repr(snapshot)
        digest = hashlib.sha256(encoded.encode("utf-8", errors="replace")).hexdigest()
        return str(role or "primary"), resolved_profile, digest

    def _get_or_create_agent_llm_client(
        self,
        *,
        role: str,
        profile_id: str | None,
        config: Any,
        factory: Any,
    ) -> Any:
        key = self._agent_llm_client_identity(role=role, profile_id=profile_id, config=config)
        return self._get_or_create_agent_llm_client_by_key(key, factory=factory)

    def _get_or_create_agent_llm_client_by_key(
        self, key: tuple[str, str, str], *, factory: Any,
    ) -> Any:
        lock = getattr(self, "_owned_llm_clients_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._owned_llm_clients_lock = lock
        clients = getattr(self, "_agent_llm_client_cache", None)
        if not isinstance(clients, dict):
            clients = {}
            self._agent_llm_client_cache = clients
        with lock:
            cached = clients.get(key)
            if cached is not None:
                clients.pop(key)
                clients[key] = cached
                return cached

        created = factory()
        if not callable(getattr(created, "close", None)):
            return created
        with lock:
            cached = clients.get(key)
            if cached is None:
                self._own_llm_client(created)
                clients[key] = created
                owner = created
            else:
                clients.pop(key)
                clients[key] = cached
                owner = cached
                self._own_llm_client(created)
            evicted: list[Any] = []
            while len(clients) > 16:
                victim_key = next(
                    (
                        candidate
                        for candidate in clients
                        if candidate != getattr(self, "_base_llm_client_cache_key", None)
                        and candidate != key
                    ),
                    None,
                )
                if victim_key is None:
                    break
                victim = clients.pop(victim_key)
                if (
                    victim is not getattr(self, "_base_llm", None)
                    and all(value is not victim for value in clients.values())
                ):
                    evicted.append(victim)
        if created is not owner or evicted:
            for client in ([created] if created is not owner else []) + evicted:
                self._close_unused_agent_llm_client(client)
        return owner

    def _close_unused_agent_llm_client(self, client: Any) -> None:
        try:
            client.close()
        except Exception as exc:  # noqa: BLE001 - retain the raw client for Agent.close retry
            _record_agent_scene_event(
                "transport",
                "agent.llm.retired_client_close_failed",
                level="warning",
                outcome="failed",
                fields={"errorType": type(exc).__name__},
            )
            self._own_llm_client(client)
            return
        registry_lock = getattr(self, "_owned_llm_clients_lock", None)
        clients = getattr(self, "_owned_llm_clients", None)
        cache = getattr(self, "_agent_llm_client_cache", None)
        if registry_lock is None or not isinstance(clients, dict):
            return
        with registry_lock:
            still_cached = isinstance(cache, dict) and any(value is client for value in cache.values())
            if client is not getattr(self, "_base_llm", None) and not still_cached:
                clients.pop(id(client), None)

    def _own_llm_client(self, client: Any) -> Any:
        """Track each raw LLM client once so Agent retirement closes every slot."""

        if client is None or not callable(getattr(client, "close", None)):
            return client
        lock = getattr(self, "_owned_llm_clients_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._owned_llm_clients_lock = lock
        clients = getattr(self, "_owned_llm_clients", None)
        if not isinstance(clients, dict):
            clients = {}
            self._owned_llm_clients = clients
        with lock:
            clients[id(client)] = client
        return client

    def close(self) -> None:
        """Release every owned LLM transport; failed clients remain retryable."""

        close_lock = getattr(self, "_llm_close_lock", None)
        if close_lock is None:
            close_lock = threading.Lock()
            self._llm_close_lock = close_lock
        with close_lock:
            registry_lock = getattr(self, "_owned_llm_clients_lock", None)
            if registry_lock is None:
                registry_lock = threading.Lock()
                self._owned_llm_clients_lock = registry_lock
            clients = getattr(self, "_owned_llm_clients", None)
            if not isinstance(clients, dict) or not clients:
                return
            with registry_lock:
                pending = tuple(clients.items())
            failures: list[Exception] = []
            for client_id, client in pending:
                try:
                    client.close()
                except Exception as exc:  # noqa: BLE001 - preserve this owner for retry
                    failures.append(exc)
                    continue
                with registry_lock:
                    if clients.get(client_id) is client:
                        clients.pop(client_id, None)
                    route_clients = getattr(self, "_agent_llm_client_cache", None)
                    if isinstance(route_clients, dict):
                        for route_key, route_client in tuple(route_clients.items()):
                            if route_client is client:
                                route_clients.pop(route_key, None)
            if failures:
                raise RuntimeError(
                    f"Agent LLM transport close failed for {len(failures)} client(s)."
                ) from failures[0]

    def _resolve_tool_authorization(self, registered_tools: List[Any]) -> Any:
        # Removal: keep while tests construct AgentRuntime and patch this method.
        del registered_tools
        return resolve_turn_authorization(
            runtime_agent_binding=getattr(self, "runtime_agent_binding", {}) or {},
            turn_runtime_fn=_turn_runtime_from_env,
        )

    @staticmethod
    def _materialize_authorized_tools(registered_tools: List[Any], authorization_report: Any) -> List[Any]:
        # Removal: keep while tests call AgentRuntime._materialize_authorized_tools.
        return materialize_authorized_tools(registered_tools, authorization_report)

    def _dev_tool_lazy_loading_active(self) -> bool:
        return bool(getattr(self, "_lazy_dev_tools_enabled", False))

    def _lazy_dev_tool_identity(self) -> tuple[str, str, str]:
        binding = getattr(self, "runtime_agent_binding", {}) or {}
        return dev_tool_lazy_loading.resolve_active_turn_identity(
            fallback_agent_id=str(binding.get("agentId") or "").strip(),
            fallback_session_id=str(binding.get("directSessionId") or "").strip(),
            fallback_turn_id=str(getattr(self, "_active_turn_identity", "") or "").strip(),
        )

    def _active_lazy_dev_tool_names(self) -> frozenset[str]:
        if not self._dev_tool_lazy_loading_active():
            return frozenset()
        return dev_tool_lazy_loading.active_dev_tool_names(self._lazy_dev_tool_identity())

    def _is_tool_visible_to_current_agent(self, tool_name: str) -> bool:
        # Removal: keep while tests patch this method on the agent instance.
        if not is_tool_visible_to_agent(tool_name, getattr(self, "key_tool_maps", set())):
            return False
        if self._dev_tool_lazy_loading_active():
            name = str(tool_name or "").strip()
            if (
                name in dev_tool_lazy_loading.LAZY_DEV_TOOL_NAME_SET
                and name not in self._active_lazy_dev_tool_names()
            ):
                return False
        turn_allowed = getattr(self, "_turn_allowed_tool_names", None)
        return turn_allowed is None or str(tool_name or "").strip() in turn_allowed

    def _hidden_tool_call_message(self, tool_name: str) -> str:
        # Removal: keep while tests patch this method on the agent instance.
        return hidden_tool_call_message(tool_name)

    @staticmethod
    def _restart_allowed_tool_names() -> tuple[str, ...]:
        return restart_allowed_tool_names()

    def _get_llm_for_current_mode(
        self,
        *,
        disable_tools: bool = False,
        profile_id: Optional[str] = None,
    ):
        # TTFT 批七 E 段锚点：get_llm_for_mode（bind 缓存命中或重建绑定）。
        route_bind_started_at = time.perf_counter()
        try:
            return self._resolve_llm_for_current_mode(
                disable_tools=disable_tools,
                profile_id=profile_id,
            )
        finally:
            self._record_turn_send_timing_anchor(
                "llmRouteBindMs",
                max(0, int((time.perf_counter() - route_bind_started_at) * 1000)),
            )

    def _resolve_llm_for_current_mode(
        self,
        *,
        disable_tools: bool = False,
        profile_id: Optional[str] = None,
    ):
        base_llm = getattr(self, "_base_llm", None) or self.llm_with_tools
        if profile_id and profile_id != getattr(base_llm, "profile_id", None):
            base_llm = self._get_or_create_agent_llm_client(
                role="primary",
                profile_id=profile_id,
                config=self.config,
                factory=lambda: get_llm_client(profile_id=profile_id, config=self.config),
            )
        if disable_tools:
            # 政策性关闭工具：保持原行为，静默返回未绑定工具的 client。
            return base_llm
        if not client_supports_tool_calling(base_llm):
            # fail-fast 门：仅拦「resolver 无条件兜底落 basic_chat_no_tools」（协议猜不中）。
            # 显式 contract=basic_chat、llamacpp local 等合法选择（旗标 False）行为不变。
            fallback_route = getattr(base_llm, "protocol_route", None)
            basic_chat_fallback = bool(getattr(base_llm, "basic_chat_fallback", False)) or bool(
                getattr(fallback_route, "basic_chat_fallback", False)
            )
            if basic_chat_fallback:
                profile = getattr(base_llm, "profile", None)
                model_name = str(getattr(profile, "model", "") or "") or "unknown"
                provider_name = str(
                    getattr(getattr(base_llm, "provider", None), "provider_id", "") or ""
                )
                message = (
                    f"模型 `{model_name}` 的协议无法按名字识别，被兜底到 basic_chat_no_tools"
                    "（不支持工具调用），本次有工具需要绑定，已拦截而不静默丢弃工具。"
                    "修复路径（三选一）："
                    "① 在模型 pin 配置显式声明支持工具调用的 model_protocol / wire_protocol；"
                    "② 换用支持工具调用的模型；"
                    "③ 确实不需要工具时，显式声明 contract=basic_chat 以确认这是有意选择。"
                )
                _record_agent_scene_event(
                    "llm_bind",
                    "agent.llm.basic_chat_fallback_blocked",
                    message=message,
                    level="error",
                    outcome="blocked",
                    fields={
                        "profileId": getattr(base_llm, "profile_id", ""),
                        "providerId": provider_name,
                        "model": model_name,
                    },
                )
                raise LLMError(
                    "capability_error",
                    message,
                    retryable=False,
                    provider=provider_name,
                    model=model_name,
                )
            return base_llm
        turn_allowed = getattr(self, "_turn_allowed_tool_names", None)
        if turn_allowed is not None:
            allowed_tools = [
                self._key_tool_map[name]
                for name in sorted(turn_allowed)
                if name in self._key_tool_map
            ]
            if self._dev_tool_lazy_loading_active():
                allowed_tools = dev_tool_lazy_loading.filter_inactive_lazy_dev_tools(
                    allowed_tools, self._lazy_dev_tool_identity()
                )
                if not allowed_tools:
                    return base_llm
                cache_key = "turn_allowed:lazy:" + ",".join(
                    sorted(str(getattr(tool, "name", "") or "") for tool in allowed_tools)
                )
            else:
                if not allowed_tools:
                    return base_llm
                cache_key = "turn_allowed:" + ",".join(sorted(turn_allowed))
            if base_llm is getattr(self, "_base_llm", None):
                cached = self._bound_llm_cache.get(cache_key)
                if cached is not None:
                    return cached
                rebound = base_llm.bind_tools(allowed_tools)
                self._bound_llm_cache[cache_key] = rebound
                return rebound
            return base_llm.bind_tools(allowed_tools)
        if not self._is_restart_focus_mode():
            if not hasattr(self, "_base_llm"):
                return self.llm_with_tools
            if self._dev_tool_lazy_loading_active():
                identity = self._lazy_dev_tool_identity()
                active = dev_tool_lazy_loading.active_dev_tool_names(identity)
                relevant_active = tuple(
                    sorted(
                        active.intersection(
                            dev_tool_lazy_loading.LAZY_DEV_TOOL_NAME_SET.intersection(self._key_tool_map)
                        )
                    )
                )
                if base_llm is getattr(self, "_base_llm", None):
                    if not relevant_active:
                        return self.llm_with_tools
                    cache_key = "default:lazy:" + ",".join(relevant_active)
                    cached = self._bound_llm_cache.get(cache_key)
                    if cached is not None:
                        return cached
                    rebound = base_llm.bind_tools(
                        dev_tool_lazy_loading.filter_inactive_lazy_dev_tools(
                            list(self.key_tools), identity
                        )
                    )
                    self._bound_llm_cache[cache_key] = rebound
                    return rebound
                return base_llm.bind_tools(
                    dev_tool_lazy_loading.filter_inactive_lazy_dev_tools(
                        list(self.key_tools), identity
                    )
                )
            if base_llm is getattr(self, "_base_llm", None):
                return self.llm_with_tools
            return base_llm.bind_tools(self.key_tools)

        if base_llm is not getattr(self, "_base_llm", None):
            allowed_tools = [
                self._key_tool_map[name]
                for name in self._restart_allowed_tool_names()
                if name in self._key_tool_map
            ]
            if self._dev_tool_lazy_loading_active():
                allowed_tools = dev_tool_lazy_loading.filter_inactive_lazy_dev_tools(
                    allowed_tools, self._lazy_dev_tool_identity()
                )
            return base_llm.bind_tools(allowed_tools) if allowed_tools else base_llm
        restart_cache_key = "restart_focus"
        if self._dev_tool_lazy_loading_active():
            restart_identity = self._lazy_dev_tool_identity()
            restart_cache_key = "restart_focus:lazy:" + ",".join(
                sorted(
                    dev_tool_lazy_loading.active_dev_tool_names(restart_identity)
                    & dev_tool_lazy_loading.LAZY_DEV_TOOL_NAME_SET
                )
            )
        cached = self._bound_llm_cache.get(restart_cache_key)
        if cached is not None:
            return cached

        allowed_tools = [
            self._key_tool_map[name]
            for name in self._restart_allowed_tool_names()
            if name in self._key_tool_map
        ]
        if self._dev_tool_lazy_loading_active():
            allowed_tools = dev_tool_lazy_loading.filter_inactive_lazy_dev_tools(
                allowed_tools, self._lazy_dev_tool_identity()
            )
        if not allowed_tools:
            return self._base_llm

        rebound = self._base_llm.bind_tools(allowed_tools)
        self._bound_llm_cache[restart_cache_key] = rebound
        return rebound

    def _get_llm_for_agent_slot(
        self,
        slot: str,
        *,
        disable_tools: bool = False,
        fallback_to_dialogue: bool = False,
    ):
        agent_id = str((getattr(self, "runtime_agent_binding", {}) or {}).get("agentId") or "").strip()
        if not agent_id:
            return None
        try:
            from core.web.services import agent_directory_service

            agent = agent_directory_service.get_agent_parameter_snapshot(agent_id, include_archived=False)
            resolved = resolve_agent_llm(
                agent,
                slot,
                config=getattr(self, "config", None),
                fallback_to_dialogue=fallback_to_dialogue,
            )
            llm = self._get_or_create_agent_llm_client(
                role="primary",
                profile_id=resolved.runtime_profile_id,
                config=resolved.config,
                factory=lambda: get_llm_client(
                    profile_id=resolved.runtime_profile_id,
                    config=resolved.config,
                ),
            )
            if disable_tools:
                return llm
            if self._dev_tool_lazy_loading_active():
                return llm.bind_tools(
                    dev_tool_lazy_loading.filter_inactive_lazy_dev_tools(
                        list(self.key_tools), self._lazy_dev_tool_identity()
                    )
                )
            return llm.bind_tools(self.key_tools)
        except Exception:
            return None

    def _should_stream_llm(self, llm_for_turn: Any = None) -> bool:
        if llm_for_turn is not None:
            capabilities = getattr(llm_for_turn, "capabilities", None)
            if capabilities is not None and hasattr(capabilities, "supports_streaming"):
                return bool(capabilities.supports_streaming)
        config = getattr(self, "config", None)
        if config is None:
            return hasattr(self.llm_with_tools, "stream")
        llm_cfg = getattr(config, "llm", None)
        if llm_cfg is not None and hasattr(llm_cfg, "get_profile"):
            return bool(llm_cfg.get_profile(role="primary").streaming)
        return True

    def _should_stream_llm_for_turn(self, llm_for_turn: Any = None) -> bool:
        if bool(getattr(self, "_supervised_judge_execution_profile", False)):
            return False
        try:
            return bool(self._should_stream_llm(llm_for_turn))
        except TypeError as exc:
            try:
                return bool(self._should_stream_llm())
            except TypeError:
                raise exc

    def _mark_runtime_state_memory_dirty(self) -> None:
        """Request a runtime state-memory resync before the next LLM preflight."""
        self._runtime_state_memory_dirty = True

    def _sync_runtime_state_memory(self, *, force: bool = False):
        """将会话级短期约束同步到 MEMORY/state_memory。

        Cheap no-op when not dirty and not forced. Main loop marks dirty after tools
        (and similar side effects) so we do not re-render every iteration blindly.
        """
        if not force and not bool(getattr(self, "_runtime_state_memory_dirty", True)):
            return
        try:
            runtime_summary = get_session_state().render_dialogue_runtime_observations()
            restart_focus = (
                build_restart_focus_state_memory(self._restart_allowed_tool_names())
                if self._is_restart_focus_mode()
                else ""
            )
            summary = compose_state_memory(
                runtime_summary=runtime_summary,
                carryover_state_memory=self._carryover_state_memory,
                restart_focus_state_memory=restart_focus,
            )
            summary_key = build_state_memory_key(summary)
            if summary_key == getattr(self, "_last_runtime_state_memory_key", ""):
                # An empty, unchanged projection is not a stable observation yet:
                # keep the next preflight eligible to pick up a diagnostic that
                # materializes without an intervening tool call.
                self._runtime_state_memory_dirty = not bool(summary)
                return
            self._runtime_state_memory_dirty = False
            self._last_runtime_state_memory = summary
            self._last_runtime_state_memory_key = summary_key
            if summary:
                self.prompt_manager.update_state_memory(summary, persist=False)
            else:
                self.prompt_manager.clear_state_memory(persist=False)
        except Exception:
            self._runtime_state_memory_dirty = False

    def _load_previous_session_constraints(self):
        """从最近一次会话分析中恢复下一轮短期约束。"""
        try:
            analyzer = get_task_analyzer(project_root=os.path.dirname(os.path.abspath(__file__)))
            report = analyzer.analyze_evolution_session()
            if not report.next_round_constraints:
                return
            self._carryover_state_memory = analyzer.build_next_round_state_memory(report)
            _debug_logger.info("[Retrospective] 已加载上一会话的短期约束", tag="STATE")
        except Exception:
            self._carryover_state_memory = ""

    def _refresh_retrospective_state_memory(self):
        """根据当前会话日志刷新下一轮短期约束。"""
        try:
            conversation_logger = getattr(logger, "conversation", None)
            if conversation_logger is None:
                return
            session_file = conversation_logger._get_session_file()
            if not session_file or not Path(session_file).exists():
                return
            analyzer = get_task_analyzer(project_root=os.path.dirname(os.path.abspath(__file__)))
            report = analyzer.analyze_evolution_session(session_file=Path(session_file))
            self._carryover_state_memory = (
                analyzer.build_next_round_state_memory(report)
                if report.next_round_constraints
                else ""
            )
            self._sync_runtime_state_memory()
            if self._last_runtime_state_memory:
                self.prompt_manager.update_state_memory(self._last_runtime_state_memory, persist=True)
            else:
                self.prompt_manager.clear_state_memory(persist=True)
        except Exception as exc:
            _debug_logger.warning(f"Failed to refresh retrospective state memory: {exc}")

    def _record_language_drift(self, raw_text: str):
        """语言偏好只由提示词表达，运行时不再强制纠偏。"""
        return

    def _record_inference_activity(self, raw_text: str):
        """在无新增工具动作时记录推理行为，识别诊断漂移。"""
        cleaned = (raw_text or "").strip()
        if not cleaned:
            return
        if cleaned.startswith("<think>") or len(cleaned) > 80:
            session = get_session_state()
            session.note_diagnostic_inference()
            if session.has_diagnostic_drift():
                session.record_blocker(
                    "diagnostic_drift",
                    "连续进行推理但没有新增观测，请先打印最小中间值或验证结果。",
                    "先复现 -> 再观测 -> 再读代码"
                )
            self._sync_runtime_state_memory()

    def _remember_tool_output(self, _tool_call: Dict[str, Any], result: Any, _action: Optional[str]) -> None:
        text = str(result or "").strip()
        tool_name = str((_tool_call or {}).get("name") or "").strip()
        tool_call_id = str((_tool_call or {}).get("id") or "").strip()
        tool_args = parse_tool_args(
            (_tool_call or {}).get("args") or (_tool_call or {}).get("arguments") or {},
            tool_name=tool_name,
        )
        record = {
            "name": tool_name,
            "tool_call_id": tool_call_id,
            "args": tool_args,
            "action": str(_action or "").strip(),
            "result_preview": compact_tool_output_for_diagnosis(text, max_chars=1200) if text else "",
        }
        self._recent_tool_records.append(record)
        if len(self._recent_tool_records) > 20:
            self._recent_tool_records = self._recent_tool_records[-20:]
        if not text:
            return
        self._recent_tool_outputs.append(compact_tool_output_for_diagnosis(text, max_chars=6000))
        if len(self._recent_tool_outputs) > 6:
            self._recent_tool_outputs = self._recent_tool_outputs[-6:]

    def _remember_runtime_tool_metadata(
        self,
        _tool_call: Dict[str, Any],
        metadata: RuntimeToolMetadata,
    ) -> None:
        """保存审计/UI 所需的有界事实，不把续读建议回灌进模型历史。"""
        if not self._recent_tool_records:
            return
        tool_call_id = str((_tool_call or {}).get("id") or "").strip()
        tool_name = str((_tool_call or {}).get("name") or "").strip()
        target = next(
            (
                record
                for record in reversed(self._recent_tool_records)
                if (
                    tool_call_id
                    and str(record.get("tool_call_id") or "").strip() == tool_call_id
                )
                or (
                    not tool_call_id
                    and str(record.get("name") or "").strip() == tool_name
                )
            ),
            None,
        )
        if target is None:
            return
        target["runtime_metadata"] = {
            "result_kind": metadata.result_kind,
            "strategy": metadata.strategy,
            "range_info": metadata.range_info,
            "truncated": metadata.truncated,
            "original_length": metadata.original_length,
            "transport_status": metadata.transport_status,
            "semantic_status": metadata.semantic_status,
            "exit_code": metadata.exit_code,
            "timed_out": metadata.timed_out,
            "failure_class": metadata.failure_class,
        }

    def _get_turn_outcome_controller(self) -> TurnOutcomeController:
        controller = getattr(self, "turn_outcome_controller", None)
        if controller is not None:
            return controller

        controller = TurnOutcomeController(
            max_consecutive_failures=MAX_CONSECUTIVE_FAILURES,
            get_attention_snapshot=lambda: get_session_state().get_attention_snapshot(),
        )
        self.turn_outcome_controller = controller
        return controller

    def _get_response_surface_controller(self) -> ResponseSurfaceController:
        controller = getattr(self, "response_surface_controller", None)
        if controller is not None:
            return controller

        controller = ResponseSurfaceController(
            estimate_tokens=estimate_messages_tokens,
            ui_getter=get_ui,
            logger=logger,
            debug_logger=_debug_logger,
            pet_getter=get_pet_system,
            print_tokens=print_tokens,
        )
        self.response_surface_controller = controller
        return controller

    def _expects_restart_after_transaction_close(self) -> bool:
        """当前目标是否明确要求关账成功后继续触发自我重启。"""
        goal = getattr(self, "_active_goal", "") or ""
        return is_full_evolution_goal(goal)

    def _init_token_compressor(self):
        """初始化 Token 压缩器"""
        compression_decision = resolve_feature_decision(
            "context_compression",
            config=self.config,
        )
        _record_agent_scene_event(
            "startup",
            "agent.feature.decision",
            message="已解析上下文压缩可信配置。",
            fields=compression_decision.log_fields(),
        )
        if not compression_decision.effective_enabled:
            self.token_compressor = None
            return
        self.token_compressor = EnhancedTokenCompressor(
            token_budget=self._effective_max_token_limit,
            compression_llm=self._llm_for_summary_slot(),
        )
        try:
            get_ui().note_context_compression_config(
                enabled=bool(self.config.context_compression.enabled),
                effective_token_limit=self._effective_max_token_limit,
                context_window_limit=getattr(self, "_context_window_limit", self._effective_max_token_limit),
            )
        except Exception:
            pass

    def _llm_for_summary_slot(self):
        """Model for context compression: the Agent summary slot, then dialogue.

        A global profile named compression is not a selector. When this process
        has no Agent binding, compression stays on the model already bound for
        the run.
        """
        slotted = self._get_llm_for_agent_slot(
            AGENT_LLM_SLOT_SUMMARY,
            disable_tools=True,
            fallback_to_dialogue=True,
        )
        if slotted is not None:
            return slotted
        return getattr(self, "_base_llm", None)

    def _compress_messages(self, messages: list, iteration: int, reason: str = "", trigger_source: str = ""):
        """执行消息压缩。返回 (messages, should_break, stop_reason)。

        ``should_break`` 只表示预算 fail-closed（压缩结果超硬限或切断
        retention 链）；``stop_reason`` 透出非预算类的收轮理由（迭代上限、
        非对话模式紧急压缩），由主循环分诊文案与诊断码。
        """
        self._last_context_compression_failure_fields = {}

        def record_compression_event(phase: str, event_code: str, **kwargs: Any) -> None:
            if event_code == "agent.context_budget_exhausted":
                self._last_context_compression_failure_fields = self._safe_context_budget_diagnostic_fields(
                    kwargs.get("fields")
                )
            _record_agent_scene_event(phase, event_code, **kwargs)

        (
            compressed,
            should_break,
            applied,
            self._compression_count_this_turn,
            self._last_compression_iteration,
            stop_reason,
        ) = compress_turn_messages(
            messages=messages,
            iteration=iteration,
            reason=reason,
            token_compressor=self.token_compressor,
            config=self.config,
            effective_max_token_limit=self._effective_max_token_limit,
            threshold_tokens=self._automatic_context_compression_threshold_tokens(),
            runtime_agent_binding=getattr(self, "runtime_agent_binding", {}) or {},
            project_root=str(getattr(self, "project_root", "") or ""),
            mode=self._get_mode_policy().mode,
            last_compression_iteration=self._last_compression_iteration,
            compression_min_iteration_gap=self._compression_min_iteration_gap,
            compression_count_this_turn=self._compression_count_this_turn,
            compression_strategy=getattr(self, "_compression_strategy", None),
            prompt_manager=getattr(self, "prompt_manager", None),
            turn_runtime_fn=_turn_runtime_from_env,
            estimate_tokens_fn=self._estimate_context_input_tokens,
            get_ui_fn=get_ui,
            get_state_manager_fn=get_state_manager,
            scene_recorder_fn=record_compression_event,
            context_input_hard_limit=int(getattr(self, "_context_input_hard_limit", 0) or 0),
            post_compression_target_tokens=int(getattr(self, "_post_compression_target_tokens", 0) or 0),
            retention_contract=self._context_budget_retention_contract(),
            trigger_source=trigger_source,
        )
        self._last_context_compression_applied = applied
        return compressed, should_break, stop_reason

    def _record_compression_turn_stop(
        self,
        *,
        stop_reason: str,
        iteration: int,
        before_tokens: int,
        after_tokens: int,
        messages: list,
    ) -> None:
        """Record an honest turn-end for non-budget compression stop reasons.

        迭代上限与非对话模式紧急压缩不是预算 fail-closed：压缩已成功完成，
        收轮必须用真实原因（专属 reason_code/事件码、可重试、可发新消息续跑），
        不得再伪装成 context_budget_exhausted。
        """
        if stop_reason == STOP_REASON_ITERATION_LIMIT:
            stop_summary = "本轮迭代次数已达上限，压缩完成后主动收束"
            stop_detail = (
                f"本轮已迭代 {iteration} 次（超过上限），上下文压缩已成功"
                f"完成（{before_tokens} → {after_tokens} tokens）；为防失控"
                "主动收束本轮，发送新消息可继续任务（iteration_limit_reached）。"
            )
            stop_reason_code = "iteration_limit_reached"
            stop_event_code = "agent.iteration_limit_reached"
            stop_notice = (
                f"上下文已压缩（{before_tokens} → {after_tokens} tokens）。"
                "本轮迭代已达上限，主动收束；发送新消息可继续。"
            )
        else:
            stop_summary = "紧急压缩完成，非对话模式防御性收束本轮"
            stop_detail = (
                "上下文压力触达紧急压缩级别，压缩已完成；非对话模式按防御"
                "策略收束本轮（emergency_compression）。"
            )
            stop_reason_code = "emergency_compression_completed"
            stop_event_code = "agent.emergency_compression_turn_end"
            stop_notice = (
                f"上下文已压缩（{before_tokens} → {after_tokens} tokens），"
                "紧急压缩完成，非对话模式收束本轮。"
            )
        if bool(getattr(self, "_last_context_compression_applied", False)):
            messages.append(build_runtime_notice_message(stop_notice))
        if not bool(getattr(self, "_last_turn_failed", False)):
            self._record_turn_failure_diagnostic(
                category="context_error",
                reason_code=stop_reason_code,
                reason_summary=stop_summary,
                reason_detail=stop_detail,
                chain_stage="llm_preflight",
                event_code=stop_event_code,
                retryable=True,
                recovery_action="send_new_message",
                fields={
                    "iteration": iteration,
                    "compressedTokens": after_tokens,
                    "beforeTokens": before_tokens,
                    "messageCount": len(messages),
                    "compressionApplied": bool(
                        getattr(self, "_last_context_compression_applied", False)
                    ),
                },
            )

    @staticmethod
    def _fallback_mode_policy() -> ModePolicy:
        return ModePolicy(
            mode=AgentMode.SELF_EVOLUTION,
            orchestrator_kind="evolution",
            keep_multi_turn_context=True,
            allow_auto_loop=True,
            capture_chat_dataset_candidates=False,
            reset_context_before_turn=False,
            reset_context_between_cases=False,
            allow_direct_supervised_payload=False,
            finish_after_direct_response=False,
            runtime_input_builder=build_external_request_message,
        )

    def _get_mode_policy(self) -> ModePolicy:
        policy = getattr(self, "mode_policy", None)
        if isinstance(policy, ModePolicy):
            return policy
        config = getattr(self, "config", None)
        try:
            if config is not None:
                resolved = resolve_mode_policy(getattr(self, "mode", None), config)
                self.mode_policy = resolved
                self.mode = resolved.mode
                return resolved
        except Exception:
            pass
        fallback = self._fallback_mode_policy()
        self.mode_policy = fallback
        self.mode = fallback.mode
        return fallback

    def seed_chat_history_ledger_fingerprint(self, fingerprint: str) -> None:
        """Stamp the ledger provenance of the history seeded this turn.

        The session worker assembles chat history from the ConversationLedger
        (windowing and compaction included); the send-time gate accepts that
        seed when its provenance matches the live ledger instead of demanding
        the seed reproduce the canonical replay verbatim.
        """

        self._seeded_history_ledger_fingerprint = str(fingerprint or "").strip()

    def seed_chat_history(self, messages: List[Dict[str, Any]]) -> None:
        """为 chat 模式恢复 canonical model history。

        ConversationLedger/ContextAssembler owns historical tool/result replay.
        This method must not interpret UI ``toolCalls`` again, otherwise the
        Agent would keep a second model-visible source of truth.
        """
        policy = self._get_mode_policy()
        if policy.mode != AgentMode.CHAT:
            mental_clear = getattr(getattr(self, "mental_model", None), "clear_conversation_context", None)
            if callable(mental_clear):
                mental_clear()
            return
        # A new user turn seeds the full canonical history. Responses
        # ``previous_response_id`` is valid only for tool continuations inside
        # one turn; carrying it across this boundary can replay stale tools.
        self._chat_provider_replay_state = None
        from core.chat.conversation_invariant import (
            ConversationSeedInvariantError,
            check_conversation_payload_invariant,
        )
        from core.chat.model_messages import ProviderMessageChain

        seeded_input: list[Any] = []
        for item in list(messages or []):
            if not isinstance(item, dict):
                continue
            message = dict(item)
            if "toolCalls" in message:
                message["tool_calls"] = self._normalize_seeded_tool_calls(message.pop("toolCalls"))
            seeded_input.append(message)
        provider_chain = ProviderMessageChain.from_messages(seeded_input)
        if provider_chain.repaired:
            raise ConversationSeedInvariantError(
                error_type="silent_provider_tool_chain_repair",
                message=(
                    "Silent provider tool-chain repair is not allowed while seeding chat history. "
                    "Build history from ConversationLedger ModelProjection first."
                ),
                details={"providerChainRepaired": True},
            )
        seeded_messages = provider_chain.to_provider_payload()
        invariant = check_conversation_payload_invariant(seeded_messages)
        if not invariant.ok:
            raise ConversationSeedInvariantError(
                error_type=str(invariant.error_type or "conversation_seed_invariant_failed"),
                message=str(invariant.message or "Seeded chat history failed conversation invariant."),
                details=dict(invariant.details or {}),
            )
        canonical_messages = seeded_messages
        if self.is_mental_model_enabled_for_turn():
            mental_seed = getattr(getattr(self, "mental_model", None), "seed_conversation_context", None)
            if callable(mental_seed):
                mental_seed(canonical_messages)
        else:
            mental_clear = getattr(getattr(self, "mental_model", None), "clear_conversation_context", None)
            if callable(mental_clear):
                mental_clear()
        restored: List[Any] = [SystemMessage(content="")]
        for item in canonical_messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").strip().lower()
            checkpoint_kwargs = canonical_compaction_checkpoint_kwargs(item)
            assistant_tool_calls = (
                self._normalize_seeded_tool_calls(item.get("tool_calls") or item.get("toolCalls") or [])
                if role == "assistant"
                else []
            )
            raw_content = item.get("content")
            content = raw_content if isinstance(raw_content, list) else str(raw_content or "").strip()
            if isinstance(content, str) and not checkpoint_kwargs:
                content = self._sanitize_seeded_chat_content(role, content)
            if not content and not assistant_tool_calls:
                continue
            if role in {"runtime_context", "runtime", "system"}:
                restored.append(SystemMessage(content=str(content), additional_kwargs=checkpoint_kwargs))
            elif role == "user":
                if isinstance(content, list):
                    restored.append({"role": "user", "content": content})
                else:
                    restored.append(build_chat_user_message(content))
            elif role == "assistant":
                assistant_kwargs: Dict[str, Any] = dict(checkpoint_kwargs)
                seeded_reasoning = str(item.get("reasoning_content") or "").strip()
                if assistant_tool_calls and seeded_reasoning:
                    # DeepSeek thinking-mode relays require tool-call assistants
                    # to round-trip reasoning_content; the ledger seed already
                    # carries it, so it must survive the LangChain restore.
                    assistant_kwargs["reasoning_content"] = seeded_reasoning
                restored.append(
                    AIMessage(
                        content=str(content),
                        tool_calls=assistant_tool_calls,
                        additional_kwargs=assistant_kwargs,
                    )
                )
            elif role == "tool":
                tool_call_id = str(item.get("tool_call_id") or item.get("toolCallId") or "").strip()
                if tool_call_id:
                    restored.append(ToolMessage(content=str(content), tool_call_id=tool_call_id))
        if len(restored) <= 1:
            self._active_turn_messages = None
            self._active_turn_goal = ""
            return
        self._active_turn_messages = restored
        self._active_turn_goal = "__chat_session__"

    def _chat_ledger_identity(self) -> Optional[tuple[Path, str, str]]:
        runtime: Dict[str, Any] = {}
        try:
            from core.web.services.agent_directory_service import current_agent_runtime

            loaded = current_agent_runtime() or {}
            if isinstance(loaded, dict):
                runtime = loaded
        except Exception:
            runtime = {}
        session_id = str(runtime.get("sessionId") or "").strip()
        turn_id = str(runtime.get("turnId") or "").strip()
        if not session_id:
            tail = getattr(self, "_turn_status_tail_context", None)
            if isinstance(tail, dict):
                session_id = str(tail.get("session_id") or "").strip()
        project_root_raw = str(getattr(self, "project_root", "") or "").strip()
        if not session_id or not turn_id or not project_root_raw:
            return None
        return Path(project_root_raw), session_id, turn_id

    def _recover_failed_model_stream(self) -> bool:
        """Start a new model request from the last committed tool result.

        A user stop never recovers. The uncommitted assistant tail is dropped
        only after the plan accepts the failure. Committed tool results,
        including tool errors, stay and are not executed again. Context-length
        failures are the caller's concern and must not reach this method.
        """

        if self._current_turn_stop_reason():
            return False
        identity = self._chat_ledger_identity()
        events: list = []
        project_root: Path | None = None
        session_id = ""
        turn_id = ""
        if identity is not None:
            project_root, session_id, turn_id = identity
            try:
                from core.chat.conversation_ledger import load_conversation_events

                events = [
                    event
                    for event in load_conversation_events(project_root, session_id)
                    if str(getattr(event, "turn_id", "") or "") == turn_id
                ]
            except Exception as exc:
                _record_agent_scene_event(
                    "llm",
                    "agent.stream_recovery.load_failed",
                    message="Stream recovery could not read the turn journal.",
                    level="warning",
                    fields={
                        "sessionId": session_id,
                        "turnId": turn_id,
                        "errorType": type(exc).__name__,
                    },
                )
                events = []
        discarded_text = ""
        discarded_reasoning = ""
        try:
            from core.web.services.session.stream_capture import peek_uncommitted_live_stream_tail

            discarded_text, discarded_reasoning = peek_uncommitted_live_stream_tail()
        except Exception:
            discarded_text, discarded_reasoning = "", ""
        from core.chat.stream_recovery import bind_committed_tool_results, plan_stream_recovery

        plan = plan_stream_recovery(
            events,
            assistant_message_id=str(turn_id or "").strip() or "assistant",
            discarded_text=discarded_text,
            discarded_reasoning=discarded_reasoning,
            retryable=bool(getattr(self, "_last_llm_error_retryable", False)),
            retry_count=int(getattr(self, "_stream_recovery_retry_count", 0) or 0),
            user_stopped=False,
            category=str(getattr(self, "_last_llm_error_category", "") or ""),
            message=str(getattr(self, "_last_llm_error_message", "") or ""),
        )
        if plan is None:
            return False
        self._stream_recovery_retry_count = int(plan.get("retryNumber") or 0)
        if identity is not None and project_root is not None:
            try:
                from core.chat.llm_resilience_journal import (
                    STAGE_STREAM_RECOVERY,
                    record_llm_resilience_event,
                )

                record_llm_resilience_event(
                    project_root,
                    session_id,
                    turn_id,
                    stage=STAGE_STREAM_RECOVERY,
                    attempt=int(plan.get("retryNumber") or 0),
                    fields={
                        "anchorId": plan.get("anchorId"),
                        "reason": plan.get("reason"),
                        "failureKind": plan.get("failureKind"),
                        "assistantMessageId": plan.get("assistantMessageId"),
                        "discardedTextBytes": plan.get("discardedTextBytes"),
                        "discardedReasoningBytes": plan.get("discardedReasoningBytes"),
                        "maxRetries": plan.get("maxRetries"),
                        "committedToolCallIds": list(plan.get("committedToolCallIds") or []),
                        "discardedToolCallIds": [],
                    },
                )
            except Exception as exc:
                _record_agent_scene_event(
                    "llm",
                    "agent.stream_recovery.journal_failed",
                    message="Stream recovery continued without a durable anchor event.",
                    level="warning",
                    fields={
                        "sessionId": session_id,
                        "turnId": turn_id,
                        "errorType": type(exc).__name__,
                    },
                )
        self._last_visible_response_text = ""
        try:
            from core.web.services.session.stream_capture import discard_uncommitted_live_stream_tail

            discard_uncommitted_live_stream_tail()
        except Exception:
            pass
        bind_committed_tool_results(plan.get("committedResults") or {})
        return True

    def _persist_hidden_tool_block_to_ledger(self, tool_call: Dict[str, Any], result: Any) -> None:
        """Journal a hidden/hallucinated tool call and its blocked placeholder result.

        The blocking branch never reaches the ToolExecutor, so the legal-path
        event proxy (stream_capture) journals nothing for this call. Without a
        ledger record the next send-time reconcile cannot rebuild this turn's
        assistant/tool layer and the strict fingerprint gate fail-closes the
        session (turn_journal_replay_failed). Mirror the legal tool timeline:
        one ``tool_call_started`` entry plus one ``tool_result`` entry whose
        payload carries the model-visible blocked message. Best-effort by
        contract: a ledger write failure must never fail the turn.
        """

        identity = self._chat_ledger_identity()
        if identity is None:
            return
        project_root, session_id, turn_id = identity
        call = tool_call if isinstance(tool_call, Mapping) else {}
        tool_call_id = str(call.get("id") or call.get("tool_call_id") or call.get("toolCallId") or "").strip()
        tool_name = str(call.get("name") or "").strip()
        try:
            tool_args = parse_tool_args(
                call.get("args") or call.get("arguments") or {}, tool_name=tool_name
            )
        except Exception:
            tool_args = {}
        result_text = str(result or "").strip()
        blocked_status = "blocked"
        tool_call_payload = {
            "name": tool_name,
            "status": blocked_status,
            "arguments": tool_args if isinstance(tool_args, dict) else {},
            "summary": result_text,
        }
        result_payload = {
            **tool_call_payload,
            "result": result_text,
        }
        try:
            from core.chat.conversation_ledger import append_conversation_event
            from core.chat.turn_journal import (
                EVENT_TOOL_CALL_STARTED,
                EVENT_TOOL_RESULT,
            )

            append_conversation_event(
                project_root,
                session_id,
                turn_id,
                EVENT_TOOL_CALL_STARTED,
                status=blocked_status,
                payload={"toolCall": dict(tool_call_payload)},
                source="agent_hidden_tool_block",
                tool_call_id=tool_call_id,
                correlation_id=tool_call_id,
                source_kind="agent_tool_visibility",
            )
            append_conversation_event(
                project_root,
                session_id,
                turn_id,
                EVENT_TOOL_RESULT,
                status=blocked_status,
                payload={"toolCall": dict(result_payload)},
                source="agent_hidden_tool_block",
                tool_call_id=tool_call_id,
                correlation_id=tool_call_id,
                source_kind="agent_tool_visibility",
            )
        except Exception as exc:
            _record_agent_scene_event(
                "tool_visibility",
                "agent.hidden_tool_call.ledger_write_failed",
                message="Hidden tool block ledger journaling failed; next reconcile may fail closed.",
                level="warning",
                fields={
                    "sessionId": session_id,
                    "turnId": turn_id,
                    "toolName": tool_name,
                    "toolCallId": tool_call_id,
                    "errorType": type(exc).__name__,
                },
            )

    def _replay_current_turn_conversation_from_ledger(
        self,
        messages: list,
        *,
        strict: bool = True,
        require_layer: bool = False,
    ) -> list:
        identity = self._chat_ledger_identity()
        if identity is None:
            if strict and require_layer:
                raise TurnJournalReplayError(
                    error_type="ledger_identity_missing",
                    message="Chat turn journal replay requires session and turn identity.",
                )
            return messages
        project_root, session_id, turn_id = identity
        from core.chat.conversation_ledger import load_conversation_events

        events = load_conversation_events(project_root, session_id)
        replayed = replay_current_turn_messages(
            messages,
            events,
            turn_id=turn_id,
            strict=strict,
            require_layer=require_layer,
        )
        if replayed != messages:
            _record_agent_scene_event(
                "chat",
                "agent.turn_journal_replay.applied",
                message="Rebuilt current-turn conversation layer from ConversationLedger.",
                fields={
                    "sessionId": session_id,
                    "turnId": turn_id,
                    "beforeCount": len(messages),
                    "afterCount": len(replayed),
                },
            )
        if strict and current_turn_has_journal_conversation_layer(events, turn_id=turn_id):
            self._ledger_conversation_fingerprint = ledger_conversation_fingerprint_for_messages(replayed)
        return replayed

    def _handle_turn_journal_replay_failure(self, exc: TurnJournalReplayError) -> None:
        identity = self._chat_ledger_identity() or (None, "", "")
        _, session_id, turn_id = identity
        _record_agent_scene_event(
            "chat",
            "agent.turn_journal_replay.blocked",
            message="Current-turn journal replay failed; blocking further LLM calls this turn.",
            fields={
                "sessionId": session_id,
                "turnId": turn_id,
                "errorType": exc.error_type,
                **dict(exc.details or {}),
            },
            level="error",
            outcome="blocked",
        )
        self._ledger_conversation_fingerprint = ""
        self._record_turn_failure_diagnostic(
            category="protocol_error",
            reason_code="turn_journal_replay_failed",
            reason_summary="当前轮对话层无法从 journal 重建",
            reason_detail=str(exc.message or "turn journal replay failed"),
            chain_stage="agent_turn_journal_replay",
            event_code="agent.turn_journal_replay.blocked",
            fields={
                "errorType": exc.error_type,
                **dict(exc.details or {}),
            },
        )
        get_ui().add_log(
            "当前轮对话层无法从 ConversationLedger 重建，已停止继续调用模型。",
            "ERROR",
        )

    def _reconcile_chat_conversation_before_llm(self, messages: list) -> tuple[list, bool]:
        identity = self._chat_ledger_identity()
        if identity is None:
            exc = TurnJournalReplayError(
                error_type="ledger_identity_missing",
                message="Chat turn ledger reconciliation requires session and turn identity.",
            )
            self._handle_turn_journal_replay_failure(exc)
            return messages, False
        project_root, session_id, turn_id = identity
        reconcile_started_at = time.perf_counter()
        try:
            # Reconciliation is a provenance gate against the live ledger, so
            # it must see the latest persisted state; the signature-cached
            # loader is disk-coherent (stat-based) and only avoids the journal
            # lock plus a re-parse when the file is unchanged.
            from core.chat.conversation_ledger import load_conversation_events_cached

            # TTFT 批七 C 段锚点：把「二次 ledger 加载」从 reconcileMs 里拆出
            # 单独归因（reconcileMs 保持整段含加载，两者做差即回放/指纹成本）。
            ledger_load_started_at = time.perf_counter()
            events = load_conversation_events_cached(project_root, session_id)
            self._record_turn_send_timing_anchor(
                "ledgerLoadMs",
                max(0, int((time.perf_counter() - ledger_load_started_at) * 1000)),
            )
            seeded_ledger_fingerprint = str(
                getattr(self, "_seeded_history_ledger_fingerprint", "") or ""
            ).strip()
            if seeded_ledger_fingerprint:
                # The seed was ledger-assembled by the session worker, so
                # verify provenance (same ledger state) rather than seed ==
                # canonical replay, which legal context windowing/compaction
                # would always break. The stamp stays valid for later LLM
                # sends of the same turn while the ledger still matches it:
                # execution paths that do not journal mid-turn (chat-room
                # speaker turns) grow the in-flight suffix in memory only,
                # and that suffix is runtime-owned, not history. When the
                # ledger has advanced (worker-journaled turns), drop the
                # stamp and fall through to the strict journal replay.
                from core.orchestration.turn_message_assembly import (
                    ledger_seeded_history_fingerprint,
                )

                live_fingerprint = ledger_seeded_history_fingerprint(
                    events,
                    turn_id=turn_id,
                )
                if live_fingerprint == seeded_ledger_fingerprint:
                    self._record_turn_send_timing_anchor(
                        "reconcileMs",
                        max(0, int((time.perf_counter() - reconcile_started_at) * 1000)),
                    )
                    return messages, True
                self._seeded_history_ledger_fingerprint = ""
            reconciled = reconcile_chat_messages_with_ledger(
                messages,
                events,
                turn_id=turn_id,
                strict=True,
            )
            if reconciled != messages:
                _record_agent_scene_event(
                    "chat",
                    "agent.turn_journal_replay.applied",
                    message="Rebuilt chat conversation layer from ConversationLedger before LLM send.",
                    fields={
                        "sessionId": session_id,
                        "turnId": turn_id,
                        "beforeCount": len(messages),
                        "afterCount": len(reconciled),
                    },
                )
            self._ledger_conversation_fingerprint = ledger_conversation_fingerprint_for_messages(reconciled)
            self._record_turn_send_timing_anchor(
                "reconcileMs",
                max(0, int((time.perf_counter() - reconcile_started_at) * 1000)),
            )
            return reconciled, True
        except TurnJournalReplayError as exc:
            self._record_turn_send_timing_anchor(
                "reconcileMs",
                max(0, int((time.perf_counter() - reconcile_started_at) * 1000)),
            )
            self._handle_turn_journal_replay_failure(exc)
            return messages, False

    def _record_turn_send_timing_anchor(self, key: str, value_ms: int) -> None:
        """Stash per-turn send-path timings for the next preflight scene event.

        The preflight event fires before reconcile/invoke of the send it
        describes, so anchors measured after an emission ride along with the
        next iteration's event (the final send of a turn stays unreported
        there; the turn-end outcome keeps its own telemetry).
        """

        try:
            anchors = self._turn_send_timing_anchors
        except AttributeError:
            anchors = {}
            self._turn_send_timing_anchors = anchors
        anchors[str(key or "").strip()] = max(0, int(value_ms))

    def stash_seed_history_timing_ms(self, value_ms: int) -> None:
        """Hold the host-side history-seed timing until this turn's telemetry opens.

        ``prepare_agent_turn`` seeds chat history BEFORE ``run_single_turn``
        opens the turn's timing anchors, so the measurement is parked here and
        ingested at the per-turn anchor reset inside the orchestrated turn.
        """

        try:
            self._pending_seed_history_ms = max(0, int(value_ms))
        except (TypeError, ValueError):
            self._pending_seed_history_ms = 0

    def _apply_chat_journal_replay(
        self,
        messages: list,
        *,
        require_layer: bool = False,
    ) -> tuple[list, bool]:
        try:
            return (
                self._replay_current_turn_conversation_from_ledger(
                    messages,
                    strict=True,
                    require_layer=require_layer,
                ),
                True,
            )
        except TurnJournalReplayError as exc:
            self._handle_turn_journal_replay_failure(exc)
            return messages, False

    @staticmethod
    def _normalize_seeded_tool_calls(raw_calls: Any) -> List[Dict[str, Any]]:
        # Removal: keep while seed_chat_history and tests call this method.
        return normalize_seeded_tool_calls(raw_calls)

    @staticmethod
    def _sanitize_seeded_chat_content(role: str, content: str) -> str:
        # Removal: keep while seed_chat_history and tests call this method.
        return sanitize_seeded_chat_content(role, content)

    def seed_runtime_context(self, content: str) -> None:
        """Add non-chat runtime context without making it a user/assistant message."""
        text = str(content or "").strip()
        if not text:
            return
        self._pending_runtime_context_blocks.append(text)

    def seed_static_runtime_context(self, content: str) -> None:
        """Add stable non-chat runtime context near the system prompt."""
        text = str(content or "").strip()
        if not text:
            return
        self._pending_static_context_blocks.append(text)

    def mark_core_prompt_snapshot_seeded_by_host(self, included: bool = True) -> None:
        """Record that the session-static block already contains all three cores."""

        self._core_prompt_snapshot_seeded_by_host = bool(included)

    def seed_volatile_runtime_context(self, content: str) -> None:
        """Add current-turn-only context immediately before the current user message."""
        text = str(content or "").strip()
        if not text:
            return
        pending = getattr(self, "_pending_volatile_context_blocks", None)
        if not isinstance(pending, list):
            pending = []
            self._pending_volatile_context_blocks = pending
        pending.append(text)

    def _insert_pending_volatile_context_messages(self, messages: List[Any]) -> tuple[List[Any], List[str]]:
        # Removal: keep while tests call this method on the agent instance.
        pending_volatile_context_blocks = list(getattr(self, "_pending_volatile_context_blocks", []) or [])
        self._pending_volatile_context_blocks = []
        return insert_pending_volatile_context_messages(
            messages,
            pending_volatile_context_blocks,
            insert_volatile_fn=TurnOutcomeController.insert_volatile_context_before_current_user,
        )

    def mark_runtime_context_seeded_by_host(self) -> None:
        """Mark that the embedding host already injected this turn's runtime context."""

        self._runtime_context_seeded_by_host = True

    def _seed_runtime_agent_context_for_turn(self, *, run_id: str = "") -> None:
        """Seed ContextEngine output when this process is bound to an AgentInstance."""

        if bool(getattr(self, "_runtime_context_seeded_by_host", False)):
            self._runtime_context_seeded_by_host = False
            return
        runtime_binding = getattr(self, "runtime_agent_binding", {}) or {}
        agent_id = str(runtime_binding.get("agentId") or "").strip()
        if not agent_id:
            return
        session_id = str(runtime_binding.get("directSessionId") or "").strip()
        try:
            packet = build_agent_context(agent_id, session_id=session_id, run_id=run_id)
        except Exception as exc:
            _record_agent_scene_event(
                "startup",
                "agent.runtime_context_seed_failed",
                message="运行时 Agent ContextEngine 上下文注入失败。",
                fields={
                    "agentId": agent_id,
                    "sessionId": session_id,
                    "supervisedRole": runtime_binding.get("supervisedRole", ""),
                    "errorType": type(exc).__name__,
                },
            )
            return
        static_context_block = str(getattr(packet, "static_context_block", "") or "").strip()
        dynamic_context_block = str(getattr(packet, "dynamic_context_block", "") or "").strip()
        if not static_context_block and not dynamic_context_block:
            dynamic_context_block = str(getattr(packet, "context_block", "") or "").strip()
        if not static_context_block and not dynamic_context_block:
            return
        if static_context_block:
            self.seed_static_runtime_context(static_context_block)
        _record_agent_scene_event(
            "startup",
            "agent.runtime_context_seeded",
            message="Stable Agent ContextEngine context was seeded; dynamic context stays outside the LLM payload.",
            fields={
                "agentId": agent_id,
                "agentCode": str(getattr(packet, "agent_code", "") or "").strip(),
                "sessionId": session_id,
                "runId": str(run_id or "").strip(),
                "profileId": str(getattr(packet, "profile_id", "") or "").strip(),
                "promptTemplateId": str(getattr(packet, "prompt_template_id", "") or "").strip(),
                "roleKey": str(getattr(packet, "role_key", "") or "").strip(),
                "supervisedRole": runtime_binding.get("supervisedRole", ""),
                "staticContextChars": len(static_context_block),
                "dynamicContextChars": len(dynamic_context_block),
                "dynamicContextOmittedFromModelInput": bool(dynamic_context_block),
                "staticContextHash": str((getattr(packet, "timings", {}) or {}).get("staticContextHash") or "").strip(),
                "dynamicContextHash": str((getattr(packet, "timings", {}) or {}).get("dynamicContextHash") or "").strip(),
                "contextSegmentCount": len(list(getattr(packet, "context_segments", []) or [])),
            },
        )

    def export_turn_carryover(self) -> Dict[str, Any]:
        messages = self._serialize_turn_messages(self._active_turn_messages)
        goal = str(getattr(self, "_active_turn_goal", "") or "").strip()
        turn_identity = str(getattr(self, "_active_turn_identity", "") or "").strip()
        terminal = bool(getattr(self, "_active_turn_terminal", False))
        if terminal and turn_identity:
            return {
                "messages": [],
                "goal": "",
                "turnIdentity": turn_identity,
                "terminal": True,
            }
        if not messages or not goal or not turn_identity:
            return {}
        return {
            "messages": messages,
            "goal": goal,
            "turnIdentity": turn_identity,
            "terminal": False,
        }

    def set_turn_identity(self, turn_identity: str) -> None:
        self._active_turn_identity = str(turn_identity or "").strip()

    def clear_turn_preparation_state(self) -> None:
        """Atomically clear state that could leak an earlier preparation path."""
        self._active_turn_messages = None
        self._active_turn_goal = ""
        self._active_turn_terminal = False
        self._seeded_history_ledger_fingerprint = ""

    def prepare_for_session_turn_reuse(self) -> None:
        """Reset turn-local state while retaining the model transport/session anchor."""

        self.clear_turn_preparation_state()
        self._pending_static_context_blocks = []
        self._pending_runtime_context_blocks = []
        self._pending_volatile_context_blocks = []
        self._runtime_context_seeded_by_host = False
        self._core_prompt_snapshot_seeded_by_host = False
        self._last_turn_metadata = {}
        self._last_turn_failed = False
        self._last_context_compression_failure_fields = {}
        self._last_visible_response_text = ""
        self._stream_recovery_retry_count = 0
        self._last_response_tool_calls = 0
        self._recent_tool_outputs = []
        self._recent_tool_records = []
        self._pending_lifecycle_action = None
        self._turn_interrupt_checker = None
        self._turn_pause_checker = None
        self._turn_pending_tool_call_ids = []
        self._turn_guidance_provider = None
        # Tool authorization is scoped to one turn.  A cached chat Agent keeps
        # its model transport and tool surface, but must never keep the prior
        # turn's execution decision or every tool call will fail closed with a
        # turn_mismatch denial.
        authorization_report = self._resolve_tool_authorization(self.key_tools)
        self._tool_authorization_decision_fingerprint = str(
            getattr(getattr(authorization_report, "decision", None), "decision_fingerprint", "") or ""
        ).strip()

    def _excluded_system_prompt_sections_for_turn(self, *, stable_session_prompt: bool) -> List[str]:
        excluded: List[str] = []
        if self._get_mode_policy().mode == AgentMode.SUPERVISED_EVOLUTION:
            excluded.extend(["GIT_MEMORY", "RUNTIME_LOG_INDEX"])
        elif stable_session_prompt:
            excluded.append("RUNTIME_LOG_INDEX")
        # Chat-scoped output convention (local file references as clickable
        # Markdown links): only CHAT-mode sessions carry this section, so the
        # research/evolution prefixes never absorb it.
        if self._get_mode_policy().mode != AgentMode.CHAT:
            excluded.append("SESSION_FILE_REFERENCES")
        if bool(getattr(self, "_core_prompt_snapshot_seeded_by_host", False)):
            excluded.extend(CORE_PROMPT_NAMES)
        research = bool(getattr(self, "_research_decision_profile", False))
        if research:
            # Keep pinned role and core rules. Drop workstation context that
            # cannot be used by a decision-only, tool-free turn.
            excluded.extend(["USER_PROFILE", "SESSION_FILE_REFERENCES", "GIT_MEMORY",
                             "RUNTIME_LOG_INDEX", "TASK_CHECKLIST", "READING_RULES", "SPEC_DIGEST"])
        if research or bool(getattr(self, "_supervised_judge_execution_profile", False)):
            excluded.extend(
                [
                    "CODEBASE_MAP",
                    "DELEGATION_RULES",
                    "DELEGATION_STATE",
                    "CONFIG_AWARENESS",
                    "GIT_RULES",
                    "MEMORY",
                    "ENV_INFO",
                    "SESSION_CHILD_ROUTING",
                ]
            )
        return list(dict.fromkeys(excluded))

    def set_research_decision_profile(self, enabled: bool = False) -> None:
        self._research_decision_profile = bool(enabled)

    def set_supervised_judge_execution_profile(self, enabled: bool = False) -> None:
        """Configure one cached runtime Agent for a Judge-only session turn."""

        self._supervised_judge_execution_profile = bool(enabled)

    def _runtime_goal_prompt_capabilities(self) -> tuple[str, ...]:
        """Project the turn's runtime goal packet onto prompt capabilities."""

        getter = getattr(self.prompt_manager, "get_runtime_goal_packet", None)
        packet = getter() if callable(getter) else None
        return runtime_goal_capabilities(packet)

    def _prompt_assembly_context_for_turn(self):
        client = getattr(self, "_base_llm", None)
        route = getattr(client, "protocol_route", None)
        capabilities = getattr(client, "capabilities", None)
        if client is None or route is None or capabilities is None:
            return None
        context = build_prompt_assembly_context(
            client,
            context_window=int(
                getattr(self, "_context_window_limit", 0)
                or getattr(
                    getattr(client, "resolved_spec", None),
                    "context_window",
                    0,
                )
                or 0
            ),
            allowed_tool_names=tuple(
                sorted(getattr(self, "key_tool_maps", set()) or set())
            ),
            permission_fingerprint=str(
                getattr(
                    self,
                    "_tool_authorization_decision_fingerprint",
                    "",
                )
                or ""
            ),
            enforce_core_floor=not bool(
                getattr(self, "_core_prompt_snapshot_seeded_by_host", False)
            ),
            extra_capabilities=self._runtime_goal_prompt_capabilities(),
        )
        section = build_protocol_adapter_section(route, capabilities)
        setter = getattr(self.prompt_manager, "set_protocol_adapter", None)
        if callable(setter):
            setter(
                section,
                fingerprint=(
                    f"{context.model_protocol}:"
                    f"{context.capability_fingerprint}"
                ),
            )
        return context

    def _build_system_prompt_for_turn(self, *, stable_session_prompt: bool):
        """Build a prompt without unrelated global diagnostics for the current mode."""
        excluded_sections = self._excluded_system_prompt_sections_for_turn(
            stable_session_prompt=stable_session_prompt,
        )
        assembly_context = self._prompt_assembly_context_for_turn()
        if excluded_sections:
            frozen_core_sections = [
                name
                for name in CORE_PROMPT_NAMES
                if name in excluded_sections
            ]
            build_kwargs: Dict[str, Any] = {"exclude": excluded_sections}
            if frozen_core_sections:
                build_kwargs["frozen_core_sections"] = frozen_core_sections
            if assembly_context is not None:
                build_kwargs["assembly_context"] = assembly_context
            return self.prompt_manager.build(**build_kwargs)
        if assembly_context is not None:
            return self.prompt_manager.build(assembly_context=assembly_context)
        return self.prompt_manager.build()

    def clear_chat_provider_replay_state(self) -> None:
        self._chat_provider_replay_state = None

    def record_turn_preparation_diagnostic(self, fields: Dict[str, Any]) -> None:
        """Record bounded preparation shape without prompt or credential content."""
        allowed_paths = {"fresh", "history", "carryover"}
        allowed_statuses = {
            "absent",
            "accepted",
            "terminal",
            "missing_identity",
            "identity_mismatch",
            "invalid",
        }
        safe_fields = {
            "path": str(fields.get("path") or "fresh") if fields.get("path") in allowed_paths else "fresh",
            "carryoverStatus": (
                str(fields.get("carryoverStatus") or "absent")
                if fields.get("carryoverStatus") in allowed_statuses
                else "invalid"
            ),
            "historyMessageCount": min(10000, max(0, int(fields.get("historyMessageCount") or 0))),
            "hasTurnIdentity": bool(fields.get("hasTurnIdentity")),
            "staticContextChars": min(1000000, max(0, int(fields.get("staticContextChars") or 0))),
            "dynamicContextChars": min(1000000, max(0, int(fields.get("dynamicContextChars") or 0))),
        }
        _record_agent_scene_event(
            "prompt",
            "agent.turn_preparation.completed",
            message="Agent turn preparation selected one bounded context path.",
            fields=safe_fields,
        )

    def seed_turn_carryover(self, payload: Dict[str, Any] | None) -> None:
        if TurnOutcomeController.classify_turn_carryover(
            payload,
            expected_turn_identity=str(getattr(self, "_active_turn_identity", "") or "").strip(),
        ) != "accepted":
            return
        goal = str(payload.get("goal") or "").strip()
        messages = self._deserialize_turn_messages(payload.get("messages") or [])
        if not goal or not messages:
            return
        self._active_turn_messages = messages
        self._active_turn_goal = goal
        self._active_turn_terminal = False

    def _serialize_turn_messages(self, messages: Optional[List[Any]]) -> List[Dict[str, Any]]:
        return serialize_turn_messages(messages)

    def _serialize_turn_message(self, message: Any) -> Dict[str, Any]:
        return serialize_turn_message(message)

    def _deserialize_turn_messages(self, messages: List[Dict[str, Any]]) -> List[Any]:
        return deserialize_turn_messages(messages)

    def _reset_mode_context_for_supervised_case(self, case_id: Optional[str] = None) -> None:
        self._active_turn_messages = None
        self._active_turn_goal = ""
        self._active_goal = ""
        self._carryover_state_memory = ""
        self._last_runtime_state_memory = ""
        self._last_runtime_state_memory_key = ""
        self._chat_turn_records = []
        self._active_supervised_case_id = str(case_id or "").strip()
        try:
            session = get_session_state()
            session.reset_runtime_constraints()
            session.set_active_evolution_txn(None)
            session.set_runtime_goal_packet(None)
        except Exception:
            pass
        try:
            self.prompt_manager.clear_state_memory(persist=False)
            self.prompt_manager.update_current_goal("")
        except Exception:
            pass

    def _maybe_reset_supervised_case_context(self) -> None:
        policy = self._get_mode_policy()
        if policy.mode != AgentMode.SUPERVISED_EVOLUTION:
            return
        case_id = str(getattr(self, "_pending_supervised_case_id", None) or "").strip()
        if case_id:
            if case_id != getattr(self, "_active_supervised_case_id", ""):
                self._reset_mode_context_for_supervised_case(case_id)
            return
        if (
            getattr(self, "_active_supervised_case_id", "")
            or getattr(self, "_active_turn_messages", None)
            or getattr(self, "_active_goal", "")
        ):
            self._reset_mode_context_for_supervised_case(None)

    def _capture_chat_dataset_candidate_if_needed(
        self,
        *,
        user_prompt: str,
        current_turn: int,
        tool_names: List[str],
        delegated: bool,
    ) -> None:
        policy = self._get_mode_policy()
        if not policy.capture_chat_dataset_candidates:
            return
        service = getattr(self, "chat_dataset_capture", None)
        if service is None or not service.should_capture_mode(policy.mode.value):
            return
        assistant_text = (getattr(self, "_last_visible_response_text", "") or "").strip()
        record = ChatTurnRecord(
            turn_number=int(current_turn or 0),
            user_message=(user_prompt or "").strip(),
            assistant_message=assistant_text,
            tool_calls=list(dict.fromkeys(tool_names or [])),
            tool_call_count=int(getattr(self, "_last_response_tool_calls", 0) or 0),
            had_delegation=bool(delegated),
            had_explicit_conclusion=bool("结论" in assistant_text or "总结" in assistant_text or "最终" in assistant_text),
            had_next_action=bool("下一步" in assistant_text or "建议" in assistant_text or "接下来" in assistant_text),
            metadata={"mode": policy.mode.value},
        )
        self._chat_turn_records.append(record)
        conversation_logger = getattr(logger, "conversation", None)
        source_log_path = ""
        session_id = ""
        if conversation_logger is not None:
            try:
                source_log_path = str(conversation_logger._get_session_file())
                session_id = str(getattr(conversation_logger, "_session_id", "") or "")
            except Exception:
                source_log_path = ""
                session_id = ""
        try:
            service.capture_candidate(
                mode=policy.mode.value,
                session_id=session_id or "chat_session",
                source_log_path=source_log_path,
                turns=self._chat_turn_records,
            )
        except Exception as exc:
            _debug_logger.warning(f"chat candidate capture skipped: {type(exc).__name__}: {exc}", tag="CHAT")

    def _run_chat_turn(
        self,
        user_prompt: str = None,
        goal_override: str = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        return self._run_orchestrated_turn(
            user_prompt=user_prompt,
            goal_override=goal_override,
            attachments=attachments,
        )

    def _run_evolution_turn(self, user_prompt: str = None, goal_override: str = None) -> bool:
        self._maybe_reset_supervised_case_context()
        return self._run_orchestrated_turn(user_prompt=user_prompt, goal_override=goal_override)

    def think_and_act(
        self,
        user_prompt: str = None,
        goal_override: str = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        policy = self._get_mode_policy()
        if policy.orchestrator_kind == "chat":
            return self._run_chat_turn(
                user_prompt=user_prompt,
                goal_override=goal_override,
                attachments=attachments,
            )
        return self._run_evolution_turn(user_prompt=user_prompt, goal_override=goal_override)

    def _run_orchestrated_turn(
        self,
        user_prompt: str = None,
        goal_override: str = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        """苏醒时执行一次思考和行动。

        Returns:
            True: 继续运行, False: 结束当前主循环
        """
        ui = get_ui()
        policy = self._get_mode_policy()
        if user_prompt is None:
            user_prompt = "开始自主进化"
        effective_goal = (
            _normalize_goal_from_chat_history(
                user_prompt,
                None if policy.mode == AgentMode.CHAT else goal_override,
                getattr(self, "_active_turn_messages", None),
            )
            or user_prompt
        )
        self._active_goal = effective_goal
        self._last_turn_metadata = {}
        self._ledger_conversation_fingerprint = ""
        self._last_llm_failure_attempts = 0
        self._last_llm_failure_max_attempts = 0
        stable_session_prompt = (
            policy.mode == AgentMode.CHAT
            and getattr(self, "_allow_session_subagent_auto_delegation", None) is False
        )
        prompt_goal = _SESSION_CHAT_PROMPT_GOAL if stable_session_prompt else effective_goal
        self.prompt_manager.update_current_goal(prompt_goal)
        agent_tool_policy = None
        try:
            from core.web.services import agent_directory_service

            current_runtime = agent_directory_service.current_agent_runtime()
            if isinstance(current_runtime, dict):
                agent_tool_policy = current_runtime.get("toolPolicy")
        except Exception:
            agent_tool_policy = None
        runtime_goal_packet = build_runtime_goal_packet(
            policy,
            prompt_goal,
            agent_tool_policy=agent_tool_policy if isinstance(agent_tool_policy, dict) else None,
        )
        if stable_session_prompt and runtime_goal_packet.allow_subagents:
            runtime_goal_packet = replace(runtime_goal_packet, allow_subagents=False)
        try:
            get_session_state().set_runtime_goal_packet(runtime_goal_packet)
        except Exception:
            pass
        set_goal_packet = getattr(self.prompt_manager, "set_runtime_goal_packet", None)
        get_goal_packet = getattr(self.prompt_manager, "get_runtime_goal_packet", None)
        try:
            current_goal_packet = get_goal_packet() if callable(get_goal_packet) else None
        except Exception:
            current_goal_packet = None
        if callable(set_goal_packet) and current_goal_packet != runtime_goal_packet:
            set_goal_packet(runtime_goal_packet)
        try:
            logger.log_action("runtime_goal_packet", {
                "source": runtime_goal_packet.source,
                "objective_type": runtime_goal_packet.objective_type,
                "allow_auto_continue": runtime_goal_packet.allow_auto_continue,
                "allow_file_writes": runtime_goal_packet.allow_file_writes,
                "allow_code_context": runtime_goal_packet.allow_code_context,
                "allow_git_commit": runtime_goal_packet.allow_git_commit,
                "allow_evolution_transaction": runtime_goal_packet.allow_evolution_transaction,
                "allow_subagents": runtime_goal_packet.allow_subagents,
            })
        except Exception:
            pass
        _record_agent_scene_event(
            "prompt",
            "agent.runtime_goal.bound",
            message="统一 agent 回合已绑定运行目标包。",
            fields={
                "source": runtime_goal_packet.source,
                "objectiveType": runtime_goal_packet.objective_type,
                "allowAutoContinue": runtime_goal_packet.allow_auto_continue,
                "allowFileWrites": runtime_goal_packet.allow_file_writes,
                "allowGitCommit": runtime_goal_packet.allow_git_commit,
                "allowEvolutionTransaction": runtime_goal_packet.allow_evolution_transaction,
                "allowSubagents": runtime_goal_packet.allow_subagents,
                "stableSessionPrompt": stable_session_prompt,
                "userRequestPlacement": "user_message" if stable_session_prompt else "runtime_goal",
            },
        )
        self._pending_lifecycle_action = None
        context_limit = getattr(
            self,
            "_context_window_limit",
            getattr(self, "_effective_max_token_limit", 16000),
        )
        self._seed_runtime_agent_context_for_turn(
            run_id=getattr(self, "_pending_supervised_case_id", None) or effective_goal
        )
        get_session_state().reset_runtime_constraints()
        self._last_runtime_state_memory = ""
        self._last_runtime_state_memory_key = ""
        self._runtime_state_memory_dirty = True
        self.prompt_manager.clear_state_memory(persist=False)
        initial_context_started = time.perf_counter()
        # Git worktree scans are tool-driven (e.g. get_git_status_summary_tool).
        # Do not auto-refresh git memory on every agent turn — that caused TimeoutExpired
        # main-loop failures and is the wrong ownership for git observation.
        initial_git_ms = 0
        initial_runtime_sync_started = time.perf_counter()
        self._sync_runtime_state_memory(force=True)
        initial_runtime_sync_ms = max(0, int((time.perf_counter() - initial_runtime_sync_started) * 1000))
        initial_runtime_state_memory_key = self._last_runtime_state_memory_key
        prompt_built_with_runtime_key = initial_runtime_state_memory_key
        initial_prompt_build_started = time.perf_counter()
        sp = self._build_system_prompt_for_turn(stable_session_prompt=stable_session_prompt)
        initial_prompt_build_ms = max(0, int((time.perf_counter() - initial_prompt_build_started) * 1000))
        self._cached_system_prompt = to_string(sp)
        _record_agent_scene_event(
            "prompt",
            "agent.initial_context.completed",
            message="Agent initial context prepared.",
            fields={
                "gitRefreshMs": initial_git_ms,
                "gitRefreshPolicy": "tool_driven",
                "runtimeStateSyncMs": initial_runtime_sync_ms,
                "promptBuildMs": initial_prompt_build_ms,
                "promptBuildCacheHit": bool(
                    getattr(
                        self.prompt_manager,
                        "last_build_stable_cache",
                        {},
                    ).get("all_hit")
                ),
                "totalMs": max(0, int((time.perf_counter() - initial_context_started) * 1000)),
                "stableSessionPrompt": stable_session_prompt,
                "excludedPromptSections": self._excluded_system_prompt_sections_for_turn(
                    stable_session_prompt=stable_session_prompt,
                ),
            },
        )
        dynamic_system_context_message = build_dynamic_system_context_message(sp)
        runtime_input_builder_for_turn = policy.runtime_input_builder
        if policy.mode == AgentMode.CHAT and attachments:
            runtime_input_builder_for_turn = lambda content: self._build_chat_user_message_for_turn(
                content,
                attachments,
            )
        pending_static_context_blocks = list(getattr(self, "_pending_static_context_blocks", []) or [])
        turn_static_context_blocks = list(pending_static_context_blocks)
        self._pending_static_context_blocks = []
        pending_runtime_context_blocks = list(getattr(self, "_pending_runtime_context_blocks", []) or [])
        self._pending_runtime_context_blocks = []
        pending_volatile_context_blocks = list(getattr(self, "_pending_volatile_context_blocks", []) or [])
        self._pending_volatile_context_blocks = []
        assembled_turn_messages = assemble_prepared_turn_messages(
            system_prompt=sp,
            user_prompt=user_prompt,
            effective_goal=effective_goal,
            active_turn_messages=self._active_turn_messages,
            active_turn_goal=self._active_turn_goal,
            build_system_message=build_cacheable_system_prefix_message,
            build_external_request_message=runtime_input_builder_for_turn,
            allow_append_user_message=policy.mode == AgentMode.CHAT and policy.keep_multi_turn_context,
            static_context_blocks=pending_static_context_blocks,
            runtime_context_blocks=pending_runtime_context_blocks,
            volatile_context_blocks=pending_volatile_context_blocks,
            dynamic_system_context_message=dynamic_system_context_message,
            prepare_turn_messages_fn=TurnOutcomeController.prepare_turn_messages,
            insert_static_fn=TurnOutcomeController.insert_static_context_after_system,
            insert_volatile_fn=TurnOutcomeController.insert_volatile_context_before_current_user,
            extend_cacheable_prefix_fn=extend_system_message_cacheable_prefix,
        )
        messages = assembled_turn_messages.messages
        # Per-turn send-path timing anchors open here (TTFT dark zone): stale
        # anchors from a previous turn are dropped BEFORE any of this turn's
        # pre-loop measurements, and a host-side history-seed timing stashed
        # by prepare_agent_turn rides with the first preflight event.
        self._turn_send_timing_anchors = {}
        self._turn_send_timing_anchors_emitted = {}
        pending_seed_history_ms = max(0, int(getattr(self, "_pending_seed_history_ms", 0) or 0))
        self._pending_seed_history_ms = 0
        if pending_seed_history_ms > 0:
            self._record_turn_send_timing_anchor("seedHistoryMs", pending_seed_history_ms)
        if policy.mode == AgentMode.CHAT:
            ledger_identity = self._chat_ledger_identity()
            if ledger_identity is not None:
                from core.chat.todo_checklist import restore_todo_context_from_journal

                journal_root, journal_session_id, journal_turn_id = ledger_identity
                todo_restore_started_at = time.perf_counter()
                messages = restore_todo_context_from_journal(
                    messages, project_root=journal_root,
                    session_id=journal_session_id, turn_id=journal_turn_id,
                )
                self._record_turn_send_timing_anchor(
                    "todoRestoreMs",
                    max(0, int((time.perf_counter() - todo_restore_started_at) * 1000)),
                )
        resumed_messages = assembled_turn_messages.resumed
        cacheable_prefix_merged = assembled_turn_messages.cacheable_prefix_merged
        if assembled_turn_messages.static_context_inserted:
            _record_agent_scene_event(
                "prompt",
                "agent.static_runtime_context_inserted_as_system",
                message="Stable Agent runtime context inserted into the turn system prefix.",
                fields={
                    "staticContextBlockCount": len(pending_static_context_blocks),
                    "staticContextChars": sum(len(str(b or "")) for b in pending_static_context_blocks),
                    "systemMessageKind": (
                        "cacheable_system_prefix" if cacheable_prefix_merged else "independent_system_message"
                    ),
                    "insertionPolicy": (
                        "system_cacheable_prefix"
                        if cacheable_prefix_merged
                        else "after_system_before_history"
                    ),
                    "cacheableSystemPrefixMerged": cacheable_prefix_merged,
                },
            )
        turn_status_bar_started = time.perf_counter()
        messages = self._apply_turn_status_bar(messages, iteration=0)
        self._record_turn_send_timing_anchor(
            "turnStatusBarMs",
            max(0, int((time.perf_counter() - turn_status_bar_started) * 1000)),
        )
        if assembled_turn_messages.dynamic_system_context_inserted:
            _record_agent_scene_event(
                "prompt",
                "agent.dynamic_system_context_inserted_before_current_user",
                message="Dynamic system suffix inserted after stable history and before the current user message.",
                fields={
                    "dynamicSystemContextChars": len(str(dynamic_system_context_message.content or "")),
                    "systemMessageKind": "independent_system_message",
                    "insertionPolicy": "after_history_before_current_user",
                    "cachePrefixPlacement": "outside_stable_prefix",
                },
            )
            _record_agent_scene_event(
                "prompt",
                "agent.runtime_context_omitted_from_model_input",
                message="Dynamic runtime context was omitted from the LLM message list.",
                fields={
                    "runtimeContextBlockCount": len(pending_runtime_context_blocks),
                    "runtimeContextChars": sum(len(str(b or "")) for b in pending_runtime_context_blocks),
                    "insertionPolicy": "omitted_from_model_input",
                    "cachePrefixPlacement": "not_in_payload",
                },
            )
        try:
            threshold_estimate_started = time.perf_counter()
            threshold_estimate_tokens = self._estimate_context_input_tokens(
                messages,
                self._automatic_context_compression_threshold_tokens(),
            )
            self._record_turn_send_timing_anchor(
                "thresholdEstimateMs",
                max(0, int((time.perf_counter() - threshold_estimate_started) * 1000)),
            )
            get_ui().note_context_window(
                threshold_estimate_tokens,
                context_limit,
            )
        except Exception:
            pass

        if not self._system_prompt_written:
            logger.write_system_prompt(self._cached_system_prompt)
            self._system_prompt_written = True

        logger.log_external_request(user_prompt)
        if resumed_messages:
            ui.add_log("承接上一轮未完成上下文继续推进。", "INFO")
        current_turn = logger._turn_count
        logger.start_turn(current_turn)
        ui.note_turn_start(current_turn)
        llm_config = self.config.llm
        model_name = (
            llm_config.get_profile(role="primary").model
            if hasattr(llm_config, "get_profile")
            else getattr(llm_config, "model_name", "unknown")
        )
        llm_request_log_started = time.perf_counter()
        logger.log_llm_request(messages, model=model_name)
        self._record_turn_send_timing_anchor(
            "llmRequestLogMs",
            max(0, int((time.perf_counter() - llm_request_log_started) * 1000)),
        )
        self._compression_count_this_turn = 0
        self._last_compression_iteration = 0
        self._context_compression_retry_used = False
        self._stream_recovery_retry_count = 0
        try:
            from core.chat.stream_recovery import bind_committed_tool_results

            bind_committed_tool_results({})
        except Exception:
            pass
        reset_verify_on_stop_turn()
        round_state = self._create_round_state()
        lifecycle_action: Optional[str] = None
        turn_tool_names: List[str] = []
        delegated_this_turn = False
        round_return_ok = True
        # Boundary-pause evidence: tool call ids captured by the model but not
        # yet executed. Read by the TurnPauseRequested handler to record
        # pendingToolCallIds; cleared once the captured calls executed.
        self._turn_pending_tool_call_ids = []
        try:
            self._raise_if_turn_stop_requested()
            provider_replay_state = (
                getattr(self, "_chat_provider_replay_state", None)
                if policy.mode == AgentMode.CHAT
                else None
            )
            responses_continuation_disabled = False
            for _ in range(round_state.max_iterations):
                # TTFT 批七 C 段锚点：循环头（停止检查 + guidance rebind +
                # 迭代推进）位于 totalPreflightMs 计时起点之前，此前完全无观测。
                iteration_head_started_at = time.perf_counter()
                self._turn_pending_tool_call_ids = []
                self._raise_if_turn_stop_requested()
                # Mid-turn steer: guidance submitted while this turn runs lands
                # before the next model request instead of the next prompt build.
                guidance_rebind_started_at = time.perf_counter()
                messages = self._apply_turn_guidance_messages(messages)
                guidance_rebind_ms = max(
                    0, int((time.perf_counter() - guidance_rebind_started_at) * 1000)
                )
                self._record_turn_send_timing_anchor("guidanceRebindMs", guidance_rebind_ms)
                iteration = round_state.next_iteration()
                self._record_turn_send_timing_anchor(
                    "iterationHeadMs",
                    max(
                        0,
                        int((time.perf_counter() - iteration_head_started_at) * 1000)
                        - guidance_rebind_ms,
                    ),
                )
                pre_llm_started = time.perf_counter()
                ui.update_status(
                    "THINKING",
                    **round_state.thinking_status(user_prompt),
                )
                # Git memory is not refreshed here; agents must call git tools when needed.
                git_refresh_ms = 0
                # Runtime state memory: only re-sync when marked dirty (after tools / side effects).
                runtime_sync_started = time.perf_counter()
                did_runtime_sync = bool(getattr(self, "_runtime_state_memory_dirty", False))
                self._sync_runtime_state_memory()
                runtime_sync_ms = (
                    max(0, int((time.perf_counter() - runtime_sync_started) * 1000))
                    if did_runtime_sync
                    else 0
                )
                prompt_build_started = time.perf_counter()
                prompt_build_reused = _can_reuse_system_prompt(
                    has_cached_prompt=bool(self._cached_system_prompt),
                    prompt_built_with_runtime_key=prompt_built_with_runtime_key,
                    current_runtime_state_memory_key=self._last_runtime_state_memory_key,
                )
                if prompt_build_reused:
                    current_sp = sp
                else:
                    current_sp = self._build_system_prompt_for_turn(
                        stable_session_prompt=stable_session_prompt
                    )
                    sp = current_sp
                    prompt_built_with_runtime_key = self._last_runtime_state_memory_key
                current_prompt = to_string(current_sp)
                if current_prompt != self._cached_system_prompt:
                    messages = refresh_system_prefix_on_messages(
                        messages=messages,
                        system_prompt=current_sp,
                        static_context_blocks=turn_static_context_blocks,
                        build_cacheable_prefix_fn=build_cacheable_system_prefix_message,
                        is_dynamic_system_context_fn=is_dynamic_system_context_message,
                        build_dynamic_system_context_fn=build_dynamic_system_context_message,
                        extend_cacheable_prefix_fn=extend_system_message_cacheable_prefix,
                        insert_volatile_fn=TurnOutcomeController.insert_volatile_context_before_current_user,
                    )
                    self._cached_system_prompt = current_prompt
                # Live runtime status (budget/progress/mental) — every iteration.
                messages = self._apply_turn_status_bar(messages, iteration=iteration)
                prompt_build_ms = max(0, int((time.perf_counter() - prompt_build_started) * 1000))
                context_estimate_started = time.perf_counter()
                # Single estimate for UI + compress gate. Far under the compress
                # threshold uses a conservative char upper bound (no full precise walk).
                compress_threshold_tokens = self._automatic_context_compression_threshold_tokens()
                current_tokens = self._estimate_context_input_tokens(
                    messages,
                    compress_threshold_tokens,
                )
                try:
                    ui.note_context_window(current_tokens, context_limit)
                except Exception:
                    pass
                context_estimate_ms = max(0, int((time.perf_counter() - context_estimate_started) * 1000))
                # TTFT 批七 C 段锚点：压缩闸区（delegation 检查 + 压缩判定 +
                # 微压缩计量 + 按需压缩执行）在 totalPreflightMs 内但未单项透出。
                compression_gate_started_at = time.perf_counter()

                delegated = None
                delegation_ms = 0
                self._raise_if_turn_stop_requested()

                # 硬限制：超出最大上下文时强制压缩；provider/工具请求的压缩
                # 在同一个模型调用前闸口消费，避免标志无人消费就失败收口。
                compression_triggered = self._should_automatically_compress(current_tokens)
                compression_trigger_source = "auto" if compression_triggered else ""
                compression_reason = "达到配置的上下文压缩阈值" if compression_triggered else ""
                # 微压缩 tier：估算落入 [微压缩触发线, 全量触发线) 时先做读时
                # 投影，清除白名单工具的旧工具结果；重估降到全量触发线之下则
                # 本轮不触发全量压缩（ledger 不动，下轮按 ledger 重建同视图）。
                # 触发判定用混合计量：以最近一条已提交 provider usage 为基数，
                # 仅对其后消息做本地估算；无锚点时回退纯估算（与原行为等价）。
                micro_compact_state: Optional[Dict[str, Any]] = None
                if not compression_triggered:
                    micro_trigger_tokens = self._micro_compact_trigger_tokens()
                    if micro_trigger_tokens > 0 and self._micro_compact_enabled():
                        gate_tokens, gate_metering = self._micro_compact_gate_metering(
                            messages,
                            fallback_tokens=current_tokens,
                            trigger_tokens=micro_trigger_tokens,
                        )
                        if gate_tokens >= micro_trigger_tokens:
                            messages, micro_compact_state = self._apply_micro_compact_messages(
                                messages,
                                iteration=iteration,
                                estimated_tokens=gate_tokens,
                                trigger_tokens=micro_trigger_tokens,
                                metering=gate_metering,
                            )
                            # 只在投影分支内消费 state：gate_tokens 低于触发线时
                            # micro_compact_state 保持 None，不得对其求值。
                            if micro_compact_state.get("applied"):
                                current_tokens = self._estimate_context_input_tokens(
                                    messages,
                                    compress_threshold_tokens,
                                )
                                try:
                                    ui.note_context_window(current_tokens, context_limit)
                                except Exception:
                                    pass
                                if current_tokens > compress_threshold_tokens:
                                    compression_triggered = True
                                    compression_trigger_source = "auto"
                                    compression_reason = "微压缩后仍高于全量压缩触发线"
                if not compression_triggered and is_compression_requested():
                    requested_source = compression_request_source() or "manual"
                    compression_reason = consume_compression_request() or "provider context limit"
                    compression_trigger_source = (
                        "provider_limit" if requested_source == "provider_limit" else "manual"
                    )
                    compression_triggered = True
                if compression_triggered:
                    messages, should_break, compression_stop_reason = self._compress_messages(
                        messages,
                        iteration,
                        reason=compression_reason,
                        trigger_source=compression_trigger_source,
                    )
                    # Re-estimate only after messages actually changed.
                    after_tokens = self._estimate_context_input_tokens(messages)
                    try:
                        ui.note_context_window(after_tokens, context_limit)
                    except Exception:
                        pass
                    if compression_stop_reason and not should_break:
                        # 压缩成功但命中非预算类收轮理由（迭代上限/非对话模式
                        # 紧急压缩）：说真话收束，不再伪装成预算耗尽。历史上
                        # 这两类理由借 should_break 通道返回，被下方分支统一
                        # 误标为 context_budget_exhausted。
                        self._record_compression_turn_stop(
                            stop_reason=compression_stop_reason,
                            iteration=iteration,
                            before_tokens=current_tokens,
                            after_tokens=after_tokens,
                            messages=messages,
                        )
                        break
                    if should_break:
                        # 压缩成功但仍触发 fail-closed 时不能静默 break：用户侧
                        # 只看到“压缩完成”然后没有后续输出，会话表现为卡死。
                        # 先补一条可见 notice，再落结构化 turn 诊断，让这一轮
                        # 以可读原因结束（context_budget_exhausted）。
                        if bool(getattr(self, "_last_context_compression_applied", False)):
                            messages.append(build_runtime_notice_message(
                                f"上下文已压缩（{current_tokens} → {after_tokens} tokens），"
                                f"但仍未满足安全输入预算，本轮不再调用模型。"
                            ))
                            try:
                                ui.add_log(
                                    "[上下文预算] 压缩后 "
                                    f"{after_tokens} tokens 仍不满足安全输入预算，"
                                    "本轮停止调用模型（context_budget_exhausted）。",
                                    "ERROR",
                                )
                            except Exception:
                                pass
                        if not bool(getattr(self, "_last_turn_failed", False)):
                            self._record_turn_failure_diagnostic(
                                category="context_error",
                                reason_code="context_budget_exhausted",
                                reason_summary="上下文压缩后仍超出安全输入预算",
                                reason_detail=(
                                    "压缩已执行，但压缩结果仍超过硬输入上限或切断了"
                                    "未完结的工具调用链，模型调用被跳过；请新开会话或"
                                    "缩短上下文后重试（context_budget_exhausted）。"
                                ),
                                chain_stage="llm_preflight",
                                event_code="agent.context_budget_exhausted",
                                retryable=False,
                                recovery_action="compress_context_or_new_session",
                                fields={
                                    **dict(getattr(self, "_last_context_compression_failure_fields", {}) or {}),
                                    "iteration": iteration,
                                    "compressedTokens": after_tokens,
                                    "beforeTokens": current_tokens,
                                    "messageCount": len(messages),
                                },
                            )
                        break
                    # 只有实际缩减上下文时才写 notice，禁止把 guard skip 伪装成已压缩。
                    if bool(getattr(self, "_last_context_compression_applied", False)):
                        messages.append(build_context_compression_notice(current_tokens, after_tokens))
                        if provider_replay_state is not None:
                            # Responses 续锚与轮内压缩互斥：压缩只重写本地
                            # messages，provider 侧历史仍停在旧 response_id；
                            # continuation input 只带 pending outputs 和新
                            # user 消息，压缩摘要进不去，provider 侧历史永不
                            # 缩减，provider_limit 重试梯子会反复超限。压缩
                            # 生效后本回合内禁用续传锚，后续 send 走 full_input
                            # 全量编码，provider 侧上下文真实重置为压缩后内容。
                            responses_continuation_disabled = True
                            provider_replay_state = provider_replay_state.without_response_id()
                            _record_agent_scene_event(
                                "llm",
                                "agent.responses_continuation.compression_reset",
                                message="Intra-turn context compression applied; dropping the Responses continuation anchor so the next send replays the compressed payload statelessly.",
                                fields={
                                    "iteration": iteration,
                                    "reason": "context_compression_applied",
                                },
                            )
                    # The send gate and telemetry must measure the compressed
                    # payload, including the notice appended above. The old
                    # estimate can exceed the limit even when compression fits.
                    current_tokens = self._estimate_context_input_tokens(messages)
                self._raise_if_turn_stop_requested()
                self._record_turn_send_timing_anchor(
                    "compressionGateMs",
                    max(0, int((time.perf_counter() - compression_gate_started_at) * 1000)),
                )
                # TTFT 批七 C 段锚点：遥测写段（preflight 事件写 + emitted 快照
                # + route timing 尾部事件写）整体计时，滞后一拍透出（最终 send
                # 由 agent.llm_send.final_timing 补发）。
                preflight_telemetry_started_at = time.perf_counter()
                _record_agent_scene_event(
                    "llm",
                    "agent.llm_preflight.completed",
                    message="Agent LLM preflight completed.",
                    fields={
                        "iteration": iteration,
                        "messageCount": len(messages),
                        "contextEstimatedTokens": current_tokens,
                        "contextCompressionThresholdTokens": compress_threshold_tokens,
                        "contextCompressionTriggered": compression_triggered,
                        "contextMicroCompactApplied": bool(
                            (micro_compact_state or {}).get("applied")
                        ),
                        "gitRefreshMs": git_refresh_ms,
                        "runtimeStateSyncMs": runtime_sync_ms,
                        "promptBuildMs": prompt_build_ms,
                        "promptBuildReused": prompt_build_reused,
                        "promptBuildCacheHit": bool(
                            getattr(
                                self.prompt_manager,
                                "last_build_stable_cache",
                                {},
                            ).get("all_hit")
                        ),
                        "contextEstimateMs": context_estimate_ms,
                        "delegationMs": delegation_ms,
                        # Send-path timing anchors (TTFT dark zone): preflight
                        # keys are measured before this event; route-side keys
                        # (reconcile/invoke-prep/E-segment) lag by one send on
                        # agent.llm_send.route_timing because the combined key
                        # set would overflow the scene event field cap. The
                        # final send's values are flushed by
                        # agent.llm_send.final_timing at turn end.
                        **{
                            anchor_key: anchor_value
                            for anchor_key, anchor_value in dict(
                                getattr(self, "_turn_send_timing_anchors", {}) or {}
                            ).items()
                            if anchor_key in _TURN_SEND_PREFLIGHT_ANCHOR_KEYS
                        },
                        "totalPreflightMs": max(0, int((time.perf_counter() - pre_llm_started) * 1000)),
                    },
                )
                # Snapshot which anchor values already rode a preflight event;
                # agent.llm_send.final_timing only reports later measurements
                # (reconcile/invoke-prep of the final send) at turn end.
                self._turn_send_timing_anchors_emitted = {
                    "iteration": iteration,
                    **{
                        anchor_key: anchor_value
                        for anchor_key, anchor_value in dict(
                            getattr(self, "_turn_send_timing_anchors", {}) or {}
                        ).items()
                        if anchor_key in _TURN_SEND_TIMING_ANCHOR_KEYS
                    },
                }
                # TTFT 批七：route 段锚点（reconcile/ledger 加载/invoke 前组装）
                # 超出 runtime scene 事件 24 字段上限，不进 preflight；按
                # prepare_tail_timings 先例用专用尾部事件滞后一拍透出。
                route_anchor_fields = {
                    anchor_key: anchor_value
                    for anchor_key, anchor_value in dict(
                        getattr(self, "_turn_send_timing_anchors", {}) or {}
                    ).items()
                    if anchor_key in _TURN_SEND_ROUTE_ANCHOR_KEYS
                }
                if route_anchor_fields:
                    _record_agent_scene_event(
                        "llm",
                        "agent.llm_send.route_timing",
                        message="Agent LLM send route-side timing anchors measured after the previous preflight event.",
                        fields={
                            "iteration": iteration,
                            **route_anchor_fields,
                        },
                    )
                self._record_turn_send_timing_anchor(
                    "preflightTelemetryMs",
                    max(0, int((time.perf_counter() - preflight_telemetry_started_at) * 1000)),
                )
                # Hard input-limit preflight: never invoke the model when the
                # estimated input still exceeds the versioned hard limit
                # (auditable context_budget_exhausted, fail-closed).
                if self._context_budget_preflight_guard(
                    estimated_tokens=current_tokens,
                    iteration=iteration,
                    message_count=len(messages),
                ):
                    # The guard already recorded the structured
                    # context_budget_exhausted diagnostic and set
                    # _last_turn_failed; just close the turn here.
                    break
                if policy.mode == AgentMode.CHAT:
                    messages, reconcile_ok = self._reconcile_chat_conversation_before_llm(messages)
                    if not reconcile_ok:
                        break
                try:
                    invocation_result = self._invoke_llm(messages, replay_state=provider_replay_state)
                except TurnGuidanceRequested:
                    self._commit_guidance_interrupted_stream(ui, messages)
                    continue
                if (
                    invocation_result is None
                    and provider_replay_state is not None
                    and bool(getattr(provider_replay_state, "response_id", ""))
                    and not responses_continuation_disabled
                ):
                    continuation_rejected = _provider_rejected_responses_continuation(
                        category=getattr(self, "_last_llm_error_category", ""),
                        message=getattr(self, "_last_llm_error_message", ""),
                        details=getattr(self, "_last_llm_error_details", {}),
                    )
                    if continuation_rejected:
                        responses_continuation_disabled = True
                        provider_replay_state = provider_replay_state.without_response_id()
                        _record_agent_scene_event(
                            "llm",
                            "agent.responses_continuation.fallback",
                            message="Responses continuation rejected; retrying once with stateless replay.",
                            fields={
                                "iteration": iteration,
                                "reason": "provider_rejected_previous_response_id",
                            },
                        )
                        try:
                            invocation_result = self._invoke_llm(messages, replay_state=provider_replay_state)
                        except TurnGuidanceRequested:
                            self._commit_guidance_interrupted_stream(ui, messages)
                            continue
                if invocation_result is None:
                    provider_context_error = (
                        str(getattr(self, "_last_llm_error_category", "") or "").strip()
                        == "context_length_error"
                    )
                    if provider_context_error:
                        can_retry = (
                            not self._context_compression_retry_used
                            and self._provider_context_compression_retries
                            < _MAX_PROVIDER_CONTEXT_COMPRESSION_RETRIES
                        )
                        if can_retry:
                            self._context_compression_retry_used = True
                            self._provider_context_compression_retries += 1
                            if not is_compression_requested():
                                request_compression(
                                    "LLM provider reported context limit: context_length_error",
                                    source="provider_limit",
                                )
                            ui.add_log("模型报告上下文超限：已请求压缩，本轮回退重试一次。", "WARN")
                            continue
                        ui.add_log(
                            "模型报告上下文超限，压缩未释放足够空间；本轮结束，"
                            "请开启新会话或减少输入后重试。",
                            "ERROR",
                        )
                    elif self._recover_failed_model_stream():
                        ui.add_log(
                            "模型输出中断，没提交的半截已经丢掉，正在重新请求。",
                            "WARN",
                        )
                        continue
                    consecutive_failures = round_state.note_llm_failure()
                    self._last_turn_failed = True
                    ui.update_status(
                        "ERROR",
                        **round_state.current_status(),
                    )
                    ui.add_log(
                        f"LLM 调用失败（第 {consecutive_failures} 次连续失败）", "ERROR"
                    )
                    stop_reason = self._get_turn_outcome_controller().should_stop_after_llm_failure(
                        category=self._last_llm_error_category,
                        retryable=self._last_llm_error_retryable,
                        consecutive_failures=consecutive_failures,
                        iteration=iteration,
                        attempts=self._last_llm_failure_attempts,
                        max_attempts=self._last_llm_failure_max_attempts,
                    )
                    if stop_reason:
                        ui.add_log(stop_reason, "WARN")
                        llm_error_details = dict(getattr(self, "_last_llm_error_details", {}) or {})
                        safe_projection_details = _safe_llm_error_diagnostic_details(llm_error_details)
                        self._last_turn_metadata = {
                            **dict(getattr(self, "_last_turn_metadata", {}) or {}),
                            "llm_failure": {
                                "category": self._last_llm_error_category or "",
                                "retryable": bool(self._last_llm_error_retryable),
                                "recovery_action": self._last_llm_recovery_action or "",
                                "message": self._last_llm_error_message or "",
                                "exception_type": llm_error_details.get("exception_type", ""),
                                "exception_message": llm_error_details.get("exception_message", ""),
                                "provider": llm_error_details.get("provider", ""),
                                "model": llm_error_details.get("model", ""),
                                "api_base": llm_error_details.get("api_base", ""),
                                "consecutive_failures": consecutive_failures,
                                "attempts": self._last_llm_failure_attempts,
                                "max_attempts": self._last_llm_failure_max_attempts,
                                "stop_reason": stop_reason,
                                "payload_validation": safe_projection_details,
                            },
                        }
                        break
                    self._publish_llm_retry_status(
                        attempt=max(consecutive_failures, int(self._last_llm_failure_attempts or 0)),
                        max_attempts=int(self._last_llm_failure_max_attempts or MAX_CONSECUTIVE_FAILURES),
                    )
                    if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                        ui.add_log(
                            f"连续失败达到 {MAX_CONSECUTIVE_FAILURES} 次，停止运行。",
                            "ERROR",
                        )
                        break
                    continue
                if isinstance(invocation_result, tuple) and len(invocation_result) == 2:
                    turn_outcome, response = invocation_result
                else:
                    response = invocation_result
                    compatibility_scope = InvocationScope(
                        session_id=str(getattr(self, "session_id", "") or "agent-session"),
                        turn_id=str(
                            getattr(current_turn, "turn_id", "")
                            or getattr(current_turn, "id", "")
                            or f"turn-{iteration}"
                        ),
                        invocation_id=f"compatibility-{iteration}",
                        iteration=max(0, int(iteration or 0)),
                    )
                    turn_outcome = canonical_outcome_from_message(response, scope=compatibility_scope)
                provider_replay_state = turn_outcome.replay_state
                self._provider_context_compression_retries = 0
                if responses_continuation_disabled and provider_replay_state is not None:
                    provider_replay_state = provider_replay_state.without_response_id()
                if policy.mode == AgentMode.CHAT:
                    self._chat_provider_replay_state = provider_replay_state

# 轻量预解析：先看 raw_content / tool_calls / xml_tool_calls，重活留给 finalize
                response_preview = self._get_response_processor().preview(response)
                raw_content = response_preview.raw_content
                _debug_logger.debug(f"content 长度={len(raw_content)}", tag="RAW")
                tool_call_count = response_preview.tool_call_count
                has_tool_calls = response_preview.has_tool_calls
                try:
                    iteration_decision = TurnOutcomeController.decide_llm_iteration(turn_outcome)
                except ValueError as exc:
                    consecutive_failures = round_state.note_llm_failure()
                    self._record_turn_failure_diagnostic(
                        category="protocol_error",
                        reason_code="canonical_turn_outcome_missing",
                        reason_summary="模型响应未完成规范化",
                        reason_detail="模型已返回，但响应适配器没有生成 canonical TurnOutcome。",
                        chain_stage="llm_response_normalization",
                        event_code="llm.turn_outcome.missing",
                        exception_type=type(exc).__name__,
                        fields={
                            "iteration": iteration,
                            "consecutiveFailures": consecutive_failures,
                        },
                    )
                    ui.update_status("ERROR", **round_state.current_status())
                    ui.add_log("LLM 响应缺少 canonical TurnOutcome，本轮失败收口。", "ERROR")
                    break
                tool_call_count = len(iteration_decision.tool_calls)
                has_tool_calls = iteration_decision.should_execute_tools
                round_state.note_turn_outcome(iteration_decision.outcome.kind)
                from core.infrastructure.event_bus import EventNames

                self.event_bus.publish(
                    EventNames.LLM_RESPONSE,
                    {"turn_outcome": iteration_decision.outcome},
                    source="agent.canonical_turn_outcome",
                    blocking=True,
                )
                _record_agent_scene_event(
                    "llm",
                    "llm.turn_outcome.finalized",
                    message="Agent accepted canonical TurnOutcome for iteration control.",
                    fields={
                        "iteration": iteration,
                        "outcomeKind": iteration_decision.outcome.kind,
                        "terminalEventSeen": bool(iteration_decision.outcome.terminal_event_seen),
                        "pendingCallCount": len(iteration_decision.outcome.pending_tool_call_ids),
                        "toolCallCount": tool_call_count,
                        "invocationId": iteration_decision.outcome.identity.invocation_id,
                    },
                )

                # ── 感知层触发 ──
                state_block_str = self._get_response_surface_controller().build_state_block(
                    raw_content=raw_content,
                    has_tool_calls=has_tool_calls,
                    consecutive_failures=round_state.consecutive_failures,
                    iteration=iteration,
                    messages=messages,
                    mental_model=self.mental_model,
                    effective_max_token_limit=self._effective_max_token_limit,
                    mental_model_enabled=self.is_mental_model_enabled_for_turn(),
                )

# <state> 注入：剥离模型输出中的回显，防止雪球效应
                processed = self._get_response_processor().finalize(
                    response, response_preview, state_block_str
                )
                self._apply_active_components_request(processed)
                self._get_response_surface_controller().apply_state_feedback(
                    processed=processed,
                    record_language_drift=self._record_language_drift,
                    record_inference_activity=self._record_inference_activity,
                    mental_model_enabled=self.is_mental_model_enabled_for_turn(),
                )
                # 进展标记
                round_state.note_progress()
                self._last_turn_failed = False

                # Token 使用统计
                token_usage = self._get_response_surface_controller().record_token_usage(
                    response=response,
                    round_state=round_state,
                    current_turn=current_turn,
                    messages=messages,
                    raw_content=raw_content,
                    estimate_output_tokens=estimate_tokens_precise,
                )
                input_tokens, output_tokens = token_usage
                self._record_turn_cache_diagnostics(
                    token_usage=token_usage,
                    response=response,
                    messages=messages,
                    current_turn=current_turn,
                )

                logger.log_llm_response(
                    raw_content,
                    raw_response=raw_content,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    tool_call_count=tool_call_count,
                )

                # 输出思考内容到 UI
                response_surface = self._get_response_surface_controller().emit_visible_response(
                    raw_content=raw_content,
                    processed=processed,
                    tool_call_count=tool_call_count,
                )
                self._last_visible_response_text = response_surface["last_visible_response_text"]
                self._last_response_tool_calls = response_surface["last_response_tool_calls"]
                reasoning_content = ResponseProcessor.coerce_content_text(
                    (getattr(response, "additional_kwargs", None) or {}).get("reasoning_content", "")
                ).strip()
                if reasoning_content:
                    self._last_turn_metadata = {
                        **dict(getattr(self, "_last_turn_metadata", {}) or {}),
                        "reasoning_content": reasoning_content,
                    }
                # Answer-channel leak guard telemetry (marker names/booleans
                # only). Flows into the session result so persist can show the
                # user-visible "leak retried" notice.
                outcome_leak_metadata = (
                    getattr(turn_outcome, "metadata", None)
                    if isinstance(getattr(turn_outcome, "metadata", None), Mapping)
                    else None
                )
                if outcome_leak_metadata and (
                    "leakMarkers" in outcome_leak_metadata or "leakRetried" in outcome_leak_metadata
                ):
                    self._last_turn_metadata = {
                        **dict(getattr(self, "_last_turn_metadata", {}) or {}),
                        "answer_channel_leak": {
                            "leakMarkers": list(outcome_leak_metadata.get("leakMarkers") or ()),
                            "leakRecovered": bool(outcome_leak_metadata.get("leakRecovered")),
                            "leakRetried": bool(outcome_leak_metadata.get("leakRetried")),
                        },
                    }
                if processed.state_info:
                    self._last_turn_metadata = {
                        **dict(getattr(self, "_last_turn_metadata", {}) or {}),
                        "state_info": dict(processed.state_info),
                    }

                tool_calls = list(iteration_decision.tool_calls)
                # Boundary-pause evidence: these calls arrived with the model
                # response and are pending until execute_tools consumes them.
                self._turn_pending_tool_call_ids = [
                    str(tool_call.get("id") or "").strip()
                    for tool_call in tool_calls
                    if str(tool_call.get("id") or "").strip()
                ]
                response_tool_names = [
                    str(tool_call.get("name") or "").strip()
                    for tool_call in tool_calls
                    if str(tool_call.get("name") or "").strip()
                ]
                round_state.note_response_tools(
                    tool_call_count,
                    self._last_visible_response_text,
                    tool_names=response_tool_names,
                )
                self._report_round_state_stall_signals(round_state)
                turn_tool_names.extend(response_tool_names)
                verify_finish = (
                    take_verify_finish(can_continue=iteration < round_state.max_iterations)
                    if iteration_decision.should_finish
                    else None
                )
                verify_nudge = bool(verify_finish and verify_finish.action == "nudge")
                if iteration_decision.should_execute_tools:
                    ui.update_status(
                        "ACTING",
                        **round_state.acting_status(len(tool_calls)),
                    )
                elif verify_nudge:
                    ui.update_status(
                        "WORKING",
                        **round_state.current_status(),
                    )
                elif iteration_decision.should_finish:
                    ui.update_status(
                        "SUCCESS",
                        **round_state.current_status(),
                    )
                else:
                    ui.update_status(
                        "ERROR",
                        **round_state.current_status(),
                    )
                messages.append(
                    processed.build_ai_message(
                        response,
                        tool_calls_override=tool_calls,
                    )
                )
                self._raise_if_turn_stop_requested()
                if verify_nudge:
                    messages.append(build_chat_guidance_message(verify_finish.text))
                    ui.add_log("改动之后还没有新的通过记录，本轮先不收工。", "INFO")
                    continue
                if iteration_decision.should_finish:
                    if verify_finish is not None and verify_finish.action == "allow_unverified":
                        self._last_turn_metadata = {
                            **dict(getattr(self, "_last_turn_metadata", {}) or {}),
                            "verifyOnStop": verify_finish.reason,
                        }
                        ui.add_log("没有新的通过记录，本轮仍按模型原文收工。", "WARN")
                    ui.add_log("模型已返回 canonical final_answer，本轮收束。", "INFO")
                    break
                if iteration_decision.should_stop_unsuccessfully:
                    round_state.note_llm_failure()
                    self._record_turn_failure_diagnostic(
                        category="protocol_error",
                        reason_code="canonical_turn_unsuccessful",
                        reason_summary="模型返回了非成功 canonical 终态",
                        reason_detail=(
                            f"canonical TurnOutcome 以 {iteration_decision.outcome.kind} 结束，未标记完成。"
                        ),
                        chain_stage="agent_outcome_evaluation",
                        event_code="llm.turn_outcome.unsuccessful",
                        fields={"outcomeKind": iteration_decision.outcome.kind, "iteration": iteration},
                    )
                    ui.add_log(
                        f"模型本轮以 canonical {iteration_decision.outcome.kind} 终止，未标记完成。",
                        "ERROR",
                    )
                    break
                if not iteration_decision.should_execute_tools:
                    round_state.note_llm_failure()
                    self._record_turn_failure_diagnostic(
                        category="protocol_error",
                        reason_code="canonical_tool_calls_empty",
                        reason_summary="模型返回的工具终态没有可执行调用",
                        reason_detail="canonical tool_calls outcome 未包含可执行工具。",
                        chain_stage="agent_tool_dispatch",
                        event_code="llm.turn_outcome.empty_tools",
                        fields={"iteration": iteration},
                    )
                    ui.add_log("canonical tool_calls outcome 未包含可执行工具，本轮失败收口。", "ERROR")
                    break
                round_state.add_tool_calls(len(tool_calls))
                self._raise_if_turn_stop_requested()
                executable_tool_calls = []
                for tool_call in tool_calls:
                    tool_name = str(tool_call.get("name") or "").strip()
                    if self._is_tool_visible_to_current_agent(tool_name):
                        executable_tool_calls.append(tool_call)
                        continue
                    result = self._hidden_tool_call_message(tool_name)
                    _record_agent_scene_event(
                        "tool_visibility",
                        "agent.hidden_tool_call.blocked",
                        message="Canonical tool call was blocked before ToolExecutor.",
                        fields={
                            "agentId": str((getattr(self, "runtime_agent_binding", {}) or {}).get("agentId") or "").strip(),
                            "toolName": tool_name,
                            "visibleToolCount": len(getattr(self, "key_tool_maps", set()) or []),
                        },
                    )
                    self._remember_tool_output(tool_call, result, None)
                    self.tool_lifecycle.handle_tool_result(tool_call, result, None, messages)
                    self._persist_hidden_tool_block_to_ledger(tool_call, result)
                lifecycle_action = (
                    self.tool_lifecycle.execute_tools(executable_tool_calls, messages)
                    if executable_tool_calls
                    else None
                )
                # The captured calls have executed (a pause never interrupts
                # them), so nothing is pending for the post-tool boundary.
                self._turn_pending_tool_call_ids = []
                # Tools (and tool blockers / validation notes) may change runtime state memory.
                if executable_tool_calls or tool_calls:
                    self._mark_runtime_state_memory_dirty()
                self._raise_if_turn_stop_requested()
                if lifecycle_action == "turn_complete":
                    round_state.note_lifecycle_completion()
                    get_session_state().note_scope_completion("当前事务已完成，停止当前轮继续扩散。")
                    self._mark_runtime_state_memory_dirty()
                if lifecycle_action == "tool_budget_exhausted":
                    # Hard stop: budget resets on the next user message's auth install.
                    self._mark_runtime_state_memory_dirty()
                lifecycle_decision = (
                    self._get_turn_outcome_controller().handle_lifecycle_action(lifecycle_action)
                    if lifecycle_action
                    else LifecycleDecision()
                )
                if lifecycle_decision.pending_action:
                    self._pending_lifecycle_action = lifecycle_decision.pending_action
                if lifecycle_decision.info_log:
                    ui.add_log(lifecycle_decision.info_log, "INFO")
                if not lifecycle_decision.continue_main_loop:
                    return False
                if lifecycle_decision.break_round:
                    break
                if tool_calls:
                    ui.update_status(
                        "WORKING",
                        **round_state.current_status(),
                    )

                # 检查压缩请求（compress_context_tool 设置的标志）
                if is_compression_requested():
                    requested_source = compression_request_source() or "manual"
                    reason = consume_compression_request()
                    _debug_logger.info(f"[压缩] 感知层请求压缩: {reason}", tag="STATE")
                    messages, _, _ = self._compress_messages(
                        messages,
                        iteration,
                        reason=reason,
                        trigger_source=requested_source,
                    )
                    self._mark_runtime_state_memory_dirty()
                    self._raise_if_turn_stop_requested()

        except TurnStopRequested as stop_request:
            self._last_turn_metadata = {
                **dict(getattr(self, "_last_turn_metadata", {}) or {}),
                "status": "stopped",
                "stop_requested": True,
                "stop_reason": str(stop_request or "").strip(),
            }
            ui.add_log("收到网页终止请求，本轮在安全点收束。", "WARN")
        except TurnPauseRequested as pause_request:
            # Boundary pause (operator restart): every in-flight model call and
            # tool call already finished — only step boundaries raise this.
            # The turn settles through the ordinary stopped path; the worker
            # folds ``turn_pause`` into the terminal event's pause payload.
            pause_reason = str(pause_request or "").strip()
            self._last_turn_metadata = {
                **dict(getattr(self, "_last_turn_metadata", {}) or {}),
                "status": "stopped",
                "stop_requested": True,
                "stop_reason": pause_reason,
                "turn_pause": {
                    "reason": pause_reason,
                    "iteration": max(0, int(getattr(round_state, "iteration", 0) or 0)),
                    "pendingToolCallIds": list(getattr(self, "_turn_pending_tool_call_ids", []) or []),
                },
            }
            ui.add_log("收到工作台重启请求，本轮已在步骤边界暂停。", "WARN")
        except Exception as e:
            # Keep failure sticky across finalize_round: consecutive_failures may still be 0
            # (e.g. subprocess.TimeoutExpired) while the turn must not look completed.
            round_return_ok = False
            exception_preview = str(e or "").strip()
            if len(exception_preview) > 240:
                exception_preview = exception_preview[:237] + "..."
            reason_detail = (
                f"Agent 主循环发生 {type(e).__name__}"
                + (f"：{exception_preview}" if exception_preview else "")
                + "，请按 Trace 定位运行场景。"
            )
            self._record_turn_failure_diagnostic(
                category="runtime_error",
                reason_code="agent_main_loop_exception",
                reason_summary="Agent 主循环异常",
                reason_detail=reason_detail,
                chain_stage="agent_main_loop",
                event_code="agent.turn.failed_exception",
                exception_type=type(e).__name__,
            )
            self._last_turn_failed = True
            self._last_turn_metadata = {
                **dict(getattr(self, "_last_turn_metadata", {}) or {}),
                "status": "failed",
                "outcome": "failed",
                "main_loop_exception": type(e).__name__,
            }
            ui.update_status(
                "ERROR",
                **round_state.current_status(),
            )
            _debug_logger.error(f"主循环异常: {type(e).__name__}: {e}", exc_info=traceback.format_exc())
        finally:
            # 轮次结束统计（无论正常结束还是异常，都记录）
            exception_failed = bool(getattr(self, "_last_turn_failed", False))
            finalization = self._get_turn_outcome_controller().finalize_round(round_state=round_state)
            # Do not let progress-only finalization wipe a main-loop / diagnostic failure.
            self._last_turn_failed = bool(finalization.last_turn_failed or exception_failed)
            if bool(getattr(finalization, "max_iteration_exhausted_without_final_answer", False)) and not exception_failed:
                round_return_ok = False
                stop_reason = str(getattr(finalization, "stop_reason", "") or "").strip()
                ui.add_log(stop_reason, "WARN")
                self._last_turn_metadata = {
                    **dict(getattr(self, "_last_turn_metadata", {}) or {}),
                    "status": "stopped",
                    "outcome": "blocked",
                    "max_iteration_exhausted": True,
                    "stop_reason": stop_reason,
                    "summary": stop_reason,
                    "raw_output": stop_reason,
                }
            turn_success = bool(finalization.turn_success) and not self._last_turn_failed
            ui_status = (
                "ERROR"
                if self._last_turn_failed
                else finalization.ui_status
            )
            ui.note_turn_result(success=turn_success, had_progress=round_state.turn_had_progress)
            ui.update_status(
                ui_status,
                **round_state.current_status(),
            )
            logger.log_turn_end(current_turn, finalization.turn_stats)
            # Final send anchors: reconcile/invoke-prep of the last send are
            # measured after its preflight event, so they never ride one.
            # Flush exactly the measurements the preflight events did not
            # report (values recorded or changed after the last emission).
            emitted_snapshot = dict(getattr(self, "_turn_send_timing_anchors_emitted", {}) or {})
            final_pending_anchors = {
                anchor_key: anchor_value
                for anchor_key, anchor_value in dict(
                    getattr(self, "_turn_send_timing_anchors", {}) or {}
                ).items()
                if anchor_key in _TURN_SEND_TIMING_ANCHOR_KEYS
                and emitted_snapshot.get(anchor_key) != anchor_value
            }
            if final_pending_anchors:
                _record_agent_scene_event(
                    "llm",
                    "agent.llm_send.final_timing",
                    message="Final send timing anchors measured after the last preflight event.",
                    fields={
                        "iteration": max(0, int(emitted_snapshot.get("iteration", 0) or 0)),
                        **final_pending_anchors,
                    },
                )
            self._turn_send_timing_anchors_emitted = {}
            carryover_messages = [
                message for message in messages
                if not is_volatile_system_context_message(message)
            ]
            carryover = TurnOutcomeController.finish_turn_message_carryover(
                messages=carryover_messages,
                lifecycle_action=lifecycle_action,
                active_goal=self._active_goal,
                turn_identity=str(getattr(self, "_active_turn_identity", "") or "").strip(),
            )
            self._active_turn_messages = carryover.messages
            self._active_turn_goal = carryover.goal
            self._active_turn_identity = carryover.turn_identity
            self._active_turn_terminal = carryover.terminal
            self._capture_chat_dataset_candidate_if_needed(
                user_prompt=user_prompt,
                current_turn=current_turn,
                tool_names=turn_tool_names,
                delegated=delegated_this_turn,
            )
            self._refresh_retrospective_state_memory()
            _debug_logger.turn_end(current_turn, tool_count=round_state.total_tool_calls)

        return round_return_ok

    def _build_chat_user_message_for_turn(
        self,
        content: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        image_urls: List[str] = []
        for item in list(attachments or []):
            if not isinstance(item, dict):
                continue
            data_url = str(item.get("dataUrl") or item.get("data_url") or "").strip()
            if data_url:
                image_urls.append(data_url)
        if image_urls:
            return build_chat_user_multimodal_message(content, image_urls)
        return build_chat_user_message(content)

    def _publish_llm_retry_status(self, *, attempt: int, max_attempts: int) -> None:
        """Surface outer Agent reconnect attempts for live session feedback."""
        publish_llm_retry_status(
            attempt=attempt,
            max_attempts=max_attempts,
            category=str(getattr(self, "_last_llm_error_category", "") or ""),
            action=str(getattr(self, "_last_llm_recovery_action", "") or ""),
            event_bus_getter=get_event_bus,
        )

    def _record_turn_cache_diagnostics(
        self,
        *,
        token_usage: Any,
        response: Any,
        messages: List[Any],
        current_turn: int,
    ) -> Dict[str, Any]:
        llm_usage, metadata_update = record_turn_cache_diagnostics(
            token_usage=token_usage,
            response=response,
            messages=messages,
            current_turn=current_turn,
            context_window_limit=int(
                getattr(
                    self,
                    "_context_window_limit",
                    getattr(self, "_effective_max_token_limit", 0),
                )
                or 0
            ),
            get_ui_fn=get_ui,
            turn_runtime_fn=_turn_runtime_from_env,
        )
        self._last_turn_metadata = {
            **dict(getattr(self, "_last_turn_metadata", {}) or {}),
            **metadata_update,
        }
        return llm_usage

    def _resolve_answer_channel_leak_route(self) -> tuple[str, str]:
        """(gateway, model) identity for answer-channel leak counters."""
        llm_config = getattr(getattr(self, "config", None), "llm", None)
        return (
            str(getattr(llm_config, "api_base", "") or ""),
            str(getattr(llm_config, "model_name", "") or ""),
        )

    def _build_llm_invocation_context(
        self,
        *,
        prompt_purpose: str = "main_reply",
        route_attempt: int = 1,
    ) -> LLMInvocationContext:
        # TTFT 批七 E 段锚点：invocation context 组装；同时记录结束时间戳供
        # _invoke_llm 的 routeCaptureMs 间隙锚点对齐。
        invocation_context_started_at = time.perf_counter()
        try:
            return self._assemble_llm_invocation_context(
                prompt_purpose=prompt_purpose,
                route_attempt=route_attempt,
            )
        finally:
            self._record_turn_send_timing_anchor(
                "invocationContextMs",
                max(0, int((time.perf_counter() - invocation_context_started_at) * 1000)),
            )
            self._turn_invocation_context_ended_at = time.perf_counter()

    def _assemble_llm_invocation_context(
        self,
        *,
        prompt_purpose: str = "main_reply",
        route_attempt: int = 1,
    ) -> LLMInvocationContext:
        try:
            policy = self._get_mode_policy()
            mode_value = str(getattr(policy.mode, "value", policy.mode) or "").strip()
            orchestrator_kind = str(getattr(policy, "orchestrator_kind", "") or "").strip()
        except Exception:
            mode_value = ""
            orchestrator_kind = ""
        invocation_context = build_llm_invocation_context(
            runtime_binding=getattr(self, "runtime_agent_binding", {}) or {},
            mode_value=mode_value,
            orchestrator_kind=orchestrator_kind,
            pending_supervised_case_id=str(getattr(self, "_pending_supervised_case_id", "") or ""),
            tool_authorization_fingerprint=str(getattr(self, "_tool_authorization_decision_fingerprint", "") or ""),
            ledger_conversation_fingerprint=str(getattr(self, "_ledger_conversation_fingerprint", "") or ""),
            prompt_purpose=prompt_purpose,
            route_attempt=route_attempt,
            turn_runtime_fn=_turn_runtime_from_env,
            status_context_fn=current_llm_status_context,
        )
        if not bool(getattr(self, "_supervised_judge_execution_profile", False)):
            return invocation_context
        return replace(
            invocation_context,
            prompt_purpose="supervised_judge",
            metadata={
                **dict(invocation_context.metadata or {}),
                MAX_OUTPUT_TOKENS_OVERRIDE_METADATA_KEY: SUPERVISED_JUDGE_MAX_OUTPUT_TOKENS,
                "supervisedJudgeExecution": True,
            },
        )

    def _report_round_state_stall_signals(self, round_state) -> None:
        """RoundState 卡住信号跨阈值时记录一次性诊断日志（STATE tag）。

        信号归零（进展恢复）后清除已报告标记，再次跨越阈值可重复报告。
        任何失败静默降级，绝不干扰主循环。
        Removal: keep while tests/monkeypatch still target this agent method.
        """
        try:
            self._last_reported_stall_signals = report_round_state_stall_signals(
                round_state,
                dict(getattr(self, "_last_reported_stall_signals", {}) or {}),
                debug_logger=_debug_logger,
            )
        except Exception:
            pass

    @staticmethod
    def _safe_context_budget_diagnostic_fields(fields: Any) -> Dict[str, Any]:
        """Keep only bounded context guard codes and integer budget facts."""
        if not isinstance(fields, dict):
            return {}
        safe: Dict[str, Any] = {}
        guard = fields.get("guardReason")
        if isinstance(guard, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,80}", guard):
            safe["guardReason"] = guard
        for key in (
            "estimatedTokens", "afterTokens", "contextInputHardLimit", "hardLimit",
            "postCompressionTargetTokens", "summaryMaxChars", "iteration", "messageCount",
            "beforeTokens", "compressedTokens",
        ):
            value = fields.get(key)
            if type(value) is int and 0 <= value <= 1_000_000_000:
                safe[key] = value
        return safe

    def _record_turn_failure_diagnostic(
        self,
        *,
        category: str,
        reason_code: str,
        reason_summary: str,
        reason_detail: str,
        chain_stage: str,
        event_code: str,
        exception_type: str = "",
        retryable: bool = False,
        recovery_action: str = "inspect_runtime_scene",
        message: str = "",
        fields: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Persist a bounded, prompt-free failure envelope for the whole turn chain."""

        def _bounded(value: Any, limit: int = 500) -> str:
            return str(value or "").strip()[:limit]

        category_value = _bounded(category, 80) or "runtime_error"
        reason_code_value = _bounded(reason_code, 120) or category_value
        reason_summary_value = _bounded(reason_summary, 240) or "当前轮执行失败"
        reason_detail_value = _bounded(reason_detail, 500) or reason_summary_value
        if category_value == "context_error":
            fields = self._safe_context_budget_diagnostic_fields(fields)
            if fields:
                suffix = " [" + ";".join(f"{key}={value}" for key, value in fields.items()) + "]"
                reason_detail_value = reason_detail_value[:500 - len(suffix)] + suffix
        chain_stage_value = _bounded(chain_stage, 120) or "agent_turn"
        event_code_value = _bounded(event_code, 160) or "agent.turn.failed"
        exception_type_value = _bounded(exception_type, 160)
        visible_message = _bounded(message, 500) or f"{reason_summary_value}：{reason_detail_value}"

        previous_details = dict(getattr(self, "_last_llm_error_details", {}) or {})
        details = {
            **previous_details,
            "reason_code": reason_code_value,
            "reason_summary": reason_summary_value,
            "reason_detail": reason_detail_value,
            "chain_stage": chain_stage_value,
            "event_code": event_code_value,
            "exception_type": exception_type_value,
        }
        failure = {
            "category": category_value,
            "retryable": bool(retryable),
            "recovery_action": _bounded(recovery_action, 120),
            "message": visible_message,
            "exception_type": exception_type_value,
            "provider": _bounded(previous_details.get("provider"), 160),
            "model": _bounded(previous_details.get("model"), 160),
            "api_base": _bounded(previous_details.get("api_base"), 240),
            "reason_code": reason_code_value,
            "reason_summary": reason_summary_value,
            "reason_detail": reason_detail_value,
            "chain_stage": chain_stage_value,
            "event_code": event_code_value,
            "attempts": int(getattr(self, "_last_llm_failure_attempts", 0) or 0),
            "max_attempts": int(getattr(self, "_last_llm_failure_max_attempts", 0) or 0),
        }

        self._last_turn_failed = True
        self._last_llm_error_category = category_value
        self._last_llm_error_retryable = bool(retryable)
        self._last_llm_recovery_action = _bounded(recovery_action, 120)
        self._last_llm_error_message = visible_message
        self._last_llm_error_details = details
        self._last_turn_metadata = {
            **dict(getattr(self, "_last_turn_metadata", {}) or {}),
            "llm_failure": failure,
        }

        runtime = _turn_runtime_from_env()
        status_context = current_llm_status_context()
        binding = getattr(self, "runtime_agent_binding", {}) or {}
        scene_fields = {
            "sessionId": str(
                runtime.get("sessionId")
                or status_context.get("session_id")
                or status_context.get("sessionId")
                or binding.get("directSessionId")
                or ""
            ).strip(),
            "turnId": str(
                status_context.get("turn_id")
                or status_context.get("turnId")
                or runtime.get("runId")
                or ""
            ).strip(),
            "runId": str(runtime.get("runId") or "").strip(),
            "agentId": str(
                runtime.get("agentId")
                or binding.get("agentId")
                or ""
            ).strip(),
            "chainStage": chain_stage_value,
            "reasonCode": reason_code_value,
            "category": category_value,
            "retryable": bool(retryable),
            "exceptionType": exception_type_value,
        }
        for key, value in dict(fields or {}).items():
            if isinstance(value, (str, int, float, bool)) or value is None:
                scene_fields[str(key)[:80]] = _bounded(value, 240) if isinstance(value, str) else value
        _record_agent_scene_event(
            "llm",
            event_code_value,
            message=reason_summary_value,
            level="error",
            fields=scene_fields,
        )
        self._announce_scene_diagnostic_package()
        return failure

    def _resolve_current_scene_dir_for_diagnostic(self):
        """解析当前运行时场景目录（CLI/无 UI 模式下排查入口提示用）。"""
        try:
            from core.web.services.runtime_scene.record import _resolve_current_runtime_scene_dir

            return _resolve_current_runtime_scene_dir()
        except Exception:
            return None

    def _announce_scene_diagnostic_package(self) -> None:
        """失败时提示场景诊断包入口（UI 模式已有场景页导航；CLI 模式给出文件路径）。"""
        try:
            scene_dir = self._resolve_current_scene_dir_for_diagnostic()
            if scene_dir is None:
                return
            ui = get_ui()
            if ui is None or not hasattr(ui, "add_log"):
                return
            try:
                from core.runtime_manager.constants import PROJECT_ROOT

                display_path = os.path.relpath(str(scene_dir), str(PROJECT_ROOT)).replace("\\", "/")
            except Exception:
                display_path = str(scene_dir)
            ui.add_log(
                f"诊断包: {display_path}/（先读 package_index.json，再按推荐顺序展开）",
                "ERROR",
            )
        except Exception:
            pass

    def _invoke_llm(self, messages: list, *, replay_state: Any = None) -> Optional[Any]:
        # Removal: keep while tests call AgentRuntime._invoke_llm and patch agent.* helpers.
        # Reset before delegation so a stop/interrupt cannot leave diagnostics
        # from an earlier invocation attached to the active turn.
        invoke_setup_started_at = time.perf_counter()
        self._last_llm_error_category = None
        self._last_llm_error_retryable = False
        self._last_llm_recovery_action = None
        self._last_llm_error_message = ""
        self._last_llm_error_details = {}
        self._last_llm_failure_attempts = 0
        self._last_llm_failure_max_attempts = MAX_CONSECUTIVE_FAILURES
        # TTFT 批七 E 段：routeCaptureMs/streamHandoffMs 的间隙基准时间戳。
        # 每次 invoke 入口清零，避免上一 send/attempt 或其他调用路径的陈旧
        # 时间戳污染本 send 的间隙锚点。
        self._turn_invocation_context_ended_at = 0.0
        self._turn_route_attempt_event_ended_at = 0.0

        def _turn_llm_cancel_context(checker):
            # Session turns mark the checker to enable provider HTTP abort, so
            # a user stop interrupts an in-flight Chat Completions stream
            # instead of waiting for the next cooperative checkpoint. Checkers
            # without the marker keep the prior behavior. The context stores
            # this bound method, which cannot keep the session stop event, so
            # the probe copies that event across.
            source = getattr(self, "_turn_interrupt_checker", None)
            stop_event = getattr(source, "_vibelution_stop_event", None)

            def _combined_cancel_reason() -> str:
                reason = str(checker() or "").strip() if callable(checker) else ""
                if reason:
                    return reason
                if isinstance(stop_event, threading.Event) and stop_event.is_set():
                    return ""
                return (
                    TURN_GUIDANCE_CANCEL_REASON
                    if self._turn_guidance_signal_pending()
                    else ""
                )

            return llm_cancel_context(
                bind_stop_probe(_combined_cancel_reason, source),
                enable_chat_provider_abort=bool(
                    getattr(source, "_vibelution_chat_provider_abort_enabled", False)
                ),
            )

        def _timed_route_scene_event(*args, **kwargs):
            # TTFT 批七 E 段锚点：llm_route_attempt_started 事件写时长
            # （llmRouteAttemptEventMs），及其与 invocation context 组装结束
            # 之间的 capture/trace 间隙（routeCaptureMs）。其余事件原样透传。
            event_code = str(args[1]) if len(args) > 1 else str(kwargs.get("event_code", "") or "")
            if event_code == "llm_route_attempt_started":
                context_ended_at = float(
                    getattr(self, "_turn_invocation_context_ended_at", 0.0) or 0.0
                )
                if context_ended_at > 0:
                    self._record_turn_send_timing_anchor(
                        "routeCaptureMs",
                        max(0, int((time.perf_counter() - context_ended_at) * 1000)),
                    )
                    self._turn_invocation_context_ended_at = 0.0
            route_event_write_started_at = time.perf_counter()
            try:
                return _record_agent_scene_event(*args, **kwargs)
            finally:
                if event_code == "llm_route_attempt_started":
                    self._record_turn_send_timing_anchor(
                        "llmRouteAttemptEventMs",
                        max(0, int((time.perf_counter() - route_event_write_started_at) * 1000)),
                    )
                    self._turn_route_attempt_event_ended_at = time.perf_counter()

        def _timed_stream_handoff(stream_outcome_fn):
            # TTFT 批七 E 段锚点：route attempt 事件写结束 → 流式/非流式
            # outcome 调用入口之间的适配层间隙（should_stream 等）。
            def _wrapper(*args, **kwargs):
                route_event_ended_at = float(
                    getattr(self, "_turn_route_attempt_event_ended_at", 0.0) or 0.0
                )
                if route_event_ended_at > 0:
                    self._record_turn_send_timing_anchor(
                        "streamHandoffMs",
                        max(0, int((time.perf_counter() - route_event_ended_at) * 1000)),
                    )
                    self._turn_route_attempt_event_ended_at = 0.0
                return stream_outcome_fn(*args, **kwargs)

            return _wrapper

        self._record_turn_send_timing_anchor(
            "invokeSetupMs",
            max(0, int((time.perf_counter() - invoke_setup_started_at) * 1000)),
        )
        sticky_fallback_profile = self._active_llm_route_fallback_profile()
        effective_replay_state = replay_state
        if effective_replay_state is not None and self._replay_state_may_cross_routes():
            # 粘性 fallback / 恢复探测窗口内，会话续锚的签发路由可能与实际
            # 路由不一致，放弃续传走无状态全量编码（见
            # _replay_state_may_cross_routes）。
            effective_replay_state = None
        result = invoke_agent_llm_turn(
            messages=messages,
            replay_state=effective_replay_state,
            initial_fallback_profile_id=sticky_fallback_profile,
            hooks=AgentLlmTurnHooks(
                get_ui=get_ui,
                llm_cancel_context=_turn_llm_cancel_context,
                # Stop-only variant: the adapter invokes this inside streaming
                # protocol callbacks and the provider attempt loop. A pause
                # must never unwind there — it would abort an in-flight model
                # stream (pause must wait for it) or fall into the provider
                # retry planner instead of settling the turn.
                raise_if_stop=lambda: self._raise_if_turn_stop_requested(pause=False),
                current_stop_reason=self._current_turn_stop_reason,
                get_llm_for_mode=self._get_llm_for_current_mode,
                should_stream=self._should_stream_llm_for_turn,
                build_invocation_context=self._build_llm_invocation_context,
                invoke_outcome=_timed_stream_handoff(invoke_llm_outcome),
                run_streaming_outcome=_timed_stream_handoff(run_streaming_llm_outcome),
                canonicalize=build_answer_channel_guard(
                    canonicalize_legacy_xml_outcome,
                    record_event=_record_agent_scene_event,
                    resolve_route=self._resolve_answer_channel_leak_route,
                ),
                plan_recovery=plan_llm_recovery,
                record_scene_event=_timed_route_scene_event,
                record_route_success=_record_llm_route_success,
                request_compression=request_compression,
                debug_logger=_debug_logger,
                error_logger=logger,
                config=getattr(self, "config", None),
                force_disable_tools=bool(getattr(self, "_force_disable_tools_for_turn", False)),
                stop_error_cls=TurnStopRequested,
                base_llm=getattr(self, "_base_llm", None),
                structured_output_contract=getattr(
                    self,
                    "_turn_structured_output_contract",
                    None,
                ),
                raise_if_guidance=self._raise_if_turn_guidance_requested,
            ),
        )
        self._last_llm_error_category = result.last_error_category
        self._last_llm_error_retryable = result.last_error_retryable
        self._last_llm_recovery_action = result.last_recovery_action
        self._last_llm_error_message = result.last_error_message
        self._last_llm_error_details = dict(result.last_error_details)
        self._last_llm_failure_attempts = result.last_failure_attempts
        self._last_llm_failure_max_attempts = result.last_failure_max_attempts
        invoke_prep_ms = float(getattr(result, "invoke_prep_ms", 0.0) or 0.0)
        if invoke_prep_ms > 0:
            self._record_turn_send_timing_anchor("invokePrepMs", max(0, int(invoke_prep_ms)))
        self._update_llm_route_fallback_stickiness(result)
        return result.payload

    def _active_llm_route_fallback_profile(self) -> str:
        """会话级 fallback 粘性的当前生效值。

        Operator 从配置里删除该 fallback profile 时粘性自动失效，不把已
        不存在的 profile 传给路由适配器。空值表示无粘性，行为与旧实现
        完全一致。
        """
        profile_id = str(getattr(self, "_llm_route_fallback_profile", "") or "").strip()
        if not profile_id:
            return ""
        profiles = getattr(getattr(self, "config", None), "llm", None)
        profiles = getattr(profiles, "profiles", None)
        if isinstance(profiles, dict) and profile_id not in profiles:
            self._llm_route_fallback_profile = ""
            self._llm_route_fallback_success_streak = 0
            self._llm_route_fallback_probe_pending = False
            _record_agent_scene_event(
                "llm_route",
                "agent.llm_route_fallback_sticky_expired",
                message="Sticky LLM route fallback profile no longer exists in the active config; session stickiness dropped.",
                level="warning",
                fields={"profileId": profile_id, "reason": "profile_removed"},
            )
            return ""
        return profile_id

    def _replay_state_may_cross_routes(self) -> bool:
        """Responses 续锚是否可能与本 send 的实际路由身份不一致。

        粘性 fallback 生效期间，或恢复探测尚未在主路由上取得成功之前，会话
        内的 ``ProviderReplayState`` 仍带着上一条路由的签发身份
        （provider/endpoint/model），而 wire 层 ``require_compatible`` 会直接
        拒绝跨 profile 复用。此窗口内的 send 一律传 ``replay_state=None`` 走
        无状态全量编码（与压缩重置路径同语义），宁可放弃续传优化也不让
        续锚把 fallback 路由炸成 ReplayStateMismatchError。
        """
        if str(getattr(self, "_llm_route_fallback_profile", "") or "").strip():
            return True
        return bool(getattr(self, "_llm_route_fallback_probe_pending", False))

    def _update_llm_route_fallback_stickiness(self, result: Any) -> None:
        """消费 route_fallback / send 成败信号，维护会话级 fallback 粘性。

        - 本 send 内发生 fallback 切换：粘住该 profile（连续成功计数清零）。
        - 粘性生效且本 send 成功：累计连续成功数，达到
          ``_LLM_ROUTE_FALLBACK_RECOVERY_PROBE_SENDS`` 后清除粘性并挂起
          恢复探测，下一个 send 回主路由验证。
        - 粘性生效且本 send 失败：清除粘性，下一个 send 重走常规路由梯子
          （主路由已恢复即自然复位；仍故障则一次重试预算后重新切换）。
        - 探测挂起期间主路由 send 失败且未重新切换：保持挂起，续锚继续
          走无状态编码，直到主路由真正成功一次。
        - 无粘性、无切换、无挂起：no-op，行为与旧实现完全一致。粘性是
          会话内存状态，不跨重启持久化；journal 只保留审计镜像。
        """
        route_fallback = dict(getattr(result, "route_fallback", {}) or {})
        switched_to = str(route_fallback.get("to") or "").strip()
        if switched_to:
            self._llm_route_fallback_profile = switched_to
            self._llm_route_fallback_success_streak = 0
            self._llm_route_fallback_probe_pending = False
            return
        sticky = str(getattr(self, "_llm_route_fallback_profile", "") or "").strip()
        if sticky:
            if getattr(result, "payload", None) is None:
                self._llm_route_fallback_profile = ""
                self._llm_route_fallback_success_streak = 0
                self._llm_route_fallback_probe_pending = False
                _record_agent_scene_event(
                    "llm_route",
                    "agent.llm_route_fallback_sticky_cleared",
                    message="Sticky fallback route failed; clearing session stickiness so the next send re-runs the normal route ladder.",
                    level="warning",
                    fields={"profileId": sticky, "reason": "sticky_route_failed"},
                )
                return
            streak = int(getattr(self, "_llm_route_fallback_success_streak", 0) or 0) + 1
            if streak >= _LLM_ROUTE_FALLBACK_RECOVERY_PROBE_SENDS:
                self._llm_route_fallback_profile = ""
                self._llm_route_fallback_success_streak = 0
                self._llm_route_fallback_probe_pending = True
                _record_agent_scene_event(
                    "llm_route",
                    "agent.llm_route_fallback_sticky_probe_reset",
                    message="Sticky fallback served enough consecutive successful sends; releasing stickiness so the next send probes the primary route again.",
                    fields={"profileId": sticky, "successfulSends": streak},
                )
                return
            self._llm_route_fallback_success_streak = streak
            self._llm_route_fallback_probe_pending = False
            return
        if getattr(self, "_llm_route_fallback_probe_pending", False):
            # 恢复探测挂起：主路由成功一次才解除，失败（且未重新切换）时
            # 继续挂起，避免陈旧续锚在主/备路由之间反复引发身份不匹配。
            if getattr(result, "payload", None) is not None:
                self._llm_route_fallback_probe_pending = False

    def _get_response_processor(self) -> ResponseProcessor:
        processor = getattr(self, "response_processor", None)
        if processor is None:
            processor = ResponseProcessor()
            self.response_processor = processor
        return processor

    def _apply_active_components_request(self, processed: ResponseProcessingResult) -> None:
        components = list(getattr(processed, "active_components", []) or [])
        if not components:
            return
        _debug_logger.info(
            f"[PromptManager] 观测到兼容标签但不应用: {', '.join(components)}",
            tag="PROMPT",
        )
        try:
            logger.log_action(
                "active_components_observed",
                {
                    "requested": components,
                    "applied": [],
                    "mode": "diagnostic_only",
                },
            )
        except Exception:
            pass
        _record_agent_scene_event(
            "prompt",
            "prompt.components.request_observed",
            message="模型组件请求仅作为兼容诊断记录，未修改系统 Prompt。",
            fields={
                "requested": components,
                "applied": [],
                "mode": "diagnostic_only",
            },
        )

    def _create_round_state(self) -> RoundStateController:
        return RoundStateController(max_iterations=self.config.agent.max_iterations)

    def _is_restart_focus_mode(self) -> bool:
        if self._expects_restart_after_transaction_close():
            return False
        return is_restart_focused_goal(getattr(self, "_active_goal", ""))

    def _guard_tool_execution(self, tool_name: str, tool_args: Dict[str, Any]) -> Optional[str]:
        # Removal: keep while ToolLifecycleBridge is constructed with this bound method.
        del tool_args
        name = str(tool_name or "").strip()
        if (
            self._dev_tool_lazy_loading_active()
            and name in dev_tool_lazy_loading.LAZY_DEV_TOOL_NAME_SET
            and name not in self._active_lazy_dev_tool_names()
        ):
            return hidden_tool_call_message(name)
        return guard_restart_focus_tool(
            name,
            restart_focus=self._is_restart_focus_mode(),
        )

    def set_turn_interrupt_checker(self, checker=None) -> None:
        self._turn_interrupt_checker = checker
        set_cancel_checker = getattr(getattr(self, "tool_executor", None), "set_cancel_checker", None)
        if callable(set_cancel_checker):
            # Cached chat Agents can resume on a different worker thread. Bind the
            # checker in that thread's ContextVar so an active tool sees stop now.
            set_cancel_checker(
                bind_stop_probe(self._current_turn_stop_reason, checker) if callable(checker) else None,
                owner=self,
            )

    def set_turn_pause_checker(self, checker=None) -> None:
        """Bind the boundary-pause checker for the running turn.

        Deliberately minimal: unlike ``set_turn_interrupt_checker`` this never
        joins the model-stream cancel probe, the tool cancel probe or the stop
        event. A pause request must wait for the in-flight model call / tool
        call to finish; it is observed only at the run_loop step boundaries.
        """

        self._turn_pause_checker = checker

    def set_turn_guidance_provider(self, provider=None) -> None:
        """Bind the host callback that drains new operator guidance for this turn.

        The provider is drained at iteration boundaries; its host guidance
        event is observed by the stream cancel probe so a mid-turn steer can
        cut the stream and reach the next request of the same turn.
        """
        self._turn_guidance_provider = provider

    def _turn_guidance_event(self):
        provider = getattr(self, "_turn_guidance_provider", None)
        event = getattr(provider, "_vibelution_guidance_event", None)
        return event if isinstance(event, threading.Event) else None

    def _turn_guidance_signal_pending(self) -> bool:
        event = self._turn_guidance_event()
        return bool(event is not None and event.is_set())

    def _drain_turn_guidance_items(self) -> List[tuple]:
        """Return drained guidance as (text, injected message id) pairs.

        The host may answer with plain strings (legacy provider contract) or
        with anchored dicts that carry the id the journal receipt names. Both
        shapes must work: an anchor-less provider still delivers its text.
        """
        provider = getattr(self, "_turn_guidance_provider", None)
        if not callable(provider):
            return []
        try:
            items = provider()
        except Exception:
            return []
        drained: List[tuple] = []
        for item in list(items or []):
            injected = ""
            if isinstance(item, dict):
                text = str(item.get("text") or "").strip()
                injected = str(item.get("injectedMessageId") or "").strip()
            else:
                text = str(item or "").strip()
            if text:
                drained.append((text, injected))
        return drained

    def _raise_if_turn_guidance_requested(self) -> None:
        if not self._turn_guidance_signal_pending():
            return
        stop_reason = self._current_turn_stop_reason()
        if stop_reason:
            raise TurnStopRequested(stop_reason)
        source = getattr(self, "_turn_interrupt_checker", None)
        stop_event = getattr(source, "_vibelution_stop_event", None)
        if isinstance(stop_event, threading.Event) and stop_event.is_set():
            raise TurnStopRequested("stop_requested")
        raise TurnGuidanceRequested(TURN_GUIDANCE_CANCEL_REASON)

    def _commit_guidance_interrupted_stream(self, ui: Any, messages: List[Any]) -> None:
        prefix = ""
        commit_stream = getattr(ui, "commit_response_stream", None)
        if callable(commit_stream):
            try:
                prefix = str(commit_stream("guidance") or "").strip()
            except Exception as exc:
                _debug_logger.error(
                    f"guidance 中断前缀落盘失败: {type(exc).__name__}", tag="CHAT"
                )
                prefix = ""
        if prefix:
            messages.append(AIMessage(content=prefix))
        self._turn_pending_tool_call_ids = []

    def _apply_turn_guidance_messages(self, messages: List[Any]) -> List[Any]:
        drained = self._drain_turn_guidance_items()
        if not drained:
            return messages
        texts = [text for text, _injected in drained]
        injected_ids = [injected for _text, injected in drained if injected]
        fields: Dict[str, Any] = {
            "guidanceCount": len(texts),
            "guidanceChars": sum(len(text) for text in texts),
            "turnIdentity": str(getattr(self, "_active_turn_identity", "") or "").strip(),
        }
        if injected_ids:
            # Mirrors turn_steer_drained.injectedMessageIds so the scene log and
            # the journal receipt point at the same model messages.
            fields["injectedMessageIds"] = injected_ids
        _record_agent_scene_event(
            "prompt",
            "agent.turn.guidance_injected",
            message="Operator guidance was injected into the running turn at the next iteration boundary.",
            fields=fields,
        )
        return [*list(messages), *(build_chat_guidance_message(text) for text in texts)]

    def _current_turn_stop_reason(self) -> str:
        checker = getattr(self, "_turn_interrupt_checker", None)
        if not callable(checker):
            return ""
        try:
            reason = checker()
        except Exception:
            return ""
        return str(reason or "").strip()

    def _current_turn_pause_reason(self) -> str:
        """Pending boundary-pause reason; empty when none applies.

        Stop keeps absolute priority: the pause checker is consulted only when
        the stop checker reports nothing, so a stop can never be downgraded to
        a pause by a race between the two requests.
        """

        if self._current_turn_stop_reason():
            return ""
        checker = getattr(self, "_turn_pause_checker", None)
        if not callable(checker):
            return ""
        try:
            reason = checker()
        except Exception:
            return ""
        return str(reason or "").strip()

    def _raise_if_turn_stop_requested(self, *, pause: bool = True) -> None:
        """Raise at a cooperative checkpoint: stop first, then boundary pause.

        ``pause=False`` selects the stop-only variant for callers that must
        never unwind on a pause — notably the LLM turn hooks, whose
        ``raise_if_stop`` is invoked inside streaming protocol callbacks and
        the provider attempt loop, where a pause exception would either abort
        an in-flight model stream (forbidden) or fall into the provider retry
        planner instead of settling the turn.
        """

        reason = self._current_turn_stop_reason()
        if reason:
            raise TurnStopRequested(reason)
        if not pause:
            return
        pause_reason = self._current_turn_pause_reason()
        if pause_reason:
            raise TurnPauseRequested(pause_reason)

    def run_loop(self, initial_prompt: str = None) -> None:
        policy = self._get_mode_policy()
        session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        _debug_logger.start_session(session_id)
        _debug_logger.system("主循环开始", tag=self.name)

        llm_config = self.config.llm
        model_name = (
            llm_config.get_profile(role="primary").model
            if hasattr(llm_config, "get_profile")
            else getattr(llm_config, "model_name", "unknown")
        )
        logger.start_session(metadata={
            "model": model_name,
            "agent_mode": policy.mode.value,
            "token_limit": self._effective_max_token_limit,
            "tools_count": len(self.key_tools),
            "max_iterations": self.config.agent.max_iterations,
            "awake_interval": self.config.agent.awake_interval,
            "session_topic": f"main_loop_{policy.mode.value}",
        })
        logger.log_action("会话开始", f"模型: {model_name}")
        get_state_manager().set_state(AgentState.AWAKENING, action="主循环启动")

        try:
            _debug_logger.kv("记忆状态", f"{get_current_goal()[:50]}")
            _print_evolution_time_core()

            external_request = initial_prompt

            while True:
                self._last_turn_failed = False
                result = self.think_and_act(user_prompt=external_request)
                external_request = None

                if not result:
                    break
                if not policy.allow_auto_loop:
                    break

                _debug_logger.system("执行完成，准备下一轮...", tag="AGENT")

                # 网络退避：连续失败的轮次越多，等待越久
                if self._last_turn_failed:
                    self._consecutive_failed_turns += 1
                    backoff = min(30 * self._consecutive_failed_turns, 300)
                    _debug_logger.warning(
                        f"上一轮 LLM 连续失败，等待 {backoff}s 后重试 "
                        f"(连续失败轮次: {self._consecutive_failed_turns})", tag="AGENT"
                    )
                    time.sleep(backoff)
                else:
                    self._consecutive_failed_turns = 0

                # 检查 Cron 到期任务
                try:
                    from core.infrastructure.cron_scheduler import get_cron_scheduler
                    from core.infrastructure.background_tasks import get_background_task_manager
                    sched = get_cron_scheduler()
                    due_jobs = sched.get_due_jobs()
                    if due_jobs:
                        mgr = get_background_task_manager()
                        for job in due_jobs:
                            mgr.start_task(command=job["command"], timeout=300)
                            _debug_logger.info(f"Cron 触发: {job['name']} ({job['id']})", tag="CRON")
                except Exception:
                    pass

                time.sleep(2)

        except KeyboardInterrupt:
            _debug_logger.info("收到中断，退出", tag="AGENT")
        except Exception as e:
            _debug_logger.error(f"主循环异常: {type(e).__name__}: {e}", exc_info=traceback.format_exc())
            logger.log_error("main_loop_exception", str(e), traceback.format_exc())
        finally:
            # 会话结束自动清理碎片
            try:
                from core.infrastructure.workspace_cleaner import auto_clean_session_debris
                ws_path = str(self.workspace_path)
                result = auto_clean_session_debris(ws_path, mental_model=self.mental_model)
                if result.get("deleted_count", 0) > 0:
                    _debug_logger.info(
                        f"[AutoClean] 已清理 {result['deleted_count']} 个碎片文件",
                        tag="CLEANER"
                    )
            except Exception:
                pass

            uptime = datetime.now() - self.start_time
            _debug_logger.info(f"运行结束 (运行时长: {uptime})", tag=self.name)
            get_state_manager().set_state(AgentState.IDLE, action="系统已关闭")
            _debug_logger.end_session()
            logger.end_session({
                "uptime_seconds": uptime.total_seconds(),
                "total_turns": logger._turn_count,
            })

        if self._pending_lifecycle_action == "restart":
            _debug_logger.info("检测到重启动作，当前进程退出，交由守护进程接管", tag="RESTART")
            raise SystemExit(0)

        if self._pending_lifecycle_action == "hibernated":
            _debug_logger.info("休眠动作已完成，当前主循环返回", tag="HIBERNATION")

    def run_single_turn(
        self,
        initial_prompt: str = None,
        goal_override: str = None,
        case_id: str = None,
        disable_tools: bool = False,
        allowed_tool_names: Optional[List[str]] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """执行单轮思考并返回结构化摘要。"""
        policy = self._get_mode_policy()
        effective_goal_override = None if policy.mode == AgentMode.CHAT else goal_override
        session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        _debug_logger.start_session(session_id)
        _debug_logger.system("单轮主循环开始", tag=self.name)
        llm_config = self.config.llm
        model_name = (
            llm_config.get_profile(role="primary").model
            if hasattr(llm_config, "get_profile")
            else getattr(llm_config, "model_name", "unknown")
        )
        conversation_topic = _normalize_goal_from_chat_history(
            initial_prompt or "",
            effective_goal_override,
            getattr(self, "_active_turn_messages", None),
        )
        logger.start_session(metadata={
            "mode": "single_turn",
            "agent_mode": policy.mode.value,
            "model": model_name,
            "token_limit": self._effective_max_token_limit,
            "tools_count": len(self.key_tools),
            "max_iterations": self.config.agent.max_iterations,
            "awake_interval": self.config.agent.awake_interval,
            "conversation_topic": str(conversation_topic or case_id or "single_turn").strip()[:160],
        })
        self._last_visible_response_text = ""
        self._last_response_tool_calls = 0
        self._recent_tool_outputs = []
        self._recent_tool_records = []
        self._last_turn_metadata = {}
        self._last_llm_error_message = ""
        self._last_llm_failure_attempts = 0
        self._last_llm_failure_max_attempts = 0
        session = get_session_state()
        turn_runtime = _turn_runtime_from_env()
        turn_runtime_metadata = _safe_turn_runtime_metadata(turn_runtime)
        ok = False
        previous_force_disable_tools = bool(getattr(self, "_force_disable_tools_for_turn", False))
        previous_turn_allowed_tool_names = getattr(self, "_turn_allowed_tool_names", None)
        try:
            self._single_turn_mode_active = True
            self._force_disable_tools_for_turn = bool(disable_tools)
            self._turn_allowed_tool_names = (
                {
                    str(item or "").strip()
                    for item in list(allowed_tool_names or [])
                    if str(item or "").strip()
                }
                if allowed_tool_names is not None
                else None
            )
            self._pending_supervised_case_id = case_id
            cache_partition = str(turn_runtime.get("promptCachePartition") or "").strip()
            cache_scope = prompt_cache_partition_scope(cache_partition) if cache_partition else nullcontext()
            with cache_scope:
                ok = self.think_and_act(
                    user_prompt=initial_prompt,
                    goal_override=effective_goal_override,
                    attachments=attachments,
                )
            snapshot = session.get_attention_snapshot()
            latest_delegation = None
            if snapshot.get("delegation_findings"):
                latest_delegation = snapshot["delegation_findings"][-1]
            partial_visible = sanitize_assistant_visible_text(self._last_visible_response_text)
            error_message = str(getattr(self, "_last_llm_error_message", "") or "").strip()
            parsed_payload: Dict[str, Any] = {}
            if partial_visible.startswith("{") and partial_visible.endswith("}"):
                try:
                    candidate = json.loads(partial_visible)
                    if isinstance(candidate, dict):
                        parsed_payload = candidate
                except Exception:
                    parsed_payload = {}
            inferred_payload: Dict[str, Any] = {}
            if not parsed_payload:
                # 模型已给出可见回答时，工具输出中的异常字样只作诊断上下文，不得裁决整轮状态。
                inferred_payload = infer_result_from_tool_outputs(
                    getattr(self, "_recent_tool_outputs", []),
                    include_status=not bool(partial_visible),
                )
            metadata_status = str(
                (getattr(self, "_last_turn_metadata", {}) or {}).get("status") or ""
            ).strip().lower()
            has_llm_failure = isinstance(
                (getattr(self, "_last_turn_metadata", {}) or {}).get("llm_failure"),
                dict,
            ) and bool((getattr(self, "_last_turn_metadata", {}) or {}).get("llm_failure"))
            status = "completed"
            if has_llm_failure or metadata_status in {"failed", "error", "timeout"}:
                status = "failed"
            elif self._last_turn_failed:
                # Misclassification guard: a bare ``_last_turn_failed`` without
                # any structured failure evidence (no llm_failure, metadata not
                # failed/error/timeout) must not downgrade a turn that already
                # produced a visible final answer with no pending tool calls
                # into a runtime failure.
                has_unfinished_tool_calls = (
                    int(getattr(self, "_last_response_tool_calls", 0) or 0) > 0
                )
                if partial_visible and not has_unfinished_tool_calls:
                    status = "stopped"
                else:
                    status = "failed"
            elif metadata_status == "stopped" or not ok:
                status = "stopped"
            if status == "failed" and not has_llm_failure:
                self._record_turn_failure_diagnostic(
                    category=str(getattr(self, "_last_llm_error_category", "") or "runtime_error"),
                    reason_code="agent_turn_failed_without_diagnostics",
                    reason_summary="当前轮执行失败",
                    reason_detail="Agent 未返回结构化失败诊断，请按 Trace 检查运行场景。",
                    chain_stage="agent_turn_finalize",
                    event_code="agent.turn.failed_without_diagnostics",
                    retryable=bool(getattr(self, "_last_llm_error_retryable", False)),
                    recovery_action=str(
                        getattr(self, "_last_llm_recovery_action", "") or "inspect_runtime_scene"
                    ),
                    message=error_message,
                )
                error_message = str(getattr(self, "_last_llm_error_message", "") or "").strip()
                has_llm_failure = True
            # Failed turns must not present intermediate stream fragments as a successful final answer.
            summary = partial_visible
            if status == "failed":
                summary = (
                    error_message
                    or "当前轮执行失败，请检查 LLM 配置、工具超时或运行日志后重试。"
                )
            elif not summary:
                if status == "stopped":
                    summary = "当前轮已停止，未产生可见回复。"
            tool_trace = list(getattr(self, "_recent_tool_records", []) or [])
            result = {
                "status": status,
                "summary": summary,
                "findings": [],
                "evidence": [],
                "recommended_next_action": (
                    latest_delegation.get("recommended_next_action", "")
                    if isinstance(latest_delegation, dict)
                    else ""
                ),
                "confidence": "medium" if summary else "low",
                "raw_output": summary,
                "tool_call_count": max(self._last_response_tool_calls, len(tool_trace)),
                "tool_trace": tool_trace,
            }
            if status == "failed" and partial_visible and partial_visible != summary:
                # Keep the interrupted fragment only as non-final thought context.
                result["thought"] = partial_visible
            if error_message:
                result["error"] = error_message
            llm_failure = getattr(self, "_last_turn_metadata", {}).get("llm_failure")
            if isinstance(llm_failure, dict) and llm_failure:
                result["llm_failure"] = dict(llm_failure)
            if parsed_payload and status != "failed":
                result.update(parsed_payload)
                result.setdefault("raw_output", summary)
                result["status"] = result.get("status") or status
            elif inferred_payload and status != "failed":
                result.update(inferred_payload)
                result.setdefault("raw_output", summary)
                result["status"] = result.get("status") or status
            if self._last_turn_metadata:
                result.update(self._last_turn_metadata)
                # Metadata may carry llm_usage/context; never allow it to downgrade a hard failure.
                if status == "failed":
                    result["status"] = "failed"
                    result["outcome"] = "failed"
                    result["summary"] = summary
                    result["raw_output"] = summary
                    if error_message:
                        result["error"] = error_message
                else:
                    result["status"] = result.get("status") or status
            if turn_runtime_metadata:
                result["turn_runtime"] = turn_runtime_metadata
            if policy.mode == AgentMode.CHAT:
                explicit_outcome = str(result.get("outcome") or result.get("task_outcome") or "").strip().lower()
                result.update(build_chat_coding_result_contract(result))
                metadata = dict(result.get("metadata") or {}) if isinstance(result.get("metadata"), dict) else {}
                metadata["chat_contract_outcome_source"] = "explicit" if explicit_outcome else "inferred"
                if explicit_outcome:
                    metadata["chat_contract_explicit_outcome"] = explicit_outcome
                result["metadata"] = metadata
            return result
        finally:
            self._single_turn_mode_active = False
            self._force_disable_tools_for_turn = previous_force_disable_tools
            self._turn_allowed_tool_names = previous_turn_allowed_tool_names
            self._pending_supervised_case_id = None
            self._turn_interrupt_checker = None
            self._turn_pause_checker = None
            self._turn_pending_tool_call_ids = []
            self._turn_guidance_provider = None
            set_cancel_checker = getattr(getattr(self, "tool_executor", None), "set_cancel_checker", None)
            if callable(set_cancel_checker):
                set_cancel_checker(None, owner=self)
            _debug_logger.info("单轮运行结束", tag=self.name)
            _debug_logger.end_session()
            logger.end_session({
                "mode": "single_turn",
                "agent_mode": policy.mode.value,
                "total_turns": logger._turn_count,
                "tool_calls": self._last_response_tool_calls,
                "ok": ok,
            })


def main(initial_prompt: str = None, args=None):
    """Agent 主入口函数。"""
    return run_agent_main(
        initial_prompt=initial_prompt,
        args=args,
        parse_args_fn=parse_args,
        agent_cls=AgentRuntime,
        workbench_cls=AgentWorkbenchShell,
        get_ui_fn=get_ui,
        ui_error_fn=ui_error,
        setup_logging_fn=setup_logging,
        create_config_fn=create_config_from_args,
        set_ui_test_mode_fn=set_ui_test_mode,
        run_preflight_doctor_fn=run_preflight_doctor,
        should_launch_workbench_fn=should_launch_workbench,
        initialize_ui_for_run_fn=initialize_ui_for_run,
        extract_subagent_primary_goal_fn=extract_subagent_primary_goal,
        evolution_test_prompt=EVOLUTION_TEST_PROMPT,
        subagent_result_marker=SUBAGENT_RESULT_MARKER,
    )


if __name__ == "__main__":
    configure_console_encoding()
    _print_evolution_time_core()
    cli_args = parse_args()
    main(initial_prompt=getattr(cli_args, "prompt", None), args=cli_args)
