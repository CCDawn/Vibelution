<p align="center">
  <picture>
    <source media="(max-width: 600px)" srcset="docs/assets/readme/dawn-mobile.svg">
    <img src="docs/assets/readme/dawn.svg" width="100%" alt="Vibelution · Local AI Workbench">
  </picture>
</p>

<p align="center">
  <strong>Build a local AI team that can improve its own workbench.</strong><br>
  Let agents write code, run experiments, and check each other’s work.
</p>

<p align="center">
  <a href="LICENSE"><img src="docs/assets/readme/license.svg" alt="MIT"></a>
  <a href="#start"><img src="docs/assets/readme/python.svg" alt="Recommended Python 3.12"></a>
  <a href="#start"><img src="docs/assets/readme/node.svg" alt="Recommended Node.js 24.x"></a>
</p>

<p align="center">
  <a href="#start"><strong>Get started</strong></a> · <a href="#features">Highlights</a> · <a href="docs/README.md">Docs</a> · <a href="README.md">中文</a>
</p>

<a id="teams"></a>
<a id="team-interface"></a>

<p align="center">
  <a href="docs/assets/readme/showcase/canvas-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/canvas-mobile-en.png">
      <img src="docs/assets/readme/showcase/canvas-en.png" width="100%" alt="The lead assigns two parallel checks. Both go to the reviewer.">
    </picture>
  </a><br>
  <sub>Development build · Measured compression results, sample data elsewhere · <a href="docs/assets/readme/README.md">Sources</a></sub>
</p>

<a id="features"></a>

<p align="center">
  <a href="#teams">Teams</a> · <a href="#personal-assistant">Assistant</a> · <a href="#evolution">Self-improvement</a> · <a href="#research">Research</a><br>
  <a href="#conversation">Coding</a> · <a href="#knowledge">Memory</a> · <a href="#finance">Finance</a> · <a href="#companion">Companions</a>
</p>

## Multi-agent teams · Who challenges the first answer?

Two papers disagree about the same method. Ask a researcher to find the original passages, an analyst to compare datasets and scoring rules, and a reviewer to look for counterexamples.

Use the canvas to assign roles, then choose a model and tools for each agent. If the test sets differ, the reviewer can send the question back to the analyst’s original session, where the comparison is still in context.

[Session handoffs](docs/adr/0002-agent-collaboration-session-addressing.md) · [A coding team](docs/assets/readme/showcase/team-flow.en.svg) · [Research replay in Chinese (2:37)](docs/assets/readme/challenge-cup-demo.mp4)

<a id="personal-assistant"></a>

## Personal assistant · Which project needs me?

**Atlas needs permission to change its evaluation set. Orion is still checking its third compression method.** You can go straight to Atlas and leave Orion running.

In the Windows Launcher, choose the projects and conversations your assistant should follow. It keeps its own memory and to-do list, delegates to authorized agents, checks deliverables, and flags decisions. Subscriptions stay active across tasks.

<p align="center">
  <a href="docs/assets/readme/showcase/assistant-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/assistant-mobile-en.png">
      <img src="docs/assets/readme/showcase/assistant-en.png" width="100%" alt="Atlas is waiting for a decision while Orion runs a check">
    </picture>
  </a>
</p>

[Follow a conversation](docs/guides/assistant-conversation-subscriptions.md) · [Project permissions](core/web/services/personal_assistant_platform_api/README.md) · [Assistant runtime](docs/adr/0012-launcher-owns-personal-assistant-runtime.md)

<a id="evolution"></a>

## Self-improvement · A workbench that can patch itself

“If sending fails, give me my draft back.” There’s a catch. **What if you’ve already started typing the next message?**

Vibelution can prepare a patch and regression tests for its own code in an isolated workspace. Inspect what it found, the proposed fix, and the files it touched. Local integration waits for your approval by default. A delegated merge is limited to named files and a time window, and a different agent must review the exact revision.

<p align="center">
  <a href="docs/assets/readme/showcase/evolve-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/evolve-mobile-en.png">
      <img src="docs/assets/readme/showcase/evolve-en.png" width="100%" alt="A draft recovery patch and its test are awaiting approval">
    </picture>
  </a>
</p>

The supervised evolution view also lets you inspect past reviews and datasets.

[Candidate review](core/web/services/evolution_services.md) · [Evolution settings](docs/ops/config/06-agent-evolution.md)

<a id="research"></a>

## Autonomous research · Four methods, one baseline

Make the files smaller and recover every byte. Set a trial budget and let team members propose methods, challenge assumptions, run trials, and review the results. You can also start with a built-in local experiment.

**Measured on three sample texts.** The baseline totaled **926 bytes**. On rerun, `xz-6` produced **880 bytes** while `zlib-1` grew to **1,036 bytes**. Each row compares against the same baseline. These results apply only to this sample set.

<p align="center">
  <a href="docs/assets/readme/showcase/benchmark-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/benchmark-mobile-en.png">
      <img src="docs/assets/readme/showcase/benchmark-en.png" width="100%" alt="Lossless compression totals of 925, 900, 880 and 1,036 bytes. Smaller is better.">
    </picture>
  </a>
</p>

[Reproduce the run](docs/assets/readme/README.md#compression) · [A research round](docs/assets/readme/showcase/round-en.png) · [Team workflows](core/web/services/team_workflow/README.md)

<a id="conversation"></a>

## Coding workspace · Where did the zero go?

A report rendered both zero and missing values as a dash. Follow the agent’s tool calls to the formatter, then open the diff in the conversation. The condition changes from `if not value` to `if value is None`.

The second file checks both cases. **Zero stays zero. Only a missing value becomes a dash.** Keep planning, development, and debugging in separate sessions. Review files, terminal output, and Git changes or work with Codex CLI or Claude Code.

<p align="center">
  <a href="docs/assets/readme/showcase/patch-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/patch-mobile-en.png">
      <img src="docs/assets/readme/showcase/patch-en.png" width="100%" alt="The formatter fix in report.py and both regression tests in test_report.py">
    </picture>
  </a>
</p>

[Chat workspace](web/src/routes/chat/README.md) · [Code review example](docs/assets/readme/showcase/review-en.png) · [Tool permissions](docs/agents/tool-authorization-entrypoints.md) · [Git settings](docs/ops/config/08-git-ui-user.md)

<a id="knowledge"></a>

## Long-term memory · Follow a claim back to its source

Why did clock speed come up in the last discussion about chip power? Follow the graph to a related entry, then open its sources and revision history. The links help you find the evidence. The original material tells you whether the relationship is causal.

Agents keep private memories separate from shared team material. Submit a finding for review before adding it to the knowledge base that future projects can search.

<p align="center">
  <a href="docs/assets/readme/showcase/map-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/map-mobile-en.png">
      <img src="docs/assets/readme/showcase/map-en.png" width="100%" alt="A knowledge graph connecting chip power, clock speed, and transistor density">
    </picture>
  </a>
</p>

[Entry and sources](docs/assets/readme/showcase/knowledge-detail.png) · [Memory retrieval](core/web/services/memory_rag_services.md) · [Team knowledge](core/web/services/team_knowledge/README.md)

<a id="finance"></a>

## Financial research · Which filing backs that number?

Check a research report against the filing behind it. If an amount has neither a cited page nor a verified calculation, the export marks it as missing. The “Add evidence” prompt flags what needs another look.

Backtests use decisions made at the close and simulated fills at the next open. The strategy and buy-and-hold benchmark share the same cost rules. Quotes and filings require data providers. Backtests and paper accounts place no brokerage orders.

<p align="center">
  <a href="docs/assets/readme/showcase/finance-chart-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/finance-chart-mobile-en.png">
      <img src="docs/assets/readme/showcase/finance-chart-en.png" width="100%" alt="Sample candlesticks and volume above a report warning about unverified figures">
    </picture>
  </a>
</p>

[Finance workspace](web/src/routes/finance/README.md) · [Report checks](core/web/services/financial_report/README.md) · [Backtesting](core/web/services/financial_backtest/README.md) · [Data setup](docs/ops/config/financial-report-agent.md)

<a id="companion"></a>

## Virtual companions · “Same window seat on Saturday?”

You agreed to meet on Saturday at three. Sunday came up later, but until you confirm the change, Saturday stays on the calendar.

Enable the companion plugin for a specific character to give them a schedule, moods, memory, and optional proactive messages. Your work agents keep their usual behavior. On Windows, you can also reach your personal assistant from a floating desktop pet.

<p align="center">
  <a href="docs/assets/readme/showcase/companion-scene-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/companion-scene-mobile-en.png">
      <img src="docs/assets/readme/showcase/companion-scene-en.png" width="100%" alt="In the library scene, Natsu remembers the plan for Saturday at three">
    </picture>
  </a>
</p>

[Companion plugin](core/agent_plugins/virtual_human_life/README.md) · [Desktop pet in action](docs/assets/readme/desktop-pet.gif) · [Media credits](docs/assets/readme/README.md)

[Quick start](#start) · [Configuration](#settings) · [FAQ](#faq)

<a id="start"></a>

## Quick start

Install **Git, Python 3.12 and Node.js 24.x**, then clone the project.

```sh
git clone https://github.com/CCDawn/Vibelution.git
cd Vibelution
```

**[Windows](docs/guides/install-windows.en.md) · Desktop** — run in PowerShell.

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install_windows.ps1 -Start
```

**[macOS](docs/guides/install-macos.md) / [Linux](docs/guides/install-linux.md) · Browser** — open the local address printed by the script.

```sh
bash scripts/install_posix.sh --start
```

Follow the [first conversation guide](docs/guides/first-conversation.en.md) to configure a local model or a cloud provider and restart the workbench. In **Chat**, choose an agent, click `+` next to its sessions, and try this request.

> Read the installation guide. Find one step that could trip up a new user. Quote the original and suggest a revision. Leave the files untouched.

[First chat and troubleshooting](docs/guides/first-conversation.en.md) · [Provider setup examples](docs/ops/config/05-llm-vendor-recipes.md)

<a id="settings"></a>

## Configure the workspace

| What you can adjust | Where to look |
| --- | --- |
| Agent roles, prompts, models and permissions | [Agent directory](core/web/services/agent_directory/README.md) · [Tool approvals](docs/agents/tool-authorization-entrypoints.md) |
| Model providers, usage and local model status | [Model settings](docs/ops/config/INDEX.md) · [Local monitoring](docs/ops/local-model-monitor.md) |
| Tools, skills and external services | Check tool availability, sync local skills and [connect MCP services](docs/agents/mcp-managed-agent-gateway.md). |
| Code review and diagnostics | Inspect commits and diffs in Git. Open a run in Logs to see the issue summary and raw records. |

<a id="faq"></a>

## FAQ

**Do I need a team to start?**<br>
One agent and one session are enough. Add a team when the task calls for several roles.

**Where is my data stored?**<br>
Sessions, knowledge and settings live on your machine. Cloud providers receive the requests you send to their models and may charge for them. External tools and data services can also use the network.

**Which desktop features are available?**<br>
Windows includes the desktop workspace, Launcher and floating windows. On macOS and Linux, open the local workspace in a browser.

**How do I update?**<br>
Save local changes, pull the latest code and rerun the installer for your platform. Review the [changelog](CHANGELOG.md) before updating.

## Documentation and community

[Docs](docs/README.md) · [Interactive architecture map](docs/architecture/index.html) · [Testing](tests/README.md) · [Contributing](CONTRIBUTING.md) · [Issues](https://github.com/CCDawn/Vibelution/issues) · [Security](SECURITY.md)

[MIT code license](LICENSE) · [Third-party components](THIRD_PARTY_COMPONENTS.md) · [Media credits](docs/assets/readme/README.md) · [Contributors](https://github.com/CCDawn/Vibelution/graphs/contributors)

Character names and third-party assets belong to their respective rights holders. The MIT license for the code does not grant rights to these assets.
