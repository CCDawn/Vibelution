export const platformVersionBadgeStyles = {
  wrapper: "flex items-center gap-1.5 whitespace-nowrap text-[12px] leading-none tabular-nums text-[var(--fg-primary)]",
  version: "max-sm:hidden font-semibold",
  progress: "max-sm:hidden text-[var(--fg-secondary)]",
  serving: "max-sm:hidden font-mono text-[11px] text-[var(--fg-secondary)]",
  clock: "max-sm:hidden text-[11px] text-[var(--fg-secondary)]",
  warning: "font-semibold text-[var(--vui-status-warning-fg)]",
} as const;
