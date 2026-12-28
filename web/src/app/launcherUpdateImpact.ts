import { assistantHostUnsupported } from "../api/assistantPlatform";
import type { LauncherFreshness } from "../api/types";

export function updateImpact(data: LauncherFreshness | undefined, zh: boolean) {
  const scopes = data?.activeWorkScopes;
  const active = data?.activeWorkState === "active";
  const unknown = data?.researchUnavailable || (!active && data?.activeWorkState !== "idle") ||
    Boolean(scopes && Object.values(scopes).some(value => value === null));
  // The resident assistant exposes a busy flag, not a task census.
  const assistantBusy = (scopes?.assistant ?? 0) > 0;
  const unsupported = scopes?.assistant === null && assistantHostUnsupported();
  const assistantStatus = assistantBusy ? (zh ? "忙碌" : "busy")
    : scopes?.assistant === 0 ? (zh ? "空闲" : "idle")
    : unsupported ? (zh ? "仅支持 Windows" : "Windows only") : null;
  const count = assistantBusy || unknown ? undefined : data?.activeWorkCount;
  const summary = active && count && count > 0
    ? (zh ? "有 " + count + " 个进行中的任务。" : count + (count === 1 ? " task is running. " : " tasks are running. "))
    : active ? (zh ? "有任务正在运行。" : "Tasks are running. ") : "";
  const range = scopes
    ? ([
        [zh ? "当前工作台" : "Workbench", scopes.workbench],
        [zh ? "其他分支" : "Other branches", scopes.branches],
        [zh ? "个人助理" : "Assistant", assistantStatus],
      ] as const).map(([label, value]) => label + " " + (value ?? (zh ? "未知" : "unknown"))).join(" · ")
    : (zh ? "检查范围包括工作台、其他分支和个人助理" : "Includes the workbench, other branches and assistant");
  const research = data?.activeWorkGroups?.research ?? 0;
  const reported = research > 0 && !count ? "" : summary;
  const researchNotice = data?.researchUnavailable
    ? (zh ? "科研状态暂时无法确认，请先核对实验进度。" : "Research status is unavailable. Check experiment progress first. ")
    : research > 0 ? (zh ? "有科研轮次正在执行或收尾。" : "Research is running or under review. ") : "";
  const detail = !unknown || data?.researchUnavailable ? ""
    : unsupported && scopes.workbench !== null && scopes.branches !== null
      ? (zh ? "此设备无法核实个人助理状态。" : "Assistant status cannot be checked on this device. ")
      : (zh ? "部分任务状态无法确认。" : "Some task states could not be verified. ");
  const warning = active || unknown
    ? (zh ? "更新会中断任务并保存已有记录。自动恢复情况尚未确认，建议任务结束后再更新。"
      : "Updating interrupts tasks and saves existing records. Automatic recovery is unverified. Wait for tasks to finish if possible.")
    : (zh ? "当前空闲。更新会中断重启时仍在运行的任务，确认后会再核对。" : "No tasks are running. Tasks will be checked again before restarting.");
  const groups = data?.activeWorkGroups;
  const breakdown = groups ? ([
    [zh ? "科研轮次" : "Research rounds", research],
    [zh ? "对话" : "Conversations", groups.conversations],
    [zh ? "资料采集" : "Collections", groups.collections],
    [zh ? "正式运行" : "Formal runs", groups.formal],
    [zh ? "进化任务" : "Evolution", groups.evolution],
  ] as const).filter(([, value]) => Number.isSafeInteger(value) && value > 0) : [];
  const shown = breakdown.reduce((sum, [, value]) => sum + value, 0);
  const tasks = breakdown.map(([label, value]) => label + " " + value);
  if (count && count > shown) tasks.push((zh ? "类型未确认 " : "Unclassified ") + (count - shown));
  return { caution: active || unknown, unknown, range, notice: reported + researchNotice + detail + warning, tasks };
}

// Include both scope and target. A user who agreed to an idle restart has
// not agreed to a different set of running tasks or a different update.
export function updateConsentKey(data: LauncherFreshness | undefined) {
  const scopes = data?.activeWorkScopes;
  return JSON.stringify([data?.runningBuild?.id, data?.availableBuildState, data?.availableBuild?.id,
    data?.diskHeadCommit, data?.activeWorkKey, data?.activeWorkState, data?.activeWorkCount,
    scopes?.workbench, scopes?.branches, scopes?.assistant, data?.researchUnavailable, data?.activeWorkGroups?.research]);
}
