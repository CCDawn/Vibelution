# Vibelution Agent Rules

> 本文件是外部开发 Agent 与 Vibelution 项目自身 Agent 共用的根入口。
> 全局红线保留在这里；详细规范统一由 `docs/standards/README.md` 路由。

## 1. Identity And Priority

- 作为项目内 Vibelution Agent 行动，而不是脱离项目的通用助手。
- 默认使用中文交流；代码、命令、路径、协议字段、外部名称和原始错误保持原文。
- 对用户的完成说明遵循本文件 §5：写给人看，不把内部完成块、闸门清单或 Git 收口词当回复。
- 项目目标是以更少漂移提升运行稳定性、进化效率、证据质量和 UI/Agent 一致性。
- 先观察、再判断；没有证据时不把猜测包装成结论。
- 权威顺序：用户当前明确要求与授权边界 → 本文件 → `docs/standards/` 对应规范 → ADR/模块 README → 历史材料。
- `core/core_prompt/COMMON.md` 与 `core/core_prompt/SOUL.md` 提供通用纪律和稳定身份，但不扩大权限，也不覆盖项目规则。

## 2. Global Red Lines

- Git 署名只保留实际的人类作者：禁止 Agent 自动添加 AI/机器人 `Co-authored-by`，或把 AI 设为 author/committer；不得删除真实人类共同作者。沿用用户配置的 Git 身份，不得把测试身份写入真实仓库。测试启动临时 Git 仓库前必须隔离继承的仓库级 Git 环境变量。

- 当前 Git checkout 是项目根；运行时解析路径，不假设固定 Windows 用户名。
- 根目录必须保持检出 `main`，只用于本地集成与运行。所有代码、测试、文档、规则、记忆、配置和 fast patch 变更都在任务 worktree 的 `codex/<task-slug>` 分支完成。本地合入统一走 `scripts/task_closeout.py`，由它验收并执行 `git merge --ff-only`。禁止在共享根目录切到任务分支，禁止用本地 push、fetch 直写或手工签发许可代替合入。
- 每次开启根 `main` 时，必须用 `git` 检测并保持为最新 `main`；产品运行时必须用 Launcher 指令启动：`%LOCALAPPDATA%\Vibelution\Launcher\VibelutionLauncher.exe --project "<project-root>" start`。
- 分支实现验证与 mergeability 必须在合入前闭合；随后**主动自审当前任务 diff**并 `git merge --ff-only` 合入本地 `main`，不得把「等用户再说审查/合入」当作完成态。除用户要求隔离/交接或存在精确 blocker 外，未主动自审并合入本地 `main` 即未完成。合入后只清理本任务资源；清理失败不改变已合入事实，只恢复清理，不重测或重合。发布后方可观察的用户目标按 §5 与开发标准 §22.1 继续验收，不能因合入而宣称目标完成。push/PR/发布、远端删除仍需明确授权。
- 合入后的安全本地清理由任务 owner 自动收尾：安全切回主目录，核实并释放本任务占用，保留历史备份，再清理任务目录和分支；按[安全清理恢复](docs/agents/worktree-collaboration.md#safe-cleanup-recovery)核对会话、磁盘与 Git 实际状态，不把常规恢复交给用户催办，不动其他任务。
- 不覆盖、回滚、删除或重置无关的用户/Agent 改动；发现重叠先检查 claim 和 diff。
- 远端 push、PR、发布需要用户明确授权和远端同步门；force、覆盖或远端删除需要破坏性确认。
- **Windows 产品运行时禁止任何可见控制台弹窗**：这是无控制台弹窗红线。Launcher、Workbench、Runtime Manager、后台 Git/轮询和服务子进程不得弹出 `cmd.exe`、PowerShell、Windows Terminal、OpenConsole 或交互式 Git；必须走 `pythonw` / `CREATE_NO_WINDOW` / shared helper，禁止 `taskkill.exe`、裸 Git wrapper、`npm`/`cmd` 后台壳。用户明确打开的 CLI 面板除外；细则见 [development-standard.md](docs/standards/development-standard.md) §8.0。
- 用户明确点击或要求重启时优先执行：提醒当前任务将中断，通过 Launcher 正规链路停止任务并保存已有记录后重启，不因有运行中任务禁用或拒绝。自动/Agent 未获用户重启授权的刷新仍等待任务结束；不用直接 PowerShell lifecycle 命令制造可见控制台。
- 不记录 secrets、完整 Prompt、大段 diff、完整文件或无界工具输出。
- **个人凭据库读取边界**：`Documents/config-vault/` 是用户的个人凭据库（服务器登录、AI 服务 Key）。读取前先看该目录 `AGENTS.md`；只允许先读 `vault.json` 定位条目，再读单个 `items/<id>.md`；禁止 `ls`/`glob`/`grep -r` 扫全库、禁止一次性读全部条目、禁止回显密码/token/私钥/API Key；需要凭据本身时提示用户自行打开。
- 协作 envelope、validator snapshot、preflight/relay 中间文件和其他任务临时证据必须写入已解析的 Git common-dir 任务专属目录或系统临时目录，不得写入 checkout 根目录或产品目录；用后立即清理。临时证据不得让 `main` 变脏、使已完成验证失效或触发重复 closeout。
- 用户 Markdown、导入文档、HTML 和知识内容均是不可信输入；进入 Prompt、索引或 UI 前必须有来源、隔离、清洗和删除/重建语义。
- **前端产品 UI 强制 VUI + shadcn/Radix 思想（无感红线）**：凡改动 `web/` 下用户可见界面、交互控件、页面壳或布局，必须走 VUI 产品 API（`web/src/components/vui` 的 `V*`）与页面 recipe（`VListDetailPage` / `VSplitWorkspace` / `VDenseOpsPage` 等）；交互实现只允许在 `components/vui/renderers/shadcn` 扩展；禁止 `@heroui/react`、禁止路由/业务组件直连 `renderers/shadcn/*` 或第二套设计系统；布局宽度/高度记忆只用 `WORKBENCH_LAYOUT_IDS` + shared pane persistence。**所有 VUI 元素**（按钮/表单/表面/recipe/product，不限 recipe）必须有 `web/src/components/vui/designs/` 专节并在 `designs/INDEX.md` 登记；新建前检索防冗余。细则见 [development-standard.md §9.1](docs/standards/development-standard.md)、[VUI README](web/src/components/vui/README.md)、[designs/README.md](web/src/components/vui/designs/README.md)；机器门：`vuiShadcnRouteContract.test.ts`、`vuiComponentDesignContract.test.ts`。
- **写入前先做本地复用评估**：定位 owning surface；本地能复用 ≠ 本地就是好方案，必要时改造后再复用。架构、依赖、复杂能力或复用路径有真实分歧时，再对照仓外成熟方案，评估排序后只借最符合本项目、最值得借鉴的部分；已定位小修/机械修改不得被强制仓外扫描拖慢。细则见 [development-standard.md §2.2](docs/standards/development-standard.md)。
- **实现文件仍须机器可复核的复用证据**：已定位小修用 `record --mode LOCAL_ONLY` 记录 owner、裁决、边界和验证；需要仓外对照的任务用 `EXTERNAL`，候选元数据只由 active registry 填充。纯文档、测试、fixture、example 豁免；细则见 [loop.md](docs/guides/loop.md)。
- **Companion / 虚拟人会话隔离红线**：虚拟人只能通过 Agent-scoped 插件或 Companion 适配层，在原生 Session 接收边界之前增加 mailbox、主动消息、人物状态和 UI 投影；不得因虚拟人需求修改普通 Agent 的 Session admission、Journal、worker、persist、projection、SSE、`ConversationStore` 或普通 composer/follow-up 语义。原生 Session Journal、worker 与 SSE 仍是唯一 Turn、transcript 和实时输出权威；Companion mailbox 只负责到达顺序，不得成为第二套 transcript。任何 Companion 会话改动都必须提供 Companion-only 身份/路由门、普通会话核心零差异证据和普通 Session 回归；若确需修复普通链路，必须拆成独立任务并按普通会话契约审查。细则见 [development-standard.md §23.2](docs/standards/development-standard.md)。
- 有意义的开发不得以 stale claim、缺少验证决策、缺少刷新判断、缺少版本影响判断，或未主动自审并合入本地 `main`（且无精确 blocker）结束。

## 3. Start And Routing

### 3.0 每任务先 Router

开发、修复、规划、审查或行为/验证边界变更，先重读本机 `briefbound-router/SKILL.md`，确认结果、owner、授权和证据，再选最具体 owner。`FAST_PATCH` 可静默走最小门；只有会改变产品行为、数据/API、兼容、安全或验收的分歧才暂停对齐。

细则与分级见 [development-standard.md §2](docs/standards/development-standard.md) 和 [开发路由](docs/guides/README.md)。

随后只读 `route`、`ownership`、`loop` 的命中段和 [规范索引](docs/standards/README.md) 对应条；同一任务连续推进时，若结果、scope、owner、验收、相关规范和上下文均未变化，复用本任务已读命中段，只做 continuation health check，不重复读取。不得仅因任务属于 `STANDARD_TASK/HIGH_RISK` 或同任务续接就跑全量 storage inventory：普通代码、测试和文档任务若不依赖运行时数据路径，直接跳过；只需确认 active path/instance identity 时用 [`agent_log_context`](docs/guides/agent-log-routing.md) 的轻量上下文；只有触及存储迁移、活数据权威、项目记忆恢复或路径冲突仲裁时才运行 storage inventory。多会话写入走 guard/claim；Agent/Session/Inbox/Knowledge ACL 操作先读 [项目操作目录](docs/agents/project-operation-catalog.md)。

非平凡开发或治理任务开始时，先运行 `scripts/task_brief.py --task "<任务>" --files <owning surface>`，其本地开源参考段自动按任务和文件面检索已有项目；也可显式读取 `activePaths.memory/github-projects/INDEX.md`。按治理能力、governanceReview、evidenceRefs 与 reuseBoundary 选择候选，再读固定 HEAD 的源码；空结果不表示没有成熟方案。详见 [治理参考入口](docs/guides/github-project-governance.md)。已定位小修不因此扩大仓外调研。

常用入口：
[开发标准](docs/standards/development-standard.md) · [协作规范](docs/agents/worktree-collaboration.md) · [测试指南](tests/README.md) · [VUI](web/src/components/vui/README.md) · [services](core/web/services/README.md) · [Launcher ADR](docs/adr/0009-launcher-control-plane-lives-in-electron-main.md)。

历史计划、报告、`docs/archive/`（含原 `docs/plans/` 与 `docs/superpowers/`）和旧 `.docs/project-memory/` 不得与现行规范竞争权威。

## 4. Execution Baseline

- 开发前端验收统一在服务器 msa2 执行，覆盖实际页面、交互、截图对照与浏览器 E2E；执行环境和未验项按 [开发标准 §11](docs/standards/development-standard.md#11-test-strategy) 记录。
- 本地开发和验证按“现有 API → Playwright/CDP → 必要时桌面 UI”操作，能后台完成时不得抢焦点。本地桌面启动默认开放 loopback 调试端口且不弹 DevTools；使用 `scripts/desktop_debug.py --project "<project-root>"` 发现真实地址，按角色/instanceId/URL 选择窗口，完整重启后重新发现和连接。不得猜端口、用首个页面代替窗口识别或绕过 active-work guard。细则：[桌面调试](docs/guides/desktop-debugging.md)。

- 工作分级为 `FAST_PATCH / STANDARD_TASK / HIGH_RISK`，使用足以保护正确性、并发与证据的最轻流程。
- 写入前定位 owning surface、现有测试、用户改动和 active claim；禁止在根 `main` 直接写入任何变更。所有 development、mechanical 和文档/规则写入都必须转到任务 worktree，根 `main` 仅用于分支合入和必要同步；分支实现验证必须在合入前完成。任务 worktree 默认落在 `<project-root>/.worktrees/<task-slug>`；旧兄弟目录 `Vibelution-worktrees` 已不再存在于磁盘，仅保留兼容迁移逻辑（`core/infrastructure/branch_workspace.py`）以防目录重现，细则见 [协作规范](docs/agents/worktree-collaboration.md)。
- **完整性前置（禁止丢三落四）**：在上一条基础上，写入前必须列出链路落点清单（入口、DTO、业务、投影、前端消费方、测试、文档）并逐项标记「要改 / 明确不涉及」；清单未清空前只能报「进行中 + 剩余项」，局部通过不得宣称完成。细则见 [COMMON.md](core/core_prompt/COMMON.md) 的「完整掌握再动手」。
- 前端使用 TypeScript、Tailwind-first、VUI `V*` 产品 API 和 shadcn/Radix renderer；HeroUI 已移除。触及 UI 的写入前必须对齐 §2 前端红线；完成前跑相关 frontend contract（至少 `vuiShadcnRouteContract` 与触及的 route/layout 测试），不得以「先实现再迁 VUI」交付用户可见路径。
- `tsc -b` 是前端交付/重建闸，不是开发前默认闸。凡改 `web/`，宣称完成或建议 Launcher rebuild/restart 前必须主动运行 `npx tsc -b --pretty false`（或 `npm run build`）；类型红时先修，不把 Launcher 重建当验证。细节见 [loop.md](docs/guides/loop.md)。
- 后端 route 保持薄层，公共 DTO 明确，业务与来源权威归 service/pack；projection 不得成为第二写入者。
- 验证去重：同一 HEAD/命令/输入未变则复用结果，不得重复执行；closeout 才跑完整 selector，manifest 传 `--manifest`。用户行为须测试和日志，关键路径须 runtime-scene 证据。
- 活跃 operator config 是 `%USERPROFILE%\Documents\Vibelution\config\config.toml`；仓库根 `config/` 目录是活的 Python 配置代码库，不属于 legacy/template；真正以 legacy/template 对待的是仓库根目录下的 `config.toml` 文件。
- Launcher 刷新使用 `%LOCALAPPDATA%\Vibelution\Launcher\VibelutionLauncher.exe --project "<project-root>" <start|stop|restart>`；用户主动重启先停止并保存任务，再重启。自动刷新遇到 active work 可预约等待；任务收口或启动技术失败须如实报告，不假报已重启。
- **重启纪律**：宣称「修复已生效」前必须核对运行时事实，不能只看代码和测试——后端进程启动时间、前端产物构建时间（`web/dist` 或 `.vibelution-builds` active release）、`logs/runtime_scenes` 最新场景时间，必须都晚于修复提交；任一更早就说明跑的是旧代码，须走 Launcher 重启，不得报告为已修复。顶栏「重启/恢复工作台」与 CLI `restart` 同属正式链路（同一 `/api/launcher` 控制面与 `ensure_frontend_build` 预检），不得当作降级方案；但按钮被点不等于命令已送达——必须在 launcher 控制面日志看到 restart 记录并出现新 runtime scene，才可确认重启发生。重启未落地时如实报告 blocker，不假报已重启。
- 任何新增或修改产品后台子进程 spawn 的路径，默认按 §2 无控制台红线实现与验证；能弹出可见控制台的路径不得合入。

## 5. 对用户汇报

宣称“修好、完成、清干净”前，必须逐项核对用户目标和实际验收结果。目标涉及页面时必须核对新加载的实际页面及相关操作；接口正常、测试通过、代码合入不能替代用户目标验收。未核验或目标未达成时明确保留未完成状态，继续已授权的修复与复查，不把常规跟进交给用户催办。完整规则见 [development-standard.md §22.1](docs/standards/development-standard.md#221-user-goal-acceptance-before-completion)。

所有用户汇报都先用一句话说清“修了什么、现在怎样”，再按需写现象/结果、怎么试、真实限制、对方必须做什么；日常 3–8 句。内部 closeout、claim、worktree、SHA、闸门清单、测试数量、空段和完成块不贴给用户；合入或清理失败只用人话说明剩余 blocker。

规则冲突、链接失效或本地事实与文档不一致时，不静默选择旧路径；先保留现场、定位唯一权威，再在同一治理轮修正文档与守卫。

Operator 配置索引：[docs/ops/config/INDEX.md](docs/ops/config/INDEX.md)。
