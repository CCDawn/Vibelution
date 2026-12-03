## Unreleased

- fix(assistant): 后端运行代码落后于仓库 HEAD 但协议、版本、目录与启动器身份一致时，放行个人助理巡检只读清单/详情读取，并在 `patrol.platform` 状态中暴露 `backendCodeLagging` 与三方短提交号，重启匹配后自动清除；写操作、派单与其它调用保持原拦截
