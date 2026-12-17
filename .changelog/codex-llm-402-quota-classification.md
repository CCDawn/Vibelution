# codex/llm-402-quota-classification

- 欠费报错不再误报成「协议错误」：DeepSeek「Insufficient Balance」、OpenRouter「insufficient credits」、Anthropic billing_error 等 402 欠费文案现在正确归为额度不足（quota_error），不再重试、不再误导排查方向；状态码 402 也直接判为额度不足，与认证失败、限流、请求参数错误明确区分。
