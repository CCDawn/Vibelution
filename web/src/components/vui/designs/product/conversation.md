# Product — conversation

## AgentMessageSidebar / AgentMessageDetail / AgentMessageCenter

跨 Agent 消息使用同一套只读记录和展示组件。消息目录、当前对话/消息中心切换、搜索、状态筛选及刷新均位于左栏；没有跨页操作顶栏或状态装饰竖线。每次发送和回复均以来源 ID 独立成行，显示发送者和接收者的真实目录头像/名字、摘要、时间和状态，相同正文不会合并；群发保留一条逻辑消息并在详情中逐人显示回执。

普通聊天沿用原会话、composer、快捷键和草稿，点击左栏消息才打开 VDialog 详情；消息中心在主区使用相同详情组件。会话目录可由左栏返回，群聊成员目录保持原行为。新数据不得更改消息选择、Chat 路由或阅读位置；显式定位回复/原消息才清除阻挡筛选并将目标滚入可见区。

复用现有 VUI、ConversationTurnAvatarContent、目录头像解析、Session Journal、kernel timeline 与 project bus API。前端仅生成读取投影，不写入 transcript、不读取其他 Agent 私有 Inbox、不制造回执。已送达只表示投递成功；已收取表示原生会话已取用；缺少真实处理证据显示待确认。通知收取结束，协作请求默认等待明确关联回复。投递失败和唤醒失败显示原始错误，不能伪装成已回复或处理中。

历史目录分批读取既有 kernel API（每批增加 30，后端上限 300），并明确说明覆盖范围和来源读取错误；请求并发最多 4，终态记录复用缓存。来源会话的只读历史用于关联自动回复，原生 Session 仍为正文权威。生产组件不包含预览演示按钮或示例身份。Tailwind 局部样式归 components/agent-messages/AgentMessages.styles.ts，页级组合使用 VListDetailPage；所有选择/切换均可键盘操作，窄屏控件至少 44px。

> 对话工作台组合层：只服务 Chat composer / 时间线。
> **禁止**在此重新实现按钮/输入；必须组合 VUI primitives。

## 正式工作台视觉约定

- Chat 保留现有单侧索引栏、顶部全局导航和共享宽度记忆；文件/变更面板继续按现有显式打开语义显示。
- 单侧索引栏与主面板外围留白使用顶栏相同的 `--shell-surface` 底色，取消索引栏渐变和内高光，使三者构成连续的窗口框架；主内容区继续使用独立的对话表面。
- 拖动分隔线在悬停、键盘聚焦及拖动时使用 1px 的正文色细线，贴合主面板对应边框的直线段；圆角段不额外画竖线。12px 隐形命中区跟随这条边框，继续复用共享拖动、键盘与宽度记忆。
- 用户批准 A 平整标题栏：44px 高的标题栏与正文共用对话表面，整体只保留外层 12px 圆角。会话标签为 28px 高、6px 四角圆角，选中使用中性浅灰底、标题 regular；未选中透明。内部标题、关闭、新建及工具按钮均去除背景图与凸起边框。浏览会话、侧栏与会话操作使用同一排 28px VIconButton；窄屏仍保留原会话列入口与横向标签滚动。
- 普通会话的导出 HTML 入口归入标题栏的会话操作菜单，继续复用 ConversationShareExportButton/Dialog 与 conversationModel 的 settled transcript；面板通过 hideExportControl 省去重复工具行。其他会话表面保留原导出入口，ConversationView 不增加导出状态或新数据权威。
- 右栏顶部为 44px shell 底色，工具与标签使用低强调控件，内容为 12px 圆角对话表面。空状态使用轻提示和带线性图标的紧凑入口列表；保留辅助对话、审查、终端、浏览器、开发者工具及桌面项目工具。普通右栏取消边界悬浮收起按钮，复用 PaneResizeHandle 与原布局宽度记忆；右栏内部悬停不显示装饰竖线，边界拖动反馈避开工具栏。
- 索引条目使用紧凑标题和辅助信息，摘要不占第三行；选中底色使用 `--vui-selection-bg`，保持平面表面与细边框，不增加内高光。搜索、归档、排序、状态与批量操作沿用真实组件。
- 对话正文和 composer 使用相同的阅读宽度；用户消息、输入区与文件交付通过已有 VUI 表面和 elevation token 表达轻微层次，助手正文不增加外层卡片。
- 主内容面把原有会话标签、正文与输入区包在同一个 12px 圆角边界内，桌面左右及底部留白 4px、窄屏 2px；外围使用不透明的 shell 底色，避免背景图在分栏间形成粗深色条。内层 ConversationView 不重复绘制边界。布局继续使用原轨道与已保存宽度。
- 宽屏右栏停靠时，共用的会话标签行与主聊天正文沿用同一左边距。左上圆角绘制在共用标签行的外角，正文在接缝处保持直角。常规标题栏位于主面板内，仍由主面板提供外角。
- 用户消息圆角明确为 12px；composer 桌面 16px、窄屏 14px，并使用轻微外影和焦点环。局部几何不能依赖当前实际为 8px 的通用 `rounded-xl` token。
- 正文以默认 14px、发言人 12px 的层级对齐批准预览，仍随现有字体偏好缩放；消息行间距桌面 28px、窄屏 20px。历史虚拟列表与实时尾部共用这个间距；虚拟列表顶部偏移与正文上内距一致（桌面 28px、719px 及以下 22px），调整视口时同步更新。正式样式与虚拟器共同持有这些几何规则，预览不能另行覆盖成一套界面。
- 材质与控件样式由真实 route/conversation style map 实现；隔离预览的 mock 内容、`.mac-preview` CSS 和窗口图标不进入正式应用。
- Windows 的最小化、最大化和关闭由 Electron `titleBarOverlay` 提供，网页保持原生 caption 区留白。
- 顶栏保留原导航、操作与原生 Windows 控件留白，浏览器使用 44px 高的浅灰平面，Electron 跟随原生 caption 的 40px 高度；普通导航为 regular、当前项为 medium。Agent 目录保留 36px 头像、62px 最小行高、多行身份信息与 medium 标题；会话条目沿用原内容。

## 会话输入区主按钮

### 功能
普通聊天与 Launcher 个人助理共用一个圆形主按钮：有文字、附件或引用时显示向上箭头；请求等待确认时显示 spinner 并禁用重复提交；执行中且草稿为空时显示停止方块；输入新草稿后恢复发送。停止、中断或达到迭代上限且原生快照允许继续时，空输入显示 Play 和「继续任务」。正常完成不显示继续，真实请求失败保留原重试入口。

### 适用范围
普通聊天与 Launcher 个人助理的共享输入区。继续资格仍不用于 Finance、Companion、只读历史或仍有排队消息的会话。

### 使用方式
使用 VIconButton，保持现有位置和 token。首次发送、运行中追加请求、停止请求由各自 pending 来源驱动；本地 optimistic running 不等于已收到排队回执，提交等待统一显示「发送中」。只有原生 queued 回执进入原队列栏；主按钮旁不再并排显示「正在排队」、队列 pill 和停止控件。停止等待具有优先级，直到原生确认终态。继续与发送沿用原 mutation、请求标识和安全核对；Shift+Enter、Escape、输入法与既有 Enter 规则保留。

### 实现落点与边界
`useChatComposerBridgeState` 与 `conversationContinuationModel` 派生显示状态，`useChatContinueTurn` 复用原 mutation；服务端在接受锁内检查 Turn、分支和日志序号，旧快照只读拒绝。没有第二套 transcript、恢复 worker 或压缩状态；保留原生历史与压缩摘要。

## 运行中引导按钮

### 功能
轮次运行且草稿非空时，主按钮与 Enter 走安全引导；附件、引用或缺少 guidance handler 时走原排队提交。执行中空草稿始终显示停止，即使已有队列。引导请求中，同一个主按钮显示 spinner 并阻止重复发送。

### 适用范围
ConversationView 的运行中引导（普通 Chat 与 Launcher 个人助理共用）；空闲输入区不出现。

### 使用方式
「排队」和「打断并引导」放入既有「＋」菜单的发送方式分组。共享输入区提供 action context，普通聊天与 Launcher 的 ChatComposerPlusMenu 消费同一组回调和禁用状态；没有重复的提交状态。打断项明示「发送草稿并结束当前轮次」，附件或引用存在时禁用打断，继续使用排队通道。无 route-owned 菜单的嵌入面复用 VDropdownMenu 显示次级项。

## 对话消息外侧头像

### 功能与适用范围
普通聊天与 Launcher 个人助理逐条显示已配置头像，包括连续同角色消息。助理头像在正文列左侧、用户头像在右侧，与各条顶部对齐；姓名与时间不因恢复头像重新增加一行。图片缺失时沿用当前身份的 fallback。

### 布局与边界
桌面使用左右各 32px 的独立头像竖栏与 12px 间距，中间正文保留 760px 上限并与输入框居中对齐；窄屏使用 28px 头像、8px 间距，防止水平溢出。轮次导航与头像栏避碰。Companion、群聊、inbox 与旧 compact 表面保留各自身份和布局；不改变消息合并、Journal 或原生 Session 权威。

## ChatSessionIndexToolbar

### 功能
会话索引栏保留一排「新建／搜索／更多／收起」。新建使用带文字的 VButton 与既有 VDropdownMenu；搜索与更多使用同款低强调 VIconButton。更多浮层组合 VPopover、VButton、VNativeInput radio 与 VCheckbox，承载查看归档、互斥排序和日期分组，不再在列表上方保留整行排序框。

### 适用范围
普通 Chat 索引栏。

### 使用方式
普通 Chat 索引栏；排序与分组仍由 route 的 SessionListPreferences 与既有存储管理。归档状态标题明确为「已归档」，返回按钮恢复会话目录；归档内不显示日期分组控件，返回后保留偏好。Ctrl+N 复用新建菜单，收起继续使用共享布局记忆。触控图标目标至少44px；不增加第二套菜单、排序状态或归档写入。

### 实现落点
`web/src/routes/chat/ChatSessionIndexToolbar.tsx` 与局部 styles；由 ChatConversationIndexRail 挂载。浮层开闭、焦点、Escape 交给既有 VUI/Radix。

## ChatSessionIndexSearch

### 功能
统一放大镜与 Ctrl+K；使用 VSessionSearchDialog 和 VTabs 区分全部、会话、Agent、团队。会话结果复用 useSessionSearchQuery 的服务端防抖、分页、错误与重试；Agent/团队结果使用已有目录数据和原导航。普通 Agent 范围排除已归档及 Companion 身份。

### 适用范围
普通 Chat 索引栏。

### 使用方式
普通 Chat 索引栏。会话范围提供原 Agent/团队过滤；隐藏过滤条件不会影响全部范围。已加载会话补充任务标题、摘要和工作区命中，并沿用删除 tombstone，避免删除后从缓存恢复结果。Agent/团队范围不发会话搜索请求；默认全部先呈现会话，输入关键词后先呈现身份命中。

全局快捷键分发通过可取消的 session-index-search 事件委托已挂载的普通 Chat 搜索；默认 Ctrl+K 和会话搜索命令 Ctrl+P 只打开这个面。其他页面继续使用原全局命令/搜索。用户改绑的命令面板键位保留全局命令语义，会话搜索改绑继续委托当前 Chat；不再用路由内硬编码 Ctrl+K 绕过用户设置。

### 实现落点与边界
`web/src/routes/chat/ChatSessionIndexSearch.tsx`；打开会话、Agent、团队委托原有 callbacks。范围与关键词只用于搜索 UI，不形成新的 session 索引、transcript 或持久化权威；不修改 Journal、worker、SSE、Companion 或权限。工作区补充只覆盖已加载会话；不宣称全文检索。

## ConversationTodoChecklist

### 功能
回合级 todo 清单：正文中默认折叠保存快照；顶栏任务入口的独立悬浮卡片默认展开，完成项勾选、运行项展示 activeForm + spinner、待办空心圈，头部带「已完成/总数」计数。回合结束后的进行中项改用暂停图标与任务内容，并给一行未完成提示（仅呈现，不阻断）。

### 适用范围
- **适用**：直连会话时间线内的 assistant 回合（活跃轮实时、历史轮只读回放），快照从 journal 回放的 turnItems 派生。
- **不适用**：陪伴模式（`companionMode` 不渲染）；agent 私信/群聊转录行；无 `todo_write` 调用的回合（不渲染空卡）。任务管理（tasks.json 持久任务）用 task_* 工具面，不在此卡。

| 场景 | 选择 |
| --- | --- |
| 正文内的活跃轮和历史轮 | 默认折叠，可手动展开只读快照 |
| 顶栏入口的悬浮卡片 | `presentation="panel"` 默认展开；运行中当前项 activeForm + spinner |
| 历史轮（turn 已有终态） | 默认折叠，可展开；只读，无交互承诺 |
| 回合结束 + 快照仍有 pending/in_progress | 头部下方一行警示文案（`todoChecklistUnfinishedWarning`） |

### 使用方式
```tsx
// 生产：ConversationView 回合渲染区（清单先于 process trail）。
// 快照派生：deriveLatestTodoChecklist(message.turnItems)，多调用取最后一个有效快照。
<ConversationTodoChecklist snapshot={snapshot} lang={lang} turnSettled={hasTerminalCanonicalTurnOutcome(message)} />
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| snapshot | 最新有效清单快照（items/completedCount/total/hasUnfinished） | 由 `conversationTodoChecklistModel.ts` 派生，组件不自取数据 |
| lang | 语言 | 文案一律走 `dictionaryChat`（todoChecklist*） |
| turnSettled | 回合是否已有终态 | 决定暂停/运行图标与警示行；不改变回合状态判定 |
| presentation | `inline`（默认）或 `panel` | 正文折叠，悬浮卡片展开；只影响初始展开状态 |

### 非职责
- 不落盘、不回写清单状态；journal 是唯一事实源，卡片只消费 turnItems。
- 不阻断或重试回合；警示行是呈现层，不是行为门。
- 不渲染 plan_update_tool / task_* 的数据（各自的计划与任务面独立）。

### 视觉与状态
- 状态图标：completed `CircleCheck`（accent-cool）、in_progress `LoaderCircle` animate-spin、pending 空心 `Circle`（弱化）。
- 进行中行用 `--fg-primary` 提高对比；完成行用 `--fg-tertiary` 弱化。
- 计数徽标 `3/6` tabular-nums；警示行用 `--accent-warm` 非模态。

### 实现落点
- 源码：`web/src/components/conversation/ConversationTodoChecklist.tsx`
- 纯派生：`web/src/components/conversation/conversationTodoChecklistModel.ts`（`deriveLatestTodoChecklist`）
- 样式：`web/src/components/conversation/ConversationTodoChecklist.styles.ts`
- 协议来源：`todo_write` 工具（`tools/todo_tools.py`）的 journaled tool-call arguments

### 反冗余
- 不新建通用 checklist primitive；本卡是 conversation product 组合，行渲染用 icon + 文本而非 VCheckbox（只读展示，无表单语义）。
- 禁止为清单另开第二数据通道（新 SSE 事件或服务端清单存储）。

## ConversationTodoProgressButton

### 功能
会话顶栏右侧的紧凑任务入口，显示任务图标和完成数，点击在入口下方打开独立悬浮卡片；不占右栏、不挤压正文。正文保留折叠快照，右栏不重复展示该清单。

### 适用范围
普通直连会话且存在有效 `todo_write` 快照时显示；无清单、外来会话占位、Companion、群聊与嵌入式面不显示。只消费 `deriveSessionTodoChecklist` 的最近有效清单投影，不新增存储或事件通道。明确空快照隐藏入口并阻止旧清单回退；明确失败调用不覆盖上一份有效清单。

### 使用方式
组合 `VButton`（ghost / compact）、`VPopover` 和 `ConversationTodoChecklist`，传入 `plan`、`lang`。入口嵌入 `ChatCenterTabStrip.taskProgressControl`，组件自管展开；`ChatCodingCenterTabs` 以会话 key 重建组件，切换会话时关闭旧卡片。复用 VPopover 的外部点击、Escape、焦点恢复与视口碰撞处理。

### 视觉与状态
卡片默认宽 344px、圆角 12px，与入口间隔 8px、右边对齐，复用 VPopover 表面与阴影；窄屏宽度不超过视口减 24px，长内容换行并限高滚动。运行中显示转动图标，完成显示勾选；已有终态但清单未完成时显示暂停图标和「待继续」，窄屏隐藏状态文字以保留任务入口。无进行中项时显示待开始。`aria-label` 包含清单名称、计数和状态；`aria-expanded` 对应独立浮层可见性。更新计数不自动展开或抢占文件/差异页签。

### 实现落点与边界
`components/conversation/ConversationTodoProgressButton.tsx`；顶栏只读展示与展开控制，不修改普通 Session admission、Journal、worker、persist、projection 或 SSE，也不介入 Companion 会话。

## ConversationProcessDisclosure 运行状态条

执行时默认展开，按事件顺序展示思考、进展和工具活动。成功结束且有独立答复时，默认收起整个过程，只在答复下保留工作记录入口。展开后按原顺序查看，答复只显示一次。保留用户手动选择、错误诊断和没有最终答复时的进度。

### 功能
活跃回合（`turnStreaming` / `turnInProgress`）且最终回答尚未开始时，flow 过程区表头常驻阶段文案、每秒更新的已用时长和本次回合去重后的工具调用次数，例如「思考中 · 18 秒 · 工具 12 次」。计时起点优先取回合的 `turnStartedAt`，其次取消息时间戳；两者都不可用时以组件首次运行渲染的本地时间为起点；已用时长只在满 1 秒后出现。停止中显示「正在停止」，不显示计时。重试沿用既有可见阈值（第 3 次起显示「第 X/Y 次重试」），前两次保持普通阶段文案。

过程区折叠时仍显示一行可更新的活动行（位于 `hidden/inert` 工作正文之外）：优先当前运行/等待工具的语义标签与参数目标摘要（路径、命令、查询、模式、URL、动作等第一个有意义值，压缩空白并截到约 60 字符，不倾倒 JSON）；否则显示实时思考正文最后一行（截到约 100 字符）；否则显示可见的重试；三者都没有时活动行不渲染，阶段只由表头状态条承载，避免重复。活动行使用 `role="status"` / `aria-live="polite"`，表头按钮不再重复播报；超长内容用 CSS truncate，完整文本保留在 title。

折叠工具组保留既有聚合与失败自动展开：运行组显示 spinner、语义工具名、目标摘要、进行中及可解析的工具已用时（随同一秒级 tick 更新，解析失败静默降级）；完成组显示代表工具名、已完成、共 N 项与可得的合计耗时；失败组保留警告标识。工作区默认不展开。已有用户展开选择、焦点返回、`hidden/inert` 与注意力展开行为不变。

### 适用范围
直连会话时间线的 `ConversationProcessDisclosure`（`presentation="flow"` 的原生过程流）与非 flow 的 disclosure 摘要；Companion 行为不变。计时只在运行中接线，settled / 最终回答开始 / 停止中不创建定时器。

### 使用方式
`conversationCodexSurface.tsx` 传入 `turnStartedAt`（优先回合记录的 `turnStartedAt`，否则 `message.timestamp`）和 `turnItems`；流式 live overlay 在消息顶层保留稳定的回合起点 `turnStartedAt`，不随每帧 `timestamp` 刷新。`ConversationActiveTurnStatusNote` 同样优先读取 `message.turnStartedAt`，再回退 `message.timestamp`。计时复用 `useNowTick`，文案复用 `conversationActiveTurnStatusPresentation` 的阶段、重试与时长 helper，纯展示派生位于 `conversationProcessActivity.ts`。验收属性：`data-codex-process-elapsed-seconds`（仅 >=1 秒出现）、`data-codex-process-tool-count`、`data-codex-process-live-activity` 与 `data-codex-process-live-activity-kind`、`data-codex-tool-summary-state`。

### 非职责与边界
只呈现既有回合/工具状态，不修改后端投影、Journal、SSE 或工具执行；不展示后台逐条阶段日志或 token 数字。不新增 VUI primitive，复用 `VButton`、现有 lucide 图标与样式模块。

## ConversationActiveTurnStatusNote

### 功能
运行中的活跃回合占位显示当前阶段、每秒更新的已用时长和本次回合可见的重试状态，例如「思考中 · 12 秒」「第 4/5 次重试 · 12 秒」；计时只在运行中接线，停止中显示「正在停止」且不显示计时。已有原生过程记录时，由 `ConversationProcessDisclosure` 承载同一提示，等待占位仅保留异常反馈。原生最终回答开始显示后，工作提示收起，过程入口显示为「处理记录」；commentary 仍属于进行中，不能作为完成条件。

过程记录默认收起，用户可以展开查看工具和思考；进度正文始终可见。原生错误及需要关注的工具记录保留展开入口。输入框不重复工作状态；停止请求由主按钮立即反馈，真正终态仍由原生 Session 判定，不通过隐藏提示伪造结束。即使正文和 Journal 水位未变，原生执行归属释放、终态回合身份和停止回执也须刷新主按钮；旧回合终态不得覆盖更新的执行回合。Companion 的 typing / stopping 语义保持不变。

流断线与正文长时间无输出仍显示可操作的轻量异常提示，与运行中的回合计时并列，不另造第二套计时。断流提示保留「重新连接」ghost 按钮，复用唯一 stream owner 的恢复路径。自动重试达到既有阈值时在阶段文案中显示「第 X/Y 次重试」；备用路由切换不叠加到主提示。

### 适用范围
- **适用**：直连会话活跃回合的状态占位（`ConversationView` 时间线内）；需要流连通性可见性的位置。
- **不适用**：陪伴模式（`companionMode` 收敛为单一 typing 提示，不渲染提示条）；群聊房间（走 `ChatGroupMessageStream` 自身的断线文案）。

| 场景 | 选择 |
| --- | --- |
| 运行中回合 + 流断开重连 | 断连提示条（`VStatusChip tone=warning`）+ 重连按钮（见下） |
| 运行中回合 + 已连接但超 90s 无 assistant delta | 停滞提示条（可停止），与断连正交叠加 |
| 自动重试（第 3 次起）/ 备用路由切换 | 重试达阈值显示「第 X/Y 次重试」；备用路由切换保持单一阶段文案，不增加主提示 |
| 陪伴模式 | 仅 typing 提示 |

### 使用方式
```tsx
// 生产：ConversationView 时间线的活跃回合占位。
// 连通性经 ActiveTurnStreamStateContext 投影（ChatSessionWorkspacePanel 提供），
// ConversationView 不感知该状态。
<ConversationActiveTurnStatusNote message={activeTurnMessage} lang={lang} statusLabel="状态" />
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| message | 活跃回合消息（turnItems/turnStartedAt/timestamp） | 提供阶段、回合计时起点（优先 turnStartedAt）、结构化重试进度与异常判定；不逐条展示后台阶段 |
| advisoriesOnly | 已有过程摘要或最终回答时仅显示异常反馈 | 无提示时不渲染空占位；不改变 Companion typing 语义 |
| lang | 语言 | 新文案一律走 `dictionaryChat`，禁止内联三目 |
| streamState（context） | `streamConnected` 三态 + 断连起点 + 最近 delta 时间 + `reconnectSessionStream` 回调 | 不是第二套状态通道，只是 `useSessionDetailStream` 状态的跨层投影 |

### 非职责
- 不判定生成是否失败（journal 是事实源，断连不取消生成）。
- 不做模态阻断或 toast。

### 视觉与状态
- 提示条用 `VStatusChip`（warning=断连/停滞），紧跟心跳行，非模态。
- 心跳行显示阶段/可见重试文案与自第 1 秒起的已用时长（起点优先 `turnStartedAt`，否则 `timestamp`；`data-active-turn-elapsed-seconds` 作验收锚点），每分钟进位；停止中不显示时长，Companion 仍只显示 typing/stopping。
- 停滞阈值 `ACTIVE_TURN_NO_DELTA_STALL_AFTER_MS = 90s`（模块常量，覆盖长工具/思考静默）。
- 重连成功提示条自动消失；断连与停滞可同时显示。
- 重连按钮：`VButton variant=ghost density=compact` + RotateCw 图标，仅断流且有 `reconnectSessionStream` 回调时渲染（陪伴/无守卫流面板无回调即无按钮）；点击后冷却 `ACTIVE_TURN_RECONNECT_ACTION_COOLDOWN_MS = 2s` 防连点。

### 实现落点
- 源码：`web/src/components/conversation/ConversationActiveTurnStatusNote.tsx`
- 纯 helper：`conversationActiveTurnStatusPresentation.ts`（`resolveActiveTurnDisconnectSeconds` / `resolveActiveTurnStallSeconds` / `shouldShowActiveTurnReconnectAction`）
- 状态投影：`web/src/components/conversation/activeTurnStreamState.ts`
- 重连动作权威：`web/src/routes/chat/useSessionDetailStream.ts`（唯一流拥有者；复用硬关 + keep-warm 重取 + 一次权威 detail 失效）

### 反冗余
- 不新增第二套断线横幅；群聊横幅与主聊天提示条各归其位。
- 禁止绕过 context 直接在 `ConversationView` 加第二份连接状态 prop。
- 禁止重连按钮旁开第二条 `/api/sessions/:id/events` 连接；手动重连必须走唯一拥有者的硬关+重取路径。

## ConversationProgressCommentary

### 功能
按时间顺序完整呈现 assistant 的用户可见进展。运行中和结束后均与最终回复复用同一 Markdown 渲染，不截断、不添加「进展」标题或独立展开开关。

### 适用范围
- **适用**：直连会话 transcript 中 `phase=commentary` 的进展单元。
- **不适用**：内部 reasoning、最终回答、群聊消息；这些沿用各自的呈现契约。

### 状态与边界
- 保留 live `status` 语义，正文随时间线流动，不创建局部限高滚动区。
- 工具活动继续保留自己的紧凑详情展开；思考开关不隐藏进展或工具结果。
- 只改变显示，不改写 transcript 原文、顺序、去重、错误或最终回答。
- 思考显式展开/折叠选择沿用会话展开存储，跨流式更新与结束态保留；无关进展更新不重置它。

### 实现落点
- 渲染：`conversationCodexTranscriptCells.tsx` 的 `renderCodexProgressCell`，通过 `ConversationView` 注入已有 Markdown renderer。
- 样式：`ConversationProcessDisclosure.styles.ts` 的 `progress` / `progressBody`。
- 宿主：`conversationCodexSurface.tsx` 与共享 flow 状态行。

## ChatToolApprovalDialog 文案密度

### 功能
审批卡只保留一处快捷键说明和明确的按钮标签；不重复显示按钮含义映射。命令预览、风险、范围及“始终允许”的实际授权范围继续可见。按钮文案与真实授权语义一一对应：shell/文件开发工具的「始终」即「本会话内此工具不再询问」（acceptForSessionTool，本会话级）；`web_fetch_tool` 等保留「始终（此 Agent）」的持久授权语义并展示实际持久范围（来源级）。

### 适用范围
- **适用**：会话 composer 上方的待审批工具卡。
- **不适用**：普通工具时间线行；审批卡不因工具名称相似而移动或关联到某一工具行。

### 状态与边界
- 卡片继续固定在 composer 附近；当前待审批 `requestId` 与 transcript 的 `toolCallId`/`operationId` 没有可靠映射，不以工具名猜测精确关联。
- 保留一次、始终授权、拒绝的操作按钮及可用快捷键提示。对 shell/文件开发工具（cli_tool、exec_command、write_stdin、apply_diff_edit_tool、apply_patch_tool、write_file_tool）额外提供一键「本会话信任开发操作」：服务端对包内工具逐个落既有工具级会话授权（当前请求按 acceptForSessionTool 终态化），不新增授权机制；仅在这些工具且服务端投影出 `acceptForSessionTool` 可用时显示。CUA、network/destructive 红线工具永远不出现该按钮；此时该工具的「始终」退回同范围较窄授权（acceptForSession）。
- 工具级「本会话此工具」独立按钮在「始终」已承载同一动作（shell/文件开发工具）时不重复展示，避免同义双按钮。
- 外部任务绑定审批（服务端投影 `externalTaskApproval`）在工作台会话审批卡中先读取绑定预览并展示完整原始参数与执行参数；预览未就绪、失败或身份不匹配时禁用全部批准档位并说明原因，拒绝保持可用。核对完成后只提供本次批准或拒绝，不显示会话级/永久授权、操作窗口委托或开发工具包；批准与拒绝携带预览 revision 走绑定决策并同步任务记录。Launcher 派遣审批在完整操作预览加载中显示「正在读取完整操作…」，不再显示「本次操作暂不能批准」。

## VComposerApprovalCard

### 功能
非模态审批卡展示待确认动作、说明、风险与范围，并在详情中保留完整冻结预览。两条编号选项只代表允许本次和拒绝；关闭等同拒绝。

### 适用范围
Launcher 助理的原生工具审批及目标派遣审批，放在 composer 上方。普通会话审批继续使用原有 banner / inline 样式及授权选项。

### 使用方式
由 `ChatToolApprovalDialog` 传入已绑定的预览和回调；视口限高内正文滚动、选项固定。禁用及处理中由调用方控制；编号 1/2 和 Y/N/Escape 仅在卡内焦点时生效，卡外按键、输入控件、修饰键和重复按键不触发决定。只挂载当前可处理的一张卡，不增加会话授权或自由文本输入。

## 运行中引导工作段

### 功能
普通会话沿用同一个 Turn，以 Journal 的引导消费回执划分显示段，依次呈现已有步骤、引导、后续步骤。每段复用既有助手消息和工作详情控件，独立折叠；只保留最后一段的流式状态与最终答案操作。

### 适用范围
原生普通会话的安全/中断引导与历史回放。Companion 投影沿用原路径；没有引导的会话保持原有显示。此显示拆分不创建新 Turn、消息事实、SSE 通道或模型历史。

### 使用方式与状态
`projectAgentMessageTimelineMessages` 先合并 item revisions，再由 `conversationGuidanceSegments` 按服务端 `guidanceConsumedSequence` 切段。等待中的引导位于当前工作之后，复用 VChip 显示「等待纳入」；drained 回执显示「已纳入」，仅表示执行循环取出该输入。缺少消费回执的终态记录仍放在当前工作之后，保留「已接收」，避免在任务停止或失败时挪动已有步骤。

稳定段身份由 turnId 与 guidanceEventId 定位，刷新和终态回放保持一致；工作项按持久化的首次创建顺序分段，后续 revision 只更新内容和状态。末段和同轮待纳入引导共处实时尾部，避免静态用户行使增长中的工作进入历史虚拟器。节点操作和 token 用量只归最终段，沿用原始后端消息/节点身份。

## ConversationFollowupQueueBar

### 功能
运行中跟进队列横条：把尚未发出的下一条指令停在输入框上方，用户可以撤回、修改、调序，或选择「立即发送」（停止当前轮并让这条排队消息下一个发出）。

### 适用范围
- **适用**：当前轮仍在运行、用户已按 Enter 入队、内容还不能进正式时间线。
- **不适用**：空闲发送、编辑最新用户消息、已经立刻引导出去的独立消息。

| 场景 | 选择 |
| --- | --- |
| 运行中排队、未发出 | `ConversationFollowupQueueBar` |
| 立刻引导后的独立用户消息 | 时间线用户气泡 +「引导」标记 |
| 编辑已发出的最新用户消息 | composer 编辑条 |

### 使用方式
```tsx
import { ConversationFollowupQueueBar } from "../../conversation/ConversationFollowupQueueBar";

<ConversationFollowupQueueBar
  items={queue}
  lang="zh"
  editLabel={t("editFollowupQueue")}
  withdrawLabel={t("withdrawFollowupQueue")}
  saveEditLabel={t("saveFollowupQueueEdit")}
  cancelEditLabel={t("cancelFollowupQueueEdit")}
  dragHandleLabel={t("dragFollowupQueue")}
  sendNowLabel={t("sendFollowupQueueNow")}
  sendNowPendingLabel={t("sendFollowupQueueNowPending")}
  turnRunning={runningGuidanceActionsEnabled}
  onUpdate={onUpdate}
  onRemove={onRemove}
  onMove={onMove}
  onSendNow={onSendNow}
/>
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| items | 未发出的排队全文 | 一条一条横条，不进时间线 |
| 改 / 撤回 / 拖动 | 只改队列 | 按钮用 `VButton`，行内编辑用 `VNativeInput`（Enter 保存、Esc 取消） |
| 拖拽手柄 | 显式 grip（`VButton`），只有手柄可拖，整行不可拖 | 聚焦手柄后上下方向键等同调序；编辑中的行与系统回执行不可拖 |
| turnRunning + onSendNow | 「立即发送」按钮（图标+文案 `VButton`），仅在当前有轮运行时出现 | 只对 `status=queued` 的用户排队显示；系统回传、暂停、失败行不可立即发送；置顶行（`sendNow`）改挂「即将发送」徽标，不再出现按钮 |
| sendNow 徽标 | 冷色 accent 描边徽标（同队列插入指示色系） | 只在 `queued` 行上显示；暂停/失败后消失 |

### 非职责
- 不调用 `/guidance`，不写正式会话。
- 不做手机端 390 预览变体。
- 不实现停止本身：立即发送只调用队列 send-now API，停止语义归会话控制面。

### 视觉与状态
- 默认横条、编辑中描边、拖动调序。
- 拖动中：源行降透明，悬停目标行显示插入位指示（向上拖在行上方、向下拖在行下方），拖拽期间冻结各行 hover 反馈。
- 立即发送中：被提升行置顶并挂「即将发送」徽标；API 失败回滚原位并提示。
- 空队列不渲染。

### 实现落点
- 源码：`web/src/components/conversation/ConversationFollowupQueueBar.tsx`
- 样式：`ConversationView.styles.ts` 的 `followupQueue*`；`ConversationFollowupQueueBar.styles.ts` 的 `followupQueueChipSendNow`

### 反冗余
- 不替代 composer 编辑条或时间线用户气泡。
- 禁止再做第二套排队条。
- 立即发送不新造停止入口：停止请求复用会话控制面现有 `request_stop`，前端不出现第二个停止按钮。

## ConversationMessageVersionSwitcher

### 功能
活跃路径消息的版本切换器：`‹ n/m ›` 紧凑三件组，在同一点（同一 fork）的兄弟版本之间切换会话 head；切换本身只提交服务端，由返回快照替换时间线。

### 适用范围
- **适用**：`ConversationView` 消息行 `metaActions`（用户消息与助手消息同一交互），消息带 `branch.siblingCount > 1`。
- **不适用**：单版本消息（不渲染）、运行中或切换中的会话（整组禁用）、分支枚举页。

| 场景 | 选择 |
| --- | --- |
| 同一点存在多个版本 | 行内版本切换器 |
| 切换后继续追问 | 服务端 head 快照，前端不做树计算 |
| 单版本消息 | 不渲染 |

### 使用方式
```tsx
// 生产：ConversationView metaActions 内联组合（不新增 primitive）
<VActionGroup ariaLabel={t("branchVersionLabel")} className={styles.turnVersionSwitcher}>
  <VButton isIconOnly icon={<ChevronLeft size={14} />} isDisabled={!previousSiblingNodeId} ... />
  <span className={styles.turnVersionLabel}>{`${siblingIndex}/${siblingCount}`}</span>
  <VButton isIconOnly icon={<ChevronRight size={14} />} isDisabled={!nextSiblingNodeId} ... />
</VActionGroup>
```

### 非职责
- 不做前端分支树、不本地裁剪后续消息。
- 不新增第二套按钮；只组合 `VButton` + `VActionGroup`。

### 视觉与状态
- 与行内 copy / edit / regenerate 共用 `turnIconButton` 密度；到达边界的方向禁用。
- 切换中（`branchVersionSwitchDisabled`）整组禁用，等服务端快照。

### 实现落点
- 源码：`web/src/components/conversation/ConversationView.tsx`（metaActions）
- 样式：`ConversationView.styles.ts` 的 `turnVersionSwitcher` / `turnVersionLabel`

### 反冗余
- 不替代消息编辑或重新生成入口；不新增独立分支列表页。

## AgentUserContentSectionView 用户消息折叠

### 功能
用户消息气泡的超长折叠（对齐 ZCode）：正文按测量高度（`scrollHeight`）超过 120px 阈值时默认折叠——内容区钳在 `max-h-[120px] overflow-hidden`，底部渐隐提示还有内容，下方一枚小 ghost 文字钮「展开」；展开后变「收起」。不持久化：每次挂载默认折叠。

### 适用范围
- **适用**：`ConversationView` 时间线内的用户消息正文（markdown children 透传），含异步媒体（图片加载撑高经 ResizeObserver 重测）。
- **不适用**：编辑态（`ConversationUserInlineEditor` 整体替换气泡，折叠不参与）；assistant 回答与群聊转录行（各自正交）。

| 场景 | 选择 |
| --- | --- |
| 测量高度 ≤ 120px | 原样渲染，无按钮无渐隐 |
| 测量高度 > 120px | 默认折叠 + 底部渐隐 +「展开」ghost 钮 |
| 用户展开 | 解除钳制与渐隐，按钮变「收起」；内容缩回阈值下时按钮与渐隐整体消失 |

### 使用方式
```tsx
// 生产：ConversationView 用户正文槽（编辑态 ternary 的另一侧，组件不自取数据）。
<AgentUserContentSectionView userContentSectionIds={...}>
  {renderResponseText(userContentText)}
</AgentUserContentSectionView>
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| userContentSectionIds | AgentMessage content section 元数据 | 透传 `data-agent-content-*`，不参与折叠 |
| children | markdown 渲染结果 | 折叠只钳可视高度，不裁剪、不改写内容 |

### 非职责
- 不持久化展开状态（无 storage、无 per-message 记忆）。
- 不改写 markdown 管线或正文；不承担编辑/重发入口。

### 视觉与状态
- 钳制在包装层（`relative max-h-[120px] overflow-hidden`）；被测子节点保持自然高度，折叠态下 ResizeObserver 仍能看到真实内容增长。
- 渐隐遮罩 `bg-gradient-to-t from-[var(--vui-control-muted)] to-transparent`（与气泡底色同令牌）+ `pointer-events-none`。
- 按钮仅实际超高时渲染：`VNativeButton` ghost 文字钮、caption 字号、`--fg-tertiary`，带 `aria-expanded`；测量只在跨越阈值时 setState，不做每帧重渲染。

### 实现落点
- 源码：`web/src/components/conversation/AgentUserContentSectionView.tsx`
- 纯策略：`web/src/components/conversation/conversationUserMessageCollapse.ts`（`USER_MESSAGE_COLLAPSE_THRESHOLD_PX` / `shouldCollapseUserMessage`）
- 样式：`web/src/components/conversation/AgentUserContentSectionView.styles.ts`（`userMessageBodyClamped` / `userMessageCollapseFade` / `userMessageCollapseToggle`）
- 文案：`dictionaryChat.expandUserMessage` / `collapseUserMessage`

### 反冗余
- 测量式（scrollHeight + ResizeObserver）而非行数预算；不复制 `ConversationMarkdownRenderer` 的 `<details>` 行预算折叠。
- 按钮复用 `VNativeButton`，禁止第二套展开钮、渐隐样式或直连 shadcn renderer。

## 时间线虚拟行

### 功能
历史消息按量到的行高绝对定位。还没量到时，间距先用 120px 估算；量到之后按正文自己的高度排开，下一条不得盖住上一条。

### 视觉与状态
- 行本身不用 `content-visibility`，也不用 120px 的 `contain-intrinsic-size`。那会把行的边框锁在估算高度，正文仍然画出来，下一条的位移就压在上一条上面。
- 代码块仍可以对屏幕外的块使用 `content-visibility`，避免测量抖动。这只作用在代码块，不作用在整行。
- 用户消息超过 120px 后的折叠是气泡内部的钳制，不代替行高。

### 实现落点
- 样式：`ConversationView.styles.ts` 的 `timelineVirtualRow`
- 估算常量：`conversationTimelineFollowState.ts` 的 `CONVERSATION_VIRTUAL_ROW_ESTIMATE_PX`

## ChatComposerPlusMenu

### 功能
桌面端 Chat composer 的统一扩展入口。从整个输入区上沿向上打开，并与输入区等宽，最大宽度受窗口安全边距约束；独立使用时回退到 320px。两端共用 Radix 锚点和单栏纵向分组菜单：每个分组带小节标题，动作行单行紧凑，能力开关行以内联勾选态直接展示；不出现二级面板或第三级菜单。打开后焦点落在首个可用项，↑/↓/Home/End 在可用项间循环，Escape 关闭。

### 适用范围
- **适用**：直连 Agent 会话与群聊房间的 composer 左下角扩展入口（群聊仅保留分组资料动作，能力开关整体禁用）。
- **不适用**：陪伴模式（无 plus menu）；斜杠指令（输入框内联建议负责）；模型/权限/上下文用量（composer 工具栏负责）。

### 信息架构
- `添加与引用`：文件附件（图片、文档）、会话引用；禁用行用 `disabledReason` 说明原因。
- `对话能力`：心智模型、运行状态注入、输入建议开关；行尾勾选标记表示 `开启`，无标记表示 `关闭`（`role="menuitemcheckbox"` + `aria-checked`）。预算与额度入口（`budget-parameters`）也在本组：传入 `budget` 控制对象即渲染动作行，点击原地向右侧展开 `ChatComposerBudgetPopover` 悬浮面板（`side="right"`），菜单本身保持打开。
- `会话与陪伴`：仅当存在直接会话绑定时出现，当前提供打开直接会话。
- `群聊与团队`：管理群聊、打开团队（团队归属可用时）。
- `引用工作区文件`、陪伴投喂/聊天/关怀只在设计预览中保留，生产数据通路未就绪前不渲染，避免给出无动作的入口。

### 使用方式
```tsx
// 注入点在 useChatConversationSurfaceModel 的 composerLeadingControl；
// budget 控制对象由 workbench 组装（query+mutation），未传即无入口。
<ChatComposerPlusMenu
  lang={lang}
  labels={{ ...t 合成的文案契约, composerBudgetEntry: t("composerBudgetEntry") }}
  budget={composerBudgetControl ?? null}
  /* …既有附件/引用/能力开关 props… */
/>
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| budget | `ChatComposerBudgetControl \| null` | 提供 `sessionId/revision/每回合工具调用额度/存取状态/onSave`；个人助理也复用此入口，独立于 `showCapabilities`；群聊与陪伴面不传 |
| capabilityDisabled | 会话级禁用 | 与能力开关同一门：无 activeSession 时禁用预算入口 |
| knowledgeReferenceState | 可选的 `loading/error/onRequest` | 知识引用按需加载；打开知识引用选择器或输入 `@` 后读取，加载及失败时不显示空列表结论，失败可重试；未传时沿用静态候选行为 |

### 边界
- 斜杠指令仍由输入框内联建议负责，不进入加号菜单。
- 模型、权限、上下文用量、发送/停止仍位于 composer 工具栏。
- 模型不支持图片时，文件入口仍允许文档；仅图片的添加与提交受能力限制，切换模型保留文档。忙碌会话的纯附件或纯引用输入按当前输入排队，不触发旧追问的快捷操作。
- 缓存状态不在加号菜单或右栏展示；上下文详情仍由独立工具栏入口承载。
- 仅定义桌面交互，不增加手机端变体。
- 复用 `VPopover`、`VButton`、`VDialog`、`VNativeInput`，不新增第二套 primitive；菜单容器只允许一个 `role="menu"`，分组用 `role="group"`。

### 实现落点
- 源码：`web/src/routes/chat/ChatComposerPlusMenu.tsx`
- 样式：`web/src/routes/chat/ChatComposerPlusMenu.styles.ts`
- 隔离预览：`web/src/design/chat-composer-plus-menu-preview.tsx`

### 反冗余
- 不重新引入悬停聚类 + 右侧二级面板或两栏等高外壳。
- 不替代 composer 工具栏或斜杠内联建议。

## ChatComposerBudgetPopover

### 功能
Composer 加号菜单「预算与额度」入口原地展开的会话级预算配置悬浮面板（`VPopover`，`side="right"` 锚定菜单行）：单个数字输入——每回合工具调用额度（1–200）。完整复用 `ConversationTurnModelControl` 的 draft+dirty+校验+显式保存范式：草稿只在会话切换或保存落地时重置；revision 刷新（含 409 冲突）不冲掉操作者草稿；输入为空即「清除/恢复默认」，保存时提交 `null`。

### 适用范围
- **适用**：直连 Agent 会话及 Launcher 个人助理的预算参数查看与修改；普通会话走 `PATCH /api/sessions/{id}/budget-parameters`，个人助理走固定身份的 Launcher bridge 和 `/api/assistant/budget-parameters` 适配层，两者复用原生会话预算权威。revision 冲突时刷新并保留草稿，供操作者核对后重试。
- **不适用**：群聊房间（能力开关整体禁用，无入口）、陪伴模式、金融面（查询在 workbench 层即关闭）；不承担模型上下文/思考强度配置（`ConversationTurnModelControl` 负责）。

### 使用方式
```tsx
// 由 ChatComposerPlusMenu 内部渲染；budget 控制对象来自
// ChatCodingRouteWorkbench 的 sessionBudgetParametersQuery/Mutation。
<ChatComposerBudgetPopover
  trigger={<VButton role="menuitem" data-plus-menu-item="true" ...>预算与额度</VButton>}
  lang={lang}
  labels={resolvedLabels}
  sessionId={budget.sessionId}
  revision={budget.revision}
  maxCallsPerTurn={budget.maxCallsPerTurn}
  loading={budget.loading}
  error={budget.error}
  pending={budget.pending}
  errorMessage={budget.errorMessage}
  onSave={budget.onSave}
/>
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| revision | 服务端乐观锁版本 | 未取到前保存禁用；409 后经失效刷新拿新值重试 |
| maxCallsPerTurn | `number \| null` | 0=关闭每回合工具额度；null=按默认策略；正数=自定义额度；空输入在保存时提交 null |
| pending / errorMessage | 保存态与错误文案 | pending 时输入、清除、取消、保存全部禁用；保存期间 composer 同步禁用 |

### 行为
- 校验域与服务端 422 对齐：maxCallsPerTurn ∈ [1,200]，非整数/越界即时报错且禁用保存；空串合法=清除。
- 「不限制工具调用次数」开关显式保存 0；关闭该开关后可直接保存恢复默认，或填写正数额度。0 不作为数字草稿残留；工具授权和迭代上限仍生效。修改用于后续回合，不打断当前工作。
- 每字段带「清除，恢复默认」按钮（RotateCcw 图标），等价于把输入清空。
- 保存成功（pending 回落且无错误）后草稿重置为服务端真值；收起面板丢弃未保存草稿（pending 时可收起但不重置）。

### 实现落点
- 源码：`web/src/routes/chat/ChatComposerBudgetPopover.tsx`（校验函数 `validateSessionBudgetField` 与限额常量一并导出供测试）
- 样式：`web/src/routes/chat/ChatComposerBudgetPopover.styles.ts`
- API：`web/src/api/chat.ts` 的 `fetchSessionBudgetParameters` / `updateSessionBudgetParameters`；类型在 `web/src/api/types/chat.ts`
- 隔离预览：`web/src/design/chat-composer-plus-menu-preview.tsx`（mock 保存，不调真实 API）

### 反冗余
- 不新建第二套数字校验或面板骨架；draft+409 语义照抄 `ConversationTurnModelControl`，不另立「自动保存」。
- 不把预算配置塞回工具栏或状态栏；入口只有加号菜单一处。


## Composer 引用候选（@ type-ahead）

### 功能
composer 正文任意位置输入 `@` 时弹出的引用候选 listbox：按 `@` 到光标的片段过滤知识库、知识条目与会话文件候选，键盘 ↑/↓ 循环、Tab/Enter 选中、Escape 关闭；每行带「引用」徽标与斜杠指令区分。

### 适用范围
- **适用**：直连 Agent 会话 composer（与 plus menu 同一数据源 `composerReferenceOptions`）。
- **不适用**：陪伴模式（无 plus menu，同步关闭）；编辑重发（不支持引用）；composition（IME）进行中一律不弹，`compositionend` 后重估。

### 行为
- 选中候选**不向正文插入任何引用语法**：与 plus menu picker 完全同路径——登记同一结构化 `SessionReferenceAttachment`（去重、单轮上限 6），仅把 `@片段` 从草稿移除，光标落在移除点（两侧粘连时补一个空格）。
- 触发规则：`@` 起词才触发（句首、空白/标点/中文标点/汉字后）；ASCII 词后（`foo@bar` 邮箱形态）与含空白片段不触发；超长片段（>64 字符）不触发。
- 复用斜杠建议的 listbox 视觉与键盘协议（`role="listbox"/option`、`aria-activedescendant`、循环导航、Escape 按 draft 值记忆关闭）。

### 实现落点
- 纯函数：`web/src/components/conversation/conversationReferenceTypeahead.ts`（token 检测/过滤/移除）
- 集成：`web/src/components/conversation/ConversationView.tsx` composer 建议区
- 数据源：`web/src/routes/chat/ChatCodingRouteWorkbench.tsx` `composerKnowledgeReferenceOptions`（与 `ChatComposerPlusMenu` 同源）

### 反冗余
- 不新增第二套引用登记通道；后端 `conversation_references.py` 只认结构化 payload，不引入文本内 @ 语法。
- 不复制斜杠建议的样式/键盘实现；listbox 行直接复用 slash suggestion 样式类。

## Composer 图片附件上传失败态与重试

### 功能
composer 图片附件的上传生命周期与失败恢复：每个 chip 携带 `uploadStatus`（pending/uploading/uploaded/failed）与 `artifactId`；提交路径 `Promise.allSettled` 逐 chip 写回，失败保留批次语义（错误行 + 草稿恢复 + 乐观消息移除），成功 chip 记住 `artifactId`，重发时复用不重传。

### 适用范围
- **适用**：直连会话 composer 的图片附件 chips、提交与重试路径。
- **不适用**：知识库/会话引用（走引用候选结构化登记）；时间线内已落库附件展示。

| 场景 | 选择 |
| --- | --- |
| 单 chip 上传失败 | 红系失败态 chip + chip 内 `RefreshCw` 重试钮 |
| 存在失败 chip 的提交 | composer 错误行追加「重试上传」ghost 钮，失败批次不静默吞掉 |
| 重试 / 重发 | 只修上传链路，绝不自动发消息；已成功 chip 复用 `artifactId` 不重传 |

### 非职责
- 不自动发送消息：重试仅补上传，发送始终是用户显式动作。
- 不承担时间线侧附件预览（走 image preview dialog）。

### 视觉与状态
- 失败 chip：`composerAttachmentChipFailed`（`--state-error` 红系 ring/wash）+ `aria-invalid`，tooltip `attachmentUploadFailedRetryHint`。
- 错误行「重试上传」：`VButton` ghost + `RefreshCw` 12px，仅存在失败 chip 时渲染；文案走 `dictionaryChat.retryUpload`。

### 实现落点
- 纯模型：`web/src/routes/chat/chatComposerSubmitModel.ts`（`ComposerImageAttachment.uploadStatus` / allSettled 逐 chip 写回 / `mergeComposerImageAttachments`）
- 集成：`web/src/components/conversation/ConversationView.tsx`（chips 失败态 + 错误行重试钮）
- 样式：`ConversationView.styles.ts` 的 `composerAttachmentChipFailed`

### 反冗余
- 不新增第二套上传通道或第二处错误行；批次失败复用既有草稿恢复路径。
- 禁止重试自动发送；禁止对已上传 chip 重复 POST。

## ChatGroupManagementDialog

### 功能
承接从右栏迁出的群聊管理动作，保留群名、调度模式、对话目的、成员、应用、重置与删除能力。

### 边界
- 由 `ChatComposerPlusMenu` 的二级菜单直接打开，不再经过第三级菜单。
- 右栏仅保留群资料与状态，只读展示不承载管理按钮。
- 团队关联群聊仍由团队页维护成员和角色。

## ChatGroupMessageStream

### 功能
群聊房间的主阅读面：把多 Agent 发言排成可扫读的连续消息流。长文截断仍露出前几行，思考/工具收成一行，轮次纪要才用一张卡片。消息列表权威是后端事件时间线的只读投影（`GET /api/chat-rooms/{id}/timeline`），扁平事件在 `useGroupRoomTimeline` 折叠回同一视图模型：`round_state(start)` 开轮、message 事件按 roundId 归簇、`round_state(finish)` 收轮出纪要、`member_change` 渲染成员加入/退出的轻量系统行（复用轮次分割线样式，不占轮次编号）。

### 适用范围
- **适用**：`/chat?room=` 群聊时间线、操作员观看的团队讨论。
- **不适用**：一对一 Agent 回答（继续 `ConversationView`）；研究画布会议纪要（继续 meeting digest）；设置列表行（继续 `vuiOpaqueRowClass`）。

| 场景 | 选择 |
| --- | --- |
| 群聊发言、内部 discuss | `ChatGroupMessageStream` |
| 思考/工具过程 | 挂在该条发言下的 disclosure，结束后收成一行 |
| 一轮结束后的结论 | 轮次末一块 digest，不包每条发言 |
| 成员加入/退出 | 时间线系统行（轻量分割线，不做成员管理操作） |
| 1:1 最终回答 | 不折叠正文 |

### 使用方式
```tsx
// 生产：ChatGroupCenterSurface 群聊时间线（投影 hook：web/src/routes/chat/useGroupRoomTimeline.ts）
// 隔离对照仍在：web/src/design/team-conversation-stream-preview.tsx
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| 消息流 | 左对齐连续文本；同说话人合并头像/名字 | 不要每条 `vuiOpaqueRowClass` |
| 长文 | `line-clamp` 约 5 行 +「展开全文」 | 禁止用 `hidden` 整段藏正文 |
| 正文富文本 | 复用 `LazyConversationMarkdownRenderer` 的列表、表格、代码、链接、图片与安全处理 | @成员只装饰散文文本；代码、链接标签（含嵌套强调）、公式保持字面值 |
| 返回入口 | 有 `returnTo` 时只保留 AppShell 的返回；直接打开团队房间时保留标题返回团队 | 群聊标签为静态标签，不提供无作用按钮 |
| 内部讨论 | 操作员时间线默认可读 | `collapsed_by_default` 不表示房间里看不见 |
| 结论 | 轮次末尾展示实际结论；纯发言计数进入「轮次结果」disclosure | 不把送达统计当作结论 |
| 并行发言进度 | 每个未落位成员各占一行 | 仅 `running` 显示“正在输入”；`settled` 显示“已完成，等待前序发言”且不提前展示正文 |
| 历史翻页 | 时间线 cursor/nextCursor/hasMore 向前补页；页预算耗尽时尾部出「加载更多记录」 | 替代旧的 `messagesTruncated` 语义，不回退 detail 全量 |

### 非职责
- 不改房间协议、SSE 通道结构、visibility 字段写入。
- 不引入 Stream Chat / Discord 组件。
- 不做左右气泡，不把群聊改成看板或节点图。

### 视觉与状态
- 组内紧、组间松；失败/待发送才保留描边。
- 头像与名字同一行（flex 横排，正文缩进对齐名字）；过程默认收起。
- 超长正文截断可展开。
- 历史轮次的发言默认可读，不再整轮隐藏；标题只保留轮次和状态，模式与用途按需查看。
- 群聊标题、当前状态和成员入口组成简洁顶栏；成员 drawer 使用真实房间成员，团队入口与群聊管理仍走原有操作。
- 议题使用 `VTextarea`；Enter 换行，Ctrl/Meta + Enter 启动一轮，输入法合成期间不发送。运行中只保留停止入口，`VConfirmDialog` 确认后才执行原有停止操作。
- 正式消息始终按 `speakerOrder` 落位；成员状态来自同一群聊 SSE 的 `speakerProgress` 投影，不另开连接、不充当第二套 transcript。transcript 权威归 timeline 只读投影：SSE `chat_room_detail` 快照只触发 cursor 增量对账（失效/重拉 timeline），不再整块覆盖消息；时间线为空的老房间回退用 detail rounds 渲染（兼容模式，旧消息绝不消失），speaker_delta/state 通道原样驱动 typing/streaming 气泡。
- 停滞只按该成员的状态更新时间与最近 delta 判断，不用整个轮次的更新时间替代成员活性。

### 实现落点
- 生产：`web/src/routes/chat/ChatGroupCenterSurface.tsx`
- 正文截断：`web/src/routes/chat/ChatGroupMessagePresentation.tsx`
- 对照预览：`web/src/design/team-conversation-stream-preview.tsx`

### 反冗余
- 不替代 `ConversationProcessDisclosure` 或 `ConversationFollowupQueueBar`。
- 禁止再做第二套群聊卡片列表。

## ConversationForkSessionDialog

### 功能
分支能力的 fork 出口：把一条消息及之前的活跃路径复制成一个新会话。确认弹窗承载范围选择（仅活跃路径 / 含沿途兄弟分支）与后果说明，确认后由路由层调用 fork API 并导航到新会话。

### 适用范围
适用：普通直连 Chat 会话时间线里任何带 `nodeId` 的已落库消息（用户消息或助手消息）。
不适用：Companion 私聊、Agent inbox、群聊 transcript、流式中的消息（入口直接隐藏）；没有 journal 节点 id 的历史消息不可分叉。

### 使用方式
弹窗由 `ConversationView` 持有（组合，不新增导出组件）；路由经 `onForkSessionFromNode(message, scope)` 接管执行与导航。

```tsx
<VConfirmDialog
  open
  title={t("forkSessionDialogTitle")}
  description={t("forkSessionDialogDescription")}
  confirmLabel={t("forkSessionConfirm")}
  onConfirm={() => onForkSessionFromNode(message, forkScope)}
>
  <VSelect
    selectedKey={forkScope}
    onSelectionChange={(key) => setForkScope(...)}
    options={[
      { id: "visible_path", label: t("forkSessionScopeVisiblePath") },
      { id: "with_branches", label: t("forkSessionScopeWithBranches") },
    ]}
  />
</VConfirmDialog>
```

| 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| 入口 | 消息 metaActions 里的 `GitFork` 图标按钮 | 与复制/重新生成同级，`turnIconButton` 样式；流式或版本切换禁用时禁用 |
| 说明文案 | `forkSessionDialogDescription` | 必须写明「原会话保持不变」 |
| 范围选择 | `VSelect` 两档 | 默认 `visible_path`；档位与后端 scope 一一对应 |
| 确认/取消 | `VConfirmDialog` footer | 请求进行中显示 `forkSessionPending` 并禁用关闭；失败弹窗保持打开，错误落到源会话 composer |

### 非职责
- 不做 fork 后的会话树可视化、不内嵌新会话预览。
- 不承担 API 调用与缓存更新（路由层职责）。
- 不引入第二套确认弹窗壳（禁手写 fixed overlay）。

### 视觉与状态
- neutral tone `VConfirmDialog`；pending 时确认键文案切换为「分叉中」并禁用取消。
- 失败静默留在弹窗内，源会话 composer 显示 `forkSessionFailed` 前缀错误。

### 实现落点
- 弹窗与入口：`web/src/components/conversation/ConversationView.tsx`（metaActions + 根部 `VConfirmDialog`）
- 路由执行：`web/src/routes/chat/ChatCodingRouteWorkbench.tsx` `handleForkSessionFromNode`
- API：`web/src/api/chat.ts` `forkSessionFromNode`

### 反冗余
- 复用 `VConfirmDialog` + `VSelect`，不新建 `V*` 导出组件。
- 危险确认走 `VConfirmDialog` danger tone；本弹窗非破坏性（源会话只读），保持 neutral。

## ConversationFileDeliveries

### 功能
一轮对话尾部的文件改动卡片。头部展示项目文件数、项目文件 `+A −D` 净行数合计和（若有）弱化的「另有 N 个工作区脚本」注记，右侧保留「撤销」和「查看变更」。默认展示前三个文件，底部「再显示 N 个文件」展开其余条目；项目文件在前，工作区脚本在后并带简短标签。文件列表限高滚动，避免大轮次倾泻；撤销仍打开整轮 Rewind 预览确认流。

### 适用范围
- **适用**：直连会话时间线中任一已完成助手轮的文件交付呈现（`ConversationView` 按消息尾部挂载）。
- **不适用**：Companion 私聊、群聊 transcript、替代 Rewind 弹窗（回退仍走 `ConversationFileRewindDialog` 预览确认流）。
- **分类权威**：后端 ledger 的 `display_path`（项目内=相对路径，项目外=绝对路径）；前端仅对 transcript-only 行用绝对路径启发式兜底（`classifyDeliveryFiles`）。

### 使用方式

```tsx
<ConversationFileDeliveries
  cells={cells}
  language={language}
  onContinue={handleContinue}
  changedFiles={changedFiles}
  sessionId={sessionId}
  turnId={turnId}
/>
```

| 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| 卡片头部 | 文件差异图标 + 「已编辑 P 个文件」/「工作区脚本 · W」 + `+A −D`（仅项目文件） + 弱化工作区注记 | `VSurface` 单一边框；项目文件计数完整时才显示汇总；行数提示及 aria-label 明确为本轮净行数变化，不宣称真实 diff 增删数 |
| 头部操作 | `VButton` ghost「撤销」 + outlined「查看变更」 | 撤销的 accessible name 为「回退本轮文件」，打开原整轮 Rewind 预览确认流；无 session/turn/changedFiles 锚点时隐藏。查看变更打开原补丁弹窗，无补丁记录时禁用 |
| 文件列表 | 同一列表内先项目文件、后工作区文件；弱化目录、主色文件名、右侧分别着色的 `+N −M` | 默认显示前三项；删除状态可见，其他状态保留无障碍文字；工作区行带简短标签，不增加说明段落。查看内容及继续修改收进 VDropdownMenu |
| 其余文件 | 底部淡色整行 `VButton`「再显示 N 个文件」/「收起文件」 | 仅超过三项时出现；`aria-expanded` 标注；收起后仍保留前三项，不持久化 |
| 文件列表容器 | `max-height` 约 360px + overflow auto | 大轮次不倾泻；长路径截断，title 保留完整路径；窄屏按钮点击高度至少 44px，头部操作移到第二行 |

### 视觉与状态
- 文件行 hover 使用 surface-row-hover；底部 chevron 随更多文件展开旋转。头部为静态摘要，不再整行触发展开。
- 无任何文件条目时整个面板 render null，与旧契约一致。
- `+A −D` 永远只合计项目文件，工作区脚本只计数不进 +/-；缺少数字时不伪造 `+0 −0`。后端 ledger 的值为净行数变化，统计来源与补丁执行记录保持独立。

### 实现落点
- 面板：`web/src/components/conversation/ConversationFileDeliveries.tsx`
- 分类与合并：`web/src/components/conversation/conversationFileDeliveryModel.ts`（`classifyDeliveryFiles` / `mergeConversationFileDeliveries`）
- 样式：`web/src/components/conversation/ConversationFileDeliveries.styles.ts`

### 反冗余
- 复用 `VSurface`/`VButton`/`VDialog`，不新建 `V*` primitive。
- 复用 `isAbsoluteFileSystemPath`（`api/desktopPlatform`）与 `sameDeliveryPath`，不另写路径判定。
- 破坏性回退不在此面板实现，统一走 `ConversationFileRewindDialog`。

## ConversationFileRewindDialog

### 功能
整轮回退弹窗：把某一轮写入的项目文件恢复到该轮开始前的状态。打开时拉取服务端逐文件预览（分类徽标 + 将执行的动作 + 当前大小），默认 strict 应用整批；服务端 409 时列出被拒文件明细并提供「仍恢复安全文件」force 次按钮；成功与幂等重放都以计数反馈。服务端是唯一安全权威，弹窗只做呈现与转发。

### 适用范围
- **适用**：直连会话时间线里带磁盘检查点（`metadata.changedFiles` 非空）的已完成助手轮，从「本轮文件」面板折叠摘要行右侧入口进入。
- **不适用**：Companion 私聊、群聊 transcript、流式中的轮次、没有 `sessionId`/`turnId` 锚点的渲染（入口直接隐藏）。

### 使用方式

```tsx
<ConversationFileRewindDialog
  open={rewindOpen}
  sessionId={sessionId}
  turnId={turnId}
  language={language}
  onOpenChange={setRewindOpen}
/>
```

| 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| 入口 | 文件卡头部右侧 `VButton` ghost「撤销」，accessible name「回退本轮文件」 | 仅 `changedFiles?.length && sessionId && turnId` 齐备时显示；打开预览，不立即应用；不触发更多文件展开 |
| 预览列表 | 逐文件行：路径 + `VChip` 分类 + 动作说明 + 当前大小 | 分类文案用人话（`external_modified` → 「写入后被其他程序修改」） |
| 说明行 | 服务端 `capabilityNote` 原文 | 有值才显示 |
| 确认/force | strict 主按钮；409 后出现 force 次按钮 | pending 时禁用关闭；结果反馈替换动作区 |
| 结果反馈 | `已恢复 N 个文件；跳过 M 个。` 或幂等重放说明 | alreadyApplied 不显示伪造计数 |

### 非职责
- 不做逐文件勾选回退（服务端只支持整轮语义 + force）。
- 不做回退后的会话刷新与缓存失效（接线层职责）。
- 不内嵌 diff 预览（面板已有「本轮补丁」弹窗）。

### 视觉与状态
- 加载：`role="status"` 预览加载文案；404 等失败给一行人话错误 + 「重试」。
- 分类徽标 tone：safe→success、checkpoint_missing→warning、external_modified→danger、其余 neutral。
- 应用中：确认/force 按钮 `isPending`，取消禁用；结果出现后仅剩「关闭」。

### 实现落点
- 弹窗：`web/src/components/conversation/ConversationFileRewindDialog.tsx`
- 入口与渲染：「本轮文件」面板 `web/src/components/conversation/ConversationFileDeliveries.tsx`
- API：`web/src/api/chat.ts` `previewSessionTurnRewind` / `applySessionTurnRewind` / `sessionRewindUnsafeFilesFromError`

### 反冗余
- 复用 `VDialog`/`VButton`/`VChip`，不新建 `V*` primitive。
- 不与 `ConversationForkSessionDialog`（分叉出口）共享状态或入口。

## ConversationRerunFileChoiceDialog

### 功能
编辑一条消息再发送、重新生成某条回答，或重试失败轮次时，如果将被换掉的已加载消息带有磁盘变更和轮次号，先问要不要把这些文件还原。三个选择：还原文件并重跑、只重跑、取消。还原调用现有整轮回退，从较新的轮次到较旧的轮次逐个 strict 应用；某一轮失败就停在弹窗里显示错误，不开始重跑。没有这类文件时不弹窗，行为和原来一样。

### 适用范围
- **适用**：当前会话已加载的消息窗口。编辑从被编辑的那条用户消息算起，重新生成从被点的那条助手回答算起，失败重试从最近一条用户消息算起，一直到窗口末尾。
- **不适用**：普通新发送、切换回答版本、从节点分叉会话。没有 `metadata.changedFiles` 或没有轮次号时不问。窗口后面还没加载的消息不另发请求，那些文件不会出现在这次名单里。

### 使用方式

```tsx
<ConversationRerunFileChoiceDialog
  open={Boolean(rerunFileChoice)}
  language={language}
  paths={rerunFileChoice?.paths ?? []}
  pending={Boolean(rerunFileChoice?.restoring)}
  error={rerunFileChoice?.error ?? ""}
  onOpenChange={(open) => {
    if (!open) dismissRerunFileChoice();
  }}
  onRestoreAndRerun={() => {
    void confirmRerunFileRestore();
  }}
  onRerunOnly={keepFilesAndRerun}
/>
```

| 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| 时机 | 重跑真正发出之前，图片上传也在选择之后 | 取消不上传、不改会话 |
| 名单 | 最多 8 条路径，其余写「另外还有 N 个」 | 路径来自 `metadata.changedFiles` |
| 还原 | 主按钮，进行中改为「正在还原文件…」并禁用三个按钮 | `force` 仍只在整轮回退弹窗里 |
| 失败 | 正文里一行错误 | 弹窗保持打开，可以改选「只重跑」或取消 |

### 非职责
- 不自动还原文件。
- 不在切换回答版本或分叉时询问。
- 不把命令改过、但没有进入 `changedFiles` 的文件算进这次名单。

### 实现落点
- 弹窗：`web/src/components/conversation/ConversationRerunFileChoiceDialog.tsx`
- 名单与选择：`web/src/routes/chat/rerunFileRestore.ts`、`web/src/routes/chat/useRerunFileChoice.ts`
- 接线：`web/src/routes/chat/useChatComposerSubmit.ts`、`web/src/routes/chat/ChatCodingRouteWorkbench.tsx`
- 还原 API：`applySessionTurnRewind`（`force: false`）

### 反冗余
- 复用 `VDialog` / `VButton` 和整轮回退 API，不新建 `V*` primitive。
- 不并入 `ConversationFileRewindDialog`。那个弹窗仍负责单轮预览、冲突和 force。

## ConversationMarkdownCodeBlock

### 功能
Settled 消息里 fenced 代码块的头部三件套（对齐 ZCode CodeBlockHeader）：左侧小写语言标签（无语言回退 `text`），右侧自动换行切换与复制按钮；复制成功后图标 Copy→Check 短暂反馈，复制失败经统一 `useVToast()` 弹出 danger 提示。头部与代码卡片视觉合为一体，超行数折叠路径共用同一头部。控件标签与「展开其余 N 行」跟随 Markdown 的 UI `language` 双语输出（默认中文）。

### 适用范围
- **适用**：`ConversationMarkdownRenderer`（settled 内容路径）渲染的 `<pre>` 代码块；折叠（`<details>`）与完整路径同构。
- **不适用**（改用 `…`）：流式 live tail（`StreamingLiveMarkdownBlocks` 轻量渲染，settled 后自然升级）；行内 code（保持 `inlineCode` 样式，无头部）；diff 块（`ConversationPatchDiff` 自带头部）。

| 场景 | 选择 |
| --- | --- |
| 普通 fenced 块 | 头部 + 代码卡片 |
| 超行数预算块 | 同一头部 + 折叠 `<details>`（展开交互不变） |
| 无语言 fence | 标签回退 `text` |

### 使用方式
```tsx
// 生产：ConversationMarkdownRenderer 的 pre 组件覆写内部构造，不直接对外使用。
<pre override → <ConversationMarkdownCodeBlock language text preClassName code truncation />
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| language | fence 语言（`language-*` 提取） | 渲染为小写；缺失回退 `text` |
| uiLanguage | 头部控件与折叠文案语言（`zh`/`en`） | 由 `ConversationMarkdownRenderer` 的 UI `language` 传入；缺省 `zh` 保持现有文案 |
| text | 代码纯文本（clipboard 源） | 与渲染内容同源，不经 DOM 取值 |
| preClassName | 宿主传入的 `responseSegmentPre` | 边框/圆角归宿主样式 map，头部只做附加 |
| truncation | 超行预算切分结果 | 为空渲染完整 `<pre>`，存在则 `visible`+`<details>` |

### 非职责
- 不持久化换行偏好（仅本块挂载期生效）；不做跨块同步。
- 不处理流式 live tail 渲染；不改动折叠预算与展开交互。
- 不承担剪贴板权限 UI；复制失败经共享 `copyTextToClipboard` 返回 `false` 后弹出统一失败 Toast（`VToastProvider`，与 turn hover copy / 选区复制失败一致）。

### 视觉与状态
- 语言标签 `text-vui-2xs` + `--fg-tertiary` 最浅文字色；头部底 `--vui-surface-row`，与 pre 共享边框拼成一张卡。
- 换行切换 `aria-pressed`，激活态 `--accent-cool`；复制反馈 Copy→Check 约 1.6s（与 turn hover copy 同语义）后自动还原。
- 中文标签「自动换行」「复制代码」「展开其余 N 行」；英文标签「Wrap lines」「Copy code」「Show N more lines」，由 `uiLanguage` 控制。
- 控件用 `VNativeButton` + 图标 14px，命中区 h-6 w-6；`data-markdown-code-block` 作测试锚点。

### 实现落点
- 源码：`web/src/components/conversation/ConversationMarkdownRenderer.tsx`（`ConversationMarkdownCodeBlock`）
- 样式：`web/src/components/conversation/ConversationMarkdownRenderer.styles.ts`（`conversationMarkdownCodeBlockStyles`）

### 反冗余
- 不新建通用 CodeBlock primitive；本块是 conversation product 组合，头部控件复用 `VNativeButton`。
- 代码卡边框/圆角复用宿主 `responseSegmentPre`，禁止第二套卡片壳或平行样式 map。

## Markdown 工作区文件链接

### 功能
Settled 会话 markdown 里的工作区文件链接升级为可操作目标：链接分类器（`conversationMarkdownLinkTargets`）把 href + 会话工作区根分成 external（http/https/mailto，行为不变）、workspace-file（可归一化为绝对路径的文件路径）、other（保持原有惰性锚点）。workspace-file 链接主点击经桌面桥 `openPath` 用系统默认程序打开；桥不可用或 shell 失败时降级为复制路径 + 行内轻提示（约 2.4s 自动消退）。右键弹「打开方式」上下文菜单（`VDropdownMenu` anchored 模式）：打开（系统默认）/ 在文件夹中显示（`showItemInFolder`）/ 复制路径；每个动作失败都落到同一条复制降级。菜单文案组件内双语（`zh ? … : …`）。

### 适用范围
- **适用**：`ConversationMarkdownRenderer`（settled 路径）渲染的 `<a>`；调用方传入 `workspaceRoot` 时激活。
- **不适用**：流式 live tail（settled 后自然升级）；无 `workspaceRoot` 的调用（全部走旧锚点行为，语义零变化）；非文件形态（`#anchor`、`?query`、无扩展名目录、纯数字尾巴如 `v1.2`、未知 scheme）一律保持 other。

### 使用方式
```tsx
// 生产：ConversationMarkdownRenderer 的 a() 覆写内部构造；调用方只需多传两个可选 prop。
<LazyConversationMarkdownRenderer content={text} workspaceRoot={sessionWorkspaceRoot} language={lang} />
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| workspaceRoot | 会话工作区根（调用方给定） | 缺省不激活任何新行为；`/` 前缀按工作区根相对解析 |
| language | 菜单/提示文案语言 | 组件内双语，文案不经 dictionaryChat |
| path | 分类器输出的规范绝对路径 | 分隔符与盘符风格随 root；percent 解码后落盘 |

### 非职责
- 不做文件预览、不读文件内容；打开/显示/复制全部委托桌面桥。
- 不改 external 链接语义（新窗口/window.open 分流归 Electron 壳）。
- 不承担剪贴板权限 UI；复制路径经共享 `copyTextToClipboard` 委托，成功才显示行内轻提示，复制失败仍保持静默降级（不弹 Toast）。

### 视觉与状态
- 链接本体复用宿主 `inlineLink` 样式，仅附加 cursor + focus-visible ring（`--accent-cool` 混合）；`title` 为完整路径。
- 降级提示行内 `role="status"`、`--fg-tertiary` 最浅文字色，自动消退不打断阅读。
- 上下文菜单直接消费 `VDropdownMenu` 自带壳，本组件只出 items 与锚点坐标。

### 实现落点
- 分类器（纯）：`web/src/components/conversation/conversationMarkdownLinkTargets.ts`
- 桥动作封装：`web/src/components/conversation/conversationMarkdownWorkspaceFileActions.ts`
- 组件：`web/src/components/conversation/conversationMarkdownWorkspaceFileLink.tsx` + `.styles.ts`
- 渲染分流：`web/src/components/conversation/ConversationMarkdownRenderer.tsx`（`a()` 覆写）

### 反冗余
- 不新建第二套文件链接/路径菜单；动作行复用 `VDropdownMenu` item，不直连 shadcn renderer。
- 分类与动作分层：分类器纯函数零副作用，桥探测只读同一 `vibelutionLauncher` 全局，禁止第二通道。

## Assistant 文件引用 chip 行

### 功能
Settled assistant 回答正文里"以纯文本/代码块形态出现的本地文件引用"升级为可点击 chip 行（ZCode AssistantPreviewCards 对齐，v1 收紧四类形态）：纯路径 fenced 块（每行都是路径才整块生效）、正文裸盘符/UNC 绝对路径、双/单引号包裹路径（相对路径按会话工作区根解析）、markdown 链接 href 仅用于去重抑制（已可点的不重复成 chip）。提取走扩展名白名单（.md/.html/.htm/.docx/.xlsx/.pptx/.pdf + png/jpg/jpeg/gif/webp/svg + mp3/wav/mp4/webm），白名单外一律不提取。chip 点击经桌面桥 `openPath` 打开；桥不可用或 shell 失败降级复制路径 + 行内轻提示；右键「打开方式」菜单（`VDropdownMenu`）与行内文件链接同语义：打开（系统默认）/ 在文件夹中显示 / 复制路径。

### 适用范围
- **适用**：settled assistant 消息正文渲染之后的一行 chip（timeline assistant_text 单元与 codex assistant_markdown 终态单元两个挂载点，共用同一个 settled 门与 `sessionWorkspacePath`）。
- **不适用**：流式进行中（`assistantTurnIsStreaming` 为真不渲染）；无白名单引用的消息；无工作区根时的相对路径引用（绝对路径引用不受影响）；用户消息/思考/工具单元。

### 使用方式
```tsx
// ConversationView 内部 helper 挂载；正文单元渲染后追加，不直接对外。
<ConversationFileReferenceChips text={item.text} workspaceRoot={sessionWorkspacePath} language={lang} />
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| text | settled assistant 最终 markdown 文本 | 提取器纯函数，含 fenced/inline code 原文 |
| workspaceRoot | 会话工作区根 | 相对引用解析根；缺省仅绝对路径出 chip |
| language | 菜单/提示文案语言 | 组件内双语，文案不经 dictionaryChat |

### 非职责
- 不做文件预览、不读文件内容；打开/显示/复制全部委托 `conversationMarkdownWorkspaceFileActions` 桌面桥封装。
- 不重复呈现 markdown 链接目标（提取器把已链接文件从 chip 行排除，正文内联链接仍是唯一可点形态）。
- 不承担 `ConversationFileDeliveries` 的职责：那是本轮工具改动文件卡（diff/回退），数据源是工具单元与 changedFiles 元数据，与正文文本引用无关。

### 视觉与状态
- 一行 `role="list"` 轻量 chip：文件族图标（FileText/Image/FileAudio/Film）+ 文件名（mono truncate）+ 扩展名徽标（uppercase 小徽标），中性 surface + subtle border，读作附件而非第二回答块。
- 降级提示行内 `role="status"`、自动消退约 2.4s，与行内链接降级同一节奏。
- 上下文菜单直接消费 `VDropdownMenu` 自带壳，本组件只出 items 与锚点坐标。

### 实现落点
- 提取器（纯）：`web/src/components/conversation/conversationFileReferences.ts`
- 组件：`web/src/components/conversation/ConversationFileReferenceChips.tsx` + `.styles.ts`
- 挂载：`web/src/components/conversation/ConversationView.tsx`（`renderAssistantFileReferenceChips` helper；timeline 文本单元 + codex 终态 markdown 单元）

### 反冗余
- 不新建第二套打开/显示/复制动作；桥动作与降级语义复用 `conversationMarkdownWorkspaceFileActions`。
- chip 壳用 `VButton`（ghost compact）+ `VDropdownMenu`，不直连 shadcn renderer，不引第二套菜单。

## Mermaid 代码块

### 功能
Settled ```mermaid fence 的显式渲染块：平时就是明文 + 语言标签 + 「渲染」按钮（流式与历史零成本）；点击后才动态 import mermaid（独立 lazy chunk）并渲染 SVG（状态机 idle → loading → ready(svg) / failed）。预算守卫：源码 >20000 字符或 >600 行永不进渲染器，直接明文 + 提示（无按钮）；渲染失败降级回明文并附一句解析错误。SVG 视口 `max-h` + 滚动，`role="img"`。

### 适用范围
- **适用**：`ConversationMarkdownRenderer`（settled 路径）里 language 为 `mermaid` 的 fenced 代码块。
- **不适用**：流式 live tail（settled 前就是普通代码块）；`mermaidish` 等非精确 language 标签；行内 code。

### 使用方式
```tsx
// 生产：ConversationMarkdownRenderer 的 pre() 覆写按 language 分流，不直接对外使用。
<pre language="mermaid" → <ConversationMarkdownMermaidBlock code preClassName language />
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| code | fence 源码 | 组件内 trim；预算按 trim 后计 |
| preClassName | 宿主 `responseSegmentPre` | 明文态边框/圆角归宿主，头部只做附加 |
| language | 提示文案语言 | 组件内双语 |

### 非职责
- 不自动渲染（不跟随流式/可见性）；点击是唯一渲染入口。
- 不持久化渲染状态；重挂载回到 idle。
- 不做 SVG 的二次缩放控件或导出。

### 视觉与状态
- 头部复用 `conversationMarkdownCodeBlockStyles` 的 header/language/actions/button，语言标签固定 `mermaid`，读作同一卡片家族。
- loading/failed 是 header 与明文之间的一条状态行（spinner + 文案 / 失败原因截断 200 字符），`role="status"`。
- ready 态 `markdownMermaidCanvas`：`max-h-[420px] overflow-auto`，SVG 居中限宽；`data-mermaid-state` 作测试锚点。

### 实现落点
- 预算 + 懒加载器（纯）：`web/src/components/conversation/conversationMarkdownMermaid.ts`
- 组件：`web/src/components/conversation/conversationMarkdownMermaidBlock.tsx` + `.styles.ts`
- 分流：`web/src/components/conversation/ConversationMarkdownRenderer.tsx`（`pre()` 覆写）

### 反冗余
- mermaid 只经 `loadMermaidRenderer` 单例入口初始化（startOnLoad=false、securityLevel=strict），禁止第二处 import。
- 头部样式复用代码块既有切片，禁止第二套头部样式 map。

## 轮次导航 rail 悬停预览

### 功能
时间线 minimap rail（每轮一枚圆点）的悬停预览：带预览的轮次点外包 `VHoverCard`（width 默认、`side="left"`，rail 贴右缘向左展开），内容纵向堆叠两段纯文本预览——用户提问两行截断（line-clamp-2）在上、助手回答三行截断（line-clamp-3）在下。预览由 ConversationView 以 `previewTextByRowKey` 喂入 `buildConversationTurnNavDirectory`，经 `userPreviewText`/`assistantPreviewText` 到点；与既有 label 同源提取，但剥掉 markdown（围栏代码、图片、链接、强调、标题/引用标记），卡片里不出现原始标记。原生 `title` 提示被该卡替换；无预览的轮次保持裸点，不包空卡。

### 适用范围
- **适用**：`ConversationTurnNavigator` 内达到 6 轮门后渲染的每个轮次点；仅当该轮至少有一段预览。
- **不适用**：压缩/模型切换/分叉分隔行（无导航点）；空预览轮次（不渲染空 HoverCard）；触屏无悬停（点按仍直接跳转，卡片是增强不是门）。

### 使用方式
```tsx
// 生产：ConversationTurnNavigator 的 entries.map 内。
<VHoverCard key={entry.turnIndex} side="left" content={...}>
  <VButton contentLayout="plain" aria-label={entry.label} aria-current={...}>…</VButton>
</VHoverCard>
```

### 非职责
- 不改导航跳转语义；卡片纯只读预览，无按钮无操作。
- 不做第二套 tooltip；原生 title 移除，aria-label 保留供读屏。
- 懒挂载由 VHoverCard 内建（指针意图 + openDelay 才挂 Radix 树），rail 百级点不预热 overlay。

### 视觉与状态
- 卡壳（边框/内边距/宽度/阴影）归 shadcn renderer；本组件只带 `turnNavigatorHoverBody/User/Assistant` 三片：纵向 `gap-1.5` 堆叠，`--fg-secondary`（提问）/`--fg-tertiary`（回答）、`text-vui-xs`、line-clamp 截断。
- 截断是纯 CSS（line-clamp），预览文本自身已在 ConversationView 侧按 200/300 字符上限收敛。

### 实现落点
- 源码：`web/src/components/conversation/ConversationTurnNavigator.tsx`
- 样式：`web/src/components/conversation/ConversationTurnNavigator.styles.ts`（`turnNavigatorHover*`）
- 预览派生：`web/src/components/conversation/ConversationView.tsx`（`turnNavPlainPreviewText` → `previewTextByRowKey`）
- 纯逻辑：`web/src/components/conversation/conversationTurnNavigation.ts`（`previewTextByRowKey` 选项与 `userPreviewText`/`assistantPreviewText` 字段）

### 反冗余
- 复用 `VHoverCard` 与 turn-nav 既有预览管线，不新建第二套 tooltip/预览提取。
- 预览与 label 同源（`turnNavPreviewText`），只多一层剥 markdown；禁止在导航器内再取一次消息文本。

## 时间线信封分隔线

### 功能
对齐 ZCode 轮次信封的三类轻量分隔行，共用同一结构：两侧细发线（hairline）夹一枚 13px 小图标与一句短标签，占位一行、不打断扫读：
- **上下文压缩检查点**：assistant 角色的 `context_compression_marker`（metadata 投影或 status turn item 的 `diagnosticSummary` 两种载体都识别）。按结果分三态——applied 渲染为安静的小 chip「上下文已压缩」；skipped_low_savings 完全隐藏（只留零高度隐藏占位，不留空白行/空头像行）；failed_preserved 保留 warning 色调与「压缩失败 · 已保留原上下文」。不再是横跨整行的发线分隔条。**永不渲染 token 节省数字**——那是簿记，不是转写。
- **混合回合**：同一 turn 合并压缩状态与回答、思考或工具时，chip 与其余内容并存；仅从本地显示视图移除已经由 chip 承载的压缩 status，不改写原消息。只有纯检查点且回合已结束时才单独显示 chip（skipped 为隐藏占位）；仍在运行时保留正常等待状态。残留的 marker metadata 也不得遮住回答。
- **模型切换**：由 `buildConversationModelSwitchBoundaries` 纯派生，挂在开轮 user 行顶部。首个带模型的轮次给 initial「使用 <模型>」，后续换模型给 switch「从 <A> 切换到 <B>」；模型名查 config workspace 的 `modelOptions`，查不到回退原始 modelId；同模型连续轮次不渲染。
- **分叉来源标记**：`isForkedSessionMarkerMessage` 的休眠钩子——后端目前只在 SESSION 级记 `forkedFrom`，从不投影每条消息的标记；一旦投影，消息行顶部出现「已从其他会话分叉」，消息本体照常渲染。

### 适用范围
- **适用**：直连会话时间线（含 codex native transcript 投影），与 cliAgentLifecycle 行同一拦截位（turn 渲染入口最前端）。
- **不适用**：陪伴模式不豁免（压缩/分叉属时间线 chrome，与 lifecycle 行一致照常渲染）；分隔行不承载任何交互，不可点击、不可展开。

### 使用方式
```tsx
// 生产：ConversationView renderTurn 入口（lifecycle 行之后、agentMessage 之前）。
// 压缩：conversationCompressionDividerTone(message) → applied | skipped_low_savings | failed_preserved
<article data-conversation-compression-divider={tone}>
  <span chip><ChevronsDownUp /><span label={t("compressionDividerApplied")} /></span>
</article>
// skipped_low_savings 仅渲染零高度 hidden 占位，不渲染可见行
<span hidden data-conversation-compression-divider="skipped_low_savings" />
// 模型切换：timelineModelSwitchBoundaries.get(userMessage.id) → initial | switch
<div data-conversation-model-switch-divider={kind}>…<Sparkles|ArrowLeftRight />…</div>
// 分叉：isForkedSessionMarkerMessage(message)
<div data-conversation-fork-marker-divider="true">…<GitFork />…</div>
```

### 非职责
- 不改写 journal、不算模型路由；边界只从已落库消息的 `metadata.llmUsage.llmModelId` 派生。
- 不显示 token 数字、不显示模型推理强度；只隐藏压缩检查点 status 的后端文本（含节省 token 数），标签只走 `dictionaryChat`，同回合的其余内容照常显示。
- 不做第二套压缩状态卡；上下文用量详情仍由 composer 上下文入口承载。

### 视觉与状态
- 压缩检查点使用 `compressionChipRow` / `compressionChip`：行宽仍走 `mx-auto w-full max-w-[760px]`（`transcriptMeasure`）对齐正文列，但内容只是低对比圆角小 chip（小图标 + 短文案），**不再绘制整行发线**。
- 三态：applied 使用安静的低对比 chip；skipped_low_savings 渲染零高度 `hidden` 占位（无可见行、无空头像/空正文行）；failed_preserved 挂 warning 软态，chip 边框/图标/文字转为 `--state-warning`。
- 模型切换/分叉标记继续使用 `turnDividerRow` 发线样式，不区分 tone；时间戳不渲染（行语义是「边界」不是「事件」）。

### 实现落点
- 源码：`web/src/components/conversation/conversationSpecialRows.tsx`（`conversationCompressionDividerTone` / `conversationCompressionTurnBody` 与分隔节点）、`conversationTimelineRows.tsx`（分隔线与正常回合的并存）
- 纯派生：`web/src/components/conversation/conversationModelSwitch.ts`（`buildConversationModelSwitchBoundaries`）
- 判定：`web/src/components/conversation/conversationMessagePredicates.ts`（`isContextCompressionMarkerMessage` / `isForkedSessionMarkerMessage`）
- 样式：`web/src/components/conversation/ConversationView.styles.ts`（压缩检查点 `compressionChip*`；模型/分叉分隔行 `turnDivider*`）
- 文案：`dictionaryChat.compressionDivider*` / `modelSwitch*Label` / `forkedSessionMarkerLabel`

### 反冗余
- 三类分隔行共用一套样式切片，禁止每种各开一份样式。
- 模型标签只读 config workspace 缓存（`queryKeys.configWorkspace()` 共享键），不为时间线单开配置请求通道。
- 压缩检查点不回退到旧「CircleDot 状态格」；状态格保留给真正的运行状态。

## 思考耗时

### 功能
思考单元（codex transcript reasoning 与 agent timeline thought 两处）标题旁的耗时标注，ZCode 语义、纯客户端计时：单元**首次 live 渲染**时记起点；仅当「展开且 live」时每秒跳一次（`思考中 · 8s`）；单元落定冻结为「已思考 · 持续了 8 秒」，不足 1 秒显示「已思考 · 持续了几秒」。历史加载即已落定的单元**不显示时长**——没有服务端时间戳，不编造。

### 适用范围
- **适用**：`renderCodexThoughtScrollCell` 与 `renderThoughtTimelineItem` 两处思考单元标题行。
- **不适用**：进展（progress）单元、工具单元、mental 快照；折叠且从未展开过的 live 单元不渲染标注（起点照记）。

### 使用方式
```tsx
// 生产：思考单元标题行内、标题之后、滚动摘要之前。
<ThoughtDurationLabel
  live={isLive}
  expanded={expanded}
  lastedSecondsTemplate={t("thoughtDurationLastedSeconds")}
  lastedMomentsLabel={t("thoughtDurationLastedMoments")}
/>
```

### 非职责
- 不改思考内容的展开/收起协议；耗时只是标题后的只读标注。
- 不取服务端时间；跨重挂载（整轮落定把行移回虚拟化宿主）不追溯——重挂载后按「历史单元」对待，宁缺勿编。
- 不做分钟换算：秒级读数与 ZCode 对齐，分钟级思考由「已工作 N 分钟」turn work header 承载。

### 视觉与状态
- `thoughtDuration` 样式：`--fg-tertiary`、tabular-nums、带 `·` 分隔；live 读数 `<N>s`，落定走 `thoughtDurationLastedSeconds` / `thoughtDurationLastedMoments` 模板。
- 计时用自续 `setTimeout` 链（禁 `setInterval`，避免打字机缓冲契约误伤），1s 间隔；仅在「展开且 live」时调度。
- `data-thought-duration="live|settled"` 作测试锚点。

### 实现落点
- 源码：`web/src/components/conversation/ConversationView.tsx`（`ThoughtDurationLabel`）
- 样式：`ConversationView.styles.ts` 的 `thoughtDuration`
- 文案：`dictionaryChat.thoughtDurationLastedSeconds` / `thoughtDurationLastedMoments`

### 反冗余
- 两处思考单元共用同一组件与字典键，禁止各写一份计时。
- 不新增第二套「已工作」时长展示；turn 级时长仍归 `ConversationTurnWorkHeader`。

## 流式行内渲染统一（live tail 与 settled 同源）

### 功能
live 尾部段落（流式未落定的最后一段文本）经 `renderConversationInlineMarkdown` 渲染行内富文本：code pill、链接、加粗与 settled 落定管线同一套 classNames 与同一条 inline 管线，流式↔落定切换无「换皮」跳变。该函数原为孤儿模块，本次转正为 live/settled 共用的行内渲染入口。

### 适用范围
- **适用**：`StreamingLiveMarkdownBlocks` 的 live 尾部段落；settled 管线同源的行内 classNames map。
- **不适用**：fenced 代码块头部（`ConversationMarkdownCodeBlock`）；diff 块（`ConversationPatchDiff`）；整段 markdown 的块级解析（各自管线）。

### 非职责
- 不做块级切分与流式缓冲策略；只统一行内片段渲染。
- 不引入第二套流式样式 map；classNames 与落定管线同源，禁止 live 专属配色。

### 实现落点
- 行内渲染入口：`web/src/components/conversation/conversationInlineMarkdown.tsx`（`renderConversationInlineMarkdown`，原孤儿模块转正）
- live 消费方：`web/src/components/conversation/StreamingLiveMarkdownBlocks.tsx`
- settled 管线：`web/src/components/conversation/ConversationMarkdownRenderer.tsx`（classNames 同源）

### 反冗余
- 禁止为 live tail 另开第二套行内渲染或样式 map；新增行内语法只在 `conversationInlineMarkdown` 一处扩展。

## LauncherAssistantModelControl

Launcher 个人助理的模型入口：按钮复用 `ConversationModelControlTrigger`，上方浮层使用统一 overlay 圆角、token 表面与阴影，并固定宽度 `min(340px, calc(100vw - 16px))`。浮层整体 `p-0` 且不滚动：搜索头部固定，候选列表内部最多滚动 340px，页脚固定。候选菜单本体唯一复用共享 `ConversationModelCandidateList` 的 `appearance="compact"`，不复制第二套列表实现。

### 功能

- Launcher 对话继续完整复用 `ConversationView` 的消息渲染、Codex 输入框、附件预览及发送／停止／继续按钮；嵌入页面沿用标准对话密度，外壳和左栏不重画。
- 模型入口位于输入框内部右下角、上下文用量环左侧，复用共享 `ConversationModelControlTrigger` 的浅色圆角胶囊。按钮显示可读模型名，长名截断并保留完整 title；浮层展开时箭头旋转。模型暴露思考强度档位时，按钮在模型名后显示当前档位短标签。
- 面板只列出已启用的服务商。当前绑定模型所在服务商分组置顶并默认展开，其余分组折叠；搜索时由共享列表自动展开匹配分组。服务商头部显示稳定 token 色的单字徽标（取首个拉丁字母大写，否则取首字符）、服务商名、模型数量与折叠箭头，不显示健康状态点。
- 当前绑定模型的服务商被停用时，只保留一条不可切换的当前模型行并写明原因，隐藏其它停用服务商与模型；当前模型不在目录中时保留诚实的「当前模型」行。
- 搜索框固定在顶部，左侧为 Search 图标，占位文案「搜索模型或服务商」，保留 `aria-label="搜索模型"`；有输入时显示清除按钮，清除后回焦搜索框。
- 「最近使用」是静态小标题分组，不可折叠且始终展开，只列出非当前模型；没有可显示条目时整段隐藏。切换模型时同时记住新模型与原当前模型（去重、最多 5 项），沿用 `vibelution.launcherAssistant.recentModels` 的 JSON 字符串数组结构。
- 切换锁定时在列表顶部显示带 Lock 图标的「模型切换已锁定」浅条；旧目录缺少服务商状态时提示更新并重启。不可用模型禁选并写明原因，当前模型不在目录中仍保留当前值。
- 无启用服务时显示「还没有启用的模型服务」及在模型设置中启用服务并配置 API Key 的说明，不渲染空列表；搜索无结果时显示「没有匹配的模型」「换个关键词，或检查对应服务是否已经启用。」与「清除搜索」动作。
- 提供 `onOpenSettings` 时浮层底部固定页脚：左侧按目录中已启用的服务商数量显示「N 个服务已启用」或「未启用服务」，右侧「模型设置」ghost 按钮调用原设置入口。锁定切换期间设置入口仍可点击，配置请求中禁用。
- 面板内切换模型仍走 Launcher 原生 `setModel`，模型设置仍走原有 Launcher 设置入口。忙碌时锁定模型选择，但保留设置查看入口；配置请求中锁定整个入口。
- 左下角直接复用 `ChatComposerPlusMenu`。Launcher 只接原生附件回调，显式关闭无原生接口的 references 和 capabilities；不传假保存回调、不调用平台普通 Session API。普通会话默认菜单内容与能力回调保持不变。
- 待回答、原生审批、附件失败重试和草稿继续使用原有 Launcher 接线；不因视觉对齐改变发送或授权语义。`composerHidden` 默认为 false，只在 Launcher 的独立回答区占据底部时隐藏普通编辑器壳；`composerPrecedingContent` 保持可见，编辑器、草稿和附件保持挂载，不改变普通会话的提交行为。
- 原生 `runtimeApi` 宿主不请求普通 Session 的开场示例或输入建议接口；继续使用本地默认文案，普通会话的默认建议读取不变。

### 适用范围

Launcher 嵌入对话、浮窗及模型连接页「查看助理模型」的原生模型入口。普通平台会话继续使用 `ConversationTurnModelControl` 的 Agent 参数编辑契约；Agent 管理页的槽位选择继续使用 `AgentModelPicker` 与共享列表的默认 appearance。

### 使用方式

Launcher route 或 `LauncherAssistantBinding` 传入真实模型目录 `choices`、当前 `modelId/modelDisplay`、`pending`、`selectionDisabled`、`onModelChange` 以及可选的 `onOpenSettings`。host 只负责按已启用服务商过滤、排序与组装共享列表的分组和行；分组折叠、搜索展开、键盘遍历、禁用原因与行渲染全部交给 `ConversationModelCandidateList`。实现位于 `web/src/routes/desktopPet/LauncherAssistantModelControl.tsx` 与 `.styles.ts`；样式类由 `desktop-pet.tailwind.css` 和 `config.tailwind.css` 的 `@source` 显式收录。

## ConversationTurnModelControl

普通会话默认使用此控件；`ConversationView.composerModelControl` 未提供时渲染路径不变。原生宿主可通过该可选插槽在相同工具栏位置接入其模型操作，不改用普通会话的参数 API。

只读会话不显示此模型参数控件，也不读取当前模型或预算参数；必须先取得当前会话的完整、可写详情后才启用这些请求。所属助手已归档时，输入区说明“所属助手已归档，此会话仅供查看”。打开历史不解除归档、不修改会话记录，普通可写会话保持原有操作。

### 功能
普通 Agent 会话的 composer 工具栏展示当前 Agent 绑定的对话模型。点击模型名旁的参数图标，只能为当前绑定模型编辑上下文窗口和思考强度；不展示模型目录、候选列表或模型切换入口。模型绑定仍由 Agent 管理页现有的 `AgentModelPicker` 修改。`/模型` 导航到当前 Agent 的配置页，并保留返回当前会话的路径。

### 适用范围
- **适用**：普通会话 composer 工具栏；读取 llm-options 的当前 `model` 和 Agent 参数快照，不消费完整 `choices`。
- **不适用**：Companion 和金融专用 composer；沿用它们已有的独立入口和契约。
- 思考强度只提供当前模型支持的档位，和上下文窗口一起写回 Agent 配置。
- 模型按钮本身显示当前思考强度的短标签，跟随滑块的即时档位；模型没有档位、加载中或错误时不显示。

### 使用方式
```tsx
<ConversationTurnModelControl
  sessionId={sessionId}
  agentId={sessionLlmOptions?.agentId}
  configRevision={sessionLlmOptions?.configRevision}
  model={sessionLlmOptions?.model ?? null}
  contextWindow={sessionLlmOptions?.contextWindow}
  maxContextWindow={sessionLlmOptions?.maxContextWindow}
  currentReasoningEffort={sessionLlmOptions?.currentReasoningEffort ?? ""}
  loading={sessionLlmOptionsLoading}
  error={sessionLlmOptionsError}
  onSave={saveCurrentModelParameters}
/>
```

| Prop | 说明 |
| --- | --- |
| model | 后端从当前 Agent 绑定解析的模型；组件没有模型选择 prop |
| agentId / configRevision | 写入前校验的 Agent 身份与配置版本 |
| contextWindow / maxContextWindow | 已生效上下文窗口与当前模型的最大窗口，单位 token |
| currentReasoningEffort | 当前 Agent 模型的思考强度 |
| onSave | 一次提交 contextWindow 与 reasoningEffort；路由附加快照字段 |
| loading | 显示「读取模型…」，不暂时显示前一个 Agent 的名称 |
| error | 显示「模型读取失败」，不把缓存中的模型冒充当前有效配置 |

### 视觉与状态
- 维持工具栏紧凑字号和灰阶；模型名后使用参数图标标明可配置。收起时只显示模型名：`label` 以 `providerLabel` 开头时去掉厂商标题和分隔符，否则显示上游模型 id。模型名本身过长时仍截断。`title` 和读屏使用完整 `label`。
- popover 顶部换行显示完整名字，其下是上下文窗口、思考强度和一个图标保存动作。两个字段共用胶囊离散滑条，当前数值居中。思考强度下方不再重复截断的模型名。
- 上下文窗口吸附 8K、16K、32K、64K、128K、常用更大值与当前模型最大值；点击居中数值可精确输入，已输入的自定义数值保留为当前值。右上角 reset 恢复模型最大值。
- 思考强度只吸附当前模型支持的档位，不显示 Default 刻度；右上角 reset 提交空字符串以恢复模型默认值。
- 保存中保持面板和输入草稿可见，字段与保存动作禁用；保存失败显示短错误并保留输入。
- 上下文只接受正整数且不得超过模型上限；即时给出字段级错误与 `aria-invalid`。

### 数据与行为边界
- 普通聊天提交始终不携带 composer 的 `modelSelection`；历史草稿中存有模型覆盖也不恢复到普通聊天发送链路。
- 保存使用 `PATCH /api/sessions/{session_id}/model-parameters`，携带 `expectedAgentId`、`expectedModelRef`、`expectedConfigRevision`，避免会话或 Agent 切换后写错对象。
- 保存失败不乐观改写生效值；版本冲突刷新 llm-options，但在 Agent/model 身份不变时保留当前输入供重试。
- 参数属于 Agent；新请求由服务端在接受时冻结。运行中、已排队和自动重发沿用原值，手动重试/重新生成读取新的 Agent 参数。
- 金融专用桥接和原生后端的单轮覆盖协议保持原有契约；这里不创建第二套模型写入者。

### 实现落点
- `web/src/components/conversation/ConversationTurnModelControl.tsx` 和 `.styles.ts`
- `web/src/components/conversation/conversationViewTypes.ts`
- `web/src/routes/chat/ChatCodingRouteWorkbench.tsx`
- 滑条复用 `VNativeInput` 的 `rangeVariant="capsule"`；渲染落点为 `web/src/components/vui/renderers/shadcn/ShadcnRange.tsx`

### 反冗余
- 复用 Agent 管理现有 `AgentModelPicker` 和配置导航，不复制发现/添加/兼容性校验能力。
- 展示只接收一个 Agent 模型，禁止重新渲染全模型目录或恢复会话覆盖选择器。

## ConversationTurnNavigator

### 功能
对话内容区左侧的轮次导航，不创建第二份会话记录。悬停或聚焦时按 ZCode 山峰衰减伸长：交互中心条 scaleX 2.6、opacity 1 并用 `var(--fg-primary)` 强色；距离 1 为 1.7/0.86，距离 2 为 1.25/0.72，其余 1/0.58。无交互时当前轮保持 `var(--fg-primary)` + opacity 0.9，其余 0.58；减少动态效果偏好下不播放过渡。

### 适用范围
- 六轮及以上的会话；对话容器宽度达到 864px 时显示。
- 窄屏隐藏且不额外占用左侧空间；右侧仍为“回到最新”按钮保留安全间距。
- 不用于会话列表、消息编辑或会话数据持久化。

### 使用方式
传入既有轮次目录 `entries`、当前轮次 `currentIndex`、本地化 `ariaLabel`、既有 `onNavigate` 与可选 `runningAssistantPreview`。密集的 36×18 命中区使用 `VNativeButton`；`VHoverCard` 向右显示两行问题和三行回答。无摘要的项不挂空浮卡；运行中且尚无正文的轮次显示 `runningAssistantPreview` 本地化文案，缺省时不渲染第二段，绝不回退硬编码英文。

### 实现与边界
React Virtual 限制挂载数量；当前位置变化和容器恢复时滚动到当前标记。tick 按钮带 `aria-current="location"`（当前轮）、`aria-posinset`/`aria-setsize` 与 `data-running`；目录里 `assistant-active:` 前缀的助手行派生 `isRunning`，运行中条目 opacity 不低于 0.72。原有时间线跳转、减少动态效果滚动、消息投影及会话数据保持不变。

## ChatGroupArtifactDialog

### 功能
群聊交付系统行的「查看改动」入口。用 VDialog 展示交付任务的当前改动，复用任务板查询、现有 files API 和 `ChatFilePreviewPanel` 的文件预览。

### 适用范围
仅服务于拥有开发团队归属且时间线来源为 `dev_task_board`、携带 taskIds 的交付记录。历史路径摘要与普通消息中的文件名均不授予打开权限。

### 使用方式
传入已确认的 teamId、taskIds、lang、open 与 onOpenChange。先从同团队任务板查 workspacePath 与 workspaceBranch，再由 changes API 确认工作区有效；仅匹配 `.worktrees/<slug>` 与 `codex/<slug>` 的当前非删除文件提供预览。文件相对路径不得包含绝对路径或向上跳转；files API 再做项目路径约束。任务已移除、工作区缺失、加载失败、空改动和截断均有对应状态。

### 实现与边界
`ChatGroupArtifactDialog.tsx` 只读查询当前任务，不读取历史版本，不改文件、不提交审批；界面明确标为当前改动。正文 Markdown 不传群聊猜测的工作区。预览复用 FilePreview 的 compactHeader，只展示一次文件相对路径和只读来源，完整路径保留在 title。代码正文在受限高度内独立滚动，返回列表按钮放在 VDialog footer，窄屏点击高度至少 44px；弹窗关闭回到来源按钮。不新建第二套文件预览组件。

## ChatSessionBrowser

### 左栏目录的数量与滚动

左栏分组收起时不显示数量；仅在该级展开且数量大于零时，在名称旁用低强调文字显示完整单位，例如「3 个 Agent」「2 个会话」。不使用独立数字底框，也不在每个 Agent 行右侧显示会话数；会话浏览面保留原有结果数量。运行、审批和异常状态继续使用原有状态提示。

目录滚动条固定保留 6px 槽位，默认透明；鼠标停在目录内并正在滚动时显示，停止约 800ms 后隐藏，移出后立即隐藏。拖动滚动条期间保持显示；触屏滚动和键盘聚焦滚动同样提供位置提示。只调整目录的显示状态，不改变列表、会话或折叠状态的数据来源。

### 功能
在现有对话工作台主内容面浏览会话，按标题、Agent、模型、摘要和团队搜索，按状态筛选并按最近活动分组。

### 适用范围
普通 Chat 会话。通过会话标签栏的「浏览会话」进入，左侧仍保留既有 Agent 与团队目录。群聊、Companion 和 Finance 沿用各自的专属页面；不改变 Session 接收、持久化、实时输出或权限边界。

### 使用方式
向 `ChatSessionBrowser` 传入 route 的既有可见 `SessionSummary[]`、`agentsById`、运行/审批集合、语言及读取/失败状态。`onOpen` 委托原有 `handleOpenDirectSession`，新建与重试复用原有 mutation/query；组件只保存搜索和筛选条件，不自行获取或写入会话。已打开会话的正文和终端在浏览时隐藏但保持挂载，返回时保留草稿与阅读状态。

### 视觉与状态
主阅读面沿用已批准的圆角和层次；会话浏览内容在 960px 范围内居中，桌面搜索与状态筛选左右排列，窄屏重排且筛选点击高度至少 44px。响应式布局使用局部优先级，避免后加载页面的 Tailwind 基础工具类覆盖它。列表项显示头像、会话名称、Agent/模型及摘要，窄屏自然换行。头像只用于目录和浏览列表，顶部 `AgentSessionTabStrip` 保留原有图标、标题、状态、团队入口、逐项关闭与新建操作，不增加头像或身份副标题。读取中、空列表、无匹配、失败、带已有数据的刷新失败有独立反馈。

### 实现与边界
源码与样式归 `web/src/routes/chat/ChatSessionBrowser.tsx` 和 `ChatSessionBrowser.styles.ts`，组合 VUI 的既有按钮、输入和状态表面；`ChatCenterTabStrip` 提供浏览入口槽位，`ChatCenterSessionSurface` 保持原工作区挂载。数据、头像解析、状态语义与时间分组复用原有 owners，不建立第二份会话索引或 transcript。

#### 标签行操作的状态与触屏

浏览、侧栏和更多菜单组成同一操作组。布局按钮保留 tooltip 与 `aria-pressed` / `aria-expanded`，打开态用中性浅底；侧栏的名称说明展开或收起动作。导出菜单前用细分隔线区分视图与会话操作，标签仍可独立横向滚动。桌面操作按钮为 28px；不足 700px 或粗指针时至少 44×44px，沿用已确认的标题栏与面板形状。

导出复用 `ConversationShareExportButton` 的 `presentation="menu"` 和现有 Dialog，传入同一 `conversationModel.sessionId/messages`。关闭时通过 `VDialog.onCloseAutoFocus` 回到入口，切换会话由既有 key 关闭旧对话框；空消息禁用导出，CLI、文件页及不可用会话不新增导出。Finance、Companion 保留原有入口，普通 Chat 移除独立导出行；不改变导出 API、Session 或 ConversationView。


## ConversationModelControlTrigger

### 功能
共用一个浅色圆角胶囊模型触发器：文字、可选档位短标签与下拉箭头组成单个 `h-7` 胶囊，采用 token 边框/表面与 focus-visible 环。长模型名截断并保留完整 title，窄屏可收缩，键盘焦点及 aria-expanded 保留；浮层展开时箭头在 150ms 内旋转 180 度，并减少动态效果偏好下降级。当前模型暴露思考强度档位时，文字与箭头之间显示当前档位的短标签：provider 选项标签优先，其次 低／中／高 这类单字/短词映射，未知档位保留原始名称而不编造等级；无档位、加载中与错误状态不显示。

### 适用范围
普通 Chat 与 Launcher 的真实模型入口。Agent 与 Launcher 共享同一 trigger className 和结构，不允许 host 自建第二套样式。

### 使用方式
组合 VButton；两个 host 只提供真实模型名称、打开状态和动作，以及可选的 `effort` 档位短标签。普通 Agent 保留绑定模型参数弹层，Launcher 展开共享模型候选列表；不存在的推理参数不补造。不得新增 host 专属 trigger 样式。实现位于 `web/src/components/conversation/ConversationModelControlTrigger.tsx` 与 `.styles.ts`。

Launcher 的模型设置通过页内导航进入 `/launcher/model-connection`，不等待工作台启动或网页加载回执。切换模型收到原生保存回执后即显示已确认的模型并解除操作锁，状态回读在后台继续；较早的轮询不得覆盖这份回执，回读失败仍保留真实错误提示。

模型变更时，旧模型的图片能力标记失效，在同一身份的状态回读补齐前交由原生发送链路判定。

## ConversationModelCandidateList

### 功能
按服务商分组的模型候选菜单本体，是 Agent 槽位选择器与 Launcher 个人助理模型切换共用的唯一列表实现：搜索框、可展开/收起的服务商分组、每行模型名与完整身份、禁用原因、当前选中勾，以及 ArrowUp/ArrowDown/Home/End 键盘遍历。不可选行保留在列表里并写明原因（缺 API Key、服务通道异常、上游不可用、槽位不兼容、草稿未保存），不允许出现点了没反应的空灰行。`appearance` 默认保持 Agent 的既有几何与行为；`appearance="compact"` 提供 Launcher 布局：固定搜索头（左侧 Search 图标、输入内容时显示清除按钮并回焦输入框）、单一内部滚动列表、带服务商徽标/名称/模型数/旋转箭头的紧凑分组头、静态小标题分组（`presentation="section"`，如「最近使用」，不可折叠且始终展开）、带服务商徽标与元信息的近期行，以及可选 `statusNotice`、`emptyDescription` 与 `emptyAction`。两种外观都保留 `aria-expanded` / `aria-controls` / `hidden` / `role="option"` / `aria-selected` 和搜索框的 `搜索模型` 语义。

### 适用范围
所有让操作者挑选模型的产品入口：Agent 配置的模型槽位选择器与 Launcher 个人助理的模型切换。外壳（触发器、弹出层宽度、定位与固定页脚）仍归各 host，列表本体只有这一份实现；启用服务商过滤、排序与「最近使用」数据由 host 提供。

### 使用方式
host 把自家 choice DTO 映射成 `ConversationModelCandidateGroup` / `ConversationModelCandidateRow`（key、label、title、reason、action、pending；compact 下分组与行可选 `badge`、`accent` 与分组 `presentation`，近期行可选 `meta`），并自行持有搜索状态：输入变化后由 host 重新过滤并重新分组，再把结果传回组件。host 只处理选中动作（固定模型、切换助理模型、二次确认新增），不得在 host 内复制分组、折叠、键盘或禁用原因的渲染逻辑。采用 `appearance="compact"` 时，host 可传 `searchPlaceholder`、`emptyLabel`、`emptyDescription`、`emptyAction` 与 `statusNotice`；`section` 分组始终展开，非空查询时匹配分组自动展开，其余分组按 `defaultExpandedGroupKeys` / 手动折叠状态控制。`leadingOption` 只用于 Agent 槽位可留空时的“默认”行。

## ConversationComposerMetrics

### 功能
工具栏的单一用量图标。无可用用量时隐藏；点击向上打开详情，复用 ComposerContextRingPanel 展示上下文分组、最近调用缓存与速度，另保留本会话缓存和上报覆盖率。不同统计范围不混算。

### 适用范围
普通 Chat 与 Launcher 共用的 composer；只显示 host 注入的实际数据。

### 使用方式
组合 VButton 与 VPopover；Escape、关闭按钮返回触发器，切换会话关闭浮层。数据由原 host 注入，不新增普通 Session HTTP 请求；原生 Launcher 不借用 Chat mutation、预算或会话客户端。错误、部分上报和统计中状态按原数据明示。

## Codex 共享对话表面

普通单会话使用无头像及重复姓名/时间的正文流，消息身份保留在无障碍名称；复制、编辑和时间移至正文下方的悬停/键盘聚焦动作行。群聊、Inbox 与 Companion 保留其身份布局。Chat 和 Launcher 的阅读宽度、字体、输入框、菜单与模型入口均由同一组件和样式拥有；Launcher 的 route CSS 仅拥有外部窗口结构、背景与审批区约束，不覆盖对话组件的密度和几何。

输入框保持原发送、停止、排队、引导、中文输入法、附件与错误处理链路；主发送/停止按钮采用正文色实心圆形，焦点边界保持轻量。菜单只列出各 host 实际支持的能力，隐私附件继续使用专用安全接口。

## ProjectNotificationsPanel

### 功能

集中展示需要用户处理的事项，提供对应会话或审批入口。

### 适用范围

工作台通知菜单和关联会话，保留原有通知与审批流程。

### 使用方式

通知面板打开时读取待处理事项，按授权、回复、失败、暂停与工具异常提供查看入口，保留原有通知。会话内分别呈现回合结束、工具执行结果和清单进度。失败和降级需要核对，工具全部执行也不推断用户目标已经达成。没有有效证据时不显示成功结论。

### 模型未绑定时的恢复入口

普通会话和股票研究共用模型读取错误说明。只有服务端明确指出当前 Agent 尚未绑定对话模型时，才提供该 Agent 的模型配置入口，保留草稿和返回路径。其他请求拒绝显示具体原因，连接错误和可重试的临时故障提供重试。进入配置不触发发送。
