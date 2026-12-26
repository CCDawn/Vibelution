import { ChevronDown, ChevronRight, Circle, CircleCheck, CirclePause, LoaderCircle, Play, TriangleAlert } from "lucide-react";
import { useId, useState } from "react";

import { VButton, VNativeButton } from "../vui";
import { dictionaryChat } from "../../i18n/domains/dictionaryChat";
import type { TodoChecklistSnapshot } from "./conversationTodoChecklistModel";
import styles from "./ConversationTodoChecklist.styles";

export type ConversationTodoChecklistProps = {
  snapshot: TodoChecklistSnapshot;
  lang: "zh" | "en" | string;
  /** Settled turns show unfinished work as paused, never as a running spinner. */
  turnSettled: boolean;
  /** Inline snapshots stay compact; the plan panel exposes the full list. */
  presentation?: "inline" | "panel";
  /** User-initiated recovery: prefill the composer draft, never auto-send. */
  onContinueUnfinished?: () => void;
  continueDisabled?: boolean;
  continueDisabledReason?: string;
};

/**
 * Turn-scoped todo checklist card (Claude Code TodoWrite paradigm): one row
 * per item — completed check, in-progress activeForm with spinner, pending
 * hollow circle — plus a completion counter. When the turn settles with
 * unfinished items, a visible warning line flags the gap and an explicit
 * action can fill a reviewable composer draft without sending it.
 */
export function ConversationTodoChecklist({
  snapshot,
  lang,
  turnSettled,
  presentation = "inline",
  onContinueUnfinished,
  continueDisabled = false,
  continueDisabledReason,
}: ConversationTodoChecklistProps) {
  const langKey = lang === "en" ? "en" : "zh";
  const [expanded, setExpanded] = useState(presentation === "panel");
  const continueHintId = useId();
  const copy = dictionaryChat[langKey];
  const counter = `${snapshot.completedCount}/${snapshot.total}`;
  const showWarning = turnSettled && snapshot.hasUnfinished;
  const showContinueAction = showWarning && Boolean(onContinueUnfinished);
  const continueHint = continueDisabled ? continueDisabledReason : copy.todoContinueDraftHint;
  const header = (
    <VNativeButton
      type="button"
      className={styles.header}
      onClick={() => setExpanded((current) => !current)}
      aria-expanded={expanded}
      data-testid="todo-checklist-toggle"
    >
      {expanded ? (
        <ChevronDown className={styles.chevron} size={14} aria-hidden="true" />
      ) : (
        <ChevronRight className={styles.chevron} size={14} aria-hidden="true" />
      )}
      <span className={styles.title}>{copy.todoChecklistTitle}</span>
      <span className={styles.counter} data-testid="todo-checklist-counter">{counter}</span>
    </VNativeButton>
  );
  return (
    <div
      className={styles.card}
      role="group"
      aria-label={copy.todoChecklistTitle}
      data-todo-checklist-settled={turnSettled ? "true" : undefined}
      data-todo-checklist-unfinished={snapshot.hasUnfinished ? "true" : undefined}
    >
      {header}
      {showWarning ? (
        <div className={styles.warningRow} data-testid="todo-checklist-warning">
          <p className={styles.warning}>
            <TriangleAlert size={13} aria-hidden="true" />
            <span>{copy.todoChecklistUnfinishedWarning}</span>
          </p>
          {showContinueAction ? (
            <div className={styles.continueAction}>
              <VButton
                type="button"
                variant="secondary"
                density="compact"
                className={styles.continueButton}
                icon={<Play size={12} aria-hidden="true" />}
                isDisabled={continueDisabled}
                aria-label={copy.todoContinueUnfinished}
                aria-describedby={continueHint ? continueHintId : undefined}
                title={continueHint}
                onClick={onContinueUnfinished}
                data-testid="todo-continue-unfinished"
              >
                {copy.todoContinueUnfinished}
              </VButton>
              {continueHint ? (
                <span id={continueHintId} className={styles.continueHint}>{continueHint}</span>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
      {expanded ? (
        <ul className={styles.list} data-testid="todo-checklist-items">
          {snapshot.items.map((item, index) => (
            <li
              key={`${index}-${item.content}`}
              className={[
                styles.item,
                item.status === "completed" ? styles.itemCompleted : "",
                item.status === "in_progress" ? styles.itemActive : "",
              ].filter(Boolean).join(" ")}
              data-todo-status={item.status}
            >
              {item.status === "completed" ? (
                <CircleCheck className={styles.checkIcon} size={14} aria-hidden="true" />
              ) : item.status === "in_progress" && turnSettled ? (
                <CirclePause className={styles.pendingIcon} size={14} aria-hidden="true" />
              ) : item.status === "in_progress" ? (
                <LoaderCircle className={styles.spinnerIcon} size={14} aria-hidden="true" />
              ) : (
                <Circle className={styles.pendingIcon} size={14} aria-hidden="true" />
              )}
              <span className={styles.itemText}>
                {item.status === "in_progress" && !turnSettled ? item.activeForm : item.content}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
