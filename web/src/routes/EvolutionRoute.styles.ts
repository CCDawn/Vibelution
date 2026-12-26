const styles = {
  datasetCatalogEmpty:
    "[grid-column:1_/_-1] [margin:0] [color:var(--fg-tertiary)] [font-size:var(--vui-font-xs)] [line-height:1.35] [overflow-wrap:anywhere]",
  datasetCatalogFilterButton: [
    "[min-height:25px] !px-2 !py-0 [border:1px_solid_var(--border-soft)] [border-radius:999px]",
    "[background:var(--vui-surface-row)] [color:var(--fg-secondary)] [font-size:var(--vui-font-xs)] [white-space:nowrap]",
    "data-[state=active]:border-[color-mix(in_srgb,var(--accent-warm)_var(--vui-alpha-line),var(--border-soft))]",
    "data-[state=active]:bg-[color-mix(in_srgb,var(--accent-warm)_var(--vui-alpha-wash-strong),var(--vui-surface-row))]",
    "data-[state=active]:text-[var(--accent-warm-2)]",
    "data-[state=active]:shadow-none",
  ].join(" "),
  datasetCatalogFilterRow:
    "flex [flex-wrap:wrap] [gap:4px] min-w-0 !border-0 !bg-transparent !p-0 !rounded-none",
  datasetCatalogBody:
    "grid [gap:7px] min-h-0 [padding:0_8px_8px]",
  datasetCatalogItem:
    "grid [grid-template-columns:minmax(0,_1fr)_auto] [gap:4px_8px] min-w-0 [padding:7px_8px] [border:1px_solid_var(--border-hairline)] [border-radius:8px] [background:var(--vui-surface-row)] [&_p]:[grid-column:1_/_-1] [&_p]:[margin:0] [&_p]:[color:var(--fg-tertiary)] [&_p]:[font-size:var(--vui-font-xs)] [&_p]:[line-height:1.35] [&_p]:[overflow-wrap:anywhere] [&_span]:[margin-right:6px] [&_span]:[color:var(--fg-secondary)] [&_span]:[font-weight:700]",
  datasetCatalogItemMain:
    "grid [gap:1px] min-w-0 [&_strong]:min-w-0 [&_strong]:[overflow:hidden] [&_strong]:[text-overflow:ellipsis] [&_strong]:[white-space:nowrap] [&_span]:min-w-0 [&_span]:[overflow:hidden] [&_span]:[text-overflow:ellipsis] [&_span]:[white-space:nowrap] [&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-xs)] [&_span]:[color:var(--fg-tertiary)] [&_span]:[font-size:var(--vui-font-xs)]",
  datasetCatalogList:
    "grid [gap:6px] min-h-0 [max-height:min(158px,_20vh)] [overflow:auto] [padding-right:2px]",
  datasetCatalogPanel:
    "min-w-0 [max-height:min(238px,_34vh)] [border:1px_solid_var(--border-hairline)] [border-radius:8px] [background:var(--vui-surface-row)] [overflow:hidden] open:[overflow:auto]",
  datasetCatalogSummary:
    "grid [grid-template-columns:minmax(0,_1fr)_auto] [align-items:center] [gap:8px] min-w-0 [padding:8px] [cursor:pointer] [list-style:none] [&::-webkit-details-marker]:hidden [&>span:first-child]:grid [&>span:first-child]:[gap:2px] [&_strong]:min-w-0 [&_strong]:[overflow:hidden] [&_strong]:[color:var(--fg-primary)] [&_strong]:[text-overflow:ellipsis] [&_strong]:[white-space:nowrap] [&_span]:[color:var(--fg-tertiary)] [&_span]:[font-size:var(--vui-font-xs)] hover:[background:var(--vui-surface-row-hover)] focus-visible:[outline:1px_solid_color-mix(in_srgb,_var(--accent-cool)_var(--vui-alpha-line-strong),_transparent)]",
  datasetCatalogStatus:
    "[align-self:start] [max-width:116px] [padding:3px_7px] [border:1px_solid_var(--border-soft)] [border-radius:999px] [background:var(--vui-surface-row)] [color:var(--fg-secondary)] [font-size:var(--vui-font-xs)] [line-height:1.2] [overflow:hidden] [text-overflow:ellipsis] [white-space:nowrap]",
} as const;

export default styles;

export const historyStyles = {
  field: "grid grid-cols-[minmax(72px,auto)_minmax(0,1fr)] gap-2 text-vui-sm",
  muted: "opacity-60",
  value: "m-0 break-words",
  detail: "min-w-0 space-y-2",
  detailTitle: "m-0 text-vui-sm font-semibold",
  detailBody: "space-y-1 text-vui-sm",
  evidenceList: "m-0 list-disc space-y-1 pl-5",
  evidenceItem: "break-words",
  stack: "space-y-4",
  fields: "m-0 grid gap-2 sm:grid-cols-2",
  paragraph: "m-0",
  multiline: "m-0 whitespace-pre-wrap",
  steps: "space-y-2",
  step: "rounded-[var(--vui-radius-panel-soft)] border border-vui-border-subtle p-2",
  stepHeader: "flex flex-wrap items-center justify-between gap-2 text-vui-sm",
  stepSummary: "mb-0 mt-1 text-vui-sm opacity-80",
  stepLink: "mt-2",
  hint: "m-0 text-vui-sm opacity-70",
  message: "m-0 text-vui-sm",
  actions: "flex flex-wrap items-center gap-2",
  columns: "grid min-h-0 gap-3 overflow-auto p-3 lg:grid-cols-[minmax(260px,0.85fr)_minmax(0,1.45fr)]",
  sidebar: "flex min-h-0 flex-col gap-3 overflow-auto",
  listHeader: "flex flex-wrap items-center justify-between gap-2",
  listTitle: "m-0 text-vui-md font-semibold",
  count: "text-vui-xs opacity-60",
  filter: "w-full",
  empty: "space-y-2 text-vui-sm",
  emptyTitle: "m-0 font-medium",
  emptyBody: "m-0 opacity-70",
  records: "flex min-h-0 flex-col gap-1.5",
  recordHeader: "flex min-w-0 items-center justify-between gap-2",
  recordTitle: "truncate text-vui-sm font-medium",
  recordKind: "shrink-0 text-vui-xs opacity-60",
  recordMeta: "mt-1 flex items-center justify-between gap-2 text-vui-xs opacity-70",
  datasets: "mt-auto border-t border-vui-border-subtle pt-3",
  panel: "min-h-[240px] min-w-0 overflow-auto",
  panelHeader: "space-y-1 border-b border-vui-border-subtle pb-3",
  panelTitle: "m-0 min-w-0 break-words text-vui-lg font-semibold",
  badge: "rounded-full border border-vui-border-subtle px-2 py-0.5 text-vui-xs",
  record: (selected: boolean) =>
    `flex w-full min-w-0 flex-col items-stretch gap-1 rounded-[var(--vui-radius-panel-soft)] border border-vui-border-subtle p-2 text-left ${selected ? "bg-vui-surface-card" : "bg-vui-surface-inset"}`,
} as const;
