/**
 * The Launcher model popover keeps the canonical conversation model recipe
 * (flat panel, overlay radius, soft elevation) inside a fixed shell: search
 * header, one internally scrolling candidate list and a fixed footer. The list
 * body is the shared `ConversationModelCandidateList` in compact appearance,
 * never a host-local copy.
 */
const styles = {
  root: "inline-flex min-h-7 min-w-0 max-w-full flex-wrap items-center gap-1",
  popover:
    "flex max-h-[min(80dvh,var(--radix-popover-content-available-height,80dvh))] min-h-0 min-w-0 flex-col overflow-hidden !w-[min(340px,calc(100vw-16px))] !gap-0 !rounded-[var(--vui-radius-overlay)] !border !border-[color-mix(in_srgb,var(--fg-primary)_14%,transparent)] !bg-[var(--vui-surface-panel)] !p-0 !shadow-[0_12px_32px_color-mix(in_srgb,var(--fg-primary)_12%,transparent),var(--vui-shadow-soft)]",
  footer:
    "flex shrink-0 items-center justify-between gap-2 border-t border-[var(--vui-border-subtle)] bg-[var(--vui-surface-panel)] px-2.5 py-1.5",
  footerSummary: "min-w-0 truncate pl-1 text-vui-micro-11 text-[var(--fg-tertiary)]",
  settingsButton:
    "!h-8 !min-h-8 !shrink-0 !rounded-[var(--vui-radius-control)] !border-0 !bg-transparent !px-2 !text-vui-2xs !font-medium !text-[var(--fg-secondary)] !shadow-none hover:!bg-[var(--vui-surface-row)] hover:!text-[var(--fg-primary)]",
  setupButton:
    "!h-7 !min-h-7 !max-w-full !shrink-0 !rounded-[var(--vui-radius-control)] !px-2.5 !text-vui-2xs !font-semibold !shadow-none",
  lockedNotice:
    "mx-1.5 mb-1 flex items-center gap-1.5 rounded-[var(--vui-radius-control)] bg-[var(--vui-surface-row)] px-2 py-1.5 text-vui-micro-11 text-[var(--fg-secondary)]",
  lockedIcon: "shrink-0 text-[var(--fg-tertiary)]",
  legacyNotice:
    "mx-1.5 mb-1 rounded-[var(--vui-radius-control)] bg-[var(--vui-surface-row)] px-2 py-1.5 text-vui-micro-11 text-[var(--fg-secondary)]",
  emptyAction:
    "!h-8 !min-h-8 !rounded-[var(--vui-radius-control)] !border !border-[var(--vui-border-subtle)] !bg-[var(--vui-surface-panel)] !px-2.5 !text-vui-2xs !shadow-none hover:!bg-[var(--vui-surface-row)]",
} as const;

export default styles;
