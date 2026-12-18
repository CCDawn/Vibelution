/**
 * P1-1 structure contracts (M level, no DOM measurement).
 *
 * Mocks @xyflow/react so <ReactFlow> becomes a props-recording stub; asserts:
 *  - the canvas no longer passes implicit `fitView` / `fitViewOptions`;
 *  - the canvas still wires WorkflowCanvasControls with onFitAll (explicit);
 *  - WorkflowCanvasControls renders standalone against a fake instance and
 *    prefers the injected onFitAll over a React Flow fallback.
 *
 * @vitest-environment happy-dom
 */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const rfCalls: Array<Record<string, unknown>> = vi.hoisted(() => []);
const fakeInstance = vi.hoisted(() => ({
  fitView: vi.fn(),
  zoomIn: vi.fn(),
  zoomOut: vi.fn(),
  setCenter: vi.fn(),
  getZoom: vi.fn(() => 1),
  getNode: vi.fn(() => null),
}));

vi.mock("@xyflow/react", async () => {
  const actual = await vi.importActual<typeof import("@xyflow/react")>("@xyflow/react");
  return {
  applyNodeChanges: actual.applyNodeChanges,
  ReactFlowProvider: ({ children }: { children: unknown }) => children,
  useReactFlow: () => fakeInstance,
  useNodesInitialized: () => true,
  Background: () => null,
  MiniMap: () => null,
  MarkerType: { ArrowClosed: "arrowclosed" },
  ConnectionLineType: { Step: "step", SmoothStep: "smoothstep", Bezier: "default", Straight: "straight" },
  useViewport: () => ({ x: 0, y: 0, zoom: 1 }),
  ViewportPortal: ({ children }: { children: unknown }) => children,
  ReactFlow: (props: Record<string, unknown>) => {
    rfCalls.push(props);
    return null;
  },
};
});

import type { WorkflowLayoutInput, WorkflowLayoutNode } from "../../../product/workflow/workflowCanvasTypes";
import { WorkflowCanvasControls } from "./WorkflowCanvasControls";
import { ShadcnWorkflowCanvas, workflowCanvasInitialFitMinZoom } from "./ShadcnWorkflowCanvas";
import { WorkflowOrthogonalConnectionLine } from "./WorkflowOrthogonalConnectionLine";
import { WORKFLOW_MANUAL_LAYOUT_GRID } from "./workflowManualLayout";
import { useWorkflowAutoLayout } from "./useWorkflowAutoLayout";
import { useWorkflowInitialFit } from "./useWorkflowInitialFit";

vi.mock("./useWorkflowAutoLayout", () => ({
  useWorkflowAutoLayout: vi.fn(() => ({
    nodes: [],
    edges: [],
    layoutRevision: 1,
    degraded: null,
    initializing: false,
    initialFitRevision: null,
    structureKey: "structure:empty",
    acknowledgeInitialFit: vi.fn(),
    fitAll: vi.fn(),
    reportMeasuredSize: vi.fn(),
  })),
}));

describe("workflowCanvasInitialFitMinZoom", () => {
  it("keeps the default short-flow view readable without removing overview zoom", () => {
    expect(workflowCanvasInitialFitMinZoom("serpentine", 3)).toBe(0.8);
    expect(workflowCanvasInitialFitMinZoom("serpentine", 5)).toBe(0.8);
    expect(workflowCanvasInitialFitMinZoom("serpentine", 6)).toBe(0.8);
    expect(workflowCanvasInitialFitMinZoom("serpentine", 20)).toBe(0.8);
    expect(workflowCanvasInitialFitMinZoom("stage-columns", 3)).toBeUndefined();
  });
});

vi.mock("./useWorkflowInitialFit", () => ({
  useWorkflowInitialFit: vi.fn(() => ({ pendingInitialFit: false })),
}));

function emptyGraph(): WorkflowLayoutInput {
  return { stages: [], nodes: [], edges: [], run: null };
}

function sampleLayoutNodes(): WorkflowLayoutNode[] {
  return [
    {
      id: "stage:experiment",
      stageId: "experiment",
      label: "实验设计",
      actorKind: "system",
      visualKind: "stage_region",
      kind: "stage",
      x: 0,
      y: 0,
      width: 240,
      height: 32,
      stageTone: "idle",
    },
    {
      id: "protocol_design",
      stageId: "experiment",
      label: "协议设计",
      actorKind: "agent",
      visualKind: "agent_task",
      kind: "task",
      x: 40,
      y: 80,
      width: 300,
      height: 72,
      status: "pending",
    },
  ];
}

function sampleGraph(): WorkflowLayoutInput {
  return {
    stages: [{ stageId: "experiment", label: "实验设计", nodeIds: ["protocol_design"] }],
    nodes: [{
      nodeId: "protocol_design",
      stageId: "experiment",
      label: "协议设计",
      actorKind: "agent",
      visualKind: "agent_task",
      status: "pending",
    }],
    edges: [],
    run: null,
  };
}

function idleLayoutHook(
  nodes: WorkflowLayoutNode[] = [],
  edges: Array<{
    id: string;
    source: string;
    target: string;
    label: string;
    semanticKind: "main";
    pathState: "idle" | "active";
    labelAlwaysVisible: boolean;
    sections: [];
  }> = [],
) {
  return {
    nodes,
    edges,
    layoutRevision: 1,
    degraded: null,
    initializing: false,
    initialFitRevision: null,
    structureKey: "structure:empty",
    acknowledgeInitialFit: vi.fn(),
    fitAll: vi.fn(),
    reportMeasuredSize: vi.fn(),
  };
}

function sampleLayoutEdges() {
  return [
    {
      id: "e-protocol-review",
      source: "protocol_design",
      target: "review",
      label: "",
      semanticKind: "main" as const,
      pathState: "idle" as const,
      labelAlwaysVisible: false,
      sections: [] as [],
    },
    {
      id: "e-review-end",
      source: "review",
      target: "end",
      label: "",
      semanticKind: "main" as const,
      pathState: "idle" as const,
      labelAlwaysVisible: false,
      sections: [] as [],
    },
  ];
}

describe("ShadcnWorkflowCanvas structure (P1-1)", () => {
  it("fits only the selected stage and leaves the complete graph available", async () => {
    const graph = sampleGraph();
    graph.nodes.push({ nodeId: "other", stageId: "other-stage", label: "其他阶段", actorKind: "agent", visualKind: "agent_task", status: "pending" });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    const container = document.createElement("div"); document.body.append(container);
    const root = createRoot(container);
    await act(async () => root.render(<ShadcnWorkflowCanvas graph={graph} selectedNodeId="protocol_design" />));
    const props = rfCalls.at(-1)!;
    const controls = (props.children as React.ReactElement[]).find((child) => child?.type === WorkflowCanvasControls)!;
    fakeInstance.fitView.mockClear();
    await act(async () => controls.props.onFitStage());
    expect(fakeInstance.fitView).toHaveBeenCalledWith(expect.objectContaining({ nodes: [{ id: "protocol_design" }], maxZoom: 1 }));
    expect(graph.nodes).toHaveLength(2);
    await act(async () => controls.props.onFitAll());
    expect(fakeInstance.fitView).toHaveBeenLastCalledWith(expect.not.objectContaining({ nodes: expect.anything() }));
    await act(async () => root.unmount()); container.remove();
  });
  beforeEach(() => {
    vi.stubGlobal("ResizeObserver", class {
      observe() {}
      disconnect() {}
      unobserve() {}
    });
  });

  afterEach(() => {
    rfCalls.length = 0;
    vi.clearAllMocks();
    fakeInstance.getZoom.mockReturnValue(1);
    vi.mocked(useWorkflowInitialFit).mockReturnValue({ pendingInitialFit: false });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
    vi.unstubAllGlobals();
  });

  it("does not pass implicit fitView / fitViewOptions to ReactFlow", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={emptyGraph()} />);
    });
    await act(async () => {
      root.unmount();
      container.remove();
    });

    const rfProps = rfCalls[0];
    expect(rfProps).toBeDefined();
    expect(rfProps.fitView).toBeUndefined();
    expect(rfProps.fitViewOptions).toBeUndefined();
    expect(typeof rfProps.onMoveStart).toBe("function");
  });

  it("uses a readable initial fit for short serpentine workflows while keeping canvas zoom-out", async () => {
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} layoutMode="serpentine" />);
    });

    const initialFit = vi.mocked(useWorkflowInitialFit).mock.calls.at(-1)?.[0]?.fit;
    expect(initialFit).toBeTypeOf("function");
    await act(async () => {
      initialFit?.();
    });

    expect(fakeInstance.fitView).toHaveBeenCalledWith({
      padding: 0.08,
      duration: 0,
      minZoom: 0.8,
    });
    expect(rfCalls[0].minZoom).toBe(0.1);

    await act(async () => {
      root.unmount();
      container.remove();
    });
  });

  it("makes initial layout work perceptible instead of showing an empty grid", async () => {
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} />);
    });

    expect(container.querySelector('[data-vui="workflow-layout-pending"]')?.textContent)
      .toContain("正在整理流程布局");
    expect(container.querySelector('[data-vui="workflow-empty"]')).toBeNull();

    await act(async () => root.unmount());
    container.remove();
  });

  it("explains a genuinely empty workflow", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={emptyGraph()} />);
    });

    expect(container.querySelector('[data-vui="workflow-empty"]')?.textContent)
      .toContain("暂无可显示的任务");
    expect(container.querySelector('[data-vui="workflow-layout-pending"]')).toBeNull();

    await act(async () => root.unmount());
    container.remove();
  });

  it("wires WorkflowCanvasControls with an explicit onFitAll (not implicit fitView)", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={emptyGraph()} />);
    });
    await act(async () => {
      root.unmount();
      container.remove();
    });

    const rfProps = rfCalls[0];
    const controlsElement = (Array.isArray(rfProps.children) ? rfProps.children : [rfProps.children]).find(
      (child: React.ReactElement) => child.type === WorkflowCanvasControls,
    );
    expect(controlsElement).toBeDefined();
    expect(typeof controlsElement.props.onFitAll).toBe("function");
  });

  it("enables the approved 16px manual-layout controls only for serpentine canvases", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={emptyGraph()} layoutMode="serpentine" />);
    });

    const rfProps = rfCalls[0];
    expect(rfProps.nodesDraggable).toBe(true);
    expect(rfProps.snapToGrid).toBe(false);
    const backgroundElement = (Array.isArray(rfProps.children) ? rfProps.children : [rfProps.children]).find(
      (child: React.ReactElement) => child?.props?.gap != null,
    );
    expect(backgroundElement.props.gap).toBe(WORKFLOW_MANUAL_LAYOUT_GRID);
    expect(backgroundElement.props.color).toBe("var(--vui-border-strong)");
    expect(rfProps.edgesReconnectable).toBe(true);
    expect(rfProps.connectionLineType).toBe("step");
    expect(rfProps.connectionLineComponent).toBe(WorkflowOrthogonalConnectionLine);
    expect(rfProps.nodesConnectable).toBe(false);
    expect(typeof rfProps.onReconnect).toBe("function");
    expect(typeof rfProps.isValidConnection).toBe("function");
    expect(rfProps.isValidConnection({
      source: "protocol",
      target: "review",
      sourceHandle: null,
      targetHandle: "workflow-snap:SOUTH:0.5000",
    })).toBe(false);
    const controlsElement = (Array.isArray(rfProps.children) ? rfProps.children : [rfProps.children]).find(
      (child: React.ReactElement) => child.type === WorkflowCanvasControls,
    );
    expect(controlsElement.props.manualLayout).toEqual(expect.objectContaining({
      canUndo: false,
      locked: false,
    }));

    await act(async () => {
      root.unmount();
      container.remove();
    });
  });

  it("accepts dimensions, selection, and unlocked position without editing topology", async () => {
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    const onSelectNode = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas graph={sampleGraph()} layoutMode="serpentine" onSelectNode={onSelectNode} />,
      );
    });

    const latest = () => rfCalls.at(-1)!;
    expect(latest().onConnect).toBeUndefined();
    expect(latest().onEdgesChange).toBeUndefined();
    const nodesOf = () => latest().nodes as Array<{
      id: string;
      width?: number;
      measured?: { width: number; height: number };
      position: { x: number; y: number };
    }>;
    const apply = (changes: unknown[]) => {
      (latest().onNodesChange as (next: unknown[]) => void)(changes);
    };

    await act(async () => {
      apply([
        { type: "add", item: { id: "extra", position: { x: 0, y: 0 }, data: {} } },
        { type: "remove", id: "protocol_design" },
      ]);
    });
    expect(nodesOf().map((node) => node.id)).toEqual(["protocol_design"]);

    await act(async () => {
      apply([{
        type: "dimensions",
        id: "protocol_design",
        dimensions: { width: 10, height: 12 },
        setAttributes: true,
      }]);
    });
    const measured = nodesOf().find((node) => node.id === "protocol_design");
    expect(measured?.measured).toEqual({ width: 10, height: 12 });
    expect(measured?.width).toBe(300);

    await act(async () => {
      apply([{ type: "select", id: "protocol_design", selected: true }]);
    });
    expect(onSelectNode).toHaveBeenCalledWith("protocol_design");

    await act(async () => {
      apply([{ type: "position", id: "protocol_design", position: { x: 120, y: 200 }, dragging: false }]);
    });
    expect(nodesOf().find((node) => node.id === "protocol_design")?.position).toEqual({ x: 120, y: 200 });

    rfCalls.length = 0;
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} onSelectNode={onSelectNode} />);
    });
    await act(async () => {
      apply([{ type: "position", id: "protocol_design", position: { x: 8, y: 8 }, dragging: false }]);
    });
    expect(nodesOf().find((node) => node.id === "protocol_design")?.position).toEqual({ x: 40, y: 80 });

    await act(async () => { root.unmount(); container.remove(); });
  });

  it("does not paint serpentine stage labels as React Flow nodes", async () => {
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} layoutMode="serpentine" />);
    });

    const rfProps = rfCalls[0];
    const nodes = rfProps.nodes as Array<{
      id: string;
      type?: string;
      width?: number;
      height?: number;
      style?: { width?: number; height?: number };
    }>;
    expect(nodes.map((node) => node.id)).toEqual(["protocol_design"]);
    expect(nodes.some((node) => node.type === "stageRegion")).toBe(false);
    expect(nodes[0]).toEqual(expect.objectContaining({
      width: 300,
      height: 72,
      style: { width: 300, height: 72 },
    }));

    await act(async () => {
      root.unmount();
      container.remove();
    });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
  });

  it("still paints stage-columns region nodes", async () => {
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} layoutMode="stage-columns" />);
    });

    const rfProps = rfCalls[0];
    const nodes = rfProps.nodes as Array<{ id: string; type?: string }>;
    expect(nodes.map((node) => ({ id: node.id, type: node.type }))).toEqual([
      { id: "stage:experiment", type: "stageRegion" },
      { id: "protocol_design", type: "agentTask" },
    ]);
    expect(nodes).toEqual(expect.arrayContaining([
      expect.objectContaining({
        id: "stage:experiment",
        width: 240,
        height: 32,
        style: { width: 240, height: 32 },
      }),
      expect.objectContaining({
        id: "protocol_design",
        width: 300,
        height: 72,
        style: { width: 300, height: 72 },
      }),
    ]));
    const backgroundElement = (Array.isArray(rfProps.children) ? rfProps.children : [rfProps.children]).find(
      (child: React.ReactElement) => child?.props?.gap != null,
    );
    expect(backgroundElement.props.gap).toBe(20);

    await act(async () => {
      root.unmount();
      container.remove();
    });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
  });

  it("deletes the legacy fitView-only control wiring so onFitAll is the single explicit path", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={emptyGraph()} />);
    });
    await act(async () => {
      root.unmount();
      container.remove();
    });

    // No props on the React Flow stub represent an implicit-fit escape hatch.
    for (const props of rfCalls) {
      expect(props.fitView).toBeUndefined();
      expect(props.fitViewOptions).toBeUndefined();
    }
  });

  it("selects a task directly from the React Flow node click", async () => {
    const onSelectNode = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={emptyGraph()} onSelectNode={onSelectNode} />);
    });

    const rfProps = rfCalls[0];
    expect(typeof rfProps.onNodeClick).toBe("function");
    (rfProps.onNodeClick as (event: unknown, node: { id: string }) => void)(
      {},
      { id: "source_extraction" },
    );
    expect(onSelectNode).toHaveBeenCalledWith("source_extraction");

    await act(async () => {
      root.unmount();
      container.remove();
    });
  });

  it("marks only incident edges as related to the selected card", async () => {
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(
      idleLayoutHook(sampleLayoutNodes(), sampleLayoutEdges()),
    );
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas
          graph={sampleGraph()}
          selectedNodeId="protocol_design"
          layoutMode="serpentine"
        />,
      );
    });

    const edges = rfCalls[0].edges as Array<{
      id: string;
      data?: { relatedToSelection?: boolean };
      markerEnd?: { color?: string };
    }>;
    expect(edges.find((edge) => edge.id === "e-protocol-review")?.data?.relatedToSelection).toBe(true);
    expect(edges.find((edge) => edge.id === "e-review-end")?.data?.relatedToSelection).toBe(false);
    expect(edges.find((edge) => edge.id === "e-protocol-review")?.markerEnd?.color).toContain("accent-cool");

    await act(async () => {
      root.unmount();
      container.remove();
    });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
  });

  it("pans an externally selected card into view after the initial fit", async () => {
    fakeInstance.getZoom.mockReturnValue(0.9);
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas
          graph={sampleGraph()}
          selectedNodeId="protocol_design"
          layoutMode="serpentine"
        />,
      );
    });

    expect(fakeInstance.setCenter).toHaveBeenCalledWith(
      190,
      116,
      expect.objectContaining({ zoom: 0.9, duration: 220 }),
    );

    fakeInstance.setCenter.mockClear();
    const moved = sampleLayoutNodes().map((node) => (
      node.id === "protocol_design" ? { ...node, x: 400, y: 400 } : node
    ));
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(moved));
    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas
          graph={sampleGraph()}
          selectedNodeId="protocol_design"
          layoutMode="serpentine"
        />,
      );
    });
    expect(fakeInstance.setCenter).not.toHaveBeenCalled();

    vi.mocked(useWorkflowAutoLayout).mockReturnValue({ ...idleLayoutHook(moved), layoutRevision: 2 });
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} selectedNodeId="protocol_design" layoutMode="serpentine" />);
    });
    expect(fakeInstance.setCenter).toHaveBeenCalledWith(550, 436, expect.objectContaining({ zoom: 0.9 }));

    await act(async () => {
      root.unmount();
      container.remove();
    });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
  });

  it("keeps explicit fit-all across a later layout commit until selection changes", async () => {
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} selectedNodeId="protocol_design" layoutMode="serpentine" />));
    const props = rfCalls.at(-1)!;
    const children = (Array.isArray(props.children) ? props.children : [props.children]) as React.ReactElement<{ onFitAll: () => void }>[];
    await act(async () => children.find((child) => child.type === WorkflowCanvasControls)!.props.onFitAll());
    fakeInstance.setCenter.mockClear();
    vi.mocked(useWorkflowAutoLayout).mockReturnValue({ ...idleLayoutHook(sampleLayoutNodes()), layoutRevision: 2 });
    await act(async () => root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} selectedNodeId="protocol_design" layoutMode="serpentine" />));
    expect(fakeInstance.setCenter).not.toHaveBeenCalled();
    await act(async () => root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} selectedNodeId={null} layoutMode="serpentine" />));
    await act(async () => root.render(<ShadcnWorkflowCanvas graph={sampleGraph()} selectedNodeId="protocol_design" layoutMode="serpentine" />));
    expect(fakeInstance.setCenter).toHaveBeenCalled();
    await act(async () => root.unmount());
    container.remove();
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
  });

  it("does not pan while the first fit is still pending", async () => {
    vi.mocked(useWorkflowInitialFit).mockReturnValue({ pendingInitialFit: true });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas
          graph={sampleGraph()}
          selectedNodeId="protocol_design"
          layoutMode="serpentine"
        />,
      );
    });

    expect(fakeInstance.setCenter).not.toHaveBeenCalled();

    await act(async () => {
      root.unmount();
      container.remove();
    });
    vi.mocked(useWorkflowInitialFit).mockReturnValue({ pendingInitialFit: false });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
  });

  it("re-centers the selected card after initial fit replaces an early focus move", async () => {
    fakeInstance.getZoom.mockReturnValue(0.8);
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    vi.mocked(useWorkflowInitialFit).mockReturnValue({ pendingInitialFit: false });
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);

    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas
          graph={sampleGraph()}
          selectedNodeId="protocol_design"
          layoutMode="serpentine"
        />,
      );
    });
    expect(fakeInstance.setCenter).toHaveBeenCalledTimes(1);

    fakeInstance.setCenter.mockClear();
    vi.mocked(useWorkflowInitialFit).mockReturnValue({ pendingInitialFit: true });
    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas
          graph={sampleGraph()}
          selectedNodeId="protocol_design"
          layoutMode="serpentine"
        />,
      );
    });
    expect(fakeInstance.setCenter).not.toHaveBeenCalled();

    vi.mocked(useWorkflowInitialFit).mockReturnValue({ pendingInitialFit: false });
    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas
          graph={sampleGraph()}
          selectedNodeId="protocol_design"
          layoutMode="serpentine"
        />,
      );
    });
    expect(fakeInstance.setCenter).toHaveBeenCalledWith(
      190,
      116,
      expect.objectContaining({ zoom: 0.8, duration: 220 }),
    );

    await act(async () => {
      root.unmount();
      container.remove();
    });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
  });

  it("does not pan when the user clicked a card on the canvas", async () => {
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook(sampleLayoutNodes()));
    const onSelectNode = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas
          graph={sampleGraph()}
          selectedNodeId={null}
          onSelectNode={onSelectNode}
          layoutMode="serpentine"
        />,
      );
    });

    const rfProps = rfCalls[0];
    (rfProps.onNodeClick as (event: unknown, node: { id: string; type?: string }) => void)(
      {},
      { id: "protocol_design", type: "agentTask" },
    );
    expect(onSelectNode).toHaveBeenCalledWith("protocol_design");
    fakeInstance.setCenter.mockClear();

    await act(async () => {
      root.render(
        <ShadcnWorkflowCanvas
          graph={sampleGraph()}
          selectedNodeId="protocol_design"
          onSelectNode={onSelectNode}
          layoutMode="serpentine"
        />,
      );
    });

    expect(fakeInstance.setCenter).not.toHaveBeenCalled();

    await act(async () => {
      root.unmount();
      container.remove();
    });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue(idleLayoutHook());
  });

  it("does not expose React Flow selection-change callbacks that can replay stale nodes", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={emptyGraph()} selectedNodeId="source_extraction" />);
    });

    expect(rfCalls[0].onSelectionChange).toBeUndefined();

    await act(async () => {
      root.unmount();
      container.remove();
    });
  });

  it("shows a degraded banner when the layout hook reports a failure (P1-5)", async () => {
    vi.mocked(useWorkflowAutoLayout).mockReturnValue({
      nodes: [],
      edges: [],
      layoutRevision: 1,
      degraded: { reason: "layout engine crashed" },
      initialFitRevision: null,
      structureKey: "structure:empty",
      acknowledgeInitialFit: vi.fn(),
      fitAll: vi.fn(),
      reportMeasuredSize: vi.fn(),
    });
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<ShadcnWorkflowCanvas graph={emptyGraph()} />);
    });

    const banner = container.querySelector('[data-vui="workflow-degraded"]');
    expect(banner).toBeTruthy();
    expect(banner?.textContent).toContain("布局降级");
    expect(banner?.textContent).toContain("layout engine crashed");

    await act(async () => {
      root.unmount();
      container.remove();
    });
    vi.mocked(useWorkflowAutoLayout).mockReturnValue({
      nodes: [],
      edges: [],
      layoutRevision: 1,
      degraded: null,
      initializing: false,
      initialFitRevision: null,
      structureKey: "structure:empty",
      acknowledgeInitialFit: vi.fn(),
      fitAll: vi.fn(),
      reportMeasuredSize: vi.fn(),
    });
  });
});

describe("WorkflowCanvasControls standalone (P1-1)", () => {
  it("prefers the injected onFitAll over the React Flow instance fallback", async () => {
    const onFitAll = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(<WorkflowCanvasControls onFitAll={onFitAll} />);
    });

    const fitAllButton = container.querySelector('[aria-label="适应全部"]');
    expect(fitAllButton).toBeTruthy();
    await act(async () => {
      (fitAllButton as HTMLButtonElement).click();
    });
    await act(async () => {
      root.unmount();
      container.remove();
    });

    expect(onFitAll).toHaveBeenCalledTimes(1);
    expect(fakeInstance.fitView).not.toHaveBeenCalled();
  });

  it("keeps navigation controls visible while grouping manual layout actions in one menu", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    await act(async () => {
      root.render(
        <WorkflowCanvasControls
          runtimeCurrentNodeIds={["source_extraction"]}
          manualLayoutPresentation="menu"
          manualLayout={{
            canUndo: true,
            locked: false,
            onAutoArrange: vi.fn(),
            onUndo: vi.fn(),
            onToggleLock: vi.fn(),
          }}
        />,
      );
    });

    for (const label of ["放大画布", "缩小画布", "适应全部", "定位当前工作", "布局操作"]) {
      expect(container.querySelector(`[aria-label="${label}"]`)).not.toBeNull();
    }
    expect(container.querySelector('[aria-label="自动整理画布"]')).toBeNull();
    expect(container.querySelector('[aria-label="撤销布局调整"]')).toBeNull();
    expect(container.querySelector('[aria-label="锁定布局"]')).toBeNull();

    await act(async () => {
      root.unmount();
      container.remove();
    });
  });

  it("uses English accessibility labels for canvas controls when lang is English", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    const manualLayout = {
      canUndo: true,
      locked: false,
      onAutoArrange: vi.fn(),
      onUndo: vi.fn(),
      onToggleLock: vi.fn(),
    };
    await act(async () => {
      root.render(
        <WorkflowCanvasControls
          lang="en"
          runtimeCurrentNodeIds={["source_extraction"]}
          manualLayout={manualLayout}
        />,
      );
    });
    for (const label of [
      "Zoom in canvas",
      "Zoom out canvas",
      "Fit all",
      "Locate current work",
      "Auto-arrange canvas",
      "Undo layout change",
      "Lock layout",
    ]) {
      expect(container.querySelector(`[aria-label="${label}"]`)).not.toBeNull();
    }
    expect(container.querySelector('[title="Zoom in"]')).not.toBeNull();
    expect(container.querySelector('[title="Fit all steps"]')).not.toBeNull();

    await act(async () => {
      root.render(
        <WorkflowCanvasControls
          lang="en"
          runtimeCurrentNodeIds={["source_extraction"]}
          manualLayoutPresentation="menu"
          manualLayout={manualLayout}
        />,
      );
    });
    expect(container.querySelector('[aria-label="Layout actions"]')).not.toBeNull();
    expect(container.querySelector('[aria-label="Auto-arrange canvas"]')).toBeNull();

    await act(async () => {
      root.unmount();
      container.remove();
    });
  });
});
