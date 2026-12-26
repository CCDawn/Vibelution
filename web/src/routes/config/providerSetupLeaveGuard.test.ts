import { describe, expect, it } from "vitest";

import { initialProviderQuickSetupState, initialProviderWizardState, type ProviderWizardState } from "../configProviderLogic";
import { hasUnsavedProviderSetup, type ProviderSetupLeaveGuardInput } from "./providerSetupLeaveGuard";

function input(overrides: Partial<ProviderSetupLeaveGuardInput> = {}): ProviderSetupLeaveGuardInput {
  return {
    providerConnecting: false,
    quickSetup: initialProviderQuickSetupState(),
    hasModelInput: false,
    hasCredentialInput: false,
    providerShowMore: false,
    wizardState: initialProviderWizardState(),
    ...overrides,
  };
}

describe("hasUnsavedProviderSetup", () => {
  it("protects only edited or pending quick setup fields, including a model ID by itself", () => {
    const open = input({ providerConnecting: true });
    expect(hasUnsavedProviderSetup(open)).toBe(false);
    expect(hasUnsavedProviderSetup({ ...open, hasModelInput: true })).toBe(true);
    expect(hasUnsavedProviderSetup({ ...open, hasCredentialInput: true })).toBe(true);
    open.quickSetup.provider.label = "Local";
    expect(hasUnsavedProviderSetup(open)).toBe(true);
    open.quickSetup.phase = "success";
    expect(hasUnsavedProviderSetup(open)).toBe(false);
    expect(hasUnsavedProviderSetup(input({ quickSetup: { ...initialProviderQuickSetupState(), phase: "review" }, providerConnecting: true }))).toBe(true);
  });

  it("protects the visible advanced wizard only after it contains edits", () => {
    const initial = initialProviderWizardState();
    expect(hasUnsavedProviderSetup(input({ providerShowMore: true, wizardState: initial }))).toBe(false);
    expect(hasUnsavedProviderSetup(input({
      providerShowMore: false,
      wizardState: { ...initial, step: "connection", label: "Staged relay" },
    }))).toBe(false);
    expect(hasUnsavedProviderSetup(input({
      providerShowMore: true,
      wizardState: { ...initial, step: "connection", label: "Staged relay", baseUrl: "https://relay.example.test/v1" },
    }))).toBe(true);
  });

  const advancedDrafts: Array<[string, Partial<ProviderWizardState>]> = [
    ["template selection", { templateId: "test_relay" }],
    ["display name", { label: "Staged relay" }],
    ["service URL", { baseUrl: "https://relay.example.test/v1" }],
    ["credential reference", { credentialRef: "env:STAGED_RELAY_KEY" }],
    ["routing protocol", { defaultProtocol: "responses", allowedProtocols: ["responses"] }],
  ];

  it.each(advancedDrafts)("detects an advanced wizard draft from %s", (_name, patch) => {
    expect(hasUnsavedProviderSetup(input({
      providerShowMore: true,
      wizardState: { ...initialProviderWizardState(), ...patch },
    }))).toBe(true);
  });

  it("treats discovered or pinned models as unfinished advanced wizard edits", () => {
    const discovered = initialProviderWizardState();
    discovered.discoveredModels = [{
      availability: "observed",
      status: "observed",
      label: "Model",
      modelKey: "model",
      modelRef: "relay/model",
      upstreamId: "model",
      capabilities: {},
    }];
    expect(hasUnsavedProviderSetup(input({ providerShowMore: true, wizardState: discovered }))).toBe(true);

    const pinned = initialProviderWizardState();
    pinned.pinnedModelRefs = ["relay/model"];
    expect(hasUnsavedProviderSetup(input({ providerShowMore: true, wizardState: pinned }))).toBe(true);
  });
});
