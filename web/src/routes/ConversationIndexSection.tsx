import { ChevronRight } from "lucide-react";
import { useId, type KeyboardEvent, type MouseEvent, type ReactNode } from "react";

import { VNativeButton } from "../components/vui";
import styles from "./ConversationIndexSection.styles";

type ConversationIndexSectionProps = {
  children: ReactNode;
  className?: string;
  count: number;
  countLabel: string;
  showZeroCount?: boolean;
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
  showZeroCount = false,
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
        <span id={headerId} className={styles.conversationGroupIdentity}>
          <span className={styles.conversationGroupLabel}>{label}</span>
          {(expanded && count > 0) || (showZeroCount && count === 0) ? (
            <span className={styles.conversationGroupCount} title={countLabel}>{countLabel}</span>
          ) : null}
          {activity}
        </span>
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
