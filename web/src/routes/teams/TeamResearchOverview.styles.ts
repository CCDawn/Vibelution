const styles = {
  root: "grid gap-4 p-4 text-[var(--fg-primary)]",
  header: "flex flex-wrap items-center justify-between gap-3",
  title: "text-vui-md font-semibold",
  heading: "text-vui-sm font-semibold",
  note: "text-vui-xs text-[var(--fg-secondary)]",
  sources: "grid items-start gap-3 xl:grid-cols-2",
  column: "grid content-start gap-3",
  disclosure: "mt-1 cursor-pointer text-vui-xs font-medium text-[var(--accent-cool)]",
  panel: "grid min-w-0 gap-2 p-3",
  list: "grid min-w-0 gap-2 text-vui-sm",
  row: "flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-1",
  item: "min-w-0 break-words",
  members: "flex flex-wrap gap-x-5 gap-y-2 text-vui-sm",
  bar: "flex h-2 overflow-hidden rounded bg-current/10",
  complete: "bg-[var(--state-success)]",
  active: "bg-[var(--accent-cool)]",
  progress: "grid gap-1",
} as const;

export default styles;
