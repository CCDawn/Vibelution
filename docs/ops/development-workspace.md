# 双机开发资料工作台

## 交付范围

笔记本桌面提供可离线打开的首页、可直接编辑的需求/原型、带来源的进度摘要和共享记忆。
msa2 执行开发重任务及全部开发前端验收（实际页面、交互、截图对照和浏览器 E2E）；Windows 笔记本负责需求编辑、资料审阅、查看验收报告、审批与本机专属工作。验收地点按用户 2026-12-09 最新要求执行；不能在服务器验证的前端项目保留未验状态，不自行改到笔记本验收。
两端保存原件；同步范围是显式登记的资料，不包含活会话数据库、凭据、科研材料或整个用户目录。

## 来源与写入边界

| 内容 | 权威来源 | 写入者 | 派生物 |
| --- | --- | --- | --- |
| 需求和原型 | 共享资料版本历史中的已合并文件 | 用户/负责该需求的 Agent，可在两端编辑 | 桌面索引 |
| 执行进度 | 原生任务、代码及验证产物；摘要必须引用来源 | 当前任务 owner | `进度/` 摘要与首页，不承担执行控制 |
| 项目记忆与长期偏好 | 有来源和确认状态的明确记录 | 用户与获授权的任务 owner | 各工具读取入口，不覆盖其内部自动记忆 |
| 版本与冲突 | 现有 Git 对象、提交和冲突索引 | 单副本同步进程 | 冲突副本和同步状态 |
| 本机同步状态 | 本机实际同步结果 | 同步进程 | 首页；过期记录显示陈旧，不声称对端已应用 |

## 实现与验收清单

- 入口：独立 `scripts/dev_workspace.py`；只使用已安装的 Python/Git/SSH。
- 数据：显式允许的 HTML、Markdown、JSON 与文档资源；阻止越界、链接、大小写碰撞和敏感来源。
- 业务：在私有 Git 工作区保存版本、合并、传输；不在编辑器直接使用的文件上运行 Git checkout。
- 落盘：旧文件先原子保留，再以目标必须不存在的方式安装；发现并发保存则保留双方并停止覆盖。
- 展示：独立静态 HTML 首页，离线可读，在线周期刷新；需求文件是双向可编辑源，首页是生成物。
- 集成：资料同步不修改 Vibelution Session/Journal/普通会话/Companion，也不建立第二套执行数据库。
- 测试：真实 Git 双副本同步、离线编辑、冲突/恢复、并发编辑、路径与身份隔离、HTML 转义、陈旧状态。
- 实机：Windows pythonw 无控制台运行、桌面实际页面、双向往返与冲突副本均需验收。

## 本次部署

2026-12-09 建立：

- 服务器公开资料：`~/Documents/DevelopmentWorkspace`。
- 共享版本库：`~/Documents/DevelopmentWorkspace.git`；只通过现有 SSH 访问，没有新网络监听服务。
- Windows 公开资料：实际系统桌面下的 `开发工作台/`；同级 `开发工作台.lnk` 以原生 Unicode 文件路径打开 `首页.html`。
- 服务器后台：用户级 `development-workspace.service`；Windows 后台：计划任务 `Development Workspace Sync`，登录后使用 `pythonw.exe`。
- 安装包是独立目录，包含本工具及原样复用的 `core/infrastructure/no_console_git.py`；不依赖 Vibelution 服务运行，不重启产品。

首批显式导入 12 份 HTML，覆盖 BossAI、BossAI-A2A 和开发环境；同内容同路径的总览只保存一份。原桌面文件保留为导入原件，之后从共享目录编辑。科研论文、含凭据的主机方案以及整个聊天/自动记忆库不在导入范围。

资料每 20 秒尝试同步，首页每 15 秒刷新；超过 90 秒没有成功记录时显示陈旧。电脑休眠、SSH 断线时不会同步，但可编辑本地资料。`synced` 仅表示本机与共享版本库一致，不证明另一端已读取或应用。

## 使用与维护

用户打开桌面快捷入口，按项目浏览和修改需求、验收报告。首页是生成物；新增需求放在 `项目/<项目>/需求与原型/`。`记忆/` 下维护确认过的事实和偏好；记录来源、日期及确认状态。四个工具读取入口只追加在各自的受管区段之外，原始字节保存在本机 `.workspace/reader-backups/`，不修改凭据、已有 hooks 或工具内部自动记忆。

桌面入口使用 `WScript.Shell.CreateShortcut` 创建 `.lnk`，`TargetPath` 为实际桌面中的 `开发工作台/首页.html`，`WorkingDirectory` 为该资料目录。不要改回 `.url` 文件入口：本机旧式 InternetShortcut 处理程序会将文件 URL 的中文路径解码为乱码。验收必须从实际 `.lnk` 打开并检查首页；仅检查目标存在，或直接在浏览器打开文件 URL，不足以证明入口可用。2026-12-09 的旧入口备份保留在本机文档目录 `DesktopOrganization/shortcut-fix-20261209-110641/`。

任务进度是 `进度/<任务ID>.json`，由当前任务 owner 登记；所需字段为 `id, project, title, status, summary, nextStep, evidence, executor, updatedAt`。缺少有效来源时首页显示“来源未登记”，不展示其完成声明。服务器的工作区观察使用禁止可选锁的 Git 只读命令，包含未跟踪文件；无法读取时明确标示不可用。观察不是任务完成证据。

在仓库内可运行：

```bash
python3 scripts/dev_workspace.py --root "$HOME/Documents/DevelopmentWorkspace" status
python3 scripts/dev_workspace.py --root "$HOME/Documents/DevelopmentWorkspace" sync
python3 scripts/dev_workspace.py --root "$HOME/Documents/DevelopmentWorkspace" progress \
  --id my-task --project Vibelution --title '任务标题' --status running \
  --summary '已完成的可核验事项' --next-step '下一步' --executor msa2 \
  --evidence '验证记录或源文件路径'
```

冲突会暂停自动合并，并在本机 `冲突/` 导出双方及可用的共同版本。将明确裁决后的内容写回公开原文件，再运行：

```bash
python3 scripts/dev_workspace.py --root "$HOME/Documents/DevelopmentWorkspace" resolve \
  --path '项目/示例/需求与原型/需求.html' --choice edited
```

`local` / `remote` 是明确取舍；已有公开文件在替换前保留到本机 `历史/`。不要清除 `.workspace/`，其中包含原生 Git 索引和中断恢复状态。历史与冲突副本保留在产生它们的机器，可经现有 SSH 读取，不再次作为需求同步。需要停止后台时使用本任务的用户服务或计划任务，不停止其它项目和 SSH 隧道。

## 验收与限制

- 真实临时 Git 双副本验证往返、断线、增加/删除冲突、编辑器并发保存及实际进程退出恢复；关键写入前持久化逐文件发布记录。
- 本次真实 Windows SSH 往返和同文件并发修改已验证，双方副本保留，显式合并后服务器收到两个版本的内容；记录见共享 `记忆/同步验收.md`。
- 实际 Windows 首页与无控制台后台验收另有本次部署记录；不可用单元测试替代真实设备结论。
- 大小写重命名采用保守拒绝：先改成完全不同的临时名，等两端同步，再改成目标名。文件名必须在 Windows 可用，不允许链接、子模块或跨大小写碰撞。
- 允许 HTML、Markdown、JSON 及相关静态资源；上限 300 文件、单文件 16MiB、总量 256MiB。未知扩展名或敏感名称会暂停同步并提示处理。
- 公开资料目录不是凭据库。导入拒绝已知私有来源路径及敏感文件名，仍须由 owner 选择合适资料；不保证识别任意文档里隐藏的所有敏感内容。
- 崩溃回归覆盖进程退出，不宣称断电持久性。编辑器持有旧文件句柄并延后写入时，字节保留在历史；发布结束之后才发生的旧句柄写入不会自动产生新的冲突提示。
- 原生任务、执行数据库与工具内部自动记忆保持原权威；新增读取入口帮助后续任务按需读共享记忆，不保证既有会话自动重读全部变更。

这是独立本地开发工具，版本影响记入 `CHANGELOG.md` Unreleased；未修改产品协议或 `web/`，无需产品版本提升或 Launcher 刷新。维护时把工具目录和共享无控制台 helper 一同打包，按新源文件指纹安装后重启本任务后台进程。
