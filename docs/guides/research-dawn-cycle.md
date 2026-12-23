# Dawn 有界自主科研推进循环

`scripts/research_dawn_cycle.py` 面向 Dawn r173 等多臂科研准备，把已验证的本地资产与实验规格登记为 R1 科研账本中的 `proposed` 候选实验，并基于真实 R1 状态、R3 作业状态和 R1 event/outbox 进度给出下一步行动。它只推进到提案，不会越过独立审批、执行授权、独立评审或最终决定。

实现只新增协调入口 `core/web/services/research_dawn_cycle.py` 与 CLI `scripts/research_dawn_cycle.py`。R1 `ResearchLedgerService` 仍是唯一实验与事件持久化权威，R3 状态使用既有批处理库的只读视图，R2 继续负责消费 R1 outbox。本工具没有平行科研账本、默认数据库路径或自动确认发件箱的行为。

## 安全边界

- 默认模式是 dry-run，只读取账本、验证输入并生成计划，不写实验、事件或 outbox。
- 只有显式 `advance --execute` 会写 R1，并且只调用一次 `ResearchLedgerService.propose_experiment` 为每个新实验臂登记 `proposed`。
- CLI 不调用 R1 的审批、轮次启动、实验启动、提交评审、独立评审或最终决定接口，也不调用 R3 作业创建、认领、完成、失败或取消接口。
- 租卡、付费、训练、部署、晋级与结果写入都不在范围。执行阶段只能由受权操作者使用既有 R3/R4 流程继续，并另行取得所需授权。
- 独立评审与否决约束由 R1 自身强制。被独立评审否决的实验不能被 R1 接受。输出中的 `gates` 只描述当前状态，不代替 R1 校验。
- 资产必须是既有本地常规文件，拒绝 UNC/远程路径与符号链接。资产校验使用实际 SHA-256 和声明的 `sizeBytes`，输出与 R1 元数据都不保存或打印资产绝对路径。
- 对 `--batch-db` 的查询使用 SQLite `mode=ro` 与 `PRAGMA query_only=ON`，不会创建、迁移、认领或更新 R3 作业。
- `outbox` 只报告待投递数量和主题；消费仍由既有 R2 `ResearchKnowledgeService.sync_ledger_outbox` 完成，本 CLI 不确认消息。

## 独立数据目录

CLI 没有默认账本路径。`--ledger-db` 必须指向已经由 R1 创建的既有本地文件，缺少文件时返回 `local_file_unavailable`，不会隐式创建数据库。测试、预演与真实接入时应使用明确的独立目录，例如 `C:\dev-projects\Vibelution\.worktrees\research-dawn-cycle\.local-data\dawn-cycle-test`。生产账本不会被默认发现或开启。

账本内必须先存在目标 `teamId`、`projectId` 与 `roundId`。新提案要求项目为 `active`，轮次为 `ready` 或 `running`。缺失作用域、轮次不属于项目、轮次关闭或未就绪都会返回明确阻塞，工具不会自动批准轮次。

## 输入 JSON 约定

### 多臂 manifest

`--manifest` 使用一个对象描述作用域、提案者身份和多个实验臂。

```json
{
  "schemaVersion": 1,
  "teamId": "team-dawn",
  "projectId": "prj_existing",
  "roundId": "rnd_existing",
  "actor": {
    "actorId": "assistant-1",
    "role": "research_assistant"
  },
  "arms": [
    {
      "schemaVersion": 1,
      "armId": "r173-arm-a",
      "title": "Arm A frozen specification",
      "spec": {
        "hypothesis": "bounded internal state carry",
        "steps": 8,
        "seed": 7
      },
      "readiness": {
        "assets": [
          {
            "assetId": "dataset-v1",
            "kind": "dataset",
            "path": "assets/dataset-v1.bin",
            "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "sizeBytes": 12345
          }
        ],
        "authorization": {
          "proposalAuthorized": true,
          "scope": "proposal_only",
          "authorizedBy": "user",
          "reference": "traceable-approval-reference"
        }
      }
    }
  ]
}
```

字段约束如下。

- `schemaVersion` 必须为 `1`。
- `role` 只接受原生 proposer 身份 `research_assistant` 或 `research_mentor`。工具不会伪造其他角色。
- `teamId`、`projectId`、`roundId` 和 `actor.actorId` 可由 CLI 参数补齐。文件与参数同时给出但不一致时拒绝继续。
- `arms` 为非空数组，最多 16 个臂。`armId` 在本次输入中不能重复。
- 每个臂的 `spec` 必须是非空 JSON 对象，不能自带保留字段 `researchDawnCycle`，规范化后不超过 262144 字符。
- `readiness.assets` 至少包含一个资产，最多 64 个；同一臂内 `assetId` 不能重复。`path` 相对路径以 manifest 文件所在目录为基准。`sha256` 必须是 64 位小写十六进制。`sizeBytes` 如提供必须是非负整数并与实际大小一致。
- `readiness.authorization.proposalAuthorized` 必须显式为 `true`，`scope` 必须为 `proposal_only`，`authorizedBy` 与 `reference` 必须非空。执行、租卡、训练或晋级授权不会被本工具接受为替代。
- 严格 JSON 解析会拒绝重复键、NaN、Infinity、非 UTF-8 与超限输入。未知字段会阻止新写入并给出稳定错误码。

CLI 参数可覆盖或补齐 manifest 中的作用域与身份。例如在 PowerShell 中，先运行默认 dry-run。

```powershell
$python = "C:\dev-projects\Vibelution\.venv\Scripts\python.exe"
$cycle = "C:\dev-projects\Vibelution\.worktrees\research-dawn-cycle"
$ledgerDb = "C:\dev-projects\Vibelution\.worktrees\research-dawn-cycle\.local-data\dawn-cycle-test\research_ledger.sqlite3"
$manifest = "C:\dev-projects\Vibelution\.worktrees\research-dawn-cycle\.local-data\dawn-cycle-test\manifest.json"

& $python "$cycle\scripts\research_dawn_cycle.py" advance `
  --ledger-db $ledgerDb `
  --manifest $manifest `
  --max-workers 4
```

确认 dry-run 的作用域、规格摘要、已验证资产和阻塞项后，显式登记提案。

```powershell
& $python "$cycle\scripts\research_dawn_cycle.py" advance `
  --ledger-db $ledgerDb `
  --manifest $manifest `
  --max-workers 4 `
  --execute
```

若 R3 批处理库已存在并且需要显示真实作业失败状态，追加 `--batch-db <既有批处理库路径>`。该参数只读，不会创建或修改批处理库。

### 独立规格文件

也可以重复传 `--spec-file`，每个文件是一个实验臂对象，结构与 manifest 的 `arms[]` 元素相同。此时作用域与提案者身份由 CLI 显式提供。

```powershell
& $python "$cycle\scripts\research_dawn_cycle.py" advance `
  --ledger-db $ledgerDb `
  --team-id team-dawn `
  --project-id prj_existing `
  --round-id rnd_existing `
  --actor-id mentor-1 `
  --role research_mentor `
  --spec-file .\arm-a.json `
  --spec-file .\arm-b.json `
  --max-workers 2 `
  --execute
```

省略 `--execute` 时，`--spec-file` 同样只做 dry-run。

## 状态查询与行动输出

`status` 对既有 R1 账本执行只读状态汇总，不需要规格文件。

```powershell
& $python "$cycle\scripts\research_dawn_cycle.py" status `
  --ledger-db $ledgerDb `
  --team-id team-dawn `
  --project-id prj_existing `
  --round-id rnd_existing
```

需要合并既有 R3 作业失败回执时追加 `--batch-db <既有批处理库路径>`。

命令向标准输出写一个 UTF-8 JSON 对象。退出码 `0` 表示命令完成且无阻塞，`2` 表示参数、输入或账本错误，或 `advance` 返回 `blocked`/`partial`，`130` 表示中断。阻塞也是正常业务结果，JSON 中会给出 `ok:false`、`result:"blocked"` 或 `result:"partial"`。

顶层输出包括 `schemaVersion`、`mode`、`result`、`scope`、`arms`、`summary`、`nextActions`、`todos`、`roundNextActions`、`outbox` 与 `safety`。`advance` 还包含 `actor`。主要语义如下。

| `phase` | 含义 | 允许的下一步 |
| --- | --- | --- |
| `would_propose` | dry-run 验证通过，尚未写入 R1 | 核对后显式 `--execute` |
| `blocked` | 资产、授权、作用域、摘要或写入失败 | 按 `blockers` 修复；写锁类可重试错误用同一 manifest 重跑 |
| `pending_approval` | R1 中为 `proposed` | 由非提案者 `research_lead` 审批或否决 |
| `awaiting_execution` | R1 已批准，但尚无已排队 R3 作业 | 受权操作者核对独立执行授权后走 R3/R4 |
| `queued_for_execution` | R3 已有排队作业 | 仅既有受权执行流程可以认领 |
| `awaiting_evidence` | R1 实验正在运行，尚无成功作业回执 | 等待真实执行产物，核对后提交评审 |
| `evidence_ready_for_sync` | R3 最新作业成功，R1 仍为运行中 | 核对真实产物与回执，经既有协调器同步并提交评审 |
| `awaiting_independent_review` | R1 已提交独立评审 | 指定独立评审者并记录 `passed` 或 `rejected` |
| `awaiting_final_decision` | 独立评审已通过 | 由独立的 `research_lead` 记录最终接受或否决 |
| `review_rejected` | 独立评审已否决 | 记录最终否决并复盘，不能接受 |
| `failed` | R3 最新作业失败 | 调查失败、核对清理与费用，由负责人决定是否用新 `armId` 重提 |
| `cancelled` | R3 最新作业取消 | 核对取消与资源清理 |
| `rejected` | R1 最终否决 | 保留证据；变更后的实验必须新提案 |
| `completed` | R1 最终接受 | 保留证据供轮次复盘 |

每个实验臂包含 `experimentId`、`experiment` 账本快照、`gates`、`failure`、`jobs`、`jobSummary`、`nextAction` 与 `todos`。每个 `nextAction` 都带有 `automatic:false` 和明确的 `ownerRole`。顶层 `safety` 固定声明不自动审批、执行、租卡、付费、训练、晋级、编造结果或确认 outbox。

## 幂等、重放与故障恢复

同一 `(teamId, projectId, roundId, armId)` 使用确定性 R1 幂等键，键由规范化作用域和 `armId` 的 SHA-256 构成。实验规格中保存 `researchDawnCycle` 元数据，包括提案摘要与已验证资产摘要，不包含本地路径。

- 相同 `armId` 与相同验证摘要再次运行会返回 `replay`，不新增实验、事件或 outbox。
- 相同 `armId` 但标题、`spec` 或已验证资产摘要不同会返回 `arm_definition_conflict` 并阻塞。科学定义变化必须使用新的 `armId`。
- 多臂执行中若某臂遇到 SQLite 写锁等可重试失败，其他臂可以已提交。输出为 `partial`，失败臂带 `ledger_write_failed` 与重试提示。
- 进程退出或部分提交后，直接用同一 manifest 再运行 `--execute` 即可。已提交臂重放，缺失臂补登记，最终状态以重新读取的 R1 快照为准。
- 工具不保存独立进程内账本或检查点文件，所有恢复依据都在既有 R1 数据库和事件/outbox 中。

## 定向验证

测试只使用 pytest 管理的隔离临时目录和真实 SQLite R1/R3 服务，不读取生产数据库、凭据或外网。

```powershell
$python = "C:\dev-projects\Vibelution\.venv\Scripts\python.exe"
$cycle = "C:\dev-projects\Vibelution\.worktrees\research-dawn-cycle"
& $python -m pytest "$cycle\tests\test_research_dawn_cycle.py" `
  --basetemp "$cycle\.pytest-tmp-dawn-cycle"
```

覆盖内容包括 dry-run 零写入、真实 `proposed` 登记与 outbox、重复运行重放、缺资产/摘要不符/未授权阻断、多臂并发与重启、部分写入故障恢复、同 `armId` 异体冲突、独立审批与评审否决、完成终态、真实 R3 失败作业只读合并，以及 CLI 的默认 dry-run、既有数据库保护和规格文件模式。
