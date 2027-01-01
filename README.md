<p align="center">
  <picture>
    <source media="(max-width: 600px)" srcset="docs/assets/readme/dawn-mobile.svg">
    <img src="docs/assets/readme/dawn.svg" width="100%" alt="Vibelution · Local AI Workbench">
  </picture>
</p>

<p align="center">
  <strong>在本机组建一支能自我改进的 AI 团队</strong><br>
  写代码、跑实验，让不同的 Agent 分头动手，再互相检查。
</p>

<p align="center">
  <a href="LICENSE"><img src="docs/assets/readme/license.svg" alt="MIT"></a>
  <a href="#start"><img src="docs/assets/readme/python.svg" alt="推荐 Python 3.12"></a>
  <a href="#start"><img src="docs/assets/readme/node.svg" alt="推荐 Node.js 24.x"></a>
</p>

<p align="center">
  <a href="#start"><strong>快速开始</strong></a> · <a href="#features">八个亮点</a> · <a href="docs/README.md">文档</a> · <a href="README.en.md">English</a>
</p>

<a id="teams"></a>
<a id="team-interface"></a>

<p align="center">
  <a href="docs/assets/readme/showcase/canvas-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/canvas-mobile-zh.png">
      <img src="docs/assets/readme/showcase/canvas-zh.png" width="100%" alt="研究负责人分别派发查原文、比实验条件两项任务，结果交给评审员寻找反例">
    </picture>
  </a><br>
  <sub>本地开发版界面 · 压缩实验为实测，其他场景使用示例数据 · <a href="docs/assets/readme/README.md">图源说明</a></sub>
</p>

<a id="features"></a>

<p align="center">
  <a href="#teams">多 Agent 协作</a> · <a href="#personal-assistant">个人助理</a> · <a href="#evolution">自我进化</a> · <a href="#research">自主科研</a><br>
  <a href="#conversation">编程工作台</a> · <a href="#knowledge">长期记忆</a> · <a href="#finance">金融研究</a> · <a href="#companion">虚拟人</a>
</p>

## 多 Agent 协作 · 谁来反驳第一个答案？

两篇论文对同一种方法得出了相反结论。调研员找出两处原文，分析员核对数据集和评分方法，评审员专门找反例。

在画布上安排分工，给每个角色选模型、设工具权限。发现两篇论文用的测试集不同，评审员可以把疑问直接发回分析员的原会话，连同上一次的讨论继续查。

[会话间交接](docs/adr/0002-agent-collaboration-session-addressing.md) · [开发团队分工示例](docs/assets/readme/showcase/team-flow.zh.svg) · [科研协作回放（2:37）](docs/assets/readme/challenge-cup-demo.mp4)

<a id="personal-assistant"></a>

## 个人助理 · 两个项目都在跑，哪个需要我？

**Atlas 在等你确认是否更换评测样本，Orion 还在复测第三个方案。** 这时你只需要回到 Atlas 做决定。

在 Windows 的 Launcher 里，把指定项目和会话交给个人助理跟进。它有独立的记忆和待办，能把任务交给已授权的 Agent，跟进交付物，在需要你介入时通知你。一轮任务结束后，订阅仍然保留。

<p align="center">
  <a href="docs/assets/readme/showcase/assistant-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/assistant-mobile-zh.png">
      <img src="docs/assets/readme/showcase/assistant-zh.png" width="100%" alt="个人助理的科研进度面板中，Atlas 等待确认，Orion 正在复测">
    </picture>
  </a>
</p>

[持续跟进会话](docs/guides/assistant-conversation-subscriptions.md) · [助理与项目权限](core/web/services/personal_assistant_platform_api/README.md) · [独立运行方式](docs/adr/0012-launcher-owns-personal-assistant-runtime.md)

<a id="evolution"></a>

## 自我进化 · 让工作台修自己的问题

“消息没发出去，能把草稿还给我吗？” 这里还有个容易漏掉的条件。**如果你已经开始写下一条，恢复草稿就不能盖掉新内容。**

Vibelution 可以针对自己的源码，在隔离的工作区里准备修改和回归测试。你能看到它观察到的问题、拟议改法和涉及的文件。默认等你批准才合入本地。即使委托自动合入，也要限定文件和时间，由另一名 Agent 独立验收同一份改动。

<p align="center">
  <a href="docs/assets/readme/showcase/evolve-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/evolve-mobile-zh.png">
      <img src="docs/assets/readme/showcase/evolve-zh.png" width="100%" alt="恢复草稿的候选改动列出两个文件，当前等待批准">
    </picture>
  </a>
</p>

你也可以在监督进化页面复查历史审核记录和数据集。

[自我进化与独立验收](core/web/services/evolution_services.md) · [进化配置](docs/ops/config/06-agent-evolution.md)

<a id="research"></a>

## 自主科研 · 四种压缩方案，哪种更小？

目标是把文件压得更小，解压后一个字节也不能变。给团队设好试验上限，可以让成员分头提案、质疑、执行和复核，也可以先在本机跑内置实验。

**实测结果**　同样的 3 份文本，基线是 **926 字节**。复测后，`xz-6` 压到 **880 字节**，`zlib-1` 反而增至 **1,036 字节**。图中每一行都和同一基线比较，结果只适用于这组内置样本。

<p align="center">
  <a href="docs/assets/readme/showcase/benchmark-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/benchmark-mobile-zh.png">
      <img src="docs/assets/readme/showcase/benchmark-zh.png" width="100%" alt="三份内置文本的无损压缩实测，四个方案分别为 925、900、880、1036 字节，越小越好">
    </picture>
  </a>
</p>

[复现实测](docs/assets/readme/README.md#compression) · [多轮提案与质疑示例](docs/assets/readme/showcase/round-zh.png) · [团队工作流](core/web/services/team_workflow/README.md)

<a id="conversation"></a>

## 编程工作台 · 报表里的 0 去哪了？

报表把零和缺失值都显示成了横线。让 Agent 沿着调用记录找到格式化函数，在会话里展开差异，就能看到它把 `if not value` 改成了 `if value is None`。

第二个文件补了两条测试。**零还是零，只有空值才显示为横线。**你可以为需求、实现和排错分别开会话，随时查看文件、终端输出和 Git 变更，也可以接入 Codex CLI 或 Claude Code。

<p align="center">
  <a href="docs/assets/readme/showcase/patch-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/patch-mobile-zh.png">
      <img src="docs/assets/readme/showcase/patch-zh.png" width="100%" alt="report.py 的空值判断修改和 test_report.py 的两条回归测试">
    </picture>
  </a>
</p>

[对话与工作区](web/src/routes/chat/README.md) · [代码评审示例](docs/assets/readme/showcase/review-zh.png) · [工具授权](docs/agents/tool-authorization-entrypoints.md) · [Git 配置](docs/ops/config/08-git-ui-user.md)

<a id="knowledge"></a>

## 长期记忆 · 下次再问，能找回当时的依据

上次讨论芯片功耗时，团队为什么提到了时钟频率？从图谱里的「芯片功耗」找到关联条目，打开详情核对原始资料和修订记录。连线能帮你找材料，因果关系还得看原文。

Agent 的私有记忆、团队共享资料和正式知识分开管理。值得复用的结论可以提交审核，下一次研究就能从已有证据接着做。

<p align="center">
  <a href="docs/assets/readme/showcase/map-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/map-mobile-zh.png">
      <img src="docs/assets/readme/showcase/map-zh.png" width="100%" alt="芯片功耗、时钟频率与晶体管密度等条目组成的可浏览知识图谱">
    </picture>
  </a>
</p>

[知识详情与来源](docs/assets/readme/showcase/knowledge-detail.png) · [记忆检索](core/web/services/memory_rag_services.md) · [团队知识库](core/web/services/team_knowledge/README.md)

<a id="finance"></a>

## 金融研究 · 报告里的金额，财报哪一页能找到？

如果报告里的一笔金额既找不到引用的财报原页，也无法用程序复算，导出时就会标为缺失。图中的「补充证据」提醒你回去查原文。

还可以用历史行情回测策略。收盘后作决定，下一交易日开盘模拟成交，策略和买入持有基准按同样的费用规则计算。行情和财报需要数据服务，回测与模拟账户不会向券商下单。

<p align="center">
  <a href="docs/assets/readme/showcase/finance-chart-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/finance-chart-mobile-zh.png">
      <img src="docs/assets/readme/showcase/finance-chart-zh.png" width="100%" alt="示例日 K 线和成交量，下方的报告核验提示要求补充证据">
    </picture>
  </a>
</p>

[金融工作台](web/src/routes/finance/README.md) · [财报核验](core/web/services/financial_report/README.md) · [回测方法](core/web/services/financial_backtest/README.md) · [数据配置](docs/ops/config/financial-report-agent.md)

<a id="companion"></a>

## 虚拟人 · “周六，还是图书馆的窗边？”

你们约好周六下午三点见。后来聊到要不要改到周日。只要你还没确认，日程里就仍是周六。

启用虚拟人插件后，角色有自己的日程、情绪和记忆，可以按设置主动联系你。插件只影响你选定的角色。想在 Windows 桌面上随时找个人助理，也可以从桌宠浮窗展开对话。

<p align="center">
  <a href="docs/assets/readme/showcase/companion-scene-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/companion-scene-mobile-zh.png">
      <img src="docs/assets/readme/showcase/companion-scene-zh.png" width="100%" alt="图书馆场景中的小夏记得周六下午三点的约定">
    </picture>
  </a>
</p>

[虚拟人插件](core/agent_plugins/virtual_human_life/README.md) · [桌宠待机实录](docs/assets/readme/desktop-pet.gif) · [素材来源与授权](docs/assets/readme/README.md)

[快速开始](#start) · [项目配置](#settings) · [常见问题](#faq)

<a id="start"></a>

## 快速开始

先准备 **Git、Python 3.12 和 Node.js 24.x**。打开终端，下载项目。

```sh
git clone https://github.com/CCDawn/Vibelution.git
cd Vibelution
```

**[Windows](docs/guides/install-windows.md) · 桌面工作台**　用 PowerShell 运行

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install_windows.ps1 -Start
```

**[macOS](docs/guides/install-macos.md) / [Linux](docs/guides/install-linux.md) · 浏览器工作台**　运行后打开终端给出的本机地址

```sh
bash scripts/install_posix.sh --start
```

按[首次对话指南](docs/guides/first-conversation.md)配置本地模型或云端服务，重启工作台。在「对话」中选择一个 Agent，点会话旁的 `+`，就可以试试这个请求。

> 阅读这个项目的安装说明，找出一处新用户可能卡住的地方。附上原文和修改建议，先别改文件。

[第一次对话与排错](docs/guides/first-conversation.md) · [服务商配置示例](docs/ops/config/05-llm-vendor-recipes.md)

<a id="settings"></a>

## 按项目配置工作台

| 想调整什么 | 在哪里看 |
| --- | --- |
| Agent 的职责、提示词、模型和工具权限 | [Agent 管理](core/web/services/agent_directory/README.md) · [工具授权](docs/agents/tool-authorization-entrypoints.md) |
| 模型服务、用量与本地运行状态 | [模型配置](docs/ops/config/INDEX.md) · [本地模型监控](docs/ops/local-model-monitor.md) |
| 工具、技能与外部服务 | 在工具库查看可用范围，在技能库同步本机技能，按需[接入 MCP](docs/agents/mcp-managed-agent-gateway.md)。 |
| 代码审查和运行排错 | 在 Git 页面核对文件差异与提交，在日志的「运行现场」查看问题摘要和原始记录。 |

<a id="faq"></a>

## 常见问题

**需要先搭一个团队吗？**<br>
一个 Agent 和一条会话就可以开始。等任务需要分工时，再建立团队。

**数据存在哪里？**<br>
会话、知识和配置保存在本机。使用云端模型时，请求内容会发给所选服务商，并可能产生费用。外部工具和数据服务也可能访问网络。

**不同系统有什么区别？**<br>
Windows 提供桌面工作台、Launcher 和桌面浮窗。macOS 与 Linux 通过浏览器访问本机工作台。

**如何升级？**<br>
先保存自己的改动，拉取最新代码，再重新执行对应平台的安装脚本。升级前可查看[更新记录](CHANGELOG.md)。

## 文档与参与

[文档地图](docs/README.md) · [交互式架构图](docs/architecture/index.html) · [测试指南](tests/README.md) · [贡献指南](CONTRIBUTING.md) · [反馈问题](https://github.com/CCDawn/Vibelution/issues) · [安全报告](SECURITY.md)

[MIT 代码许可证](LICENSE) · [第三方组件](THIRD_PARTY_COMPONENTS.md) · [展示素材](docs/assets/readme/README.md) · [贡献者](https://github.com/CCDawn/Vibelution/graphs/contributors)

角色名称和第三方素材的权利归各自权利人所有。MIT 代码许可证不包含这些素材的使用授权。
