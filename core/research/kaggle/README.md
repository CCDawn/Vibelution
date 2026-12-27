# Kaggle 只读课题和本地评测

P1 支持 [Squares in Squares](https://www.kaggle.com/competitions/squares-in-squares)。平台在已有团队和科研项目下保存资料，允许未报名时复算已有候选。所有课题都关闭正式提交。这个入口不会创建科研运行、下载受限数据或接受协议。

## 使用

工作台后端使用已有的 Kaggle CLI 登录环境。默认在本机读取。双机部署可由运行环境设置 `VIBELUTION_KAGGLE_READER=laptop`，使用已配置的 SSH 别名和 Windows 的 Kaggle CLI，仅返回比赛资料。账号配置留在原设备。只读命令为 `competitions list`、`pages`、`files` 和 `submission-limits`。评分程序通过固定的 Kaggle 公共接口读取，仅核对版本和代码单元摘要，不执行下载内容。

所有接口使用工作台控制面身份，限有操作权限的角色。团队和项目编号来自已选工作区。现有前端尚未提供入口。

| 请求 | 输入与行为 |
| --- | --- |
| POST `/api/kaggle/campaigns` | JSON 字段 `teamId`、`researchProjectId`、`url`。同一项目内按比赛短名去重。返回 `campaignId`、`snapshotId`、`snapshot`、`blockers`、`localScoring`、`submissionEligible` 与 `latest`。 |
| GET `/api/kaggle/campaigns/{campaign_id}` | 查询参数 `teamId`、`researchProjectId`。读取冻结资料及最近一次通过的本地评分。 |
| POST `/api/kaggle/campaigns/{campaign_id}/refresh` | 在查询参数中另传当前 `snapshotId`。重新获取资料。账号与配额变化可沿用同一评分依据下的历史结果。 |
| POST `/api/kaggle/campaigns/{campaign_id}/evaluations` | 查询参数同刷新。请求体为原始 UTF-8 CSV 字节，类型 `text/csv`。只接收文件内容，最大 64 MiB。 |

无权限返回 403。跨项目找不到课题返回 404。版本过期、记录损坏、评测不兼容返回 409。超限、媒体类型错误和不合法的候选分别返回 413、415 和 422。页面原文属于外部数据，消费方只应将它作为纯文本资料使用。按 `observedAt` 判断快照时效。接口缺失时相应账号状态为未知，不能从可用次数推断报名资格。

## 复核

`team_workflow/kaggle/campaigns.py` 在项目工作区下使用 `kaggle/<campaignId>/campaign.json` 指向当前快照与最近评测。快照、候选和评分分别按内容摘要保存。候选通过验证并回读核对后才更新指针。页面更新产生新快照，历史评分保留原始快照编号。计分说明、公开题集、评分程序或本地算法版本变化时隔离成绩。修改求解可行性或分数语义时提升 `squares.EVALUATOR`，用匹配的官方记录重新验证。

[评分程序 v20](https://www.kaggle.com/code/metric/squares-in-squares) 对应的题集为 1 至 1000。唯一数据文件是格式示例，快照保存文件清单和全部题号。评测用分离轴检查重叠，接近接触时用原始十进制复核，仍有歧义则拒绝。局部严格检查还要求行号集合连续、文件非空、表头顺序固定、数值指数绝对值不超过 300。整题省略时按网格计分，已填题非法时整份候选拒绝。结果的 `sides[n-1]` 为空表示第 n 题按网格补分。

在工作树运行 `python -m pytest tests/test_kaggle_campaigns.py tests/test_kaggle_squares.py -q` 可离线复验。真实候选另以同一份 CSV 的摘要、v20 代码摘要、逐题边长和有效状态进行核对，总分绝对误差上限为 1e-8。正式参赛需独立核对最新规则和账户授权。
