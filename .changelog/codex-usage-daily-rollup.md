## Unreleased

- perf(llm): 用量账本新增按天×维度汇总表与 AFTER INSERT 触发器，升级时一次性回填；用量概览的今日/近 7 天/全时段及按 provider/model/session/agent 过滤改读汇总表，`usage_events` 明细读取路径保持不变。
