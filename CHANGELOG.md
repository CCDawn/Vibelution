# Changelog

## Unreleased

## 11.0.1 - 2026-12-30
- feat: 科研团队可按需检索并核对论文和源码。Santa 可启用四岗协作，由调研员提供证据，Astra 设计创新实验，工程师配对测试，质疑者独立审查。

## 11.0.0 - 2026-12-30
- fix: 科研记忆区分候选有效图等长与变长，旧记录只保留已知的未缩短总数。

## 10.9.4 - 2026-12-30
- feat: 科研团队可复用失败摘要、思路对照和等价候选验证，Santa 自编实验展示历史差别和验证复用数。

## 10.9.3 - 2026-12-30
- feat: Santa 负责人可自编跨目标算法，经隔离自测和诊断修复后交团队复算，展示真实节步和淘汰原因。

## 10.9.2 - 2026-12-30
- fix: Santa 复核更早的同源实验，避免四批后重新推荐已失败路线，保持程序选择范围不变。

## 10.9.1 - 2026-12-30
- feat: 为 Santa 科研团队增加固定出口逆向重构，核对已删除的依赖、循环和回放净收益。

## 10.9.0 - 2026-12-30
- feat: Santa 团队实验支持互补双值替换、完整计算顺序修复和分阶段淘汰计数。

## 10.8.4 - 2026-12-30
- feat: 对重复计算题增加受寄存器限制的多路径排程和双组验证。

## 10.8.3 - 2026-12-30
- feat: Santa 扩大单值筛选范围，按可替代的旧值数量优先验证联合删除。

## 10.8.2 - 2026-12-30
- feat: Santa 净节步实验保留跨批分组记录，并可对重复计算题比较正逆向寄存器调度。

## 10.8.1 - 2026-12-30
- feat: Santa 题集支持科研负责人选择不同的中间值替换方式，按程序长度分工，在预算内换方向并复算净节步。

## 10.8.0 - 2026-12-30
- fix: 科研负责人仅使用稳定启动参数，避免实验性选项的启动警告导致有效设计被拒。

## 10.7.4 - 2026-12-30
- feat: Santa 正式题集支持将实验设计和复算裁决交给指定科研负责人，支持配对对照和分角色调用记录。

## 10.7.3 - 2026-12-29
- feat: 支持在指定长程序上联合重组多份公开解的中间值，冻结来源并逐题复算，仅采纳严格缩短的结果。

## 10.7.2 - 2026-12-29
- feat: 团队流程和 Santa 科研支持按角色选择模型、遇到停滞时升级推理和使用不同模型独立复核。修正单次选模可能被成员默认模型覆盖的问题。

## 10.7.1 - 2026-12-29
- fix: 长程序联合搜索主动移除非目标节点并复核全体目标，决策提示区分等长替换次数和逐题节省。

## 10.7.0 - 2026-12-29
- fix: 明确独立质疑的选项与理由字段，避免评审时将计算节点的扰动范围误读为目标数。

## 10.6.4 - 2026-12-29
- fix: 修复纯文本科研决策提及上一轮和计算图时被误判为回看聊天图片，导致评审未调用模型的问题。

## 10.6.3 - 2026-12-29
- feat: 支持对公开对照的长程序做跨目标联合重构，区分等长改写和真实收益，连续无收益时切换方向。

## 10.6.2 - 2026-12-29
- fix: 科研负责人依据实测数据和剩余可选方向决策，避免把实验前的质疑当作已证实的失败。

## 10.6.1 - 2026-12-29
- feat: 科研提案依据独有收益保留强对照，Santa 支持核验公开基线、单独展示团队收益并搜索可复用的中间值。
- fix: 新建团队流程交接长回答时保留开头与结尾，标明省略范围和来源。新版交付无法核验时暂停派发，避免下游误用旧稿。

## 10.6.0 - 2026-12-29
- fix: 科研双提案优先探索近期未测试的方法，同时保留独有收益最高的已测方向，避免微小增益掩盖覆盖不足。

## 10.5.4 - 2026-12-29
- feat: 多轮科研与 Santa 实验可在原预算内单独补做已确认截断的成员任务。团队按逐样本复算校验结论，遇到矛盾交独立成员复核，连续无收益时优先尝试不同机制。

## 10.5.3 - 2026-12-29
- fix: 科研团队可用紧凑算式提案和直接读式评审，连续失败后保留近四次可核验实验。

## 10.5.2 - 2026-12-29
- feat: 多轮科研可在实测停滞后切换方向。Santa 团队能编写受限的搜索规则，并在决策完成后用独立合成题复算。

## 10.5.1 - 2026-12-29
- 个人助理支持按轮次在本机静默收取科研回执。普通交接与进度变化不再进入聊天输入队列，待决事项和重要异常仍合并提醒。
- fix: 快速切换会话时保留尚未同步的草稿，回复中刷新后及时更新顶栏运行数。发送消息时后台代码地图扫描会暂停并稍后重试，主动读取仍会获得完整地图。
- feat: 通用科研团队可复用同一实验的已验证记录，分开探索候选并精简纯文本决策上下文。Santa 支持从已有程序中搜索更短的解。

## 10.5.0 - 2026-12-29
- fix: 独立科研进程接入正式会话目录，沿用已批准的成员配置，不重复执行启动恢复。

## 10.4.4 - 2026-12-29
- perf: 冷启动后未使用资料采集时，工作台查询运行状态无需加载团队研究模块。首条消息与后台预热共用一次静态工具构建。
- 服务器个人助理支持在指定管理和评审会话之间按轮次交接证据，同份回执自动去重。
- fix: 分开统计科研活动与升级阻塞项，不同团队可并行推进，服务器上的 Santa 实验支持在独立进程运行。

## 10.4.3 - 2026-12-29
- perf: 冷启动后首次打开 Agent 管理时，目录就绪即可显示列表和总览，无需等待其他功能初始化。 若切页时本轮运行记录尚未保存，总览会自动补查。
- 服务器个人助理可以核对单次成员交付的身份、内容摘要与模型用量，区分成员归属和会话绑定。
- fix: 科研团队总览按当前数据源统计进行中轮次与自主运行数。

## 10.4.2 - 2026-12-29
- feat: 多个科研团队共用实验趋势和成员进展看板，Santa 支持切换本批结果和已复算的历史合成对照，按轮展开决策与方案。

## 10.4.1 - 2026-12-29
- fix: 桌宠点击「聊一聊」后等待助理界面可用再显示窗口，空白加载自动重试一次，失败保留桌宠并提示重试。
- perf: 标准本地聊天复用现有 OpenAI 客户端，首条消息和自动压缩不再等待 LiteLLM，全部使用直连协议时跳过多余的后台导入。
- perf: 聊天侧栏读取待审批会话时复用已就绪的会话接口，避免在首条消息准备期间启动无关功能加载。
- 修复多条 JSON 审查结果被误判为待继续的问题。模型超时、断连时按预算恢复，已交付的工具调用不重放。服务器个人助理按轮次和验收证据识别已补做的历史异常。
- 服务器个人助理可在派单前核对团队目标、岗位、成员配置和流程绑定状态。

## 10.4.0 - 2026-12-29
- perf: 长会话发送前复用已核对的历史，减少纯文本消息的工具链扫描和计量等待，保留原有上下文和压缩预算。
- feat: 助理模型菜单可直接管理服务开关，工作台和启动器可回看、合并和清理当前窗口的操作警告与失败。
- fix: 聊天侧栏显示其他可见会话的待审批提示，管理审批兼容对象参数。文件回退记录和会话诊断跟随当前工作区。
- fix: 修复开关边缘点击无效，统一团队表单的选择框和字号。拆分会话图片预览、复制反馈与消息整理，避免切换会话后沿用旧反馈。
- feat: 增加独立的科研队列单轮调度工具和评审证据校验工具，默认不启动实验。
- perf: 长会话自动压缩时并行预读历史，减少用户约束的重复提取，保留摘要内容、覆盖校验和同步写入顺序。
- fix: Santa 实验按正式团队成员配置锁定模型并核对回执，支持同题合成对照复算，在科研页显示每轮净节省、用量和决策。

## 10.3.4 - 2026-12-29
- perf: 新消息受理时并行同步运行快照与索引的临时文件，保持快照先于索引发布，减少磁盘繁忙时的串行等待。
- fix: 工作台启动中再次重启时，等待已接收的业务请求完成路由加载，减少版本页和运行摘要请求被取消或返回 500。
- perf: 连续切换长会话和发送消息时，减少历史回放、逐轮读取磁盘和多会话争用缓存造成的等待，保留分支切换和原有消息保存方式。
- feat: 团队科研总览可按轮查看实验执行者、复核结果与决策，并只读跟踪 Kaggle 团队协作和本地分数，原科研任务继续由原服务管理。

## 10.3.3 - 2026-12-29
- fix: 在 Linux 工作台启用 systemd 套接字后，重启期间新连接可排队等待新版接手，减少页面断连。
- feat: 新建的多轮自主科研按轮接入统一工作流，团队科研总览可跟踪提案、质疑、资源分配、实测、复核与决策，历史运行保留原执行方式。

## 10.3.2 - 2026-12-29
- fix: 知识库混合检索未命中中文口语提问时，用已授权的本地索引复核首个候选。平台评测新增真实模型必测选项，检查默认搜索的口语命中与无关提问。
- fix: Windows 打包助理时识别系统 Python 的依赖开发头文件，避免因 greenlet 的 Include 路径中断升级。
- fix: Windows 助理启动校验按文件读取进度判断超时，保留完整摘要校验，并限制最长等待时间。
- perf: 工作台冷启动时优先受理首条消息，再预加载可选模型组件，减少后台加载期间运行状态写盘的等待。
- feat: 团队科研页新增只读总览，按来源展示项目、运行进度和实验对比，原操作入口保留。正式工作流支持有界的本地实验与独立复核。

## 10.3.1 - 2026-12-29
- perf: 工作台重启后提前加载默认对话所需的模型适配组件，减少首次发送时的等待。模型服务探测仍按原有时机执行。减少会话日志的重复路径检查和运行状态刷新时的索引写入，保留消息和快照的同步落盘。
- feat: 团队自主科研支持原生模型多轮实验。两位成员独立提案，质疑者提出反例，负责人按预算分配实验。工作台可查看每轮分工、测量对比和独立评审。

## 10.2.4 - 2026-12-29
- perf: 合并按需加载的共用图标，减少打开对话页时的零碎请求，压缩会话启动、智能体和技能目录的大响应。
- feat: 个人助理支持跨项目查看待处理、执行进度和待验收任务，按需预览并复制脱敏团队快照。更新页可直接核对进度。
- fix: 其他任务创建子目录时，重新读取原重启回执不再误报状态未知。
- perf: 工作台优先列出需要处理的会话，大列表后续分页减少往返，简报保留当前标签的筛选偏好。
- feat: 团队首页可直接发起文档审查、资料调研和任务分派，查看成员分工、退回补充、确认并下载本轮结果。
- perf: 工作台后台任务完成后立即通知主循环，减少等待。独立运行的 Python 3.12 工作台按批回收短命对象，减少频繁扫描造成的停顿。
- perf: 切换会话时按需读取模型与预算参数。开始输入时提前准备发送请求，首段正文通过过滤后立即推送，单轮结束减少无关的配置和启动请求。
- feat: 团队工作台新增自主科研入口，可预览分工、运行检索和无损压缩对照实验、查看复测结果及停止或恢复受阻运行。支持只读核对历史科研回执。

## 10.1.3 - 2026-12-28
- feat: Santa 2026 团队可并行设计与独立评审计算器方案，逐题复算组合，查看智能体进度、重叠收益和历史铜牌参考。合成题与核验题集分开运行，提交关闭。

## 10.1.2 - 2026-12-28
- Dawn 方向审核支持先核对团队库，再按缺口补查近期论文，并在送审前验证引用和证据归属。
- feat: Kaggle 工作台支持并行运行两份自编算法，与固定方案同起点复算，按实测选优，并从历史源码与失败记录调整后续方向。

## 10.1.1 - 2026-12-28
- fix: Kaggle 自主编程在新建会话前同步模型参数，避免调整推理强度后仍绑定旧版本，并缩小每轮研究任务。

## 10.1.0 - 2026-12-28
- feat: Kaggle 科研团队可独立编写和评审 Squares 求解程序，在本地隔离实验中根据反馈调试，逐轮展示源码、分数与布局。

## 10.0.4 - 2026-12-28
- feat: Kaggle 工作台支持按轮查看五位智能体的任务进展、实际方块布局与配对分数走势。

## 10.0.3 - 2026-12-28
- fix: Kaggle 全屏浏览窗口支持按 Esc 退出并将焦点还给入口。浏览器资料和资料类型改用统一的可键盘操作选择框。
- fix: 原生助理打开对话期间仍可拖动、右键或隐藏桌宠，启动器久未响应时提示重试。大肥鲸绘图失效后自动恢复，持续失败时暂用绒绒鲸。
- feat: Kaggle 科研团队支持五角色独立提案、反例与盲审，在 Squares 比赛逐轮比较团队选路和固定策略，展示复算结果与科研记录。

## 10.0.2 - 2026-12-28
- 修复文字评审中“上一版”和“待办意图”被误判为找图请求的问题，保留对截图和示意图的正常引用。
- fix: Dawn 跨轮签收支持携带已登记的回传模块，仍拒绝未知模块和内容变更。
- feat: Dawn 常驻调度可独立续接科研与 Launcher 会话，核对最新目标、证据和逐次缓存用量。
- fix: Kaggle 工作台页头可直接打开官网，移除浏览器控制面板，保留比赛入口和 Santa 下载回放。
- feat: 团队工作台新增 Kaggle 科研团队，按比赛保存项目。Squares 支持负责人原生会话、自主实验和工作流复核，Santa 支持服务器下载等待、核验和归档。

## 10.0.1 - 2026-12-28
- fix: 知识管家直接审核入库的团队资料会在本地模型就绪时自动建立单条向量索引，整库重建和私有资料权限保持不变。

## 10.0.0 - 2026-12-28
- Kaggle 工作台支持在页面内打开服务器 Chrome、登录官网和等待 Santa 2026 数据下载，原有 API 和 ZIP 工具收进更多选项。
- fix: 工作台在后台预热已安装的记忆检索模型，默认混合检索过滤弱相关候选，正式条目搜索与详情回读提供独立摘要。

## 9.9.4 - 2026-12-28
- Kaggle 工作台默认复用服务器的 Vibelution Chrome，可接管登录、核对本机 API 账号、等待 Santa 2026 网页下载并在本地回放样例。
- feat: 普通 Agent 的命令、文件编辑、Git、知识治理、记忆和公开搜索各用一个模型入口，按本轮权限提供操作，保留原工具审批和执行记录。

## 9.9.3 - 2026-12-28
- fix: 工作台断线后或静置后恢复请求时先更新连接凭据，减少升级期间会话和运行任务短暂出现的 403。并发请求共享一次握手，断线时不会自动重发写入。
- fix: 普通 Agent 通过单一工具操作真实桌面，隔离个人助理专用入口，保留沙箱浏览器的独立权限。

## 9.9.2 - 2026-12-28
- 内置浏览器可分开保存账号和项目资料、控制助理访问、核对 Kaggle 网页与本机 API 身份。读取登录表单时暂停交给用户，Santa 下载逐文件核对账号和传输摘要。
- perf: 普通聊天显式指定 Chrome 批量操作时，提前返回动作说明并加快对应结果答复。Linux 输入遇到短暂的文本或建议框更新延迟时会等待核验，避免中断和重复发键。

## 9.9.1 - 2026-12-28
- fix: 修复窄屏审核页的单栏布局，统一工作台和助理的字号、圆角与设置分类翻译，补齐启动器前端状态类型。
- Kaggle 科研命令行支持三通道单次提交与回执核对，新增 Santa 2026 题集验证、指令回放和逐题择优合并。
- perf: 稳定 Linux Chrome 历史建议弹出时的网页输入，精简明确指定浏览器批量操作时的 Qwen 首次决策请求，保留审批和结果核验。

## 9.9.0 - 2026-12-28
- 员工流失赛可在 P9 的分组预测上训练表格神经网络与类别条件生成模型，比较不同融合方案并重训复核。
- 员工流失赛支持排除旧留出集后重训对照，分析字段依赖、二三阶交互和分组排序误差，比较固定与自适应融合。
- 员工流失赛可在剩余留出组上检验局部频率、双线性交互和成对排序调整，并在两套历史划分回测相对连续调权的增益。
- fix: Dawn 可从 CTM 训练批次核实双审与知识回执，跨轮规划支持独立的 Codex 科研和 Launcher 判断，并在人工接管时阻止旧判断执行。
- fix: 统一正式、开发和测试工作台的网页及桌面标题，固定版本部署不再误标为测试，标题不再显示分支或提交号。
- feat: Linux 普通 Agent 可将网页搜索、点击和同源结果页滚动合在一次审批中。优先根据控件读回回答，减少重复观察。明确要求网页操作时，“不截图”不再被误判为查看聊天图片。

## 9.8.4 - 2026-12-28
- 员工流失赛可复用同一分组的历史成败记录，让不同研究角色独立提案、根据实测调整试验配额，并与无记忆、单角色和固定配额等方案离线对照。
- 员工流失赛的离线研究可从分组开发结果中提炼规律、调整研究角色，并组合学习规则，在相同字段和历史路径上复核算法贡献。
- 员工流失赛支持检索同场公开建模方法、并行训练浅树和逐值模型，并在分组折外预测上融合及复核。
- fix: 切换工作台前验证服务依赖，修复窄窗模型配置滚动，按平台显示个人助理能力，明确更新和退出风险并分隔停止操作。
- feat: Linux 普通 Agent 可按网页控件名批量填写、点击和核对结果，在 Chrome 与 Chromium 内无需截图即可滚动。浏览器读取优先使用控件，仅在没有可用控件且明确获准时看图。审批预览列出每一步。

## 9.8.3 - 2026-12-28
- 修复 Linux 桌面构建失败。个人助理无法启动时提示系统或组件要求，并提供项目入口。区分版本未知、待构建和可用更新，复查任务后可直接取消，维护预览仅显示清理范围及执行状态。
- Kaggle 员工流失预测实验可按原数据和分组独立重训，核对逐行预测、选型依据、成本及确认集 AUC。
- 员工流失预测赛可在离线实验中根据折外误差提出并检验新特征组合，与固定方案和直接采用误差信号的策略配对比较，支持封存后重训复核。
- feat: Linux 普通 Agent 可在获批窗口滚动，并在 Chrome 网页识别同组输入框和按钮、填写表单、点击链接。输入前后检查焦点与文字。
- fix: 电脑操作指令中的“不带截图”和截图参数不再误触发历史聊天图片查找。

## 9.8.2 - 2026-12-27
- feat: 普通 Agent 可逐次申请 Linux X11 单窗口截图、像素点击和拖拽，操作浏览器画布。执行前核对窗口、位置和画面，操作后重新观察确认效果。

## 9.8.1 - 2026-12-27
- Kaggle 课题支持近期员工流失预测赛的回分演练，Squares 增加单次授权、断线对账与下一轮回分依据。
- feat: Dawn 可在单次授权内把已双审的小时级配对方案封包、审核、串行运行和复核入库，随后交接唯一后继草案。
- 为员工流失预测赛增加离线三组配对实验命令、折外选型和独立复核，支持中断对账与休眠观察。
- feat: 普通 Agent 可经逐次审批读取 Linux X11 窗口控件、后台填写文本和点击按钮。操作绑定到所选控件，其他窗口获得键盘焦点时不会收到输入。

## 9.7.2 - 2026-12-27
- fix: Dawn 能核验首次拒收后只补跑一条分支的修复结果，沿用原始对照，并按限定的后继草案自动送审及改案。
- fix: 工作台与启动器在重启和更新前按轮次核对科研活动，读取失败时提示状态未知，避免把实验误报为空闲。
- fix: 个人助理断连时明确重试入口，桌面更新区分开发版和源码版本，旧清理入口可直接打开维护页。

## 9.7.0 - 2026-12-27
- 对话卡片和输入区直接使用已经加载的语言资源，避免页面刚打开时短暂显示内部字段名。
- 首次进入对话时，即使语言资源长时间无法加载，也能看到超时提示并重新加载页面。
- 分批预览助理任务时会保留读取失败的来源，最后一批完成后仍可重试，已清理的项目不会重复处理。
- 清理助理任务前可核对文件、附件和保留项，取消不会删除。桌宠与启动器能从网页直接回到对话，模型连接完成后保留草稿。
- 启动器区分后台运行和连接异常，更新前可查看受影响的任务。聊天冷启动隐藏未加载的文案，精简设置、日志、Git 和版本页。
- Dawn 可从已签收的科研草案生成冻结实验方案，两名成员独立审核通过并确认设备空闲后自动启动。首次支持插话续答评测，重复调度只回收同一实验的结果。
- Dawn 插话评测用模型自身的回答结束事件更新待办状态，新增已答强制读出和基线重放对照，审核拒绝后停止发车。
- Dawn 固定插话评测的单一主检验、逐题对照门槛和用时预算，明确原回答结束事件怎样清除待办状态。
- Dawn 识别实验回收、独立复核与待记账进度。审核退回时生成逐项改案清单，遇到证据冲突会提示核对。
- 团队工作台直接显示科研轮次和交接进度，已回收的轮次按待复核显示。Dawn 可按固定策略退回重复实验、逐项改案并重新送审，核实独立复算和知识回执后交接下一轮草案。
- Dawn 可以复核多拍纠错和事件顺序对照实验，交接时核对前轮原始结果、题目和独立审查回执。两类结果仅作记录，不自动晋级。
- Dawn 改案时复用本轮查重结果，写入前复查最新历史。重复请求复用审核回执，交接票据变化后丢弃过期的改案提示。
- Dawn 首次送审和改案重审统一核对会话回执，减少重复读取。交接前仍重新核实原始异议。
- Dawn 已完成且双审入库的训练轮可直接交接到下一轮待审草案。历史返回票据不再阻塞交接，中断后恢复原草案，不重复立项或启动实验。
- 科研平台支持隔离验证 Kaggle 离线布局流程，中断后能按原版本继续核验，完成后不会触发挑战杯交付。创建运行时会拒绝与声明摘要不一致的工作流。
- Dawn 已签收训练轮的后继草案支持按指定范围自动提案、查重、双审和退回改案。重入复用审核结果，人工接手时停止，不自动签发实验。
- Dawn 逐条核对结构化答复中的完整意见编号，避免误退有效提案。缩写缺证、错配、漏项和额外授权字段仍拒收。
- Dawn 方案退回时保留阻塞项与整改清单，已交回的意见不重复征询，通过与安全停止仍按原规则核验。
- 科研平台新增 Kaggle 只读课题接口，可从 Squares in Squares 链接保存赛题和参赛状态，独立复算候选 CSV 并按评分版本保留记录。
- Dawn 配对评测可在一次授权内调整条件、题量与主指标，送审前核对配额及一致性，自动纠错并复用原退回意见。
- 修正 Dawn 预检将概率小数末尾误判为样本题量的问题，保留对重复数量声明和超预算方案的检查。
- 工作台重启升级后，已打开的页面会在服务就绪后自动载入新界面，保留当前对话和文字草稿。顶栏显示运行版本，变更记录单独标注。服务退出时主动关闭会话、版本和运行状态订阅。
- Kaggle 科研课题支持按审批规格隔离运行 Squares CPU 求解器，断线后可接回原作业或从已校验布局继续，独立评分与产物一并关联到送审记录。
- fix: Dawn 常驻调度核对首审双签和预算后提示准备执行包，避免重复待审，保留独立执行准入。
- fix: Dawn 调度器通过建轮回执识别冻结评测重试后已交接的草案，避免误报等待旧票据。
- fix: Dawn 在单份冻结评测通过独立复核并签收入库后可据此登记唯一待审草案，避免一直等待历史票据。
- 团队科研项目可打开 Kaggle 课题，按轮次预算自主提出并执行 Squares 实验，查看每轮依据和独立评分，支持暂停、恢复、停止及重启接回。
- fix: Dawn 按两路动作头训练的实际签收格式核对结果，入库后可自动建立唯一待审草案。
- feat: 普通 Agent 可经逐次批准使用 Windows 桌面工具。新增后台右键、双击、拖拽、连续操作与结果核验，接入 Open Skydive 的私有共享画面、标注和停止。

## 9.2.1 - 2026-12-27
- 工作台重启后会保留尚未恢复的会话，避免重复发送已处理的消息或重启手动停止的任务。支持分段续算的科研任务会等待旧进程写完，从最近一次已确认的进度继续。

## 9.2.0 - 2026-12-27
- 修复查看已归档时左栏空白的问题。现在可以直接查找、查看和恢复会话，切换归档排序与日期分组无需重新读取普通会话。
- 加快长会话目录和任务中心的打开与搜索，滚动时继续显示任务。首次进入会话时避免重复连接处理和不必要的详情回读。
- Dawn 调度器识别已签收但未晋级的训练副本停判：核对 `evidence_receipt.json` 外层 `promote=false`、已认证 `signoff.json` 的未晋级标志、有序相异的两检查点 SHA256 及 pins/验包绑定，只返回 `hold / record_only`，不启动任务或放宽审批；旧零训练记录保持兼容。
- perf: 会话较多时，标签栏按可见范围渲染，保留完整历史、键盘跳转和正在编辑或拖动的标签。

## 9.1.1 - 2026-12-27
- 编辑并重新发送聊天消息后，迟到的回执会保留新输入的草稿。网络中断后确认已送达的消息会退出编辑，避免重复发送。
- 修复科研调度在冻结评测结束后仍等待旧回传票的问题。确认本轮回执和独立评审记录一致后显示已停判，不重复派发。
- 修复聊天侧栏切到当前会话后看不到已完成任务的问题。点击运行中任务可直达对应详情，后台页面暂停刷新计时，减少重复处理。 发送追加消息后若连接中断，先核对送达记录，减少重复发送。
- 命令面板输入 # 可翻页查找会话，断线时可原地重试。加载更多保留所选会话，快速换词取消过期请求，中文选词回车不再误执行命令。
- 科研负责人和独立评审共用主线实验、故障诊断与证据核验的分类说明。意见不一致时仍退回，不自动重试或启动任务。
- 任务中心可在打开会话后保留筛选，唯一匹配时按回车直达。修复按创建时间排序和查看归档时超过 200 条的历史遗漏，续页失败后可保留结果重试。
- 恢复工作台前明确提示重启影响并复查状态，修复助理断线时确认框迟到和编辑模型设置时输入丢失的问题。更新说明支持展开，版本读取失败时保留入口。小窗口和手机上更容易看清权限、会话、诊断和 Git 状态，也可以正常切换运行记录、阅读日志。

## 8.9.4 - 2026-12-27
- Dawn 冻结诊断送审后，工作台显示本轮复核状态和可核对的结果清单。
- Dawn 支持在前轮签收后优先执行一次正确中间状态注入和八题拟合诊断，独立复核、复算并隔离正式模型。
- 修复 Dawn 诊断目标超出交接页展示长度后无法复核的问题，保留在线摘要限制。
- Dawn 可对新证据缺失的成对诊断补交一次第六步原始回答复算，保留原裁定和完整复审。
- Dawn 调度器核对验线后的正式独立决定及临时副本拟合上限，缺失时保留停判。
- Dawn 已结轮的单次诊断按签收记录显示停判，避免误报等待旧轮回传。
- 重启助理和放弃模型配置前先确认，未绑定模型时保留草稿并引导配置。更新前优先显示任务影响，改进版本说明、长分支名、记忆操作和窄屏日志。

## 8.8.2 - 2026-12-26
- Dawn 在绑定诊断复核通过后，可从原始输出交叉核验计数，生成配对实验并在独立审批和空闲检查通过后启动一次冻结测量。

## 8.8.1 - 2026-12-26
- Dawn 可按实验回执交接下一轮，对暂停的方向从配对结果寻找新问题。调度器只派发独立审批通过的冻结实验，已由其他流程管理的任务保持原状。
- 启动器在窄窗口下按可用空间展示工作区与操作。点击桌面助理可直达对话，断线后可在原处重试。更新通知支持暂时收起，未绑定模型时提供配置入口，改进记忆、样本评审与辅助任务的窄屏体验。

## 8.7.4 - 2026-12-26
- Dawn 由独立评审根据证据判断研究方向，允许有新发现的复核继续。实验批次、方案或人工指示改变后，旧评审不能用于启动实验。

## 8.7.3 - 2026-12-26
- Dawn 科研方向路由绑定主指标、决策范围与反证；独立助理复核通过且排障未超限时才放行，同一子问题诊断与验证完成后或连续排障达上限时返回主线。
- 任务中心、简报和通知统一识别等待回复的会话，区分运行诊断与日常任务。在任务中心也能直接打开通知并返回原会话。修复旧进化入口跳转，减少后台轮询、会话及工具回执重复读取。
- 记忆与知识按日常用途分组，合并诊断和日志入口。简化 Agent 创建和高级配置，统一网络工具权限诊断，科研工作区默认展示概览并保留完整流程图。清理退役的进化界面，保留历史与审核功能，统一知识来源摘要。
- 更新前分项显示可能中断的任务并再次核对状态，新增版本变更摘要。个人助理引导首次连接、选择模型和返回对话，改进启动器、工作台、团队、记忆与设置在小窗口下的操作。

## 8.6.4 - 2026-12-26
- 任务中心新增工作简报，可按 12 小时、24 小时或 7 天回顾，筛选并复制待处理事项，追溯原会话。新清单回执显示完成比例。
- 个人助理可直达模型连接，启动器在更新前提示任务影响，版本页断线后自动重连，释放闲置空间使用单独的确认短语。

## 8.6.2 - 2026-12-26
- Dawn 主研可以根据已核验的证据选择下一步，人工改变计划后拒绝过时决策，断线恢复时只核对在途任务。
- Dawn 可核对本地合入版本，在任务空闲时更新，健康检查失败时回退并暂停同版重试。
- 个人助理支持用 /dawn 查询、指导、暂停和接管科研任务，修改前显示操作内容并等待确认。
- 团队启动任务时可按目标查阅团队知识、已采纳和驳回的实验并选择引用；科研账本自动汇总评审与证据清单，支持拟写下一轮草稿，历史目录会拦截跨来源同号覆盖。
- 顶栏和命令面板可直达任务中心，长会话查找支持继续加载更早消息。空闲工作台降低状态刷新频率，虚拟人活动按绑定的会话编号批量读取。
- Dawn 科研调度器可在同一会话安全续接一次。调度器在预留时和发送前核对控制权，遇到暂停、审批、限额、会话冲突或回执不明即停止，避免重复提交。
- 在对话中插入示例时可保留和撤销草稿。团队流程只显示一套成员栏，记忆库可由团队成员直接建库。设置支持按常用词查找，研究助手可直达模型配置。
- 工作台区分运行中和历史任务，通用助手提供日常示例，命令面板可直达模型和知识库。记忆清理分开释放空间和永久删除，人物暂停和实时更新中断时显示实际状态。

## 8.5.0 - 2026-12-26
- fix: 团队成员姓名或职责较长时，侧栏会省略超出宽度的文字，并为“同步会话”和“配置成员”保留完整的操作空间。
- feat: 可从团队流程直达科研账本，按需查看并复制交接摘要。前端和命令行共用只读接口，列出已确认的轮次、实验结论、包索引和下轮计划，缺失或过期的记录会单独提示。
- feat: 在团队主页打开原生流程设计器，历史实验目录按编号和证据来源检索，区分历史记录、待校验文件和正式实验包。
- feat: 团队科研标签与实验、迭代工作流共享实时账本，可按轮次和实验查找记录、查看自动回收进度，按需核对实验包中的日志、指标和检查点来源。
- 会话按工具回执显示执行结果，在没有输出或工具操作时可安全重试一次，通知集中列出待处理事项。Agent 新增能力模板、环境探测和可核对的工具草稿，公开搜索限制慢来源的等待时间并保留分析日期约束。
- Dawn 支持在任务安全点暂停和人工接管，重复指令或旧版本请求不会再次占用计算资源。
- 对话新增任务中心，可按状态筛选并从未完成清单生成续作草稿。团队新增跨 Agent 交接模板，支持带原因退回、独立复核和追溯每次交付。

## 8.4.2 - 2026-12-23
- feat: 新增 Dawn 有界自主科研循环 CLI 与服务，复用 R1 科研账本和 R3 只读作业状态，支持多臂并行、幂等提案登记、状态与下一步行动查询，以及独立审批和评审边界。

## 8.4.1 - 2026-12-23
- feat: msa2 AutoDL 抢卡桥接新增本机显式 `init --sub-user` 受信子账号模式，固定批次账号、job config/account 与 quote/plan 绑定，并将请求白名单限制为官方子账号接口和公共 region 接口。
- fix: 主账号继续使用原字段、原端点和原响应语义；子账号尝试计划仅在子账号模式下增加 `sub_user:true`，调度器按桥接真实重建结果核验。
- test: 覆盖子账号初始化/只读检查、单次创建、付款前模式与配置/账户/令牌/计划篡改拒绝、跨模式端点阻断、调度兼容及主账号回归，全部使用离线模拟。

## 8.4.0 - 2026-12-23
- test: 修复 R4 调度器 POSIX 实装回归夹具，确保私有工作目录权限不被测试参数重建覆盖、互操作测试复用既有 xvfb wrapper，并在符号链接路径下按规范化 resolve 结果校验组件默认入口。

## 8.3.4 - 2026-12-23
- feat: 新增 R4 msa2 单作业正式调度器 `scripts/research_r4_scheduler.py`，提供 `run` 与 `settle` 两阶段 CLI，基于已消费授权、原始报价、桥接批次状态和已接受订单生成强绑定 `binding.json`，串接真实 power `arm/stop/status`、msa2 client `claim/keepalive/submit` 与 transport `run_remote`。
- safety: 仅接受本地私有工作目录，成功/失败/取消/租约丢失/时间不足均在 finally 立即关机并回读状态，回读确认前不声明已停；传输预算不晚于预留关机时间，新建文件与提交锁存防止重放提交。
- billing: 默认走严格 `verify_settlement`，仅在 `first_observed_upper_bound` 且提供绑定 statement 与原始导出摘要的受信 `--billing-window` 文件时，按不早于创建请求、不晚于观测确认和截止时间的真实计费区间核验；精确停机时间、缺失依据、摘要不符或裁剪条目一律拒绝。
- evidence: 原始 `binding.json` 与 `shutdown.json` 保持不变，核验副本单独保存，回执 `schedulerAudit` 同时记录原始与核验区间、binding/shutdown 两种摘要、statement 规范化与原始摘要及窗口摘要。
- test: 新增纯离线 fake 正反回归与真实 power、billing、transport 三脚本接口互操作隔离测试，覆盖宽松账期正例、精确停机/无窗口/摘要/边界/周期/条目裁剪拒绝，以及原文件哈希不变审计。

## 8.3.3 - 2026-12-23
- feat: R4 在 Windows、启用且白名单仅 dawn 并配置后端端口时自动托管 Dawn 专用 msa2 通道，退出时回收 SSH 与本地监听并隔离通道异常。

## 8.3.2 - 2026-12-23
- feat: 新增 AutoDL 研究实例电源接口 `research_autodl_power.mjs`，提供只读 `status`、按批内期限设置并回读平台定时关机的 `arm`，以及仅立即关机并回读 `已关机` 的 `stop`。
- security: 严格校验 binding 与 b 的 `accepted/create` 订单、单卡、报价、UUID/机器号及页面原始行证据；只定位目标行，拒绝其它操作、未知状态、错误弹窗、已有弹窗、重复确认和核对期间实例变更。
- evidence: 成功回执为脱敏单行 JSON，`sourceSha256` 绑定实际只读行文本、解析字段与观测时间；关机回执带 `stoppedAtBasis`，明确区分 `platform_reported` 与首次观测停机时间的 `first_observed_upper_bound`。
- test: 新增纯本机 fake adapter 的标准库集成测试，覆盖动态期限、显式定时时间回读、幂等、错误弹窗、变更阻断、立即关机、断点回读、订单/绑定/原文不匹配与脱敏错误输出；不连接真实账号、浏览器或网络。

## 8.3.1 - 2026-12-23
- feat: 新增仅允许 Dawn 团队的 msa2 调度连接，支持独立令牌文件和 Windows 后台重连。工作台控制令牌只在笔记本使用。

## 8.3.0 - 2026-12-23
- feat: 新增科研任务的受信 SSH 有界传输与运行，上传已认领作业和实验资产，转发外部停止信号，下载并复验报告、日志与结果检查点。

## 8.2.4 - 2026-12-23
- feat: R4 新增离线 AutoDL 关机与已结算逐笔账单核验，严格核对作业绑定、账期覆盖、唯一明细、毫元精度、有效费率与授权上限，并生成供 `research_msa2_client.py --receipt-file` 使用的核验回执；不访问真实服务或官方账单 API

## 8.2.3 - 2026-12-23
- feat: 新增按团队启用的 Dawn R4 常驻验证接口。平台负责启动、续租、停机和恢复前日志核对，可读取观察记录、遥测、睡眠请求和检查点。默认关闭，仅运行 CPU 合成样本。
- feat: 新增独立 AutoDL 作业队列，沿用科研实验审批和结果送审。msa2 通过独立凭据认领、续租、报告失败或回传结果。平台接口不能租卡，付费须按批次另行确认。

## 8.2.2 - 2026-12-23
- feat: 新增仅走本机 loopback 隧道的 msa2 科研 AutoDL 非付费传输与租约续期 CLI，支持报价导出、claim、keepalive、submit 与 fail，含离线 fake 传输测试。实例准备、真实关机对账及停止信号中继仍由受信本地操作者负责。

## 8.2.1 - 2026-12-23
- feat: 新增 msa2 AutoDL 单卡调度桥 CLI，支持显式逐任务 init、严格有界 JSON、只读询价与精确计价、批次最高价披露与本地逐批授权。
- feat: 追加前台有界单次购买适配器 scripts/research_autodl_once.mjs，仅在显式 --execute-approved 且本地单次授权有效匹配时通过可信 lib.mjs run(mode:'buy', maxPolls:1) 发起一次尝试，不调用 job.mjs start / grab.mjs buy，不启动后台进程。
- security: start 在持久化 starting 并消费授权后才运行适配器。创建 POST 前复核计划/认证/config/pending 状态、实时标价和批准上限、单次 POST 闸门及 stop/revoke/有效期。超时、崩溃、pending、拒库存或部分完成均锁定为 unknown 并需人工对账，禁止重放。
- test: 使用纯离线伪造 Node 与 lib.mjs 覆盖默认阻断、未授权/过期/篡改/撤回、标价变化、重复 POST、并发与重启拒重放、超时不确定、模拟完成、多任务单卡、部分批次、拒库存与脱敏，确认零后台付费调用。

## 8.2.0 - 2026-12-23
- feat: 提供面向已开通实例的 Dawn 单卡执行器，校验平台作业、部署清单与显卡，限制执行时间并输出可核对的实验报告。实例关机和费用仍由调度方核实。

## 8.1.4 - 2026-12-23
- feat: 新增 Dawn R4 常驻运行时持久化控制面服务，提供期望有效版本与已加载版本分离、兼容清单校验、按 runtime 单调 fencing 的独占租约、离线语义事件幂等缓冲与 ack/重放、去重聚合遥测、受控检查点清单与安全保留/GC，以及可重启恢复的睡眠输出信号边界。
- fix (HIGH-1 加载 attempt 围栏): `begin_sleep_adoption` 每次持久化新的不可复用 `attempt_id` 与单调 `attempt_generation`，返回快照携带 `adoption_attempt_id`。`confirm_sleep_adoption` 的 `DawnSleepAdoptionReceipt.attempt_id` 与 `abort_sleep_adoption(..., attempt_id=...)` 必须匹配最新且仍为 `loading` 的 attempt；abort 后重新 begin 会生成新 attempt，旧 attempt 的迟到成功回执、旧 attempt 的 abort、错误或重复 attempt 均拒绝且不改变当前状态。新租约接管时未完成 attempt 标记 `superseded`，旧 epoch 无法再提交。
- fix (HIGH-2 加载中否决隔离): `resolve_sleep(decision="adopted")` 明确拒绝并提示使用两阶段采纳；仅尚未发起任何加载 attempt 的 rejected 可直接回到 awake。只要存在 adoption 或加载 attempt，`resolve_sleep(decision="rejected")` 将 attempt 置为 `recovery_pending`、写入持久恢复确认记录并保持 `consolidating + isolating`，不推定旧权重已恢复。普通观察、ack、遥测、状态更新在确认前全部拒绝。只有当前围栏持有者提交匹配 decision/attempt 且 loaded version、runtime_generation、parameter_epoch 与隔离前旧模型一致的 `DawnSleepRecoveryReceipt(outcome="cancelled"|"restored")`，调用 `confirm_sleep_recovery` 后才提交 awake；未知结果持续隔离，重启后可继续确认，恢复不推进 parameter_epoch。
- fix (HIGH-3 检查点生成绑定): 新增 `issue_checkpoint_generation_grant`，返回并持久化随机 `grant_id`，绑定 team/runtime/decision/request_digest/source_revision/checkpoint_id。consolidating 期间 `register_checkpoint` 必须携带匹配的 `generation_grant`，服务不再从当前 pending sleep 自动反推候选归属；同一 checkpoint_id 只能属于一个 decision，幂等重放不改绑，旧 decision 的迟到文件使用其他 decision 的凭证或试图重新签发凭证均以 `checkpoint_generation_bound_other_decision` / `checkpoint_generation_bound_to_other_decision` 拒绝。awake 旧检查点、generation/epoch 不增长或 session_revision 早于 sleep.source_revision 的候选均以 `stale_checkpoint_for_sleep` 拒绝，采纳前再次核对不可变绑定与恢复引用。
- fix (HIGH-4 GC ABA 与崩溃安全): 新增 `registration_token`（随机唯一）与 `registration_generation`（持久序列），与 `manifest_digest`、文件身份共同标识一次登记。GC 在事务外完成完整文件校验，最终写事务重新计算候选集，逐项比较上次实际验证的 token/generation/digest 并在 `DELETE ... WHERE` 条件中再次绑定；同 ID/同路径被删除后重新登记 replacement 时旧 GC 以 `candidate_set_changed` 失败重试，不能删除新清单或让新文件成孤儿。新增 `research_dawn_checkpoint_files` 以解析后路径规范 key 与 `(dev, inode)` 共同约束同一物理文件只能登记一次，覆盖跨团队、Windows 大小写等价与硬链接别名。GC 先在单事务内删除元数据并提交持久 orphan intent，再逐项核对所有权与文件身份后尽力 unlink；失败记录 attempts/last_error 留待同团队 GC 重试，任意崩溃点都不会留下指向缺失文件的有效元数据。
- fix (HIGH-5 历史迁移保守隔离): `SCHEMA_VERSION=4`。v1 库原子执行 v2/v3/v4 增量，v2 库执行 v3/v4 增量，v3 库执行 v4 增量；对 v1/v2/v3 全部历史 runtime 保留睡眠决议、审计、版本历史、检查点与隔离快照，但统一迁移为 `consolidating + isolating` 的隔离记录，不保留可直接写入的 awake/adopted。待确认隔离记录保存原 status、loaded version、generation、epoch、active sleep 与 legacy fencing epoch。退出隔离必须走两阶段 `begin_runtime_activation(mode="reload"|"restore_legacy")` -> 实际加载或恢复 -> `confirm_runtime_activation(attempt_id=..., receipt=DawnRuntimeActivationReceipt(...))`，确认才恢复 loaded 字段、awake 并清理 quarantine；遗留 pending sleep 在确认时转为 rejected 并清理 recovery ref。迁移与恢复均支持重启续作；v1 多清单共享同一物理文件时明确报 `ResearchDawnSchemaError` 并完整回滚。
- fix (复验3 HIGH-1 隔离恢复绑定): 隔离解除绑定不可变检查点登记身份（team/runtime/checkpoint_id/registration_token/registration_generation）、manifest digest、文件 SHA-256/size/path 与 legacy loaded 状态。`restore_legacy` 的 begin/confirm 均在事务外验证文件后在写事务内重新核对登记与文件身份；缺失、替换、错团队/错 runtime、摘要/清单篡改全部拒绝并保持 `consolidating + isolating`。`reload` 新产物激活成功会清空旧 `current_checkpoint_id`，不再留下指向缺失 legacy 文件的指针。真实 v1/v2/v3 -> v4 迁移均固化 binding 并可重启恢复。
- fix (复验3 HIGH-2 恢复再授权): `confirm_sleep_recovery(outcome="restored")` 必须携带并匹配睡眠前固化的旧 `loaded_version`、`runtime_generation`、`parameter_epoch`、`checkpoint_id` 与 `artifact_digest`；服务重新调用注入的 `DawnArtifactAuthorizer` 并验证旧检查点登记、manifest digest 与文件存在/哈希。授权撤销、摘要不匹配、authorizer 异常、文件缺失或重启重试失败时均保持 `consolidating + isolating`，不写 awake；无授权器独立模式仍执行服务自身登记与文件校验。
- fix (复验3 MEDIUM-1 迁移重载单调身份): 迁移后激活实际加载的 versionId/artifact digest/checkpoint 身份与 legacy loaded 不同时，强制 `runtime_generation` 与 `parameter_epoch` 严格大于旧值，并要求先发布旧租约后获取新的单调 fencing epoch；旧 epoch 不能再代表新权重写入。同版本身份的恢复仍可保留原 epoch，但必须走完整 activation 回执与文件/授权校验。
- fix (复验3 MEDIUM-2 最大序号缺口): `list_missing_observation_ranges` 与 `read_replay` 将 `2**63-1` 视为合法序号，尾部缺口使用 SQL 边界分支而非超范围 `end+1` 哨兵，默认 ack/重放不再构造超出 SQLite int64 的绑定参数；支持 MAX_INT64 单条、头/尾缺口、ack、分页与普通小序号缺口。
- fix (复验3 MEDIUM-3 健康租约只读快路径): `get_lease`、`get_active_lease`、`list_leases` 先走 WAL 只读快照；能按注入时钟确定未过期时直接返回，不争用写锁。快照显示可能到期时才进入 `BEGIN IMMEDIATE`，在同一写事务内用当前注入时钟复核并持久不可逆 `ended_at_ms/end_reason='expired'`，保留检查与到期标记同事务及回拨不可复活保证。
- fix (租约时钟回拨竞态): 所有租约写入在 `BEGIN IMMEDIATE` 持锁后用注入时钟判断当前到期；观察到期时撤销业务 savepoint，并在同一持锁事务内持久写入不可逆 `ended_at_ms` / `end_reason='expired'` 后提交。过期观察与持久标记之间不再存在锁外窗口，回拨注入时钟不能让旧 epoch 的 renew/heartbeat/ack/观察/遥测/睡眠决议/状态更新复活；`get_lease`、`get_active_lease`、`list_leases` 观察到到期也会落盘标记；新 epoch 仍完全按注入时钟计算 acquired/expires 时间。
- fix (MEDIUM/LOW): 提供可选 `DawnArtifactAuthorizer` Protocol 或可调用注入，按 team/model 复核 desired、loaded、sleep checkpoint 与隔离激活目标的 R3 versionId 和 artifact digest，未注入时保持独立运行，不 import R3 service。检查点路径逐段拒绝 symlink/Windows reparse point，打开后核验 `O_NOFOLLOW`（POSIX）与 dev/inode/size/mtime/path_key，写事务内做短复核。遥测全部整数字段在事务内做 MAX_INT64 溢出检查，越界整批回滚且不登记 batch。`read_replay` 使用 `LIMIT page_limit + 1` 只读当前页并仅按本页行计算 missing_ranges；`list_missing_observation_ranges` 改为 SQLite 窗口缺口查询并按 limit 分页。大文件 SHA-256 在 SQLite 写事务外完成，写事务内只做租约、状态和文件身份短复核，避免长时间阻塞其他 runtime 心跳。修复 `Self` 与 traceback 类型标注。受控 checkpoint root 在 POSIX 校验归属当前用户并设为 0700。
- fix (复验4 HIGH-1 摘要语义分离): 将 R3 模型产物摘要（`artifact_digest`/`loaded_artifact_digest`/`target_loaded_artifact_digest`/`target_artifact_digest`）与检查点文件 SHA-256（`sha256`/`checkpoint_sha256`/`target_checkpoint_sha256`）分列持久化，并贯穿 runtime loaded 状态、checkpoint manifest/行、sleep adoption attempt、recovery target/confirmation、quarantine 与全部回执。`DawnArtifactAuthorizer` 每次只接收模型产物摘要；检查点完整性只比对不可变登记、generation grant 与实际文件 SHA。注入授权器时模型摘要缺失以 `artifact_digest_required` 拒绝，不猜测旧值；`register_checkpoint` 拒绝模型摘要等于检查点文件 SHA。
- fix (复验4 HIGH-2 提交边界授权): `report_loaded_version`、`begin_runtime_activation`、`confirm_runtime_activation`、`register_checkpoint`、`begin_sleep_adoption`、`confirm_sleep_adoption` 与 `confirm_sleep_recovery(restored)` 在慢速文件、登记与回执身份校验完成后进入写事务，并在 `before_commit` 最终复核版本、摘要、attempt、generation/epoch 与隔离目标；若授权器提供 `authorize_artifact_guard`，则在 guard 覆盖下执行最终授权、R4 写入及提交。任何撤权、目标漂移、authorizer 或 guard 异常均回滚并保持 `consolidating + isolating`。
- fix (复验4 HIGH-3 v3 等待恢复迁移): 使用真实 `c01c58083` v3 服务建库 fixture 验证升级。v3/v4 -> v5 识别所有真实 `awaiting_confirmation` 恢复状态：旧登记绑定与检查点身份完整可信时回填 recovery target，可用旧回执恢复；缺失、篡改、模型摘要未知或授权不足时转成受围栏隔离并绑定可验证检查点，禁止直接恢复，仅在当前租约围栏及文件/授权充分时允许 reload/restore 解除隔离；重启后继续保留隔离并可重试。
- fix (复验4 MEDIUM-1 未知摘要身份变化): 仅当模型产物摘要非空且相等时才复用同版本 generation/parameter_epoch/fence；摘要未知（含旧 v1 迁移）按产物身份变化处理，强制 `runtime_generation` 与 `parameter_epoch` 严格递增并轮换 fencing epoch，旧 epoch 写入被拒。
- fix (复验4 MEDIUM-2 租约旧快照回拨): `get_lease`、`get_active_lease`、`list_leases` 在只读快照中观察到的旧租约过期时间，仅对租约 id、fencing epoch 与 expiry 仍匹配的旧租约沿用；升级写事务时若旧租约已释放且新 epoch 已建立，绝不把锁外旧时间套给新租约。时钟回拨不会把健康新 epoch 标成 expired，旧租约也不能复活。
- api (调用顺序): 1. `request_sleep(...)`；2. `issue_checkpoint_generation_grant(...)` 取得凭证；3. `register_checkpoint(..., manifest=..., generation_grant=grant)`；4. `begin_sleep_adoption(...)` 保存返回的 `adoption_attempt_id`；5. 运行实例真实加载；6. 成功时 `confirm_sleep_adoption(..., receipt=DawnSleepAdoptionReceipt(attempt_id=..., ...))`。加载失败或操作员取消但未否决睡眠时调用 `abort_sleep_adoption(..., attempt_id=...)`，runtime 保持 consolidating 并可重新 begin；7. 加载中决定否决时先 `resolve_sleep(decision="rejected")`，再等运行实例确认取消或恢复旧模型，调用 `confirm_sleep_recovery(..., receipt=DawnSleepRecoveryReceipt(attempt_id=..., decision_id=..., outcome="cancelled"|"restored", loaded_version=旧模型, runtime_generation=旧值, parameter_epoch=旧值))`；`outcome="restored"` 还必须提供旧 `checkpoint_id` 与 `checkpoint_sha256`，并核对已固化的模型产物 `artifact_digest`（未知时不得猜测或绕过授权）。迁移隔离 runtime 走 `begin_runtime_activation(mode="reload"|"restore_legacy")` -> 真实重载或恢复 -> `confirm_runtime_activation`。
- schema: `SCHEMA_VERSION=5`。v1/v2/v3 库均在单个 `BEGIN IMMEDIATE` 中原子完成后续增量，v4 库执行 v5 增量并保留决议、审计、版本历史、检查点与隔离状态；v4 新增 quarantine legacy fencing epoch、不可变 quarantine checkpoint binding 与 sleep recovery target。v5 新增模型产物摘要列/目标字段并修复旧记录：可信旧绑定回填 recovery target 与 quarantine 检查点身份，无法证明的旧 `artifact_digest` 若实为检查点文件 SHA 或来源不明则清为未知，真实 v3 `awaiting_confirmation` 恢复库按可信度回填恢复目标或转入受围栏隔离；重启可继续恢复或隔离重载。旧库里的 awake/adopted 活动状态迁移后仍进入待确认隔离态，需要当前租约围栏下的激活回执或恢复协议确认旧模型后才重新开放普通写入。
- boundary: POSIX 上校验 checkpoint root 属主并设为 0700，Windows 未通过标准库强制收紧目录 ACL；检查点登记后按不可变文件假设处理。最后一次 lstat/身份复核到 `unlink` 之间的跨平台 TOCTOU 窗口标准库无法彻底消除，已通过服务专属目录权限、写事务内来源身份复核、GC token 比较与 metadata-first orphan 协议收窄；Windows 大小写与硬链接回归在宿主能力允许时执行。`list_missing_observation_ranges` 的返回数量受 limit 限制，但 SQLite 窗口查询仍需读取调用方指定的 `[from_sequence, through_sequence]` 区间，调用方应翻页收紧上界，末区间到达 `2**63-1` 即无下一页；`read_replay` 不调用该全区间查询。健康租约查询走只读快照不争用 WAL 写锁，可能到期时才升级写事务；其他写入仍可能在其他短写事务期间等待 `busy_timeout`；GC orphan intent 只在后续同团队 GC 调用中重试清理。R3 授权核对依赖产品接线注入真实 adapter，独立单测未注入时按版本控制面自身数据工作。
- boundary (R3/R4 线性化契约): R3 与 R4 各用一个 SQLite 库，无法共享同一原生事务。线性化契约要求授权器实现 `authorize_artifact_guard` 时，其 guard 覆盖期间对应 R3 有效版本不可被撤销或切换；R4 在 guard 内完成最终授权、写入并 `COMMIT`，真实 R3 切换只能发生在提交之后。若未提供 guard，提交前复核已将窗口压到最小，但最终授权返回到 R4 `COMMIT` 之间仍存在跨库残余并发窗口，不能靠放宽版本或摘要授权来掩盖。
- test: R4 定向测试 51 项通过（保留原 40 项并新增 11 项真实回归），R3 Dawn worker、批量服务与登记服务相关回归 37 项通过。新增覆盖真实 R3 注册表发布 v1、模型权重摘要上报、新 SHA 快照登记、睡眠采纳/恢复及错摘要/错检查点 SHA/篡改拒绝，真实 R3 `promote_candidate` 切换在授权后发生与 authorizer 故障均保持隔离，带真实 R3 写锁 guard 的恢复先提交 awake 再允许切换；真实 `c01c58083` v3 建库两组 `awaiting_confirmation` 的可信恢复、缺失/篡改隔离与重启重试；无摘要同版本迁移强制轮换 generation/epoch/fence；双 SQLite 连接并发与时钟回拨覆盖 `get_lease`/`get_active_lease`/`list_leases`，新 epoch 保持健康且旧租约不复活。保留原隔离恢复、摘要与异常/重启、MAX_INT64 缺口、健康租约 WAL 写锁与 v1/v2/v3 升级回填覆盖。

## 8.1.3 - 2026-12-23
- feat: expose the research R3 batch worker, Dawn CPU fixture runtime, model registry, independent review, and atomic promotion/rollback through the product API and lifespan
- fix: keep deactivated research R3 workers revoked across runtime ticks and restarts and expose the lead-only worker deactivation API
- fix: continue Research R3 background ledger reconciliation across succeeded job pages so unsynced jobs beyond the first page are retried automatically
- feat: add a supervised resident Dawn CPU synthetic fixture runner with durable journal recovery and cancellation.
- fix: bind resident recovery steps to Dawn receipts, enforce atomic workspace ownership and strict protocol limits, and make cancellation, timeout, reclamation, and replay watermark APIs deterministic.
- fix: close the second resident Dawn review findings while keeping the identity boundary `real_ling=false`, `synthetic_fixture=true`: recover subsequent wake receipts after neural-before-runtime faults (including restarts after the recovery record), bind every material/wake receipt to its unique Dawn neural post-state transition, replay unprojected durable journal gaps before live frames, stop idle timers after normal process exit, enforce the declared event budget, apply and verify exclusive workspace ACLs and custom stop-file reuse, require the exact unforgeable writer lock for journal repair, retain spawned-process ownership through failed reclamation, and serve bounded journal pages plus applied watermarks from a durable index without scanning the full prefix.
- fix: close the third resident Dawn review findings: recover Dawn's exact pending/final generation-publication hardlink pair under the journal writer lock and reset only a proven-uncommitted initial head, prevalidate complete workspace trees before handle-bound Windows DACL updates, preserve generation-scoped process ownership across start/terminate interleavings, cap durable callback compensation at the ready watermark, rebuild index entries that disagree with authoritative journal line boundaries, stop idle timers once the child exits, and return a structured stop result before the first ready frame.
- fix: close the fourth resident Dawn review findings: make generation-publication recovery retryable across repeated crashes by resetting only the proven-uncommitted session before unlinking pending, bind first Windows DACL changes to the pinned handle without automatic child propagation, preserve session-owned workspace locks when terminate races a launch handoff, encode literal SQLite paths with reserved URI characters, and close index descriptors when authoritative journal validation raises.
- fix: close the fifth resident Dawn review findings: coordinate pending and session termination ownership before signaling so explicit stops inherit safely across launch handoff without masking real nonzero exits, and keep Windows-only SQLite URI prefix assertions conditional while retaining cross-platform database behavior coverage.

## 8.1.2 - 2026-12-23
- feat: 新增 Dawn 科研平台 R3 批处理作业与内容寻址产物服务，提供不可变作业规格、幂等创建、双 Worker 并发认领、租约 TTL 与 epoch fencing、终态约束、产物校验清理及 R1 账本公共 API 显式同步。
- fix: 补强批处理验收覆盖，修复产物快照字段校验、哈希参数类型校验及租约身份与终态 SQL 不可变约束。
- feat: 接通 Dawn 科研平台 R3 协调器，把 R1 已批准实验、不可变批处理作业、Worker 注册认领与心跳租约、真实 Dawn 合成 CPU fixture 固定步数执行和断点续跑、内容寻址产物、独立评测评审与模型注册表候选晋级串成可重试闭环。
- fix: 长耗时执行期间自动续租；租约失效时取消并终止真实 Dawn 子进程，按作业互斥并用分块事务备份、回滚或确认已发布工作区，防止重复 Worker 并发写入、部分写入被当成结果或父进程中断后无法恢复。
- fix: 收紧训练配置与产物 kind 校验，按 keyset 分页定位超过 500 个作业后的操作，并在 SQLite 连接完全关闭后再采集最终数据库与快照哈希。
- test: R3 定向测试 47 项与 R1 账本回归 18 项共 65 项通过，覆盖真实合成 CPU fixture 两块 2+1 步续跑与重开核验、短租约续期、旧 epoch 拒绝、发布失败回滚、父进程中断恢复、产物篡改拦截、自评自审与否决、并发晋级单胜者及跨账本故障重试。
- feat: 新增真实 Dawn 固定步数 CPU fixture 批处理执行适配器，由父进程隔离启动 Dawn venv 子进程，精确执行指定步数并校验持久化状态、SQLite 与快照恢复证据。
- feat: 新增 Dawn 科研平台 R3 模型注册表服务，提供不可变候选版本与兼容元数据校验、独立评测报告、独立评审、科研负责人决定、文件哈希实核后的原子晋级与历史合格版本回退，以及完整版本谱系、状态历史和审计事件。
- test: 覆盖产物缺失/哈希与大小不符/兼容元数据冲突、自评与自审、错误角色与自批、否决不改指针、并发晋级单胜者、事务回滚、原子回退、重启恢复及 R1 公共 API 实验绑定。

## 8.1.1 - 2026-12-23
- feat: 新增 Dawn 科研平台 R2 科研知识流服务，提供团队角色与实时 ACL/MemoryPolicy、内容寻址原始快照与脱敏派生文本、可重建检索索引、提案审核与不可变正式版本，并幂等投影 R1 发件箱及实验评审/决定内部证据。
- fix: 修正科研知识流快照的单次实体解码与线性清洗脱敏扫描，收紧回滚快照清理写锁竞态，并拒绝无法由单个分块完整包含的引文。

## 8.1.0 - 2026-12-22
- feat: 新增 Dawn 科研平台 R1 可靠科研账本最小内核，以 SQLite 单事务提交项目/轮次/实验规格状态、领域事件、事务发件箱与幂等结果，并通过定向测试验证权限、并发、回滚与重启恢复。

## 8.0.4 - 2026-12-21
- fix: Windows 上旧桌面包持续被占用时保留原包，从独立目录启用已验证的新包，重启后继续使用。

## 8.0.3 - 2026-12-21
- fix: 引导 Agent 主动保存已确认的长期规则，在后续对话中检索、核实并使用个人知识。

## 8.0.2 - 2026-12-21
- fix: 分离个人知识写入和团队治理权限，修复同名私库的索引冲突并升级个人助理默认配置。

## 8.0.1 - 2026-12-21
- fix: 修复普通会话和个人助理的私库写入、检索与长文续读，阻止归档库接收新来源，并按实际授权及索引状态显示知识库健康信息。

## 8.0.0 - 2026-12-21
- fix: 主动验收普通任务后消费对应轮次仍在排队的回执，避免重复唤醒，保留其他消息。

## 7.9.4 - 2026-12-21
- fix: 普通会话按 Agent 绑定的策略标识加载协作和改进工具，兼容内嵌默认模板。

## 7.9.3 - 2026-12-21
- fix: 取消独立的监督进化和自进化入口，归档旧系统角色与团队，普通 Agent 通过会话任务协作改进和复核，保留历史证据。

## 7.9.2 - 2026-12-20
- fix: 个人助理区分知识库和中央来源编号，核对物理行数，按保存差异汇报团队改动，明确目录查询范围及资产续页参数。

## 7.9.1 - 2026-12-20
- fix: 显式原路回信沿用通信线程，避免自动回复再次唤醒对方。

## 7.9.0 - 2026-12-20
- fix: 会话协作按来源会话持续双向通讯，忙时安全插入或排队，补齐六个进化角色的通讯工具。

## 7.8.4 - 2026-12-20
- fix: 个人助理配置团队时核对正式提案的来源登记要求和核验人员的条目维护职责，全文读取不再把文件末尾换行多算一行。

## 7.8.3 - 2026-12-20
- feat: 会话按任务直接派遣、补充指令、收取结果和验收清理，移除子对话入口和委派参数。

## 7.8.2 - 2026-12-20
- fix: 个人助理配置团队时交叉核对科研分工与知识审批流程，按本轮完整文件回执检查来源统计，回读时列明验证窗口和数量。

## 7.8.1 - 2026-12-20
- fix: 个人助理在上下文压缩后保留本轮管理回执，区分不同请求。团队配置核查本轮指定原文与审批职责，明确群聊查询参数，修复资产分页回读丢失边界空白。

## 7.8.0 - 2026-12-20
- fix: 个人助理配置科研团队时核对成员职责、对照定义与验证样本，区分单项不通过与整体停止。知识库目录明确标注分页上限的调整来源。

## 7.7.4 - 2026-12-20
- fix: 个人助理配置科研团队时提示核对原始对照、阈值和首条提案来源。知识库目录查询超过单页上限时按上限返回，明确实际页大小与续页位置。

## 7.7.3 - 2026-12-20
- fix: 插入消息时复用首屏大小的会话窗口，同轮工作段保持原位，展开过程时只在时间线展示实时思考。

## 7.7.2 - 2026-12-20
- fix: 对话插入回执沿用稳定提交标识，避免重复粘底和无关历史行刷新。桌面手动重建沿用人工重启流程，保留自动更新的空闲保护。

## 7.7.1 - 2026-12-20
- fix: 个人助理检查更新时，已撤销登记且有完整结束回执的历史派遣和明确从未提交的记录不再阻塞空闲判断。派遣状态异常、仍待审批或无法核实的任务继续阻止自动更新。

## 7.7.0 - 2026-12-20
- fix: 长会话中插入文本时先通知当前回答停流，再加载会话详情，减少旧回答继续输出的时间。

## 7.6.4 - 2026-12-20
- fix: 对话中途插入新指令时，已显示的原文按流式分段保留，避免末尾文字在回执到达时缩回或移动。

## 7.6.3 - 2026-12-20
- fix: 个人助理从桌面主进程核实项目状态，在版本切换期间对团队和成员目录做短时复查，重启结果未确认时保留原请求编号并阻止重复重启。

## 7.6.2 - 2026-12-20
- fix: 生成正文时插入新要求可以在当前轮转向，保留已输出的内容。长会话复用已折叠和分段的历史消息，减少刷新时的重复计算。

## 7.6.1 - 2026-12-20
- fix: 个人记忆可主动检索，替换偏好保留类型。会话读取出错可重试，压缩保存失败保留原文。损坏的知识库登记拒绝覆盖，其他库仍可查看。

## 7.6.0 - 2026-12-20
- fix: 插入消息在长文分段时保持可见，历史对话不再把已保存的思考段作为新记录重复展示。

## 7.5.4 - 2026-12-20
- fix: 个人助理创建的自定义团队和群聊可从目录查到，完整保存团队说明与目标并核对更新结果，区分尚无知识目录与元数据异常，提示成员占用和翻页方式。

## 7.5.3 - 2026-12-20
- fix: 修复流式思考在结束和回放时重复出现的问题，保留各个独立思考段。

## 7.5.2 - 2026-12-20
- fix: 修复连续插入消息时漏发或误发旧草稿的问题，并保留每段对话各自的折叠状态。

## 7.5.1 - 2026-12-20
- fix: 对话执行时按时间顺序展开，完成后折叠过程并单独显示最终答复，修复回放时进度遮挡答案的问题。

## 7.5.0 - 2026-12-19
- fix: 个人助理电脑操作不再被旧提示要求先在电脑操作栏授权或逐次确认；模型可按需直接指定窗口并观察操作，同轮观察凭据的有效期从 90 秒延长到 10 分钟，避免慢模型思考后误报过期（仍保持一次性、同轮绑定和操作前窗口指纹复核）

## 7.4.4 - 2026-12-19
- fix: Launcher 个人助理自主模式（full_access）现在同时作用于助理自身会话的工具调用、原生沙箱和文件访问范围，不再对 `cli_tool`/`exec_command` 等逐次弹出审批，也不再被 workspace_write 沙箱挡住桌面文件；任务与外部委派权限档保持原有钉死规则

## 7.4.3 - 2026-12-19
- fix: 工作台个人助理会话支持通过隐私附件入口和 `secret_request` 提醒添加隐私凭据；新增按会话绑定的后端暂存接口与严格输入/响应校验，明文只进入进程内存且不回显到响应、错误、日志或会话状态，普通会话与只读/归档会话一律拒绝

## 7.4.2 - 2026-12-19
- fix: 启动恢复按回合/队列行来源仅恢复普通用户输入（外部任务自身回合与机器通知行继续拦截）；团队蓝图与旧版财务综合会话不再误判为外部任务；虚拟人/陪伴会话的重试、继续与控制交回返回各自冲突语义并明确区分不支持的会话归属
- fix: retry/regenerate/edit-resubmit 的 409 统一携带 `X-Vibelution-Error-Code`；工作台把 `session_owner_unsupported` 归为服务端拒绝并展示托管提示；Launcher/Electron 远程错误映射为 409 `assistant_session_owner_unsupported`，个人助理对托管会话的发送、继续与控制交回按明确拒绝提示且不进入未知结果锁
- fix: 会话详情投影识别仍由活着的其他后端持有的 chat_turn 工作轮快照，不再把跨进程运行中的轮次误判为残留并清理

## 7.4.1 - 2026-12-19
- fix: align chat read-only gating, writable archive continuation, rename availability, and CLI launch visibility with backend session rules

## 7.4.0 - 2026-12-19
- fix: 工作台外部任务审批先核对绑定预览与完整参数，再按已验证 revision 批准/拒绝/取消并落账任务记录；个人助理参数无法核对的审批保持禁用、只保留拒绝后重新发起。

## 7.3.4 - 2026-12-19
- fix: 外部任务会话里的普通用户轮次不再沿用外部任务身份限制工具审批和 Launcher 工具授权；用户排队可越过系统回传继续发送，工作台右侧子会话入口也可正常创建

## 7.3.3 - 2026-12-19
- fix: 工作台打开个人助理派遣的外部任务会话时可正常发送、排队、编辑和重试用户消息；仅外部任务自身轮次继续校验任务身份与审批绑定

## 7.3.2 - 2026-12-19
- feat: 个人助理宿主独占运行时漂移维护：只读探测主项目后端代码落后，在 `full_access` 与 operator 档下经既有 `project_lifecycle` 通道预约非打断重启，等待空闲并带确定性请求编号、回执核对、退避与次数上限；状态在 `GET /api/assistant` 的 `runtimeMaintenance` 可观测，不新增模型工具或 Electron 独立巡检。

## 7.3.1 - 2026-12-19
- fix: 工作台打开个人助理派遣的外部任务会话时禁用输入框并提示到个人助理继续对话，避免发送后才被后端拒绝；运行中的任务仍可在工作台停止

## 7.3.0 - 2026-12-19
- 修复个人助理平台清理与分支清理审批配套：补齐清理总览/计划/执行的审批摘要与前端动作名称、操作说明和目标范围预览，使参数正确的清理执行动作在“执行前询问/常规自动”档位可正常核对并批准；所有管理工具审批在参数无法核对时由服务端统一拒绝接受（仍可拒绝或取消）；清理计划参数说明明确 older_than_days 仅 quarantine_expired 可为 0、其余类别至少为 1。

## 7.2.4 - 2026-12-19
- fix: 深度思考内容超过 1200 字直播窗口后，右上角生成速度计速器一直停在 “— tok/s”；改用完整内容长度继续统计滑动尾窗的生成进度

## 7.2.3 - 2026-12-19
- 个人助理平台清理新增会话、Agent 与日志分析清理：总览增加归档/失效会话、已归档 Agent、日志分组占用等分析摘要，清理新增已归档会话（原生删除后工作区隔离 7 天）、失效会话目录记录（只删目录行）、已归档 Agent（经原生不可恢复 purge）与旧日志文件四类；活跃会话、受绑定/任务引用/有子会话的会话、受保护或 active Agent、正在写入的活动日志流与测试类标题自动删除均被硬保护，执行需要项目后端在线并经原生审批。

## 7.2.2 - 2026-12-19
- fix: 对话页流式运行与会话切换卡顿：稳定翻译函数引用，缓存回合项合并、文本清洗与工具 JSON 解析结果，并把滚动跟随的几何测量收进合并动画帧

## 7.2.1 - 2026-12-19
- fix: 个人助理平台清理总览与计划先做低成本死亡证明，只对确证死亡的实例目录遍历文件树，并放宽清理动作工具超时，避免旧实例较多时总览超时

## 7.2.0 - 2026-12-19
- fix: 会话 composer 上方的工具审批卡放大标题、徽标、提示与按钮字号并放宽内边距，命令行预览与快捷键提示不再挤在一起

## 7.1.4 - 2026-12-19
- feat: 个人助理平台清理新增项目桌面壳暂存、运行控制面旧回执和终态工作运行快照三类，均为直接删除且隔离区仍只用于项目快照与已删除会话残留

## 7.1.3 - 2026-12-19
- fix: 团队组织画布按角色区分成员，突出选中节点的交接关系，并在右栏显示详情。科研团队的默认长链分行展示，阶段详情可展开，保留手动布局和原始节点坐标。

## 7.1.2 - 2026-12-19
- fix: 会话折叠后的工作摘要与处理记录排到最终回答下方；展开、需要关注或回答流式输出时仍保持在回答上方

## 7.1.1 - 2026-12-19
- fix: 流式会话在内容宽度稳定窗口内收到跟随请求时延迟重试，避免滚动停在中途。

## 7.1.0 - 2026-12-19
- fix: 扩大实例存储回收证据来源，并将未知 PID、在册 worktree 与注册表根纳入保护，避免回收存活实例的存储。

## 7.0.4 - 2026-12-19
- feat: 会话消息窗口合并超过一帧时上报浏览器遥测（两秒内最多一次）

## 7.0.3 - 2026-12-18
- fix: 代码索引新鲜度判定把空文件（大小为 0）当作有效记录，不再每次都重建索引

## 7.0.2 - 2026-12-18
- fix: 团队工作流成果 JSONL 含非法 UTF-8 时按存储损坏报错，保留原始字节

## 7.0.1 - 2026-12-18
- fix: 关键信息提取只读取文本内容块，图片地址等非文本内容不再进入摘要和工具结果

## 7.0.0 - 2026-12-18
- fix: 财报导出 docx 时有序列表按顺序编号，被其它内容打断后重新从 1 开始

## 6.9.4 - 2026-12-18
- feat: 个人助理新增按需平台清理工具 `platform_cleanup_overview` / `platform_cleanup_plan` / `platform_cleanup_execute`，由助理在对话回合中主动判断并制定执行计划（无后台定时巡检），覆盖旧前端构建、运行现场日志包、项目快照、热重启失败包、桌面壳旧包与 staging、已删除会话残留、已确证死亡实例存储及到期隔离区；硬门保护归档/活跃会话、当前构建与运行现场、存活实例和链接，计划指纹一次性执行并写清理账本

## 6.9.3 - 2026-12-18
- fix: 修复会话切换后顶栏不断累积重复 Codex 启动按钮的问题（消除会话操作区子元素的重复 key）。

## 6.9.2 - 2026-12-18
- 修复新会话粘贴图片时出现的「上传失败，可重试」误报：temp-session 阶段先跳过预上传，拿到真实 session id 后再自动补传。

## 6.9.1 - 2026-12-18
- feat: 重做个人助理模型选择器，只展示已启用服务商，当前服务商置顶折叠、最近使用、固定搜索与模型设置页脚一并更新。

## 6.9.0 - 2026-12-18
- fix: 工作台会话对个人助理派遣任务产生的审批禁用批准并提示到个人助理审批卡处理（仍可拒绝）；Launcher 派遣审批在读取完整操作期间显示加载标题，不再误显示「本次操作暂不能批准」。

## 6.8.4 - 2026-12-18
- Launcher 派遣任务在目标 Agent 为完全访问权限时跟随该权限档自动放行非红线调用，红线工具仍需确认。

## 6.8.3 - 2026-12-18
- 修复在禁止 job breakaway 的 shell 中调度 Launcher 刷新/预构建助手时报 WinError 5 导致预构建起不来的问题：保留 breakaway，被拒后降级为同 job 内启动。

## 6.8.2 - 2026-12-18
- ci: 恢复推送与 PR 的 Vitest 与 bundle 预算门禁，并修正个人助理模型绑定样式的字号 token。

## 6.8.1 - 2026-12-18
- fix: 迁移前端批次中非测试、非 design 文件的静态中文无障碍标签（aria-label / title / placeholder 及相邻 ariaLabel），英文界面不再暴露中文无障碍名称，并为受影响测试补充英文场景断言。

## 6.8.0 - 2026-12-18
- fix: 命令面板补齐提示词、工具、技能、日志、用量和 Git 六个已有路由入口，搜索对话框声明 aria-modal；会话搜索结果总数按已加载条数和合并后的 Agent 直连会话保底，修复显示 51/50 与空尾页把总数归零的问题。

## 6.7.4 - 2026-12-18
- fix: 窄屏下团队工作流模板网格改为单列并收紧内边距，标题自然换行且步骤计数保持不拆行
- fix: 窄屏下共享页头切换为纵向单列、操作区可换行占满整行，保留桌面双列布局与 hideIntro 行为
- fix: 窄屏下配置设置模型页移除排除规则并按侧栏、主区纵向堆叠，修复侧栏搜索框被主卡片遮挡与固定高度裁切
- fix: 信息提示与术语帮助按钮保持原图标大小，桌面命中区提升到 32×32，窄屏提升到 44×44
- fix: 对话工作台补充屏幕阅读器可读的 h1，保留会话标题 h2

## 6.7.3 - 2026-12-18
- perf: 首包 CSS 壳排除已由 memory/Teams/Agents 路由样式条目覆盖的 VUI 子树，减少主样式表体积；聊天工作台将流式探针与帧绘制遥测、会话搜索、重跑文件选择对话框、工作台对话框与群聊面改为按需懒加载，降低 ChatCodingRoute 首屏脚本体积。
- perf: 会话视图将文件回显、文件回退对话框、查找条、分支对话框与轮次导航改为按需懒加载，降低 ConversationView 路由分块体积。

## 6.7.2 - 2026-12-18
- feat: 新增轻量 VUI Toast 与共享剪贴板 helper，复制回答、选区、Markdown 代码与会话链接失败时显示可见错误提示，并补齐 Markdown 代码块控件中英文标签

## 6.7.1 - 2026-12-18
- DeepSeek 官方预设的思考强度档位改为 low/high/max，与官方 Thinking Mode 文档一致（原先走协议族默认只剩 low/medium/high，且 medium 会被上游映射为 high）。
- 修复未打包（unpackaged）桌面壳下「重启更新」反复提示有更新的问题：桌面壳换版判定只在打包壳（壳内冻结后端源码）时比较构建 provenance commit，未打包壳改用 `shellStale` 内容哈希作为唯一依据，避免每次提交后 commit 指针滞后不断触发换壳。

## 6.6.4 - 2026-12-18
- feat: 长任务运行期进度可见化：过程区表头常驻阶段、每秒已用时长与去重工具调用次数，折叠态新增当前工具/实时思考/重试活动行（无动作时不重复阶段）；流式计时起点跨帧保持稳定；工具组显示运行目标与完成耗时，压缩检查点改为轻量 chip 并隐藏低收益跳过行。

## 6.6.3 - 2026-12-18
- fix: 实时思考反馈归一化保留有界尾部窗口与原始长度，turnItem 下发最多 1200 字符的尾部正文并在截断时携带 `contentTruncated`/`contentLength`，展开不再冻结在前两行摘要。

## 6.6.2 - 2026-12-18
- fix: 个人助理配置与设置写操作统一纳入原生审批：用户名、壁纸、助理/对话偏好、模型新增与修改、头像/背景图片选择和 Launcher 主题设置经 manage 执行，action_tool 直接写被拦截；审批摘要与助理指引同步更新。

## 6.6.1 - 2026-12-18
- feat: Launcher 个人助理的 15 个开发/调试工具改为按需懒加载：默认模型请求不再携带它们的完整 schema，新增 Launcher 专用目录工具 `personal_assistant_dev_toolbox_tool`（index 查看目录、load 激活本轮子集）；未加载工具的猜测调用在 ToolExecutor 之前被拦截，加载仅对本轮后续模型迭代生效且不扩大授权，写入与执行仍走原生授权和审批。启用范围限定为 Launcher 个人助理进程，普通 Agent、默认会话 Agent、知识管理员与 Workbench 个人助理行为不变。

## 6.6.0 - 2026-12-18
- 并入服务器 msa2/main 的四个修复：授权会话可越过验证继续自主执行并标记停滞轮次；个人助理可分页汇总跨项目运行巡检（include_overview）；修复服务商启用状态透传避免可用模型被隐藏；运行巡检修复同名运行翻页漏查与无效页面污染。
- feat: 个人助理会话快照改用人工审阅的精简项目规则（`core/core_prompt/AGENTS.personal_assistant.md`），仅对 canonical `personalAssistantProfile=personal_assistant_v1` 替换快照中的 AGENTS 内容并记录 profile 版本；旧个人助理快照自动重建一次，普通 Agent 快照保持完整 AGENTS 与内容哈希不变，受理时捕获同一 profile 快照。
- test: 同步修正过期的核心提示词 token 预算断言（5650→5900，覆盖已合入的两条规则预算，当前实测 5841）。

## 6.5.3 - 2026-12-18
- perf(frontend): 回读消息合并改用结构化内容比较与弱引用投影缓存，按 item/cell 复用 transcript 与预览并限制预览/placeholder 全文扫描

## 6.5.2 - 2026-12-18
- perf(frontend): 思考摘要改尾部有界扫描并缓存，流式展开体只挂载尾窗并在结算或主动展开时显示全文，sanitize 结果按文本复用，展示计划改用轻量协议判断

## 6.5.1 - 2026-12-18
- perf(frontend): 延迟流式 trace 投影与文本长度统计，hidden/backlog 合并改为增量累计器并按最近 apply 耗时限制慢帧 catch-up，保留 final/stop/gap 语义

## 6.5.0 - 2026-12-18
- perf(assistant): Launcher 独立助理的 `personal_assistant_action_tool` / `personal_assistant_manage_tool` 描述压缩到模型实际可见的 1024 字符内并前置关键规则（只读恢复可省略 task、写派单仍需原任务全文、实时目录、原生审批、清理与换模 runbook），同时 `index` 行新增动作 parameters schema 顶层 `required` 字段，减少简单动作的 describe 往返。

## 6.4.4 - 2026-12-18
- perf(frontend): 扩展流式帧遥测为有界性能探针，采样堆内存、长任务与长动画帧窗口并集中预算/限流配置，不改变渲染与调度行为

## 6.4.3 - 2026-12-18
- perf: 压缩检查点写入复用单次事件投影，并按角色/内容、摘要通知和工具标识建立匹配索引，减少重复全量投影与二次遍历；covered/retired 事件集合与旧算法保持一致。

## 6.4.2 - 2026-12-18
- perf: 提交路径在冷加载 turn journal 时顺带生成 turn 迁移摘要与 terminal 集合并写入带文件/水位签名的解析前缀缓存，首次提交后的批量追加直接复用，避免对同一 journal 的第二次全量扫描；外部追加、原地修改或 rewrite 水位变化仍会失效重建。

## 6.4.1 - 2026-12-18
- perf: allow stale-serve while running for lightweight session detail readback (`include_secondary=false`) so an expired snapshot returns immediately and one background rebuild catches up instead of a synchronous full projection; heavy and idle reads keep exact rebuild semantics.

## 6.4.0 - 2026-12-18
- fix: 助理只读派单模型失败恢复时可从固定 Journal 的原工具调用参数核对并找回原任务文本，不再依赖上下文逐字补回。

## 6.3.4 - 2026-12-18
- fix: 个人助理动作与 index 参数 schema 校验失败时在保留原错误前缀的前提下追加有界字段级错误（字段路径、原因、类型，最多 5 条且不回显输入值），帮助模型直接修正参数而无需反复 describe 试错

## 6.3.3 - 2026-12-18
- fix: 个人助理运行巡检不再把 `session_turn` 的正常 `stopped`/`cancelled` 等非失败终态当成 `terminal` 异常唤醒，保留真实失败状态告警与非会话运行时既有终态通知。

## 6.3.2 - 2026-12-18
- perf: 延迟合并提交验收回读并限流长任务遥测，减少活跃回合流式渲染阻塞；上下文压缩预检日志保留 token 计数与上限。

## 6.3.1 - 2026-12-18
- perf: 会话冷启动详情改用轻量统计投影（跳过历史完整 turn item 构建与缓存）、增加按台账签名失效的有界窗口时间线缓存，并加速活跃切片指纹与投影克隆；运行指标与基准输出保持一致。

## 6.3.0 - 2026-12-18
- fix: 关闭个人助理模型配置的后台定时巡检与调用失败自动复检，改为仅在个人助理根据用户请求或上下文主动判断并经原生审批后执行按需体检；保留只读状态、预算缓存、坏绑定修复与高风险提案边界。

## 6.2.4 - 2026-12-18
- perf: 启动时串行执行本地导入组，并让静态工具定义预热跟随本地导入完成后执行，降低首屏窗口的 CPU/GIL 争用。

## 6.2.3 - 2026-12-18
- perf: 缓存序列化字节估算优先使用 orjson 生成紧凑 UTF-8 并按续字节还原字符长度，非标准值安全回退原 json.dumps/repr 逻辑，大快照称重显著加速且预算语义不变。

## 6.2.2 - 2026-12-18
- feat: 个人助理按已定稿的配置链路自主巡检已配置模型服务：启动后及每 6 小时通过有界真实探针检查可用性，区分认证、余额、限流、网络、协议与模型缺失；按成功缓存 6 小时和 15 分钟/1 小时/6 小时失败退避启用已验证服务与模型，配置变化或调用失败可单服务复检。只启可用、只修坏绑定，不停用失败服务、不自动切换默认模型，高风险动作只提案等待确认。
- feat: 新增核心能力探针（对话、工具调用、推理档位、视觉输入、上下文长度），实测优先并把来源、时间与验证状态写入模型目录；未知不当作确认，失败不降级已有确认记录，错误文本脱敏且有界。
- feat: Agent 坏绑定修复只处理失效、缺失或槽位不兼容的绑定，按工具调用、推理档位与视觉需求匹配健康且已验证的候选；保留健康与未验证绑定，内置自进化/监督进化 Agent 只在绑定失效或缺失时处理，写入后核对并支持回滚。
- feat: 个人助理新增只读 `model_steward_status` 与需原生审批的 `model_steward_check` 动作，并在 Launcher 个人助理宿主中加入后台巡检；首期复用个人助理汇报和模型目录状态，不新增独立页面。
- fix: 虚拟人生命插件存储的原子替换复用共享重试助手，避免 Windows 下并发读取事务账本时的短暂文件占用失败，稳定提醒交接的并发测试。

## 6.2.1 - 2026-12-18
- fix: Launcher 后端源码签名改用共享清单的目录推导超集，桌面入口与 PowerShell 脚本使用同一输入集合，新增或删除源文件都会触发刷新
- perf: 源码签名与助理载荷源内容校验使用带 racy 规则的 stat 摘要缓存，文件未变时复用 sha256；缓存损坏或不可写时自动重算且不影响结果

## 6.2.0 - 2026-12-18
- feat: 后端启动阶段新增相对 lifespan 起点的打点汇总（backend.startup.breakdown / backend.startup.first_message），并在 /api/health 增加只读的 firstMessageReady 与 dependencies，用于拆解启动耗时和判断首条消息送达前依赖是否齐备。

## 6.1.4 - 2026-12-18
- perf: 会话投影、轮次条目与日志缓存增加字节预算和 LRU 淘汰，单条过大时跳过缓存；普通追加只重投影当前轮次，分支切换后旧轮次缓存自动失效。

## 6.1.3 - 2026-12-18
- perf: 聊天主链路轮询按查询连续未变逐档退避（3s→6s→12s→30s→60s 封顶），运行中/待审批钉在首档，数据变化或失效缓存后复位；隐藏页与后台同步/暖机沿用既有 backgroundMs/false 语义，审批 750ms/2s/12s 快档不变。

## 6.1.2 - 2026-12-18
- perf(llm): 用量账本新增按天×维度汇总表与 AFTER INSERT 触发器，升级时一次性回填；用量概览的今日/近 7 天/全时段及按 provider/model/session/agent 过滤改读汇总表，`usage_events` 明细读取路径保持不变。

## 6.1.1 - 2026-12-18
- feat: 桌面壳刷新日志补充 UTC 毫秒时间戳与刷新/重建/等待/改名阶段耗时计数观测；助理打包的 RECORD 换行恢复特例提为显式规则表，恢复行为与上限保持不变

## 6.1.0 - 2026-12-18
- refactor: 收口无窗口子进程参数：公共策略新增分离进程参数与元数据 flag names 助手，Launcher 等待型调用与后台服务启动、CLI Agent 服务及终端 pipe 回退统一复用共享助手，删除各处手拼的隐藏 STARTUPINFO 与创建标志，保持原有无控制台和后台分离语义不变。

## 6.0.4 - 2026-12-17
- perf: 思考/回答流式清洗改为冻结稳定前缀、仅清洗新增与未冻结尾部，消除每个 delta 对累计全文的重复平方级清洗，并跳过已清洗文本的 live-output 重复清洗。
- test: 新增流式清洗字符量线性回归、批处理清洗节奏与旧实现逐字符等价测试，覆盖跨 delta 标签切分、控制标记、trim/delta 差异、清空与重复思考摘要缓存。
- fix: 对畸形标签、DSML、CRLF/CR 换行与标记行边界统一回退全文清洗，确保增量输出与旧实现逐字符一致。

## 6.0.3 - 2026-12-17
- perf: 将 LLM 协议标签与控制标记清洗改为线性时间扫描，避免长文本上的平方级回溯。

## 6.0.2 - 2026-12-17
- fix: 页面隐藏或动画帧停顿时合并流式 assistant 增量并限制补处理批次，避免待处理队列占用持续膨胀和恢复可见后单次应用过多数据导致白屏。

## 6.0.1 - 2026-12-17
- fix: 删除桌面壳打包的 `linux-arm64` 假入口。该模式此前在三处入口（`package.json` 脚本、`runDesktopPackage.js`、`build_desktop_shell_package.py --mode`）都被接受，但实现无条件拒绝（报「需要原生 Windows 构建」），拒绝分支之后还跟着永远走不到的死代码。
- 变更：`linux-arm64` 不再是合法打包模式，`package:linux-arm64:dir` 脚本、`electron-builder.json` 的 `linux` 配置块及发布/死分支一并删除；`dir` / `staging` / `unpackaged` 模式在 Windows 上的行为不变。
- 行为变化：传入 `linux-arm64` 现在按各入口现有的非法模式路径直接报错（`unsupported desktop package mode` / `Unsupported desktop package mode`），不再先报需要 Windows；非 Windows 主机上打包被拒绝的行为保留并有测试覆盖。
- 文档：`docs/ops/linux-bootstrap.md` 移除教用户运行 linux-arm64 打包脚本的「Native Electron Taskbar Launcher」一节，改为说明桌面壳打包目前仅支持 Windows；`docs/guides/install-linux.md` 同步更正两处表述（Linux 上用浏览器访问工作台）。
- 测试：删除只覆盖该假模式的 `desktopLinuxArm64Packaging.test.ts`（仍然成立的打包契约断言迁入 `desktopPackageScript.test.ts`）；非法模式用例改按新事实断言拒绝，并新增非 Windows 主机拒绝打包的用例（JS 与 Python 各一）。
- 范围说明：本次只移除 linux-arm64 假入口并更正文档，不实现 Linux 桌面壳打包；Windows 打包流程不变。

## 6.0.0 - 2026-12-17
- fix: 一轮流式输出途中按停止后，该会话的后续模型请求不再卡等 120 秒 gate_timeout。现象：停止在外层消费循环的取消检查点触发时，内层流生成器只是被放弃而非自行收尾，`_CancellableProviderStream` 没有 GC 兜底，finish() 从未运行，客户端请求槽位（client_request_lock）被永久占住。改法：消费循环的 finally 在每条退出路径（正常耗尽、取消、异常、换 attempt 重试、生成器被放弃）确定性关闭 attempt 的流生成器链，`_CancellableProviderStream.close()` 经 finish() 归还请求槽位并关闭底层 provider 流；清理动作不查询取消状态、单个 close 失败不掩盖在途异常；包装流另加 `__del__` 兜底接住残余引用滞留。行为变化：正常路径与错误分类不变，仅停止/异常后槽位即时归还。

## 5.9.4 - 2026-12-17
- 个人助理派任务根治：任务文本改由助理自拟，读写派遣不再和用户原话逐字比对；写入派遣和建目标只需会话 24 小时内有一条可核验的用户本人消息，任何一轮（本人消息、点「继续」、巡检、系统续接）都能派，该消息自动记为派遣依据。
- 派遣被拦时给出具体原因和下一步（拆分兜底码并附带 nextStep），任务文本首尾空白自动清理、换行和制表符放行，其余不可见控制字符仍拒绝。
- 目标授权派生任务在派遣未留下记录即失败时释放本次额度；留下记录（含状态未知）的仍占额度。重试、幂等、身份核验与「同号换任务仍冲突」保持不变，派遣记录仍不存任务文本和用户原话。
- 修复自拟文本只读任务的模型恢复重试死胡同：恢复时允许在 retryParameters 基础上补回原任务全文 task（retry_of 不再与 task 互斥，仍不得与 task_source 同带）；拿不到原文的重试改报专用码 TASK_SOURCE_RETRY_NEEDS_TASK 并给出下一步，不再落进通用冲突。
- 「没有可依据的用户本人消息」的下一步同时覆盖两种场景：写入任务请用户发任意一句话后重试，只读任务改用自拟 task 直接派遣；逐字引用的锚点选中空白内容时也回退整条依据消息并带提示，不再误报没有本人消息。
- 兼容旧目标记录：计算子任务身份指纹时省略空的 retry_of，旧版存入的 children 指纹仍能重试匹配，不再误报派工冲突。
- 兼容旧目标记录与过渡期记录：计算子任务身份指纹时省略空的 retry_of，同时接受旧版与已含 retry_of=null 的历史 children 指纹，不再误报派工冲突。

## 5.9.3 - 2026-12-17
- refactor: Windows 后台 Git 的无窗口启动参数改为统一复用 scripts/windowless_subprocess.py 的公共实现，删除 core/infrastructure/no_console_git.py 里手拼的第二份副本，公开函数行为不变，并新增防回归门禁防止再次出现手拼副本。
- test: 三个「POSIX 宿主上模拟 Windows」的无窗口 Git 用例适配委托后的实现：模拟改为翻转 os.name 的同时，在 POSIX 宿主把 no_console_git.Path 重绑为 PosixPath（Python 3.12+ 的 pathlib.Path 按调用时 os.name 分派，否则会实例化出系统不支持的 WindowsPath）；断言与跳过状态不变，真实 Windows 宿主路径风味不变。

## 5.9.2 - 2026-12-17
- Linux 上跑全量测试不再中途崩调度：远端测试车道从 loadfile 改为按测试分发，超时改为只判挂死单测试失败（不再硬杀整个 worker），pytest-xdist 下限抬到 3.9.0（修复 worker 崩溃后补位收集的 KeyError）。
- assistant 运行时打包等 Windows 专属用例在 Linux 上自动跳过（新增 windows 标记，tests/conftest.py 收集钩子自动加 skip），不再出现 176 个假红（相关测试文件实测：基线 213 失败 1 错误 → 补丁后 38 失败、无新红）；Windows 上照常运行，无行为变化。
- pytest.ini 默认不再遇错即停（去掉 -x）：全量回归能收集全部失败，聚焦定位时手动加 -x 即可。
- 缺少可选科学栈依赖 h5py 时，challenge_cup DANDI000121 适配器测试在运行期跳过而不是收集报错。

## 5.9.1 - 2026-12-17
- 热点文件清单合一：development-standard.md §7 声明为唯一枚举处；worktree-collaboration.md「Shared Files」与 ownership.md「热文件」改为指回 §7 与 tests/test_matrix.yaml 高频规则的链接，删除重复枚举；新增 tests/test_hot_file_list_contract.py 结构防漂移契约测试（链接可解析、无重复枚举、枚举路径真实存在）。

## 5.9.0 - 2026-12-17
- 删除 `core/web/services/personal_assistant_patrol_service.py` 中 `_merged_wake_message` 末尾 645 行无条件 `return message, consumed_ids` 之后的 16 行不可达旧实现（旧版按摘要渲染的遗留代码块，其尾部 `return message` 与函数声明的元组返回类型不符）；活代码与导入原样保留，无可达行为变化。

## 5.8.4 - 2026-12-17
- 欠费报错不再误报成「协议错误」：DeepSeek「Insufficient Balance」、OpenRouter「insufficient credits」、Anthropic billing_error 等 402 欠费文案现在正确归为额度不足（quota_error），不再重试、不再误导排查方向；状态码 402 也直接判为额度不足，与认证失败、限流、请求参数错误明确区分。

## 5.8.3 - 2026-12-16
- fix: 移除 Agent 工作区中未被任何功能写入的 `conversation` 子目录，消除「会话存放在 Agent 目录下」的误导。
- 记忆库「管理」栏改为单行横向滚动的状态筛选与来源筛选，避免窄栏换行裁切与 chip 文字截断；未选中记忆时只保留一处空态提示，并把筛选区标题从「配置任务」改为「状态筛选」。
- fix: 切换会话不再重复拉取全量详情——空闲会话复用缓存窗口，首次窗口由 40 条收紧到 10 条（详情实测单会话 1.5 MB / 0.5-0.8 s）。

## 5.8.0 - 2026-12-16
- 对话里的最终答复现在固定显示在过程折叠区之后，过程性思考与工具行不会再跑到答复下面；时间线 DTO 补充 phase 字段，过程说明（commentary）保持为过程叙述，不再冒充最终答复。

## 5.7.4 - 2026-12-16
- fix: 保留用户原话，由 Agent 主动提问和决定任务意图，依据结构化事件确认续跑、消息送达、工具状态与执行结果。
- 输入框右下角的模型按钮在模型名后显示当前思考强度短标签（低／中／高，优先使用服务商选项标签，未知档位保持原值，无思考强度档位时不显示）。

## 5.7.2 - 2026-12-16
- fix: 普通回复不再因问号触发待回答卡片，保留明确发起的问题。

## 5.7.1 - 2026-12-16
- feat: 桌宠默认使用绒绒鲸，精简常驻提示，右键可切换原形象或隐藏。

## 5.7.0 - 2026-12-16
- perf: API 诊断写盘移出事件循环，保留响应前记录顺序，减少重启时并发请求互相阻塞。

## 5.6.4 - 2026-12-16
- perf: 首次发送时跳过无关内置模板路径解析和 Agent 收件箱等展示数据读取。

## 5.6.3 - 2026-12-16
- perf: 纯文本发送不再加载隐私附件模块，工作区模板不再重复解析无关的项目根路径。

## 5.6.2 - 2026-12-16
- perf: 会话附加信息按需读取，避免重复构建消息时间线。工具注册表批量计算工具包归属。

## 5.6.1 - 2026-12-16
- perf: 基础路由就绪后预热静态工具定义，联网探测和 Git 扫描仍等完整启动。

## 5.6.0 - 2026-12-16
- perf: 已打开窗口重连时，会话与技能目录读取不再唤醒全部功能路由。

## 5.5.4 - 2026-12-16
- perf: 已打开窗口重连时，版本、团队列表和助理提醒读取不再唤醒全部功能路由。

## 5.5.3 - 2026-12-16
- perf: 恢复 Windows 默认线程调度。对话目录、技能与用量复用工作台后台加载时机，当前会话参数随正文就绪。

## 5.5.2 - 2026-12-16
- perf: Windows 启动加载路由时缩短 Python 线程切换间隔，减少首条消息和后台导入的文件读写争用，加载结束后恢复原值。

## 5.5.1 - 2026-12-16
- perf: 个人助理启动重连时只读查询项目绑定与任务清单，避免唤醒无关功能加载。

## 5.5.0 - 2026-12-16
- perf: 桌面启动探测与对话首屏请求复用已有启动路由，避免首次发送时提前加载全部功能。

## 5.4.4 - 2026-12-16
- fix: 个人助理模型列表正确显示已启用的服务，流式回复期间插入的消息不再先跳到回答顶部。

## 5.4.3 - 2026-12-16
- perf: 直连对话和重启恢复优先加载必要依赖，通用模型库随现有后台预热任务加载，减少首次发送争用。

## 5.4.2 - 2026-12-15
- perf: DeepSeek 对话复用平台已有的 OpenAI 客户端，首条消息不再等待通用模型库加载。

## 5.4.1 - 2026-12-15
- perf: 新会话优先生成正文，首段输出后再生成标题，减少启动时的工作区和前端文件重复读取。

## 5.4.0 - 2026-12-15
- perf: 减少模型 SDK 批量加载时的垃圾回收停顿，加载结束后恢复原有回收设置。

## 5.3.4 - 2026-12-15
- perf: 重启恢复复用本地模型依赖加载任务，避免与新消息同时争抢初始化资源。

## 5.3.3 - 2026-12-15
- perf: 移除模型流式传输时重复的 SDK 逐段日志任务，保留会话记录和用量统计，降低重启恢复对新请求的影响。

## 5.3.2 - 2026-12-15
- perf: 减少重启恢复长回答时的文本重复扫描，降低同时发送新消息的等待。

## 5.3.1 - 2026-12-15
- perf: 重启后并行加载 Agent 和模型依赖，首次发送时复用同一份实时 Agent 资料，并行构建静态上下文和读取会话动态。

## 5.3.0 - 2026-12-15
- fix: 读取运行摘要和任务列表时不再触发所有可选模块加载，减少重启后首次发送的资源争用。

## 5.2.4 - 2026-12-15
- fix: 重启时优先加载模型通信依赖，减少首轮对话与标题生成等待，复用初始模型客户端的配置快照。

## 5.2.3 - 2026-12-15
- fix: 缩短重启后首次发送的等待，让聊天依赖与其他路由并行加载，错开次要查询，优先发送、插入和停止请求。
- fix: PC 日志选中行和详情使用同一份诊断结果，避免自动刷新时显示不同的问题数。
- fix: PC 提示词按模板保留页内草稿，恢复默认前确认。修复 Agent 配置直达和工具选中定位，精简新建向导、日志诊断、模型状态与空页面。
- fix: PC 团队工作台支持搜索成员和查看个人分工，流程模板逐步显示任务类型。记忆库空库直接展示 Agent，搜索无结果可清空筛选，团队知识库保留一处空状态提示。
- fix: 优化 PC 工作台导航与对话侧栏，空会话的示例靠近输入框。Agent 管理自动定位到选中行，设置首页按用途展示入口。
- fix: 窄屏顶栏可直接切换页面，聊天工具栏保留更多操作。改善 Agent 选中状态、模型服务商长名称和聊天示例的显示，简化记忆库与任务中心的空白页面。

## 5.2.1 - 2026-12-15
- fix: 修复首次打开对话时侧栏重复写入已读状态造成的发送拥堵，提前加载本地模型依赖，减少 Agent 初始化耗时。

## 5.2.0 - 2026-12-15
- fix: 为重启保存与状态核对预留时间，异常退出后先结束原运行记录再恢复任务。

## 5.1.4 - 2026-12-15
- fix: 修正插入消息重复投递、滚动错位和刷新消失，重启先恢复原任务再执行排队消息，减少会话重复刷新。

## 5.1.3 - 2026-12-15
- fix: 修复模型 ID 输入框过窄与保存按钮遮挡，区分已验证调用和未检测目录，按角色展示工具与记忆范围。

## 5.1.2 - 2026-12-15
- fix: 拆分自进化执行与只读评审工具，修正聊天和科研入口、研究协作工具、记忆演示预设及已验证模型的可选状态。

## 5.1.1 - 2026-12-15
- fix: 命令输出与最终回复相同时保留工具记录，仅移除重复的文字说明。

## 5.1.0 - 2026-12-15
- fix: 有本轮正式答案时，简短的工具执行结果不再误报需要继续。保留未完成、停止和验证受阻状态。
- fix: 会话启动同步凭据时跳过不支持持久化读取的旧别名，避免影响其他服务商。

## 5.0.4 - 2026-12-15
- fix: 补齐代码修改包的文件读写和命令工具，显示真实写入范围与不可执行项，修复私有工作区相对路径读取和失败状态，折叠连续成功的同类检索并保留展开明细。

## 5.0.3 - 2026-12-15
- fix: 对话按事件顺序展示补充消息和工具摘要，稳定流式回答与完成时的位置，减少长轮次卡顿。

## 5.0.2 - 2026-12-14
- fix: 收紧对话侧栏工具间距，避免窄栏裁掉收起按钮。

## 5.0.1 - 2026-12-14
- fix: 精简会话 Agent 的空栏，移除重复说明和空折叠按钮，统一新建入口和计数字号。

## 5.0.0 - 2026-12-14
- fix: 对话目录保留零成员的会话 Agent 栏和零会话的 Agent，顶部主按钮与快捷键直接新建 Agent，会话和群聊入口放在下拉菜单。

## 4.9.4 - 2026-12-14
- fix: 原任务在当前轮换模恢复时暂缓失败通知，恢复结束后只跟进对应恢复回执，未恢复的故障仍会提醒。

## 4.9.3 - 2026-12-14
- fix: 个人助理收到模型失败回执后，可以实测替代型号、按版本更新故障 Agent 并用原任务恢复一次，保留原有权限与回执校验。

## 4.9.2 - 2026-12-14
- fix: 恢复个人研究角色派遣，减少助理重复查询及旧失败提醒，补充运行失败分类、指定型号实测和个人知识库建库检索。

## 4.9.1 - 2026-12-14
- fix: 减少个人助理只读派遣时的重复查询，在整单清理回执中直接复核删除标记和派遣记录。

## 4.9.0 - 2026-12-14
- fix: 识别派遣模型不受当前账号支持的错误，核对失败轮次，避免误报旧错误。

## 4.8.4 - 2026-12-14
- fix: 修复个人助理本地动作预检和版本恢复，按回执解释派遣失败，提示离线项目，减少 Windows 刷新时重复查询进程。

## 4.8.3 - 2026-12-14
- fix: 个人助理默认管理主项目，分支仅在运行时加入，工作树移除后自动退出巡检。

## 4.8.2 - 2026-12-14
- fix: 普通会话执行成功只更新巡检状态，完成通知由派遣回执与明确的会话订阅负责，避免同一任务被重复汇报。异常和停滞仍提醒。

## 4.8.1 - 2026-12-14
- fix: 原对话正在答复时暂缓派遣成功提醒，已在同一轮明确汇报原任务结果时不再重复唤醒助理，保留失败与漏报通知。

## 4.8.0 - 2026-12-14
- fix: 个人助理可预览和清理已结束的派遣及团队任务，清理独占会话时同步移除归档预览、对应运行快照和巡检残留，合并同项目的重复连接故障提醒。

## 4.7.4 - 2026-12-14
- 个人助理首次连接项目时自动获得全部管理能力，无需逐项配置。新助理默认自动执行，包括项目重启、永久删除 Agent 和配置修改。

## 4.7.3 - 2026-12-14
- 个人助理可在输入框旁查看项目权限，按用途批量添加或撤回。平台概览优先复用已有授权，执行模式与项目权限分开显示，永久删除 Agent 仍须确认。

## 4.7.2 - 2026-12-14
- 个人助理把同一任务的权限缺项合成一次申请。巡检合并首次发现的同类会话失败，权限恢复后自动续查；项目离线时统一退避，跳过已确认的历史回执，不重复执行原操作。

## 4.7.1 - 2026-12-14
- feat: 新增本地 Dawn 科研运行入口，使用隔离的 Agent 收件箱和科研账本保存执行回执，支持独立评审否决、断点恢复和离线自检。
- fix: 科研负责人明确停止时允许不填写后续问题，继续研究仍须给出问题，所有决定都必须说明理由。
- feat: Dawn 科研角色按 A2A 收件箱信号自动接单、回传与恢复，支持核对匿名逐项证据，保留独立评审否决。
- fix: 在导师评审中区分开发集和盲测集并附逐项标记，拦截同一任务中重复的候选检查点。
- feat: 本机导师可从 Dawn 证据卡和历史实验中选题，设计微型决策网络，训练并核对候选权重，经独立评审归档。
- feat: 本机导师可依据独立评审和科研负责人回执自动立下一项微型研究，校验证据和预算，支持断点续跑与防重复。
- 个人助理在确认项目整体迁移后重新登记新目录。项目暂停时可从顶栏重新连接，单独的团队进度故障不再显示为全局刷新失败。

## 4.6.4 - 2026-12-10
- build: 桌面壳安装包只随 koffi 运行时真正需要的 8 个文件（koffi 的 package.json、index.cjs、src/koffi/index.cjs、src/koffi/src/static.cjs、MIT 许可文本 LICENSE.txt，以及 @koromix/koffi-win32-x64 的 package.json、index.js、win32_x64/koffi.node），不再把 koffi 两个包目录整个拷进应用，文档、C/C++ 源码、vendor 第三方头文件包、MSVC 导入库 koffi.lib、cnoke.cjs 安装期编译工具和更新日志一律不进包；打包脚本改为按允许清单拷贝，拷完后用子进程从应用目录真实加载一次 koffi，缺运行时文件时构建明确失败；app.asar 校验保留原有三段检查并新增反向断言，归档或 app.asar.unpacked 里出现允许清单之外的 koffi 文件即报错；按拷贝清单文件字节计，koffi 相关打包内容从 3,216,898 字节降到 1,376,289 字节，减少 1,840,609 字节。

## 4.6.3 - 2026-12-10
- fix: 巡检投递存储在非 Windows 上不再走 Windows 专用的目录钉扎，可直接建目录写入
- test: 回执恢复测试在非 Windows 上整份跳过；平台管理授权文本补一条长度上限断言

## 4.6.2 - 2026-12-10
- 增加独立的双机开发资料工作台：桌面离线首页汇总需求、带来源的进度和共享记忆；使用私有 Git 副本同步编辑、保留历史和冲突，后台运行复用现有无控制台 Git 辅助模块。
- 工作台支持直接启动内嵌 Codex CLI；个人助理沿用项目授权和审批读取进展、派发任务、停止和持续托管，保留原请求以避免超时重派，由个人助理统一续派并保留原会话结果。Linux 终端使用真实 PTY，并修复关闭后重开被旧记录遮蔽的问题。
- 个人助理托管会话可在审批时约定逐项验收条件，跟进缺项并报告需要用户取舍的问题；所有条件均有通过证据后才可登记交付完成。
- 修复工作台首页构建探测的 HEAD 405 错误；返回与实际 HTML 一致的 ETag，恢复前端版本变化检测。
- 修复 Linux 中文 PDF 字体发现，支持系统中文 TrueType 字体与符号回退，导出时嵌入字体并保留中文和行情符号的精确文本。
- refactor: 桌面壳启动工作台后端所用的进程管理从 C 原生模块改写为 TypeScript，装完依赖即可构建和启动，不再要求安装 Visual Studio C++ 生成工具；进程整组清退、输出日志转写、提醒互斥锁的行为保持不变
- 普通原生会话支持用“自主执行：”明确开启当前消息的自动续接，保留已有权限、用户停止和预算限制。
- 修复部分待执行承诺被提前收尾、等待计时变化被当作进展、自动续接中未验证的代码改动被口头完成声明覆盖的问题。
- 个人助理运行巡检可提醒持续等待继续或达到限制的会话，不替用户解锁或重发操作。
- 个人助理可分页汇总多个授权项目的运行、待跟进任务、待审批、派遣异常和近期错误，并单列无法核实的项目和来源。
- 修复同名运行跨会话翻页漏查、无效页面影响后续巡检、已结束历史占满跟进名额，以及数据源读取失败被当成正常的问题。
- 修复助理宿主遗漏服务商启用状态导致可用模型被隐藏的问题。旧宿主缺少状态时提示更新，继续禁止选择未确认的模型。
- Launcher 的模型连接页可直接查看个人助理当前绑定与默认模型，切换后回读核实。服务商配置保存和重启仍独立进行。

## 4.6.1 - 2026-12-04
- 个人助理可持续托管指定的原生会话与 Codex 桌面聊天，在原会话中跟进进展并主动汇报；保留跨重启的目标绑定、消息去重与报告回执。
- Codex 前台操作等待用户空闲，用户接管后让出；正常结束恢复原窗口，草稿、忙碌和未知发送均保留原记录。
- Launcher 助理沿用原生会话展示托管状态、未读报告和关键桌面通知；首次订阅显示完整固定目标，后续跟进保持原授权范围。

## 4.6.0 - 2026-12-04
- fix: 修正运行清单完整性判定——manager 缺席时全可观测的空 supervised/self-evolution 命名空间不再被判为 partial；session_turn 聚合 complete 改由各来源覆盖项推导；Journal 大文件改为有界尾部窗口检查（边界优先解析，只解析判定相关行，加宽与验证重读全部计费），真实数据量（362 个 journal 共 750MiB）下每轮约 192MiB 计费读取、热跑 0.8 秒完成完整认证，巡检不再被预算取消或误判降级。

## 4.5.4 - 2026-12-04
- fix(assistant): 个人助理巡检将当前身份明确不存在（连续三次 `REQUEST_UNAVAILABLE`）或被缺少授权扣留（`SCOPE_DENIED`，24 小时后重读一次）的历史请求引用分别记为不可恢复/扣留状态，不再触发付费汇报或整道身份拒绝；目录中仅指纹旧记录不再令状态 partial，非身份原因 partial 以 `DIRECTORY_PARTIAL` 显示，`patrol.platform` 状态新增 `unrecoverableRequests`/`withheldRequests` 计数

## 4.5.3 - 2026-12-03
- 个人助理可一次提交团队蓝图，按成员配置已有模型、职责和固定工具预设，创建新团队并启动原生有序流程；继续使用原任务回执和巡检汇报。
- 自动组队按阶段保留原生身份与配置证据，恢复只推进已证明安全的原步骤；执行前核对实际 Session 的冻结配置，避免配置漂移后静默派发。
- 交付结果支持蓝图指定的最终成员；兼容旧开发模板、授权和历史请求指纹。
- 自动组队按阶段保留原生身份与配置证据，恢复只推进已证明安全的原步骤；首次提交前核对 live Agent 和实际 Session 配置，丢失 ACK 时只读接回原轮次，避免配置漂移后静默派发或重复执行。
- 成员创建与首次派发遵循原生锁顺序，模型与工具预检只读现存配置，不在进度查询时初始化或迁移。

## 4.5.2 - 2026-12-03
- 个人助理停止入口统一在发出停止信号前暂停队列；明确发送新消息后恢复旧暂停，重复回执不清除后来的停止标记。
- 保留空闲时立即发送排队消息的行为，在原生接纳锁内重新确认空闲，迟到的请求不会停止新轮次。

## 4.5.1 - 2026-12-03
- 修复停止与排队消息的并发竞争，迟到的停止请求和快照不再影响新轮次；明确继续发送后可恢复先前暂停的队列。统一关闭与停止的锁顺序，并支持停止落盘部分失败后的原轮次补齐。
- 修复停止失败后按钮无法重试，以及引导未投递时误删排队消息、草稿和附件的问题；迟到回执不再恢复已发送的队列项，并发引导按各次提交清理附件。

## 4.5.0 - 2026-12-03
- 个人助理派单可先核对目标 Agent 的实际工具能力，并把必需工具绑定到稳定请求。只读档缺少命令执行工具或工具被显式封禁时，在创建原生任务和调用模型前拒绝；原回执重查不重复派单，预检不代替原生权限审批。

## 4.4.4 - 2026-12-03
- 个人助理 Git 救援说明统一使用能力边界文案，保留远端、子模块和强制重置限制。
- 供应商请求失败后按原生回合身份恢复输入区状态，避免终态刷新被去重而残留停止按钮。
- 普通会话统一显示「思考中」，移除后台阶段切换和等待计时；最终回答开始后收起主提示，过程记录默认收起，停止反馈留在按钮与原生终态记录。
- 启动收件箱恢复先筛选原生运行状态，只逐行复核可能中断的会话，避免在全局锁内加载全部会话正文与调试数据。
- 空会话及尚无已结束回答的会话不再提前读取标注队列；回答结束或载入历史回答后自动读取，继续保留停止后的部分回答标注。
- 模型调用前停止明确记录为未调用模型，保留用量事件，避免误报缺少用量并触发同步诊断包刷新；真实缺失回执继续告警。
- fix(assistant): 后端运行代码落后于仓库 HEAD 但协议、版本、目录与启动器身份一致时，放行个人助理巡检只读清单/详情读取，并在 `patrol.platform` 状态中暴露 `backendCodeLagging` 与三方短提交号，重启匹配后自动清除；写操作、派单与其它调用保持原拦截

## 4.4.2 - 2026-12-03
- fix: 补齐个人助理只读恢复重试白名单漏掉的 12 项纯读查询（含流、源码、团队、房间、会话元数据及审批预览），同时保持带心跳写副作用的刷新批处理不重试
- fix: 清理操作者档清单中不存在于 Launcher 目录的两个幽灵动作名（session_stop、session_delete），保留真实的会话停止与任务会话清理控制动作
- fix: 项目登记表保存时自动剔除已失活且根目录已不存在的历史残留项，不触碰活跃登记、目录仍存在的登记或文件系统异常条目

## 4.4.1 - 2026-12-03
- 个人助理遇到项目运行身份不匹配时保留原任务待核对，撤回失效的读取失败汇报候选，并在模型准入前点读原派单复核；避免刷新和重启将身份错误转成新的模型汇报，身份恢复后继续跟进原任务结果。

## 4.4.0 - 2026-12-03
- fix: 在 `Key_Tools` 注册个人助理的两个救援工具（`personal_assistant_git_tool`、`personal_assistant_startup_diagnosis_tool`），使助理默认策略中的 24 个工具全部生效；同步修复更新私有工具策略时顶层 `toolPolicies` 副本未对齐的问题，并在加载时对过期私有策略副本做保守自愈。

## 4.3.4 - 2026-12-03
- feat: 个人助理派遣任务卡与详情页接入后端 `receipt.progress` 进度展示（阶段、当前工具、已完成工具调用次数、最近活动相对时间与等待审批标记），无进度时回退到原有固定文案，终态不展示进度。

## 4.3.3 - 2026-12-03
- fix: 个人助理会话轮换后，派遣巡检账本会将已验证的旧会话记录备份并封存用于去重，新会话巡检保持可用且不重复投递历史回执

## 4.3.2 - 2026-12-03
- 个人助理运行清单的离线、超时和覆盖缺口只显示覆盖不完整，不再伪造任务并唤醒付费模型；真实任务结果和回执继续自动汇报。
- 个人助理运行态巡检为每个来源持久化有界的失败原因码（`lastErrorCode`）与最近失败时间（`lastFailedAt`），仅在失败/拒绝/恢复状态切换时输出结构化日志，成功后清除，便于直接排查巡检覆盖缺口而不刷屏。
- 连续返回 `BACKEND_UNAVAILABLE` 的离线项目来源按 1、2、4、8 分钟递增（上限 10 分钟）做读退避并跳过未到期轮询，避免离线工作区占用健康项目的巡检预算；恢复连接后自动清零退避。

## 4.3.0 - 2026-12-03
- feat: 合入只影响个人助理的代码后，个人助理空闲时自动重载（同一版本组合只自动重载一次，处理任务时不打扰）；顶栏给出提示和「重载个人助理」按钮

## 4.2.4 - 2026-12-03
- feat: 生效状态新增「个人助理宿主」一层：合入只影响个人助理的代码后，提示需要重载个人助理，而不是重启后端
- feat: 个人助理后台进程启动时记录自己运行的代码版本，供生效状态判断

## 4.2.3 - 2026-12-03
- fix: 「任务结束后自动重启」的登记同一时间只保留一条，被打回 3 次后转为失败并写明原因，重试间隔逐次加倍
- fix: 桌面壳履行预约重启时不再重复新增登记；履行前对「有没有任务在跑」的判断与重启守卫使用同一判定
- fix: 你手动发起的重启或停止超过期限，或停止阶段后端无响应、状态无法确认时，自动核实并结束本产品登记过的后端进程后继续完成；后端有响应及自动或助理发起的不强停

## 4.2.2 - 2026-12-03
- 已有自定义标题的会话首轮不再启动无效标题推理，减少首次发送和停止时的后台争用。
- 代码地图跨重启复用按文件版本校验的派生元数据，避免已有地图缓存时仍重复全仓 AST 解析；源码变化、缓存损坏或版本不匹配时自动重建。
- 可选启动预热复用同一生命周期内的单并发通道，减少同时扫描、解析与导入对首轮发送和停止的争用；前台操作继续独立执行。
- 发送确认晚于旧轮次终态刷新时，依据已确认的提交与消息顺序保留新轮次停止入口，仍拒绝覆盖已结束或更新的轮次。
- 会话受理、上下文准备、结果保存和详情读取复用单次操作内的工作区路径，减少重复磁盘检查；下次操作仍重新检查配置。
- 普通聊天收尾跳过无效的历史 WorkRun 扫描，停止后更快恢复就绪；工具任务详情与跨进程恢复仍保留历史回退。
- 本地搜索 token 健康检查跳过纯 HTTP 回环请求不需要的证书库和代理初始化，减少冷态首轮发送与停止的线程争用。
- 个人助理区分任务刷新失败和部分任务进度待核对，保留原任务与未汇报提醒，并对暂未核实的进度执行有界只读重试。
- 个人助理模型设置改为 Launcher 内独立页面，直接读写本地模型配置，打开时不再启动工作台或平台后端。复用现有服务与模型编辑器，保存不重启助理。
- 个人助理模型切换收到保存回执后立即显示结果，后台状态刷新不再阻塞模型入口；切换后不再沿用旧模型的图片能力。
- 普通会话发送与停止保存跳过历史界面投影，减少等待；统一停止提示，停止中可编辑草稿，并支持发送受理前按 Escape 停止。
- 个人助理模型设置改为 Launcher 内独立页面，通过主进程持有的配置进程读写，不依赖平台或旧 Launcher HTTP 服务；复用既有配置校验、凭据暂存和原子保存，保存后可显式重启个人助理。
- 上下文准备跳过无关研究组织初始化，补齐准备阶段的停止检查与分段耗时记录，减少停止等待。
- 个人助理可只读核对管理身份轮换前的历史流程：用原请求号、原生运行与冻结参数校验恢复关联，刷新显示实际状态与步骤。
- 历史结果复用现存 Session 数据与 Journal，不启动平台、不恢复旧权限、不重新派单；保留当前读取权限与撤权检查。
- 恢复记录不触发自动巡检汇报的新模型调用，无法核验的旧记录继续保留，不伪造完成状态。
- 修复个人助理进程的数据目录覆盖误用于历史回执授权与结果读取，刷新继续显示待核对的问题；源项目授权、管理库和证据读取改为共享核验过的目标路由，不重新派单。
- 个人助理会话切换后，安全备份并恢复同一助理的旧空汇报账本；非空历史与去重令牌继续保持身份隔离，不重新派单。
- 自动汇报服务不可用与任务结果尚未汇报分别提示，服务故障不能通过“已知晓”掩盖。
- 通用运行巡检按原生运行身份排除已恢复历史流程，避免失败历史绕过团队巡检的只读保护后再次触发付费汇报。
- 个人助理巡检遇到明确读取权限或身份失效时只标记覆盖不完整，不将拒绝读取变成新的付费模型提醒；保留独立派单与原生队列确认。
- fix: 桌面壳在运行时，后台守护进程不再认领「任务结束后自动重启」的登记；它代为执行时会跳过已过期、未到重试时间和已达重试上限的登记
- feat: Launcher 状态接口能看到等待中的自动重启登记（数量、创建时间、重试次数、下次重试时间）
- fix: 认领后超过 20 分钟仍未落定的自动重启登记转为失败并写明原因，不再永久悬挂

## 3.9.1 - 2026-12-02
- feat: 个人助理查询派遣回执时能看到任务进度（阶段、当前工具名、已完成步数、最近活动时间）
- fix: 只读查询在工作台后端重启的短暂过渡期不再立即失败，会等后端恢复后自动重试一次

## 3.9.0 - 2026-12-02
- feat: 个人助理在后台进程启动时，若当前会话已接近压缩上限或过重，会自动换新会话并携带交接摘要，旧会话保留可查

## 3.8.4 - 2026-12-02
- feat: 个人助理一次调用即可获得平台总览（Agent、团队、会话、运行实例、生效状态、用量、近期错误、派遣与待审批）
- feat: 个人助理可以读取指定会话的近期内容摘要

## 3.8.3 - 2026-12-02
- fix: 个人助理的工具策略现在会被正确识别为旧默认并自动升级，获得命令执行、文件读写与 Git 等开发工具

## 3.8.2 - 2026-12-01
- feat: 派遣任务的回执带有界进度（阶段、当前工具名、已完成步数、最近活动时间）

## 3.8.1 - 2026-11-26
- feat: 工作台重启时进行中的任务先在当前步骤做完处暂停，不再中途打断；没等到步骤边界的仍按原方式中断

## 3.8.0 - 2026-11-26
- fix: 只改文档、测试或版本号时工作台不再提示需要重启
- feat: 只改界面时工作台提示刷新即可生效，不再要求重启后端

## 3.7.4 - 2026-11-26
- fix: 工作台重启后自动续跑时说明上一轮已完成的步骤，助理从中断处接着做，不再把任务从头重做

## 3.7.3 - 2026-11-26
- fix: 会话投影重建重新保证只取一次签名，避免会话写入时重建结果落在不一致的快照上

## 3.7.2 - 2026-11-26
- fix: 工作台重启后的续跑恢复不再被无关会话拖慢，需要续跑的会话按最近活动优先恢复

## 3.7.1 - 2026-11-26
- feat: 只改界面的更新发布后工作台自动切换，刷新页面即可生效
- feat: 合入结束时说明本次改动影响哪一层、怎样才生效

## 3.7.0 - 2026-11-26
- fix: 输出里只是提到「错误」字样的正常工具结果不再被当作失败而免于压缩
- fix: 主压缩与微压缩共用的错误判定补读消息对象自带 status 属性的显式失败态，仅靠该标记的失败结果不再漏判；成功态与未列入清单的取值不算失败证据

## 3.6.4 - 2026-11-26
- fix: 从未真正提交的旧派遣记录不再被反复查询，状态改为「未提交」并保留原派遣号供重发

## 3.6.3 - 2026-11-26
- 修复 Launcher 需要换版时，命令行主动重启被个人助理的空闲检查挡住、无法启动工作台的问题。
- fix: 连续运行期间的多次上下文压缩不再把旧摘要重复带入，回放里也不再残留已失效的旧摘要

## 3.6.1 - 2026-11-24
- 插入消息被消费后重新归位到本轮工作内部：轮次结束后不再作为一条孤立用户消息停在对话底部，运行中的等待插入行仍排在工作内容之后。

## 3.6.0 - 2026-11-24
- 插入消息固定渲染在本轮工作内容之后：一轮工作不再按消费回执切成多段，所有插入行统一排在 turn 末尾并按 guidanceSequence 排序。
- 活动轮不再被 drained 插入行截断出 live tail，避免同一轮的工作内容和插入消息分处虚拟化历史与尾部两个区域。

## 3.5.4 - 2026-11-24
- fix: 上下文压缩不再把输出里含「错误」字样的正常工具结果当作失败反复保留，失败记录只保留最近几条原文，更早的并入摘要索引

## 3.5.3 - 2026-11-24
- fix: 上下文压缩压到目标线以内时不再被误判为收益不足，重启后不会反复重新压缩

## 3.5.2 - 2026-11-24
- fix: 生效状态按前端、后端、桌面壳三层分层给出，只改文档、测试或版本账本时不再提示需要重启后端。
- feat: 仅前端变更时不必重启后端，即可在校验通过后直接切换到新界面（`POST /runtime/frontend/switch`）。

## 3.5.1 - 2026-11-24
- fix: 个人助理派遣在首次提交前失败后，同参数重试不再卡在无可用凭据，可以正常提交

## 3.5.0 - 2026-11-24
- 修复宽屏展开对话右侧栏后，主聊天标签栏与正文的左边缘错位及重复左上圆角。
- 个人助理模型选择器把"缺少服务商开关字段"按未启用处理：只有明确返回已开启的服务才出现在候选和「已启用的服务」列表里，避免旧运行时或旧数据把全部服务误列成已启用。

## 3.4.3 - 2026-11-24
- feat: 个人助理模型弹窗新增「已启用的服务」列表，直接列出当前可用的服务商并一键跳到模型设置；未启用服务的模型不再出现在厂商分组里。

## 3.4.2 - 2026-11-24
- fix: 个人助理的模型选择器不再列出未启用服务商的模型，只保留当前正在使用的那一行；列表为空时提示去模型设置开启服务。

## 3.4.1 - 2026-11-24
- `web/src/routes/chat/useChatComposerTurnMutations.ts`：guidance onMutate 从会话缓存解析
- `web/src/components/conversation/conversationGuidanceSegments.test.ts`：新增乐观行归位用例，
- `npx vitest run conversationGuidanceSegments.test.ts ConversationView.test.tsx`：165 用例通过。
- `npx tsc -b`：无类型错误。

## 3.4.0 - 2026-11-24
- fix: 个人助理的助理状态、派遣任务、团队任务三类读取失败时各记录一条浏览器遥测（操作名、失败序号、是否有缓存、错误摘要），同一失败只记一次，便于下次定位「暂时查不到任务进度」的真实原因。

## 3.3.4 - 2026-11-24
- Split the session tab band into a center surface and a rail surface when the
- The band keeps its single-surface shape whenever the rail is closed or shown

## 3.3.3 - 2026-11-24
- Reverted the transparent/gradient tab strip band: the gradient depended on a pane-width
- Restored the solid tab surface; the leading 12px corner stays.

## 3.3.2 - 2026-11-23
- 消息内联编辑恢复即时输入：编辑框直接订阅会话草稿存储，不再等 400ms 草稿镜像才显示字符；同时去掉输入框与卡片的双层边框/底色，编辑区按内容自适应高度，只保留一层编辑态描边。

## 3.3.1 - 2026-11-23
- feat: 个人助理模型选择器在长目录下新增「可用模型」「最近使用」两个跨厂商分组，打开菜单即可直接选当前可用的模型，不必逐个展开厂商分组；搜索时仍只显示厂商分组，避免重复行。

## 3.3.0 - 2026-11-23
- Let the chat tab strip show the same pane gutter as the panes below it, so the

## 3.2.4 - 2026-11-23
---

## 3.2.3 - 2026-11-23
- 修正 composer 图片排队提示的措辞：原句 "图片会随这条消息一起排队，本轮结束后自动发送" 让人以为贴图即自动发出，实际必须点发送后消息才进队列，图片会一直留在附件区等待。
- 新句写明"图片会随发送一起排队，点发送后本轮结束即自动发出"，英文同步；纯文案，不改排队与上传行为。

## 3.2.2 - 2026-11-23
- perf: 图片附件进 tray 即后台上传，发送时不再等图；粘贴后无需等待即可发出

## 3.2.1 - 2026-11-23
- fix: 发送到 running 标记之间点停止会真正取消排队 turn，不再静默返回状态

## 3.2.0 - 2026-11-23
- feat: 服务厂商改为默认关闭，模型选择器只把已显式开启的厂商当作可用；操作者在模型设置里勾选需要的服务后再选模型，未启用的服务会在列表里标注原因而不是静默消失。
- feat: 服务商改为默认全部关闭，模型选择器里所有厂商初始都是未启用状态，由用户主动在模型设置中逐个开启；onboarding 主动新增的厂商即时可用。

## 3.1.4 - 2026-11-23
- perf: 排队 turn 停止先返回 stopping，中断快照改后台落盘

## 3.1.3 - 2026-11-23
- The top bar now names the frontend release this page is actually running plus when the backend started, and marks a stale pointer or a legacy-tree fallback instead of leaving both to a log line.

## 3.1.2 - 2026-11-23
- feat: 个人助理模型选择器把当前绑定模型与可用模型排到所属服务分组顶部，打开菜单即可确认当前选择，不必在长列表里滚动查找。

## 3.1.1 - 2026-11-23
- 个人助理重启后按原派单回执继续跟进，避免重跑已经派单的对话和产生额外模型用量。
- Codex 等支持 MCP 的外部 Agent 可与 Launcher 个人助理双向发起消息、回复并核对原请求回执。

## 3.1.0 - 2026-11-23
- tools：新增 agent_directory 工具，一次列出可发现的 Agent 及其对应会话，不必先知道 session id 才能联系对方。
- fix: Agent 会话的中断 turn 也写入续跑标记，重启后自动接上
- 个人助理重启后继续核对原任务回执，CLI 子任务补发已完成结果，已授权的项目 Agent 可查询联系人、发送消息并在原会话收取回复。
- 修复 Windows CLI Agent 的终端启动竞态，命令启动前先纳入终端进程组，关闭时统一结束子进程。
- 个人助理的派单工具可正常使用，工具策略里尚未注册的可选救援工具不再阻塞已有权限。
- **自动压缩倒计时对齐真实触发档**：面板原先把 `contextCompression.strategy.levels` 的最低档（`light`，0.6）当作自动压缩线，但 `light` 只参与策略分级、不执行任何压缩，导致 256K 窗口用到 155K（61%）就显示「0%」；现在绑定后端 `_should_automatically_compress` 实际使用的 `standard` 档（0.8），同一状态显示约 19%（≈50K），仅在档位集合缺少 `standard` 时回退到最小正阈值。图例文案同步更新。
- 压缩诊断补上 JSONL 与 Markdown 两个通道：`compress_turn_messages` 现在把压缩前/后/节省 token、级别、原因、是否生效一并写进 conversation 日志与回放文档，排查压缩问题时不必再跨到 turn_journal 关联。
- closeout now publishes a fresh frontend release when the merged diff touches web/, so the next restart serves the merged UI instead of the pre-merge build.
- closeout no longer leaves a silent publish gap on pending merged results: when cleanup fails and publish did not run (or was not requested), the result now carries explicit ``versionSync``/``push`` skipped markers and a ``next_action`` that names the ``--cleanup-only --publish`` recovery rerun.
- A guidance insert now clears the staged images and references it just consumed instead of leaving them in the composer.
- Guided inserts now hand image and reference attachments back to the composer, so the same message no longer appears in both the transcript and the input box.
- A guide submitted after its turn ended is no longer re-queued, so one input can no longer appear as two rows.
- A drained guidance receipt and the agent scene log now name the injected model message, so a later reader can tell which request already carried the steer.
- 引导消息不再永久停在「等待纳入」：本轮无法纳入时明确显示「已转下一轮」，会话空闲时提交的引导直接进入下一轮。
- 历史里由已结束回合遗留的引导行，会在该会话下一次回合结算时被清扫到下一轮队列。
- A guided insert now carries one client submission id from composer to journal, so the optimistic row is claimed by id instead of guessed by text.
- 撤销「结算时自动把未纳入引导重新入队」，避免同一条引导在时间线里出现两条、输入框又显示一遍排队提示
- A mid-turn guide now splits its turn at the guide sequence instead of lifting the row above work that ran earlier.
- `splitTurn` 在引导被消费后会保留一个空的 running tail shell，等待下一步工作；这个 tail 原先继承 turn 在引导之前的 `queued` stage，导致刚插入的引导下方显示"排队中"，读起来像是引导还在排队。
- 现在空 tail shell 固定用 `running` stage：引导已纳入当前轮，tail 表达的是"继续处理"，不是"还在排队"。有内容的 segment 行为不变。
- 验证：`conversationGuidanceSegments.test.ts` 与 `ConversationView.test.tsx` 163 项通过；`npx tsc -b` 通过。
- A turn that ends in a session you are not viewing now stops its spinner and status immediately instead of waiting for you to open that session.
- 修复思考栏只显示一两行：进度解说不再吞掉更长的思考内容，跨通道重叠仅在近似重复（较短一侧达到较长一侧 90%）时才去重。
- Session rail rows now carry the settled status patch for background sessions, so a turn finishing outside the open session updates the list in place instead of forcing a full index re-read; the rail also keeps polling while the index stream is disconnected instead of freezing until the session is opened.
- 工具结果不再把同一段摘要写两遍进会话 journal：`tool_result` 只保留 `result`，工具预览仍由 `tool_call_started` 承载，读取侧统一回退到 `result`。大型会话因此少存约 3.49 MB/会话，打开和回放更快。
- fix: hot restarts now write the restart-resume marker so startup recovery auto-resumes interrupted sessions, excluding the requester own turn.
- fix: 关闭阶段的空快照不再清空重启续跑标记
- Launcher 个人助理会话现在默认挂载开发工具（shell、文件编辑、测试、Git 读取），以会话工作区为边界走正常审批；无任务授权或伪造来源仍被拒绝。
- 个人助理工具调用预算默认改为无上限（maxCallsPerTurn=0），配置读取也把 0 当作显式无限制而不是回落到 16。
- Rail completion badges now light for a settle the index stream delivered while the operator was on another session: the "never read" silence in `sessionActivityIndicator` only suppresses first-paint history, and a live settle arriving through `/api/sessions/events` outranks it until the row is actually read. Starting a new turn on that row drops the mark again.
- 日志补齐 LLM 往返耗时、响应侧模型快照、请求配对序号与错误堆栈兜底，并在会话结束时写入条数与失败计数自检摘要，让「慢在哪、响应错配、日志残缺」可以直接从落盘 JSONL 读出，而不是靠时间戳猜。
- Runtime scene 保留窗口从 30 个包收紧到 10 个，配合字节预算进一步压低单机日志占用上限
- fix: 日志保留补上两处容量缺口——会话清理同时回收孤儿 payload 目录，runtime scene 在 30 个包之外增加 1 GiB 总字节上限。
- fix: CLI 发起的工作台重启现在按「操作员明确要求」处理，会中断正在运行的任务而不是排队等空闲；Runtime Manager 自动转发仍保持保护，被中断的任务沿用既有落盘记录，续跑语义不变。
- signature 来自既有的 `session_conversation_events_signature`，包含文件路径、
- 进缓存和出缓存都做深拷贝，因为调用方会把 message metadata 合并进拿到的 items。
- 缓存有界（4096 项），按访问顺序淘汰。
- Projection now bounds `reasoning.text` (400 chars) and `tool_call.input` /
- `GET /api/sessions/{id}/turns/{turnId}/items/{itemId}` re-projects one turn at
- The web transcript passes the canonical item id down to the reasoning cell and
- feat: 核心提示词新增「完整掌握再动手」纪律，禁止丢三落四式碎片完成
- web：左栏左上角改为 12px 圆角，与中栏卡片一致；右栏开关与其余三角保持不变。
- 打开右侧面板时不再改动中栏形状：删除 `centerPaneMeetsRail` 把中栏右上角压平的规则与条件类，右栏停靠只影响它自己的那一列。
- fix: 右栏停靠与浮层形态统一恢复 12px 圆角，左右面板各自成卡片；撤销此前的接缝压平，中栏右上角恢复圆角。
- 重启不再因控制回复丢失而报「重启未确认」：请求期间连接断开时继续等待新工作台就绪并自动重载，只有真正等不到才提示重启超时。
- fix: 重启标记里的会话在存储打开后立即恢复，不再等首帧预热门（实测拖到 10 分钟以上）
- fix: 重启续跑快速通道写入结构化场景事件，可从日志确认是否命中
- fix: 重启标记里的会话先于 journal 尾部判定恢复，被中断的会话不再等完整扫描
- **健康检查暴露产物陈旧信号**：`/api/health` 现在同时返回 `servingRelease`（进程启动时 pin 的产物）与 `activeRelease`（当前 `active.json` 指针），并用 `releaseStale` 标记两者不一致。重建前端后若未重启后端，可直接从 health 读出“需要重启”，不必再手动比对两份数据。
- 会话切换时，大型会话（约 30MB journal）首次打开更省一次解析开销：turn journal 逐行解析改用可选的 orjson 加速器，缺失时自动回退标准库 json，解码结果完全一致。
- Opening a long chat now returns its first page much faster: the transcript no longer rebuilds assistant timelines for every turn in the session before rendering the visible window (cold read on a 30MB session dropped from ~2.1s to ~1.7s, with byte-identical detail payload).
- Settled index hydration no longer escapes into turn finalization: a projection failure while publishing the settled rail patch now degrades to the bare "this row moved" frame instead of raising from the turn-completion path, so a finished turn can never be reported as a crashed worker because its rail row could not be hydrated.
- Publish a running status patch to the session index stream when a session starts running, and apply index patches to the per-Agent tab cache so the rail updates without opening the session.
- 修复 Agent 目录工具缺少元数据导致整个工具目录加载失败、会话回到「需要继续」的问题。
- 内置工具注册改动自动验证完整目录。共享集成目录必须保持在 `main`，本地推送无法绕过验证流程更新 `main`。
- 修复会话初始化时无法调用附加工具策略合并函数的问题，恢复正常回合执行。
- Keep incremental codebase-map updates working when a file tool reports an absolute path outside the project; normalize to project-relative paths and ignore foreign paths.
- Round the session tab strip leading corner so it stops reading as a square block above the conversation card.
- Problem: the tab strip painted one white band across the centre pane and the
- Change: the strip background is transparent and a gradient paints only the
- Owner: web/src/routes/ChatCodingRoute.styles.ts, web/src/design/workbench-frame.css
- Verification: closeout frontend contract; visual check after restart.
- 会话切换后时间线不再上下闪动：两处滚动容器关闭浏览器 overflow-anchor，恢复位置改为等实测行高连续稳定后再停，而不是固定补一帧。
- 顶栏任务数改为单一数据源：`/api/runtime/summary` 的同一次快照同时携带 workRuns 与运行中 runtime task 卡片，前端只读这一个来源，不再把两个独立轮询的结果相加。
- 移除主壳里第二个 `/api/runtime-tasks` 轮询（15 秒节奏、无后台刷新），任务开始或结束时不会再出现数字与自身下拉菜单对不上的那一个轮询间隔。
- `/aux` 的任务面板仍走原有 `/api/runtime-tasks` 接口，行为不变。
- 契约测试同步：`AppShell.layout.test.ts` 断言单一读取源，`AppShell.startup.test.tsx` 不再期望后台拉 `/api/runtime-tasks`。
- fix: 重启续跑标记统一由停止入口写入，任何关闭路径都不会再漏记被中断的会话
- Keep the virtual timeline host out of the browser's scroll anchoring so a
- 前端静态资源改为按内容哈希长缓存，并只对 /assets/* 启用 gzip，缩短首屏与路由切换的加载时间
- 用户主动发起的重启现在以 operator-restart 身份中断正在运行的会话，而不是以 forwarded 身份无限排队；被中断的会话仍按既有重启恢复逻辑续跑，self-evolution 的“空闲再重启”保持不变。

## 3.0.3 - 2026-11-19
- fix: 上下文面板的「距自动压缩还剩」改为绑定后端 `standard` 档真实触发线；此前取最低档 `light`（只是策略分级、不执行压缩），61% 的 256K 窗口就显示 0%，现在同一状态显示约 19%（≈50K）。
- fix: 会话分组标签同时常驻运行中与已完成两个计数，数字放在彩色圆点内，为 0 时保留占位不再隐去，切换任务时标签宽度不跳动。
- 右栏停靠展开时中栏右上角改为直角，消除两栏接缝处的圆弧缺口；右栏收起后恢复圆角。
- feat(agents): Agent 可在共享工具包之上追加额外策略包的允许工具，追加只增不减、被 blocked 的工具永不进入结果、基础包已授予的工具不会被追加包移除；未配置该字段的 Agent 生效权限完全不变。

- feat: 会话内「已从重启中恢复」提示改为两行安静卡片，任务名不再被截断，时间右对齐，整块内容自适应宽度。
- 右栏停靠展开时，中栏与右栏接缝处的圆角真正压平（此前被 workbench-frame 的 important 简写覆盖，类名生效但视觉无变化）。
- 停靠态右栏展开时中栏右上角改为直角，消除两栏交界处的圆弧缺口；右栏收起后恢复圆角。
- 右栏顶部工具栏改为透明并加下边框，圆角不再被浅灰底吃掉；停靠态左栏去掉永远用不上的滚动条预留，右侧不再留 9px 灰带。
### Fixed
- fix: 切换分组会话时先切路由再清理右栏，避免当前会话在两个分组之间来回闪。
- fix: 分组标签的运行中/已完成计数移到名称右侧，两个数字与总数并排在同一侧。
- fix: 打开工作台时把 Launcher 控制面端口一并登记进实例表；此前只记后端端口，Launcher 重启时找不到可发命令的控制端点，于是静默返回成功而不重启。
- fix: 会话分组标签不再保留 6px 色点，组色只由标签底色承载，腾出横向空间。
- fix(chat): 分组色点不再被基础灰底覆盖，组色在分组标签上稳定生效
- fix: 实例清单写入中途留下的孤儿临时文件（`.<hex>.instances.json`）会在启动协调前被清理，不再无限堆积
- fix: 打开工作台时把实例登记进 launcher 清单，`restart` 不再找不到运行中的后端；写入中途失败的临时文件也会在下次启动时被清理
- fix(chat): 引导 chip 只在等待/未确认时显示，纳入或转入下一轮后回到普通消息行；被转入下一轮的引导不再在时间线上重复出现。
- fix: 引导回执只属于提交它的会话和仍在运行的 turn，turn 结束或切换会话后不再留下「已插入当前 turn」的持续提示。
- fix: 切换会话不再整表重测行高，消除切换时的主线程卡顿与首访白屏
- fix: 恢复扫描先续跑被中断的会话，再摊开空闲历史
- fix: 会话分组标签的底色改由组色浅染承载，不再因包含选中会话而整块变蓝
- 对话输入框在引导回执旁边不再重复提示排队；同一条引导输入只显示一行，未获服务端确认时不再标成「已接收」；被单行截断的工具命令悬停可看全文。

- fix: `npm run build:release` 走 Launcher 同一套锁、BuildKey 与原子发布，手动构建不再只刷新 web/dist 而落不到工作台所服务的 release
- fix: 会话索引流重连后重新读取一次会话列表，断连期间丢掉的 turn 完成帧不再需要手动切换会话才补上。

## 2.5.2 - 2026-11-17


### Changed
- fix: keep inline message edit keystrokes in the composer draft store
- fix: refresh the frontend release before rebuilding the desktop shell
- fix: 未确认发送提示回到输入框上方并放宽发送准入预算
- fix(git): require a live integration claim before moving main
- fix(launcher): wait for packaged Electron processes before replacing shell
- test(runtime): isolate launcher open tests from live backend freshness
- fix(launcher): ignore chat snapshots owned by exited processes
- fix(launcher): recover crashed chat turns through guarded CLI restart
- perf(claims): keep dependency trees out of the dormancy scan
- fix(launcher): recover workbench when a live package directory is locked
- fix(chat): spin the session indicator for a fresh optimistic turn
- test(session-archive): assert the archive wiring at its workbench owner
- fix(workbench): reload the window when a newer frontend release lands
- fix: resume interrupted turns after a requester-less hot restart
- fix(tone): carry optimistic running into directory, index and browser rows
- fix(platform-version): keep the version badge readable beside the update bar
- fix(platform-version): drop the extra pending dot and lift the badge contrast
- refactor(tools): stop re-embedding the shell dialect rules in tool schemas
- feat(authorization): tell the model why a visible tool cannot run this turn
- feat(chat): make guidance insert paint immediately and report where it landed
- feat(chat): show group status counts and drop the neutral dot
- feat(platform-version): keep the version on one quiet line beside the update banner
- fix(chat): separate session tabs from group chips by shape
- feat(chat): persist guidance delivery and settle undrained steers
- feat(guard): require an Unreleased line for product commits


## 2.0.1 - 2026-11-16

### Added
- 平台版本按本地演进节奏自动推进：每次带 Unreleased 声明的合入结算一个小版本，满 5 个进中版本，满 10 个进大版本；\`/platform-version\` 页面实时展示当前版本、build、档位进度与结算记录。

## 2.0.0 - 2026-10-03

### Breaking

- Persisted LLM operator config must be schema v2. Recognizable schema v1 files, including `role_bindings`, are upgraded in place by a one-shot upgrader. Inputs that cannot be upgraded leave the original file unchanged and are not read at runtime.

### Added

- 炒股智能体 opens from the specialist menu or `/finance` into its own chat. The first visit creates a general agent, an empty report library, and a session without calling a model. Public news in that chat is reference only and is not filed. The assistant does not collect accounts, holdings, or amounts, and it cannot place orders.
- An agent can bind the virtual-human life plugin. Only an explicitly enabled binding keeps a schedule, mood, memory, and proactive messages. Other agents stay unchanged.

### Changed

- Chat panel widths are stored only in `paneLayouts.chat`. A leftover `shell.chatPanelWidths` value is copied once when the canonical value is missing, then dropped.
- Agent log diagnosis now leads with the scene summary, how many times it repeated, and the primary reason. The default result names the evidence files to open.

### Removed

- The workbench no longer redirects `/chat-rooms`, `/agents/teams`, `/agents/memory/*`, or `/evolution`. Use `/chat`, `/teams`, `/memory/*`, `/supervised-evolution`, or `/self-evolution`.

### Notes

- Old compatibility paths now follow `docs/standards/development-standard.md` §25.
- This product version is 2.0.0. The desktop shell package version remains 1.0.16.
- These notes cover the user-visible changes recorded since 1.1.2. They do not list internal launcher, startup, and test fixes.
- Restoring the 1.1.2 label does not rewrite an operator config that has already been upgraded to schema v2.

## 1.1.2 - 2026-08-06

Five-wave structure pass:

1. **Teams SC phase island** — `TeamsWorkbenchWithScPhase` lazy-loads SC composition (Mid/Tail + compose + shell surfaces). Eager `TeamsRoute` ~110 KiB; SC phase ~261 KiB secondary chunk.
2. **Foundation bag hygiene** — `buildTeamsScLayerInput` + launch-guard ref for late SC flags.
3. **Chat** — `conversationTurnRowMemo` extracted from `ConversationView`.
4. **CliAgent** — pure terminal presentation helpers extracted (panel already route-lazy).
5. **Backend** — `session/projection_codex_transcript.py` extracted from `session/projection.py` (~480 lines).

## 1.1.1 - 2026-08-06

- Teams: SC inject wrappers and workflow stage modules mount panels via `teamLazyPanels` / dynamic import so workspace packs leave the eager `TeamsRoute` graph.
- Teams: memory index and standalone SC stage panel no longer static-import into the route bag.
- Bundle: `TeamsRoute` ~396 → ~383 KiB residual; SC pack lands as secondary `teamSourceCollectionPanels` chunk.

## 1.1.0 - 2026-08-06

Public baseline after the post-1.0.16 workbench stretch. Version number and this note catch up to code that already shipped on `main`.

### Product surfaces

- Teams research home: flow strip + organization canvas as the default workspace (stage board for stage work).
- Chat: harder turn/projection paint path, SessionTurnItem as the UI projection source, companion rail i18n, create-session optimistic shell fixes.
- Shell: status chips alignment; browser close/refresh guard uses a stable `beforeunload` bind (workbench + launcher) plus a one-shot unload pass (memory + sessionStorage) so intentional refresh does not flash a dead dialog.
- Source-collection / experiment stage chrome: command-bar step chips, search brief layout, stage advance gates.
- VUI: shadcn-aligned primitives (dialog, popover, dropdown, tabs, selects) rolled across shell, chat, config, and teams.

### Engineering

- Large-route extracts: ChatCoding workbench, Teams spines / SC stage modules, Config and Evolution workbench slices, conversation session scroll memory module.
- LLM: native wires, Anthropic prompt-cache alignment, agent-kernel related wiring on main.
- Docs: living vs archive authority; open-source packaging (MIT, CONTRIBUTING, SECURITY, issue/PR templates); README rewritten in plain product language.

### Notes

- Still a local-first workbench: operator config stays outside the git tree.
- GitHub Actions CI remains manual (`workflow_dispatch`) to limit minutes; local hooks / quality gate remain the default gate.

## 1.0.16 - 2026-06-12

- Added a Challenge Cup source-collection search execution API that runs metadata-only query batches from existing assignments.
- Wrote automated search results into DataRecords and imported them as source_manifest candidates without formal Team Knowledge, RAG, or official graph writes.
- Added a Teams knowledge-collection action for executing the next search batch and showing search/writeback/import events in the conversation-style trace.
- Updated the Challenge Cup flow HTML to M6.17 and documented the metadata-only boundary before full webpage/PDF retrieval is added.

## 1.0.15 - 2026-06-11

- Made Challenge Cup knowledge-collection start/continue visibly reuse active source-collection runs instead of appearing idle.
- Returned continued source-run context from research stage startup so the Teams page can show run id, records, open assignments, query count, and external-search boundary.
- Updated the Challenge Cup flow HTML to M6.16 and clarified that the current search stage is still contract/writeback-only until a real external search executor is connected.

## 1.0.14 - 2026-06-09

- Slimmed ordinary short chat turns by skipping heavy runtime context and tool binding only when the message is clearly low-intent dialogue.
- Hardened lightweight chat intent detection with token-aware English markers so incidental substrings do not disable the lightweight path.
- Added server-registry support to the local model monitor so operators can switch monitored model hosts with `-ServerId`.
- Documented the local model monitor registry shape and replaced the example local-model entries with portable server A/B placeholders.
- Added regression coverage for monitor script parsing, registry resolution, and personal-path hygiene.

## 1.0.13 - 2026-06-09

- Recovered supervised-evolution harness evidence so run summaries include task, command, output, and workspace artifacts even when evidence tables are initialized late.
- Hardened Git memory transaction-table initialization so missing evidence containers are recreated without misclassifying existing state.
- Added regression coverage for supervised harness evidence recovery and Git memory transaction table repair.

## 1.0.12 - 2026-06-09

- Densified the Memory workbench layout so operational memory panels use tighter spacing, better clipping, and verified layout coverage.
- Improved prompt cache hit stability by preserving history-before-volatile-context ordering and reusing fresh Memory overview section cache entries when signatures remain unchanged.
- Added regression coverage for prompt-cache ordering, Memory overview cache reuse, and Memory route layout density.

## 1.0.11 - 2026-06-09

- Changed Config apply to merge only the fields changed from the setting page's original baseline, preventing stale drafts from overwriting unrelated current settings.
- Added path-level conflict detection so concurrent edits to the same config field are blocked while unrelated current changes are preserved.
- Added config apply logs for apply mode, changed paths, and touched model IDs, plus regression coverage for patch merge behavior and ConfigRoute apply payload baselines.

## 1.0.10 - 2026-06-09

- Guarded supervised worktree candidate cleanup so discard actions only remove owned candidate worktrees or legacy harness temp worktrees, never arbitrary development worktree paths.
- Added cleanup audit evidence for skipped or failed candidate deletion into the run snapshot and runtime-scene logs.
- Added regression coverage for owned candidate deletion, unowned path skip behavior, and legacy harness temp-path bounds.

## 1.0.9 - 2026-06-09

- Extended the Launcher runtime-manager restart wait window so guarded rebuild/close/open transactions can finish without the outer `-Action restart` call timing out near completion.
- Added Launcher regression coverage for the explicit `restart_workbench` wait timeout and forwarded command flags.

## 1.0.8 - 2026-06-08

- Coalesced duplicate Launcher close requests so repeated stop clicks join the in-flight close instead of queueing extra shutdowns.
- Skipped residual process cleanup for already-closed clean Workbench observations while preserving strict cleanup for manager shutdowns and real residual evidence.
- Added segmented Launcher shutdown timing evidence to runtime-scene and control logs so slow stops identify the backend, port wait, browser, or closure-snapshot phase.

## 1.0.7 - 2026-06-08

- Made the Challenge Cup research team surface show one selected workflow node at a time, with Source Collection, Coordination, Ingestion, Candidate Graph, Candidates, Discussion, and Canvas separated behind the team-level index.
- Unified the synced research team display name to `ai科学研究团队` and kept the canvas as an auxiliary view instead of the default right-panel content.
- Bound source-collection run assignments to functional team Agents from the Team canvas when available, while preserving the contract-only boundary with no external search, formal Team Knowledge, RAG, or official graph writes.

## 1.0.6 - 2026-06-08

- Switched the backend ready wait loop to a direct HTTP ready probe instead of full backend liveness scans on every startup poll.
- Tightened Launcher backend ready polling from 500ms to 250ms while still requiring a successful Workbench HTTP response before reporting the runtime scene ready.
- Added Launcher regression coverage for the faster HTTP-ready wait contract.

## 1.0.5 - 2026-06-08

- Removed the startup-ready-path browser process memory snapshot so opening the managed Workbench window no longer waits on an unsupported multi-second process scan.
- Changed Launcher backend readiness checks to probe the Workbench root URL first, with `/api/health` retained as a fallback, reducing startup wait time while preserving API health semantics.
- Added Launcher regression coverage for the non-blocking browser memory evidence path and root-first readiness probe.

## 1.0.4 - 2026-06-08

- Marked managed Workbench sessions ready before attaching the desktop supervisor so Launcher restart/open commands finish after the backend and window are live.
- Started supervisor attachment as a non-blocking hidden background step with runtime-scene evidence for ready, attach-started, and attach-failed paths.
- Added launcher regression coverage for the ready-before-supervisor lifecycle order and preserved full Launcher script test coverage.

## 1.0.3 - 2026-06-08

- Prevented the PowerShell Launcher frontend dependency and build paths from invoking npm `.cmd` wrappers, avoiding transient Windows cmd flashes during startup.
- Switched Launcher frontend build execution to direct Node.js package entrypoints for TypeScript and Vite while preserving runtime-scene build logs.
- Added launcher regression coverage so frontend build and dependency flows cannot silently return to cmd shim execution.

## 1.0.2 - 2026-06-08

- Blocked direct Launcher and Workbench window closes while the managed project is still running, using browser beforeunload confirmation plus lifecycle telemetry.
- Preserved controlled Launcher stop/restart flows by sharing a short-lived lifecycle-operation marker with the Workbench window.
- Added regression coverage for running, partial, closed, and controlled lifecycle close-guard states.

## 1.0.1 - 2026-06-08

- Fixed supervised-evolution judge marker extraction so prompt examples cannot override the real final judge response.
- Hydrated referenced conversation payload files before summarizing supervised Agent judgments, preserving real PROMOTE/HOLD decisions and scores in persisted reports.
- Added regression coverage for referenced LLM responses and prompt-example marker noise.

## 1.0.0 - 2026-06-08

- Promoted Vibelution to the stable 1.0.0 line across the canonical backend version source and frontend package metadata.
- Recorded the stable mainline contract after the Launcher lifecycle, runtime-scene diagnostics, supervised evolution surfaces, and multi-agent worktree workflow became inspectable as one product baseline.
- Kept this release bump scoped to version metadata and changelog documentation; no runtime behavior, API contract, or evaluation harness code changed in this release commit.

## 0.12.1 - 2026-06-08

- Added the Challenge Cup AI research team source-collection execution panel to the Teams surface, with run startup, assignment/query visibility, and manual result writeback into candidate source records.
- Kept the source-collection UI on the candidate side of the knowledge boundary: no external search execution, no formal Team Knowledge writes, no RAG writes, and no official graph publication.
- Hardened Launcher/workbench state reconciliation and supervised-evolution transaction closure so merged development rounds refresh and close more reliably.

## 0.12.0 - 2026-06-08

- Added lightweight runtime-manager live-control probes for evolution control surfaces, reducing expensive process inventory work during polling while preserving lifecycle evidence.
- Added agent-judged Terminal-Bench-style supervised evaluation support with explicit non-official score labeling, limited bundle materialization, and judge-artifact tests.
- Split heavy shell surfaces into lazy AppShell utility/status panels and tightened topbar responsive behavior for dense launcher/workbench layouts.
- Added chat-review candidate detail loading and self-evolution overview caching so review and evolution surfaces stay responsive.
- Switched the default Workbench window mode to fullscreen across product defaults, example config, and launcher-facing tests.

## 0.11.5 - 2026-06-08

- Kept Workbench shell and Chat startup data loading alive while the managed window is hidden, using a bounded startup warmup instead of permanent high-frequency background polling.
- Allowed Chat session streams to connect during startup warmup and logged warmup state in browser telemetry.
- Adjusted managed Edge launch flags to avoid background networking and timer throttling during startup.

## 0.11.4 - 2026-06-08

- Added a traceable Challenge Cup data-search plan contract to source-collection run startup, including query seeds, planned queries, role assignment inputs, and result writeback boundaries.
- Extended `/api/teams/{team_id}/workflow-orchestration/source-collection-runs` with query seed, language, source type, and max-results inputs while keeping the slice contract-only with no external search execution.
- Updated the Challenge Cup flow HTML to show M6.5 data-search planning as the next step in the source-collection Agent workflow.
- Fixed permanent Agent deletion so active Agents can be purged directly, including solo chat-room cleanup and direct-session tombstone preservation.
- Preserved deleted-Agent session history without allowing session repair to recreate purged Agents.
- Kept unresolved current LLM bindings visible in Agent model slot selectors and preserved structured `llmBindings` in runtime scene child logs.
- Added management-center safeguards for bulk Agent purge, generated-tool deletion, and prompt-template reset/deactivation, while making Skill bulk edit/delete visibly read-only.

## 0.11.3 - 2026-06-07

- Added a Team workflow source-collection run launcher that creates a generic DataProcessing run plus functional collection assignments for the AI research team.
- Exposed `/api/teams/{team_id}/workflow-orchestration/source-collection-runs` so the research coordinator can start a traceable source batch before DataRecord import.
- Updated the Challenge Cup flow HTML to show source-collection run startup as the entry into the data-gathering Agent workflow.

## 0.11.2 - 2026-06-07

- Removed archived Team member Agents from extra group rooms during Team archive cascade, while preserving the existing linked Team room deletion behavior.
- Added Team archive cleanup evidence with removed room ids and per-Agent room cleanup mapping in runtime scene events.
- Refreshed Team archive frontend caches for Agents, mode bindings, chat rooms, sessions, conversations, config workspace, and project bus state.

## 0.11.1 - 2026-06-07

- Added a Team workflow bridge that imports generic DataProcessing records into Challenge Cup `source_manifest` candidates while preserving run, record, quality, and collection-trace metadata.
- Exposed the bridge through `/api/teams/{team_id}/workflow-orchestration/data-processing/runs/{run_id}/records/{record_id}/source-candidate` with idempotent duplicate handling.
- Updated the Challenge Cup flow HTML to mark DataRecord-to-source-manifest import as the handoff from generic collection to the AI research team candidate workflow.

## 0.11.0 - 2026-06-07

- Added the generic data-processing substrate with profiles, runs, records, collection assignments, collection outputs, and status APIs under `/api/data-processing`.
- Persisted data-processing runs under `workspace/data_processing/runs/<runId>` so agent-driven source collection can be tracked before any domain-specific knowledge publication.
- Recorded safe runtime scene events for data-processing run, record, assignment, and output activity while keeping raw source content out of lifecycle logs.
- Updated the Challenge Cup flow HTML to position data processing as the generic source-collection layer feeding the AI research team workflow.

## 0.10.46 - 2026-06-07

- Added bulk selection bars to the Agent, Prompt Template, Tool, and Skill management pages.
- Added safe bulk actions for Agent prompt assignment/archive, prompt category/reset/deactivate, and generated-tool enable/disable/delete while preserving existing per-item protection rules.
- Kept the Skill library read-only while adding bulk command copy and disabled edit/delete controls with explicit read-only guidance.
- Hardened supervised-evolution startup with runtime-manager source freshness checks and safer active-work probe failures.
- Added guarded restart frontend build preflight and Launcher desktop-entry validation before closing a running workbench.
- Improved supervised evaluation environment handling, memory detail surfaces, and related workbench UI affordances.

## 0.10.45 - 2026-06-07

- Added read-only communication briefs to the Challenge Cup workflow coordination status API, mapping queue items to target functional Agent roles and suggested delivery channels without sending messages automatically.
- Surfaced coordination brief targets and channel hints in the Teams research workflow panel while keeping transfer, approval, and formal-knowledge writes disabled.
- Updated the Challenge Cup flow HTML to document coordination briefs as the bridge between workflow queues and later team communication dispatch.

## 0.10.44 - 2026-06-06

- Optimized Agent Center loading by reusing repaired Agent registry snapshots, batching Agent API hydration and runtime history reads, and logging slow `list_agents` hydration breakdowns.
- Added Agent creation tool packages in the Web Agent Center, while keeping per-tool policy tuning available after creation.
- Hardened direct-session Agent indexing, archive/purge cleanup, team-linked chat room cleanup, and runtime LLM binding diagnostics with focused lifecycle evidence.
- Removed stale legacy `llmConfigId` flow-canvas persistence from the frontend contract and aligned visible copy around Agent model slots.

## 0.10.43 - 2026-06-06

- Added a read-only Challenge Cup workflow coordination status API that groups pending transfers, rework candidates, stewardship items, blocked candidates, and active work for the research team.
- Surfaced the coordination queue in the Teams research workflow panel without adding automatic transfer, approval, or formal-knowledge write controls.
- Updated the Challenge Cup flow HTML to show the coordination queue as the team organization layer for research review and knowledge-governance handoff.

## 0.10.42 - 2026-06-06

- Collapsed low-frequency Chat/Coding session diagnostics behind a compact context diagnostics disclosure while keeping status, LLM input, token speed, current task, and prompt-cache facts visible.
- Kept previous-turn context/cache composition and compression details available inside the diagnostics disclosure instead of occupying the default left rail.
- Renamed ordered execution-trace expansion copy from tool-call language to execution-detail language so mixed thought/status/tool chains are labeled truthfully.

## 0.10.41 - 2026-06-06

- Added a Teams workspace knowledge-ingestion status panel for the Challenge Cup research team, showing staged source/candidate/steward/review/official-sync progress from the read-only status API.
- Surfaced action items and official Knowledge/RAG/Graph boundaries in the research workflow panel without adding approval or write controls.
- Updated the Challenge Cup flow HTML to mark the Teams status funnel as the visible coordination entry for the knowledge ingestion process.

## 0.10.40 - 2026-06-06

- Added a read-only Challenge Cup knowledge-ingestion status API for Team workflows, summarizing CandidateStore progress, candidate validation, candidate graph health, Team Knowledge proposal/item counts, and official sync boundaries.
- Returned staged action items for source collection, candidate screening, steward-pack review, and official graph sync without creating KnowledgeItems, writing RAG content, or generating new candidate graph snapshots.
- Updated the Challenge Cup flow HTML to mark the knowledge-ingestion status view as landed and document the pending-review versus official-sync boundary.

## 0.10.39 - 2026-06-06

- Added a shared Agent Turn Runtime facade for chat, self-evolution, and supervised-evaluation runs, producing common runtime metadata and prompt-cache partitions.
- Wired self-evolution executor turns to record safe `turnRuntime` diagnostics in lifecycle logs without changing run-state, carryover, or transaction semantics.
- Propagated supervised Agent runtime metadata through harness child-process environment variables so baseline and candidate runs keep isolated cache scopes while reusing the shared turn contract.
## 0.10.38 - 2026-06-06

- Split prompt-cache usage observation into cache read hits, cache writes, and uncached input tokens across LLM logs, session detail APIs, and the Chat/Coding status UI.
- Added stable per-agent/per-session/per-model prompt cache partitioning for chat turns so automatic cache keys no longer drift per turn.
- Recorded safe prompt-cache key hashes and cache composition diagnostics without logging raw cache keys or prompt text.

## 0.10.37 - 2026-06-06

- Added the Challenge Cup review rework/rejection closure path: transfer decisions can now return candidates to the smallest upstream revision node or archive rejected candidates in `metadata.rejectionArchive`.
- Candidate graph snapshots now exclude rejected/archive candidates from the active graph while reporting `archivedCandidateCount`.
- Updated the Teams research workflow graph stats and Challenge Cup flow HTML/technical plan to show the closed rework/rejection behavior.

## 0.10.36 - 2026-06-06

- Added a Candidate Graph panel to the Team workspace research workflow view, reading latest `candidate_graph` snapshots and rendering candidate nodes, evidence-direction edges, missing links, unreviewed nodes, and candidate-only boundary status.
- Added a Team workflow graph refresh action that reuses the existing candidate-only graph builder without writing formal Team Knowledge, RAG, or the official knowledge graph.
- Updated the Challenge Cup flow HTML and technical plan to mark Teams candidate graph visualization as landed.

## 0.10.35 - 2026-06-06

- Fixed Launcher `status` so it remains read-only: it now reports missing or incomplete Python dependencies without creating `.venv` or running `pip install`.
- Added an explicit `repair-deps` Launcher action for Python dependency bootstrap and kept mutating start/restart flows on the existing dependency repair path.
- Added pip install override support through `VIBELUTION_PIP_INDEX_URL`, `PIP_INDEX_URL`, and `VIBELUTION_PIP_EXTRA_ARGS`, with structured dependency status logging.

## 0.10.34 - 2026-06-06

- Added a read-only Research Workflow panel to the Team workspace for `research-team` / research-organization teams, showing workflow stage, CandidateStore totals, active workflow items, validation summary, and recent candidate states.
- Wired the panel to the existing TeamWorkflowOrchestration and candidate list APIs without adding transfer, approval, Team Knowledge, RAG, or graph write actions.
- Updated the Challenge Cup flow HTML and technical plan to mark the Team workspace workflow panel as landed.

## 0.10.33 - 2026-06-06

- Removed legacy `profileCards` and `profileCount` from the config workspace API contract, keeping Model Library access through `modelOptions`.
- Hid the legacy Tools config editor section from the Config page so tool-specific configuration stays with Agent/tool management surfaces.
- Changed direct Agent session renaming to update the Agent Directory display name, while child-session renaming updates only the task title and leaves Agent identity unchanged.

## 0.10.32 - 2026-06-06

- Added lazy-loaded Memory Graph node details through `/api/memory/knowledge-graph/node-detail`, returning full formal knowledge bodies only for the selected node and within Team Knowledge ACL boundaries.
- Updated the Memory graph detail panel to fetch and render selected node knowledge content with loading and truncation states while keeping the main graph payload body-free.
- Added runtime-scene diagnostics for node-detail views without logging knowledge content.

## 0.10.32 - 2026-06-06

- Changed Launcher and runtime stop/restart requests to reject active project work with `409 active_work_*_blocked` instead of queuing or silently stopping chat, group, evolution, or worktree runs.
- Added blocked active-work lifecycle evidence for runtime and launcher stop/restart paths, preserving active task state for later diagnosis.
- Updated Launcher copy so active work is presented as a hard stop/restart guard, with legacy deferred restart queue text marked as historical diagnostics rather than an automatic action.

## 0.10.31 - 2026-06-06

- Added a Challenge Cup paper-note autodraft API that turns a completed local PDF `sourceExtraction` into a `paper_note_draft` local-model invocation.
- Reused the existing Local Research Worker Model and CandidateStore recording path, preserving source refs, page-anchor evidence refs, validation, and source-candidate draft trace metadata.
- Updated the Challenge Cup flow HTML and technical plan to mark the first source-extraction to paper-note bridge as landed while keeping long-document splitting pending.

## 0.10.30 - 2026-06-06

- Added the Challenge Cup source-extraction API for local PDF `source_manifest` candidates, computing `sha256`, extracting page anchors and excerpts, and writing traceable `metadata.sourceExtraction` evidence back to CandidateStore.
- Kept source extraction inside the candidate boundary: failed extraction leaves the source in `source_needs_confirmation`, and no formal Team Knowledge, RAG, or official graph writes happen.
- Added `pypdf` as the runtime PDF text extraction dependency and updated the Challenge Cup flow HTML and technical plan to mark local PDF page-anchor extraction as landed while keeping automatic `paper_note` generation pending.

## 0.10.29 - 2026-06-06

- Fixed OpenAI-compatible `tool_chat` protocol routing so Xiaomi MiMo and similar providers with `compat_mode = "openai"` resolve to `openai_chat_tools` instead of falling back to `basic_chat_no_tools`.
- Preserved Qwen thinking and local runtime special routes while adding regression coverage for Xiaomi `tool_chat` tool support.

## 0.10.28 - 2026-06-05

- Expanded `officialResearchGraph` into the read-only Memory Graph when requested, adding formal research reference nodes and `official_*` edges while preserving the default high-level graph.
- Updated the Memory page to request `include=officialResearchGraph`, so formal Challenge Cup research trace edges are visible in the graph canvas without exposing full knowledge bodies.
- Updated the Challenge Cup flow HTML and technical plan to mark Memory Graph canvas expansion as landed.

## 0.10.27 - 2026-06-05

- Added official Challenge Cup research graph trace syncing on steward-pack approval, storing `officialResearchGraph` on the formal KnowledgeItem and `officialSyncRecord`.
- Translated steward-pack `sourceTrace` and `candidateIds` into formal `supports`, `maps_to`, `inspires`, and `approved_for_ingestion` edges without promoting candidate graph drafts directly.
- Updated the Challenge Cup flow HTML and technical plan to mark M5 formal graph trace metadata as landed, leaving only Memory Graph canvas expansion for a later slice.

## 0.10.26 - 2026-06-05

- Migrated approved Challenge Cup steward-pack proposal rating suggestions into formal KnowledgeItem pending rating reviews without auto-applying the score.
- Recorded `ratingSuggestionMigration` in `officialSyncRecord` and `knowledgeIngestion` metadata so approval, skipped, and failed migration outcomes are traceable.
- Updated the Challenge Cup flow HTML and technical plan to mark M5 rating suggestion migration as landed while keeping fine-grained formal graph edges for later.

## 0.10.25 - 2026-06-05

- Added the Challenge Cup steward-pack ingestion approval gate API, approving pending steward packs into formal Team Knowledge or rejecting them back to revision.
- Recorded `officialSyncRecord` evidence on steward candidates, including proposal, batch, KnowledgeItem, reviewer, RAG, and graph status boundaries.
- Updated the Challenge Cup flow HTML and technical plan to mark M5 approval-gate behavior as landed while leaving rating migration and fine-grained graph edges for later.

## 0.10.24 - 2026-06-05

- Fixed Agent Center runtime status so current direct-session cards ignore stale run snapshots from old direct sessions, while preserving those runs as historical diagnostics.
- Surfaced unresolved Agent dialogue model references as blocking health issues and showed the raw model ID in Agent Center instead of a misleading `-`.
- Kept Agent reset replacement direct sessions synchronized back to AgentDirectory so Agent Center and the Chat/Coding session list stay aligned.
- Added the Challenge Cup steward-pack knowledge-ingestion API, submitting valid `steward_pack_draft` candidates to Team Knowledge as a `SourceArtifact` plus pending `RefinementProposal`, with optional pending rating suggestion.
- Moved submitted steward packs into `steward_pending_knowledge_review` while keeping official `KnowledgeItem`, RAG, and graph writes blocked until the approval gate.
- Updated the Challenge Cup research-flow HTML and technical plan to show the M5 pending-review bridge and remaining official-sync work.

## 0.10.23 - 2026-06-05

- Added the Challenge Cup `steward_pack_draft` CandidateStore gate for knowledge-governance ingestion drafts, requiring traceable candidate IDs, target domain, source trace, proposal payload, rating suggestion, risk summary, and `approvalRequired=true`.
- Blocked ingestion drafts that try to write official Team Knowledge, RAG, or graph state before the approval gate.
- Updated the Challenge Cup research-flow HTML and technical plan to show M5 steward pack behavior and remaining official-ingestion work.
- Fixed Chat/Coding session deletion so deleting an Agent direct session clears the Agent's `directSessionId` instead of creating a replacement direct session that makes the conversation appear restored.
- Kept the Agent active in Agent Center after its direct conversation is deleted, while removing the deleted session from the chat index.
- Changed last-session deletion fallback to create a plain empty "新会话" conversation without Agent binding.

## 0.10.22 - 2026-06-05

- Added a unified Model Library test control: choose one saved model and run a text connection test from that single button.
- Extended `/api/config/test-llm` to accept `modelId`, using the selected model library entry and its unique key binding through a temporary probe profile.
- Kept per-row Model Library actions focused on edit, image capability check, and delete, with model test diagnostics now logging the tested model ID.

## 0.10.21 - 2026-06-05

- Fixed Agent Center debug reset pending state so only the Agent being reset shows "resetting", while other Agent detail views remain usable.
- Added Agent reset requested/failed runtime-scene diagnostics at the API boundary, complementing the existing completed event so reset crashes and validation failures are traceable.
- Restored resetToolPolicy behavior for work-session Agents to the session default tool package instead of an empty default policy.

## 0.10.20 - 2026-06-04

- Surfaced live Chat/Coding model status while streamed LLM calls retry, fail, or fall back to non-streaming invoke, so the assistant output area no longer appears idle during retry backoff or fallback work.
- Added safe `llm:status` breadcrumbs with session/turn context and lifecycle logging for retry, fallback-started, fallback-succeeded, and failed states.
- Preserved fallback non-streaming assistant replies in the live session stream when the final result is otherwise only a control marker.
- Added the Anthropic thinking request contract for Claude Opus 4.7 via ATPify, including `thinking_type` / `thinking_display` model fields, payload injection, and safe runtime-scene diagnostics for requested and observed reasoning.

## 0.10.19 - 2026-06-04

- Added `conversation_log_inspect_tool`, a read-only JSONL conversation log inspector that summarizes candidate logs, event counts, LLM/token usage, tool-call sequences, errors, repeated calls, and large-result inefficiency signals without shell execution or raw full-log expansion.
- Added the new log inspector to the built-in tool registry and the 会话 Agent 基础包, with safe fixed-argument registry testing.
- Changed work-session Agent defaults so new and repaired chat/session Agents receive a private read-only session tool policy that includes `conversation_log_inspect_tool`; Agent Center work-session creation now lets the backend default policy apply instead of requiring a manual tool package.

## 0.10.18 - 2026-06-04

- Reduced Chat/Coding background polling while a direct session SSE stream is connected, pausing session, conversation, and team index polling until the stream disconnects or the user switches surfaces.
- Added low-noise `session.detail_snapshot.published` runtime-scene telemetry for active SSE subscribers, including snapshot publish latency, subscriber count, delivery/drop counts, message count, and current phase.
- Updated focused backend and ChatCodingRoute layout tests for the stream-backed polling and telemetry contract.

## 0.10.17 - 2026-06-04

- Clarified Chat/Coding context indicators so session message history estimates and runtime context compression estimates are displayed as separate scopes.
- Added `source`, `scope`, `tokenBasis`, and `limitBasis` metadata to runtime `contextCompression` payloads so the UI can explain why compression percentages differ from session history usage.
- Expanded Chat/Coding provider-failure notices with safe user-facing reason summaries such as quota exhaustion, deprecated sampling parameters, authentication failure, context limit, timeout, and upstream gateway failure.
- Updated Chat/Coding layout tests and runtime summary tests for the new context-scope contract.

## 0.10.16 - 2026-06-04

- Rebuilt `code_symbol_tool` as the native project code context graph tool, replacing the old Python-only outline/entity/definition/hover contract with status/index/search/explore/inspect/references/impact/affected_tests/files modes.
- Added a local cache-backed project index for code, frontend, docs, config, and workspace prompt assets while excluding runtime-history noise.
- Updated agent guidance, tool metadata, reading strategy, runtime observations, and focused tests for the new graph-based code navigation contract.

## 0.10.15 - 2026-06-04

- Added per-turn `llmUsage` to chat session details, sourced from provider usage metadata only.
- Changed Chat/Coding status display so "本轮真实输入" shows provider-observed input tokens, while missing provider usage is shown as unavailable instead of estimated.
- Kept session history context as a separate estimate and added runtime-scene events for recorded versus missing LLM usage.

## 0.10.14 - 2026-06-04

- Increased Launcher route information density by replacing repeated lifecycle cards with a compact lifecycle matrix.
- Consolidated control-plane evidence, recent command results, recent events, and guardian responsibilities into tighter console tables.
- Fixed narrow viewport Launcher layout so panels keep natural height and no longer visually overlap.

## 0.10.13 - 2026-06-04

- Changed the desktop launch chain so Start Menu / desktop entry opens the Launcher control surface first instead of directly starting the full workbench lifecycle.
- Added a `launcher_control_surface` session role so runtime and launcher status distinguish Launcher-only backend/control UI from a started project bundle.
- Hardened launcher stale-state cleanup by ignoring tracked backend PIDs whose command line no longer matches a launcher-managed backend.

## 0.10.12 - 2026-06-04

- Restored provider-agnostic LLM reasoning capture for OpenAI-compatible/local providers by centralizing reasoning field aliases and explicit `<think>` / `<thinking>` tag extraction.
- Kept hidden reasoning out of visible assistant content, including streamed think tags split across chunks.
- Added runtime-scene reasoning diagnostics with source and character-count summaries for invoke, stream, and stream fallback paths.

## 0.7.5 - 2026-06-01

- Added `/api/memory/usage-contract` as the cross-system contract for how Agent private memory, Team knowledge, Team chat, self evolution, supervised evolution, and external artifacts use the memory platform.
- Visualized the usage contract in `/agents/memory/knowledge`, including system domains, allowed read/write paths, prompt defaults, current contract state, and forbidden actions.
- Locked the evolution boundary in tests: evolution evidence may register sources and proposals, but it cannot directly create formal Team knowledge without reviewer confirmation.
- Logged contract reads through `memory.usage_contract.viewed`.

## 0.7.4 - 2026-06-01

- Added knowledge operations health APIs, Agent tools, and UI panels that surface orphan sources, pending proposals, pending rating suggestions, and unrated formal items without mutating knowledge.
- Added read-only governance plan APIs, Agent tools, and Memory Library visualization with explicit `planOnly` boundaries and recommended next tools.
- Added `exact` / `semantic` / `hybrid` knowledge search mode support with lightweight local token-overlap scoring and visible match reasons.
- Logged health and governance plan reads through `knowledge.operations.health.viewed`, `knowledge.governance.plan.viewed`, `knowledge.tool.operations_health.queried`, and `knowledge.tool.governance_plan.queried`.

## 0.7.3 - 2026-06-01

- Added the Knowledge Steward workbench API at `/api/knowledge/steward/workbench`, aggregating steward identity, open governance tasks, read-only recommendations, staged next actions, and acceptance checklist evidence.
- Added ToolPolicy-gated `knowledge_steward_workbench_tool` for the protected Knowledge Steward Agent so Agents can inspect the unified governance workflow without applying, deleting, changing ACLs, or bypassing reviewers.
- Visualized the steward workbench in `/agents/memory/knowledge`, including governance stages, next actions, and the review-safe acceptance checklist.
- Logged workbench reads through `knowledge.steward.workbench.viewed` and tool reads through `knowledge.tool.steward_workbench.queried`.

## 0.7.2 - 2026-06-01

- Allowed `terminal_bench_core` to run through the Vibelution custom harness as a non-official Terminal-Bench evaluation, while keeping Harbor/Docker official verifier status pending.
- Marked dataset, bundle, case, decision, proposal, API, and UI payloads with `evaluation_mode=custom_harness`, `official_verifier_status=harbor_pending`, `official_score=null`, and a Vibelution custom score label.
- Kept explicit official-mode launches blocked until the Harbor/Docker `/app` sandbox and official verifier are wired in.
- Logged custom-harness Terminal-Bench starts through `supervised_run.preflight.custom_harness_non_official` for later diagnosis.

## 0.7.1 - 2026-06-01

- Tightened supervised evolution real-run selection so `terminal_bench_core` is marked as requiring the official Harbor/Docker Terminal-Bench `/app` sandbox and verifier, hidden from the primary picker, and blocked during start/retry preflight.
- Kept `terminal_bench_smoke` as the currently runnable multi-step ReAct harness option for closed-loop validation while official Terminal-Bench runner integration remains pending.
- Preserved harness evidence for failed or cancelled supervised runs before temporary worktrees are removed, including conversation/debug logs, payloads, and runtime-scene lifecycle traces.
- Fixed supervised evolution request payload roles so user task input is sent as provider `user` content instead of drifting into a system message.
- Clarified supervised retry control flow by separating the local retry implementation from the runtime-manager wrapper and covering official-environment retry blocking with tests.

## 0.7.0 - 2026-05-31

- Added Memory Platform P1 for team knowledge bases: JSON/JSONL persistence for knowledge bases, source artifacts, refinement proposals, batches, formal items, and audit records under each team workspace.
- Added knowledge APIs for accessible overview, team knowledge-base creation/listing, source registration, proposal submission, review/apply, item listing, and rating updates with team role/ACL enforcement.
- Extended Agent memory policy with readable/proposable/reviewable knowledge-base boundaries and exposed those controls in Agent Center.
- Added ToolPolicy-gated Agent tools `knowledge_query_tool` and `knowledge_proposal_tool` so Agents can read reviewed team knowledge or submit source-backed candidates without directly writing formal knowledge.
- Integrated Team Knowledge into `/agents/memory/knowledge` with source registration, refinement proposal review, formal item inspection, and rating controls while keeping formal knowledge tool-readable and out of prompt by default.

## 0.6.2 - 2026-05-31

- Tightened Agent Center management around setup tasks: added per-Agent management readiness, next-action guidance, task-oriented filters for missing persona/task/tools/team/inbox/maintenance gaps, effective tool capability previews, and a dedicated maintenance intro for reset/archive/purge actions.
- Reduced Agent detail top-level tabs from Overview / Base config / Policies / Membership / Activity to Overview / Config / Activity, with tool, memory, and membership controls progressively disclosed inside Config.
- Reduced overlap between Tools and Agent Center: Tools now stays focused on tool catalog, scope visibility, runtime testing, and lightweight Agent test-boundary summaries, while Agent Center remains the configuration source for Agent ToolPolicy and tool package editing.

## 0.6.1 - 2026-05-31

- Fixed supervised worktree merge analysis so untracked files that already existed before candidate creation, such as local `.codex/visual-checks` artifacts, are kept as baseline noise instead of counted as candidate changes or merge overlaps.
- Kept true candidate edits visible in `candidateWorktree.changedFiles`, allowing the Terminal-Bench smoke closed loop to finish with a clean `mergeAnalysis.ready` result when only the candidate marker changes.

## 0.6.0 - 2026-05-31

- Added a local Terminal-Bench-style supervised dataset adapter with two multi-step terminal/ReAct smoke cases that materialize into `terminal_bench_smoke_v1`.
- Added `multi_step_react` as a supervised harness mode alias that preserves benchmark metadata while launching through the existing single-turn prompt runner.
- Hid empty, missing-source, and external-harness datasets from the supervised workbench's primary dataset picker while keeping their status visible through API metadata.
- Merged the supervised launch dataset/bundle controls into one evaluation-source picker with compact source counts and inline terminology guidance.
- Exposed dataset `visibility`, `selectable`, and `noiseLevel` fields from the evolution workbench API for cleaner benchmark selection.

## 0.5.3 - 2026-05-31

- Added Agent Center tool package presets for fast ToolPolicy setup, including core, research, coding, collaboration, memory/context, media, and operations bundles.
- Exposed `toolBundles` from `/api/tools` with tool counts, preferred-tool counts, high-risk counts, explicit-allow counts, and risk tags.
- Added compact Agent Center controls to merge a tool package into the current draft or reset the draft exactly to that package while keeping manual per-tool allow/block editing.
- Persisted `preferredTools` from the Agent Center tool-policy editor so package priorities are not lost on save.

## 0.5.2 - 2026-05-30

- Added configuration-stage image input capability checks for model library entries and profile-derived models through `/api/config/draft/check-model-capabilities`.
- Persist image input capability metadata including `supports_image_input`, `capability_status`, `capability_source`, `capability_checked_at`, and `capability_error`.
- Added model-center actions to check one model or all models for image input support and display the resulting capability status.
- Marked DeepSeek V4 Pro/Flash presets as unsupported for image input, kept Xiaomi MiMo V2.5 multimodal as supported, and made the profile/model-center badges use conservative `supports_image_input` evidence.
- Moved Agent binding edits out of the Config page: LLM config now keeps read-only Agent usage summaries and links to Agent management instead of duplicating Agent bindings, prompt/session/workspace edits, and mode slot/pool assignment controls.
- Restored recent image attachments for contextual retry messages such as “你再试试” when the active task is image comparison or prompt refinement.

## 0.5.1 - 2026-05-30

- Added AgentDirectory-backed `taskProfile` fields for mission, task types, responsibilities, preferred and avoided tasks, success criteria, deliverables, constraints, and handoff notes.
- Added Agent Center editing for task profiles and exposed the profile through `/api/agents` plus `/api/agents/config-workspace`.
- Injected non-empty task profiles into Agent runtime context as descriptive task-fit guidance without automatic recommendation, routing, permission, or scheduling behavior.
- Logged task profile updates through `agent.task_profile.updated` and covered API/context/UI contracts with focused tests.

## 0.5.0 - 2026-05-30

- Added AgentDirectory-backed `personaProfile` fields for gender, age, pronouns, personality, communication style, background, expertise, collaboration preference, and identity notes.
- Added Agent Center editing for persona profiles and exposed the profile through `/api/agents` plus `/api/agents/config-workspace`.
- Injected non-empty persona profiles into Agent runtime context as descriptive collaboration guidance, while explicitly keeping age/gender out of capability or permission logic.
- Logged persona profile updates through `agent.persona_profile.updated` and covered API/context/UI contracts with focused tests.

## 0.4.33 - 2026-05-29

- Added one-shot route chunk recovery for stale lazy-loaded assets after a frontend rebuild, preventing the default React Router error screen when a managed window still holds an older entry bundle.
- Covered dynamic import fetch failure detection and reload loop prevention with focused frontend tests.

## 0.4.32 - 2026-05-29

- Renamed the top-level Research navigation entry to Team and mounted the Team workspace at `/teams`.
- Kept `/research` and `/agents/teams` as compatibility redirects to `/teams`, preserving selected team query links.
- Moved Team out of the Agent management subnavigation while keeping Agent Center as the member binding source.

## 0.4.31 - 2026-05-29

- Added Agent Center avatar editing from the detail avatar: upload a new PNG/JPG/WebP, choose an existing `workspace/avatars` image, or restore the Agent role default.
- Added Agent avatar management APIs under `/api/agents/{agent_id}/avatar`, `/api/agents/{agent_id}/avatar-image`, and `/api/agents/avatar-options`.
- Logged avatar updates/uploads through AgentDirectory runtime-scene events while preserving text-avatar fallback behavior.

## 0.4.30 - 2026-05-29

- Added AgentDirectory-backed default avatars sourced from `workspace/avatars`, exposed through `/api/agents/avatar-image/{filename}` and `avatarImageUrl` fields.
- Render Agent avatars in Agent Center and Chat/Coding Agent reference surfaces while keeping text-initial fallbacks for missing images.
- Persisted default avatar assignments for existing Agents and logged `agent.avatar_defaults_assigned` during directory repair.

## 0.4.29 - 2026-05-29

- Tightened Research Flow Canvas communication-edge routing so dense bidirectional team organization edges stay close to their Agent nodes instead of expanding into large overlapping arcs.
- Added a focused ResearchFlowCanvas geometry regression for the three-Agent research team layout with six communication lines.
- Render Chat/Coding generated-image Markdown as real inline image previews, links, and compact tables instead of exposing raw `![...](...)` syntax after image2 tool calls.
- Suppress stale interrupted-turn runtime notices after a real follow-up message arrives, and show at most one active runtime notice in the Chat/Coding status strip.

## 0.4.28 - 2026-05-29

- Tightened `list_sessions()` into a read-only lightweight index path: session list loading no longer creates missing session workspaces, materializes legacy Agents, or hydrates each Agent through full detail serialization.
- Kept AgentDirectory-only direct sessions visible in the list through compact Agent state, while moving legacy chat-state repair to detail/interaction paths such as `get_session_detail`.
- Added `session.list.loaded` runtime-scene timing metadata so future diagnostics can verify the lightweight read path.
- Moved interrupted-turn recovery notices out of Agent assistant replies and into `runtimeNotices`, rendered as a separate Chat/Coding status strip while filtering legacy notice messages from the conversation timeline.

## 0.4.27 - 2026-05-29

- Sped up Agent Center configuration workspace loading by switching team and group-room references to compact read paths that avoid session scans, participant repair, linked-room hydration, and canvas reads during the first aggregate load.
- Added `loadModes` timing metadata to `agent_config.workspace.loaded` so future runtime-scene logs show when compact workspace reads are active.

## 0.4.26 - 2026-05-29

- Simplified Chat/Coding auxiliary message rendering: “思考过程” and “心智模型” now render as compact dedicated panels instead of duplicated operation-timeline rows.
- Expanded the mental model panel so mood, cognitive state, source, confidence, samples, timestamp, feeling, summary, whisper, and intervention can be inspected from the conversation itself.

## 0.4.25 - 2026-05-29

- Fixed Chat/Coding thought visibility: captured assistant `thought` text now appears as a folded summary on the “思考过程” row, and the same text is available as the thought operation detail instead of being stored but visually empty.

## 0.4.24 - 2026-05-29

- Added permanent purge for already archived Agents: Agent Center now exposes a separate irreversible delete action for archived Agents, backed by `DELETE /api/agents/{agent_id}/purge`.
- Purging removes the AgentDirectory record, unreferenced private tool/memory policies, stale mode/group-room references, and the Agent private workspace while logging `agent.purged`; active and protected Agents remain blocked from physical deletion.
- Group-room cleanup now repairs legacy session-only participants before Agent removal, so archived/direct-session Agents cannot slip past unique-member guards because of stale participant shape.

## 0.4.23 - 2026-05-29

- Retired the duplicate `/chat-rooms` group-chat workspace route and kept it as a compatibility redirect into `/chat`.
- Preserved `/chat-rooms?room=...` deep links by redirecting them to `/chat?room=...`, so Chat/Coding remains the single group-chat user surface while `/api/chat-rooms` stays as the backend contract.

## 0.4.22 - 2026-05-29

- Bound the Research Flow Canvas to the stable `research-team` Team entity while keeping `research_organization` as the live organization source.
- Added research-Team synchronization from the active organization graph so Team members, Team canvas nodes, and communication edges stay aligned with the locked research canvas.
- Pruned unresolvable active Research Organization nodes during canvas repair so embedded stale Agent snapshots cannot drift the locked canvas away from AgentDirectory.

## 0.4.21 - 2026-05-29

- Added a Teams inspector task kickoff form that starts the linked Chat/Coding group-room round directly from a selected Team, carrying `source=team_workspace` and `teamId` metadata.
- Blocks task kickoff until the Team has a linked room, active members, and no busy linked-room round, then refreshes team, chat-room, and conversation caches with an open-group-chat handoff link.

## 0.4.20 - 2026-05-29

- Closed archived-Agent execution gaps across edit-resubmit, queued chat workers, chat-room speakers, and ContextEngine context lookup so AgentDirectory active Agents remain the runtime source of truth.
- Fixed chat-room speaker reservation order so a waiting group speaker reserves the Agent execution slot before expensive context preparation, preventing later direct turns from cutting ahead.

## 0.4.19 - 2026-05-29

- Tightened AgentDirectory as the Agent availability source: archived or missing Agents now block chat turn scheduling and inbox wake delivery instead of being runnable through stale direct-session references.
- Split silent ensure from explicit restore semantics: `ensure_agent_for_session` no longer reactivates archived Agents, while fixed supervised/self-evolution role bootstrap uses explicit `agent.reactivated` diagnostics.

## 0.4.18 - 2026-05-29

- Linked Agent Center Teams to Chat/Coding group rooms: teams with active Agent members now create and maintain a linked group chat, and canvas member changes sync that room's participants.
- Added a Teams page control to open or sync the linked group chat, plus `/chat?room=...` deep-link support so team, canvas, Agent members, and group-chat execution share one navigation path.

## 0.4.17 - 2026-05-29

- Fixed Chat/Coding direct session deletion so deleted Agent-bound session ids no longer reappear from the AgentDirectory direct-session index.
- Rebind the active Agent to a fresh empty direct session after deleting its old conversation record, while keeping the Agent active and adding `session.delete.agent_rebound` lifecycle diagnostics.

## 0.4.13 - 2026-05-29

- Reworked Agent Center filters into status, runtime mode, and reference sections so active Agents, archived records, mode membership, group-chat references, and team references are no longer mixed in one flat list.
- Changed the default Agent Center filter to active Agents so archived records no longer inflate the primary available-Agent view.

## 0.4.12 - 2026-05-29

- Made direct chat session deletion diagnosable by logging requested, busy-blocked, and deleted lifecycle events into runtime scene conversation logs.
- Show a visible busy-delete reason in the Chat/Coding session list when a direct session is still running or stopping instead of relying only on a disabled delete button.

## 0.4.11 - 2026-05-29

- Added QQ-like blue clickable `@` mentions in the Chat/Coding project bus and group-chat timelines, resolving active Agent code/name/id mentions to their direct conversation index and `@全体成员`/`@all` to the project bus index.
- Added focused mention tokenization coverage so unknown mentions remain plain text while recognized Agent mentions preserve the original message content around them.

## 0.4.10 - 2026-05-29

- Added read-only research organization context to persistent Research Agent turns so a CEO/advisor/steward can see connected team members, Agent IDs/codes, roles, responsibilities, communication edges, allowed message types/intents, and wake policy before using `agent_message_tool`.
- Filtered the runtime organization context to the current Agent's connected communication subgraph so stale historical research nodes do not pollute the member list.

## 0.4.9 - 2026-05-29

- Added the project Agent bus and Agent Teams workspace so project-wide and team-scoped broadcasts can target active Agents, wake or interrupt them, appear in the shared bus timeline, and be revoked through the UI.
- Routed research-organization Agent messages through the organization graph policy layer and locked the Research Flow Canvas to the live organization graph, including read-only Agent/communication-line rendering and stale/archived Agent safety fixes.
- Tightened Agent Center pages into a compact console layout across Agents, Prompt Templates, Tools, Skills, and Memory, while exposing team references, archived/protected Agent counts, and safer archive semantics.
- Reduced frontend API failure telemetry noise by suppressing pagehide-adjacent background GET cancellations without hiding normal foreground failures.

## 0.4.8 - 2026-05-29

- Fixed AgentDirectory-only direct sessions in Chat/Coding so selecting or sending to an active Agent direct session materializes it into chat state instead of returning "Session not found."
- Added lifecycle logging and regression coverage for materializing active Agent direct sessions from Agent Center metadata before detail, attachment, delete, or message submission flows.

## 0.4.7 - 2026-05-28

- Clarified Agent Center archive semantics for protected core research Agents: active CEO/advisor/steward cards now show a neutral archive-protection panel instead of the destructive safe-archive zone.
- Added the archived Agent count to the Agent Center summary so protected active Agents and truly archived Agents are visibly separate.
- Locked the research flow canvas to the live research organization graph so it shows active project Agents, person-name/function tags, and communication edges from the same project-bound source.

## 0.4.6 - 2026-05-28

- Aligned Chat/Coding conversation indexes with Agent Center as the authoritative Agent source: direct conversations now carry Agent primary mode, role key, and prompt template metadata, and active Agent Directory direct sessions can appear in the conversation list even when chat state lacks a matching conversation entry.
- Updated Chat/Coding grouping so research organization members classify under the Research Agent group from Agent Center metadata instead of brittle session titles or legacy profile labels.

## 0.4.5 - 2026-05-28

- Routed `agent_message_tool` messages involving research organization Agents through the organization graph policy layer, so CEO, organization advisor, capability steward, and recruited research members honor communication edges, message type/intent rules, supervision gates, inbox delivery, wake rules, and audit logging.
- Added regression coverage for allowed CEO-to-capability-steward delivery, blocked advisor-to-CEO task delivery, and blocked outsider-to-core Agent delivery through the real tool executor path.

## 0.4.4 - 2026-05-28

- Exposed restricted tool permission metadata in the tool registry so Agent management can distinguish default-inherited tools from explicit-allow tools.
- Updated the Agent tools workbench to show the research knowledge query tool as requiring explicit Agent allow-list permission before it becomes visible or callable.

## 0.4.3 - 2026-05-28

- Added the protected research Capability Steward Agent as the third default core role beside CEO and organization advisor.
- Assigned role-specific tool policies, memory read/write groups, and graph communication edges so prompt, tool, and memory governance can start from a minimal ordered team.
- Restored the built-in capability steward prompt template and updated the default research flow canvas to show the graph-shaped three-role opening structure.

## 0.4.2 - 2026-05-28

- Changed the default research team entry to CEO Agent plus organization advisor only; specialist research Agents are now explicitly activated or created through CEO/advisor organization proposals instead of being auto-seeded.
- Updated the research flow canvas default to the CEO-to-advisor organization entry while preserving explicit worker flow execution support and regression coverage.

## 0.4.1 - 2026-05-28

- Fixed Research AgentInstance sync so archived or missing Research Agents are replaced before mode binding updates, preventing repeated `research.mode_binding.sync_failed` runtime-scene errors from stale Agent ids.
- Added lifecycle logging for stale Research Agent replacement and regression coverage for archived Research mode binding references.

## 0.4.0 - 2026-05-28

- Added Impeccable product/design context for Vibelution frontend visual work.
- Unified Agent management routes around Agent Center navigation, prompt templates, tools, skills, memory, runtime evidence, and responsive `/agents` behavior.
- Added a read-only Skill Library plus `/skill` slash-command routing into chat turns with bounded runtime context and lifecycle logging.
- Added missing-Agent placeholders and safer delete/reference cleanup so sessions, rooms, bindings, and research canvases can surface invalid Agent content without crashing.
- Streamlined research theme discovery onto Agent-only flow-canvas nodes and updated related route/tests.
- Refined the Agent management surface with a denser control-room layout, stronger runtime/status hierarchy, and polished operational navigation.

## 0.3.0 - 2026-05-27

- Added the unified Agent configuration foundation across AgentInstance, PromptTemplate, ModeBinding, and ContextEngine boundaries.
- Expanded Agent settings APIs for prompt templates, mode bindings, inbox messages, and recent Agent run history.
- Migrated chat, research, supervised evolution, and self-evolution paths toward Agent-based runtime resolution.
- Improved the research flow canvas with Agent bindings, stricter contract validation, and corrected default routing contracts.
- Refined the workbench settings and chat surfaces for Agent configuration, role bindings, and cross-Agent messaging.

## 0.2.1 - 2026-05-27

- Fixed a startup overlay false positive where non-blocking lifecycle proof items could mark an already running workbench as failed.
- Kept advisory runtime source freshness signals visible in lifecycle proof without blocking open/steady workbench sessions.

## 0.2.0 - 2026-05-27

- Added multi-agent conversation and chat room foundations, including persistent agent registry, conversation APIs, and group context handling.
- Expanded the research workspace with configurable research agents, knowledge-base backed research flow, richer canvas editing, and additional validation coverage.
- Improved the web workbench surface across chat, memory, config, self-evolution, and runtime status views.
- Strengthened tool execution, shell safety, LLM routing/configuration, and runtime scene observability.
- Added focused backend and frontend regression coverage for the new workbench, research, agent, and tool behaviors.
