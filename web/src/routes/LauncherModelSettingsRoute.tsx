import { modelSettingsConfigApi } from "../api/modelSettings";
import { ConfigRoute } from "./ConfigRoute";
import { ConfigTransport } from "./config/configTransport";

const workspaceQueryKey = ["launcher", "model-settings", "workspace"] as const;

export default function LauncherModelSettingsRoute() {
  return (
    <ConfigTransport.Provider value={modelSettingsConfigApi}>
      <ConfigRoute modelConnectionOnly workspaceQueryKey={workspaceQueryKey} />
    </ConfigTransport.Provider>
  );
}
