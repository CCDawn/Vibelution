import styles from "./LauncherTaskCenter.styles";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, ListChecks } from "lucide-react";
import { copyTextToClipboard, VButton, VChip, VDialog, VStringSelect, VTabs } from "../../../components/vui";
import { indexStates, readProjectIndex, taskKinds } from "../../../api/launcherProjectTasks";
import { useLauncherTasks, type LauncherTaskModel } from "./LauncherTaskContext";
import { taskCardOwner, taskCardState, taskCardTitle } from "./assistantTaskPresentation";
import { buckets, bucketLabels, centerSummary, redactedBrief, type Bucket } from "./taskCenterModel";
import { readLauncherAssistantTaskSource } from "../launcherAssistantTaskReads";

type Lang = "zh" | "en";
export function ProjectTaskDialog({ model, lang, close }: {
  model: LauncherTaskModel; lang: Lang; close: () => void;
}) {
  const zh = lang === "zh";
  const [project, setProject] = useState("");
  const [filter, setFilter] = useState<Bucket>();
  const [offset, setOffset] = useState(0);
  const [feedback, setFeedback] = useState("");
  const identity = model.identity!;
  const supported = Boolean(model.projectIndexSupported);
  const query = useQuery({
    queryKey: ["launcher-assistant", "project-index", identity, offset],
    queryFn: ({ signal }) => readLauncherAssistantTaskSource(identity, signal, () => readProjectIndex(identity, offset)),
    enabled: supported && model.enabled, refetchInterval: 60000, refetchIntervalInBackground: false, retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
  const page = query.isSuccess ? query.data : undefined;
  const projects = new Map<string,string>();
  for (const t of model.tasks) if (t.projectId) projects.set(t.projectId, t.projectName || projects.get(t.projectId) || t.projectId);
  for (const p of page?.projects ?? []) projects.set(p.projectId, p.projectName || projects.get(p.projectId) || p.projectId);
  if (project && !projects.has(project)) projects.set(project,project);
  const label = (id: string) => {
    const name = projects.get(id) || id;
    return [...projects.values()].filter(n => n === name).length > 1 ? name + " · " + id : name;
  };
  const tasks = model.tasks.filter(t => !project || t.projectId === project);
  const groups = centerSummary(tasks);
  const selected = filter ?? buckets.find(k => groups[k].length) ?? "attention";
  const visible = groups[selected];
  const incomplete = model.unavailable || model.teamUnavailable || model.partial || model.invalid > 0;
  const [limit, setLimit] = useState(15);
  const refreshing = model.refreshing || query.isFetching;
  const copy = async () => {
    const ok = await copyTextToClipboard(redactedBrief(tasks,lang,new Date(),incomplete || model.hasNextPage || !!model.historyIncomplete));
    setFeedback(ok ? (zh ? "已复制，未包含任务正文和项目名称" : "Copied without task content or project names")
      : (zh ? "未能复制，请检查剪贴板权限" : "Check clipboard access"));
  };
  const active = page?.projects.filter(p => !project || p.projectId === project);
  return <VDialog open title={zh ? "跨项目任务中心" : "Project task center"} size="lg"
    onOpenChange={open => { if (!open) close(); }}
    footer={<>
      <VButton variant="ghost" isPending={refreshing} onPress={()=>{setFeedback("");void model.refresh().then(()=>{if(supported && !query.isFetching)void query.refetch();});}}>{zh?"刷新进度":"Refresh"}</VButton>
      <VButton variant="secondary" isDisabled={!tasks.length || refreshing} onPress={()=>void copy()}>{zh?"复制脱敏简报":"Copy safe brief"}</VButton>
      <VButton variant="primary" onPress={close}>{zh?"完成":"Done"}</VButton>
    </>}>
    <div className={styles.body} data-project-task-center="">
      <VStringSelect ariaLabel={zh?"筛选项目":"Filter projects"} value={project || "*"}
        onValueChange={id=>{setProject(id==="*"?"":id);setFilter(undefined);setLimit(15);setFeedback("");}}
        options={[{value:"*",label:zh?"全部项目":"All projects"},...[...projects.keys()].map(id=>({value:id,label:label(id)}))]}/>
      <p className={styles.hint}>{zh?"助理派遣与团队运行 · 仅统计已加载记录":"Assistant and team tasks · loaded records only"}</p>
      {incomplete && <p role="status">{zh?"有记录暂时无法核实，请刷新后核对。":"Some records are unverified. Refresh to check."}</p>}
      <VTabs aria-label={zh?"按进度筛选":"Filter by progress"} value={selected}
        onValueChange={key=>{setFilter(key as Bucket);setLimit(15);}}
        listClassName={styles.tabs} triggerClassName={styles.tab}
        items={buckets.map(k=>({id:k,label:bucketLabels[lang][k]+" "+(incomplete&&!groups[k].length?"—":groups[k].length)}))}/>
      {!visible.length && <p className={styles.empty}>{model.loading?(zh?"正在读取任务…":"Loading…"):incomplete?(zh?"暂无可核实的记录":"No verified records"):(zh?"已加载记录中没有此类任务":"No matches in loaded tasks")}</p>}
      <div className={styles.list}>{visible.slice(0,limit).map(t=>
        <VButton key={t.id} variant="ghost" contentLayout="plain" className={styles.row}
          onClick={e=>{close();model.openTask(t,e.currentTarget);}}>
          <span className={styles.label}>
            <strong className={styles.title}>{taskCardTitle(t,lang)}</strong>
            <span className={styles.subtitle}>{t.projectId ? label(t.projectId) : (zh?"项目待确认":"Project unknown")} · {taskCardOwner(t,lang)}</span>
          </span>
          <VChip tone={selected==="attention"?"warning":"neutral"}>{selected==="verify"?bucketLabels[lang].verify:taskCardState(t,lang)}</VChip><ArrowUpRight size={14} aria-hidden="true"/>
        </VButton>)}</div>
      {limit<visible.length && <VButton variant="ghost" onPress={()=>setLimit(limit+15)}>{zh?"查看更多":"Show more"}</VButton>}
      {model.hasNextPage && <VButton variant="secondary" isPending={model.loadingMore} onPress={()=>void model.more("all")}>{zh?"加载更多团队记录":"Load more team runs"}</VButton>}
      {supported && <section className={styles.activity}>
        <strong>{zh?"项目活动":"Project activity"}</strong>
        <p className={styles.hint}>{zh?"来自已授权的活动索引，可能与上方重复。空索引不代表项目空闲。":"Authorized index only. Entries can overlap. An empty index does not imply idle."}</p>
        {query.isFetching && <p role="status">{zh?"正在核对各项目…":"Checking projects…"}</p>}
        {query.isError && <p role="status">{zh?"暂时无法读取活动，请刷新重试。":"Activity unavailable. Refresh to retry."}</p>}
        {page && <small>{zh?"读取于 ":"Checked "}{new Date(page.observedAt).toLocaleString(lang)}</small>}
        {active?.map(p=><div key={p.projectId} className={styles.project}>
          <strong className={styles.projectName}>{label(p.projectId)}</strong>
          {!p.index ? <span>{p.state==="not_authorized"?(zh?"缺少任务读取授权":"Task access required"):(zh?"状态待核实":"Status unavailable")}</span> : <>
            <span className={styles.hint}>{zh?"已列出 ":"Indexed tasks shown "}{p.index.tasks.length} / {p.index.total}</span>
            {p.index.tasks.map(t=><div className={styles.entry} key={t.taskId}>
              <span>{zh?["命令行任务","子会话","会话任务","科研任务"][taskKinds.indexOf(t.kind)]:t.kind.replaceAll("_"," ")} · {zh?["排队中","已发送","运行中","空闲"][indexStates.indexOf(t.status)]:t.status}</span>
              <small>{new Date(t.updatedAt).toLocaleString(lang)}</small>
            </div>)}
          </>}
        </div>)}
        {page && !active?.length && <p>{zh?"当前索引页没有匹配项目":"No matching projects on this page"}</p>}
        {(offset>0 || (page && page.totalProjects>offset+12)) && <div className={styles.paging}>
          {offset>0 && <VButton variant="ghost" onPress={()=>{setOffset(offset-12);setProject("");}}>{zh?"上一页项目":"Previous projects"}</VButton>}
          {page && page.totalProjects>offset+12 && <VButton variant="ghost" onPress={()=>{setOffset(offset+12);setProject("");}}>{zh?"下一页项目":"Next projects"}</VButton>}
        </div>}
      </section>}
      <p role="status" className={styles.feedback}>{feedback}</p>
    </div>
  </VDialog>;
}

export function LauncherTaskCenter({lang,onNavigate}:{lang:Lang;onNavigate?:()=>void}) {
  const model=useLauncherTasks()!;
  const attention=centerSummary(model.tasks).attention.length;
  return <VButton variant="secondary" density="compact" icon={<ListChecks size={14}/>} aria-haspopup="dialog"
      isDisabled={!model.enabled} onPress={()=>{onNavigate?.();model.showCenter?.();}}>
      {lang==="zh"?"跨项目任务中心":"Project tasks"}{attention>0?" · "+attention:""}
    </VButton>;
}
