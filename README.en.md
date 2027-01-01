<p align="center">
  <picture>
    <source media="(max-width: 600px)" srcset="docs/assets/readme/dawn-mobile.svg">
    <img src="docs/assets/readme/dawn.svg" width="100%" alt="Vibelution · Local AI Workbench">
  </picture>
</p>

<p align="center">
  <strong>Build an AI team for coding and research on your own computer.</strong><br>
  Ask a question, split the work, and follow the evidence behind each decision.
</p>

<p align="center">
  <a href="LICENSE"><img src="docs/assets/readme/license.svg" alt="MIT"></a>
  <a href="#start"><img src="docs/assets/readme/python.svg" alt="Recommended Python 3.12"></a>
  <a href="#start"><img src="docs/assets/readme/node.svg" alt="Recommended Node.js 24.x"></a>
</p>

<p align="center">
  <a href="#start"><strong>Get started</strong></a> · <a href="#teams">Teams</a> · <a href="docs/README.md">Docs</a> · <a href="README.md">中文</a>
</p>

<a id="research"></a>
<p align="center">
  <a href="docs/assets/readme/showcase/canvas-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/canvas-mobile-en.png">
      <img src="docs/assets/readme/showcase/canvas-en.png" width="100%" alt="The lead assigns work to a researcher and an analyst. Both send their findings to the reviewer.">
    </picture>
  </a><br>
  Sample team · <a href="docs/assets/readme/challenge-cup-demo.mp4">Replay (2:37, Chinese)</a>
</p>

<a id="start"></a>

## Quick start

Install **Git, Python 3.12 and Node.js 24.x**, then clone the project.

```sh
git clone https://github.com/CCDawn/Vibelution.git
cd Vibelution
```

**[Windows](docs/guides/install-windows.md) · Desktop** — run in PowerShell.

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install_windows.ps1 -Start
```

**[macOS](docs/guides/install-macos.md) / [Linux](docs/guides/install-linux.md) · Browser** — open the local address printed by the script.

```sh
bash scripts/install_posix.sh --start
```

Follow the [first conversation guide](docs/guides/first-conversation.md) to configure a local model or a cloud provider and restart the workbench. In **Chat**, choose an agent, click `+` next to its sessions, and try this request.

> Read the installation guide. Find one step that could trip up a new user. Quote the original and suggest a revision. Leave the files untouched.

Sessions, knowledge and settings are stored locally. Cloud models receive your requests and may incur charges. External tools can also access the network.

<a id="features"></a>
<a id="teams"></a>
<a id="team-interface"></a>

## Why do the two studies disagree?

In the team canvas above, the research lead splits the question among three agents. Choose a model, tools and permissions for each role.

1. **Researcher** — Find the passages cited in both papers, with page numbers and sources.
2. **Analyst** — Compare datasets, experimental conditions and metrics to identify differences that could affect the result.
3. **Reviewer** — Look for counterexamples and flag claims that still need evidence.

Set up roles on the team canvas and discuss disagreements in group chat. Open an individual session to inspect tool calls and handoffs.

<details>
<summary>See a sample research round</summary>

<p align="center">
  <a href="docs/assets/readme/showcase/round-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/round-mobile-en.png">
      <img src="docs/assets/readme/showcase/round-en.png" width="100%" alt="An example round in progress, from proposals and challenge to execution, review and decision">
    </picture>
  </a>
</p>

</details>

<a id="knowledge"></a>

## Pick up the evidence next time

Save a finding with its sources and revision history. When you revisit a report on chip power, follow the graph to related entries on clock speed and transistor density, then check the sources behind each one.

<p align="center">
  <a href="docs/assets/readme/showcase/map-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/map-mobile-en.png">
      <img src="docs/assets/readme/showcase/map-en.png" width="100%" alt="Example links between chip power, clock speed and transistor density">
    </picture>
  </a>
</p>

## More ways to use Vibelution

<a id="conversation"></a>

**Review code changes.** Ask an agent to explain a change before approving it. Inspect tool output, diffs and test results together. [Tool permissions](docs/agents/tool-authorization-entrypoints.md)

<details>
<summary>View a code review · Are the two scores comparable?</summary>

<p align="center">
  <a href="docs/assets/readme/showcase/review-en.png">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/assets/readme/showcase/review-mobile-en.png">
      <img src="docs/assets/readme/showcase/review-en.png" width="100%" alt="Sample code review comparing how two scripts average scores across classes">
    </picture>
  </a>
</p>

</details>

<a id="personal-assistant"></a>

**Follow up with your personal assistant.** Open the assistant in the Windows Launcher and ask which tasks from yesterday need your approval. Return to the relevant sessions. [Project access](core/web/services/personal_assistant_platform_api/README.md)

<a id="evolution"></a>

**Review agent improvements.** Start a collaboration in chat, track it in the task center and revisit the evidence behind earlier decisions. [Execution and review](core/web/services/evolution_services.md)

<a id="finance"></a>
<a id="companion"></a>

<details>
<summary>Financial research, companions and desktop pets</summary>

- [Financial research](web/src/routes/finance/README.md) brings reports, quotes and simulated portfolios together. It requires data services and does not place live orders.
- The [companion plugin](core/agent_plugins/virtual_human_life/README.md) supports personas, schedules and long-term memory. [Desktop pet](docs/assets/readme/desktop-pet.gif)

</details>

<a id="settings"></a>
<a id="faq"></a>

## Documentation and contributions

[Docs](docs/README.md) · [Models](docs/ops/config/INDEX.md) · [MCP](docs/agents/mcp-managed-agent-gateway.md) · [Troubleshooting](docs/guides/first-conversation.md) · [Changelog](CHANGELOG.md)

[Contributing](CONTRIBUTING.md) · [Tests](tests/README.md) · [Issues](https://github.com/CCDawn/Vibelution/issues) · [Security](SECURITY.md) · [Contributors](https://github.com/CCDawn/Vibelution/graphs/contributors)

Code is licensed under [MIT](LICENSE). [Third-party components](THIRD_PARTY_COMPONENTS.md) and [media](docs/assets/readme/README.md) retain their own terms. Screenshots use sample data. The video replays a past research session.
