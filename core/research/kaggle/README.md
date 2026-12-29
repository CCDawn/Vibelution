# Kaggle 自主科研与本地评测

平台在已有团队和科研项目下保存资料，默认关闭正式提交。打开链接不会创建科研运行、下载受限数据或接受协议。

- [Squares in Squares](https://www.kaggle.com/competitions/squares-in-squares) 支持离线评测、三轮实验、回分演练和独立授权的单次 CSV 提交。
- [Predicting Employee Attrition](https://www.kaggle.com/competitions/playground-series-s6e12) 支持读取公开赛题、文件清单、参赛状态、额度与截止时间。使用评分页的前三行样例和合成标签演示 ROC AUC。暂未接入训练数据、隐藏标签或真实提交。

- [Santa 2026](https://www.kaggle.com/competitions/santa-2026) 在科研命令行支持读赛规、查榜、下载与复算、逐题合并、单次授权及跨渠道对账。工作台支持浏览器下载后本地回放和本机 API 核验下载，原 Squares 三轮按钮仍只用于几何题。

## 原生团队项目

在「团队」切换到「Kaggle 科研团队」或打开 `/teams?teamId=kaggle-research&teamView=research`。首次引导创建五个独立成员和会话，保留已有团队设置与归档。选择比赛或粘贴官方链接。切换、刷新和重新打开按显式项目与课题定位，原有团队的链接保留原归属。新团队禁用真实提交。

- Squares 由科研负责人使用绑定的单一对话模型作出三轮决策，模型无工具和委派权限。负责人无可用模型、开启备用模型或回执用量不明时不能自动继续。每轮成功作业都要经过正式离线工作流的布局准备、独立复算以及实验账本审查。失败保留诊断，晋级只采纳更优且核验通过的记录。暂停、恢复、停止作用于当前运行，关闭浏览器不取消授权。
- 「开始团队实验」让五个不同成员在各自的无工具原生会话中使用同一模型。旧团队若仍有工具权限，先在专属成员设置中关闭工具与委派。方法研究员与实验工程师各自从可执行的几何路线中提出可证伪假设。质疑者与评审员各自只看匿名两案，不看对方意见。评审员决定准入范围，负责人结合反例、历史结果和剩余资源选路或停止。仅执行已登记的配方。无效回答或撞案最多自动重试一次，全部调用计入 20 次上限。
- 最多三轮。先评估选中路线，再用同一起点、种子和 30 秒上限复算预定对照（直斜带、斜率 1:2 斜带、组合构造）。配对结束后只允许团队方案更新下轮起点。对照不进入模型提示。累计收益是各次起点减实测分之和，不能当作独立三轮策略的终局得分。有效假设按通过复算的不同求解程序计，重复按同臂同输入与程序计。单位收益使用实测求解 CPU 秒，不包含模型成本。成功和失败经验只在同一操作者、课题、题集、基线和评分版本内检索。
- 「开始 AI 编写算法」（start_code）允许两个研究成员各自为 Squares 编写 Python 求解程序，自定方法名与 1 至 40 个目标题号。每份源码和规范化结果限 10000 UTF-8 字节，入口为 solve(layout, seed)。静态检查只允许受限语法与数学模块，禁止访问网络、文件和工具。评审通过且负责人选中后，程序才会在本机隔离 CPU 作业中运行。每轮每个角色最多自动纠正两次，全部计入同一批 20 次调用与总时间上限。
- 代码模式创建新会话前核对智能体配置版本。仅模型参数或推理强度的变化可按当前版本同步到新会话，其他配置差异中止派发。已有会话保持原配置。
- 代码模式每轮对照均为 portfolio。下一轮可见本批已选源码、诊断、改动题号、得分和对应对照。工作台能逐轮查看源码、来源指纹、错误和对比分数。只有独立复算通过且更优的团队结果才会更新研究起点。入口不改变已有配方，不提交 Kaggle。
- 「开始算法进化」（start_evolution）让五个角色分工。方法研究员优先改进有效方案，实验工程师探索其他题或不同构造。独立评审准入的两份程序在两个隔离 CPU 单元并行运行，随后用同一起点和种子跑 portfolio。每次最多三轮、20 次模型调用、9 个单核作业，每个作业最多 30 秒和 512 MiB。拒绝的程序不执行，负责人可提前终止。
- 两路独立复算后按实测总分选优。同分按负责人偏好裁决。只有优于当前起点、对照也完成复算的候选才可晋级。对照本身不晋级。面板显示两路的总求解开销和晋级净收益。停止会回收两个作业，暂停只收尾在途作业，恢复时复用已有作业标识。
- 进化模式仅从同一操作者、团队、项目、课题、题集、评分版本及基线的历史批次提取最多 12 份程序和诊断。每个作者接收一份带源码的参考版本和精简经验，父版本表示可见参考来源，不保证作者实际复用了代码。不会直接执行历史代码。只支持 Squares，不触发外部提交。
- Santa 通过「检查服务器文件」核验已有 ZIP，或明确开启「等待新下载」后仅接收十分钟内的新版本。离开页面后由服务器继续等待，重启不延长截止时间。用户可取消。原文件、哈希和样例回放保存在比赛项目内。网页文件来源固定为 browser-file，样例成绩只代表本地复算。
- 仅限本机的部署可设置 `VIBELUTION_KAGGLE_SNAPSHOTS` 指向管理员维护的只读资料目录，文件名采用比赛标识加 .json，格式为 Snapshot。打开原生团队项目优先读取已存资料，清除历史账号和额度信息，未提供的比赛只调用服务器本地读取器。赛题资料不等于正式训练数据。未适配的比赛只展示调研入口。

## Santa 2026 团队实验

在 Kaggle 科研团队选择 Santa 2026。先确认报名和验证状态。无数据时可单独运行固定种子的 1,000 道合成题，不能据此估计排名。通过比赛文件、样例和规则版本核验后，才可手动选择题集实验。两种来源都只做本地复算，不授予提交资格。工作台的 123,595 步是 2026-12-28 第 794 名的历史公开榜观察，分数越低越好，同分不能保证获奖。

- 研究员和工程师同时提出基数、目标顺序及中间值复用方案。只向模型提供汇总统计、已测配方和简短评审，不传原始题集。两个评审并行且彼此看不到当轮结果。只有准入的配方可以交给本地固定求解器。模型输出不能执行任意代码。
- 题集中有程序超过 128 步时，优先保留最近有独有收益的强对照，另一路尝试未测方法或其他正收益方法。pool 由成员选择共享常量和访问顺序，求解器按寄存器中可复用的值与一步可达值构造目标。只保留经完整重放后更短的程序。
- 正式题集支持由服务器操作员放置公开对照。使用题目 CSV 的 SHA-256 定位本课题的 public-<题目摘要>.json，沿用 study_store 封装，按内容摘要读取 public-<程序摘要>.csv。记录须匹配课题、所有者、快照、题集、评分器，同时保留公开数据集版本、许可、程序摘要与步数。导入时完整重放。只复用跨对照验证过的解，不沿用其历史收益。工作台分别标出公开解和本批起点。relink 在两个局部算式中查找可共享的替代值。
- 每轮从同一份起始程序出发，分别重放候选的全部指令，保留每题最短合法程序，再复算组合。记录两路共同改善的题数与各自带来的独立节省步数，反馈下一轮，负责人可提前停止。使用 5 个无工具、无后备模型的 DeepSeek Flash 成员，每批至多 3 轮、20 次调用，1 小时后中止。停止和服务中断都不会自动重发模型任务。
- 本地操作员可通过比赛路径下的 `santa-research` 查询和控制。新命令要求当前运行 ID 与快照匹配。每批的题集、初始程序、候选、组合、摘要和原生用量回执保存在该课题私有目录，公开投影不含原始程序或会话内容。

## 在服务器的 Kaggle 工作台打开比赛

在 msa2 的 `/kaggle` 进入团队，选择比赛后点「打开 Kaggle」，默认进入 Santa 2026。点击官网里的 Login 即可登录，登录后在 Data 页下载。左上角「返回工作台」收起浏览器。官网决定登录有效期，切换标签页会断开视图，可再打开。工作台页头直接进入官网，无需选择浏览器资料、核验 API 或上传文件。

主入口用服务器上现有的 `~/.local/share/vibelution-server/dawn-chrome` 打开单独的比赛应用窗口。工作台和它同在此 Chrome 时，窗口作为原生子窗口放进内容区，输入由 Chrome 直接处理。工作台在不同浏览器时，经受控的同源回环 WebSocket 转发该窗口的画面与用户的点击、滚动和英文键盘输入。此模式必须保持服务器比赛窗口获得焦点，不支持剪贴板、任意快捷键或操作系统弹窗。建议使用同一服务器 Chrome。没有复制网站凭据、读取表单内容或为该浏览器启用远程调试。页面不自动报名或提交。

服务器需具备 X11、Chrome、wmctrl、系统 Python 的 GI/GDK 环境。只允许具有控制权限的本机操作员。仅同时接入一个窗口，单次连接最长 30 分钟。网页登录不等于 API 已授权。

- 旧团队的独立工作台在 Santa 2026 官网窗口内点击「下载后自动回放」才开始等待。10 分钟内每 5 秒检查一次服务器 `~/Downloads/santa-2026.zip`，仅回放新下载的版本。返回工作台后可取消等待，切换比赛或离开工作台页面会停止等待。只打开官网不会检查文件或调用 Kaggle API。
- 工作台显示本地样例题数和总步数，文件来源仍需另行核实。服务端保留账号校验、资料选择、下载及 ZIP 评测接口。需要核对本机 API 账号或评测其他文件时使用下文的操作员命令。

## P13 和 P14 操作员命令行

默认关闭写入。以下命令使用现有 Kaggle 登录环境。把 `ACCOUNT` 设为本人 Kaggle 用户名，将 `RUN` 指向本场比赛的私有数据目录。浏览器绑定参数放在操作名前。没有指定浏览器时只使用 API。

```bash
umask 077
SANTA=https://www.kaggle.com/competitions/santa-2026
export VIBELUTION_KAGGLE_READER=local
python -m core.research.kaggle.pilot "$SANTA" inspect
python -m core.research.kaggle.pilot "$SANTA" probe --account "$ACCOUNT"
python -m core.research.kaggle.pilot "$SANTA" board --team "$TEAM"
```

`inspect` 可读取其他 Kaggle 比赛的公开资料。未从规则识别到奖牌信息时返回 null，需要核对官网。已适配的三场比赛可查榜。团队名须唯一精确匹配，名次取官方 Rank，奖牌参考线只计算 Santa 的已排名队伍。榜单可能随时变化。

内置浏览器由 Launcher 的 `scripts/desktop_debug.py` 发现本机 Electron 实例。外部浏览器使用独立 Chromium 实例。分别传 `--embedded "$HTTP_ORIGIN" "$PAGE_ID"`、`--desktop "$HTTP_ORIGIN" "$PAGE_ID"`，可同时指定。HTTP_ORIGIN 只允许本机 127.0.0.1 的 CDP HTTP 地址，PAGE_ID 是已打开的 Kaggle 页面的 CDP target id。指定前核对窗口、角色与完整网址，重启后重新发现。只绑定本次专用标签，操作时保持独占。浏览器在执行命令的机器上，laptop 选项只决定官方 SDK 的运行位置。原有内置浏览器隔离配置继续管理登录状态。脚本不复制或读取浏览器凭据。

```bash
python -m core.research.kaggle.pilot "$SANTA" --embedded "$HTTP_ORIGIN" "$PAGE_ID" rules
python -m core.research.kaggle.pilot "$SANTA" --embedded "$HTTP_ORIGIN" "$PAGE_ID" probe --account "$ACCOUNT"
```

`rules` 会打开绑定页面供本人登录、验证和接受协议。浏览器通道识别英文界面，控件、身份、已报名状态或额度无法确定时停止。下载要求 API 账号也已报名。禁止通过切换账号处理额度或报名冲突。

```bash
python -m core.research.kaggle.pilot "$SANTA" download --account "$ACCOUNT" --inputs "$RUN/inputs"
python -m core.research.kaggle.pilot "$SANTA" evaluate --puzzles "$RUN/inputs/puzzles.csv" "$RUN/inputs/sample_submission.csv"
python -m core.research.kaggle.pilot "$SANTA" evaluate --practice --puzzles "$RUN/inputs/practice_puzzles.csv" "$RUN/practice.csv"
python -m core.research.kaggle.pilot "$SANTA" evaluate --puzzles "$RUN/inputs/puzzles.csv" --merge "$RUN/best.csv" "$RUN/a.csv" "$RUN/b.csv"
python -m core.research.kaggle.pilot "$SANTA" review --account "$ACCOUNT" --inputs "$RUN/inputs" --csv "$RUN/best.csv"
```

下载阶段校验 [官方说明](https://www.kaggle.com/competitions/santa-2026/data)、[评分协议](https://www.kaggle.com/competitions/santa-2026/overview/evaluation)、文件清单和大小，在临时目录全量回放官方样例，成功才原子发布。协议变动需要审查新规则并复核评测器。两种评测分别要求完整的 200 题练习集或 1,000 题正式集。所有指令都要合法，计分为总步数。合并时先验证每一份完整文件，每题选最短合法程序，同长保留首份，输出文件必须不存在。离线结果不证明官方成绩。

正式上传前独立检查 `review` 的分数、账号摘要、赛题和文件摘要。仅在本人授权该文件一次提交后才启用与读取端同名的 `VIBELUTION_KAGGLE_WRITER`，给同一命令的 `submit` 操作传入与 `review` 相同的参数，另加 `--intent "$APPROVAL" --confirm-once --wait 120`，其中 APPROVAL 是复核返回的 approval。默认保留一次日额度与截止前 15 分钟。未启用写通道时禁止发送。

三通道共用本安装运行目录下的 `kaggle-submissions/pilot-v1.json`。依次预检 API、内置浏览器、外部浏览器。写入发送意图后，禁止自动切换通道重发。只在同一安装执行，勿同时运行其他安装或手工重复上传。发送状态不明或超时后，使用以下只读命令按唯一标记核对，必要时带上对应浏览器参数。网页缺少编号时保留空值。回分与复算不一致时暂停新提交，核对文件、规则与评分版本。禁止通过删除账本恢复发送。

```bash
python -m core.research.kaggle.pilot "$SANTA" reconcile --account "$ACCOUNT" --intent "$APPROVAL" --wait 120
```

## 使用

工作台后端使用已有的 Kaggle CLI 登录环境。默认在本机读取。双机部署可由运行环境设置 `VIBELUTION_KAGGLE_READER=laptop`，使用已配置的 SSH 别名和 Windows 的 Kaggle CLI，仅返回比赛资料。账号配置留在原设备。只读命令为 `competitions list`、`pages`、`files` 和 `submission-limits`。评分程序通过固定的 Kaggle 公共接口读取，仅核对版本和代码单元摘要，不执行下载内容。

所有接口使用工作台控制面身份，限有操作权限的角色。团队和项目编号来自已选工作区。团队项目切换器提供 Kaggle 入口，也可直接打开 `/kaggle`。粘贴链接后打开课题不会运行模型。确认本地预算后点击“开始 3 轮实验”。已有课题优先使用已复核的最优检查点。没有历史布局时，先生成第 1 题的单位正方形，其余题按网格补分。

| 请求 | 输入与行为 |
| --- | --- |
| POST `/api/kaggle/campaigns` | JSON 字段 `teamId`、`researchProjectId`、`url`。同一项目内按比赛短名去重。返回 `campaignId`、`snapshotId`、`snapshot`、`blockers`、`localScoring`、`submissionEligible` 与 `latest`。 |
| GET `/api/kaggle/campaigns/{campaign_id}` | 查询参数 `teamId`、`researchProjectId`。读取冻结资料及最近一次通过的本地评分。 |
| POST `/api/kaggle/campaigns/{campaign_id}/refresh` | 在查询参数中另传当前 `snapshotId`。重新获取资料。账号与配额变化可沿用同一评分依据下的历史结果。 |
| POST `/api/kaggle/campaigns/{campaign_id}/evaluations` | 查询参数同刷新。请求体为原始 UTF-8 CSV 字节，类型 `text/csv`。只接收文件内容，最大 64 MiB。 |
| GET `/api/kaggle/campaigns/{campaign_id}/research` | 使用团队和科研项目查询参数读取预算、计划、研究过程、当前版本和本地最优结果。 |
| GET `/api/kaggle/campaigns/{campaign_id}/research/layout` | 提供 teamId、researchProjectId、runId、snapshotId、roundNumber 和可选 puzzle。仅读取同轮两份已复核布局，题号 1 至 1000，省略或 0 自动选择分差贡献最大的一题。缺题返回空坐标，按网格补分。 |
| POST `/api/kaggle/campaigns/{campaign_id}/commands` | 请求体为 `teamId`、`researchProjectId`、`snapshotId`、`expectedRevision`、`key` 和 `action`。动作限定为 `start`、`pause`、`resume`、`stop`。同一命令重放沿用原键。 |
| GET `/api/kaggle/campaigns/{campaign_id}/submissions` | 按团队和项目查看当前课题的独立提交记录。configured 只表示连接配置，旧课题响应的 submissionEligible 仍为 false。刷新页面不会发起外部请求。 |
| POST `/api/kaggle/campaigns/{campaign_id}/submissions/{action}` | 仅接受 teamId、researchProjectId、snapshotId、intentId、csvSha256。simulate 不需要 intentId，隐藏集示例也不需要 csvSha256。其余动作绑定同一份候选摘要和 32 位小写十六进制请求编号。拒绝客户端提供的文件路径、账号、官方编号或成绩。 |

### 提交与对账

1. **模拟**。simulate 使用独立复算的最佳 CSV，或近期赛事页面的示例。编号、分数均标记 simulation，只在当前页面展示，不写入提交记录、不进入研究证据、不调用账号连接。
2. **预检**。真实通道需要部署者单独设置 VIBELUTION_KAGGLE_WRITER，取值须与只读端 local 或 laptop 一致。在 local 模式下，Kaggle 命令所在目录须有对应 Python。laptop 模式使用 Windows 上已有的 uv 工具环境。SDK 身份摘要仅保存在服务端。prepare 核对当前操作人、团队项目、已结束轮次、账本验收、最佳文件、独立复算和本地净收益。重新读取规则、版本、参赛与配额。预检五分钟有效，revoke 可撤回。默认保留最后一次额度和最后 15 分钟。
3. **确认**。仅 confirm 可以发送。每次确认重验上述条件，先落盘发送意图再调用已有 Kaggle SDK。按当前安装目录、比赛和账号跨轮次、跨项目阻止重复候选。服务没有代报名或选择最终成绩的权限。外部工具或另一台独立部署不共享本地记录。
4. **对账**。收到编号后只按编号查分。超时或断线时，按描述标记找到唯一记录，并下载该次提交文件核对摘要。历史多达 200 条而无法证明唯一、文件无法核实等情况保持 unknown，禁止重传。reconcile 只读外部记录。服务启动仅接回当前操作人的未决项。后台有限轮询结束后仍可手动核对。记录位于工作区 teams 同级的 kaggle-submissions/v1.json。
5. **反馈**。Squares 允许半个显示单位加 1e-8 的数值误差。超出时保留本地评分，暂停后续晋级与提交，须人工核查。已核验的同版本回执进入下一次授权研究的 officialFeedback。记录公开分与本地分各自的来源，回分不会自行增加模型预算。

无权限返回 403。跨项目找不到课题返回 404。版本过期、记录损坏、评测不兼容返回 409。超限、媒体类型错误和不合法的候选分别返回 413、415 和 422。页面原文属于外部数据，消费方只应将它作为纯文本资料使用。按 `observedAt` 判断快照时效。接口缺失时相应账号状态为未知，不能从可用次数推断报名资格。

## 运行与接回

当前版本支持 Linux x86-64、系统 Python 3.12、用户级 systemd 与 Bubblewrap。模型使用工作台用户已登录的 Codex CLI，在临时空目录中只请求结构化文本。输入包括选定题的几何统计、已有回执和假设。提案程序只在 P2 隔离进程内执行，程序不能向账本写入批准或分数。

每次页面授权最多 3 轮、4 次模型调用，每次调用最多 180 秒。每项实验限 1 核、512 MiB 和 30 秒求解，最多 2 个并发作业。预算按求解时间上限保守扣账，实际 CPU 纳秒和模型 token 另计。服务商未提供费用时不推算金额。

课题目录下 `cpu/research/current.json` 保存版本、授权、预算、输入与输出摘要、提案和事件。每次新授权归档上一次运行。`programs/<摘要>.txt` 保存不可直接信任的求解代码，仅供人工审查和隔离重放。实验由原有研究账本逐轮审批、验收，候选与独立评分保存在批处理产物库。全量目标决定是否更新局部最优。配对验证只诊断目标题的变化，切换时同步计算原布局和新布局。

关闭页面不影响调度。暂停后不再派发新实验，在途作业可以回收。停止会撤销执行中的作业并丢弃未派发计划。启动恢复只接回与当前控制面身份和作用域匹配的运行。断线时若模型调用已经预留而结果未知，计入额度并暂停，避免重复调用。对异常阻塞先检查当前版本、模型可用性、审批和产物摘要。预算到期或模型停判后需要新授权。

## 复核

`team_workflow/kaggle/campaigns.py` 在项目工作区下使用 `kaggle/<campaignId>/campaign.json` 指向当前快照与最近评测。快照、候选和评分分别按内容摘要保存。候选通过验证并回读核对后才更新指针。页面更新产生新快照，历史评分保留原始快照编号。计分说明、公开题集、评分程序或本地算法版本变化时隔离成绩。修改求解可行性或分数语义时提升 `squares.EVALUATOR`，用匹配的官方记录重新验证。

[评分程序 v20](https://www.kaggle.com/code/metric/squares-in-squares) 对应的题集为 1 至 1000。唯一数据文件是格式示例，快照保存文件清单和全部题号。评测用分离轴检查重叠，接近接触时用原始十进制复核，仍有歧义则拒绝。局部严格检查还要求行号集合连续、文件非空、表头顺序固定、数值指数绝对值不超过 300。整题省略时按网格计分，已填题非法时整份候选拒绝。结果的 `sides[n-1]` 为空表示第 n 题按网格补分。

在工作树运行 `python -m pytest tests/test_kaggle_campaigns.py tests/test_kaggle_squares.py -q` 可离线复验。真实候选另以同一份 CSV 的摘要、v20 代码摘要、逐题边长和有效状态进行核对，总分绝对误差上限为 1e-8。正式参赛需独立核对最新规则和账户授权。

## P5 离线策略对照

这是独立的科研命令行入口，运行在 Linux 的独立前台进程，需要当前平台的 NumPy 与结构化 Codex CLI。命令不会代为接受赛规或向比赛提交。工作台上的模拟回分逻辑保持原样。

### 从比赛链接启动

已报名的账号由只读端确认，选择本机或既有笔记本账号。使用与现有研究项目隔离的私有目录。每个输出目录对应一次明确的预算，重复使用同一目录只恢复原研究。

```bash
umask 077
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
export VIBELUTION_KAGGLE_READER=local
python -m core.research.kaggle.study_link \
  https://www.kaggle.com/competitions/playground-series-s6e12 --output "$RUN"
python -m core.research.kaggle.study_watch "$RUN/official"
```

运行前将 `RUN` 设为新的绝对路径，选择允许的单个 CPU。只读端二次核验该账号的报名状态，仅请求官方 train.csv。程序核对压缩包清单与字节数，保存原始快照和训练集摘要。再次执行使用已冻结的输入。未报名、数据版本异常或评测依据缺失时停止。账号信息、训练样本和原始页面不发给决策模型。运行目录包含受限数据、逐行预测和赛规文本，应限制访问，不放进版本库。

### 公开原始数据对照

[数据说明](https://www.kaggle.com/competitions/playground-series-s6e12/data) 指向 [公开原始数据 v3](https://www.kaggle.com/datasets/uditjain13/employee-attrition-and-hr-analytics-2026)。该表与正式训练集的分布有差异。reference 只接受冻结的原始 CSV 摘要。下例中的 snapshot 是读取端输出的 Snapshot JSON，必须保留完整的评分与规则页面。官方路径和公开数据路径分别使用独立的目录，不共用结论。

```bash
python -m core.research.kaggle.study --source reference \
  --snapshot "$RUN/inputs/reference.json" --train "$RUN/inputs/reference.csv" \
  --output "$RUN/reference"
python -m core.research.kaggle.study_watch "$RUN/reference"
```

### 实验和成本口径

- 每个种子按相同特征行分组，分层留出约 20% 做最终复核，余下分为固定三折。ID 不入模，填补、尺度、类别和分箱仅拟合当折训练子集。确认集只在九组选择全部锁定后评分。标签用于分层、拟合和本地评价。决策只收到本组的开发集统计和允许的选项。
- 同一数值逻辑回归基线，第一轮都加类别独热编码。单路线限于线性正则化，固定组再依次测试二次项和分箱，自适应组由模型选择剩余未测方案。三组统一枚举已测模型的等权两两组合，开发集折外 AUC 最大者进入复核，同分保留先到者。ROC AUC 用平均秩与正负样本对计数交叉核验。确认分按冻结选择如实报告，低于基线也保留。线上指标及提交决策不受影响。
- 每组每次最多三轮候选和两次模型推理，共九次试验。每次作业累计限 900 秒、420 CPU 秒，外部推理单次超时 180 秒。主进程计时器限制 CPU，结束时计入已完成子进程 CPU。模型按 CLI 回执记录输入和输出 token，不推断计费。报告中的达标耗时指折外 AUC 首次超过基线至少 0.001 的累计操作耗时，未达标为 null。CPU 与墙钟不含共享读表、等待其他组复核和独立审计开销。跨组轮换运行顺序，三次配对仅供初筛。
- `protocol.json` 固定输入、程序、模型入口、验证和预算。`report.json` 中的 results 包含候选、理由、成本和证据。pairedAdaptiveMinus 是自适应组减对应组的最终复核分。不得用一次最优值代替三次配对。评测版本变更须另开目录，旧版结果仍绑定原协议。
- 每步先保存 request，再单次写入 receipt，最后以 settled 确认。存在回执可恢复结算，无回执的在途记录保留原进程号与作业编号并停止，禁止按超时自动重做。中途失败保留 failure，不能据此追加预算。离线观察每五分钟检查休眠状态、提交计数、预算、作业归属和预测摘要，在同级的 `*-observation.json` 保存时间戳。间隔超过十分钟记中断，累计未满 24 小时不得记通过。这仅覆盖运行完成后的休眠可靠性，不能证明全天持续推理或真实对外提交安全。

### 独立复核大样本配对实验

对已经完成的实验执行以下命令。传入实验时冻结的快照和同一份训练表，运行目录只读。输出到研究目录外，避免改变观察中的文件集合。

```bash
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  python -m core.research.kaggle.study_audit \
  --snapshot "$SNAPSHOT" --train "$TRAIN" --workers 1 "$STUDY"
```

- `SNAPSHOT` 是实验使用的 Snapshot JSON。浏览器已报名但 CLI 尚未确认时，两端的账号观测分开保存。只能使用本人授权且已完成报名的入口读取训练表，离线评测不转移账号、额度或提交权限。
- `STUDY` 指向含 protocol.json 和 report.json 的已完成实验目录。程序先核对数据、环境、代码和结算，后检查每轮候选的决策证据和成本，以完全相同的折重训。相同种子和路线只重训一次，最多可并行复核三个种子。复核不调用模型，不重新结算。
- 独立评分按预测值从低到高统计每个分值的正负样本数量。每个正例计入分数更低的负例数和同分负例数的一半，再除以全部正负样本对数。所需空间随样本行数线性增长。程序还核对融合选择、确认集开启顺序和逐行预测。原始记录不一致时命令以非零状态退出，保留原结论待查。

### 公开对照的长程序实验

已登记来源的公开对照通过摘要核对和全量复算后，Linux 工作进程可针对 129 至 320 步的程序重建多个目标共享的计算图。joint 在已有值中重连，bridge 额外尝试具有多条关系的新值。两臂只接受结构化参数。使用现有的 g++ 编译随包提供的源码，模型不提供可执行代码。缺少编译环境时保留原有策略。

工作台分别显示合法改写和严格缩短数。同长度改写只保留在实验臂里，逐题合并时沿用对照。连续四个无收益的联合重写实验臂会让出下一次选择，回到原有方向选择逻辑。公开对照的收益和后续团队改进分开计算。

长程序修复先逐个禁用非目标中间值，随后在等长候选上联合尝试相邻或远距离的第二个禁用点。每次都检查全部目标可达性，无法完整修复的程序不得进入下一次搜索。活动记录中的改写总次数按已测路线相加，可能重复涉及同一道题，净收益以逐题融合后的结果为准。

可选的多解重组沿用公开对照和两条长程序搜索路线。操作员逐份复算公开程序后，将
`public-values-<题集摘要>.json` 按 study_store 格式放在该实验目录。reference
须与已验证的公开对照一致，sources 记录各版本 dataset、license、sha256，
rows 将选中的题号映射到至多 256 个严格递增的正整数。空列表保留该题的原搜索，
缺席题号原样保留。工作进程先核验冻结副本，再从题目起始数推导所有用到的值。
更换集合后可继承复算过的更短程序，隔离旧决策。连续四个方案无收益就结束本批。
等长改写只用于结构审计，可能复现已有公开程序。

正式题集可由服务器操作员绑定专用科研负责人。在该比赛的 santa-research
目录用 study_store 写入当前用户独占、权限 0600 的 director.json，绑定
scope、owner、snapshotId、sourceId 并给出 model、effort、goalBelow 和简短的
历史证据 brief。启用时由本机 Codex 以 xhigh 设计每轮实验并决定继续或停止。
其他四个岗位沿用团队原生会话。工作台显示的是实际运行分工，团队档案不变。
每轮常规开销为两次负责人调用、两次提案与两次评审，计入既有次数和时间上限。
配对设计仅改变联合搜索策略，两臂使用相同宽度、遍历顺序和共享策略。
负责人只能接收汇总数据并返回结构化结果，调用失败或裁决与复算不符即停止。
批次启动前可移除本地绑定恢复团队默认分工。代理题集和其他课题不读取此设置。

专用负责人配置中可选的 `netSearch: true` 启用净节步实验。使用当前程序的值，
与额外参考值池分开。方法研究员处理 129 至 320 步，工程师处理 1 至 128 步。
exchange 要求一个新值至少去掉两个旧值，linked 要求两个直接相连的新值，
split 要求两个无直接引用的新值。后两类均须至少去掉三个旧值。候选排序和
组合次数有限，单点可达性仅用于剪枝，共同删点后重新分配寄存器并完整复算。
每轮两组零收益后，下一轮设计排除该方向。当前预算、停止决定和证据校验仍生效。

净节步实验会按相同数据和对照保留各组最近一次可复算的结果。若原程序重复生成某个值，可在同一批题上分别从输入和输出端排程，尝试只生成一次。重排后仍需满足寄存器上限，并通过完整回放且严格缩短。找不到可行顺序只说明本次有界搜索未命中。

单值可替代性筛选先对最多 4,096 个候选逐个检查，按单独移除后仍可达到全部目标的旧值数量排序，再用原有预算验证联合删除及实际节步。两个单独可行的删除并不保证能同时执行。

多路径排程会合并已计算值集合相同的状态，按实际剩余用途计算占用，在每一步检查写回目标的寄存器。两路分别偏向原序和较低占用，达到宽度上限时丢弃部分状态。最终仍需发射合法指令和整题回放。
