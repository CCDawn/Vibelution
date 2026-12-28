const styles = {
  panel: "grid min-w-0 content-start gap-3 p-4 text-vui-sm text-vui-fg-primary",
  note: "text-vui-fg-secondary leading-relaxed [overflow-wrap:anywhere]",
  row: "flex min-w-0 flex-wrap items-center gap-2",
  title: "m-0 text-vui-sm font-semibold",
  score: "tabular-nums",
  summary: "cursor-pointer font-medium",
  evidence: "mt-2 grid gap-2",
  message: "grid min-w-0 gap-2 border-t border-vui-border-subtle pt-3 leading-relaxed [overflow-wrap:anywhere]",
  body: "min-h-0 overflow-y-auto",
  content: "mx-auto grid w-full max-w-5xl min-w-0 content-start gap-3 p-3",
  openProject: "grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2",
  entry: "grid min-w-0 gap-2 md:grid-cols-[minmax(0,1fr)_minmax(0,2.6fr)_auto]",
} as const;

export default styles;
