<h1 align="center"><img src="docs/assets/readme/wordmark.svg" width="100%" alt="Vibelution"></h1>

<p align="center">
  <strong>Run a team of AI agents on your own machine</strong><br>
  Give coding, research and review to different agents. Keep conversations, file changes and sources together.
</p>

<p align="center">
  <a href="#start"><strong>Quick start</strong></a> ·
  <a href="docs/guides/first-conversation.en.md">First chat</a> ·
  <a href="docs/README.md">Docs</a> ·
  <a href="README.md">中文</a>
</p>

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/readme/workbench.mobile.en.png">
  <img src="docs/assets/readme/workbench-overview.en.png" width="100%" alt="An agent reads the task board code, writes a keyboard guide and lists checks to run in a browser">
</picture>

<a id="start"></a>

## Quick start

We recommend **Git, Python 3.12 and Node.js 24.x**. Open a new terminal and run the commands for your platform.

**Windows · Desktop app**　[Setup and troubleshooting](docs/guides/install-windows.en.md)

```powershell
git clone https://github.com/CCDawn/Vibelution.git
cd Vibelution
powershell -ExecutionPolicy Bypass -File scripts/install_windows.ps1 -Start
```

<details>
<summary><strong>macOS / Linux · Browser app</strong></summary>

```sh
git clone https://github.com/CCDawn/Vibelution.git
cd Vibelution
bash scripts/install_posix.sh --start
```

Open the local URL printed in the terminal. See the [macOS](docs/guides/install-macos.md) or [Linux](docs/guides/install-linux.md) guide in Chinese.

</details>

[Connect a provider or local model](docs/ops/config/INDEX.md). Open **Chat**, select or create an agent, then click `+` beside its session tabs. Try this prompt.

> Read this project's README. Which three steps are most likely to trip up a new user? Suggest fixes without editing any files.

Conversations and knowledge are stored locally. If you use a cloud model, your provider receives the request and may charge for it.

<a id="features"></a>

## One project, multiple agents

- **Split the work.** Have a planner break down the task, developers implement it in parallel and a reviewer check the changes. See roles on the [team canvas](docs/assets/readme/showcase/team.png) and coordinate in group chat.
- **Follow up.** Ask your personal assistant which tasks need your approval. Open the relevant session to inspect tool calls and [permission requests](docs/agents/tool-authorization-entrypoints.md).
- **Trace a decision.** Save review findings in the team knowledge base. Next time the question comes up, open the [knowledge graph](docs/assets/readme/showcase/knowledge-detail.png) to find sources and revisions.

[Research demo](docs/assets/readme/research-preview.gif) · [Model and tool settings](docs/ops/config/INDEX.md) · [MCP setup](docs/agents/mcp-managed-agent-gateway.md)

---

[Changelog](CHANGELOG.md) · [Issues](https://github.com/CCDawn/Vibelution/issues) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT](LICENSE) · [Media credits](docs/assets/readme/README.md)
