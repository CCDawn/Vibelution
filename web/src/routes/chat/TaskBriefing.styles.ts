const styles = {
  briefControls: "flex flex-wrap items-center justify-between gap-2 border-y border-[var(--vui-border-subtle)] py-2",
  briefButtons: "flex flex-wrap items-center gap-1 [&_[aria-pressed=true]]:!bg-[var(--vui-selection-bg)] [&_[aria-pressed=true]]:!text-[var(--accent-cool)]",
  briefStats: "flex flex-wrap gap-x-5 gap-y-1 py-3 text-[length:var(--vui-font-xs)] font-medium tabular-nums text-[var(--fg-primary)]",
  briefItem: "min-w-0 border-t border-[var(--vui-border-subtle)] py-3 [overflow-wrap:anywhere] text-[length:var(--vui-font-xs)]",
  briefHeading: "flex flex-wrap items-center gap-x-3 gap-y-1",
  briefTitle: "min-w-[8ch] flex-1 text-[length:var(--vui-font-sm)] font-medium text-[var(--fg-primary)]",
  briefLine: "mt-1 line-clamp-3 text-[length:var(--vui-font-xs)] leading-relaxed text-[var(--fg-secondary)] empty:hidden",
  group: "min-w-0 pt-4",
  groupTitle: "m-0 flex items-center gap-2 pb-2 text-[length:var(--vui-font-sm)] font-semibold text-[var(--fg-primary)] [&>span]:font-normal [&>span]:text-[var(--fg-tertiary)]",
  overviewHint: "text-[length:var(--vui-font-2xs)] text-[var(--fg-tertiary)]",
  description: "mb-0 mt-2 text-[length:var(--vui-font-xs)] leading-relaxed text-[var(--fg-secondary)]",
  status_running: "text-[var(--state-success)]",
  status_approval: "text-[var(--state-warning)]",
  status_needs_continue: "text-[var(--accent-cool)]",
  status_tool_issue: "text-[var(--state-error)]",
  status_ended: "text-[var(--fg-secondary)]",
  status_ready: "text-[var(--fg-tertiary)]",
} as const;

export default styles;
