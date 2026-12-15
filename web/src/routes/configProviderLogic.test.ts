import { describe, expect, it } from "vitest";

import type { ConfigCatalogModel, ConfigModelCatalog, ConfigProviderOption } from "../api/types";
import { CONFIG_COPY } from "./config/configCopy";
import {
  ABNORMAL_PROVIDER_STATUSES,
  deriveModelDotClass,
  deriveProviderDotClass,
  deriveProviderListRows,
  deriveProviderMergeCandidate,
  buildProviderWizardDraft,
  providerPresetToWizardState,
  canAdvanceProviderWizard,
  canTestProviderModel,
  canUnpinProviderModel,
  deriveProviderModelActionState,
  filterReadyProviderAssets,
  isHealthyProviderAsset,
  isReadyProviderAsset,
  partitionReadyProviderAssets,
  projectProviderModelsForUi,
  deriveProviderRegistryRows,
  dispatchProviderWizardConnectionAction,
  filterAlreadyPinnedModels,
  buildProviderSetupChecklist,
  defaultProviderModelFilter,
  filterProviderModels,
  canonicalProviderRoute,
  driverForProviderRoute,
  initialProviderQuickSetupState,
  initialProviderWizardState,
  providerRouteSelection,
  isProviderWizardConnectionLocked,
  providerQuickSetupReducer,
  providerWizardReducer,
  recommendProviderModel,
  sortProviderRegistryRows,
  summarizeProviderModels,
} from "./configProviderLogic";

const providers: ConfigProviderOption[] = [
  {
    provider_id: "relay_a",
    label: "Shared label",
    service_class: "relay",
    vendor: "multi_model",
    driver: "openai",
    runtime_framework: "",
    artifact_path: "",
    base_url: "https://relay.example/v1",
    credential_state: "configured",
    default_protocol: "responses",
    pinned_count: 1,
  },
  {
    provider_id: "relay_b",
    label: "Shared label",
    service_class: "relay",
    vendor: "multi_model",
    driver: "openai",
    runtime_framework: "",
    artifact_path: "",
    base_url: "https://relay.example/v1",
    credential_state: "missing",
    default_protocol: "responses",
    pinned_count: 1,
  },
];

function catalogModel(modelRef: string): ConfigCatalogModel {
  const modelKey = modelRef.split("/").at(-1) || "";
  return {
    modelKey,
    modelRef,
    upstreamId: "gpt-a",
    label: "GPT A",
    availability: "pinned",
    status: "pinned",
    capabilities: {},
  };
}

const catalog: ConfigModelCatalog = {
  schemaVersion: 2,
  providerCount: 2,
  modelCount: 2,
  providers: {
    relay_a: {
      providerId: "relay_a",
      status: "reachable",
      catalogStale: false,
      lastAttemptAt: "2026-07-11T12:00:00Z",
      lastSuccessAt: "2026-07-11T12:00:00Z",
      lastErrorType: "",
      refreshDue: false,
      modelCount: 1,
      pinnedCount: 1,
      observedCount: 0,
      models: { "gpt-a": catalogModel("relay_a/gpt-a") },
      warnings: [],
    },
    relay_b: {
      providerId: "relay_b",
      status: "auth_failed",
      catalogStale: true,
      lastAttemptAt: "2026-07-11T12:01:00Z",
      lastSuccessAt: "",
      lastErrorType: "auth_failed",
      refreshDue: true,
      modelCount: 1,
      pinnedCount: 1,
      observedCount: 0,
      models: { "gpt-a": catalogModel("relay_b/gpt-a") },
      warnings: [],
    },
  },
};

describe("configProviderLogic", () => {
  it("uses the preset model's explicit allowed wire instead of a broader provider default", () => {
    const template = {
      provider_preset_id: "custom_opencode_relay", provider_id: "opencode", label: "OpenCode",
      category: "relay", vendor_id: "relay", vendor_label: "Relay", source_preset_id: "opencode",
      provider: { driver: "openai", credential_ref: "env:OPENCODE_KEY", protocols: { default: "chat_completions", allowed: ["chat_completions", "responses"] } },
      default_model: { model: "gpt-5.6-luna", transport: "responses", wire_protocol: "responses" },
    };
    expect(providerPresetToWizardState(template).defaultProtocol).toBe("responses");
    expect(providerPresetToWizardState({ ...template, default_model: { ...template.default_model, wire_protocol: "anthropic_messages" } }).defaultProtocol).toBe("chat_completions");
  });

  it("finds exact-contract duplicate Providers without guessing endpoint equivalence", () => {
    const rows = deriveProviderRegistryRows(providers, catalog);
    expect(deriveProviderMergeCandidate(rows, "relay_a")).toEqual({
      canonicalProviderId: "relay_a",
      duplicateProviderIds: ["relay_b"],
    });
    const changed = rows.map((row) => row.providerId === "relay_b"
      ? { ...row, baseUrl: "https://relay.example" }
      : row);
    expect(deriveProviderMergeCandidate(changed, "relay_a")).toBeNull();
  });
  it("keeps quick setup phases deterministic without accepting credential values", () => {
    const initial = initialProviderQuickSetupState();
    expect(initial.phase).toBe("input");
    expect(initial.provider).toEqual(initialProviderWizardState());
    expect(initial.selectedModelRef).toBe("");

    const checking = providerQuickSetupReducer(initial, { type: "start_check" });
    expect(checking.phase).toBe("checking");

    const reviewed = providerQuickSetupReducer(checking, {
      type: "check_succeeded",
      models: [catalogModel("relay_a/gpt-a")],
      selectedModelRef: "relay_a/gpt-a",
      recommendationReason: "template_default",
      credentialValue: "api-key-secret",
    } as never);
    expect(reviewed).toMatchObject({
      phase: "review",
      selectedModelRef: "relay_a/gpt-a",
      recommendationReason: "template_default",
    });
    expect(JSON.stringify(reviewed)).not.toContain("api-key-secret");

    const saving = providerQuickSetupReducer(reviewed, { type: "start_save" });
    expect(saving.phase).toBe("saving");
    expect(providerQuickSetupReducer(saving, { type: "save_succeeded" }).phase).toBe("success");
  });

  it("resets quick setup results when the Provider template changes", () => {
    const dirty = {
      ...initialProviderQuickSetupState(),
      phase: "review" as const,
      discoveredModels: [catalogModel("relay_a/gpt-a")],
      selectedModelRef: "relay_a/gpt-a",
      recommendationReason: "stable_fallback",
    };
    const provider = {
      ...initialProviderWizardState(),
      templateId: "local_runtime",
      serviceClass: "local_runtime",
      authKind: "none" as const,
      credentialRef: "none",
    };

    const changed = providerQuickSetupReducer(dirty, { type: "set_provider", provider });

    expect(changed).toMatchObject({
      phase: "input",
      provider,
      discoveredModels: [],
      selectedModelRef: "",
      errorKind: "",
    });
  });

  it("represents typed check and save failures without discarding safe preview data", () => {
    const initial = initialProviderQuickSetupState();
    const authFailed = providerQuickSetupReducer(initial, {
      type: "check_failed",
      errorKind: "auth",
      errorMessage: "认证失败",
    });
    expect(authFailed).toMatchObject({ phase: "error", errorKind: "auth" });

    const review = {
      ...initial,
      phase: "review" as const,
      discoveredModels: [catalogModel("relay_a/gpt-a")],
      selectedModelRef: "relay_a/gpt-a",
    };
    const saveFailed = providerQuickSetupReducer(review, { type: "start_save" });
    const partial = providerQuickSetupReducer(saveFailed, {
      type: "save_failed",
      errorKind: "partial_save",
      errorMessage: "正式配置未应用",
    });
    expect(partial).toMatchObject({
      phase: "error",
      errorKind: "partial_save",
      selectedModelRef: "relay_a/gpt-a",
    });
  });

  it("recommends the compatible template default before other discovered models", () => {
    const models = [
      catalogModel("relay_a/other"),
      catalogModel("relay_a/default"),
    ];

    expect(recommendProviderModel(models, {
      templateDefaultModelRef: "relay_a/default",
      allowedProtocols: ["responses"],
    })).toEqual({ modelRef: "relay_a/default", reason: "template_default" });
  });

  it("filters disabled and protocol-mismatched models before stable recommendation", () => {
    const models = [
      { ...catalogModel("relay_a/disabled"), status: "disabled" },
      { ...catalogModel("relay_a/mismatch"), status: "protocol_mismatch" },
      {
        ...catalogModel("relay_a/z-capable"),
        availability: "observed" as const,
        status: "reachable",
        capabilities: {
          tools: { value: "supported", source: "runtime_probe", confidence: "high", checked_at: "2026-07-12T00:00:00Z" },
        },
      },
      {
        ...catalogModel("relay_a/a-capable"),
        availability: "observed" as const,
        status: "reachable",
        capabilities: {
          tools: { value: "supported", source: "runtime_probe", confidence: "high", checked_at: "2026-07-12T00:00:00Z" },
        },
      },
    ];

    expect(recommendProviderModel(models, { allowedProtocols: ["responses"] })).toEqual({
      modelRef: "relay_a/a-capable",
      reason: "verified_capabilities",
    });
  });

  it("uses lexical fallback and returns no recommendation when no safe model exists", () => {
    expect(recommendProviderModel([
      { ...catalogModel("relay_a/z"), availability: "observed", status: "reachable" },
      { ...catalogModel("relay_a/a"), availability: "observed", status: "reachable" },
    ], { allowedProtocols: ["responses"] })).toEqual({
      modelRef: "relay_a/a",
      reason: "stable_fallback",
    });
    expect(recommendProviderModel([
      { ...catalogModel("relay_a/off"), status: "disabled" },
    ], { allowedProtocols: ["responses"] })).toEqual({
      modelRef: "",
      reason: "no_compatible_model",
    });
  });

  it("builds local runtime deployment under the backend-owned nested object", () => {
    const state = {
      ...initialProviderWizardState(),
      serviceClass: "local_runtime",
      label: "Local VLLM",
      baseUrl: "http://127.0.0.1:8000/v1",
      authKind: "none" as const,
      credentialRef: "none",
      driver: "openai",
      defaultProtocol: "responses",
      allowedProtocols: ["responses"],
      runtimeFramework: "vllm",
      artifactPath: "D:/models/qwen.gguf",
    };

    const provider = buildProviderWizardDraft(state, {
      label: "Template label",
      deployment: {
        runtime_framework: "ollama",
        artifact_path: "template/model.gguf",
      },
      runtime_framework: "legacy-top-level",
      artifact_path: "legacy-top-level.gguf",
      discovery: { mode: "manual", adapter: "openai_compatible" },
    });

    expect(provider.deployment).toEqual({
      runtime_framework: "vllm",
      artifact_path: "D:/models/qwen.gguf",
    });
    expect(provider).not.toHaveProperty("runtime_framework");
    expect(provider).not.toHaveProperty("artifact_path");
    expect(provider.discovery).toEqual({ mode: "manual", adapter: "openai_compatible" });
  });

  it.each(["https://relay.example/google/v1beta/openai", "https://another.example/v1beta/openai/"])("rebinds Gemini discovery to the edited endpoint %s", (baseUrl) => {
    const provider = buildProviderWizardDraft({
      ...initialProviderWizardState(), driver: "openai", baseUrl,
    }, {
      driver: "openai", base_url: "https://generativelanguage.googleapis.com/v1beta/openai",
      discovery: { adapter: "gemini", cache_ttl_seconds: 300, models_url_override: "https://generativelanguage.googleapis.com/v1beta/models" },
    });
    expect(provider.discovery).toEqual({
      mode: "auto", adapter: "gemini", cache_ttl_seconds: 300,
      models_url_override: `${baseUrl.replace(/\/+$/, "").replace(/\/openai$/, "")}/models`,
    });
  });

  it("updates discovery protocol and drops the template endpoint override when the driver changes", () => {
    const provider = buildProviderWizardDraft({
      ...initialProviderWizardState(), driver: "anthropic", baseUrl: "https://relay.example/v1",
    }, {
      driver: "openai", base_url: "https://generativelanguage.googleapis.com/v1beta/openai",
      discovery: { adapter: "gemini", models_url_override: "https://generativelanguage.googleapis.com/v1beta/models" },
    });
    expect(provider.discovery).toEqual({ mode: "auto", adapter: "anthropic" });
  });

  it("does not fabricate deployment for a non-local provider", () => {
    const provider = buildProviderWizardDraft({
      ...initialProviderWizardState(),
      serviceClass: "relay",
      label: "Relay A",
      baseUrl: "https://relay.example/v1",
      driver: "openai",
      defaultProtocol: "responses",
      allowedProtocols: ["responses"],
      credentialRef: "env:RELAY_KEY",
    }, {
      discovery: { adapter: "openai_compatible" },
      runtime_framework: "legacy-top-level",
      artifact_path: "legacy-top-level.gguf",
    });

    expect(provider).not.toHaveProperty("deployment");
    expect(provider).not.toHaveProperty("runtime_framework");
    expect(provider).not.toHaveProperty("artifact_path");
  });

  it("preserves nested local deployment template values until the wizard overrides them", () => {
    const provider = buildProviderWizardDraft({
      ...initialProviderWizardState(),
      serviceClass: "local_runtime",
    }, {
      deployment: {
        runtime_framework: "ollama",
        artifact_path: "template/model.gguf",
      },
    });

    expect(provider.deployment).toEqual({
      runtime_framework: "ollama",
      artifact_path: "template/model.gguf",
    });
  });

  it("uses backend provider ids and keeps same-name models distinct", () => {
    const rows = deriveProviderRegistryRows(providers, catalog);

    expect(rows.map((row) => row.providerId)).toEqual(["relay_a", "relay_b"]);
    expect(rows.flatMap((row) => row.models.map((model) => model.modelRef))).toEqual([
      "relay_a/gpt-a",
      "relay_b/gpt-a",
    ]);
    expect(rows[1].credentialState).toBe("missing");
    expect(rows[1].status).toBe("auth_failed");
    expect(rows.map((row) => row.pinnedCount)).toEqual([1, 1]);
  });

  it("propagates the row-level enable switch from provider options, defaulting to enabled", () => {
    // Legacy options without the key read as enabled.
    const legacy = deriveProviderRegistryRows(providers, catalog);
    expect(legacy.map((row) => row.enabled)).toEqual([true, true]);
    const disabled = deriveProviderRegistryRows(
      providers.map((option) =>
        option.provider_id === "relay_b" ? { ...option, enabled: false } : option,
      ),
      catalog,
    );
    expect(disabled.map((row) => row.enabled)).toEqual([true, false]);
  });

  it("allows unpin only for backend-owned pinned or missing-remote models", () => {
    const [provider] = deriveProviderRegistryRows(providers, catalog);
    const pinned = catalogModel("relay_a/pinned");
    const missingRemote = { ...catalogModel("relay_a/missing"), availability: "missing_remote" as const };
    const observed = { ...catalogModel("relay_a/observed"), availability: "observed" as const };

    expect(canUnpinProviderModel(provider, pinned)).toBe(true);
    expect(canUnpinProviderModel(provider, missingRemote)).toBe(true);
    expect(canUnpinProviderModel(provider, observed)).toBe(false);
    expect(canUnpinProviderModel({ ...provider, pinnedCount: 0 }, pinned)).toBe(false);
  });

  it("filters Provider models by normalized search fields without mutating their order", () => {
    const models = [
      { ...catalogModel("relay_a/zeta"), upstreamId: "UPSTREAM-Z", label: "Vision Pro", availability: "observed" as const },
      { ...catalogModel("relay_a/alpha"), upstreamId: "alpha-v1", label: "Text Mini", availability: "pinned" as const },
      { ...catalogModel("relay_a/beta"), upstreamId: "beta-v1", label: "Embedding", availability: "disabled" as const },
    ];
    const snapshot = models.map((model) => model.modelRef);

    expect(filterProviderModels(models, "  vision ", "all").map((model) => model.modelRef)).toEqual([
      "relay_a/zeta",
    ]);
    expect(filterProviderModels(models, "upstream-z", "all").map((model) => model.modelRef)).toEqual([
      "relay_a/zeta",
    ]);
    expect(filterProviderModels(models, "RELAY_A/ALPHA", "all").map((model) => model.modelRef)).toEqual([
      "relay_a/alpha",
    ]);
    expect(filterProviderModels(models, "", "all").map((model) => model.modelRef)).toEqual(snapshot);
    expect(models.map((model) => model.modelRef)).toEqual(snapshot);
  });

  it("defaults model filter to pinned work list when pins exist", () => {
    expect(defaultProviderModelFilter([
      { ...catalogModel("a/p"), availability: "pinned" },
      { ...catalogModel("a/o"), availability: "observed" },
    ])).toBe("pinned");
    expect(defaultProviderModelFilter([
      { ...catalogModel("a/o"), availability: "observed" },
    ])).toBe("discovered");
    expect(defaultProviderModelFilter([])).toBe("all");
  });

  it("sorts reachable providers before failed ones", () => {
    const base = {
      label: "x",
      serviceClass: "relay",
      vendor: "multi_model",
      driver: "openai",
      runtimeFramework: "",
      artifactPath: "",
      baseUrl: "https://relay.example/v1",
      credentialState: "configured" as const,
      defaultProtocol: "responses",
      lastAttemptAt: "",
      lastSuccessAt: "",
      refreshDue: false,
      models: [] as ConfigCatalogModel[],
    };
    const rows = sortProviderRegistryRows([
      { ...base, providerId: "fail", status: "auth_failed", pinnedCount: 0 },
      { ...base, providerId: "ok", status: "reachable", pinnedCount: 2 },
      { ...base, providerId: "idle", status: "not_discovered", pinnedCount: 0 },
    ]);
    expect(rows.map((row) => row.providerId)).toEqual(["ok", "idle", "fail"]);
  });

  it("builds a setup checklist with pin as the critical next step", () => {
    const checklist = buildProviderSetupChecklist({
      providerId: "dash",
      label: "Dash",
      serviceClass: "official_api",
      vendor: "aliyun",
      driver: "openai",
      runtimeFramework: "",
      artifactPath: "",
      baseUrl: "https://example",
      credentialState: "configured",
      defaultProtocol: "responses",
      pinnedCount: 0,
      status: "reachable",
      lastAttemptAt: "",
      lastSuccessAt: "",
      refreshDue: false,
      models: [{ ...catalogModel("dash/qwen"), availability: "observed" }],
    }, CONFIG_COPY.zh);
    expect(checklist.find((item) => item.id === "credential")?.done).toBe(true);
    expect(checklist.find((item) => item.id === "connection")?.done).toBe(true);
    expect(checklist.find((item) => item.id === "pin")?.done).toBe(false);
  });

  it("groups Provider models into pinned, discovered, and unavailable summaries", () => {
    const models = [
      { ...catalogModel("relay_a/pinned"), availability: "pinned" as const },
      { ...catalogModel("relay_a/missing"), availability: "missing_remote" as const },
      { ...catalogModel("relay_a/observed"), availability: "observed" as const },
      { ...catalogModel("relay_a/capability"), availability: "capability_unknown" as const },
      { ...catalogModel("relay_a/protocol"), availability: "protocol_unknown" as const },
      { ...catalogModel("relay_a/unknown"), availability: "unknown" as const },
      { ...catalogModel("relay_a/disabled"), availability: "disabled" as const },
    ];

    expect(filterProviderModels(models, "", "pinned").map((model) => model.modelKey)).toEqual([
      "pinned",
      "missing",
    ]);
    expect(filterProviderModels(models, "", "discovered").map((model) => model.modelKey)).toEqual([
      "observed",
      "capability",
      "protocol",
      "unknown",
    ]);
    expect(filterProviderModels(models, "", "unavailable").map((model) => model.modelKey)).toEqual([
      "disabled",
    ]);
    expect(summarizeProviderModels(models)).toEqual({
      total: 7,
      pinned: 2,
      discovered: 4,
      unavailable: 1,
    });
  });

  it("derives model actions without presenting inapplicable danger controls", () => {
    const [provider] = deriveProviderRegistryRows(providers, catalog);
    const pinned = catalogModel("relay_a/pinned");

    expect(deriveProviderModelActionState(provider, pinned, 0, false, CONFIG_COPY.zh)).toEqual({
      kind: "unpin",
      label: "取消固定",
      disabled: false,
      reason: "",
    });
    expect(deriveProviderModelActionState(provider, pinned, 0, true, CONFIG_COPY.zh)).toEqual({
      kind: "unpin",
      label: "取消固定",
      disabled: true,
      reason: "当前配置操作不可用",
    });
    expect(deriveProviderModelActionState(provider, pinned, 3, false, CONFIG_COPY.zh)).toEqual({
      kind: "in_use",
      label: "使用中",
      referenceCount: 3,
    });
    expect(deriveProviderModelActionState(
      provider,
      { ...pinned, availability: "observed" },
      0,
      false,
      CONFIG_COPY.zh,
    )).toEqual({
      kind: "pin",
      label: "固定到配置",
      disabled: false,
      reason: "固定后写入模型库，保存配置即可在 Agent 中选用",
    });
    expect(deriveProviderModelActionState(
      provider,
      { ...pinned, availability: "unknown" },
      0,
      false,
      CONFIG_COPY.zh,
    )).toEqual({
      kind: "pin",
      label: "固定到配置",
      disabled: false,
      reason: "固定后写入模型库，保存配置即可在 Agent 中选用",
    });
    expect(deriveProviderModelActionState(
      provider,
      { ...pinned, availability: "disabled" },
      0,
      false,
      CONFIG_COPY.zh,
    )).toEqual({ kind: "unavailable", label: "不可用" });
  });

  it("allows real call tests only after a model is pinned", () => {
    expect(canTestProviderModel(catalogModel("relay_a/pinned"))).toBe(true);
    expect(canTestProviderModel({ ...catalogModel("relay_a/missing"), availability: "missing_remote" })).toBe(true);
    expect(canTestProviderModel({ ...catalogModel("relay_a/observed"), availability: "observed" })).toBe(false);
  });

  it("keeps asset-home list to credential-ready providers only", () => {
    expect(isReadyProviderAsset({ credentialState: "configured" })).toBe(true);
    expect(isReadyProviderAsset({ credentialState: "not_required" })).toBe(true);
    expect(isReadyProviderAsset({ credentialState: "missing" })).toBe(false);
    const rows = deriveProviderRegistryRows(providers, catalog);
    const ready = filterReadyProviderAssets(rows);
    expect(ready.every((row) => row.credentialState === "configured" || row.credentialState === "not_required")).toBe(true);
    expect(ready.some((row) => row.providerId === "relay_a")).toBe(true);
    expect(ready.some((row) => row.providerId === "relay_b")).toBe(false);
  });

  it("partitions ready assets so auth/discovery failures stay out of the primary list", () => {
    expect(isHealthyProviderAsset({ credentialState: "configured", status: "reachable" })).toBe(true);
    expect(isHealthyProviderAsset({ credentialState: "configured", status: "stale" })).toBe(true);
    expect(isHealthyProviderAsset({ credentialState: "configured", status: "auth_failed" })).toBe(false);
    expect(isHealthyProviderAsset({ credentialState: "configured", status: "discovery_failed" })).toBe(false);
    expect(isHealthyProviderAsset({ credentialState: "missing", status: "reachable" })).toBe(false);
    const { healthy, abnormal } = partitionReadyProviderAssets([
      { credentialState: "configured", status: "reachable" },
      { credentialState: "configured", status: "auth_failed" },
      { credentialState: "configured", status: "discovery_failed" },
      { credentialState: "missing", status: "reachable" },
    ]);
    expect(healthy).toHaveLength(1);
    expect(abnormal).toHaveLength(2);
  });

  it("derives the list dot from availability only, never from catalog freshness", () => {
    // Stale catalog is a freshness signal, not an availability failure → green dot.
    expect(deriveProviderDotClass({ credentialState: "configured", status: "stale", enabled: true })).toBe("ok");
    expect(deriveProviderDotClass({ credentialState: "configured", status: "reachable", enabled: true })).toBe("ok");
    expect(deriveProviderDotClass({ credentialState: "not_required", status: "configured", enabled: true })).toBe("ok");
    expect(deriveProviderDotClass({ credentialState: "configured", status: "auth_failed", enabled: true })).toBe("warn");
    expect(deriveProviderDotClass({ credentialState: "configured", status: "not_discovered", enabled: true })).toBe("warn");
    expect(deriveProviderDotClass({ credentialState: "missing", status: "reachable", enabled: true })).toBe("warn");
    expect(ABNORMAL_PROVIDER_STATUSES.has("auth_failed")).toBe(true);
  });

  it("uses current pinned-model evidence only to clear an unchecked catalog's warning", () => {
    const [row] = deriveProviderRegistryRows(providers, {
      ...catalog,
      providers: {
        ...catalog.providers,
        relay_a: {
          ...catalog.providers.relay_a,
          status: "not_discovered",
          hasVerifiedPinnedModel: true,
        },
      },
    });

    expect(row.status).toBe("not_discovered");
    expect(deriveProviderDotClass(row)).toBe("ok");
    expect(deriveProviderDotClass({ ...row, hasVerifiedPinnedModel: false })).toBe("warn");
    expect(deriveProviderDotClass({ ...row, credentialState: "missing" })).toBe("warn");
    expect(deriveProviderDotClass({ ...row, enabled: false })).toBe("off");
    for (const status of ["auth_failed", "discovery_failed", "protocol_mismatch", "blocked"]) {
      expect(deriveProviderDotClass({ ...row, status })).toBe("warn");
    }
  });

  it("derives the off dot from the Wave 2 enable switch, winning over health", () => {
    // Disabled-but-healthy still reads off: gray means "stopped", never "broken".
    expect(deriveProviderDotClass({ credentialState: "configured", status: "reachable", enabled: false })).toBe("off");
    // Disabled beats abnormal too — the operator turned it off, diagnostics stay in detail.
    expect(deriveProviderDotClass({ credentialState: "configured", status: "auth_failed", enabled: false })).toBe("off");
    // Legacy rows without the key stay on the health path.
    expect(deriveProviderDotClass({ credentialState: "configured", status: "reachable", enabled: undefined as unknown as boolean })).toBe("ok");
  });

  it("derives the model row dot from availability only (P1 scan rows)", () => {
    expect(deriveModelDotClass({ availability: "pinned" })).toBe("ok");
    expect(deriveModelDotClass({ availability: "missing_remote" })).toBe("warn");
    expect(deriveModelDotClass({ availability: "disabled" })).toBe("off");
    // Discovered-but-not-added reads idle, never warn: it is not a failure.
    expect(deriveModelDotClass({ availability: "observed" })).toBe("idle");
    expect(deriveModelDotClass({ availability: "capability_unknown" })).toBe("idle");
    expect(deriveModelDotClass({ availability: "unknown" })).toBe("idle");
  });

  it("keeps the in-use badge truthful for disabled providers with live references", () => {
    const disabledInUse = {
      providerId: "relay_off",
      label: "Off Relay",
      credentialState: "configured" as const,
      status: "reachable",
      enabled: false,
      pinnedCount: 1,
      models: [catalogModel("relay_a/luna")],
    };
    const [row] = deriveProviderListRows([disabledInUse], { "relay_a/luna": 2 });
    // Badge stays (inUse true), and in-use still sorts first per the rank chain.
    expect(row.inUse).toBe(true);
    expect(row.rank).toBe(0);
    expect(row.enabled).toBe(false);
  });

  it("builds P0 list rows with in-use first and compact availability fields", () => {
    const base = {
      label: "x",
      serviceClass: "relay",
      vendor: "multi_model",
      driver: "openai",
      runtimeFramework: "",
      artifactPath: "",
      baseUrl: "https://relay.example/v1",
      credentialState: "configured" as const,
      defaultProtocol: "responses",
      lastAttemptAt: "",
      lastSuccessAt: "",
      refreshDue: false,
    };
    const rows = [
      { ...base, providerId: "relay_warn", label: "Warn Relay", status: "auth_failed", pinnedCount: 0, models: [] as ConfigCatalogModel[] },
      { ...base, providerId: "relay_ok", label: "OK Relay", status: "reachable", pinnedCount: 0, models: [] as ConfigCatalogModel[] },
      { ...base, providerId: "relay_busy", label: "Busy Relay", status: "reachable", pinnedCount: 1, models: [catalogModel("relay_a/luna")] },
    ];
    const listRows = deriveProviderListRows(rows, { "relay_a/luna": 1 });

    expect(listRows.map((row) => row.providerId)).toEqual(["relay_busy", "relay_ok", "relay_warn"]);
    expect(listRows[0]).toMatchObject({
      name: "Busy Relay",
      dotClass: "ok",
      inUse: true,
      rank: 0,
      modelsCount: 1,
      keyState: "configured",
    });
    expect(listRows[1]).toMatchObject({ dotClass: "ok", inUse: false, rank: 1 });
    expect(listRows[2]).toMatchObject({ dotClass: "warn", inUse: false, rank: 2 });
  });

  it("sinks disabled providers to the bottom of the P0 list (off rank 3)", () => {
    const base = {
      label: "x",
      serviceClass: "relay",
      vendor: "multi_model",
      driver: "openai",
      runtimeFramework: "",
      artifactPath: "",
      baseUrl: "https://relay.example/v1",
      credentialState: "configured" as const,
      defaultProtocol: "responses",
      lastAttemptAt: "",
      lastSuccessAt: "",
      refreshDue: false,
    };
    const rows = [
      { ...base, providerId: "relay_off", label: "Off Relay", status: "reachable", enabled: false, pinnedCount: 0, models: [] as ConfigCatalogModel[] },
      { ...base, providerId: "relay_warn", label: "Warn Relay", status: "auth_failed", enabled: true, pinnedCount: 0, models: [] as ConfigCatalogModel[] },
      { ...base, providerId: "relay_ok", label: "OK Relay", status: "reachable", enabled: true, pinnedCount: 0, models: [] as ConfigCatalogModel[] },
    ];
    const listRows = deriveProviderListRows(rows);
    expect(listRows.map((row) => row.providerId)).toEqual(["relay_ok", "relay_warn", "relay_off"]);
    expect(listRows[2]).toMatchObject({ dotClass: "off", inUse: false, rank: 3, enabled: false });
  });

  it("keeps list rows dot-pure when references live on other providers", () => {
    const base = {
      label: "Solo Relay",
      serviceClass: "relay",
      vendor: "multi_model",
      driver: "openai",
      runtimeFramework: "",
      artifactPath: "",
      baseUrl: "https://relay.example/v1",
      credentialState: "configured" as const,
      defaultProtocol: "responses",
      lastAttemptAt: "",
      lastSuccessAt: "",
      refreshDue: false,
      status: "reachable",
      pinnedCount: 1,
      models: [catalogModel("relay_a/luna")],
    };
    const [row] = deriveProviderListRows([base], { "relay_other/gpt": 3 });
    expect(row.inUse).toBe(false);
    expect(row.rank).toBe(1);
    expect(deriveProviderListRows([base])[0].inUse).toBe(false);
  });

  it("upgrades catalog observed rows to pinned when draft already pins them", () => {
    const projected = projectProviderModelsForUi(
      "relay_a",
      [
        {
          modelKey: "gpt-5.5",
          modelRef: "relay_a/gpt-5.5",
          upstreamId: "gpt-5.5",
          label: "GPT 5.5",
          availability: "observed",
          status: "observed",
          capabilities: {},
        },
      ],
      {
        models: {
          "gpt-5.5": {
            upstream_id: "gpt-5.5",
            label: "GPT 5.5",
            enabled: true,
            wire_protocol: "responses",
            defaults: { reasoning_effort_adapter: "reasoning_object" },
          },
        },
      },
    );
    expect(projected).toHaveLength(1);
    expect(projected[0].availability).toBe("pinned");
    // Wave 3 governance path B: pinned rows carry the raw draft entry so the
    // whitelist editor can read values and protocol-layer facts.
    expect(projected[0].draftEntry).toEqual({
      upstream_id: "gpt-5.5",
      label: "GPT 5.5",
      enabled: true,
      wire_protocol: "responses",
      defaults: { reasoning_effort_adapter: "reasoning_object" },
    });
  });

  it("accepts the redacted provider mutation allowlist without inventing identity", () => {
    const projectedProviders: ConfigProviderOption[] = [
      {
        provider_id: "relay_a",
        label: "Relay A",
        service_class: "relay",
        vendor: "multi_model",
        driver: "openai",
        credential_state: "configured",
        default_protocol: "responses",
        pinned_count: 1,
      },
    ];

    const [row] = deriveProviderRegistryRows(projectedProviders, catalog);

    expect(row.providerId).toBe("relay_a");
    expect(row.baseUrl).toBe("");
    expect(row.runtimeFramework).toBe("");
    expect(row.artifactPath).toBe("");
  });

  it("advances the wizard only after the current step contract is satisfied", () => {
    let state = initialProviderWizardState();
    expect(canAdvanceProviderWizard(state)).toBe(false);

    state = providerWizardReducer(state, {
      type: "choose_template",
      templateId: "relay_openai",
      serviceClass: "relay",
    });
    expect(canAdvanceProviderWizard(state)).toBe(true);

    state = providerWizardReducer(state, { type: "next" });
    expect(state.step).toBe("connection");
    expect(canAdvanceProviderWizard(state)).toBe(false);

    state = providerWizardReducer(state, {
      type: "set_connection",
      providerId: "relay_a",
      label: "Relay A",
      baseUrl: "https://relay.example/v1",
      credentialRef: "env:RELAY_A_KEY",
    });
    expect(canAdvanceProviderWizard(state)).toBe(false);
    state = providerWizardReducer(state, {
      type: "set_protocol",
      driver: "openai",
      defaultProtocol: "responses",
      allowedProtocols: ["responses"],
    });
    expect(canAdvanceProviderWizard(state)).toBe(true);
  });

  it("preserves template route fields when the backend first suggests providerId", () => {
    const discovered = catalogModel("relay_a/gpt-a");
    const connection = {
      ...initialProviderWizardState(),
      step: "connection" as const,
      templateId: "relay_openai",
      serviceClass: "relay",
      providerId: "",
      label: "Relay A",
      baseUrl: "https://relay.example/v1",
      authKind: "api_key" as const,
      credentialRef: "env:RELAY_KEY",
      driver: "openai",
      defaultProtocol: "responses",
      allowedProtocols: ["responses"],
      runtimeFramework: "vllm",
      artifactPath: "models/a",
      discoveredModels: [discovered],
      pinnedModelRefs: [discovered.modelRef],
    };

    const suggested = providerWizardReducer(connection, {
      type: "set_connection",
      providerId: "relay_a",
      label: connection.label,
      baseUrl: connection.baseUrl,
      authKind: connection.authKind,
      credentialRef: connection.credentialRef,
    });

    expect(suggested).toMatchObject({
      providerId: "relay_a",
      driver: "openai",
      defaultProtocol: "responses",
      allowedProtocols: ["responses"],
      runtimeFramework: "vllm",
      artifactPath: "models/a",
      discoveredModels: [],
      pinnedModelRefs: [],
    });
  });

  it("validates auth kind against backend credential requirements", () => {
    const base = {
      ...initialProviderWizardState(),
      step: "connection" as const,
      templateId: "custom",
      serviceClass: "self_hosted",
      providerId: "custom_a",
      label: "Custom A",
      baseUrl: "https://custom.example/v1",
      driver: "openai",
      defaultProtocol: "responses",
      allowedProtocols: ["responses"],
    };

    expect(canAdvanceProviderWizard({ ...base, authKind: "none", credentialRef: "none" })).toBe(true);
    expect(canAdvanceProviderWizard({ ...base, authKind: "none", credentialRef: "env:WRONG" })).toBe(false);
    expect(canAdvanceProviderWizard({ ...base, authKind: "api_key", credentialRef: "none" })).toBe(false);
    expect(canAdvanceProviderWizard({ ...base, authKind: "oauth", credentialRef: "env:OAUTH_TOKEN" })).toBe(true);
  });

  it("keeps reducer output immutable and ignores raw credential values", () => {
    const initial = initialProviderWizardState();
    const template = providerWizardReducer(initial, {
      type: "choose_template",
      templateId: "relay_openai",
      serviceClass: "relay",
    });
    const connection = providerWizardReducer(template, { type: "next" });
    const state = providerWizardReducer(connection, {
      type: "set_connection",
      providerId: "stable_provider",
      label: "Label Can Change",
      baseUrl: "https://relay.example/v1",
      credentialRef: "env:RELAY_KEY",
      credentialValue: "must-not-survive",
    } as never);

    expect(state).not.toBe(initial);
    expect(initial.providerId).toBe("");
    expect(state.providerId).toBe("stable_provider");
    expect(JSON.stringify(state)).not.toContain("must-not-survive");
  });

  it("connects an existing local service without requiring a model file or deployment framework", () => {
    let state = providerWizardReducer(initialProviderWizardState(), {
      type: "choose_template",
      templateId: "local_vllm",
      serviceClass: "local_runtime",
    });
    state = providerWizardReducer(state, { type: "next" });
    state = providerWizardReducer(state, {
      type: "set_connection",
      providerId: "local_a",
      label: "Local A",
      baseUrl: "http://127.0.0.1:8001/v1",
      authKind: "none",
      credentialRef: "none",
    });
    expect(canAdvanceProviderWizard(state)).toBe(false);

    state = providerWizardReducer(state, {
      type: "set_protocol",
      driver: "openai",
      defaultProtocol: "responses",
      allowedProtocols: ["responses"],
    });
    expect(canAdvanceProviderWizard(state)).toBe(true);

    state = providerWizardReducer(state, {
      type: "set_deployment",
      runtimeFramework: "vllm",
      artifactPath: "models/local-a",
    });
    expect(canAdvanceProviderWizard(state)).toBe(true);
  });

  it("pins only canonical model refs returned by backend discovery", () => {
    const discovered = catalogModel("relay_a/gpt-a");
    const otherProvider = catalogModel("relay_b/gpt-a");
    const malformed = catalogModel("relay_a/gpt/a");
    let state = {
      ...initialProviderWizardState(),
      step: "discovery" as const,
      providerId: "relay_a",
    };
    state = providerWizardReducer(state, {
      type: "set_discovery",
      models: [otherProvider, malformed, discovered],
    });
    expect(state.discoveredModels.map((model) => model.modelRef)).toEqual(["relay_a/gpt-a"]);
    expect(canAdvanceProviderWizard(state)).toBe(true);

    state = providerWizardReducer(state, { type: "next" });
    expect(state.step).toBe("pin");
    state = providerWizardReducer(state, { type: "toggle_pin", modelRef: "label-derived/gpt-a" });
    expect(state.pinnedModelRefs).toEqual([]);

    state = providerWizardReducer(state, { type: "toggle_pin", modelRef: "relay_a/gpt-a" });
    expect(state.pinnedModelRefs).toEqual(["relay_a/gpt-a"]);
    expect(canAdvanceProviderWizard(state)).toBe(true);

    const stalePins = { ...state, pinnedModelRefs: ["relay_b/gpt-a"] };
    expect(canAdvanceProviderWizard(stalePins)).toBe(false);

    state = providerWizardReducer(state, { type: "back" });
    state = providerWizardReducer(state, {
      type: "set_discovery",
      models: [catalogModel("relay_a/gpt-b")],
    });
    expect(state.pinnedModelRefs).toEqual([]);
  });

  it("keeps only unfinished pins after partial success and filters them on retry", () => {
    const models = ["a", "b", "c"].map((key) => ({
      ...catalogModel(`relay_a/${key}`),
      modelKey: key,
      upstreamId: key,
    }));
    let state = {
      ...initialProviderWizardState(),
      step: "pin" as const,
      providerId: "relay_a",
      discoveredModels: models,
      pinnedModelRefs: models.map((model) => model.modelRef),
    };

    state = providerWizardReducer(state, { type: "pin_succeeded", modelRef: "relay_a/a" });
    state = providerWizardReducer(state, { type: "pin_succeeded", modelRef: "relay_a/b" });
    expect(state.pinnedModelRefs).toEqual(["relay_a/c"]);
    expect(state.discoveredModels.map((model) => model.modelRef)).toEqual(["relay_a/c"]);

    const retry = filterAlreadyPinnedModels(models, new Set(["relay_a/a", "relay_a/b"]));
    expect(retry.map((model) => model.modelRef)).toEqual(["relay_a/c"]);
  });

  it("locks every saved connection field after Provider creation", () => {
    expect(isProviderWizardConnectionLocked(false, false)).toBe(false);
    expect(isProviderWizardConnectionLocked(true, false)).toBe(true);
    expect(isProviderWizardConnectionLocked(false, true)).toBe(true);

    const actions: Parameters<typeof providerWizardReducer>[1][] = [];
    const action = {
      type: "set_connection" as const,
      providerId: "relay_a",
      label: "Ignored",
      baseUrl: "https://ignored.example/v1",
      credentialRef: "none",
    };
    expect(dispatchProviderWizardConnectionAction(true, action, (next) => actions.push(next))).toBe(false);
    expect(actions).toEqual([]);
    expect(dispatchProviderWizardConnectionAction(false, action, (next) => actions.push(next))).toBe(true);
    expect(actions).toEqual([action]);
  });

  it("rejects actions outside their owning wizard step", () => {
    const initial = initialProviderWizardState();
    expect(providerWizardReducer(initial, {
      type: "set_connection",
      providerId: "illegal",
      label: "Illegal",
      baseUrl: "https://illegal.example/v1",
      credentialRef: "none",
    })).toBe(initial);

    const template = providerWizardReducer(initial, {
      type: "choose_template",
      templateId: "relay_openai",
      serviceClass: "relay",
    });
    const connection = providerWizardReducer(template, { type: "next" });
    expect(providerWizardReducer(connection, {
      type: "choose_template",
      templateId: "other",
      serviceClass: "official_api",
    })).toBe(connection);
    expect(providerWizardReducer(connection, {
      type: "set_discovery",
      models: [catalogModel("relay_a/gpt-a")],
    })).toBe(connection);

    const discovery = { ...connection, step: "discovery" as const, providerId: "relay_a" };
    expect(providerWizardReducer(discovery, { type: "toggle_pin", modelRef: "relay_a/gpt-a" })).toBe(discovery);
  });

  it("clears downstream state when template, connection, protocol, deployment, or discovery changes", () => {
    const discovered = catalogModel("relay_a/gpt-a");
    const dirty = {
      ...initialProviderWizardState(),
      step: "connection" as const,
      templateId: "relay_openai",
      serviceClass: "relay",
      providerId: "relay_a",
      label: "Relay A",
      baseUrl: "https://relay.example/v1",
      credentialRef: "env:RELAY_KEY",
      driver: "openai",
      defaultProtocol: "responses",
      allowedProtocols: ["responses"],
      runtimeFramework: "vllm",
      artifactPath: "models/a",
      discoveredModels: [discovered],
      pinnedModelRefs: [discovered.modelRef],
    };

    const providerChanged = providerWizardReducer(dirty, {
      type: "set_connection",
      providerId: "relay_b",
      label: "Relay B",
      baseUrl: "https://relay-b.example/v1",
      credentialRef: "env:RELAY_B_KEY",
    });
    expect(providerChanged).toMatchObject({
      driver: "",
      defaultProtocol: "",
      allowedProtocols: [],
      runtimeFramework: "",
      artifactPath: "",
      discoveredModels: [],
      pinnedModelRefs: [],
    });

    const protocolChanged = providerWizardReducer(dirty, {
      type: "set_protocol",
      driver: "openai",
      defaultProtocol: "chat_completions",
      allowedProtocols: ["chat_completions"],
    });
    expect(protocolChanged.discoveredModels).toEqual([]);
    expect(protocolChanged.pinnedModelRefs).toEqual([]);

    const deploymentChanged = providerWizardReducer(dirty, {
      type: "set_deployment",
      runtimeFramework: "ollama",
      artifactPath: "models/b",
    });
    expect(deploymentChanged.discoveredModels).toEqual([]);
    expect(deploymentChanged.pinnedModelRefs).toEqual([]);

    const templateDirty = { ...dirty, step: "template" as const };
    const templateChanged = providerWizardReducer(templateDirty, {
      type: "choose_template",
      templateId: "official_openai",
      serviceClass: "official_api",
    });
    expect(templateChanged).toMatchObject({
      providerId: "",
      driver: "",
      discoveredModels: [],
      pinnedModelRefs: [],
    });
  });

  it.each(["relay", "official_api", "self_hosted"])(
    "requires a complete connection and allowed default protocol for %s",
    (serviceClass) => {
      let state = {
        ...initialProviderWizardState(),
        step: "connection" as const,
        templateId: `${serviceClass}_template`,
        serviceClass,
      };
      state = providerWizardReducer(state, {
        type: "set_connection",
        providerId: `${serviceClass}_provider`,
        label: "Provider",
        baseUrl: "https://provider.example/v1",
        credentialRef: "",
      });
      state = providerWizardReducer(state, {
        type: "set_protocol",
        driver: "openai",
        defaultProtocol: "responses",
        allowedProtocols: ["responses"],
      });
      expect(canAdvanceProviderWizard(state)).toBe(false);

      state = providerWizardReducer(state, {
        type: "set_connection",
        providerId: `${serviceClass}_provider`,
        label: "Provider",
        baseUrl: "https://provider.example/v1",
        authKind: "none",
        credentialRef: "none",
      });
      state = providerWizardReducer(state, {
        type: "set_protocol",
        driver: "openai",
        defaultProtocol: "responses",
        allowedProtocols: ["chat_completions"],
      });
      expect(canAdvanceProviderWizard(state)).toBe(false);

      state = providerWizardReducer(state, {
        type: "set_protocol",
        driver: "openai",
        defaultProtocol: "responses",
        allowedProtocols: ["responses", "chat_completions"],
      });
      expect(canAdvanceProviderWizard(state)).toBe(true);
    },
  );
});


describe("provider route selection", () => {
  it("maps one route onto a matching driver and keeps already allowed wires", () => {
    expect(canonicalProviderRoute("openai-responses")).toBe("responses");
    expect(driverForProviderRoute("responses")).toBe("openai");
    expect(driverForProviderRoute("anthropic_messages")).toBe("anthropic");
    expect(driverForProviderRoute("gemini_generate_content")).toBe("gemini");
    expect(providerRouteSelection("responses", ["chat_completions"], "union")).toEqual({
      driver: "openai",
      defaultProtocol: "responses",
      allowedProtocols: ["chat_completions", "responses"],
    });
    expect(providerRouteSelection("anthropic_messages", ["chat_completions"], "replace")).toEqual({
      driver: "anthropic",
      defaultProtocol: "anthropic_messages",
      allowedProtocols: ["anthropic_messages"],
    });
    expect(providerRouteSelection("custom_wire", ["responses"])).toBeNull();
    expect(driverForProviderRoute("openai")).toBe("");
  });
});

describe("provider enabled projection recovery", () => {
  it("prefers the retained public config over a stale option after an immediate save", () => {
    const options = [{ provider_id: "relay", label: "Relay", enabled: true, pinned_count: 0 }] as never;
    const catalog = { providers: {} } as never;
    expect(deriveProviderRegistryRows(options, catalog, { llm: { providers: { relay: { enabled: false } } } })[0].enabled).toBe(false);
    expect(deriveProviderRegistryRows(options, catalog)[0].enabled).toBe(true);
  });
});
