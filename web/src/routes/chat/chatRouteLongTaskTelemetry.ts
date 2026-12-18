/**
 * Bounded long-task telemetry for the chat route.
 *
 * The observer stays connected for the lifetime of the route; per-bucket
 * emission caps keep a long active turn from flooding the runtime scene while
 * still preserving duration/start/count evidence and a summary for suppressed
 * entries in each time bucket.
 */
export const CHAT_ROUTE_LONG_TASK_BUCKET_MS = 10_000;
export const CHAT_ROUTE_LONG_TASK_MAX_EVENTS_PER_BUCKET = 8;
export const CHAT_ROUTE_LONG_TASK_WINDOW_MS = CHAT_ROUTE_LONG_TASK_BUCKET_MS;
export const CHAT_ROUTE_LONG_TASK_WINDOW_MAX_ENTRIES = 32;

export type ChatRouteLongTaskTelemetryReport = {
  message: string;
  summary: boolean;
  fields: Record<string, number | boolean>;
};

export type ChatRouteLongTaskWindowEntry = {
  startTime: number;
  duration: number;
  blockingDuration?: number;
};

export type ChatRouteLongTaskWindowStats = {
  count: number;
  maxDurationMs: number;
  maxBlockingDurationMs: number;
};

/**
 * Bounded rolling window for recent long-task / long-animation-frame evidence.
 * It mirrors the limiter above: only a fixed number of entries is retained so
 * a burst of tasks can never grow the payload or memory without bound.
 */
export function createChatRouteLongTaskWindow(options: {
  windowMs?: number;
  maxEntries?: number;
} = {}) {
  const windowMs = Math.max(1, Math.floor(options.windowMs ?? CHAT_ROUTE_LONG_TASK_WINDOW_MS));
  const maxEntries = Math.max(
    1,
    Math.floor(options.maxEntries ?? CHAT_ROUTE_LONG_TASK_WINDOW_MAX_ENTRIES),
  );
  const entries: Array<Required<ChatRouteLongTaskWindowEntry>> = [];
  const finiteNonNegative = (value: number) => (
    Number.isFinite(value) ? Math.max(0, value) : 0
  );

  return {
    record(entry: ChatRouteLongTaskWindowEntry) {
      const startTime = finiteNonNegative(entry.startTime);
      const duration = finiteNonNegative(entry.duration);
      const blockingDuration = entry.blockingDuration === undefined
        ? 0
        : finiteNonNegative(entry.blockingDuration);
      entries.push({ startTime, duration, blockingDuration });
      if (entries.length > maxEntries) {
        entries.splice(0, entries.length - maxEntries);
      }
    },
    stats(nowMs: number): ChatRouteLongTaskWindowStats {
      const now = Number.isFinite(nowMs) ? nowMs : 0;
      const cutoff = now - windowMs;
      for (let index = entries.length - 1; index >= 0; index -= 1) {
        if (entries[index].startTime < cutoff) {
          entries.splice(index, 1);
        }
      }
      let count = 0;
      let maxDurationMs = 0;
      let maxBlockingDurationMs = 0;
      for (const entry of entries) {
        count += 1;
        maxDurationMs = Math.max(maxDurationMs, entry.duration);
        maxBlockingDurationMs = Math.max(maxBlockingDurationMs, entry.blockingDuration);
      }
      return { count, maxDurationMs, maxBlockingDurationMs };
    },
    reset() {
      entries.length = 0;
    },
  };
}

export function createChatRouteLongTaskTelemetryLimiter(options: {
  bucketMs?: number;
  maxEventsPerBucket?: number;
} = {}) {
  const bucketMs = Math.max(1, Math.floor(options.bucketMs ?? CHAT_ROUTE_LONG_TASK_BUCKET_MS));
  const maxEventsPerBucket = Math.max(
    1,
    Math.floor(options.maxEventsPerBucket ?? CHAT_ROUTE_LONG_TASK_MAX_EVENTS_PER_BUCKET),
  );
  let totalCount = 0;
  let bucketIndex = -1;
  let bucketStartMs = 0;
  let bucketEmittedCount = 0;
  let bucketSuppressedCount = 0;
  let bucketMaxDurationMs = 0;
  let bucketTotalDurationMs = 0;
  let bucketMaxSuppressedDurationMs = 0;
  let bucketLastSuppressedStartTimeMs = 0;

  function resetBucket(startTimeMs: number) {
    bucketStartMs = startTimeMs;
    bucketEmittedCount = 0;
    bucketSuppressedCount = 0;
    bucketMaxDurationMs = 0;
    bucketTotalDurationMs = 0;
    bucketMaxSuppressedDurationMs = 0;
    bucketLastSuppressedStartTimeMs = 0;
  }

  function consumeSuppressedSummary(): ChatRouteLongTaskTelemetryReport | null {
    if (bucketSuppressedCount <= 0) {
      return null;
    }
    const report: ChatRouteLongTaskTelemetryReport = {
      message: "Chat route long task bucket summary.",
      summary: true,
      fields: {
        durationMs: Math.round(bucketMaxSuppressedDurationMs),
        startTimeMs: Math.round(bucketLastSuppressedStartTimeMs),
        count: totalCount,
        bucketIndex,
        bucketCount: bucketEmittedCount + bucketSuppressedCount,
        bucketEmittedCount,
        bucketSuppressedCount,
        bucketMaxDurationMs: Math.round(bucketMaxDurationMs),
        bucketTotalDurationMs: Math.round(bucketTotalDurationMs),
        summary: true,
      },
    };
    bucketSuppressedCount = 0;
    return report;
  }

  return {
    observe(entry: { duration: number; startTime: number }): ChatRouteLongTaskTelemetryReport[] {
      const startTimeMs = Number.isFinite(entry.startTime) ? Math.max(0, entry.startTime) : 0;
      const durationMs = Number.isFinite(entry.duration) ? Math.max(0, entry.duration) : 0;
      const reports: ChatRouteLongTaskTelemetryReport[] = [];
      if (bucketIndex < 0 || startTimeMs - bucketStartMs >= bucketMs) {
        const summary = consumeSuppressedSummary();
        if (summary) {
          reports.push(summary);
        }
        bucketIndex += 1;
        resetBucket(startTimeMs);
      }
      totalCount += 1;
      bucketMaxDurationMs = Math.max(bucketMaxDurationMs, durationMs);
      bucketTotalDurationMs += durationMs;
      if (bucketEmittedCount < maxEventsPerBucket) {
        bucketEmittedCount += 1;
        reports.push({
          message: "Chat route long task observed.",
          summary: false,
          fields: {
            durationMs: Math.round(durationMs),
            startTimeMs: Math.round(startTimeMs),
            count: totalCount,
            bucketIndex,
            bucketCount: bucketEmittedCount + bucketSuppressedCount,
            bucketEmittedCount,
            bucketSuppressedCount,
          },
        });
      } else {
        bucketSuppressedCount += 1;
        bucketMaxSuppressedDurationMs = Math.max(bucketMaxSuppressedDurationMs, durationMs);
        bucketLastSuppressedStartTimeMs = startTimeMs;
      }
      return reports;
    },
    flush(): ChatRouteLongTaskTelemetryReport[] {
      const summary = consumeSuppressedSummary();
      return summary ? [summary] : [];
    },
  };
}
