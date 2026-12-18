import { lazy, Suspense } from "react";

import type {
  MemoryKnowledgeGraphEdge,
  MemoryKnowledgeGraphNode,
} from "../../../../api/types";
import { VSurface } from "../../primitives/VSurface";
import styles from "./VMemoryGraphCanvas.styles";

export type VMemoryGraphCanvasProps = {
  nodes: MemoryKnowledgeGraphNode[];
  edges: MemoryKnowledgeGraphEdge[];
  selectedNodeId: string;
  onSelectNode: (id: string) => void;
  fallbackText: string;
  flat?: boolean;
  focusToken?: number;
  highlightIds?: string[];
  onSelectEdge?: (id: string) => void;
  selectedEdgeId?: string;
  mode?: "galaxy" | "relations";
  /** Topic metadata takes priority over type clusters only for opting-in consumers. */
  groupByTopic?: boolean;
  /** Approved deep-space presentation, scoped to opting-in knowledge views. */
  appearance?: "cosmos";
  /** Accessibility label language; falls back to the document language. */
  lang?: "zh" | "en";
};

function resolveCanvasLang(lang?: "zh" | "en"): "zh" | "en" {
  if (lang) return lang;
  if (typeof document === "undefined") return "zh";
  return document.documentElement.lang.toLowerCase().startsWith("en") ? "en" : "zh";
}

const LazyShadcnMemoryGraphCanvas = lazy(async () => {
  const renderer = await import("../../renderers/shadcn/memory/ShadcnMemoryGraphCanvas");
  return { default: renderer.ShadcnMemoryGraphCanvas };
});

const LazyShadcnMemoryRelationGraph = lazy(async () => {
  const renderer = await import("../../renderers/shadcn/memory/ShadcnMemoryRelationGraph");
  return { default: renderer.ShadcnMemoryRelationGraph };
});

/**
 * VUI product API for the read-only memory knowledge graph. Three.js and its
 * controls stay behind the shadcn renderer's lazy boundary.
 */
export function VMemoryGraphCanvas(props: VMemoryGraphCanvasProps) {
  const lang = resolveCanvasLang(props.lang);
  return (
    <VSurface
      as="section"
      aria-label={lang === "zh" ? "记忆知识图谱" : "Memory knowledge graph"}
      data-vui="memory-graph-canvas"
      tone="workspace"
      elevation="flat"
      padding="none"
      className={styles.root}
    >
      <Suspense fallback={<div className={styles.loading} role="status">正在载入图谱画布…</div>}>
        {props.mode === "relations"
          ? <LazyShadcnMemoryRelationGraph {...props} />
          : <LazyShadcnMemoryGraphCanvas {...props} />}
      </Suspense>
    </VSurface>
  );
}
