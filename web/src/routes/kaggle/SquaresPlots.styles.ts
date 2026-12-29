import shared from "./SquaresMonitor.styles";

export default {
  ...shared,
  plots: "grid min-w-0 grid-cols-2 gap-2",
  plot: "m-0 grid min-w-0 content-start justify-items-center gap-1 text-center",
  score: "text-vui-lg [line-height:var(--tw-leading,var(--vui-line-slot-lg))] font-semibold tabular-nums",
  drawing: "h-auto max-h-48 w-full",
  field: "w-20",
  graphic: "w-full min-w-0",
  chart: "grid min-w-0 gap-2 pt-1",
} as const;
