import { useEffect, useId } from "react";
import { ShieldAlert } from "lucide-react";

import { VButton, VComposerApprovalCard } from "../../components/vui";
import type { SessionToolApprovalRequest } from "../../api/types";
import styles from "./ChatToolApprovalDialog.styles";
import {
  assistantActionWindowSummary,
  approvalGrantMapsToSessionTool,
  toolApprovalActionPreview,
  toolApprovalCodexButtonLabels,
  toolApprovalCodexTitle,
  toolApprovalDisplayName,
  toolApprovalSessionGrantDescription,
} from "./toolApprovalPreview";

export type ChatToolApprovalLabel = {
  id: string;
  label: string;
};

/** Facts a tool-governance request must show; the generic tool-approval
 *  layout collapses them into a bare tool name. */
export type ChatToolGovernanceApproval = {
  targetAgentLabel: string;
  proposedByLabel: string;
  grantTools: string[];
  revokeTools: string[];
  reason: string;
  riskTags: string[];
};

/** The panel contract stays untouched: the bridge carries governance facts
 *  through the existing sessionGrantScope channel under a reserved key. */
export function toolGovernanceFromScope(
  scope: Record<string, unknown> | undefined,
): ChatToolGovernanceApproval | undefined {
  const raw = scope?.__toolGovernance;
  if (!raw || typeof raw !== "object") return undefined;
  const facts = raw as Partial<ChatToolGovernanceApproval>;
  const strings = (value: unknown): string[] =>
    Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
  return {
    targetAgentLabel: typeof facts.targetAgentLabel === "string" ? facts.targetAgentLabel : "",
    proposedByLabel: typeof facts.proposedByLabel === "string" ? facts.proposedByLabel : "",
    grantTools: strings(facts.grantTools),
    revokeTools: strings(facts.revokeTools),
    reason: typeof facts.reason === "string" ? facts.reason : "",
    riskTags: strings(facts.riskTags),
  };
}

type ChatToolApprovalDialogProps = {
  lang: "zh" | "en";
  pending: boolean;
  /** Prevent approval when the caller cannot verify the displayed request. */
  approveDisabled?: boolean;
  /** Prevent rejection when the caller cannot bind the decision safely. */
  rejectDisabled?: boolean;
  /** Banner/inline guidance, e.g. approvals that must be handled in their owning card. */
  approvalNotice?: string;
  /** Composer title override, e.g. while the complete action preview is loading. */
  titleOverride?: string;
  rawTitle: string;
  riskLabel: string;
  scopeLabel: string;
  toolLabels: ChatToolApprovalLabel[];
  /** Codex-style action body (command/path preview). */
  actionPreview?: string;
  argumentSummary?: SessionToolApprovalRequest["argumentSummary"];
  /** Show the complete preview in a keyboard-scrollable area. */
  fullActionPreview?: boolean;
  sessionGrantScope?: Record<string, unknown>;
  toolName?: string;
  /** b3: assistant manage action-window projection (remaining delegation time). */
  assistantActionWindow?: SessionToolApprovalRequest["assistantActionWindow"];
  /** Tool-governance requests: render the policy delta instead of a bare tool name. */
  governance?: ChatToolGovernanceApproval;
  /** banner: composer-adjacent bar; inline: under tool activity in transcript. */
  variant?: "banner" | "inline" | "composer";
  onApprove: () => void;
  onApproveForSession?: () => void;
  /** b1: coarser opt-in tier — this tool for the rest of the session. */
  onApproveForSessionTool?: () => void;
  /** b3: approve once and open the low-risk manage action window. */
  onApproveWithActionWindow?: () => void;
  /** b3: one-click session trust for the execute/write development tools. */
  onApproveForDevelopmentBundle?: () => void;
  onReject: () => void;
};

/**
 * Compact Codex-aligned approval surface (composer-adjacent by default):
 * - Title: Allow this action? / 允许执行？
 * - Body: one-line command preview
 * - Actions: Yes · Always · No
 * - Hotkeys: y / a / n (when not pending)
 *
 * Semantics: this banner/inline surface is intentionally non-modal — it has no
 * focus trap or background blocking, so aria-modal is never declared.
 * variant === "banner" renders composer-adjacent; "inline" renders in transcript.
 */
export function ChatToolApprovalDialog({
  lang,
  pending,
  approveDisabled = false,
  rejectDisabled = false,
  approvalNotice,
  titleOverride,
  rawTitle,
  riskLabel,
  scopeLabel,
  toolLabels,
  actionPreview,
  fullActionPreview = false,
  sessionGrantScope,
  toolName,
  assistantActionWindow,
  governance,
  variant = "banner",
  onApprove,
  onApproveForSession,
  onApproveForSessionTool,
  onApproveWithActionWindow,
  onApproveForDevelopmentBundle,
  onReject,
}: ChatToolApprovalDialogProps) {
  const governanceFacts = governance ?? toolGovernanceFromScope(sessionGrantScope);
  const dialogId = useId();
  const titleId = `${dialogId}-title`;
  const scopeId = `${dialogId}-scope`;
  const riskId = `${dialogId}-risk`;
  const toolListId = `${dialogId}-tools`;
  const previewId = `${dialogId}-preview`;
  const grantId = `${dialogId}-grant`;
  const windowId = `${dialogId}-window`;
  const noticeId = `${dialogId}-notice`;
  const noticeText = String(approvalNotice || "").trim();
  const descriptionIds = `${noticeText ? `${noticeId} ` : ""}${riskId} ${scopeId} ${toolListId} ${previewId} ${grantId} ${windowId}`;
  const buttons = toolApprovalCodexButtonLabels(lang);
  const primaryToolName = toolName || toolLabels[0]?.id || "";
  const displayName = toolLabels.find((item) => item.id === primaryToolName)?.label || toolApprovalDisplayName(primaryToolName, lang);
  const preview = String(actionPreview || toolApprovalActionPreview(undefined, primaryToolName) || rawTitle || "").trim();
  const grantText = toolApprovalSessionGrantDescription(sessionGrantScope, lang, primaryToolName).trim();
  // A2b: for shell/file dev tools the "A" button performs the tool-level
  // session grant, so its label and title must state that exact semantic.
  const alwaysMapsToToolSession = approvalGrantMapsToSessionTool(primaryToolName);
  const showGrant = Boolean(grantText) && onApproveForSession;
  const riskText = String(riskLabel || "").trim();
  const scopeText = String(scopeLabel || "").trim();
  const visibleLabels = toolLabels.slice(0, 4);
  const extraCount = Math.max(0, toolLabels.length - visibleLabels.length);
  const actionWindowText = assistantActionWindowSummary(assistantActionWindow, lang).trim();

  useEffect(() => {
    if (pending || variant === "composer") {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      const target = event.target as HTMLElement | null;
      const tag = String(target?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || target?.isContentEditable) {
        return;
      }
      const key = event.key.toLowerCase();
      if (key === "y") {
        event.preventDefault();
        if (!approveDisabled) onApprove();
        return;
      }
      if (key === "a" && onApproveForSession) {
        event.preventDefault();
        if (!approveDisabled) onApproveForSession();
        return;
      }
      if (key === "n" || key === "escape") {
        if (!rejectDisabled) {
          event.preventDefault();
          onReject();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [approveDisabled, rejectDisabled, onApprove, onApproveForSession, onReject, pending, variant]);

  if (variant === "composer") {
    const lines = preview.split("\n");
    const firstLineIsFact = /^(?:项目|Project|Agent|来源项目|Source project):/i.test(lines[0] || "");
    const actionTitle = firstLineIsFact ? displayName : (lines.shift()?.trim() || displayName);
    const overrideTitle = String(titleOverride || "").trim();
    const title = overrideTitle || (approveDisabled ? (lang === "zh" ? "本次操作暂不能批准" : "This action cannot be approved yet")
      : lang === "zh" ? `允许${actionTitle}吗？` : `Allow ${actionTitle}?`);
    // Keep machine identifiers and dispatch argument blocks in the frozen details.
    const technicalFact = /^(?:页面 ID|快照 ID|元素引用|Page ID|Snapshot ID|Element reference|原操作 ID|原同步 ID|当前来源快照摘要|原授权 head|Original operation ID|Original sync ID|Current source snapshot digest|Previous authorization head|请求 ID|派遣 ID|任务 ID|审批 ID|轮次|调用|Request ID|Dispatch ID|Task ID|Approval ID|Turn|Call):/;
    let bodyLines = lines;
    if (firstLineIsFact) {
      const detailsStart = lines.findIndex((line) => /^(?:完整原始参数|Complete original arguments|目标动作摘要（不完整）|Target action summary \(incomplete\))[:：]/.test(line));
      if (detailsStart >= 0) {
        bodyLines = [...lines.slice(0, detailsStart), ...lines.slice(detailsStart).filter((line) => /^(?:正在读取完整操作|完整操作不可用|Reading complete action|Complete action unavailable)/.test(line))];
      }
    }
    bodyLines = bodyLines.filter((line) => !technicalFact.test(line));
    const description = bodyLines.join("\n").trim() || (approveDisabled ? preview : "");
    return <VComposerApprovalCard lang={lang} title={title} description={description} fullPreview={preview}
      risk={riskText} scope={scopeText} pending={pending} approveDisabled={approveDisabled} rejectDisabled={rejectDisabled}
      onApprove={onApprove} onReject={onReject} />;
  }

  return (
    <div
      className={variant === "inline" ? styles.overlayInline : styles.overlay}
      role="presentation"
      data-chat-tool-approval-variant={variant}
    >
      <section
        className={variant === "inline" ? styles.dialogInline : styles.dialog}
        role="dialog"
        aria-labelledby={titleId}
        aria-describedby={descriptionIds}
        aria-busy={pending}
      >
        <div className={styles.icon} aria-hidden="true">
          <ShieldAlert size={16} />
        </div>
        <div className={styles.body} aria-busy={pending || undefined}>
          <div className={styles.header}>
            <strong id={titleId} className={styles.headerTitle}>{governanceFacts
              ? (lang === "zh" ? "修改 Agent 工具权限？" : "Update agent tool permissions?")
              : toolApprovalCodexTitle(lang)}</strong>
            {riskText ? <span id={riskId} className={styles.scopeBadge}>{riskText}</span> : <span id={riskId} className="sr-only" />}
            {scopeText ? <span className={styles.scopeBadge} id={scopeId}>{scopeText}</span> : <span id={scopeId} className="sr-only" />}
            {displayName ? <span className={styles.scopeBadge}>{displayName}</span> : null}
          </div>
          {noticeText ? (
            <p id={noticeId} className={styles.grantDescription} data-chat-approval-notice="true">
              {noticeText}
            </p>
          ) : null}
          {governanceFacts ? (
            <div className={styles.grantDescription} data-chat-approval-governance="true">
              {governanceFacts.targetAgentLabel ? (
                <p>{lang === "zh" ? "目标 Agent：" : "Target agent: "}{governanceFacts.targetAgentLabel}</p>
              ) : null}
              {governanceFacts.grantTools.length ? (
                <p>{lang === "zh" ? "授予：" : "Grant: "}
                  {governanceFacts.grantTools.map((name) => toolApprovalDisplayName(name, lang)).join("、")}</p>
              ) : null}
              {governanceFacts.revokeTools.length ? (
                <p>{lang === "zh" ? "撤销：" : "Revoke: "}
                  {governanceFacts.revokeTools.map((name) => toolApprovalDisplayName(name, lang)).join("、")}</p>
              ) : null}
              {governanceFacts.reason ? (
                <p>{lang === "zh" ? "理由：" : "Reason: "}{governanceFacts.reason}</p>
              ) : null}
              {governanceFacts.proposedByLabel ? (
                <p>{lang === "zh" ? "提议方：" : "Proposed by: "}{governanceFacts.proposedByLabel}</p>
              ) : null}
            </div>
          ) : null}
          <pre id={previewId} className={fullActionPreview ? styles.commandPreviewFull : styles.commandPreview}
            title={preview} tabIndex={fullActionPreview ? 0 : undefined}>
            {preview || (lang === "zh" ? "（无命令预览）" : "(no command preview)")}
          </pre>
          {showGrant ? (
            <p id={grantId} className={styles.grantDescription}>{grantText}</p>
          ) : (
            <span id={grantId} className="sr-only" />
          )}
          {actionWindowText ? (
            <p id={windowId} className={styles.grantDescription} data-chat-approval-action-window>
              {actionWindowText}
            </p>
          ) : (
            <span id={windowId} className="sr-only" />
          )}
          {/* Keep labels for a11y without visual chip clutter. */}
          <div id={toolListId} className={styles.toolList} title={rawTitle} role="list">
            {visibleLabels.length
              ? visibleLabels.map((item) => (
                <span key={item.id} className={styles.toolItem} role="listitem">{item.label}</span>
              ))
              : (
                <span className={styles.toolItem} role="listitem">
                  {displayName}
                </span>
              )}
            {extraCount ? (
              <span className={styles.toolItem} role="listitem">{lang === "zh" ? `另 ${extraCount} 项` : `+${extraCount}`}</span>
            ) : null}
          </div>
          {!rejectDisabled ? <p className={styles.hotkeys}>
            {lang === "zh"
              ? onApproveForSession ? "Y 是 · A 始终 · N 否" : "Y 是 · N 否"
              : onApproveForSession ? "Y Yes · A Always · N No" : "Y Yes · N No"}
          </p> : null}
        </div>
        <div className={styles.actions}>
          <VButton
            type="button"
            className={styles.yesButton}
            onClick={onApprove}
            isDisabled={pending || approveDisabled}
            title={lang === "zh" ? "仅批准本次（Y）" : "Allow this once (Y)"}
          >
            <span>{pending
              ? buttons.resolving
              : governanceFacts
                ? (lang === "zh" ? "批准" : "Approve")
                : buttons.yes}</span>
          </VButton>
          {onApproveForSession ? (
            <VButton
              type="button"
              className={styles.alwaysButton}
              onClick={onApproveForSession}
              isDisabled={pending || approveDisabled}
              data-chat-approval-accept-session={alwaysMapsToToolSession ? "tool-session" : "durable"}
              title={alwaysMapsToToolSession
                ? (lang === "zh" ? "本会话内此工具不再询问（A）" : "Stop asking for this tool this session (A)")
                : (lang === "zh" ? "本会话始终允许同类调用（A）" : "Always allow for this session (A)")}
            >
              <span>{alwaysMapsToToolSession ? buttons.toolSession : buttons.always}</span>
            </VButton>
          ) : null}
          {onApproveForSessionTool ? (
            <VButton
              type="button"
              className={styles.alwaysButton}
              onClick={onApproveForSessionTool}
              isDisabled={pending || approveDisabled}
              data-chat-approval-accept-tool-session="true"
              title={lang === "zh" ? "本会话内此工具不再询问" : "Stop asking for this tool this session"}
            >
              <span>{buttons.toolSession}</span>
            </VButton>
          ) : null}
          {onApproveForDevelopmentBundle ? (
            <VButton
              type="button"
              className={styles.alwaysButton}
              onClick={onApproveForDevelopmentBundle}
              isDisabled={pending || approveDisabled}
              data-chat-approval-trust-development-session="true"
              title={lang === "zh"
                ? "本会话信任开发操作：cli_tool、exec_command、write_stdin、apply_diff_edit_tool、apply_patch_tool、write_file_tool 本会话内不再询问"
                : "Trust development operations this session: cli_tool, exec_command, write_stdin, apply_diff_edit_tool, apply_patch_tool, write_file_tool stop asking for this session"}
            >
              <span>{lang === "zh" ? "本会话信任开发操作" : "Trust dev tools"}</span>
            </VButton>
          ) : null}
          {onApproveWithActionWindow ? (
            <VButton
              type="button"
              className={styles.alwaysButton}
              onClick={onApproveWithActionWindow}
              isDisabled={pending || approveDisabled}
              data-chat-approval-accept-action-window="true"
              title={lang === "zh" ? "批准本次并授权未来 4 小时内同类低风险操作直办" : "Approve once and allow this low-risk action directly for 4 hours"}
            >
              <span>{buttons.actionWindow}</span>
            </VButton>
          ) : null}
          <VButton
            type="button"
            className={styles.noButton}
            onClick={onReject}
            isDisabled={pending || rejectDisabled}
            title={lang === "zh" ? "拒绝本次（N）" : "Decline (N)"}
          >
            <span>{buttons.no}</span>
          </VButton>
        </div>
      </section>
    </div>
  );
}
