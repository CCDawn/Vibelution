# Architecture Decision Records

重大设计决策与**为何如此**。不替代 `docs/standards/` 的日常流程。

| ID | 标题 | 状态 |
| --- | --- | --- |
| [0001](0001-gym-v1-uses-promotion-proposals-before-baseline-rewrite.md) | Gym v1 先写 promotion proposal，不自动改 baseline | Accepted |
| [0002](0002-agent-collaboration-session-addressing.md) | 协作消息以 Session 为 body SSOT，inbox 仅索引 | Accepted |
| [0003](0003-operator-config-lives-outside-repo.md) | 活跃 operator config 在用户 Documents，不在仓库根 | Accepted |
| [0004](0004-product-ui-uses-vui-shadcn-only.md) | 产品 UI 强制 VUI + shadcn/Radix，禁止并行设计系统 | Accepted |
| [0005](0005-docs-authority-and-archive-policy.md) | 文档权威层与 archive 策略 | Accepted |
| [0008](0008-project-mutable-state-lives-outside-source-tree.md) | 项目可变状态统一放到源码树外，并以双层身份隔离 | Accepted |
| [0009](0009-launcher-control-plane-lives-in-electron-main.md) | Launcher 控制面落在 Electron 主进程（TS + IPC），工作台仍是 Python | Accepted |
| [0010](0010-chat-route-is-window-local-authority.md) | Chat 当前页面/会话/群聊由窗口内 committed Router URL 单一权威；后端 pointer 降级为 last-viewed hint | Accepted |
| [0011](0011-research-checkpoints-converge-on-ledger-graph-runtime.md) | Research checkpoints 收敛到 Ledger Graph runtime | Accepted |
| [0012](0012-launcher-owns-personal-assistant-runtime.md) | Launcher 独占个人助理产品，独立 Python 原生会话宿主复用共享引擎 | Accepted |
| [0013](0013-launcher-assistant-reuses-native-project-sdk.md) | Launcher 助理直接复用原生项目 SDK，生命周期仍归 Electron main | Accepted |
| [0014](0014-workbench-window-close-keeps-background-retirement.md) | Workbench 窗口及时关闭，Launcher 持续确认后台清退 | Accepted |
| [0015](0015-legacy-dispatch-handoff-is-observation-only.md) | 旧派遣仅交接观察及回执，控制操作重新原生授权 | Accepted |
| [0016](0016-workbench-job-is-typescript-over-ffi.md) | 桌面壳进程作业用 TypeScript 经 FFI 实现，不再自带需要 VS 编译的 C 原生模块 | Accepted |

## 写法

- 一决策一文；写 Context / Decision / Consequences。
- 被 supersede 时更新 Status，并链到新 ADR。
- 日常操作细节进 standards / ops / 模块 README，不堆在 ADR。
