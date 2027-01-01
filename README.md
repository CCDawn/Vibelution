<p align="center">
  <picture>
    <source media="(max-width: 600px)" srcset="docs/assets/readme/dawn-mobile.svg">
    <img src="docs/assets/readme/dawn.svg" width="100%" alt="Vibelution · Local AI Workbench">
  </picture>
</p>

<p align="center">
  <strong>在本机组建你的 AI 团队</strong><br>
  让 Agent 分工写代码、做研究。你可以随时检查改动，追溯结论的出处。
</p>

<p align="center">
  <a href="LICENSE"><img src="docs/assets/readme/license.svg" alt="MIT"></a>
  <a href="#start"><img src="docs/assets/readme/python.svg" alt="推荐 Python 3.12"></a>
  <a href="#start"><img src="docs/assets/readme/node.svg" alt="推荐 Node.js 24.x"></a>
</p>

<p align="center">
  <a href="#start"><strong>快速开始</strong></a> · <a href="#teams">团队协作</a> · <a href="docs/README.md">文档</a> · <a href="README.en.md">English</a>
</p>

<a id="research"></a>
<p align="center">
  <a href="docs/assets/readme/showcase/canvas-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/canvas-mobile-zh.png">
      <img src="docs/assets/readme/showcase/canvas-zh.png" width="100%" alt="研究负责人向调研员和分析员分派任务，两人把结果交给评审员">
    </picture>
  </a><br>
  团队示例 · <a href="docs/assets/readme/challenge-cup-demo.mp4">科研回放（2:37）</a>
</p>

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

会话、知识和配置保存在本机。使用云端模型时，请求会发送给所选服务商，可能产生费用。外部工具也可能联网。

<a id="features"></a>
<a id="teams"></a>
<a id="team-interface"></a>

## 两份实验报告，为什么结论相反？

在上面的团队画布里，研究负责人把问题拆给三个 Agent。你可以为每个成员分别设置模型、工具权限和职责。

1. **调研员** 找出两份报告引用的原文，附上页码和出处。
2. **分析员** 对照数据集、实验条件和评价指标，列出影响结果的差异。
3. **评审员** 寻找反例，指出哪些判断还缺证据。

在团队画布分配职责，在群聊讨论分歧。想知道某个判断从哪来，可以打开对应成员的会话，查看工具调用和交接记录。

<details>
<summary>查看这一轮的科研进度示例</summary>

<p align="center">
  <a href="docs/assets/readme/showcase/round-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/round-mobile-zh.png">
      <img src="docs/assets/readme/showcase/round-zh.png" width="100%" alt="示例轮次中，团队已提出方案并完成质疑和分配，正在执行，复核与决策尚未开始">
    </picture>
  </a>
</p>

</details>

<a id="knowledge"></a>

## 回到结论的出处

团队可以把结论连同出处和修订记录一起保存。下次读到关于芯片功耗的报告时，可以从图谱里的「芯片功耗」找到时钟频率、晶体管密度等相关条目，再逐条核对来源。

<p align="center">
  <a href="docs/assets/readme/showcase/map-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/map-mobile-zh.png">
      <img src="docs/assets/readme/showcase/map-zh.png" width="100%" alt="芯片功耗、时钟频率与晶体管密度等条目的关联示例">
    </picture>
  </a>
</p>

## 还可以用它做什么？

<a id="conversation"></a>

**写代码和审查改动**　先让 Agent 读代码、解释它打算改什么，再授权执行。把工具输出、文件差异和测试结果放在一起看。[工具授权](docs/agents/tool-authorization-entrypoints.md)

<details>
<summary>查看对话示例 · 两个脚本的分数能直接比较吗？</summary>

<p align="center">
  <a href="docs/assets/readme/showcase/review-zh.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/review-mobile-zh.png">
      <img src="docs/assets/readme/showcase/review-zh.png" width="100%" alt="代码评审对话示例，比较两个脚本如何计算类别平均分">
    </picture>
  </a>
</p>

</details>

<a id="personal-assistant"></a>

**让个人助理跟进项目**　在 Windows 的 Launcher 打开个人助理，问它「昨天交给团队的任务，哪些还在等我确认？」从回复回到对应会话。[个人助理与项目权限](core/web/services/personal_assistant_platform_api/README.md)

<a id="evolution"></a>

**复核 Agent 的改进**　在普通会话发起协作，到任务中心跟踪进度。保留历史证据，方便回看当时的判断。[执行模式与复核](core/web/services/evolution_services.md)

<a id="finance"></a>
<a id="companion"></a>

<details>
<summary>金融研究、虚拟人与桌宠</summary>

- [金融研究](web/src/routes/finance/README.md)可以整理财报、跟踪行情并研究模拟组合。数据依赖所选服务，不提供实盘下单。
- [虚拟人插件](core/agent_plugins/virtual_human_life/README.md)支持人物设定、日程和长期记忆。[桌宠演示](docs/assets/readme/desktop-pet.gif)

</details>

<a id="settings"></a>
<a id="faq"></a>

## 文档与贡献

[文档地图](docs/README.md) · [模型配置](docs/ops/config/INDEX.md) · [接入 MCP](docs/agents/mcp-managed-agent-gateway.md) · [常见问题与排错](docs/guides/first-conversation.md) · [更新记录](CHANGELOG.md)

[贡献指南](CONTRIBUTING.md) · [运行测试](tests/README.md) · [反馈问题](https://github.com/CCDawn/Vibelution/issues) · [报告安全问题](SECURITY.md) · [贡献者](https://github.com/CCDawn/Vibelution/graphs/contributors)

代码使用 [MIT 许可证](LICENSE)。[第三方组件](THIRD_PARTY_COMPONENTS.md)及[展示素材](docs/assets/readme/README.md)按各自许可使用。截图使用示例数据，视频来自一次科研协作的历史回放。
