import { VButton, VDialog } from "../../../components/vui";
import { launcherTaskCleanupNativeNote, launcherTaskCleanupSourceNote } from "../../../api/launcherAssistantTaskCleanup";
import { taskCleanupKey, type AssistantCleanupDialogState } from "./assistantTaskCleanup";
import styles from "./LauncherTaskCleanupDialog.styles";
import { COPY } from "./assistantTaskCopy";

type Pair = readonly [string, string];
const RESOURCE_NAMES: Record<string, Pair> = {
  launcher_task_record: ["助理任务关联记录", "Assistant task association record"],
  task_files: ["任务文件", "Task files"],
  task_record: ["任务记录", "Task record"],
  session_files: ["专属会话内容与附件", "Dedicated session content and attachments"],
  workspace: ["独占工作区文件", "Exclusive workspace files"],
  deduplication_marker: ["防重复执行记录", "Request replay protection"],
  request_tombstone: ["防重复执行记录", "Request replay protection"],
  cleanup_guard: ["清理锁记录", "Cleanup lock record"],
  local_branch: ["本地开发分支", "Local development branch"],
  session_guards: ["会话恢复保护记录", "Session recovery guards"],
  shared_team_resources: ["共用团队、会话和成果", "Shared team, sessions and results"],
  source_resources: ["源任务和文件", "Source task and files"],
  shared_runtime_storage: ["共用运行数据", "Shared runtime data"],
  project: ["项目", "Project"],
  session: ["会话", "Session"],
};
const REASON_TEXT: Record<string, Pair> = {
  shared_database_and_git_objects: ["共享数据库和 Git 对象供其他功能使用。", "Database and Git objects are shared with other features."],
  native_recovery_and_admission_guards: ["保留会话恢复与接收所需的保护记录。", "Session recovery and admission guards are retained."],
  cross_process_cleanup_lock: ["跨进程清理锁会保留。", "The cross-process cleanup lock is retained."],
  session_cleanup_keeps_task_receipt: ["会话清理保留任务回执。", "Session cleanup keeps the task receipt."],
  session_cleanup_keeps_workspace: ["会话清理保留独占工作区。", "Session cleanup keeps the exclusive workspace."],
  prevent_request_replay: ["保留最小防重复请求记录。", "A minimal record is retained to prevent request replay."],
  branch_changed: ["本地分支已变化，保留该分支。", "The local branch changed and is retained."],
  branch_delete_failed: ["本地分支未能删除，已保留。", "The local branch could not be deleted and is retained."],
  cleanup_accounting_unavailable: ["暂时无法核实已释放空间。", "Released space could not be verified yet."],
  shared_project_source: ["这是共享项目源码，保留工作区。", "This is shared project source; the workspace is retained."],
  workspace_shared_by_task: ["工作区被其他任务共用，保留。", "The workspace is shared by another task and is retained."],
  legacy_workspace_not_owned: ["旧工作区归属未确认，保留。", "Ownership of the older workspace is unconfirmed and it is retained."],
  workspace_ownership_unproven: ["工作区归属未确认，保留工作区。", "Workspace ownership could not be confirmed; the workspace is retained."],
  workspace_registration_changed: ["工作区注册状态已变化，保留工作区。", "Workspace registration changed; the workspace is retained."],
  workspace_has_uncommitted_or_ignored_files: ["工作区存在未提交或忽略文件，未清理。", "The workspace has uncommitted or ignored files and was retained."],
  workspace_has_unmerged_commits: ["工作区存在未合入提交，未清理。", "The workspace has unmerged commits and was retained."],
  session_ownership_unproven: ["会话归属未确认，保留会话。", "Session ownership could not be confirmed; the session is retained."],
  task_turn_unconfirmed: ["会话回合尚未确认结束，保留该回合。", "The conversation turn is not confirmed settled and is retained."],
  cleanup_task_active: ["任务仍在运行或停止尚未确认，请结束任务后重试。", "The task is still running or stopping. Try again after it ends."],
  TASK_NOT_TERMINAL: ["任务仍在运行或停止尚未确认，请结束任务后重试。", "The task is still running or stopping. Try again after it ends."],
  cleanup_source_unconfirmed: ["尚未确认源任务的身份和状态，已保留任务关联。", "The source task identity or status could not be confirmed; the association is retained."],
  cleanup_reference_changed: ["任务引用已变化，请重新核对。", "The task reference changed; review it again."],
  cleanup_source_moved: ["源项目路径或绑定已变化，源资源已保留。", "The source project path or binding changed; source resources were retained."],
  cleanup_run_changed: ["团队运行引用已变化，请重新核对。", "The team-run reference changed; review it again."],
  cleanup_preview_blocked: ["该项未通过预览核验，不会清理。", "This item did not pass preview verification and will not be cleaned up."],
  TASK_CLEANUP_PREVIEW_EXPIRED: ["清理预览已过期，请重试。", "The cleanup preview expired. Try again."],
  "任务仍在运行或停止尚未确认，请结束任务后重试。": ["任务仍在运行或停止尚未确认，请结束任务后重试。", "The task is still running or stopping. Try again after it ends."],
  "尚未确认源任务的身份和状态，已保留任务关联。": ["尚未确认源任务的身份和状态，已保留任务关联。", "The source task identity or status could not be confirmed; the association is retained."],
  "仅移除助理中的任务关联，源任务和共用资源均已保留。": ["仅移除助理中的任务关联，源任务和共用资源均已保留。", "Only the assistant task association is removed; source tasks and shared resources are retained."],
  "本次仅移除助理的任务关联，共用项目和其他源资源均已保留。": ["本次仅移除助理的任务关联，共用项目和其他源资源均已保留。", "Only the assistant task association is removed; shared projects and other source resources are retained."],
  "源回执未确认，源团队、会话和成果均已保留；本次仅移除助理中的任务关联。": ["源回执未确认，源团队、会话和成果均已保留；本次仅移除助理中的任务关联。", "The source receipt is unconfirmed; the source team, sessions and results are retained, and only the assistant task association is removed."],
  "团队、成员、运行历史和成果供其他功能共用，本次仅删除助理的任务关联记录。": ["团队、成员、运行历史和成果供其他功能共用，本次仅删除助理的任务关联记录。", "The team, members, run history and results are shared with other features; only the assistant task association record is deleted."],
};
const ERROR_TEXT: Record<string, Pair> = {
  "Launcher 任务清理结果不可用，请重试。": ["Launcher 任务清理结果不可用，请重试。", "The Launcher task cleanup result is unavailable. Try again."],
  "当前清理范围超过 512 条关联，请减少范围或逐项删除。": ["当前清理范围超过 512 条关联，请减少范围或逐项删除。", "The cleanup scope exceeds 512 associations. Reduce the scope or clean up items individually."],
  "清理范围已失效，请重试。": ["清理范围已失效，请重试。", "The cleanup scope is no longer valid. Try again."],
};
const pairText = (value: Pair | undefined, zh: boolean, fallback: string) => value ? value[zh ? 0 : 1] : fallback;
const reasonText = (value: string, zh: boolean) => pairText(REASON_TEXT[value], zh, value);
const errorText = (value: string, zh: boolean) => pairText(ERROR_TEXT[value], zh, value);

export function LauncherTaskCleanupDialog({ state, onClose, onConfirm, onRetry, onCloseAutoFocus, lang }: {
  state: AssistantCleanupDialogState | null; onClose: () => void; onConfirm: () => void; onRetry: () => void; lang: "zh" | "en";
  onCloseAutoFocus?: (event: Event) => void;
}) {
  if (!state) return null;
  const zh = lang === "zh", collecting = state.phase === "collecting", executing = state.phase === "executing";
  const working = collecting || executing;
  const sourceErrors = state.sourceErrors ?? [];
  const preview = state.preview, result = state.result;
  const readyCount = preview?.items.filter(item => item.status === "ready").length ?? 0;
  const blockedCount = preview?.items.filter(item => item.status === "blocked").length ?? 0;
  const retryable = Boolean(state.error || sourceErrors.length || preview?.items.some(item => item.status === "blocked")
    || result?.items.some(item => item.status !== "deleted"));
  const counts = { deleted: 0, partial: 0, blocked: 0 };
  for (const item of result?.items ?? []) counts[item.status] += 1;
  const bytes = (value: number) => value.toLocaleString(zh ? "zh-CN" : "en-GB") + (zh ? " 字节" : " bytes");
  const resourceName = (kind: string) => pairText(RESOURCE_NAMES[kind], zh, zh ? "相关资源" : "Related resource");
  const targetsByKey = new Map(state.scope.targets.map(target => [taskCleanupKey(target), target]));
  const kindLabel = (key: string) => {
    const target = targetsByKey.get(key);
    if (!target) return zh ? "任务" : "Task";
    if (target.localOnly) return zh ? "仅移除本地记录" : "Local record only";
    return target.kind === "team_run" ? zh ? "团队运行关联" : "Team-run association" : zh ? "委派任务" : "Delegated task";
  };
  const title = collecting ? zh ? "正在准备清理" : "Preparing cleanup"
    : executing ? zh ? "正在清理任务" : "Cleaning up tasks"
      : state.phase === "result" || state.error || result ? zh ? "任务清理结果" : "Task cleanup result"
        : preview ? zh ? "确认清理任务" : "Confirm task cleanup" : zh ? "清理任务" : "Clean up tasks";
  const description = state.bulk ? COPY[lang].cleanupHint
    : state.scope.targets.length > 0 && state.scope.targets.every(target => target.localOnly === true)
      ? zh ? "核验后仅移除本地记录，保留源任务和文件。" : "After verification, remove only the local record and retain the source task and files."
      : state.scope.targets.length > 0 && state.scope.targets.every(target => target.kind === "team_run")
        ? COPY[lang].teamCleanupHint : COPY[lang].dispatchCleanupHint;
  const showPreview = Boolean(preview && !result && !state.error);
  const hasMore = Boolean(state.remainingCount && !state.error && (result || !readyCount));
  const canRetry = !working && (hasMore || retryable);
  const canConfirm = state.phase === "review" && Boolean(preview) && !state.error;
  const closeLabel = state.phase === "result" || !preview || state.error ? zh ? "关闭" : "Close" : zh ? "取消" : "Cancel";
  const retryLabel = hasMore ? (zh ? "查看下一批" : "Review next batch") : sourceErrors.length
    ? zh ? "重试未核验来源与剩余项" : "Retry unverified sources and remaining tasks"
    : zh ? "重试清理" : "Retry cleanup";
  return <VDialog open title={title} description={description}
    data-vui="launcher-task-cleanup" size="md" onOpenChange={open => { if (!open && !executing) onClose(); }} hideClose={executing}
    onCloseAutoFocus={onCloseAutoFocus}
    footer={<>
      <VButton isDisabled={executing} onClick={onClose}>{closeLabel}</VButton>
      {canRetry ? <VButton onClick={onRetry} isDisabled={working}>{retryLabel}</VButton> : null}
      {canConfirm ? <VButton variant="danger" onClick={onConfirm} isDisabled={working || readyCount === 0}>
        {zh ? "确认清理" : "Confirm cleanup"}
      </VButton> : null}
    </>}>
    <div className={styles.cleanupBody}>
      {collecting ? <p role="status">{zh ? "正在收集并核验任务…" : "Collecting and verifying tasks…"}</p> : null}
      {executing ? <p role="status">{zh ? "正在清理任务，请稍候…" : "Cleaning up tasks. Please wait…"}</p> : null}
      {state.error ? <p role="alert">{zh ? "清理未完成，可重试。" : "Cleanup is incomplete. Retry is available."} {errorText(state.error, zh)}</p> : null}
      {sourceErrors.map(error => <p role="alert" key={error.source}>{error.source === "dispatch"
        ? zh ? "普通委派来源未核验，未清理该来源的任务。" : "The delegated-task source was not verified. Its tasks were not cleaned up."
        : zh ? "团队运行来源未核验，未清理该来源的任务。" : "The team-run source was not verified. Its tasks were not cleaned up."} {error.message}</p>)}
      {state.remainingCount && !working ? <p>{zh ? "另有 " + state.remainingCount + " 项待核对，不在本次清理范围内。" : state.remainingCount + " more to review separately."}</p> : null}
      {showPreview && preview ? <>
        <p role="status" className={styles.summary} data-cleanup-preview-summary>{zh
          ? "可清理 " + readyCount + " 项 · 受阻 " + blockedCount + " 项 · 预计释放 " + bytes(preview.estimatedBytes)
          : "Ready to clean up " + readyCount + " · Blocked " + blockedCount + " · Estimated release " + bytes(preview.estimatedBytes)}</p>
        <ul className={styles.cleanupList} data-cleanup-preview>{preview.items.map(item => {
          const resourceSummary = item.resources.map(resource =>
            resourceName(resource.kind) + " × " + resource.count + " · " + bytes(resource.bytes)).join(zh ? "；" : "; ");
          return <li key={item.key} className={styles.cleanupItem} data-cleanup-item-status={item.status}>
            <strong>{state.titles[item.key] || item.title || (zh ? "任务" : "Task")}</strong>
            <span>{kindLabel(item.key)} · {item.status === "ready" ? zh ? "可清理" : "Ready to clean up"
              : zh ? "受阻，不会清理" : "Blocked; will not be cleaned up"} · {zh ? "预计释放 " : "Estimated release "}{bytes(item.estimatedBytes)}</span>
            {item.status === "blocked" && item.reason ? <p role="alert" className={styles.warning}>{zh ? "阻止项：" : "Blocker: "}{reasonText(item.reason, zh)}</p> : null}
            {item.status === "ready" && item.resources.length ? <p>{zh ? "将清理：" : "Will clean up: "}{resourceSummary}</p>
              : item.status === "ready" ? <p>{zh ? "仅移除核验通过的本地关联记录。" : "Only the verified local association record will be removed."}</p> : null}
            {item.retained.map((resource, index) => <p key={index}>{zh ? "将保留 " : "Will retain "}{resourceName(resource.kind)} — {reasonText(resource.reason, zh)}</p>)}
            {item.sourceConfirmed && item.status === "ready" ? <p>{zh ? "确认后将移除本地关联。" : "Confirmation will remove the local association."}</p> : null}
          </li>;
        })}</ul>
      </> : null}
      {state.phase === "review" && !preview && !state.error && !sourceErrors.length
        ? <p role="status">{state.bulk ? zh ? "当前没有可批量清理的已结束任务。" : "There are no ended tasks available for bulk cleanup."
          : zh ? "当前没有可清理的任务。" : "There are no tasks available to clean up."}</p> : null}
      {result ? <>
        <p role="status">{result.items.length || sourceErrors.length ? <>{zh
          ? "已清理 " + counts.deleted + " 项 · 部分清理 " + counts.partial + " 项 · 受阻 " + counts.blocked + " 项"
          : "Cleaned up " + counts.deleted + " · Partially cleaned up " + counts.partial + " · Blocked " + counts.blocked} · {zh ? "实际释放 " : "Released "}{bytes(result.releasedBytes)}</>
          : zh ? "当前没有可批量清理的已结束任务。" : "There are no ended tasks available for bulk cleanup."}</p>
        {result.items.some(item => item.failures.some(failure => failure.code === "cleanup_batch_unconfirmed"))
          ? <p>{zh ? "已发送的请求尚待核对，重试会重新检查任务状态。" : "Sent requests need verification. Retrying checks task state again."}</p> : null}
        <ul className={styles.cleanupList} data-cleanup-result>{result.items.map(item => <li key={item.key} className={styles.cleanupItem}>
          <strong>{state.titles[item.key] || (zh ? "任务" : "Task")}</strong>
          <span>{item.status === "deleted" ? zh ? "已清理" : "Cleaned up" : item.status === "partial"
            ? zh ? "部分清理，可重试" : "Partially cleaned up; retry available" : zh ? "暂不能清理" : "Cannot clean up yet"} · {bytes(item.releasedBytes)}</span>
          {item.retained.map((resource, index) => <p key={index}>{zh ? "保留 " : "Retained "}{resourceName(resource.kind)} — {reasonText(resource.reason, zh)}</p>)}
          {item.status === "deleted" && item.sourceConfirmed
            ? <p>{launcherTaskCleanupSourceNote(item.sourceConfirmed, lang)}</p> : null}
          {item.status === "deleted" && item.nativeCleanup
            ? <p>{launcherTaskCleanupNativeNote(item.nativeCleanup, lang)}</p> : null}
          {item.failures.map((failure, index) => <p role="alert" key={index}>{failure.message} ({failure.code})</p>)}
        </li>)}</ul>
      </> : null}
    </div>
  </VDialog>;
}
