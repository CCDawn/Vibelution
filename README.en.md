<h1 align="center"><img src="docs/assets/readme/wordmark.svg" width="100%" alt="Vibelution"></h1>

<p align="center">
  <strong>Bring AI agents together to work on a project</strong><br>
  Assign tasks, review code and trace research findings back to their sources on your own machine.
</p>

<p align="center">
  <a href="#features">Explore</a> · <a href="#teams">Teams</a> · <a href="#research">Research demo</a> · <a href="#start"><strong>Quick start</strong></a> · <a href="docs/README.md">Docs</a> · <a href="README.md">中文</a>
</p>

**Vibelution is a local-first workspace for AI agents.** Start with one agent to read code or write documentation. As the project grows, give planning, implementation and review to different agents. Each has its own model, tool permissions and memory.

In the example below, an agent reads `TaskBoard.tsx` and documents Tab, Enter and Escape in `keyboard.md`. It leaves one question for the reviewer. When the details panel closes, does focus return to the original task? The reviewer can start with the diff on the right and check the behavior in a browser.

[![Example workspace with the review agent on the left, tool calls in the middle and a diff for keyboard.md on the right](docs/assets/readme/workbench-overview.en.png)](docs/assets/readme/workbench-overview.en.png)

<a id="features"></a>

## What can you do with Vibelution?

| Goal | Where to start |
| --- | --- |
| Ship a feature | Assign roles on the [team canvas](#teams), then inspect tool calls, changes and test results in [chat](#conversation). |
| Catch up on projects | Ask your [personal assistant](#personal-assistant) which tasks are running and which need your input. |
| Investigate a question | Organize a discussion on the [research canvas](#research) and keep findings with their sources in the [knowledge base](#knowledge). |
| Improve an agent | Compare a candidate with its baseline and read an independent [evaluation](#evolution). |
| Follow a company or sector | Collect market data, filings, reports and simulated portfolios in the [financial research workspace](#finance). |
| Continue a personal conversation | Give a [virtual companion](#companion) a character, schedule and long-term memory. |

<a id="teams"></a>
<a id="team-interface"></a>

## Teams · Split a feature across agents

Suppose you want keyboard navigation on a task board. A planner lists the interactions, two developers split the implementation and tests, and a reviewer checks the result against the requirements. Discuss shared questions in group chat or open a member’s session to ask about a specific decision.

[![Development team showing members, the team canvas and the selected member’s responsibilities and past tasks](docs/assets/readme/showcase/team.png)](docs/assets/readme/showcase/team.png)

<details>
<summary>See how the four roles work together</summary>

![A planner assigns tasks to two developers who submit changes for review](docs/assets/readme/showcase/team-flow.en.svg)

If pressing Esc closes the details panel but loses keyboard focus, the reviewer can send reproduction steps to the developer. The teammate covering tests can add a regression case. The canvas shows the roles, and the sessions keep the handoffs and discussion.

</details>

<a id="conversation"></a>

## Chat and coding · Review the work behind a reply

An agent can have several sessions. Keep requirements, implementation and debugging in separate tabs. Open tool calls, file previews, terminal output and Git diffs to check what happened.

[![Chat workspace showing agent groups, session tabs and the composer](docs/assets/readme/showcase/conversation.png)](docs/assets/readme/showcase/conversation.png)

Try giving the agent a task in two steps.

> **First** — Read the keyboard handlers for the task board. List the supported keys and the files that implement them. Leave the files unchanged.
>
> **Then** — Add the confirmed shortcuts to the user guide. List anything that still needs a browser check separately.

[Chat and workspace](web/src/routes/chat/README.md) · [Tool approvals](docs/agents/tool-authorization-entrypoints.md) · [Git settings](docs/ops/config/08-git-ui-user.md)

<a id="personal-assistant"></a>

## Personal assistant · What needs my attention?

Open the personal assistant from **Vibelution Launcher** on Windows. It has its own conversation and memory, so you can follow up on earlier requests after a project workspace restarts.

> Check my projects for tasks that are running, waiting for me or stopped unexpectedly. Link me to each session. Just report what you find for now.

- **Plan your day.** Break goals into tasks, record preferences and set reminders.
- **Follow progress.** Review task status and results in authorized projects to find the sessions that need you.
- **Delegate work.** Send tasks to agents through project tools, subject to project permissions and approvals.

[How the assistant connects to projects](docs/adr/0012-launcher-owns-personal-assistant-runtime.md) · [Project tools and permissions](core/web/services/personal_assistant_platform_api/README.md)

<a id="research"></a>

## Research · Follow a hypothesis back to the evidence

Ask different team members to find references, propose explanations and look for counterexamples. Revisit handoffs on the research canvas and follow the discussion back to the papers and experiment records behind a conclusion.

<p align="center">
  <a href="docs/assets/readme/challenge-cup-demo.mp4"><img src="docs/assets/readme/research-preview.gif" width="880" alt="Replay of a research project showing the canvas, team discussion and knowledge graph"></a>
</p>

These clips come from a recorded research workflow. The full replay also covers how the team distilled sources, formed a hypothesis and revised it after review.

[Full video · 2 min 37 sec, in Chinese](docs/assets/readme/challenge-cup-demo.mp4) · [Research canvas](docs/assets/readme/research-workflow.png) · [Team workflows](core/web/services/team_workflow/README.md)

<a id="knowledge"></a>

## Memory and knowledge · Where did this claim come from?

Private agent memories, team materials and reviewed knowledge have separate scopes. Submit a finding for review along with its sources and revision history. When a similar question comes up, check the existing evidence before starting a new search.

[![3D knowledge graph with 24 entries on computing physics and energy](docs/assets/readme/showcase/knowledge-3d.png)](docs/assets/readme/showcase/knowledge-3d.png)

Select **Dennard scaling** to see its summary, ownership, revisions and recorded source relationships. Positions in the graph help with navigation. Proximity alone does not imply causation.

[![Details and sources for the selected Dennard scaling entry](docs/assets/readme/showcase/knowledge-detail.png)](docs/assets/readme/showcase/knowledge-detail.png)

[Memory and retrieval](core/web/services/memory_rag_services.md) · [Team knowledge](core/web/services/team_knowledge/README.md)

<a id="evolution"></a>

## Agent evolution · Did the change help?

In **self-evolution**, an agent inspects a problem, proposes a change and checks it against a goal. Continuous runs require approval and stopping criteria. **Supervised evolution** keeps the baseline, candidate and independent evaluation available for review.

[![Supervised evolution with review conversations, proposed changes and stage progress](docs/assets/readme/showcase/evolution.webp)](docs/assets/readme/showcase/evolution.webp)

The scores shown here apply to this evaluation only. After comparing scores, you can still inspect the review, check whether the candidate was merged and verify which version is running.

[Evolution modes](core/web/services/evolution_services.md) · [Evaluation settings](docs/ops/config/06-agent-evolution.md)

<a id="finance"></a>

## Financial research · Keep filings, market data and decisions together

Start with a company or sector. Give analysts separate jobs tracking data, reading filings and preparing reports. When the next results arrive, reopen the previous research assumptions and compare them with the new figures.

[![Financial workspace showing research chat, market data, assets and documents](docs/assets/readme/showcase/finance.png)](docs/assets/readme/showcase/finance.png)

- **Research** covers companies and themes, analyst collaboration, a report library and research memory.
- **Market analysis** includes watchlists, screening, simulated accounts, portfolio research, backtesting and review.

Market data and filings require configured data services. Simulations and backtests are for research. The workspace does not place live brokerage orders.

[Finance workspace](web/src/routes/finance/README.md) · [Financial report service](docs/ops/config/financial-report-agent.md)

<a id="companion"></a>

## Virtual companions and desktop pets

Enable the virtual companion plugin to give an agent a character, schedule, mood and long-term memory. Pick up an unfinished topic when you return. Proactive messages depend on the plugin settings and runtime.

<table>
  <tr>
    <td>
      <a href="docs/assets/readme/showcase/companion.webp">
        <img src="docs/assets/readme/showcase/companion.webp" alt="Virtual companion with a character scene, life status and conversation" width="100%">
      </a>
    </td>
    <td width="340" valign="top">
      <img src="docs/assets/readme/desktop-pet.gif" width="320" alt="A recording of the desktop pet’s Live2D idle animation">
    </td>
  </tr>
</table>

The character scene is on the left, with a recording of the idle desktop pet on the right. [Plugin guide](core/agent_plugins/virtual_human_life/README.md) · [Media credits](docs/assets/readme/README.md)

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
