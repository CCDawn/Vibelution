import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { resetControlTokenForTests, seedControlTokenForTests } from "./client";
import {
  consumePlatformVersionEventStream,
  subscribePlatformVersionEvents,
  type PlatformVersionFrame,
  type PlatformVersionStreamState,
} from "./platformVersion";
import platformVersionSource from "./platformVersion.ts?raw";

const STREAM_SECRET = "platform-version-secret";

describe("platform version authenticated SSE", () => {
  beforeEach(() => {
    resetControlTokenForTests();
    seedControlTokenForTests(STREAM_SECRET);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    resetControlTokenForTests();
  });

  it("reads cross-chunk frames with the control header and keeps the token out of the URL", async () => {
    const encoder = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(
          ": keepalive\n\n"
          + "data: {\"type\":\"version.snapshot\",\"snapshot\":{\"currentVersion\":\"3.6.1\"}}\n\n"
          + "data: {not-json}\n\n"
          + "data: {\"type\":\"vers",
        ));
        controller.enqueue(encoder.encode("ion.ping\"}\n\n"));
        controller.close();
      },
    });
    const fetchMock = vi.fn(async () => new Response(body, {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const frames: PlatformVersionFrame[] = [];
    const opened = vi.fn();

    await consumePlatformVersionEventStream({
      signal: new AbortController().signal,
      onOpen: opened,
      onFrame: (frame) => frames.push(frame),
    });

    expect(opened).toHaveBeenCalledTimes(1);
    expect(frames).toEqual([
      { type: "version.snapshot", snapshot: { currentVersion: "3.6.1" } },
      { type: "version.ping" },
    ]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/platform-version/stream");
    expect(url).not.toContain(STREAM_SECRET);
    const headers = new Headers(init.headers);
    expect(headers.get("Accept")).toBe("text/event-stream");
    expect(headers.get("X-Vibelution-Control-Token")).toBe(STREAM_SECRET);
    expect(init.method ?? "GET").toBe("GET");
  });

  it("aborts and cancels the response when a frame callback fails", async () => {
    const encoder = new TextEncoder();
    const cancel = vi.fn();
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode("data: {\"type\":\"version.ping\"}\n\n"));
      },
      cancel,
    });
    const fetchMock = vi.fn(async () => new Response(body, {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const failure = new Error("frame handler failed");

    await expect(consumePlatformVersionEventStream({
      signal: new AbortController().signal,
      onFrame: () => { throw failure; },
    })).rejects.toBe(failure);
    await Promise.resolve();

    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init.signal?.aborted).toBe(true);
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(body.locked).toBe(false);
  });

  it("cancels an active reader on external abort without emitting a partial frame", async () => {
    const encoder = new TextEncoder();
    const cancel = vi.fn();
    let requestSignal: AbortSignal | null | undefined;
    let markOpened: (() => void) | null = null;
    const opened = new Promise<void>((resolve) => {
      markOpened = resolve;
    });
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode("data: {\"type\":\"ver"));
      },
      cancel,
    });
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      requestSignal = init?.signal;
      return new Response(body, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();
    const onFrame = vi.fn();
    const consuming = consumePlatformVersionEventStream({
      signal: controller.signal,
      onOpen: () => markOpened?.(),
      onFrame,
    });

    await opened;
    controller.abort();
    await consuming;
    await Promise.resolve();

    expect(requestSignal?.aborted).toBe(true);
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(onFrame).not.toHaveBeenCalled();
    expect(body.locked).toBe(false);
  });

  it("reconnects after a transient drop, returns to connected, and stops after unsubscribe", async () => {
    vi.useFakeTimers();
    let secondSignal: AbortSignal | null | undefined;
    const secondCancel = vi.fn();
    let secondController: ReadableStreamDefaultController<Uint8Array> | null = null;
    const fetchMock = vi.fn()
      .mockRejectedValueOnce(new TypeError("network down"))
      .mockResolvedValueOnce(Response.json({ controlToken: "refreshed" }))
      .mockImplementationOnce(async (_input: RequestInfo | URL, init?: RequestInit) => {
        expect(new Headers(init?.headers).get("X-Vibelution-Control-Token")).toBe("refreshed");
        secondSignal = init?.signal;
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            secondController = controller;
          },
          cancel: secondCancel,
        });
        return new Response(body, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      });
    vi.stubGlobal("fetch", fetchMock);
    const states: PlatformVersionStreamState[] = [];
    const frames: PlatformVersionFrame[] = [];
    const unsubscribe = subscribePlatformVersionEvents({
      onFrame: (frame) => frames.push(frame),
      onStateChange: (state) => states.push(state),
    });

    await vi.advanceTimersByTimeAsync(0);
    expect(states).toEqual(["connecting", "reconnecting"]);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(3_000);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[1][0]).toBe("/api/control-token");
    expect(states).toEqual(["connecting", "reconnecting", "connected"]);

    secondController?.enqueue(new TextEncoder().encode("data: {\"type\":\"version.ping\"}\n\n"));
    await vi.advanceTimersByTimeAsync(0);
    expect(frames).toEqual([{ type: "version.ping" }]);

    unsubscribe();
    await vi.advanceTimersByTimeAsync(0);
    expect(secondSignal?.aborted).toBe(true);
    expect(secondCancel).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("stops automatic retry on a terminal 403 and reports unavailable", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({ detail: "Forbidden" }),
      {
        status: 403,
        headers: { "Content-Type": "application/json" },
      },
    ));
    vi.stubGlobal("fetch", fetchMock);
    const states: PlatformVersionStreamState[] = [];
    const unsubscribe = subscribePlatformVersionEvents({
      onFrame: vi.fn(),
      onStateChange: (state) => states.push(state),
    });

    await vi.advanceTimersByTimeAsync(0);
    expect(states).toEqual(["connecting", "unavailable"]);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(10_000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    unsubscribe();
  });
});

describe("platform version transport security boundaries", () => {
  it("uses guarded fetch SSE without EventSource or logging", () => {
    expect(platformVersionSource).not.toContain("EventSource");
    expect(platformVersionSource).toContain("fetchWithControl");
    expect(platformVersionSource).not.toContain("console.");
  });
});
