// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { useOperationFeedbackStore } from "../app/operationFeedback";
import { ConfigProviderWizard } from "./ConfigProviderWizard";
import { initialProviderWizardState } from "./configProviderLogic";
import { CONFIG_COPY } from "./config/configCopy";
import type { ConfigCatalogModel } from "../api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("Provider wizard handled failures", () => {
  it.each(["上游固定失败：permission denied", "外部配置写入失败：registry unavailable"])("reports %s once and retains the pin step for retry", async (message) => {
    useOperationFeedbackStore.setState({ notices: [], toasts: [] });
    const host = document.createElement("div"); document.body.append(host);
    const root = createRoot(host);
    const onChange = vi.fn();
    const model = { modelRef: "relay/model", modelKey: "model", upstreamId: "model", label: "Model", availability: "observed" } as ConfigCatalogModel;
    const onPin = vi.fn(async () => {
      // The mutation or persistence owner has already published its real failure.
      useOperationFeedbackStore.getState().publish("配置", "/config", { tone: "error", message });
      return false;
    });
    try {
      await act(async () => root.render(<ConfigProviderWizard copy={CONFIG_COPY.zh} state={{
        ...initialProviderWizardState(), step: "pin", providerId: "relay", discoveredModels: [model], pinnedModelRefs: [model.modelRef],
      }} templates={[]} disabled={false} busyLabel="" onChange={onChange} onSuggestProviderId={async () => "relay"}
        onCreateProvider={async () => undefined} onDiscover={async () => [model]} onPin={onPin} />));
      const pin = [...host.querySelectorAll<HTMLButtonElement>("button")].find(button => button.textContent === CONFIG_COPY.zh.wizardPinSelected)!;
      await act(async () => pin.click());
      expect(onPin).toHaveBeenCalledOnce();
      expect(onChange).not.toHaveBeenCalledWith({ type: "reset" });
      expect(pin.disabled).toBe(false);
      expect(useOperationFeedbackStore.getState().toasts).toEqual([expect.objectContaining({ tone: "error", message })]);
      expect(useOperationFeedbackStore.getState().notices).toEqual([expect.objectContaining({ tone: "error", message, count: 1 })]);
    } finally {
      await act(async () => root.unmount()); host.remove();
    }
  });
});
