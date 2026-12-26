import { AlertTriangle, ArrowLeft, ChevronRight, CircleHelp, Database, Image as ImageIcon, Plus, RefreshCw, Save, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { WORKBENCH_LAYOUT_IDS } from "../components/layout/workbenchLayoutIds";
import { applyProviderMerge, previewProviderMerge, rollbackProviderMerge } from "../api/config";
import { useConfigApi } from "./config/configTransport";
import {
  VActionGroup,
  VButton,
  VCheckbox,
  VDialog,
  VEntityList,
  VInput,
  VListDetailPage,
  VTabs,
  VPanelHeader,
  VSection,
  VSettingsGroupCard,
  VSettingsRow,
  VSplitWorkspace,
  VStateSurface,
  VStatusChip,
  VStringSelect,
  VSurface,
  VSwitch,
  VTooltip,
  type VStatusTone,
} from "../components/vui";
import type {
  ConfigCapabilityObservation,
  ConfigCatalogModel,
  ConfigProviderMergePreview,
  ConfigProviderMergeResult,
} from "../api/types";
import { CONFIG_COPY, type ConfigCopy, formatConfigCopy, resolvedRouteText } from "./config/configCopy";
import { type ModelFieldEdits } from "./config/modelEditableFields";
import { ConfigModelEntryEditor as ModelEntryEditor } from "./config/ConfigModelEntryEditor";
import type { ModelEditorDrafts } from "./config/modelEditorDrafts";
import { MODEL_SETTINGS_COPY } from "./config/modelSettingsCopy";
import { useWholeRowViewport } from "./config/useWholeRowViewport";
import {
  buildProviderSetupChecklist,
  canonicalProviderRoute,
  canTestProviderModel,
  defaultProviderModelFilter,
  deriveModelDotClass,
  deriveProviderDotClass,
  deriveProviderListRows,
  deriveProviderMergeCandidate,
  deriveProviderModelActionState,
  filterProviderModels,
  pinnableProviderModels,
  sortProviderRegistryRows,
  summarizeProviderModels,
  type ModelDotClass,
  type ProviderDotClass,
  type ProviderListRow,
  type ProviderModelFilter,
  type ProviderRegistryRow,
} from "./configProviderLogic";
import styles from "./ConfigProviderRegistryPanel.styles";
import { ChatGPTSubscriptionPanel, type AddSubscriptionModels } from "./config/ChatGPTSubscriptionPanel";

export type ConfigProviderRegistryTab = "connection" | "models" | "protocols" | "diagnostics";

export type ProviderActionKind = "discover" | "credential" | "route" | "pin" | "model" | "enabled";

export type ProviderActionFeedback = {
  kind: ProviderActionKind;
  providerId: string;
  phase: "busy" | "success" | "error";
  message: string;
} | null;

export type ConfigProviderRegistryPanelProps = {
  modelConnectionOnly?: boolean;
  language?: "zh" | "en";
  onAddSubscriptionModels?: AddSubscriptionModels;
  subscriptionSetupBlockedReason?: string;
  /** Show the flat service home; the complete workspace opens from Manage. */
  compactHome?: boolean;
  /** Bilingual copy table (wave 4): every user-facing string comes from here. */
  copy: ConfigCopy;
  rows: ProviderRegistryRow[];
  selectedProviderId: string;
  selectedTab: ConfigProviderRegistryTab;
  disabled: boolean;
  activeCredentialProviderId: string;
  credentialValue: string;
  activeRouteProviderId: string;
  /** Optional controlled context-window text so the route can protect in-progress edits. */
  contextWindowDraft?: string;
  onContextWindowDraftChange?: (providerId: string, value: string) => void;
  imageCapabilityBusy: boolean;
  actionFeedback: ProviderActionFeedback;
  liveReferenceCountByModelRef: Record<string, number>;
  /** Draft has pending external save (pin / key / window / etc.). */
  hasPendingApply?: boolean;
  canSaveConfig?: boolean;
  saveBusy?: boolean;
  onSaveExternal?: () => void;
  onSelectProvider: (providerId: string) => void;
  onSelectTab: (tab: ConfigProviderRegistryTab) => void;
  onDiscover: (providerId: string) => void;
  onEditCredential: (providerId: string) => void;
  onCredentialValueChange: (value: string) => void;
  onCancelCredential: () => void;
  onSaveCredential: (providerId: string) => void;
  onSaveContextWindow: (providerId: string, contextWindow: number | null) => void;
  onEditRoute: (providerId: string) => void;
  routeEditor?: ReactNode;
  onCancelRoute?: () => void;
  onPin: (providerId: string, models: ConfigCatalogModel[]) => void;
  onUnpin: (modelRef: string) => void;
  onTestModel: (modelRef: string) => void;
  onProbeImageInput: (modelRef: string) => void;
  onDeleteProvider: (providerId: string) => void;
  onAddConnection?: () => void;
  /**
   * Wave 2 row-level enable switch. The owning shell persists this provider
   * immediately and updates `rows` after the save result; the list reflects
   * that accepted state. Selection-surface semantics only: no running call is cut off.
   */
  onToggleEnabled?: (providerId: string, enabled: boolean) => void;
  onToggleModelEnabled?: (modelRef: string, enabled: boolean) => void;
  /**
   * Wave 3 governance path B: whitelist-governed pinned-model entry edit.
   * `edits` only ever carries EDITABLE_MODEL_FIELDS keys; the draft action
   * applies them through applyModelEntryEdits. Draft-only: persisted by the
   *「保存到外部配置」prompt like every other provider mutation.
   */
  onUpdateModel?: (providerId: string, modelKey: string, edits: ModelFieldEdits) => void;
  modelUpdateBusy?: boolean;
  modelEditorDrafts?: ModelEditorDrafts;
  onModelEditorDraftChange?: (modelRef: string, edits: ModelFieldEdits) => void;
};

const TABS: Array<{ id: ConfigProviderRegistryTab; copyKey: "registryTabConnection" | "registryTabModels" | "registryTabProtocols" | "registryTabDiagnostics" }> = [
  { id: "connection", copyKey: "registryTabConnection" },
  { id: "models", copyKey: "registryTabModels" },
  { id: "protocols", copyKey: "registryTabProtocols" },
  { id: "diagnostics", copyKey: "registryTabDiagnostics" },
];

const MODEL_FILTERS: Array<{
  id: ProviderModelFilter;
  copyKey: "registryFilterAll" | "registryFilterPinned" | "registryFilterDiscovered";
  countKey: "total" | "pinned" | "discovered" | "unavailable";
}> = [
  { id: "all", copyKey: "registryFilterAll", countKey: "total" },
  { id: "pinned", copyKey: "registryFilterPinned", countKey: "pinned" },
  { id: "discovered", copyKey: "registryFilterDiscovered", countKey: "discovered" },
];

export type ModelTestRecoveryLabels = {
  testRecoveryAuth: string;
  testRecoveryRateLimited: string;
  testRecoveryNetwork: string;
  testRecoveryTimeout: string;
  testRecoveryUnavailable: string;
  testRecoveryNotFound: string;
  testRecoveryDefault: string;
};

export function modelTestRecoveryHint(kind: string, labels: ModelTestRecoveryLabels): string {
  if (["auth_failed", "missing_credential"].includes(kind)) return labels.testRecoveryAuth;
  if (kind === "rate_limited") return labels.testRecoveryRateLimited;
  if (kind === "network") return labels.testRecoveryNetwork;
  if (kind === "timeout") return labels.testRecoveryTimeout;
  if (["service_unavailable", "upstream_unavailable"].includes(kind)) return labels.testRecoveryUnavailable;
  if (kind === "not_found") return labels.testRecoveryNotFound;
  return labels.testRecoveryDefault;
}

type ProviderStatusLabels = {
  providerStatusReachable: string;
  providerStatusStale: string;
  providerStatusNotDiscovered: string;
  providerStatusConfigured: string;
  providerStatusAuthFailed: string;
  providerStatusDiscoveryFailed: string;
  providerStatusProtocolMismatch: string;
  providerStatusBlocked: string;
  providerStatusObserved: string;
  providerStatusPinned: string;
  providerStatusMissingRemote: string;
  providerStatusDisabled: string;
};

function providerStatusLabel(status: string, labels: ProviderStatusLabels): string {
  const labelsByStatus: Record<string, string> = {
    reachable: labels.providerStatusReachable,
    stale: labels.providerStatusStale,
    not_discovered: labels.providerStatusNotDiscovered,
    configured: labels.providerStatusConfigured,
    auth_failed: labels.providerStatusAuthFailed,
    discovery_failed: labels.providerStatusDiscoveryFailed,
    protocol_mismatch: labels.providerStatusProtocolMismatch,
    blocked: labels.providerStatusBlocked,
    observed: labels.providerStatusObserved,
    pinned: labels.providerStatusPinned,
    missing_remote: labels.providerStatusMissingRemote,
    disabled: labels.providerStatusDisabled,
  };
  return labelsByStatus[status] || status;
}

/**
 * Dot tooltip text (P0 consensus: error words live here, never as row text).
 * ok → 可用；off → 已停用；warn 且无具体异常 → 异常或未检测；其余 → 具体异常短语（如「认证失败」）。
 */
function providerDotTitle(dotClass: ProviderDotClass, status: string, copy: ConfigCopy): string {
  if (dotClass === "ok") {
    return status === "not_discovered" ? copy.providerStatusCallVerifiedCatalogUnchecked : copy.providerDotOk;
  }
  if (dotClass === "off") return copy.providerDotOff;
  const healthyStatuses = new Set(["reachable", "configured", "stale", ""]);
  if (healthyStatuses.has(status)) return copy.providerDotWarn;
  const statusText = providerStatusLabel(status, copy);
  return statusText && statusText !== status ? statusText : copy.providerDotWarn;
}

function providerDotClassName(dotClass: ProviderDotClass): string {
  if (dotClass === "ok") return `${styles.providerDot} ${styles.providerDotOk}`;
  if (dotClass === "warn") return `${styles.providerDot} ${styles.providerDotWarn}`;
  return `${styles.providerDot} ${styles.providerDotOff}`;
}

/** Sidebar list row (P0): dot + name + in-use badge; Wave 2 adds the inline enable switch. */
function ProviderListRowItem({
  row,
  selected,
  inspecting,
  disabled,
  copy,
  onSelect,
  onToggle,
}: {
  row: ProviderListRow & { status: string; dotTitle: string; showProviderId: boolean };
  selected: boolean;
  inspecting: boolean;
  disabled: boolean;
  copy: ConfigCopy;
  onSelect: () => void;
  onToggle?: (providerId: string, enabled: boolean) => void;
}) {
  return (
    <div
      className={styles.providerRow}
      data-active={selected ? "true" : "false"}
      data-inspecting={inspecting ? "true" : "false"}
      data-provider-status={row.status}
      data-provider-enabled={row.enabled ? "true" : "false"}
    >
      <VButton
        className={styles.providerButton}
        contentLayout="plain"
        variant="ghost"
        aria-pressed={selected}
        isDisabled={disabled}
        title={`${row.name}\n${row.providerId}`}
        onPress={onSelect}
      >
        <span
          className={providerDotClassName(row.dotClass)}
          data-provider-dot={row.dotClass}
          title={row.dotTitle}
        />
        <span className={styles.providerRowIdentity}>
          <span className={styles.providerLabel}>{row.name}</span>
          {row.showProviderId ? (
            <small className={styles.providerDisambiguator} title={row.providerId}>{row.providerId}</small>
          ) : null}
        </span>
        {row.inUse ? (
          <span className={styles.providerInUseBadge} data-provider-inuse="true">{copy.inUseBadge}</span>
        ) : null}
      </VButton>
      {onToggle ? (
        <VSwitch
          className={styles.providerSwitch}
          isSelected={row.enabled}
          isDisabled={disabled}
          data-provider-switch="true"
          aria-label={`${row.name}${row.showProviderId ? ` · ${row.providerId}` : ""} · ${copy.providerSwitchAriaSuffix}`}
          title={copy.providerSwitchHint}
          onChange={(next) => onToggle(row.providerId, next)}
        />
      ) : null}
    </div>
  );
}

type DiscoveryErrorLabels = {
  discoveryErrTimeout: string;
  discoveryErrNetwork: string;
  discoveryErrCredentialMissing: string;
  discoveryErrAuthFailed: string;
  discoveryErrEndpointInvalid: string;
  discoveryErrProtocolMismatch: string;
  discoveryErrInvalidResponse: string;
  discoveryErrRateLimited: string;
  discoveryErrUpstreamRejected: string;
  discoveryErrUnavailable: string;
  discoveryErrBlocked: string;
  discoveryErrOther: string;
  discoveryErrNone: string;
};

function discoveryErrorLabel(errorType: string, labels: DiscoveryErrorLabels): string {
  switch (errorType) {
    case "timeout": return labels.discoveryErrTimeout;
    case "network": return labels.discoveryErrNetwork;
    case "credential_missing": return labels.discoveryErrCredentialMissing;
    case "credential_rejected":
    case "auth_failed": return labels.discoveryErrAuthFailed;
    case "endpoint_invalid": return labels.discoveryErrEndpointInvalid;
    case "protocol_mismatch": return labels.discoveryErrProtocolMismatch;
    case "invalid_response": return labels.discoveryErrInvalidResponse;
    case "rate_limited": return labels.discoveryErrRateLimited;
    case "upstream_rejected": return labels.discoveryErrUpstreamRejected;
    case "service_unavailable":
    case "upstream_unavailable":
    case "discovery_unavailable": return labels.discoveryErrUnavailable;
    case "blocked": return labels.discoveryErrBlocked;
    case "other": return labels.discoveryErrOther;
    default: return errorType || labels.discoveryErrNone;
  }
}

function capabilityTone(observation: ConfigCapabilityObservation): VStatusTone {
  if (observation.value === "supported") return "success";
  if (observation.value === "unsupported") return "danger";
  return "warning";
}

function CapabilityList({
  model,
  copy,
  termReasoningHelp,
  termReasoningLabel,
  termHelpAriaSuffix,
}: {
  model: ConfigCatalogModel;
  copy: ConfigCopy;
  /** P1 term-help props (optional so ProtocolsTab can reuse the plain list). */
  termReasoningHelp?: string;
  termReasoningLabel?: string;
  termHelpAriaSuffix?: string;
}) {
  const capabilities = Object.entries(model.capabilities);
  const reasoningValues = model.reasoningEffortValues ?? [];
  const reasoningSource = String(model.reasoningCapabilitySource || "");
  const isPinned = model.availability === "pinned" || model.availability === "missing_remote";
  const reasoningRows: Array<{ key: string; label: string; detail: string; tone: VStatusTone }> = [];
  // Only surface reasoning contract guidance for pinned models — never spam full discovery dumps.
  if (reasoningValues.length > 0) {
    const isOperator = reasoningSource === "operator_override" || model.reasoningVerificationStatus === "declared";
    reasoningRows.push({
      key: "reasoning_effort",
      label: `${copy.reasoningDepthPrefix}${reasoningValues.join("/")}`,
      detail: isOperator
        ? formatConfigCopy(copy.reasoningDeclaredDetail, { default: model.defaultReasoningEffort || "-", adapter: model.reasoningAdapter || "none" })
        : formatConfigCopy(copy.reasoningVerifiedDetail, { adapter: model.reasoningAdapter || "none" }),
      tone: "success",
    });
  } else if (isPinned) {
    reasoningRows.push({
      key: "reasoning_effort_missing",
      label: copy.reasoningMissingLabel,
      detail: copy.reasoningMissingDetail,
      tone: "warning",
    });
  }
  if (!capabilities.length && !reasoningRows.length) {
    return <span className={styles.capabilityUnknown}>{isPinned ? copy.capabilityUnobserved : "—"}</span>;
  }
  return (
    <div className={styles.capabilityList}>
      {reasoningRows.map((row) => (
        <VTooltip key={row.key} content={row.detail} width="wide">
          <span className={styles.providerIdentity} data-capability="reasoning_effort">
            <VStatusChip tone={row.tone}>{row.label}</VStatusChip>
            {termReasoningHelp && termReasoningLabel && termHelpAriaSuffix ? (
              <TermHelp
                ariaLabel={`${termReasoningLabel}${termHelpAriaSuffix}`}
                help={termReasoningHelp}
              />
            ) : null}
          </span>
        </VTooltip>
      ))}
      {capabilities.map(([name, observation]) => (
        <VTooltip
          key={name}
          content={`${observation.source} · ${observation.confidence || "confidence unknown"} · ${observation.checked_at || copy.capabilityCheckedAtMissing}`}
          width="wide"
        >
          <span className={styles.providerIdentity}>
            <VStatusChip tone={capabilityTone(observation)}>
              {name}: {observation.value === "unknown" ? copy.capabilityValueUnknown : observation.value === "unsupported" ? copy.capabilityValueUnsupported : "supported"}
            </VStatusChip>
          </span>
        </VTooltip>
      ))}
    </div>
  );
}

/**
 * P1 term help (九产品共识: 零教学卡): a "?" icon whose hover tooltip carries a
 * ≤15-char explanation. ZCode evidence: ModelConfigHelp keeps the help control a
 * sibling of its label — never nested inside — so labels keep their click target.
 */
function TermHelp({ ariaLabel, help }: { ariaLabel: string; help: string }) {
  return (
    <VTooltip content={help} width="compact">
      <VButton
        className={styles.termHelpButton}
        variant="ghost"
        density="compact"
        contentLayout="plain"
        data-term-help="true"
        aria-label={ariaLabel}
      >
        <CircleHelp size={12} aria-hidden="true" />
      </VButton>
    </VTooltip>
  );
}

function ProviderSetupChecklist({ provider, copy }: { provider: ProviderRegistryRow; copy: ConfigCopy }) {  const items = buildProviderSetupChecklist(provider, copy);
  const next = items.find((item) => !item.done);
  return (
    <div className={styles.setupChecklist} data-provider-checklist="true" aria-label={copy.checklistAria}>
      <div className={styles.setupChecklistItems}>
        {items.map((item) => (
          <span
            key={item.id}
            className={styles.setupChecklistItem}
            data-done={item.done ? "true" : "false"}
            data-optional={item.optional ? "true" : "false"}
          >
            <VStatusChip tone={item.done ? "success" : item.optional ? "neutral" : "warning"}>
              {item.done ? copy.checklistDone : item.optional ? copy.checklistOptional : copy.checklistTodo}
            </VStatusChip>
            <small className={styles.muted}>{item.label}</small>
          </span>
        ))}
      </div>
      {next ? (
        <p className={styles.setupChecklistNext} role="status">
          {copy.checklistNextPrefix}{next.label}
          {next.id === "pin" ? copy.checklistNextPinHint : ""}
          {next.id === "credential" ? copy.checklistNextCredentialHint : ""}
          {next.id === "connection" ? copy.checklistNextConnectionHint : ""}
        </p>
      ) : (
        <p className={styles.setupChecklistNext} role="status">
          {copy.checklistAllDone}
        </p>
      )}
    </div>
  );
}

function ConnectionTab({
  provider,
  contextWindowDraft,
  credentialActive,
  credentialValue,
  disabled,
  copy,
  onContextWindowDraftChange,
  onSaveContextWindow,
  onEditCredential,
  onCredentialValueChange,
  onCancelCredential,
  onSaveCredential,
}: {
  provider: ProviderRegistryRow;
  contextWindowDraft: string;
  credentialActive: boolean;
  credentialValue: string;
  disabled: boolean;
  copy: ConfigCopy;
  onContextWindowDraftChange: (value: string) => void;
  onSaveContextWindow: () => void;
  onEditCredential: () => void;
  onCredentialValueChange: (value: string) => void;
  onCancelCredential: () => void;
  onSaveCredential: () => void;
}) {
  const needsKey = provider.credentialState !== "not_required";
  return (
    <VSettingsGroupCard>
      <VSettingsRow label={copy.apiKeyRowLabel}
        description={needsKey ? copy.apiKeySharedHint : copy.apiKeyNotRequiredHint}
        control={needsKey ? <VButton variant="secondary" isDisabled={disabled} onPress={onEditCredential}>
          {provider.credentialState === "configured" ? copy.updateApiKey : copy.enterApiKey}
        </VButton> : <span className={styles.muted}>{copy.noKeyNeeded}</span>}
        footer={needsKey && credentialActive ? (
          <div className={styles.inlineCredential}>
            <label className={styles.inlineCredentialField}>
              <span>API Key</span>
              <VInput type="password" autoComplete="new-password" value={credentialValue}
                disabled={disabled} placeholder={copy.newApiKeyPlaceholder}
                onChange={(event) => onCredentialValueChange(event.target.value)} />
            </label>
            <VActionGroup ariaLabel={copy.apiKeyActionsAria}>
              <VButton isDisabled={disabled} onPress={onCancelCredential}>{copy.cancel}</VButton>
              <VButton variant="primary" isDisabled={disabled || !credentialValue.trim()}
                onPress={onSaveCredential}>{copy.saveKey}</VButton>
            </VActionGroup>
          </div>
        ) : undefined} />
      <VSettingsRow label={(
          <span className={styles.settingsRowLabel}>
            {copy.contextLimitRowLabel}
            <TermHelp
              ariaLabel={`${copy.contextLimitRowLabel}${copy.termHelpAriaSuffix}`}
              help={copy.termContextWindowHelp}
            />
          </span>
        )}
        description={copy.contextLimitRowHint}
        control={<span className={styles.muted}>{provider.contextWindow ? `${provider.contextWindow.toLocaleString()} token` : copy.useModelDeclared}</span>}
        footer={<details>
          <summary className={styles.verificationDetails}>{copy.adjustContextDetails}</summary>
          <div className={styles.connectionCardBody}>
            <label className={styles.inlineCredentialField}>
              <span>{copy.contextWindowFieldLabel}</span>
              <VInput type="number" min={1} step={1} value={contextWindowDraft} disabled={disabled}
                placeholder={copy.contextWindowExample} onChange={(event) => onContextWindowDraftChange(event.target.value)} />
            </label>
            <VButton variant="secondary" isDisabled={disabled || (contextWindowDraft.trim() !== "" && (!Number.isFinite(Number(contextWindowDraft)) || Number(contextWindowDraft) <= 0))}
              onPress={onSaveContextWindow}>{copy.saveContextWindow}</VButton>
            <span className={styles.muted}>{provider.serviceClass || copy.notConfigured}</span>
            {provider.serviceClass === "local_runtime" ? <span className={styles.connectionAddress}>
              {copy.runtimeFrameworkPrefix}{provider.runtimeFramework || copy.unknownValue} · {copy.artifactFilePrefix}{provider.artifactPath || copy.notConfigured}
            </span> : null}
          </div>
        </details>} />
    </VSettingsGroupCard>
  );
}

export type ProviderModelsTabProps = {
  copy: ConfigCopy;
  toolbarIdentity?: ReactNode;
  toolbarActions?: ReactNode;
  provider: ProviderRegistryRow;
  disabled: boolean;
  modelQuery: string;
  modelFilter: ProviderModelFilter;
  liveReferenceCountByModelRef: Record<string, number>;
  onQueryChange: (query: string) => void;
  onFilterChange: (filter: ProviderModelFilter) => void;
  onPin: (providerId: string, models: ConfigCatalogModel[]) => void;
  onUnpin: (modelRef: string) => void;
  onTestModel: (modelRef: string) => void;
  imageCapabilityBusy?: boolean;
  pinBusy?: boolean;
  onProbeImageInput?: (modelRef: string) => void;
  reasoningFeedbackByModelRef?: Record<string, {
    phase: "busy" | "success" | "error";
    values: string[];
    message: string;
  }>;
  onProbeReasoning?: (modelRef: string) => void;
  /** Whitelist-governed pinned-model edit (wave 3 governance path B). */
  onUpdateModel?: (providerId: string, modelKey: string, edits: ModelFieldEdits) => void;
  modelUpdateBusy?: boolean;
  modelEditorDrafts?: ModelEditorDrafts;
  onModelEditorDraftChange?: (modelRef: string, edits: ModelFieldEdits) => void;
  drilldown?: boolean;
  onToggleModelEnabled?: (modelRef: string, enabled: boolean) => void;
};

/** P1 model row dot: availability-only tone; the status word lives in the title. */
function modelDotToneClass(dot: ModelDotClass): string {
  if (dot === "ok") return `${styles.modelDot} ${styles.modelDotOk}`;
  if (dot === "warn") return `${styles.modelDot} ${styles.modelDotWarn}`;
  if (dot === "off") return `${styles.modelDot} ${styles.modelDotOff}`;
  return `${styles.modelDot} ${styles.modelDotIdle}`;
}

/** Last-test render shared by the detail pane (P1: rows never carry test words). */
function ModelVerificationDetail({ model, copy }: { model: ConfigCatalogModel; copy: ConfigCopy }) {
  const verificationStatus = model.verificationStatus || "unverified";
  const errorLabel = (() => {
    const kind = String(model.verificationErrorType || "").trim();
    if (!kind) return "";
    if (kind === "timeout") return copy.verifyErrTimeout;
    if (kind === "bad_request") return copy.verifyErrBadRequest;
    if (kind === "auth_failed") return copy.verifyErrAuthFailed;
    if (kind === "rate_limited") return copy.verifyErrRateLimited;
    if (kind === "not_found") return copy.verifyErrNotFound;
    if (kind === "network") return copy.verifyErrNetwork;
    if (kind === "missing_credential") return copy.verifyErrMissingCredential;
    if (kind === "service_unavailable" || kind === "upstream_unavailable") return copy.verifyErrUnavailable;
    return kind;
  })();
  const detail = [
    model.verificationHttpStatus ? `HTTP ${model.verificationHttpStatus}` : "",
    errorLabel,
    model.verificationMessage || "",
    model.verificationCheckedAt || (verificationStatus === "unverified" ? copy.verifyUntested : ""),
  ].filter(Boolean).join(" · ");
  return (
    <div className={styles.verification}>
      <VStatusChip tone={verificationStatus === "verified" ? "success" : verificationStatus === "failed" ? "danger" : "neutral"}>
        {verificationStatus === "verified" ? copy.verifyPassed : verificationStatus === "failed" ? copy.verifyFailed : copy.verifyUntested}
      </VStatusChip>
      {verificationStatus === "failed" ? <>
        <small className={styles.verificationError}>{errorLabel || copy.verifyRequestFailed}{model.verificationHttpStatus ? ` · HTTP ${model.verificationHttpStatus}` : ""}</small>
        <small className={styles.muted}>{modelTestRecoveryHint(model.verificationErrorType || "", copy)}</small>
        <details><summary className={styles.verificationDetails}>{copy.verifyErrorDetails}</summary><p className={styles.verificationMessage}>{detail}</p></details>
      </> : model.verificationCheckedAt ? <small className={styles.muted}>{model.verificationCheckedAt}</small> : null}
    </div>
  );
}

/**
 * P1 scan row (九产品共识): dot + name + at most one in-use badge; ≤5 words, no
 * status phrases, no buttons — the whole row opens the detail pane.
 */
function ModelListRowItem({
  model,
  selected,
  liveReferenceCount,
  copy,
  onSelect,
  enabled,
  disabled,
  onToggle,
  toggleHint,
}: {
  model: ConfigCatalogModel;
  selected: boolean;
  liveReferenceCount: number;
  copy: ConfigCopy;
  onSelect: () => void;
  enabled?: boolean;
  disabled?: boolean;
  onToggle?: (enabled: boolean) => void;
  toggleHint?: string;
}) {
  const dot = deriveModelDotClass(model);
  return (
    <div
      className={styles.modelRow}
      data-model-row={model.modelRef}
      data-model-availability={model.availability}
    >
      <VButton
        className={styles.modelRowButton}
        contentLayout="plain"
        variant="ghost"
        aria-pressed={selected}
        isDisabled={false}
        title={model.modelRef}
        onPress={onSelect}
      >
        <span
          className={modelDotToneClass(dot)}
          data-model-dot={dot}
          title={providerStatusLabel(model.availability, copy)}
        />
        <span className={styles.modelRowName} title={model.label || model.modelKey}>{model.label || model.modelKey}</span>
        {liveReferenceCount > 0 ? (
          <span className={styles.modelInUseBadge} data-model-inuse="true">{copy.inUseBadge}</span>
        ) : null}
        {typeof model.draftEntry?.context_window === "number" ? <span className={styles.modelContext}>{Math.round(model.draftEntry.context_window / 1000)}K</span> : null}
        <ChevronRight size={14} aria-hidden="true" />
      </VButton>
      {onToggle ? <VSwitch aria-label={`${model.label || model.modelKey} · ${copy.modelEditFieldEnabled}`} title={toggleHint} isSelected={enabled} isDisabled={disabled} onChange={onToggle} /> : null}
    </div>
  );
}

/**
 * P1 detail pane: carries everything the old inline table squeezed into rows —
 * identity, verification, capabilities, and all actions with converged weight
 * (primary=添加一个 / secondary=测试与探测 / danger=移除).
 */
function ModelDetailBody({
  provider,
  model,
  copy,
  disabled,
  pinBusy,
  imageCapabilityBusy,
  liveReferenceCount,
  reasoningFeedback,
  modelUpdateBusy,
  onPin,
  onUnpin,
  onTestModel,
  onProbeImageInput,
  onProbeReasoning,
  onUpdateModel,
  modelEdits = {},
  onModelEditsChange,
  stageModelEdits = false,
  drilldown = false,
  onEnabledChange,
}: {
  provider: ProviderRegistryRow;
  model: ConfigCatalogModel;
  copy: ConfigCopy;
  disabled: boolean;
  pinBusy: boolean;
  imageCapabilityBusy: boolean;
  liveReferenceCount: number;
  reasoningFeedback?: {
    phase: "busy" | "success" | "error";
    values: string[];
    message: string;
  };
  modelUpdateBusy?: boolean;
  onPin: (providerId: string, models: ConfigCatalogModel[]) => void;
  onUnpin: (modelRef: string) => void;
  onTestModel: (modelRef: string) => void;
  onProbeImageInput?: (modelRef: string) => void;
  onProbeReasoning?: (modelRef: string) => void;
  onUpdateModel?: (providerId: string, modelKey: string, edits: ModelFieldEdits) => void;
  stageModelEdits?: boolean;
  drilldown?: boolean;
  onEnabledChange?: (enabled: boolean) => void;
  modelEdits?: ModelFieldEdits;
  onModelEditsChange?: (edits: ModelFieldEdits) => void;
}) {
  const hasModelEdits = Object.keys(modelEdits).length > 0;
  const action = deriveProviderModelActionState(provider, model, liveReferenceCount, disabled, copy);
  const testAvailable = canTestProviderModel(model);
  const imageCapability = model.capabilities?.image_input;
  const imageProbeAvailable = (
    ["observed", "pinned"].includes(model.availability)
    && !provider.refreshDue
  );
  const reasoningValues = reasoningFeedback?.phase === "success"
    ? reasoningFeedback.values
    : model.reasoningEffortValues ?? [];
  const reasoningSource = String(model.reasoningCapabilitySource || "");
  const reasoningDeclared = (
    reasoningValues.length > 0
    && (
      reasoningSource === "operator_override"
      || model.reasoningVerificationStatus === "declared"
    )
  );
  const reasoningVerified = reasoningFeedback?.phase === "success"
    || model.reasoningVerificationStatus === "verified";
  const reasoningHasContract = reasoningDeclared || reasoningVerified || reasoningValues.length > 0;
  // T6: probe is optional evidence; operator declaration already enables UI (D1).
  const reasoningProbeAvailable = (
    provider.defaultProtocol === "responses"
    && ["observed", "pinned"].includes(model.availability)
    && !reasoningHasContract
    && !provider.refreshDue
  );
  const modelRoute = canonicalProviderRoute(String(model.draftEntry?.wire_protocol ?? provider.defaultProtocol));
  const text = MODEL_SETTINGS_COPY[copy.modelEditFieldLabel === CONFIG_COPY.zh.modelEditFieldLabel ? "zh" : "en"];
  return (
    <div className={styles.modelDetailBody} data-model-detail={model.modelRef} data-model-availability={model.availability}>
      {!drilldown ? <div className={styles.modelIdentity}>
        <strong className={styles.modelName} title={model.modelRef}>{model.label || model.modelKey}</strong>
        <small className={styles.muted} title={model.modelRef}>{model.modelRef}</small>
        <small className={styles.muted}>{copy.columnUpstreamId}: {model.upstreamId}</small>
        <span className={styles.modelDetailAvailability}>
          <VStatusChip tone={model.availability === "disabled" ? "danger" : "neutral"}>{providerStatusLabel(model.availability, copy)}</VStatusChip>
        </span>
      </div> : null}
      {onUpdateModel && ["pinned", "missing_remote"].includes(model.availability) ? (
      <section className={styles.modelDetailSection} data-model-section="edit">
          {!drilldown ? <div className={styles.modelDetailSectionHead}>
            <h3>{copy.modelEditSectionTitle}</h3>
            <TermHelp
              ariaLabel={`${copy.modelEditSectionTitle}${copy.termHelpAriaSuffix}`}
              help={copy.modelEditSectionHint}
            />
          </div> : null}
          <ModelEntryEditor
            key={model.modelRef}
            model={model}
            disabled={disabled}
            busy={Boolean(modelUpdateBusy)}
            copy={copy}
            edits={modelEdits}
            onEditsChange={(edits) => onModelEditsChange?.(edits)}
            onEnabledChange={onEnabledChange}
            onSave={!stageModelEdits ? undefined : (modelKey, edits) => onUpdateModel?.(provider.providerId, modelKey, edits)}
          />
        </section>
      ) : null}
      <details className={styles.modelEvidence}><summary>{copy.advancedSettings}</summary>
      <div className={styles.modelFacts}>
        <span>{copy.protocolRowLabel}</span><span data-model-resolved-route={modelRoute || undefined}>{resolvedRouteText(copy, modelRoute, copy.notConfigured)}</span>
        <span>{text.modelIdentifier}</span><span>{model.modelRef}</span>
      </div>
      <section className={styles.modelDetailSection} data-model-section="verification">
        <div className={styles.modelDetailSectionHead}>
          <h3>{copy.verificationHeader}</h3>
          <TermHelp
            ariaLabel={`${copy.verificationHeader}${copy.termHelpAriaSuffix}`}
            help={copy.termVerificationHelp}
          />
        </div>
        <ModelVerificationDetail model={model} copy={copy} />
      </section>
      <section className={styles.modelDetailSection} data-model-section="capabilities">
        <div className={styles.modelDetailSectionHead}>
          <h3>{copy.columnCapabilities}</h3>
          <TermHelp
            ariaLabel={`${copy.columnCapabilities}${copy.termHelpAriaSuffix}`}
            help={copy.termCapabilitiesHelp}
          />
        </div>
        <CapabilityList model={model} copy={copy} termReasoningHelp={copy.termReasoningHelp} termReasoningLabel={copy.reasoningTermLabel} termHelpAriaSuffix={copy.termHelpAriaSuffix} />
      </section>

      <section className={styles.modelDetailSection} data-model-section="actions">
        <div className={styles.modelDetailSectionHead}>
          <h3>{copy.columnActions}</h3>
        </div>
        <VActionGroup ariaLabel={`${model.modelRef}${copy.modelActionsAriaSuffix}`}>
          {action.kind === "pin" && !drilldown ? (
            <VButton
              variant="primary"
              data-model-action="pin"
              isDisabled={action.disabled || pinBusy}
              title={action.reason}
              onPress={() => onPin(provider.providerId, [model])}
            >
              {pinBusy ? copy.pinAdding : copy.pinToAdd}
            </VButton>
          ) : null}
          {testAvailable && !drilldown ? (
            <VButton
              variant="secondary"
              isDisabled={disabled}
              title={copy.testCallHint}
              onPress={() => onTestModel(model.modelRef)}
            >
              {copy.testCall}
            </VButton>
          ) : null}
          {imageProbeAvailable ? (
            <VButton
              variant="secondary"
              data-model-capability-action="image_input"
              icon={<ImageIcon size={14} />}
              isDisabled={disabled || imageCapabilityBusy || hasModelEdits}
              title={hasModelEdits ? copy.modelEditPendingSave : copy.imageProbeHint}
              onPress={() => onProbeImageInput?.(model.modelRef)}
            >
              {imageCapabilityBusy
                ? copy.imageProbeBusy
                : imageCapability?.value === "supported" || imageCapability?.value === "unsupported"
                  ? copy.imageProbeRetry
                  : copy.imageProbeAction}
            </VButton>
          ) : null}
          {reasoningHasContract ? (
            <span
              className={styles.modelActionState}
              data-model-reasoning={reasoningDeclared && !reasoningVerified ? "declared" : "verified"}
              title={
                reasoningDeclared && !reasoningVerified
                  ? copy.reasoningDeclaredTooltip
                  : copy.reasoningVerifiedTooltip
              }
            >
              {reasoningDeclared && !reasoningVerified
                ? `${copy.reasoningDeclaredPrefix}${reasoningValues.join(" / ")}`
                : formatConfigCopy(copy.reasoningVerifiedTemplate, { values: reasoningValues.join(" / ") })}
            </span>
          ) : reasoningProbeAvailable ? (
            <VButton
              variant="secondary"
              isDisabled={disabled || hasModelEdits || reasoningFeedback?.phase === "busy"}
              title={hasModelEdits ? copy.modelEditPendingSave : copy.reasoningProbeHint}
              onPress={() => onProbeReasoning?.(model.modelRef)}
            >
              {reasoningFeedback?.phase === "busy" ? copy.reasoningProbeBusy : copy.reasoningProbeAction}
            </VButton>
          ) : null}
          {action.kind === "unpin" ? (
            <VButton
              variant="danger"
              isDisabled={action.disabled}
              title={action.reason || undefined}
              onPress={() => onUnpin(model.modelRef)}
            >
              {copy.unpinAction}
            </VButton>
          ) : action.kind === "in_use" || action.kind === "unavailable" ? (
            <span className={styles.modelActionState} data-model-action={action.kind}>
              {action.label}{action.kind === "in_use" ? ` · ${action.referenceCount}${copy.referenceCountUnit}` : ""}
            </span>
          ) : null}
          {reasoningFeedback?.phase === "error" ? (
            <small className={styles.critical} role="alert">{reasoningFeedback.message}</small>
          ) : null}
        </VActionGroup>
      </section>
      </details>
    </div>
  );
}

export function ProviderModelsTab({
  copy,
  toolbarIdentity,
  toolbarActions,
  provider,
  disabled,
  modelQuery,
  modelFilter,
  liveReferenceCountByModelRef,
  onQueryChange,
  onFilterChange,
  onPin,
  onUnpin,
  onTestModel,
  imageCapabilityBusy = false,
  pinBusy = false,
  onProbeImageInput,
  reasoningFeedbackByModelRef = {},
  onProbeReasoning,
  onUpdateModel,
  modelUpdateBusy = false,
  modelEditorDrafts,
  onModelEditorDraftChange,
  drilldown = false,
  onToggleModelEnabled,
}: ProviderModelsTabProps) {
  const [localDrafts, setLocalDrafts] = useState<ModelEditorDrafts>({});
  const drafts = modelEditorDrafts ?? localDrafts;
  const changeDraft = (ref: string, edits: ModelFieldEdits) => {
    if (onModelEditorDraftChange) onModelEditorDraftChange(ref, edits);
    else setLocalDrafts((current) => ({ ...current, [ref]: edits }));
  };
  const text = MODEL_SETTINGS_COPY[copy.modelEditFieldLabel === CONFIG_COPY.zh.modelEditFieldLabel ? "zh" : "en"];
  const summary = useMemo(() => summarizeProviderModels(provider.models), [provider.models]);
  const pinnableModels = useMemo(
    () => pinnableProviderModels(filterProviderModels(provider.models, modelQuery, "discovered")),
    [provider.models, modelQuery],
  );
  const visibleModels = useMemo(
    () => filterProviderModels(provider.models, modelQuery, modelFilter),
    [modelFilter, modelQuery, provider.models],
  );
  const emptyText = provider.models.length === 0
    ? copy.modelsEmptyCatalog
    : modelFilter === "pinned" && summary.pinned === 0
      ? copy.modelsEmptyPinned
      : modelFilter === "discovered" && summary.discovered === 0
        ? copy.modelsEmptyDiscovered
        : copy.modelsEmptyNoMatch;

  // P1 list/detail split: rows scan, the pane carries everything else.
  const [detailModelRef, setDetailModelRef] = useState("");
  const modelViewport = useWholeRowViewport();
  const detailModel = provider.models.find((model) => model.modelRef === detailModelRef) ?? null;

  // Detail selection follows the provider: switching providers clears the pane.
  useEffect(() => {
    setDetailModelRef("");
  }, [provider.providerId]);

  return (
    <div className={styles.modelsWorkspace} data-model-editing={drilldown && detailModel ? "true" : undefined}>
      <div className={styles.modelChrome} hidden={drilldown && Boolean(detailModel)}>
      <div className={styles.modelToolbar}>
        {toolbarIdentity}
        <VInput
          aria-label={copy.searchModelsAria}
          className={styles.modelSearch}
          placeholder={copy.searchModelsPlaceholder}
          value={modelQuery}
          onChange={(event) => onQueryChange(event.currentTarget.value)}
        />
        <VStringSelect className={styles.modelFilters} ariaLabel={copy.modelFiltersAria} value={modelFilter}
          options={MODEL_FILTERS.map((filter) => ({ value: filter.id, label: `${filter.id === "discovered" ? text.availableModels : filter.id === "pinned" ? text.addedModels : copy[filter.copyKey]} · ${summary[filter.countKey]}` }))}
          onValueChange={(value) => onFilterChange(value as ProviderModelFilter)} />
        {toolbarActions}
      </div>
      {modelFilter === "discovered" && pinnableModels.length > 0 ? (
        <div className={styles.pinBanner} role="region" aria-label={copy.pinBannerAria}>
          <VActionGroup ariaLabel={copy.pinBannerActionsAria} className={styles.pinBannerActions}>
            <VButton
              variant="primary"
              data-model-action="pin-all"
              isDisabled={disabled || pinBusy}
              tooltip={
                pinBusy
                  ? copy.pinAllBusy
                  : [
                      copy.pinAllHint,
                      provider.refreshDue
                        ? formatConfigCopy(copy.pinAllStaleHint, { count: pinnableModels.length })
                        : "",
                    ].filter(Boolean).join(" ")
              }
              onPress={() => onPin(provider.providerId, pinnableModels)}
            >
              {pinBusy ? copy.pinAdding : formatConfigCopy(copy.pinAllTemplate, { count: pinnableModels.length })}
            </VButton>

          </VActionGroup>
        </div>
      ) : null}
      </div>
      <div className={drilldown ? styles.modelsDrilldown : styles.modelsSplit} data-vui-region="config-models-split" data-model-drilldown={drilldown ? "true" : undefined}>
        {drilldown && detailModel ? <header className={styles.modelEditorHeader}>
          <VButton variant="ghost" className={styles.backAction} aria-label={text.backModels} icon={<ArrowLeft size={16} />} onPress={() => setDetailModelRef("")} />
          <h2>{String(drafts[detailModel.modelRef]?.label ?? detailModel.label ?? detailModel.modelKey)}</h2>
          <VActionGroup ariaLabel={copy.modelActionsAriaSuffix}>
            {canTestProviderModel(detailModel) ? <VButton variant="secondary" isDisabled={disabled} onPress={() => onTestModel(detailModel.modelRef)}>{copy.testCall}</VButton> : null}
            {deriveProviderModelActionState(provider, detailModel, liveReferenceCountByModelRef[detailModel.modelRef] ?? 0, disabled, copy).kind === "pin" ? <VButton variant="primary" isDisabled={disabled || pinBusy} onPress={() => onPin(provider.providerId, [detailModel])}>{copy.pinToAdd}</VButton> : null}
          </VActionGroup>
        </header> : null}
        <div className={styles.modelListPane} hidden={drilldown && Boolean(detailModel)}>
          <div className={styles.tableScroll} ref={modelViewport.ref}>
            <VEntityList
              ariaLabel={`${provider.label}${copy.modelListAria}`}
              className={styles.modelList}
              style={{ height: modelViewport.height }}
              activeId={detailModelRef || undefined}
              items={visibleModels.map((model) => ({ ...model, id: model.modelRef }))}
              empty={<span className={styles.muted}>{emptyText}</span>}
              renderItem={(model) => (
                <ModelListRowItem
                  model={model}
                  selected={detailModelRef === model.modelRef}
                  liveReferenceCount={liveReferenceCountByModelRef[model.modelRef] ?? 0}
                  copy={copy}
                  enabled={Boolean((onToggleModelEnabled ? undefined : drafts[model.modelRef]?.enabled) ?? model.draftEntry?.enabled ?? model.availability !== "disabled")}
                  disabled={disabled || modelUpdateBusy}
                  toggleHint={onToggleModelEnabled ? copy.modelSwitchHint : copy.modelEditPendingSave}
                  onToggle={model.draftEntry && onToggleModelEnabled ? (enabled) => onToggleModelEnabled(model.modelRef, enabled) : model.draftEntry && onModelEditorDraftChange ? (enabled) => {
                    const edits = { ...drafts[model.modelRef] };
                    if (enabled === (model.draftEntry?.enabled !== false)) delete edits.enabled;
                    else edits.enabled = enabled;
                    changeDraft(model.modelRef, edits);
                  } : undefined}
                  onSelect={() => setDetailModelRef(model.modelRef)}
                />
              )}
            />
          </div>
        </div>
        <div className={drilldown ? styles.modelDrilldownDetail : styles.modelDetailPane} hidden={drilldown && !detailModel} data-vui-region="config-models-detail" aria-label={copy.modelDetailPaneAria}>
          {detailModel ? (
            <ModelDetailBody
              provider={provider}
              model={detailModel}
              copy={copy}
              disabled={disabled}
              pinBusy={pinBusy}
              imageCapabilityBusy={imageCapabilityBusy}
              liveReferenceCount={liveReferenceCountByModelRef[detailModel.modelRef] ?? 0}
              reasoningFeedback={reasoningFeedbackByModelRef[detailModel.modelRef]}
              modelUpdateBusy={modelUpdateBusy}
              onPin={onPin}
              onUnpin={onUnpin}
              onTestModel={onTestModel}
              onProbeImageInput={onProbeImageInput}
              onProbeReasoning={onProbeReasoning}
              onUpdateModel={onUpdateModel}
              stageModelEdits={!onModelEditorDraftChange}
              drilldown={drilldown}
              onEnabledChange={onToggleModelEnabled ? (enabled) => onToggleModelEnabled(detailModel.modelRef, enabled) : undefined}
              modelEdits={drafts[detailModel.modelRef] ?? {}}
              onModelEditsChange={(edits) => changeDraft(detailModel.modelRef, edits)}
            />
          ) : (
            <VStateSurface tone="empty" title={copy.modelDetailEmptyTitle}>{copy.modelDetailEmptyBody}</VStateSurface>
          )}
        </div>
      </div>
    </div>
  );
}

function ProtocolsTab({ provider, copy }: { provider: ProviderRegistryRow; copy: ConfigCopy }) {
  return (
    <div className={styles.tabSurface}>
      <span className={styles.fact}>
        <small className={styles.factLabel}>{copy.wireProtocolLabel}</small>
        <strong className={styles.factValue}>{resolvedRouteText(copy, provider.defaultProtocol, "unknown")}</strong>
      </span>
      {provider.models.length ? provider.models.map((model) => (
        <span key={model.modelRef} className={styles.fact} data-model-availability={model.availability}>
          <small className={styles.factLabel} title={model.modelRef}>{model.modelRef}</small>
          <CapabilityList model={model} copy={copy} />
        </span>
      )) : <VStateSurface tone="empty" title={copy.noCapabilityTitle}>{copy.noCapabilityBody}</VStateSurface>}
    </div>
  );
}

function DiagnosticsTab({
  provider,
  disabled,
  copy,
  onDiscover,
}: {
  provider: ProviderRegistryRow;
  disabled: boolean;
  copy: ConfigCopy;
  onDiscover: (providerId: string) => void;
}) {
  const isCritical = ["auth_failed", "protocol_mismatch", "blocked", "discovery_failed"].includes(provider.status);
  const catalogUnchecked = provider.status === "not_discovered";
  const refreshDue = !catalogUnchecked && provider.refreshDue;
  return (
    <div className={styles.tabSurface}>
      {isCritical ? (
        <p className={styles.critical} role="alert">
          {copy.providerCriticalPrefix}{providerStatusLabel(provider.status, copy)}{copy.providerCriticalSuffix}
        </p>
      ) : null}
      <VStateSurface
        tone={isCritical ? "error" : refreshDue ? "unavailable" : "info"}
        title={catalogUnchecked ? copy.providerStatusNotDiscovered : refreshDue ? copy.refreshDueTitle : copy.registryDiagnosticsTitle}
        facts={[
          { key: "attempt", label: copy.factLastAttempt, value: provider.lastAttemptAt || copy.valueNever },
          { key: "success", label: copy.factLastSuccess, value: provider.lastSuccessAt || copy.valueNever },
          { key: "failure", label: copy.factLastFailure, value: discoveryErrorLabel(provider.lastErrorType ?? "", copy) },
          { key: "auth", label: copy.factAuth, value: provider.status === "auth_failed" ? copy.valueFailed : provider.credentialState },
          { key: "protocol", label: copy.factProtocol, value: provider.status === "protocol_mismatch" ? copy.valueMismatch : resolvedRouteText(copy, provider.defaultProtocol, "unknown") },
        ]}
        actions={(
          <VButton
            variant="primary"
            icon={<RefreshCw size={14} />}
            isDisabled={disabled}
            onPress={() => onDiscover(provider.providerId)}
          >
            {copy.rediscover}
          </VButton>
        )}
      >
        {copy.registryDiagnosticsBody}
      </VStateSurface>
    </div>
  );
}

export function ConfigProviderRegistryPanel({
  modelConnectionOnly = false,
  language = "zh",
  onAddSubscriptionModels,
  subscriptionSetupBlockedReason,
  compactHome = false,
  copy,
  rows,
  selectedProviderId,
  selectedTab,
  disabled,
  activeCredentialProviderId,
  credentialValue,
  activeRouteProviderId,
  contextWindowDraft: controlledContextWindowDraft,
  onContextWindowDraftChange,
  imageCapabilityBusy,
  actionFeedback,
  liveReferenceCountByModelRef,
  hasPendingApply = false,
  canSaveConfig = false,
  saveBusy = false,
  onSaveExternal,
  onSelectProvider,
  onSelectTab,
  onDiscover,
  onEditCredential,
  onCredentialValueChange,
  onCancelCredential,
  onSaveCredential,
  onSaveContextWindow,
  onEditRoute,
  routeEditor,
  onCancelRoute,
  onPin,
  onUnpin,
  onTestModel,
  onProbeImageInput,
  onDeleteProvider,
  onAddConnection,
  onToggleEnabled,
  onToggleModelEnabled,
  onUpdateModel,
  modelUpdateBusy = false,
  modelEditorDrafts,
  onModelEditorDraftChange,
}: ConfigProviderRegistryPanelProps) {
  const configApi = useConfigApi();
  const orderedRows = useMemo(() => sortProviderRegistryRows(rows), [rows]);
  // P0 single list: every provider shows once; dot carries availability, in-use sorts first.
  const listRows = useMemo(
    () => deriveProviderListRows(rows, liveReferenceCountByModelRef),
    [liveReferenceCountByModelRef, rows],
  );
  const listItems = useMemo(
    () => {
      const nameCounts = new Map<string, number>();
      for (const listRow of listRows) {
        const name = listRow.name.trim().toLowerCase();
        if (name) nameCounts.set(name, (nameCounts.get(name) ?? 0) + 1);
      }
      return listRows.map((listRow) => {
        const full = rows.find((row) => row.providerId === listRow.providerId);
        return {
          ...listRow,
          id: listRow.providerId,
          status: full?.status ?? "",
          dotTitle: providerDotTitle(listRow.dotClass, full?.status ?? "", copy),
          showProviderId: (nameCounts.get(listRow.name.trim().toLowerCase()) ?? 0) > 1,
        };
      });
    },
    [copy, listRows, rows],
  );
  const text = MODEL_SETTINGS_COPY[language === "en" ? "en" : "zh"];
  const [providerQuery, setProviderQuery] = useState("");
  const providerViewport = useWholeRowViewport();
  const [mobileDetail, setMobileDetail] = useState(false);
  const [subscriptionOpen, setSubscriptionOpen] = useState(false);
  const [managedDisabledOnly, setManagedDisabledOnly] = useState(false);
  const workspaceListRows = useMemo(
    () => listRows.filter((row) => {
      const full = rows.find((item) => item.providerId === row.providerId);
      const matches = [row.name, row.providerId, ...(full?.models.map((model) => `${model.label} ${model.upstreamId}`) ?? [])].join(" ").toLowerCase().includes(providerQuery.toLowerCase());
      return matches;
    }),
    [listRows, rows, providerQuery],
  );
  const workspaceListItems = listItems.filter((item) => workspaceListRows.some((row) => row.providerId === item.providerId));
  const provider =
    rows.find((row) => row.providerId === selectedProviderId)
    ?? (listRows[0]
      ? rows.find((row) => row.providerId === listRows[0].providerId) ?? null
      : null);
  const [modelQuery, setModelQuery] = useState("");
  const [localContextWindowDraft, setLocalContextWindowDraft] = useState("");
  const contextWindowDraft = controlledContextWindowDraft ?? localContextWindowDraft;
  const updateContextWindowDraft = (providerId: string, value: string) => {
    if (onContextWindowDraftChange) {
      onContextWindowDraftChange(providerId, value);
      return;
    }
    setLocalContextWindowDraft(value);
  };
  const [modelFilter, setModelFilter] = useState<ProviderModelFilter>(() =>
    defaultProviderModelFilter(provider?.models ?? []),
  );
  const [showAdvancedTools, setShowAdvancedTools] = useState(false);

  useEffect(() => {
    if (onContextWindowDraftChange) return;
    if (!provider) {
      setLocalContextWindowDraft("");
      return;
    }
    setLocalContextWindowDraft(provider.contextWindow ? String(provider.contextWindow) : "");
  }, [onContextWindowDraftChange, provider?.providerId, provider?.contextWindow]);

  // Keep the selection in the visible workspace list; default to its first row.
  useEffect(() => {
    if (!listRows.length) return;
    if (selectedProviderId && listRows.some((row) => row.providerId === selectedProviderId)) return;
    onSelectProvider(listRows[0].providerId);
  }, [onSelectProvider, selectedProviderId, listRows]);

  const [mergePreview, setMergePreview] = useState<ConfigProviderMergePreview | null>(null);
  const [mergeResult, setMergeResult] = useState<ConfigProviderMergeResult | null>(null);
  const [mergeConfirmed, setMergeConfirmed] = useState(false);
  const [mergeBusy, setMergeBusy] = useState(false);
  const [mergeError, setMergeError] = useState("");
  const [reasoningFeedbackByModelRef, setReasoningFeedbackByModelRef] = useState<Record<string, {
    phase: "busy" | "success" | "error";
    values: string[];
    message: string;
  }>>({});
  const mergeCandidate = useMemo(
    () => deriveProviderMergeCandidate(orderedRows, provider?.providerId ?? ""),
    [provider?.providerId, orderedRows],
  );
  const providerLiveReferenceCount = provider?.models.reduce(
    (total, model) => total + (liveReferenceCountByModelRef[model.modelRef] ?? 0),
    0,
  ) ?? 0;
  const providerDeleteBlocked = Boolean(provider && (provider.pinnedCount > 0 || providerLiveReferenceCount > 0));
  const visibleFeedback = actionFeedback?.providerId === provider?.providerId ? actionFeedback : null;
  const enabledRetryTarget = actionFeedback?.kind === "enabled" && actionFeedback.phase === "error"
    ? rows.find((row) => row.providerId === actionFeedback.providerId)
    : null;
  const canRetryEnabledChange = Boolean(enabledRetryTarget && onToggleEnabled);
  const retryEnabledChange = () => {
    if (!enabledRetryTarget || !onToggleEnabled || disabled || saveBusy || actionFeedback?.phase === "busy") return;
    onToggleEnabled(enabledRetryTarget.providerId, enabledRetryTarget.enabled === false);
  };
  const discoverBusy = visibleFeedback?.kind === "discover" && visibleFeedback.phase === "busy";
  const pinBusy = visibleFeedback?.kind === "pin" && visibleFeedback.phase === "busy";
  const credentialActive = activeCredentialProviderId === provider?.providerId;
  const routeActive = activeRouteProviderId === provider?.providerId;

  useEffect(() => {
    setModelQuery("");
    setModelFilter(defaultProviderModelFilter(provider?.models ?? []));
    setMergePreview(null);
    setMergeResult(null);
    setMergeConfirmed(false);
    setMergeError("");
    setReasoningFeedbackByModelRef({});
    // Reset table tools when switching Provider only — keep user filter while discovering on same Provider.
  }, [provider?.providerId]);

  // After a successful pin batch, force the「已固定」filter so users see the full pinned set.
  useEffect(() => {
    if (actionFeedback?.kind !== "pin" || actionFeedback.phase !== "success") return;
    if (actionFeedback.providerId !== provider?.providerId) return;
    setModelFilter("pinned");
    setModelQuery("");
  }, [actionFeedback, provider?.providerId]);

  const probeReasoning = async (modelRef: string) => {
    setReasoningFeedbackByModelRef((current) => ({
      ...current,
      [modelRef]: { phase: "busy", values: [], message: copy.reasoningProbePending },
    }));
    try {
      const result = await configApi.testConfigLlm({ modelId: modelRef, capability: "reasoning_effort" });
      if (!result.ok || !result.reasoning_contract_persisted) {
        throw new Error(result.message || copy.reasoningProbeFailed);
      }
      const values = result.reasoning_effort_values ?? [];
      setReasoningFeedbackByModelRef((current) => ({
        ...current,
        [modelRef]: {
          phase: "success",
          values,
          message: formatConfigCopy(copy.reasoningProbeSuccess, { values: values.join(" / ") }),
        },
      }));
    } catch (error) {
      setReasoningFeedbackByModelRef((current) => ({
        ...current,
        [modelRef]: {
          phase: "error",
          values: [],
          message: error instanceof Error ? error.message : String(error),
        },
      }));
    }
  };

  const previewMerge = async () => {
    if (!mergeCandidate) return;
    setMergeBusy(true);
    setMergeError("");
    try {
      const credentialDecisions = Object.fromEntries(
        mergeCandidate.duplicateProviderIds.map((providerId) => [providerId, "use_canonical"]),
      );
      const preview = await previewProviderMerge({
        ...mergeCandidate,
        credentialDecisions,
      });
      setMergePreview(preview);
      setMergeConfirmed(false);
    } catch (error) {
      setMergeError(error instanceof Error ? error.message : String(error));
    } finally {
      setMergeBusy(false);
    }
  };

  const applyMerge = async () => {
    if (!mergePreview || !mergeConfirmed) return;
    setMergeBusy(true);
    setMergeError("");
    try {
      const result = await applyProviderMerge({
        previewId: mergePreview.previewId,
        baseHash: mergePreview.baseHash,
        confirmed: true,
      });
      setMergeResult(result);
    } catch (error) {
      setMergeError(error instanceof Error ? error.message : String(error));
    } finally {
      setMergeBusy(false);
    }
  };

  const rollbackMerge = async () => {
    if (!mergeResult) return;
    setMergeBusy(true);
    setMergeError("");
    try {
      const result = await rollbackProviderMerge(mergeResult.migrationId, {
        migrationId: mergeResult.migrationId,
        baseHash: mergeResult.hash,
      });
      setMergeResult(result);
      setMergePreview(null);
      setMergeConfirmed(false);
    } catch (error) {
      setMergeError(error instanceof Error ? error.message : String(error));
    } finally {
      setMergeBusy(false);
    }
  };

  const [inspectorOpen, setInspectorOpen] = useState(false);
  const inspectorProvider = inspectorOpen ? provider : null;

  function openInspector(providerId: string) {
    onSelectProvider(providerId);
    onSelectTab("connection");
    setInspectorOpen(true);
  }

  function closeInspector() {
    setInspectorOpen(false);
  }

  const saveContextWindowFor = (target: ProviderRegistryRow) => {
    const raw = contextWindowDraft.trim();
    if (!raw) {
      onSaveContextWindow(target.providerId, null);
      return;
    }
    const parsed = Number(raw);
    if (!Number.isFinite(parsed) || parsed <= 0) return;
    onSaveContextWindow(target.providerId, Math.round(parsed));
  };

  const workspaceView = (
    <VSurface as="section" id="config-models" className={styles.sectionSurface} padding="none">
      <VListDetailPage hideHeader title={text.services}
        className={mobileDetail ? styles.mobileDetail : styles.mobileList}
        workspaceClassName={`${styles.registryWorkspace} ${styles.registryWorkspaceMedium}`}
        layoutId={WORKBENCH_LAYOUT_IDS.configModelAssets}
        resize={{ sidebar: { defaultWidth: 244, minWidth: 200, maxWidth: 340 } }}
        list={(
          <div className={styles.providerRail}>
            <VInput aria-label={text.searchProviders} placeholder={text.searchProviders} value={providerQuery} onChange={(event) => setProviderQuery(event.target.value)} />
            <div className={styles.providerListSection} ref={providerViewport.ref}>
              <VEntityList
                ariaLabel={copy.configuredListAria}
                activeId={provider?.providerId}
                className={styles.providerList}
                style={{ height: providerViewport.height }}
                items={workspaceListItems}
                empty={managedDisabledOnly ? (
                  <VStateSurface tone="empty" title={copy.homeNoDisabledServicesTitle}>
                    {copy.homeNoDisabledServicesBody}
                    <VButton
                      variant="secondary"
                      data-provider-action="manage-all-providers"
                      isDisabled={disabled}
                      onPress={() => setManagedDisabledOnly(false)}
                    >{copy.homeShowAllServicesAction}</VButton>
                  </VStateSurface>
                ) : (
                  <VStateSurface tone="empty" title={copy.emptyConfiguredTitle}>
                    {copy.emptyConfiguredNormal}
                  </VStateSurface>
                )}
                renderItem={(row) => (
                  <ProviderListRowItem
                    row={row}
                    selected={provider?.providerId === row.providerId}
                    inspecting={inspectorOpen && provider?.providerId === row.providerId}
                    disabled={disabled}
                    copy={copy}
                    onSelect={() => { onSelectProvider(row.providerId); setSubscriptionOpen(false); setMobileDetail(true); }}
                    onToggle={onToggleEnabled}
                  />
                )}
              />
            </div>
          </div>
        )}
        detail={subscriptionOpen && onAddSubscriptionModels ? <div className={styles.subscriptionWorkspace}>
          <VButton variant="ghost" className={styles.subscriptionBack} icon={<ArrowLeft size={14} />} onPress={() => { setSubscriptionOpen(false); setMobileDetail(false); }}>{text.backProviders}</VButton>
          <div className={styles.subscriptionScroll}><ChatGPTSubscriptionPanel language={language} disabled={disabled || saveBusy} setupBlockedReason={subscriptionSetupBlockedReason} onAddModels={onAddSubscriptionModels} /></div>
        </div> : provider ? (
          <div className={styles.modelsColumn} data-provider-status={provider.status} data-vui-region="config-models-main">
            <header className={styles.providerHeader} data-provider-freshness={!provider.lastSuccessAt ? "unchecked" : provider.refreshDue ? "stale" : "fresh"}>
            <VButton className={styles.backProviders} variant="ghost" aria-label={text.backProviders} icon={<ArrowLeft size={16} />} onPress={() => setMobileDetail(false)} />
            <h2 title={provider.providerId}>{provider.label || provider.providerId}</h2>
            {!provider.enabled && <VStatusChip tone="warning">{text.providerDisabled}</VStatusChip>}
            <VTabs aria-label={provider.label || provider.providerId}
              listClassName={styles.providerTabList}
              triggerClassName={styles.providerTabTrigger}
              value={selectedTab === "models" ? "models" : "connection"} onValueChange={(tab) => onSelectTab(tab as ConfigProviderRegistryTab)} items={[{ id: "models", label: text.models }, { id: "connection", label: text.connection }]} />
            </header>
            {selectedTab === "models" && (onToggleEnabled || onToggleModelEnabled) && (
              <p className={styles.switchHint}>
                {!provider.enabled && text.inactiveModels}
                {onToggleEnabled && onToggleModelEnabled ? text.instantSwitches
                  : onToggleEnabled ? copy.providerSwitchHint : copy.modelSwitchHint}
              </p>
            )}
            {visibleFeedback ? (
              <p
                className={
                  visibleFeedback.phase === "error"
                    ? styles.actionFeedbackError
                    : visibleFeedback.phase === "success"
                      ? styles.actionFeedbackSuccess
                      : styles.actionFeedback
                }
                data-feedback-phase={visibleFeedback.phase}
                data-feedback-kind={visibleFeedback.kind}
                role={visibleFeedback.phase === "error" ? "alert" : "status"}
                aria-live="polite"
              >
                {visibleFeedback.message}
                {visibleFeedback.kind === "enabled" && visibleFeedback.phase === "error" && canRetryEnabledChange ? (
                  <VButton
                    variant="ghost"
                    density="compact"
                    contentLayout="plain"
                    data-provider-retry-action="enabled"
                    isDisabled={disabled || saveBusy}
                    onPress={retryEnabledChange}
                  >{copy.retryAction}</VButton>
                ) : null}
              </p>
            ) : null}
            <div className={styles.providerSettings} hidden={selectedTab === "models"} data-vui-region="config-provider-connection">
              <VPanelHeader title={text.connection} headingLevel={3}
                actions={(
                  <VActionGroup ariaLabel={copy.providerHeaderActionsAria} className={styles.actions}>
                    {onAddSubscriptionModels ? <VButton variant="secondary" data-provider-action="subscription" onPress={() => { setSubscriptionOpen(true); setMobileDetail(true); }}>{text.subscription}</VButton> : null}
                    <VButton
                      data-provider-action="detect"
                      variant="secondary"
                      icon={<RefreshCw size={14} />}
                      isDisabled={disabled}
                      title={copy.detectHint}
                      onPress={() => onDiscover(provider.providerId)}
                    >
                      {discoverBusy ? copy.detectBusy : copy.detectAction}
                    </VButton>
                    <VButton data-provider-action="edit-asset" variant="ghost" isDisabled={disabled}
                      onPress={() => openInspector(provider.providerId)}>{copy.advancedManage}</VButton>
                  </VActionGroup>
                )} />
              {provider.status === "not_discovered" && deriveProviderDotClass(provider) === "ok" ? (
                <div><VStatusChip tone="success">{copy.providerStatusCallVerifiedCatalogUnchecked}</VStatusChip></div>
              ) : null}
              <VSettingsGroupCard>
                <VSettingsRow label={copy.baseUrlRowLabel} description={provider.baseUrl || copy.notConfigured}
                  control={<VButton data-provider-action="route" variant="secondary" isDisabled={disabled}
                    onPress={() => onEditRoute(provider.providerId)}>{copy.editRouteAction}</VButton>}
                  footer={routeActive ? routeEditor : undefined} />
                <VSettingsRow label={copy.protocolRowLabel}
                  control={<span className={styles.muted} data-provider-resolved-route={canonicalProviderRoute(provider.defaultProtocol) || undefined}>{resolvedRouteText(copy, provider.defaultProtocol, copy.notConfigured)}</span>} />
              </VSettingsGroupCard>
              <ConnectionTab key={provider.providerId}
                provider={provider} contextWindowDraft={contextWindowDraft}
                credentialActive={credentialActive} credentialValue={credentialValue} disabled={disabled}
                copy={copy}
                onContextWindowDraftChange={(value) => updateContextWindowDraft(provider.providerId, value)}
                onSaveContextWindow={() => saveContextWindowFor(provider)}
                onEditCredential={() => onEditCredential(provider.providerId)}
                onCredentialValueChange={onCredentialValueChange} onCancelCredential={onCancelCredential}
                onSaveCredential={() => onSaveCredential(provider.providerId)} />
            </div>
            <div className={styles.detailBody} hidden={selectedTab !== "models"} data-provider-tab="models">
              <ProviderModelsTab
                toolbarActions={<VButton variant="secondary" data-provider-action="discover-models" isDisabled={disabled || discoverBusy} icon={<Plus size={14} />} onPress={() => { onDiscover(provider.providerId); setModelFilter("discovered"); }}>{text.discoverModels}</VButton>}
                copy={copy}
                provider={provider}
                disabled={disabled || visibleFeedback?.phase === "busy"}
                modelQuery={modelQuery}
                modelFilter={modelFilter}
                liveReferenceCountByModelRef={liveReferenceCountByModelRef}
                onQueryChange={setModelQuery}
                onFilterChange={setModelFilter}
                onPin={onPin}
                onUnpin={onUnpin}
                onTestModel={onTestModel}
                imageCapabilityBusy={imageCapabilityBusy}
                pinBusy={pinBusy}
                onProbeImageInput={onProbeImageInput}
                reasoningFeedbackByModelRef={reasoningFeedbackByModelRef}
                onProbeReasoning={(modelRef) => void probeReasoning(modelRef)}
                onUpdateModel={onUpdateModel}
                modelUpdateBusy={modelUpdateBusy}
                modelEditorDrafts={modelEditorDrafts}
                onModelEditorDraftChange={onModelEditorDraftChange}
                onToggleModelEnabled={onToggleModelEnabled}
                drilldown
              />
            </div>
          </div>
        ) : (
          <VStateSurface tone="empty" icon={<Database size={16} />} title={copy.pickProviderTitle}>
            {copy.pickProviderBody}
            <VActionGroup ariaLabel={copy.providerHeaderActionsAria}>
              {onAddConnection ? <VButton variant="secondary" onPress={onAddConnection}>{copy.addProvider}</VButton> : null}
              {onAddSubscriptionModels ? <VButton variant="secondary" data-provider-action="subscription" onPress={() => { setSubscriptionOpen(true); setMobileDetail(true); }}>{text.subscription}</VButton> : null}
            </VActionGroup>
          </VStateSurface>
        )}
      />
      <VDialog
        open={Boolean(inspectorProvider)}
        onOpenChange={(open) => { if (!open) closeInspector(); }}
        title={inspectorProvider ? `${copy.inspectorTitlePrefix}${inspectorProvider.label || inspectorProvider.providerId}` : copy.inspectorTitle}
        description={copy.inspectorDescription}
        size="lg"
      >
        {inspectorProvider ? (
          <div className={styles.inspectorPanel} data-vui-region="config-asset-inspector" data-provider-id={inspectorProvider.providerId}>
            <div className={styles.inspectorBody}>
              {visibleFeedback ? <p className={visibleFeedback.phase === "error" ? styles.actionFeedbackError : styles.actionFeedback} role="status">{visibleFeedback.message}</p> : null}
              {!modelConnectionOnly ? <VActionGroup ariaLabel={copy.advancedOpsAria} className={styles.actions}>

                <VButton
                  density="compact"
                  variant="ghost"
                  isDisabled={disabled}
                  onPress={() => setShowAdvancedTools((open) => !open)}
                >
                  {showAdvancedTools ? copy.collapseDiagnostics : copy.diagnosticsMergeAdvanced}
                </VButton>
              </VActionGroup> : null}
              {!modelConnectionOnly && showAdvancedTools ? (
                <div className={styles.inspectorAdvanced}>
                  <ProtocolsTab provider={inspectorProvider} copy={copy} />
                  <DiagnosticsTab provider={inspectorProvider} disabled={disabled} copy={copy} onDiscover={onDiscover} />
                  {mergeCandidate ? (
                    <VSection
                      className={styles.mergeSection}
                      title={copy.mergeSectionTitle}
                      meta={copy.mergeSectionMeta}
                    >
                      <div className={styles.mergeContent} data-provider-merge-status={mergePreview?.status ?? "idle"}>
                        <p className={styles.muted}>
                          {formatConfigCopy(copy.mergeKeepTemplate, {
                            canonical: mergeCandidate.canonicalProviderId,
                            duplicates: mergeCandidate.duplicateProviderIds.join("、"),
                          })}
                        </p>
                        {mergePreview ? (
                          <div className={styles.mergeFacts}>
                            <VStatusChip tone={mergePreview.status === "READY" ? "success" : "warning"}>{mergePreview.status}</VStatusChip>
                            <span>{formatConfigCopy(copy.mergeModelsToAddTemplate, { count: mergePreview.modelsToAdd.length })}</span>
                          </div>
                        ) : null}
                        {mergeError ? <p className={styles.actionFeedbackError} role="alert">{mergeError}</p> : null}
                        <VActionGroup ariaLabel={copy.mergeActionsAria}>
                          {!mergeResult ? (
                            <VButton isDisabled={disabled || mergeBusy} onPress={() => void previewMerge()}>
                              {mergeBusy ? copy.mergePreviewBusy : copy.mergePreviewAction}
                            </VButton>
                          ) : null}
                          {mergePreview?.status === "READY" && !mergeResult ? (
                            <VButton
                              variant="danger"
                              isDisabled={disabled || mergeBusy || !mergeConfirmed}
                              onPress={() => void applyMerge()}
                            >
                              {copy.applyMerge}
                            </VButton>
                          ) : null}
                        </VActionGroup>
                        {mergePreview?.status === "READY" && !mergeResult ? (
                          <VCheckbox
                            className={styles.mergeConfirmation}
                            isSelected={mergeConfirmed}
                            isDisabled={disabled || mergeBusy}
                            onChange={setMergeConfirmed}
                          >
                            {copy.mergeConfirmLabel}
                          </VCheckbox>
                        ) : null}
                      </div>
                    </VSection>
                  ) : null}
                </div>
              ) : null}
              <div className={styles.dangerZone} data-provider-danger-zone="true">
                <VButton
                  variant="danger"
                  icon={<Trash2 size={14} />}
                  isDisabled={disabled || providerDeleteBlocked}
                  title={providerDeleteBlocked ? copy.deleteProviderBlockedHint : copy.deleteProviderDraftHint}
                  onPress={() => onDeleteProvider(inspectorProvider.providerId)}
                >
                  {copy.deleteProviderAction}
                </VButton>
              </div>
            </div>
          </div>
        ) : null}
      </VDialog>
    </VSurface>
  );

  return workspaceView;
}
