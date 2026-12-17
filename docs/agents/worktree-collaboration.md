# Multi-Agent Worktree Collaboration

This document defines the default collaboration protocol for multiple Agents working on Vibelution in parallel.

## Work Surfaces

- `<project-root>` is the durable local `main` integration workspace. Keep this path checked out on branch `main`; use it only for local syncing, fast-forward merging, merge-result inspection, and publishing after the user explicitly authorizes a GitHub sync/release. All branch implementation validation must finish before merge. Direct development writes and commits on `main` are forbidden.
- If `<project-root>` is found on a non-main branch, preserve or migrate that work into `<project-root>\.worktrees\<task-slug>` or a named stash, then restore the root path to `main` before continuing normal development or integration.
- Development Agents use task-specific worktrees under `<project-root>\.worktrees\`. Resolve the pool with `core.infrastructure.branch_workspace`; do not hardcode a username, Desktop, or sibling folder.
- The old sibling folder `<project-root-parent>\Vibelution-worktrees\` no longer exists on disk. The compatibility layer (`migrate_legacy_branch_workspaces` in `core.infrastructure.branch_workspace`) is kept only in case the folder reappears. Do not create new checkouts there; live legacy trees, if any ever resurface, can move with `migrate_legacy_branch_workspaces`.
- If the in-repo pool is unavailable, use `.claude/worktrees\<task-slug>` or another explicit task worktree path and record the actual path in `check`/`claim` evidence.
- Each active task, including `FAST_PATCH`, gets one task worktree and one `codex/<task-slug>` branch. `FAST_PATCH` may use a lighter validation path, but it may not stay in the `main` workspace. Do not reuse an old task worktree for a new goal.

## Starting A Task

For `STANDARD_TASK` and `HIGH_RISK`, create a task branch from the current local `main`:

```powershell
cd <project-root>
git worktree add .worktrees/<task-slug> -b codex/<task-slug> main
```

Use `git fetch origin` only as a read-only observation step unless the user explicitly asks to align with GitHub. Do not reset, rebase, or create task branches from `origin/main` by default.

The task slug should describe one goal, for example `fix-ci-timezone-test` or `llm-protocol-routing`.

## Active Dispatch

The current main integration session may actively dispatch work to other Codex sessions or sub-agents only when the user has asked for parallel work, delegation, or coordinator-driven task assignment.

Before dispatching, the main integration session must:

- state the main goal and immediate local critical path;
- split only independent side tasks or bounded implementation slices;
- assign a disjoint write scope to every worker;
- keep hot shared files under one explicitly named owner;
- decide what the main integration session will continue doing locally while workers run;
- avoid delegating work that blocks the main integration session's very next action.

Use read-only explorer agents for narrow codebase questions. Use worker agents only for concrete implementation, verification, or repair tasks with clear ownership.

## Dispatch Packet

Every active-dispatch worker prompt should include:

- role: `explorer` or `worker`;
- objective: one concrete deliverable;
- ownership: exact modules, files, or responsibility slice;
- forbidden scope: files or behaviors the worker must not touch;
- coordination note: other Agents may be editing nearby code, so do not revert or overwrite unknown changes;
- Git surface: worktree path and branch when using a full task worktree;
- validation: narrow commands or evidence expected;
- handoff: required final report fields;
- memory: project-memory updates must be reported as proposals, not applied directly.

Workers must stop and report if they discover their write scope overlaps a hot file or another active worker's scope.

## Agent Responsibilities

### Branch Runtime Acceptance

Internal and external Agents follow the same [branch runtime development contract](../guides/launcher-branch-development.md). When a change needs live runtime acceptance, start the task's own checked-out worktree through Launcher and verify its health `workspaceRoot`, backend version and frontend build provenance before testing. A healthy `main`, a successful CLI exit, or a green unit test is not evidence that the task instance ran the change. Keep the instance identity and observed acceptance result with the task's validation evidence before local integration.

Restart and stop only the task instance. Long-running experimental work belongs in a separately retained worktree; task cleanup must not remove it or refresh the shared desktop shell. Pure documentation and changes whose acceptance is adequately covered by focused tests do not require starting a workbench.

Inside its own worktree, an Agent should:

- keep the task scope narrow;
- avoid unrelated refactors and broad formatting;
- check `git status --short --branch` before staging;
- stage only files that belong to the current task;
- run the narrowest useful validation;
- let the quality gate resolve the integration worktree's read-only `.venv` when that environment satisfies the task's `requirements.txt` (byte-identical, or every declared requirement already installed); do not create a task `.venv` junction. A requirement the shared environment cannot satisfy is an explicit toolchain blocker until a compatible environment exists;
- reuse a passed result when HEAD, command, and all relevant inputs are unchanged; do not rerun the final selector plan before managed closeout;
- commit locally;
- self-review the current-task diff and merge readiness without waiting for the user to request review;
- merge its own task branch into local `main` when the local merge gates pass, then immediately close its claim and clean only its task-owned resources without waiting for post-merge validation; waiting for the user to request merge is not done;
- invoke `scripts/task_closeout.py` from root local `main` as the single final entry. If a valid manifest exists or integration contention returns one, pass `--manifest`; never rerun selector tests for the same binding.
- After an authorized attribution-only history rewrite, keep existing task branches and dirty work intact. The shared pre-commit guard measures their changes from the verified original baseline. Run the **current root main** `scripts/task_closeout.py --task-worktree <original path> --retain-worktree`: it translates the old parent line in a private candidate, merges current main there, and validates that candidate anew. Original manifests do not authorize the translated candidate. Conflicts or source/main/mapping changes stop admission without changing the source task. Successful translated closeout retains the original task branch/worktree and records the exact source-to-candidate receipt in Git common-dir; do not force-delete these resources by assuming raw ancestry.
- hand off to the main integration session only for large conflicts, cross-lane conflicts, hot-file/active-claim conflicts, release-sensitive work, unclear semantic conflicts, or explicit user-designated integration;
- never force, release, complete, take over, or rewrite a claim this session does not own without explicit per-claim authorization from the main integration session; already-merged task cleanup in [Main Integration Responsibilities](#main-integration-responsibilities) is the standing exception; record the per-claim evidence and the authorization source in the report;
- never treat such an operation as pre-authorized: "it should be approved" or "a similar case was approved before" is not authorization; without an explicit grant, only report the situation and wait;
- accept such an authorization only when it is grounded on at least one of: zero overlap between the other task's actual dirty files and this task's file surface, or the claim's worktree and branch no longer exist with their content already merged into local `main`;
- never push to GitHub unless the user explicitly authorizes remote sync or publication;
- report the worktree path, branch, local commit SHA, changed files, pre-merge validation result, Launcher refresh need, project-memory update proposal, whether it self-merged, and the resulting cleanup or exact `cleanup pending` residue.

## Main Integration Responsibilities

The session currently closing work into `main` should:

- keep the main workspace clean before each merge;
- expect task-owning Agents to self-review and self-merge routine clean branches before asking for integration help;
- accept covering development claims in `active` or `ready`; queue-only `ready_for_merge` semantics remain for explicit handoff/integration lanes;
- let the pre-commit guard reuse the registered worktree owner or automatically create one narrow claim for the staged paths; a real parent/child path overlap fails closed, while unrelated paths continue in parallel;
- abort and restore `main` immediately if a blocked branch is accidentally merged and produces conflicts;
- merge one task branch at a time;
- keep the primary checkout on `main`. Managed closeout resolves that fixed directory and checks its branch again at merge time. If the branch has moved, preserve any uncommitted work with its owner and restore the primary checkout to `main` before retrying;
- integrate through `scripts/task_closeout.py`. The shared receive hook rejects pushes into the local `main` ref, including `git push .` with a permit. Do not use local fetch refspecs, `update-ref`, or hand-issued permits as substitutes for validated integration;
- hold `integration/main` only for final manifest verification and fast-forward merge. Managed closeout binds a 60-second, exact old/new SHA permit to that lease; the `reference-transaction` hook rejects every other `main` ref update. Bounded contention returns the existing manifest; the only validation-under-reservation exception is a one-use token issued after `stale_main`;
- check raw author/committer identities and AI `Co-authored-by` lines in every newly reachable commit (`old-main..candidate`, including all merge parents) before issuing that permit; the prepared `reference-transaction` phase repeats the check. Managed closeout installs the current guard as a versioned Git common-dir snapshot before integration; every worktree uses that shared reference hook, while other hooks retain checkout-local behavior. This prevents old worktree tooling or fast-forward checkout of old guard files from bypassing admission under the normal installed configuration. A human-authored merge and a fast-forward alone do not prove clean incoming history. On rejection, preserve candidate code, human attribution and recovery refs for its owner; never rewrite another task. Existing main ancestry is outside this incremental check and must not freeze unrelated clean work;
- confirm each fast-forward merge succeeded and the target contains the merged task tip, then immediately clean that task's local resources;
- handle semantic conflicts instead of letting Agents resolve them blindly;
- keep successful merges on local `main`; do not push `main` after merge-result inspection unless the user explicitly asks to sync GitHub or publish;
- serialize project-memory updates after code merges;
- clean every successfully merged task's claim, temporary content, legacy junction if present, worktree, and local branch immediately. The integration worktree's shared `.venv` is not task-owned and must never be removed by task cleanup.

When a branch cannot merge cleanly, leave the task in its own worktree and mark the claim `blocked` with the conflicting files and next action. Do not keep conflict markers, staged partial resolutions, or an in-progress merge in the main integration workspace. The owning Agent should rebase/merge against the current local `main` or create a new conflict-resolved commit, then re-enter the queue as a fresh `ready_for_merge` claim. Use `origin/main` only when the user explicitly asks to align with GitHub.

Small conflicts contained entirely inside the owning Agent's claimed files should normally be fixed by that Agent in its task worktree, followed by a fresh commit, validation, and local self-merge attempt. Main integration waits for or takes over only when the conflict is large, cross-lane, active-claim blocked, semantically ambiguous, release-sensitive, or explicitly assigned by the user.

## 常驻三角色流水线（规划/开发/审查）

本节定义用户明确授权下的三角色协作叠加层：规划（Planner）、开发（Worker）、审查（Reviewer）。它是现有协议的叠加，不是第二套系统；[development-standard.md §17](../standards/development-standard.md#17-delegation-and-multi-agent-work) 的默认 peer 模式继续权威。

### 激活条件

- 仅当用户对当前任务明确授权「规划/开发/审查」多角色并行工作流时生效；授权范围外不得套用。
- 未授权时默认 peer 协议不变，任何会话不得自动把任务升级成三角色流水线。
- 激活后三角色仍共用同一套 worktree、claim、热文件与合入机制；不新增状态系统或第二套 registry。

### 规划 agent（Planner）

- Planner 只读产品代码：负责拆解与派发；写入仅限派发 Prompt 与任务记录，不改产品代码、测试与规则文件。
- 产出物复用 [Dispatch Packet](#dispatch-packet) 模板，逐项写清：目标/背景、ownership（精确文件边界）、forbidden scope、验收标准、验证命令、热文件唯一 owner。
- 派发前按 [development-standard.md §2](../standards/development-standard.md#2-task-intake-and-briefbound-router-gate) 给每个子任务定级 `FAST_PATCH` / `STANDARD_TASK` / `HIGH_RISK`，并写进 Packet。
- 任务边界按模块/职责切分，写域互不重叠；涉及 [Shared Files](#shared-files) 热文件时在 Packet 中显式指定唯一 owner 与串行顺序。
- Planner 不注册 development claim，不实现、不验收、不持有合入权。

### 开发 agent（Worker）

- Worker 完全沿用现有 worker 协议，无新增规则：一个 worktree 一个 `codex/<task-slug>` 分支与一个 development claim（[development-standard.md §6](../standards/development-standard.md#6-worktree-and-scope-discipline)）；写域互不相交；热文件唯一 owner（[development-standard.md §7](../standards/development-standard.md#7-shared-hot-files)）；发现写域重叠即停手报告，不回写他人改动。
- Worker 按 [Agent Responsibilities](#agent-responsibilities) 与 [Handoff Report](#handoff-report) 完成实现、验证、自审与汇报；三角色流水线不降低其验证与证据要求。

### 审查 agent（Reviewer）

- Reviewer 必须独立于被审任务的 Worker：不得审查自己实现的改动，不得代写修复；返工以 REWORK 连原因清单退回原 Worker。
- 验收输入固定三件：任务 diff、测试/验证证据、closeout manifest。
- 裁决二值：`APPROVE` / `REWORK`；`REWORK` 必须附逐条可执行的原因清单。
- `APPROVE` 用 `agent_coordination.py` 写成该任务的 checkpoint，作为可检索证据：

```powershell
python "<codex-skill-root>\briefbound-project-memory\scripts\agent_coordination.py" "<project-root>" update --agent-id "<reviewer-agent-id>" --state reviewing --task "<task title>" --last-checkpoint "APPROVE <branch>@<head-sha>" --json
```

- `STANDARD_TASK` 及以上必须有 Reviewer `APPROVE` 证据才允许 closeout 合入；`FAST_PATCH` 维持 Worker 自审，不强制独立 Reviewer。
- Reviewer 只裁决，不做生命周期操作：不执行 merge 与 cleanup，不释放他人 claim；这是全角色 claim 授权规则的特例（见 [Agent Responsibilities](#agent-responsibilities)）。

### 合入与串行

- integration/main 租约、ff-only 与 closeout permit 机制不变（[Main Integration Responsibilities](#main-integration-responsibilities)）；三角色不得绕过或并行抢占租约。
- Planner 不持合入权；合入仍由任务 owner 会话自合，或按现有规则交给主集成会话。
- Reviewer `APPROVE` 是合入前置门之一，不替代 mergeability、验证与 manifest 检查。

### 与 peer 模式的关系

- 三角色是授权叠加层，不是新默认架构；未加入流水线的会话仍按 peer 协议注册、claim 与合并。
- 三角色会话与 peer 会话并存时，协调一律走 [Shared Files](#shared-files) 的 Git common-dir coordination registry；不得把 inbox/thread 消息当权威状态。
- 角色变更（换人、并角色、退出）只影响授权窗口内的任务，不回溯已合入内容。

## LMR 本地合并请求模式（Phase 1）

本节把 [pr-integration-workflow.md](pr-integration-workflow.md)（下称「LMR 提案」）已拍板的 LMR（Local Merge Request）设计固化为可执行规则。LMR 是 GitHub PR 的本地等价物：一条登记在 Git common-dir ledger 的记录，生命周期为 `pending_review → in_review →（rework → pending_review）* → approved → merging → merged / rejected`。分阶段启用：Phase 1（LMR 核心、发布队列、本节规范）建设中；脚本落地前按现行流程执行，不提前改变任何门。

### 适用范围

- `STANDARD_TASK`（show）与 `HIGH_RISK`（ask）走 LMR：本地门禁跑完后登记，等独立审查通过再集成。
- `FAST_PATCH` 豁免 LMR：维持现行 Worker 自审 + 本地直合流程，零额外开销（LMR 提案 §14）。

### Worker：登记与等待

- 本地门禁（与现行任务同额的验证与证据要求）全部通过后执行登记：

```powershell
python scripts/lmr.py register
```

  登记内容：branch、HEAD SHA、grade（show/ask）、title/任务包引用、证据 manifest 路径。
- 登记后停在等审查状态，不自行合入、不执行 merge/cleanup；合入权归集成环节。
- 收到 REWORK 信封（问题+实测证据+建议修法+危害说明）按返工流程处理，完成后重新登记：新 SHA 记录顶替旧记录，旧 verdict 自动作废（LMR 提案 §12.2/§13.2）。

### 审查：watcher 自动入队

- `scripts/lmr_watch.py` 常驻 watcher 监听 ledger：新登记或新 SHA 自动入队，无需人工派发；同 SHA 重复触发合并为一个任务，新 push 顶替旧任务。
- 审查单飞串行（并发度默认 1）；超时、重试与 `escalated` 语义以 LMR 提案 §14 为准（审查超时 → 重试 ≤2 → 仍失败转 `escalated` 可见状态）。
- 裁决三档 `approve` / `rework` / `comment`；findings 用 Conventional Comments 格式并带 file+行号+severity+category，approve 必附 Evidence 段（LMR 提案 §9）。
- reviewer 执行器未配置时显式降级（`reviewer_executor_unconfigured` → `escalated` 可见），不伪造审查结论（LMR 提案 §14.4）。

### 集成：现行 task_closeout

- 集成环节（集成 agent / 现行主集成会话）只对 `approved` 的 LMR 收口：按现行 `task_closeout` 执行，含 stale_main 合并重试 ≤3、超限 `escalated` 的升级语义（LMR 提案 §14.2）。
- 合入本地 `main` 后把该 LMR 记入发布队列，再按 [Cleanup](#cleanup) 清理任务资源。

### 发布：GitHub 仅作镜像

- `scripts/lmr_publish.py` 定量批推（`git push origin main`）+ 手动 `--now` 即推并存；发布与集成本解耦，推失败按退避重试，不阻塞本地集成，只影响镜像新鲜度。

### 红线

- 审查与集成分离：集成环节不得兼任 reviewer（LMR 提案 §5）。
- `escalated` 状态必须人工/主会话处置；禁止静默重试循环与无界等待。
- 本地 `main` 唯一集成权威，`origin/main` 仅为发布镜像；远端默认不留任务分支（LMR 提案 §13）。
- LMR ledger 是进程工件，写 Git common-dir 任务专属目录，不进仓库树、不写 checkout 根目录。

> `scripts/lmr.py`、`scripts/lmr_watch.py`、`scripts/lmr_publish.py` 由并行任务（lmr-core / lmr-publish）实现中；本节按上述 CLI 名书写，最终 CLI 名如有出入由收口会话统一校正。

## Cleanup

All branch implementation review, testing, quality gates, mergeability checks, and code acceptance evidence belong before merge. The moment `git merge --ff-only <task-branch>` succeeds, the task is absorbed by local `main` and cleanup must start immediately; do not retain task resources while waiting for post-merge validation. User-goal acceptance that requires an authorized publication remains pending until its actual surface is verified under [development-standard.md §22.1](../standards/development-standard.md#221-user-goal-acceptance-before-completion); successful integration or cleanup does not establish overall completion. Keep that follow-up responsibility without retaining `integration/main` or another task's resources.

If managed closeout reports `merged_cleanup_pending`, do not run validation or merge again. For a project-managed worktree, return to root `main` and call `--cleanup-only --branch <task-branch>` so the idempotent safety checks finish only the remaining task-owned cleanup. An externally managed worktree uses `--retain-worktree` for integration and its owning manager for archival; do not run project `--cleanup-only` against it.

Follow [Safe Cleanup Recovery](#safe-cleanup-recovery) before deleting a checkout or stopping tools. Remove only disposable files/directories, debug output, scratch artifacts, and background processes/listeners that are provably owned by the merged task. Then release only the task's claim, remove any legacy task-owned junction when present, and remove its clean worktree and merged local branch. Never create a junction merely to satisfy validation. For a project-managed worktree, the underlying safe Git operations are:

```powershell
cd <project-root>
git worktree remove .worktrees/<task-slug>
git branch -d codex/<task-slug>
```

### Safe Cleanup Recovery

This is the required recovery sequence for an already-merged task, including `The task's primary checkout cannot be removed.` and Windows directory-in-use errors. The task owner continues authorized local recovery without waiting for another user reminder or repeating authorization. A genuine ownership, permission or data-safety blocker remains explicit; it does not authorize bypassing a protection.

1. **Scope and preserve recovery.** Freeze the task path, branch tip and integration target; prove the tip is absorbed, the worktree is clean, and task claims are closed before removing Git resources. Identify ignored files that still need preservation. Retain historical backup refs, objects, maps, archives and required evidence, recording their identities or hashes before and after cleanup. Do not rewrite code trees or human attribution, remove backups, or touch another task's claims, branches, worktrees or processes to make cleanup pass.
2. **Return this chat to the integration workspace.** Resolve the durable root `main` workspace from Git common-dir/worktree metadata and the owning manager, rather than treating the current task checkout as the project root. Stop issuing commands from the disposable path; use the stable root explicitly. Update only this chat's working directory through its manager's supported operation. Do not switch/reset the root's Git branch merely to change a chat directory. Independently read back the effective persisted cwd and compare filesystem identity, including Windows `\\?\` prefixes, case and slash aliases; `applied: true` alone is insufficient.
3. **Use the existing owner route.** Where the current host exposes a verified native cwd update such as `thread/settings/update`, send only the current thread ID and cwd through the actual session owner. Prefer public manager tools. If only an existing local native route is available, verify its current-version protocol, honest client registration and owner checks before use; do not hardcode old client IDs, pipe addresses, PIDs or build offsets as a permanent recipe. Do not spoof an official client, edit application databases, change security/approval settings, resume or steal a writer, or evade caller restrictions. An independent app-server reporting `notLoaded` / `thread not found` is not the active owner. If no legitimate route is available, retain the precise blocker and follow-up responsibility rather than force-delete the primary checkout.
4. **Release only task-owned holders.** For directory-in-use failures, verify exact PID, process start time, command, parent/child chain, private worktree/data root, and task startup/ownership evidence before acting; the same cwd alone is not ownership proof. Prefer a scoped manager stop. Idle MCP/development tools may be closed only when this evidence proves exclusive task ownership and no active call, runtime duty or other-task consumer remains. Recheck identity immediately before stopping each process. Never stop a shared app-server, product service, another task, or an unknown process; do not use process-name/port-wide kills, global MCP reloads or product restarts as cleanup. If the current execution cannot be released safely, keep the residue pending and resume on the verified release condition.
5. **Use the owning worktree manager.** Preserve needed ignored files and obtain a recoverable snapshot or equivalent verified backup before removal. For external worktrees, the native archive operation must pass its normal primary/pinned/shared-owner checks after the safe cwd return; a rejection does not authorize shell deletion of the protected checkout. For project worktrees, use managed `--cleanup-only` from root `main`. Preserve backup records while removing only this task's disposable resources; `queued`, `applied` or an archive attachment is not proof that the disk directory is gone.
6. **Remove only verified residue.** If the manager has archived and unregistered the worktree but an empty directory remains, verify its exact resolved path is inside the recorded task container and inspect reparse points before deleting. Release proven task holders first; remove an empty directory non-recursively, and remove an outer container only after proving every remaining item is disposable task metadata. Use literal absolute paths and no force escalation. A command-policy rejection requires identifying the blocked action and a permitted safer operation, not changing runtimes or encodings to execute the same denied action. Delete only the frozen, absorbed, unclaimed local branch with `git branch -d` after no worktree checks it out; if it moved or safe deletion refuses, preserve it. No repository-wide prune, broad clean, recursive traversal into shared links, or backup deletion belongs to task cleanup.
7. **Verify the real postconditions.** Check that this chat actually uses the durable root, the task directory and disposable outer container are absent on disk, the worktree is unregistered, the local task branch is absent, task claims are closed, historical backup identities/hashes remain intact, and other task resources remain available. Inspect Git/worktree/registry state only for this cleanup acceptance; do not rerun already-passed product validation or merge. Any unmet condition stays `cleanup pending` with the exact residue, cause and safe resumption condition. Continue authorized recovery without handing routine follow-up back to the user, and never reinterpret a successful merge as unmerged.

Delete remote task branches only after the user explicitly authorizes GitHub cleanup:

```powershell
git push origin --delete codex/<task-slug>
```

Do not auto-delete a worktree that is unmerged, dirty, conflicted, possibly still used by an active Agent, or contains content whose ownership is unclear. If a dirty worktree must be discarded, first save status, unstaged diff, staged diff, and untracked files as a backup.

Do not retry a blocked merge directly from `main`. If a blocked worktree needs another integration attempt, first confirm its claim has been updated back to `ready_for_merge` with a new commit or explicit conflict-resolution note based on the current local `main`. Use `origin/main` only when the user explicitly asks to align with GitHub.

## Shared Files

Shared hot files are enumerated once in [development-standard.md §7](../standards/development-standard.md#7-shared-hot-files); that list — including resolved external `<active-memory>/**` inventory state and the live Git common-dir coordination registry — is the single authority, and this section does not duplicate it. Avoid concurrent edits to any listed hot file unless the current main integration session has explicitly serialized the work.

Project memory is external single-writer state. Parallel Agents should write append-only memory proposals or report lane/update payloads; the current memory-sync step applies them after code merges. Live claim and territory ownership stays in the Git common-dir registry, not project memory.

## Communication Channels

Use these channels in order of authority:

1. Git branch, commit, diff, and test output.
2. Structured handoff report.
3. Project-memory proposal queue for memory updates.
4. Agent inbox, thread message, or runtime private message for notifications only.

Inbox/thread messages are not authoritative for code state or final decisions. They should not replace commits, diffs, validation evidence, registry state, or runtime logs.

## Disk vs Git worktree hygiene

Periodically reconcile **registered** worktrees with **disk** directories under `.worktrees/`:

```powershell
cd <project-root>
git worktree list
Get-ChildItem .worktrees -Directory | Select-Object -ExpandProperty Name
```

| 信号 | 含义 | 动作 |
| --- | --- | --- |
| 目录存在，`git worktree list` 无对应项 | 磁盘 orphan（常见：分支已删、merge 后未清目录） | **只读**标记；不删 dirty / 未验证内容 |
| `git worktree list` 有项，磁盘无目录 | 注册 stale | `git worktree prune`（安全） |
| orphan + 无 `codex/*` 分支 + 无 claim | 候选清理 | 确认目录内无未提交 WIP → 删目录 |
| orphan + 未知 WIP | 阻塞 | 保留；报告精确路径，等 owner handoff |

**2026-08-17 盘点（示例）：** 注册 4（含本任务）· 磁盘 15 · orphan 11（如 `session-list-bulk-remove`、`tray-restart-launcher-unified` 等，均无对应 `codex/*` 分支）→ **全部保留**，待 owner 确认无 WIP 后再清。

## Dormant Claim Auto-Demotion

The `git_claim_guard` pre-commit hook now resolves `claim_overlap` against dormant foreign claims automatically, instead of leaving the takeover to manual triple verification:

- **Evidence model**（`scripts/claim_dormancy.py`）：claim 的 coordination 记录仍新鲜（updatedAt 在阈值内）→ 视为活跃；否则看 owning worktree 的最新文件 mtime（排除 `.git`；测试缓存算活动）。超过阈值、无 worktree、worktree 目录不存在或 owner 未登记 → 判定 dormant。
- **Threshold**：默认 30 分钟，可用 `VIBELUTION_CLAIM_DORMANCY_MINUTES` 覆盖，下限 5 分钟。
- **行为**：守卫只释放与本任务写入路径重叠、非本 agent、且判定 dormant 的 active claim；release 时注明 `Auto-demoted by claim guard`，**分支与 worktree 原样保留**，owner 会话回来后 rebase 即可复活。活跃 claim 仍然硬阻断（`claim_overlap`），不误伤。

## Unmerged Branch Sweep

「已提交未合入」的任务分支没有自动清单时会被动搁置（owner 会话被切断是典型成因）。只读巡检脚本补上这层可见性：

```powershell
cd <project-root>
python scripts/task_branch_sweeper.py --stale-minutes 30 [--json]
```

输出每个未合入 `codex/*` 分支的 ahead 数、最后提交时间、dormancy 判定（`dormant` / `active` / `no-worktree` / `unverified`）、claim id 与 reason；coordination 不可用时降级为 `unverified` 只报分支证据。脚本**只读**：不释放 claim、不删分支、不删 worktree；对 `dormant` 行的处置仍按上节的证据模型人工裁决（接管、等待或清理，均需符合本文件的 claim 与 cleanup 规则）。

## Handoff Report

Every worker completion report should include:

```text
Task:
Worktree:
Branch:
Commit:
Changed files:
Validation:
Launcher refresh:
Project-memory proposal:
Risks / blockers:
Next recommended step:
```

If the worker did not commit, it must explicitly say why and list dirty files.

## User Involvement

The user should normally provide goals, not worktree instructions. Ask the user only for task authorization, product or architecture decisions, high-risk discard/overwrite approval, and Launcher active-work judgment.
