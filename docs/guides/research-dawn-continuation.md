# Dawn 跨轮调度

msa2 的 `vibelution-dawn-director.timer` 使用 `scripts/research_dawn_continuation.py`。每次只推进一轮的一个安全步骤。旧的单批次脚本只作历史留档。R1 负责轮次、审批和实验状态，DawnControl 负责暂停、人工接管和唯一在途任务。原有结果回收服务继续消费已签发的双卡回收票。调度器不会为了交接去重跑结果回收、签发费用、批准训练或发布模型。

## 启用与观测

在安装目录用服务的 Python 执行 `python -B scripts/research_dawn_continuation.py --root "$R" --team "$L"`。R 是运行目录，L 是 Dawn 的 research_r3 数据目录。默认只预览。在专用服务中增加 `--execute` 才允许写回。另加 `--adapter-pin` 才使用现有平台的原生方向复核服务。该值为受信安装的 dispatch/semantic_review.py 和 dawn-p0/sessions/bridge.py 字节按此顺序拼接的 SHA-256。更新适配器后复查代码与接口，再更新固定值。保持生产环境与测试目录分离，禁止把测试回执拷贝到正式目录。

每次执行读取当前控制版本、R1、automation.json、active-return.json 及该轮的结轮回执。父轮、知识、评审身份、实验包、测量和判定需要相互对应。状态在 `dispatch/continuation-status.json`，带摘要的不可变提案、预检和派发回执保存在 `dispatch/continuation/`。调用失败时用 `journalctl --user -u vibelution-dawn-director.service` 核对当次日志，上次成功状态不能证明新一轮已完成。

* `external_owner` 表示后继轮已由其他协调器登记，保留原写入者。忙、暂停、缺票或控制版本过期时不接管。
* `main` 且独立评审通过时，校验两轮的证据绑定和修订稿，用父轮唯一键登记草案，持有原有 worker 锁时原子更新交接指针。中断后按同一个幂等键恢复。
* `joint_hold` 且完整性通过时只利用冻结结果按成对样本复算，比较换名、截断、共同失败与共同偏移，形成待证伪问题。计数错误或证据不完整时停止。配置受信适配器后，沿知识摘要追溯最近三轮，调用团队负责人和独立复核；同一组输入复用请求与回执。新方向为 `direction_ready` 或 `held_after_review`，只供新一轮立项。原批次的 `record_only` 不产生执行授权。
* `waiting_approval` 和 `waiting_release_review` 分别等待实验规格审批和同一轮次、修订、执行包的独立复核。任何修改都需要重新核对。不得伪造回执补齐。

## 已准入任务

轮次必须是协调器已登记的草案，经过 R1 审批进入 ready，且只有唯一一项非拒绝实验。由审批方核对完整规格。字段为 operation、parent、proposal、measurement、executionAuthorized、training、rental、promote。前两项摘要分别来自提案规范 JSON 和测量文件。执行须明确获准，后三项均为 false。仅列入下述两种执行器。

1. `dawn-frozen-pairs-v1` 使用已批准的规格摘要作为本地复算发布标识。成功后只送独立评审，评审与结论由原科研流程处理。
2. `dawn-r4-frozen-v1` 还必须提供 release 字段，与下一轮 release.json 的原始摘要一致。按 protocol.json 中的 round 和 previous 找唯一批次。独立复核后，核验每个文件，使用 DawnControl 占用，再通知预先由操作者安装的 `vibelution-dawn-job-<release摘要>.service`。服务缺失时停在 `waiting_registered_worker`。不解释模型给出的命令。接收方只消费对应 issued 回执，启动前再次验证控制版本、active、批次、资源许可和输入摘要，沿用原结果回收、落账及 finish 流程。submitted 只表示系统服务已收到启动请求。出现 reconcile 时应核对实际服务日志和产物，禁止不查现场而重发。

## 安全回退

恢复前确认没有正在进行的审核或派发。移除本次 director 的服务覆盖文件并重新加载用户单元，保留原始服务、科研账本、活动租约、知识回执、待决派发记录。不要清空数据库或重置控制版本。测试只使用独立临时目录和独立控制库，覆盖真实 R1 交接、重入、故障、人工暂停及改包拒绝。
