# 单轮科研调度

在 Linux 的独立实验目录中使用，默认没有队列，也没有常驻进程。只对已获批准且可信的实验使用。文件摘要用于识别已核对的版本，不能代替执行授权。

以 `run_once(resident)` 指定队列目录，或把 `supervise.py` 放在队列目录后运行 `python supervise.py --retries 0`。它只读取同目录下的 `queue.json`，目标必须是同级的 `r编号-YYYYMMDD` 目录。队列包含 `folder`、`spec_sha256`、`dispatch_sha256`、`approved_sha256` 和 `expires_epoch`。完整输入示例见 `test_supervise.py` 的 `queue_object`。

调度器核对目标和摘要、有效期及占用情况，再用当前解释器执行目标目录下的 `dispatch.py`。实际分片恢复和完成标记 `collected.json` 由该轮脚本负责。返回的 JSON 记录退出码、超时和完成状态，不附带进程的原始输出。请勿把运行队列、实验数据或审批文件提交进仓库。
