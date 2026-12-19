# Vibelution Development Standard

> Canonical project development standard for Vibelution.
> This document is the canonical detailed operating standard routed by root `AGENTS.md`.

This standard is written for every in-project Agent working on Vibelution. It defines how development work is scoped, diagnosed, implemented, validated, refreshed, committed, merged, remembered, and reported.

`AGENTS.md` is the local short entry contract and red-line index when present. This file is the tracked full operating standard.

## 0. Source Hierarchy

- This file, `docs/standards/development-standard.md`, is the canonical tracked detailed development standard.
- Root `AGENTS.md` is the required project Agent entrypoint, global red-line index, and standards router.
- `docs/agents/worktree-collaboration.md` is the detailed multi-Agent worktree protocol.
- `docs/agents/domain.md` defines domain vocabulary. Use it for product and architecture language.
- `docs/adr/` records major design decisions and why they exist.
- External project `memory/` is the durable cross-session projection; resolve it with `python scripts/migrate_project_storage.py inventory`. Live Agent territory/claim state is under the Git common dir. Legacy `.docs/project-memory/` is read-only migration input.

If a task worktree does not contain `AGENTS.md`, read this file directly before development. If these sources conflict, do not silently pick one. Stop, identify the conflict, and update the relevant source in the same governance round.

## 1. Project Identity

- Treat Vibelution as a local-first, self-evolving AI Agent system, not a generic web app or one-off script.
- The main project objective is stable self-improvement: runtime stability, evolution efficiency, observable evidence, rollback credibility, and UI/agent coherence.
- Use Chinese for natural-language reasoning and user-facing replies by default. Code, protocol keys, file paths, commands, and raw errors may remain in English.
- Follow evidence before theory: reproduce, observe, inspect, then infer.
- Do not treat passing validation as a new failure to diagnose.
- Once a fix, validation, commit, or transaction-close cycle is genuinely complete, stop cleanly instead of inventing a side quest.

## 2. Task Intake And Briefbound Router Gate

**Default planning (mandatory for development):** On every development, fix, planning, review, or any task that may change code/behavior/validation boundaries, **load and follow the installed `briefbound-router` before** broad repo scans, downstream skill choice, or write actions. Users do not need to invoke the skill by name. Live skill path:

- Codex default: `%USERPROFILE%\.codex\skills\briefbound-router\SKILL.md`
- Other supported clients: their installed `briefbound-router/SKILL.md`; do not substitute an untracked legacy skill.

Before claiming the conversation uses the latest skill, re-read the on-disk `SKILL.md`. Project load order: root `AGENTS.md` §3.0 → this section → `docs/guides/README.md` step **0b**.

Before choosing tools, worktree shape, validation, or reporting depth, classify the request as `FAST_PATCH`, `STANDARD_TASK`, or `HIGH_RISK`. The tier decides how much process is required; do not run the full ceremony before deciding whether it will add value.

Use Briefbound Router on all development paths. Escalate to full alignment when a request involves expected behavior, defaults, restore/memory behavior, permissions, state transitions, edge cases, completion criteria, safety gates, promotion/apply/rollback workflows, persistence, public API behavior, agent workflow, or runtime lifecycle. For `FAST_PATCH`, it may stay internal and use a silent or micro intent lock — **do not skip the skill gate entirely**.

The Router checkpoint must lock:

- behavior to deliver;
- observed symptom and suspected or confirmed root cause when the task is a fix;
- scope boundaries;
- failure and boundary paths;
- review perspectives;
- test or validation anchors;
- allowed actions;
- completion report shape.

You may skip the full Router flow for `FAST_PATCH` work: obvious typos, copy changes, docs-only updates, rule wording updates, mechanical refactors, dependency bumps, tiny internal helpers, small layout/style polish, or focused tests with no behavior ambiguity. If skipped, say why the fast path is safe when the final report would otherwise look under-evidenced. Skipping the full Router flow does **not** skip §2.2: still evaluate whether local reuse should be as-is, adapted, or replaced, still name one mature analog, and still rank what is worth borrowing.

Do not turn broad words such as `all`, `automatic`, `optimize`, `unified`, `smart`, `closed loop`, or `memory` into implementation without translating them into observable behavior first.

### 2.1 Risk-Tiered Workflow

Use the lightest tier that protects the user, the repository, and concurrent work:

| Tier | Use when | Required workflow | Validation and closeout |
| --- | --- | --- | --- |
| `FAST_PATCH` | Single-surface, reversible, low-risk work such as copy, docs, rule wording, tiny UI style/layout polish, small tests, focused read-only review, or a mechanical helper change. No data migration, API contract, deletion, permissions, runtime lifecycle, release, or shared DTO impact. | Use a task worktree and `codex/<task-slug>` branch exactly like every other write. `FAST_PATCH` only reduces planning and validation weight; it never permits direct writes or commits on `main`. Briefbound Router can be silent/micro. No planning/task-splitting/memory sync by default. Hot-file edits need active-claim review, narrow scope, scoped staging, and stronger final evidence. | Run the smallest useful check, or state why no executable check is useful. Review `git status` and the current diff. Commit the task branch, then integrate with `git merge --ff-only` when the merge gates pass. Report refresh/memory/version as `not affected` when true. |
| `STANDARD_TASK` | Normal feature or bug work, multi-file UI changes, user-visible behavior, component extraction, backend route/service changes, or changes that need focused tests to be trustworthy. | Use a task worktree by default. Run Briefbound Router in micro/align mode, claim relevant scopes in multi-session work, and complete §2.2: always evaluate local reuse; survey/rank mature schemes only when risk or an open reuse fork can change the path. | Run focused tests and any required build/typecheck for the affected surface. Make a Launcher refresh decision. Self-review the current-task diff, then merge with `git merge --ff-only` when the merge gates pass, or report an exact blocker. Waiting for the user to request review or merge is not done. Update or propose project memory when the task changes durable project state. |
| `HIGH_RISK` | Work touching data loss, archive/delete/reset, permissions, secrets, persistence, migrations, public API/DTO contracts, runtime/Launcher lifecycle, LLM/tool routing, memory/RAG, release/versioning, cross-lane coordination, remote publication, or shared hot files. | Full flow: Briefbound Router, root-cause or source-of-truth reasoning, explicit guard/claim decision, isolated worktree, plan when useful, no destructive action without explicit confirmation. Remote push/PR/publication may proceed only after the remote sync gate passes. | Add or update tests/logging evidence, run broad enough validation, handle refresh and memory explicitly, judge version impact, self-review diff, and close the claim with evidence. |

Upgrade the tier when evidence shows hidden risk. Downgrade when the remaining process would only create delay without improving correctness, safety, or handoff quality.

### 2.2 Local Reuse And Risk-Scaled Mature-Scheme Research

Before writing, always locate and evaluate the local owning surface. External mature-scheme research is required when architecture, dependencies, a complex capability, or a real reuse fork could change the implementation path; it is not a fixed tax on an already-located small fix or mechanical edit.

1. **Evaluate local reuse.** Locate the owning surface and any in-repo helper, component, protocol, or lifecycle path that could be reused. Local existence is not proof of quality, and "can be reused" is not "should be copied as-is". Decide explicitly: reuse as-is, **adapt then reuse**, replace, or leave unused. Nearby code that is wrong, stale, over-fitted, or cheaper to improve first must be adapted or replaced rather than cloned.

2. **Survey mature external schemes when risk requires it.** Check GitHub, papers, official standards/docs, or equivalent practice when the result could change architecture, dependencies, boundaries, security, concurrency, data, Agent/Prompt/runtime behavior, or a complex path. A confirmed small bug or mechanical edit may stop at local evidence.

3. **Rank and extract.** Score local and external candidates by **project fit first** (ownership, VUI, no-console runtime, SSOT, license, maintenance cost), then by the slices actually worth borrowing (mechanism, contract, test idea). Rank them. Reuse only the top-fitting parts, adapting them into the owning surface. Do not copy a whole GitHub repo or paper implementation into Vibelution product code. For a high-value public GitHub analog, clone the GitHub default-branch tip (depth 1, no history) into the project-memory GitHub library (`activePaths.memory/github-projects/`) first, then research the local clone. Do not treat web pages or API payloads as the conclusion, and do not dump clone bodies into formal KnowledgeItem / RAG.

Stop condition: when external comparison is required, the ranked choice, borrowed slice, and reuse/adapt/replace decision must be explicit before writing. Use `briefbound-feature-reuse-research` only while that decision is genuinely open.

For implementation-bearing diffs, persist the decision before `closeout`. Use `record --mode LOCAL_ONLY --decision BUILD_IN_HOUSE` for a confirmed small fix/mechanical edit: record feature, local owner/reuse decision, reason, boundary, and verification without candidates or source refs. Use `--mode EXTERNAL` (default) when external comparison was required; it still requires ranked candidates, borrowed slices, rejected alternatives, and fixed source refs. Candidate URL/path/SHA/license/readiness are registry-hydrated, never hand-entered.

The record lives in Git common-dir `vibelution-cache/reuse_research/<task-id>.json`. `closeout` snapshots schema 3 before expensive validation; `verify-manifest` validates local-only fields directly and external mode against pinned candidate commits/blobs. Missing evidence returns `reuse_research_missing`; malformed or drifted evidence returns `reuse_research_invalid`. Docs/tests/fixtures/examples remain exempt.

Root index: `AGENTS.md` §2.

## 3. Root-Cause Planning

Fixes, optimizations, refactors, and lifecycle changes must aim at the root cause, not merely hide the symptom.

Before proposing or implementing a fix, state:

- the observed symptom;
- the suspected or confirmed root cause;
- the evidence connecting symptom and cause;
- the mechanism that will prevent recurrence;
- the closure condition proving the original failure mode is structurally prevented.

If the true root cause is unknown, plan diagnosis first. Retrying, delaying, adding guards, adding fallback branches, changing wording, or adding cleanup scripts is mitigation unless it proves the failure mechanism cannot recur.

Temporary mitigation is allowed only when explicitly labeled as mitigation, with the remaining evidence needed for a permanent fix.

### 3.1 Single Source Of Truth Discipline

Every meaningful feature, state machine, setting, lifecycle status, memory record, registry entry, version value, and user-visible derived view must have exactly one declared source of truth.

Do not implement competing facts across frontend state, backend state, runtime files, config files, caches, generated views, or logs. Mirrors, caches, summaries, UI projections, and generated files are allowed only when they are explicitly derived from the canonical source, read-only for normal behavior, and refreshable from that source.

Before implementing or changing a data/state path, identify:

- canonical source of truth;
- allowed derived surfaces;
- write owner;
- read paths;
- invalidation or refresh rule;
- migration/rollback behavior if replacing an older source.

For non-trivial state, config, lifecycle, cache, registry, memory, or generated-view changes, include a compact source-of-truth table in the plan, review notes, or final report:

| Fact | Canonical source | Writer | Readers / derived surfaces | Refresh or invalidation | Old source cleanup |
| --- | --- | --- | --- | --- | --- |

If the table cannot be filled in, the design is not ready for implementation.

Dual writes, compatibility aliases, copied defaults, duplicated lifecycle status, and parallel registries are temporary migration scaffolding only. They require an explicit owner, expiry or removal trigger, validation evidence, and cleanup plan before stable merge. Permanent retirement rules are in §25. The 2026-08 closeout ledger is historical: [compat SSOT closeout plan](../archive/plans/2026-08/2026-08-16-compat-ssot-closeout-plan.md).

Validation anchor: changes must prove that writes go to the canonical source, derived views refresh from it, stale derived data cannot override it, and old sources cannot silently become active again.

### 3.2 Explicit Fallback State

Fallback, degradation, compatibility paths, projection gaps, partial data, and recovery paths must be visible as such when they affect user-visible behavior, debugging evidence, runtime status, or downstream decisions.

Do not report fallback as `success`, `completed`, `done`, or normal output unless the primary behavior truly completed and the fallback is explicitly secondary. A fallback state must expose:

- status: fallback, degraded, partial, recovered, compatibility, or unavailable;
- reason: the missing upstream data, failed operation, unsupported capability, timeout, permission issue, or projection gap;
- scope: which source, message, tool result, field, route, or runtime step was affected;
- impact: what the user can trust, what is incomplete, and what repair or validation signal remains.

Silent fallback is allowed only for cosmetic or optional enhancements that do not change facts, hide missing data, alter decisions, or mask upstream failures. Mitigation must be labeled as mitigation, not as a permanent fix.

Validation anchor: user-visible or debugging-critical fallback behavior needs tests or fixture evidence proving the status label, reason, and partial/unavailable state are exposed instead of being rendered as ordinary success.

## 4. Log-First Diagnosis

For bugs, regressions, stalls, runtime mismatches, failed commands, unexpected behavior, bad delegation, repeated tool loops, or broken convergence, start from the shared log entry:

```powershell
.\.venv\Scripts\python.exe scripts\agent_log_context.py --project "<ROOT>"
```

The workbench tool `conversation_log_inspect_tool` with no `log_path` returns the same JSON. Read `firstRead` and then stop:

- `conclusion` says whether to act. When the scene has them, it also includes the existing scene summary, repeat count, and primary reason. `summary`, `repeatCount`, and `primaryReason` hold those three values.
- `evidencePaths` lists only the files that may be opened. Use `absolutePath`. A `warning` means do not read the whole file.
- `nextStep` is the only next action.
- `doNotDo` is the stop boundary.

Resolve locations from `activePaths`. Do not look in the git checkout `logs/` directory, `log_info/`, or retired `debug_*.log` files. Do not start from `summary.json`, `timeline.jsonl`, `lifecycle.jsonl`, or a raw child log unless `nextStep` names that path.

Use an older scene only when `firstRead` or an explicit `--scene-id` says it is historical comparison.

If no suitable package exists, treat missing runtime evidence as part of the bug. Add logging at the actual error site, branch, state transition, or failure path so the next failing run is diagnosable.

Good logs should let a future Agent reconstruct:

- goal;
- delegation trigger;
- tool sequence;
- blocker sequence;
- validation outcomes;
- stop or continue reason;
- why the round converged or failed to converge.

Do not log secrets, full prompts, large diffs, full file contents, or unbounded model/tool output. Prefer stable IDs, timestamps, statuses, counts, path references, summaries, error types, and bounded context.

## 5. Logging And Test Coupling

Every new feature or user-visible behavior change requires an explicit logging decision and a matching test decision in the same round. For `FAST_PATCH` copy, docs, visual polish, and tests-only work, a compact "logging not affected" and "no new automated test needed" decision is sufficient when true.

Key modules require a stronger logging posture. When a change touches Agent orchestration, LLM routing, tool execution, memory/RAG, runtime/Launcher lifecycle, config/model governance, supervision/self-evolution, Git/worktree integration, delete/reset/archive flows, or shared API/DTO contracts, add or update bounded runtime-scene logging at the decision point unless the final report gives a concrete reason the existing logs already cover the new branch. The log must expose stable IDs, branch/status, reason, outcome, and enough timing or count evidence for a future Agent to diagnose the behavior without replaying the whole run.

Add or update runtime scene logging when a change affects:

- runtime behavior;
- state transitions;
- background work;
- agent/tool execution;
- persistence;
- reset/delete behavior;
- configuration;
- Git actions;
- supervision;
- self-evolution;
- Gym promotion;
- error handling.

New logs should normally write into the current lifecycle package under `<active-logs>/runtime_scenes/` through existing helpers.

Each new feature should add or update the smallest useful automated tests protecting the behavior and logging contract. Cover the primary success path and at least one important failure or boundary path.

If no new logging or no new tests are warranted, state that explicitly in the final report with the reason.

## 5.1 Local Agent Paper And Search Capture Discipline

Vibelution development should learn from the local Agent research corpus before inventing a new path.

Local reference roots:

- `<agent-research-root>\docs`
- `<agent-research-root>\projects`
- `<agent-research-root>\search-results`

For `STANDARD_TASK` and `HIGH_RISK` work that changes Agent behavior, LLM calls, tool routing, context/memory, runtime orchestration, planning/review loops, supervision, self-evolution, or durable workflow design, inspect the relevant local papers or projects first. At minimum, search filenames and nearby READMEs/docs under `Agent论文\docs` and `Agent论文\projects`; when a known local project is relevant, prefer adapting its proven pattern over creating a parallel mechanism.

When web search or external repository research is used for project development, persist a compact local research note under `<agent-research-root>\search-results`. The note should include date, task, query/source URLs or repository names, what was learned, reuse decision, and any license/security caveat. Do not paste full copyrighted papers, full articles, credentials, full prompts, or large external code into the note. External code remains reference material unless explicitly reviewed for license and maintenance fit.

`FAST_PATCH` work may skip local paper/project review and search capture when the change is clearly cosmetic, docs-only, tests-only, or mechanically scoped; state "local Agent corpus not affected" in the final report if that decision matters.

## 6. Worktree And Scope Discipline

The root workspace:

`<project-root>`

is the local `main` integration workspace. It is for syncing, fast-forward merging, merge-result inspection, reviewed publication, and remote sync. All validation must finish before merge. Every source, test, documentation, rule, memory, configuration, and `FAST_PATCH` write belongs in a task worktree. Direct writes and commits on `main` are forbidden; `main` must remain clean except for the transient state of an explicit merge operation.

This root path is the durable local development-main checkout and must stay checked out on branch `main`. Do not leave `<project-root>` on a task branch, unresolved merge, or long-lived dirty experiment. If root is found on a non-main branch, first preserve or migrate that branch's dirty work into `<project-root>\.worktrees\<task-slug>` or a named stash, then restore root to `main` before continuing normal development or integration. A separate `main` worktree may be used only as a short-lived recovery exception while root is blocked, and it should be retired once root has been restored.

Default task worktree path:

`<project-root>\.worktrees\<task-slug>`

The old sibling folder `<project-root-parent>\Vibelution-worktrees\` is read-only compatibility. New checkouts belong in the in-repo pool.

Default task branch:

`codex/<task-slug>`

Default branch base is the current local `main`, not `origin/main`. Use `origin/main` only when the user explicitly asks to align with GitHub.

Local task independence is deliberate: create each `codex/<task-slug>` branch from the current local `main`, perform ordinary development and conflict resolution in its task worktree, and keep root `main` for clean integration only. A change in local `main` invalidates prior closeout evidence; a `stale_main` outcome returns the task to its own worktree to merge the latest local `main`, resolve conflicts there, and rerun validation.

Typical start:

```powershell
cd <project-root>
git worktree add .worktrees/<task-slug> -b codex/<task-slug> main
```

Before editing hot files, shared scopes, or any `STANDARD_TASK` / `HIGH_RISK` work in a multi-session project, use the project memory guard to inspect active work and, when needed, reserve a narrow write scope:

```powershell
python "<codex-skill-root>\briefbound-project-memory\scripts\agent_coordination.py" "<project-root>" status --json
python "<codex-skill-root>\briefbound-project-memory\scripts\agent_coordination.py" "<project-root>" preflight --agent-id "<agent-id>" --scope "<write-scope>" --scope "<second-write-scope>" --write-kind development --json
python "<codex-skill-root>\briefbound-project-memory\scripts\agent_coordination.py" "<project-root>" claim --lane "<lane-id>" --scope "<write-scope>" --agent-id "<agent-id>" --task "<task title>" --ttl-minutes 120 --note "<scope and validation note>" --json
python "<codex-skill-root>\briefbound-project-memory\scripts\agent_coordination.py" "<project-root>" release --claim-id "<claim-id>" --status completed --reason "<validation or blocker summary>" --json
```

If a scope hits an active claim, coordinate with the owner, choose a non-overlapping slice, or make an explicit main-integration decision and record the reason. Hotspot status alone is not a stop sign, but it raises the review, validation, scoped staging, and reconciliation burden.

One Agent should bind to one active task worktree at a time. Do not reuse an old task worktree for a new goal.

The lightweight guard command vocabulary includes `status`, `preflight`, `check`, `claim`, `activate`, `release`, and `prune`. Historical registry or merge-queue records may still use states such as `ready_for_merge`, `merged_to_main`, `local_applied`, `blocked`, or `cancelled`; treat those as queue semantics, not guard subcommands.

For `STANDARD_TASK` and `HIGH_RISK`, the Agent that implements a task owns the full local development loop by default: self-review the diff, run the scoped validation, commit the task branch, decide whether the merge gate is satisfied, and either merge the task into local `main` or explicitly hand off a ready/blocked queue state with the reason. Do not treat implementation as complete merely because a worktree commit exists.

The local quality gate is evidence-producing, not lifecycle-owning. `scripts/local_quality_gate.py closeout` runs against the clean task worktree and binds the current claim, validated local `main` SHA, task HEAD SHA, selector-selected commands, and merge preflight into a manifest. Development claims in either `active` or `ready` status remain valid covering claims. A `passed` manifest does not mean merged. The gate never performs the root merge or cleanup.

## 7. Shared Hot Files

Treat these as shared hot files. They may be edited, but require active-claim review, narrow impact scope, scoped staging, stronger validation evidence, and a final reconciliation note. This section is the single authoritative enumeration of shared hot files; other documents link here instead of re-enumerating the paths, and `tests/test_hot_file_list_contract.py` freezes that structure:

- `AGENTS.md`;
- `docs/standards/development-standard.md`;
- resolved external `<active-memory>/**`;
- live Git common-dir coordination registry;
- `agent.py`;
- `core/web/app.py`;
- `core/web/services/session_service.py`;
- `core/web/services/runtime_service.py`;
- `web/src/api/types.ts`;
- `web/src/i18n/dictionary.ts`;
- `tests/test_web_app.py`.

Do not perform broad formatting, opportunistic cleanup, renaming, or splitting in hot files unless the task is specifically scoped to that work. When a hot-file edit changes behavior or governance semantics, record the validation and version-impact decision in the closeout.

### 7.1 Shared DTO And Projection Serialization

Changes touching `web/src/api/types.ts`, React Query key contracts, backend route DTOs, cross-route API projections, generated Challenge Cup flow output, or any other shared hot file must be serialized before implementation.

Before claiming, forcing, or merging such work:

- run the guard `check` for the exact hot files and related generated or projected surfaces;
- list conflicting active claim IDs, owners, scopes, and whether each conflict is same-lane, scope overlap, or both;
- use `--force` only after a reviewed main-integration decision or explicit user direction, and record the reason in the claim note;
- name the merge order, reconciliation owner, and final conflict-resolution validation.

A DTO or projection change is not complete until backend route/service tests, frontend type/build/layout or logic tests, cache/query-key impact, and generated or project-memory surfaces are reconciled. If a user-visible surface is intentionally left stale, record it as projection debt with owner, trigger, and validation gap.

## 8. Implementation Boundaries

- **Windows no-console is absolute**: any product background spawn that can flash `cmd.exe` / PowerShell / Windows Terminal / OpenConsole is out of policy; see §8.0 (merge blocker).
- Prefer project-native tools and structured APIs over broad shell commands.
- Follow reuse-first development in every development round: before adding a new service, helper, route, component, cache, tool, script, or process, search for existing project-native functionality and extend or compose it when it can satisfy the behavior; introduce a parallel path only when the existing path demonstrably cannot support the requirement, and record why in the plan, review, or final report.
- Use focused tests and small validation loops before widening scope.
- Do not repeat the same blocked tool pattern in the same round.
- Keep Windows shell behavior in mind. Avoid Unix-only habits that add noise.
- On Windows, if bare `python` resolves to the Microsoft Store `WindowsApps` shim or fails silently, use the project `.venv\Scripts\python.exe` or `py` explicitly. Command examples may be adapted to the reliable interpreter for the current machine.
- On Windows PowerShell, do not pipe here-strings directly into `python -`; use `python -c "exec('''...''')"` or create a temporary UTF-8 no-BOM `.py` file.
- When building keyword-triggered runtime guards or prompt relevance checks, avoid raw substring matching for English tokens on Windows paths; use token-aware matching.
- Chat mode user input must enter the LLM payload as `role=user` or equivalent user-message shape. Do not wrap chat user input in `SystemMessage`.
- When an LLM call fails unexpectedly, inspect the safe message-role summary first: `system`, `user`, `assistant`, `tool`.

### 8.0 Windows No-Console Absolute Red Line (always on)

**Product-owned Windows runtime must never flash or leave a visible console window during normal user operations.** This is a permanent red line, not a preference.

Applies to every path that can run without an intentional interactive terminal:

- Launcher start / stop / restart / status / tray / desktop entry / VBS / native entry
- Workbench backend and frontend lifecycle
- Runtime Manager and supervisor children
- Background Git, memory refresh, health polling, tool subprocesses
- Any agent or service path that can spawn children while the Workbench UI is open

Hard bans:

1. Do not spawn background work with a visible `cmd.exe`, `powershell.exe` console host, Windows Terminal, OpenConsole, or interactive Git editor (`vim`/`notepad` on commit messages).
2. Do not use `taskkill.exe` as the normal stale-process cleanup path from no-console services; terminate in-process with `psutil`/WinAPI.
3. Do not add new naked `subprocess.run(["git", ...])` runtime paths; use `core.infrastructure.git_process` (or successor shared helpers) so Git for Windows `cmd\git.exe` wrappers cannot surface terminals.
4. Do not rely on PATH wrappers (`.cmd`, npm script shells, bare `python`) for long-lived or polled background services.
5. Do not assume `CREATE_NO_WINDOW` on `python.exe` alone is sufficient; prefer `pythonw.exe` for no-console parents and still apply no-window flags to the full child tree.
6. Agent-run frontend tests on Windows must invoke `node web/node_modules/vitest/vitest.mjs run ...` rather than `npm test` unless the console host is intentionally open.

Required patterns:

- Use shared helpers such as `no_console_subprocess_kwargs()` / Launcher `_creation_flags()` / Runtime Manager no-console launch policy.
- Capture stdout/stderr to files or pipes; never inherit a console for product background processes.
- Resolve real executables (Git, Node, CLI shims) before spawn; if a `.cmd` shim targets a native `.exe`, run that `.exe` directly.
- Launcher control-surface freshness signatures must cover every module that can run startup, polling, developer-mode, shutdown, or lifecycle logic so a stale backend cannot keep old popup-producing code.

Diagnosis and closure:

- Terminal-popup issues during startup are Launcher/runtime lifecycle bugs until proven otherwise.
- Inspect parent/child command lines, visible window titles, `<active-runtime>/launcher/state.json`, runtime-manager events, and short-lived terminal hosts in the product-owned tree—not global IDE/Codex process noise.
- Closure requires live evidence that the user action no longer creates visible consoles, plus focused tests (source/AST locks for naked Git subprocesses, no-console helper behavior, or control-signature freshness).
- Exception: user-explicit interactive surfaces only (Workbench CLI terminal panel, operator-opened shell). Those must not auto-resume stale terminals on page restore or Launcher startup.

Any new background spawn path that can create a console is a merge blocker.

### 8.1 Developer Mode Parity

Architecture, design, workflow, storage, routing, cache, configuration, and runtime-boundary changes must explicitly evaluate developer mode impact before implementation or merge.

When a change affects any source of truth, workspace path, artifact location, cache key, model/tool routing path, lifecycle state, write policy, background task, or user-visible surface, decide whether developer mode and formal mode should share the same behavior or intentionally diverge.

The implementation plan, review notes, or final report must state one of:

- `not affected`: the changed path is unreachable from developer mode or formal mode;
- `parity preserved`: both modes use the same contract, state transition, and validation path;
- `intentional divergence`: the difference is deliberate, documented, and guarded so sandbox/developer data cannot leak into formal mode or vice versa;
- `parity follow-up required`: the current change is incomplete and must not be released as stable until the developer-mode gap is closed or explicitly accepted.

If developer mode is affected, validation should include the smallest useful evidence for both modes: focused tests, route/service assertions, cache-key checks, path-resolution checks, or a manual verification note naming the mode-specific behavior. Do not assume formal-mode correctness implies developer-mode correctness when paths, caches, state files, write scopes, tool routing, or UI data sources changed.

Structural migrations must converge on one normal path. Compatibility layers, duplicate routing paths, adapter shims, dual writers, legacy aliases, and old data/layout surfaces may exist only as temporary development scaffolding. Before stable merge or release, remove the old structure and its tests, docs, config entries, and call sites so only the new structure remains; otherwise record a bounded migration exception with owner, expiry or removal trigger, validation evidence, and rollback reason.

Structural changes must also align the related tests before the implementation result is trusted. When changing architecture, source-of-truth boundaries, projections, lifecycle ownership, routing, caches, data structures, algorithm structure, or runtime boundaries, review the relevant existing tests first or in the same round. Classify them as `keep`, `update`, `migrate/remove`, or `add`: keep tests that still protect stable product invariants; update tests whose assertions are useful but tied to the old structure; migrate or remove tests that only preserve a retired path, duplicate writer, stale projection edit surface, or old cache contract; and add tests for the new source-of-truth, projection, migration, or boundary invariant. Do not treat old tests passing as sufficient proof when those tests do not exercise the new architecture contract. If a temporary compatibility test must remain, record its owner, removal trigger, and validation reason.

### 8.2 Rust Accelerator Boundary

Python remains the primary runtime for Vibelution business logic, Agent orchestration, web APIs, tests, and evolution workflows. Rust is allowed only as a bounded accelerator layer, not as a replacement for product semantics or the main Agent runtime.

Rust may be introduced only when all of these conditions are true:

- the task is deterministic and side-effect bounded;
- the interface is stable and callable through JSON, CLI, WASM, or a narrow FFI adapter;
- a Python fallback or compatibility path exists unless a separate architecture decision explicitly removes it;
- focused parity tests compare Rust output against Python expectations or stored fixtures;
- runtime logs, benchmarks, or SQLite/file forensics show a real bottleneck;
- the expected gain is at least 3x on representative local data, or the Rust helper removes a Windows lifecycle failure mode that Python/PowerShell cannot reliably close;
- the module does not own product semantics, Agent policy, LLM routing, persistence authority, or evolution selection decisions.

Recommended Rust areas:

- runtime-scene and JSONL indexing, filtering, timeline aggregation, and slow-event summaries;
- large file and directory scanning for reset summaries, memory overview inputs, workspace snapshots, and runtime package metadata;
- Git memory maintenance helpers, including worktree snapshot pruning plans, SQLite integrity checks, compact/vacuum preflight, and large-table statistics;
- Windows process-tree and port-owner probes for Launcher and Runtime Manager diagnostics;
- high-frequency text parsing, prompt segmentation, bounded diff scanning, and log redaction when the format is stable;
- WASM computation helpers for heavy visualization layout, graph math, or particle simulation data preparation;
- security-oriented path normalization, command classification, archive/media probing, and allowlist/denylist matching helpers.

Avoid Rust for:

- Agent Turn orchestration, Tool Registry ownership, Tool Policy decisions, or permission governance;
- LLM invocation, prompt-cache policy, model routing, provider fallback, or message-shape adaptation;
- FastAPI route/service ownership, Pydantic DTOs, frontend API contracts, or React application logic;
- Self-Evolution, Supervised Evolution, Selection Policy, or any module whose product semantics are still actively changing;
- Launcher or Runtime Manager top-level lifecycle ownership unless a separate migration plan proves parity, fallback, logging, and rollback behavior.

Any Rust accelerator must report its integration path, fallback behavior, validation command, runtime refresh impact, packaging impact, and version-impact judgment before merge.

### 8.3 Structure And File Size Awareness

This subsection is **guidance for maintainability**, not a hard gate. Prefer correctness and the smallest useful change over mechanical splits. When a rule below conflicts with a safe fix, take the safe fix and note the exception in the closeout if it matters.

**Backend web services**

- Public import facades such as `session_service.py`, `team_workflow_orchestration_service.py`, `agent_directory_service.py`, and `runtime_scene_service.py` should stay thin: re-exports, shared constants/types, lifecycle serializers or wrappers, and only the glue that must live on the facade for stability or monkeypatch contracts.
- Prefer placing new hot-path or domain behavior in the matching pack under `core/web/services/session/`, `team_workflow/`, `agent_directory/`, or `runtime_scene/`, then re-export from the facade when routes or other services need a stable import path.
- Before growing a facade with a large new private helper, check the package README claim map (30-second routing table). Prefer an existing pack owner when one already claims that concern.
- Soft size awareness: when a service implementation file approaches roughly 1.5–2k lines and keeps growing, pause and consider whether a claim-scoped extract would help the next editor. Soft upper awareness around ~2.5–3k lines is a prompt to split **when it reduces risk**, not a requirement to split mid-hotfix.
- Names such as `residual`, `glue`, or `facade_helpers` mark transition zones. Prefer not to treat them as unlimited dumping grounds; when they grow hard to navigate, plan a later semantic split rather than forcing an emergency cut.

**Frontend**

- Prefer not to grow already-thick routes (for example large Chat/Coding route modules) with more product logic. Extract route-local modules, hooks, or VUI composition pieces when the change is natural for the task.
- Tailwind / VUI / shadcn-Radix ownership remains §9; structure awareness does not replace those styling rules.

**Late-bind and flexibility**

- Pack modules may late-bind to a facade via `_service()` when that preserves monkeypatch stability or avoids circular imports. That is an allowed migration and coupling pattern, not a defect by itself.
- Prefer direct imports for pure helpers when the dependency graph is already clean. Cross-domain late-bind (for example a session pack binding to agent directory) should stay rare and visible in the owning README when it is intentional.
- Lifecycle serializers and `__wrapped__` rebind patterns may remain on facades; do not “clean them away” for aesthetics during unrelated work.

**Exceptions**

- Emergency fixes, compatibility shims, and one-off glue may land on a facade or a large file when that is the smallest safe path. Prefer a short closeout note when the placement is temporary or unusual.
- Do not invent parallel god files under a new name to dodge size awareness.

Docs index: [docs/README.md](../README.md) norms map. Service claim maps: `core/web/services/session/README.md`, `team_workflow/README.md`, `agent_directory/README.md`, `runtime_scene/README.md`.

## 9. Frontend Standards

Frontend changes under `web/` should be TypeScript by default:

- new pages: `.tsx`;
- route modules: `.tsx`;
- components: `.tsx`;
- hooks and helpers: `.ts`;
- API clients and DTOs: `.ts`;
- layout tests: `.ts` or `.tsx`.

Define core domain and display data structures before wiring UI behavior. API request and response payloads consumed by the frontend must have TypeScript types. Prefer shared DTOs in `web/src/api/types.ts` when the shape is cross-route or API-level.

Avoid untyped `any`. At uncertain JSON boundaries, use `unknown` or `Record<string, unknown>`, then narrow before display, decisions, or mutation.

Existing JavaScript files may remain temporarily. Migrate only when touched for related work.

Python, CLI, harness, and evaluation execution code remain Python unless there is a separate architectural reason to change them.

Frontend TypeScript changes that affect compiled application code or API/type contracts normally require the narrowest relevant tests plus:

```powershell
npm --prefix web run build
```

For `FAST_PATCH` visual-only changes with no API, routing, build-input, or shared component contract impact, a narrower check is acceptable: a focused Vitest/layout test, TypeScript check, browser/user screenshot, or reasoned diff self-review when no runnable UI is practical. Do not call it fully validated if the chosen check cannot cover the affected behavior.

For frontend visual work, check the real UI after each meaningful visual change through the browser, screenshot, or user-provided screenshot when the layout or interaction risk is material. If browser tools are blocked, state that and use user screenshots as primary visual evidence.

Vibelution workbench surfaces should feel like dense operational consoles: compact tables, spec grids, light boundaries, grouped headings, and metadata hierarchy before decorative cards.

Detailed interaction geometry requirements, including button sizing, control choice, loading-state stability, and screenshot validation, live in section 23.10.

### 9.1 Tailwind, VUI, And shadcn/Radix Style Ownership

> **Hard product constraint (Agent red line):** root `AGENTS.md` §2 requires every product UI change under `web/` to follow VUI + shadcn/Radix ownership. This is not optional guidance.

Frontend styling is Tailwind-first. New UI, touched UI, extracted components, and visual polish under `web/` should express layout, spacing, density, color, borders, and state styling through Tailwind utility classes or Tailwind class maps. Do not introduce new CSS Modules, page-scale CSS files, ad hoc inline `style={{ ... }}`, or CSS-in-JS for ordinary product UI.

Use this ownership order:

- **VUI** (`web/src/components/vui/`) owns the stable product API (`VButton`, `VInput`, …), density/tone mapping, page recipes (`VListDetailPage` / `VSplitWorkspace` / `VSettingsFormPage` / `VDenseOpsPage`), and domain composition under `product/`;
- **shadcn-style + Radix renderers** under `web/src/components/vui/renderers/shadcn/` own interactive control implementation (focus, floating UI, accessible patterns);
- **Tailwind** owns final visual styling via `className` and typed local `*.styles.ts` class maps;
- **HeroUI is removed** (`@heroui/react` is not a dependency). Do not reintroduce it. Prefer extending the shadcn renderer behind a `V*` facade, or use a page recipe for new surfaces.
- **Workbench shells** use `WORKBENCH_LAYOUT_IDS` + `usePersistedPaneResize` / page-recipe `layoutId`; do not invent new ad-hoc width/height localStorage keys (see `workbenchLayoutGate.test.ts`).

Canonical notes: `web/src/components/vui/README.md`.

**Required agent workflow for any UI-facing `web/` change:**

1. Read root `AGENTS.md` §2 frontend red line and this section before writing UI code.
2. Prefer an existing page recipe or VUI composition; do not hand-roll a competing shell or second design system.
3. Routes and product pages must import from `components/vui` (or `components/vui/product/…`) only. They must not import `components/vui/renderers/*`, `@heroui/react`, or a parallel `components/ui` shadcn tree.
4. Before claiming done, run at least:
   - `node web/node_modules/vitest/vitest.mjs run src/components/vui/vuiShadcnRouteContract.test.ts`
   - the narrowest related route/layout/VUI contract tests for the touched surface
   - `npm --prefix web run build` when layout/import surface risk is non-trivial

Machine gate (must stay green): `web/src/components/vui/vuiShadcnRouteContract.test.ts`.

Before adding a new visible control or interaction primitive, check `web/src/components/vui/` and existing route/component patterns. Prefer **page recipes** and compose existing VUI wrappers. **Do not invent a new `V*` primitive** unless at least two call sites already need it.

Routes and product pages must import from `components/vui` (or `components/vui/product/…`) only. They must not import `components/vui/renderers/*` directly.

Map product states such as Agent health, runtime status, memory scope, claim state, tool policy, and validation status into project-owned tone or intent values before styling. Do not let raw library enums become business state.

When adding floating/focus-heavy controls (tooltip, dialog, menu, select), prefer Radix primitives wrapped as `V*` APIs. Keep package and lockfile changes reviewable; do not bootstrap a second design system via remote installers in the main checkout.

Style maps should be local, typed, and narrow:

- prefer dedicated component `*.styles.ts` maps or route-local style maps over importing a parent route's `styles`;
- type style maps with `as const` or explicit unions instead of broad `Record<string, string>`;
- avoid uncontrolled dynamic `styles[key]`; use typed tone maps or fallback helpers;
- child components must not import parent `Route.styles` or receive parent-owned internal class names for their own visual structure.

Allowed exceptions are limited to global base/reset CSS, Tailwind theme or token definitions, third-party library integration shims, complex markdown/prose rendering, canvas/SVG/chart rendering, and bounded keyframe animations. Each exception should be narrow, named, and justified in the plan, code comment, review note, or final report.

Legacy CSS and non-Tailwind styling may remain until touched. When touching legacy UI, do not expand the old styling surface. Either migrate the touched slice to Tailwind/VUI or record why migration is deferred and what validation protects the mixed state.

Frontend visual verification should cover the affected states and viewports in proportion to the tier. For `FAST_PATCH`, inspect only the states plausibly affected. For `STANDARD_TASK` and `HIGH_RISK` VUI/renderer changes, check normal, hover/focus, disabled, loading, error, empty, and longest realistic Chinese/English label states when relevant.

## 10. Bun Usage

Bun may be used only as an auxiliary local frontend runner under `web/`.

Preferred commands from `<project-root>\web`:

```powershell
bun run bun:dev
bun run bun:test
bun run bun:build
```

Bun is not the canonical package manager or release build path. Do not replace `npm`, `package-lock.json`, or Launcher npm-based build/restart flow unless a separate migration plan is approved and validated.

Do not add or commit `bun.lock`, `bun.lockb`, or Bun-generated install artifacts unless the task is specifically to migrate dependency management.

When reporting Bun validation, distinguish Bun runtime failures from TypeScript, Vitest, or Vite failures that also reproduce through npm.

## 11. Test Strategy

开发阶段的前端验收统一在服务器 msa2 执行，包括实际页面加载、交互操作、视觉和截图对照、Playwright/CDP 及浏览器 E2E（来源：用户 2026-12-09 明确要求）。验收记录注明执行机器、目标版本/实例、结果与证据路径；笔记本用于需求编辑、资料审阅和查看验收报告。服务器缺少所需环境，或某项前端行为依赖 Windows 桌面时，明确保留未验项与原因，不自行改到笔记本完成验收；改变验收地点须有用户后续明确指令。构建、类型检查、接口和测试通过仍不能替代实际页面验收。

Choose the lowest test layer that proves behavior:

- unit tests for isolated parsing, formatting, policy, state decisions, and helper logic;
- integration tests for persistence, CLI flows, filesystem behavior, multi-module cooperation, and agent workflows;
- end-to-end tests for browser/terminal flows or behavior visible only through the whole product chain;
- manual validation for visual or exploratory behavior that is not yet practical to automate.

Use existing test guidance in `tests/README.md`.

Passed validation is reusable only while task HEAD, command, and every relevant source/test/config/dependency input remain unchanged. During implementation, run the narrowest feedback test needed for the current change; do not repeatedly execute the full selector plan. The final selector plan runs once through managed closeout. A failed test may be rerun after its affected inputs change; a changed HEAD or local `main` baseline invalidates the corresponding closeout evidence.

Common commands:

```powershell
# 先根据当前改动选择 focused 验证；完整入口与更多示例见 tests/README.md。
& '.\.venv\Scripts\python.exe' tests/select_tests.py --from-git main
& '.\.venv\Scripts\python.exe' tests/select_tests.py --from-git main --commands-only

# 运行特定模块测试，或按关键字缩小范围。
& '.\.venv\Scripts\python.exe' -m pytest tests/test_<module>.py -q
& '.\.venv\Scripts\python.exe' -m pytest tests/test_<module>.py -q -k "<keyword>"

# 需要扩大到完整 Python not-serial 回归时，显式收集全部失败。
& '.\.venv\Scripts\python.exe' -m pytest tests/ -n 4 --dist loadfile -m "not serial" -q --maxfail=0
& '.\.venv\Scripts\python.exe' tests/test_runner.py --hybrid --workers 4
& '.\.venv\Scripts\python.exe' tests/simulate_lifecycle.py
```

After adding or modifying tools, run prompt debugger coverage:

```powershell
python tests/prompt_debugger.py --tool <tool_name>
python tests/prompt_debugger.py --suite
```

When validation is blocked by unrelated failures, report the exact command, the failure boundary, and why it is outside the current scope. Do not call a round fully validated if its relevant tests did not run.

## 12. Launcher-Gated Runtime Refresh

Local development and verification use existing APIs first, then Playwright/CDP, and desktop UI only when necessary. Local Electron launches expose a loopback-only dynamic debugging endpoint without opening DevTools; distributed packaged launches default off. Discover the verified endpoint with `scripts/desktop_debug.py`, identify the Launcher/main/branch target using the existing shell summary, and rediscover after a full shell restart. Never steal focus for operations supported in the background or bypass active-work guards. See [Desktop debugging](../guides/desktop-debugging.md) for launch scope, examples, reconnect behavior, and runtime acceptance.

Runtime refresh must go through Launcher by default.

Any Agent changing running UI code, backend code, launcher lifecycle code, runtime-manager behavior, web API contracts, or frontend build inputs must treat Launcher refresh as part of the definition of done unless the user explicitly says to skip it.

Before any Launcher restart, check whether Vibelution has active work using Launcher status or lifecycle evidence when available.

An explicit operator restart (UI button, tray, CLI, or a clear user instruction) has priority over active work. Show a concise interruption notice, keep restart actionable, then use Electron's serialized lifecycle path to stop task owners and persist their partial state before retiring and restarting the backend. The user's restart action is the authorization; do not require an additional confirmation phrase or convert it to a deferred restart merely because work is active.

Automatic updates and Agent-driven refresh without user restart authorization still defer until idle. Keep operator versus forwarded provenance explicit; do not silently grant interruption permission to automatic commands. The assistant host owns deterministic runtime code drift maintenance for main-line projects and requests its restart through the existing `project_lifecycle` channel; those assistant-originated deferred restarts carry wait-for-idle semantics and must never interrupt active work. Ordinary shutdown and force-stop retain their separate contracts.

One narrow exception is itself a formal path: a genuine operator-initiated lifecycle command (never forwarded, assistant, automatic, or deferred-restart fulfilment) whose registered backend state cannot be confirmed during the stop phase (health unverified or graceful shutdown received no HTTP status) or whose execution deadline expires while health does not answer, may retire exactly that registered pid through the existing verified retirement channel (identity match plus process-tree terminator / injected `killPid`; never port- or name-based, never unregistered occupants, never when the backend returned any HTTP status including 409) and then continue or settle with recorded evidence. Anything else — ad hoc process killing, `taskkill.exe`, raw port cleanup, unregistered or foreign pids — remains forbidden.

Chat turns use the existing stop/cascade and interrupted journal snapshot owner. Other task owners settle with their existing stopped/cancelled status; no task is marked completed or promised automatic resumption. A cleanup/persistence or startup failure is a technical failure that must be reported, rather than a policy refusal or a successful restart. Record task identifiers and cleanup/restart results in bounded runtime evidence. Do not use ad hoc process killing, `taskkill.exe`, raw port cleanup, or direct `uvicorn`/`npm` restarts as the normal path.

Preferred refresh paths:

- `trigger_self_restart_tool` with the current `sessionId` for Agent-driven code refresh;
- Launcher UI `重启` / `Restart`;
- Windows adapter:

```powershell
powershell -ExecutionPolicy Bypass -File "<project-root>\scripts\vibelution_launcher.ps1" -Action restart
```

- macOS/Linux headless adapter:

```bash
python scripts/vibelution_launcher.py --action restart --no-browser
```

The Launcher control plane and managed Workbench are separate. `-Action launcher` opens only the Launcher control surface. Workbench defaults to port `8000`, but the live listen port is whatever `scripts/vibelution_desktop_entry.py --action resolve-workbench` returns when run from the Launcher checkout (`VIBELUTION_PORT` / `AGENT_WORKBENCH_BACKEND_PORT` → `.runtime/launcher/ports.json` → `[workbench].backend_port`). A closed `:8000` does not mean Workbench is down. Do not resolve the URL from a task worktree; that copy has no live `ports.json` and will fall back to `8000`.

Stopping Workbench must preserve Launcher control unless the user explicitly asks to shut down Launcher itself.

Do not use ad hoc `uvicorn`, `scripts/web_workbench.py`, `npm run dev`, direct browser relaunch, or manual process killing as the normal way to apply code updates. These are allowed only for focused diagnostics, one-off test isolation, or Launcher debugging.

Docs-only, tests-only, memory-only, and rule-only changes may skip Launcher refresh. State why.

Terminal popup issues during startup are Launcher/runtime lifecycle bugs until proven otherwise. Diagnosis must cover the desktop entry, VBS/PowerShell adapter, Python launcher and child interpreter, Node/npm/cmd wrappers, Git polling endpoints, Runtime Manager commands, and stale external processes. Closure requires live evidence that the original user action no longer creates visible `cmd.exe`, `WindowsTerminal.exe`, `OpenConsole.exe`, or interactive Git editor windows, plus focused tests for the no-console helper or launch policy that was changed.

## 13. Git Submission

Before staging or committing, inspect:

```powershell
git status --short --branch
```

Never use `git add .`. Stage only files belonging to the current task.

Every commit uses the tracked pre-commit hook and `scripts/local_quality_gate.py commit`. This light gate reads Git-index staged content for `git diff --cached --check` and Python fatal Ruff, and rejects staged/unstaged overlap on gate-definition paths. Gate behavior tests run once in final closeout rather than again at commit. `scripts/git_hook_install.py` installs a versioned reference guard in Git common-dir and delegates other hooks to the invoking checkout. Managed closeout refreshes it before integration. If the path, content or version is wrong, `scripts/doctor.ps1` reports the read-only repair hint `python scripts/git_hook_install.py`; the doctor must not silently write Git configuration.

Run Git commands non-interactively in automation and agent workflows. Do not start `git commit`, `git merge --continue`, or similar commands in a way that can open an editor unless the user explicitly asked for interactive Git. Supply a message, use `--no-edit` when appropriate, or set a bounded non-interactive editor for scripted flows.

Do not revert unrelated user or Agent changes. If unrelated changes exist in files you must touch, read carefully and work with them instead of overwriting.

Treat `%USERPROFILE%\Documents\Vibelution\config\config.toml` as the operator config source of truth. Root `config.toml` / `config.example.toml` are deprecated and must not be used as migration input, template input, or active runtime config surface during integration.

Do not commit:

- local configuration with secrets;
- runtime artifacts;
- tool state;
- temporary files;
- generated lockfiles not in task scope.

Commit messages should be concise, scoped, and behavior-oriented. Prefer prefixes such as:

- `fix: ...`;
- `feat: ...`;
- `refactor: ...`;
- `test: ...`;
- `docs: ...`;
- `chore: ...`.

After implementation and validation in a task worktree, the owning Agent should self-review and close the local loop. This is the default expectation for every development session: do not hand off routine PR review, scoped validation, local commit, or local `main` merge merely because a separate main integration session exists, and do not wait for the user to request review or merge. A task Agent should first try to finish its own local review-and-merge cycle when the merge gates below pass.

`FAST_PATCH` work must also be committed in its task worktree. It may use compact diff review and scoped validation, but it still enters local `main` only through a reviewed `git merge --ff-only` when all merge gates pass:

- the claim belongs to the current Agent/session and covers the changed files;
- the task branch is committed and contains only current-task changes;
- managed closeout produced one passed `local_quality_gate.py closeout` manifest, or reused an explicitly supplied `--manifest`; `verify-manifest` still confirms branch/worktree/HEAD/changed files, an active covering claim, clean state, checks/commands, and that the recorded local `main` SHA is still current and an ancestor of task HEAD;
- selector-selected validation and merge preflight passed;
- root local `main` is clean and has not moved since the manifest was created;
- the task branch can enter local `main` with `git merge --ff-only <task-branch>`;
- no active claim or hotspot conflict blocks the scope;
- the user did not ask to stop before merge, keep work isolated, or hand off only;
- any post-merge remote sync uses the remote sync gate in section 14.

When the gates pass, invoke `scripts/task_closeout.py` from root local `main` (never with the task worktree as process cwd). It validates once, waits only a bounded interval for `integration/main`, then re-verifies and fast-forwards. If the claim remains busy, the result returns `manifest_path` plus `next_action=retry_with_manifest`; retry with that manifest and do not rerun selector tests. `--reserve-integration` is allowed only after `stale_main`, after syncing latest `main`, and with the one-use `--stale-retry-token` returned by that failed attempt. A successful merge starts cleanup immediately. `merged_cleanup_pending` means merge already succeeded; never validate or merge again. For project-managed worktrees, use `--cleanup-only --branch <task-branch>` from `main`. For externally managed worktrees, integrate with `--retain-worktree`, then return this chat to the durable root and use the owning manager's recoverable archive; do not run project `--cleanup-only` against them. Follow [Safe Cleanup Recovery](../agents/worktree-collaboration.md#safe-cleanup-recovery) for automatic task-only cwd return, holder release, backup preservation and actual disk/Git acceptance. Cleanup does not wait for post-merge validation.

Direct development on `main` is a policy violation even when the change is small or reversible. If `main` becomes dirty outside an active merge, stop and identify the owner; do not continue editing, commit directly, or bypass the pre-commit guard. Move the change into a task worktree, then return to `main` only for the serialized fast-forward merge.

When any gate fails, do not force the merge. `stale_main` and routine small conflicts inside the owning Agent's claimed scope return to the task worktree: merge the latest local `main` there, resolve conflicts, commit, and rerun `closeout`. Wait for a main integration session only for large conflicts, cross-lane conflicts, shared DTO/projection conflicts, hot-file conflicts with active claims, release/version conflicts, unclear semantic conflicts, or user-designated integration work. Close the lightweight guard claim as blocked, or create a separate ready/blocked queue handoff in the project memory lane if integration must happen later:

```powershell
python "<codex-skill-root>\briefbound-project-memory\scripts\agent_coordination.py" "<project-root>" release --claim-id "<claim-id>" --status blocked --reason "<failed merge gate, validation, or conflict summary>" --json
```

Self-merge may be followed by push, PR creation, `workflow_dispatch`, or publication when the remote sync gate passes, but remote push is not part of the default local closeout. Remote branch deletion, force/overwrite, and treating `origin/main` as authority to reset local `main` remain destructive choices and require explicit confirmation.

## 14. Remote GitHub Sync

Local `main` is the default integration fact source. GitHub `origin/main` is a remote backup/publication target, not authority for resetting local `main` unless the reset is intentionally reviewed.

Read-only inspection is always allowed when useful:

```powershell
git fetch origin
```

Remote push, PR creation, and publication are allowed when the remote sync gate passes:

- worktree status is clean or all dirty files are known current-task changes;
- the commit range to publish has been reviewed;
- relevant validation evidence is fresh, or the validation blocker is explicit;
- target remote and branch are confirmed from local config or the user request;
- version impact is judged;
- no force/overwrite, branch deletion, or reset-to-remote risk is present;
- the final report names the target and evidence.

Remote branch deletion, force push, overwrite, or resetting local `main` from `origin/main` are destructive remote/history operations. Require explicit confirmation for that destructive action, even when normal publication is otherwise allowed.

When GitHub HTTPS 443 is unreachable, prefer checking SSH 22:

```powershell
Test-NetConnection github.com -Port 22
git remote -v
git config --show-origin --get-regexp "^(core\.sshCommand|remote\.origin\.)"
```

Known local history: `%USERPROFILE%\.ssh\id_ed25519` can authenticate to `git@github.com:CCDawn/Vibelution.git` but is read-only as a deploy key. Do not repeatedly push with that identity.

When the remote sync gate passes and GitHub write access is needed, use the write key:

```powershell
$env:GIT_SSH_COMMAND='ssh -i %USERPROFILE%\.ssh\vibelution_write_ed25519 -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new'
git push origin main
```

Use `--force-with-lease` only when the user explicitly confirms remote overwrite and the local baseline is correct.

## 15. Version Discipline

The platform version is a local evolution cadence, not a distributable release identity. The append-only platform-version ledger outside the checkout (`%LOCALAPPDATA%\Vibelution\projects\<workspace-hash>\platform-version\ledger.jsonl`, resolved by `core/platform_version/ledger.py`) is the single version authority. `VERSION`, `web/package.json`, `web/package-lock.json` and the released blocks of `CHANGELOG.md` are projections of that ledger; `core/version.py` reads `VERSION` (cached at import, so a new version needs a restart to serve).

Cadence (ratified): every merged, declared user-visible change settles exactly one small version (patch); five settle into one middle version (minor); ten middle versions collapse into one major version. Tests, docs-only edits, pure refactors and `scripts/` hygiene never settle, because they leave no `## Unreleased` line for the settler. The in-product settler (`core/platform_version/settler.py`) only appends to the ledger — it never commits, never rewrites `VERSION` and never touches `CHANGELOG.md`.

Projection sync is automated; nobody edits version files by hand:

- `scripts/sync_platform_version_projections.py` settles any pending declaration through the same dedup rules as the settler (head SHA plus changelog digest, so a settlement the running product already recorded is never counted twice), rewrites the three projection files when the ledger tail differs, archives the consumed `## Unreleased` entries verbatim under `## <version> - <date>`, and commits everything as one atomic `release: record product version X.Y.Z` commit. Re-running it is a no-op, and the sync commit itself cannot re-settle (empty Unreleased plus digest dedup). `--dry-run` prints the plan without writing.
- `scripts/task_closeout.py` runs the sync on `main` after every successful ff-only merge, while the integration lease is still live; the sync commit moves `main` through the claim-bound main-update permit path. This closes the projection gap at every merge, which is what keeps the drift gate (uncommitted `VERSION` counts as backend source drift) from ever firing on version churn.
- On a cadence boundary (the tail crosses a minor or major edge), the closeout creates the annotated `vX.Y.0` tag at the sync commit, creates the GitHub release with the crossed range's CHANGELOG text as notes, then pushes `origin main` including the tag. Without a boundary it only pushes `main`.
- Push policy: always a plain fast-forward, never forced. Sync, tag, release or push failures never invalidate the merge: closeout reports `merged_publish_pending` (exit code 3, with `versionSync` and `push` payloads) while the merge stays authoritative. Escapes: `--no-push` runs the local sync commit only (offline); `--no-publish` skips the whole chain; `--cleanup-only --publish` finishes publish debt after a failed publish. This standing automation authorizes only the version-sync push above; every other push, PR or release still needs explicit user authorization.
- CI keeps the repo-internal projections equal (`version-consistency` job: `VERSION == web/package.json == web/package-lock.json`). CI has no ledger, so the closeout-side `version_projection_behind_ledger` finding is informational only — a settled version may legitimately run ahead of the files until the next sync projects it.

Version-impact judgment: Agents no longer choose version numbers. A product-facing commit must declare one `## Unreleased` line (own file `.changelog/<branch>.md`, folded by `scripts/changelog_rollup.py`); the cadence settles it. Task handoff still reports whether the change is user-visible, but there is no hand-picked bump level and no release-steward edit of version files except in a declared emergency, which then goes through a sync-style atomic commit of all three projection files.

Restart semantics: a `release: record product version …` sync commit advances `VERSION`, so a running backend keeps serving the old version (and reports drift-relative staleness) until restarted through the normal Launcher path (`restart` / top-bar, which stops tasks and saves state first). The version-ledger automation does not schedule restarts; the operator restarts at their own cadence, or reserves a restart for the next active-work window. Separately, the personal-assistant host owns deterministic runtime drift maintenance for main-line projects: with `full_access` management consent and an open operator tier it requests a non-interrupting restart when it observes a lagging backend, which waits for idle and is bounded per drift tuple.

Task handoff must include version bump recommendation, capability domain, user-visible impact, compatibility impact, validation evidence, and whether it should be grouped with pending changes.

## 16. Mainline Integration

Task-owning Agents should self-review and self-merge by default when the merge gates in section 13 pass. Waiting for the user to request review or merge is not done. The mandatory local sequence is: branch from current local `main`; perform every write and commit in the task worktree; complete review, narrow feedback validation, staged-path light gates and branch implementation acceptance evidence; call managed closeout once so it creates or explicitly reuses the claim-bound manifest outside the global integration claim; acquire `integration/main` only for final re-verification and `git merge --ff-only`; then immediately release and remove only the current task's resources. A mainline integration session is a fallback and serialization owner, not a direct-development workspace. It is still responsible for queued, cross-lane, large-conflict, release-sensitive, or user-designated integration work:

- keeping local `main` clean before each merge;
- reviewing claim status and write scopes;
- merging only `ready_for_merge` claims when the owning Agent cannot safely self-merge;
- merging one task at a time;
- confirming each fast-forward merge succeeded and the target contains the task tip, without treating that inspection as product validation;
- handling conflicts or returning them to the owning worktree;
- closing lightweight guard claims with `release`;
- cleaning successfully merged worktrees;
- serializing project-memory updates;
- pushing or creating PRs only after the remote sync gate passes, and keeping destructive remote/history operations behind explicit confirmation.

If a branch cannot merge cleanly, leave it in its own worktree and mark it blocked with the conflicting files and next action.

The quality gate does not merge, release claims, or delete resources. Cleanup is immediate after a successful local merge, task-owned, and bounded (`只清理本任务`): remove only provably task-owned disposable files/directories, debug output, scratch artifacts, and background processes/listeners; release only the current task claim; remove only its junction if one was created; remove only its clean worktree; then delete only its merged task branch and safely prune stale worktree metadata. Never delay this sequence for post-merge validation. Never delete or reuse another unfinished task's branch, worktree, junction, claim, process, or content. As each task closes itself, the worktree inventory naturally converges to the durable root `main` only; do not achieve that appearance by deleting unfinished work.

Cleanup uses exact paths and proven ownership, never broad scans, `git clean -fdx`, force deletion, or guesses. If cleanup cannot finish safely, report `cleanup pending` with the exact residue and reason; retain unclear, dirty, conflicted, unmerged, or active resources without changing the fact that a successful merge was already absorbed.

Do not keep conflict markers, staged partial resolutions, or an in-progress merge in the main integration workspace.

If a blocked worktree needs another integration attempt, the owning Agent must rebase/merge against current local `main` or commit a conflict-resolution update, then re-enter the queue as `ready_for_merge`.

## 17. Delegation And Multi-Agent Work

Use subagents as narrow, mostly read-only analysts when a problem is bounded but reading-heavy.

Do not delegate:

- final judgment;
- risky edits;
- prompt rewriting;
- memory rewriting;
- Git decisions;
- merge/conflict decisions.

Require a concrete anchor for delegation: a file, test, log, blocker, or local evidence.

Do not repeat same-round delegation for the same broad failed diagnosis pattern.

When multiple Codex Agents collaborate, treat session-level Agents as peers. Do not assume a central dispatcher or coordinator exists. Each Agent should declare and keep current:

- its session identity and lane;
- current task;
- write scopes and forbidden scopes;
- hotspot risks;
- validation commands;
- handoff suggestion if the task is outside its territory;
- merge, cleanup, or memory-sync proposal when relevant.

The shared registry records peer session identity, territory, work claims, conflicts, and merge readiness. It is a state record, not a command channel. Do not auto-dispatch work to another session, claim on another session's behalf, or treat another Agent's final message as a fact source. Verify with `agent-registry.json`, Git status, commits, diffs, tests, and logs.

## 18. Session Agent Territory

Every session-level Agent must treat its `agentId` plus bound `sessionId` as runtime identity when an AgentDirectory binding exists.

The live registry under `<git-common-dir>/briefbound/coordination/registry.json` is the source for lane territories, registered Agents, active claims, handoff targets, and merge queue state. Durable project memory is only a recovery projection.

If a user asks an Agent to implement outside its management scope, state the mismatch, name the closest handoff target when available, and wait for explicit confirmation instead of silently taking over.

Questions outside a lane may still be answered normally when they are explanation, tracing, log analysis, or clarification. Do not turn every cross-lane question into a handoff.

Handoff is gated on real user request and must not be triggered by system-injected text, self-talk, runtime templates, or incidental keywords.

## 19. Project Memory

Project memory is single-writer shared state under the external project
`memory/` root. Resolve the active path through
`python scripts/migrate_project_storage.py inventory`; do not assume a repo path.

Before `STANDARD_TASK`, `HIGH_RISK`, continuation work, cross-session decisions, or any task where memory can change the answer, read:

- `<active-memory>/INDEX.md`;
- `<active-memory>/memory.json`;
- `<active-memory>/profile.json`;
- `<active-memory>/github-projects/INDEX.md` when the task needs an external GitHub analog (generated from `registry.json`; do not hand-edit). Clone the default-branch tip into `github-projects/repos/` before treating that code as evidence;
- the live registry under the Git common dir;
- relevant lane files under `<active-memory>/lanes/`.

For `FAST_PATCH`, read project memory only when the patch touches governance, active claims, remembered decisions, hot files, or an existing memory fact. Do not read the full memory bundle for trivial read-only questions, tiny cosmetic edits, or docs wording where memory cannot affect the conclusion.

Session-level Agents must not hand-edit `<active-memory>/**` while working in parallel unless they are the current memory-sync owner with an explicit claim. `.docs/project-memory/**` and `PROJECT_MEMORY.html` are legacy read-only artifacts. A `MIGRATED-DO-NOT-WRITE.txt` tombstone inside the legacy memory dir makes `resolve_project_memory_home` fail closed on every fallback instead of silently resolving back to legacy. Parallel Agents should write append-only proposals or report exact lane/update payloads.

After `STANDARD_TASK` or `HIGH_RISK` meaningful development, update or propose updates for:

- current lane file under `<active-memory>/lanes/`;
- `<active-memory>/memory.json` for shared metadata/global recent updates;
- live registry for Agent/claim changes;
- `<active-memory>/INDEX.md` and `overview.html`.

Preferred sync commands:

```powershell
python scripts/migrate_project_storage.py inventory --project "<project-root>"
# Use only project-memory tooling that accepts the resolved external memory root.
```

Do not finish `STANDARD_TASK` or `HIGH_RISK` work with stale project memory or a stale active claim unless the user explicitly says to skip it. `FAST_PATCH` may report "project memory not affected" when it changes no durable project state, lane status, blocker, decision, or follow-up. If memory sync cannot be done safely in the task worktree, report the exact proposal for the main integration/memory-sync owner.

### 19.1 Spec And Plan Lifecycle

Historical specs/plans live under `docs/archive/` (including former `docs/superpowers/` and `docs/plans/`). They are **not** current governance.

When a task needs a new written plan or design:

1. Prefer a short note in the task claim / external project-memory lane, or a single dated file that will be archived on close.
2. Begin with compact status metadata: `Status`, `Owner`, `Claim`/branch/worktree, `Scope`, `Supersedes`, `Implementation link`, `Validation`, `Close condition`.
3. Use status vocabulary: `draft`, `user-approved`, `active-plan`, `in-progress`, `implemented`, `superseded`, `blocked`, or `historical`.
4. On close: set status to `implemented` / `superseded` / `historical` and **move the file into `docs/archive/`** (or delete only if the user explicitly wants no history).
5. Durable rules extracted from a plan belong in `docs/standards/`, ADR, or the owning module README — not left only in the plan.

Do not treat archive paths as live instruction sets. Do not reintroduce a long-lived `docs/plans/` or `docs/superpowers/` tree for day-to-day authority.

## 21. Final Reports

Final reports should be net-new first. Do not repeat stable background facts unless they block the current task, changed during the round, or the user asks.

For feature or behavior changes, compactly cover:

- what changed;
- logging added or deliberately not added;
- tests/checks run;
- recommended next step.

For task worktree handoff, include:

- claimId;
- branch;
- worktree path;
- commit SHA;
- changed files;
- validation commands and results;
- Launcher refresh need/result;
- project memory update status or proposal;
- version impact recommendation.

If a task is not ready to commit, merge, refresh, or close, say so clearly.

Do not over-repeat root `config.toml` / `config.example.toml` cleanup state unless staging, validation, or config diagnosis depends on it. Prefer reporting the resolved external config path instead.

## 22. Development Round Done Criteria

Every tier must satisfy the user-goal acceptance contract in [section 22.1](#221-user-goal-acceptance-before-completion) before reporting the overall task as fixed or complete. A passed technical checklist does not substitute for that contract.

A development round is not done until its tier-specific checklist is satisfied:

`FAST_PATCH`:

- behavior and scope are clear;
- relevant logs/evidence were inspected when the request is a bug, runtime issue, or failed command;
- implementation stayed within the narrow scope;
- logging, testing, Launcher refresh, project memory, and version impact are either handled or explicitly `not affected`;
- relevant lightweight checks ran, or the final report explains why no executable check is useful;
- Git status and the current-task diff were reviewed;
- the owning Agent actively self-reviewed the current-task diff and either merged into local `main` with `git merge --ff-only` or reported an exact merge blocker; waiting for the user to request review or merge is not done;
- any guard claim created for a hot file was released;
- if the task was merged, its task-owned temporary content, background processes/listeners, claim, junction, clean worktree, and merged local branch were cleaned immediately, or exact `cleanup pending` residue was reported;
- final report states remaining risk and next action.

`STANDARD_TASK` and `HIGH_RISK`:

- behavior and scope are clear;
- relevant logs or evidence were inspected for bugs/runtime issues;
- relevant local Agent papers/projects were consulted, or the final report explains why the local Agent corpus was not applicable;
- any web search or external repository research used during development was captured under `<agent-research-root>\search-results`;
- implementation stayed within claimed scope;
- logging decision is explicit;
- test decision is explicit;
- architecture and test alignment decision is explicit for structural changes;
- relevant tests/checks ran or blockers are reported;
- Launcher refresh decision is explicit;
- Git status was reviewed;
- current-task diff was self-reviewed;
- changes are committed or explicitly marked not ready;
- merge gates were evaluated, and the owning Agent either merged into local `main` with `git merge --ff-only` or reported an exact merge blocker; waiting for the user to request review or merge is not done;
- lightweight guard claim was released as `completed`, `blocked`, or `released`, or the handoff queue state is explicitly recorded as `ready_for_merge`, `merged_to_main`, `local_applied`, `blocked`, or `cancelled`;
- if the task was merged, cleanup ran immediately without waiting for post-merge validation and the final report records removed resources or exact `cleanup pending` residue;
- project memory was updated, explicitly not affected, or an exact update proposal was handed off;
- version impact was judged;
- final report states remaining risk and next action.

Docs-only/rule-only rounds may skip Launcher refresh and version bump when no runtime behavior or release package changes.

### 22.1 User-Goal Acceptance Before Completion

The task owner must close the user's original goal, not merely the implementation step that was easiest to verify. This contract governs completion claims; Git integration and cleanup receipts remain evidence of integration and cleanup only.

1. **Map the goal to evidence before writing.** Identify each requested outcome, its actual acceptance surface and target identity (repository/branch, URL, instance/build, device or artifact as applicable), an observable success condition, and the evidence needed. Recheck this mapping before the final report so a narrower API or code-level objective cannot silently replace the user's goal.
2. **Verify the actual page when the goal involves a page.** Load the correct current page and exercise the relevant user path; verify the expected result and the disappearance of the reported defect. Check all affected views and the applicable filter/time range. Retain bounded evidence such as a screenshot or rendered DOM result with target/version and observation time. An API response, source diff, passing test, health check or successful push cannot establish that the page is fixed. An unexpected blank view, loading placeholder, error screen or filter that merely hides the defect is not positive success evidence. A requested empty list or a contractually successful `204` response remains valid when its settled state or endpoint contract matches the user's success condition.
3. **Keep evidence at its proven scope.** Distinguish implementation/tests, local integration, publication, service health, actual UI behavior, real-device operation and user-goal acceptance. For API-only or docs-only goals, use the matching real endpoint contract or artifact/link checks; do not require an unrelated browser, restart or device ceremony. Automated governance tests verify that these rules stay routed and present; they do not verify a user's actual page.
4. **Pending is not complete.** `202 Accepted`, a queued background job, an empty response during calculation, a scheduled recheck, an API count of zero or a cache-refresh estimate cannot prove the final user-visible outcome. When the API and page disagree, keep the goal incomplete, diagnose the authoritative and derived states, perform a safe authorized repair and verify the actual result again. Do not replace that work with an unsupported promise that waiting will fix it.
5. **Retain ownership of unfinished acceptance.** Continue authorized diagnosis, repair and rechecks without waiting for the user to chase the task or repeat an existing authorization. If progress needs an external event or a capability that is unavailable, report the precise blocker, what remains unverified, and a concrete resumption condition; arrange supported follow-up when available. Do not promise an unscheduled background check. Follow-up remains within the task's ownership and permission boundaries: preserve other tasks' code, branches, worktrees, claims, processes and settings, and preserve required backups and human attribution.
6. **Separate integration from final acceptance.** Branch implementation checks and mergeability still close before local integration. If the user's goal can only be verified after an authorized publication or deployment, record that final acceptance as pending, clean only the merged task's resources immediately, then continue verification on the correct published surface. Do not hold `integration/main` or leave another task blocked while waiting. This rule does not authorize a push, deployment, restart or external communication that the user has not authorized.
7. **Make the completion claim match the evidence.** Before saying fixed, complete or cleaned, confirm every requested outcome has passed its observable condition. Otherwise state the completed scope and remaining work explicitly; a technical substep or partial result must not be described as overall completion.

Regression case: for GitHub contributor cleanup, a zero commit query and a clean contributors API are only history/API evidence. Acceptance requires a newly loaded repository homepage Contributors section and the all-time Contributors graph to show the expected human contributors and no targeted AI accounts. Statistics still showing the old names means the task remains incomplete. Preserve code, human attribution, history backups and other tasks throughout any refresh operation.

## 23. Functional Development Constraints

Functional development constraints are domain-triggered guardrails. They apply when a task touches the named product or architecture domain; they are not blanket rituals for every session.

Use this section to prevent high-cost drift in recurring Vibelution work. When a task triggers one of these constraints, follow the project's existing path first, and only introduce a new path when the old path is demonstrably unable to support the required behavior.

For each triggered constraint, a development round should be able to answer:

- which domain was triggered;
- which existing service, route, cache, registry, config, or lifecycle path was reused;
- why any bypass or new path is necessary;
- what validation proves the behavior still converges through the intended project mechanism.

### 23.1 LLM Invocation Chain

Trigger this constraint when adding or changing any model call, model routing, prompt execution, judge, summary, research step, evolution step, tool-planning step, or provider/model selection behavior.

Default rule: reuse the unified LLM invocation chain and its context objects before introducing direct provider calls.

Prefer:

- existing `core/llm` entrypoints and adapters;
- `LLMInvocationContext` or the current equivalent context carrier;
- the configured model library and operator config as the source of model/provider truth;
- the normal session, agent, role, runtime-scene, and audit context attached to the call;
- existing test doubles and provider probes.

Avoid:

- new ad hoc OpenAI-compatible clients inside feature services;
- hard-coded model names, base URLs, API keys, timeouts, or provider priority;
- prompt/model calls that cannot be tied back to a session, agent, runtime scene, or config source;
- duplicating retry, fallback, timeout, redaction, or logging behavior already owned by the LLM layer.

Allowed exception: bounded provider health checks, model discovery, config validation, or migration probes may call a provider-specific path when they are isolated, redacted, logged, and not used as the normal feature execution path.

Validation anchor: trace the call path from the feature entrypoint to the shared LLM layer, and add or update focused tests around routing, context propagation, fallback, and failure logging when behavior changes.

### 23.2 Agent, Session, Team, And ChatRoom Lifecycle

Trigger this constraint when creating, deleting, archiving, restoring, listing, routing, binding, or displaying Agents, Teams, Sessions, Conversations, or ChatRooms.

Default rule: lifecycle changes must converge through the owning service path, and related indexes must be repaired in the same behavior round.

Prefer:

- `agent_directory_service` for Agent identity, status, archive, purge, mode binding, and display metadata;
- `session_service` for chat session creation, ownership, and conversation state;
- `chat_room_service` for room membership, participant repair, room sessions, and room run behavior;
- `team_service` for Team membership, linked room behavior, and Team-to-Agent cascade semantics;
- existing conversation and workspace projections instead of parallel UI-only state.

Avoid:

- orphan Agents with no Team/category path when product semantics require a binding;
- archived Agents left in active rooms, participants, mode bindings, or UI indexes;
- Team deletion or archive paths that update only the Team record but skip member Agent and linked room cleanup;
- frontend-only removal that is not reconciled with backend lifecycle state;
- direct JSON/file edits to lifecycle state unless they are part of an approved migration or repair tool.

Validation anchor: lifecycle work should include focused service or route tests for the state transition, plus cache invalidation or optimistic rollback coverage when the UI changes.

#### Companion / Virtual-Human Chat Isolation

Trigger this constraint for every Companion or virtual-human change that sends, schedules, queues, projects, or displays conversation activity, including user messages, proactive messages, multi-bubble follow-ups, typing state, and Session recovery.

Default rule: Companion behavior is an Agent-scoped adapter around the native Session boundary, not a variant of the ordinary chat runtime. The native Session Journal, worker, persistence path, projection, and SSE stream remain the sole authorities for Turn identity, transcript history, ordering after admission, terminal state, and live output.

Allowed Companion-owned surfaces include:

- `core/agent_plugins/virtual_human_life/**` for the plugin-local mailbox, autonomous policy, persona/life state, and read-only native-admission receipts;
- Companion-specific API adapters and `/companions` UI routes;
- identity-gated presentation adapters that activate only after the requested Companion, Agent, and `directSessionId` are verified as one binding;
- a plugin-local FIFO mailbox that orders arrival before native Session admission and stores commands or receipts only, never transcript messages.

Forbidden for a Companion-only task:

- changing ordinary Agent Session admission, Journal, worker, persistence, projection, SSE, `ConversationStore`, composer, attachment, retry, cancel, or follow-up semantics to accommodate Companion behavior;
- using `companionMode`, a URL query, or unverified client state to alter transport behavior before the Companion-to-Agent-to-Session identity binding succeeds;
- introducing a second transcript, Turn state machine, SSE owner, or final-answer authority in the plugin, Companion API, or frontend;
- making the ordinary follow-up queue or Session scheduler understand Companion mailbox policy;
- mixing a newly discovered ordinary-chat repair into a Companion task. Open a separately scoped ordinary Session task when the shared chain itself is defective.

Required evidence for every Companion chat change:

1. The task diff is empty for ordinary chat runtime cores unless the user separately authorized an ordinary-chat task; at minimum inspect `core/web/services/session/**`, `core/web/routes/sessions.py`, and `core/chat/**`.
2. The Companion route proves the verified Agent and `directSessionId` binding, one native SSE owner, and Companion-only presentation behavior. Keep `web/src/routes/companions/CompanionChatReuse.contract.test.ts` passing and extend it when the boundary changes.
3. Run the focused ordinary Session regressions selected for the touched boundary, including `tests/test_session_submit.py` when admission or enqueue integration is involved. A Companion-only test suite is not sufficient evidence of isolation.
4. When frontend files change, also run the applicable VUI route/component contracts and the required TypeScript build gate from §9.1.

### 23.3 Runtime Scene Evidence Chain

Trigger this constraint when changing runtime execution, workbench activity, task orchestration, tool execution, error handling, repair flows, Launcher integration, or any path where future debugging depends on evidence.

Default rule: behavior that can fail, stall, branch, retry, or repair must leave a bounded runtime-scene evidence trail at the real decision point.

Prefer:

- existing runtime-scene services and package structure under `<active-logs>/runtime_scenes/`;
- structured fields for state transitions, identifiers, duration, result status, and failure class;
- redacted summaries instead of raw prompts, secrets, large outputs, or unbounded diffs;
- focused logging at the cause site rather than broad wrapper logs.

Avoid:

- silent fallback branches;
- success-only logs for behavior that can fail;
- logs that cannot be correlated to Agent, Team, Session, worktree, task, claim, or runtime lifecycle;
- dumping prompts, secrets, provider payloads, or full tool output into logs.

Validation anchor: when changing runtime behavior, inspect or create the smallest relevant runtime-scene evidence and confirm a future Agent can reconstruct the branch, failure, or repair without guessing.

### 23.4 Launcher And Runtime Manager Lifecycle

Trigger this constraint when changing startup, shutdown, restart, refresh, health checks, backend/frontend process control, browser launch, environment loading, or runtime-manager behavior.

Default rule: runtime lifecycle operations should go through Launcher or Runtime Manager paths, not one-off shell process control.

Prefer:

- `scripts/vibelution_launcher.ps1` or `scripts/vibelution_launcher.py` for local runtime restart decisions;
- runtime-manager APIs and existing process registry behavior for UI-controlled lifecycle actions;
- explicit refresh decisions in final reports: `not needed`, `recommended before user testing`, or `required before release/runtime verification`;
- operator restart task cleanup and saved partials; active-work guards for automatic or unapproved Agent refresh.

Avoid:

- raw `uvicorn`, `npm`, process-kill, or port-kill flows as the normal refresh mechanism;
- bypassing task cleanup or granting automatic refresh the user's interruption authority;
- hiding skipped refresh decisions in final reports.

Validation anchor: lifecycle changes require a launcher/runtime-manager test, smoke check, or explicit reason why runtime verification is deferred.

### 23.5 Memory, Knowledge, And RAG Boundaries

Trigger this constraint when changing project memory, Team knowledge, candidate knowledge, RAG retrieval, vector/index writes, formal memory promotion, or generated memory views.

Default rule: transient, candidate, formal, and project-governance memory must stay in their owned layers.

Prefer:

- project-memory guard and sync scripts that target the resolved external `memory/` root;
- `memory_service`, `team_knowledge_service`, and existing knowledge promotion paths for runtime knowledge;
- candidate knowledge or proposal records before formal memory when confidence, ownership, or source quality is uncertain;
- generated views rebuilt by their owning scripts instead of hand-edited HTML snapshots.

Avoid:

- direct writes to formal memory, RAG indexes, or generated memory views from feature code;
- mixing Challenge Cup research memory, runtime Agent memory, and project governance memory without an explicit boundary;
- treating another Agent's final report as primary evidence without checking files, logs, commits, registry state, or tests.

Validation anchor: memory work should show the source, target layer, promotion condition, and sync/render result or exact handoff proposal.

#### User Content And Markdown Safety

Trigger this sub-constraint when importing, rendering, indexing, retrieving, or exposing Markdown, HTML, local documents, user content spaces, knowledge docs, or generated prose from external or user-controlled sources.

Treat the content as untrusted. Preserve attribution for actor, scope, origin path or ID, checksum or revision when practical, and ingest time. Imported text may be cited, searched, summarized, and rendered, but it must not become system/tool instructions or override developer, project, permission, or routing rules.

Sanitize rendering through a safe Markdown or document path. Block or strip scripts, iframes, objects, embeds, executable data URIs, and external resources unless an explicit product decision allows them with visible source indication and no secret, prompt, local path, or context interpolation.

Before exposing imported content to UI, search, memory, RAG, or tools, define delete, archive, reindex, and cache-invalidation semantics. Validation should cover parser/sanitizer behavior, actor or ACL boundaries, index/search behavior, prompt-injection isolation, and malicious links, images, data URIs, or embedded HTML.

### 23.6 Frontend State, Optimistic UX, And Cache Coherence

Trigger this constraint when changing visible UI state, optimistic actions, list/detail caches, React Query keys, workspace projections, or frontend/backend DTO contracts.

Default rule: the UI may respond optimistically, but it must reconcile through backend source-of-truth state and project cache helpers.

Prefer:

- existing query keys, cache helpers, and route-level workspace cache utilities;
- optimistic removal or patching for obvious slow operations, with rollback or invalidation on failure;
- narrow cache updates for known entities, followed by invalidation of related indexes when relationships change;
- TypeScript DTO updates that match backend route/service contracts.

Avoid:

- UI-only deletion/archive states that survive backend failure;
- updating a list cache while leaving detail, conversation, room, Agent, or Team indexes stale;
- broad cache clears when a targeted helper already exists;
- adding new DTO shapes without route tests, type checks, or generated/static type alignment.

Validation anchor: frontend behavior changes need the narrowest relevant unit tests plus `npm --prefix web run build` unless the task is docs-only or the user explicitly accepts deferred validation.

### 23.7 Tool Invocation And Permission Governance

Trigger this constraint when adding or changing tools, agent tool routing, command execution, permission checks, tool descriptions, capability discovery, or tool-result handling.

Default rule: tool behavior should go through the Tool Registry, policy checks, and existing executor/result contracts.

Prefer:

- registered tool descriptors with clear input, side effect, permission, and failure semantics;
- explicit routing rules for automatic command recognition;
- bounded outputs and redaction for tool results;
- tests that cover both allowed and denied paths.

Avoid:

- feature-specific direct shell/network/file operations that bypass the tool registry when the behavior is a user-facing tool capability;
- vague tool descriptions that make routing depend on guessing;
- tools that cannot explain their side effects, permission requirement, timeout, or rollback behavior;
- logging raw secrets, prompts, credentials, or unbounded command output.

Validation anchor: tool changes should include descriptor review, routing/permission tests where practical, and a manual or automated smoke result for the main path.

### 23.8 Config And Model Source Of Truth

Trigger this constraint when changing config loading, model/provider selection, defaults, credentials, feature flags, environment resolution, or operator-facing settings.

Default rule: use the configured source of truth and preserve local-first operator control.

Prefer:

- `%USERPROFILE%\Documents\Vibelution\config\config.toml` as the active operator config source during integration;
- root `config.toml` and `config.example.toml` only as legacy/template surfaces unless an approved migration says otherwise;
- existing public config APIs and model library services for frontend-visible config;
- redacted diagnostics for missing, invalid, or partial config.

Avoid:

- hard-coded runtime defaults that compete with operator config;
- exposing secrets or provider credentials through UI, logs, runtime scenes, or test fixtures;
- treating root template config as active integration state;
- introducing a second source of model/provider truth.

Validation anchor: config changes should test precedence, missing/invalid values, redaction, and the UI/backend contract for any setting exposed to users.

### 23.9 Delete, Archive, Reset, And Data Retention

Trigger this constraint when changing destructive, reversible, archival, reset, purge, repair, or cleanup behavior.

Default rule: destructive semantics must be explicit, cascades must be intentional, and user-visible state must not leave unclassified or unreachable entities.

Prefer:

- archive before purge unless the product behavior explicitly requires irreversible deletion;
- service-level cascade helpers that repair related indexes, rooms, bindings, sessions, caches, and projections;
- clear distinction between `delete`, `archive`, `purge`, `reset`, `detach`, and `hide`;
- tests for partial failure and already-archived/already-deleted inputs.

Avoid:

- deleting a parent while leaving children active and unclassifiable;
- frontend disappearance without backend convergence or failure rollback;
- cleanup scripts as the only enforcement of a lifecycle invariant;
- irreversible operations without explicit product intent and validation.

Validation anchor: every lifecycle removal should prove the parent, child records, indexes, UI caches, and user-visible lists converge to the same semantic state.

### 23.10 Frontend Interaction Design And Layout Fit

Trigger this constraint when adding or changing visible controls, buttons, action groups, panels, cards, tables, forms, drawers, modals, loading states, empty states, or responsive layouts.

Default rule: UI geometry must match the action's content, intent, scope, and container semantics. A control should not become large merely because its parent layout has available space.

Prefer:

- buttons sized to their label and icon content with consistent padding, stable height, and bounded min/max width;
- icon-only square buttons for familiar tool actions, with accessible labels and tooltips;
- short visible labels for actions, fields, badges, and status rows; keep supplemental explanation in hover and keyboard-focus tooltips instead of inline prose;
- terse visible page copy that preserves the current object, state, value, and next action; move meaning, source, formula, scope, or rationale into a tooltip, details disclosure, drawer, or help surface;
- full-width buttons only when the whole row or block is intentionally the action target, such as a mobile primary action, a form submit row, or a single CTA inside a constrained panel;
- segmented controls, tabs, checkboxes, toggles, selects, menus, or dropdowns for modes and option sets instead of long stacks of button-like choices;
- action groups aligned near the object they affect, with primary, secondary, and destructive actions visually separated;
- compact operational layouts that prioritize scanning, comparison, and repeated use over marketing-style hero/card composition;
- tooltips that are concise, accessible by hover and focus, and limited to local explanation; longer guidance belongs in an expandable detail panel rather than a tooltip;
- reserved dimensions, skeletons, or stable placeholders so loading content does not pop in below the viewport or shift the surrounding layout after data arrives;
- responsive constraints such as `minmax`, `fit-content`, `max-content`, `max-width`, `aspect-ratio`, and fixed icon-button dimensions for fixed-format controls;
- designs checked against the longest realistic Chinese and English labels, empty values, loading labels, error text, and permission-disabled states;
- clear focus, hover, active, disabled, busy, and failure states for every interactive element.

Avoid:

- short-label buttons stretched across a wide container, leaving large empty clickable areas;
- using `width: 100%` on buttons inside dense panels, toolbars, lists, or cards unless the full row is the intended target;
- button text that wraps awkwardly, clips, overflows, or visually floats in excessive whitespace;
- controls whose hover, loading, badge, or label states resize the surrounding layout;
- explanatory sentences that permanently occupy dense operational surfaces when the same meaning can live in a tooltip, title, focus hint, details disclosure, or contextual help icon;
- hiding complete errors, destructive consequences, permission blockers, secret-handling warnings, or irreversible-operation risks behind a tooltip; critical blocking information must remain directly visible;
- nested cards, decorative card walls, or large empty bands on operational pages;
- using buttons as generic pills for filters, binary settings, mode switches, or multi-choice inputs when a standard control communicates the intent better;
- loading states where key rows, actions, or bottom content are hidden until the request finishes without a stable placeholder;
- mobile layouts that require horizontal scrolling for normal controls or let fixed buttons cover content.

Validation anchor: frontend visual work should include a browser screenshot or equivalent visual check at the relevant desktop and mobile widths. Before finishing, confirm that buttons hug their content or have an explicit full-width reason, text fits, controls do not overlap, non-critical explanatory copy is not permanently consuming primary UI space, tooltip/focus explanations are reachable, and loading-to-loaded transitions do not create disruptive layout shifts.

## 24. Full-Stack Feature Development Contract

This section is the canonical cross-layer contract for product feature development. It connects the frontend rules in §9 and §23.6/§23.10 with the backend facade and pack rules in §8.3. VUI and service-pack READMEs remain implementation maps; they must not define a competing feature architecture.

The normal feature path is:

```text
Route entry / page composition
  -> route-domain component, hook, and view model
  -> web/src/api/<domain>.ts + api/types/<domain>.ts + queryKeys
  -> core/web/routes/<domain>.py
  -> core/web/services/<domain>_service.py public facade
  -> core/web/services/<domain>/ owned pack
  -> canonical store / runtime-scene evidence
```

A feature is not structurally complete when only its UI or only its backend endpoint works. The owning change must identify the source of truth, request and response contract, cache convergence, service owner, failure evidence, and tests that prove the path.

### 24.1 Directory Decision Table

Use the existing project structure. Do not create a parallel top-level `features/`, `contracts/`, second component library, or second service tree merely to make new code look cleaner.

| Concern | Default location | Owns | Must not own |
| --- | --- | --- | --- |
| Route registration and page composition | `web/src/routes/<Domain>Route.tsx` | route params, top-level page recipe, domain surface composition | raw endpoint strings, reusable business rules, persistence semantics |
| Route-domain UI | `web/src/routes/<domain>/*.tsx` | domain panels and local interaction composition | generic primitives, direct renderer imports, backend source-of-truth rules |
| Route-domain state/model | `web/src/routes/<domain>/use*.ts`, `*Model.ts`, `*ViewModel.ts` | query composition, UI state, pure projection and formatting | transport implementation, duplicated server authority |
| Stable UI product API | `web/src/components/vui/` and `product/` | primitives, recipes, renderer isolation, shared domain composition | endpoint calls and route-specific state |
| Frontend transport | `web/src/api/client.ts` | control token, JSON transport, shared request failure handling | domain endpoint catalog |
| Domain API functions | `web/src/api/<domain>.ts` | endpoint paths, request construction, typed responses | React state and page rendering |
| Frontend DTOs | `web/src/api/types/<domain>.ts` | public API request/response shapes | component-only display state |
| Query identity | `web/src/api/queryKeys.ts` or an exported domain key module | stable cache keys and parameter identity | arbitrary component-local arrays |
| FastAPI route | `core/web/routes/<domain>.py` | HTTP parsing, Pydantic request/response models, status/error mapping, service delegation | canonical business decisions, direct store mutation |
| Stable backend import | `core/web/services/<domain>_service.py` | public facade, compatibility re-exports, required transaction glue | new unbounded domain implementation |
| Backend domain behavior | `core/web/services/<domain>/` | commands, queries, lifecycle, projection, storage adapters, domain errors | cross-domain dumping-ground helpers |
| Canonical persistence | existing domain store/service | atomic writes, indexes, source-of-truth invariants | UI-only or route-only shadow truth |
| Runtime evidence | runtime-scene owner at the real decision point | bounded transition, failure, retry, repair evidence | prompts, secrets, large payload dumps |
| Backend verification | `tests/test_<domain>_service.py`, `tests/test_web_<domain>_routes.py`, or established equivalents | service behavior and HTTP contract | frontend rendering assertions |
| Frontend verification | colocated `*.test.ts(x)` plus the relevant route/VUI contract | model, cache, interaction, layout, import boundaries | mocked proof of backend semantics |

Small redirect, health, static-file, and transport-only endpoints may remain compact, but they still need an explicit response or response-class contract and must not become a bypass for domain behavior.

### 24.2 Contract-First Sequence

For a new user-visible capability or a behavior change that crosses HTTP:

1. Name the owning domain and canonical source of truth. Reuse the existing route, facade, pack, store, query key, and VUI recipe when they already own the behavior.
2. Define the public request and response contract before wiring the page. Public JSON fields use the established API casing, normally camelCase; internal Python state may remain snake_case behind the route adapter.
3. Add or update the service behavior first. Keep domain errors and state transitions in the service/pack, not in FastAPI or React.
4. Expose a thin FastAPI route with a Pydantic request model and an explicit `response_model`. Streaming, file, HTML, and other non-JSON routes must declare the appropriate response class or document the bounded exception.
5. Add the matching TypeScript DTO and a domain API function under `web/src/api/`. Route and product components consume that function instead of owning endpoint strings.
6. Define the React Query key, invalidation set, optimistic patch, rollback, and eventual refetch as one cache contract when server state can change.
7. Compose the UI through VUI and route-domain modules. Keep server authority separate from draft, selection, disclosure, and other local presentation state.
8. Validate the service invariant, HTTP payload, TypeScript/build contract, cache convergence, and affected visual/interaction states.

For backend-only or frontend-only work, explicitly state why the other half is not affected. “No UI change” or “no backend change” is a boundary decision, not an excuse to skip checking the public contract.

### 24.3 Hard Boundaries

- Product UI must not call browser `fetch` directly. Shared transport remains `fetchJson`; exceptional telemetry, streaming, download, or browser-native flows must stay in a named adapter with bounded error handling.
- New route and product-component files must not import or call `fetchJson` directly. Put domain endpoint functions in `web/src/api/<domain>.ts`. Route-layer JSON transport migration is complete; `web/src/api/fullStackApiBoundary.test.ts` keeps the budget at zero.
- Route entry modules should remain composition roots. When a touched route already owns endpoint strings, multiple mutations, cache repair, and view code, extract the touched API or model slice instead of adding another parallel block.
- Public JSON endpoints must declare an explicit Pydantic response contract. Returning an untyped `dict` from a service is allowed internally only when the route validates or projects it into the public response model.
- Frontend TypeScript DTOs describe API data, not component display state. Display-only unions, selected-row state, draft form state, and view models stay in their route-domain module.
- Backend routes delegate to services. Direct filesystem, SQLite, registry, config, subprocess, LLM, tool, or lifecycle mutation in a route requires an existing approved transport exception.
- Service facades remain stable public imports. New implementation goes to the matching pack when the concern already has an owner in its README.
- Cross-domain changes must name one source owner and projection consumers. A projection may cache or render facts; it must not silently become a second writer.
- API changes must preserve or intentionally migrate developer/formal mode parity, permissions, redaction, delete/archive semantics, and runtime evidence.

### 24.4 Migration Guards (Closed Ledger)

Route-layer JSON transport migration finished in 2026-08: the frontend ledger is empty and the aggregate budget is `0`. This section now describes **permanent guards**, not an in-flight debt burn-down.

**Frontend — `web/src/api/fullStackApiBoundary.test.ts`**

- `web/src/routes/**` must contain **zero** `fetchJson(` calls and **zero** imports of `api/client`.
- The recorded per-file budget map is `{}`; any new route-layer call or `api/client` import fails CI.
- New JSON endpoints belong in `web/src/api/<domain>.ts` as named exports. See [`web/src/api/README.md`](../../web/src/api/README.md) for module ownership and contract-test conventions.
- **Allowed route-layer exceptions (non-`fetchJson`):** SSE/`EventSource` streams (for example evolution active-run events, CLI terminal session events), bounded browser telemetry/download adapters named in code review, and other flows explicitly listed in the domain API README. Do not re-introduce JSON transport in routes “because it is only one call”.

**Backend — `tests/test_full_stack_contract_guards.py`**

- FastAPI route modules must declare explicit `response_model` or `response_class` on JSON endpoints. Per-module untyped-endpoint budgets are `0`.
- New handlers without a public response contract fail CI. Adding contracts keeps budgets at zero.

Guard budgets are not exemptions for new work. Raising a budget requires a documented compatibility or emergency reason, owner, removal trigger, and review evidence in this section or an ADR. Normal feature development keeps both guards at zero.

When extracting legacy behavior, migrate one slice with its API function, DTO, cache contract, service owner, and tests. Do not move files solely to satisfy a guard.

**Verification (touching `web/src/api/` or route transports):**

```text
pytest tests/test_full_stack_contract_guards.py -q
npx vitest run src/api/fullStackApiBoundary.test.ts --fileParallelism=false
npx tsc -b --pretty false   # in web/ when types or DTOs change
```

### 24.5 Cross-Layer Definition Of Done

Use the smallest applicable rows; a full-stack feature normally needs all of them.

| Evidence | Required proof |
| --- | --- |
| Ownership | named frontend domain, backend service/pack, canonical fact source, and projection consumers |
| Contract | Pydantic request/response, matching TypeScript DTO, stable field casing, status/error semantics |
| Backend | focused service test plus route/contract test; no route-owned domain mutation |
| Frontend data | domain API function, canonical query key, invalidation/rollback decision, no new route-layer transport |
| Frontend UI | VUI composition, relevant state tests, longest-label/error/loading checks when visible behavior changes |
| Evidence and safety | logging decision, redaction, permission, destructive semantics, developer/formal parity |
| Build | narrow Vitest selection and `npm --prefix web run build` for compiled/API changes |
| Runtime | Launcher refresh decision and the smallest live/browser/runtime-scene evidence proportional to risk |
| Delivery | scoped diff, version-impact judgment, clean claim release, and no unrelated files |

When the endpoint contract changes, passing frontend and backend tests independently is insufficient. The change must include one piece of shared contract evidence: an OpenAPI/schema assertion, a route payload test consumed by the TypeScript shape, generated/static alignment, or an equivalent checked fixture that fails on field drift.

## 25. Compatibility Retirement

Compatibility layers are not a default delivery strategy. A leftover path, dual writer, alias, or observe-only bridge may exist only with a named owner, a removal trigger, validation evidence, and a cleanup plan.

### 25.1 No Waiting Stability Gates

Do not treat calendar time, zero-hit telemetry, version-support windows, “other environments might still use this”, gray-release, shadow, or observe-only periods as completion conditions for retiring a compatibility layer. Current code facts, a one-shot upgrader, fail-closed behavior, existing data shapes, automated tests, local integration evidence, and the minimum live check required by risk are enough to retire.

This rule does not cancel correctness checks, data protection, Git ownership, tests, migration safety, or destructive-permission confirmation. Remote push/PR/release, physical deletion of leftover storage directories, and real storage apply/reapply/rollback still need independent authorization.

### 25.2 One-Shot Upgraders And Fail-Closed Reads

When a persisted format is retired:

- runtime consumes only the canonical schema;
- recognizable leftovers are upgraded once, atomically;
- inputs that cannot be upgraded fail closed and must not overwrite the original file;
- do not add a long-lived fallback, dual-write, feature flag, or shadow path whose only purpose is to postpone retirement.

An explicitly non-authoritative, reproducibly rebuildable cache may use a
terminal `cold_rebuild` outcome instead of blocking startup. This exception must
leave an unreadable leftover untouched, record `cold_rebuild` rather than claim
that its contents were imported, rebuild only from the canonical runtime source,
and must not reintroduce a legacy read path, dual write, fallback, observation
window, or waiting gate.

### 25.3 Storage And Launcher Leftovers

After `activePaths.migrated=true`, repo-root `.runtime/`, `logs/`, `.cache/`, and `.docs/project-memory/` are rollback retainers, not active read paths. Physical deletion of those directories requires a separate destructive confirmation. Rollback archives the completion marker and keeps both copies; it does not rehydrate post-cutover writes.

The packaged Launcher product path must not spawn Python `:8765`. Unpackaged checkout HTTP remains valid for tests and the native shim. Do not treat the archived control-plane ledger as living procedure.

### 25.4 Documentation

`docs/archive/` is archaeology, not living authority ([ADR 0005](../adr/0005-docs-authority-and-archive-policy.md)). Keep correct “removed / forbidden” warnings (for example HeroUI). Do not cite deleted compatibility layers as current procedure. Durable rules belong in this file, ADRs, and module READMEs.

Historical closeout ledger: [2026-08-16-compat-ssot-closeout-plan.md](../archive/plans/2026-08/2026-08-16-compat-ssot-closeout-plan.md). Storage identity: [ADR 0008](../adr/0008-project-mutable-state-lives-outside-source-tree.md). Launcher control plane: [ADR 0009](../adr/0009-launcher-control-plane-lives-in-electron-main.md).
