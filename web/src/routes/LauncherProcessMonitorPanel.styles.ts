import {
  vuiFlatPanelClass,
  vuiOpaqueRowClass,
} from "../design/vuiSurfaceRecipes";

const panelSurface = `${vuiFlatPanelClass}`;
const rowSurfaceMuted = "rounded-md border border-vui-border-subtle bg-vui-surface-row";

const styles = {
  panel: `mx-2 mt-1.5 block min-h-0 min-w-0 overflow-hidden ${panelSurface} px-2 py-2`,
  panelHeader:
    "flex min-h-0 min-w-0 items-baseline justify-between gap-2.5 border-b border-[var(--border-soft)] pb-1.5 [&>*]:min-w-0 [&_strong]:flex-auto [&_strong]:[overflow-wrap:anywhere] [&_strong]:text-right max-[620px]:flex-col max-[620px]:gap-1 max-[620px]:[&_strong]:text-left [&_strong]:text-[var(--fg-primary)]",
  panelEyebrow: "m-0 shrink-0 [font-size:var(--vui-font-xs)] uppercase tracking-[0.08em] text-vui-fg-tertiary",
  queryError: "mt-2 flex flex-wrap items-center gap-2 text-vui-xs text-vui-fg-secondary",
  statusTable: `mt-1.5 grid min-w-0 overflow-hidden ${rowSurfaceMuted}`,
  statusHead:
    `grid min-w-0 grid-cols-[minmax(128px,0.9fr)_minmax(78px,0.55fr)_minmax(72px,0.45fr)_minmax(72px,0.45fr)_minmax(72px,0.5fr)_minmax(0,1.4fr)] items-center gap-2 border-b border-[var(--border-soft)] ${vuiOpaqueRowClass} px-2 py-1.5 [font-size:var(--vui-font-xs)] uppercase tracking-[0.06em] text-[var(--fg-tertiary)] max-[860px]:grid-cols-[minmax(110px,0.9fr)_minmax(72px,0.55fr)_minmax(64px,0.45fr)_minmax(0,1.2fr)] max-[860px]:[&>span:nth-child(4)]:hidden max-[860px]:[&>span:nth-child(5)]:hidden max-[620px]:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] max-[620px]:[&>span:nth-child(3)]:hidden max-[620px]:[&>span:nth-child(6)]:col-span-2`,
  statusRow:
    "grid min-w-0 grid-cols-[minmax(128px,0.9fr)_minmax(78px,0.55fr)_minmax(72px,0.45fr)_minmax(72px,0.45fr)_minmax(72px,0.5fr)_minmax(0,1.4fr)] items-center gap-2 border-t border-[color-mix(in_srgb,var(--border-soft)_72%,transparent)] bg-[color-mix(in_srgb,var(--vui-surface-base)_74%,var(--vui-surface-row))] px-2 py-1.5 [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)] first:border-t-0 data-[tone=success]:border-l-2 data-[tone=success]:border-l-[var(--state-success)] data-[tone=warning]:border-l-2 data-[tone=warning]:border-l-[var(--state-warning)] data-[tone=error]:border-l-2 data-[tone=error]:border-l-[var(--state-error)] data-[selected=true]:bg-[color-mix(in_srgb,var(--vui-accent)_14%,var(--vui-surface-row))] max-[860px]:grid-cols-[minmax(110px,0.9fr)_minmax(72px,0.55fr)_minmax(64px,0.45fr)_minmax(0,1.2fr)] max-[860px]:[&>span:nth-child(4)]:hidden max-[860px]:[&>span:nth-child(5)]:hidden max-[620px]:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] max-[620px]:[&>span:nth-child(3)]:hidden max-[620px]:[&>span:nth-child(6)]:col-span-2 [&_span]:min-w-0 [&_span:not(:first-child)]:truncate [&>span:first-child]:whitespace-normal [&>span:first-child]:[overflow-wrap:anywhere] [&_strong]:text-[var(--fg-primary)]",
} as const;

export default styles;
