export const platformVersionBadgeStyles = {
  wrapper: "flex items-center gap-1.5 whitespace-nowrap text-vui-2xs leading-none tabular-nums text-[var(--fg-primary)]",
  version: "max-sm:hidden font-semibold",
  progress: "max-sm:hidden text-[var(--fg-secondary)]",
  serving: "max-sm:hidden font-mono text-vui-micro-11 text-[var(--fg-secondary)]",
  clock: "max-sm:hidden text-vui-micro-11 text-[var(--fg-secondary)]",
  warning: "font-semibold text-[var(--vui-status-warning-fg)]",
} as const;
