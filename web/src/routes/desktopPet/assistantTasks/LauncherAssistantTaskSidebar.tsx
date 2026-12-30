import {activityLabel,activityDetail} from "./useProjectActivity";
import {LauncherTaskCenter} from "./LauncherTaskCenter";
import {useEffect,useState} from "react";
import {Bot,LoaderCircle,UsersRound} from "lucide-react";
import {VButton,VTabs,VSkeleton} from "../../../components/vui";
import {usePublishLauncherNotices} from "../../../app/LauncherNotifications";
// Approved reuse boundary: use the existing Agent-card recipe as the geometry authority.
// Do not import its Agent/Session directory controller or alter ordinary conversation code.
import agentStyles from "../../AgentConversationDirectory.styles";
import {useLauncherTasks} from "./LauncherTaskContext";
import {taskProgressLine,taskCardOwner,taskCardState,taskCardTitle} from "./assistantTaskPresentation";
import {taskGroup} from "./assistantTaskCleanup";
import styles from "./LauncherAssistantTaskSidebar.styles";
import type {AssistantTask} from "./assistantTeamRunTasks";
import {COPY} from "./assistantTaskCopy";

type Group="attention"|"active"|"ended";
function TaskRow({task,lang,onNavigate}:{task:AssistantTask;lang:"zh"|"en";onNavigate?:()=>void}){
 const model=useLauncherTasks()!;
 const title=taskCardTitle(task,lang),owner=taskCardOwner(task,lang),state=taskCardState(task,lang);
 const progressText=taskProgressLine(task,lang);
 const active=model.selectedId===task.id;
 const tone=task.state==="running"||task.state==="stopping"?"running":task.state==="waiting_user"||task.state==="waiting_input"?"approval":task.state==="failed"?"error":"none";
 const indicator=tone==="running"?agentStyles.agentActivityRunning:tone==="approval"?agentStyles.agentActivityApproval:tone==="error"?agentStyles.agentActivityError:"";
 const avatar=task.kind==="team_run"?<UsersRound size={16}/>:task.agentName&&task.agentName!==task.agentId?Array.from(task.agentName)[0]:<Bot size={16}/>;
 return <article aria-label={title} data-assistant-task-id={task.id} tabIndex={-1} data-task-state={task.state} data-task-kind={task.kind} className={styles.row}>
  <VButton variant="ghost" contentLayout="plain" className={[agentStyles.agentRow,active?agentStyles.agentRowActive:""].join(" ")}
   aria-label={[title,owner,state,progressText].filter(Boolean).join(" · ")} aria-haspopup="dialog" aria-expanded={active} data-selected={active?"true":undefined} data-assistant-task-open
   tooltip={[title,owner,state,progressText].filter(Boolean).join(" · ")} onClick={event=>{onNavigate?.();model.openTask(task,event.currentTarget);}}>
   <span className={agentStyles.agentAvatar} aria-hidden="true">{avatar}</span>
   <span className={agentStyles.agentCopy}>
    <span className={agentStyles.agentTitleRow}><span className={agentStyles.agentTitle} data-task-title>{title}</span></span>
    <span className={agentStyles.agentMeta}><span className={agentStyles.agentMetaItem}>{owner} · {state}</span></span>
    {progressText && <span className={styles.progress}>{progressText}</span>}
   </span>
   <span className={agentStyles.agentStatusSlot} aria-label={state} title={state}>
    {tone!=="none"?<span className={[agentStyles.agentActivity,indicator].join(" ")}>
     {tone==="error"?null:<LoaderCircle size={11} aria-hidden="true" className={agentStyles.agentActivitySpinner}/>}
    </span>:null}
   </span>
  </VButton>
 </article>;
}
export function LauncherAssistantTaskSidebar({lang="zh",onNavigate}:{lang?:"zh"|"en";onNavigate?:()=>void}){
 const model=useLauncherTasks();
 const [chosen,setChosen]=useState<{identity:string|undefined;group:Group;manual?:boolean}|null>(null);const copy=COPY[lang];
 const groups:Group[]=["attention","active","ended"];
 const activity=model?.activity;
 const entries=activity?.entries??[];
 const initial=groups.find(value=>entries.some(e=>e.group===value) || model?.tasks.some(task=>taskGroup(task)===value))??"attention";
 const uncertain=model?.tasks.some(t=>t.state==="unknown");
 const settled=Boolean(model?.enabled&&!model.loading&&!model.refreshing&&!activity?.pending);
 const warning=model?.unavailable?copy.unavailable:model?.teamUnavailable?copy.teamUnavailable:model?.partial?copy.teamPartial:model?.invalid?copy.invalid:"";
 const hostedNotices=usePublishLauncherNotices([]);
 useEffect(()=>{
  if(!model || !settled || !(model.tasks.length || entries.length))return;
  if(chosen?.identity===model.identity && (chosen?.manual || chosen?.group===initial ||
   (uncertain && initial==="attention" && !entries.some(e=>e.group==="attention"))))return;
  setChosen({identity:model.identity,group:initial});
 },[model?.identity,model?.tasks.length,entries.length,settled,initial,chosen,uncertain,entries]);
 if(!model)return null;
 const count=(group:Group)=>{
  const known=model.tasks.filter(task=>taskGroup(task)===group).length+entries.filter(e=>e.group===group).length;
  if(model.loading&&!model.tasks.length)return "…";
  if(!known&&(activity?.unknown||!model.enabled||model.unavailable||model.teamUnavailable))return "—";
  return known;
 };
 const group=chosen&&chosen.identity===model.identity?chosen.group:initial;
 const native=entries.filter(e=>e.group===group);
 const filtered=model.tasks.filter(task=>taskGroup(task)===group);
 const size=filtered.length+native.length;
 return <section className={styles.root} aria-label={copy.label} data-assistant-task-cards>
  <LauncherTaskCenter lang={lang} onNavigate={onNavigate}/>
  {activity && <p role="status" className={styles.scope}>{activity.summary(lang==="zh")}</p>}
  {activity?.observedAt && <small className={styles.checked}>{lang==="zh"?"上次检查 ":"Checked "}{new Date(activity.observedAt).toLocaleTimeString(lang)}</small>}
  <VTabs value={group} onValueChange={value=>setChosen({identity:model.identity,group:value as Group,manual:true})} aria-label={lang==="zh"?"任务分类":"Task categories"}
   className={styles.tabs} listClassName={styles.tabList} triggerClassName={styles.tab}
   items={groups.map(value=>({id:value,label:(value==="attention"?(lang==="zh"?"待处理":"Needs you"):copy[value])+" "+count(value)}))}/>
  {warning&&!hostedNotices?<div className={styles.notice} role="status"><span>{warning}</span><VButton variant="ghost" density="compact" isPending={model.refreshing} onClick={()=>{void model.refresh();}}>{copy.refresh}</VButton></div>:null}
  {model.loading&&!model.tasks.length?<div role="status" aria-label={copy.loading} className={styles.list}><VSkeleton className="h-12"/><VSkeleton className="h-12"/></div>:null}
  <div className={size?styles.list:styles.emptyList} data-task-group={group}>{filtered.slice(0,model.shown).map(task=><TaskRow key={task.id} task={task} lang={lang} onNavigate={onNavigate}/>)}
   {native.slice(0,Math.max(0,model.shown-filtered.length)).map(entry=>
    <div key={entry.key} className={styles.indexRow}>
     <strong className={agentStyles.agentTitle} title={entry.name}>{entry.name}</strong>
     <span>{activityLabel(entry,lang==="zh")}</span>
     <small className={styles.progress} title={activityDetail(entry,lang==="zh")}>{activityDetail(entry,lang==="zh")}</small>
    </div>)}
  </div>
  {!model.loading&&!warning&&!size&&!activity?.unknown?<p className={styles.empty}>{lang==="zh"?"暂无此类任务":"No tasks in this category"}</p>:null}
  {size>model.shown||model.hasNextPage?<VButton variant="ghost" density="compact" isPending={model.loadingMore} onClick={()=>{void model.more(group);}}>{copy.more}</VButton>:null}
 </section>;
}
