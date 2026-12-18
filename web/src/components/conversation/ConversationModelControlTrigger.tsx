import { ChevronDown } from "lucide-react";
import { forwardRef } from "react";

import { VButton, type VButtonProps } from "../vui";
import styles from "./ConversationModelControlTrigger.styles";

type ConversationModelControlTriggerProps = Omit<
  VButtonProps,
  "children" | "icon" | "trailingIcon" | "className" | "title" | "contentLayout" | "variant" | "density"
> & {
  label: string;
  fullName?: string;
  /** Compact current reasoning-effort label; omitted when the model exposes no levels. */
  effort?: string;
  open: boolean;
};

/** Shared presentation only; each host owns its model actions and popover. */
export const ConversationModelControlTrigger = forwardRef<
  HTMLButtonElement,
  ConversationModelControlTriggerProps
>(function ConversationModelControlTrigger({ label, fullName = label, effort, open, ...props }, ref) {
  return (
    <VButton
      {...props}
      ref={ref}
      type="button"
      variant="ghost"
      contentLayout="plain"
      className={styles.trigger}
      aria-haspopup="dialog"
      aria-expanded={open}
      data-open={open ? "true" : "false"}
      data-vui="conversation-model-control-trigger"
      title={fullName}
    >
      <span className={styles.label}>{label}</span>
      {effort ? <span className={styles.effort} data-vui="conversation-model-control-effort">{effort}</span> : null}
      <ChevronDown
        className={`${styles.chevron} ${open ? styles.chevronOpen : ""}`}
        size={12}
        aria-hidden="true"
      />
    </VButton>
  );
});
