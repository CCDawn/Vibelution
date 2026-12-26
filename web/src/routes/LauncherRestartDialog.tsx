import { useCallback, useEffect, useRef, useState, type ComponentProps } from "react";

import { getLauncherFreshness, hasLauncherStateRefreshBridge, refreshLauncherState } from "../api/launcher";
import { VButton, VConfirmDialog } from "../components/vui";

type RestartDialogProps = ComponentProps<typeof VConfirmDialog> & {
  zh: boolean;
  scope: "assistant" | "workbench" | "branch";
};

// The launcher's branch count covers *all* branches. Never attribute that total
// to an individual workspace. A failed check is unknown, not zero.
export async function readRestartWork(scope: RestartDialogProps["scope"]): Promise<number | null> {
  if (scope === "branch") return null;
  try {
    // The desktop version snapshot can outlive a change in workbench tasks.
    // Reconcile it before reading counts. Assistant counts are sampled live.
    if (scope === "workbench" && hasLauncherStateRefreshBridge()) {
      const state = await refreshLauncherState();
      if (state.freshness !== "fresh") return null;
    }
    const value = (await getLauncherFreshness()).activeWorkScopes?.[scope];
    if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return value;
  } catch {
    // A disconnected host can still be recovered after an explicit warning.
  }
  return null;
}

export function LauncherRestartDialog({ zh, scope, open, children, onConfirm, confirmPending, ...props }: RestartDialogProps) {
  const [work, setWork] = useState<number | null | "checking">("checking");
  const [changed, setChanged] = useState(false);
  const sequence = useRef(0);
  const confirming = useRef(false);
  const check = useCallback(async () => {
    const id = ++sequence.current;
    setWork("checking");
    const count = await readRestartWork(scope);
    if (id !== sequence.current) return undefined;
    setWork(count);
    return count;
  }, [scope]);
  useEffect(() => {
    if (open) {
      setChanged(false);
      void check();
    }
    return () => { sequence.current++; };
  }, [open, check]);

  async function confirm() {
    if (!open || work === "checking" || confirming.current || confirmPending) return;
    confirming.current = true;
    try {
      const latest = await check();
      if (latest === undefined) return;
      if (latest !== work) {
        setChanged(true);
        return;
      }
      onConfirm();
    } finally {
      confirming.current = false;
    }
  }

  return <VConfirmDialog {...props} open={open} confirmPending={confirmPending}
    confirmDisabled={work === "checking" || props.confirmDisabled} onConfirm={() => void confirm()}>
    {children}
    <div role="status">
      {changed && <p>{zh ? "任务状态有变化，尚未重启。请重新确认。" : "Tasks changed. No restart was sent. Please confirm again."}</p>}
      {work === "checking" ? (zh ? "正在检测任务…" : "Checking tasks…")
        : work === null ? (zh ? "无法确认是否有任务在运行。请先核对任务，再决定是否重启。" : "Task status is unknown. Check for running tasks before restarting.")
        : work > 0 ? (zh ? `有 ${work} 项任务在运行，建议等任务结束后再重启。` : `Active tasks: ${work}. Wait until they finish before restarting.`)
        : (zh ? "当前未检测到运行中的任务。" : "No running tasks detected.")}
    </div>
    {scope !== "branch" && work !== "checking" && work !== 0 &&
      <VButton variant="ghost" isDisabled={confirmPending} onPress={() => void check()}>{zh ? "重新检测任务" : "Recheck tasks"}</VButton>}
  </VConfirmDialog>;
}
