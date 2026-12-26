import { describe, expect, it } from "vitest";

import routeSource from "./KernelTaskCenterRoute.tsx?raw";
import styles from "./KernelTaskCenterRoute.styles";
import stylesSource from "./KernelTaskCenterRoute.styles.ts?raw";
import routerSource from "../app/router.tsx?raw";

function hasRealBackgroundToken(className: string) {
  return className
    .split(/\s+/)
    .some((token) =>
      token.startsWith("bg-[")
      || token.startsWith("!bg-[")
      || token.startsWith("bg-vui-")
      || token.startsWith("!bg-vui-")
      || token.startsWith("[background:"),
    );
}

function expectBackgroundAware(className: string) {
  expect(hasRealBackgroundToken(className)).toBe(true);
  const backgroundTokens = className
    .split(/\s+/)
    .filter((token) =>
      token.startsWith("bg-[")
      || token.startsWith("!bg-[")
      || token.startsWith("bg-vui-")
      || token.startsWith("!bg-vui-")
      || token.startsWith("[background:"),
    );
  const hasStructuralBg = backgroundTokens.some(
    (token) =>
      token.includes("vui-surface-")
      || (token.includes("vui-surface") || (token.includes("color-mix(in_srgb") && token.includes("transparent"))),
  );
  expect(hasStructuralBg).toBe(true);
}

describe("KernelTaskCenterRoute layout contract", () => {
  it("routes Kernel task center controls through VUI primitives", () => {
    expect(routeSource).toContain('from "../components/vui"');
    expect(routeSource).toContain("<VNativeButton");
    expect(routeSource).not.toMatch(/<button\b/);
  });

  it("uses the list-detail page recipe for the Kernel shell", () => {
    expect(routeSource).toContain("VListDetailPage");
    expect(routeSource).toContain("workspaceClassName={styles.workspaceClass}");
    expect(routeSource).toContain('columnsClassName=""');
    expect(routeSource).toContain("headerClassName={styles.headerClass}");
    expect(routeSource).toContain("list={emptyList ? null : (");
    expect(routeSource).toContain("detail={emptyList ? (");
    expect(routeSource).toContain("taskQuery.isSuccess && tasks.length === 0 && !selectedTaskId");
  });

  it("maps Kernel task state and facts through shared VUI compositions", () => {
    expect(routeSource).toContain("VSurface");
    expect(routeSource).toContain("VMetricStrip");
    expect(routeSource).toContain("VStateSurface");
    expect(routeSource).toContain("VActionGroup");
    expect(routeSource).toContain('ariaLabel={copy.taskList}');
    expect(routeSource).toContain('ariaLabel={copy.detail}');
    expect(styles.taskRowClass).toContain("w-full");
    expect(styles.taskRowSelectedClass).not.toContain("border-");
    expect(styles.taskRowSelectedClass).toContain("shadow-[var(--vui-shadow-inset-accent)]");
  });

  it("is wired as a read-only kernel route", () => {
    expect(routerSource).toContain('path: "kernel"');
    expect(routerSource).toContain("<KernelTaskCenterRoute />");
    expect(routeSource).toContain('title: "运行诊断"');
    expect(routeSource).toContain('to="/logs"');
    expect(routeSource).toContain('title: "Runtime diagnostics"');
    expect(routeSource).not.toContain("任务中心");
    expect(routeSource).toContain("listKernelTasks(status, 120)");
    expect(routeSource).toContain("getKernelTaskTimeline(selectedTaskId)");
    expect(routeSource).toContain("useSearchParams");
    expect(routeSource).toContain("selectKernelTaskId(tasks, requestedTaskId)");
    expect(routeSource).not.toContain("useMutation");
    expect(routeSource).not.toContain('method: "POST"');
  });

  it("shows TaskLedger authority and delivery/wake evidence", () => {
    expect(routeSource).toContain("timeline.readModel.truthSource");
    expect(routeSource).toContain("timeline.readModel.projection");
    expect(routeSource).toContain("copy.factAuthority");
    expect(routeSource).toContain("timeline.deliveries.map");
    expect(routeSource).toContain("delivery.wake?.wakeStatus");
    expect(routeSource).toContain("timeline.projectionRefs");
    expect(routeSource).toContain("timeline.runtimeEvidenceRefs");
  });

  it("keeps the route local and shell-language only", () => {
    expect(routeSource).toContain("useShellI18n");
    expect(routeSource).toContain("const COPY = {");
    expect(routeSource).not.toContain("useAppI18n");
  });

  it("distinguishes a globally empty task list from a status-filtered empty result", () => {
    expect(routeSource).toContain('noMatchingTasks: "没有符合筛选条件的任务"');
    expect(routeSource).toContain('noMatchingTasks: "No tasks match this filter"');
    expect(routeSource).toContain("title={status ? copy.noMatchingTasks : copy.noTasks}");
  });

  it("covers decorative workbench backgrounds with a stable Kernel surface", () => {
    expect(styles.routeClass).toContain("!bg-vui-surface-panel");
    expect(styles.routeClass).toContain("grid-rows-[auto_minmax(0,1fr)]");
    expect(styles.routeClass).toContain("min-w-0");
    expect(styles.routeClass).toContain("max-w-full");
    expect(styles.routeClass).toContain("overflow-x-hidden");
    expect(styles.headerClass).toContain("!border-0");
    expect(styles.headerClass).toContain("!bg-transparent");
    expect(styles.headerClass).toContain("!shadow-none");
  });

  it("keeps repeated Kernel rows light while major surfaces stay borderless", () => {
    [
      styles.detailHeaderClass,
      styles.deliveryRowClass,
      styles.lifecycleSectionClass,
      styles.lifecycleRowClass,
      styles.emptyStateClass,
    ].forEach(expectBackgroundAware);

    [
      styles.paneClass,
      styles.taskRowClass,
      styles.emptyStateClass,
    ].forEach((className) => {
      expect(className).toContain("border-0");
    });
    expect(styles.panelHeaderClass).not.toContain("border-b");
    expect(styles.lifecycleSectionClass).not.toContain("border border-");
  });

  it("keeps the Kernel ledger flat without divider borders", () => {
    expect(styles.ledgerSectionClass).toContain("grid");
    expect(styles.ledgerSectionClass).not.toContain("border-t");
    expect(styles.ledgerSectionClass).toContain("pt-2");
    expect(styles.ledgerSectionClass).not.toContain("bg-");
    expect(styles.ledgerSectionClass).not.toContain("[background:");
    expect(styles.ledgerSectionClass).not.toContain("rounded-[var(--radius-panel)]");
    expect(styles.ledgerSectionClass).not.toContain("shadow-");

    expect(styles.ledgerBucketClass).toContain("grid");
    expect(styles.ledgerBucketClass).toContain("content-start");
    expect(styles.ledgerBucketClass).not.toContain("bg-");
    expect(styles.ledgerBucketClass).not.toContain("[background:");
    expect(styles.ledgerBucketClass).not.toContain("rounded-[var(--radius-panel)]");
    expect(styles.ledgerBucketClass).not.toContain("cardSurface");
    expect(styles.ledgerBucketClass).not.toContain("shadow-");
  });

  it("uses one stable borderless layout while initial task data is pending", () => {
    expect(routeSource).toContain("const initialTaskLoad = taskQuery.isLoading && !taskQuery.data");
    expect(routeSource).toContain("taskLoadingRowClass");
    expect(routeSource).not.toContain('variant="list"');
    expect(styles.taskLoadingRowClass).toContain("min-h-[72px]");
    expect(styles.taskLoadingRowClass).not.toContain("border");
    expect(routeSource).toContain('variant="detail"');
    expect(routeSource).toContain("actions={initialTaskLoad ? undefined");
    expect(routeSource).toContain('{initialTaskLoad ? null : <strong className={styles.panelCountClass}>{tasks.length}</strong>}');
    expect(styles.loadingRegionClass).toContain("!border-0");
  });

  it("keeps Kernel panel surface tokens centralized in route-local constants", () => {
    expect(stylesSource).toContain("const panelSurface");
    expect(stylesSource).toContain("const cardSurface");
    expect(stylesSource).toContain("const rowSurface");
  });

  it("keeps Kernel mobile layout bounded without horizontal page overflow", () => {
    expect(styles.workspaceClass).toContain("min-w-0");
    expect(styles.workspaceClass).toContain("max-w-full");
    expect(styles.workspaceClass).toContain("overflow-x-hidden");
    expect(styles.taskPaneClass).toContain("min-w-0");
    expect(styles.detailPaneClass).toContain("min-w-0");
    expect(styles.detailPaneClass).toContain("max-w-full");
    expect(styles.taskRowClass).toContain("min-w-0");
    expect(styles.taskRowClass).toContain("max-w-full");
  });

  it("uses independent scroll regions for the task list, detail ledger, and event stream", () => {
    expect(styles.routeClass).toContain("overflow-hidden");
    expect(styles.workspaceClass).toContain("overflow-hidden");
    expect(styles.taskPaneClass).toContain("overflow-hidden");
    expect(styles.taskListClass).toContain("overflow-auto");
    expect(styles.taskListClass).toContain("overflow-x-hidden");

    expect(styles.detailPaneClass).toContain("grid-cols-[minmax(0,1fr)_clamp(280px,26vw,380px)]");
    expect(styles.detailPaneClass).toContain("grid-rows-[minmax(0,1fr)]");
    // Resizable splits use flex and strip grid tracks from the route class.
    expect(styles.workspaceClass).toContain("max-[720px]:flex-col");
    expect(styles.workspaceClass).toContain("max-[720px]:[&>[data-vui=split-sidebar]]:!w-full");
    expect(styles.workspaceClass).toContain("max-[720px]:[&>[role=separator]]:hidden");
    expect(styles.detailPaneClass).toContain("overflow-hidden");
    expect(styles.detailContentClass).toContain("overflow-auto");
    expect(styles.detailContentClass).toContain("overflow-x-hidden");

    expect(styles.lifecycleSectionClass).toContain("grid-rows-[auto_minmax(0,1fr)]");
    expect(styles.lifecycleSectionClass).toContain("overflow-hidden");
    expect(styles.lifecycleTimelineClass).toContain("overflow-auto");
    expect(styles.lifecycleTimelineClass).toContain("overflow-x-hidden");
    expect(styles.deliveryGridClass).toContain("overflow-auto");
    expect(styles.deliveryGridClass).toContain("overflow-x-hidden");
    expect(routeSource).toContain("styles.detailContentClass");
  });

  it("keeps long Kernel reference chips compact inside the flat ledger", () => {
    expect(styles.detailHeaderClass).toContain("max-w-full");
    expect(styles.detailTitleClass).toContain("break-words");
    expect(styles.deliveryRowClass).toContain("max-w-full");
    expect(styles.deliveryRowTopClass).toContain("grid-cols-[minmax(0,1fr)_auto]");
    expect(styles.mutedLineClass).toContain("break-words");
    expect(styles.warningLineClass).toContain("break-words");
    expect(styles.lifecycleSummaryClass).toContain("break-words");
    expect(styles.chipCodeClass).toContain("max-w-full");
    expect(styles.chipCodeClass).toContain("overflow-hidden");
    expect(styles.chipCodeClass).toContain("truncate");
    expect(styles.chipCodeClass).toContain("whitespace-nowrap");
    expect(styles.chipCodeClass).not.toContain("break-all");
    expect(styles.refListClass).toContain("min-w-0");
    expect(styles.refListClass).toContain("max-w-full");
    expect(styles.evidenceRefListClass).toContain("min-w-0");
    expect(styles.evidenceRefListClass).toContain("max-w-full");
    expect(styles.emptyStateClass).toContain("break-words");
  });

  it("keeps Kernel header actions content-sized", () => {
    expect(styles.headerActionsClass).toContain("flex-wrap");
    expect(styles.statusFilterClass).toContain("w-fit");
    expect(styles.statusFilterClass).toContain("max-w-full");
    expect(styles.iconButtonClass).toContain("h-[var(--vui-control-height-md)]");
    expect(styles.iconButtonClass).toContain("w-[var(--vui-control-height-md)]");
    expect(styles.iconButtonClass).not.toContain("w-full");
  });

  it("presents Kernel as a ledger-first task chain instead of a logs surface", () => {
    expect(routeSource).toContain("copy.taskChain");
    expect(routeSource).toContain("copy.evidenceRefs");
    expect(routeSource).toContain("copy.lifecycleTimeline");
    expect(routeSource).not.toContain("copy.runtimeRefs");
    expect(routeSource).not.toContain("copy.timeline");
    expect(routeSource).not.toContain("运行证据");
    expect(routeSource).not.toContain("Runtime evidence");
    expect(routeSource).not.toContain("时间线");
    expect(routeSource.match(/to="\/logs"/g)).toHaveLength(1);

    expect(stylesSource).toContain("ledgerFlowClass");
    expect(stylesSource).toContain("ledgerBucketClass");
    expect(stylesSource).toContain("evidenceRefListClass");
    expect(stylesSource).toContain("lifecycleTimelineClass");
    expect(stylesSource).not.toContain("timelineListClass");
    expect(stylesSource).not.toContain("timelineRowClass");
  });

  it("allows Kernel task rows to render multiline content with the multiline VNativeButton facade", () => {
    expect(routeSource).toContain("<VNativeButton");
    expect(stylesSource).not.toContain("data-slot=vui-button-content");
    expect(stylesSource).not.toContain("data-slot=vui-button-label");
    expect(stylesSource).toContain("!h-auto");
    expect(styles.taskRowClass).toContain("!min-h-[72px]");
    expect(styles.taskRowClass).not.toContain("!min-h-[112px]");
    expect(stylesSource).toContain("grid-cols-[minmax(0,1fr)_auto]");
    expect(stylesSource).toContain("whitespace-normal");
  });
});
