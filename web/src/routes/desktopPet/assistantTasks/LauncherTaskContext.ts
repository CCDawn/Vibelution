import {createContext,useContext} from "react";
import type {AssistantTask} from "./assistantTeamRunTasks";
import {usePublishLauncherNotices} from "../../../app/LauncherNotifications";
export type TaskReviewRequest={task:AssistantTask;nonce:string;identity:string};
export type LauncherTaskModel={identity?:string;tasks:AssistantTask[];loading:boolean;unavailable:boolean;refreshing:boolean;teamUnavailable:boolean;partial:boolean;historyIncomplete?:boolean;legacyUnrecoverable?:number;invalid:number;enabled:boolean;shown:number;hasNextPage:boolean;loadingMore:boolean;selectedId:string|null;cleanableCount:number;cleanupBusy:boolean;canCleanCompleted:boolean;refresh:()=>Promise<void>;more:(group:"attention"|"active"|"ended")=>Promise<void>;openTask:(task:AssistantTask,trigger?:HTMLElement)=>void;remove:(task:AssistantTask)=>void;cleanCompleted:()=>void;reviewRequest:TaskReviewRequest|null};
export const LauncherTaskContext=createContext<LauncherTaskModel|null>(null);
export const useLauncherTasks=()=>useContext(LauncherTaskContext);

/** The shared task owner publishes once for both desktop and mobile navigation. */
export function usePublishLauncherTaskNotices(model:LauncherTaskModel,lang:"zh"|"en"){
 const zh=lang==="zh";
 const readFailed=model.unavailable||model.teamUnavailable;
 const unverified=model.partial||model.invalid>0;
 const legacyGap=(model.legacyUnrecoverable??0)>0;
 const actions=[{id:"refresh",label:zh?"再试一次":"Try again",pending:model.refreshing,run:model.refresh}];
 const progressDetails=(zh?"部分任务的最新状态暂时无法核实，已核实的信息仍可查看。":"The latest status of some tasks could not be verified. Previously verified information is still available.")
  +(legacyGap?(zh?"部分旧任务缺少关联记录，历史进度无法补查。":" Some older tasks lack association records, so their historical progress cannot be recovered."):"");
 usePublishLauncherNotices(readFailed?[{
  id:"assistant-task-status",kind:"connection",tone:"warning",features:["tasks"],
  title:zh?"暂时查不到任务进度":"Task progress is unavailable",
  description:zh?"稍后再试一次。":"Try again in a moment.",actions,
 }]:unverified?[{
  id:"assistant-task-progress",kind:"task-progress",tone:"warning",features:["tasks"],
  title:zh?"部分任务进度待核对":"Some task progress needs verification",
  description:progressDetails,actions,
 }]:[]);
}
