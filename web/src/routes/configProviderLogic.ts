import type {
  ConfigCatalogModel,
  ConfigModelCatalog,
  ConfigProviderOption,
  ConfigProviderPresetOption,
  ConfigProviderStatus,
} from "../api/types";

export type ProviderRegistryRow = {
  providerId: string;
  label: string;
  serviceClass: string;
  vendor: string;
  driver: string;
  runtimeFramework: string;
  artifactPath: string;
  baseUrl: string;
  credentialState: string;
  /** Provider-level max context window (token). 0/null = unconfigured. */
  contextWindow: number | null;
  defaultProtocol: string;
  pinnedCount: number;
  status: ConfigProviderStatus | "configured";
  hasVerifiedPinnedModel?: boolean;
  lastAttemptAt: string;
  lastErrorType?: string;
  lastSuccessAt: string;
  refreshDue: boolean;
  /** Row-level enable switch (Wave 2). Legacy rows without the key read as enabled. */
  enabled: boolean;
  models: ConfigCatalogModel[];
};

/**
 * Asset-home list: only providers that already have credentials ready.
 * Full vendor/template catalog belongs in「添加供应商」flow, not the left rail.
 */
export function isReadyProviderAsset(row: Pick<ProviderRegistryRow, "credentialState">): boolean {
  return row.credentialState === "configured" || row.credentialState === "not_required";
}

export function filterReadyProviderAssets<T extends Pick<ProviderRegistryRow, "credentialState">>(
  rows: readonly T[],
): T[] {
  return rows.filter((row) => isReadyProviderAsset(row));
}

/** Statuses that mark a provider as not (yet) usable — shared with Lane 2 consumers. */
export const ABNORMAL_PROVIDER_STATUSES = new Set([
  "auth_failed",
  "discovery_failed",
  "blocked",
  "protocol_mismatch",
  "not_discovered",
]);

type ProviderHealthRow = Pick<ProviderRegistryRow, "credentialState" | "status" | "hasVerifiedPinnedModel">;

/**
 * Healthy asset: has key AND connection is usable (or only mildly stale).
 * Abnormal: key exists but auth/discovery/protocol is broken — collapse by default.
 */
export function isHealthyProviderAsset(
  row: ProviderHealthRow,
): boolean {
  if (!isReadyProviderAsset(row)) return false;
  const status = String(row.status || "").trim();
  return !ABNORMAL_PROVIDER_STATUSES.has(status)
    || (status === "not_discovered" && row.hasVerifiedPinnedModel === true);
}

export function partitionReadyProviderAssets<T extends ProviderHealthRow>(
  rows: readonly T[],
): { healthy: T[]; abnormal: T[] } {
  const ready = filterReadyProviderAssets(rows);
  const healthy: T[] = [];
  const abnormal: T[] = [];
  for (const row of ready) {
    if (isHealthyProviderAsset(row)) healthy.push(row);
    else abnormal.push(row);
  }
  return { healthy, abnormal };
}

export type ProviderMergeCandidate = {
  canonicalProviderId: string;
  duplicateProviderIds: string[];
};

function providerMergeContractKey(provider: ProviderRegistryRow): string {
  return JSON.stringify({
    baseUrl: provider.baseUrl.trim(),
    driver: provider.driver.trim().toLocaleLowerCase(),
    defaultProtocol: provider.defaultProtocol.trim().toLocaleLowerCase(),
    serviceClass: provider.serviceClass.trim().toLocaleLowerCase(),
  });
}

export function deriveProviderMergeCandidate(
  rows: ProviderRegistryRow[],
  selectedProviderId: string,
): ProviderMergeCandidate | null {
  const selected = rows.find((row) => row.providerId === selectedProviderId);
  if (!selected?.baseUrl.trim() || !selected.driver.trim()) {
    return null;
  }
  const duplicates = rows
    .filter((row) => row.providerId !== selected.providerId)
    .filter((row) => providerMergeContractKey(row) === providerMergeContractKey(selected))
    .map((row) => row.providerId)
    .sort();
  return duplicates.length
    ? { canonicalProviderId: selected.providerId, duplicateProviderIds: duplicates }
    : null;
}

export type ProviderModelFilter = "all" | "pinned" | "discovered" | "unavailable";

/** Copy templates for provider model action labels (subset of ConfigCopy, wave 4). */
export type ProviderModelActionLabels = {
  actionPinDisabledReason: string;
  actionPinHint: string;
  actionPinLabel: string;
  actionUnpinLabel: string;
  actionInUseLabel: string;
  actionUnavailableLabel: string;
  actionUnpinnableLabel: string;
};

export type ProviderModelActionState =
  | { kind: "pin"; label: string; disabled: boolean; reason: string }
  | { kind: "unpin"; label: string; disabled: boolean; reason: string }
  | { kind: "in_use"; label: string; referenceCount: number }
  | { kind: "unavailable"; label: string };

const PROVIDER_MODEL_AVAILABILITY_GROUPS: Record<Exclude<ProviderModelFilter, "all">, ReadonlySet<string>> = {
  pinned: new Set(["pinned", "missing_remote"]),
  discovered: new Set(["observed", "capability_unknown", "protocol_unknown", "unknown"]),
  unavailable: new Set(["disabled"]),
};

/** Models that can be added to the usable library via pin. */
export function canPinProviderModel(model: ConfigCatalogModel): boolean {
  return PROVIDER_MODEL_AVAILABILITY_GROUPS.discovered.has(model.availability);
}

export function pinnableProviderModels(models: readonly ConfigCatalogModel[]): ConfigCatalogModel[] {
  return models.filter((model) => canPinProviderModel(model));
}

export function filterProviderModels(
  models: ConfigCatalogModel[],
  query: string,
  filter: ProviderModelFilter,
): ConfigCatalogModel[] {
  const normalizedQuery = query.trim().toLocaleLowerCase();
  return models.filter((model) => {
    if (filter !== "all" && !PROVIDER_MODEL_AVAILABILITY_GROUPS[filter].has(model.availability)) {
      return false;
    }
    if (!normalizedQuery) {
      return true;
    }
    return [model.modelRef, model.upstreamId, model.label]
      .some((value) => value.toLocaleLowerCase().includes(normalizedQuery));
  });
}

export function summarizeProviderModels(models: ConfigCatalogModel[]): {
  total: number;
  pinned: number;
  discovered: number;
  unavailable: number;
} {
  return {
    total: models.length,
    pinned: models.filter((model) => PROVIDER_MODEL_AVAILABILITY_GROUPS.pinned.has(model.availability)).length,
    discovered: models.filter((model) => PROVIDER_MODEL_AVAILABILITY_GROUPS.discovered.has(model.availability)).length,
    unavailable: models.filter((model) => PROVIDER_MODEL_AVAILABILITY_GROUPS.unavailable.has(model.availability)).length,
  };
}

/** Default model-table filter: prefer pinned work list over full discovery dump. */
export function defaultProviderModelFilter(models: ConfigCatalogModel[]): ProviderModelFilter {
  const summary = summarizeProviderModels(models);
  if (summary.pinned > 0) return "pinned";
  if (summary.discovered > 0) return "discovered";
  if (summary.unavailable > 0) return "unavailable";
  return "all";
}

/** Sort Providers so usable connections surface first in the manage rail. */
export function sortProviderRegistryRows(rows: ProviderRegistryRow[]): ProviderRegistryRow[] {
  const rank = (status: string): number => {
    switch (status) {
      case "reachable":
        return 0;
      case "configured":
      case "stale":
        return 1;
      case "not_discovered":
        return 2;
      case "auth_failed":
      case "discovery_failed":
      case "protocol_mismatch":
      case "blocked":
        return 3;
      default:
        return 4;
    }
  };
  return [...rows].sort((left, right) => {
    const byStatus = rank(left.status) - rank(right.status);
    if (byStatus !== 0) return byStatus;
    const byPinned = Number(right.pinnedCount > 0) - Number(left.pinnedCount > 0);
    if (byPinned !== 0) return byPinned;
    return String(left.label || left.providerId).localeCompare(String(right.label || right.providerId), "zh");
  });
}

/**
 * P0 list-row model (九产品共识): one compact row per provider.
 * - `dotClass` reflects availability: 绿=可用 / 橙=异常或未检测 / 灰=停用(enabled=false,
 *   takes precedence over health so a disabled-but-reachable provider still reads off);
 *   catalog freshness (stale/refreshDue) never tints the dot — it lives in the detail area.
 * - `inUse` marks providers whose pinned models are referenced live; they sort first.
 *   The badge stays truthful for disabled providers that still have live references.
 * - rank: inUse(0) > ok(1) > warn(2) > off(3) — disabled providers sort last.
 */
export type ProviderDotClass = "ok" | "warn" | "off";

export type ProviderListRow = {
  providerId: string;
  name: string;
  dotClass: ProviderDotClass;
  inUse: boolean;
  rank: number;
  modelsCount: number;
  keyState: string;
  enabled: boolean;
};

/** Single source of the availability-only dot rule for the provider list. */
export function deriveProviderDotClass(
  row: ProviderHealthRow & Pick<ProviderRegistryRow, "enabled">,
): ProviderDotClass {
  // Wave 2: operator disable wins over connection health — gray reads "stopped",
  // never "broken", so an enabled=false provider never shows the warn dot.
  if (row.enabled === false) return "off";
  if (isHealthyProviderAsset(row)) return "ok";
  return "warn";
}

/** Live model references grouped per provider: any referenced model marks the provider in use. */
export function isProviderInUse(
  row: Pick<ProviderRegistryRow, "providerId" | "models">,
  liveReferenceCountByModelRef: Record<string, number> = {},
): boolean {
  return row.models.some((model) => (liveReferenceCountByModelRef[model.modelRef] ?? 0) > 0);
}

/**
 * Derive the P0 provider list: in-use first, then usable, then abnormal/unchecked,
 * then disabled last; name-sorted (zh collation) inside each band.
 */
export function deriveProviderListRows(
  rows: ProviderRegistryRow[],
  liveReferenceCountByModelRef?: Record<string, number>,
): ProviderListRow[] {
  return rows
    .map((row) => {
      const dot = deriveProviderDotClass(row);
      const inUse = isProviderInUse(row, liveReferenceCountByModelRef);
      return {
        providerId: row.providerId,
        name: row.label || row.providerId,
        dotClass: dot,
        inUse,
        // inUse(0) > ok(1) > warn(2) > off(3): a disabled-but-referenced row
        // keeps rank 0 so the operator still sees what agents actually use;
        // non-referenced disabled rows sink to the bottom (badge stays truthful).
        rank: inUse ? 0 : dot === "ok" ? 1 : dot === "warn" ? 2 : 3,
        modelsCount: row.models.length,
        keyState: row.credentialState,
        enabled: row.enabled !== false,
      };
    })
    .sort((left, right) => {
      const byRank = left.rank - right.rank;
      if (byRank !== 0) return byRank;
      return left.name.localeCompare(right.name, "zh");
    });
}

export type ProviderSetupChecklistItem = {
  id: string;
  label: string;
  done: boolean;
  optional?: boolean;
};

/** Compact next-step checklist for manage workspace (not full audit surface). */
export type ProviderSetupChecklistLabels = {
  checklistCredentialLabel: string;
  checklistConnectionLabel: string;
  checklistPinLabel: string;
  checklistReasoningLabel: string;
};

export function buildProviderSetupChecklist(
  provider: ProviderRegistryRow,
  labels: ProviderSetupChecklistLabels,
): ProviderSetupChecklistItem[] {
  const credentialOk = provider.credentialState === "configured" || provider.credentialState === "not_required";
  const connectionOk = provider.status === "reachable" || provider.status === "configured";
  const hasPinned = provider.pinnedCount > 0;
  const pinnedWithReasoning = provider.models.some(
    (model) =>
      (model.availability === "pinned" || model.availability === "missing_remote")
      && Boolean(model.reasoningEffortValues?.length),
  );
  return [
    { id: "credential", label: labels.checklistCredentialLabel, done: credentialOk },
    { id: "connection", label: labels.checklistConnectionLabel, done: connectionOk },
    { id: "pin", label: labels.checklistPinLabel, done: hasPinned },
    {
      id: "reasoning",
      label: labels.checklistReasoningLabel,
      done: !hasPinned || pinnedWithReasoning,
      optional: true,
    },
  ];
}

/**
 * Merge discovery catalog rows with draft pins so the table does not keep showing
 * "observed" after models are already pinned in publicConfig. Pinned rows carry
 * the raw draft entry (`draftEntry`) so the model entry editor can read
 * whitelist values and protocol-layer facts.
 */
export function projectProviderModelsForUi(
  providerId: string,
  catalogModels: readonly ConfigCatalogModel[],
  draftProvider: unknown,
): ConfigCatalogModel[] {
  const draftModels = asRecord(asRecord(draftProvider).models);
  const byKey = new Map<string, ConfigCatalogModel>();
  for (const model of catalogModels) {
    const draftHit = draftModels[model.modelKey] ?? draftModels[model.upstreamId];
    if (draftHit && typeof draftHit === "object") {
      const draft = asRecord(draftHit);
      byKey.set(model.modelKey, {
        ...model,
        availability: model.availability === "missing_remote" ? "missing_remote" : "pinned",
        label: String(draft.label || model.label || model.modelKey),
        upstreamId: String(draft.upstream_id || model.upstreamId || model.modelKey),
        draftEntry: draft,
      });
    } else {
      byKey.set(model.modelKey, model);
    }
  }
  for (const [modelKey, raw] of Object.entries(draftModels)) {
    if (byKey.has(modelKey) || !raw || typeof raw !== "object") continue;
    const draft = asRecord(raw);
    const upstreamId = String(draft.upstream_id || modelKey);
    byKey.set(modelKey, {
      modelKey,
      modelRef: `${providerId}/${modelKey}`,
      upstreamId,
      label: String(draft.label || upstreamId),
      availability: "pinned",
      status: "pinned",
      capabilities: {},
      draftEntry: draft,
    });
  }
  return Array.from(byKey.values()).sort((left, right) => left.modelRef.localeCompare(right.modelRef));
}

export function deriveProviderRegistryRows(
  providers: ConfigProviderOption[],
  catalog: ConfigModelCatalog,
  draftPublicConfig?: unknown,
): ProviderRegistryRow[] {
  const draftProviders = asRecord(asRecord(asRecord(draftPublicConfig).llm).providers);
  return providers
    .map((provider) => {
      const observed = catalog.providers[provider.provider_id];
      const catalogModels = Object.values(observed?.models ?? {});
      const models = projectProviderModelsForUi(
        provider.provider_id,
        catalogModels,
        draftProviders[provider.provider_id],
      );
      const pinnedFromModels = models.filter(
        (model) => model.availability === "pinned" || model.availability === "missing_remote",
      ).length;
      return {
        providerId: provider.provider_id,
        label: provider.label,
        serviceClass: provider.service_class,
        vendor: provider.vendor,
        driver: provider.driver,
        runtimeFramework: provider.runtime_framework ?? "",
        artifactPath: provider.artifact_path ?? "",
        baseUrl: provider.base_url ?? "",
        credentialState: provider.credential_state,
        contextWindow:
          typeof provider.context_window === "number" && provider.context_window > 0
            ? provider.context_window
            : null,
        defaultProtocol: provider.default_protocol,
        pinnedCount: Math.max(provider.pinned_count, pinnedFromModels),
        status: observed?.status ?? "configured",
        hasVerifiedPinnedModel: observed?.hasVerifiedPinnedModel,
        lastAttemptAt: observed?.lastAttemptAt ?? "",
        lastErrorType: observed?.lastErrorType ?? "",
        lastSuccessAt: observed?.lastSuccessAt ?? "",
        refreshDue: observed?.refreshDue ?? false,
        // The working public config is authoritative even if a projection refresh failed.
        enabled: typeof asRecord(draftProviders[provider.provider_id]).enabled === "boolean"
          ? asRecord(draftProviders[provider.provider_id]).enabled !== false
          : provider.enabled !== false,
        models,
      };
    })
    .sort((left, right) => left.providerId.localeCompare(right.providerId));
}

export type ProviderWizardStep = "template" | "connection" | "discovery" | "pin";
export type ProviderAuthKind = "api_key" | "oauth" | "none";

export type ProviderWizardState = {
  step: ProviderWizardStep;
  templateId: string;
  serviceClass: string;
  providerId: string;
  label: string;
  baseUrl: string;
  authKind: ProviderAuthKind;
  credentialRef: string;
  driver: string;
  defaultProtocol: string;
  allowedProtocols: string[];
  runtimeFramework: string;
  artifactPath: string;
  discoveredModels: ConfigCatalogModel[];
  pinnedModelRefs: string[];
};

export type ProviderWizardAction =
  | { type: "choose_template"; templateId: string; serviceClass: string }
  | { type: "set_connection"; providerId: string; label: string; baseUrl: string; authKind?: ProviderAuthKind; credentialRef: string }
  | { type: "set_protocol"; driver: string; defaultProtocol: string; allowedProtocols: string[] }
  | { type: "set_deployment"; runtimeFramework: string; artifactPath: string }
  | { type: "set_discovery"; models: ConfigCatalogModel[] }
  | { type: "toggle_pin"; modelRef: string }
  | { type: "pin_succeeded"; modelRef: string }
  | { type: "next" }
  | { type: "back" }
  | { type: "reset" };

export type ProviderQuickSetupPhase = "input" | "checking" | "review" | "saving" | "success" | "error";

export type ProviderQuickSetupErrorKind =
  | "auth"
  | "endpoint"
  | "discovery"
  | "no_recommendation"
  | "partial_save"
  | "save";

export type ProviderQuickSetupState = {
  phase: ProviderQuickSetupPhase;
  provider: ProviderWizardState;
  discoveredModels: ConfigCatalogModel[];
  selectedModelRef: string;
  recommendationReason: string;
  errorKind: ProviderQuickSetupErrorKind | "";
  errorMessage: string;
};

export type ProviderQuickSetupAction =
  | { type: "reset" }
  | { type: "set_provider"; provider: ProviderWizardState }
  | { type: "start_check" }
  | { type: "check_succeeded"; models: ConfigCatalogModel[]; selectedModelRef: string; recommendationReason: string }
  | { type: "check_failed"; errorKind: ProviderQuickSetupErrorKind; errorMessage: string }
  | { type: "select_model"; modelRef: string }
  | { type: "start_save" }
  | { type: "save_failed"; errorKind: "partial_save" | "save"; errorMessage: string }
  | { type: "save_succeeded" };

export type ProviderModelRecommendationReason =
  | "template_default"
  | "verified_capabilities"
  | "stable_fallback"
  | "no_compatible_model";

const STEPS: ProviderWizardStep[] = ["template", "connection", "discovery", "pin"];

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function asString(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export function buildProviderWizardDraft(
  state: ProviderWizardState,
  templateProvider?: unknown,
): Record<string, unknown> {
  const source = { ...asRecord(templateProvider) };
  const templateDeployment = asRecord(source.deployment);
  delete source.runtime_framework;
  delete source.artifact_path;
  if (state.serviceClass !== "local_runtime") {
    delete source.deployment;
  }
  const discovery = { ...asRecord(source.discovery) };
  const driverChanged = !!asString(source.driver) && source.driver !== state.driver;
  const endpointChanged = asString(source.base_url).trim().replace(/\/+$/, "") !== state.baseUrl.trim().replace(/\/+$/, "");
  if (driverChanged) {
    discovery.adapter = state.driver === "anthropic" ? "anthropic" : state.driver === "gemini" ? "gemini" : "openai_compatible";
  }
  if (driverChanged || endpointChanged) {
    // Template overrides must never send the new service's credential to the old host.
    delete discovery.models_url_override;
    if (discovery.adapter === "gemini") {
      try {
        const endpoint = new URL(state.baseUrl);
        const path = endpoint.pathname.replace(/\/+$/, "").replace(/\/openai$/, "");
        endpoint.pathname = `${path.endsWith("/v1beta") ? path : `${path}/v1beta`}/models`;
        endpoint.search = "";
        endpoint.hash = "";
        discovery.models_url_override = endpoint.toString();
      } catch {
        // The backend reports an invalid address without retaining a stale override.
      }
    }
  }
  return {
    ...source,
    label: state.label,
    service_class: state.serviceClass,
    driver: state.driver,
    base_url: state.baseUrl,
    auth_kind: state.authKind,
    credential_ref: state.credentialRef,
    requires_credential: state.authKind !== "none",
    protocols: { default: state.defaultProtocol, allowed: state.allowedProtocols },
    discovery: {
      ...discovery,
      mode: asString(discovery.mode) || "auto",
    },
    ...(state.serviceClass === "local_runtime"
      ? {
          deployment: {
            ...templateDeployment,
            runtime_framework: state.runtimeFramework || asString(templateDeployment.runtime_framework),
            artifact_path: state.artifactPath || asString(templateDeployment.artifact_path),
          },
        }
      : {}),
    models: {},
  };
}

export function initialProviderWizardState(): ProviderWizardState {
  return {
    step: "template",
    templateId: "",
    serviceClass: "",
    providerId: "",
    label: "",
    baseUrl: "",
    authKind: "api_key",
    credentialRef: "",
    driver: "",
    defaultProtocol: "",
    allowedProtocols: [],
    runtimeFramework: "",
    artifactPath: "",
    discoveredModels: [],
    pinnedModelRefs: [],
  };
}

/**
 * Operator-facing routes. kind, api, driver, wire, and contract stay inside
 * `resolve_model_protocol`; this list only names the one choice the settings
 * UI may show.
 */
export const PROVIDER_ROUTE_IDS = [
  "chat_completions",
  "responses",
  "anthropic_messages",
  "gemini_generate_content",
] as const;

export type ProviderRouteId = (typeof PROVIDER_ROUTE_IDS)[number];

const PROVIDER_ROUTE_ALIASES: Record<string, ProviderRouteId> = {
  chat_completions: "chat_completions",
  openai_chat_completions: "chat_completions",
  openai_completions: "chat_completions",
  responses: "responses",
  openai_responses: "responses",
  anthropic_messages: "anthropic_messages",
  gemini_generate_content: "gemini_generate_content",
};

export function canonicalProviderRoute(value: string): ProviderRouteId | "" {
  const normalized = value.trim().toLowerCase().replace(/-/g, "_");
  return PROVIDER_ROUTE_ALIASES[normalized] ?? "";
}

/** Driver stored beside a chosen route. Unknown routes do not invent a driver. */
export function driverForProviderRoute(route: string): "openai" | "anthropic" | "gemini" | "" {
  const id = canonicalProviderRoute(route);
  if (id === "anthropic_messages") return "anthropic";
  if (id === "gemini_generate_content") return "gemini";
  if (id === "chat_completions" || id === "responses") return "openai";
  return "";
}

/**
 * Pack one route choice into the fields the existing provider save path stores.
 * `union` keeps wires a saved provider already allows. `replace` is for a new
 * connection. This does not resolve kind, api, or interaction contract.
 */
export function providerRouteSelection(
  route: string,
  allowed: readonly string[] = [],
  mode: "union" | "replace" = "union",
): { driver: "openai" | "anthropic" | "gemini"; defaultProtocol: ProviderRouteId; allowedProtocols: string[] } | null {
  const id = canonicalProviderRoute(route);
  const driver = driverForProviderRoute(id);
  if (!id || !driver) return null;
  const kept = mode === "replace" ? [] : allowed.map((item) => item.trim()).filter(Boolean);
  return {
    driver,
    defaultProtocol: id,
    allowedProtocols: Array.from(new Set([...kept, id])),
  };
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function templateServiceClass(template: ConfigProviderPresetOption): string {
  const provider = asRecord(template.provider);
  const declared = asString(provider.service_class);
  if (declared) return declared;
  if (template.category === "local") return "local_runtime";
  if (template.category === "official") return "official_api";
  if (template.category === "relay") return "relay";
  return "self_hosted";
}

export function providerPresetToWizardState(template: ConfigProviderPresetOption): ProviderWizardState {
  const provider = asRecord(template.provider);
  const model = asRecord(template.default_model);
  const protocols = asRecord(provider.protocols);
  const deployment = asRecord(provider.deployment);
  const credentialRef = asString(provider.credential_ref);
  const rawAuthKind = asString(provider.auth_kind);
  const authKind: ProviderAuthKind = rawAuthKind === "none" || rawAuthKind === "oauth" || rawAuthKind === "api_key"
    ? rawAuthKind
    : provider.requires_api_key === false || provider.requires_credential === false || credentialRef === "none"
      ? "none" : "api_key";
  const allowedProtocols = asStringArray(protocols.allowed);
  const modelWire = asString(model.wire_protocol);
  const defaultProtocol = modelWire && (!allowedProtocols.length || allowedProtocols.includes(modelWire))
    ? modelWire
    : asString(protocols.default) || allowedProtocols[0] || asString(model.transport) || "chat_completions";
  return {
    ...initialProviderWizardState(),
    templateId: template.provider_preset_id,
    serviceClass: templateServiceClass(template),
    providerId: template.provider_id,
    label: template.label,
    baseUrl: asString(provider.base_url).includes(".example.com") ? "" : asString(provider.base_url),
    authKind,
    credentialRef: authKind === "none" ? "none" : credentialRef,
    driver: asString(provider.driver) || driverForProviderRoute(defaultProtocol) || "openai",
    defaultProtocol,
    allowedProtocols: allowedProtocols.length ? allowedProtocols : [defaultProtocol],
    runtimeFramework: asString(deployment.runtime_framework),
    artifactPath: asString(deployment.artifact_path),
  };
}


export function initialProviderQuickSetupState(): ProviderQuickSetupState {
  return {
    phase: "input",
    provider: initialProviderWizardState(),
    discoveredModels: [],
    selectedModelRef: "",
    recommendationReason: "",
    errorKind: "",
    errorMessage: "",
  };
}

export function providerQuickSetupReducer(
  state: ProviderQuickSetupState,
  action: ProviderQuickSetupAction,
): ProviderQuickSetupState {
  if (action.type === "reset") {
    return initialProviderQuickSetupState();
  }
  if (action.type === "set_provider") {
    return { ...initialProviderQuickSetupState(), provider: action.provider };
  }
  if (action.type === "start_check") {
    return { ...state, phase: "checking", errorKind: "", errorMessage: "" };
  }
  if (action.type === "check_succeeded") {
    return {
      ...state,
      phase: "review",
      discoveredModels: [...action.models],
      selectedModelRef: action.selectedModelRef,
      recommendationReason: action.recommendationReason,
      errorKind: action.selectedModelRef ? "" : "no_recommendation",
      errorMessage: "",
    };
  }
  if (action.type === "check_failed") {
    return { ...state, phase: "error", errorKind: action.errorKind, errorMessage: action.errorMessage };
  }
  if (action.type === "select_model") {
    return { ...state, selectedModelRef: action.modelRef, errorKind: "", errorMessage: "" };
  }
  if (action.type === "start_save") {
    return { ...state, phase: "saving", errorKind: "", errorMessage: "" };
  }
  if (action.type === "save_failed") {
    return { ...state, phase: "error", errorKind: action.errorKind, errorMessage: action.errorMessage };
  }
  return { ...state, phase: "success", errorKind: "", errorMessage: "" };
}

function hasVerifiedCapabilities(model: ConfigCatalogModel): boolean {
  return Object.values(model.capabilities ?? {}).some(
    (capability) => capability.value === "supported"
      && ["runtime_probe", "provider_endpoint", "operator_override"].includes(capability.source),
  );
}

export function recommendProviderModel(
  models: ConfigCatalogModel[],
  options: { templateDefaultModelRef?: string; allowedProtocols: string[] },
): { modelRef: string; reason: ProviderModelRecommendationReason } {
  const compatible = models
    .filter((model) => !["disabled", "protocol_mismatch", "unavailable"].includes(model.status.toLowerCase()))
    .slice()
    .sort((left, right) => left.modelRef.localeCompare(right.modelRef));
  if (!compatible.length || !options.allowedProtocols.length) {
    return { modelRef: "", reason: "no_compatible_model" };
  }
  const templateDefault = compatible.find((model) => model.modelRef === options.templateDefaultModelRef);
  if (templateDefault) {
    return { modelRef: templateDefault.modelRef, reason: "template_default" };
  }
  const verified = compatible.find(hasVerifiedCapabilities);
  if (verified) {
    return { modelRef: verified.modelRef, reason: "verified_capabilities" };
  }
  return { modelRef: compatible[0].modelRef, reason: "stable_fallback" };
}

export function canAdvanceProviderWizard(state: ProviderWizardState): boolean {
  if (state.step === "template") {
    return Boolean(state.templateId && state.serviceClass);
  }
  if (state.step === "connection") {
    const credentialReady = state.authKind === "none"
      ? state.credentialRef === "none"
      : Boolean(state.credentialRef && state.credentialRef !== "none");
    const connectionReady = Boolean(
      state.providerId
      && state.label
      && state.baseUrl
      && credentialReady
      && state.driver
      && state.defaultProtocol
      && state.allowedProtocols.includes(state.defaultProtocol)
    );
    // This wizard connects an HTTP service; deployment metadata is optional.
    return connectionReady;
  }
  if (state.step === "discovery") {
    return state.discoveredModels.length > 0
      && state.discoveredModels.every((model) => isCanonicalModelForProvider(model, state.providerId));
  }
  const discoveredRefs = new Set(
    state.discoveredModels
      .filter((model) => isCanonicalModelForProvider(model, state.providerId))
      .map((model) => model.modelRef),
  );
  return state.pinnedModelRefs.length > 0
    && state.pinnedModelRefs.every(
      (modelRef) => isCanonicalModelRefForProvider(modelRef, state.providerId) && discoveredRefs.has(modelRef),
    );
}

export function canUnpinProviderModel(row: ProviderRegistryRow, model: ConfigCatalogModel): boolean {
  return row.pinnedCount > 0 && (model.availability === "pinned" || model.availability === "missing_remote");
}

export function deriveProviderModelActionState(
  row: ProviderRegistryRow,
  model: ConfigCatalogModel,
  liveReferenceCount: number,
  disabled: boolean,
  labels: ProviderModelActionLabels,
): ProviderModelActionState {
  if (model.availability === "disabled") {
    return { kind: "unavailable", label: labels.actionUnavailableLabel };
  }
  if (canPinProviderModel(model)) {
    return {
      kind: "pin",
      label: labels.actionPinLabel,
      disabled,
      reason: disabled
        ? labels.actionPinDisabledReason
        : labels.actionPinHint,
    };
  }
  if (!canUnpinProviderModel(row, model)) {
    return {
      kind: "unavailable",
      label: labels.actionUnpinnableLabel,
    };
  }
  if (liveReferenceCount > 0) {
    return { kind: "in_use", label: labels.actionInUseLabel, referenceCount: liveReferenceCount };
  }
  return {
    kind: "unpin",
    label: labels.actionUnpinLabel,
    disabled,
    reason: disabled ? labels.actionPinDisabledReason : "",
  };
}

export function canTestProviderModel(model: ConfigCatalogModel): boolean {
  return model.availability === "pinned" || model.availability === "missing_remote";
}

/**
 * P1 model row dot (九产品共识: status = one interactive element, never row text).
 * Availability-only, mirroring the provider dot rule: green=已添加可用 /
 * orange=已添加但最新目录未收录 / gray=已禁用 / hollow=已发现未添加.
 * Verification and error words stay in the detail pane, never on the row.
 */
export type ModelDotClass = "ok" | "warn" | "off" | "idle";

export function deriveModelDotClass(
  model: Pick<ConfigCatalogModel, "availability">,
): ModelDotClass {
  if (model.availability === "pinned") return "ok";
  if (model.availability === "missing_remote") return "warn";
  if (model.availability === "disabled") return "off";
  return "idle";
}

export function filterAlreadyPinnedModels(
  models: ConfigCatalogModel[],
  pinnedModelRefs: ReadonlySet<string>,
): ConfigCatalogModel[] {
  return models.filter((model) => !pinnedModelRefs.has(model.modelRef));
}

export function isProviderWizardConnectionLocked(disabled: boolean, providerCreated: boolean): boolean {
  return disabled || providerCreated;
}

export function dispatchProviderWizardConnectionAction(
  locked: boolean,
  action: Extract<ProviderWizardAction, { type: "set_connection" | "set_protocol" | "set_deployment" }>,
  onChange: (action: ProviderWizardAction) => void,
): boolean {
  if (locked) return false;
  onChange(action);
  return true;
}

function isCanonicalModelRefForProvider(modelRef: string, providerId: string): boolean {
  if (!/^[a-z][a-z0-9_-]{0,63}$/.test(providerId) || modelRef !== modelRef.trim()) {
    return false;
  }
  const separator = modelRef.indexOf("/");
  if (separator <= 0 || modelRef.indexOf("/", separator + 1) >= 0) {
    return false;
  }
  const refProviderId = modelRef.slice(0, separator);
  const modelKey = modelRef.slice(separator + 1);
  return refProviderId === providerId && modelKey.length > 0 && modelKey.length <= 96;
}

function isCanonicalModelForProvider(model: ConfigCatalogModel, providerId: string): boolean {
  const separator = model.modelRef.indexOf("/");
  return isCanonicalModelRefForProvider(model.modelRef, providerId)
    && model.modelKey === model.modelRef.slice(separator + 1);
}

export function providerWizardReducer(state: ProviderWizardState, action: ProviderWizardAction): ProviderWizardState {
  if (action.type === "reset") {
    return initialProviderWizardState();
  }
  if (action.type === "choose_template") {
    if (state.step !== "template") {
      return state;
    }
    return {
      ...initialProviderWizardState(),
      templateId: action.templateId,
      serviceClass: action.serviceClass,
    };
  }
  if (action.type === "set_connection") {
    if (state.step !== "connection") {
      return state;
    }
    const nextAuthKind = action.authKind ?? state.authKind;
    const routeChanged = state.baseUrl !== action.baseUrl
      || state.credentialRef !== action.credentialRef
      || state.authKind !== nextAuthKind;
    return {
      ...state,
      providerId: action.providerId,
      label: action.label,
      baseUrl: action.baseUrl,
      authKind: nextAuthKind,
      credentialRef: action.credentialRef,
      ...(routeChanged
        ? {
            driver: "",
            defaultProtocol: "",
            allowedProtocols: [],
            runtimeFramework: "",
            artifactPath: "",
          }
        : {}),
      discoveredModels: [],
      pinnedModelRefs: [],
    };
  }
  if (action.type === "set_protocol") {
    if (state.step !== "connection") {
      return state;
    }
    return {
      ...state,
      driver: action.driver.trim(),
      defaultProtocol: action.defaultProtocol.trim(),
      allowedProtocols: Array.from(
        new Set(action.allowedProtocols.map((protocol) => protocol.trim()).filter(Boolean)),
      ).sort(),
      discoveredModels: [],
      pinnedModelRefs: [],
    };
  }
  if (action.type === "set_deployment") {
    if (state.step !== "connection") {
      return state;
    }
    return {
      ...state,
      runtimeFramework: action.runtimeFramework,
      artifactPath: action.artifactPath,
      discoveredModels: [],
      pinnedModelRefs: [],
    };
  }
  if (action.type === "set_discovery") {
    if (state.step !== "discovery") {
      return state;
    }
    const modelsByRef = new Map<string, ConfigCatalogModel>();
    for (const model of action.models) {
      if (isCanonicalModelForProvider(model, state.providerId)) {
        modelsByRef.set(model.modelRef, model);
      }
    }
    return {
      ...state,
      discoveredModels: Array.from(modelsByRef.values()).sort((left, right) => left.modelRef.localeCompare(right.modelRef)),
      pinnedModelRefs: [],
    };
  }
  if (action.type === "toggle_pin") {
    if (
      state.step !== "pin"
      || !isCanonicalModelRefForProvider(action.modelRef, state.providerId)
      || !state.discoveredModels.some(
        (model) => isCanonicalModelForProvider(model, state.providerId) && model.modelRef === action.modelRef,
      )
    ) {
      return state;
    }
    const selected = new Set(state.pinnedModelRefs);
    if (selected.has(action.modelRef)) {
      selected.delete(action.modelRef);
    } else {
      selected.add(action.modelRef);
    }
    return { ...state, pinnedModelRefs: Array.from(selected).sort() };
  }
  if (action.type === "pin_succeeded") {
    if (
      state.step !== "pin"
      || !state.pinnedModelRefs.includes(action.modelRef)
      || !state.discoveredModels.some((model) => model.modelRef === action.modelRef)
    ) {
      return state;
    }
    return {
      ...state,
      discoveredModels: state.discoveredModels.filter((model) => model.modelRef !== action.modelRef),
      pinnedModelRefs: state.pinnedModelRefs.filter((modelRef) => modelRef !== action.modelRef),
    };
  }
  const index = STEPS.indexOf(state.step);
  if (action.type === "back") {
    return { ...state, step: STEPS[Math.max(0, index - 1)] };
  }
  if (!canAdvanceProviderWizard(state)) {
    return state;
  }
  return { ...state, step: STEPS[Math.min(STEPS.length - 1, index + 1)] };
}
