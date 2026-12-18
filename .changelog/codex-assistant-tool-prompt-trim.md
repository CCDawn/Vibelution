# 变更声明

- perf(assistant): Launcher 独立助理的 `personal_assistant_action_tool` / `personal_assistant_manage_tool` 描述压缩到模型实际可见的 1024 字符内并前置关键规则（只读恢复可省略 task、写派单仍需原任务全文、实时目录、原生审批、清理与换模 runbook），同时 `index` 行新增动作 parameters schema 顶层 `required` 字段，减少简单动作的 describe 往返。
