import * as configApi from "./config";
import { invokeLauncherModelSettings } from "./launcher";

// The shared model editor receives this transport only inside the Launcher
// route. It never falls back to /api/config or starts the Workbench.
type ModelSettingsAction = "workspace" | "preview" | "suggestProviderId"
  | "addProvider" | "updateProvider" | "deleteProvider" | "previewProviderRoute"
  | "discoverProvider" | "pinProviderModel" | "unpinProviderModel"
  | "addModel" | "updateModel" | "deleteModel" | "testLlm"
  | "testDecisionModel" | "checkModelCapabilities" | "apply";

function request<T>(action: ModelSettingsAction, body?: unknown, providerId?: string, modelKey?: string): Promise<T> {
  return invokeLauncherModelSettings<T>({ action,
    ...(body !== undefined ? { body } : {}),
    ...(providerId !== undefined ? { providerId } : {}),
    ...(modelKey !== undefined ? { modelKey } : {}),
  });
}

export const modelSettingsConfigApi: typeof configApi = {
  ...configApi,
  fetchConfigWorkspace: async ({ signal } = {}) => {
    signal?.throwIfAborted();
    const workspace = await request<Awaited<ReturnType<typeof configApi.fetchConfigWorkspace>>>("workspace");
    signal?.throwIfAborted();
    return workspace;
  },
  previewConfigDraft: (body) => request("preview", body),
  suggestDraftProviderId: (body) => request("suggestProviderId", body),
  addDraftProvider: (body) => request("addProvider", body),
  updateDraftProvider: (providerId, body) => request("updateProvider", body, providerId),
  deleteDraftProvider: (providerId, body) => request("deleteProvider", body, providerId),
  previewDraftProviderRoute: (providerId, body) => request("previewProviderRoute", body, providerId),
  discoverDraftProvider: (providerId, body) => request("discoverProvider", body, providerId),
  pinDraftProviderModel: (providerId, body) => request("pinProviderModel", body, providerId),
  unpinDraftProviderModel: (providerId, modelKey, body) => request("unpinProviderModel", body, providerId, modelKey),
  addDraftModel: (body) => request("addModel", body),
  updateDraftModel: (body) => request("updateModel", body),
  deleteDraftModel: (body) => request("deleteModel", body),
  testConfigLlm: (body) => request("testLlm", body),
  testDecisionModel: (body) => request("testDecisionModel", body),
  checkDraftModelCapabilities: (body) => request("checkModelCapabilities", body),
  applyConfigWorkspace: (body) => request("apply", body),
};
