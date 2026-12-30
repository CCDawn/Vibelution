import {useState} from "react";
import {useQuery} from "@tanstack/react-query";
import {previewTeamSnapshot} from "../../../api/launcherProjectTasks";
import {useLauncherTasks} from "./LauncherTaskContext";
import {readLauncherAssistantTaskSource} from "../launcherAssistantTaskReads";
import {copyTextToClipboard,VButton,VChip,VDialog} from "../../../components/vui";
import type {AssistantTask} from "./assistantTeamRunTasks";
import type {AssistantDispatchTask} from "./assistantDispatchTasks";
import {taskCleanupTargets} from "./assistantTaskCleanup";
import {teamStep,dispatchFailureCodeLabel,dispatchProgressPhaseLabel,taskCardOwner,taskCardState,taskCardTitle} from "./assistantTaskPresentation";
import {formatRelativeTime} from "../../chatShellFormat";
import {COPY} from "./assistantTaskCopy";
import {taskDisplayTitle} from "./assistantTaskMetadata";
import styles from "./LauncherAssistantTaskDetail.styles";
function SnapshotPreview({identity,projectId,requestId,runId,zh}:{
 identity:string;projectId:string;requestId:string;runId:string;zh:boolean;
}){
 const [copied,setCopied]=useState<boolean>();
 const preview=useQuery({
  queryKey:["launcher-assistant","snapshot",identity,projectId,requestId,runId,zh],
  queryFn:({signal})=>readLauncherAssistantTaskSource(identity,signal,
   ()=>previewTeamSnapshot({projectId,requestId,runId},identity,zh)),
  enabled:false,retry:false,gcTime:0,
 });
 return <section className={styles.section}>
  <VButton variant="secondary" isPending={preview.isFetching}
   onPress={()=>{setCopied(undefined);void preview.refetch();}}>
   {zh?"预览脱敏快照":"Preview safe snapshot"}
  </VButton>
  {preview.isError && <p role="status">{zh?"暂时无法核对原团队运行，请稍后重试。":"Cannot verify this run. Try again later."}</p>}
  {preview.isSuccess && !preview.isFetching && <>
   <p className={styles.summary}>{preview.data}</p>
   <VButton variant="secondary" onPress={async()=>setCopied(await copyTextToClipboard(preview.data))}>
    {zh?"复制以上快照":"Copy this snapshot"}
   </VButton>
   {copied!==undefined && <span role="status">{copied?(zh?"已复制":"Copied"):(zh?"请检查剪贴板权限":"Check clipboard access")}</span>}
  </>}
 </section>;
}
type Props={task:AssistantTask;lang:"zh"|"en";actionsEnabled:boolean;cleanupBusy:boolean;onClose:()=>void;onReview:(task:AssistantTask,plan?:boolean)=>void;onApproval:(task:AssistantDispatchTask)=>void;onDelete:(task:AssistantTask)=>void;onCloseAutoFocus:(event:Event)=>void};
export function LauncherAssistantTaskDetail({task,lang,actionsEnabled,cleanupBusy,onClose,onReview,onApproval,onDelete,onCloseAutoFocus}:Props){
 const model=useLauncherTasks();
 const [references,setReferences]=useState(false);const copy=COPY[lang];
 const pending=task.kind==="dispatch"&&task.cleanupPending===true;
 const failureLabel=task.state==="failed"?dispatchFailureCodeLabel(task.errorCode,lang):"";
 const localOnly=task.state==="unknown";
 const summary=pending?copy.cleanupRecovery:(task.state==="failed"?task.error:task.resultSummary)||(task.state==="failed"?copy.noFailure:copy.noSummary);
 const title=taskCardTitle(task,lang);const providedTitle=taskDisplayTitle(task.title,"",lang);
 const titleMissing=providedTitle===(lang==="zh"?"委派任务":"Delegated task")||providedTitle!==title;
 const team=task.kind==="team_run"?task.lastKnown??task:null;
 const time=(value:string|undefined)=>value?new Date(value).toLocaleString(lang==="zh"?"zh-CN":"en-GB"):copy.notProvided;
 const dispatchProgress=task.kind==="dispatch"&&(task.state==="running"||task.state==="waiting_user"||task.state==="stopping")?task.progress:null;
 const progressPhase=dispatchProgress?dispatchProgressPhaseLabel(dispatchProgress.phase,lang):"";
 const progressLastActivity=dispatchProgress?.lastActivityAt?formatRelativeTime(dispatchProgress.lastActivityAt,Date.now(),lang==="zh"?"zh-CN":"en-US"):"";
 const showRunningFallback=task.kind==="dispatch"&&task.state==="running"&&!dispatchProgress;
 const ref=(label:string,value:unknown)=><div key={label}><dt className={styles.referenceLabel}>{label}</dt><dd className={styles.referenceValue}>{value==null||value===""?copy.notBound:String(value)}</dd></div>;
 return <VDialog open title={title} size="lg" className={styles.modal}
  data-vui="launcher-task-detail" onOpenChange={open=>{if(!open)onClose();}} onCloseAutoFocus={onCloseAutoFocus}
  footer={<><VButton variant="ghost" tooltip={localOnly?copy.removeRecordHint:undefined} isDisabled={!actionsEnabled||cleanupBusy||!taskCleanupTargets(task).length} onClick={()=>onDelete(task)}>{localOnly?copy.removeRecord:pending?copy.retryCleanup:copy.remove}</VButton>
   <VButton variant="secondary" onClick={onClose}>{lang==="zh"?"关闭":"Close"}</VButton>
   {task.kind==="dispatch"&&task.state==="waiting_user"?<VButton variant="primary" isDisabled={!actionsEnabled} onClick={()=>onApproval(task)}>{copy.approval}</VButton>
    :<VButton variant="primary" isDisabled={!actionsEnabled} onClick={()=>onReview(task)}>{copy.review}</VButton>}</>}>
  <div className={styles.detail}>
  <div className={styles.section}>
  <div className={styles.meta}><span>{copy.owner}：{taskCardOwner(task,lang)}</span><VChip tone={pending?"warning":COPY[lang].states[task.state].tone}>{taskCardState(task,lang)}</VChip></div>
  {task.sourceAvailable && task.receiptBound && !pending && !task.conflictingObservations &&
   (task.state==="stopped" || task.state==="failed" || task.state==="awaiting_verification") &&
    <VButton variant="secondary" onPress={()=>onReview(task,true)} isDisabled={!actionsEnabled}>
      {task.state==="awaiting_verification"?(lang==="zh"?"请助理核对验收证据":"Check acceptance evidence"):
       (lang==="zh"?"请助理评估恢复或重试":"Assess recovery or retry")}
    </VButton>}
  {titleMissing?<p className={styles.context}>{lang==="zh"?"原任务未提供可读名称，可在关联对话中核对。":"The original task has no readable name. Check its linked conversation."}</p>:null}
  <p className={styles.context}>{copy.project}：{task.projectName||copy.notProvided} · {copy.updated}：{time(task.updatedAt)}</p>
  {task.kind==="team_run"&&!task.currentAgentName?<p className={styles.context}>{lang==="zh"?"来源尚未提供当前负责的 Agent。":"The source has not reported a current responsible Agent."}</p>:null}
  {task.state==="unknown"&&!task.sourceAvailable?<p className={styles.context}>{copy.unknownCached}</p>:null}
  </div>
  {dispatchProgress?<section className={styles.section} data-dispatch-progress>
   <div className={styles.meta}>
    <h2 className={styles.heading}>{copy.progressHeading}</h2>
    {dispatchProgress.awaitingApproval?<VChip tone="warning">{copy.awaitingApproval}</VChip>:null}
   </div>
   <p className={styles.context}>
    {[
     progressPhase,
     dispatchProgress.activeToolName?`${copy.activeTool}：${dispatchProgress.activeToolName}`:"",
     typeof dispatchProgress.completedToolCalls==="number"?copy.completedToolCalls(dispatchProgress.completedToolCalls):"",
     progressLastActivity?`${copy.lastActivity}：${progressLastActivity}`:"",
    ].filter(Boolean).join(" · ")||copy.states.running.progress}
   </p>
  </section>:showRunningFallback?<section className={styles.section} data-dispatch-progress>
   <h2 className={styles.heading}>{copy.progressHeading}</h2>
   <p className={styles.context}>{copy.states.running.progress}</p>
  </section>:null}
  <section className={styles.section}><h2 className={styles.heading}>{task.state==="failed"?(lang==="zh"?"失败原因":"Failure reason"):task.state==="awaiting_verification"?(lang==="zh"?"执行结果":"Execution result"):copy.summary}</h2>{failureLabel?<p className={styles.context}>{failureLabel}</p>:null}<p className={styles.summary}>{summary}</p></section>
  {task.state==="failed"&&task.resultSummary?<section className={styles.section}><h2 className={styles.heading}>{copy.summary}</h2><p className={styles.summary}>{task.resultSummary}</p></section>:null}
  {task.state==="awaiting_verification"?<p className={styles.context}>{copy.executionEnded}</p>:null}
  {actionsEnabled && model?.identity && model.projectIndexSupported && task.kind==="team_run" &&
   task.originAction==="team_run" && task.sourceAvailable && task.receiptBound && !task.conflictingObservations &&
   task.projectId && task.runId && <SnapshotPreview key={task.runId} identity={model.identity}
    projectId={task.projectId} runId={task.runId} requestId={task.requestId} zh={lang==="zh"}/>}
  <VButton variant="ghost" density="compact" className="justify-self-start" aria-expanded={references} onClick={()=>setReferences(value=>!value)}>{references?(lang==="zh"?"收起引用信息":"Hide references"):(lang==="zh"?"引用信息":"References")}</VButton>
  {references?<div className={styles.section}>{task.kind==="team_run"&&task.lastKnown?<p className={styles.context}>{copy.lastVerified}</p>:null}<dl className={styles.references}>
   {ref(copy.created+"：",time(task.createdAt))}{ref(copy.projectId,task.projectId)}
   {task.kind==="dispatch"?<>{ref(copy.dispatchId,task.dispatchId)}{ref(copy.nativeTaskId,task.nativeTaskId)}</>:<>
    {ref(copy.current+"：",teamStep(task))}{ref(copy.steps+"：",task.stepCount)}{ref(copy.attempts+"：",task.attemptCount)}
    {ref(copy.requestId,task.requestId)}{ref(copy.teamId,team?.teamId)}{ref(copy.flowId,team?.flowId)}{ref(copy.runId,team?.runId)}{ref(copy.revision,team?.revision)}{ref(copy.observedAt,team?.observedAt)}
   </>}
  </dl></div>:null}
  </div>
 </VDialog>;
}
