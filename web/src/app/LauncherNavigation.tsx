import { useRef, useState, type ReactNode } from "react";
import { Activity, ArrowDownRight, ArrowUpCircle, Folder, MessageCircle, Plug, Settings2, Wrench } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import type { LauncherBranchInstance } from "../api/launcher";
import { hasLauncherIpcBridge, returnLauncherToDesktop } from "../api/launcher";
import { VButton, VDropdownMenu, VRouteLinkButton } from "../components/vui";
import { launcherAssistantPanelPath, requestLauncherDialogue } from "./launcherNavigationModel";
import styles from "./LauncherNavigation.styles";

const settingsEntries = [
  { id:"model-connection", zh:"模型连接", en:"Model connection", to:"/launcher/model-connection", Icon:Plug },
  { id:"diagnostics", zh:"诊断", en:"Diagnostics", to:"/launcher/tools?view=diagnostics", Icon:Activity },
  { id:"maintenance", zh:"维护", en:"Maintenance", to:"/launcher/tools?view=maintenance", Icon:Wrench },
  { id:"settings", zh:"启动设置", en:"Startup settings", to:"/launcher?view=settings", Icon:Settings2 },
  { id:"updates", zh:"版本更新", en:"Updates", to:"/launcher/updates", Icon:ArrowUpCircle },
] as const;

export const LAUNCHER_UPDATES_RETURN_STATE_KEY = "launcherUpdatesReturnTo";
const SAFE_LAUNCHER_RETURN_PATHS = new Set(["/launcher", "/launcher/assistant", "/launcher/tools", "/launcher/model-connection"]);

export type LauncherUpdatesLocationState = { [LAUNCHER_UPDATES_RETURN_STATE_KEY]?: unknown } | null | undefined;

/** Accept only known local Launcher pages so update navigation cannot redirect off-site. */
export function safeLauncherReturnPath(value: unknown): string {
  if (typeof value !== "string") return "";
  if (/[\u0000-\u001f\u007f\\]/.test(value)) return "";
  const candidate = value.trim();
  if (!candidate || !candidate.startsWith("/") || candidate.startsWith("//")) return "";
  try {
    const parsed = new URL(candidate, "http://vibelution.local");
    if (parsed.origin !== "http://vibelution.local") return "";
    const pathname = parsed.pathname.replace(/\/+$/, "") || "/";
    if (!SAFE_LAUNCHER_RETURN_PATHS.has(pathname)) return "";
    return pathname + parsed.search + parsed.hash;
  } catch {
    return "";
  }
}

export function launcherUpdatesLinkState(location: { pathname: string; search?: string; hash?: string; state?: LauncherUpdatesLocationState }): LauncherUpdatesLocationState {
  const path = safeLauncherReturnPath(location.pathname.replace(/\/+$/, "") === "/launcher/updates"
    ? location.state?.[LAUNCHER_UPDATES_RETURN_STATE_KEY]
    : location.pathname + (location.search || "") + (location.hash || ""));
  return path ? { [LAUNCHER_UPDATES_RETURN_STATE_KEY]: path } : undefined;
}

export function LauncherNavigation({ lang, onNavigate, taskContent, updateAvailable = false, needsBuild = false, updateFailed = false, updateInProgress = false }: { lang:"zh"|"en"; items:LauncherBranchInstance[]; onNavigate?:()=>void; taskContent?:ReactNode; updateAvailable?:boolean; needsBuild?:boolean; updateFailed?:boolean; updateInProgress?:boolean }) {
  const location = useLocation();
  const navigate = useNavigate();
  const pathname = location.pathname.replace(/\/+$/, "");
  const [returning,setReturning] = useState(false);
  const returnGate = useRef(false);
  const [error,setError] = useState("");
  const assistant = pathname.endsWith("/assistant");
  const view = new URLSearchParams(location.search).get("view");
  const updatesState = launcherUpdatesLinkState(location);
  const desktopBridge = hasLauncherIpcBridge();
  const showUpdateEntry = desktopBridge && (updateAvailable || updateFailed || updateInProgress);
  const updateBadgeLabel = updateFailed ? (lang === "zh" ? "失败" : "Failed")
    : updateInProgress ? (lang === "zh" ? "进行中" : "In progress")
      : needsBuild ? (lang === "zh" ? "待构建" : "Build needed") : (lang === "zh" ? "有新版" : "New");
  const selected = pathname.endsWith("/model-connection") ? "model-connection" : pathname.endsWith("/updates") ? "updates" : pathname.endsWith("/tools") ? view === "maintenance" ? "maintenance" : "diagnostics" : view === "settings" ? "settings" : "branches";
  const visibleSettingsEntries = desktopBridge ? settingsEntries : settingsEntries.filter(entry => entry.id !== "updates");
  const settingsSelected = !assistant && selected !== "branches" && (selected !== "updates" || (desktopBridge && !showUpdateEntry));
  async function returnToDesktop() {
    if(returnGate.current) return;
    returnGate.current = true;
    setReturning(true);setError("");
    try { await returnLauncherToDesktop(); } catch(error) { setError(error instanceof Error ? error.message : String(error)); } finally { returnGate.current = false; setReturning(false); }
  }
  return <nav aria-label={lang === "zh" ? "Launcher 功能导航" : "Launcher navigation"} className={styles.root}>
    <div className={styles.features} data-launcher-navigation-features>
      <p className={styles.groupLabel}>{lang === "zh" ? "功能" : "Features"}</p>
      {desktopBridge ? <VRouteLinkButton to={launcherAssistantPanelPath("dialogue")} chrome="shell-nav" aria-current={assistant ? "page" : undefined} className={`${styles.link} ${assistant ? styles.selectedLink : styles.idleLink}`} icon={<MessageCircle size={17} aria-hidden="true"/>} onClick={() => { onNavigate?.(); requestLauncherDialogue(); }}>{lang === "zh" ? "对话" : "Chat"}</VRouteLinkButton> : null}
      <VRouteLinkButton to="/launcher" chrome="shell-nav" aria-current={!assistant && selected === "branches" ? "page" : undefined} className={`${styles.link} ${!assistant && selected === "branches" ? styles.selectedLink : styles.idleLink}`} icon={<Folder size={17} aria-hidden="true"/>} onClick={onNavigate}>{lang === "zh" ? "项目与分支" : "Projects & branches"}</VRouteLinkButton>
    </div>
    <div className={styles.tasks} data-launcher-navigation-tasks>{taskContent}</div>
    <div className={styles.footer} data-launcher-navigation-footer>
      {showUpdateEntry ? <VRouteLinkButton to="/launcher/updates" state={updatesState} chrome="shell-nav" aria-current={selected === "updates" ? "page" : undefined} className={`${styles.link} ${styles.updateLink} ${selected === "updates" ? styles.selectedLink : styles.idleLink}`} icon={<ArrowUpCircle size={17} aria-hidden="true"/>} trailingIcon={<span className={styles.updateBadge}>{updateBadgeLabel}</span>} onClick={onNavigate}>{lang === "zh" ? "更新" : "Update"}</VRouteLinkButton> : null}
      <VDropdownMenu side="top" align="start" aria-label={lang === "zh" ? "设置" : "Settings"}
      trigger={<VButton variant="ghost" className={styles.returnButton} aria-current={settingsSelected ? "page" : undefined} icon={<Settings2 size={16} aria-hidden="true" />}>{lang === "zh" ? "设置" : "Settings"}</VButton>}
      items={visibleSettingsEntries.map(({ id, zh, en, to, Icon }) => ({ id, label: lang === "zh" ? zh : en, icon: <Icon size={16} />, onSelect: () => { onNavigate?.(); navigate(to, to === "/launcher/updates" ? { state: updatesState } : undefined); } }))} />
      {desktopBridge ? <VButton variant="ghost" className={styles.returnButton} icon={<ArrowDownRight size={16}/>} isPending={returning} onClick={() => void returnToDesktop()}>{lang === "zh" ? "回到桌面" : "Return to desktop"}</VButton>
        : <VRouteLinkButton to="/" chrome="shell-nav" className={styles.link} onClick={onNavigate}>{lang === "zh" ? "返回工作台" : "Back to Workbench"}</VRouteLinkButton>}
      {error ? <p className={styles.error} role="alert">{error}</p> : null}
    </div>
  </nav>;
}
