## Unreleased

- feat: 个人助理会话快照改用人工审阅的精简项目规则（`core/core_prompt/AGENTS.personal_assistant.md`），仅对 canonical `personalAssistantProfile=personal_assistant_v1` 替换快照中的 AGENTS 内容并记录 profile 版本；旧个人助理快照自动重建一次，普通 Agent 快照保持完整 AGENTS 与内容哈希不变，受理时捕获同一 profile 快照。
- test: 同步修正过期的核心提示词 token 预算断言（5650→5900，覆盖已合入的两条规则预算，当前实测 5841）。
