## Unreleased

- feat: 后端启动阶段新增相对 lifespan 起点的打点汇总（backend.startup.breakdown / backend.startup.first_message），并在 /api/health 增加只读的 firstMessageReady 与 dependencies，用于拆解启动耗时和判断首条消息送达前依赖是否齐备。
