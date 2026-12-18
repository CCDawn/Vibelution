import { useReactFlow } from "@xyflow/react";
import { Focus, Layers, LayoutDashboard, Lock, Maximize2, Minus, MoreHorizontal, Plus, Undo2, Unlock } from "lucide-react";

import { ShadcnDropdownMenu } from "../ShadcnDropdownMenu";
import { resolveWorkflowNodeFocusCenter } from "./workflowSelectionFocus";

export type WorkflowCanvasControlsProps = {
  runtimeCurrentNodeIds?: string[];
  onFitAll?: () => void;
  onFitStage?: () => void;
  onFocusCurrent?: () => void;
  manualLayoutPresentation?: "inline" | "menu";
  manualLayout?: {
    canUndo: boolean;
    locked: boolean;
    onAutoArrange: () => void;
    onUndo: () => void;
    onToggleLock: () => void;
  };
  /** Accessibility label language; falls back to the document language. */
  lang?: "zh" | "en";
};

function resolveControlLang(lang?: "zh" | "en"): "zh" | "en" {
  if (lang) return lang;
  if (typeof document === "undefined") return "zh";
  return document.documentElement.lang.toLowerCase().startsWith("en") ? "en" : "zh";
}

export function WorkflowCanvasControls({
  runtimeCurrentNodeIds = [],
  onFitAll,
  onFitStage,
  onFocusCurrent,
  manualLayoutPresentation = "inline",
  manualLayout,
  lang,
}: WorkflowCanvasControlsProps) {
  const isZh = resolveControlLang(lang) === "zh";
  const { zoomIn, zoomOut, fitView, setCenter, getNode } = useReactFlow();

  const fitAll = () => {
    if (onFitAll) {
      onFitAll();
      return;
    }
    void fitView({ padding: 0.1, duration: 200 });
  };

  const focusCurrent = () => {
    const id = runtimeCurrentNodeIds[0];
    if (!id) {
      fitAll();
      onFocusCurrent?.();
      return;
    }
    const node = getNode(id);
    if (!node) {
      fitAll();
      return;
    }
    const { x, y } = resolveWorkflowNodeFocusCenter(node, getNode);
    void setCenter(x, y, { zoom: 1.05, duration: 220 });
    onFocusCurrent?.();
  };

  const btn =
    "inline-flex size-9 items-center justify-center rounded-lg border border-[var(--vui-border-subtle)] bg-[color-mix(in_srgb,var(--vui-surface-panel)_94%,transparent)] text-[var(--fg-secondary)] shadow-none transition-colors hover:bg-[var(--vui-control-hover-bg)] disabled:cursor-not-allowed disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-cool)]";

  return (
    <div
      className="pointer-events-auto absolute bottom-3 left-3 z-10 flex gap-1 rounded-xl border border-[var(--vui-border-subtle)] bg-[color-mix(in_srgb,var(--vui-surface-panel)_84%,transparent)] p-1 shadow-sm backdrop-blur"
      data-vui="workflow-canvas-controls"
    >
      <button type="button" className={btn} aria-label={isZh ? "放大画布" : "Zoom in canvas"} title={isZh ? "放大" : "Zoom in"} onClick={() => void zoomIn({ duration: 120 })}>
        <Plus className="h-4 w-4" aria-hidden />
      </button>
      <button type="button" className={btn} aria-label={isZh ? "缩小画布" : "Zoom out canvas"} title={isZh ? "缩小" : "Zoom out"} onClick={() => void zoomOut({ duration: 120 })}>
        <Minus className="h-4 w-4" aria-hidden />
      </button>
      <button type="button" className={btn} aria-label={isZh ? "适应全部" : "Fit all"} title={isZh ? "适应全部流程" : "Fit all steps"} onClick={fitAll}>
        <Maximize2 className="h-4 w-4" aria-hidden />
      </button>
      <button
        type="button"
        className={btn}
        aria-label={isZh ? "定位当前工作" : "Locate current work"}
        title={isZh ? "定位当前" : "Locate current"}
        onClick={focusCurrent}
        disabled={runtimeCurrentNodeIds.length === 0}
      >
        <Focus className="h-4 w-4" aria-hidden />
      </button>
      {onFitStage ? <button type="button" className={btn} aria-label={isZh ? "聚焦阶段" : "Focus stage"} title={isZh ? "聚焦所选节点所在阶段；未选择时聚焦当前工作阶段" : "Focus the selected node's stage; defaults to the current work stage"} onClick={onFitStage}>
        <Layers className="h-4 w-4" aria-hidden />
      </button> : null}
      {manualLayout && manualLayoutPresentation === "menu" ? (
        <>
          <span className="mx-0.5 my-1 w-px bg-[var(--vui-border-subtle)]" aria-hidden />
          <ShadcnDropdownMenu
            aria-label={isZh ? "布局操作" : "Layout actions"}
            side="top"
            align="start"
            items={[
              { id: "auto-arrange", label: "自动整理", icon: <LayoutDashboard className="h-4 w-4" />, onSelect: manualLayout.onAutoArrange },
              { id: "undo", label: "撤销布局调整", icon: <Undo2 className="h-4 w-4" />, disabled: !manualLayout.canUndo, onSelect: manualLayout.onUndo },
              {
                id: "lock",
                label: manualLayout.locked ? "解锁布局" : "锁定布局",
                icon: manualLayout.locked ? <Lock className="h-4 w-4" /> : <Unlock className="h-4 w-4" />,
                onSelect: manualLayout.onToggleLock,
              },
            ]}
            trigger={(
              <button type="button" className={btn} aria-label={isZh ? "布局操作" : "Layout actions"} title={isZh ? "布局" : "Layout"}>
                <MoreHorizontal className="h-4 w-4" aria-hidden />
              </button>
            )}
          />
        </>
      ) : manualLayout ? (
        <>
          <span className="mx-0.5 my-1 w-px bg-[var(--vui-border-subtle)]" aria-hidden />
          <button
            type="button"
            className={btn}
            aria-label={isZh ? "自动整理画布" : "Auto-arrange canvas"}
            title={isZh ? "自动整理" : "Auto-arrange"}
            onClick={manualLayout.onAutoArrange}
          >
            <LayoutDashboard className="h-4 w-4" aria-hidden />
          </button>
          <button
            type="button"
            className={btn}
            aria-label={isZh ? "撤销布局调整" : "Undo layout change"}
            title={isZh ? "撤销布局调整" : "Undo layout change"}
            onClick={manualLayout.onUndo}
            disabled={!manualLayout.canUndo}
          >
            <Undo2 className="h-4 w-4" aria-hidden />
          </button>
          <button
            type="button"
            className={btn}
            aria-label={manualLayout.locked ? (isZh ? "解锁布局" : "Unlock layout") : (isZh ? "锁定布局" : "Lock layout")}
            aria-pressed={manualLayout.locked}
            title={manualLayout.locked ? (isZh ? "解锁布局" : "Unlock layout") : (isZh ? "锁定布局" : "Lock layout")}
            onClick={manualLayout.onToggleLock}
          >
            {manualLayout.locked ? <Lock className="h-4 w-4" aria-hidden /> : <Unlock className="h-4 w-4" aria-hidden />}
          </button>
        </>
      ) : null}
    </div>
  );
}
