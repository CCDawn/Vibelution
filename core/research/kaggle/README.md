# Kaggle 自主科研与本地评测

平台在已有团队和科研项目下保存资料，默认关闭正式提交。打开链接不会创建科研运行、下载受限数据或接受协议。

- [Squares in Squares](https://www.kaggle.com/competitions/squares-in-squares) 支持离线评测、三轮实验、回分演练和独立授权的单次 CSV 提交。
- [Predicting Employee Attrition](https://www.kaggle.com/competitions/playground-series-s6e12) 支持读取公开赛题、文件清单、参赛状态、额度与截止时间。使用评分页的前三行样例和合成标签演示 ROC AUC。暂未接入训练数据、隐藏标签或真实提交。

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
