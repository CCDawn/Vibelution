# Teams modules (`web/src/routes/teams` + Team* panels)

Agent-oriented map for Teams workbench development. Prefer editing a **module** over growing `TeamsRoute.tsx` when possible.

## Task home

Open `/teams` to start a document review, research request or handoff. Examples only fill local inputs. Working drafts stay separate by team and scenario while switching inside the task workspace. Leaving that workspace or reloading clears unsent inputs.

- `generic/tasks/TeamTaskWorkspace.tsx` handles the task views, team picker, navigation and existing team settings. The full designer remains available via `teamWorkspace=flows`. Explicit conversation, research and legacy links retain their existing destinations.
- `taskModel.ts` binds the existing templates to stable per-team flow IDs. The first launch or explicit assignment save stores the definition. Incompatible customized flows open in the full designer.
- `useTaskWorkspace.ts` and the designer share definition and run queries. The server owns workflow revisions, execution, retries and approval. The detail page reads the latest matching native session and turn for each step, keeps past versions in the artifact dialog and downloads the current outputs as text.

## Cross-Agent handoff

Choose the handoff template in the generic team workspace. Provide a goal, permitted operations, shareable references and acceptance criteria. The lead delegates, a separate member delivers, and the lead reviews. References do not grant access. Reopen the run from its history to inspect the native artifacts before confirming.

A human step with `returnTo` can return work to the first of the two preceding Agent steps. A reason is required. Both steps run again in new sessions with their original owners. Earlier assignments remain intact. A missing current receipt blocks approval. This feature does not update research ledgers, grant tools or automate approval.

## Clarity P5–P0 roadmap (①–⑥)

| Item | Location | Rule |
| --- | --- | --- |
| ① Stage shell + composers | `ResearchStageWorkbenchShell` + `SourceCollectionComposer` / `ExperimentStageComposer` | Stage pages: `data-team-rail="hidden"`; only overview mounts team rail |
| F1 SC controller | `source-collection/createSourceCollectionController.tsx` | `TeamsRoute` must not define stage-advance or call `createSourceCollectionInjectRenderers` |
| F3 SC presentation split | `presentationCountText` + `presentationExtractionMetrics` + `presentationActionReadiness` + `presentationStepStates` | Prefer pure modules over editing the 2k-line hook body for copy/metrics/readiness |
| F4 Experiment controller | `createExperimentController.tsx` | Stage chrome/refresh via controller; primary surface uses it once per factory |
| ④ SC panels | `source-collection/ui/*` + remaining compatibility exports | Pack imports stay stable via `teamSourceCollectionPanels.ts` |
| ⑤ Overview/Canvas/Gate composers | `TeamsOverviewComposer` + `TeamsCanvasComposer` + `TeamsShellGateSurface` | Board/canvas/gate branches mount composers; do not re-inline `VCanvasWorkbenchPage` |
| TeamsRoute shell | `routes/TeamsRoute.tsx` re-export | Implementation: `teams/TeamsRouteWorkbench.tsx` |
| R1-a SC composition | `useTeamsScComposition.ts` | presentation + stage modules + controller |
| R1-b research surfaces | `createTeamsResearchSurfaces.ts` | workspace + primary + workflow render factories |
| R1-c shell frame | `renderTeamsShellFrame.tsx` | rail / toolbar / gate |
| R2-a SC bag passthrough | `TeamsRouteWorkbench` + `...scComposition` | no flat 100+ SC destructure into research surfaces |
| R2-b shell/overview bags | `teamsShellSurfaceModel` + `buildTeamWorkflowCandidatePreviewItems` + `buildSourceCollectionOverviewBag` | gate copy + candidate cards + SC overview stats |
| R2-c workbench model | `useTeamsWorkbenchModel.tsx` + thin `TeamsRouteWorkbench.tsx` | Workbench entry &lt;1200; body in model |
| R2-d catalog bootstrap | `useTeamsCatalogQueries.ts` | teams list / agent summary / bus + picker visibility; not team detail |
| R2-e selected team detail | `useTeamsSelectedTeamDetail.ts` | effectiveTeamId + detail query + kind flags + SC workspace selected |
| Workbench chrome | `teamsWorkbenchChrome.ts` | styles merge, rail/inspector panes, role/node/workflow tone helpers |
| Workflow resource demand | `teamWorkflowResourceDemand.ts` | pure candidates/graph/quality/stage-round enable gates |
| R2-g mutation bundle | `useTeamsMutationBundle.ts` | shell / workflow-start / experiment-loop / SC write mutations |
| Stage agent bindings | `researchStageAgentBindings.ts` | pure canvas/member role → stage binding table |
| R2-h research navigation | `createTeamsResearchNavigation.ts` | workspace view / team pick / shell mode URL sync |
| R2-i stage launch handlers | `createResearchStageLaunchHandlers.ts` | launch/primary/advance; late-bound SC canLaunch/pending |
| R2-j SC stage agent helpers | `createSourceCollectionStageAgentHelpers.ts` | stage agent chat routes + repair |
| Experiment pending flags | `buildExperimentWorkspacePendingFlags.ts` | pure team-scoped pending bags for experiment actions |
| R2-k SC stage surfaces | `composeSourceCollectionStageSurfaces.ts` | stage advance / modules / board chrome / controller after presentation |
| R2-l presentation effects | `source-collection/useSourceCollectionPresentationEffects.ts` | stage/search invalidation + candidate hygiene |
| R2-l list metrics pure | `source-collection/deriveSourceCollectionListMetrics.ts` | records/candidates/counts/loading flags |
| R2-m display labels pure | `source-collection/deriveSourceCollectionDisplayLabels.ts` | count text/labels + pending screening |
| R2-m downstream metrics | `source-collection/deriveSourceCollectionDownstreamMetrics.ts` | graph/memory/ingest pure counts |
| R2-m stage display surfaces | `source-collection/deriveSourceCollectionStageDisplaySurfaces.ts` | stage loading/state + extraction metric labels |
| R2-n selection presentation | `source-collection/deriveSourceCollectionSelectionPresentation.ts` | finding options / prompt-cache / search accepted / candidates |
| R2-o scComposition passthrough | `useTeamsScComposition.ts` | spread presentation + stage surfaces; no flat re-list |
| R2-o summary projection | `source-collection/deriveSourceCollectionSummaryProjection.ts` | summary/stage-cards/records pure |
| R2-o stage action helpers | `source-collection/createSourceCollectionStageActionHelpers.ts` | stage task label/readiness |
| R3 presentation entry | `useSourceCollectionPresentation.ts` → `useSourceCollectionPresentationCore.ts` | thin re-export; core still thick + `@ts-nocheck` |
| F3 action handlers | `source-collection/createSourceCollectionActionHandlers.ts` | `runSourceCollection*` / open/select/scroll live here; presentation only wires |
| F3 readiness/step metrics | `presentationActionReadiness` + `presentationStepStates` + `presentationExtractionMetrics` | copy/disable/step state edits go to pure modules |
| B1 HTTP package | `core/web/routes/team_workflows/` | Domain modules; shared `router`; URLs unchanged |
| B6 experiment_api | `team_workflow/experiment_api/{plan,hypothesis,smoke,full_run,knowledge}.py` | `experiment.py` re-exports only |

Contracts: `composers.contract.test.ts`, `source-collection/createSourceCollectionController.contract.test.ts`, `tests/test_team_workflow_facade_contract.py`.

## Ownership map (claim scopes)

| Task type | Prefer these files | Avoid |
|-----------|-------------------|--------|
| Canvas / known team ids / org layout pure data | `../TeamsRoute.canvasData.ts` | JSX panels |
| Research workspace views / deep links / labels | `researchWorkspaceModel.ts` | mutations, canvas drag |
| Overview primary CTA + stage handoff pure model | `researchPrimaryActionModel.ts` | TeamsRoute orchestration only |
| Overview surface composition (CTA → stages → advanced) | `ResearchOverviewSurface.tsx` | burying CTA under stage console |
| Overview primary CTA UI | `ResearchPrimaryActionBar.tsx` | mutations ownership |
| Overview advanced disclosure shell | (removed with Task 9; advanced dumps live in NodeInspector artifact views) | evidence/path dumps in hero |
| Design acceptance preview (static) | `web/research-overview-preview-standalone.html` + `design/research-overview-preview.*` | production routes |
| Process-flow single-page workspace preview (static) | 私密副本见桌面 `挑战杯/03-工程合同/` | production multi-page stage routes as primary nav; board/canvas dual shell as primary IA |
| Process-flow single-page workspace **PRD** | 私密副本见桌面 `挑战杯/03-工程合同/` | treating preview alone as implementation authority |
| Teams shell (toolbar team VSelect + left status rail + board/canvas) | `teamShellModel.ts` + `TeamShellStatusRail.tsx` + `TeamShellToolbar.tsx` + VUI `VBoardWorkbenchPage` / `VCanvasWorkbenchPage` | putting the team list back in the left rail; challenge-cup must not stack a second board toolbar — team switcher goes in `ResearchWorkflowToolbar` `leading` |
| Organization canvas surface | `TeamOrganizationCanvasSurface.tsx` | Reuse the existing communication-edge toggle in the compact home canvas; hiding edit tools must keep this view control reachable. |
| Canvas node binding inspector | `TeamNodeBindingPanel.tsx` | duplicating bind form in board/canvas |
| Read-only canvas inspector | `TeamCanvasReadOnlyInspector.tsx` | ad-hoc read-only blocks in route |
| Member recovery | `TeamConversationRail.tsx` → shell sync mutation / `TeamSettingsToolbarAction` | Missing sessions offer the existing room sync; stale members select that person and open the inline right-rail binding editor in ordinary home; other consumers retain the settings dialog. Existing permissions and busy/error states remain authoritative. |
| Team home views | `TeamHomeSurface.tsx` | Discussion is the default; `teamView=discussion/tasks/records/canvas` selects the main pane while `teamConversation` / `room` / `session` retain native conversation identity. Retained VTabs panels preserve drafts; React Activity suspends native Chat effects while hidden. Fixed responsibilities: left people, center display/native conversations, one right operations rail with no tabs. Records are read-only in center; revoke actions stay in the right rail. Round controls use existing start/stop callbacks; round status is not task completion. |
| Development tasks | `DevTeamTaskBoard.tsx` | Full-width main task view; real pending/in_progress/rework/completed states, role permissions and expectedRevision stay authoritative. Creation/edit forms disclose on demand; polling does not replace dirty edits. Status counts and owner selection filter locally while dependency choices retain the full task list. Dependency search/multiselect excludes the current task and preserves task IDs. Cards keep title then ID inline, with status/selection at the top; `renderWorkspace` composes read-only cards and right-rail operations from one controller without portals. Selected editors keep drafts across center-view/filter changes; owner and acting identity show name plus role. |
| Organization inspector sections | `TeamInspectorTabs.tsx` | Legacy/non-home consumers may use these tabs; ordinary home no longer mounts them. Optional task slot remains available to other consumers. VTabs retain section drafts. |
| Team discussion + broadcast | `TeamCommunicationPanel.tsx` | duplicating task/broadcast JSX in board/canvas shells |
| Research workflow stage host | `TeamResearchWorkflowPanelHost.tsx` + `renderResearchWorkflowModules` in `TeamsRoute` | inlining workflow section chrome / stage modules twice in board+canvas |
| Board primary overview/launcher | `TeamResearchBoardPrimarySurface.tsx` | board fill loading/empty/ready + launcher branch buried in route return |
| Shared inspector tail | `renderTeamsInspectorSharedPanels` in `TeamsRoute` | duplicating bind/AI-search/workflow/communication stack on board+canvas |
| Stage launcher prop bags | `researchStageLauncherProps.ts` + `TeamResearchStageLauncherPanel` | flat 60-key injection spray from TeamsRoute |
| Research workflow stage modules | `TeamResearchWorkflowStageModules.tsx` | SC/coordination/ingestion/graph/candidates JSX inlined in TeamsRoute |
| SC storage open inject | `TeamSourceCollectionStorageActionsInject.tsx` | storage action target list + labels in route |
| SC search brief + project reset shell | `TeamSourceCollectionSearchBriefShell.tsx` | reset surface + search brief start form in route |
| SC run switcher inject | `TeamSourceCollectionRunSwitcherInject.tsx` + runModel hint/options | empty-run hint + option mapping in route |
| SC screening inject | `TeamSourceCollectionScreeningInject.tsx` + injectModel recommended-next | screening next-step copy in route |
| SC graph / memory / selected / conversation injects | `TeamSourceCollection*Inject.tsx` | route mounting workspace panels directly |
| SC active-stage extraction recovery bag | `source-collection/extractionRecoveryBag.ts` + ActiveStageInject normalize | inline extractionRecovery object in TeamsRoute |
| SC filter / pagination / stage agents | `TeamSourceCollectionFilterBarInject` / `PaginationInject` / `StageAgentsInject` + stageAgentsPresentation | list chrome + agent cards inlined in route |
| SC controls metrics/feedback bags | `source-collection/controlsFeedbackBag.ts` | untyped controls prop groups |
| Workspace panel render factory | `teamsWorkspacePanelRenderers.tsx` | memory/AI-search/completion/loop/ledger/canvas inspector render* in TeamsRoute |
| SC workspace state machine | `useSourceCollectionWorkspace.ts` | SC useState + project/run list + selection + detail queries in TeamsRoute |
| SC presentation + action adapters | `useSourceCollectionPresentation.ts` | SC summary/counts/readiness/display + mutation surfaces + run actions in TeamsRoute |
| SC stage module descriptors | `source-collection/stageModulesModel.ts` | stageModules / board chrome / standalone mapping in TeamsRoute |
| Experiment + research-loop workspace state | `useResearchExperimentWorkspace.ts` | experiment/loop drafts + secondary status queries in TeamsRoute |
| Shell + canvas state machine | `useTeamsShellCanvasWorkspace.ts` (`useTeamsShellCanvasWorkspace` + `useTeamsCanvasProjection`) | shell/canvas useState, team pick sync, canvas query + display projection in TeamsRoute |
| Team-scoped mutation surface (pending/error/result) | `teamMutationSurface.ts` | repeating `variables?.teamId === selectedTeam` ternaries in TeamsRoute |
| SC write mutation surface + quality feedback | `teamMutationSurface.ts` (`buildSourceCollectionWriteMutationSurface`) | graph/quality/knowledge write flags in TeamsRoute |
| SC action chrome (loading copy / readiness helpers) | `source-collection/actionChrome.ts` | inline i18n readiness helpers in TeamsRoute |
| Workflow API error product copy | `researchWorkflowErrorModel.ts` + `ResearchWorkflowErrorSurface.tsx` | raw Error.message in UI |
| Team kind guards / system-team roles | `teamKindModel.ts` | UI panels |
| Canvas geometry / auto-layout / edge paths | `canvasGeometry.ts` | styles maps, mutations |
| Source-collection evidence / filter pure math | `source-collection/evidenceModel.ts` | EventSource, mutations |
| Source-collection presentation labels / storage paths / tones | `source-collection/presentationModel.ts` | mutations, SSE |
| Source-collection run selection / labels | `source-collection/runModel.ts` | UI panels |
| Stage projection / phase-close readiness | `source-collection/stageProjection.ts` | Graph SVG |
| Experiment + Research Loop types / query keys / status labels | `experimentLoopModel.ts` | mutations, UI panels |
| AI Search presentation labels / run summary copy | `aiSearchPresentation.ts` | mutations, UI panels |
| Workflow status labels / linked-room refetch | `workflowPresentation.ts` | mutations, UI panels |
| Research stage agent role tables | `researchStageRoles.ts` | mutations, UI panels |
| SC / workflow React Query keys | `teamWorkflowQueryKeys.ts` | mutations, UI panels |
| Stage agent binding presentation / routes | `researchStageAgentPresentation.ts` | mutations, UI panels |
| First-paint detail/canvas/SC query gating | `teamDetailLoadPolicy.ts` | mutations, UI panels |
| Research workflow resource queries/keys | `useResearchWorkflowResources.ts` | Canvas drag |
| Research memory evidence UI | `ResearchMemoryEvidencePanel.tsx` | Teams shell mutations |
| AI Search workspace UI | `../TeamAiSearchWorkspacePanel.tsx` (via secondary pack) | start mutation wiring |
| Research stage agent summary/grid UI | `../TeamResearchStageAgentPanel.tsx` (via secondary pack) | binding projection |
| Research stage launcher console | `../TeamResearchStageLauncherPanel.tsx` (via secondary pack) | query/mutation injection |
| Research stage standalone page (experiment/iteration) | (removed with Task 9; experiment/iteration run inside the single workflow workspace) | ledger/loop render props + launch mutations |
| Research loop (template / evidence / decision) | `../TeamResearchLoopPanel.tsx` (via secondary pack) | create/record mutations + drafts |
| Experiment planning ledger | `../TeamExperimentPlanningLedgerPanel.tsx` (via secondary pack) | plan/baseline/smoke/full-run mutations + loop render prop |
| Knowledge-collection completion flow graph | `../TeamKnowledgeCollectionCompletionFlowPanel.tsx` (via secondary pack) | stage chat + retry injectables |
| SC conversation / raw-records workspace | `source-collection/ui/TeamSourceCollectionConversationWorkspacePanel.tsx` (via secondary pack) | filter/pagination injectables |
| SC screening / review workspace | `source-collection/ui/TeamSourceCollectionScreeningWorkspacePanel.tsx` (via secondary pack) | quality/chunk mutations injectables |
| SC extraction recovery workspace | `source-collection/ui/TeamSourceCollectionExtractionRecoveryWorkspacePanel.tsx` (via secondary pack) | stage session + screening injectables |
| SC candidate workspace | `source-collection/ui/TeamSourceCollectionCandidateWorkspacePanel.tsx` (via secondary pack) | recovery render prop + selection |
| SC graph workspace | `source-collection/ui/TeamSourceCollectionGraphWorkspacePanel.tsx` (via secondary pack) | graph query + candidate map injectables |
| SC memory / ingestion workspace | `source-collection/ui/TeamSourceCollectionMemoryWorkspacePanel.tsx` (via secondary pack) | knowledge-ingestion status injectables |
| SC selected-source detail workspace | `source-collection/ui/TeamSourceCollectionSelectedSourceWorkspacePanel.tsx` (via secondary pack) | storage-open injectables |
| SC controls / side-rail workspace | `source-collection/ui/TeamSourceCollectionControlsWorkspacePanel.tsx` (via secondary pack) | run start + writeback + stage agents injectables |
| SC active-stage workspace | `source-collection/ui/TeamSourceCollectionActiveStageWorkspacePanel.tsx` (via secondary pack) | stage chat + panel render props |
| Source-collection panel shell alias | `TeamsSourceCollectionPanel.tsx` | full route wiring |
| Workflow graph **layout math** | `../TeamWorkflowGraphLayout.ts` | Graph SVG view |
| Workflow graph **SVG view** | `../TeamWorkflowGraphView.tsx` (via secondary pack) | layout pure math |
| Workflow status panels (quality/paper_note/…) | `../TeamWorkflowStatusPanels.tsx` (via secondary pack) | route orchestration |
| Experiment method planner UI | `../TeamExperimentMethodPanel.tsx` (via secondary pack) | session SSE |
| Team memory index UI | `../TeamMemoryIndexPanel.tsx` (via secondary pack) | bus timeline |
| Source-collection UI panels (`TeamSourceCollection*`) | panel file under `routes/` (via secondary pack) | pure models |
| Secondary-lazy loader helper | `lazyTeamPanel.tsx` | business logic |
| Lazy pack loaders + panel facades | `teamLazyPanels.tsx` | route orchestration |
| Experiment/research-loop workspace action adapters | `experimentWorkspaceActions.ts` | mutation hooks / draft ownership |
| Shared UI pack barrel | `teamSharedPanels.ts` | path-specific orchestration |
| Research core UI pack barrel | `teamResearchPanels.ts` | experiment / AI-search packs |
| Research experiment UI pack barrel | `teamResearchExperimentPanels.ts` | core / SC packs |
| Research AI-search UI pack barrel | `teamResearchSearchPanels.ts` | core / experiment packs |
| Research workflow inspector UI pack barrel | `teamResearchWorkflowPanels.ts` | core / SC packs |
| Source-collection UI pack barrel | `teamSourceCollectionPanels.ts` | research orchestration |
| Experiment + research-loop mutations | `useTeamExperimentLoopMutations.ts` | drafts/view orchestration |
| Source-collection write mutations | `useTeamSourceCollectionMutations.ts` | drafts/view/session-task orchestration |
| Source-collection mutation payload types | `sourceCollectionMutationModel.ts` | route-only presentation |
| Team shell write mutations | `useTeamShellMutations.ts` | drafts/view orchestration |
| Workflow start / stage-session mutations | `useTeamWorkflowStartMutations.ts` | draft/view navigation |
| Research stage start payload | `workflowStartMutationModel.ts` | route-only presentation |
| SC selected-run detail queries | `useSourceCollectionRunQueries.ts` | run selection / view gating |
| SC run query payload types | `sourceCollectionRunQueryModel.ts` | route-only presentation |
| Experiment + research-loop status queries | `useTeamResearchSecondaryQueries.ts` | workspace-view gating |
| Workflow tag tone helpers | `workflowTone.ts` | style map ownership |
| Shell pure helpers (stage parse / node labels / candidate graph) | `teamRouteShellModel.ts` | style-bound class helpers |
| Canvas node role/tone classification | `teamCanvasNodePresentation.ts` | hard-coding class strings in pure files |
| SC shell inject pure math (page/bindings/launch) | `teamSourceCollectionShellModel.ts` | JSX inject adapters |
| SC inject model (mode/writeback guards) | `source-collection/injectModel.ts` | route-only JSX |
| SC mode fields inject UI | `TeamSourceCollectionModeFields.tsx` | TeamsRoute query ownership |
| SC search-brief inject | `TeamSourceCollectionSearchBriefInject.tsx` | start mutation ownership |
| SC manual writeback inject | `TeamSourceCollectionManualWritebackInject.tsx` | record mutation ownership |
| SC controls inject | `TeamSourceCollectionControlsInject.tsx` | side-rail workspace body |
| SC active-stage inject | `TeamSourceCollectionActiveStageInject.tsx` | active-stage workspace body |
| SC filter/pagination pure | `source-collection/injectModel.ts` | route-only JSX |
| Orchestration / wiring only | `../TeamsRoute.tsx` | — |

## Bundle note (path-scoped secondary packs)

`TeamsRoute` keeps UI panels off the initial shell via `createLazyNamedTeamPanel` and **path-scoped** async barrels:

| Pack | Loader | Contains |
|---|---|---|
| Shared | `loadTeamSharedPanels` | Graph view, research memory evidence |
| Research core | `loadTeamResearchPanels` | Stage launcher/agents, research loop |
| Research experiment | `loadTeamResearchExperimentPanels` | Experiment ledger/method, workflow status, candidate preview |
| Research search | `loadTeamResearchSearchPanels` | AI search workspace, team memory index |
| Research workflow inspector | `loadTeamResearchWorkflowPanels` | Process-canvas inspector leaves (launch/timeline/evidence/progress/question/agents/team + node inspectors) |
| Source-collection | `loadTeamSourceCollectionPanels` | SC chrome + workspace orchestration |

**Rules:**

- New panels must enter exactly one pack; do **not** revive a mono `teamSecondaryPanels` UI barrel.
- Same-pack static imports are fine; cross-pack **value** imports of workspaces are forbidden.
- Stay static in the shell (on purpose): pure models, query keys/hooks, style maps.
- Prefetch is path-scoped via `teamPanelPrefetch.ts`: warm research core / experiment / search / SC after team/view switch; **never** prefetch all packs on shell mount.

**Do not** re-add static value imports of panel components into `TeamsRoute.tsx` without a budget re-check.

## Pure extract progress

- **Done:** workspace navigation, team kind guards, canvas geometry, source-collection presentation, experiment/loop types+labels, AI-search presentation, workflow presentation labels, research stage agent role tables, workflow query keys, stage-agent presentation/routes.
- **Done (M5 structure):** `teamRouteShellModel.ts` — stage module parse, node/function labels, chat feedback text, candidate graph/chunk-plan pure helpers.
- **Done (M9 structure):** `teamCanvasNodePresentation.ts` — canvas role badge / node tone pure kinds + style-map mappers; shell keeps CSS token maps.
- **Done (SC inject factory):** filterBar/pagination/modeFields/conversation/screening/graph/memory/controls/active-stage → `teamSourceCollectionInjectRenderers.tsx`.
- **Still in `TeamsRoute.tsx` (intentional shell):** URL/view drafts, selection, JSX composition, research launcher/overview adapters, tone wrappers, and remaining shell queries.
- **Wave 8G–8P done:** panel extract, path packs + prefetch, experiment/loop mutations, SC write mutations (see history below).
- **Wave 8Q done:** Team shell write mutations → `useTeamShellMutations`.
- **Wave 8R done:** Workflow start/session mutations → `useTeamWorkflowStartMutations` + `workflowStartMutationModel`.
- **Wave 8S done:** SC selected-run detail queries + research secondary queries extracted; SC run list selection stays route-owned.
- **Wave 8T done:** `workflowQualityTone` / `workflowIngestionTone` → `workflowTone.ts` (styles map injected via bound wrappers). Thin SC helpers remain route-local by design.
- **Wave 8U done:** Phase 8 closure — ownership map + contracts green; route has **zero** inline `useMutation` definitions.
- **M5 done:** shell pure helpers extracted without touching path packs or mutation ownership.

### Phase 8 Closure

| Goal | Status |
|---|---|
| Domain write mutations out of route | Done (shell / start / SC write / experiment-loop) |
| Path-scoped secondary packs + prefetch | Done (8N) |
| Status/detail query ownership | Done (research resources + secondary + SC run detail) |
| Style tone helpers | Done (`workflowTone.ts`) |
| Behavior-conserving refactors only | Done |
| Route is orchestration shell | Done |

### State-machine extract (Phases 1–4)

| Phase | Module | Status |
|---|---|---|
| 1 | `useSourceCollectionWorkspace` — SC drafts, run list, selection, hydration, detail queries | **Done** |
| 1+ | SC pagination reset + writeback-awaiting derived in SC hook | **Done** |
| 2 | `useResearchExperimentWorkspace` — experiment/loop drafts + secondary queries | **Done** |
| 3 | `useTeamsShellCanvasWorkspace` + `useTeamsCanvasProjection` — shell/canvas state + canvas query/projection | **Done** |
| 4 | `teamMutationSurface` — collapse team-scoped mutation pending/error/result ctx; docs/ownership map | **Done** |
| 4+ / presentation | `useSourceCollectionPresentation` — SC summary/records/candidates/counts/readiness/display + write/mutation surfaces + stage action adapters | **Done** |

**Still route-owned (intentional):** render* inject adapters, drag/save handlers, createExperimentWorkspaceActions wiring. Stage module descriptors now live in `stageModulesModel.ts`.

**Explicitly deferred to Phase 9+:** SC chrome+workspace double-layer merge; force `TeamsRoute` under 2k LOC; large Context replacement of inject props; cross-route Chat/Agents/Config depth parity.

**History (8G–8P):** 8G AI Search + stage agents · 8H launcher · 8I standalone stage · 8J loop/ledger · 8K–8M SC workspaces · 8N packs · prefetch · 8O experiment mutations · 8P SC mutations.

## Structure program

| Wave | Goal | Status |
|------|------|--------|
| M5 | TeamsRoute shell pure extract | **Done** — `teamRouteShellModel.ts` |
| M9 | Canvas node role/tone pure classification | **Done** — `teamCanvasNodePresentation.ts` |
| T2 | SC shell inject pure helpers | **Done** — `teamSourceCollectionShellModel.ts` |
| T2.1 | SC stage chat-state pure | **Done** — same module (`resolveSourceCollectionStageAgentChatState`) |
| T2.2 | SC inject model + mode fields claim | **Done** — `injectModel` + `TeamSourceCollectionModeFields` |
| T2.3 | SC search-brief / writeback inject claims | **Done** — `*SearchBriefInject` / `*ManualWritebackInject` |
| T2.4 | SC controls/active-stage inject + filter/page pure | **Done** |

## Next (planned) — Phase 9+

1. **Done (structure wave):** lazy pack facades → `teamLazyPanels.tsx`; experiment/research-loop workspace action adapters → `experimentWorkspaceActions.ts`.
2. **Done (state machine 1–4):** SC / experiment / shell-canvas workspace hooks + mutation surface ctx shrink.
3. **Done (structure):** SC inject render adapters → `teamSourceCollectionInjectRenderers.tsx` (`createSourceCollectionInjectRenderers`).
4. **Done (structure):** research workflow / communication surface → `teamResearchWorkflowSurfaceRenderers.tsx`.
5. **Done (structure):** research launcher/overview/standalone → `teamResearchPrimarySurfaceRenderers.tsx` (stageStandalone ordered after factory; peer ResearchBoard files not modified).
6. **Done (structure):** canvas node edit/drag → `teamCanvasNodeModel.ts` + `useTeamCanvasNodeEditing.ts`.
7. Optional: collapse SC chrome+workspace double layer; large React Context only with explicit charter.

## Rules

1. Do not open a second Team EventSource for the same stream family.
2. Do not change React Query key shapes in drive-by refactors.
3. Keep pure builders free of React / DOM.
4. Font tokens: `[font-size:var(--vui-font-*)]`, never `text-[var(--vui-font-*)]` as size.

## User-defined workflow workspace

`generic/GenericTeamWorkspaceRoute` is the default research-team overview/workflow entry. The approved layout uses a flow/member rail, sequential editor and direct node inspector. Other teams retain their native home unless explicitly opened with `teamWorkspace=flows`. Explicit conversations, tasks, source-collection views and run/question deep links retain their existing routes; “已有记录” opens retained research history.

`generic/useWorkflowWorkspace` owns saved-definition/run queries, independent drafts, CAS errors and cache convergence. Transport and DTOs live in `api/genericTeamWorkflows.ts` and `types/genericTeamWorkflow.ts`. Input labels, types and requirements belong to the selected flow; templates are optional and bind to the team's actual members. `WorkflowArtifactDialog` renders plain-text projections from canonical Session results without storing transcript copies. Production progress has no UI timer or simulated scene selector.

Layout uses VUI `VCanvasWorkbenchPage`, `WORKBENCH_LAYOUT_IDS.teams` and shared pane persistence. Each component has an adjacent `.styles.ts`; `workspace.css` only scopes the approved accent and narrow-screen touch sizes.

## Shared research dashboard

`TeamResearchOverview` remains read-only. Its team-scoped queries feed `TeamResearchDashboard` (latest active project or autonomous run) or the active competition summary. `ResearchDashboard` and `ResearchTrend` render member activity, counts, trend points, actions and optional details. Keep query ownership, scoring units and mutation guards in the domain adapter. Do not combine metrics across teams, projects, datasets or runs.

The Santa controls reuse the same components. The campaign-local optional `proxy-comparison.json` is a server-provisioned study_store envelope containing the scoped operator, competition snapshot, proxy version and aggregate replay results only. The comparison is display-only. The job still replays the separate synthetic CSV and dataset runs never use the synthetic comparison. A missing, mismatched or unreadable comparison leaves controls and current results usable.
