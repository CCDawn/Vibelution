# Session service modules (`core/web/services/session`)

Agent-oriented ownership map for the Chat/Coding **session hot path**.
Prefer editing a **slice module** over growing `session_service.py` when possible.

Canonical product flow: `docs/agents/conversation-flow-map.md`.

Admission and stopped-turn persistence read fresh journal-derived history with
`_session_ledger_visible_messages(..., for_runtime=True)`. This keeps business
metadata, branch selection, guidance and history-seed filtering while skipping
timeline, transcript, turn-item and header enrichment. Runtime and display cache
entries are isolated by project, revision and purpose. Detail DTOs and successful
dataset capture retain the complete display projection; canonical model history
continues to come from the Journal context assembler. A stop acknowledgement is
not terminal settlement, and stop observations record their location as
`checkpoint` alongside the canonical `stage` name.

Ordinary detail projection skips WorkRun task enrichment when no task-tool-backed
active task consumes it. Idle cleanup checks the active index it can actually
release; legacy ownerless entries retain matching-history recovery. WorkRun
lookup returns an exact/local match before reading the global index or recent
history, retaining the history fallback for cross-process recovery and task
enrichment. These reads do not create a second lifecycle authority.

Submit acceptance, context assembly, result persistence and detail reads each
reuse `snapshot_formal_workspace_paths` for the duration of that bounded call.
Formal storage routing refreshes on the next call; sandbox selection, seeding
and containment checks retain per-path behavior. No scope spans the full turn
worker or an SSE connection.

`session_service.py` remains the **public import facade** for routes and other services
(`from core.web.services.session_service import ...`). New hot-path logic should land in
this package and be re-exported from the facade when it is part of the public API.

Historical structure/optimization notes (non-authoritative): `docs/archive/plans/2026-06-07/`.

## 单次自主执行

用户在普通原生会话直接输入“自主执行：修复登录并运行回归测试”，可让本条消息在同一执行回合内自动续接。也支持半角冒号。该前缀只读取用户原文开头，不能由引用、附件、工具输出或 Agent 收件箱开启。显式关闭优先，原工具权限、预算、停止、等待用户和连续无进展保护仍然生效。下一条消息不继承本次选择。

收到代码改动后，已授权的自动续接会跟踪最近改动以后的检查记录。仅口头声明通过不能消除待验证状态。验证受阻时应说明原因并返回 blocked 或 needs_input。该记录仅覆盖本次循环内可识别的修改和检查，不证明测试覆盖、部署或设备验收。通过 Shell 直接写文件且没有改动记录时无法自动识别。

## 30-second routing (edit here first)

| You are changing… | Open first |
|-------------------|------------|
| Submit / guidance / edit-resubmit | `submit.py` |
| Optional stopped-turn continuation snapshot guard | `continuation.py` (inside `submit.py` admission lock) |
| Failed native Turn CAS retry / cross-process admission | `retry.py` + `admission_lock.py` |
| Session plan / build / edit / yolo mode | `collaboration_mode.py` |
| Trusted plugin proactive turn without a user message | `proactive.py` |
| Turn schedule / executor handoff | `schedule.py` |
| Run turn / continuation loop | `worker.py` |
| Stream capture / UI batching | `stream_capture.py` |
| Persist turn result / failure | `persist.py` |
| List/detail DTO projection | `projection.py` |
| SSE publish / assistant_delta | `publish.py` |
| Stop / interrupt turn | `control.py` |
| Agent purge/archive/child/inbox/cli | `agent_sessions.py` |
| Create/select session / index repair | `conversation_index.py` |
| List cache / prewarm | `list_cache.py` + `session_ops.py` |
| SQLite session catalog reconcile | `catalog_bridge.py` |
| Live session directory store (ConversationStore) | `directory_runtime.py` + `directory_bridge.py` |
| Live overlay / checkpoint | `live_output.py` + `live_output_write.py` |
| Timeline / tool normalize | `timeline.py` |
| Turn errors / work-runs / review | `turn_diagnostics.py` |
| Agent bind / prompt snapshot / LLM slot | `agent_runtime.py` |
| Image store/resolve | `image_attachments.py` |
| Session runtime-scene events | `events.py` |
| Title / reasoning / prewarm / ops helpers | `session_ops.py` |
| Failure signals / visible reply / image-retry cues | `signals_format.py` |
| Running state / workspace / codex / SC bridge glue | `runtime_glue.py` |
| Public import surface only | `../session_service.py` (prefer re-export, not new business bodies) |

Product flow map: `docs/agents/conversation-flow-map.md`. Structure awareness (soft): `docs/standards/development-standard.md` §8.3.

## Stop and queue admission

The native stop primitive uses the same project/session admission lock as
submit and queue drain. The plain `/stop` route requests `freeze_queue=True`:
the target identity is validated and the durable queue hold is written before
the worker receives its stop signal. Drain rechecks that hold after acquiring
admission. Send-now and internal lifecycle stops retain their own queue policy.
An explicit target never becomes a wildcard cancellation while the session is
idle. Failed-submit cleanup releases only its own turn controller, even if a
queued successor has already been admitted.

Stop never recreates a random turn from a stale running read. An idle stale
target cannot install a queue hold. Missing-controller recovery captures a
strict native Journal cursor before publishing the controller, then rechecks
the active turn. An unreadable Journal leaves recovery untouched and retryable.
Delayed interrupted-snapshot persistence
also takes admission: once a newer native user message or turn-start marker
exists, it closes only the old turn's Journal and WorkRun, verifies the Journal
receipt, and leaves the successor's common state and live output intact.

The `/messages` user entry marks an explicit resume intent. A newly admitted
raw user message clears the previously observed hold only after its Journal
write succeeds. Machine submissions, idempotent replay and rejected admission
do not resume the queue. Stop ACK remains nonterminal; native persistence and
the worker snapshot settle the turn.

Context prefetch producers may repair organization data. Stop still drains
non-cancellable producers before a terminal receipt; dropping their threads
would leave writes running after the turn claims to have stopped.

## Model parameter acceptance

Opening a sealed read-only session through `/select` returns its existing detail without repairing metadata, saving the session, or changing the last-viewed pointer. Writable sessions retain their existing selection behavior. Archiving and all write-admission checks remain unchanged. The frontend waits for the selected session's authoritative writable detail before requesting model or budget parameters; read-only history omits the parameter editor.

The composer shows the Agent's bound dialogue model. Parameter edits write only
that Agent's current model entry; they never change the binding or shared model
library. `turn_model_parameters.py` freezes model identity, context window,
reasoning effort and Agent configuration revision when the server accepts a new
user submission. The worker uses this private snapshot for the entire turn.

| Action | Parameters used |
| --- | --- |
| New send after a successful parameter save | Current Agent/model parameters at acceptance |
| Running turn, tool follow-up, automatic continuation or provider retry | Accepted turn parameters |
| Queue, pause/resume, reorder or send-now | Original queue admission snapshot |
| Guidance inserted into the running turn | Running turn parameters |
| Guidance retargeted to the next-turn queue | Snapshot at queue admission |
| Manual failed-answer retry, regenerate or edit-resubmit | Current parameters, captured as a new submission |
| Same `clientSubmissionId` resent after a transport failure | Existing accepted submission; no second turn or new snapshot |
| Confirmed failed queued submission explicitly retried | Current parameters with a new dispatch identity |

Queue entries persist `modelParameters`; accepted user journal metadata records
the same bounded scalar snapshot. These are execution evidence, not writers of
Agent defaults. Configuration revisions prevent a stale parameter editor from
writing after the Agent or its model binding changes. UI submission actions wait
for an in-flight parameter save to settle; unsuccessful saves retain the prior
effective values. A smaller window constrains future prompt assembly and the
existing compression policy without deleting conversation history.

## Safe failed-turn retry

`POST /api/sessions/{id}/messages/retry` is additive; manual `/messages/regenerate`
retains its supersede behavior within the owning backend. Retry requires all of
`clientSubmissionId`, `expectedTurnId`, `expectedHeadId`, `expectedLedgerSeq`,
`expectedAgentId`, and stable `baseMessageId` (not a positional message id).
The head and ledger watermark come from the same detail snapshot; the expected
Turn is its current native failed Turn. A changed watermark also rejects head
A→B→A, new admissions, and other intervening journal changes. Startup-resume
failures may reference their proven original user anchor; synthetic resume text
is never replayed as the business request.

Only an ordinary, mutable Session with a native `turn_failed`, the exact current
user anchor, and no open Turn, active WorkRun, or queued item is accepted.
Companion and virtual-human bindings are rejected. Under the project/session
cross-process admission lock, retry holds the existing chat-state transaction
through validation and running/WorkRun/branch preparation. Queue drain holds
admission from claim through dispatch/settlement; a starting row cannot be
withdrawn. Machine notices use the existing chat-state transaction and remain
ordered without introducing an inverse admission lock dependency.

An identical key and fingerprint replays the Journal user-event receipt before
checking current state, even after later Turns. Different expectations with the
same key return 422; stale/busy preconditions return 409 without changing Session
state or Journal. Missing/invalid inputs return 422, missing Session 404. Accepted
responses return 202 full detail plus typed `retryReceipt` with `turnId`,
`clientSubmissionId`, `journalEventId`, and `journalSequence`; this identifies
the accepted Turn independently of the current detail. Branch events remain
`operation="regenerate"`, preserving the native fold and sole transcript.

Admission reads durable WorkRuns so another backend cannot overwrite a running
Turn with a normal submit, regenerate, or head switch.
Trusted startup `hot_restart_resume` retains its existing stale-run recovery
path. Retry captures current model parameters and preserves attachments and
references through the existing resubmit path. Automatic recovery coordinator
and frontend retry controls are not connected to this endpoint here.

## Ownership map (claim scopes)

| Task type | Prefer these files | Avoid |
|-----------|-------------------|--------|
| Session list index cache / prewarm signatures | `list_cache.py` | stream capture, agent turn |
| Session catalog source projection / reconcile | `catalog_bridge.py` | canonical writes, HTTP DTO projection |
| Live session directory (SQLite control plane) | `directory_runtime.py`, `directory_bridge.py` | turn journal transcript, Agent config authority; list/query wait at most `LIST_QUERY_STARTUP_WAIT_SECONDS` (currently 1.5s) during startup, return an empty result if still starting, and do not fall back to `chat_state`; default list hides `team_agent` / `team_private` unless experiment-bound; visible personal Agent stubs are merged from `directSessionId` |
| Live output checkpoint / recovery state | `live_output.py` | submit validation, stream publish |
| Conversation events cache, ledger seq helpers | `journal_bridge.py` | LLM invoke, live recovery reconcile |
| `submit_session_message*` / guidance / edit-resubmit entry | `submit.py` | team workflow orchestration, worker loop |
| First-party plugin proactive admission / revision-fence cancellation | `proactive.py` | user-message persistence, a second executor, arbitrary plugin sources |
| Turn queue / schedule / executor handoff | `schedule.py` | candidate store, full worker loop |
| `_run_session_turn` / continuation loop | `worker.py` | team SC search, SSE transport |
| UI stream to journal / live_output batching | `stream_capture.py` | list cache, SSE transport publish |
| Persist turn outcome / final assistant + turn_* | `persist.py` | agent directory CRUD, SSE transport |
| Session detail/list DTO projection | `projection.py` | SSE transport publish |
| SSE `assistant_delta` / `session_detail` publish | `publish.py` | DTO projection builders |
| Stop / interrupt turn control | `control.py` | agent purge/archive |
| Agent session purge/archive/child/inbox/cli lifecycle | `agent_sessions.py` | list/detail projection |
| Conversation/agent index create/repair/metadata | `conversation_index.py` | SSE publish |
| Live-output write / checkpoint bridge | `live_output_write.py` | pure store in `live_output.py` |
| Timeline / tool / mental-snapshot normalizers | `timeline.py` | turn diagnostics |
| Turn errors / work-runs / review / ledger reconcile | `turn_diagnostics.py` | timeline normalizers |
| Agent binding / prompt snapshot / LLM runtime | `agent_runtime.py` | image store |
| Context segment / provider cache estimation | `cache_context.py` | agent binding |
| Image artifact / attachment store-resolve | `image_attachments.py` | agent image-input policy |
| Runtime-scene session event logging | `events.py` | session ops/update helpers |
| Session update / prewarm / transcript / repair ops | `session_ops.py` | pure event recorders |
| Failure signals / reply format / image-retry cues / cache metadata | `signals_format.py` | submit worker hot path |
| Agent/team/workspace / running state / codex / SC bridges | `runtime_glue.py` | lifecycle serializers |
| Residual helpers | `../session_service.py` (facade remainder: lifecycle serializers) | new mega public APIs on facade |
| Public HTTP-facing API surface | `../session_service.py` (facade) | bypassing re-exports |

## Flow map to modules

| Flow map step | Owner |
|---------------|--------|
| POST messages / Prefer async | `submit.py` |
| turn_started / user_message journal | submit + `journal_bridge.py` |
| schedule background turn | `schedule.py` |
| run turn / create agent | `worker.py` |
| UI stream capture | `stream_capture.py` |
| persist assistant_message / turn_* | `persist.py` |
| list/detail index cache | `list_cache.py` |
| live output checkpoint | `live_output.py` |
| SSE `assistant_delta` / `session_detail` publish | `publish.py` |
| detail/list DTO projection | `projection.py` |

Session parameter GETs resolve the binding once without waiting for the
directory write or touching an existing row's recency. Both views read the
repaired registry's parameter snapshot. The current model and menu share
one candidate list. Mutation and execution callers retain synchronous ensure.

The answer batcher publishes the first sanitized text immediately. Subsequent
callbacks publish at 24 pending characters or 30 ms since the previous publish.
This is a callback-driven window, with explicit flush on completion and segment
boundaries. Thought batching follows its own thresholds.

## Sole-owner rules

1. **One schedule/worker path** for a session turn — do not add a second executor that runs `run_single_turn` for the same session family.
2. **`turn_journal` / conversation ledger** is the durable fact source; SSE is transport.
3. Do not open a second session EventSource protocol; stream ownership stays on `stream_session_events` + capture pipeline.
4. Do not change journal event type strings or SSE event names in mechanical splits.
5. Prefer re-export from `session_service.py` over updating every importer until a later import-migration stage.

## 链路诊断约定

- 提交阶段将受管的 `trace_context_carrier` 透传到 `scheduled` / `accepted` / `started` 事件；worker 进入线程池后创建 child span，并在整个 turn 生命周期内绑定，生命周期与子包日志因此可用 `traceId`、`spanId`、`parentSpanId`、`requestId` 串联。
- SSE 连接记录 `session.stream.opened`、`session.stream.failed`、`session.stream.closed`，使用同一个 `streamConnectionId`，并保留 transport、initial mode、持续时间、发送事件数、心跳数和受控 `errorType`；不改变既有 SSE event 名称或 payload。
- conversation ledger 只在 `turn_completed` / `turn_failed` / `turn_interrupted` 完成 `fsync` 后记录 `conversation.ledger.terminal_committed`，携带 sequence、eventId、耗时和 durability；普通 append 不记录成功事件。append 失败只保留异常类型和消息长度，不记录异常正文。
- 诊断字段只记录边界元数据，不记录完整 Prompt、响应正文或异常消息；高频健康事件仍由既有采样/节流策略控制。
- Session directory 启动阶段使用 `session_directory.runtime.stage.<stage>.started/finished` 事件，固定阶段名覆盖 ConversationStore 导入、路径解析、旧 store 关闭、构造、open/publish、Agent 导入、legacy migration 和 direct-session restore。字段仅含 `stage`、`generation`、`durationMs` 与可选 `errorType`；失败收口事件可附 `cleanupErrorType`，不记录路径、会话内容或异常正文。open/publish 前失败会结束当前 generation 并唤醒等待者；open/publish 后的 best-effort 步骤保持现有 `degraded` 语义。

## Extraction progress

### Stage 2 closed (hot path)

| Module | ~LOC | Role |
|--------|------|------|
| `list_cache.py` | ~258 | list index signature + inflight cache |
| `live_output.py` | ~288 | live state store + checkpoint I/O |
| `journal_bridge.py` | ~238 | events cache + append + ledger seq |
| `submit.py` | ~916 | message / guidance / edit-resubmit entry |
| `schedule.py` | ~313 | queue / executor handoff / external slot |
| `stream_capture.py` | ~1179 | UI capture + batching + hooks |
| `worker.py` | ~1288 | run turn + continuation loop |
| `persist.py` | ~1001 | turn result / failure / terminal fallback |

### Service optimization Phase 3 (projection + publish)

| Module | ~LOC | Role |
|--------|------|------|
| `publish.py` | ~0.8k | SSE stream + detail/delta publish + queue coalesce |
| `projection.py` | ~3.1k | list/detail DTO + summary/cache composition builders |

### Service optimization Phase 4 (control + agent sessions)

| Module | ~LOC | Role |
|--------|------|------|
| `control.py` | ~0.35k | stop/interrupt turn + paused/stopped result builders |
| `agent_sessions.py` | ~3.2k | purge/archive/delete/reset, child sessions, inbox wake, CLI lifecycle |
| `session_service.py` facade (after Phase 4) | ~13.4k total lines | re-exports + remaining shared helpers |

### Service optimization Phase 7 (conversation index + live write)

| Module | ~LOC | Role |
|--------|------|------|
| `conversation_index.py` | ~1.8k | create/select/query session, agent metadata, index repair |
| `live_output_write.py` | ~0.7k | set live overlay + checkpoint bridge |
| `session_service.py` facade (after Phase 7) | ~11.1k total lines | re-exports + residual helpers |

### Service optimization Phase 8 (timeline + turn diagnostics)

| Module | ~LOC | Role |
|--------|------|------|
| `timeline.py` | ~1.1k | preflight, tool/feedback normalize, mental snapshot, assistant timeline |
| `turn_diagnostics.py` | ~1.7k | turn errors, work-runs, review candidates, ledger reconcile, SC post-turn bridge |
| `session_service.py` facade (after Phase 8) | ~8.5k total lines | re-exports + residual helpers |

### Service optimization Phase 9 (agent runtime / cache / image)

| Module | ~LOC | Role |
|--------|------|------|
| `agent_runtime.py` | ~1.1k | acquire agent, prompt snapshot, binding recovery, LLM diagnostics |
| `cache_context.py` | ~0.4k | context segments + provider cache estimation |
| `image_attachments.py` | ~0.5k | image artifact store/resolve + LLM attachments |
| `session_service.py` facade (after Phase 9) | ~6.8k total lines | re-exports + residual event/logging glue |

### Service optimization Phase 10 (events + session ops)

| Module | ~LOC | Role |
|--------|------|------|
| `events.py` | ~0.7k | list/query/prewarm/turn lifecycle/skill/delete/guidance runtime-scene events |
| `session_ops.py` | ~1.4k | update session/title/reasoning, prewarm, message builders, codex transcript, repair |
| `session_service.py` facade (after Phase 10) | ~4.8k total lines | re-exports + thinner residual glue |

**Stage 2 exit (met):** hot-path claims for submit → schedule → capture → worker → persist.

**Phase 3–10 exit:** projection/publish/control/lifecycle/index/live/timeline/turn/agent-runtime/cache/image/events/ops claimable.

**Still deferred:**

- Full facade slim to re-exports only (remaining shared constants/types/glue).
- Late-bind removal.
- Secondary gods (`runtime_scene`, `agent_directory`).

## Related

- Routes: `core/web/routes/sessions.py`
- Domain: `core/chat/*` (ledger, context assembler)
- Agent turn: `agent.py`
- Conversation map: `docs/agents/conversation-flow-map.md`
- Historical plans: `docs/archive/plans/2026-06-07/`


### Service optimization Phase 16 (signals + runtime glue)

| Module | ~LOC | Role |
|--------|------|------|
| `signals_format.py` | ~1.6k | failure signals, history/reply, image-retry, cache metadata |
| `runtime_glue.py` | ~2.4k | agent/team/workspace, running state, codex/SC bridges |
| `session_service.py` facade (after Phase 16) | ~1.4k | re-exports + lifecycle serializers only |
