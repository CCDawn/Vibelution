import { describe, expect, it } from "vitest";

import {
  CHAT_ROUTE_LONG_TASK_WINDOW_MAX_ENTRIES,
  CHAT_ROUTE_LONG_TASK_WINDOW_MS,
} from "./chatRouteLongTaskTelemetry";
import {
  STREAMING_PERFORMANCE_BUDGET,
  clampStreamingMetricNumber,
  createStreamingSampleGate,
  evaluateStreamingPerformanceBudget,
} from "./streamingPerformanceBudget";

describe("streaming performance budget", () => {
  it("centralizes bounded sampling, field, and budget constants", () => {
    expect(STREAMING_PERFORMANCE_BUDGET.probeSampleIntervalMs).toBeGreaterThan(0);
    expect(STREAMING_PERFORMANCE_BUDGET.probeSampleIntervalMs).toBeLessThanOrEqual(
      STREAMING_PERFORMANCE_BUDGET.frameTelemetryMinIntervalMs,
    );
    expect(STREAMING_PERFORMANCE_BUDGET.memorySampleIntervalMs).toBeGreaterThanOrEqual(
      STREAMING_PERFORMANCE_BUDGET.probeSampleIntervalMs,
    );
    expect(STREAMING_PERFORMANCE_BUDGET.longTaskWindowMs).toBe(CHAT_ROUTE_LONG_TASK_WINDOW_MS);
    expect(STREAMING_PERFORMANCE_BUDGET.longTaskWindowMaxEntries).toBe(
      CHAT_ROUTE_LONG_TASK_WINDOW_MAX_ENTRIES,
    );
    expect(STREAMING_PERFORMANCE_BUDGET.maxReportedDurationMs).toBeGreaterThan(0);
    expect(STREAMING_PERFORMANCE_BUDGET.maxReportedCount).toBeGreaterThan(0);
    expect(STREAMING_PERFORMANCE_BUDGET.longTaskDurationBudgetMs).toBeGreaterThan(0);
    expect(STREAMING_PERFORMANCE_BUDGET.longAnimationFrameBlockingBudgetMs).toBeGreaterThan(0);
  });

  it("throttles samples by interval and reset restores the first-sample allowance", () => {
    const gate = createStreamingSampleGate(1_000);
    expect(gate.tryAcquire(100)).toBe(true);
    expect(gate.tryAcquire(100)).toBe(false);
    expect(gate.tryAcquire(1_099)).toBe(false);
    expect(gate.tryAcquire(1_100)).toBe(true);
    expect(gate.tryAcquire(1_100)).toBe(false);
    expect(gate.tryAcquire(Number.NaN)).toBe(false);
    gate.reset();
    expect(gate.tryAcquire(1_100)).toBe(true);
  });

  it("clamps reported metrics into finite bounded values", () => {
    expect(clampStreamingMetricNumber(42.6, 100)).toBe(43);
    expect(clampStreamingMetricNumber(42.67, 100, { decimals: 1 })).toBe(42.7);
    expect(clampStreamingMetricNumber(-5, 100)).toBe(0);
    expect(clampStreamingMetricNumber(500, 100)).toBe(100);
    expect(clampStreamingMetricNumber(Number.NaN, 100)).toBeUndefined();
    expect(clampStreamingMetricNumber(Number.POSITIVE_INFINITY, 100)).toBeUndefined();
    expect(clampStreamingMetricNumber("42", 100)).toBeUndefined();
  });

  it("classifies metrics against the unified budget thresholds", () => {
    expect(evaluateStreamingPerformanceBudget({
      applyToPaintMs: STREAMING_PERFORMANCE_BUDGET.applyToPaintBudgetMs,
      longTaskWindowMaxDurationMs: STREAMING_PERFORMANCE_BUDGET.longTaskDurationBudgetMs,
      longAnimationFrameWindowMaxBlockingMs:
        STREAMING_PERFORMANCE_BUDGET.longAnimationFrameBlockingBudgetMs,
      heapUsedRatio: STREAMING_PERFORMANCE_BUDGET.heapUsedRatioBudget,
    })).toEqual({
      status: "ok",
      exceededSignals: [],
      exceededSignalText: "",
    });

    const exceeded = evaluateStreamingPerformanceBudget({
      applyToPaintMs: STREAMING_PERFORMANCE_BUDGET.applyToPaintBudgetMs + 1,
      longTaskWindowMaxDurationMs: STREAMING_PERFORMANCE_BUDGET.longTaskDurationBudgetMs + 1,
      longAnimationFrameWindowMaxBlockingMs:
        STREAMING_PERFORMANCE_BUDGET.longAnimationFrameBlockingBudgetMs + 1,
      heapUsedRatio: STREAMING_PERFORMANCE_BUDGET.heapUsedRatioBudget + 0.01,
    });
    expect(exceeded.status).toBe("exceeded");
    expect(exceeded.exceededSignals).toEqual([
      "apply_to_paint",
      "long_task",
      "long_animation_frame",
      "heap_pressure",
    ]);
    expect(exceeded.exceededSignalText).toBe(
      "apply_to_paint,long_task,long_animation_frame,heap_pressure",
    );
    expect(exceeded.exceededSignalText.length).toBeLessThanOrEqual(
      STREAMING_PERFORMANCE_BUDGET.maxReportedTextLength,
    );
  });

  it("ignores missing or invalid metrics in budget evaluation", () => {
    expect(evaluateStreamingPerformanceBudget({})).toMatchObject({ status: "ok" });
    expect(evaluateStreamingPerformanceBudget({
      applyToPaintMs: Number.NaN,
      longTaskWindowMaxDurationMs: Number.POSITIVE_INFINITY,
      longAnimationFrameWindowMaxBlockingMs: -10,
      heapUsedRatio: Number.NaN,
    })).toMatchObject({ status: "ok", exceededSignals: [] });
  });
});
