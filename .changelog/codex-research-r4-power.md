## Unreleased

- feat: 新增 AutoDL 研究实例电源接口 `research_autodl_power.mjs`，提供只读 `status`、按批内期限设置并回读平台定时关机的 `arm`，以及仅立即关机并回读 `已关机` 的 `stop`。
- security: 严格校验 binding 与 b 的 `accepted/create` 订单、单卡、报价、UUID/机器号及页面原始行证据；只定位目标行，拒绝其它操作、未知状态、错误弹窗、已有弹窗、重复确认和核对期间实例变更。
- evidence: 成功回执为脱敏单行 JSON，`sourceSha256` 绑定实际只读行文本、解析字段与观测时间；关机回执带 `stoppedAtBasis`，明确区分 `platform_reported` 与首次观测停机时间的 `first_observed_upper_bound`。
- test: 新增纯本机 fake adapter 的标准库集成测试，覆盖动态期限、显式定时时间回读、幂等、错误弹窗、变更阻断、立即关机、断点回读、订单/绑定/原文不匹配与脱敏错误输出；不连接真实账号、浏览器或网络。
