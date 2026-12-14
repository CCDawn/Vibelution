import { ChevronRight } from "lucide-react";
import { useId, type KeyboardEvent, type MouseEvent, type ReactNode } from "react";

import { VNativeButton } from "../components/vui";
import styles from "./ConversationIndexSection.styles";

type ConversationIndexSectionProps = {
  children: ReactNode;
  className?: string;
  count: number;
  countLabel: string;
  compactCount?: boolean;
  activity?: ReactNode;
  expanded: boolean;
  label: string;
  onToggle: () => void;
  onContextMenu?: (event: MouseEvent<HTMLButtonElement>) => void;
  onKeyDown?: (event: KeyboardEvent<HTMLButtonElement>) => void;
};

export function ConversationIndexSection({
  children,
  className = "",
  count,
  countLabel,
  compactCount = false,
  activity,
  expanded,
  label,
  onToggle,
  onContextMenu,
  onKeyDown,
}: ConversationIndexSectionProps) {
  const sectionId = useId();
  const headerId = `${sectionId}-header`;
  const listId = `${sectionId}-list`;
  const sectionClassName = className
    ? `${styles.conversationGroup} ${className}`
    : styles.conversationGroup;

  const identity = (
    <span id={headerId} className={styles.conversationGroupIdentity}>
      <span className={styles.conversationGroupLabel}>{label}</span>
      {compactCount ? (
        <span className={styles.agentCount} title={countLabel} aria-label={countLabel}>{count}</span>
      ) : expanded && count > 0 ? (
        <span className={styles.conversationGroupCount} title={countLabel}>{countLabel}</span>
      ) : null}
      {activity}
    </span>
  );
  if (compactCount && count === 0) {
    return (
      <section className={sectionClassName} aria-labelledby={headerId}>
        <div className={styles.emptyAgentHeader}>{identity}</div>
      </section>
    );
  }
  return (
    <section className={sectionClassName}>
      <VNativeButton
        type="button"
        className={styles.conversationGroupHeader}
        onClick={onToggle}
        onContextMenu={onContextMenu}
        onKeyDown={onKeyDown}
        aria-haspopup={onContextMenu ? "menu" : undefined}
        aria-expanded={expanded}
        aria-controls={listId}
      >
        <ChevronRight size={14} aria-hidden="true" />
        {identity}
      </VNativeButton>
      {expanded ? (
        <div
          id={listId}
          className={styles.conversationGroupList}
          role="group"
          aria-labelledby={headerId}
        >
          {children}
        </div>
      ) : null}
    </section>
  );
}
