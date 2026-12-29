const styles = {
  root: "grid min-w-0 gap-2",
  row: "flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-1",
  wrap: "min-w-0 [overflow-wrap:anywhere]",
  muted: "text-vui-xs text-vui-fg-secondary [overflow-wrap:anywhere]",
  roundList: "justify-self-start",
  roundPanel: "@container/round-progress grid min-w-0 gap-2",
  stages: "grid grid-cols-1 gap-1.5 @min-[18rem]/round-progress:grid-cols-2 @min-[27rem]/round-progress:grid-cols-3",
  stageItem: "min-w-0",
  stage: "grid h-full min-w-0 content-start gap-1 px-2 py-1.5",
  stageTitle: "text-vui-xs font-semibold",
  contributors: "grid gap-1 text-vui-xs [overflow-wrap:anywhere]",
  proposal: "flex flex-wrap items-center justify-between gap-x-1",
  summary: "cursor-pointer text-vui-xs font-medium text-[var(--accent-cool)]",
  blockReason: "group min-w-0 text-vui-xs",
  reasonPreview: "line-clamp-1 font-normal text-vui-fg-secondary [overflow-wrap:anywhere] group-open:hidden",
  details: "mt-1 grid gap-2 text-vui-xs",
  rationale: "whitespace-pre-wrap text-vui-fg-secondary [overflow-wrap:anywhere]",
} as const;

export default styles;
