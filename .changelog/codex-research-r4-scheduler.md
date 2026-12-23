## Unreleased

- feat: 新增 R4 msa2 单作业正式调度器 `scripts/research_r4_scheduler.py`，提供 `run` 与 `settle` 两阶段 CLI，基于已消费授权、原始报价、桥接批次状态和已接受订单生成强绑定 `binding.json`，串接真实 power `arm/stop/status`、msa2 client `claim/keepalive/submit` 与 transport `run_remote`。
- safety: 仅接受本地私有工作目录，成功/失败/取消/租约丢失/时间不足均在 finally 立即关机并回读状态，回读确认前不声明已停；传输预算不晚于预留关机时间，新建文件与提交锁存防止重放提交。
- billing: 默认走严格 `verify_settlement`，仅在 `first_observed_upper_bound` 且提供绑定 statement 与原始导出摘要的受信 `--billing-window` 文件时，按不早于创建请求、不晚于观测确认和截止时间的真实计费区间核验；精确停机时间、缺失依据、摘要不符或裁剪条目一律拒绝。
- evidence: 原始 `binding.json` 与 `shutdown.json` 保持不变，核验副本单独保存，回执 `schedulerAudit` 同时记录原始与核验区间、binding/shutdown 两种摘要、statement 规范化与原始摘要及窗口摘要。
- test: 新增纯离线 fake 正反回归与真实 power、billing、transport 三脚本接口互操作隔离测试，覆盖宽松账期正例、精确停机/无窗口/摘要/边界/周期/条目裁剪拒绝，以及原文件哈希不变审计。
