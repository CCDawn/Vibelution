"""Shared wire contracts for the managed external-Agent gateway."""

from __future__ import annotations

API_PROTOCOL_VERSION = "1.0"
GUIDE_URI = "vibelution://guide/mcp-managed-agent-gateway"
GUIDE_VERSION = "0.3.3"
SERVER_NAME = "vibelution"
SERVER_VERSION = "0.3.1"

MCP_TOOL_NAMES = (
    "list_project_agents",
    "start_project_agent_task",
    "get_project_agent_task",
    "resolve_project_agent_approval",
    "cancel_project_agent_task",
)

TASK_ACTIVE_STATUSES = (
    "queued",
    "running",
    "awaiting_approval",
    "cancelling",
    "stop_unconfirmed",
)
TASK_TERMINAL_STATUSES = (
    "succeeded",
    "failed",
    "cancelled",
    "timed_out",
)


# Public receipt codes and fixed messages. Never forward provider response bodies.
TASK_FAILURE_REASONS = {
    "model_unavailable": ("PROVIDER_MODEL_UNAVAILABLE", "当前服务商账号无法使用执行者绑定的模型，请检查模型或服务商配置。"),
    "quota_exhausted": ("PROVIDER_QUOTA_EXHAUSTED", "模型服务商余额或额度不足，请检查账户额度或更换可用模型。"),
    "auth_failed": ("PROVIDER_AUTH_FAILED", "模型服务商认证失败，请检查密钥和模型访问权限。"),
    "rate_limited": ("PROVIDER_RATE_LIMITED", "模型服务商正在限流，请稍后重试。"),
    "timeout": ("PROVIDER_TIMEOUT", "模型服务商响应超时，请稍后重试。"),
    "upstream_unavailable": ("PROVIDER_UNAVAILABLE", "模型服务商暂不可用，请稍后重试。"),
    "context_limit": ("CONTEXT_LIMIT", "任务内容超过模型上下文长度，请缩短输入。"),
}
TASK_FAILURE_CODES = frozenset(code for code, _ in TASK_FAILURE_REASONS.values())
