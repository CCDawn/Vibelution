import { VConfirmDialog } from "../../components/vui";
import { AgentPermissionPresetControl } from "../../components/vui/product/agent-management";
import type { LauncherManagementPermissionControlState } from "./useLauncherManagementPermission";
import styles from "./LauncherManagementPermissionControl.styles";

/** Launcher-only composition of the shared permission selector and native-state hook. */
export function LauncherManagementPermissionControl({ state, lang }: {
  state: LauncherManagementPermissionControlState;
  lang: "zh" | "en";
}) {
  const unavailable = lang === "zh" ? "当前版本暂不支持切换权限，请更新 Launcher。" : "This version cannot change permissions. Update Launcher.";
  return <div className={styles.root} data-launcher-management-permission>
    <AgentPermissionPresetControl value={state.value} context="launcher" lang={lang} surface="composer"
      side="top" align="start" disabled={state.disabled} pending={state.pending} onChange={state.choose} />
    {state.disabled || state.error ? <p className={styles.notice} role={state.error ? "alert" : "status"}>
      {state.error || unavailable}
    </p> : null}
    <VConfirmDialog open={state.confirmationOpen} onOpenChange={open => { if (!open) state.closeConfirmation(); }}
      title={lang === "zh" ? "启用自动执行？" : "Enable automatic execution?"} size="sm" tone="danger"
      description={lang === "zh"
        ? "助理可自动执行已授权操作，包括重启项目。永久删除 Agent、扩大权限、修改关键配置及已有待确认操作仍需你确认。"
        : "Authorized actions can run automatically, including project restarts. Permanent agent deletion, expanded permissions, critical configuration changes and pending approvals still require confirmation."}
      confirmLabel={lang === "zh" ? "启用自动执行" : "Enable automatic execution"} cancelLabel={lang === "zh" ? "取消" : "Cancel"}
      confirmPending={state.pending} onConfirm={state.confirmFullAccess} onCancel={state.closeConfirmation} />
  </div>;
}
