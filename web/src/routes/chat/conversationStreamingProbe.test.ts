import { afterEach, describe, expect, it, vi } from "vitest";

import {
  conversationStreamingProbeTelemetryFields,
  createConversationStreamingProbe,
  evaluateConversationStreamingProbeBudget,
  type ConversationStreamingProbeSnapshot,
  type StreamingPerformanceTarget,
} from "./conversationStreamingProbe";
import { STREAMING_PERFORMANCE_BUDGET } from "./streamingPerformanceBudget";

type FakeEntry = {
  entryType?: string;
  duration?: number;
  startTime?: number;
  blockingDuration?: number;
};

type FakeObserverInstance = {
  callback: (list: { getEntries: () => FakeEntry[] }) => void;
  entryTypes: string[];
  disconnected: boolean;
  disconnectCalls: number;
  emit(entries: FakeEntry[]): void;
};

function createFakeObserverConstructor(config: {
  supportedEntryTypes?: string[];
  throwOnObserveTypes?: string[];
} = {}) {
  const instances: FakeObserverInstance[] = [];
  class FakePerformanceObserver {
    static supportedEntryTypes = config.supportedEntryTypes;

    callback: (list: { getEntries: () => FakeEntry[] }) => void;
    entryTypes: string[] = [];
    disconnected = false;
    disconnectCalls = 0;

    constructor(callback: (list: { getEntries: () => FakeEntry[] }) => void) {
      this.callback = callback;
      instances.push(this);
    }

    observe(options: { entryTypes?: string[] }) {
      const entryTypes = options.entryTypes ?? [];
      if (entryTypes.some((type) => config.throwOnObserveTypes?.includes(type))) {
        throw new Error(`unsupported entry type: ${entryTypes.join(",")}`);
      }
      this.entryTypes = entryTypes;
    }

    disconnect() {
      this.disconnected = true;
      this.disconnectCalls += 1;
    }

    emit(entries: FakeEntry[]) {
      this.callback({ getEntries: () => entries });
    }
  }
  return {
    ctor: FakePerformanceObserver as unknown as typeof PerformanceObserver,
    instances,
  };
}

function createFakePerformance(memory?: {
  usedJSHeapSize?: number;
  totalJSHeapSize?: number;
  jsHeapSizeLimit?: number;
}) {
  let memoryReads = 0;
  const target = {
    get memory() {
      memoryReads += 1;
      return memory;
    },
  } as unknown as StreamingPerformanceTarget;
  return {
    target,
    getMemoryReads: () => memoryReads,
  };
}

function findInstance(instances: FakeObserverInstance[], entryType: string) {
  return instances.find((instance) => instance.entryTypes.includes(entryType));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("conversation streaming probe", () => {
  it("degrades without performance.memory or PerformanceObserver and never throws", () => {
    vi.stubGlobal("PerformanceObserver", undefined);
    const probe = createConversationStreamingProbe({
      getPerformance: () => undefined,
    });

    expect(() => probe.start()).not.toThrow();
    const sample = probe.sample(1_000);
    expect(sample).not.toBeNull();
    expect(sample).toMatchObject({
      windowMs: STREAMING_PERFORMANCE_BUDGET.longTaskWindowMs,
      memory: { available: false },
      longTask: { supported: false, count: 0, maxDurationMs: 0 },
      longAnimationFrame: { supported: false, count: 0, maxBlockingMs: 0 },
    });
    const fields = conversationStreamingProbeTelemetryFields(
      sample!,
      evaluateConversationStreamingProbeBudget(sample!, 25),
    );
    expect(fields).toMatchObject({
      memorySampleAvailable: false,
      longTaskSupported: false,
      longAnimationFrameSupported: false,
      longTaskWindowCount: 0,
      performanceBudgetStatus: "ok",
      performanceBudgetSignals: "",
    });
    expect(fields).not.toHaveProperty("usedJSHeapMB");
    expect(fields).not.toHaveProperty("jsHeapLimitMB");
    expect(() => probe.dispose()).not.toThrow();
  });

  it("degrades when performance exists without the memory API", () => {
    const probe = createConversationStreamingProbe({
      getPerformance: () => ({} as StreamingPerformanceTarget),
      getPerformanceObserver: () => undefined,
    });
    probe.start();
    const sample = probe.sample(1_000);
    expect(sample?.memory).toEqual({ available: false });
    probe.dispose();
  });

  it("samples memory and rolling long-task windows with bounded fields", () => {
    const { ctor, instances } = createFakeObserverConstructor({
      supportedEntryTypes: ["longtask", "long-animation-frame"],
    });
    const memory = createFakePerformance({
      usedJSHeapSize: 50 * 1024 * 1024,
      totalJSHeapSize: 80 * 1024 * 1024,
      jsHeapSizeLimit: 200 * 1024 * 1024,
    });
    const receivedLongTasks: Array<{ duration: number; startTime: number }> = [];
    const probe = createConversationStreamingProbe({
      getPerformance: () => memory.target,
      getPerformanceObserver: () => ctor,
      onLongTaskEntry: (entry) => receivedLongTasks.push(entry),
    });
    probe.start();

    expect(instances).toHaveLength(2);
    const longTaskObserver = findInstance(instances, "longtask");
    const loafObserver = findInstance(instances, "long-animation-frame");
    expect(longTaskObserver).toBeDefined();
    expect(loafObserver).toBeDefined();

    longTaskObserver!.emit([
      { entryType: "longtask", startTime: 100, duration: 70 },
      { entryType: "longtask", startTime: 200, duration: 120 },
    ]);
    loafObserver!.emit([
      { entryType: "long-animation-frame", startTime: 120, duration: 200, blockingDuration: 30 },
      { entryType: "long-animation-frame", startTime: 220, duration: 260, blockingDuration: 80 },
    ]);

    const sample = probe.sample(300);
    expect(sample).not.toBeNull();
    expect(sample!.memory).toEqual({
      available: true,
      usedJSHeapMB: 50,
      jsHeapLimitMB: 200,
      heapUsedRatio: 0.25,
    });
    expect(sample!.longTask).toEqual({ supported: true, count: 2, maxDurationMs: 120 });
    expect(sample!.longAnimationFrame).toEqual({ supported: true, count: 2, maxBlockingMs: 80 });
    expect(receivedLongTasks).toEqual([
      { duration: 70, startTime: 100 },
      { duration: 120, startTime: 200 },
    ]);

    const budget = evaluateConversationStreamingProbeBudget(sample!, 25);
    expect(budget.status).toBe("exceeded");
    expect(budget.exceededSignals).toEqual(["long_task", "long_animation_frame"]);
    const fields = conversationStreamingProbeTelemetryFields(sample!, budget);
    expect(fields).toMatchObject({
      memorySampleAvailable: true,
      usedJSHeapMB: 50,
      jsHeapLimitMB: 200,
      heapUsedRatio: 0.25,
      longTaskSupported: true,
      longTaskWindowMs: STREAMING_PERFORMANCE_BUDGET.longTaskWindowMs,
      longTaskWindowCount: 2,
      longTaskWindowMaxDurationMs: 120,
      longAnimationFrameSupported: true,
      longAnimationFrameWindowCount: 2,
      longAnimationFrameWindowMaxBlockingMs: 80,
      performanceBudgetStatus: "exceeded",
      performanceBudgetSignals: "long_task,long_animation_frame",
    });

    const laterSample = probe.sample(20_000);
    expect(laterSample).not.toBeNull();
    expect(laterSample!.longTask).toEqual({ supported: true, count: 0, maxDurationMs: 0 });
    expect(laterSample!.longAnimationFrame).toEqual({
      supported: true,
      count: 0,
      maxBlockingMs: 0,
    });
    probe.dispose();
  });

  it("throttles probe samples and memory reads by the configured intervals", () => {
    const { ctor } = createFakeObserverConstructor({ supportedEntryTypes: [] });
    const memory = createFakePerformance({
      usedJSHeapSize: 10 * 1024 * 1024,
      jsHeapSizeLimit: 100 * 1024 * 1024,
    });
    const probe = createConversationStreamingProbe({
      getPerformance: () => memory.target,
      getPerformanceObserver: () => ctor,
      probeSampleIntervalMs: 500,
      memorySampleIntervalMs: 2_000,
    });
    probe.start();

    expect(probe.sample(1_000)).not.toBeNull();
    expect(memory.getMemoryReads()).toBe(1);

    expect(probe.sample(1_200)).toBeNull();
    expect(memory.getMemoryReads()).toBe(1);

    expect(probe.sample(1_500)).not.toBeNull();
    expect(memory.getMemoryReads()).toBe(1);

    expect(probe.sample(2_000)).not.toBeNull();
    expect(memory.getMemoryReads()).toBe(1);

    expect(probe.sample(3_000)).not.toBeNull();
    expect(memory.getMemoryReads()).toBe(2);
    probe.dispose();
  });

  it("keeps the recent long-task window bounded", () => {
    const { ctor, instances } = createFakeObserverConstructor({
      supportedEntryTypes: ["longtask"],
    });
    const probe = createConversationStreamingProbe({
      getPerformance: () => undefined,
      getPerformanceObserver: () => ctor,
      longTaskWindowMaxEntries: 4,
    });
    probe.start();
    expect(instances).toHaveLength(1);
    expect(instances[0].entryTypes).toEqual(["longtask"]);

    instances[0].emit(
      Array.from({ length: 100 }, (_, index) => ({
        entryType: "longtask",
        startTime: 100 + index,
        duration: index + 1,
      })),
    );
    const sample = probe.sample(1_000);
    expect(sample).not.toBeNull();
    expect(sample!.longTask.supported).toBe(true);
    expect(sample!.longTask.count).toBe(4);
    expect(sample!.longTask.maxDurationMs).toBe(100);
    expect(sample!.longAnimationFrame.supported).toBe(false);
    probe.dispose();
  });

  it("bounds telemetry fields to the budget caps", () => {
    const snapshot: ConversationStreamingProbeSnapshot = {
      sampledAtMs: 1_000,
      windowMs: 9_999_999,
      memory: {
        available: true,
        usedJSHeapMB: 9_999_999,
        jsHeapLimitMB: 9_999_999,
        heapUsedRatio: 5,
      },
      longTask: { supported: true, count: 999_999, maxDurationMs: 9_999_999 },
      longAnimationFrame: { supported: true, count: 999_999, maxBlockingMs: 9_999_999 },
    };
    const fields = conversationStreamingProbeTelemetryFields(snapshot, {
      status: "exceeded",
      exceededSignals: ["apply_to_paint", "long_task"],
      exceededSignalText: "x".repeat(500),
    });
    expect(fields.longTaskWindowMs).toBe(STREAMING_PERFORMANCE_BUDGET.maxReportedDurationMs);
    expect(fields.longTaskWindowCount).toBe(STREAMING_PERFORMANCE_BUDGET.maxReportedCount);
    expect(fields.longTaskWindowMaxDurationMs).toBe(
      STREAMING_PERFORMANCE_BUDGET.maxReportedDurationMs,
    );
    expect(fields.longAnimationFrameWindowCount).toBe(
      STREAMING_PERFORMANCE_BUDGET.maxReportedCount,
    );
    expect(fields.longAnimationFrameWindowMaxBlockingMs).toBe(
      STREAMING_PERFORMANCE_BUDGET.maxReportedDurationMs,
    );
    expect(fields.usedJSHeapMB).toBe(STREAMING_PERFORMANCE_BUDGET.maxReportedMegabytes);
    expect(fields.jsHeapLimitMB).toBe(STREAMING_PERFORMANCE_BUDGET.maxReportedMegabytes);
    expect(fields.heapUsedRatio).toBe(1);
    expect(String(fields.performanceBudgetSignals).length).toBeLessThanOrEqual(
      STREAMING_PERFORMANCE_BUDGET.maxReportedTextLength,
    );
    expect(fields.performanceBudgetStatus).toBe("exceeded");
  });

  it("registers observers once and disconnects them on dispose", () => {
    const { ctor, instances } = createFakeObserverConstructor({
      supportedEntryTypes: ["longtask", "long-animation-frame"],
    });
    const probe = createConversationStreamingProbe({
      getPerformance: () => undefined,
      getPerformanceObserver: () => ctor,
    });
    probe.start();
    probe.start();
    expect(instances).toHaveLength(2);
    expect(instances.every((instance) => instance.disconnectCalls === 0)).toBe(true);

    probe.dispose();
    expect(instances.every((instance) => instance.disconnected)).toBe(true);
    expect(instances.every((instance) => instance.disconnectCalls === 1)).toBe(true);
    expect(probe.sample(1_000)).toBeNull();

    expect(() => probe.dispose()).not.toThrow();
    expect(instances.every((instance) => instance.disconnectCalls === 1)).toBe(true);
  });

  it("keeps unsupported or throwing observer types degraded", () => {
    const { ctor, instances } = createFakeObserverConstructor({
      supportedEntryTypes: ["longtask", "long-animation-frame"],
      throwOnObserveTypes: ["long-animation-frame"],
    });
    const probe = createConversationStreamingProbe({
      getPerformance: () => undefined,
      getPerformanceObserver: () => ctor,
    });
    expect(() => probe.start()).not.toThrow();
    expect(instances).toHaveLength(2);
    const failedObserver = instances.find((instance) =>
      instance.entryTypes.length === 0
    );
    expect(failedObserver?.disconnected).toBe(true);
    const longTaskObserver = findInstance(instances, "longtask");
    expect(longTaskObserver).toBeDefined();

    longTaskObserver!.emit([{ entryType: "longtask", startTime: 100, duration: 60 }]);
    const sample = probe.sample(500);
    expect(sample).not.toBeNull();
    expect(sample!.longTask).toEqual({ supported: true, count: 1, maxDurationMs: 60 });
    expect(sample!.longAnimationFrame).toEqual({
      supported: false,
      count: 0,
      maxBlockingMs: 0,
    });
    probe.dispose();
  });

  it("isolates throwing long-task callbacks and malformed observer entries", () => {
    const { ctor, instances } = createFakeObserverConstructor({
      supportedEntryTypes: ["longtask"],
    });
    const probe = createConversationStreamingProbe({
      getPerformance: () => undefined,
      getPerformanceObserver: () => ctor,
      onLongTaskEntry: () => {
        throw new Error("callback failed");
      },
    });
    probe.start();
    const longTaskObserver = findInstance(instances, "longtask")!;
    expect(() => {
      longTaskObserver.emit([
        { entryType: "longtask", startTime: Number.NaN, duration: -5 },
        { entryType: "longtask", startTime: 100, duration: 75 },
      ]);
    }).not.toThrow();
    const sample = probe.sample(500);
    expect(sample).not.toBeNull();
    expect(sample!.longTask).toEqual({ supported: true, count: 2, maxDurationMs: 75 });
    probe.dispose();
  });
});
