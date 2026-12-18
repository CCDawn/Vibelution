## Unreleased

- feat: Launcher 个人助理的 15 个开发/调试工具改为按需懒加载：默认模型请求不再携带它们的完整 schema，新增 Launcher 专用目录工具 `personal_assistant_dev_toolbox_tool`（index 查看目录、load 激活本轮子集）；未加载工具的猜测调用在 ToolExecutor 之前被拦截，加载仅对本轮后续模型迭代生效且不扩大授权，写入与执行仍走原生授权和审批。启用范围限定为 Launcher 个人助理进程，普通 Agent、默认会话 Agent、知识管理员与 Workbench 个人助理行为不变。
