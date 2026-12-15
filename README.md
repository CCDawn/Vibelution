<h1 align="center"><img src="docs/assets/readme/wordmark.svg" width="100%" alt="Vibelution"></h1>

<p align="center">
  <strong>在本机组织你的 AI 团队</strong><br>
  让不同的 Agent 分工写代码、查资料、做评审，随时回看讨论、文件改动和知识来源。
</p>

<p align="center">
  <a href="#start"><strong>快速开始</strong></a> ·
  <a href="docs/guides/first-conversation.md">第一次对话</a> ·
  <a href="docs/README.md">文档</a> ·
  <a href="README.en.md">English</a>
</p>

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/readme/workbench.mobile.zh.png">
  <img src="docs/assets/readme/workbench-overview.zh.png" width="100%" alt="任务看板示例中，Agent 阅读源码、补写键盘操作指南，并列出浏览器验证项">
</picture>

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

会话和知识保存在本机。使用云端模型时，所选服务商会收到请求内容，并可能计费。

<a id="features"></a>

## 一个项目，多个 Agent

- **分工开发**　让规划师拆任务，开发者并行实现，评审员检查改动。在[团队画布](docs/assets/readme/showcase/team.png)查看分工，在群聊里交接。
- **跟进进度**　问个人助理「哪些任务还在等我确认？」再回到对应会话，查看工具调用和[授权请求](docs/agents/tool-authorization-entrypoints.md)。
- **追溯结论**　把评审结果整理进团队知识库。下次讨论同一问题时，从[知识图谱](docs/assets/readme/showcase/knowledge-detail.png)找到原始资料和修订记录。

[科研协作演示](docs/assets/readme/research-preview.gif) · [模型与工具配置](docs/ops/config/INDEX.md) · [MCP 接入](docs/agents/mcp-managed-agent-gateway.md)

---

[更新记录](CHANGELOG.md) · [反馈问题](https://github.com/CCDawn/Vibelution/issues) · [参与贡献](CONTRIBUTING.md) · [安全](SECURITY.md) · [MIT](LICENSE) · [展示素材](docs/assets/readme/README.md)
