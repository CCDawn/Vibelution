import { Lock, Settings2, SlidersHorizontal } from "lucide-react";
import { useMemo, useState } from "react";

import type { LauncherAssistantModelChoice } from "../../api/launcherAssistant";
import {
  ConversationModelCandidateList,
  type ConversationModelCandidateGroup,
  type ConversationModelCandidateRow,
} from "../../components/conversation/ConversationModelCandidateList";
import { ConversationModelControlTrigger } from "../../components/conversation/ConversationModelControlTrigger";
import { VButton, VPopover } from "../../components/vui";
import { LauncherProviderSwitches } from "./LauncherProviderSwitches";
import styles from "./LauncherAssistantModelControl.styles";
import { launcherAssistantModelSetupState } from "./launcherAssistantModel";

/** States that mean the upstream model cannot serve a turn right now. */
const UNAVAILABLE_ASSISTANT_MODEL_STATES = new Set([
  "missing",
  "missing_remote",
  "stale",
  "unavailable",
]);

const RECENT_MODELS_STORAGE_KEY = "vibelution.launcherAssistant.recentModels";
const RECENT_MODELS_LIMIT = 5;
const RECENT_SECTION_KEY = "__recent__";
const CURRENT_GROUP_KEY = "__current__";
const UNLABELED_GROUP_KEY = "__unlabeled__";
const LAUNCHER_PROVIDER_ACCENTS = [
  "var(--accent-cool)",
  "var(--state-success)",
  "var(--accent-warm)",
  "var(--fg-secondary)",
] as const;

function readRecentModelIds(): string[] {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(RECENT_MODELS_STORAGE_KEY) || "[]");
    return Array.isArray(parsed)
      ? parsed.filter(item => typeof item === "string").slice(0, RECENT_MODELS_LIMIT)
      : [];
  } catch {
    return [];
  }
}

/**
 * Persist recent assistant models without changing the existing storage key or
 * JSON string-array shape. The selected model and the previous bound model are
 * both remembered so the old model enters "最近使用" after one switch.
 */
function rememberModelIds(modelIds: readonly string[]): string[] {
  const next: string[] = [];
  for (const raw of [...modelIds, ...readRecentModelIds()]) {
    const id = String(raw || "").trim();
    if (!id || next.includes(id)) continue;
    next.push(id);
    if (next.length >= RECENT_MODELS_LIMIT) break;
  }
  try {
    window.localStorage.setItem(RECENT_MODELS_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // Private mode keeps only the in-memory order for this menu.
  }
  return next;
}

function launcherAssistantModelDisabledReason(
  choice: LauncherAssistantModelChoice,
  lang: "zh" | "en",
): string {
  if (choice.providerEnabled === undefined) {
    return lang === "zh" ? "未收到服务商状态，请更新并重启个人助理" : "Provider status missing. Update and restart the assistant.";
  }
  if (choice.providerEnabled !== true) {
    return lang === "zh" ? "此服务未启用，请在模型连接中开启" : "This provider is disabled; enable it in model connection";
  }
  if (choice.missingApiKey) {
    return lang === "zh" ? "此服务尚未配置 API Key" : "This provider has no API key";
  }
  if (choice.providerHealthy === false) {
    return lang === "zh" ? "该服务通道当前不可用" : "This provider channel is unavailable";
  }
  if (UNAVAILABLE_ASSISTANT_MODEL_STATES.has(String(choice.availability ?? '').trim().toLowerCase())) {
    return lang === "zh" ? "上游模型当前不可用" : "Upstream model is unavailable";
  }
  return "";
}

/** First Latin letter uppercase, otherwise the first character of the label. */
export function providerModelMonogram(providerLabel: string): string {
  const label = providerLabel.trim();
  const latin = /[A-Za-z]/.exec(label);
  if (latin) return latin[0]!.toUpperCase();
  const [first] = Array.from(label);
  return first ? first.toUpperCase() : "?";
}

/** Stable token color for a provider monogram (derived from providerLabel). */
export function providerModelAccent(providerLabel: string): string {
  let hash = 0;
  for (const character of providerLabel.trim()) {
    hash = (hash * 31 + (character.codePointAt(0) ?? 0)) >>> 0;
  }
  return LAUNCHER_PROVIDER_ACCENTS[hash % LAUNCHER_PROVIDER_ACCENTS.length]!;
}

/** Distinct enabled services derived from the model catalogue. */
export function launcherEnabledServiceCount(
  choices: readonly LauncherAssistantModelChoice[],
): number {
  const services = new Set<string>();
  for (const choice of choices) {
    if (choice.providerEnabled !== true) continue;
    services.add((choice.providerLabel || "").trim() || UNLABELED_GROUP_KEY);
  }
  return services.size;
}

/**
 * Groups assistant choices for the compact Launcher picker.
 *
 * Only enabled providers are shown. The bound model stays as an honest
 * fallback row when its provider is disabled or it left the catalogue. The
 * bound model's provider group is pinned first; other groups keep catalogue
 * order. "最近使用" is a static section with non-current recent models only.
 */
export function launcherAssistantModelGroups(
  choices: readonly LauncherAssistantModelChoice[],
  lang: "zh" | "en",
  query: string,
  currentModelId: string,
  currentModelDisplay: string,
  recentModelIds: readonly string[] = [],
): ConversationModelCandidateGroup[] {
  const zh = lang === "zh";
  const normalizedQuery = query.trim().toLocaleLowerCase();
  const groups: ConversationModelCandidateGroup[] = [];
  const currentChoice = currentModelId
    ? choices.find((choice) => choice.modelId === currentModelId)
    : undefined;
  const currentKnown = choices.some((choice) => choice.modelId === currentModelId);

  if (!normalizedQuery && recentModelIds.length) {
    const seen = new Set<string>();
    const recentItems: ConversationModelCandidateRow[] = [];
    for (const rawId of recentModelIds) {
      const modelId = String(rawId || "").trim();
      if (!modelId || modelId === currentModelId || seen.has(modelId)) continue;
      seen.add(modelId);
      const choice = choices.find((candidate) => candidate.modelId === modelId);
      if (!choice || choice.providerEnabled !== true) continue;
      const rowLabel = (choice.label || choice.modelId).trim() || choice.modelId;
      const providerLabel = (choice.providerLabel || "").trim();
      const groupLabel = providerLabel || (zh ? "其他服务" : "Other providers");
      recentItems.push({
        key: choice.modelId,
        label: rowLabel,
        title: choice.modelId,
        reason: launcherAssistantModelDisabledReason(choice, lang) || undefined,
        badge: providerModelMonogram(groupLabel),
        accent: providerModelAccent(providerLabel || groupLabel),
        meta: groupLabel,
      });
    }
    if (recentItems.length) {
      groups.push({
        groupKey: RECENT_SECTION_KEY,
        groupLabel: zh ? "最近使用" : "Recently used",
        presentation: "section",
        items: recentItems,
      });
    }
  }

  if (!currentKnown && currentModelId) {
    // The bound model can disappear from the catalogue (provider removed). Keep
    // one honest row for it so the menu never hides what the assistant runs on.
    const fallbackLabel = zh ? "当前模型" : "Current model";
    groups.push({
      groupKey: CURRENT_GROUP_KEY,
      groupLabel: fallbackLabel,
      presentation: "provider",
      badge: providerModelMonogram(fallbackLabel),
      accent: providerModelAccent(fallbackLabel),
      items: [{
        key: currentModelId,
        label: currentModelDisplay || currentModelId,
        title: currentModelId,
        reason: zh ? "不在当前可用模型目录中" : "Not in the available model catalogue",
      }],
    });
  }

  const providerGroups: ConversationModelCandidateGroup[] = [];
  const providerGroupIndex = new Map<string, number>();
  for (const choice of choices) {
    // Disabled providers are not candidates at all: rows the operator cannot
    // pick must not crowd the menu. The bound model stays visible so the menu
    // never hides what the assistant actually runs on.
    if (choice.providerEnabled !== true && choice.modelId !== currentModelId) continue;
    const label = (choice.label || choice.modelId).trim() || choice.modelId;
    const providerLabel = (choice.providerLabel || "").trim();
    if (
      normalizedQuery
      && ![label, choice.modelId, providerLabel]
        .some((text) => text.toLocaleLowerCase().includes(normalizedQuery))
    ) {
      continue;
    }
    const groupKey = providerLabel || UNLABELED_GROUP_KEY;
    const groupLabel = providerLabel || (zh ? "其他服务" : "Other providers");
    let groupIndex = providerGroupIndex.get(groupKey);
    if (groupIndex === undefined) {
      groupIndex = providerGroups.length;
      providerGroupIndex.set(groupKey, groupIndex);
      providerGroups.push({
        groupKey,
        groupLabel,
        presentation: "provider",
        badge: providerModelMonogram(groupLabel),
        accent: providerModelAccent(groupLabel),
        items: [],
      });
    }
    providerGroups[groupIndex]!.items.push({
      key: choice.modelId,
      label,
      title: choice.modelId,
      reason: launcherAssistantModelDisabledReason(choice, lang) || undefined,
    });
  }

  if (currentChoice) {
    const currentProviderKey = (currentChoice.providerLabel || "").trim() || UNLABELED_GROUP_KEY;
    const currentIndex = providerGroups.findIndex((group) => group.groupKey === currentProviderKey);
    if (currentIndex > 0) {
      providerGroups.unshift(...providerGroups.splice(currentIndex, 1));
    }
  }

  for (const group of providerGroups) {
    // Keep the bound model and usable rows at the top of each provider group.
    group.items.sort((left, right) => {
      const selectedDelta = Number(right.key === currentModelId) - Number(left.key === currentModelId);
      if (selectedDelta !== 0) return selectedDelta;
      return Number(Boolean(left.reason)) - Number(Boolean(right.reason));
    });
  }
  groups.push(...providerGroups);
  return groups;
}

/** Native Launcher model actions in the shared conversation toolbar recipe. */
export function LauncherAssistantModelControl({
  lang, modelId, modelDisplay, choices: choicesProp, pending, selectionDisabled,
  onModelChange, onOpenSettings, showSetupAction = true,
}: {
  lang: "zh" | "en";
  modelId: string;
  modelDisplay: string;
  choices?: LauncherAssistantModelChoice[];
  pending: boolean;
  selectionDisabled: boolean;
  onModelChange: (modelId: string) => void;
  onOpenSettings?: () => void;
  showSetupAction?: boolean;
}) {
  const choices = choicesProp ?? [];
  const [open, setOpen] = useState(false);
  const [manageProviders, setManageProviders] = useState(false);
  const hasProviderBridge = typeof (globalThis as { vibelutionLauncherAssistant?: { invoke?: unknown } })
    .vibelutionLauncherAssistant?.invoke === "function";
  function changeOpen(next: boolean) {
    setOpen(next);
    if (!next) setManageProviders(false);
  }
  const [query, setQuery] = useState("");
  const [recentModelIds, setRecentModelIds] = useState<string[]>(readRecentModelIds);
  const zh = lang === "zh";
  const setupState = launcherAssistantModelSetupState(modelId, choicesProp);
  const needsSetupEntry = showSetupAction && Boolean(onOpenSettings)
    && (setupState === "unbound" || setupState === "no-usable-model");
  const label = choices.find(choice => choice.modelId === modelId)?.label || modelDisplay;
  const locked = pending || selectionDisabled;
  const groups = useMemo(
    () => launcherAssistantModelGroups(choices, lang, query, modelId, modelDisplay, recentModelIds),
    [choices, lang, modelDisplay, modelId, query, recentModelIds],
  );
  const currentChoice = choices.find((choice) => choice.modelId === modelId);
  const currentProviderKey = (currentChoice?.providerLabel || "").trim() || UNLABELED_GROUP_KEY;
  const defaultExpandedGroupKeys = [
    ...(modelId && !currentChoice ? [CURRENT_GROUP_KEY] : []),
    ...(currentChoice ? [currentProviderKey] : []),
  ];
  const enabledServiceCount = useMemo(() => launcherEnabledServiceCount(choices), [choices]);
  const providerStatusMissing = choices.length > 0
    && choices.every((choice) => choice.providerEnabled === undefined);
  const normalizedQuery = query.trim();
  const emptyLabel = normalizedQuery
    ? (zh ? "没有匹配的模型" : "No matching models")
    : (zh ? "还没有启用的模型服务" : "No enabled model services");
  const emptyDescription = normalizedQuery
    ? (zh ? "换个关键词，或检查对应服务是否已经启用。" : "Try another keyword, or check whether the corresponding service is enabled.")
    : (zh ? "在「模型连接」中启用至少一个服务并配置 API Key 后，这里会列出可用模型。" : "Enable at least one service and configure an API key in Model connection; available models will appear here.");
  const emptyAction = normalizedQuery ? (
    <VButton
      type="button"
      variant="secondary"
      className={styles.emptyAction}
      onClick={() => setQuery("")}
    >
      {zh ? "清除搜索" : "Clear search"}
    </VButton>
  ) : undefined;
  const statusNotice = selectionDisabled || providerStatusMissing ? (
    <>
      {selectionDisabled ? (
        <div role="status" className={styles.lockedNotice}>
          <Lock size={12} aria-hidden="true" className={styles.lockedIcon} />
          <span>{zh ? "模型切换已锁定" : "Model switching is locked"}</span>
        </div>
      ) : null}
      {providerStatusMissing ? (
        <p role="status" className={styles.legacyNotice}>
          {zh ? "未收到服务商状态，请更新并重启个人助理。" : "Provider status missing. Update and restart the assistant."}
        </p>
      ) : null}
    </>
  ) : undefined;
  return <div className={styles.root} data-launcher-assistant-model-control>
    <VPopover open={open} onOpenChange={changeOpen} side="top" align="end" sideOffset={6}
      aria-label={zh ? "助理模型" : "Assistant model"} contentClassName={styles.popover}
      trigger={<ConversationModelControlTrigger label={label} fullName={label} open={open} isPending={pending}
        aria-label={`${zh ? "助理模型" : "Assistant model"}: ${label}`}
      />}>
      {manageProviders && hasProviderBridge ? <LauncherProviderSwitches lang={lang} disabled={locked} />
        : <ConversationModelCandidateList
        appearance="compact"
        lang={lang}
        groups={groups}
        selectedKey={modelId}
        disabled={locked}
        query={query}
        onQueryChange={setQuery}
        defaultExpandedGroupKeys={defaultExpandedGroupKeys}
        listLabel={zh ? "助理模型候选" : "Assistant model candidates"}
        searchLabel={zh ? "搜索模型" : "Search models"}
        searchPlaceholder={zh ? "搜索模型或服务商" : "Search models or providers"}
        emptyLabel={emptyLabel}
        emptyDescription={emptyDescription}
        emptyAction={emptyAction}
        statusNotice={statusNotice}
        onSelect={(nextModelId) => {
          setRecentModelIds(rememberModelIds([nextModelId, modelId]));
          onModelChange(nextModelId);
          setOpen(false);
          setQuery("");
        }}
      />}
      {onOpenSettings ? <div className={styles.footer}>
        <span className={styles.footerSummary}>
          {enabledServiceCount > 0
            ? (zh ? `${enabledServiceCount} 个服务已启用` : `${enabledServiceCount} ${enabledServiceCount === 1 ? "service" : "services"} enabled`)
            : (zh ? "未启用服务" : "No enabled services")}
        </span>
        {hasProviderBridge ? <VButton type="button" variant="ghost" density="compact" className={styles.settingsButton}
          onPress={() => setManageProviders(current => !current)}>
          {manageProviders ? (zh ? "返回模型" : "Back to models") : (zh ? "管理服务" : "Manage services")}
        </VButton> : null}
        <VButton
          type="button"
          variant="ghost"
          density="compact"
          isDisabled={pending}
          icon={<SlidersHorizontal size={13} aria-hidden="true" />}
          className={styles.settingsButton}
          onClick={() => { changeOpen(false); setQuery(""); onOpenSettings(); }}
        >
          {zh ? "模型连接" : "Model connection"}
        </VButton>
      </div> : null}
    </VPopover>
    {needsSetupEntry ? <VButton
      type="button"
      variant="primary"
      density="compact"
      className={styles.setupButton}
      icon={<Settings2 size={13} aria-hidden="true" />}
      title={zh ? "打开模型连接，添加可用服务并完成个人助理绑定" : "Open Model connection to add a usable service and bind the assistant"}
      onClick={() => { setOpen(false); setQuery(""); onOpenSettings?.(); }}
    >
      {zh ? "模型连接" : "Model connection"}
    </VButton> : null}
  </div>;
}
