const styles = {
  intents: "grid grid-cols-3 gap-2 sm:gap-3",
  intent:
    "relative grid w-full min-w-0 justify-items-center gap-1 !rounded-xl border px-1 py-3 text-left sm:justify-items-start sm:gap-1.5 sm:p-4 ",
  selected: "border-[var(--accent-cool)] bg-[var(--vui-status-info-bg)] shadow-[inset_0_0_0_0.5px_var(--accent-cool)]",
  hover: " hover:bg-[var(--vui-surface-row-hover)]",
  title: "flex flex-col items-center gap-2 sm:flex-row",
  titleText: "text-vui-xs font-semibold sm:text-vui-md ",
  outcome: "hidden text-vui-micro-13 leading-5 sm:block ",
  selectedIcon: "absolute top-4 right-4 hidden rounded-full bg-[var(--accent-cool)] p-0.5 text-white lg:block",
  progress: "min-w-0 self-start rounded-xl bg-[var(--vui-surface-rail)] p-5 lg:p-6",
  progressTitle: "mb-5 flex items-center gap-2 text-vui-sm font-semibold",
  step: "relative flex items-start gap-3 pb-5 last:pb-0",
  connector: "absolute top-7 bottom-0 left-3.5 border-l ",
  completedLine: "border-[var(--accent-cool)]",
  marker: "relative grid size-7 shrink-0 place-items-center rounded-full border text-vui-micro-13 font-medium ",
  completedMarker: "border-transparent bg-[var(--accent-cool)] text-white",
  activeMarker: "border-[var(--accent-cool)] bg-[var(--vui-surface-panel)] ",
  pendingMarker: "bg-[var(--vui-surface-panel)] ",
  description: "min-w-0",
  stepTitle: "text-vui-xs leading-6 font-medium ",
  stepDetail: "mt-0.5 text-vui-micro-13 leading-5 ",
} as const;
export default styles;
