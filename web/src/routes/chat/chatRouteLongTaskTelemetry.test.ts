import { describe, expect, it } from "vitest";

import {
  CHAT_ROUTE_LONG_TASK_BUCKET_MS,
  CHAT_ROUTE_LONG_TASK_MAX_EVENTS_PER_BUCKET,
  createChatRouteLongTaskTelemetryLimiter,
} from "./chatRouteLongTaskTelemetry";

describe("chat route long task telemetry limiter", () => {
  it("caps events per time bucket and summarizes suppressed entries on flush", () => {
    const limiter = createChatRouteLongTaskTelemetryLimiter();
    const reports = [];
    for (let index = 0; index < 20; index += 1) {
      reports.push(...limiter.observe({ duration: 50 + index, startTime: 1_000 + index * 100 }));
    }

    expect(reports).toHaveLength(CHAT_ROUTE_LONG_TASK_MAX_EVENTS_PER_BUCKET);
    expect(reports.every((report) => report.summary === false)).toBe(true);
    expect(reports.map((report) => report.fields.count)).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
    expect(reports[0].fields).toMatchObject({
      durationMs: 50,
      startTimeMs: 1_000,
      count: 1,
      bucketIndex: 0,
      bucketEmittedCount: 1,
      bucketSuppressedCount: 0,
    });

    const summary = limiter.flush();
    expect(summary).toHaveLength(1);
    expect(summary[0]).toMatchObject({
      summary: true,
      fields: {
        durationMs: 69,
        startTimeMs: 2_900,
        count: 20,
        bucketIndex: 0,
        bucketCount: 20,
        bucketEmittedCount: 8,
        bucketSuppressedCount: 12,
        bucketMaxDurationMs: 69,
        summary: true,
      },
    });
    expect(limiter.flush()).toEqual([]);
  });

  it("keeps observing in later buckets with bounded output and cumulative counts", () => {
    const limiter = createChatRouteLongTaskTelemetryLimiter();
    const reports = [];
    for (let bucket = 0; bucket < 5; bucket += 1) {
      for (let index = 0; index < 20; index += 1) {
        reports.push(...limiter.observe({
          duration: 100 + index,
          startTime: bucket * CHAT_ROUTE_LONG_TASK_BUCKET_MS + index * 10,
        }));
      }
    }
    reports.push(...limiter.flush());

    const samples = reports.filter((report) => !report.summary);
    const summaries = reports.filter((report) => report.summary);
    expect(samples).toHaveLength(5 * CHAT_ROUTE_LONG_TASK_MAX_EVENTS_PER_BUCKET);
    expect(summaries).toHaveLength(5);
    expect(reports.length).toBeLessThan(100);
    expect(samples.at(-1)?.fields.count).toBe(88);
    expect(summaries.map((report) => report.fields.bucketIndex)).toEqual([0, 1, 2, 3, 4]);
    for (const report of reports) {
      expect(typeof report.fields.durationMs).toBe("number");
      expect(typeof report.fields.startTimeMs).toBe("number");
      expect(typeof report.fields.count).toBe("number");
    }
    for (const report of summaries) {
      expect(report.fields.bucketSuppressedCount).toBe(12);
    }
  });
});
