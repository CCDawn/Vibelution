const styles = {
  history: "min-w-0",
  panel: "my-2 grid min-w-0 gap-1.5 rounded-[var(--radius-control)] border border-[var(--vui-border-subtle)] bg-[var(--vui-surface-row)] p-3 text-[color:var(--fg-secondary)]",
  controls: "flex min-w-0 flex-wrap items-center gap-1.5",
  record: "min-w-0 border-t border-[var(--vui-border-subtle)]",
  body: "grid min-w-0 gap-1.5 p-1.5 [overflow-wrap:anywhere] [&_p]:m-0",
  draft: "!h-auto !min-h-40 w-full",
} as const;

export default styles;
