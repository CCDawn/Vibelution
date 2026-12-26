import "../design/route-css/workbench-secondary.tailwind.css";
import { useLocation, useNavigate } from "react-router-dom";
import { LauncherUpdateTopbar } from "../app/LauncherUpdateTopbar";
import {
  LAUNCHER_UPDATES_RETURN_STATE_KEY,
  safeLauncherReturnPath,
  type LauncherUpdatesLocationState,
} from "../app/LauncherNavigation";
import { VDenseOpsPage } from "../components/vui";
import { useLauncherLanguage } from "../i18n/useLauncherLanguage";
import styles from "./LauncherUpdatesRoute.styles";

/** Direct visits, invalid values and off-site targets all fall back to the Launcher home. */
export function resolveLauncherUpdatesReturnPath(state: unknown): string {
  const raw = state && typeof state === "object"
    ? (state as LauncherUpdatesLocationState)?.[LAUNCHER_UPDATES_RETURN_STATE_KEY]
    : undefined;
  return safeLauncherReturnPath(raw) || "/launcher";
}

export function LauncherUpdatesRoute() {
  const lang = useLauncherLanguage();
  const navigate = useNavigate();
  const location = useLocation();
  const returnTarget = resolveLauncherUpdatesReturnPath(location.state);
  return <VDenseOpsPage hideHeader className={styles.page} bodyClassName={styles.body}>
    <h1 className={styles.title}>{lang === "zh" ? "桌面应用更新" : "Desktop app updates"}</h1>
    <LauncherUpdateTopbar lang={lang} onBack={() => navigate("/")} onDefer={() => navigate(returnTarget, { replace: true })} />
  </VDenseOpsPage>;
}
