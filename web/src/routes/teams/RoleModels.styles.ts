const columns = "min-w-0 items-center gap-2 sm:grid-cols-[7rem_minmax(0,1fr)_minmax(0,1fr)]";
export default {
  body: "grid gap-4 text-vui-xs",
  row: "grid " + columns,
  head: "grid max-[639px]:hidden text-[var(--fg-secondary)] " + columns,
  label: "min-w-0 break-words font-medium",
  cell: "grid min-w-0 gap-1",
  mobile: "sm:hidden text-[var(--fg-secondary)]",
};
