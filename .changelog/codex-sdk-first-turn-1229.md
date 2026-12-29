## Unreleased

- perf: 标准本地聊天复用现有 OpenAI 客户端，首条消息和自动压缩不再等待 LiteLLM，全部使用直连协议时跳过多余的后台导入。
