## Unreleased

- feat: 新增 msa2 AutoDL 单卡调度桥 CLI，支持显式逐任务 init、严格有界 JSON、只读询价与精确计价、批次最高价披露与本地逐批授权。
- feat: 追加前台有界单次购买适配器 scripts/research_autodl_once.mjs，仅在显式 --execute-approved 且本地单次授权有效匹配时通过可信 lib.mjs run(mode:'buy', maxPolls:1) 发起一次尝试，不调用 job.mjs start / grab.mjs buy，不启动后台进程。
- security: start 在持久化 starting 并消费授权后才运行适配器。创建 POST 前复核计划/认证/config/pending 状态、实时标价和批准上限、单次 POST 闸门及 stop/revoke/有效期。超时、崩溃、pending、拒库存或部分完成均锁定为 unknown 并需人工对账，禁止重放。
- test: 使用纯离线伪造 Node 与 lib.mjs 覆盖默认阻断、未授权/过期/篡改/撤回、标价变化、重复 POST、并发与重启拒重放、超时不确定、模拟完成、多任务单卡、部分批次、拒库存与脱敏，确认零后台付费调用。
