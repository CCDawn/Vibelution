# Chat route modules (`web/src/routes/chat`)

Agent-oriented map for Chat workbench development. Prefer editing a **module** over the workbench shell when possible.

## Task center and checklist continuation

The center tab opens the lazy session browser. It joins visible sessions to the same pending-work query as notifications, using Agent, session and settled Turn identity. The journal receipt carries counts only. New turns record the unfinished count of the last successful checklist snapshot. Older turns can still be resumed in the original chat if the list is present.

The latest settled checklist can fill an empty, editable composer. Existing drafts, queued work, attachments and active turns block that action. Sending requires a separate user action. A completed turn is not proof of goal acceptance.

## Entry (R01)

| Path | Role |
|------|------|
| `web/src/routes/ChatCodingRoute.tsx` | **Thin re-export only** (router/layout import path) |
| `web/src/routes/chat/ChatCodingRouteWorkbench.tsx` | Workbench implementation shell (still thick; do not grow without extract) |

```text
ChatCodingRoute.tsx → re-export ChatCodingRouteWorkbench
```

## Route selection authority (ADR 0009)

The committed React Router URL is the **single authority** for the current
Chat surface. Rules:

- Only `useChatRouteSelection.ts` writes Chat routes:
  `openSession` / `openRoom` / `openProjectBus` / `canonicalizeBareRoute` /
  `replaceIfStillViewing`. No other module may build `/chat?session=` or
  `/chat?room=` navigation, call `window.history.pushState/replaceState`, or
  store an active session in Zustand/local state.
- `chatSelectionProjection.ts` owns the `ChatRouteSelection` discriminated
  union (`session` / `room` / `project_bus` / `bare` / `invalid`) and the pure
  serialize/compare helpers; `activeSessionId` / `activeGroupRoomId` are
  derived locally from the route only.
- Finance navigation stays on `/finance` by default. Analyst-session links use
  `openSession(id, { surface: "chat" })` to enter ordinary Chat without relaxing
  the financial assistant's Agent/Session binding guard.
- Async lifecycle results (create temp→real, delete, archive, clear history,
  group create/delete, late `/select`) must compare-and-swap via
  `replaceIfStillViewing`; a user who already navigated away keeps their page
  and only caches are updated.
- Explicit missing/archived session URLs stay put and render the unavailable
  surface; bare `/chat` canonicalizes once per `location.key` from
  localStorage → server pointer → first visible session.
- `chatWorkbenchStore` keeps per-session workspaces only (tabs, draft). Machine
  gates: `chatRouteWriteBoundary.test.ts`, `useChatRouteSelection.test.tsx`,
  `useChatSessionSelection.test.tsx`, `AppShellNavigationTelemetry.test.ts`.

## Edit acknowledgement

Both HTTP success and a confirmed acceptance readback retire the submitted
edit. A later keystroke, including retyping the same text, owns the live
draft, its workbench mirror and reload persistence. An unconfirmed failure
keeps the edit available for retry.

## Session directory and stream activation

Build the visible list and its ID lookup from the first eligible occurrence of
each session. In the task center, search and counts cover all loaded rows.
Only the cards are rendered in batches, with a keyboard-accessible continuation.
When a route and its permission to connect change together, let the stream
owner attach before evaluating whether a reconnect is needed.

For more than 48 ungrouped sessions, the horizontal strip uses 200 px slots
and renders the viewport plus four neighbours on each side. Keep the active
tab, keyboard endpoints and interaction targets mounted. Navigation, ordering
and accessibility positions use the full navigable list. Shrinking the rail
keeps a previously visible selection in view without undoing manual browsing.

## Background task views

The transcript requests active tasks only. The side panel and task center request
both active tasks and a page of history. Keep the status filter in the list key
because the same registry revision covers all three views, even when one
response omits the history bucket.

## Stop and guidance intent

Native snapshots own execution and terminal state. The client stopping patch
is request-scoped intent: a failed or cancelled local request must explicitly
withdraw only its own patch without bypassing snapshot ordering. Production
QueryClient structural sharing is part of this contract and must be enabled
in rollback tests. A running snapshot cannot erase an accepted stop intent.

Guidance transport success does not establish delivery. Consumers check
`guidanceDelivery`; a dropped insert retains the original queued message and
the submitted draft/attachments for retry, without replacing newer edits.
Queue removal follows a confirmed delivery receipt. Optimistic message cleanup
also removes the exact identity from sticky paint caches. If the POST response is
lost, check the session cache and at most one bounded detail read for the
same `steer:<clientSubmissionId>` on a committed guidance message or queued
user row. Never replay a write or treat a local preview as proof. An older
turn's receipt can acknowledge delivery without replacing the current turn.

Queue freshness is independent of transcript sequence. A late guidance or
delete failure must not restore a row already retired by native queue state;
uncertain membership is rechecked through the existing scoped queue reader.
Submitted attachment/reference consumption belongs to mutation-level
settlement, so another request replacing the observer cannot skip cleanup.

## Native-session startup measurements

`startup_data_ready` retains its existing meaning: the initial session catalog
and authoritative transcript data are ready. It does not imply that the lazy
conversation surface or composer has mounted.

`useChatStartupPresentation` observes the existing native-session DOM identity
without mounting, focusing or editing the conversation. After two animation-frame
callbacks, it reports `startup_transcript_presented` for a visible transcript row
(or a loaded empty session) and `startup_composer_ready` for a visible, enabled,
editable textarea that passes a center-point hit test. Hidden windows, loading
placeholders, unrelated sessions and read-only surfaces cannot complete it.
This observes a DOM rendering opportunity, not GPU scan-out or an actual keystroke.

`app/chatStartupMetrics.ts` joins those facts with data readiness and emits
`browser.chat_route.startup_interactive` once for the first native session target
in the document. All events carry `measurementVersion`, `pageInstanceId`,
`navigationTimeOriginMs` and `sessionId`; observations from later sessions or other
documents must not be combined. `interactiveMs` is the maximum of `dataReadyMs`,
`transcriptPresentedMs` and `composerReadyMs`, measured from navigation time origin.
`dataReadyToInteractiveMs` exposes the previously unmeasured presentation gap.
Missing facts stay missing; errors or deadlines must never be converted to success.
The same timestamps are available as native `performance` marks under
`vibelution.chat.startup.{data_ready,transcript_presented,composer_ready,interactive}`
so browser probes do not depend on telemetry upload or log-flush latency.

For full startup, correlate that document's navigation time origin with the
verified Launcher request/process timestamps. Report whether the Electron shell
was fresh or reused. First-token latency and optional background readiness are
separate measurements.

## Ownership map (claim scopes)

| Task type | Prefer these files | Avoid |
|-----------|-------------------|--------|
| CLI terminal tabs / lifecycle | `cliAgentRunModel.ts`, `useChatCliAgentTerminal.ts`, `CliAgentRunTerminalPanel.tsx` | composer submit |
| Cache / token donut pure math | `sessionCacheComposition.ts`, `chatCacheDetailModel.ts`, `useChatCacheDetailDialog.ts`, `CacheDetailDialog.tsx`, `TokenCoreStatusPanel.tsx` | stream apply |
| Token status metrics (cache/input/compression/speed) | `chatTokenStatusModel.ts`, `TokenCoreStatusPanel.tsx` | stream apply |
| Tool approval copy | `toolApprovalLabels.ts`, `ChatToolApprovalDialog.tsx` | left rail JSX |
| Submit telemetry fields | `chatSubmitTelemetry.ts` | layout resize |
| Composer draft/attachments/submit pure helpers | `chatComposerSubmitModel.ts` | stream apply, dual EventSource |
| Running-turn follow-up queue | `../components/conversation/composerFollowupQueueModel.ts` + `ConversationFollowupQueueBar.tsx` | edit-resubmit, stream apply |
| Composer turn mutations + submit actions | `useChatComposerSubmit.ts` | session EventSource ownership |
| Session stream connect/grace pure helpers | `chatSessionStreamConnect.ts` | opening EventSource |
| Direct session detail SSE (sole EventSource) | `useSessionDetailStream.ts` | second session EventSource, group stream |
| Desktop conversation completion notifications | `../chatDesktopNotifications.ts` + `useDesktopConversationAttention.ts` | second EventSource, backend Windows APIs |
| Group room SSE (sole EventSource) | `useGroupRoomStream.ts` | second group EventSource, session stream |
| Catalog / secondary queries (runtime·pet·index·teams·skills·rooms) | `useChatWorkbenchCatalogQueries.ts` | session detail SSE, composer submit |
| Session select / URL / bootstrap | `useChatSessionSelection.ts` (committed-route preference sync) | EventSource ownership || Session detail window / ledger / conversation merge | `chatSessionDetailHelpers.ts` | stream EventSource |
| Labels / avatar / group message presentation | `chatRoutePresentation.tsx` | mutations / stream |
| Session catalog / tabs | `useChatVisibleSessionCatalog.ts` · `chatVisibleSessionCatalogModel.ts` · `useChatAgentSessionTabs.ts` | stream, confirm |
| Agent directory maps / @mention avatars | `useChatAgentDirectoryMaps.ts` · `chatAgentDirectoryMaps.ts` | stream, confirm |
| Index loading + session context-menu flags | `useChatIndexDerivedState.ts` | stream, mutations |
| Group room chrome / team linkage | `useChatGroupRoomChromeModel.ts` · `chatGroupTeamLinkageModel.ts` | stream, route writes |
| Left pane | `ChatConversationIndexPanel.tsx` selects the Agent directory or `ArchivedSessionRail.tsx` | stream apply, session selection |
| Archive search, order and date grouping | `ArchivedSessionRail.tsx` · `archivedSessionRailModel.ts` | live session query key, Agent order |
| Danger confirm dialogs | `useChatWorkbenchConfirmDialog.ts` | mutation implementations |
| Session detail mutations (reasoning/history/tool/pet) | `useChatSessionDetailMutations.ts` | EventSource, lifecycle |
| Workspace UI action handlers | `useChatWorkspaceActions.ts` | EventSource, JSX render |
| Group message / @mention presentation | `ChatGroupMessagePresentation.tsx` | mutations |
| Group / project-bus center surface | `ChatGroupCenterSurface.tsx` | stream EventSource, left rail |
| CLI terminal mount stack | `ChatCliAgentTerminalStack.tsx` | stream EventSource |
| Session surface / skill / mental / pet / tabs pure models | `chatSessionSurfaceModel.ts` | stream EventSource |
| Session rename + context menu | `useChatSessionRenameMenu.ts` | stream |
| Composer bridge UI | `ChatConversationComposerBridge.tsx` | CLI model |
| Center workspace shell | `ChatSessionWorkspacePanel.tsx` | index rail |
| Layout width math | `chatCodingRouteViewModel.ts` | session protocol |
| Shell layout / resize / responsive panes | `useChatWorkbenchLayout.ts` | stream/submit |
| Left index / new Agent / group / system entry UI | `ChatConversationIndexRail.tsx` | stream/submit |
| Right status / run modes / token / pet / group settings | `ChatStatusRail.tsx` | left index, stream apply |
| Orchestration / wiring only | `ChatCodingRouteWorkbench.tsx` (prefer extract first) | thin entry `ChatCodingRoute.tsx` |

## Phase A (done)

Pure helpers extracted from `ChatCodingRoute.tsx`:

- `cliAgentRunModel.ts` — CLI run views, lifecycle, terminal input rules
- `sessionCacheComposition.ts` — cache donut segment geometry
- `toolApprovalLabels.ts` — governance tool display labels
- `chatSubmitTelemetry.ts` — submit browser telemetry fields

## Phase B (done)

- `ChatConversationIndexRail.tsx` — left conversation index pane (tabs, member status, new Agent/group, system entry)

## Phase C (done)

- Right status pane retired (group profile moved to the group center surface header, diagnostics into the cache detail dialog, control signals into the runtime notice stack, companion/pet removed); the right slot now only mounts `../companions/CompanionLifeRail.tsx` in virtual-human mode.

## Phase D (done)

- `useChatWorkbenchLayout.ts` — panel widths, resize drag/keyboard, responsive collapse/overlay, layout CSS vars/class names
- `chatComposerSubmitModel.ts` — composer draft/attachment/reference pure helpers, image classify, submit guards, mental-model toggle storage, optimistic turn id
- `chatSubmittedAttachmentPreviews.ts` — submission-owned local previews; composer cleanup cannot revoke them, and authoritative message replacement or session cache removal releases them
- `useChatComposerSubmit.ts` — `useChatComposerTurnMutations` (submit/edit/stop/guidance) + `useChatComposerSubmitActions` (handlers/upload pipeline); accepted-submit projection readback lives in `chatSubmitAcceptanceReadback.ts`; no second EventSource
  Ordinary submit success removes only references in its submitted snapshot; references added or re-quoted while pending remain in the next draft.

## Phase E (done for structure ROI)

Historical plan (archived): `docs/archive/superpowers/plans/2026-07-19-chat-coding-route-stream-selection-split.md`

- **E1–E4i done:** stream selection split, workspace hooks, surface models, center surfaces
- **D2 (ROI queue):** `conversationFeedbackStatusPresentation.ts` — feedback status placeholder pure boundary for `ConversationView` (projection vs shell)

## Phase F (R01c — Gate 3 done)

- **F1 done:** `useChatWorkbenchCatalogQueries.ts` — runtime/pet/config/session-index/conversations/teams/agents/skills/chat-room catalog + expanded agent detail queries
- **F2 done:** `useChatToolApprovalBridge.ts` (governance & session tool approval), `useChatComposerBridgeState.ts` (composer draft, follow-up queue & bridge state), `useChatGroupRoomViewModel.ts` (group room identity, candidate agents & modes). Index tree JSX stays in the workbench until a typed owner can take it without a fat prop dump.
- **F3 done (Gate 3):** `useChatGroupDraftState` + `chatGroupRoomActionModel` own group composer/manage drafts and action flags; `useChatWorkbenchContextMenus` owns session/agent menu chrome; `useChatConversationIndexChrome` owns the conversations / members tab; Agent create wizard open state lives in `useChatAgentDirectoryActions`; direct-session prefetch is wired through `useChatWorkspaceActions`. Shell remains `ChatSessionWorkbenchShell` → `VSessionWorkbenchPage` (`WORKBENCH_LAYOUT_IDS.chat`) with lazy secondary panels. **G3-3 closed without extra memoization** — no new render/interaction finding; `ChatCodingRouteWorkbench.updateDepth.test.tsx` remains the update-depth guard.
- **F4 (Wave 1-A):** `useChatWorkbenchConfirmDialog` owns danger confirm state + presentation (delete session/history, delete/reset group).
- **F4b (Wave 1-A cont.):** `useChatVisibleSessionCatalog` owns visible session merge/map + activity seen; `useChatAgentSessionTabs` owns per-agent tab query; the main directory keeps Agent creation order. Archive controls filter and order the loaded archive by archive date (fallback to last update for legacy rows) without re-querying the live directory. The workbench auto-loads every session-index page in the background (no load-more control).
- **F4c (Wave 1-A cont.):** `useChatGroupRoomChromeModel` owns team↔room linkage, group participant maps, expanded-agent detail sync, and group manage/delete/reset/stop disabled flags; pure linkage in `chatGroupTeamLinkageModel.ts`.
- **F4d (Wave 1-A alignment):** catalog/index pure boundaries — `chatVisibleSessionCatalogModel.ts`, `chatSessionIndexRailPresentation.ts`; hook exports trimmed to workbench-used fields.
- **F4e (Wave 1-A cont.):** `useChatAgentDirectoryMaps` owns Agent maps / mention targets / turn avatars; `useChatIndexDerivedState` owns conversation-index loading and session context-menu derived flags.

## Bundle note (secondary lazy)

`ChatCodingRoute` keeps these off the initial Chat chunk via `React.lazy` + conditional mount:

- `CliAgentRunTerminalPanel` (xterm graph)
- `AgentCreateWizardDialog` (create Agent modal)
- `CacheDetailDialog` / `SessionContextMenu`
- `LlmPayloadTracePanel` (from `ChatStatusRail` when trace present)

Do not re-add static imports of those modules into the Chat shell without a budget re-check.

## ConversationView boundary (D2 + M6)

Timeline message rendering lives under `web/src/components/conversation/`.
Prefer pure modules there over growing `ConversationView.tsx`.

**Full block map / 30-second routing:** `web/src/components/conversation/README.md` (M6).

| Task type | Prefer | Avoid |
|-----------|--------|--------|
| Feedback status placeholder / long-loop labels | `conversationFeedbackStatusPresentation.ts` | ConversationView JSX |
| Internal streaming status markers | `conversationInternalStatus.ts` | route shell |
| Operation groups / timeline rows | `agentMessageOperations.ts`, `agentMessageTimeline*.ts` | ChatCodingRoute |
| Virtual window / stick-bottom | `conversationHistoryWindow.ts`, `conversationTimelineFollowState.ts` | ChatCodingRoute |
| Stream EventSource ownership | `useSessionDetailStream.ts` / `useGroupRoomStream.ts` | ConversationView |

## Live load policy (P1/P5)

| Concern | Owner |
|---------|--------|
| When to open session SSE | `chatSessionStreamConnect.ts` + `useSessionDetailStream.ts` |
| Stop list/detail polling only when SSE is **open** | `chatLiveQueryPolicy.ts` (`sessionStreamConnected` / `groupStreamConnected`) |
| Session switch shell + cancel foreign detail fetches | `chatSessionDetailHelpers.ts` (`resolveSessionDetailPlaceholder`, `isForeignSessionDetailQueryKey`) |

Do not suppress polling on connect *intent* alone — wait for EventSource `onopen`.
Each validated `session_initial` triggers one canonical detail readback after subscription, covering terminal events between bootstrap capture and subscriber registration even while SSE owns polling.

## Perf program (scope A)

See `PERF_BASELINE.md` for F0 numbers and gaps.

| Phase | Status |
|---|---|
| F0 baseline | Done (`PERF_BASELINE.md`) |
| F1 soft chat preload (idle hover/focus, hard click) | Done in AppShell |
| F1 markdown / xterm lazy | Already in place (do not regress) |
| F2 expanded group agent polls honor SSE open | Done in ChatCodingRoute |
| F2 core session/list policy | Already in `chatLiveQueryPolicy` |
| R1 secondary chrome polls | `chatSecondaryPollPolicy` — runtime 20s / pet 30s / teams gated / project bus 8s |

## Next (planned)

- Prefer chunk wins over further pure LOC grind on `ChatCodingRoute` (already hook/panel split; Gate 3 closed)
- ConversationView block map is documented (M6); further pure extracts only when claimability requires it
- Target `ChatCodingRoute` toward ~800–1500 LOC only when a concrete claim needs it
- Agents structure M1–M3 and Teams/Evolution M4–M5 are on local main; see lane READMEs

## Hand-test substitutes

Prefer automated substitutes over manual click smoke when validating Chat split work:

```bash
npm --prefix web test -- --run src/routes/chat/chatHandTestSubstitute.test.ts src/routes/chat/ChatGroupCenterSurface.test.tsx src/routes/chat/cliAgentRunModel.test.ts src/routes/chat/chatGroupRoomActionModel.test.ts
```

- `chatHandTestSubstitute.test.ts` — maps hand checklist to pure models, stream ownership, wiring contracts, and optional live `/api`+SSE probe when workbench is up
- `ChatGroupCenterSurface.test.tsx` — SSR markup for group/bus empty/active states
- `cliAgentRunModel.test.ts` — CLI tab id / close-active / tool-call run extraction

### Optional live chat probe

Set `VIBELUTION_WORKBENCH_BASE` to the HTTP(S) origin of an isolated workbench that already has a session. Run from the repository root with the variable set in the same shell.

```bash
npm --prefix web test -- --run src/routes/chat/chatHandTestSubstitute.test.ts
```

The probe uses the standard workbench client for the session list, detail and event stream. It checks that the first `session_initial` frame belongs to the selected session and closes the stream without sending a message. Leave the variable unset for offline runs.

## Rules

1. Do not open a second session stream; reuse existing stream controllers.
2. Do not change React Query key shapes in drive-by refactors.
3. Multi-line `VButton` cards use `contentLayout="plain"`.
4. Font tokens: `[font-size:var(--vui-font-*)]`, never `text-[var(--vui-font-*)]` as size.
