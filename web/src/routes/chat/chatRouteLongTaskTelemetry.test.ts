import { describe, expect, it } from "vitest";

import {
  CHAT_ROUTE_LONG_TASK_BUCKET_MS,
  CHAT_ROUTE_LONG_TASK_MAX_EVENTS_PER_BUCKET,
  CHAT_ROUTE_LONG_TASK_WINDOW_MAX_ENTRIES,
  CHAT_ROUTE_LONG_TASK_WINDOW_MS,
  createChatRouteLongTaskTelemetryLimiter,
  createChatRouteLongTaskWindow,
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

describe("chat route long task recent window", () => {
  it("reports max duration, blocking duration, and count inside the window", () => {
    const window = createChatRouteLongTaskWindow();
    window.record({ startTime: 100, duration: 60, blockingDuration: 20 });
    window.record({ startTime: 200, duration: 140, blockingDuration: 90 });
    window.record({ startTime: 300, duration: 80 });

    expect(window.stats(500)).toEqual({
      count: 3,
      maxDurationMs: 140,
      maxBlockingDurationMs: 90,
    });
  });

  it("evicts entries older than the window and stays bounded by max entries", () => {
    expect(CHAT_ROUTE_LONG_TASK_WINDOW_MS).toBe(CHAT_ROUTE_LONG_TASK_BUCKET_MS);
    expect(CHAT_ROUTE_LONG_TASK_WINDOW_MAX_ENTRIES).toBeGreaterThanOrEqual(4);
    const window = createChatRouteLongTaskWindow({
      windowMs: 1_000,
      maxEntries: 4,
    });
    for (let index = 0; index < 10; index += 1) {
      window.record({ startTime: 100 + index, duration: 10 + index, blockingDuration: 5 });
    }
    const bounded = window.stats(109);
    expect(bounded.count).toBe(4);
    expect(bounded.maxDurationMs).toBe(19);

    const expired = window.stats(2_000);
    expect(expired).toEqual({ count: 0, maxDurationMs: 0, maxBlockingDurationMs: 0 });
    expect(window.stats(2_000)).toEqual(expired);

    window.reset();
    window.record({ startTime: 2_100, duration: 55 });
    expect(window.stats(2_200)).toEqual({
      count: 1,
      maxDurationMs: 55,
      maxBlockingDurationMs: 0,
    });
  });

  it("sanitizes invalid values", () => {
    const window = createChatRouteLongTaskWindow({ windowMs: 1_000, maxEntries: 2 });
    window.record({ startTime: Number.NaN, duration: -10, blockingDuration: Number.NaN });
    window.record({ startTime: Number.POSITIVE_INFINITY, duration: 25, blockingDuration: 15 });
    expect(window.stats(100)).toEqual({
      count: 2,
      maxDurationMs: 25,
      maxBlockingDurationMs: 15,
    });
  });
});
