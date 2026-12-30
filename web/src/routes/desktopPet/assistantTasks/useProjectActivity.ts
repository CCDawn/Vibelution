import { useInfiniteQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { indexStates, readProjectIndex, runStates, taskKinds, type ProjectIndex, type RunActivity, type RunFeed } from "../../../api/launcherProjectTasks";
import { readLauncherAssistantTaskSource } from "../launcherAssistantTaskReads";
import type { AssistantTask } from "./assistantTeamRunTasks";

type IndexedTask = NonNullable<ProjectIndex["projects"][number]["index"]>["tasks"][number];
type Entry = {key: string; projectId: string; name: string; group: "active" | "attention"} &
  ({task: IndexedTask} | {kind: RunFeed["kind"]; run: RunActivity});

export function activityLabel(entry: Entry, zh: boolean) {
  if ("run" in entry) {
    const kind = entry.kind === "team_run" ? (zh?"团队流程":"Team workflow") : (zh?"科研任务":"Research");
    const status = entry.run.status;
    return kind + " · " + (zh ? ["已创建","运行中","待确认","待人工确认","受阻","已暂停","待核对"][runStates.indexOf(status)] : status.replaceAll("_"," "));
  }
  const {task} = entry;
  const kind = zh ? ["命令行任务","子会话","会话任务","科研任务"][taskKinds.indexOf(task.kind)] : task.kind.replaceAll("_"," ");
  const state = zh ? ["排队中","已发送","运行中","空闲"][indexStates.indexOf(task.status)] : task.status;
  return kind + " · " + state;
}

export function activityDetail(entry: Entry, zh: boolean) {
  const time = (iso:string) => new Date(iso).toLocaleString(zh?"zh":"en");
  if ("task" in entry) return [entry.task.taskId, time(entry.task.updatedAt)].join(" · ");
  const {nodeId,attempt,pending,flowId,teamId,runId,changedAt} = entry.run;
  return [nodeId, attempt && (zh?"第 "+attempt+" 次":"Attempt "+attempt),
    pending && (zh?pending+" 项待确认":pending+" pending"),
    changedAt && (zh?"检测到进展 ":"Change observed ")+time(changedAt),
    flowId || teamId, runId].filter(Boolean).join(" · ");
}

export function coverageLabel(feed: RunFeed, zh: boolean) {
  const kind = feed.kind === "team_run" ? (zh?"团队流程":"Team") : (zh?"科研任务":"Research");
  const counts = feed.items.length+" / "+feed.total;
  const state = feed.state === "not_authorized" ? (zh?"未授权":"Access required")
    : feed.state === "unavailable" ? (zh?"暂不可读":"Unavailable")
    : feed.state === "partial" ? (zh?"部分 ":"Partial ")+counts : counts;
  return kind+" "+state;
}

// Compare consecutive authorized observations of the same owner only. Heartbeats
// and a fresh read time alone never constitute progress.
function trackChanges(page: ProjectIndex, prior?: ProjectIndex) {
  for (const project of page.projects) {
    const previous = prior?.projects.find(p=>p.projectId===project.projectId);
    for (const feed of project.runs ?? []) {
      const items = previous?.runs?.find(f=>f.kind===feed.kind)?.items;
      for (const run of feed.items) {
        const old = items?.find(r=>r.runId===run.runId && r.teamId===run.teamId && r.flowId===run.flowId);
        if (old && run.progressFingerprint && old.progressFingerprint) {
          run.changedAt = old.progressFingerprint === run.progressFingerprint ? old.changedAt : page.observedAt;
        }
      }
    }
  }
  return page;
}

export function useProjectActivity(identity: string, enabled: boolean, canRead: () => boolean, tasks: AssistantTask[]) {
  const client = useQueryClient();
  const queryKey = ["launcher-assistant","project-index",identity];
  const query = useInfiniteQuery({
    queryKey, enabled, initialPageParam: 0,
    queryFn: ({signal,pageParam}) => readLauncherAssistantTaskSource(identity, signal, async () => {
      const page = await readProjectIndex(identity,pageParam);
      const prior = client.getQueryData<InfiniteData<ProjectIndex>>(queryKey)?.pages.find(p=>p.offset===pageParam);
      return trackChanges(page,prior);
    }, canRead),
    getNextPageParam: page => page.offset + 12 < page.totalProjects ? page.offset + 12 : undefined,
    refetchInterval: q => !enabled ? false : q.state.status === "error" ? 30000 :
      q.state.data?.pages.some(page=>page.projects.some(p=>p.index?.total || p.runs?.some(f=>f.total))) ? 5000 : 12000,
    refetchIntervalInBackground: false, refetchOnWindowFocus: false,
    retry: false, gcTime: 0,
  });
  if (!enabled) return undefined;
  const pages = query.isSuccess ? query.data.pages : [];
  const total = pages[0]?.totalProjects ?? 0;
  const unique = new Map(pages.flatMap(page => page.projects.map(p => [p.projectId,p] as const)));
  const projects = [...unique.values()];
  const seen = new Set<string>();
  for (const t of tasks) {
    if (!t.projectId) continue;
    if (t.kind==="dispatch" && t.nativeTaskId) seen.add(t.projectId+"/"+t.nativeTaskId);
    if (t.kind==="team_run" && t.runId) seen.add([t.projectId,"team_run",t.teamId,t.flowId,t.runId].join("/"));
  }
  const entries: Entry[] = [];
  for (const p of projects) {
    const owner = {projectId:p.projectId,name:p.projectName || p.projectId};
    for (const feed of p.runs ?? []) {
      for (const run of feed.items) {
        const key = [p.projectId,feed.kind,run.teamId,run.flowId,run.runId].join("/");
        if (seen.has(key)) continue;
        seen.add(key);
        const group = ["running","created"].includes(run.status) && !run.pending ? "active" : "attention";
        entries.push({...owner,key,run,kind:feed.kind,group});
      }
    }
    for (const task of p.index?.tasks ?? []) {
      const key = p.projectId+"/"+task.taskId;
      if (seen.has(key)) continue;
      seen.add(key);
      entries.push({...owner,key,task,group:"active"});
    }
  }
  entries.sort((a,b)=>"task" in a && "task" in b ? Date.parse(b.task.updatedAt)-Date.parse(a.task.updatedAt)
    : Number("task" in a)-Number("task" in b));
  const feeds = projects.flatMap(p=>p.runs ?? []);
  const legacy = projects.some(p=>!p.runs);
  const partial = projects.length !== total || projects.some(p=>!p.index || p.index.total > p.index.tasks.length)
    || feeds.some(f=>f.state!=="ready");
  const summary = (zh: boolean) => {
    if (query.isPending) return zh ? "正在读取项目活动…" : "Checking projects…";
    if (query.isError) return zh ? "项目活动暂时无法读取" : "Activity unavailable";
    if (!total) return zh ? "尚未连接项目" : "Connect a project in Projects & branches";
    if (!feeds.length && projects.every(p=>p.state==="not_authorized")) return zh ? "缺少任务读取授权" : "Task access required";
    if (feeds.some(f=>f.state==="not_authorized")) return zh?"部分流程未授权":"Some runs need access";
    if (partial) return zh ? "部分项目活动待核实" : "Some projects unverified";
    if (legacy) return zh ? "部分项目未接入流程监测" : "Some run feeds unsupported";
    return zh ? total+" 个项目 · 自动更新" : total+" projects · Auto-refresh";
  };
  return {projects,entries,summary,observedAt:pages[0]?.observedAt,unknown:!total || partial || legacy,
    pending:query.isPending, fetching:query.isFetching, hasMore:query.hasNextPage,
    more:query.fetchNextPage, refresh:query.refetch};
}
