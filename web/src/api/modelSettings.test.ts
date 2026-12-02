import { afterEach, describe, expect, it, vi } from "vitest";
import { modelSettingsConfigApi as api } from "./modelSettings";

describe("Launcher model settings transport", () => {
  afterEach(() => vi.unstubAllGlobals());

  function bridge() {
    const invoke = vi.fn().mockResolvedValue({ ok: true, payload: { publicConfig: { llm: {} }, baseHash: "saved" } });
    const openWorkbenchConfig = vi.fn();
    const fetch = vi.fn();
    vi.stubGlobal("window", { location: { protocol: "vibelution-launcher:", pathname: "/launcher/model-connection" } });
    vi.stubGlobal("vibelutionLauncher", { launcherInvoke: invoke, openWorkbenchConfig });
    vi.stubGlobal("fetch", fetch);
    return { invoke, openWorkbenchConfig, fetch };
  }

  it("reads local configuration without Workbench navigation or HTTP fallback", async () => {
    const { invoke, openWorkbenchConfig, fetch } = bridge();
    await api.fetchConfigWorkspace();
    expect(invoke).toHaveBeenCalledWith({ schemaVersion: 1, path: "settings/models",
      init: { method: "POST", body: { action: "workspace" } } });
    expect(openWorkbenchConfig).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("keeps provider draft and save on the same local configuration protocol", async () => {
    const { invoke, fetch } = bridge();
    const draft = { publicConfig: { llm: { providers: {} } }, draftMeta: { pending_api_keys: {}, pending_cleared_api_keys: [] }, baseHash: "saved" };
    await api.updateDraftProvider("provider/id", { ...draft, providerId: "provider/id", provider: {} });
    await api.pinDraftProviderModel("provider/id", { ...draft, providerId: "provider/id", upstreamId: "new-model" });
    await api.unpinDraftProviderModel("provider/id", "model/key", { ...draft, providerId: "provider/id", modelKey: "model/key", upstreamId: "new-model" });
    await api.applyConfigWorkspace(draft);
    expect(invoke.mock.calls.map(([value]) => value.init.body)).toEqual([
      { action: "updateProvider", providerId: "provider/id", body: { ...draft, providerId: "provider/id", provider: {} } },
      { action: "pinProviderModel", providerId: "provider/id", body: { ...draft, providerId: "provider/id", upstreamId: "new-model" } },
      { action: "unpinProviderModel", providerId: "provider/id", modelKey: "model/key", body: { ...draft, providerId: "provider/id", modelKey: "model/key", upstreamId: "new-model" } },
      { action: "apply", body: draft },
    ]);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("reports unavailable local control without starting the platform", async () => {
    const { invoke, openWorkbenchConfig, fetch } = bridge();
    invoke.mockResolvedValue({ ok: false, error: { code: "LAUNCHER_IPC_HTTP_503", message: "local settings unavailable" } });
    await expect(api.fetchConfigWorkspace()).rejects.toThrow("local settings unavailable");
    expect(openWorkbenchConfig).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("rejects an aborted read before contacting native configuration", async () => {
    const { invoke } = bridge();
    const controller = new AbortController();
    controller.abort();
    await expect(api.fetchConfigWorkspace({ signal: controller.signal })).rejects.toThrow();
    expect(invoke).not.toHaveBeenCalled();
  });
});
