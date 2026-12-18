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

export type ChatRouteLongTaskTelemetryReport = {
  message: string;
  summary: boolean;
  fields: Record<string, number | boolean>;
};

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
