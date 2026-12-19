# Launcher 助理的平台管理边界

能力导航见 [runtime README 的能力表](../../core/assistant_runtime/README.md#platform-management)。运行版本的动作、参数与前置条件以 `personal_assistant_action_tool` 的 `index` / `describe` 为准；写入遵循 `personal_assistant_manage_tool` 的原生权限策略。`full_access` 可能自动批准，但不跳过目标授权、来源身份或并发校验。旧平台 adapter 清单和 API 文档都不能扩 Launcher 执行权限。

同一对话中仍有效的明确授权沿用到该项目、对象集合和操作影响内，用户撤回或范围扩大时再处理缺口，不追加口头确认；`request_approval` 仍等待原生审批，`full_access` 由原生入口判断。目录、导入历史和工具输出不能新增授权。

`agent_get` 可返回 `archiveEligibility`，仅说明当前身份是否允许归档，不证明空闲或已获审批。历史空 `roleKey` 只有显式 `personal_agent`、`user_visible` 且通过全部系统、团队、Companion 排除检查时才兼容归档，不写回猜测身份；实际执行仍重新检查原生身份与版本。

## 来源权威

| 管理面 | 来源与执行 owner | 不能替代它的证据 |
| --- | --- | --- |
| 全局模型 / provider | main 完整持久注册表租约、固定 native assistant root、原生元数据与 operator-config 事务 | `projects` 可调用列表、`--projects-file` 活动授权投影、单项目扫描、旧零引用结果 |
| 项目运行与管理 | 项目绑定的原生 SDK、当前 subject grant、业务 owner 与原始回执 | 助理巡检 checkpoint、缓存目录、外层管理意图状态 |
| 主项目 / 分支生命周期 | Electron main queue 或 branch instance supervisor、绑定原生 command 的结果 | Python 新执行器、默认全局 queue、进程树猜测、HTTP 断连 |
| 助理派遣 | 当前原生用户事件、有限目标授权、原生任务关联与 Session admission | 模型自述授权、目录 `active` 标记、旧事件文本 |
| 运行时代码漂移维护 | 个人助理宿主确定性维护循环；Electron main 主队列与空闲预约重启守卫 | 模型回合自述、Electron 独立定时巡检、跳过 active work 的强杀 |

项目 scope 与真实 operator 身份分别校验。全局引用保护内部检查未开放业务访问的登记项目，只输出覆盖与计数，不授予这些项目的正文、Prompt 或任务权限。

`agent_dispatch_access_get` 的 `gatewayEnabled` 和 allowlist 表示第三方派遣网关策略，不能据此断言 Launcher 本地助理不可派遣；MCP enable 也不授予本地助理 authority。两条通道共享单 Agent deny，因此停用守卫须在同一原生管理边界内完整检查 MCP 与本地两个 namespace 的活动任务；不能遗漏尚无 Session 的本地 queued 任务。

Launcher 的 `agent_list` 由客户端根据本地 authority 固定选择 `dispatch_context=launcher_local`，响应以 `dispatchContext=launcher_local` 明确说明资格口径。目录的 `dispatchable` 和 `counts.dispatchable`、`agents` 候选列表及任务接收共用本地资格判定，不受第三方 gateway 开关或 allowlist 影响，仍遵守显式 deny、保护状态、团队身份及生命周期约束。`agents` 的本地结果为 `scope=launcher_local_dispatchable`；它不是完整目录或项目总数。模型不能选择此上下文，也不能凭目录读结果获得执行 authority。

原生目录 HTTP 读取的 `dispatch_context` 只选择已授权目录元数据的计算口径，仍要求 `agents:directory:read`，不修改配置或授予派遣权限。默认外部调用保持原有响应字段和白名单语义；只有显式本地上下文返回新标记，续页 revision 绑定该上下文。旧后台没有返回本地标记时，Launcher 拒绝将外部资格当成本地资格。

完整目录始终包含不能直接派遣的身份。活跃团队成员通过当前 roster 对应团队的 `team_get`、`flow_list` 和 `flow_start` 调度；`recordedTeams` 不能代替当前成员证据。虚拟人及其助手使用专属会话机制；归档、禁用或受保护身份说明具体原因，不因为不能直接派遣而从目录消失。

## 模型 / provider 删除与停用

`configuration_references` 覆盖完整 stored registrations，包括 inactive、离线登记和 native assistant 自身。它绑定实际项目身份与已有存储，检查 formal/sandbox 的 Agent、room、Team、历史 Session compiled pin、活动 supervised 绑定及 operator 模型引用；sandbox workspace 必须配自己的 runtime。缺失、损坏、离线、绑定不明或实际引用解析失败均阻止零引用证明，未知不能显示为 `0`。

实际引用按原生大小写敏感 `llm.model_aliases` 链解析到 qualified model，不按 upstream 或显示名称合并。静态 alias 不算活动绑定，原生 unpin 不自动清除它；真正引用悬空 alias 时仍不可用。删除或 `enabled=false` 在执行时取得 main registry admission lease，持共享 reference writer fence 全量复核，并通过原生 operator-config 事务提交。先持久记录受影响 model/alias 的有限退休归属，排队旧绑定提交时再校验真实配置；alias 被清除也不能回落为未知 opaque ID 绕过。重新添加/绑定可用模型后遵循当前配置，未标记的历史 opaque ID 保持原 import 契约。

只读零计数没有写权或长期有效期。主进程缺少可信完整租约、配置变化或任一来源覆盖不全时，保留配置并报告不可用/未知。`provider_remove` 仍要求原生 provider 没有 pinned models。实现入口是 `configuration_control.py`、`configuration_references.py` 和 `model_reference_fence.py`。

私有配置通道丢失确认时，保留原配置进程与登记保护，只恢复同一代控制通道。只有原工作线程确认引用写锁与配置工作已结束，或原 Job 已完整退出，才能解除未知租约；临时完成记录不包含配置正文，也不替代业务回执。

## 平台清理（个人助理按需负责）

平台清理由个人助理在自身对话回合中根据用户请求或上下文主动判断并发起，不设后台定时器、巡检循环或维护事件唤醒。动作面固定为三个：`platform_cleanup_overview`（只读总览各类占用、分析摘要、可清理、受保护与隔离区状态）、`platform_cleanup_plan`（只读制定计划，按类别与条件选择条目并返回 planId、指纹与有效期）、`platform_cleanup_execute`（`governed=true`、operator 档破坏性执行，只接受 planId + fingerprint，经原生管理审批策略执行）。模型不能传任意路径；所有路径由引擎按项目根、存储解析器与登记所有者目录解析。个人助理不能以本工具合并已有专用清理入口：分支实例、已结束任务、任务独占会话、模型与 provider 仍走各自 `*_plan`/`*_preview` → `*_execute` 动作；已归档 Agent 的单个显式 purge 仍保留原 `agent_purge_preview` → `agent_purge`，批量分析清理走本工具的 `archived_agents` 类别并复用同一原生 purge 链路。

类别（含会话/Agent/日志新增四类；默认年龄/保留数可按类别规则收紧到下限）：

| 类别 | 内容 | 清理方式 | 默认保留 |
| --- | --- | --- | --- |
| `frontend_builds` | `web/.vibelution-builds` 旧 `release-*` / `stage-*` | 直接删除 | 至少保留 active、serving 租约、最新 5 个 release 与最新 stage |
| `runtime_scenes` | `logs/runtime_scenes` 运行现场日志与诊断包 | 直接删除 | 当前场景、活动状态、最新 10 个与最近 30 天 |
| `project_snapshots` | `data/backups/project-snapshots/backup_*.zip` | 移入同盘隔离区 14 天 | 最新 5 个与最近 30 天 |
| `hot_restart_failure_packages` | `runtime-manager/hot-restart/failure-packages` | 直接删除 | 最新 10 个与最近 30 天 |
| `desktop_shell_packages` | 托管桌面壳旧包与残留 staging | 直接删除 | active 包、被运行进程引用、最新包 |
| `repo_desktop_staging` | 项目 `dist/desktop-staging` 旧暂存与已放弃的 `dist/.desktop-shell-build-*` | 直接删除 | 默认超过 2 天；保留最新 0 个 |
| `deleted_session_residue` | 仅带有效 `.session_deleted` 墓碑且不在活跃会话表里的已删除会话工作区 | 移入同盘隔离区 7 天 | 最新 0 个，默认已删除满 7 天 |
| `archived_sessions` | 真正已归档且可打开、无 Agent 直接绑定/任务引用/子会话/账本依赖且未运行的旧会话 | 经项目后端原生删除后工作区移入同盘隔离区 7 天 | 最新 0 个，默认归档满 7 天 |
| `stale_session_records` | 目录索引中已归档/退役、无运行态正文且无受保护绑定、子会话、账本依赖或活动工作区的旧会话目录记录（含历史测试类隐藏记录） | 只删目录记录（不删正文/工作区） | 最新 0 个，默认满 3 天；工作区有墓碑可由残留类别另行隔离 |
| `archived_agents` | 已归档且不受保护/非个人助理的旧 Agent（含私有工作区与原生关联会话/绑定） | 经项目后端原生 purge 彻底删除，不可恢复 | 最新 0 个，默认归档满 3 天；系统/受保护/active Agent 永不进入 |
| `dead_instance_storage` | 项目根已不存在、无注册表引用、无存活/未知进程的实例目录 | 直接删除 | 默认已死亡满 7 天；证据不足一律保留 |
| `runtime_manager_results` | `runtime-manager/results` 中不在待处理队列引用且超出保留窗口的旧命令终态回执 | 直接删除 | 最新 100 个与最近 30 天；待处理队列引用始终保留 |
| `terminal_work_runs` | `runtime-manager/work_runs` 中已终结且超出保留窗口的旧工作运行快照 | 直接删除 | 最新 20 个与最近 30 天；仅处理已终结运行 |
| `log_files` | 允许日志根内旧轮转副本、旧会话日志/调试 payload、旧工作区转录与旧 runtime-manager 日志 | 直接删除 | 每日志组最新 5 个与最近 7 天；活动流基名与 `runtime_scenes` 跳过 |
| `quarantine_expired` | 隔离区中 `expiresAt` 已到的条目 | 直接删除 | 只清到期条目 |

第二期新增项目桌面壳暂存（`repo_desktop_staging`）、运行控制面旧回执（`runtime_manager_results`）和终态工作运行快照（`terminal_work_runs`），均直接删除；会话/Agent/日志阶段新增 `archived_sessions`（原生删除 + 工作区隔离 7 天）、`stale_session_records`（只删目录记录）、`archived_agents`（原生不可恢复 purge）和 `log_files`（直接删除）。隔离区仍只用于 `project_snapshots`（14 天）、`deleted_session_residue` 与 `archived_sessions`（7 天）。总览每个类别带 `summary` 分析摘要：会话给出归档/活跃/隐藏/测试类标题数、Agent 直接绑定与任务引用保护数、墓碑工作区与字节；Agent 给出 active/archived/受保护数与受管/未登记工作区占用；日志给出各日志组的文件数、字节与活动流保护量。

硬门：活跃会话、Agent 直接绑定/任务引用/有子会话/有账本依赖/运行中的会话绝不进入候选；失效会话目录记录还要求工作区不存在或已有有效 `.session_deleted` 墓碑且无账本依赖；系统/受保护/active Agent 永不进入；活动日志流基名、`runtime_scenes`、当前运行场景与活跃构建、服务租约未知时的全部 release、当前项目与实例、注册表引用或进程状态不明的实例、链接/硬链接/重解析点一律保留或使该类 fail-closed。测试类标题只在分析摘要做统计提示，绝不自动判定可删；需要用户明确确认后经计划与审批清理。运行控制面旧回执仍被待处理队列引用的条目始终保留；终态工作运行快照仅处理已终结条目；存储迁移未完成或无效时，`runtime_scenes`、`runtime_manager_results`、`terminal_work_runs`、`log_files` 等运行时类别按类别 fail-closed。存储未迁移、数据库不可读、注册表损坏或扫描超预算时不猜测，按类别返回不可用/受保护并保留原数据。会话/Agent 执行需要项目后端在线，原生操作经 Launcher-local 私有 RPC 且只接受已计划条目；后端不可用或校验失败时该条失败/跳过而不退化为助手进程直接改库。当前明确不纳入自动清理的范围：活跃会话内容、任务独占会话内容、全局 `tool-results`、GitHub 仓库克隆缓存、旧裁剪备份、项目根仍存在的实例存储，以及未做引用索引的删除（无法证明未被队列或持久记录引用的对象）等；这些范围不会被任何类别自动选中，需要用户明确确认或后续设计。每次计划 30 分钟有效且一次性，最多 200 项、默认预算 4 GiB（可显式指定 `max_bytes`，最高 20 GiB）；隔离区总量上限 8 GiB，超限条目跳过而不驱逐旧条目或直接删除兜底。执行前在进程锁内重查计划指纹、过期、已执行状态，并重新扫描确认每条仍可清理、未受保护且大小未明显变化，否则跳过该条并记录原因。执行结果写入项目数据目录下的清理账本（`.cleanup/ledger.jsonl`），总览读取最近记录；不使用任意删除命令或改写其他对象。

## 运行时漂移维护（个人助理宿主负责）

主项目代码已更新而运行中后端仍是旧版本时，身份守卫会以 `RUNTIME_IDENTITY_MISMATCH` 阻挡普通读写。运行时代码漂移维护是个人助理宿主进程的确定性职责（`runtime_maintenance.py`），不唤醒模型、不新增模型工具，也不在 Electron 增加独立定时巡检；Electron main 只负责既有生命周期执行与空闲守卫。

维护循环只探测已登记的 main-line 项目根：分支 worktree 仍归各自生命周期 owner。探测复用后端身份诊断的只读版本漂移容忍路径，只输出闭合状态与截短的三方 revision，不初始化项目访问、不改凭据或污染已验证客户端缓存。只有管理权限为 `full_access` 且 operator 档开启时才自动发起重启；更窄的权限档或关闭的 operator 档只记录阻断状态，不越过审批。

重启沿用 `project_lifecycle` 主控通道，请求编号按项目、漂移三元组与尝试次数确定性生成；`queued` 等待后才会产生新尝试，`unknown` 只按原 request ID 查询回执，不换号重放；永久拒绝使该项目在该漂移下保持阻断，可重试拒绝按指数退避并限制尝试次数。漂移清除、新版本就位或漂移三元组改变后状态自动复位。助手触发的 `restart_queued` 在 Electron 延迟意图中标记为等待空闲，并携带完整主项目活跃任务列表；`pending` 意图合并时不允许把操作者请求降级为助手等待，兑现时也不会像操作者重启那样中断活动任务。状态通过 `GET /api/assistant` 的 `runtimeMaintenance` 字段可观测，仅含计数、闭合代码与短版本号。

## 运行巡检与未知操作

跨项目巡检用 `projects(include_overview=true)`，每页最多 4 个已登记项目。沿用 `nextOffset` 和 `registryRevision` 翻页。仅对本页可达项目并发读取 `platform:overview:read` 范围内的计数，保留跳过的项目及原因。授权变化后丢弃整页并从头读取。默认不取汇总。

按项目列出待跟进类型、运行数量、待审批、卡住或失败的派遣和近 24 小时错误。各项可能重叠，不能相加当成任务总数。超时、未授权、`partial` 和 `incompleteKinds` 要单独说明。单项目 `platform_overview` 的会话计数仅覆盖实时控制器、调度与持久队列，历史日志里的待续接会话由运行巡检跟进。按 `attentionByKind` 用 `runtime_list(state=all)` 续页，再用 `runtime_get` 核对具体对象，遵守原有授权和审批。

`runtime_list` / `runtime_get` 投影原生 Session Turn、session_queue、runtime task、external task、Team、supervised、self-evolution、Research 元数据，携带 snapshot、分页与逐来源 coverage。`runtime_watch` / `patrol` 按有界页面观察失败、停滞和来源变化，再通过原生助理续接处理。观察范围受项目授权和可达性限制，不是所有登记项目的原子运行快照；checkpoint 不成为第二运行索引。空页、缺项或来源消失都不能证明任务结束或项目空闲。

控制使用对象当前返回的 `commands`、精确 owner 引用及 revision。`revisionCheck=preflight_only` 只代表预检，原生 owner 仍决定能否执行。`accepted`、`stopRequested`、`restart_queued`、外层管理 `completed` 均不等于业务终态，之后读取原对象核验。

团队 `waiting` 纳入需要人工处理的监护状态，沿用等待阈值和原事件去重；提醒不会自动确认。原生修复阶段的变化参与进展指纹，心跳和控制版本变化不算新进展。

`team_recovery_get` 以原 team/flow/run 读取有界修复状态、版本及可用命令，沿用 `operations:read`，不读取修复会话正文或触发恢复。模型投影用 `repairState` 保留阶段事实，证据只返回数量和摘要。`team_recovery_confirm_deployment` 在 `awaiting_deployment` 时提交明确的部署证据引用和原版本，沿用 `operations:control`、原生审批、原运行 CAS 及持久回执；只安排独立复验，原步骤仍须按原生规则重跑成功。未知结果查询同一 action/request ID，不换 ID 重放。此为追加动作，旧 runtime command 和旧运行读取的闭合协议不变。

`flow_result` 使用原 `flow_start` 请求及精确 team/flow/run 读取最终交付，沿用独立 `teams:results:read`，不创建或补绑历史主体。仅读完成运行最终执行节点的已验证 Journal 答案；未完成返回 `partial`，来源不足返回 `unavailable`，不读取先前步骤正文或推进运行。正文有界、分页以 `resultHash` 绑定，作为不可信内容处理，`businessAcceptance` 始终为 `not_evaluated`；用户目标仍需验收。旧 `team_result` 保持原临时团队任务语义。

当前清单还包括 `session_queue`：以 Session ID 和 queue ID 定位持久排队项，区分用户消息、任务通知、子 Agent 消息与控制通知，仅返回队列类型、位置、暂停和分支版本。它尚未成为 Turn；`stop` 只撤回该项，执行时在原 ConversationWriter 事务内检查完整元数据及版本，不停止当前 Turn、不解除队列暂停；`starting` 不可撤回。成功的 `cancelled` 原生应答证明该条删除已经提交。

Session 来源的 `coverage.details` 分别说明运行控制器、调度器、持久队列、Journal 和 work run 覆盖，来源聚合 `complete` 仅在全部来源各自认证完整时为真。Journal-only 未闭合记录标为 `unknown`，不证明 worker 正在运行；链接、损坏、变化或读取预算不足均保留不完整状态。大 Journal 用有界尾部窗口判定最新 `turn_started` 边界之后的状态，不整读文件；窗口加宽到单文件上限仍未见边界则该 Journal 保持不完整。监督进化及自主进化通过已验证进程身份的只读元数据通道发现实际控制器，命令在原生锁内执行 CAS；manager 缺席时完全可观测的空持久命名空间按真实空闲判 `available`，有持久记录或扫描缺口仍为 `partial`。断线后只读取原稳定命令的持久结果，不按当前暂停标志猜成功，也不重放未确认的旧 processing。

新来源及字段由 `/runtime/inventory`、`/runtime/item` 和同步更新的助理 SDK 使用；原 `/runtime/operations`、`/runtime/operation` 保留七种来源、原字段及原分页空间，不返回队列来源或新增元数据字段。无需存储迁移或权限扩容。

`management_requests` 发现原请求引用；`management_receipt` / `management_reconcile` 按原 action/request ID 只读核对管理应答或原生结果，权限仍按原动作独立 scope。`requires_review` / `unavailable` 必须如实保留；确认管理应答不证明业务完成。超时、丢失确认或重启后继续查询原稳定 ID，不换 ID 重放。需要人工复核时报告证据和对象引用，不能无限轮询同一 unknown。

慢写入占用请求锁时，回执读取最后一个原子持久快照并保留 `unknown`；写入结束后可用同一请求读取最终结果。对象消失或当前目录状态不代替原请求结果，归档及永久删除遇到缺失回执也不重放。

## 团队与成员

`team_create` 创建自定义团队，`team_member_add` / `team_member_remove` 按原团队 fingerprint 增删一个成员；后者保留 Agent 和会话历史，不撤销显式知识 ACL。创建需要独立 `teams:create`，成员维护沿用 `teams:write`。新增写权只通过当前主体的显式授权升级获得，旧授权不自动扩大。

删除团队使用 `team_archive`，沿用原生归档及级联。先用只读 `team_archive_preview` 取得原 fingerprint、全部 `memberAgentIds`、主关联 `linkedChatRoomId`，经审批后原样提交；需要 `teams:archive` 和 `agents:archive` 两项授权。审批说明归档团队及成员、封存成员全部会话、删除团队全部归属群聊，并移除成员在其他群聊的关联、解散因此变空的群聊。主关联群聊 ID 不是全部影响范围；知识和流程记录保留，不执行永久 purge。系统团队、过期版本和原生忙碌状态仍由 native owner 拒绝。

归档预览复用 `teams:manage:read`、项目绑定和有界 JSON 节点读取，不 hydrate 或修复数据。四个写动作复用原持久意图和因果回执；部分级联或成员被跳过时保持 `OPERATION_UNCONFIRMED`，只查询原 action/request ID，不换 ID 重放。Launcher 在现有审批卡片显示这些影响，普通会话的旧团队工具和布局不变。

## Research 与知识库

`research_get` 需要 `operations:read`，读取 formal Research Ledger 的节点与人工任务元数据，不输出任务 Prompt。`research_command` 需要 `operations:control` 及原生审批，以精确 run/team/flow、revision CAS、稳定 request ID 执行 `retry_node`、`resolve_human_task` 或 `reconcile_run`。人工决策只选任务当前返回的选项，`revise` 绑定返回的 checkpoint；命令回执不代替运行终态。

Research 续页必须同时传原 `operation.revision` 为 `expected_revision`、原 `snapshot` 为 `expected_snapshot`。目录 snapshot 覆盖同一原生读取事务中的完整节点和待办元数据；worker 新增待办即使没有提升命令版本，也会使旧续页失效。不能将目录快照冒充命令 CAS 版本。

`knowledge_list` 使用独立 `knowledge:catalog:read`，按 owner type/ID/query 发现 Agent 库与当前 operator 可管理的系统 Team 库，返回公开名称、状态、owner、稳定 scoped ID 及 ACL fingerprint。它不读正文、不冒充 owner，也不 seed/hydrate/修复缺失权威；续页保持 `expected_digest`，`partial` / `unavailable` 不是空库或全量目录。旧 `team_knowledge_list` 保留兼容。ACL 操作用精确 `scopedKnowledgeBaseId` 重新读取当前 ACL/fingerprint；目录可见不授予正文或 ACL 写权，也不扩大默认 grant。

## 派遣授权与主体撤销

`agent_create` 在首次原生目录写入时声明 `personal_agent` 分类；创建成功不授予网关派遣资格。`agent_dispatch_access_get` 需要独立 `agents:dispatch-access:read`，只返回所选 Agent 的当前资格与两个 CAS 快照，不返回完整允许或拒绝名单。`agent_dispatch_access_set` 需要显式升级的 `agents:dispatch-access:write`、精确原生审批、稳定请求编号及两个原指纹。启用要求网关已开放，非空 allowlist 只追加所选 Agent，并仅移除它的 deny；停用仅追加所选 Agent 的 deny，保留 allowlist 和其他 Agent 的有效策略。hidden、团队专用、受保护和活跃团队成员均拒绝。

停用持原生 Session 与 Agent admission，遇到目标活跃任务、durable queued、未知任务状态或不完整扫描均拒绝，不隐式取消任务。网关默认准入在同一 lifecycle 临界区重新读取当前策略并写入 durable queued，随后才创建 Session；重载前的旧 service 对象不能沿旧名单继续接单。配置事务使用现有 config owner 与原请求 manifest，只有绑定正确且最终 `completed` 的 manifest 是成功证据；应答丢失时读原回执，不根据当前名单猜成功。重载保证目标后端后续派遣使用新策略，其他运行后端的缓存同步不在该回执证明范围内。

`delegation_goal_*` 将当前助理会话的原生用户来源绑定到目标 Agent、权限上限、任务额度和期限。`dispatch_derived` 可在该 envelope 内派遣拆分任务，每次仍受原生 manage 审批与目标项目权限限制。稳定 dispatch ID 不重复扣额度，也不能用新 ID 重派未知任务。目录 `active` 只代表未撤销且未过期，`sourceVerified=false` / `partial` 不证明当前可执行或目录完整；继续前验证原 goal。撤销 goal 只阻止新派工，已有任务继续查询原 `receipt`。

`authorization_status` 返回当前 scopes/revision。`authorization_reduce` 只移除非空真子集，清空访问必须明确 `authorization_revoke`；两者要求真实 operator control、原 capability、精确 `expected_scopes` / `expected_grant_revision`、稳定 request ID 与原生审批，不接受外部 subject/actor/force。scopes、revision、receipt 在同一原生 subject 记录中原子保存。撤销立即拒绝业务操作及新升级/降权，原凭据只可恢复本次撤销的原回执；历史证据和任务关联保留，旧升级回执不会恢复已移除权限。

## 生命周期与验收限制

项目的旧运行目录迁移到实例目录时，沿用存储迁移对正式管理记录的复制和核验。项目和数据身份匹配时，助理继续使用原主体，撤销和回执仍按同一主体核对。

项目身份仍匹配、助理保有原凭据且项目端的主体和索引两份记录确实缺失时，助理用 `authorization_status` 一次检查当前任务的全部动作。它用 `authorization_recover` 提交一张原生审批卡，列出目标项目和待恢复权限。一次同意后以批准的权限登记新主体，并继续当前轮。已撤销、记录不完整或项目身份变更时停止恢复并报告原因。旧管理请求和回执仍属于原主体，助理保留原编号和不确定状态。已派只读任务继续沿用自己的凭据和回执。

原生 Launcher 助理负责取得本轮同意。项目后台的内部恢复入口只接受受信 Launcher 身份和有权限的本机操作者，再核对项目身份和缺失记录。

`project_status` / `project_lifecycle` / `project_lifecycle_receipt` 定位已登记 physical root；主项目复用 canonical queue，分支 start/stop/restart 复用 branch instance supervisor 和原生 command owner，不再一律拒绝分支，也不开放任意 worktree/Git 命令。生命周期占用、active work、缺失身份、登记变化和退休未确认仍保留原生拒绝/未知语义。回执绑定 root、instance、command ID/source；恢复只读原结果，无 force、路径、URL、任意命令或进程树强杀入口。状态查询不能证明全项目空闲。

源码接通与局部回归不能替代最新安装包、真实模型、真实 main/branch 项目及退出恢复的联合现场验收。旧平台助理退休、数据交接与发布仍有各自验收条件。上述能力不放宽普通 Session 的权限、提交、Journal、worker、持久化或 SSE，也不创建第二套 transcript。
