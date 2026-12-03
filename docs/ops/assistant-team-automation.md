# 个人助理按目标自动组队

现有 `team_run` 增加可选 `blueprint`，一次配置新成员并启动原生有序流程。助理负责计划、选型和跟进；Agent 目录、Team、generic workflow、Session Journal 保留各自唯一写入权威。

## 输入与授权

从目标项目原生模型选项核对可用 `model_id`，调用 `authorization_status`：

```json
{"project_id":"project","actions":["team_run"],"action_variants":{"team_run":"blueprint"}}
```

蓝图 POST 同时需要 `teams:run` 和独立显式授权 `teams:run:blueprint`。老授权不会静默扩大。缺项沿 `authorization_upgrade` 原生审批申请；有效授权和管理审批档位继续复用，不逐成员确认。新成员自身使用 `auto_review`；研究预设对三个固定只读网络工具设置 `approvalOverrides=never`，搜索与抓取不逐次要求人工确认。

```json
{
  "project_id":"project", "request_id":"stable-team-goal-1",
  "name":"证据核对团队", "goal":"核对可追溯的支持证据和反证",
  "blueprint":{"version":1,"members":[
    {"member_key":"research","display_name":"资料研究员","role":"研究",
     "mission":"查找原始来源，列出支持证据和反证及链接",
     "model_id":"configured-provider/model", "capability_preset":"research_v1"},
    {"member_key":"delivery","display_name":"结论核验员","role":"核验",
     "mission":"核对前序材料的可追溯性，提交结论和缺口",
     "model_id":"configured-provider/model", "capability_preset":"analysis_v1"}
  ]}
}
```

成员数 1–8，`member_key` 唯一，逐员声明职责、模型和固定能力。`max_calls_per_turn` 默认 12、上限 32，是工具调用数限制，**不是模型费用上限**。总请求仍受现有 16 KB 后端限制。

| 预设 | 工具 |
| --- | --- |
| `analysis_v1` | 文件发现、文本搜索、文件读取 |
| `research_v1` | 上述工具及网页搜索、网页抓取、论文搜索 |
| `workspace_execution_v1` | 文件发现、搜索、读取、写入和差量编辑 |

执行预设暂不含宿主 `cli_tool`。原生 `auto_review` 保持 workspace_write 边界；read/write scopes 是策略配置，不代表额外操作系统沙盒。现有宿主命令能力不能等同 Agent 私有目录隔离。实际实验命令仍须使用已有受控任务派遣能力，不能声称该预设已能自动跑 GPU 实验。

## 执行、恢复与收件

每名成员对应一个有限的原生步骤，按顺序执行，前序结果进入 `previousResults`，最后成员交付。只创建新成员，不修改既有 Agent。模型仅写 Agent 配置，不复制进 Team 角色字段。

首个副作用前持久化原目标、规范化计划和指纹。每次创建前保存 `creating`，完成后核对唯一标记、完整配置、直属 Session 和 compiled 快照，再保存 `verified`。Team 的 roster、room、canvas 也须一致。恢复接用已证明的原成员，只创建有未开始证据的阶段。

`team_status` 只读。仅 `resumeAllowed=true` 时，助理使用**原完整参数和原 request_id** 继续原 POST。未知或冲突禁止换 key 重建；无法证明完整的部分创建保留待核对，不通过重放修显示。

实际步骤使用独立隐藏 Session，首次提交前按 Session admission → chat → Agent 原生锁顺序，核对 live Agent registry、当前 compiled 配置和实际 Session compiled 配置均匹配计划指纹，漂移则阻止提交。丢失 ACK 时先只读核对原提交 key、来源和请求指纹，接回原 Turn，不因配置后来变化而重派。提交后 worker 和工具权限继续采用原生运行时权威；此检查不承诺锁住整轮配置，运行中修改 Agent 或临时授权仍按原生规则生效。最终结果使用冻结的 `finalStepId`，保留原流程、attempt、成员关系与 Journal 校验。原 `team_status`、`team_result` 和巡检继续收件；受理、启动、业务完成分别报告。

这是一轮有限流程，不自动打开无限科研迭代，不重放具有未知外部副作用的实验。自动配置和跟进不等于任何任务都能无人干预完成。

## 兼容与验收

省略蓝图时，两层归一化移除缺省 `blueprint=None`，保留历史开发模板请求指纹。回归覆盖独立 scope、旧指纹、并发幂等、丢 ACK、恢复的纯读约束、新成员实际 compiled 配置、执行 Session 漂移及非开发角色交付。受控测试不能代替部署后的真实模型组队和主动汇报验收。
