import type {useProjectActivity} from "./useProjectActivity";
import { hasLauncherStateRefreshBridge, refreshLauncherState } from "../../../api/launcher";
import { openLauncherFromAssistant } from "../../../api/launcherAssistant";
import {centerSummary} from "./taskCenterModel";
import {createContext,useContext,useRef,useEffect} from "react";
import type {AssistantTask} from "./assistantTeamRunTasks";
import {usePublishLauncherNotices, type LauncherNotice} from "../../../app/LauncherNotifications";
export type TaskReviewRequest={plan?:boolean;task:AssistantTask;nonce:string;identity:string};
export type LauncherTaskModel={showCenter?:()=>void;projectIndexSupported?:boolean;activity?:ReturnType<typeof useProjectActivity>;identity?:string;tasks:AssistantTask[];loading:boolean;unavailable:boolean;refreshing:boolean;teamUnavailable:boolean;projectsSuspended?:boolean;partial:boolean;historyIncomplete?:boolean;legacyUnrecoverable?:number;invalid:number;enabled:boolean;shown:number;hasNextPage:boolean;loadingMore:boolean;selectedId:string|null;cleanableCount:number;cleanupBusy:boolean;canCleanCompleted:boolean;refresh:()=>Promise<void>;more:(group:"attention"|"active"|"ended"|"all")=>Promise<void>;openTask:(task:AssistantTask,trigger?:HTMLElement)=>void;remove:(task:AssistantTask)=>void;cleanCompleted:()=>void;reviewRequest:TaskReviewRequest|null};
export const LauncherTaskContext=createContext<LauncherTaskModel|null>(null);
export const useLauncherTasks=()=>useContext(LauncherTaskContext);

/** The shared task owner publishes once for both desktop and mobile navigation. */
export function usePublishLauncherTaskNotices(model:LauncherTaskModel,lang:"zh"|"en"){
 const zh=lang==="zh";
 const suspended=model.projectsSuspended && model.teamUnavailable;
 const canReconnect=suspended && hasLauncherStateRefreshBridge();
 const reconnect=async()=>{
  // The native inventory owns reconciliation. Only a successful read clears the warning.
  try {
   if(canReconnect) await refreshLauncherState();
   else await openLauncherFromAssistant();
  } finally { await model.refresh(); }
 };
 const unverified=model.partial||model.invalid>0;
 const legacyGap=(model.legacyUnrecoverable??0)>0;
 const actions=[{id:"refresh",label:zh?"再试一次":"Try again",pending:model.refreshing,run:model.refresh}];
 const progressDetails=(zh?"部分任务的最新状态暂时无法核实，已核实的信息仍可查看。":"The latest status of some tasks could not be verified. Previously verified information is still available.")
  +(legacyGap?(zh?"部分旧任务缺少关联记录，历史进度无法补查。":" Some older tasks lack association records, so their historical progress cannot be recovered."):"");
 const notices: LauncherNotice[]=[];
 if(suspended) notices.push({
  id:"assistant-project-connection",kind:"project-connection",tone:"warning",
  title:zh?"项目连接异常":"Project connection unavailable",
  description:zh?"项目连接已暂停，团队任务进度无法更新。请检查项目目录是否可用。":"Project access is paused. Check the project folders to resume team progress updates.",
  actions:[{id:"reconnect",label:canReconnect?(zh?"重新连接":"Reconnect"):(zh?"打开启动管理":"Open Launcher"),pending:model.refreshing,run:reconnect}],
 });
 if(model.unavailable) notices.push({
  id:"assistant-task-status",kind:"connection",tone:"warning",features:["tasks"],
  title:zh?"暂时查不到任务进度":"Task progress is unavailable",
  description:zh?"稍后再试一次。":"Try again in a moment.",actions,
 });
 else if(model.teamUnavailable && !suspended) notices.push({
  id:"assistant-team-status",kind:"task-progress",tone:"warning",
  title:zh?"团队任务进度未更新":"Team progress unavailable",
  description:zh?"暂时无法读取团队任务，其他任务仍可查看。":"Team progress could not refresh. Other tasks remain available.",actions,
 });
 else if(!suspended && unverified) notices.push({
  id:"assistant-task-progress",kind:"task-progress",tone:"warning",features:["tasks"],
  title:zh?"部分任务进度待核对":"Some task progress needs verification",
  description:progressDetails,actions,
 });
 // Only announce transitions observed in this identity. Historical pages,
 // reopening the window and recovering an unavailable feed are not new events.
 const previous=useRef(new Map<string,string>());
 const changed=useRef(new Set<string>());
 const ready=!!model.identity && model.enabled && !notices.length && !model.loading &&
  !model.unavailable && !model.teamUnavailable && !model.refreshing;
 const owner=useRef(model.identity);
 const fresh=new Set(changed.current);
 if(owner.current!==model.identity || !model.enabled || notices.length) fresh.clear();
 if(ready && owner.current===model.identity){
  for(const task of model.tasks){
   if(previous.current.get(task.id)==="running" && task.state!=="running") fresh.add(task.id);
  }
 }
 const pending=model.tasks.filter(task=>fresh.has(task.id) && task.sourceAvailable && task.receiptBound);
 const {attention,verify}=centerSummary(pending);
 useEffect(()=>{
  if(owner.current!==model.identity || !model.enabled || notices.length && !notices.some(n=>n.id==="assistant-task-brief")){
   owner.current=model.identity;
   previous.current.clear();
   changed.current.clear();
  }
  if(ready){
   previous.current=new Map(model.tasks.map(task=>[task.id,task.state]));
   changed.current=new Set([...attention,...verify].map(task=>task.id));
  }
 });
 if(!notices.length && model.enabled && model.showCenter && !model.loading && !model.teamUnavailable){
  if(attention.length || verify.length) notices.push({
   id:"assistant-task-brief",kind:"task-progress",tone:"info",
   title:zh?"任务提醒":"Task reminder",
   description:zh?`任务有更新，${attention.length} 项待处理，${verify.length} 项待验收。`:
    `Updated tasks: ${attention.length} need attention, ${verify.length} await review.`,
   actions:[{id:"open-tasks",label:zh?"查看任务":"View tasks",run:model.showCenter}],
  });
 }
 usePublishLauncherNotices(notices);
}
