import type { AgentSupervisionPolicy } from "../api/types";
import { VButton, VCheckbox, VFieldRow, VSettingsFormPage, VStringSelect, VTooltip } from "../components/vui";
import {
  agentConfigFormPageClass,
  agentConfigActionsClass,
  agentConfigContentClass,
  agentConfigEditorClass,
  agentConfigFooterClass,
  agentConfigPrimaryButtonClass,
  agentConfigQuietButtonClass,
  agentConfigRowClass,
  agentConfigSelectClass,
} from "./agentConfigForm.styles";
import styles from "./AgentRuntimePolicyPanel.styles";

export type AgentRuntimePolicyPanelCopy = {
  allowWakeMessages: string;
  communication: string;
  context: string;
  evidenceLevel: string;
  requiresReview: string;
  resetConfig: string;
  reviewMode: string;
  saveRuntimePolicy: string;
  savingRuntimePolicy: string;
  supervisionEnabled: string;
  supervisionPolicyTitle: string;
};

export type AgentRuntimePolicyPanelNotice = {
  tone: string;
  text: string;
} | null;

export type AgentRuntimePolicyPanelProps = {
  copy: AgentRuntimePolicyPanelCopy;
  lang: "zh" | "en";
  roleLabel: string;
  dirtyLabel: string;
  cleanLabel: string;
  isDirty: boolean;
  isPending: boolean;
  canSave: boolean;
  notice: AgentRuntimePolicyPanelNotice;
  allowWakeMessages: boolean;
  supervisionPolicyDraft: AgentSupervisionPolicy;
  inboxPendingCount: number;
  groupContextEventCount: number;
  onAllowWakeMessagesChange: (value: boolean) => void;
  onUpdateSupervisionPolicy: (patch: Partial<AgentSupervisionPolicy>) => void;
  onReset: () => void;
  onSave: () => void;
};

export function AgentRuntimePolicyPanel({
  copy,
  lang,
  roleLabel,
  dirtyLabel,
  cleanLabel,
  isDirty,
  isPending,
  canSave,
  notice,
  allowWakeMessages,
  supervisionPolicyDraft,
  inboxPendingCount,
  groupContextEventCount,
  onAllowWakeMessagesChange,
  onUpdateSupervisionPolicy,
  onReset,
  onSave,
}: AgentRuntimePolicyPanelProps) {
  const footer = (
    <div className={agentConfigActionsClass}>
      <span className={isDirty ? styles.pendingStatus : styles.savedStatus} aria-live="polite">
        {isDirty ? dirtyLabel : cleanLabel}
      </span>
      <div>
        <VButton
          type="button"
          className={agentConfigQuietButtonClass}
          variant="secondary"
          aria-label={lang === "zh" ? "重置运行策略" : "Reset runtime policy"}
          isDisabled={!isDirty || isPending}
          onPress={onReset}
        >
          {copy.resetConfig}
        </VButton>
        <VButton
          type="button"
          className={agentConfigPrimaryButtonClass}
          variant="primary"
          aria-label={isPending ? copy.savingRuntimePolicy : copy.saveRuntimePolicy}
          isDisabled={!canSave || isPending}
          onPress={onSave}
        >
          {isPending ? (lang === "zh" ? "保存中…" : "Saving…") : (lang === "zh" ? "保存" : "Save")}
        </VButton>
      </div>
    </div>
  );

  return (
    <VSettingsFormPage
      className={agentConfigFormPageClass}
      ariaLabel={`${copy.communication} · ${roleLabel}`}
      title=""
      headerClassName="hidden"
      bodyClassName={agentConfigEditorClass}
      footerClassName={agentConfigFooterClass}
      footer={footer}
    >
      <div className={agentConfigContentClass}>
        <section className={styles.fieldSection}>
          <h3>{copy.communication}</h3>
          <VFieldRow label={copy.allowWakeMessages} className={agentConfigRowClass}>
            <VCheckbox
              aria-label={copy.allowWakeMessages}
              isSelected={allowWakeMessages}
              onChange={onAllowWakeMessagesChange}
            />
          </VFieldRow>
        </section>
        <section className={styles.fieldSection}>
          <h3>
            <VTooltip
              width="wide"
              content={(
                <span className={styles.policyMeta}>
                  <span>{copy.communication}: {inboxPendingCount} pending</span>
                  <span>{copy.context}: {groupContextEventCount} group events</span>
                </span>
              )}
            >
              <span
                className={styles.policyMetaTrigger}
                tabIndex={0}
                aria-label={`${copy.supervisionPolicyTitle}：${copy.communication} ${inboxPendingCount} pending；${copy.context} ${groupContextEventCount} group events`}
              >
                {lang === "zh" ? "监督" : "Supervision"}
              </span>
            </VTooltip>
          </h3>
          <VFieldRow label={copy.supervisionEnabled} className={agentConfigRowClass}>
            <VCheckbox
              aria-label={copy.supervisionEnabled}
              isSelected={supervisionPolicyDraft.supervisionEnabled}
              onChange={(value) => onUpdateSupervisionPolicy({ supervisionEnabled: value })}
            />
          </VFieldRow>
          <VFieldRow label={copy.requiresReview} className={agentConfigRowClass}>
            <VCheckbox
              aria-label={copy.requiresReview}
              isSelected={supervisionPolicyDraft.requiresReview}
              isDisabled={supervisionPolicyDraft.reviewMode === "required" || supervisionPolicyDraft.reviewMode === "disabled"}
              onChange={(value) => onUpdateSupervisionPolicy({ requiresReview: value })}
            />
          </VFieldRow>
          <VFieldRow label={copy.reviewMode} className={agentConfigRowClass}>
            <VStringSelect
              ariaLabel={copy.reviewMode}
              className={agentConfigSelectClass}
              value={supervisionPolicyDraft.reviewMode}
              onValueChange={(reviewMode) => onUpdateSupervisionPolicy({ reviewMode })}
              options={[
                { value: "advisory", label: lang === "zh" ? "建议" : "Advisory" },
                { value: "required", label: lang === "zh" ? "强制" : "Required" },
                { value: "disabled", label: lang === "zh" ? "关闭" : "Disabled" },
              ]}
            />
          </VFieldRow>
          <VFieldRow label={copy.evidenceLevel} className={agentConfigRowClass}>
            <VStringSelect
              ariaLabel={copy.evidenceLevel}
              className={agentConfigSelectClass}
              value={supervisionPolicyDraft.evidenceLevel}
              onValueChange={(evidenceLevel) => onUpdateSupervisionPolicy({ evidenceLevel })}
              options={[
                { value: "light", label: lang === "zh" ? "轻量" : "Light" },
                { value: "standard", label: lang === "zh" ? "标准" : "Standard" },
                { value: "strict", label: lang === "zh" ? "严格" : "Strict" },
              ]}
            />
          </VFieldRow>
        </section>
        {notice ? (
          <p aria-live="polite" className={notice.tone === "error" ? styles.errorText : styles.successText}>
            {notice.text}
          </p>
        ) : null}
      </div>
    </VSettingsFormPage>
  );
}
