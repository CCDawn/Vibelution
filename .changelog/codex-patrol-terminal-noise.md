# 变更声明

- fix: 个人助理运行巡检不再把 `session_turn` 的正常 `stopped`/`cancelled` 等非失败终态当成 `terminal` 异常唤醒，保留真实失败状态告警与非会话运行时既有终态通知。
