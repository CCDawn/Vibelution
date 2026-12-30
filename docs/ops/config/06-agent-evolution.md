# 06 · Agent 与 Evolution

## `[agent]`

与 Agent 运行策略、工具面相关的产品配置。具体键以当前 `config.toml` 与 `config/models.py` 中 Agent 相关模型为准。

### Agent 配置时注意

- Agent **对话模型**来自 LLM profile 绑定，不在 `[agent]` 里写死 model 字符串。
- 工具是否对模型可见取决于 **工具注册 + 授权**，不单看配置开关。
- 改 Agent 行为后：相关 session 重启或新开对话；必要时 Launcher refresh。

### 推荐排查

1. Agent 目录 / registry 中的 `agentId`、模式（chat / evolution）
2. 绑定的 LLM profile 与 `prompt_cache`
3. 工具策略 `toolPolicy`（maxCallsPerTurn 等）
4. runtime status 注入：`runtimeStatus.enabled`（Status Bar；已放消息尾部）

## `[evolution]`

```toml
[evolution]
intake_mode = "auto"   # 示例：以实际枚举为准
```

自进化、监督进化相关开关。改动属 **HIGH_RISK** 范畴时走开发标准完整流程。

### Agent 清单

- [ ] 未把密钥写进 agent 元数据
- [ ] evolution 模式与工具授权匹配
- [ ] 对话 profile 的 protocol/cache 已按 04/05 配置

## 团队 Agent 公开论文检索

默认关闭。本机管理员可在 Vibelution 后端进程的部署环境中设置
`VIBELUTION_PUBLIC_PAPER_AGENTS=agent-id-1,agent-id-2`。使用真实 `agentId`，逗号分隔，
区分大小写，不支持通配符。移除变量或设为空即可关闭。部署环境的变更由管理员在后端下次启动时载入。

名单按 Agent 生效，覆盖该 Agent 在原生团队工作流和普通原生会话中的合格调用。
只有已经获准执行、原本为 `on_request` 的 `paper_search_tool` 调用才能命中。
其他检索工具、强制审批、网络禁用和工具拒绝继续按既有策略处理。

免审调用只接受 `topic` 和可选的整数 `max_results`（1–8，默认 8）。
`topic` 必须原样使用下表中的一个词条，不添加年份、条件或任务内容。
域名、URL、文件路径、凭证、私有项目内容、`parent_query_id` 和其他参数均不属于免审范围。
范围外的调用沿用既有审批，正式资料搜集仍须满足既有查询绑定。
命中时，工具执行授权场景记录 `public_paper_search_auto_approved`。

| 英文主题 | 中文主题 |
| --- | --- |
| continuous thought machines | 连续思维机器 |
| continual learning | 持续学习 |
| catastrophic forgetting | 灾难性遗忘 |
| transformer kv cache | Transformer 键值缓存 |
| long context language models | 长上下文语言模型 |
| recurrent language models | 循环语言模型 |
