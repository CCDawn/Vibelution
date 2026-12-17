## Unreleased

- fix: 一轮流式输出途中按停止后，该会话的后续模型请求不再卡等 120 秒 gate_timeout。现象：停止在外层消费循环的取消检查点触发时，内层流生成器只是被放弃而非自行收尾，`_CancellableProviderStream` 没有 GC 兜底，finish() 从未运行，客户端请求槽位（client_request_lock）被永久占住。改法：消费循环的 finally 在每条退出路径（正常耗尽、取消、异常、换 attempt 重试、生成器被放弃）确定性关闭 attempt 的流生成器链，`_CancellableProviderStream.close()` 经 finish() 归还请求槽位并关闭底层 provider 流；清理动作不查询取消状态、单个 close 失败不掩盖在途异常；包装流另加 `__del__` 兜底接住残余引用滞留。行为变化：正常路径与错误分类不变，仅停止/异常后槽位即时归还。
