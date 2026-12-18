import { CircleHelp } from "lucide-react";
import { type ReactNode } from "react";

import { VNativeButton } from "./VNativeButton";
import { VTooltip, type VTooltipTone, type VTooltipWidth } from "./VTooltip";

export type VContextualHintProps = {
  label: string;
  content: ReactNode;
  className?: string;
  tone?: VTooltipTone;
  width?: VTooltipWidth;
};

export function VContextualHint({
  label,
  content,
  className,
  tone = "neutral",
  width = "default",
}: VContextualHintProps) {
  return (
    <VTooltip content={content} tone={tone} width={width}>
      <VNativeButton
        type="button"
        data-vui="contextual-hint"
        aria-label={label}
        className={[
          "inline-flex size-8 min-h-8 min-w-8 shrink-0 -m-[7px] items-center justify-center !rounded border-0 bg-transparent p-0 text-[color-mix(in_srgb,var(--fg-tertiary)_72%,transparent)] transition-[color,background] duration-150 motion-reduce:transition-none hover:bg-vui-control-muted hover:text-vui-fg-secondary focus-visible:outline-none focus-visible:bg-vui-control-muted focus-visible:text-vui-fg-primary focus-visible:shadow-[var(--vui-shadow-focus)] max-[720px]:size-11 max-[720px]:min-h-11 max-[720px]:min-w-11 max-[720px]:-m-[13px]",
          className,
        ]
          .filter(Boolean)
          .join(" ")}
      >
        <CircleHelp size={13} strokeWidth={1.4} aria-hidden="true" />
      </VNativeButton>
    </VTooltip>
  );
}
