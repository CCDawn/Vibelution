
const styles = {
  trigger: "min-w-0 max-[420px]:shrink-0 max-[420px]:[&_[data-slot=vui-button-label]]:sr-only",
  dialog: "max-w-[calc(100%_-_1rem)]",
  body: "grid min-w-0 gap-3",
  project: "grid gap-1",
  projectControls: "flex min-w-0 items-center gap-2",
  projectSelect: "min-w-0 flex-1",
  modes: "flex flex-wrap gap-1",
  list: "grid border-y border-vui-border-hairline divide-y divide-vui-border-hairline",
  row: "flex min-w-0 items-center justify-between gap-2 px-1.5",
  permissionName: "grid min-w-0 gap-0.5 py-1 [overflow-wrap:anywhere]",
  detail: "block text-vui-xs text-vui-fg-secondary",
  granted: "shrink-0 text-vui-xs font-medium text-vui-fg-primary",
  missing: "shrink-0 text-vui-xs text-vui-fg-secondary",
  advanced: "cursor-pointer rounded-[var(--radius-control)] px-1.5 py-2 font-medium text-vui-fg-primary focus-visible:outline-2",
  changes: "grid max-h-[min(20dvh,6rem)] w-full gap-0.5 overflow-auto text-vui-xs text-vui-fg-secondary [overflow-wrap:anywhere]",
} as const;

export default styles;
