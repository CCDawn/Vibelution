import type { ReactNode } from "react";
import { ChevronsDownUp, RefreshCw, TerminalSquare } from "lucide-react";

import type { ConversationMessage, SessionTurnItem } from "../../api/types";
import type { TranslationKey } from "../../i18n/dictionaryTypes";
import {
  isCliAgentLifecycleMessage,
  isContextCompressionMarkerMessage,
  isSessionRecoveryResumedMessage,
} from "./conversationMessagePredicates";
import {
  cliAgentLifecycleDetail,
  cliAgentLifecycleLabel,
  sessionRecoveryResumedDetail,
  sessionRecoveryResumedLabel,
} from "./conversationSpecialMessagePresentation";
import styles from "./ConversationView.styles";
import recoveryStyles from "./sessionRecoveryNotice.styles";

/** Presentation tone of a context-compression checkpoint divider. */
export type ConversationCompressionDividerTone =
  | "applied"
  | "skipped_low_savings"
  | "failed_preserved";

/**
 * Backend compression statuses spell both ways ("applied" from the ledger
 * projection, "context_compression_applied" from status turn items); normalize
 * to one divider tone. Unknown statuses present as the plain applied row.
 */
function normalizeCompressionDividerTone(raw: unknown): ConversationCompressionDividerTone {
  const value = String(raw ?? "").trim().toLowerCase().replace(/^context_compression_/, "");
  if (value === "skipped_low_savings") {
    return "skipped_low_savings";
  }
  if (value === "failed_preserved") {
    return "failed_preserved";
  }
  return "applied";
}

function isCompressionStatusItem(item: SessionTurnItem) {
  return item.type === "status" && (
    String(item.diagnosticSummary?.kind ?? "").trim() === "context_compression_marker"
    || ["context_compression_applied", "context_compression_skipped_low_savings", "context_compression_failed_preserved"]
      .includes(String(item.code ?? "").trim())
  );
}

const compressionTurnBodyCache = new WeakMap<ConversationMessage, ConversationMessage>();

/** A local display view: the divider owns checkpoint statuses, never the rest of a turn. */
export function conversationCompressionTurnBody(message: ConversationMessage): ConversationMessage {
  if (message.role !== "assistant") return message;
  const cached = compressionTurnBodyCache.get(message);
  if (cached) return cached;
  const turnItems = message.turnItems.filter((item) => !isCompressionStatusItem(item));
  const body = turnItems.length === message.turnItems.length ? message : { ...message, turnItems };
  compressionTurnBodyCache.set(message, body);
  return body;
}

/**
 * Compression checkpoints reach the timeline through two carriers: server
 * projections with `metadata.kind = "context_compression_marker"` and status
 * turn items whose diagnosticSummary carries the same kind (the native Codex
 * transcript shape). Both render as one ZCode-style hairline divider instead
 * of a generic status cell; the token-saving text never renders.
 */
export function conversationCompressionDividerTone(
  message: ConversationMessage,
): ConversationCompressionDividerTone | null {
  if (isContextCompressionMarkerMessage(message)) {
    return normalizeCompressionDividerTone(message.metadata?.status);
  }
  if (message.role !== "assistant") {
    return null;
  }
  for (const item of message.turnItems) {
    if (item.type !== "status" || !isCompressionStatusItem(item)) {
      continue;
    }
    return normalizeCompressionDividerTone(item.diagnosticSummary?.status ?? item.code);
  }
  return null;
}

export type ConversationSpecialRowsDeps = {
  lang: "zh" | "en";
  t: (key: TranslationKey) => string;
  formatTimestamp: (timestamp: string) => string;
};

/**
 * Timeline specials: lifecycle/recovery notes replace the body; compression
 * dividers accompany any remaining canonical turn items or in-flight shell.
 */
export function createConversationSpecialRows({
  lang,
  t,
  formatTimestamp,
}: ConversationSpecialRowsDeps) {
  /** Returns the special row for the message, or null when it renders as a normal turn. */
  function renderTimelineSpecialRow(message: ConversationMessage, rowKey: string): ReactNode {
    if (isCliAgentLifecycleMessage(message)) {
      const detail = cliAgentLifecycleDetail(message);
      return (
        <article
          key={rowKey}
          className={styles.cliAgentLifecycleTurn}
          data-conversation-row-key={rowKey}
        >
          <span className={styles.cliAgentLifecycleIcon} aria-hidden="true">
            <TerminalSquare size={14} />
          </span>
          <span className={styles.cliAgentLifecycleText}>
            {cliAgentLifecycleLabel(message, lang)}
          </span>
          {detail ? <code className={styles.cliAgentLifecycleMeta}>{detail}</code> : null}
          {message.timestamp ? (
            <span className={styles.cliAgentLifecycleTime}>{formatTimestamp(message.timestamp)}</span>
          ) : null}
        </article>
      );
    }
    if (isSessionRecoveryResumedMessage(message)) {
      // A generic "continue" turn label repeats the recovery sentence; retain
      // meaningful task names and retry counts, with the journal unchanged.
      const detail = sessionRecoveryResumedDetail(message, lang).replace(/^(?:继续|continue)(?: · |$)/i, "");
      return (
        <article
          key={rowKey}
          className={recoveryStyles.row}
          data-session-recovery-notice
          data-conversation-row-key={rowKey}
        >
          <div className={recoveryStyles.head}>
            <span className={recoveryStyles.icon} aria-hidden="true">
              <RefreshCw size={13} />
            </span>
            <span className={recoveryStyles.label}>
              {sessionRecoveryResumedLabel(message, lang)}
            </span>
            {message.timestamp ? (
              <time className={recoveryStyles.time} dateTime={message.timestamp}>{formatTimestamp(message.timestamp)}</time>
            ) : null}
          </div>
          {detail ? <span className={recoveryStyles.detail}>{detail}</span> : null}
        </article>
      );
    }
    // Context-compression checkpoints are quiet timeline chrome, not model
    // answers: one low-contrast chip per applied/failed checkpoint. A
    // low-savings skip is hidden with a zero-height placeholder so marker-only
    // rows leave no blank line; the token-saving numbers never render.
    const compressionTone = conversationCompressionDividerTone(message);
    if (compressionTone === "skipped_low_savings") {
      return (
        <span
          key={rowKey}
          hidden
          data-conversation-row-key={rowKey}
          data-conversation-compression-divider={compressionTone}
          aria-hidden="true"
        />
      );
    }
    if (compressionTone) {
      const compressionLabel = compressionTone === "applied"
        ? t("compressionDividerApplied")
        : t("compressionDividerFailed");
      return (
        <article
          key={rowKey}
          className={[
            styles.compressionChipRow,
            compressionTone === "failed_preserved"
              ? styles.compressionChipToneWarning
              : styles.compressionChipToneApplied,
          ].filter(Boolean).join(" ")}
          data-conversation-row-key={rowKey}
          data-conversation-compression-divider={compressionTone}
        >
          <span className={styles.compressionChip}>
            <span className={styles.compressionChipIcon} aria-hidden="true">
              <ChevronsDownUp size={12} />
            </span>
            <span className={styles.compressionChipLabel}>{compressionLabel}</span>
          </span>
        </article>
      );
    }
    return null;
  }

  return { renderTimelineSpecialRow };
}
