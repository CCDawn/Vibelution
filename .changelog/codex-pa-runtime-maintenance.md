## Unreleased

- feat: 个人助理宿主独占运行时漂移维护：只读探测主项目后端代码落后，在 `full_access` 与 operator 档下经既有 `project_lifecycle` 通道预约非打断重启，等待空闲并带确定性请求编号、回执核对、退避与次数上限；状态在 `GET /api/assistant` 的 `runtimeMaintenance` 可观测，不新增模型工具或 Electron 独立巡检。
