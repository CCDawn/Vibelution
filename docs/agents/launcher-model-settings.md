# Launcher 独立模型设置

`/launcher/model-connection` 属于 Launcher。打开、读取、编辑和保存模型配置不需要启动 Workbench；页面上的发现模型、连接测试和能力探测仍由用户明确触发。个人助理后台巡检按已批准口径自动执行有界真实探针（单轮最多 20 次最小调用、单模型每轮最多 3 次，启动后及每 6 小时一轮，并消费配置变化、待复检队列、到期退避和调用失败触发的单服务复检）并把实测证据写入模型目录；停用/删除服务商、切换默认模型等高风险动作仍需用户确认。

## 权威与调用链

`LauncherModelSettingsRoute` → 既有 `ConfigRoute` 模型专用模式和 `ConfigTransport` → 可信 Launcher frame 的 `settings/models` POST IPC → Electron main 持有的 `ModelSettingsWorkerClient` → `scripts/launcher_model_settings_worker.py` → `core/launcher/model_settings.py` → 原配置服务。

配置服务继续持有校验、锁、版本基线及原子保存权威。worker 只适配传输，不建立第二份配置。个人助理和模型设置使用同一 operator 配置；保存后通过页面显式重启个人助理加载新配置。

## 进程与凭据边界

- main 按工作区、解释器、operator 配置路径懒启动并复用一个隐藏子进程；不调用 Workbench 生命周期或旧 `:8765` HTTP 服务。
- JSON-lines 请求和响应按 ID 关联，支持乱序响应；最多八个在途请求，其中联网探测最多四个，给本地读取和保存保留容量。请求不超过 2 MiB，响应不超过 8 MiB，均包含换行。
- 凭据只经 stdin 传递，沿用原配置服务的内存 pending-secret；不放进 argv、环境、日志或临时文件。进程替换后旧暂存 token 失效，页面重新读取。
- 普通操作限时 15 秒，用户主动发起的网络探测限时 120 秒。超时不重发；保存结果不确定时提示重新读取。
- 本地草稿操作和保存串行执行，避免保存中途暂存凭据被替换。输入 EOF 或输出断开后停止受理新请求，等已受理的保存完成，不等待网络探测线程；main 正常退出或上下文替换关闭所属 worker。尚未收到保存回执时不强杀配置进程；若保存永久卡住，关闭也保持等待。故障后仅后续显式请求可重新启动，不重放之前的请求。

## 验证

`tests/test_launcher_model_settings_worker.py` 用真实子进程和临时配置验证读写、暂存凭据、并发、EOF、错误及无平台启动。`desktop/electron/tests/modelSettingsWorker.test.ts` 验证进程复用、请求关联、限额、超时、故障与退出；`launcherIpcHost.test.ts` 验证该路径优先于 HTTP context，且缺失服务时不回退到平台。

交付还须在实际新版 Launcher 上停止 Workbench，从助理模型菜单和 Launcher 设置分别进入页面，确认配置加载成功、未出现 Workbench 窗口且 backend 端口保持关闭。隔离读写测试不能替代这一步。
