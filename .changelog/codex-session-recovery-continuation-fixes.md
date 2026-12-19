## Unreleased
- fix: 启动恢复按回合/队列行来源仅恢复普通用户输入（外部任务自身回合与机器通知行继续拦截）；团队蓝图与旧版财务综合会话不再误判为外部任务；虚拟人/陪伴会话的重试、继续与控制交回返回各自冲突语义并明确区分不支持的会话归属
- fix: retry/regenerate/edit-resubmit 的 409 统一携带 `X-Vibelution-Error-Code`；工作台把 `session_owner_unsupported` 归为服务端拒绝并展示托管提示；Launcher/Electron 远程错误映射为 409 `assistant_session_owner_unsupported`，个人助理对托管会话的发送、继续与控制交回按明确拒绝提示且不进入未知结果锁
- fix: 会话详情投影识别仍由活着的其他后端持有的 chat_turn 工作轮快照，不再把跨进程运行中的轮次误判为残留并清理
