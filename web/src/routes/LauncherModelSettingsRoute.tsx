import { hasLauncherIpcBridge } from "../api/launcher";
import { VRouteLinkButton, VStateSurface } from "../components/vui";
import { modelSettingsConfigApi } from "../api/modelSettings";
import styles from "./LauncherModelSettingsRoute.styles";
import { ConfigRoute } from "./ConfigRoute";
import { ConfigTransport } from "./config/configTransport";

const workspaceQueryKey = ["launcher", "model-settings", "workspace"] as const;

export default function LauncherModelSettingsRoute() {
  if (!hasLauncherIpcBridge()) {
    const zh = !document.documentElement.lang.startsWith("en");
    return <div className={styles.layout}
      data-launcher-model-settings-bridge-layout>
      <VStateSurface className={styles.notice} tone="unavailable"
        data-launcher-model-settings-no-bridge="true"
        title={zh ? "启动器的模型连接需要桌面应用" : "Launcher model connections require the desktop app"}
        actions={<VRouteLinkButton to="/config?section=models-profiles&page=model-connection">
          {zh ? "打开工作台模型服务" : "Open Workbench model services"}
        </VRouteLinkButton>}>
        {zh ? "要配置桌面助理，请从系统托盘打开启动器，选择「设置 → 模型连接」。也可以单独管理当前工作台的模型服务。"
          : "For the desktop assistant, open Launcher from the system tray and choose Settings → Model connection. You can manage this Workbench’s model services separately."}
      </VStateSurface>
    </div>;
  }
  return (
    <ConfigTransport.Provider value={modelSettingsConfigApi}>
      <ConfigRoute modelConnectionOnly workspaceQueryKey={workspaceQueryKey} />
    </ConfigTransport.Provider>
  );
}
