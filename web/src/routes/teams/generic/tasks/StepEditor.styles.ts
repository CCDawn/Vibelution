const styles = {
  dialog: "!w-[94vw] !max-w-[920px]",
  editor: "grid min-w-0 gap-4 sm:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]",
  canvas: "h-[27dvh] min-w-0 sm:h-[54dvh]",
  fields: "grid min-w-0 content-start gap-2 p-1",
  label: "text-vui-xs font-medium",
  error: "text-vui-xs text-[var(--vui-status-danger-fg)]",
  instructionLabel: "mt-3 text-vui-xs font-medium",
} as const;
export default styles;
