import { useInfiniteQuery } from "@tanstack/react-query";
import { indexStates, readProjectIndex, taskKinds, type ProjectIndex } from "../../../api/launcherProjectTasks";
import { readLauncherAssistantTaskSource } from "../launcherAssistantTaskReads";
import type { AssistantTask } from "./assistantTeamRunTasks";

type IndexedTask = NonNullable<ProjectIndex["projects"][number]["index"]>["tasks"][number];

export function activityLabel(task: IndexedTask, zh: boolean) {
  const kind = zh ? ["命令行任务","子会话","会话任务","科研任务"][taskKinds.indexOf(task.kind)] : task.kind.replaceAll("_"," ");
  const state = zh ? ["排队中","已发送","运行中","空闲"][indexStates.indexOf(task.status)] : task.status;
  return kind + " · " + state;
}

export function useProjectActivity(identity: string, enabled: boolean, canRead: () => boolean, tasks: AssistantTask[]) {
  const query = useInfiniteQuery({
    queryKey: ["launcher-assistant","project-index",identity], enabled, initialPageParam: 0,
    queryFn: ({signal,pageParam}) => readLauncherAssistantTaskSource(identity, signal, () => readProjectIndex(identity,pageParam), canRead),
    getNextPageParam: page => page.offset + 12 < page.totalProjects ? page.offset + 12 : undefined,
    refetchInterval: 60000, refetchIntervalInBackground: false, refetchOnWindowFocus: false,
    retry: false, gcTime: 0,
  });
  if (!enabled) return undefined;
  const pages = query.isSuccess ? query.data.pages : [];
  const total = pages[0]?.totalProjects ?? 0;
  const unique = new Map(pages.flatMap(page => page.projects.map(p => [p.projectId,p] as const)));
  const projects = [...unique.values()];
  const seen = new Set(tasks.flatMap(t => t.kind === "dispatch" && t.nativeTaskId && t.projectId
    ? [t.projectId + "/" + t.nativeTaskId] : []));
  const entries = projects.flatMap(p => (p.index?.tasks ?? []).flatMap(task => {
    const key = p.projectId + "/" + task.taskId;
    if (seen.has(key)) return [];
    seen.add(key);
    return [{key,task,projectId:p.projectId,name:p.projectName || p.projectId}];
  })).sort((a,b)=>Date.parse(b.task.updatedAt)-Date.parse(a.task.updatedAt));
  const count = projects.reduce((n,p)=>n+(p.index?.total ?? 0),0);
  const partial = projects.length !== total || projects.some(p=>!p.index || p.index.total > p.index.tasks.length);
  const summary = (zh: boolean) => {
    if (query.isPending) return zh ? "正在读取项目活动…" : "Checking projects…";
    if (query.isError) return zh ? "项目活动暂时无法读取" : "Activity unavailable";
    if (!total) return zh ? "尚未连接项目" : "Connect a project in Projects & branches";
    if (!count && projects.every(p=>p.state==="not_authorized")) return zh ? "缺少任务读取授权" : "Task access required";
    if (!count && partial) return zh ? "部分项目活动待核实" : "Some projects unverified";
    if (!count) return zh ? "已连接，索引暂无任务" : "Connected · no indexed tasks";
    return zh ? total+" 个项目 · "+count+" 条活动"+(partial?"（部分）":"")
      : total+" projects · "+count+" activities"+(partial?" (partial)":"");
  };
  return {projects,entries,summary,observedAt:pages[0]?.observedAt,unknown:!total || partial,
    pending:query.isPending, fetching:query.isFetching, hasMore:query.hasNextPage,
    more:query.fetchNextPage, refresh:query.refetch};
}
