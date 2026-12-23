# Dawn R4 运行与实验交接

R4 默认关闭。常驻验证进程与云端实验各有队列和数据目录。平台启动只登记服务，启动常驻进程需要显式请求。没有任何平台接口能下单。以下命令和配置用于隔离验收，线上需要单独部署。

## 本机常驻验证

在隔离实例的配置中设置 `research.r4.enabled` 为 `true`，并将已有团队 ID 加入 `research.r4.team_ids`。Dawn 项目、Python、数据和产物位置沿用 `research.r3` 的 `dawn_root`、`dawn_python`、`data_dir`、`artifact_dir`。R4 不需要开启 R3 后台工作进程。默认并发上限为 1，租期 30 秒，空闲超时 60 秒。启用后通过正常启动流程加载。

以下均相对于 `/api/teams/{team_id}/research-r4`。写请求遵循工作台控制令牌校验。沿用 R3 的本机受信工作台模型，业务角色是操作者声明，不能充当网络身份凭据。不要将这些接口直接对公网开放。

| 请求 | 行为 |
| --- | --- |
| `POST /resident/start` | 提交 `{"actor":{"actorId":"lead","role":"research_lead"},"maxEvents":2}`。省略事件上限可持续运行。 |
| `GET /resident` | 读取运行状态、租约代数、确认进度和错误类型。CPU 合成样本标记为 `syntheticFixture=true`、`realLing=false`。 |
| `POST /resident/stop` | 提交同一角色和当前 `leaseEpoch`。返回 202 后继续查询状态，直到进程退出并释放租约。旧代数会被拒绝。 |
| `GET /observations`、`GET /history` | 通过 `after` 与 `limit` 分页读取，分别表示观察序号与状态变更序号。 |
| `GET /telemetry`、`GET /sleep-requests`、`GET /checkpoints` | 读取聚合计数、睡眠请求和已登记的检查点。 |

重启时沿用团队自己的日志和控制库。日志丢失、游标不匹配、隔离或等待睡眠处置时拒绝直接启动。不要清空文件或修改数据库强行唤醒。采纳或恢复需要由持有当前租约的执行方提供真实回执。产品验证进程没有接入真实 Ling 权重热切换。接入真实产物时，授权器应提供覆盖最终提交的 `authorize_artifact_guard`，普通回调无法阻止另一个库在校验后并发撤权。

## 从实验到送审

所有下述作业接口在上述路径下再加 `/autodl`。每个并行分支使用独立的已审批实验。此版支持多台单卡实例，每批最多 16 项。只将代码、数据、基座与入口都已就绪，且相互独立的任务放进同一批。

1. `POST /jobs` 绑定执行人、实验 ID 及版本、代码提交、基座 SHA-256、数据版本、种子和资源。必须指定 `resources.base_image_uuid`。资源字段与[调度工具](research-autodl-msa2.md)一致。每小时费用上限以整数分记录，未设置任何固定单价。重复提交同一实验版本沿用原作业，规格变化需要重新审批。
2. `POST /quote-request` 接收 `{"jobIds":["job_1","job_2"]}`，生成只含批次标识、作业标识、规格摘要和资源约束的文件。该操作不访问 AutoDL。msa2 负责初始化、获取报价并复核库存。向用户列出卡型、机器数和并发数、预计时长、整批预计总价及额外费用。**用户明确确认该批报价后才允许租用**。条件变化或报价失效重新确认。时长是估算，必须另行监督关机与账单。
3. 只允许通过可信本地通道使用工作台和独立的 msa2 凭据。平台从 `VIBELUTION_MSA2_WORKER_TOKEN` 读取至少 32 字符的专用令牌。认领、续租、提交与失败请求另需 `X-MSA2-Worker-Token`。不得把工作台、调度或 AutoDL 凭据放进作业、日志和实例输入。
4. 已核对订单及实例归属后，向 `POST /jobs/{job_id}/claim` 提交 `specHash` 和 `quoteDigest`。保留完整认领快照，使用返回的 `leaseId`、`fencingEpoch` 与原 `quoteDigest` 调用 `POST /jobs/{job_id}/heartbeat`。租期 120 秒。失联时通知实例停机并核对订单，禁止靠重新下单恢复任务。过期租约只允许同报价、同规格接管。
5. 在已核验的实例中部署只读实验目录。固定入口 `run_dawn.py` 接收 `--input`、`--output-dir`、`--checkpoint`、`--max-seconds`，输出 `metrics.json` 与非空 `checkpoint.pt`。按[执行器指南](research-dawn-gpu-exec.md)的清单字段准备 `deployment-manifest.json`，由部署方核实代码、数据版本和实际镜像，执行器检查入口与基座文件摘要、清单和可见显卡。用全新输出目录运行，每项单独指定时间限制与停止文件。
6. 取回并核对 `report.json`、`execution.log` 和检查点，确认实例已关机、账单已核对。通过 `POST /jobs/{job_id}/submit` 提交租约和 `report`，其中包含实际 `costCents` 与 `shutdownReceiptHash`。失败时走 `/fail` 并另行清理实例。平台保存报告及文件摘要，不能单凭摘要证明实例已关机。远端文件传输、停止信号转发、关机和对账都需要受信操作者负责。
7. 用 `GET /jobs/{job_id}` 与 `GET /jobs/{job_id}/report` 核对结果。若实验账本尚未同步，可调用 `POST /jobs/{job_id}/reconcile`。成功送审后实验进入 `awaiting_review`，复核结论后再决定是否更新模型。

## msa2 客户端

使用 `scripts/research_msa2_client.py`，每个命令指定 `--port` 和 `--work-dir`。只连接操作者预先建立的 127.0.0.1 隧道。每个作业使用专用的绝对路径私有目录，在 msa2 上限制为 0700。两个请求头由客户端从环境变量 `VIBELUTION_MSA2_CONTROL_TOKEN` 和 `VIBELUTION_MSA2_WORKER_TOKEN` 读取，不放入参数或文件。

- `quote-request` 指定 `--team-id` 和一个或多个 `--job-id`，生成调度工具的输入文件 `quote-request.json`。
- `claim` 指定团队、作业、`--spec-hash` 和 `--quote-digest`，将 `claimed.json` 交给实例执行器。
- `keepalive` 默认每 20 秒续租。按本批实际时限设置 `--timeout` 秒数，默认 1800 秒。需持续运行到提交完成。失联或超时生成 `stop.flag`，必须转发到实例执行器监视的位置。正常结束写入 `done.flag`。新作业不要复用旧标志。
- `submit` 指定 `--report-file`、`--receipt-file` 与 `--cost-cents`。失败走 `fail --reason`。文件名都相对于该作业的私有目录。

## 验收范围

`tests/test_research_r4_product.py` 从产品路由验证真实 CPU 子进程、恢复、失联、睡眠阻断和云端作业。云端用模拟设备探测、合成实验入口和模拟账单，能验证接口、文件与摘要交接，不能证明真实 GPU 效果、价格或电源状态。缺少 Dawn Python 时真实子进程用例会跳过。旧库迁移测试需要含历史 v3 提交的完整 Git 历史。

## 笔记本与 msa2 的受限连接

在私有目录分别部署 `link.key` 与 `worker.key`，两个文件各用独立生成的 64 个十六进制字符。将 `research.r4.worker_token_file` 设为 `worker.key` 的本机绝对路径，通道目录取该路径的父目录，文件名必须为 `worker.key`，且 `link.key` 位于同一目录。设定后缺失或不可读均拒绝执行，不再使用环境变量兜底。不要将密钥写进项目、命令行或日志。

该通道由 Vibelution 产品生命周期托管，仅在 Windows 且同时满足 `research.r4.enabled=true`、`research.r4.team_ids` 非空且仅含 `dawn`、显式设置非零 `research.r4.msa2_link_backend_port` 时启动；端口取 Launcher 实际后端端口，默认 `0` 禁用。无需另起独立转发进程或系统任务。SSH 反向连接固定到 msa2 的 `127.0.0.1:19443`，仅转发 Dawn 团队的常驻状态、报价请求和已知作业的认领、续租、失败、提交操作。本机工作台控制令牌不发往服务器。msa2 客户端分别从专用密钥文件读取两个令牌。工作台离线时客户端必须按失联处理，不能延续旧租约。此连接不转发购买、授权、用户配置或其他团队接口。

停止或重启 Vibelution 时会通知托管通道退出，回收 SSH 子进程并关闭本机监听；重连等待或 SSH 仍在运行时也会清理。通道启动或转发异常只停用该可选通道，不使其他产品功能退出。同时轮换两端密钥后重启 Vibelution。停用时先处理在途实例，核对真实关机与费用，再关闭 R4 配置或托管通道。关闭通道本身不会关闭云端实例。
