import shared from "./kagglePanels.styles";

export default {
  ...shared,
  heading: "flex flex-wrap items-center justify-between gap-2",
  comparison: "grid min-w-0 gap-3 border-y border-vui-border-subtle py-2 sm:grid-cols-2",
  stack: "grid min-w-0 content-start gap-2",
  result: "grid min-w-0 gap-1 rounded-md border border-vui-border-subtle p-2 tabular-nums",
  pair: "grid min-w-0 gap-2 sm:grid-cols-2",
  round: "grid min-w-0 gap-2 border-b border-vui-border-subtle pb-3 last:border-b-0 last:pb-0",
  summary: "cursor-pointer font-medium",
  answers: "mt-2 grid min-w-0 gap-2 sm:grid-cols-2",
  answer: "grid min-w-0 content-start gap-1 border-l border-vui-border-subtle pl-2 [overflow-wrap:anywhere]",
} as const;
