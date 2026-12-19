import { lazy, Suspense, type ReactNode, type RefObject } from "react";
import { ChevronDown, LoaderCircle, TerminalSquare } from "lucide-react";

import type { ConversationMessage, SessionTurnError } from "../../api/types";
import { assistantTurnIsInFlight, assistantTurnIsStreaming } from "../../routes/chatTurnProtocol";
import {
  buildCodexTranscriptTimelineNodes,
  createCodexTranscriptToolActivity,
  shouldAttachToolApprovalToActivity,
} from "./conversationToolActivityModel";
import { isCommentaryTranscriptCell, type CodexTranscriptCell } from "./codexTranscriptCells";
import { projectVisibleTranscriptCells } from "./codexTranscriptVisibleCells";
import {
  isNoFinalAnswerStatusContent,
  isStreamingStatusPlaceholderContent,
} from "./conversationInternalStatus";
import { isAgentInboxMessage, isGroupRoomTranscriptMessage, isTurnErrorMessage } from "./conversationMessagePredicates";
import { resolveConversationTurnWorkSummary } from "./conversationTurnWorkStatus";
import { resolveActiveTurnProgressStage } from "./conversationActiveTurnStatusPresentation";
import {
  conversationChangedFilesFromMetadata,
  fileDeliveryFollowupDraft,
  mergeConversationFileDeliveries,
} from "./conversationFileDeliveryModel";
import { buildConversationToolActivityDetailRows } from "./conversationToolActivityDetail";
import { conversationToolActivityNeedsAttention } from "./conversationToolActivityPresentation";
import { buildTurnErrorDiagnosticRows, resolveIterationLimitNotice } from "./conversationTurnErrorPresentation";
import {
  completedToolPresentationSummary,
  conversationToolPresentationLabel,
} from "./conversationToolPresentation";
import { ConversationToolActivity } from "./ConversationToolActivity";
import { ConversationProcessDisclosure } from "./ConversationProcessDisclosure";
import type { ConversationToolApprovalSurface } from "./conversationViewTypes";
import type { AgentMessageTimelineRowIdentity } from "./agentMessageTimelineRows";
import type { createCodexTranscriptCellRenderers } from "./conversationCodexTranscriptCells";
import type { createConversationCodexToolDetails } from "./conversationCodexToolDetails";
import type { createConversationResponseBlocks } from "./conversationResponseBlocks";
import styles from "./ConversationView.styles";

const ConversationFileDeliveries = lazy(() =>
  import("./ConversationFileDeliveries").then((module) => ({
    default: module.ConversationFileDeliveries,
  })),
);

type CodexCellRenderers = Pick<
  ReturnType<typeof createCodexTranscriptCellRenderers>,
  | "renderCodexProgressCell"
  | "renderCodexReasoningSummaryCell"
  | "codexTranscriptCellIcon"
  | "codexTranscriptCellTitle"
  | "codexTranscriptCellMeta"
  | "codexTranscriptVisibleSummary"
>;

type CodexToolDetails = Pick<
  ReturnType<typeof createConversationCodexToolDetails>,
  "renderCodexTranscriptToolDetailContent" | "codexTranscriptToolDetailIsEmpty"
>;

type ResponseBlocks = Pick<
  ReturnType<typeof createConversationResponseBlocks>,
  "renderResponseText" | "renderAssistantTranscriptResponseText" | "renderAssistantFileReferenceChips"
>;

export type ConversationCodexSurfaceDeps = CodexCellRenderers & CodexToolDetails & ResponseBlocks & {
  lang: "zh" | "en";
  phase?: string;
  sessionId: string;
  toolApproval: ConversationToolApprovalSurface | null;
  toolApprovalConsumedRef: RefObject<boolean>;
  turnError: SessionTurnError | null | undefined;
  turnErrorSupersededByFinalAnswer: boolean;
  imageArtifactUrlsBeforeMessage: Map<string, Set<string>>;
  activeTimelineMessageOrder: Map<string, number>;
  handleProcessDisclosureUserToggle: (summary: HTMLElement, nextExpanded: boolean) => void;
  getExpansionState: (messageId: string, section: string, defaultExpanded: boolean) => boolean;
  setExpansionState: (messageId: string, section: string, expanded: boolean) => void;
  showComposer: boolean;
  composerDisabled: boolean;
  /** Reads the live draft at call time so a memoized transcript never appends
   * onto text captured during an earlier render. */
  readComposerValue: () => string;
  composerInputRef: RefObject<HTMLTextAreaElement | null>;
  onComposerChange: (value: string) => void;
};

/**
 * Codex transcript surface host: the per-cell renderer, the process/final
 * split, the tool-approval attach ledger and the file-delivery footer.
 * Extracted from ConversationView with identical output.
 */
export function createConversationCodexSurface({
  lang,
  phase = "",
  sessionId,
  toolApproval,
  toolApprovalConsumedRef,
  turnError,
  turnErrorSupersededByFinalAnswer,
  imageArtifactUrlsBeforeMessage,
  activeTimelineMessageOrder,
  handleProcessDisclosureUserToggle,
  getExpansionState,
  setExpansionState,
  showComposer,
  composerDisabled,
  readComposerValue,
  composerInputRef,
  onComposerChange,
  renderCodexProgressCell,
  renderCodexReasoningSummaryCell,
  codexTranscriptCellIcon,
  codexTranscriptCellTitle,
  codexTranscriptCellMeta,
  codexTranscriptVisibleSummary,
  renderCodexTranscriptToolDetailContent,
  codexTranscriptToolDetailIsEmpty,
  renderResponseText,
  renderAssistantTranscriptResponseText,
  renderAssistantFileReferenceChips,
}: ConversationCodexSurfaceDeps) {
  // Failed/interrupted turns force their tool/work rows open (scene kept for
  // diagnosis): persisted turn_error, interrupted partials, and the live
  // turnError still in flight for this turn (same judgment as the banner).
  function turnWorkForceExpand(message: ConversationMessage): boolean {
    const turnId = message.role === "assistant" ? String(message.turnId || "").trim() : "";
    return isTurnErrorMessage(message)
      || message.metadata?.interrupted === true
      || Boolean(
        turnError
        && !turnErrorSupersededByFinalAnswer
        && turnId
        && String(turnError.turnId || "") === turnId,
      );
  }

  function renderCodexTranscriptCell(
    message: ConversationMessage,
    cell: CodexTranscriptCell,
    options?: { attachToolApproval?: boolean; reasoningPresentation?: "flow"; reasoningExpanded?: boolean; turnFailed?: boolean },
  ) {
    if (cell.kind === "assistant_markdown") {
      const text = cell.text?.trim() ?? "";
      if (!text || isNoFinalAnswerStatusContent(text) || isStreamingStatusPlaceholderContent(text)) {
        return null;
      }
      // Commentary is user-facing progress narration: its own lighter lane,
      // while reasoning_summary remains the collapsible thinking lane.
      if (isCommentaryTranscriptCell(cell)) {
        return renderCodexProgressCell(message.id, cell, text);
      }
      return (
        <section
          key={cell.id}
          className={[styles.codexTranscriptCell, styles.codexTranscriptAssistantCell, styles.codexTranscriptFinalCell].filter(Boolean).join(" ")}
          data-codex-transcript-cell-kind={cell.kind}
          data-codex-transcript-cell-status={cell.status}
          data-codex-transcript-cell-tone={cell.tone}
          data-codex-transcript-cell-channel={cell.channel || undefined}
          data-codex-transcript-cell-phase={cell.phase ?? ""}
          data-conversation-part-key={cell.id}
        >
          {renderAssistantTranscriptResponseText(
            text,
            assistantTurnIsStreaming(message),
            imageArtifactUrlsBeforeMessage.get(message.id),
            message.id,
          )}
          {renderAssistantFileReferenceChips(message, text)}
        </section>
      );
    }
    if (cell.kind === "reasoning_summary") {
      return renderCodexReasoningSummaryCell(message, cell, {
        presentation: options?.reasoningPresentation,
        expanded: options?.reasoningExpanded,
      });
    }
    if (cell.kind === "error_notice") {
      const iterationLimitNotice = !cell.operationIds?.length ? resolveIterationLimitNotice(cell.diagnosticSummary, lang) : "";
      const rawErrorTitle = cell.title?.trim() || (lang === "zh" ? "执行失败" : "Failed");
      const visibleErrorTitle = conversationToolPresentationLabel(rawErrorTitle, lang === "en" ? "en" : "zh");
      const errorText = iterationLimitNotice || completedToolPresentationSummary({
        cellSummary: cell.summary,
        resultPreview: cell.text,
        toolName: rawErrorTitle,
        status: cell.status,
        language: lang === "en" ? "en" : "zh",
      });
      const diagnosticRows = buildConversationToolActivityDetailRows(cell, lang === "en" ? "en" : "zh");
      const fallbackDiagnosticRows = !iterationLimitNotice && diagnosticRows.length > 0
        ? diagnosticRows
        : buildTurnErrorDiagnosticRows(cell.diagnosticSummary, lang);
      const isCompactToolFailure = Boolean(cell.operationIds?.length);
      if (isCompactToolFailure) {
        const compactErrorSummary = (
          <>
            <span className={styles.codexTranscriptCellTitle}>{visibleErrorTitle}</span>
            {cell.failureCount && cell.failureCount > 1 ? (
              <span className={styles.codexTranscriptCellMeta}>· {cell.failureCount} {lang === "zh" ? "次" : "times"}</span>
            ) : null}
            {fallbackDiagnosticRows.length > 0 ? (
              <ChevronDown className={styles.codexTranscriptInlineChevron} size={14} aria-hidden="true" />
            ) : null}
            {errorText ? <span className={styles.codexTranscriptCellMeta} aria-hidden="true">·</span> : null}
            {errorText ? <span className={styles.codexTranscriptCompactErrorSummary}>{errorText}</span> : null}
          </>
        );
        return (
          <section
            key={cell.id}
            className={[styles.codexTranscriptCell, styles.codexTranscriptProcessCell, styles.codexTranscriptCell_error].filter(Boolean).join(" ")}
            data-codex-transcript-cell-kind={cell.kind}
            data-codex-transcript-cell-status={cell.status}
            data-codex-transcript-cell-tone={cell.tone}
            data-codex-tool-error-compact="true"
            data-conversation-part-key={cell.id}
            role="status"
          >
            <span className={styles.codexTranscriptCellIcon} aria-hidden="true">
              <TerminalSquare size={14} />
            </span>
            <div className={styles.codexTranscriptCellBody}>
              {fallbackDiagnosticRows.length > 0 ? (
                <details className={styles.codexTranscriptCompactErrorDetails} data-codex-error-diagnostic="true">
                  <summary className={`${styles.codexTranscriptCellTitleRow} ${styles.codexTranscriptCompactErrorDetailsSummary}`}>
                    {compactErrorSummary}
                  </summary>
                  <dl className={styles.turnErrorReasonList}>
                    {fallbackDiagnosticRows.map((row) => (
                      <div key={`${cell.id}-${row.label}-${row.value}`} className={styles.turnErrorReasonRow}>
                        <dt>{row.label}</dt>
                        <dd>{row.value}</dd>
                      </div>
                    ))}
                  </dl>
                </details>
              ) : (
                <div className={styles.codexTranscriptCellTitleRow}>
                  {compactErrorSummary}
                </div>
              )}
            </div>
          </section>
        );
      }
      return (
        <section
          key={cell.id}
          className={[styles.codexTranscriptCell, styles.codexTranscriptProcessCell, iterationLimitNotice ? styles.codexTranscriptCell_neutral : styles.codexTranscriptCell_error].filter(Boolean).join(" ")}
          data-codex-transcript-cell-kind={cell.kind}
          data-codex-transcript-cell-status={cell.status}
          data-codex-transcript-cell-tone={iterationLimitNotice ? "warning" : cell.tone}
          data-codex-transcript-cell-channel={cell.channel || undefined}
          data-codex-transcript-cell-phase={cell.phase ?? ""}
          data-codex-transcript-cell-terminal={cell.terminal ? "true" : "false"}
          data-conversation-part-key={cell.id}
          role="status"
        >
          <span className={styles.codexTranscriptCellIcon} aria-hidden="true">
            <TerminalSquare size={14} />
          </span>
          <div className={styles.codexTranscriptCellBody}>
            <span className={styles.codexTranscriptCellTitleRow}>
              <span className={styles.codexTranscriptCellTitle}>{iterationLimitNotice ? (lang === "zh" ? "运行提示" : "Turn notice") : cell.title?.trim() || (lang === "zh" ? "执行失败" : "Failed")}</span>
            </span>
            {errorText ? (
              <div className={styles.codexTranscriptCellSummary}>{renderResponseText(errorText)}</div>
            ) : null}
            {fallbackDiagnosticRows.length > 0 ? (
              <details className={styles.operationDetailsDisclosure} data-codex-error-diagnostic="true">
                <summary className={styles.operationDetailsSummary}>
                  <span className={styles.codexTranscriptCellTitle}>{lang === "zh" ? "诊断详情" : "Diagnostics"}</span>
                  <span className={styles.operationDetailsChevronButton} aria-hidden="true">
                    <span className={styles.operationDetailsChevronClosed}>▸</span>
                    <span className={styles.operationDetailsChevronOpen}>▾</span>
                  </span>
                </summary>
                <dl className={styles.turnErrorReasonList}>
                  {fallbackDiagnosticRows.map((row) => (
                    <div key={`${cell.id}-${row.label}-${row.value}`} className={styles.turnErrorReasonRow}>
                      <dt>{row.label}</dt>
                      <dd>{row.value}</dd>
                    </div>
                  ))}
                </dl>
              </details>
            ) : null}
          </div>
        </section>
      );
    }
    if (cell.kind === "stream_tail") {
      return (
        <section
          key={cell.id}
          className={`${styles.codexTranscriptCell} ${styles.codexTranscriptProcessCell} ${styles.codexTranscriptCell_running}`}
          data-codex-transcript-cell-kind={cell.kind}
          data-codex-transcript-cell-status={cell.status}
          data-codex-transcript-cell-tone={cell.tone}
          data-conversation-part-key={cell.id}
          role="status"
          aria-live="polite"
        >
          <span className={styles.codexTranscriptCellIcon} aria-hidden="true">
            <LoaderCircle className={styles.statusSpinner} size={14} />
          </span>
          <span className={styles.codexTranscriptCellBody}>
            <span className={styles.codexTranscriptCellTitle}>{lang === "zh" ? "正在生成" : "Streaming"}</span>
          </span>
        </section>
      );
    }
    if (cell.kind === "tool_call") {
      const activity = createCodexTranscriptToolActivity([cell]);
      const attachApproval = Boolean(
        options?.attachToolApproval
        && toolApproval
        && !toolApprovalConsumedRef.current
        && shouldAttachToolApprovalToActivity(activity, toolApproval.toolName, { preferAnyOpenWhenUnmatched: true }),
      );
      if (attachApproval) {
        toolApprovalConsumedRef.current = true;
      }
      return (
        <ConversationToolActivity
          key={cell.id}
          activity={activity}
          language={lang === "en" ? "en" : "zh"}
          renderToolDetails={renderCodexTranscriptToolDetailContent}
          approvalSlot={attachApproval && toolApproval ? toolApproval.content : null}
          sessionId={sessionId}
          turnFailed={options?.turnFailed ?? turnWorkForceExpand(message)}
        />
      );
    }
    const toneClassName = styles[`codexTranscriptCell_${cell.tone}` as keyof typeof styles] ?? "";
    const icon = codexTranscriptCellIcon(cell);
    const title = codexTranscriptCellTitle(cell);
    const meta = codexTranscriptCellMeta(cell);
    const summary = codexTranscriptVisibleSummary(cell);
    return (
      <section
        key={cell.id}
        className={[styles.codexTranscriptCell, styles.codexTranscriptProcessCell, toneClassName].filter(Boolean).join(" ")}
        data-codex-transcript-cell-kind={cell.kind}
        data-codex-transcript-cell-status={cell.status}
        data-codex-transcript-cell-tone={cell.tone}
        data-codex-transcript-cell-channel={cell.channel || undefined}
        data-codex-transcript-cell-phase={cell.phase || undefined}
        data-conversation-part-key={cell.id}
        role={cell.status === "running" || cell.status === "pending" ? "status" : undefined}
        aria-live={cell.status === "running" || cell.status === "pending" ? "polite" : undefined}
      >
        <span className={styles.codexTranscriptCellIcon} aria-hidden="true">
          {icon}
        </span>
        <span className={styles.codexTranscriptCellBody}>
          <span className={styles.codexTranscriptCellTitleRow}>
            <span className={styles.codexTranscriptCellTitle}>{title}</span>
            {meta ? <span className={styles.codexTranscriptCellMeta}>{meta}</span> : null}
          </span>
          {summary ? <span className={styles.codexTranscriptCellSummary}>{summary}</span> : null}
        </span>
      </section>
    );
  }

  function renderCodexTranscriptCells(
    message: ConversationMessage,
    cells: CodexTranscriptCell[],
    rowIdentity: AgentMessageTimelineRowIdentity,
    isCompanionMode = false,
    companionVisibleSpeech = "",
  ) {
    const turnStreaming = assistantTurnIsStreaming(message);
    const stopping = phase === "stopping" && assistantTurnIsInFlight(message);
    // Evaluate the forced-open predicate once per turn row; the previous
    // per-tool-cell call re-consolidated every turn item for each tool row.
    const turnFailed = turnWorkForceExpand(message);
    const visibleCells = projectVisibleTranscriptCells(cells, turnStreaming);
    const companionSpeech = isCompanionMode ? companionVisibleSpeech.trim() : "";
    const companionErrors = isCompanionMode
      ? visibleCells.filter((cell) => cell.kind === "error_notice")
      : [];
    if (visibleCells.length === 0 && !companionSpeech) {
      return null;
    }
    const isFinalResponseCell = (cell: CodexTranscriptCell) => (
      cell.kind === "assistant_markdown" && !isCommentaryTranscriptCell(cell)
    );
    const streaming = turnStreaming;
    const processCells = isCompanionMode
      ? []
      : visibleCells.filter((cell) => !isFinalResponseCell(cell));
    const finalCells = isCompanionMode
      ? [
          ...(companionSpeech
            ? [{
                id: `${message.id}:companion-spoken`,
                kind: "assistant_markdown" as const,
                messageId: message.id,
                status: streaming ? "running" as const : "completed" as const,
                tone: streaming ? "running" as const : "neutral" as const,
                phase: "final_answer",
                text: companionSpeech,
              }]
            : []),
          ...companionErrors,
        ]
      : visibleCells.filter(isFinalResponseCell);
    if (isCompanionMode && finalCells.length === 0) {
      return null;
    }
    const renderTimelineNodes = (
      timelineCells: CodexTranscriptCell[],
      options?: { attachToolApproval?: boolean; reasoningPresentation?: "flow"; reasoningExpanded?: boolean },
    ) => {
      const nodes = buildCodexTranscriptTimelineNodes(timelineCells);
      const canAttach = Boolean(options?.attachToolApproval && toolApproval && !toolApprovalConsumedRef.current);
      const toolActivities = nodes.filter((node) => node.kind === "tool_activity");
      const matchedActivityId = canAttach
        ? (
          toolActivities.find((node) => node.kind === "tool_activity" && shouldAttachToolApprovalToActivity(
            node.activity,
            toolApproval?.toolName,
            { preferAnyOpenWhenUnmatched: false },
          ))
          ?? toolActivities.find((node) => node.kind === "tool_activity" && shouldAttachToolApprovalToActivity(
            node.activity,
            toolApproval?.toolName,
            { preferAnyOpenWhenUnmatched: true },
          ))
          ?? toolActivities[toolActivities.length - 1]
        )
        : null;
      const matchedId = matchedActivityId && matchedActivityId.kind === "tool_activity"
        ? matchedActivityId.activity.id
        : "";
      return nodes.map((node) => {
        if (node.kind !== "tool_activity") {
          if (node.cell.kind === "reasoning_summary" && options?.reasoningPresentation === "flow") {
            // Keep the first-live thought clock mounted while hidden. Expansion
            // controls visibility and ticking, never its measurement window.
            return (
              <div
                key={`reasoning:${node.cell.sourceItemId || node.cell.id}`}
                data-codex-flow-thought="true"
              >
                {renderCodexTranscriptCell(message, node.cell, { ...options, turnFailed })}
              </div>
            );
          }
          return renderCodexTranscriptCell(message, node.cell, {
            attachToolApproval: false,
            reasoningPresentation: options?.reasoningPresentation,
            turnFailed,
          });
        }
        const attachApproval = Boolean(canAttach && node.activity.id === matchedId);
        if (attachApproval) {
          toolApprovalConsumedRef.current = true;
        }
        return (
          <ConversationToolActivity
            key={node.activity.id}
            activity={node.activity}
            language={lang === "en" ? "en" : "zh"}
            renderToolDetails={renderCodexTranscriptToolDetailContent}
            toolDetailIsEmpty={codexTranscriptToolDetailIsEmpty}
            showAggregateSummary={options?.reasoningPresentation !== "flow"}
            approvalSlot={attachApproval && toolApproval ? toolApproval.content : null}
            sessionId={sessionId}
            turnFailed={turnFailed}
          />
        );
      });
    };
    // One quiet work summary precedes the process flow for each settled turn.
    const transcriptWorkSummary = message.role === "assistant"
      && message.metadata?.guidanceSegmentIsLast !== false
      && !isCompanionMode
      && !isAgentInboxMessage(message)
      && !isGroupRoomTranscriptMessage(message)
      && !assistantTurnIsStreaming(message)
      ? resolveConversationTurnWorkSummary(message)
      : null;
    const hasWorkDisclosure = processCells.length > 0 || Boolean(transcriptWorkSummary);
    const hasVisibleFinalAnswer = finalCells.some((cell) => Boolean(cell.text?.trim()));
    const hasFileDeliveries = !isCompanionMode
      && mergeConversationFileDeliveries(
        cells,
        conversationChangedFilesFromMetadata(message.metadata),
      ).files.length > 0;
    // Keep routine work quiet; preserve user choice and actionable diagnostics.
    const workExpanded = getExpansionState(
      message.id,
      "work",
      turnFailed || processCells.some(conversationToolActivityNeedsAttention),
    );
    // Keep a live or opened work record above the answer so reading order stays
    // causal; once a settled turn is folded, the quiet summary sits under the
    // final response instead of being pinned above it.
    const workLeadsAnswer = workExpanded || turnStreaming || stopping;
    // Process rows keep item order; the final answer owns its own block.
    const processSegments: Array<{ key: string; kind: "work" | "narration"; cells: CodexTranscriptCell[] }> = [];
    for (const cell of hasWorkDisclosure && !isCompanionMode ? processCells : []) {
      const kind = isCommentaryTranscriptCell(cell) ? "narration" : "work";
      const last = processSegments[processSegments.length - 1];
      if (last && last.kind === kind) {
        last.cells.push(cell);
      } else {
        processSegments.push({ key: `${kind}:${cell.id}`, kind, cells: [cell] });
      }
    }
    const workBlock = hasWorkDisclosure ? (
      <ConversationProcessDisclosure
        key="work"
        presentation="flow"
        cells={processCells}
        language={lang === "en" ? "en" : "zh"}
        messageOrder={activeTimelineMessageOrder}
        onUserToggle={handleProcessDisclosureUserToggle}
        focusScope={`${sessionId}:${rowIdentity.processKey}`}
        workExpanded={workExpanded}
        onWorkExpandedChange={(expanded) => setExpansionState(message.id, "work", expanded)}
        turnStreaming={turnStreaming || stopping}
        finalAnswerStarted={hasVisibleFinalAnswer}
        turnInProgress={assistantTurnIsInFlight(message)}
        turnStartedAt={(message.role === "assistant" ? message.turnStartedAt : undefined)
          || message.timestamp
          || undefined}
        turnItems={message.role === "assistant" ? message.turnItems : undefined}
        activeStage={stopping ? "stopping" : resolveActiveTurnProgressStage(message)}
        workSummary={transcriptWorkSummary}
        segments={processSegments.map((segment) => ({
          key: segment.key,
          kind: segment.kind,
          tools: segment.cells.filter(cell => cell.kind === "tool_call"),
          node: renderTimelineNodes(segment.cells, {
            // Approvals stay composer-adjacent only (toolApprovalFallback).
            attachToolApproval: false,
            reasoningPresentation: "flow",
          }),
        }))}
      >
        {null}
      </ConversationProcessDisclosure>
    ) : null;
    const answerBlock = finalCells.length > 0 ? (
      <div key="answer" data-codex-final-response="true">
        {renderTimelineNodes(finalCells, { attachToolApproval: false })}
      </div>
    ) : null;
    const node = (
      <div
        className={styles.codexTranscriptSurface}
        data-codex-transcript-surface="true"
        data-conversation-part-key={`${rowIdentity.messageKey}:codex-transcript`}
      >
        {workLeadsAnswer ? (
          <>
            {workBlock}
            {answerBlock}
          </>
        ) : (
          <>
            {answerBlock}
            {workBlock}
          </>
        )}
        {hasFileDeliveries ? (
          <Suspense fallback={null}>
            <ConversationFileDeliveries
              cells={cells}
              language={lang === "en" ? "en" : "zh"}
              changedFiles={conversationChangedFilesFromMetadata(message.metadata)}
              sessionId={sessionId}
              turnId={message.role === "assistant" ? message.turnId : undefined}
              onContinue={showComposer && !composerDisabled ? (path) => {
                onComposerChange(fileDeliveryFollowupDraft(readComposerValue(), path, lang === "en" ? "en" : "zh"));
                requestAnimationFrame(() => composerInputRef.current?.focus());
              } : undefined}
            />
          </Suspense>
        ) : null}
      </div>
    );
    return { hasWorkDisclosure, hasVisibleFinalAnswer, node };
  }

  return {
    turnWorkForceExpand,
    renderCodexTranscriptCell,
    renderCodexTranscriptCells,
  };
}
