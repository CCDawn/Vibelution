const scope = "vui-components-conversationactiveturnstatusnote";

function cv(key: string, ...classNames: string[]) {
  return [scope, key, ...classNames].join(" ");
}

const styles = {
  note: cv(
    "note",
    "min-w-0 inline-flex max-w-[min(100%,920px)] items-center gap-2 bg-transparent py-1 text-vui-sm leading-tight text-[var(--fg-secondary)]",
  ),
  body: cv("body", "min-w-0 inline-flex max-w-full flex-wrap items-center gap-x-2 gap-y-1"),
  advisoryNote: cv("advisory-note", "min-w-0 max-w-full text-vui-sm"),
  textRow: cv(
    "textRow",
    "min-w-0 inline-flex items-center gap-2 bg-transparent text-left",
  ),
  // Static semantic icon on the shared 16px column; the sweep in `textHead`
  // is what communicates activity.
  icon: cv("icon", "shrink-0 text-[var(--fg-tertiary)]"),
  textHead: cv("textHead", "font-medium text-[var(--fg-secondary)]"),
  advisory: cv("advisory", "shrink-0"),
  // Manual reconnect affordance beside the disconnect chip: same row, fixed
  // footprint so the flex-wrap body never squashes the control.
  reconnectAction: cv("reconnectAction", "shrink-0"),
  activityShimmer: cv("activityShimmer", "vui-shimmer-text"),
} as const;

export default styles;
