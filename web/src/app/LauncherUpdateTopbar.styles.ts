const styles = {
  disclosureSummary: "cursor-pointer py-1 font-medium",
  pageContent: "grid min-w-0 w-full max-w-2xl gap-3",
  sectionTitle: "m-0 text-vui-sm font-semibold",
  versionSummary: "flex flex-wrap gap-x-8 gap-y-2 text-vui-sm [&_strong]:ml-1",
  versionLabel: "font-semibold text-vui-fg",
  details: "min-w-0 text-vui-xs text-vui-fg-secondary",
  releaseNotes: "min-w-0 text-vui-sm",
  releaseNotesBody: "grid min-w-0 gap-2 pt-1 leading-relaxed",
  releaseNotesActions: "flex flex-wrap items-center gap-2",
  summary: "cursor-pointer py-2 focus-visible:outline-2",
  changes: "grid min-w-0 gap-2 text-vui-sm leading-relaxed",
  changeList: "m-0 grid gap-1 list-disc pl-5 text-vui-sm leading-relaxed [overflow-wrap:anywhere]",
  pageStatus: "text-vui-sm font-semibold",
  pageActions: "flex flex-wrap items-center gap-2 [&_button]:!min-h-9 [&_button]:!px-3 [&_button]:!text-vui-sm",
  failure: "m-0 break-words text-vui-xs leading-relaxed text-[var(--state-error)]",
  versions: "m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 border-y border-vui-border-subtle py-3 text-vui-xs",
  version: "m-0 text-right font-mono",
  metadata: "m-0 text-vui-xs leading-relaxed text-vui-fg-secondary",
  warning: "m-0 grid gap-1.5 border-l-2 border-[var(--state-warning)] pl-3 text-vui-sm leading-relaxed",
  confirmBody: "grid min-w-0 gap-2",
} as const;

export default styles;
