import type { LauncherFreshness } from "../api/types";

export function updateImpact(data: LauncherFreshness | undefined, zh: boolean) {
  const scopes = data?.activeWorkScopes;
  const active = data?.activeWorkState === "active";
  const unknown = (!active && data?.activeWorkState !== "idle") ||
    Boolean(scopes && Object.values(scopes).some(value => value === null));
  // The resident assistant exposes a busy flag, not a task census.
  const assistantBusy = (scopes?.assistant ?? 0) > 0;
  const count = assistantBusy || unknown ? undefined : data?.activeWorkCount;
  const summary = active && count && count > 0
    ? (zh ? "有 " + count + " 个进行中的任务。" : count + (count === 1 ? " task is running. " : " tasks are running. "))
    : active ? (zh ? "有任务正在运行。" : "Tasks are running. ") : "";
  const range = scopes
    ? ([
        [zh ? "当前工作台" : "Workbench", scopes.workbench],
        [zh ? "其他分支" : "Other branches", scopes.branches],
        [zh ? "个人助理" : "Assistant", assistantBusy ? (zh ? "忙碌" : "busy") : scopes.assistant === 0 ? (zh ? "空闲" : "idle") : null],
      ] as const).map(([label, value]) => label + " " + (value ?? (zh ? "未知" : "unknown"))).join(" · ")
    : (zh ? "检查范围包括工作台、其他分支和个人助理" : "Includes the workbench, other branches and assistant");
  const detail = unknown ? (zh ? "部分任务状态无法确认。" : "Some task states could not be verified. ") : "";
  const warning = active || unknown
    ? (zh ? "更新会中断任务并保存已有记录，启动后可回到会话继续。" : "Updating will interrupt active tasks and save existing records. You can return to the conversation after restart.")
    : (zh ? "更新会中断重启时仍在运行的任务，并保存已有记录。" : "Restarting interrupts any tasks still running and saves their existing records.");
  return { caution: active || unknown, unknown, range, notice: summary + detail + warning };
}

// Include both scope and target. A user who agreed to an idle restart has
// not agreed to a different set of running tasks or a different update.
export function updateConsentKey(data: LauncherFreshness | undefined) {
  const scopes = data?.activeWorkScopes;
  return JSON.stringify([data?.runningBuild?.id, data?.availableBuildState, data?.availableBuild?.id,
    data?.diskHeadCommit, data?.activeWorkKey, data?.activeWorkState, data?.activeWorkCount,
    scopes?.workbench, scopes?.branches, scopes?.assistant]);
}
