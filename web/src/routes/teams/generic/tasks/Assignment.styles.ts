const styles = {
  header: "mb-3 flex flex-wrap justify-between gap-2",
  back: " !px-1",
  intro: "mt-2 mb-6 ",
  blocked: "mt-5 grid justify-items-start gap-4",
  stepsHeader: "mt-5 flex items-center justify-between gap-3",
  stepsTitle: "text-vui-sm",
  list: "mb-5",
  step: "grid gap-3 border-b py-4 sm:grid-cols-[1fr_180px] sm:items-center ",
  stepContent: "flex min-w-0 gap-3",
  stepNumber: "text-vui-xs leading-6 tabular-nums ",
  stepLabel: "text-vui-sm leading-6 font-semibold",
  error: "mb-3 text-[var(--vui-status-danger-fg)]",
  actions: "flex flex-wrap justify-end gap-3",
} as const;
export default styles;
