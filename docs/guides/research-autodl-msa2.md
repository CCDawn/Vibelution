# msa2 AutoDL 抢卡桥接 CLI

`scripts/research_autodl_msa2.py` 是 Vibelution 科研任务的 AutoDL 抢卡调度侧组件，只负责单卡任务的初始化、联网只读询价、批次本地授权、逐任务复核、单次有界购买尝试和只读状态摘要。它不负责实验执行、平台管理或 SSH。桥接不接受凭据，也不转发子进程原始 stdout/stderr。

## 能力与付费边界

已实现 `init`、`quote`、`authorize`、`status` 与 `start`。

- 不带 `--execute-approved` 的 `start` 保持只读预检并固定阻断，不消费授权，不加载付费适配器，不产生任何付费请求。该默认路径保留既有 `paid_start_blocked` / `purchase_window_unbounded` 响应，避免旧调用误触付费。
- 只有本机受信操作员显式传入 `--execute-approved`，且已有未过期并匹配当前 quote 的单次本地授权、全部只读预检通过时，桥接才调用同目录的 `scripts/research_autodl_once.mjs`，对每个任务执行一次前台、有界的购买尝试。
- 付费尝试使用可信 `--scripts-dir` 内的原库 `lib.mjs` 导出 `run({mode:'buy', maxPolls:1, ...})` 和 `createApi`。它不调用 `job.mjs start`，不调用 `grab.mjs buy`，不启动后台买卡进程，也不使用 shell。
- 只支持多台单卡并行。`gpu_count` 只能为 `1`，拒绝单机多卡。
- 不增加数据盘扩容：`extraDataDiskGb=0`、`maxDiskDailyCny=0`，`max_hourly_cents` 为整数分。
- 账号模式由本机操作员在 `init` 时显式选择，默认主账号；只有显式传入 `init --sub-user` 才绑定受信子账号。模式不能来自请求 JSON，不会自动探测，也不会在失败后回退到主账号。
- 仅由本机可信操作员通过独立 `authorize` 命令逐批批准。请求 JSON 不接受批准字段、命令、路径、凭据或扩容参数，远端请求不能自带批准。
- 使用真实服务时，先向用户列出本批卡型、并发数、预计时长、预计总价及授权上限。收到对该批报价的明确确认后才可执行本地授权。报价变化或过期须重新确认。

## 金额披露与授权

`quote` 同时披露观测估算和授权上限：

- `total_cents` / `total_cny` 及同值的 `estimated_total_cents` / `estimated_total_cny` 是观测报价按任务时长向上取整后的估算。
- `max_total_cents` / `max_total_cny` 是各任务 `max_hourly_cents * duration_hours` 之和，即整批最高授权金额。
- 每个任务的 `max_hourly_cents` / `max_hourly_cny` 是该机最高单价，`max_total_cents` / `max_total_cny` 是该任务按最高单价计算的最高金额。
- `actual_charge_may_differ_from_estimate: true`。时长是估算值，平台实际按用量结算，实际账单可能不同。
- `authorize` 必须收到与当前 quote 完全一致的 `--max-total-cents` 和显式 `--acknowledge-estimate-variance`。授权有效期不得超过 quote 有效期。
- 付费适配器在创建订单前要求平台当前实时报价与已批准 quote 中该机观测价完全一致且不超过任务每小时上限，并把运行配置的选机限定为已批准 quote 的机号。check 后再次选到更高价机器或标价发生变化都会被阻断。
- 返回字段语义：`paid_start_available` 表示当前状态是否可立即执行经批准的 `start --execute-approved`，`purchase_window_bounded` 表示当前实现提供受控的有限购买窗口。`quote` 尚未授权时前者为 `false`，`authorize` 成功后为 `true`，`status` 按当前状态、授权和 quote 有效期动态计算，付费尝试消费授权后为 `false`。

## 部署与调用

- 运行环境：Python 标准库（Python 3.10+）与 Node.js 20+（msa2 已确认 Node v24.23）。无需额外依赖。
- `--scripts-dir` 必须是绝对路径，默认流程要求目录内有 `job.mjs` 与 `grab.mjs`。显式 `--execute-approved` 还要求同目录可信 `lib.mjs` 存在且不是符号链接。
- `--state-dir` 是桥接独占的绝对状态目录。每个批次、任务使用哈希派生的独立目录，不把请求里的路径当文件系统路径。
- 推荐流程：`init`（受信子账号另加 `--sub-user`）-> 按 `b` 的本地流程准备 job 认证 -> `quote` -> 本机操作员 `authorize` -> 显式 `start --execute-approved` -> `status`。

### 1. `init`

```text
python3 scripts/research_autodl_msa2.py init \
  --state-dir ABS_STATE_DIR --scripts-dir ABS_B_SCRIPTS_DIR \
  --request ABS_REQUEST_JSON_OR_DASH [--sub-user] [--timeout-seconds 30]
```

读取严格 JSON 请求，创建批次状态和每个任务独立的 `jobs/<job_hash>/autodl`，仅显式调用 `node job.mjs init ABS_JOB ABS_INPUT_JSON`。默认模式为主账号；传入 `--sub-user` 时，传给 `b` 的初始化配置和批次状态都固定为子账号模式。相同 `(team_id, batch_id)` 的请求和账号模式均不可变，重复 `init` 若模式不同会以 `batch_account_mode_immutable` 拒绝。初始化完成后，桥接要求 `config.json` 的 `subUser` 与 `account.json`（精确为 `{"subUser":bool}`）都与批次模式一致，缺失、跨模式或额外字段都会被拒绝。相同请求与模式重复 `init` 幂等且不再次调用 Node。目录已存在但状态未确认时返回 `init_unverified` 并要求人工核对，不覆盖已有目录。该命令不调用 `check`、`status` 或 `start`。

### 2. 本地认证准备

`b` 的 `grab.mjs check --job ABS_JOB` 和付费适配器都从 job 目录读取本地认证数据。桥接不接收、不返回、不写入凭据。操作员按 `b` 自己的本地流程准备认证后再显式执行 `quote` 或付费 `start`。适配器只在本机读取 `auth.txt` 交给原库 `createApi` 使用，不把认证写入计划、状态或任何 JSON 输出。

### 3. `quote`

```text
python3 scripts/research_autodl_msa2.py quote \
  --state-dir ABS_STATE_DIR --scripts-dir ABS_B_SCRIPTS_DIR \
  --request ABS_REQUEST_JSON_OR_DASH \
  [--timeout-seconds 30] [--quote-ttl-seconds 600]
```

`quote` 不会自动 `init`。只对已初始化任务逐任务调用 `node grab.mjs check --job ABS_JOB`，解析只读确认、单一报价、机器/地区、镜像、CUDA 和零扩容确认。输出并保存精确报价摘要与规范 JSON 的 SHA-256 `quote_digest`。`timeout_seconds` 只约束前台只读子进程，默认 30 秒，最大 300 秒。

`quote` 前会重新校验每个任务的 `config.json` 与 `account.json` 均匹配批次账号模式。报价摘要包含布尔字段 `sub_user`，因此 `quote_digest` 同时绑定批次、任务、金额与账号模式；`authorize` 和 `start` 会拒绝跨模式或缺失/非法 `sub_user` 的 quote，`status` 则不会把该 quote 视为有效付费启动依据。

报价响应示例（字段节选）：

```json
{
  "ok": true, "command": "quote", "status": "quoted",
  "sub_user": false,
  "concurrency": 1,
  "total_cents": 475, "total_cny": "4.75",
  "max_total_cents": 477, "max_total_cny": "4.77",
  "actual_charge_may_differ_from_estimate": true,
  "paid_start_available": false, "purchase_window_bounded": true,
  "quote_digest": "<64-hex>",
  "jobs": [{
    "job_id": "job-a", "duration_hours": 3,
    "max_hourly_cents": 159, "max_hourly_cny": "1.59",
    "hourly_price_cny": "1.581", "hourly_price_cents_exact": "158.1",
    "estimated_cents_exact": "474.3",
    "max_total_cents": 477, "max_total_cny": "4.77",
    "machine_id": "machinea1", "region_sign": "westb",
    "image": {"preference": "img-a", "base_image_uuid": "img-a-uuid", "observed": "img-a", "cuda": "11.8"}
  }]
}
```

### 4. `authorize`

```text
python3 scripts/research_autodl_msa2.py authorize \
  --state-dir ABS_STATE_DIR --team-id TEAM --batch-id BATCH \
  --quote-digest HEX64 --operator LOCAL_OPERATOR \
  --max-total-cents MAX_TOTAL_CENTS --acknowledge-estimate-variance \
  [--ttl-seconds 300]
```

必须由本机可信操作员显式给出与当前 quote 的 `max_total_cents` 完全一致的 `--max-total-cents`，并带 `--acknowledge-estimate-variance`。授权不调用 Node，记录绑定 `quote_digest`、批次规格摘要、整批最高金额、逐任务单价/时长/最高金额、operator 与到期时间。授权有效期不得超过 quote 有效期。新 quote 会取代旧 active 授权，过期授权状态为 `expired`，并发授权只有一个成功。

### 5. `start`

```text
python3 scripts/research_autodl_msa2.py start \
  --state-dir ABS_STATE_DIR --scripts-dir ABS_B_SCRIPTS_DIR \
  --team-id TEAM --batch-id BATCH --quote-digest HEX64 \
  [--timeout-seconds 30] [--execute-approved]
```

所有 `start` 调用先做同样的只读预检：批次/quote/授权摘要绑定、quote 与授权有效期。逐任务确认已初始化、目录未逃逸、quote 绑定正确，且 `config.json`、`account.json` 与批次账号模式一致。逐任务显式调用 `node job.mjs status ABS_JOB`，复核当前 config 全部字段（`operation=create`、`sourceInstanceUuid=""`、`gpuCount=1`、`extraDataDiskGb=0`、`maxGpuHourlyCny` 整数分上限、`maxDiskDailyCny=0`、`subUser` 等于批次固定模式、镜像偏好/baseImageUuid、地区、GPU 型号、轮询与超时字段、额外未知字段均不得改变），并要求 `state` 为 `null`。任何旧订单状态（`pending`、`accepted`、`confirmed`、`rejected-stock` 或未知）都引导人工对账。每检查一个任务前后都重新核对 quote 与授权有效期，过期立即停止后续检查。

默认不带 `--execute-approved` 时，预检全部通过后仍返回兼容的 `paid_start_blocked` / `purchase_window_unbounded`，`paid_submission_attempted: false`，不消费授权且不调用付费适配器。需要执行时必须由本机操作员重新显式加 `--execute-approved`。

显式 `--execute-approved` 且全部预检通过后的原子与有界流程：

1. 校验可信 `lib.mjs` 与适配器存在。为每个任务生成只含固定字段的一次性计划文件，绑定 `team_id`、`batch_id`、`job_id`、授权/quote 摘要、机号、地区、GPU 型号、镜像偏好与 base UUID、观测价、每小时上限、估算时长、整批/单任务最高金额、授权与 quote 到期时间及执行截止时间。主账号计划保持原有字段集合；仅子账号计划额外包含 `sub_user:true`，且该字段在适配器中必须严格为 `true`。
2. 在批次锁内先原子写入批次状态 `starting`，再原子写入授权状态 `consumed`。若两者之间崩溃，`starting` 已持久化，后续调用按人工对账失败关闭。并发 `start` 只有一个能越过该持久化闸门。
3. 释放批次锁，但为每个任务保留独立 job 目录与一次性计划。适配器在 job 目录取得原库 `run.lock` 后，再比对原始 `config.json` 与批准规格，并拒绝任何已有 `state.json` 旧订单、`stop.request` 或批次 `revoke.request`。
4. 适配器把原任务配置在内存中复制为绑定当前机号的专用运行配置，不修改磁盘上的 `config.json`。它使用原库 `lib.mjs` 的 `createApi`、`run(mode:'buy', maxPolls:1)`、`acquireLock`、`readState` 和 `writeJsonAtomic`。
5. 适配器通过 `fetchImpl` 对所有请求做最终把关。主账号只允许原有四个官方主账号端点和公共 region 接口；子账号只允许官方 `/api/v1/sub_user/user/machine/list`、`/api/v1/sub_user/image/all`、`/api/v1/sub_user/order/price/preview`、`/api/v1/sub_user/order/instance/create/payg` 与同一公共 region 接口，并校验固定 GET/POST 方法。任何跨模式或未知端点都会在联网前阻断。每次请求前重查授权、quote 与执行截止时间，并拒绝 stop/revoke 标记。创建 POST 前再次读取并校验原始 config、精确的 `account.json` 模式、pending 状态、计划文件摘要、本地认证未变化、实时报价等于批准观测价且不超上限、创建 payload 的机号/镜像/单卡/零磁盘扩容，并限制整个尝试最多发出一次创建 POST；此时发现模式切换、config/account/token/plan 被改动都会阻断，不会回退主账号。
6. 原库 `run` 用一次性 sleep 回调禁止自动重试。执行超时由适配器 AbortController 与 Python 前台子进程硬超时双重约束。Python 丢弃子进程原始 stdout/stderr，只解析严格白名单单行 JSON。
7. 全部任务均得到 `accepted` 或 `confirmed` 时，批次才记为 `started`。任何 pending、拒库存、部分完成、超时、崩溃、阻断或无库存都会使批次进入 `unknown`，授权已消费且该批次禁止重放，必须人工到 AutoDL 控制台和本地 job 状态核对。原库写入的 `state.json` 保持原样，不被适配器删除或覆盖。

成功响应示例（字段节选，实例状态来自原库受理结果）：

```json
{
  "ok": true, "command": "start", "status": "started",
  "sub_user": false,
  "requires_manual_reconciliation": false,
  "paid_start_available": false, "purchase_window_bounded": true,
  "max_polls": 1, "paid_submission_attempted": true,
  "power_state_known": false, "automatic_shutdown": false,
  "duration_is_estimate": true,
  "jobs": [{
    "job_id": "job-a", "outcome": "completed",
    "order_state": "accepted", "instance_uuid": "inst-00001-abcdefgh",
    "machine_id": "machinea1", "region": "西北B区", "image_uuid": "img-a-uuid",
    "paid_submission_attempted": true, "requires_manual_reconciliation": false,
    "error_code": "", "duration_hours": 3,
    "duration_is_estimate": true, "automatic_shutdown": false
  }]
}
```

未完成响应以 `manual_reconciliation_required` 为顶层错误码，并在 `jobs` 中给出每个任务的脱敏 `outcome`、`order_state`、`error_code` 与 `paid_submission_attempted`。超时或子进程崩溃无法确认 POST 是否发出时，`paid_submission_attempted` 为 `null`。桥接不声称已关机，也不提供自动关机，`duration_hours` 是估算，`power_state_known` 恒为 `false`。

### 6. `status`

```text
python3 scripts/research_autodl_msa2.py status \
  --state-dir ABS_STATE_DIR --scripts-dir ABS_B_SCRIPTS_DIR \
  --team-id TEAM --batch-id BATCH [--timeout-seconds 15]
```

只读调用 `node job.mjs status ABS_JOB`，输出白名单字段：`team_id`、`batch_id`、`sub_user`、`job_id`、`bridge_status`、`job_state`、`instance_uuid`、`machine_id`、`region`、`image_uuid`、`monitor_pid`、`power_state_known`、`requires_manual_reconciliation`、`error_code`。只有 config 与当前规格及固定账号模式匹配，且 `account.json` 模式一致、状态在允许集合（`none`、`pending`、`accepted`、`rejected-stock`、`confirmed`）内才返回简要实例信息。配置或账号模式不匹配、子进程失败、非法输出或未知状态均返回 `verification` 不可用并要求人工对账。桥接不转发子进程原始输出，`monitor_pid` 对前台单次购买保持为 `null`。

`status` 同样按当前状态计算 `paid_start_available`，`purchase_window_bounded` 为 `true`。遇到 `starting`、`unknown`、`pending`、`blocked` 或不可验证状态时，`requires_manual_reconciliation=true`、`next_action="manual_reconcile"`，必须人工到 AutoDL 控制台与本地 job 状态核对。

## 请求 JSON 契约

输入必须是单个严格 JSON 对象，只接受以下字段，拒绝重复键、`NaN`/`Infinity`、未知字段和非对象。总大小上限 64 KiB，`jobs` 1–16 个。

```json
{
  "schema_version": 1,
  "team_id": "team-r4",
  "batch_id": "batch-001",
  "jobs": [{
    "job_id": "job-a",
    "experiment_spec_summary": "synthetic experiment spec for job-a",
    "gpu_model": "vGPU-32GB",
    "region": "西北B区",
    "image": "img-a",
    "base_image_uuid": "img-a-uuid",
    "duration_hours": 3,
    "max_hourly_cents": 159,
    "gpu_count": 1
  }]
}
```

- `schema_version` 必须为 `1`。`team_id`/`batch_id`/`job_id` 仅允许安全标识符（1–64 位字母数字及 `._:-`，首位字母数字）。
- `experiment_spec_summary` 1–500 字符，`gpu_model` ≤80，`region` ≤80，`image` ≤120，禁止控制字符。
- `base_image_uuid` 可省略或为空/安全 token。付费 `start --execute-approved` 要求每个任务有非空且有效的 `base_image_uuid`，以便把批准绑定到唯一镜像 UUID。
- `gpu_count` 可省略，存在时只能为整数 `1`，任何多卡值返回 `unsupported_gpu_count`。
- `duration_hours` 为 1–720 整数，`max_hourly_cents` 为 1–10,000,000 整数分。
- 请求不能带 `approved`、`sub_user`/`subUser`、授权、命令、路径、凭据、额外磁盘/扩容或任何未知字段；账号模式只能来自本机 `init --sub-user`。所有错误都输出单行 JSON，不回显子进程原始输出。

## 状态与安全实现

- 状态目录按 `sha256(team_id + NUL + batch_id)` 和 `sha256(job_id)` 隔离。quote、authorization、一次性 attempt plan 均用规范 JSON 的 SHA-256 绑定。状态与授权文件每次写入使用同目录临时文件、`fsync` 与原子替换。
- 批次 `state.json` 的 `sub_user` 为严格布尔值并随批次固定。主账号与受信子账号的 quote、attempt plan、job `config.json` 和 `account.json` 必须一致；调度器 `scripts/research_r4_scheduler.py` 还会用桥接重新构造计划并逐字段比较，拒绝模式缺失、翻转或预算字段篡改。
- 批次级文件锁覆盖状态/授权读写与并发 `start` 闸门。每个 job 另由原库 `run.lock` 独占。重启后仍从磁盘状态、授权状态、摘要与一次性计划复核，已消费或 `unknown`/`starting` 批次不可重放。
- 子进程使用固定 `job.mjs`/`grab.mjs` 或受信适配器路径、`shell=False`、白名单环境变量（不继承 `AUTODL_AUTHORIZATION` 等凭据环境）、有界 stdout/stderr 缓冲与超时。适配器 stdout 仅允许单行白名单 JSON，stderr 不透传。
- 付费适配器的固定参数只含 scripts 目录、job 目录、计划文件与计划摘要，不接受任意命令、任意 URL、任意凭据或额外参数。错误输出只含白名单安全码与绑定标识，不含令牌、raw state 或平台原始响应。
- `power_state_known` 始终为 `false`。桥接从不声称实例已关机，也不管理实验进程或 SSH。

## 离线验证

本机伪造 Node（`job.mjs`、`grab.mjs`）和忠实模拟原库接口的伪造 `lib.mjs` 的验收测试位于 `tests/test_research_autodl_msa2.py`，不访问真实 `b` 脚本、凭据或网络。

覆盖范围：显式 `init` 与幂等、主账号默认与受信子账号 `--sub-user` 显式固定、远端请求模式字段拒绝、严格 JSON 与尺寸/重复键/非有限值拒绝、单卡独立目录与多卡/扩容/命令/路径/凭据拒绝、精确报价与最高金额披露、显式整批上限与估算偏差确认、授权摘要变化/过期/篡改/重放/并发、逐任务 config/account 模式篡改与旧订单状态拒绝、预检超时/输出异常脱敏、逐任务有效期重查、默认 `start` 零付费阻断。以及显式 `--execute-approved` 下的主/子账号模拟受理完成、子账号仅走四个官方子账号接口与公共 region 接口、跨模式端点与计划字段拒绝、多任务单卡并行、未授权/认证或授权篡改、标价变化/超上限、quote 后 config/account/计划/认证篡改、stop/revoke 标记、运行中授权过期、pending/HTTP 失败/拒库存/无库存、硬超时与子进程崩溃后的不确定状态和重启拒绝、主/子账号二次 POST 阻断、并发单赢家、部分批次人工对账、白名单脱敏，并确认从未调用 `job.mjs start` 或 `grab.mjs buy` 后台路径。

运行（Vibelution 本机虚拟环境）：

```powershell
$env:PYTEST_DEBUG_TEMPROOT = Join-Path $env:TEMP 'vtmp-research-autodl'
C:\dev-projects\Vibelution\.venv\Scripts\python.exe -m pytest tests\test_research_autodl_msa2.py -q -p no:cacheprovider
```

已在 msa2 隔离目录用现有工具验证 `job.mjs init` 和 `status`。未使用真实凭据、获取线上报价或下单。付费适配器依赖当前已核对的公开 `lib.mjs` 契约，若上游字段或行为变化会按 `adapter_result_invalid`/`library_contract_invalid` 等失败关闭。任何 `unknown` 或部分完成批次都不可自动重试，需要人工对账后另行决策。桥接不提供自动关机，时长与总额均含估算性质，实例实际电源状态以 AutoDL 控制台为准。
