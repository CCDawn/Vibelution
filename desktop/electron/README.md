# Electron Desktop Shell

**读者：coding Agent。**
**目标：30 秒定位 Launcher 控制面、窗口、托盘与无控制台 spawn；不要在 Python `:8765` 再写一套产品控制面。**

权威决策：[ADR 0009](../../docs/adr/0009-launcher-control-plane-lives-in-electron-main.md)。
迁移账本（已关闭，归档）：[CONTROL_PLANE_MIGRATION.md](../../docs/archive/plans/2026-08/CONTROL_PLANE_MIGRATION.md)。
现行 Python 遗留面：[`core/web/services/launcher_runtime.md`](../../core/web/services/launcher_runtime.md)。

本地调试：[桌面调试与后台操作](../../docs/guides/desktop-debugging.md)。本地启动默认开放仅 `127.0.0.1` 可连的动态 CDP 端口，不弹 DevTools；开发优先 API / Playwright。地址发现入口为 `scripts/desktop_debug.py`，实现归 `src/debugging/localDebugging.ts`，生命周期仍归 Launcher。

桌宠「聊一聊」由 Electron 主进程等待 Launcher 页面挂载后再显示窗口并回执。首次空白或渲染进程退出时限次重试，已有窗口探测超时保留草稿并向桌宠返回可重试错误。诊断事件 `launcher.mount.wait` 仅记录状态、次数和耗时，不读取输入内容。

更新按钮在保存并停止工作区前，必须准备与当前 `shellKind` 一致的替换产物：packaged 先完成前端与完整安装包 staging，unpackaged 使用隔离 Electron staging。构建失败或准备状态不明确时保留当前窗口并返回错误，不能用 unpackaged 当前来证明 packaged 已准备好。桌壳进程控制是 TypeScript + koffi（带 Windows 预编译二进制），装依赖即得，不需要编译器；所有构建子进程均隐藏窗口且不经 shell。

---

## 30 秒编辑表

| 你在改… | 先打开 | 禁止 |
| --- | --- | --- |
| Launcher 窗口 / 遗留窗口 adopt | `src/windows/electronWindowProvider.ts` | 把 OS 上任意窗口当成 running；拆掉 isolated instance 窗口当 leftover |
| 隔离实例生命周期投影 | `src/lifecycle/instanceLifecycleProjection.ts` + `__fixtures__/instanceLifecycleProjection.cases.json` | 在 overlay 里手写第二套状态规则；改 D1 语义先改计划 I1 再改 fixture |
| 隔离实例 registry CAS | `src/lifecycle/instanceRegistryStore.ts` + `__fixtures__/instanceRegistryCas.cases.json` | 无 generation 盲写 `instances.json`；stop 在锁外读 spawnPid；改 D2 语义先改计划 I2 再改 fixture |
| 隔离实例监督 / `ownerLease` | `src/process/isolatedInstanceSupervisor.ts` + `__fixtures__/instanceOwnerLease.cases.json` | observe 再 spawn Python bridge；HTTP 等待另开 180s；hang 回收仍要求 spawnPid 已死；改 D3 语义先改计划 I3 |
| 生命周期准入 / 冷却 | `src/lifecycle/instanceAdmissionControl.ts` + `instanceAdmissionStore.ts` + `__fixtures__/instanceAdmission.cases.json` | 把冷却写入 `instances.json`；挡 stop/force-stop；在 `main.ts` 再写一套限流；改 burst/冷却先改计划 I4a |
| main 行 open/close/restart 队列 | `src/lifecycle/mainLine/` + `src/process/workbenchLifecycle.ts` | 在 `main.ts` 再写第二套 join；把准入控制（I4a）塞进队列模块；改 join 语义先改计划 I4b |
| 延迟重启 intent 兑现 | `src/lifecycle/deferredRestartIntents.ts` + `src/process/workbenchLifecycle.ts` + `src/main.ts` | 让 Electron main 轮询 `restart-intents/` 并在空闲时走 main-line restart（Python daemon 已不在产品路径）；直接调用工作台后端绕过 main-line 队列或控制台可见子进程；改 intent 状态语义先改本模块测试 |
| workbench backend spawn / 健康等待 / 端口释放 | `src/process/workbenchBackend.ts` + `workbenchBackendHealth.ts` + `workbenchBackendRetire.ts` | 产品路径再 spawn `--action lifecycle` / `vibelution_launcher.py`；用 `python.exe`+`detached` 闪控制台；用 `taskkill.exe`；自行加扫描式杀树 / Job Object（需单独评审） |
| 托盘 / 单实例 / 退出 | `src/tray/desktopTray.ts` · `src/main.ts` | 与 WinForms 同时显示 NotifyIcon；用 `taskkill` 清 Electron；托盘「Launcher 代码版本」去打工作台 HTTP `/api/launcher/freshness` |
| `--project` 槽位 | `src/protocol/applyProjectSlot.ts` · `src/appLock.ts` · `src/main.ts` | 把 worktree 当成第二套 DesktopShell；未登记路径静默 start 当前 main |
| Launcher 控制命令（目标） | `src/ipc.ts` · `src/preload.ts` · 新 IPC host | 控制窗口 `fetch` `:8765` 当产品路径 |
| 工作台 URL / 安全 | `src/windows/windowUrlResolver.ts` · `src/security/urlPolicy.ts` | 工作台改走 IPC 替代 FastAPI |
| Python 子进程 spawn | `src/process/launcherServiceClient.ts` | 可见控制台；`windowsHide: false` |
| C# 入口转发 | `scripts/windows_launcher_entry/VibelutionLauncher.cs` | 把 C# 做成第二控制面 |

---

## 目标拓扑（ADR 0009）

```text
Electron 主进程（TS）= Launcher 服务
  ├─ 控制窗口 renderer（现有 React/VUI）── IPC，不 fetch :8765
  ├─ 工作台 renderer ── 加载工作台 origin（通常 :8000 的 dist）
  └─ 子进程：Python 工作台（FastAPI + Runtime Manager）
     以及必要的 git/worktree/maintenance CLI
     关闭桌面壳时必须停掉这棵进程树；打开桌面壳时必须先清掉上一轮托管进程，再拉起当前 checkout 的新 daemon
     打开/退出时还要 `stop-launcher --use-state-owned-backend-pid` 清掉 leftover Python `:8765`，不得把它当成第二控制面 attach
     监督事件写 `.runtime/launcher/electron-supervisor-events.jsonl`；RM/演化继续写自己的 `events.jsonl`。不要让 TS 与 Python 双写同一文件。

VibelutionLauncher.exe = 无控制台薄 shim
  → Electron 已在：转发 start|stop|restart；`--project` 作用在已有壳的 isolated slot 上，不是第二套 Electron workspace / userData
  → Electron 不在：启动当前 checkout 的 Electron main
     （packaged 且 provenance 对应当前 `HEAD:desktop/electron` 时用 `Vibelution.exe`；
      否则编译并启动 unpackaged `desktop/electron` 的 `electron dist/main.js`）
  → 不自建 :8765 控制面
```

Packaged / product Electron **不再 spawn 或代理** Python `:8765`。控制面唯一入口是 IPC；`launcherServiceClient` 只保留 leftover 进程的 `stop-launcher` 清理：无已知 owned pid 时走 `--use-state-owned-backend-pid`。桌面壳 **打开** 时与托管进程树一起 reap leftover `:8765`；**退出** 时即使 bootstrap `mode` 是 `attached` 也要再清一次。无 `win-unpacked` 或 packaged 落后当前 `HEAD:desktop/electron` 时，C# shim / Python `launch-desktop-shell` 启动 **当前 checkout 的 unpackaged Electron main**（`desktop/electron` 的 `npm run build` + `electron dist/main.js`），不是 Python HTTP 控制面。

---

## 已锁定的窗口合同

- 同 origin 的遗留工作台窗口：adopt 第一扇，destroy extras。
- 关闭/批准关闭时，即使 `workbenchWindow` 指针为 null 也要扫 leftovers。
- isolated branch instance 窗口不是 leftover，不得当 extras 销毁。
- Close leftover ≠ 维护与清理；不删除 worktree / 未提交文件。
- 控制窗口 `window.open`：deny 并复用当前窗口。

---

## 验证（可复制）

```powershell
cd desktop\electron
npx tsc --noEmit --pretty false
node node_modules\vitest\vitest.mjs run tests/windowProvider.test.ts tests/desktopTray.test.ts tests/desktopMainTransactionalClose.test.ts tests/desktopMainTrayIntegration.test.ts tests/launcherServiceClient.test.ts tests/packagedLauncherControlPlane.contract.test.ts
```

改 `web/src/api/launcher.ts` 或 Launcher 路由时，另跑：

```powershell
cd web
npx tsc -b --pretty false
npm test -- --run launcher
```

产品用户测的是 `dist\desktop\win-unpacked\Vibelution.exe`。版本检查同时核对桌面壳源码与包内真实 `resources/web-dist`：前端内容摘要、构建来源和当前 production inputs 必须一致，不能用 `HEAD:web` 标签代替实际打包内容。`package:dir` 复用已验证的 active frontend release，不再直接复制旧 `web/dist`。旧包缺少前端内容证明时需要重建。

Launcher 首页和工具页共用顶栏更新入口，收起详情不会隐藏提醒；当前只比较本地代码，不检测远端发布。确认更新后，先检查任务、准备前端与桌面壳，再检查一次任务；准备失败或普通停止被拒绝时不安排换版。最后由无控制台 helper 在旧壳退出后完成 `win-unpacked` 换版。不要让用户手跑 `package:dir`。只 `stop` Python `:8765` 不会加载新 `app.asar`。

Unpackaged 更新也遵循同一顺序：`ensure-latest-launcher` 仅构建到 `dist/desktop-unpackaged-staging`，不替换正在运行的 `desktop/electron/dist`；后台 refresh helper 等旧 Electron 退出后，核对源码与完整产物，再发布暂存目录。源码已变化时重新构建。每次发布使用独立旧目录并重试清理历史备份；Windows 仍映射的 `.node` 保留到后续清理，不阻断新版发布。托盘「启动最新 Launcher」同样走 helper，不能直接 `app.relaunch()` 跳过暂存产物发布。

## 窗口关闭与后台清退

工作台窗口关闭与后台资源确认是两个独立事实，定案见 [ADR 0014](../../docs/adr/0014-workbench-window-close-keeps-background-retirement.md)。窗口及时响应后，既有 Electron 托盘宿主继续管理首次捕获的 Job、输出 drain、端口与前端构建进程；未全部确认时 Launcher 保留“停止中”，不能因窗口消失或一次空观察而显示已关闭。进程真正退出、输出排空及端口关闭后才提交完成，旧操作须通过身份和 epoch 检查；正常退出整个桌面壳仍须等待后台收口。

后台单次状态读取和命令有界，窗口预算不会销毁已接纳的回收 owner。临时读取故障保持 pending，明确的新身份才使旧完成写入失效。宿主崩溃后的持久 stopping 仅表示仍需复核，不能凭它宣称已完成；这与正常托盘常驻回收的验收不同。

## 个人助理宿主代码重载

仓库直跑形态下，合入只影响个人助理的代码后，宿主仍跑旧代码；重载 = 主进程 `stop()` 再 `start()`（`restartForUser`，reason `code_reload`），只有 Electron 主进程能做（ADR 0012/0013）。触发有两条路：宿主空闲时的自动重载（`src/assistant/codeReloadWatch.ts`，默认 60 秒查一次工作台 `GET /api/runtime/code-freshness`，`layers.assistantHost` 报过期且生命周期 idle 才重载；同一「版本组合」只自动重载一次，10 分钟内最多 3 次）和顶栏「重载个人助理」按钮（经 `restartHost` IPC 的 `code_reload` reason）。宿主忙碌（active/unknown/unobservable）绝不打扰：按钮收到 `ASSISTANT_HOST_BUSY`，顶栏提示结束后会自动重载。接线见 `src/main.ts` 的宿主构造处；忙碌不打扰、不弹任何窗口。

### 内置浏览器账号与授权

在 Launcher 的网页工具栏打开「浏览器账号」。全局资料沿用原来的持久分区与助理权限。账号和项目是手动选择的独立资料，项目名称不绑定 Git 目录。临时资料不会随进程重启恢复。新资料默认禁用助理，开启后仍适用已有的操作审批。切换前关闭所有标签。清除资料的网站数据会影响该资料的所有站点，不会撤销网站在其他设备上的授权。登录能否跨重启保留也取决于网站的到期策略。

主进程在 userData/assistant/browser-profiles.json 保存资料标识、名称、种类、选择与授权。站点存储由 Electron 分区管理。不会导入其他浏览器的登录信息。助理读取到可见密码或一次性验证码输入框时中止读取并请求接手。操作完成后在原标签点击「交给助理并继续」，仍显示登录表单时无法交还。回到原会话继续由现有任务标识和回执检查决定，不重放网页点击。此检查不覆盖所有第三方登录、跨域框架或验证码。

在 www.kaggle.com 当前页展开个人菜单，打开账号面板，输入预期用户名和受支持的比赛标识。网页只检查可见的个人资料链接。本机 API 只通过当前系统用户默认 uv tools 的 Kaggle 客户端执行只读比赛查询。两侧独立，无法识别时显示未知。参赛状态来自账号匹配的官方 API。面板不签发凭据、不同步浏览器资料，也不提供提交操作。

Santa 科研通道可在 msa2 使用 pilot 的 laptop 配置调用笔记本官方 SDK。下载校验用户名、报名状态、文件名、长度和 SHA-256，完整回放官方样例后才发布输入目录。重用已下载目录时核对合同、账号标识、全部文件及样例分。传输摘要由下载端生成，不能替代主办方签名或排行榜结果。

### 独立助理的项目入口

未选择项目时，「项目与分支」列出已登记的项目根、启动配置、实例目录与已挂载的服务器项目。Linux 只读核对本用户工作台服务的当前发布目录和 Git 回链，展示稳定的集成根。Windows 默认检查已挂载的 `W:\Projects\Vibelution-dev`，其他挂载目录可以设置 `VIBELUTION_MOUNTED_PROJECT_ROOT`。不扫描磁盘、不建立远程连接。

显式打开成功后，桌面主进程在用户数据目录的 `last-selected-project.json` 保存目录与身份指纹。重启时只恢复仍匹配的项目管理界面，不启动工作台或重放命令。目录不可用时保留手动选择。发现候选不授予访问权。项目登记仍以原生清单确认为准，助理任务中心仅在可见且身份已确认时读取已授权的活动索引。任务数仅反映已加载记录，不能用于决定重启是否安全。
