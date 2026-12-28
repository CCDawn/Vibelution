import { vuiRailFillClass, vuiWorkspaceFillClass } from "../design/vuiSurfaceRecipes";

const muted = "text-[var(--fg-tertiary)]";
const search = "focus-within:ring-2 focus-within:ring-[var(--accent-cool)] flex min-w-0 items-center gap-2 rounded-lg border border-vui-border-subtle bg-vui-surface-panel px-2 text-[var(--fg-tertiary)] [&_input]:min-w-0 [&_input]:w-full [&_input]:!border-0 [&_input]:!bg-transparent [&_input]:!shadow-none [&_input]:!outline-none [&_input]:text-sm";
const styles = {
  agentMemoryWorkspace: "agentMemoryWorkspace flex h-full min-h-0 min-w-0 flex-1 overflow-hidden",
  workspace: `workspace h-full min-h-0 w-full overflow-hidden !gap-0 ${vuiWorkspaceFillClass} max-lg:[&>[data-vui=split-sidebar]]:!hidden max-lg:[&>[role=separator]]:!hidden`,
  agentRail: `flex h-full min-h-0 flex-col p-3 ${vuiRailFillClass}`,
  railHeading: "mb-3 flex items-center justify-between px-1 text-xs font-semibold text-[var(--fg-secondary)]",
  searchBox: `${search} mb-3 min-h-9 shrink-0 !bg-[var(--vui-surface-panel)] [&_input]:text-[var(--fg-primary)]`,
  clearSearch: "!size-6 !min-h-6 !min-w-6 !shrink-0 !p-0",
  railScroll: "min-h-0 flex-1 overflow-y-auto",
  groupHeading: `mb-2 flex items-center gap-2 px-2 text-xs ${muted}`,
  agentList: "grid grid-cols-1 gap-1",
  agentRow: "!h-auto !min-h-9 !min-w-0 !w-full !justify-start !gap-2 !rounded-lg !border-0 !px-2 !py-2 text-left",
  agentRowActive: "!bg-[var(--vui-selection-bg)] !text-vui-fg-primary [&_svg]:text-[var(--accent-cool)] [&_strong]:!font-semibold",
  avatar: "shrink-0 text-xs text-[var(--fg-tertiary)]",
  agentIdentity: "flex min-w-0 flex-1 flex-col gap-1 [&_strong]:truncate [&_strong]:text-sm [&_strong]:font-medium [&_small]:text-xs [&_small]:font-normal [&_small]:text-[var(--fg-tertiary)]",
  selectedDot: "size-1.5 shrink-0 rounded-full bg-[var(--accent-cool)]",
  groupToggle: `!mt-3 !h-auto !w-full !justify-start !gap-2 !border-0 !bg-transparent !px-2 !py-2 !shadow-none text-xs ${muted} [&>span:last-child]:ml-auto`,
  emptyState: `emptyState p-3 text-sm leading-relaxed ${muted}`,
  reader: "flex h-full min-h-0 min-w-0 flex-1 flex-col bg-vui-surface-panel",
  mobileSwitch: "!h-11 !min-h-11 !shrink-0 !justify-start !gap-2 !rounded-none !border-0 !border-b !border-vui-border-subtle !px-3 lg:!hidden",
  mobileDialog: "!transform-none !h-[min(80dvh,640px)] !p-0 overflow-hidden",
  libraryWorkspace: "h-full min-h-0 flex-1 !gap-0 max-md:[&>[role=separator]]:!hidden",
  mobileReading: "max-md:[&>[data-vui=split-sidebar]]:!hidden",
  mobileListing: "max-md:[&>[data-vui=split-main]]:!hidden max-md:[&>[data-vui=split-sidebar]]:!w-full max-md:[&>[data-vui=split-sidebar]]:!max-w-none max-md:[&>[data-vui=split-sidebar]]:!basis-full max-md:[&>[data-vui=split-sidebar]]:!min-w-0",
  library: "flex h-full min-h-0 min-w-0 flex-col bg-vui-surface-panel",
  libraryControls: "flex min-h-14 shrink-0 items-center gap-2 border-b border-vui-border-subtle px-3 py-2",
  memorySearch: `${search} flex-1`,
  category: "!w-24 !shrink-0",
  listScroll: "min-h-0 flex-1 overflow-y-auto p-2",
  memoryRow: "!mb-1 !h-auto !w-full !flex-col !items-stretch !justify-start !gap-2 !rounded-lg !border-0 !px-3 !py-3 text-left !whitespace-normal",
  memoryRowActive: "!bg-[var(--vui-selection-bg)] !text-vui-fg-primary [&_svg]:text-[var(--accent-cool)] [&_strong]:!font-semibold",
  rowMeta: `flex min-w-0 items-center justify-between gap-2 text-xs font-normal ${muted} [&_time]:truncate`,
  rowTitle: "line-clamp-2 text-sm font-semibold leading-6 [overflow-wrap:anywhere]",
  rowExcerpt: `line-clamp-2 text-xs font-normal leading-5 [overflow-wrap:anywhere] ${muted}`,
  loading: "grid gap-5 p-4",
  mobileBack: "!h-11 !min-h-11 !shrink-0 !justify-start !gap-2 !px-4 md:!hidden",
  tabs: "!flex min-h-0 flex-1 flex-col !gap-0",
  tabList: "!w-fit !min-h-14 !shrink-0 !justify-start !gap-1 !rounded-none !border-0 !bg-transparent !px-4 !py-2",
  tabTrigger: "!min-h-8 !rounded-[var(--radius-control)] !border-transparent !bg-transparent !px-3 !py-2 !font-medium !shadow-none data-[state=active]:!bg-[var(--vui-selection-bg)] max-[760px]:!min-h-11",
  tabContent: "min-h-0 flex-1 overflow-y-auto",
  readingContent: "mx-auto w-full max-w-[900px] px-5 py-6 lg:px-8",
  documentHeader: "mb-6",
  documentTitle: "break-words text-xl font-semibold leading-relaxed",
  documentMeta: `mt-2 text-xs ${muted}`,
  documentBody: "min-w-0 space-y-5 [overflow-wrap:anywhere] [&_p]:!leading-8 [&_p]:!text-[var(--fg-secondary)] [&_dl]:!gap-5 [&_dt]:!text-sm [&_dt]:!text-[var(--fg-primary)] [&_dd]:!mt-2 [&_dd]:!leading-8 [&_dd]:!text-[var(--fg-secondary)] [&_ul]:list-disc [&_li]:leading-8",
  notice: `my-4 text-sm leading-6 ${muted}`,
  sourceFields: "grid gap-2 text-sm [&_dt]:text-[var(--fg-tertiary)] [&_dd]:mb-3 [&_dd]:break-all [&_dd]:leading-6",
  raw: "mt-4 overflow-x-auto whitespace-pre-wrap rounded-lg bg-[var(--vui-status-info-bg)] p-4 text-xs leading-6 [overflow-wrap:anywhere]",
  emptyLibrary: "flex min-h-0 flex-1 items-center justify-center overflow-y-auto px-5 py-8",
  emptyCard:
    "grid w-full max-w-[540px] min-w-0 content-start gap-3 rounded-xl border border-[var(--vui-border-subtle)] bg-[var(--vui-surface-base)] p-6 text-left max-sm:p-4",
  emptyIcon:
    "grid h-10 w-10 shrink-0 place-items-center rounded-full bg-[var(--vui-control-muted)] text-[var(--accent-cool)]",
  emptyIntro:
    "grid min-w-0 gap-1.5 [&>h3]:m-0 [&>h3]:min-w-0 [&>h3]:[overflow-wrap:anywhere] [&>h3]:text-vui-md [&>h3]:font-semibold [&>h3]:text-vui-fg-primary",
  emptyLead:
    "m-0 min-w-0 text-vui-xs font-medium leading-relaxed text-[var(--fg-secondary)] [overflow-wrap:anywhere]",
  emptyHint:
    "m-0 min-w-0 text-vui-xs leading-relaxed text-[var(--fg-tertiary)] [overflow-wrap:anywhere]",
  emptyActions: "flex min-w-0 flex-wrap items-center gap-2",
  emptyFacts:
    "flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1.5 border-t border-[var(--vui-border-subtle)] pt-3",
  factChip:
    "inline-flex min-w-0 max-w-full items-center rounded-full border border-[var(--vui-border-subtle)] bg-[var(--vui-surface-panel)] px-2 py-0.5 text-vui-xs leading-relaxed text-[var(--fg-secondary)] [overflow-wrap:anywhere]",
  emptyPath:
    "m-0 grid min-w-0 gap-1 text-vui-xs leading-relaxed text-[var(--fg-tertiary)] [&_code]:min-w-0 [&_code]:[overflow-wrap:anywhere] [&_code]:rounded-md [&_code]:bg-[var(--vui-surface-panel)] [&_code]:px-2 [&_code]:py-1 [&_code]:text-vui-xs [&_code]:text-[var(--fg-secondary)]",
  emptyReader: "p-6 text-vui-xs text-vui-fg-secondary",
} as const;
export default styles;
