const styles = {
  heading: "text-vui-sm font-semibold",
  comparison: "grid gap-1 border-t border-current/10 pt-2 text-vui-sm",
  comparisonRow: "grid grid-cols-[minmax(5rem,auto)_minmax(2rem,1fr)_auto] items-center gap-2 tabular-nums",
  track: "h-2 overflow-hidden rounded bg-current/10",
  baseline: "block h-full rounded bg-[var(--fg-tertiary)]",
  result: "block h-full rounded bg-[var(--accent-cool)]",
} as const;

export default styles;
