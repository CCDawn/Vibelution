## Unreleased

- fix: Launcher 个人助理自主模式（full_access）现在同时作用于助理自身会话的工具调用、原生沙箱和文件访问范围，不再对 `cli_tool`/`exec_command` 等逐次弹出审批，也不再被 workspace_write 沙箱挡住桌面文件；任务与外部委派权限档保持原有钉死规则
