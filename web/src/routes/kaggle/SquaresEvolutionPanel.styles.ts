import shared from "./kagglePanels.styles";

export default {
  ...shared,
  stack: "grid min-w-0 content-start gap-2",
  lanes: "grid min-w-0 gap-2 @xl:grid-cols-3",
  card: "grid min-w-0 content-start gap-1 rounded-md border border-vui-border-subtle p-2 [overflow-wrap:anywhere]",
  chart: "grid min-w-0 gap-1 rounded-md border border-vui-border-subtle p-2",
  graph: "h-auto w-full text-vui-fg-secondary",
  memory: "grid min-w-0 gap-2 border-t border-vui-border-subtle pt-3",
  entries: "grid max-h-96 min-w-0 gap-1 overflow-auto",
  hash: "font-mono text-vui-xs",
  source: "mt-1 max-h-64 overflow-auto rounded-md bg-[var(--vui-control-muted)] p-2 font-mono text-vui-xs",
} as const;
