# 变更声明

- refactor: 收口无窗口子进程参数：公共策略新增分离进程参数与元数据 flag names 助手，Launcher 等待型调用与后台服务启动、CLI Agent 服务及终端 pipe 回退统一复用共享助手，删除各处手拼的隐藏 STARTUPINFO 与创建标志，保持原有无控制台和后台分离语义不变。
