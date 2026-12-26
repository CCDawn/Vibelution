import {
  canonicalProviderRoute,
  type ProviderQuickSetupState,
  type ProviderWizardState,
} from "../configProviderLogic";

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

type UnknownRecord = Record<string, unknown>;

export type ProviderContextWindowDraft = {
  providerId: string;
  value: string;
};

export type ExistingProviderDraftGuardInput = {
  draftConfig: UnknownRecord | null | undefined;
  routeEditProviderId: string;
  routeEditProvider: UnknownRecord;
  credentialEditId: string;
  credentialValue: string;
  contextWindowDraft: ProviderContextWindowDraft | null;
};

function asRecord(value: unknown): UnknownRecord {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as UnknownRecord
    : {};
}

function asText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function providerAt(draftConfig: UnknownRecord | null | undefined, providerId: string): UnknownRecord {
  if (!draftConfig || !providerId) return {};
  const providers = asRecord(asRecord(draftConfig.llm).providers);
  return asRecord(providers[providerId]);
}

function routeProjection(provider: UnknownRecord) {
  const protocols = asRecord(provider.protocols);
  const rawDefault = asText(protocols.default).trim();
  const allowed = Array.isArray(protocols.allowed)
    ? Array.from(new Set(
      protocols.allowed
        .filter((item): item is string => typeof item === "string")
        .map((item) => {
          const normalized = item.trim();
          return canonicalProviderRoute(normalized) || normalized.toLowerCase();
        })
        .filter(Boolean),
    )).sort()
    : [];
  return {
    baseUrl: asText(provider.base_url),
    driver: asText(provider.driver).trim(),
    defaultProtocol: canonicalProviderRoute(rawDefault) || rawDefault.toLowerCase(),
    allowed,
  };
}

function contextWindowValue(value: unknown): number | null {
  const parsed = typeof value === "number" ? value : Number(asText(value).trim());
  return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : null;
}

function parsedContextWindowDraft(raw: string): { valid: boolean; value: number | null } {
  const trimmed = raw.trim();
  if (!trimmed) return { valid: true, value: null };
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || parsed <= 0) return { valid: false, value: null };
  return { valid: true, value: Math.round(parsed) };
}

export function hasUnsavedProviderRouteEdit(input: Pick<ExistingProviderDraftGuardInput, "draftConfig" | "routeEditProviderId" | "routeEditProvider">): boolean {
  if (!input.routeEditProviderId) return false;
  const current = routeProjection(providerAt(input.draftConfig, input.routeEditProviderId));
  const edited = routeProjection(input.routeEditProvider);
  return current.baseUrl !== edited.baseUrl
    || current.driver !== edited.driver
    || current.defaultProtocol !== edited.defaultProtocol
    || JSON.stringify(current.allowed) !== JSON.stringify(edited.allowed);
}

export function hasUnsavedProviderContextWindowDraft(input: Pick<ExistingProviderDraftGuardInput, "draftConfig" | "contextWindowDraft">): boolean {
  const draft = input.contextWindowDraft;
  if (!draft?.providerId) return false;
  const parsed = parsedContextWindowDraft(draft.value);
  if (!parsed.valid) return true;
  return parsed.value !== contextWindowValue(providerAt(input.draftConfig, draft.providerId).context_window);
}

export function hasUnsavedProviderCredentialDraft(input: Pick<ExistingProviderDraftGuardInput, "credentialEditId" | "credentialValue">): boolean {
  return Boolean(input.credentialEditId) && input.credentialValue.trim().length > 0;
}

/** Temporary edits to an existing service live only in component memory until its explicit save action. */
export function hasUnsavedExistingProviderDraft(input: ExistingProviderDraftGuardInput): boolean {
  return hasUnsavedProviderRouteEdit(input)
    || hasUnsavedProviderContextWindowDraft(input)
    || hasUnsavedProviderCredentialDraft(input);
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
