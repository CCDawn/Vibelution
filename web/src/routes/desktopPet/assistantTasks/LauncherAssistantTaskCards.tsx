import {useProjectActivity} from "./useProjectActivity";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useInfiniteQuery, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { getLauncherAssistantDispatches, getLauncherAssistantStatus, getLauncherAssistantTeamRuns } from "../../../api/launcherAssistant";
import { assistantDispatchKeepalivePending, projectAssistantDispatchTasks, type AssistantDispatchTask } from "./assistantDispatchTasks";
import { assistantTeamRunPageHasUnknownRows, assistantTeamRunPageHasUnverifiedProgress, projectAssistantTeamRunTasks, retainAssistantTeamRunDisplay, type AssistantTask, type AssistantTeamRunObservationPage } from "./assistantTeamRunTasks";
import { assistantTaskErrorProbeInterval, ASSISTANT_TASK_KEEPALIVE_INTERVAL_MS } from "./assistantTaskProbes";
import { taskCleanupTargets, taskGroup, taskTime, useAssistantTaskCleanup, type AssistantCleanupCollection, type AssistantCleanupSourceError } from "./assistantTaskCleanup";
import { LauncherTaskCleanupDialog } from "./LauncherTaskCleanupDialog";
import { LauncherAssistantTaskDetail } from "./LauncherAssistantTaskDetail";
import { launcherAssistantBridgeUnavailable, launcherAssistantHostRequirement } from "../launcherAssistantModel";
import { ProjectTaskDialog } from "./LauncherTaskCenter";
import { LauncherTaskContext, usePublishLauncherTaskNotices, type TaskReviewRequest } from "./LauncherTaskContext";
import { LauncherAssistantTaskSidebar } from "./LauncherAssistantTaskSidebar";
import { readLauncherAssistantTaskSource } from "../launcherAssistantTaskReads";
import { launcherNoticeReadFailed } from "../launcherAssistantPageNotices";
import { postBrowserTelemetry } from "../../../app/browserTelemetry";
import { createLauncherApprovalTarget, type LauncherApprovalTarget } from "../launcherAssistantApprovalTarget";

const PAGE_SIZE=10;
type Props={lang?:"zh"|"en";routePath?:string;children?:ReactNode;onReview?:(task:AssistantTask)=>void;onApproval?:(task:AssistantDispatchTask,target:LauncherApprovalTarget)=>void;onOpenConversation?:()=>void};
type TaskFocus = { identity: string; id: string | null; prior: HTMLElement | null };

/** One Launcher owner for identity-scoped reads, selection and guarded cleanup.
 * Desktop/mobile navigation share this provider; native stores remain authoritative. */
export function LauncherAssistantTaskCards({onReview,onApproval,onOpenConversation,children,routePath,lang="zh"}:Props){
 const [center,setCenter]=useState("");
 const [selection,setSelection]=useState<{id:string;identity:string}|null>(null);
 const [reviewRequest,setReviewRequest]=useState<TaskReviewRequest|null>(null);
 const returnFocus=useRef<TaskFocus|null>(null);
 const cleanupFocus=useRef<TaskFocus|null>(null);
 const previousPath=useRef(routePath);
 useEffect(()=>{
  if(previousPath.current?.replace(/\/+$/, "").endsWith("/assistant")&&!routePath?.replace(/\/+$/, "").endsWith("/assistant"))setReviewRequest(null);
  previousPath.current=routePath;
 },[routePath]);
  const queryClient = useQueryClient();
  const [visible, setVisible] = useState(() => document.visibilityState !== "hidden");
  const [shown, setShown] = useState(PAGE_SIZE);
  const [confirmedIdentity, setConfirmedIdentity] = useState("");
  const activeView = useRef({ mounted: false, identity: "", canAct: false });
  // Anchor each probe window to the first failed read or unknown team row.
  // Reset on verified recovery or identity change. A pending retry may move a
  // no-data query out of error before the result arrives.
  const dispatchProbeStartedAt = useRef<number | null>(null);
  const teamProbeStartedAt = useRef<number | null>(null);
  const probeIdentity = useRef("");
  useEffect(() => {
    activeView.current.mounted = true;
    const update = () => {
      const next = document.visibilityState !== "hidden";
      if (!next) {
        // A hidden view discards its reads; that is cancellation, not a source
        // failure. Cancel before the view guard rejects a successful late IPC.
        // The native read still drains through readLauncherAssistantTaskSource.
        const currentIdentity = activeView.current.identity;
        void queryClient.cancelQueries({ predicate: query => query.queryKey[0] === "launcher-assistant"
          && (query.queryKey[1] === "project-index" ? query.queryKey[2] === currentIdentity
            : (query.queryKey[1] === "task-cards" || query.queryKey[1] === "team-task-cards")
          && JSON.stringify(query.queryKey.slice(2)) === currentIdentity) });
      }
      setVisible(next);
      if (!next) setConfirmedIdentity("");
    };
    document.addEventListener("visibilitychange", update);
    return () => {
      activeView.current.mounted = false;
      document.removeEventListener("visibilitychange", update);
    };
  }, [queryClient]);
  const status = useQuery({
    queryKey: ["launcher-assistant", "status"],
    queryFn: async ({ signal }) => {
      signal.throwIfAborted();
      const result = await getLauncherAssistantStatus();
      signal.throwIfAborted();
      return result;
    },
    enabled: visible, retry: false, staleTime: 0,
    refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
  const agentId = status.data?.assistant.agentId || "";
  const sessionId = status.data?.assistant.directSessionId || "";
  const identity = JSON.stringify([agentId, sessionId]);
  // Reset before query observers choose their intervals for the new identity.
  if (probeIdentity.current !== identity) {
    probeIdentity.current = identity;
    dispatchProbeStartedAt.current = null;
    teamProbeStartedAt.current = null;
  }
  useEffect(() => {
    // Revalidate once per visible opening. Later shared status refreshes must
    // not toggle enabled and silently retry a failed dispatch read forever.
    if (visible && status.isSuccess && !status.isFetching) setConfirmedIdentity(identity);
  }, [identity, visible, status.isSuccess, status.isFetching]);
  const identityConfirmed = visible && confirmedIdentity === identity && Boolean(agentId && sessionId);
  const reading = visible && status.isSuccess && identityConfirmed;
  activeView.current.identity = identityConfirmed ? identity : "";
  activeView.current.canAct = reading;
  const canReadSource = () => document.visibilityState !== "hidden" && activeView.current.mounted
    && activeView.current.canAct && activeView.current.identity === identity;
  useEffect(()=>{if(!identityConfirmed){setCenter("");setSelection(null);setReviewRequest(null);}},[identityConfirmed,identity]);
  const teamSupported = identityConfirmed && status.data?.teamRunsVersion === 1;
  const teamEnabled = reading && teamSupported;
  const discovery = status.data?.projectTasksVersion === 1 ? 12_000 : false;
  const dispatches = useQuery({
    // No unscoped placeholderData: an assistant identity cannot inherit another one's cards.
    queryKey: ["launcher-assistant", "task-cards", agentId, sessionId],
    queryFn: async ({ signal }) => {
      signal.throwIfAborted();
      const result = await readLauncherAssistantTaskSource(identity, signal, getLauncherAssistantDispatches, canReadSource);
      signal.throwIfAborted();
      return result;
    },
    enabled: reading, retry: false, staleTime: 0,
    refetchOnWindowFocus: false, refetchOnReconnect: false, refetchIntervalInBackground: false,
    // An error keeps a bounded liveness probe (3s→6s→12s, five attempts) so a
    // recovered source is rejoined without manual refresh; the gate on
    // `reading` stops it the moment the page hides or the identity is lost.
    // A successful read whose rows degraded (a row-level receipt observation
    // failed while the last receipt still asked for polling) keeps the same
    // low-speed keepalive the main route's raw receipt gate implies — polling
    // slows instead of stopping on one observation failure.
    refetchInterval: query => {
      if (!reading) return false;
      if (query.state.status === "error") return assistantTaskErrorProbeInterval(dispatchProbeStartedAt.current, Date.now());
      if (query.state.status !== "success") return false;
      if (projectAssistantDispatchTasks(query.state.data ?? []).tasks.some(task => task.shouldPoll)) return 3_000;
      return assistantDispatchKeepalivePending(query.state.data ?? []) ? ASSISTANT_TASK_KEEPALIVE_INTERVAL_MS : discovery;
    },
  });
  const teamQueryKey = ["launcher-assistant", "team-task-cards", agentId, sessionId];
  const teamRuns = useInfiniteQuery({
    queryKey: teamQueryKey,
    queryFn: async ({ signal, pageParam }) => {
      signal.throwIfAborted();
      const result = await readLauncherAssistantTaskSource(identity, signal,
        () => getLauncherAssistantTeamRuns({ agentId, directSessionId: sessionId }, pageParam), canReadSource);
      signal.throwIfAborted();
      const previous = queryClient.getQueryData<InfiniteData<AssistantTeamRunObservationPage>>(teamQueryKey);
      return retainAssistantTeamRunDisplay(result, previous?.pages ?? []);
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: page => page.nextCursor ?? undefined,
    enabled: teamEnabled, retry: false, staleTime: 0,
    refetchOnWindowFocus: false, refetchOnReconnect: false, refetchIntervalInBackground: false,
    refetchInterval: query => {
      if (!teamEnabled) return false;
      const { data, status } = query.state;
      if (status === "pending") return false;
      if (status === "success" && projectAssistantTeamRunTasks(data?.pages.flatMap(page => page.teamRuns) ?? [])
        .tasks.some(task => task.shouldPoll)) return 3_000;
      // Legacy coverage gaps cannot recover through observation retries.
      return status === "error" || data?.pages.some(assistantTeamRunPageHasUnknownRows)
        ? assistantTaskErrorProbeInterval(teamProbeStartedAt.current, Date.now()) : discovery;
    },
  });
  useEffect(() => {
    if (dispatches.isSuccess) dispatchProbeStartedAt.current = null;
    else if (dispatches.isError) dispatchProbeStartedAt.current = dispatchProbeStartedAt.current ?? Date.now();
  }, [dispatches.isSuccess, dispatches.isError, identity]);
  const teamHasUnknownRows = teamRuns.data?.pages.some(assistantTeamRunPageHasUnknownRows);
  useEffect(() => {
    if (teamRuns.isError || teamHasUnknownRows) teamProbeStartedAt.current ??= Date.now();
    else if (teamRuns.isSuccess) teamProbeStartedAt.current = null;
  }, [teamRuns.isSuccess, teamRuns.isError, teamHasUnknownRows, identity]);
  // A degraded feed (a row-level receipt observation failed) refreshes once the
  // moment the view is readable again after a hide, instead of waiting for the
  // slow keepalive tick. Initial mounts read through the query itself.
  const wasReading = useRef(false);
  useEffect(() => {
    const returning = reading && !wasReading.current;
    wasReading.current = reading;
    if (!returning || !assistantDispatchKeepalivePending(dispatches.data ?? [])) return;
    void dispatches.refetch();
  }, [reading, dispatches]);
  useEffect(() => setShown(PAGE_SIZE), [identity]);
  const unavailable = status.isError || dispatches.isError;
  const loading = !unavailable && (!identityConfirmed || status.isPending || dispatches.isPending
    || (teamEnabled && teamRuns.isPending));
  const feed = projectAssistantDispatchTasks(identityConfirmed ? dispatches.data ?? [] : [], { sourceAvailable: !unavailable });
  const teamPages = teamSupported ? teamRuns.data?.pages ?? [] : [];
  const teamFeed = projectAssistantTeamRunTasks(teamPages.flatMap(page => page.teamRuns), { sourceAvailable: !status.isError && !teamRuns.isError });
  const tasks: AssistantTask[] = [...feed.tasks.map(task => ({ ...task, kind: "dispatch" as const })), ...teamFeed.tasks]
    .sort((left, right) => taskTime(right) - taskTime(left) || left.id.localeCompare(right.id));
  const activity = useProjectActivity(identity, reading && status.data?.projectTasksVersion === 1, canReadSource, tasks);
  const teamPartial = teamPages.some(assistantTeamRunPageHasUnverifiedProgress)
    || teamFeed.invalidRecords > 0 || teamFeed.tasks.some(task => task.conflictingObservations);
  const historyIncomplete = teamPages.some(page => !page.coverage.historyComplete);
  const legacyUnrecoverable = Math.max(0, ...teamPages.map(page => page.coverage.legacyUnrecoverable));
  const refreshing = status.isFetching || dispatches.isFetching || (teamEnabled && teamRuns.isFetching);
  const refresh = async () => {
    const result = await status.refetch();
    if (result.isSuccess && document.visibilityState !== "hidden" && activeView.current.mounted
      && activeView.current.identity === identity
      && JSON.stringify([result.data.assistant.agentId, result.data.assistant.directSessionId]) === identity) {
      await Promise.allSettled([dispatches.refetch(), ...(activity && result.data.projectTasksVersion === 1 ? [activity.refresh()] : []), ...(result.data.teamRunsVersion === 1 ? [teamRuns.refetch()] : [])]);
    }
  };
  const more = async (group: "attention"|"active"|"ended"|"all") => {
    if(!activeView.current.mounted || !activeView.current.canAct || activeView.current.identity!==identity)return;
    if(group==="all"){
      if(teamEnabled && teamRuns.hasNextPage && !teamRuns.isFetching) await teamRuns.fetchNextPage();
      return;
    }
    const loaded=tasks.filter(task=>taskGroup(task)===group).length;
    if (loaded<=shown && teamRuns.hasNextPage && teamEnabled) await teamRuns.fetchNextPage();
    if (activeView.current.mounted && activeView.current.canAct && activeView.current.identity === identity)
      setShown(value => value + PAGE_SIZE);
  };
  const cleanup = useAssistantTaskCleanup({ agentId, sessionId, identity, canAct: reading, lang,
    onChanged: () => Promise.allSettled([
      queryClient.invalidateQueries({ queryKey: ["launcher-assistant", "task-cards", agentId, sessionId], exact: true }),
      queryClient.invalidateQueries({ queryKey: teamQueryKey, exact: true }),
    ]),
  });
  const cleanable = tasks.filter(task => taskCleanupTargets(task).length > 0);
  const cleanCompleted = () => {
    if (!reading) return;
    cleanupFocus.current = { identity, id: null, prior: document.activeElement instanceof HTMLElement ? document.activeElement : null };
    void cleanup.open(async signal => {
      const assertCurrent = () => {
        signal.throwIfAborted();
        if (!canReadSource()) throw new DOMException("Launcher task view changed", "AbortError");
      };
      const collect = async (source: AssistantCleanupSourceError["source"], read: () => Promise<AssistantTask[]>): Promise<AssistantCleanupCollection> => {
        try { return { tasks: await read() }; }
        catch (error) {
          // Identity, hidden and unmount cancellation invalidate every source.
          assertCurrent();
          return { tasks: [], sourceErrors: [{ source, message: error instanceof Error ? error.message : String(error) }] };
        }
      };
      const sources = await Promise.all([
        collect("dispatch", async () => {
          const rows = await readLauncherAssistantTaskSource(identity, signal, getLauncherAssistantDispatches, canReadSource);
          assertCurrent();
          return projectAssistantDispatchTasks(rows).tasks.map(task => ({ ...task, kind: "dispatch" as const }));
        }),
        collect("team_run", async () => {
          if (!teamEnabled) return [];
          const pages: AssistantTeamRunObservationPage[] = [];
          const cursors = new Set<string>();
          let cursor: string | undefined;
          do {
            assertCurrent();
            const page = await readLauncherAssistantTaskSource(identity, signal,
              () => getLauncherAssistantTeamRuns({ agentId, directSessionId: sessionId }, cursor), canReadSource);
            assertCurrent();
            pages.push(page);
            cursor = page.nextCursor ?? undefined;
            if (cursor && cursors.has(cursor)) throw new Error(lang === "zh" ? "任务分页重复，请重试。" : "Task pagination repeated. Please retry.");
            if (cursor) cursors.add(cursor);
          } while (cursor);
          // A later page failure discards this source's entire candidate list.
          return projectAssistantTeamRunTasks(pages.flatMap(page => page.teamRuns)).tasks;
        }),
      ]);
      assertCurrent();
      return { tasks: sources.flatMap(source => source.tasks), sourceErrors: sources.flatMap(source => source.sourceErrors ?? []) };
    }, true);
  };

 const selected=identityConfirmed && selection?.identity===identity ? tasks.find(task=>task.id===selection.id) : undefined;
 const openTask=(task:AssistantTask,trigger?:HTMLElement)=>{
  if(!activeView.current.mounted || !activeView.current.canAct || activeView.current.identity!==identity)return;
  returnFocus.current={identity,id:task.id,prior:trigger??null};setSelection({id:task.id,identity});
 };
 const closeTask=()=>setSelection(null);
 const review=(task:AssistantTask,plan=false)=>{
  if(!activeView.current.canAct || activeView.current.identity!==identity)return;
  setReviewRequest({task,plan,nonce:crypto.randomUUID(),identity});closeTask();onReview?.(task);onOpenConversation?.();
 };
 const approve=(task:AssistantDispatchTask)=>{
  if(!activeView.current.canAct || activeView.current.identity!==identity)return;
  const target=createLauncherApprovalTarget(task,dispatches.data??[],agentId,sessionId);
  if(!target)return;
  setReviewRequest(null);closeTask();onApproval?.(task,target);onOpenConversation?.();
 };
 const remove=(task:AssistantTask)=>{if(reading&&!cleanup.busy){
  cleanupFocus.current={identity,id:task.id,prior:document.activeElement instanceof HTMLElement?document.activeElement:null};
  closeTask();void cleanup.open([task]);}};
 const restoreFocus=(event:Event,anchor:TaskFocus|null)=>{
  event.preventDefault();
  if(!anchor)return;
  requestAnimationFrame(()=>{
   if(!activeView.current.mounted||!activeView.current.canAct||activeView.current.identity!==anchor.identity
    ||document.visibilityState==="hidden"||document.querySelector('[role="dialog"][data-state="open"]'))return;
   const visible=(node:HTMLElement|null|undefined):node is HTMLElement=>Boolean(node&&node!==document.body&&node!==document.documentElement&&node.isConnected&&node.getClientRects().length
    &&!node.closest('[hidden],[inert],[aria-hidden="true"]')&&!(node instanceof HTMLButtonElement&&node.disabled));
   const rows=anchor.id?Array.from(document.querySelectorAll<HTMLElement>('[data-assistant-task-id]')).filter(row=>row.dataset.assistantTaskId===anchor.id):[];
   const rowTargets=rows.flatMap(row=>[row.querySelector<HTMLElement>('[data-assistant-task-open]'),row]);
   const categories=Array.from(document.querySelectorAll<HTMLElement>('[data-assistant-task-cards] [role="tab"][aria-selected="true"]'));
   const navigation=Array.from(document.querySelectorAll<HTMLElement>('button[aria-label="打开功能导航"],button[aria-label="Open navigation"]'));
   (anchor.id?[...rowTargets,anchor.prior,...categories,...navigation]:[anchor.prior,...categories,...navigation]).find(visible)?.focus();
  });
 };
 const context={showCenter:()=>{if(canReadSource())setCenter(identity);},projectIndexSupported:status.data?.projectTasksVersion===1,activity,identity,tasks,loading,unavailable,refreshing,teamUnavailable:teamSupported&&teamRuns.isError,
  partial:teamPartial,historyIncomplete,legacyUnrecoverable,invalid:feed.invalidRecords,enabled:reading,shown,hasNextPage:teamEnabled&&Boolean(teamRuns.hasNextPage)&&!teamRuns.isError,
  loadingMore:teamRuns.isFetchingNextPage,selectedId:selected?.id??null,cleanableCount:cleanable.length,
  cleanupBusy:cleanup.busy,canCleanCompleted:cleanable.length>0||(teamEnabled&&Boolean(teamRuns.hasNextPage)),
  refresh,more,openTask,remove,cleanCompleted,reviewRequest:identityConfirmed&&reviewRequest?.identity===identity?reviewRequest:null};
 // Read failures stay diagnosable: the compact notice only says "unavailable",
// so record the first failure of each feed once per identity and failure count.
// Recovery needs no event because the bounded probe resumes reads on its own.
const reportedReadFailures = useRef(new Map<string, number>());
const missingDesktop = !status.data && (launcherAssistantBridgeUnavailable(status.error)
  || launcherAssistantHostRequirement(status.error) !== null);
useEffect(() => {
if (missingDesktop) return;
const recordReadFailure = (operation: string, query: { isError: boolean; failureCount: number; data: unknown; error: unknown }) => {
if (!query.isError) return;
const key = `${identity}:${operation}`;
if (reportedReadFailures.current.get(key) === query.failureCount) return;
reportedReadFailures.current.set(key, query.failureCount);
postBrowserTelemetry({
phase: "assistant_read",
eventCode: "assistant_read.failed",
message: `Assistant ${operation} read failed`,
level: "warning",
fields: {
operation,
failureCount: query.failureCount,
hasData: Boolean(query.data),
identityConfirmed,
error: (query.error instanceof Error ? `${query.error.name}: ${query.error.message}` : String(query.error ?? "")).slice(0, 240),
},
});
};
recordReadFailure("status", status);
recordReadFailure("dispatches", dispatches);
if (teamSupported) recordReadFailure("team-task-cards", teamRuns);
}, [missingDesktop, status.isError, status.failureCount, dispatches.isError, dispatches.failureCount, teamRuns.isError, teamRuns.failureCount, identityConfirmed, teamSupported]);
usePublishLauncherTaskNotices({...context,
  projectsSuspended:teamSupported && /\bASSISTANT_PROJECTS_SUSPENDED\b/.test(teamRuns.error?.message ?? ""),
  unavailable:!missingDesktop && (launcherNoticeReadFailed(status)||launcherNoticeReadFailed(dispatches)),
  teamUnavailable:teamSupported&&launcherNoticeReadFailed(teamRuns),
 },lang);
 return <LauncherTaskContext.Provider value={missingDesktop ? null : context}>
  {children??<LauncherAssistantTaskSidebar lang={lang}/>}
  {reading && center===identity && <ProjectTaskDialog key={identity} model={context} lang={lang} close={()=>setCenter("")}/>}
  {selected?<LauncherAssistantTaskDetail key={JSON.stringify([identity,selected.id])} task={selected} lang={lang}
   actionsEnabled={reading} cleanupBusy={cleanup.busy} onClose={closeTask} onReview={review} onApproval={approve} onDelete={remove}
   onCloseAutoFocus={event=>restoreFocus(event,returnFocus.current)}/>:null}
  <LauncherTaskCleanupDialog state={cleanup.state} lang={lang} onClose={cleanup.close} onConfirm={()=>{void cleanup.confirm();}} onRetry={()=>{void cleanup.retry();}}
   onCloseAutoFocus={event=>restoreFocus(event,cleanupFocus.current)}/>
 </LauncherTaskContext.Provider>;
}
