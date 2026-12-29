# `research_runtime` — Workflow Ledger 正式运行时（T3–T5 集成收口）

本目录实现科研工作流**正式运行时**：命令受理 → LangGraph interrupt/resume →
Adapter 执行 → Domain read-back → Receipt → Handoff → 下一节点 Readiness 的完整链路。
挑战杯规划规范不进入 GitHub，本地副本见桌面 `挑战杯/03-工程合同/`；仓内实现合同以本 README、Workflow Ledger 代码与对应测试为准。

## 职责边界

- **唯一写模型**：`core/research/workflow/ledger/`（SQLite Workflow Ledger）。LangGraph
  checkpoint 只保存控制位置；领域 Store 保存业务事实；本目录不写第二状态机。
- **唯一命令入口**：`WorkflowCommandService`（`command_service.py`）。
- **唯一可执行性判定**：`readiness/NodeReadinessService`，命令受理与自动推进共用。
- **Adapter 契约**：`action_registry.py` + `adapters/domain_adapters.py`；真实接线走
  `real_domain_ports.py`。
- **运行时组装**：`runtime_factory.py`（composition root）——Ledger + coordinator +
  readiness + real ports/context + graph/adapter worker 一次性组装。

### 执行、业务结果与工作流进度

| 事实 | 唯一来源 | 派生规则 |
| --- | --- | --- |
| Session / Turn 执行状态 | 原生 Session Journal | 按任务绑定的 sessionId + turnId 读取；当前 Session phase、其他 Turn 和业务状态不得覆盖 |
| 任务业务结果 | 领域任务 Store 与任务关联的持久产物 | Turn 终结后核验关联产物；有正文不等于有产物，写回后的执行失败不抹除已有产物 |
| 模型调用证据 | Model Invocation Receipt Registry | 由现有持久 Outbox 投递；Session 快照只能作为投影，不回写 Registry |
| 工作流进度 | Workflow Ledger | 任务结果、正式回执和产物 read-back/verify 全部满足后才提交节点成功 |

回执等待只挂起原 adapter action 的完成处理，保留原任务、Turn 和预算 reservation。
投递未完成时重排完成处理，不消耗模型重试额度；投递缺失或失败时阻塞工作流，
不伪造 Session 失败。匹配回执到达后只唤醒仍为最新且未取消的原节点尝试，
继续校验与提交，不新建任务或调用模型。工作流 anchor 的 closure 表达工作流关闭原因，
不得覆盖其 rootSession/scopedSessions 的执行状态。
此恢复只适用于保存了完成游标的新等待记录；旧版本已终结的失败尝试不自动重开。

### Readiness 来源约束

- 执行检查按显式 nodeId 解析阶段，复用预算准入的额度规则（包括 operator 扩容）和用量计算；
  budget receipt 查询同时限定 runId 与 stageId，不依赖 JSON 字段顺序或其他阶段的消耗。
- 指定 runId 的题目检查只读取该运行冻结快照；未指定运行的历史查询不参与执行检查。
- 产物检查只使用 canonical scoped loader；归属失配或缺失不再从宽松的列表读取中恢复。

### Agent 配置与绑定权威

- `Team.members` 只保存 `role -> agentId`，是团队成员关系的唯一来源。
- `AgentInstance` 是 model、Prompt、ToolPolicy、permission、Persona、TaskProfile、
  memory 等 Agent 配置的唯一 SSOT；本运行时只能读取，不能通过 bootstrap、
  repair、reconcile、Canvas 或 `workflowDefaults` 回写覆盖。
- Team-scoped `workflowDefaults` 由 `Team.members` 实时派生，不是第二份持久配置；
  历史残留值不得覆盖 Team 成员关系。
- stage/node override 只允许在本次执行中选择 `agentId`，不得携带或覆盖 Agent 配置。
- Run/Turn 中的 binding、model、Prompt/system segments、history、ToolPolicy 与权限
  仅是创建时冻结的不可变历史快照，用于复现和审计，不是回写来源。
- Canvas 仅投影 Team 成员。Canvas 保存不能反向修改 `Team.members` 或 Agent 配置。
- Run 的节点绑定只能读取该节点的冻结记录。缺失/空 Agent 保持 unbound，由 readiness 阻塞；
  不从当前 Team 或其他节点补全，不制造 `heal:*` 快照。更换执行者必须经过正式绑定变更。
- 运行证据图只读该 Run `artifactSummary.refs` 绑定的最新已物化图回执，并经现有 scoped
  artifact loader 与 SHA256 校验后展示。内容失配不得回退旧回执、同项目历史图或团队证据。
  团队 ClaimEvidence envelope 只交由研究台账解析；不作为运行图的输入。


## 科研链路归属与迁移边界（F0）

每次运行只有一个推进者。用团队、来源和来源内 ID 定位记录。项目、轮次与运行仅凭显式引用关联，禁止按标题或时间合并。流程账本记录执行进度，R1 记录科研事实，领域工具保管产物。前端只消费投影，不能用会话文本推断实验成功。

| 来源 | 保留的推进与写入入口 | 允许总览读取的证据 |
| --- | --- | --- |
| 正式工作流 | `run_creation.create_run` 固定定义、范围与输入版本，`WorkflowCommandService` 和原有 outbox 推进 | `query_service.list_runs` 按 teamId 和 workflowId 筛选。通用实验用 `research-experiment`，Kaggle 离线复核用 `kaggle-offline` |
| Dawn 所在团队的科研账本 | `scripts/research_dawn_continuation.py` 和领域控制器继续管理租约、训练、状态与晋升 | `research_ledger_projection.read_research_workflow` 中本团队的项目与轮次。账本状态不证明主体正在训练，R4 CPU 样例不能作此证据 |
| Kaggle | 课题与 Santa 由原服务和 `santa_driver` 推进，Squares 复核仅由正式运行时推进 | 原有课题列表与通过操作者、团队、课题、比赛校验的 Santa 状态。区分代理数据、正式离线数据与官方成绩 |
| U2 | `autonomous.service.reconcile` 继续管理原运行及其独立检查点 | `autonomous.checkpoints.recent` 的有界只读记录。与正式运行按来源区分，不能重复派发 |

**F1 验收** 仅对新建的隔离实验复用正式运行时。使用受限的本地计算和独立结果校验，走定义注册、就绪检查、命令、实际执行、回执和查询。验证重复启动、暂停恢复、失败重试及中断恢复，未知定义或范围拒绝执行。保留原有挑战杯启动契约与 Kaggle 校验。此阶段不迁移 U2，也不增加调度器。

内部入口为 `local_experiment.start_experiment`。调用方先核对团队和项目归属，在有权限的服务端上下文中传入团队、项目、实验 ID 和幂等键。仅提供内置的定长样本压缩和解码复核，不执行用户代码。使用 `get_experiment_result` 读取本团队已完成且回执有效的产物。对照见 `tests/test_research_experiment_runtime.py`。

**F3-A 验收** 在现有团队科研入口复用已有 GET 和视图组件。只读展示来源、进度、成员与可用指标。读取失败、暂无记录和权限不足须可区分。切换团队隔离请求和结果。打开总览不得调用初始化、修复、reconcile、实验启动或提交命令。原控制入口仍由原服务处理。

**回退** 停止新实验准入，保留运行定义和回执供原执行者回收在途工作。总览可单独撤下。禁止迁移活库、切换原任务写入者、触发旧任务重跑或自动晋升。后续团队仅在独立验证和自然轮次边界后迁移。

## F2 多轮自主科研

新建的原生多轮实验从团队原有预览和确认入口进入。每轮按团队、U2 运行编号和轮次创建一个 `autonomous-round` 正式运行，冻结计划摘要。正式图依次调度分工、两份独立提案、质疑、分配、CPU 实测、盲审、决策。原生会话保持固定成员和请求编号，最多每轮六次。等待时原动作重排，不新建尝试。试验数受可用候选、本轮去重提案和后续轮次保留名额共同约束。

U2 检查点保留角色、会话引用、样本和决策。每个阶段从已写入的检查点事件读回摘要，正式账本核验回执和交接。原团队生命周期对正式记录只投递轮次和同步终态。决策同意继续、预算允许且正式运行成功后才能开启下一轮。团队停止和恢复同步控制正式运行，禁止从通用命令旁路改变轮次。单轮及没有引擎字段的历史记录继续沿原路径执行，不迁移旧库。

总览按团队读取现有自主科研记录，以正式运行的 projectId 对应自主科研 runId。正式运行成功表示该轮执行与回执完整，候选能否保留以独立复核和决策为准。U2 的 R1 记录仍在本团队的 science.sqlite3，和原有 R3 投影分开。无提交或权重晋升。回归见 tests/test_autonomy_formal.py 和 tests/test_autonomous_round_runtime.py。

## 核心流程

### 手动暂停与恢复调度

正式 `/research/workflow-runs/{run_id}/commands` 接受 `pause_run` 与 `resume_run`，
沿用 team、server operator 角色、`expectedRunVersion`、幂等键与原有命令回执；
这是兼容新增输入枚举和 command offers，不改变已有请求或回执字段。
`pause_run` 只接受已经产生节点尝试的 `running` / `waiting_human` Run，
不启动 `created` Run。`resume_run` 保留同一个 Run、节点尝试、Session 和 Turn；
仍有待决人工任务时恢复到 `waiting_human`，否则回到 `running`。

暂停只阻止新的 graph / adapter 派发。在飞执行继续落账，已有完成游标和 live-turn
等待继续按原动作收口；完成回执仍按现有最长 5 秒重排窗口读取，不要求暂停期间即时唤醒。
真实失败仍进入既有 `blocked`，成功收口不自动解除暂停。暂停与后继提交并发时，
graph outbox 保留待恢复动作；恢复后复用 checkpoint，避免再次调用已完成的图步骤。
恢复事务只提前本 Run 中因 `run_paused` 重排且仍为 pending 的 graph / adapter 动作，
不清重试计数、不抢 leased 动作、不缩短其他退避；提交成功后才唤醒 worker。
界面复用 snapshot / node detail 的 command offers 与节点通用操作区。
只读投影沿用经 control token 验证的 server operator；有对应命令权限时才签发
`authorized`，缺少上下文或角色不足仍显示 operator 权限门。提交时独立重新鉴权，
快照签名、客户端身份头和 `requestedBy` 均不能赋予写权限。

取消收口读取同一 Ledger 的冻结执行身份；普通 Session 携带预期 Turn，
会议使用预期 room / round 与参与者身份，不能用普通 Turn 的终态补写代替会议停止。
创建入口在外部副作用前以 Ledger CAS 记录 `executionAdmission=creating`，
实际返回的 Session / meeting / fan-out 身份登记成功后才改为 `closed`。
取消清理在创建尚未确认结束时保持 pending，并继续停止已经登记的执行。
明确未准入的短暂繁忙仍按既有退避重试；硬崩溃或未知副作用不能伪装成清理完成，
保留未确认的 admission 供进一步核查，不自动清除标记或重放未知操作。

```text
Command transaction (WorkflowCommandService)
  -> graph_dispatch outbox (graph_dispatch_factory.py 唯一构造)
  -> Graph Worker (graph_dispatch_worker.py) invoke/resume
  -> PendingAction interrupt (challenge_cup_runtime.py)
  -> adapter_dispatch outbox
  -> Adapter Worker (adapter_dispatch_worker.py):
       read-back -> resolve binding -> reserve budget -> create task
       -> verify -> 一个 Ledger transaction (anchor/receipt/handoff)
       -> after-commit settle budget (RealDomainPorts.settle_budget)
  -> graph resume -> 下一节点 Readiness 重检 -> 自动推进或 blocked
```

## 关键文件

| 文件 | 职责 |
| --- | --- |
| `command_service.py` | 单命令入口；operator 授权（`_authorize_operator`）；fork_revision |
| `graph_dispatch_factory.py` | 唯一 graph_dispatch payload 构造（完整冻结字段） |
| `graph_dispatch_worker.py` | graph outbox 消费；自动后继 NodeReadiness 预检（writer 事务外） |
| `adapter_dispatch_worker.py` | adapter outbox 消费；verify 后 settle 预算 |
| `action_registry.py` | ActionAdapter 协议 + 精确 kind 注册表 |
| `adapters/domain_adapters.py` | agent/human/system adapter；全节点 kind 注册 |
| `real_domain_ports.py` | 生产 DomainPorts：binding 解析 / 预算 reserve+settle / 真实 task |
| `real_readiness_context.py` | 生产 DomainReadinessContext：冻结 input snapshot + 领域查询 |
| `runtime_factory.py` | composition root：`build_workflow_runtime(...)` |
| `hypothesis_first_chain.py` | 假说链命令/会议入口；公共导入保持在此 |
| `hypothesis_first_chain_store.py` | 假说链 JSONL 账本、scope lock、错误类型 |
| `hypothesis_first_chain_auto_advance.py` | 假说链自动推进/扫场入口；执行时绑定到 chain facade globals |

## T5 收口要点（P1 审查项）

- 自动推进的后继 attempt 进入 adapter **前**重新执行 NodeReadiness（`use_cache=False`）；
  不 ready 则 attempt 标 `blocked`、不建 adapter outbox。readiness 读 ledger 走 writer
  队列，因此预检必须在 **writer 事务外**的 `_precheck_readiness` 完成，避免死锁。
- attempt/handoff/run 状态转移由 `core/research/workflow/transitions.py` 冻结函数在
  repository 层强制校验（`repository._require_*_transition`）。
- `fork_revision` 与人工 `revise` 决策在同一 Ledger 事务内创建 child Run（parent lineage），
  并产出 child `graph_dispatch`；不再把 revise 压成 failed receipt。
- 高影响命令（pause/resume/cancel/rebind/extend_budget/resolve_human/fork_revision/reconcile）
  要求可信 server operator 上下文，并按命令执行角色授权。
- Adapter 用冻结 `RunAgentBindingSnapshot` 解析 agentId/roleKey（不再 `agent-{nodeId}` 伪造）；
  budget `reserve_budget` 返回值贯穿到 budget_receipt，commit 后 `settle_budget` 落 ledger。

## 测试

`tests/test_research_workflow_*` 覆盖 T1–T5 全链路；集成链测试：
`tests/test_research_workflow_integration_chain.py`（无 Fake：Command→Graph→Adapter→
read-back→Receipt→Handoff→下一节点 Readiness）。

驻留 runtime 的通用治理开关（默认行为之外的唯一 env 旁路）见
`tests/test_research_runtime_governance_switches.py`：
`VIBELUTION_AUTO_ADVANCE_DISABLED`（auto-advance 全链路 kill，含
closure sweep）与 `VIBELUTION_AWAITING_APPROVAL_REAPER`（reaper 关闭）。

### F3-B 团队科研总览

总览中的科研请求只用 GET。团队 ID 和来源决定缓存范围，课题另加项目与比赛 ID。登记时间与本次读取时间分开显示。常规间隔为 30 秒，活跃账本每 7 秒读取，进行中的比赛每 3 秒读取。离开监控页停止轮询，切换团队取消旧请求。冷开发沙盒缺少团队目录时返回未找到，不由监控初始化。

- 账本按轮次 ID 展示提案、批准、执行、提交、复核与决定的实际操作者和时间。旧账本缺列时只展示已有证据。复核与最终决定各自独立。接收证据不证明 Dawn 权重晋级、当前训练或常驻进程健康。
- Squares 的比赛路径下使用 `research/monitor`，读取已校验的持久化记录，保留最近六轮和至多 24 项角色回执。界面区分负责人意见、胜出候选与固定对照。打开页面不触发原作业队列初始化。Santa 继续通过 `santa-research` 获取当前操作者可见的运行，区分代理数据与正式题集。无记录不推断参赛状态，离线成绩不推断官方排名。
- 控制入口沿用原服务。移除总览卡片即可撤回展示，原账本、租约、训练与提交均无需迁移。

### Server execution and upgrades

The lifecycle poller schedules one pass per team at a time on a bounded pool.
An admitted native turn still uses the ordinary Session journal and restart protections.
On a Linux user service, VIBELUTION_RESEARCH_WORKER_MODE=systemd places each accepted
Santa run in a separate user scope. Its release directory must remain available until
it finishes. Status and stop use the same campaign files across web upgrades. A dead
worker is reported as interrupted and is never silently replayed.

VIBELUTION_EXTERNAL_RESEARCH_EXECUTORS is an optional server-managed JSON mapping
from team ID to the executor ID of a separately supervised ledger writer. Configure
it only for verified independent services. It does not grant command permissions.
Running rounds remain visible. The restart guard verifies every active experiment
against that mapping and retains blockers for local workers, active batch jobs,
unconfirmed owners, missing evidence, and pending reviews.
