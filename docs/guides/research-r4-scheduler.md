# R4 AutoDL 单作业执行调度器与自动关机串接

`scripts/research_r4_scheduler.py` 在 msa2 上调度一个已经获用户批准并已由现有 `research_autodl_msa2.py` 下单成功的 R4 作业。它把执行分成 `run` 与 `settle` 两个阶段，只使用 Python 标准库，不购买实例、不创建订单、不联网、不读取真实凭据，也不访问真实 AutoDL 账号。真实执行时的浏览器、SSH 与账单验收由部署审验流程负责。

## 本地私有工作目录与输入校验

`run` 和 `settle` 都要求 `--work-dir` 是已存在的本地私有目录，拒绝远程路径、符号链接和非目录路径。POSIX 上目录必须归当前用户所有且权限不高于 `0700`。

`run` 在触发任何平台动作前只读校验以下证据。

- 批次和作业状态来自已存在的桥接状态目录，批次与作业必须处于可执行的成功状态。
- 消费授权必须已经消费、未失效，授权摘要、team、batch、job、报价摘要、并发数、总额与单项上限均需匹配。
- 原始报价文件、重建的 `attempts` 计划与当前订单必须逐项一致，包括机器号、区域签名、镜像、GPU 型号、批准小时数与总价上限。
- 本地 `state.json` 必须存在且是 `accepted/create` 的单作业新建订单，实例 UUID 前缀、机器号、区域、镜像、报价与批准上限一致，创建与接受时间位于本次尝试区间内。
- SSH 配置只接受本地受信文件中的 host、port、user、identity_file、known_hosts 与可选 python，不启动 SSH 时也不会连接外网。

订单状态中的可选 `secret` 字段只用于原始文件校验，不会写入 binding、run-state、日志或回执。由于当前真实 `research_autodl_power.mjs` 的订单结构不接受未知字段，scheduler 在检测到 `secret` 时会在私有工作目录生成不含 `secret` 的 `power-order.json` 并传给 `--order`，没有该字段时直接传原订单路径。

## binding 与运行阶段

通过校验后会生成固定的 10 字段 `binding.json`。`startedAtMs` 使用订单 `createdAt`，表示本地创建请求时间。`deadlineMs` 为 `createdAt + 批准时长`。`hourlyMills` 与 `maxTotalCents` 来自已批准报价和授权上限。

`run` 的固定顺序为：

1. 调用真实 `research_autodl_power.mjs arm`。POSIX 上通过 `xvfb-run -a` 启动，并设置 `AUTODL_BROWSER_CHANNEL=chrome`。同一 runtime profile 使用跨进程文件锁串行保护。
2. 使用真实 `research_msa2_client.py claim` 认领当前报价的作业，再启动 `keepalive` 续租进程。
3. 在 transport 启动前按 `deadlineMs - shutdown-reserve-seconds` 重新计算实际可用 `max_seconds`，并启用截止停止信号，确保远程执行预算不晚于预留关机时间。
4. 以真实签名调用本地受信 `research_msa2_transport.py` 的 `run_remote(*, target, claimed_file, experiment_dir, output_dir, stop_file, max_seconds)`，传入 claim 文件、实验目录、输出目录和停止文件。
5. 无论成功、传输失败、取消、租约丢失、时间不足还是 arm 失败，只要已经进入受管订单流程，都在 `finally` 中调用真实 power `stop`，随后调用 `status` 回读。

只有 `status` 回读得到同一实例、同一机器号且状态为 `shutdown` 的完整 6 字段回执时，才写入 `shutdown.json` 并报告 `shutdownConfirmed=true`。回读失败或缺失时状态保留为 `uncertain`，不会声称已经关机。power 回执中的 `stoppedAtBasis` 会写入 `run-state.json` 的 `shutdownStoppedAtBasis`，取值为 `platform_reported` 或 `first_observed_upper_bound`。

`run` 会拒绝在同一工作目录重放。取消信号、续租失败和预留截止信号都会先写入同一 `stop.flag`，让 transport 收到停止信号，然后仍执行 finally 关机与回读。

## settle 严格核验与失败阻断

`settle` 要求本次运行已完成、传输成功、关机已回读确认，并校验 `output/report.json` 与 `run-state.json` 中记录的摘要。账单输入必须来自本地常规文件，原始导出文件的 SHA-256 必须与 `statement.sourceSha256` 一致。

默认路径始终先调用真实 `research_autodl_billing.verify_settlement(*, binding, shutdown, statement)` 做严格核验。严格核验要求逐笔 `gpu_rental` 已结算明细从原 `startedAtMs` 到 `shutdown.stoppedAtMs` 连续覆盖，无缺口、无重叠、无其他费用类型，并且不超过小时费率和批准总价。核验成功后才以同报价重新 `claim`，并通过客户端 `submit` 回传报告和整份验证回执。

验证或提交失败不会重跑实验。等待账单超过原租约 120 秒时，可以直接再次执行 `settle`，脚本会用相同 team、job、规格摘要和报价摘要重新认领。已生成的回执、认领文件和新提交都采用新建文件方式，不会覆盖旧证据。提交结果不确定时记录 `submit_uncertain` 并锁存 `submitAttempted`，后续必须人工对账，禁止自动重放提交。

## 观察上界与受信实际账期文件

订单 `createdAt` 是本地创建请求时间，账单实际计费可能晚于创建时间开始。power 的 `first_observed_upper_bound` 也只是首次观测到已关机的上界，可能晚于真实停止时刻。严格路径仍会拒绝这种逐毫秒不完全覆盖的账单。

仅当同时满足以下全部条件时，`settle` 才会启用较窄的核验区间：

- 严格核验失败，并且调用方显式提供本地常规文件 `--billing-window`。
- `power-status.json` 回读与 `shutdown.json` 一致，且停机依据明确为 `first_observed_upper_bound`，`stoppedAtMs` 等于 `observedAtMs`。`platform_reported` 精确停机时间、缺失依据或与 run-state 不一致的依据都直接拒绝。
- 该文件固定包含 `schemaVersion=1`、`kind=research-r4-billing-window`、同实例与同机器号、`billingStartMs`、`billingEndMs`、`statementSha256` 与 `statementSourceSha256`。
- `statementSha256` 匹配规范化 statement 的 SHA-256，`statementSourceSha256` 匹配已校验的原始导出文件 SHA-256。
- 原始 statement 状态为 `settled`、实例和机器号一致，账期 `periodStartMs..periodEndMs` 完整覆盖从原 `binding.startedAtMs` 到 `shutdown.observedAtMs` 的请求到观测窗口。
- 实际计费边界满足 `billingStartMs >= binding.startedAtMs`、`billingEndMs > billingStartMs`、`billingEndMs <= shutdown.observedAtMs` 且 `billingEndMs <= binding.deadlineMs`。

满足条件后，scheduler 只在内存中构造核验副本，把 `verificationBinding.startedAtMs` 设为 `billingStartMs`，把 `verificationShutdown.stoppedAtMs` 设为 `billingEndMs`，其余身份、期限、小时费率与总价上限不变，再调用真实 `verify_settlement`。真实 billing 仍要求已结算逐笔明细连续覆盖这个实际核验区间。因此缺失或裁剪的条目、内部缺口、区外条目、非租用费或手填总价都会被拒绝，不能从缺失条目反推完整账期，也不能无依据填充。

原始 `binding.json` 与 `shutdown.json` 始终不修改。放宽成功时额外保存 `verification-binding.json` 与 `verification-shutdown.json` 作为核验副本。回执的 `schedulerAudit` 记录 `mode`、停机依据、原始与核验 binding/shutdown 的摘要、原始与核验区间、statement 完整账期、statement 规范化摘要、原始导出摘要以及 `billing-window.json` 文件摘要。严格路径的 `mode` 为 `strict`，放宽路径为 `billing_window`。

示例账单窗口文件，仅在实际账单导出已完整结算且明确给出实际计费起止时由受信操作者生成：

```json
{
  "schemaVersion": 1,
  "kind": "research-r4-billing-window",
  "instanceUuid": "machinea1-abc123def456",
  "machineId": "machinea1",
  "billingStartMs": 1760000060000,
  "billingEndMs": 1760003595000,
  "statementSha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "statementSourceSha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
}
```

## 命令接口

```bash
python3 scripts/research_r4_scheduler.py run \
  --work-dir /abs/private/work \
  --state-dir /abs/bridge-state \
  --team-id team-1 --batch-id <batch-id> --job-id job-1 \
  --ssh-config /abs/trusted-ssh.json \
  --experiment-dir /abs/experiment --max-seconds 3600 --port 8443 \
  --adapter-dir /abs/adapter --runtime-dir /abs/runtime-profile

python3 scripts/research_r4_scheduler.py settle \
  --work-dir /abs/private/work --port 8443 \
  --statement /abs/statement.json \
  --statement-source /abs/raw-settled-export \
  --billing-window /abs/billing-window.json
```

`--billing-window` 可选，只在严格核验失败后参与放宽判断。测试或隔离环境可通过 `--transport-module`、`--power-script`、`--node`、`--billing-module` 与 `--client-script` 注入 fake，但生产入口默认使用当前仓库主干的真实组件路径，不再回退到临时 worktree。

## 离线回归与验收边界

`tests/test_research_r4_scheduler.py` 全部使用 fake 和临时目录，覆盖成功、传输失败与取消必关机、arm 失败立即关机、停止失败但 status 回读确认、未知关机不声称已停、租约丢失停止信号、重放拒绝、时间不足、未确认订单或授权拒绝、账单摘要与手填总价拒绝、延迟重认领、提交不确定锁存、profile 锁、宽松账期正反例以及原始文件不变审计。

另有真实接口互操作隔离测试，实际执行仓库中的 `research_autodl_power.mjs`、`research_msa2_transport.py` 与 `research_autodl_billing.py`。测试只替换浏览器 adapter 和 SSH 子进程边界，使用临时 fake 数据，不连接 AutoDL、Chrome、真实 SSH 主机或真实账单。

本机测试不能替代 msa2 上的真实 `xvfb-run`、Chrome、SSH、AutoDL 页面状态与真实已结算账单验收。生产执行前仍需主线程确认部署环境、受信输入与运行目录，并在真实执行后按 `settle` 的阻断码对账。
