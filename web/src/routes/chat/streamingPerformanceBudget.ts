import {
  CHAT_ROUTE_LONG_TASK_WINDOW_MAX_ENTRIES,
  CHAT_ROUTE_LONG_TASK_WINDOW_MS,
} from "./chatRouteLongTaskTelemetry";

/**
 * Central throttling and reporting budget for streaming performance telemetry.
 * Every value is bounded so a long streaming turn cannot turn probe reads or
 * payload fields into unbounded work.
 */
export const STREAMING_PERFORMANCE_BUDGET = {
  frameTelemetryMinIntervalMs: 1_000,
  probeSampleIntervalMs: 500,
  memorySampleIntervalMs: 2_000,
  longTaskWindowMs: CHAT_ROUTE_LONG_TASK_WINDOW_MS,
  longTaskWindowMaxEntries: CHAT_ROUTE_LONG_TASK_WINDOW_MAX_ENTRIES,
  maxReportedDurationMs: 60_000,
  maxReportedCount: 10_000,
  maxReportedMegabytes: 1_000_000,
  maxReportedTextLength: 64,
  applyToPaintBudgetMs: 50,
  longTaskDurationBudgetMs: 50,
  longAnimationFrameBlockingBudgetMs: 50,
  heapUsedRatioBudget: 0.9,
} as const;

export type StreamingPerformanceBudgetSignal =
  | "apply_to_paint"
  | "long_task"
  | "long_animation_frame"
  | "heap_pressure";

export type StreamingPerformanceBudgetAssessment = {
  status: "ok" | "exceeded";
  exceededSignals: StreamingPerformanceBudgetSignal[];
  exceededSignalText: string;
};

export type StreamingSampleGate = {
  tryAcquire(nowMs: number): boolean;
  reset(): void;
};

/** Time-based gate shared by probe samples and memory reads. */
export function createStreamingSampleGate(intervalMs: number): StreamingSampleGate {
  const minimumIntervalMs = Number.isFinite(intervalMs) ? Math.max(0, intervalMs) : 0;
  let lastSampledAtMs: number | null = null;
  return {
    tryAcquire(nowMs: number) {
      if (typeof nowMs !== "number" || !Number.isFinite(nowMs)) {
        return false;
      }
      if (lastSampledAtMs !== null && nowMs - lastSampledAtMs < minimumIntervalMs) {
        return false;
      }
      lastSampledAtMs = nowMs;
      return true;
    },
    reset() {
      lastSampledAtMs = null;
    },
  };
}

/** Clamp and round a telemetry number into a finite, non-negative field value. */
export function clampStreamingMetricNumber(
  value: unknown,
  maximum: number,
  options: { decimals?: number } = {},
): number | undefined {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return undefined;
  }
  const cap = Number.isFinite(maximum) ? Math.max(0, maximum) : 0;
  const decimals = Math.max(0, Math.floor(options.decimals ?? 0));
  const factor = 10 ** decimals;
  const clamped = Math.min(Math.max(0, value), cap);
  return Math.round(clamped * factor) / factor;
}

function exceedsBudget(value: number | undefined, threshold: number): boolean {
  return typeof value === "number" && Number.isFinite(value) && value > threshold;
}

/** Classify observed streaming metrics against the unified performance budget. */
export function evaluateStreamingPerformanceBudget(input: {
  applyToPaintMs?: number;
  longTaskWindowMaxDurationMs?: number;
  longAnimationFrameWindowMaxBlockingMs?: number;
  heapUsedRatio?: number;
}): StreamingPerformanceBudgetAssessment {
  const exceededSignals: StreamingPerformanceBudgetSignal[] = [];
  if (exceedsBudget(input.applyToPaintMs, STREAMING_PERFORMANCE_BUDGET.applyToPaintBudgetMs)) {
    exceededSignals.push("apply_to_paint");
  }
  if (exceedsBudget(
    input.longTaskWindowMaxDurationMs,
    STREAMING_PERFORMANCE_BUDGET.longTaskDurationBudgetMs,
  )) {
    exceededSignals.push("long_task");
  }
  if (exceedsBudget(
    input.longAnimationFrameWindowMaxBlockingMs,
    STREAMING_PERFORMANCE_BUDGET.longAnimationFrameBlockingBudgetMs,
  )) {
    exceededSignals.push("long_animation_frame");
  }
  if (exceedsBudget(input.heapUsedRatio, STREAMING_PERFORMANCE_BUDGET.heapUsedRatioBudget)) {
    exceededSignals.push("heap_pressure");
  }
  const exceededSignalText = exceededSignals.join(",").slice(
    0,
    STREAMING_PERFORMANCE_BUDGET.maxReportedTextLength,
  );
  return {
    status: exceededSignals.length > 0 ? "exceeded" : "ok",
    exceededSignals,
    exceededSignalText,
  };
}
