import { describe, expect, it } from "vitest";

import { initialProviderQuickSetupState, initialProviderWizardState, type ProviderWizardState } from "../configProviderLogic";
import {
  hasUnsavedExistingProviderDraft,
  hasUnsavedProviderContextWindowDraft,
  hasUnsavedProviderCredentialDraft,
  hasUnsavedProviderRouteEdit,
  hasUnsavedProviderSetup,
  type ExistingProviderDraftGuardInput,
  type ProviderSetupLeaveGuardInput,
} from "./providerSetupLeaveGuard";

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

const savedProvider = {
  base_url: "https://relay.example.test/v1",
  driver: "openai",
  context_window: 16000,
  protocols: { default: "responses", allowed: ["responses"] },
};

function existingDraft(overrides: Partial<ExistingProviderDraftGuardInput> = {}): ExistingProviderDraftGuardInput {
  return {
    draftConfig: { llm: { providers: { relay: savedProvider } } },
    routeEditProviderId: "",
    routeEditProvider: {},
    credentialEditId: "",
    credentialValue: "",
    contextWindowDraft: null,
    ...overrides,
  };
}

describe("existing provider temporary edits", () => {
  it("treats only actual address or protocol changes as a route draft", () => {
    const clean = existingDraft({ routeEditProviderId: "relay", routeEditProvider: structuredClone(savedProvider) });
    expect(hasUnsavedProviderRouteEdit(clean)).toBe(false);
    expect(hasUnsavedExistingProviderDraft(clean)).toBe(false);

    expect(hasUnsavedProviderRouteEdit({
      ...clean,
      routeEditProvider: { ...clean.routeEditProvider, base_url: "https://new.example.test/v1" },
    })).toBe(true);
    expect(hasUnsavedProviderRouteEdit({
      ...clean,
      routeEditProvider: {
        ...clean.routeEditProvider,
        driver: "anthropic",
        protocols: { default: "anthropic_messages", allowed: ["responses", "anthropic_messages"] },
      },
    })).toBe(true);
    expect(hasUnsavedProviderRouteEdit({
      ...clean,
      routeEditProvider: {
        ...clean.routeEditProvider,
        protocols: { default: "openai_responses", allowed: ["openai_responses"] },
      },
    })).toBe(false);
  });

  it("treats only a non-empty in-memory credential input as pending", () => {
    expect(hasUnsavedProviderCredentialDraft(existingDraft({ credentialEditId: "relay", credentialValue: "  " }))).toBe(false);
    expect(hasUnsavedProviderCredentialDraft(existingDraft({ credentialValue: "sk-test" }))).toBe(false);
    expect(hasUnsavedProviderCredentialDraft(existingDraft({ credentialEditId: "relay", credentialValue: "sk-test" }))).toBe(true);
  });

  it("protects changed or invalid context-window text and ignores equivalent saved numbers", () => {
    expect(hasUnsavedProviderContextWindowDraft(existingDraft({
      contextWindowDraft: { providerId: "relay", value: "16000" },
    }))).toBe(false);
    expect(hasUnsavedProviderContextWindowDraft(existingDraft({
      contextWindowDraft: { providerId: "relay", value: "32000" },
    }))).toBe(true);
    expect(hasUnsavedProviderContextWindowDraft(existingDraft({
      contextWindowDraft: { providerId: "relay", value: "not-a-number" },
    }))).toBe(true);
  });
});
