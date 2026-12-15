<h1 align="center"><img src="docs/assets/readme/wordmark.svg" width="100%" alt="Vibelution"></h1>

<p align="center">
  <strong>在本机组建你的 AI 团队</strong><br>
  从一个人的代码评审，到一支团队的科研协作。
</p>

<p align="center">
  <a href="#features">功能导览</a> · <a href="#teams">团队协作</a> · <a href="#research">科研演示</a> · <a href="#start"><strong>快速开始</strong></a> · <a href="docs/README.md">文档</a> · <a href="README.en.md">English</a>
</p>

**Vibelution 是一个本地优先的 AI Agent 工作台。** 你可以先和一个 Agent 读代码、写文档，任务变复杂后，再让不同的 Agent 分别负责规划、开发和评审。每个成员都有自己的模型、工具权限和记忆。

下图是一个例子。你让 Agent 给任务看板补一份键盘操作指南。它读了 `TaskBoard.tsx`，在 `keyboard.md` 里写下 Tab、Enter 和 Esc 的用法，还留了一个待验证的问题。关闭详情后，焦点会回到原来的任务吗？评审员可以对照右侧的文件差异，接着验证。

[![工作台示例，左侧选择项目评审 Agent，中间查看工具调用，右侧审查 keyboard.md 的文件差异](docs/assets/readme/workbench-overview.zh.png)](docs/assets/readme/workbench-overview.zh.png)

<a id="features"></a>

## 你可以用它做什么

| 场景 | 从这里开始 |
| --- | --- |
| 开发一个功能 | [组织团队](#teams)分配任务，在[对话工作区](#conversation)检查工具调用、文件改动和测试结果。 |
| 跟进手头的项目 | 问[个人助理](#personal-assistant)哪些任务还在运行、哪些在等你确认。 |
| 研究一个问题 | 在[研究画布](#research)组织讨论，把结论和原始资料一起存入[知识库](#knowledge)。 |
| 改进一个 Agent | 在[进化工作台](#evolution)比较基线和候选方案，查看复评结果，再决定是否采用。 |
| 跟踪公司或行业 | 在[金融研究工作台](#finance)整理行情、财报、研究报告与模拟组合。 |
| 日常陪伴 | 为启用[虚拟人插件](#companion)的 Agent 配置人物、日程和长期记忆。 |

<a id="teams"></a>
<a id="team-interface"></a>

## 团队协作 · 把一个需求交给多个 Agent

假设你要为任务看板加上键盘导航。规划师先列出操作场景，两位开发者分别实现交互和补充测试，评审员再对照需求检查改动。你可以在群聊里讨论共性问题，也可以打开某位成员的会话，追问一个具体决定。

[![开发团队画布，左栏列出成员，中间展示团队结构，右栏显示所选成员的职责和历史任务](docs/assets/readme/showcase/team.png)](docs/assets/readme/showcase/team.png)

<details>
<summary>展开看这个四人团队如何分工</summary>

![分工示意，规划师向两位开发工程师派发任务，开发工程师把改动交给评审员](docs/assets/readme/showcase/team-flow.zh.svg)

如果按 Esc 关闭详情后丢失焦点，评审员可以把复现步骤交给开发者，再由负责测试的成员补上回归用例。画布记录组织关系，具体讨论和交接留在会话里。

</details>

<a id="conversation"></a>

## 对话与编码 · 从一句要求到一份能检查的改动

同一个 Agent 可以有多个会话。把需求讨论、代码实现和问题排查分开放，切换标签就能回到各自的上下文。需要复查时，展开工具记录，结合文件预览、终端输出和 Git 差异查看过程。

[![对话工作区中的 Agent 分组、会话标签和输入框](docs/assets/readme/showcase/conversation.png)](docs/assets/readme/showcase/conversation.png)

想试试开头的例子，可以先让 Agent 确认范围，再让它修改文档。

> **第一步**　读一下任务看板的键盘事件处理代码。列出支持的按键和对应文件，先别修改。
>
> **第二步**　把确认过的操作写进使用指南。把仍需在浏览器里验证的行为单独列出来。

[会话与工作区](web/src/routes/chat/README.md) · [工具授权](docs/agents/tool-authorization-entrypoints.md) · [Git 配置](docs/ops/config/08-git-ui-user.md)

<a id="personal-assistant"></a>

## 个人助理 · 哪些事还在等我确认？

在 Windows 上，从 **Vibelution Launcher** 打开个人助理。它有独立的会话和记忆，项目工作台重启后，你仍然可以接着跟进之前交代的事。

> 帮我看看今天的项目。哪些任务还在跑，哪些等我确认，哪些异常退出了？每项附上对应会话，先别替我操作。

- **安排日常事务**　把近期目标拆成待办，记录偏好，设置提醒。
- **跟进项目进度**　查看已授权项目里的任务状态和返回结果，找到需要介入的会话。
- **委派下一步**　通过项目工具把任务交给 Agent。可执行的操作取决于项目授权和审批设置。

[个人助理与项目的关系](docs/adr/0012-launcher-owns-personal-assistant-runtime.md) · [项目工具与权限](core/web/services/personal_assistant_platform_api/README.md)

<a id="research"></a>

## 科研协作 · 从提出问题到复查证据

如果要研究一个假说，可以让成员分别查找资料、提出解释、审查反例。在研究画布里回看每次交接，沿着团队讨论找到支持结论的文献和实验记录。

<p align="center">
  <a href="docs/assets/readme/challenge-cup-demo.mp4"><img src="docs/assets/readme/research-preview.gif" width="880" alt="科研任务历史回放，依次展示研究画布、团队讨论和知识图谱"></a>
</p>

这段历史回放节选自一次科研协作。完整视频还展示了资料提炼、假说形成和评审修订。

[观看完整演示 · 2 分 37 秒，中文](docs/assets/readme/challenge-cup-demo.mp4) · [放大研究画布](docs/assets/readme/research-workflow.png) · [团队工作流](core/web/services/team_workflow/README.md)

<a id="knowledge"></a>

## 记忆与知识 · 这条结论是从哪里来的？

Agent 的私有记忆、团队资料和正式知识分开管理。团队可以把值得复用的结论提交审核，保留来源和修订记录。下次遇到相近的问题，先检索已有资料，再决定还需要查什么。

[![计算物理与能耗主题下的三维知识图谱，展示 24 条正式知识](docs/assets/readme/showcase/knowledge-3d.png)](docs/assets/readme/showcase/knowledge-3d.png)

以图中的 **Dennard scaling** 为例。选中节点后，可以查看摘要、知识归属、修订信息和已记录的来源关系。图中节点的距离用于辅助浏览，不能据此推断因果关系。

[![选中 Dennard scaling 后显示的知识详情与来源](docs/assets/readme/showcase/knowledge-detail.png)](docs/assets/readme/showcase/knowledge-detail.png)

[记忆与检索](core/web/services/memory_rag_services.md) · [团队知识库](core/web/services/team_knowledge/README.md)

<a id="evolution"></a>

## Agent 进化 · 怎么判断一次修改有没有用？

**自进化**让 Agent 围绕指定目标检查问题、提出修改并验证。持续运行前需要用户批准，并设定停止条件。**监督进化**会保留修改前的基线、候选方案和独立复评记录，供你审核。

[![监督进化工作台，展示评审对话、候选改动和各阶段进度](docs/assets/readme/showcase/evolution.webp)](docs/assets/readme/showcase/evolution.webp)

图里的分数只适用于这次评测。即使候选方案得分更高，也可以继续检查评审意见、是否已合入，以及正在运行的版本是否已切换。

[两种进化模式](core/web/services/evolution_services.md) · [进化配置](docs/ops/config/06-agent-evolution.md)

<a id="finance"></a>

## 金融研究 · 把行情、财报和研究判断放在一起

围绕一家公司或一个行业建立研究任务，让不同分析员分别跟踪数据、阅读财报、整理报告。下次财报发布时，可以翻出上一次的研究假设，逐项对照新数据。

[![金融研究工作台，包含研究对话、行情、资产和资料入口](docs/assets/readme/showcase/finance.png)](docs/assets/readme/showcase/finance.png)

- **研究与资料**　个股与主题研究、分析员协作、报告中心、研究记忆。
- **行情与模拟**　自选行情、股票筛选、模拟账户、组合研究、历史回测与复盘。

行情和财报需要相应数据服务。模拟账户和回测用于研究，工作台不提供券商实盘下单。

[金融工作台说明](web/src/routes/finance/README.md) · [财报服务配置](docs/ops/config/financial-report-agent.md)

<a id="companion"></a>

## 虚拟人与桌宠 · 工作之外的日常对话

启用虚拟人插件后，可以为 Agent 设置人物身份、日程、情绪和长期记忆。回到同一段对话时，可以接着聊上次没说完的话题。主动联系取决于插件设置和运行状态。

<table>
  <tr>
    <td>
      <a href="docs/assets/readme/showcase/companion.webp">
        <img src="docs/assets/readme/showcase/companion.webp" alt="虚拟人陪伴中的人物场景、生活状态与日常对话" width="100%">
      </a>
    </td>
    <td width="340" valign="top">
      <img src="docs/assets/readme/desktop-pet.gif" width="320" alt="桌宠待机时的 Live2D 动效实录">
    </td>
  </tr>
</table>

左侧是人物场景，右侧是桌宠待机实录。[虚拟人插件](core/agent_plugins/virtual_human_life/README.md) · [素材来源与权利说明](docs/assets/readme/README.md)

<a id="start"></a>

## 快速开始

推荐使用 **Git、Python 3.12 和 Node.js 24.x**。新开一个终端，按你的系统执行下面一组命令。

**Windows · 桌面工作台**　[安装与排错](docs/guides/install-windows.md)

```powershell
git clone https://github.com/CCDawn/Vibelution.git
cd Vibelution
powershell -ExecutionPolicy Bypass -File scripts/install_windows.ps1 -Start
```

<details>
<summary><strong>macOS / Linux · 浏览器工作台</strong></summary>

```sh
git clone https://github.com/CCDawn/Vibelution.git
cd Vibelution
bash scripts/install_posix.sh --start
```

在浏览器中打开终端输出的本机地址。查看 [macOS](docs/guides/install-macos.md) 或 [Linux](docs/guides/install-linux.md) 安装指南。

</details>

按[模型配置指南](docs/ops/config/INDEX.md)连接服务商或本地模型。打开工作台的「对话」，选择或新建一个 Agent，点击会话旁的 `+`，试着发一句话。

> 请阅读这个项目的 README，列出新用户最容易卡住的三个步骤。先给建议，别改文件。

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
