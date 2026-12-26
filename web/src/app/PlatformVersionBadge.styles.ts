export const platformVersionBadgeStyles = {
  wrapper: "!inline-flex !min-h-8 !items-center !gap-1.5 !px-2 whitespace-nowrap !text-vui-xs tabular-nums text-vui-fg-secondary max-sm:!hidden max-sm:has-[[data-badge-action]]:!inline-flex",
  version: "max-sm:hidden font-medium",
  detail: "grid min-w-0 max-w-[min(20rem,80vw)] gap-1 p-3 text-vui-sm [overflow-wrap:anywhere]",
  warning: "font-semibold text-[var(--vui-status-warning-fg)]",
  pending: "font-medium text-vui-fg-secondary",
  detailActions: "flex justify-end pt-1",
} as const;
