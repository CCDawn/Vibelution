import shared from "./kagglePanels.styles";

export default {
  ...shared,
  panel: "grid min-w-0 gap-2 border-t border-vui-border-subtle pt-3",
  heading: "flex min-w-0 flex-wrap items-center justify-between gap-2",
  stack: "grid min-w-0 gap-2",
  programs: "grid min-w-0 items-start gap-2 sm:grid-cols-2",
  card: "min-w-0 rounded-md border border-vui-border-subtle p-2",
  summary: "cursor-pointer font-medium [overflow-wrap:anywhere]",
  diagnostics: "mt-2 grid max-h-40 gap-1 overflow-auto whitespace-pre-wrap text-vui-fg-secondary [overflow-wrap:anywhere]",
  source: "mt-2 max-h-64 overflow-auto rounded-md bg-[var(--vui-control-muted)] p-2 font-mono text-vui-xs",
} as const;
