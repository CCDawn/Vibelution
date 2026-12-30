import styles from "./LauncherTaskCenter.styles";
import { useState } from "react";
import { ArrowUpRight, ListChecks } from "lucide-react";
import { copyTextToClipboard, VButton, VChip, VDialog, VStringSelect, VTabs } from "../../../components/vui";
import { activityLabel, activityDetail, coverageLabel } from "./useProjectActivity";
import { useLauncherTasks, type LauncherTaskModel } from "./LauncherTaskContext";
import { taskProgressLine, taskCardOwner, taskCardState, taskCardTitle } from "./assistantTaskPresentation";
import { buckets, bucketLabels, centerSummary, redactedBrief, type Bucket } from "./taskCenterModel";

type Lang = "zh" | "en";
export function ProjectTaskDialog({ model, lang, close }: {
  model: LauncherTaskModel; lang: Lang; close: () => void;
}) {
  const zh = lang === "zh";
  const [project, setProject] = useState("");
  const [filter, setFilter] = useState<Bucket>();
  const [feedback, setFeedback] = useState("");
  const activity = model.activity;
  const entries = (activity?.entries ?? []).filter(e => !project || e.projectId === project);
  const projects = new Map<string,string>();
  for (const t of model.tasks) if (t.projectId) projects.set(t.projectId, t.projectName || projects.get(t.projectId) || t.projectId);
  activity?.projects.forEach((p,i) => projects.set(p.projectId, p.projectName ||
    (zh ? "项目 " : "Project ") + (i+1)));
  if (project && !projects.has(project)) projects.set(project,project);
  const label = (id: string) => {
    const name = projects.get(id) || id;
    return [...projects.values()].filter(n => n === name).length > 1 ? name + " · " + id : name;
  };
  const tasks = model.tasks.filter(t => !project || t.projectId === project);
  const groups = centerSummary(tasks);
  const count = (k: Bucket) => groups[k].length + entries.filter(e=>e.group===k).length;
  const selected = filter ?? buckets.find(count) ?? "attention";
  const visible = groups[selected];
  const incomplete = model.unavailable || model.teamUnavailable || model.partial || model.invalid > 0;
  const [limit, setLimit] = useState(15);
  const refreshing = model.refreshing || activity?.fetching;
  const copy = async () => {
    const ok = await copyTextToClipboard(redactedBrief(tasks,lang,new Date(),incomplete || model.hasNextPage || !!model.historyIncomplete));
    setFeedback(ok ? (zh ? "已复制，未包含任务正文和项目名称" : "Copied without task content or project names")
      : (zh ? "未能复制，请检查剪贴板权限" : "Check clipboard access"));
  };
  const active = activity?.projects.filter(p => !project || p.projectId === project);
  return <VDialog open title={zh ? "跨项目任务中心" : "Project task center"} size="lg"
    onOpenChange={open => { if (!open) close(); }}
    footer={<>
      <VButton variant="ghost" isPending={refreshing} onPress={()=>{setFeedback("");void model.refresh();}}>{zh?"刷新进度":"Refresh"}</VButton>
      <VButton variant="secondary" isDisabled={!tasks.length || refreshing} onPress={()=>void copy()}>{zh?"复制脱敏简报":"Copy safe brief"}</VButton>
      <VButton variant="primary" onPress={close}>{zh?"完成":"Done"}</VButton>
    </>}>
    <div className={styles.body} data-project-task-center="">
      <VStringSelect ariaLabel={zh?"筛选项目":"Filter projects"} value={project || "*"}
        onValueChange={id=>{setProject(id==="*"?"":id);setFilter(undefined);setLimit(15);setFeedback("");}}
        options={[{value:"*",label:zh?"全部项目":"All projects"},...[...projects.keys()].map(id=>({value:id,label:label(id)}))]}/>
      <p className={styles.hint}>{zh?"仅统计已加载记录。简报只含助理派单和关联团队。":"Loaded records only. Brief covers assistant and team tasks."}</p>
      {incomplete && <p role="status">{zh?"有记录暂时无法核实，请刷新后核对。":"Some records are unverified. Refresh to check."}</p>}
      <VTabs aria-label={zh?"按进度筛选":"Filter by progress"} value={selected}
        onValueChange={key=>{setFilter(key as Bucket);setLimit(15);}}
        listClassName={styles.tabs} triggerClassName={styles.tab}
        items={buckets.map(k=>({id:k,label:bucketLabels[lang][k]+" "+((incomplete||activity?.unknown)&&!count(k)?"—":count(k))}))}/>
      {!count(selected) && !activity?.unknown && <p className={styles.empty}>{model.loading?(zh?"正在读取任务…":"Loading…"):incomplete?(zh?"暂无可核实的记录":"No verified records"):(zh?"已加载记录中没有此类任务":"No matches in loaded tasks")}</p>}
      <div className={styles.list}>{visible.slice(0,limit).map(t=>{
        const progress=taskProgressLine(t,lang);
        return <VButton key={t.id} variant="ghost" contentLayout="plain" className={styles.row}
          onClick={e=>{close();model.openTask(t,e.currentTarget);}}>
          <span className={styles.label}>
            <strong className={styles.title}>{taskCardTitle(t,lang)}</strong>
            <span className={styles.subtitle}>{t.projectId ? label(t.projectId) : (zh?"项目待确认":"Project unknown")} · {taskCardOwner(t,lang)}</span>
            {progress && <span className={styles.progress}>{progress}</span>}
          </span>
          <VChip tone={selected==="attention"?"warning":"neutral"}>{selected==="verify"?bucketLabels[lang].verify:taskCardState(t,lang)}</VChip><ArrowUpRight size={14} aria-hidden="true"/>
        </VButton>;})}
        {entries.filter(e=>e.group===selected).map(entry=>
          <div className={styles.entry} key={entry.key}>
            <strong>{activityLabel(entry,zh)}</strong>
            <span className={styles.progress}>{label(entry.projectId)} · {activityDetail(entry,zh)}</span>
          </div>)}
      </div>
      {limit<visible.length && <VButton variant="ghost" onPress={()=>setLimit(limit+15)}>{zh?"查看更多":"Show more"}</VButton>}
      {model.hasNextPage && <VButton variant="secondary" isPending={model.loadingMore} onPress={()=>void model.more("all")}>{zh?"加载更多团队记录":"Load more team runs"}</VButton>}
      {activity && <section className={styles.activity}>
        <strong>{activity.summary(zh)}</strong>
        <p className={styles.hint}>{zh?"仅显示已授权的工作台任务。":"Only authorized workbench activity is shown."}</p>
        {activity.observedAt && <small>{zh?"读取于 ":"Checked "}{new Date(activity.observedAt).toLocaleString(lang)}</small>}
        {active?.map(p=><div key={p.projectId} className={styles.project}>
          <strong className={styles.projectName}>{label(p.projectId)}</strong>
          {!p.index ? <span>{p.state==="not_authorized"?(zh?"缺少任务读取授权":"Task access required"):(zh?"状态待核实":"Status unavailable")}</span> : <>
            <span className={styles.hint}>{zh?"任务索引 ":"Index returned "}{p.index.tasks.length} / {p.index.total}</span>
          </>}
          <span className={styles.hint}>{p.runs?.map(f=>coverageLabel(f,zh)).join(" · ") ??
            (zh?"当前服务未提供团队和科研活动列表":"No team or research feed from this host")}</span>
        </div>)}
        {activity.hasMore && <VButton variant="ghost" isPending={activity.fetching}
          onPress={()=>void activity.more()}>{zh?"加载更多项目":"Load more projects"}</VButton>}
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
