import { afterEach, describe, expect, it, vi } from "vitest";

import {
  BACKEND_HEALTH_TIMEOUT_MS,
  fetchJson,
  fetchJsonWithTimeout,
  fetchWithControl,
  getControlToken,
  clearControlToken,
  isFetchJsonHttpError,
  isFetchAbortError,
  resetControlTokenForTests,
  RUNTIME_SUMMARY_TIMEOUT_MS,
  seedControlTokenForTests,
  setFetchJsonFailureReporter,
} from "./client";

describe("control-token waiting boundaries", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    resetControlTokenForTests();
  });

  it("rejects a pre-aborted caller without starting work or leaking an unhandled rejection", async () => {
    const runtime = globalThis as unknown as { process: { on: (name: string, listener: (error: unknown) => void) => void; off: (name: string, listener: (error: unknown) => void) => void } };
    const unhandled: unknown[] = [];
    const listener = (error: unknown) => { unhandled.push(error); };
    runtime.process.on("unhandledRejection", listener);
    const fetchMock = vi.fn(); vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController(); controller.abort();
    try {
      await expect(fetchJsonWithTimeout("/api/agents", { timeoutMs: 20, signal: controller.signal })).rejects.toMatchObject({ name: "AbortError" });
      await new Promise(resolve => setTimeout(resolve, 0));
      expect(fetchMock).not.toHaveBeenCalled();
      expect(unhandled).toEqual([]);
    } finally { runtime.process.off("unhandledRejection", listener); }
  });

  it("lets a timed-out caller leave a shared bootstrap without cancelling another caller", async () => {
    vi.useFakeTimers();
    let release!: (value: unknown) => void;
    const token = new Promise(resolve => { release = resolve; });
    const fetchMock = vi.fn((input: string) => input === "/api/control-token"
      ? token : Promise.resolve({ ok: true, json: async () => ({ ok: true }) }));
    vi.stubGlobal("fetch", fetchMock);
    let failure: unknown;
    const timed = fetchJsonWithTimeout("/api/health", { timeoutMs: 20 }).catch(error => { failure = error; });
    const survivor = fetchJson("/api/agents");
    await vi.advanceTimersByTimeAsync(25);
    expect(failure).toMatchObject({ name: "TimeoutError" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const bootstrapSignal = (fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1]?.signal;
    expect(bootstrapSignal?.aborted).not.toBe(true);
    release({ ok: true, json: async () => ({ controlToken: "shared-token" }) });
    await expect(survivor).resolves.toEqual({ ok: true });
    await timed;
    expect(fetchMock.mock.calls.map(call => call[0])).toEqual(["/api/control-token", "/api/agents"]);
  });

  it("honors explicit cancellation while the shared token request is unresolved", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    const controller = new AbortController();
    let failure: unknown;
    const pending = fetchJson("/api/agents", { signal: controller.signal }).catch(error => { failure = error; });
    controller.abort();
    await vi.advanceTimersByTimeAsync(1);
    expect(failure).toMatchObject({ name: "AbortError" });
    await pending;
  });

  it("expires a hung bootstrap independently and permits a fresh flight", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn().mockImplementationOnce(() => new Promise(() => {}))
      .mockResolvedValue({ ok: true, json: async () => ({ controlToken: "replacement" }) });
    vi.stubGlobal("fetch", fetchMock);
    let failure: unknown;
    const pending = getControlToken().catch(error => { failure = error; });
    await vi.advanceTimersByTimeAsync(8_001);
    expect(failure).toMatchObject({ name: "TimeoutError" });
    await pending;
    await expect(getControlToken()).resolves.toMatchObject({ token: "replacement" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("does not let an obsolete failed flight evict a newer cached token", async () => {
    let rejectOld!: (error: Error) => void;
    const fetchMock = vi.fn().mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectOld = reject; }))
      .mockResolvedValue({ ok: true, json: async () => ({ controlToken: "new-token" }) });
    vi.stubGlobal("fetch", fetchMock);
    const old = getControlToken().catch(() => undefined);
    clearControlToken();
    await getControlToken();
    rejectOld(new Error("old flight failed"));
    await old;
    await expect(getControlToken()).resolves.toMatchObject({ token: "new-token" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("renews once before the first guarded burst after an idle restart", async () => {
    vi.useFakeTimers();
    const calls: string[] = [];
    const session = "/api/sessions";
    const tasks = "/api/runtime-tasks";
    const bootstrap = "/api/control-token";
    vi.stubGlobal("fetch", vi.fn(async (path: string) => {
      calls.push(path);
      return new Response(JSON.stringify(path === bootstrap ? { controlToken: "fixture" } : {}));
    }));
    await fetchWithControl(session);
    await fetchWithControl(tasks);
    expect(calls).toEqual([bootstrap, session, tasks]);
    calls.length = 0;
    await vi.advanceTimersByTimeAsync(2_000);
    expect(calls).toEqual([]);
    await Promise.all([fetchWithControl(session), fetchWithControl(tasks)]);
    expect(calls).toEqual([bootstrap, session, tasks]);
  });

  it("forgets only the disconnected origin and never replays the failed write", async () => {
    const origin = "http://127.0.0.1:8765";
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ controlToken: "fixture" }) });
    vi.stubGlobal("fetch", fetchMock);
    await getControlToken(origin);
    await getControlToken();
    fetchMock.mockClear().mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(fetchWithControl("/api/sessions", { method: "POST" })).rejects.toThrow("Failed to fetch");
    await getControlToken(origin);
    await getControlToken();
    expect(fetchMock.mock.calls.map(call => call[0])).toEqual(["/api/sessions", "/api/control-token"]);
  });

  it("shares a slow handshake and measures freshness from its completion", async () => {
    vi.useFakeTimers();
    let finish!: (response: Response) => void;
    const handshake = new Promise<Response>(resolve => { finish = resolve; });
    const fetchMock = vi.fn().mockReturnValue(handshake);
    vi.stubGlobal("fetch", fetchMock);
    const first = getControlToken();
    await vi.advanceTimersByTimeAsync(3_000);
    const second = getControlToken();
    finish(new Response(JSON.stringify({ controlToken: "fixture" })));
    await Promise.all([first, second]);
    await getControlToken();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ cache: "no-store" });
  });

  it("keeps the replacement handshake when an earlier connection fails late", async () => {
    let reject!: (reason: Error) => void;
    const late = new Promise<never>((_, fail) => { reject = fail; });
    const fetchMock = vi.fn().mockReturnValueOnce(late)
      .mockResolvedValue({ ok: true, json: async () => ({ controlToken: "replacement" }) });
    vi.stubGlobal("fetch", fetchMock);
    seedControlTokenForTests();
    const old = fetchWithControl("/api/sessions");
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    clearControlToken();
    await getControlToken();
    reject(new TypeError("Failed to fetch"));
    await expect(old).rejects.toThrow("Failed to fetch");
    await getControlToken();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("bounds a token refresh after a 403 by the original caller deadline", async () => {
    vi.useFakeTimers();
    seedControlTokenForTests();
    const fetchMock = vi.fn().mockResolvedValueOnce({
      ok: false, status: 403, headers: new Headers({ "content-type": "application/json" }),
      json: async () => ({ detail: "Missing or invalid web control token" }),
    }).mockImplementation(() => new Promise(() => {}));
    vi.stubGlobal("fetch", fetchMock);
    let failure: unknown;
    const pending = fetchJsonWithTimeout("/api/agents", { timeoutMs: 20 }).catch(error => { failure = error; });
    await vi.advanceTimersByTimeAsync(25);
    expect(failure).toMatchObject({ name: "TimeoutError" });
    await pending;
    expect(fetchMock.mock.calls.map(call => call[0])).toEqual(["/api/agents", "/api/control-token"]);
  });

  it("joins the newer refresh when another old-token request receives a late 403", async () => {
    seedControlTokenForTests();
    let first403!: (value: unknown) => void, second403!: (value: unknown) => void, tokenReady!: (value: unknown) => void;
    const first = new Promise(resolve => { first403 = resolve; });
    const second = new Promise(resolve => { second403 = resolve; });
    const token = new Promise(resolve => { tokenReady = resolve; });
    const fetchMock = vi.fn().mockReturnValueOnce(first).mockReturnValueOnce(second).mockReturnValueOnce(token)
      .mockResolvedValue({ ok: true, json: async () => ({ ok: true }) });
    vi.stubGlobal("fetch", fetchMock);
    const a = fetchJson("/api/agents/a"), b = fetchJson("/api/agents/b");
    const denied = () => ({ ok: false, status: 403, headers: new Headers({ "content-type": "application/json" }), json: async () => ({ detail: "Missing or invalid web control token" }) });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    first403(denied());
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    second403(denied());
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(fetchMock).toHaveBeenCalledTimes(3);
    tokenReady({ ok: true, json: async () => ({ controlToken: "new-token" }) });
    await expect(Promise.all([a, b])).resolves.toEqual([{ ok: true }, { ok: true }]);
  });
});
import {
  pushClientOperationContext,
  resetClientOperationContextForTests,
} from "../app/clientOperationContext";

describe("fetchJsonWithTimeout", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    resetControlTokenForTests();
  });

  it("keeps bounded heartbeat timeouts exported as finite constants", () => {
    expect(BACKEND_HEALTH_TIMEOUT_MS).toBe(8_000);
    expect(RUNTIME_SUMMARY_TIMEOUT_MS).toBe(10_000);
  });

  it("resolves when the response lands before the timeout", async () => {
    seedControlTokenForTests();
    const fetchMock = vi.fn().mockResolvedValueOnce({
      ok: true,
      json: async () => ({ status: "ok" }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchJsonWithTimeout<{ status: string }>("/api/health", { timeoutMs: 5_000 }),
    ).resolves.toEqual({ status: "ok" });
  });

  it("rejects a hung request once the timeout elapses", async () => {
    seedControlTokenForTests();
    const fetchMock = vi.fn((_input: string, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new DOMException("The operation was aborted.", "AbortError"));
        });
      }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchJsonWithTimeout<{ status: string }>("/api/health", { timeoutMs: 20 }),
    ).rejects.toThrow();
    // The timeout aborted the request instead of leaving it pending.
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("still honors the caller-provided abort signal", async () => {
    seedControlTokenForTests();
    // Emulate real fetch: an already-aborted signal rejects immediately.
    const fetchMock = vi.fn((_input: string, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        const rejectAborted = () => reject(new DOMException("The operation was aborted.", "AbortError"));
        const signal = init?.signal;
        if (!signal || signal.aborted) {
          rejectAborted();
          return;
        }
        signal.addEventListener("abort", rejectAborted);
      }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    const pending = fetchJsonWithTimeout<{ status: string }>("/api/runtime/summary", {
      timeoutMs: 60_000,
      signal: controller.signal,
    });
    controller.abort();
    await expect(pending).rejects.toThrow();
  });

  it("classifies a timeout abort as a reportable failure rather than a user abort", () => {
    // The timeout reason carries a TimeoutError name and no "abort" message,
    // so the transport telemetry reports it as a network failure instead of
    // staying silent like a caller-initiated abort.
    expect(isFetchAbortError(new DOMException("Request timed out after 8000ms", "TimeoutError"))).toBe(false);
    expect(isFetchAbortError(new DOMException("The operation was aborted.", "AbortError"))).toBe(true);
  });
});

describe("fetchJson control token", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    resetControlTokenForTests();
    resetClientOperationContextForTests();
    setFetchJsonFailureReporter(null);
  });

  it("adds the web control token header to mutating requests", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "test-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ ok: true }),
      });
    vi.stubGlobal("fetch", fetchMock);

    const payload = await fetchJson<{ ok: boolean }>("/api/runtime/shutdown", { method: "POST" });

    expect(payload.ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const requestInit = fetchMock.mock.calls[1][1] as RequestInit;
    const headers = requestInit.headers as Headers;
    expect(headers.get("X-Vibelution-Control-Token")).toBe("test-token");
    expect(requestInit.credentials).toBe("same-origin");
  });

  it("attaches the control token to read-only API requests too", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ header: "X-Vibelution-Control-Token", controlToken: "t" }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ status: "ok" }),
      });
    vi.stubGlobal("fetch", fetchMock);

    const payload = await fetchJson<{ status: string }>("/api/health");

    expect(payload.status).toBe("ok");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/control-token");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/health");
  });

  it("returns an unread guarded response for streaming adapters", async () => {
    const streamResponse = new Response("event: ready\ndata: {}\n\n", {
      headers: { "Content-Type": "text/event-stream" },
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ header: "X-Vibelution-Control-Token", controlToken: "stream-token" }),
      })
      .mockResolvedValueOnce(streamResponse);
    vi.stubGlobal("fetch", fetchMock);

    const response = await fetchWithControl("/api/research/workflow-runs/run-a/stream");

    expect(response).toBe(streamResponse);
    expect(response.bodyUsed).toBe(false);
    const requestInit = fetchMock.mock.calls[1][1] as RequestInit;
    expect(new Headers(requestInit.headers).get("X-Vibelution-Control-Token")).toBe("stream-token");
  });

  it("does not attach the local control token to external writes", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce({
      ok: true,
      json: async () => ({ ok: true }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const payload = await fetchJson<{ ok: boolean }>("https://example.invalid/api/probe", { method: "POST" });

    expect(payload.ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const requestInit = fetchMock.mock.calls[0][1] as RequestInit;
    const headers = requestInit.headers as Headers;
    expect(headers.get("X-Vibelution-Control-Token")).toBeNull();
  });

  it("attaches a control token from the target local API origin", async () => {
    vi.stubGlobal("window", {
      location: {
        origin: "http://127.0.0.1:8000",
      },
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "launcher-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ accepted: true }),
      });
    vi.stubGlobal("fetch", fetchMock);

    const payload = await fetchJson<{ accepted: boolean }>("http://127.0.0.1:8765/api/launcher/restart", {
      method: "POST",
    });

    expect(payload.accepted).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0][0]).toBe("http://127.0.0.1:8765/api/control-token");
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ credentials: "include" });
    const requestInit = fetchMock.mock.calls[1][1] as RequestInit;
    const headers = requestInit.headers as Headers;
    expect(requestInit.credentials).toBe("include");
    expect(headers.get("X-Vibelution-Control-Token")).toBe("launcher-token");
  });

  it("reports same-origin API http failures", async () => {
    const reports: unknown[] = [];
    setFetchJsonFailureReporter((report) => reports.push(report));
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({ header: "X-Vibelution-Control-Token", controlToken: "t" }),
        text: async () => "",
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 409,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({ detail: "run is active" }),
        text: async () => "",
      });
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJson("/api/evolution/runs")).rejects.toThrow("run is active");

    expect(reports).toEqual([
      {
        endpoint: "/api/evolution/runs",
        method: "GET",
        status: 409,
        message: "run is active",
        failureKind: "http",
      },
    ]);
  });

  it("surfaces the problem code verbatim when a structured detail has no readable fields", async () => {
    const reports: unknown[] = [];
    setFetchJsonFailureReporter((report) => reports.push(report));
    const structuredDetail = {
      code: "active_work_restart_blocked",
      activeWorkRuns: [{ kind: "chat_turn", runId: "turn-live" }],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "test-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 409,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({ detail: structuredDetail }),
        text: async () => "",
      });
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJson("/api/runtime/restart", { method: "POST" })).rejects.toThrow(
      "active_work_restart_blocked",
    );

    expect(reports).toEqual([
      {
        endpoint: "/api/runtime/restart",
        method: "POST",
        status: 409,
        message: "active_work_restart_blocked",
        failureKind: "http",
      },
    ]);
  });

  it("falls back to compact truncated JSON when the structured detail is unreadable", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "test-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 422,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({
          detail: {
            opaque: "x".repeat(400),
          },
        }),
        text: async () => "",
      });
    vi.stubGlobal("fetch", fetchMock);

    try {
      await fetchJson("/api/probe", { method: "POST" });
      expect.unreachable("expected the request to fail");
    } catch (error) {
      expect((error as Error).message.startsWith('{"detail":{"opaque":"xxx')).toBe(true);
      expect((error as Error).message.endsWith("…")).toBe(true);
      expect((error as Error).message.length).toBeLessThanOrEqual(241);
    }
  });

  it("reads the server message out of a structured detail instead of showing JSON", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "test-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 404,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({ detail: { code: "catalog_question_unknown", message: "unknown question" } }),
        text: async () => "",
      });
    vi.stubGlobal("fetch", fetchMock);

    const result = fetchJson("/api/teams/team-1/workflow-orchestration/hypothesis-first/chain/state-v2");
    await expect(result).rejects.toMatchObject({
      status: 404,
      code: "catalog_question_unknown",
    });
    await expect(result).rejects.toThrow("unknown question");
    await expect(result.catch((error: unknown) => {
      expect(isFetchJsonHttpError(error)).toBe(true);
      expect((error as { details?: unknown }).details).toEqual({
        detail: { code: "catalog_question_unknown", message: "unknown question" },
      });
    })).resolves.toBeUndefined();
  });

  it("maps command_forbidden to plain language when the detail carries no message", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "test-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 403,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({ detail: { code: "command_forbidden", message: "" } }),
        text: async () => "",
      });
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJson("/api/teams/team-1/workflow-orchestration/hypothesis-first/commands", {
      method: "POST",
    })).rejects.toThrow("当前身份无权执行此操作");
  });

  it("appends readiness blockers as readable entries after the detail message", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "test-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 412,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({
          detail: {
            code: "node_not_ready",
            message: "节点尚未就绪",
            blockers: [
              "知识包缺少证据主张",
              { code: "run_not_started", message: "正式运行尚未启动" },
            ],
          },
        }),
        text: async () => "",
      });
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJson("/api/teams/team-1/workflow-orchestration/hypothesis-first/commands", {
      method: "POST",
    })).rejects.toThrow("节点尚未就绪（阻塞项：知识包缺少证据主张；run_not_started：正式运行尚未启动）");
  });

  it("refreshes a rotated control token and retries the guarded request once", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "expired-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 403,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({ detail: "Missing or invalid web control token" }),
        text: async () => "",
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "fresh-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ ok: true }),
      });
    vi.stubGlobal("fetch", fetchMock);

    const payload = await fetchJson<{ ok: boolean }>("/api/runtime/shutdown", { method: "POST" });

    expect(payload.ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(4);
    const retriedRequest = fetchMock.mock.calls[3][1] as RequestInit;
    expect((retriedRequest.headers as Headers).get("X-Vibelution-Control-Token")).toBe("fresh-token");
  });

  it("does not refresh or retry a source-policy 403", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "current-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 403,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({ detail: "Untrusted web control origin" }),
        text: async () => "",
      });
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJson("/api/runtime/shutdown", { method: "POST" })).rejects.toThrow(
      "Untrusted web control origin",
    );

    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("stops after one rotated-token retry", async () => {
    const rejected = () => ({
      ok: false,
      status: 403,
      headers: new Headers({ "content-type": "application/json" }),
      json: async () => ({ detail: "Missing or invalid web control token" }),
      text: async () => "",
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "expired-token",
        }),
      })
      .mockResolvedValueOnce(rejected())
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "also-expired-token",
        }),
      })
      .mockResolvedValueOnce(rejected());
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJson("/api/runtime/shutdown", { method: "POST" })).rejects.toThrow(
      "Missing or invalid web control token",
    );

    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("reports same-origin API network failures", async () => {
    const reports: unknown[] = [];
    setFetchJsonFailureReporter((report) => reports.push(report));
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ header: "X-Vibelution-Control-Token", controlToken: "t" }),
      })
      .mockRejectedValueOnce(new Error("connection lost"));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJson("/api/runtime/summary")).rejects.toThrow("connection lost");

    expect(reports).toEqual([
      {
        endpoint: "/api/runtime/summary",
        method: "GET",
        status: null,
        message: "connection lost",
        failureKind: "network",
      },
    ]);
  });

  it("does not report aborted requests as API failures", async () => {
    const reports: unknown[] = [];
    setFetchJsonFailureReporter((report) => reports.push(report));
    const abortError = new DOMException("signal is aborted without reason", "AbortError");
    const fetchMock = vi.fn().mockRejectedValueOnce(abortError);
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJson("/api/sessions/session-live?messageLimit=40", { signal: new AbortController().signal }))
      .rejects.toThrow(abortError);

    expect(reports).toEqual([]);
  });

  it("classifies abort errors by name and message", () => {
    expect(isFetchAbortError(new DOMException("signal is aborted without reason", "AbortError"))).toBe(true);
    expect(isFetchAbortError(new Error("The operation was aborted."))).toBe(true);
    expect(isFetchAbortError(new Error("connection lost"))).toBe(false);
    expect(isFetchAbortError(null)).toBe(false);
  });

  it("does not report external API failures", async () => {
    const reports: unknown[] = [];
    setFetchJsonFailureReporter((report) => reports.push(report));
    const fetchMock = vi.fn().mockResolvedValueOnce({
      ok: false,
      status: 500,
      headers: new Headers(),
      text: async () => "external failed",
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJson("https://example.invalid/api/probe")).rejects.toThrow("external failed");

    expect(reports).toEqual([]);
  });

  it("adds the active client operation id header to mutating requests", async () => {
    pushClientOperationContext("session_delete-probe-1");
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          header: "X-Vibelution-Control-Token",
          controlToken: "test-token",
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ ok: true }),
      });
    vi.stubGlobal("fetch", fetchMock);

    await fetchJson<{ ok: boolean }>("/api/sessions/session-a", { method: "DELETE" });

    const requestInit = fetchMock.mock.calls[1][1] as RequestInit;
    const headers = requestInit.headers as Headers;
    expect(headers.get("X-Vibelution-Client-Operation-Id")).toBe("session_delete-probe-1");
  });
});
