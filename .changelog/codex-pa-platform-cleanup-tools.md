## Unreleased

- feat: 个人助理新增按需平台清理工具 `platform_cleanup_overview` / `platform_cleanup_plan` / `platform_cleanup_execute`，由助理在对话回合中主动判断并制定执行计划（无后台定时巡检），覆盖旧前端构建、运行现场日志包、项目快照、热重启失败包、桌面壳旧包与 staging、已删除会话残留、已确证死亡实例存储及到期隔离区；硬门保护归档/活跃会话、当前构建与运行现场、存活实例和链接，计划指纹一次性执行并写清理账本
