/**
 * Provider-grouped model menu body shared by every host that lets an operator
 * pick a model (Agent slot config and the native Launcher assistant). The
 * shell (popover, width, elevation) stays owned by each host.
 *
 * `appearance="compact"` is the Launcher provider-picker layout: fixed search
 * field, single scrolling list and compact provider/section rows. The default
 * appearance keeps the Agent slot picker geometry unchanged.
 */
const styles = {
  root: "grid min-h-0 min-w-0 gap-3 [grid-template-rows:auto_minmax(0,1fr)]",
  compactRoot: "flex min-h-0 min-w-0 flex-col",
  search: "w-full",
  compactSearchHeader: "shrink-0 px-3 pb-2 pt-3",
  compactSearchWrap: "relative min-w-0",
  compactSearchIcon:
    "pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--fg-tertiary)]",
  compactSearch:
    "!h-9 !min-h-9 !w-full !rounded-[var(--vui-radius-control)] !border !border-[var(--vui-border-subtle)] !bg-[var(--vui-surface-row)] !px-8 !py-0 !text-vui-micro-13 !text-[var(--fg-primary)] !shadow-none placeholder:!text-[var(--fg-tertiary)] hover:!border-[var(--vui-control-border)] focus-visible:!border-[color-mix(in_srgb,var(--accent-cool)_45%,var(--vui-border-subtle))] focus-visible:!bg-[var(--vui-surface-panel)] focus-visible:!ring-[color-mix(in_srgb,var(--accent-cool)_18%,transparent)] focus-visible:!ring-offset-0",
  compactSearchClear:
    "!absolute !right-1.5 !top-1/2 !z-[1] !grid !h-6 !min-h-6 !w-6 !min-w-6 !translate-y-[-50%] !place-items-center !rounded-full !border-0 !bg-transparent !p-0 !text-[var(--fg-tertiary)] !shadow-none hover:!bg-[var(--vui-control-muted)] hover:!text-[var(--fg-primary)]",
  list: "grid max-h-[320px] min-h-0 min-w-0 gap-1 overflow-y-auto overflow-x-hidden",
  compactList:
    "min-h-0 max-h-[340px] shrink overflow-y-auto overflow-x-hidden px-1.5 pb-1.5 [scrollbar-width:thin] [&::-webkit-scrollbar]:w-1.5 [&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-[color-mix(in_srgb,var(--fg-tertiary)_28%,transparent)]",
  compactStatus: "mb-1 min-w-0",
  group: "grid min-w-0 gap-1",
  compactGroup: "grid min-w-0 gap-0.5",
  compactSection:
    "mb-1.5 gap-0.5 border-b border-[var(--vui-border-subtle)] pb-1.5",
  groupHeader:
    "!flex !h-11 !min-h-11 !w-full !min-w-0 !items-center !justify-between !gap-2 !rounded-md !border-transparent ![background:var(--vui-surface-panel)] !px-2 !py-1 !text-left !shadow-none hover:!bg-vui-surface-toolbar [&_[data-slot=vui-button-content]]:!w-full [&_[data-slot=vui-button-content]]:!justify-between",
  compactGroupHeader:
    "!flex !h-[34px] !min-h-[34px] !w-full !min-w-0 !items-center !justify-between !gap-2 !rounded-[var(--vui-radius-control)] !border-0 !px-2 !py-0 !text-left !text-vui-2xs !font-normal !text-[var(--fg-primary)] !shadow-none hover:!bg-[var(--vui-surface-row)]",
  groupTitle: "flex min-w-0 items-center gap-1.5 text-vui-xs font-semibold text-[var(--fg-secondary)]",
  compactGroupTitle: "flex min-w-0 flex-1 items-center gap-2",
  badge:
    "grid size-5 shrink-0 place-items-center rounded-[var(--vui-radius-control)] border text-vui-micro-10 font-semibold leading-none",
  compactGroupLabel:
    "min-w-0 truncate text-vui-2xs font-medium text-[var(--fg-primary)]",
  compactGroupMeta: "flex shrink-0 items-center gap-1.5",
  groupChevron: "shrink-0 text-[var(--fg-tertiary)]",
  compactGroupChevron:
    "shrink-0 text-[var(--fg-tertiary)] transition-transform duration-150 motion-reduce:transition-none",
  groupChevronCollapsed: "-rotate-90",
  compactSectionLabel:
    "px-2.5 pb-0.5 pt-1 text-vui-micro-11 font-medium text-[var(--fg-tertiary)]",
  groupCount: "font-normal text-[var(--fg-tertiary)]",
  groupItems: "grid min-w-0 gap-1",
  compactGroupItems: "grid min-w-0 gap-0.5 pb-1",
  option:
    "!grid !h-auto !min-h-11 !w-full !min-w-0 !grid-cols-[minmax(0,1fr)_auto] !items-center !gap-2 !rounded-md !border-transparent ![background:transparent] !px-3 !py-2 !text-left !text-vui-xs !font-normal !shadow-none hover:![background:var(--vui-surface-toolbar)] [&_[data-slot=vui-button-content]]:contents",
  optionSelected: "![background:var(--vui-surface-toolbar)]",
  optionDisabled: "opacity-60",
  optionCompact:
    "!grid !w-full !min-w-0 !items-center !gap-x-2 !gap-y-0.5 !rounded-[var(--vui-radius-control)] !border-0 !px-2.5 !text-left !text-vui-micro-13 !font-normal !text-[var(--fg-primary)] !shadow-none",
  optionCompactCols: "!grid-cols-[minmax(0,1fr)_auto]",
  optionCompactRecentCols: "!grid-cols-[auto_minmax(0,1fr)_auto]",
  optionCompactFixedHeight: "!h-[38px] !min-h-[38px] !py-0",
  optionCompactAutoHeight: "!min-h-[38px] !h-auto !py-1.5",
  optionCompactHover: "hover:!bg-[var(--vui-surface-row)]",
  optionCompactSelected:
    "![background:color-mix(in_srgb,var(--accent-cool)_9%,transparent)] hover:!bg-[color-mix(in_srgb,var(--accent-cool)_11%,transparent)]",
  optionCompactDisabledFade: "disabled:!opacity-60",
  optionCompactSelectedDisabled: "disabled:!opacity-100",
  optionCompactLabel:
    "min-w-0 truncate text-vui-micro-13 leading-5 text-[var(--fg-primary)]",
  optionCompactLabelSelected: "font-medium",
  optionCompactMeta:
    "max-w-[96px] shrink-0 truncate text-vui-micro-11 text-[var(--fg-tertiary)]",
  optionCompactCheck: "grid w-[15px] shrink-0 place-items-center",
  optionCompactReason:
    "col-span-2 min-w-0 text-vui-micro-11 leading-4 text-[var(--status-warning-fg)]",
  optionCompactReasonRecent:
    "col-span-3 min-w-0 text-vui-micro-11 leading-4 text-[var(--status-warning-fg)]",
  compactEmptyWrap: "p-2.5",
  compactEmptyState: "!border-dashed !bg-[var(--vui-surface-row)]",
  compactEmptyActionWrap: "inline-flex min-w-0",
  optionCopy: "grid min-w-0 gap-1",
  optionTitle: "flex min-w-0 flex-wrap items-center gap-1.5 text-vui-xs font-normal text-vui-fg-primary",
  optionMeta: "flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-vui-xs text-[var(--fg-secondary)]",
  action: "shrink-0 text-right text-vui-xs font-semibold text-[var(--fg-secondary)]",
  reason: "col-span-2 min-w-0 break-words text-vui-xs leading-5 text-[var(--status-warning-fg)]",
  check: "shrink-0 text-[var(--accent-cool)]",
} as const;

export function compactOptionStyle(options: {
  recent: boolean;
  selected: boolean;
  hasReason: boolean;
}): string {
  return [
    styles.optionCompact,
    options.recent ? styles.optionCompactRecentCols : styles.optionCompactCols,
    options.hasReason ? styles.optionCompactAutoHeight : styles.optionCompactFixedHeight,
    options.recent
      ? styles.optionCompactHover
      : options.selected
        ? styles.optionCompactSelected
        : styles.optionCompactHover,
    options.recent
      ? ""
      : options.selected
        ? styles.optionCompactSelectedDisabled
        : styles.optionCompactDisabledFade,
  ].filter(Boolean).join(" ");
}

export default styles;
