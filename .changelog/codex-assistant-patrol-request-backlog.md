## Unreleased

- fix(assistant): 个人助理巡检将当前身份明确不存在（连续三次 `REQUEST_UNAVAILABLE`）或被缺少授权扣留（`SCOPE_DENIED`，24 小时后重读一次）的历史请求引用分别记为不可恢复/扣留状态，不再触发付费汇报或整道身份拒绝；目录中仅指纹旧记录不再令状态 partial，非身份原因 partial 以 `DIRECTORY_PARTIAL` 显示，`patrol.platform` 状态新增 `unrecoverableRequests`/`withheldRequests` 计数
