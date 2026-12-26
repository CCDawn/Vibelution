const styles = {
  entry:
    "mx-10 mt-3 grid min-w-0 shrink-0 [grid-template-columns:minmax(0,1fr)_auto] [align-items:center] [gap:10px] [padding:8px_10px] max-sm:mx-4 max-sm:[grid-template-columns:1fr]",
  entryCopy:
    "grid min-w-0 [gap:2px] [&_strong]:min-w-0 [&_strong]:[overflow:hidden] [&_strong]:[text-overflow:ellipsis] [&_strong]:[white-space:nowrap] [&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-xs)] [&_span]:min-w-0 [&_span]:[overflow:hidden] [&_span]:[text-overflow:ellipsis] [&_span]:[white-space:nowrap] [&_span]:[color:var(--fg-secondary)] [&_span]:[font-size:var(--vui-font-xs)]",
  entryActions: "flex min-w-0 [align-items:center] [justify-content:flex-end] [gap:8px] max-sm:[justify-content:flex-start]",
  dialogContent: "max-h-[82vh] overflow-hidden",
  dialogRoot: "grid min-w-0 [align-content:start] [gap:10px] [max-height:68vh] [overflow:auto] [padding-right:4px]",
  section: "grid min-w-0 [align-content:start] [gap:10px]",
  sectionHeader:
    "flex min-w-0 [align-items:flex-start] [justify-content:space-between] [gap:10px] max-sm:[flex-direction:column] [&_div]:grid [&_div]:min-w-0 [&_div]:[gap:3px] [&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-sm)] [&_span]:[color:var(--fg-secondary)] [&_span]:[font-size:var(--vui-font-xs)] [&_span]:[line-height:1.4]",
  templateGrid: "grid min-w-0 [grid-template-columns:repeat(auto-fit,minmax(190px,1fr))] [gap:8px]",
  templateButton:
    "!h-auto min-h-[64px] w-full min-w-0 [align-items:stretch] [justify-content:flex-start] [text-align:left] [white-space:normal] [padding:8px_9px] [&_[data-slot=button-content]]:w-full",
  templateButtonBody: "grid w-full min-w-0 [gap:4px] [white-space:normal]",
  templateTitleRow: "flex min-w-0 [align-items:center] [justify-content:space-between] [gap:6px]",
  applyRow: "flex min-w-0 [align-items:center] [justify-content:space-between] [gap:10px] max-sm:[flex-direction:column] [&_p]:m-0 [&_p]:min-w-0 [&_p]:[color:var(--fg-secondary)] [&_p]:[font-size:var(--vui-font-xs)] [&_p]:[line-height:1.42]",
  toolList: "grid min-w-0 [align-content:start] [gap:6px] [max-height:250px] [overflow:auto] [padding-right:3px]",
  toolRow:
    "flex min-w-0 [align-items:center] [justify-content:space-between] [gap:10px] [padding:7px_8px] [border:1px_solid_var(--vui-border-subtle)] [border-radius:var(--radius-control)] [background:var(--vui-surface-row)]",
  toolCopy:
    "grid min-w-0 [gap:2px] [&_strong]:min-w-0 [&_strong]:[overflow:hidden] [&_strong]:[text-overflow:ellipsis] [&_strong]:[white-space:nowrap] [&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-xs)] [&_span]:[color:var(--fg-secondary)] [&_span]:[font-size:var(--vui-font-xs)] [&_small]:[color:var(--fg-tertiary)] [&_small]:[font-size:var(--vui-font-xs)] [&_small]:[line-height:1.35]",
  gapBlock: "grid min-w-0 [gap:6px] [&>strong]:[color:var(--fg-primary)] [&>strong]:[font-size:var(--vui-font-xs)]",
  gapRow:
    "grid min-w-0 [grid-template-columns:minmax(0,1fr)_minmax(0,1.2fr)] [gap:10px] [padding:7px_8px] [border:1px_solid_var(--vui-border-subtle)] [border-radius:var(--radius-control)] [background:var(--vui-surface-row)] max-sm:[grid-template-columns:1fr] [&_div]:grid [&_div]:min-w-0 [&_div]:[gap:2px] [&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-xs)] [&_span]:min-w-0 [&_span]:[color:var(--fg-secondary)] [&_span]:[font-size:var(--vui-font-xs)] [&_span]:[overflow-wrap:anywhere] [&_p]:m-0 [&_p]:[color:var(--fg-secondary)] [&_p]:[font-size:var(--vui-font-xs)] [&_p]:[line-height:1.4]",
  draftToolBlock:
    "grid min-w-0 [gap:8px] [padding:8px] [border:1px_solid_var(--vui-border-subtle)] [border-radius:var(--radius-control)] [background:var(--vui-surface-row)]",
  draftToolHeader:
    "flex min-w-0 [align-items:flex-start] [justify-content:space-between] [gap:10px] max-sm:[flex-direction:column]",
  draftToolHeaderCopy:
    "grid min-w-0 [gap:3px] [&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-xs)] [&_span]:[color:var(--fg-secondary)] [&_span]:[font-size:var(--vui-font-xs)] [&_span]:[line-height:1.4]",
  draftToolList: "grid min-w-0 [gap:5px]",
  draftToolOption:
    "!h-auto w-full min-w-0 [align-items:flex-start] [justify-content:flex-start] [text-align:left] [white-space:normal] [padding:6px_7px] [border:1px_solid_var(--vui-border-subtle)] [border-radius:var(--radius-control)] [background:var(--vui-surface-card)] [&_[data-slot=checkbox-content]]:w-full [&_[data-slot=checkbox-content]]:[align-items:flex-start]",
  draftToolCopy:
    "grid min-w-0 [gap:1px] [&_strong]:min-w-0 [&_strong]:[overflow:hidden] [&_strong]:[text-overflow:ellipsis] [&_strong]:[white-space:nowrap] [&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-xs)] [&_small]:[color:var(--fg-secondary)] [&_small]:[font-size:var(--vui-font-xs)] [&_small]:[line-height:1.35]",
  draftManifest:
    "grid min-w-0 [gap:4px] [padding:7px_8px] [border:1px_solid_var(--vui-border-subtle)] [border-radius:var(--radius-control)] [background:var(--vui-surface-card)] [&>strong]:[color:var(--fg-primary)] [&>strong]:[font-size:var(--vui-font-xs)] [&>span]:[color:var(--fg-secondary)] [&>span]:[font-size:var(--vui-font-xs)] [&>span]:[line-height:1.4]",
  draftToolAdditions:
    "flex min-w-0 [align-items:center] [gap:6px] [flex-wrap:wrap] [&_code]:[padding:1px_5px] [&_code]:[border:1px_solid_var(--vui-border-subtle)] [&_code]:[border-radius:var(--radius-control)] [&_code]:[background:var(--vui-surface-row)] [&_code]:[color:var(--fg-primary)] [&_code]:[font-size:var(--vui-font-xs)]",
  draftActionRow:
    "flex min-w-0 [align-items:center] [justify-content:space-between] [gap:10px] max-sm:[flex-direction:column] [&>p]:m-0 [&>p]:min-w-0 [&>p]:[color:var(--fg-secondary)] [&>p]:[font-size:var(--vui-font-xs)] [&>p]:[line-height:1.42]",
  probeNotice: "m-0 [color:var(--fg-tertiary)] [font-size:var(--vui-font-xs)] [line-height:1.42]",
  factGrid: "grid min-w-0 [grid-template-columns:repeat(auto-fit,minmax(180px,1fr))] [gap:7px] [&>div]:grid [&>div]:min-w-0 [&>div]:[gap:2px] [&>div]:[padding:7px_8px] [&>div]:[border:1px_solid_var(--vui-border-subtle)] [&>div]:[border-radius:var(--radius-control)] [&>div]:[background:var(--vui-surface-row)] [&_span]:[color:var(--fg-tertiary)] [&_span]:[font-size:var(--vui-font-xs)] [&_strong]:min-w-0 [&_strong]:[overflow:hidden] [&_strong]:[text-overflow:ellipsis] [&_strong]:[white-space:nowrap] [&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-xs)]",
  workspaceRow:
    "flex min-w-0 [align-items:center] [justify-content:space-between] [gap:10px] [padding:8px] [border:1px_solid_var(--vui-border-subtle)] [border-radius:var(--radius-control)] [background:var(--vui-surface-row)] max-sm:[flex-direction:column] [&>div:first-child]:grid [&>div:first-child]:min-w-0 [&>div:first-child]:[gap:2px] [&_span]:[color:var(--fg-tertiary)] [&_span]:[font-size:var(--vui-font-xs)] [&_code]:min-w-0 [&_code]:[overflow:hidden] [&_code]:[text-overflow:ellipsis] [&_code]:[white-space:nowrap] [&_code]:[color:var(--fg-primary)] [&_code]:[font-size:var(--vui-font-xs)]",
  chips: "flex min-w-0 [align-items:center] [gap:8px] [flex-wrap:wrap]",
  executableList: "grid min-w-0 [grid-template-columns:repeat(auto-fit,minmax(210px,1fr))] [gap:6px]",
  executableRow:
    "flex min-w-0 [align-items:center] [justify-content:space-between] [gap:8px] [padding:7px_8px] [border:1px_solid_var(--vui-border-subtle)] [border-radius:var(--radius-control)] [background:var(--vui-surface-row)] [&>div]:grid [&>div]:min-w-0 [&>div]:[gap:2px] [&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-xs)] [&_span]:min-w-0 [&_span]:[overflow:hidden] [&_span]:[text-overflow:ellipsis] [&_span]:[white-space:nowrap] [&_span]:[color:var(--fg-tertiary)] [&_span]:[font-size:var(--vui-font-xs)]",
  probeResult:
    "grid min-w-0 [gap:6px] [padding:8px] [border:1px_solid_color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),_var(--vui-border-subtle))] [border-radius:var(--radius-control)] [background:var(--vui-surface-row)] [&>strong]:[color:var(--fg-primary)] [&>strong]:[font-size:var(--vui-font-xs)]",
  probeChecks: "grid min-w-0 [grid-template-columns:repeat(auto-fit,minmax(220px,1fr))] [gap:5px]",
  probeCheck:
    "flex min-w-0 [align-items:center] [gap:6px] [padding:5px_7px] [border:1px_solid_var(--vui-border-subtle)] [border-radius:var(--radius-control)] [background:var(--vui-surface-card)] [&>span]:[color:var(--fg-tertiary)] [&>span]:[font-size:var(--vui-font-xs)] [&>strong]:min-w-0 [&>strong]:[flex:1] [&>strong]:[overflow:hidden] [&>strong]:[text-overflow:ellipsis] [&>strong]:[white-space:nowrap] [&>strong]:[color:var(--fg-secondary)] [&>strong]:[font-size:var(--vui-font-xs)]",
  authorityNote:
    "[&_strong]:[color:var(--fg-primary)] [&_strong]:[font-size:var(--vui-font-xs)] [&_p]:m-0 [&_p]:[color:var(--fg-secondary)] [&_p]:[font-size:var(--vui-font-xs)] [&_p]:[line-height:1.42]",
  confirmBody: "grid min-w-0 [gap:8px] [&_p]:m-0 [&_p]:[color:var(--fg-secondary)] [&_p]:[font-size:var(--vui-font-xs)] [&_p]:[line-height:1.45]",
  errorPanel: "grid min-w-0 [gap:7px] [&_strong]:[color:var(--state-error)] [&_p]:m-0 [&_p]:[color:var(--fg-secondary)] [&_p]:[font-size:var(--vui-font-xs)]",
  muted: "m-0 [color:var(--fg-secondary)] [font-size:var(--vui-font-xs)]",
  successText: "m-0 [color:var(--state-success)] [font-size:var(--vui-font-xs)] [line-height:1.4]",
  warningText: "m-0 [color:var(--state-warning)] [font-size:var(--vui-font-xs)] [line-height:1.4]",
  errorText: "m-0 [color:var(--state-error)] [font-size:var(--vui-font-xs)] [line-height:1.4]",
} as const;

export default styles;
