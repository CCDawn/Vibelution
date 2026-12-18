import {
  createChatRouteLongTaskWindow,
  type ChatRouteLongTaskWindowStats,
} from "./chatRouteLongTaskTelemetry";
import {
  clampStreamingMetricNumber,
  createStreamingSampleGate,
  evaluateStreamingPerformanceBudget,
  STREAMING_PERFORMANCE_BUDGET,
  type StreamingPerformanceBudgetAssessment,
} from "./streamingPerformanceBudget";

export type StreamingPerformanceTarget = Performance & {
  memory?: {
    usedJSHeapSize?: number;
    totalJSHeapSize?: number;
    jsHeapSizeLimit?: number;
  };
};

export type ConversationStreamingProbeMemory = {
  available: boolean;
  usedJSHeapMB?: number;
  jsHeapLimitMB?: number;
  heapUsedRatio?: number;
};

export type ConversationStreamingProbeLongTaskStats = {
  supported: boolean;
  count: number;
  maxDurationMs: number;
};

export type ConversationStreamingProbeLongAnimationFrameStats = {
  supported: boolean;
  count: number;
  maxBlockingMs: number;
};

export type ConversationStreamingProbeSnapshot = {
  sampledAtMs: number;
  windowMs: number;
  memory: ConversationStreamingProbeMemory;
  longTask: ConversationStreamingProbeLongTaskStats;
  longAnimationFrame: ConversationStreamingProbeLongAnimationFrameStats;
};

export type ConversationStreamingProbeOptions = {
  now?: () => number;
  getPerformance?: () => StreamingPerformanceTarget | undefined;
  getPerformanceObserver?: () => typeof PerformanceObserver | undefined;
  onLongTaskEntry?: (entry: { duration: number; startTime: number }) => void;
  probeSampleIntervalMs?: number;
  memorySampleIntervalMs?: number;
  longTaskWindowMs?: number;
  longTaskWindowMaxEntries?: number;
};

export type ConversationStreamingProbe = {
  start(): void;
  dispose(): void;
  sample(nowMs?: number): ConversationStreamingProbeSnapshot | null;
};

type PerformanceObserverLike = {
  observe: PerformanceObserver["observe"];
  disconnect: PerformanceObserver["disconnect"];
};

type LongTaskEntryType = "long-animation-frame" | "longtask";

const BYTES_PER_MEBIBYTE = 1024 * 1024;

function finiteNonNegative(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? Math.max(0, value) : 0;
}

function toMegabytes(bytes: number): number {
  return Math.round((bytes / BYTES_PER_MEBIBYTE) * 10) / 10;
}

function readMemorySnapshot(
  target: StreamingPerformanceTarget | undefined,
): ConversationStreamingProbeMemory {
  if (!target) {
    return { available: false };
  }
  try {
    const memory = target.memory;
    if (!memory || typeof memory !== "object") {
      return { available: false };
    }
    const usedBytes = finiteNonNegative(memory.usedJSHeapSize);
    const limitBytes = finiteNonNegative(memory.jsHeapSizeLimit);
    const usedMB = toMegabytes(usedBytes);
    const limitMB = toMegabytes(limitBytes);
    const ratio = limitBytes > 0 ? Math.min(1, usedBytes / limitBytes) : 0;
    return {
      available: true,
      usedJSHeapMB: clampStreamingMetricNumber(
        usedMB,
        STREAMING_PERFORMANCE_BUDGET.maxReportedMegabytes,
        { decimals: 1 },
      ) ?? 0,
      jsHeapLimitMB: clampStreamingMetricNumber(
        limitMB,
        STREAMING_PERFORMANCE_BUDGET.maxReportedMegabytes,
        { decimals: 1 },
      ) ?? 0,
      heapUsedRatio: clampStreamingMetricNumber(ratio, 1, { decimals: 2 }) ?? 0,
    };
  } catch {
    return { available: false };
  }
}

function resolveSupportedEntryTypes(ctor: typeof PerformanceObserver): Set<string> | null {
  try {
    const supported = (ctor as unknown as { supportedEntryTypes?: unknown }).supportedEntryTypes;
    if (Array.isArray(supported)) {
      return new Set(supported.map((item) => String(item)));
    }
  } catch {
    // Fall through to optimistic observe attempts that fail safely.
  }
  return null;
}

/**
 * Streaming performance probe shared by frame-paint telemetry.
 *
 * Registers at most one PerformanceObserver per supported entry type, keeps
 * rolling long-task evidence in a bounded window, and limits memory reads to
 * the configured sampling interval. Every read is guarded: unavailable APIs
 * degrade to unsupported/empty stats instead of throwing.
 */
export function createConversationStreamingProbe(
  options: ConversationStreamingProbeOptions = {},
): ConversationStreamingProbe {
  const probeSampleIntervalMs = Math.max(
    0,
    Math.floor(options.probeSampleIntervalMs ?? STREAMING_PERFORMANCE_BUDGET.probeSampleIntervalMs),
  );
  const memorySampleIntervalMs = Math.max(
    0,
    Math.floor(options.memorySampleIntervalMs ?? STREAMING_PERFORMANCE_BUDGET.memorySampleIntervalMs),
  );
  const windowMs = Math.max(
    1,
    Math.floor(options.longTaskWindowMs ?? STREAMING_PERFORMANCE_BUDGET.longTaskWindowMs),
  );
  const maxEntries = Math.max(
    1,
    Math.floor(
      options.longTaskWindowMaxEntries
        ?? STREAMING_PERFORMANCE_BUDGET.longTaskWindowMaxEntries,
    ),
  );
  const sampleGate = createStreamingSampleGate(probeSampleIntervalMs);
  const memorySampleGate = createStreamingSampleGate(memorySampleIntervalMs);
  const longTaskWindow = createChatRouteLongTaskWindow({ windowMs, maxEntries });
  const longAnimationFrameWindow = createChatRouteLongTaskWindow({ windowMs, maxEntries });
  let started = false;
  let disposed = false;
  let observers: PerformanceObserverLike[] = [];
  let longTaskSupported = false;
  let longAnimationFrameSupported = false;
  let cachedMemory: ConversationStreamingProbeMemory = { available: false };

  function resolvePerformanceObserverConstructor(): typeof PerformanceObserver | undefined {
    try {
      if (options.getPerformanceObserver) {
        const ctor = options.getPerformanceObserver();
        return typeof ctor === "function" ? ctor : undefined;
      }
      const ctor = (globalThis as { PerformanceObserver?: typeof PerformanceObserver }).PerformanceObserver;
      return typeof ctor === "function" ? ctor : undefined;
    } catch {
      return undefined;
    }
  }

  function resolvePerformanceTarget(): StreamingPerformanceTarget | undefined {
    try {
      if (options.getPerformance) {
        return options.getPerformance();
      }
      if (typeof performance !== "undefined") {
        return performance as StreamingPerformanceTarget;
      }
    } catch {
      return undefined;
    }
    return undefined;
  }

  function resolveNowMs(nowMsOverride?: number): number {
    if (typeof nowMsOverride === "number") {
      return nowMsOverride;
    }
    try {
      const custom = options.now?.();
      if (typeof custom === "number") {
        return custom;
      }
    } catch {
      // Fall through to the standard clock.
    }
    try {
      if (typeof performance !== "undefined" && typeof performance.now === "function") {
        const value = performance.now();
        if (typeof value === "number") {
          return value;
        }
      }
    } catch {
      // Fall through to wall-clock time.
    }
    return Date.now();
  }

  function start(): void {
    if (started) {
      return;
    }
    started = true;
    disposed = false;
    longTaskSupported = false;
    longAnimationFrameSupported = false;
    observers = [];
    longTaskWindow.reset();
    longAnimationFrameWindow.reset();
    sampleGate.reset();
    memorySampleGate.reset();
    cachedMemory = { available: false };

    const ctor = resolvePerformanceObserverConstructor();
    if (!ctor) {
      return;
    }
    const supportedEntryTypes = resolveSupportedEntryTypes(ctor);
    const observeType = (
      entryType: LongTaskEntryType,
      onEntries: (entries: PerformanceEntry[]) => void,
    ): boolean => {
      if (supportedEntryTypes && !supportedEntryTypes.has(entryType)) {
        return false;
      }
      let observer: PerformanceObserverLike | null = null;
      try {
        observer = new ctor((list) => {
          try {
            onEntries(list.getEntries());
          } catch {
            // Observer callbacks must never surface into rendering work.
          }
        });
        observer.observe({ entryTypes: [entryType] });
        observers.push(observer);
        return true;
      } catch {
        try {
          observer?.disconnect();
        } catch {
          // Ignore cleanup failure for an observer that never started.
        }
        return false;
      }
    };

    longAnimationFrameSupported = observeType("long-animation-frame", (entries) => {
      for (const entry of entries) {
        const frame = entry as PerformanceEntry & { blockingDuration?: number };
        const startTime = finiteNonNegative(frame.startTime);
        const duration = finiteNonNegative(frame.duration);
        const blockingDuration = finiteNonNegative(frame.blockingDuration);
        longAnimationFrameWindow.record({ startTime, duration, blockingDuration });
      }
    });

    longTaskSupported = observeType("longtask", (entries) => {
      for (const entry of entries) {
        const startTime = finiteNonNegative(entry.startTime);
        const duration = finiteNonNegative(entry.duration);
        longTaskWindow.record({ startTime, duration });
        try {
          options.onLongTaskEntry?.({ duration, startTime });
        } catch {
          // Route telemetry callbacks must not break observation.
        }
      }
    });
  }

  function dispose(): void {
    if (!started && disposed) {
      return;
    }
    const activeObservers = observers;
    observers = [];
    for (const observer of activeObservers) {
      try {
        observer.disconnect();
      } catch {
        // Ignore disconnect failure during cleanup.
      }
    }
    started = false;
    disposed = true;
    longTaskSupported = false;
    longAnimationFrameSupported = false;
  }

  function sample(nowMsOverride?: number): ConversationStreamingProbeSnapshot | null {
    if (disposed) {
      return null;
    }
    const nowMs = resolveNowMs(nowMsOverride);
    if (!sampleGate.tryAcquire(nowMs)) {
      return null;
    }
    if (memorySampleGate.tryAcquire(nowMs)) {
      cachedMemory = readMemorySnapshot(resolvePerformanceTarget());
    }
    const longTaskStats: ChatRouteLongTaskWindowStats = longTaskWindow.stats(nowMs);
    const longAnimationFrameStats: ChatRouteLongTaskWindowStats = longAnimationFrameWindow.stats(nowMs);
    return {
      sampledAtMs: clampStreamingMetricNumber(nowMs, Number.MAX_SAFE_INTEGER) ?? 0,
      windowMs,
      memory: { ...cachedMemory },
      longTask: {
        supported: longTaskSupported,
        count: clampStreamingMetricNumber(
          longTaskStats.count,
          STREAMING_PERFORMANCE_BUDGET.maxReportedCount,
        ) ?? 0,
        maxDurationMs: clampStreamingMetricNumber(
          longTaskStats.maxDurationMs,
          STREAMING_PERFORMANCE_BUDGET.maxReportedDurationMs,
        ) ?? 0,
      },
      longAnimationFrame: {
        supported: longAnimationFrameSupported,
        count: clampStreamingMetricNumber(
          longAnimationFrameStats.count,
          STREAMING_PERFORMANCE_BUDGET.maxReportedCount,
        ) ?? 0,
        maxBlockingMs: clampStreamingMetricNumber(
          longAnimationFrameStats.maxBlockingDurationMs,
          STREAMING_PERFORMANCE_BUDGET.maxReportedDurationMs,
        ) ?? 0,
      },
    };
  }

  return { start, dispose, sample };
}

export function evaluateConversationStreamingProbeBudget(
  snapshot: ConversationStreamingProbeSnapshot,
  applyToPaintMs?: number,
): StreamingPerformanceBudgetAssessment {
  return evaluateStreamingPerformanceBudget({
    applyToPaintMs,
    longTaskWindowMaxDurationMs: snapshot.longTask.maxDurationMs,
    longAnimationFrameWindowMaxBlockingMs: snapshot.longAnimationFrame.maxBlockingMs,
    heapUsedRatio: snapshot.memory.available ? snapshot.memory.heapUsedRatio : undefined,
  });
}

export function conversationStreamingProbeTelemetryFields(
  snapshot: ConversationStreamingProbeSnapshot,
  budget: StreamingPerformanceBudgetAssessment,
): Record<string, number | boolean | string> {
  const fields: Record<string, number | boolean | string> = {
    memorySampleAvailable: Boolean(snapshot.memory.available),
    longTaskSupported: Boolean(snapshot.longTask.supported),
    longTaskWindowMs: clampStreamingMetricNumber(
      snapshot.windowMs,
      STREAMING_PERFORMANCE_BUDGET.maxReportedDurationMs,
    ) ?? 0,
    longTaskWindowCount: clampStreamingMetricNumber(
      snapshot.longTask.count,
      STREAMING_PERFORMANCE_BUDGET.maxReportedCount,
    ) ?? 0,
    longTaskWindowMaxDurationMs: clampStreamingMetricNumber(
      snapshot.longTask.maxDurationMs,
      STREAMING_PERFORMANCE_BUDGET.maxReportedDurationMs,
    ) ?? 0,
    longAnimationFrameSupported: Boolean(snapshot.longAnimationFrame.supported),
    longAnimationFrameWindowCount: clampStreamingMetricNumber(
      snapshot.longAnimationFrame.count,
      STREAMING_PERFORMANCE_BUDGET.maxReportedCount,
    ) ?? 0,
    longAnimationFrameWindowMaxBlockingMs: clampStreamingMetricNumber(
      snapshot.longAnimationFrame.maxBlockingMs,
      STREAMING_PERFORMANCE_BUDGET.maxReportedDurationMs,
    ) ?? 0,
    performanceBudgetStatus: budget.status === "exceeded" ? "exceeded" : "ok",
    performanceBudgetSignals: String(budget.exceededSignalText ?? "").slice(
      0,
      STREAMING_PERFORMANCE_BUDGET.maxReportedTextLength,
    ),
  };
  if (snapshot.memory.available) {
    const usedJSHeapMB = clampStreamingMetricNumber(
      snapshot.memory.usedJSHeapMB,
      STREAMING_PERFORMANCE_BUDGET.maxReportedMegabytes,
      { decimals: 1 },
    );
    const jsHeapLimitMB = clampStreamingMetricNumber(
      snapshot.memory.jsHeapLimitMB,
      STREAMING_PERFORMANCE_BUDGET.maxReportedMegabytes,
      { decimals: 1 },
    );
    const heapUsedRatio = clampStreamingMetricNumber(snapshot.memory.heapUsedRatio, 1, {
      decimals: 2,
    });
    if (usedJSHeapMB !== undefined) fields.usedJSHeapMB = usedJSHeapMB;
    if (jsHeapLimitMB !== undefined) fields.jsHeapLimitMB = jsHeapLimitMB;
    if (heapUsedRatio !== undefined) fields.heapUsedRatio = heapUsedRatio;
  }
  return fields;
}
