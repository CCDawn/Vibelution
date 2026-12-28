import { vuiFlatPanelClass } from "../design/vuiSurfaceRecipes";

const styles = {
  routeClass: "grid h-full min-h-0 min-w-0 max-w-full grid-rows-[auto_minmax(0,1fr)] overflow-x-hidden",
  headerClass: "mx-2 mt-1.5 min-w-0 border-[color-mix(in_srgb,var(--vui-border-subtle)_78%,transparent)] bg-[var(--vui-gradient-route-soft),var(--vui-surface-panel)]",
  workspaceClass: "grid min-h-0 min-w-0 max-w-full content-start justify-items-center overflow-y-auto overflow-x-hidden px-3 py-6 sm:py-12",
  cardClass: `grid min-w-0 w-full max-w-[34rem] content-start gap-3 ${vuiFlatPanelClass} p-4 sm:p-6`,
  cardTitleClass: "m-0 flex min-w-0 items-center gap-2 text-vui-fg-primary font-semibold text-vui-md [&_svg]:shrink-0",
  copyTextClass: "m-0 min-w-0 break-words [overflow-wrap:anywhere] text-vui-sm leading-relaxed text-vui-fg-secondary",
  actionClass: "mt-1 w-fit max-w-full justify-self-start",
} as const;

export default styles;
