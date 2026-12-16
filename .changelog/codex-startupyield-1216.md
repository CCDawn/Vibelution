## Unreleased

- perf: Windows 启动加载路由时缩短 Python 线程切换间隔，减少首条消息和后台导入的文件读写争用，加载结束后恢复原值。
