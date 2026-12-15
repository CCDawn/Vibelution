import { vuiWorkspaceFillClass } from "../design/vuiSurfaceRecipes";

const panelSurface = "!rounded-none !border-0 !shadow-none";
const cardSurface = "rounded-[var(--radius-control)] border-0 bg-vui-surface-row p-2 shadow-none";
const rowSurface = "rounded-[var(--radius-control)] border-0 bg-vui-surface-row p-2 shadow-none";

const routeClass = "grid h-full min-h-0 min-w-0 max-w-full grid-rows-[auto_minmax(0,1fr)] overflow-hidden overflow-x-hidden !bg-vui-surface-panel";
const headerClass = "mx-2 mt-1.5 min-w-0 !rounded-none !border-0 !bg-transparent !shadow-none !backdrop-blur-none";
const headerActionsClass = "flex flex-wrap items-center justify-end gap-2 max-[720px]:gap-1";
const statusFilterClass = "flex w-fit max-w-full min-w-[210px] max-[720px]:min-w-0 max-[720px]:w-36 items-center gap-2 [font-size:var(--vui-font-xs)] text-vui-fg-secondary";
const statusFilterLabelClass = "whitespace-nowrap [font-size:var(--vui-font-xs)] font-bold";
const iconButtonClass = "h-[var(--vui-control-height-md)] w-[var(--vui-control-height-md)] min-h-[var(--vui-control-height-md)] rounded-[var(--radius-control)] border border-[color-mix(in_srgb,var(--vui-border-soft)_78%,transparent)] bg-[color-mix(in_srgb,var(--vui-control-muted)_74%,transparent)] text-vui-fg-secondary hover:border-[var(--border-strong)] hover:bg-[color-mix(in_srgb,var(--vui-control-muted-hover)_84%,transparent)] hover:text-vui-fg-primary";
const workspaceClass = "min-h-0 min-w-0 max-w-full gap-2 overflow-hidden overflow-x-hidden px-2 pb-2 pt-1.5 max-[720px]:flex-col max-[720px]:[&>[role=separator]]:hidden max-[720px]:[&>[data-vui=split-sidebar]]:!w-full max-[720px]:[&>[data-vui=split-sidebar]]:!min-w-0 max-[720px]:[&>[data-vui=split-sidebar]]:!max-w-none max-[720px]:[&>[data-vui=split-sidebar]]:!basis-[32%]";
const paneClass = `min-h-0 min-w-0 overflow-hidden ${panelSurface}`;
const taskPaneClass = `${paneClass} h-full grid grid-rows-[auto_minmax(0,1fr)]`;
const detailPaneClass = `${paneClass} h-full grid max-w-full grid-cols-[minmax(0,1fr)_clamp(280px,26vw,380px)] grid-rows-[minmax(0,1fr)] gap-2 p-2 max-[1280px]:grid-cols-1 max-[1280px]:grid-rows-[minmax(0,0.98fr)_minmax(240px,0.82fr)] max-[720px]:grid-rows-none max-[720px]:auto-rows-max max-[720px]:overflow-y-auto max-[720px]:overflow-x-hidden`;
const detailContentClass = "grid min-h-0 min-w-0 max-w-full content-start gap-2 overflow-auto overflow-x-hidden pr-1";
const panelHeaderClass = "flex items-center justify-between gap-2 px-2 pb-1 pt-2 [&>div]:flex [&>div]:items-center [&>div]:gap-2";
const eyebrowClass = "m-0 mb-0.5 [font-size:var(--vui-font-xs)] font-bold uppercase tracking-[0.08em] text-vui-fg-tertiary";
const panelCountClass = "text-vui-md text-vui-fg-primary";
const taskListClass = "grid auto-rows-max min-h-0 min-w-0 max-w-full content-start gap-2 overflow-auto overflow-x-hidden p-2 max-[1120px]:max-h-[min(38vh,320px)]";
const taskRowClass = "grid !h-auto !min-h-[72px] w-full min-w-0 max-w-full content-start justify-self-stretch gap-1 overflow-hidden whitespace-normal !rounded-[var(--radius-control)] !border-0 !bg-vui-surface-row px-2 py-1.5 text-left text-vui-fg-primary !shadow-none hover:!bg-[var(--vui-surface-row-hover)]";
const taskRowSelectedClass = "!bg-[var(--vui-surface-row-hover)] shadow-[var(--vui-shadow-inset-accent)]";
const taskRowTopClass = "grid w-full min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2";
const taskRowTitleClass = "min-w-0 line-clamp-2 break-words [overflow-wrap:anywhere]";
const taskRowMetaClass = "grid w-full min-w-0 gap-1 [font-size:var(--vui-font-xs)] leading-[1.35] text-vui-fg-secondary";
const monoCodeClass = "block w-full min-w-0 break-all [font-size:var(--vui-font-xs)] text-vui-fg-tertiary";
const detailHeaderClass = `flex min-w-0 max-w-full items-center justify-between gap-2 ${cardSurface}`;
const detailTitleWrapClass = "min-w-0";
const detailTitleClass = "m-0 min-w-0 break-words [overflow-wrap:anywhere] text-vui-md text-vui-fg-primary";
const summaryGridClass = "min-w-0 max-w-full overflow-x-auto";
const selectionNoticeClass = "rounded-[var(--radius-control)] bg-[color-mix(in_srgb,var(--state-warning)_8%,transparent)] px-2 py-2 [font-size:var(--vui-font-xs)] leading-[1.35] text-vui-fg-secondary";
const ledgerSectionClass = "grid min-w-0 gap-2 pt-2";
const ledgerFlowClass = "grid grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)_minmax(0,1fr)] gap-2 max-[1280px]:grid-cols-1";
const ledgerBucketClass = "grid min-w-0 content-start gap-2";
const sectionHeaderClass = "flex items-center justify-between gap-2";
const sectionTitleClass = "m-0 text-vui-xs text-vui-fg-primary";
const sectionCountClass = "[font-size:var(--vui-font-xs)] text-vui-fg-tertiary";
const deliveryGridClass = "grid min-h-0 min-w-0 max-w-full content-start gap-1.5 overflow-auto overflow-x-hidden pr-1";
const deliveryRowClass = "grid min-w-0 max-w-full gap-1 rounded-[var(--radius-control)] border-0 bg-vui-surface-row p-2";
const deliveryRowTopClass = "grid min-w-0 max-w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-2 [&>strong]:min-w-0 [&>strong]:truncate";
const mutedLineClass = "min-w-0 break-words [font-size:var(--vui-font-xs)] leading-[1.35] text-vui-fg-secondary";
const warningLineClass = "min-w-0 break-words [font-size:var(--vui-font-xs)] not-italic leading-[1.35] text-[var(--state-warning)]";
const lifecycleSectionClass = `grid min-h-0 min-w-0 max-w-full grid-rows-[auto_minmax(0,1fr)] gap-2 overflow-hidden ${cardSurface}`;
const lifecycleTimelineClass = "grid min-h-0 min-w-0 max-w-full content-start gap-1.5 overflow-auto overflow-x-hidden pr-1";
const lifecycleRowClass = `grid grid-cols-[auto_minmax(0,1fr)] items-start gap-2 ${rowSurface}`;
const lifecycleToneChipClass = "!min-h-5 !w-5 !min-w-5 !justify-center !px-0 !text-vui-micro-10";
const lifecycleTitleClass = "flex items-center justify-between gap-2";
const lifecycleKindClass = "[font-size:var(--vui-font-xs)] text-vui-fg-primary";
const lifecycleSummaryClass = "m-0 my-1 min-w-0 break-words [font-size:var(--vui-font-xs)] leading-[1.35] text-vui-fg-secondary";
const chipsClass = "mt-1 flex flex-wrap gap-1";
const chipCodeClass = `max-w-full overflow-hidden truncate whitespace-nowrap rounded-full border border-vui-border-soft ${vuiWorkspaceFillClass} px-1.5 py-1 [font-size:var(--vui-font-xs)] text-vui-fg-tertiary`;
const refListClass = "mt-1 flex min-w-0 max-w-full flex-wrap gap-1";
const evidenceRefListClass = "mt-1 flex min-w-0 max-w-full flex-wrap gap-1";
const emptyInlineClass = "[font-size:var(--vui-font-xs)] leading-[1.35] text-vui-fg-secondary";
const statusPillBaseClass = "!min-h-[22px] max-w-full truncate !px-2 ![font-size:var(--vui-font-xs)]";
const emptyWorkspaceClass = "flex min-h-0 flex-1 flex-col items-center justify-center gap-3 overflow-y-auto px-4 pb-12 text-center [&>svg]:text-[var(--accent-cool)] [&>h3]:m-0 [&>h3]:text-vui-md [&>h3]:font-semibold";
const emptyStateClass = "grid min-h-16 content-start gap-1 break-words rounded-[var(--radius-control)] !border-0 bg-vui-surface-row p-2.5 shadow-none";
const loadingRegionClass = "min-h-0 min-w-0 [&_[aria-hidden=true]>div]:!border-0";
const taskLoadingStackClass = "grid min-w-0 content-start gap-1";
const taskLoadingRowClass = "grid min-h-[72px] content-center gap-1.5 px-2 py-1.5";
const taskLoadingBone =
  "block animate-pulse rounded-full bg-[color-mix(in_srgb,var(--vui-border-subtle)_70%,transparent)] motion-reduce:animate-none";
const taskLoadingTitleClass = `${taskLoadingBone} h-3 w-24`;
const taskLoadingMetaClass = `${taskLoadingBone} h-2.5 w-14`;
const srOnlyClass = "sr-only";

const styles = {
  rawGoalClass: "whitespace-pre-wrap break-words [overflow-wrap:anywhere]",
  routeClass,
  headerClass,
  headerActionsClass,
  statusFilterClass,
  statusFilterLabelClass,
  iconButtonClass,
  workspaceClass,
  paneClass,
  taskPaneClass,
  detailPaneClass,
  detailContentClass,
  panelHeaderClass,
  eyebrowClass,
  panelCountClass,
  taskListClass,
  taskRowClass,
  taskRowSelectedClass,
  taskRowTopClass,
  taskRowTitleClass,
  taskRowMetaClass,
  monoCodeClass,
  detailHeaderClass,
  detailTitleWrapClass,
  detailTitleClass,
  summaryGridClass,
  selectionNoticeClass,
  ledgerSectionClass,
  ledgerFlowClass,
  ledgerBucketClass,
  sectionHeaderClass,
  sectionTitleClass,
  sectionCountClass,
  deliveryGridClass,
  deliveryRowClass,
  deliveryRowTopClass,
  mutedLineClass,
  warningLineClass,
  lifecycleSectionClass,
  lifecycleTimelineClass,
  lifecycleRowClass,
  lifecycleToneChipClass,
  lifecycleTitleClass,
  lifecycleKindClass,
  lifecycleSummaryClass,
  chipsClass,
  chipCodeClass,
  refListClass,
  evidenceRefListClass,
  emptyInlineClass,
  statusPillBaseClass,
  emptyWorkspaceClass,
  emptyStateClass,
  loadingRegionClass,
  taskLoadingStackClass,
  taskLoadingRowClass,
  taskLoadingTitleClass,
  taskLoadingMetaClass,
  srOnlyClass,
} as const;

export default styles;
