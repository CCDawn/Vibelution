import overview from "./TeamResearchOverview.styles";

export default {
  ...overview,
  observation: "@container grid min-w-0 gap-3 text-vui-sm [overflow-wrap:anywhere]",
  split: "grid min-w-0 items-start gap-4 @3xl:grid-cols-2",
  experiment: "grid min-w-0 content-start gap-2 border-t border-vui-border-subtle pt-3",
  stages: "grid min-w-0 grid-cols-2 gap-2 @sm:grid-cols-3",
  stage: "grid min-w-0 content-start gap-1 border-t-2 border-vui-border-subtle pt-2",
  recorded: "grid min-w-0 content-start gap-1 border-t-2 border-[var(--accent-cool)] pt-2",
  actor: "truncate text-vui-xs text-vui-fg-secondary",
  decision: "grid min-w-0 content-start gap-2 rounded-md bg-[var(--vui-control-muted)] p-3 leading-relaxed",
} as const;
