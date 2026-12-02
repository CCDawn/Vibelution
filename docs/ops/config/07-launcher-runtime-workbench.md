# 07 · Launcher / Runtime / Workbench

## `[launcher]`

Launcher 控制面为 **Electron 主进程 IPC**（[ADR 0009](../../adr/0009-launcher-control-plane-lives-in-electron-main.md)），控制窗口不再走 `http://127.0.0.1:8765`；Python `:8765` 控制面已退役。工作台仍为 Python FastAPI + Runtime Manager（常见 `:8000`）。

生命周期命令以开发标准为准。产品路径由 Electron main 执行 `pythonw scripts/web_workbench.py`，不要再走 Python `--action lifecycle`：

```text
%LOCALAPPDATA%\Vibelution\Launcher\VibelutionLauncher.exe --project "<root>" start|stop|restart
```

C# shim 在 packaged Electron 存在时把命令转发给 Electron（second-instance）；仅开发 checkout（无 `dist\desktop\win-unpacked\Vibelution.exe`）保留 legacy Python 路径与 WinForms 托盘。

或 `scripts/vibelution_launcher.ps1` / `vibelution_launcher.py`（legacy/开发）。

### 注意

- 产品重启 wall-clock 基线约 **7.3s**。Electron 在场时对照墙钟，不要再用 daemon `restart_initial_observation_ms` 当产品口径（该探针只在文件队列仍执行 restart 时出现）。
- 改 LLM/agent 代码后通常需要 restart 才能进运行时。
- 个人助理宿主的代码重载是例外：宿主空闲时 Electron 主进程自动 stop+start（同一版本组合只一次），忙碌时不打扰，顶栏也提供「重载个人助理」按钮；无需重启工作台或桌面壳。
- Windows 禁止可见控制台弹窗路径（见开发标准 §8.0）。

## `[runtime]`

运行时能力与子系统开关。改前确认是否影响：

- Runtime Manager 队列
- 轮询间隔
- 能力开关

### 解释器解析契约

- 桌面壳侧解析顺序：`VIBELUTION_PYTHON_PATH`（显式覆盖）→ 项目 `.venv` 探测 → 裸 `PYTHON` env → launch profile；`require_venv = true` 语义是"要求使用项目 .venv 解释器"。
- assistant runtime payload 打包（desktop shell refresh/prebuild）固定优先用项目 `.venv` 解释器执行；`.venv` 缺失时回退 helper 解释器（无 venv 场景保持可用）。系统 Python 打包 venv 布局 payload 会触发 RECORD 安全校验失败。

## `[workbench]`

```toml
[workbench]
window_mode = "windowed"     # 产品允许的枚举
window_size = "960x600"
window_position = "0,0"
```

| 字段 | 说明 |
| --- | --- |
| `window_mode` | 窗口模式 |
| `window_size` | `WxH`；过小尺寸可能被 Launcher 拒绝 |
| `window_position` | `x,y`；屏外坐标可能被拒绝 |

Workbench HTTP（常见 `:8000`）与 Electron 控制窗口（`vibelution-launcher://` app protocol）分离；控制面偏好字段（`[launcher].control_port`）保留兼容但产品路径不再使用。

## Agent 清单

- [ ] 改 workbench 窗口后是否需要重启 Launcher
- [ ] 未用 taskkill 绕过 lifecycle
- [ ] 前端 `tsc -b` 失败会导致 open_workbench preflight 失败（构建债，不是 workbench 节本身）
