import { ChevronDown, ChevronRight, Plus } from "lucide-react";
import { useId, useMemo, useState } from "react";

import { type AgentAvatarOptionsPayload, type ToolBundle } from "../api/types";
import { VButton, VContextualHint, VFieldRow, VNativeButton, VNativeInput, VNativeTextarea, VStateSurface, VStringSelect, VTooltip } from "../components/vui";
import {
  buildAgentProviderChoices,
  firstAvailableModelId,
  probeStatusLabel,
  type AgentCreateDraft,
  type AgentCreatePanelModelChoice,
  type AgentCreatePreset,
  type AgentCreateSelectOption,
} from "./agent-create/agentCreateContract";
import { CreateOptionSelect } from "./agent-create/CreateOptionSelect";
import styles from "./AgentCreatePanel.styles";

export type {
  AgentCreateDraft,
  AgentCreatePanelModelChoice,
  AgentCreatePreset,
  AgentCreateSelectOption,
} from "./agent-create/agentCreateContract";

export type AgentCreatePanelCopy = {
  createAgent: string;
  createAgentTitle: string;
  createAgentName: string;
  createAgentNamePlaceholder: string;
  createAgentRole: string;
  createAgentRolePlaceholder: string;
  createAgentPersonaSummary: string;
  createAgentPersonaPlaceholder: string;
  createAgentTaskMission: string;
  createAgentTaskMissionPlaceholder: string;
  createAgentAllowedToolsPlaceholder: string;
  createAgentToolBundles: string;
  createAgentToolBundlesHint: string;
  createAgentToolBundlePreview: string;
  createAgentToolBundleEmpty: string;
  cancelCreate: string;
  creatingAgent: string;
  modeMembership: string;
  model: string;
  prompt: string;
  createAgentAvatar?: string;
  createAgentAvatarDefault?: string;
  createAgentAvatarLibrary?: string;
  createAgentAvatarLoading?: string;
  createAgentAvatarEmpty?: string;
};

type AgentCreatePanelProps = {
  copy: AgentCreatePanelCopy;
  draft: AgentCreateDraft;
  selectedModelId: string;
  isWorkSession: boolean;
  canCreate: boolean;
  pending: boolean;
  loadingOptions?: boolean;
  optionsError?: string;
  notice: { tone: "success" | "error"; text: string } | null;
  modelChoices: AgentCreatePanelModelChoice[];
  primaryModeOptions: AgentCreateSelectOption[];
  promptTemplateOptions: AgentCreateSelectOption[];
  toolBundles: ToolBundle[];
  toolBundleSummary: {
    label: string;
    meta: string;
  };
  toolBundleMeta: (bundle: ToolBundle) => string;
  presets: AgentCreatePreset[];
  lang: "zh" | "en";
  probeBusy?: boolean;
  probeSummary?: string;
  onProbeSelected?: () => void;
  onProbeCredentialReady?: () => void;
  avatarOptions?: AgentAvatarOptionsPayload | null;
  avatarOptionsPending?: boolean;
  onDraftChange: (patch: Partial<AgentCreateDraft>) => void;
  onApplyPreset: (draft: AgentCreateDraft) => void;
  onModelChange: (modelId: string) => void;
  onPrimaryModeChange: (primaryMode: string) => void;
  onToolBundleToggle: (bundleId: string, selected: boolean) => void;
  onCancel: () => void;
  onCreate: () => void;
};

export function AgentCreatePanel({
  copy,
  draft,
  selectedModelId,
  isWorkSession,
  canCreate,
  pending,
  loadingOptions = false,
  optionsError = "",
  notice,
  modelChoices,
  primaryModeOptions,
  promptTemplateOptions,
  toolBundles,
  toolBundleSummary,
  toolBundleMeta,
  presets,
  lang,
  probeBusy = false,
  probeSummary = "",
  onProbeSelected,
  onProbeCredentialReady,
  avatarOptions = null,
  avatarOptionsPending = false,
  onDraftChange,
  onApplyPreset,
  onModelChange,
  onPrimaryModeChange,
  onToolBundleToggle,
  onCancel,
  onCreate,
}: AgentCreatePanelProps) {
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [avatarLibraryOpen, setAvatarLibraryOpen] = useState(false);
  const avatarLibraryId = useId();
  const advancedPanelId = useId();
  const selectedAvatar = avatarOptions?.options.find((item) => item.path === draft.avatarImagePath);
  const avatarPreviewUrl = draft.avatarImagePath ? selectedAvatar?.url : avatarOptions?.modelDefault?.url;
  const providerChoices = useMemo(() => buildAgentProviderChoices(modelChoices, lang), [lang, modelChoices]);
  const credentialReadyCount = useMemo(
    () => modelChoices.reduce((total, model) => total + (model.available ? 1 : 0), 0),
    [modelChoices],
  );
  const probeOkCount = useMemo(
    () => modelChoices.reduce((total, model) => total + (model.probeUsable ? 1 : 0), 0),
    [modelChoices],
  );
  const selectedModel = modelChoices.find((model) => model.modelId === selectedModelId);
  const preferredProviderId = providerChoices.find((provider) => provider.available)?.id
    || providerChoices[0]?.id
    || "";
  const selectedProviderId = selectedModel?.providerId || preferredProviderId;
  const providerModels = modelChoices.filter((model) => model.providerId === selectedProviderId);
  const selectedPrompt = promptTemplateOptions.find((template) => template.value === draft.promptTemplateId)?.label || draft.promptTemplateId || "-";
  const selectedProvider = selectedModel?.providerLabel || selectedModel?.providerId || "-";
  const selectedToolBundleCount = draft.selectedToolBundleIds.length;
  const quickFillTitle = lang === "zh" ? "快速填写" : "Quick fill";
  const summaryTitle = lang === "zh" ? "创建前确认" : "Review before creation";
  const basicFieldsLabel = lang === "zh" ? "基础信息" : "Basics";
  const roleResponsibilityLabel = lang === "zh" ? "角色与职责" : "Role & responsibility";
  const roleResponsibilityHint = lang === "zh"
    ? "非会话用途需填写角色键、人物摘要和任务使命。"
    : "Non-chat modes need a role key, persona summary, and task mission.";
  const capabilityTemplateLabel = lang === "zh" ? "能力模板" : "Capability template";
  const defaultPermissionLabel = lang === "zh" ? "默认权限范围" : "Default permission scope";
  const defaultPermissionSummary = lang === "zh"
    ? "私人读写 · 网络与变更受控"
    : "Private read/write · controlled network and changes";
  const defaultPermissionHint = lang === "zh"
    ? "创建后可在高级配置中调整。"
    : "Adjustable in advanced configuration after creation.";
  const advancedSettingsLabel = lang === "zh" ? "高级设置" : "Advanced settings";
  const advancedSettingsHint = lang === "zh"
    ? "服务商、提示词、头像与批量探测"
    : "Provider, prompt, avatar, and batch probe";
  const providerLabel = lang === "zh" ? "服务商" : "Provider";
  const summaryItems = lang === "zh"
    ? [["名称", draft.displayName || "-"], ["服务商", selectedProvider], ["模型", selectedModel?.modelLabel || selectedModelId || "-"], ["探测", selectedModel ? probeStatusLabel(selectedModel.probeStatus, lang) : "-"], ["提示词", selectedPrompt], ["工具", toolBundleSummary.label]]
    : [["Name", draft.displayName || "-"], ["Provider", selectedProvider], ["Model", selectedModel?.modelLabel || selectedModelId || "-"], ["Probe", selectedModel ? probeStatusLabel(selectedModel.probeStatus, lang) : "-"], ["Prompt", selectedPrompt], ["Tools", toolBundleSummary.label]];
  const toolBundlesLabel = lang === "zh"
    ? copy.createAgentToolBundles + " · 已选 " + selectedToolBundleCount
    : copy.createAgentToolBundles + " · " + selectedToolBundleCount + " selected";
  const availabilitySummary = lang === "zh"
    ? "已配密钥 " + credentialReadyCount + "/" + modelChoices.length + " · 探测通过 " + probeOkCount
    : "Keyed " + credentialReadyCount + "/" + modelChoices.length + " · probe ok " + probeOkCount;
  const providerSelectOptions = providerChoices.map((provider) => ({
    value: provider.id,
    label: provider.label,
    disabled: !provider.available,
    description: provider.available
      ? (lang === "zh" ? provider.availableCount + " 个可尝试" : provider.availableCount + " candidate(s)")
      : (lang === "zh" ? "无密钥，不可探测" : "No credential"),
  }));
  const modelSelectOptions = providerModels.map((model) => ({
    value: model.modelId,
    // Keep credential-ready options selectable so they can be probed even before pass.
    disabled: !model.available || model.probeStatus === "probing",
    label: model.label,
    description: model.probeMessage || model.unavailableReason || probeStatusLabel(model.probeStatus, lang),
  }));

  const applyPreset = (preset: AgentCreatePreset) => {
    onApplyPreset(preset.draft);
    setAdvancedOpen(false);
  };

  return (
    <section className={styles.createAgentPanel}>
      <header className={styles.panelHeader}>
        <div className={styles.panelIntro}>
          <p className={styles.panelEyebrow}>{lang === "zh" ? "快速创建" : "Quick create"}</p>
          <p>
            {lang === "zh"
              ? "只需填写常用信息；专业配置已收起，可按需展开。"
              : "Fill in the essentials; professional settings stay collapsed until needed."}
          </p>
        </div>
        <div className={styles.advancedControl}>
          <span>{advancedSettingsHint}</span>
          <VButton
            type="button"
            variant="secondary"
            aria-expanded={advancedOpen}
            aria-controls={advancedPanelId}
            icon={advancedOpen ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronRight size={15} aria-hidden="true" />}
            onPress={() => setAdvancedOpen((open) => !open)}
          >
            {advancedSettingsLabel}
          </VButton>
        </div>
      </header>

      <section className={styles.basicForm} aria-label={basicFieldsLabel} data-testid="agent-create-basic">
        <section className={styles.basicGroup} aria-label={basicFieldsLabel}>
          <div className={styles.createAgentGrid}>
            <VFieldRow label={copy.createAgentName}>
              <VNativeInput
                autoFocus
                value={draft.displayName}
                placeholder={copy.createAgentNamePlaceholder}
                onChange={(event) => onDraftChange({ displayName: event.target.value })}
              />
            </VFieldRow>
            <VFieldRow label={copy.modeMembership}>
              <VStringSelect
                ariaLabel={copy.modeMembership}
                value={draft.primaryMode}
                onValueChange={onPrimaryModeChange}
                options={primaryModeOptions.map((mode) => ({ value: mode.value, label: mode.label }))}
              />
            </VFieldRow>
          </div>
        </section>

        <section className={styles.basicGroup} aria-label={copy.model}>
          <div className={styles.groupHeader}>
            <strong>{copy.model}</strong>
            {!loadingOptions && modelChoices.length ? <span aria-live="polite">{availabilitySummary}</span> : null}
          </div>
          {loadingOptions && !modelChoices.length ? (
            <VStateSurface
              tone="loading"
              title={lang === "zh" ? "正在加载模型选项" : "Loading model options"}
              skeletonLines={1}
            />
          ) : null}
          <div className={styles.modelRow}>
            <CreateOptionSelect
              label={copy.model}
              value={selectedModelId}
              disabled={!providerModels.length || probeBusy}
              placeholder={lang === "zh" ? "选择模型" : "Choose model"}
              options={modelSelectOptions}
              onChange={onModelChange}
            />
            <VButton
              type="button"
              variant="secondary"
              isDisabled={pending || probeBusy || !selectedModel?.available}
              onPress={() => onProbeSelected?.()}
            >
              {probeBusy && selectedModel?.probeStatus === "probing"
                ? (lang === "zh" ? "正在探测…" : "Probing…")
                : (lang === "zh" ? "探测当前模型" : "Probe selected")}
            </VButton>
          </div>
          {probeSummary ? <p className={styles.availabilitySummary} aria-live="polite">{probeSummary}</p> : null}
          {selectedModel && !selectedModel.available ? (
            <p className={styles.errorText}>
              {lang === "zh"
                ? "当前模型不可用" + (selectedModel.unavailableReason ? "：" + selectedModel.unavailableReason : "。") + "请选择已配密钥的模型，或先到配置页补齐 API Key。"
                : "Selected model is unavailable" + (selectedModel.unavailableReason ? ": " + selectedModel.unavailableReason : ".") + " Choose a keyed model or configure the API key first."}
            </p>
          ) : null}
          {selectedModel?.available && selectedModel.probeStatus === "idle" ? (
            <p className={styles.availabilitySummary}>
              {lang === "zh"
                ? "已配密钥，但尚未探测连通性。请点击「探测当前模型」后再创建。"
                : "Credentials look ready, but connectivity is unprobed. Run a probe before creating."}
            </p>
          ) : null}
          {selectedModel?.probeStatus === "fail" ? (
            <p className={styles.errorText}>
              {lang === "zh"
                ? "探测失败" + (selectedModel.probeMessage ? "：" + selectedModel.probeMessage : "。") + "请换模型或检查密钥/网络。"
                : "Probe failed" + (selectedModel.probeMessage ? ": " + selectedModel.probeMessage : ".") + " Switch model or check credentials/network."}
            </p>
          ) : null}
          {selectedModel?.probeUsable ? (
            <p className={styles.successText}>
              {lang === "zh" ? "探测通过，可以创建该 Agent。" : "Probe passed. This model can be used to create the Agent."}
            </p>
          ) : null}
          {!loadingOptions && !modelChoices.length ? (
            <p className={styles.errorText}>
              {lang === "zh" ? "请先在模型库中配置至少一个可运行模型。" : "Configure at least one runtime model in the model library first."}
            </p>
          ) : null}
          {!loadingOptions && modelChoices.length > 0 && credentialReadyCount === 0 ? (
            <p className={styles.errorText}>
              {lang === "zh"
                ? "已列出服务商，但当前没有已配密钥的模型。请先到配置页完成密钥。"
                : "Providers are listed, but no credential-ready models exist. Configure API keys first."}
            </p>
          ) : null}
        </section>

        {!isWorkSession ? (
          <section className={styles.basicGroup} aria-label={roleResponsibilityLabel}>
            <div className={styles.groupHeader}>
              <strong>{roleResponsibilityLabel}</strong>
              <span>{roleResponsibilityHint}</span>
            </div>
            <div className={styles.createAgentGrid}>
              <VFieldRow label={copy.createAgentRole} className="col-span-full">
                <VNativeInput value={draft.roleKey} placeholder={copy.createAgentRolePlaceholder} onChange={(event) => onDraftChange({ roleKey: event.target.value })} />
              </VFieldRow>
              <VFieldRow label={copy.createAgentPersonaSummary} className="col-span-full">
                <VNativeTextarea value={draft.personaSummary} placeholder={copy.createAgentPersonaPlaceholder} onChange={(event) => onDraftChange({ personaSummary: event.target.value })} />
              </VFieldRow>
              <VFieldRow label={copy.createAgentTaskMission} className="col-span-full">
                <VNativeTextarea value={draft.taskMission} placeholder={copy.createAgentTaskMissionPlaceholder} onChange={(event) => onDraftChange({ taskMission: event.target.value })} />
              </VFieldRow>
            </div>
          </section>
        ) : null}

        <section className={styles.basicGroup} aria-label={capabilityTemplateLabel}>
          <div className={styles.groupHeader}>
            <strong>{capabilityTemplateLabel}</strong>
            <span>{toolBundlesLabel}</span>
            <VContextualHint
              label={lang === "zh" ? "能力模板说明" : "Capability template details"}
              content={copy.createAgentToolBundlesHint}
              width="wide"
            />
          </div>
          {toolBundles.length ? (
            <div className={styles.createToolBundleGrid}>
              {toolBundles.map((bundle) => {
                const selected = draft.selectedToolBundleIds.includes(bundle.bundleId);
                const bundleHint = [toolBundleMeta(bundle), bundle.description].filter(Boolean).join(" | ") || bundle.label;
                return (
                  <div key={bundle.bundleId} className={selected ? styles.createToolBundleSelected : styles.createToolBundleOption}>
                    <label>
                      <VNativeInput type="checkbox" checked={selected} onChange={(event) => onToolBundleToggle(bundle.bundleId, event.target.checked)} />
                      <strong>{bundle.label}</strong>
                    </label>
                    <VContextualHint
                      label={`${bundle.label} ${lang === "zh" ? "说明" : "details"}`}
                      content={bundleHint}
                      width="wide"
                    />
                  </div>
                );
              })}
            </div>
          ) : loadingOptions ? (
            <VStateSurface
              tone="loading"
              title={lang === "zh" ? "正在加载工具模板" : "Loading tool templates"}
              skeletonLines={1}
            />
          ) : (
            <VNativeInput value={draft.allowedTools} placeholder={copy.createAgentAllowedToolsPlaceholder} onChange={(event) => onDraftChange({ allowedTools: event.target.value })} />
          )}
        </section>

        <section
          className={styles.defaultPolicy}
          aria-label={defaultPermissionLabel}
          data-testid="agent-create-default-permissions"
        >
          <strong>{defaultPermissionLabel}</strong>
          <span>{defaultPermissionSummary}</span>
          <small>{defaultPermissionHint}</small>
        </section>
      </section>

      <div id={advancedPanelId} className={advancedOpen ? styles.advancedPanel : undefined} hidden={!advancedOpen}>
        {advancedOpen ? (
          <div className={styles.finalStepLayout}>
            <div className={styles.finalStepMain}>
              {loadingOptions && (!promptTemplateOptions.length || !providerChoices.length) ? (
                <VStateSurface
                  tone="loading"
                  title={lang === "zh" ? "正在加载高级选项" : "Loading advanced options"}
                  skeletonLines={2}
                />
              ) : null}
              <VFieldRow label={providerLabel}>
                <CreateOptionSelect
                  label={providerLabel}
                  value={selectedProviderId}
                  disabled={!providerChoices.length || probeBusy}
                  placeholder={lang === "zh" ? "选择服务商" : "Choose provider"}
                  options={providerSelectOptions}
                  onChange={(providerId) => {
                    const nextModelId = firstAvailableModelId(modelChoices, providerId)
                      || modelChoices.find((model) => model.providerId === providerId)?.modelId
                      || "";
                    onModelChange(nextModelId);
                  }}
                />
              </VFieldRow>
              <div className={styles.probeActions}>
                <VButton
                  type="button"
                  variant="secondary"
                  isDisabled={pending || probeBusy || credentialReadyCount === 0}
                  onPress={() => onProbeCredentialReady?.()}
                >
                  {lang === "zh"
                    ? "探测全部已配密钥（" + credentialReadyCount + "）"
                    : "Probe all keyed (" + credentialReadyCount + ")"}
                </VButton>
              </div>
              <VFieldRow label={copy.prompt}>
                <VStringSelect
                  ariaLabel={copy.prompt}
                  value={draft.promptTemplateId}
                  onValueChange={(promptTemplateId) => onDraftChange({ promptTemplateId })}
                  options={[
                    { value: "", label: "-" },
                    ...promptTemplateOptions.map((template) => ({
                      value: template.value,
                      label: template.label,
                    })),
                  ]}
                />
              </VFieldRow>
              <div className={styles.avatarSection}>
                <div className={styles.avatarPreviewRow}>
                  <span className={styles.avatarPreview} aria-hidden="true">
                    {avatarPreviewUrl ? <img src={avatarPreviewUrl} alt="" /> : (draft.displayName.trim().slice(0, 2) || "AI")}
                  </span>
                  <div className={styles.avatarLabel}>
                    <strong>{copy.createAgentAvatar || (lang === "zh" ? "头像" : "Avatar")}</strong>
                    <small>
                      {draft.avatarImagePath
                        ? selectedAvatar?.filename || (lang === "zh" ? "图库头像" : "Library avatar")
                        : (lang === "zh" ? "模型默认" : "Model default")}
                    </small>
                  </div>
                  <VButton
                    type="button"
                    variant="secondary"
                    aria-expanded={avatarLibraryOpen}
                    aria-controls={avatarLibraryId}
                    isDisabled={pending}
                    onPress={() => setAvatarLibraryOpen((open) => !open)}
                  >
                    {avatarLibraryOpen
                      ? (lang === "zh" ? "收起图库" : "Hide library")
                      : (lang === "zh" ? "更换头像" : "Change avatar")}
                  </VButton>
                </div>
                <div id={avatarLibraryId} className={avatarLibraryOpen ? styles.avatarLibrary : undefined} hidden={!avatarLibraryOpen}>
                  {avatarLibraryOpen ? (
                    <>
                      {draft.avatarImagePath ? (
                        <VButton type="button" variant="secondary" isDisabled={pending} onPress={() => onDraftChange({ avatarImagePath: "" })}>
                          {copy.createAgentAvatarDefault || (lang === "zh" ? "使用模型默认" : "Use model default")}
                        </VButton>
                      ) : null}
                      {avatarOptionsPending ? (
                        <VStateSurface
                          tone="loading"
                          title={copy.createAgentAvatarLoading || (lang === "zh" ? "正在加载头像库" : "Loading avatar library")}
                          skeletonLines={2}
                        />
                      ) : avatarOptions?.options?.length ? (
                        <div className={styles.avatarOptionGrid} role="listbox" aria-label={copy.createAgentAvatarLibrary || (lang === "zh" ? "头像图库" : "Avatar library")}>
                          {avatarOptions.options.map((option) => {
                            const selected = option.path === draft.avatarImagePath;
                            return (
                              <VTooltip key={option.path} content={option.filename} width="compact">
                                <VNativeButton
                                  type="button"
                                  role="option"
                                  aria-selected={selected}
                                  className={selected ? styles.avatarOption + " " + styles.avatarOptionSelected : styles.avatarOption}
                                  disabled={pending}
                                  onClick={() => onDraftChange({ avatarImagePath: option.path })}
                                  aria-label={option.filename}
                                >
                                  <img src={option.url} alt="" />
                                </VNativeButton>
                              </VTooltip>
                            );
                          })}
                        </div>
                      ) : (
                        <p className={styles.availabilitySummary}>{copy.createAgentAvatarEmpty || (lang === "zh" ? "暂无可用头像文件。" : "No avatar files available.")}</p>
                      )}
                    </>
                  ) : null}
                </div>
              </div>
            </div>
            <section className={styles.createSummary} aria-label={summaryTitle}>
              <strong>{summaryTitle}</strong>
              <dl>{summaryItems.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
            </section>
          </div>
        ) : null}
      </div>

      <section className={styles.quickFill} aria-label={quickFillTitle}>
        <div className={styles.quickFillHeader}>{quickFillTitle}</div>
        <div className={styles.presetGrid}>
          {presets.map((preset) => (
            <VTooltip key={preset.id} content={preset.description} width="wide">
              <VNativeButton type="button" className={styles.presetButton} disabled={pending} onClick={() => applyPreset(preset)}>
                <strong>{preset.label}</strong>
              </VNativeButton>
            </VTooltip>
          ))}
        </div>
      </section>

      {optionsError ? <p className={styles.errorText}>{optionsError}</p> : null}
      {notice ? <p className={notice.tone === "error" ? styles.errorText : styles.successText}>{notice.text}</p> : null}
      <div className={styles.editorActions}>
        <VButton type="button" variant="secondary" isDisabled={pending} onPress={onCancel}>{copy.cancelCreate}</VButton>
        <VButton type="button" variant="primary" icon={<Plus size={15} />} isDisabled={!canCreate || pending} onPress={onCreate}>{pending ? copy.creatingAgent : copy.createAgent}</VButton>
      </div>
    </section>
  );
}
