import type { ProviderQuickSetupState, ProviderWizardState } from "../configProviderLogic";

export type ProviderSetupLeaveGuardInput = {
  providerConnecting: boolean;
  quickSetup: ProviderQuickSetupState;
  hasModelInput: boolean;
  hasCredentialInput: boolean;
  providerShowMore: boolean;
  wizardState: ProviderWizardState;
};

function hasText(value: string): boolean {
  return value.trim().length > 0;
}

function hasProviderInput(state: ProviderWizardState): boolean {
  return state.step !== "template"
    || hasText(state.templateId)
    || hasText(state.serviceClass)
    || hasText(state.providerId)
    || hasText(state.label)
    || hasText(state.baseUrl)
    || state.authKind !== "api_key"
    || hasText(state.credentialRef)
    || hasText(state.driver)
    || hasText(state.defaultProtocol)
    || state.allowedProtocols.length > 0
    || hasText(state.runtimeFramework)
    || hasText(state.artifactPath)
    || state.discoveredModels.length > 0
    || state.pinnedModelRefs.length > 0;
}

/**
 * The model ID is edited locally in the quick setup panel. Only a presence
 * flag is needed here, just as for credentials. Opening a blank form is safe.
 */
export function hasUnsavedProviderSetup(input: ProviderSetupLeaveGuardInput): boolean {
  const { phase, provider } = input.quickSetup;
  const quickDirty = input.providerConnecting && phase !== "success"
    && (phase !== "input" || input.hasModelInput || input.hasCredentialInput || hasProviderInput(provider));
  return quickDirty || (input.providerShowMore && hasProviderInput(input.wizardState));
}
