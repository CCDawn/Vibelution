import { linkSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createHash } from "node:crypto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createAssistantProjectLifecycle, type AssistantProjectLifecycleOptions } from "../src/assistant/projectLifecycle.js";
import { createAssistantProjectLifecycleRequests } from "../src/assistant/projectLifecycleRequests.js";
import { AssistantProjectLifecycleRequestStore } from "../src/assistant/projectLifecycleRequestStore.js";
import { mainLineCommandResultPath } from "../src/lifecycle/mainLine/commandEvidence.js";
import { waitForMainLineIntentPersistence } from "../src/lifecycle/mainLine/commandQueue.js";
import { runWorkbenchLifecycle, type RunWorkbenchLifecycleInput } from "../src/process/workbenchLifecycle.js";

// Change a sibling directory after ancestor discovery, before the receipt read.
const sibling = vi.hoisted(() => ({ create: "" }));
vi.mock("node:fs", async importOriginal => {
  const fs = await importOriginal<typeof import("node:fs")>();
  return { ...fs, lstatSync(path: string, ...args: []) {
    if (sibling.create && /[\\/]results[\\/].+\.json$/.test(path)) {
      const directory = sibling.create;
      sibling.create = "";
      fs.mkdirSync(directory);
    }
    return fs.lstatSync(path, ...args);
  } };
});

const roots: string[] = [];
afterEach(() => { for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true, maxRetries: 10 }); });
function setup(realNative = false, overrides: Partial<AssistantProjectLifecycleOptions> = {}) {
  const temp = realpathSync.native(mkdtempSync(join(tmpdir(), "assistant-lifecycle-requests-"))); roots.push(temp);
  const root = process.platform === "win32" ? temp.toLowerCase() : temp;
  const runtimeManagerDir = join(root, ".runtime", "runtime-manager");
  const directory = join(root, "requests");
  let revision = 1;
  let authorized = true, projectRoot = root, nativeOwner = runtimeManagerDir;
  const otherProjects: Record<string, string> = {};
  const execute = vi.fn(async (command) => {
    await waitForMainLineIntentPersistence(command);
    mkdirSync(join(runtimeManagerDir, "results"), { recursive: true });
    writeFileSync(mainLineCommandResultPath(runtimeManagerDir, command.commandId), JSON.stringify({
      schemaVersion: 1, source: "electron_main", commandId: command.commandId, type: command.type,
      operation: command.operation, accepted: true, ok: true, completed: true,
      message: `${root} SECRET`, startedAt: "2026-10-26T00:00:00Z", settledAt: "2026-10-26T00:00:01Z", runMs: 1000,
    }));
    return { schemaVersion: 1 as const, accepted: true, operation: command.operation, commandId: command.commandId };
  });
  const facadeOptions: AssistantProjectLifecycleOptions = {
    getPermissionSnapshot: () => ({ schemaVersion: 1, revision, projects: { ...(authorized ? { synthetic: projectRoot } : {}), ...otherProjects } }),
    resolveNativeRuntimeManagerDir: () => nativeOwner,
    resolveRuntimeContext: async () => ({ workspaceRoot: projectRoot, runtimeManagerDir: nativeOwner, pythonPath: join(root, "python.exe"), operatorConfigPath: join(root, "test.toml") }),
    readStatus: async () => ({ state: "stopped" }),
    runLifecycle: realNative ? input => runWorkbenchLifecycle({ ...input,
      spawnImpl: () => { throw new Error("native guard must not spawn"); },
      readState: () => ({ backendPid: 0, backendPort: 8000 }), writeState: () => undefined,
      listActiveWork: () => [{ kind: "chat_turn", runId: "synthetic-work", status: "running", sessionId: "synthetic-session" }],
      connect: async () => false, pidAlive: () => false,
    }) : async input => input.queue!.submit({ operation: input.operation, execute }),
    ...overrides,
  };
  const facade = createAssistantProjectLifecycle(facadeOptions);
  const make = (fresh = false) => createAssistantProjectLifecycleRequests({
    facade: fresh ? createAssistantProjectLifecycle(facadeOptions) : facade, store: new AssistantProjectLifecycleRequestStore({ directory }),
  });
  const request = { requestId: "synthetic-request", projectId: "synthetic", operation: "restart" as const };
  return { root, directory, runtimeManagerDir, facade, execute, request, make,
    refresh: () => { revision++; }, revoke: () => { revision++; authorized = false; },
    unrelated: () => { revision++; otherProjects.other = join(root, "unrelated-project"); mkdirSync(otherProjects.other, { recursive: true }); },
    redirect: () => { revision++; projectRoot = join(root, "different-project"); mkdirSync(projectRoot); },
    changeOwner: () => { nativeOwner = join(root, "different-authority", "runtime-manager"); mkdirSync(nativeOwner, { recursive: true }); } };
}

describe("assistant durable lifecycle request recovery", () => {
  it("keeps the original start receipt across a same-target registry refresh during native execution", async () => {
    const f = setup(), nativeExecute = f.execute.getMockImplementation()!;
    f.execute.mockImplementationOnce(async command => {
      const result = await nativeExecute(command);
      f.refresh();
      return result;
    });
    const request = { ...f.request, operation: "start" as const };
    expect(await f.make().dispatch(request)).toMatchObject({ state: "completed", accepted: true });
    f.refresh();
    expect(await f.make(true).receipt(request)).toMatchObject({ state: "completed", accepted: true });
    expect(await f.make(true).dispatch(request)).toMatchObject({ state: "completed", accepted: true });
    expect(f.execute).toHaveBeenCalledTimes(1);
  });

  it("recovers a schema-1 global-epoch binding after unrelated registration changes without rewriting it", async () => {
    const f = setup(), request = { ...f.request, operation: "start" as const };
    const store = new AssistantProjectLifecycleRequestStore({ directory: f.directory });
    const reserved = await store.reserve(request);
    const legacy = { ...f.facade.bindingFor(request.projectId), registryFingerprint: createHash("sha256")
      .update(JSON.stringify([1, [["synthetic", f.root]]])).digest("hex") };
    await store.bind(request, reserved.reservationToken!, legacy, { commandId: "cmd_original_start", type: "open", operation: "start" });
    mkdirSync(join(f.runtimeManagerDir, "results"), { recursive: true });
    writeFileSync(mainLineCommandResultPath(f.runtimeManagerDir, "cmd_original_start"), JSON.stringify({ schemaVersion: 1,
      source: "electron_main", commandId: "cmd_original_start", type: "open", operation: "start", accepted: true, ok: true,
      completed: true, startedAt: "2026-11-02T06:01:53Z", settledAt: "2026-11-02T06:01:55Z", runMs: 2000 }));
    const path = join(f.directory, `${createHash("sha256").update(request.requestId).digest("hex")}.json`);
    const before = readFileSync(path, "utf8");
    f.unrelated(); f.refresh();
    expect(f.facade.bindingFor(request.projectId).registryFingerprint).not.toBe(legacy.registryFingerprint);
    expect(await f.make(true).receipt(request)).toMatchObject({ state: "completed", accepted: true });
    expect(await f.make(true).dispatch(request)).toMatchObject({ state: "completed", accepted: true });
    expect(readFileSync(path, "utf8")).toBe(before);
    expect(f.execute).not.toHaveBeenCalled();
  });

  it.each(["revoke", "redirect", "changeOwner"] as const)("never exposes an old native outcome after real target authority changes: %s", async change => {
    const f = setup();
    await f.make().dispatch(f.request);
    const store = new AssistantProjectLifecycleRequestStore({ directory: f.directory });
    const before = await store.get(f.request.requestId);
    f[change]();
    for (const response of [await f.make(true).receipt(f.request), await f.make(true).dispatch(f.request)]) {
      expect(response.state).toBe("unknown");
      expect(response.accepted).toBeUndefined();
      expect(JSON.stringify(response)).not.toContain("SECRET"); expect(JSON.stringify(response)).not.toContain(f.root);
    }
    expect(await store.get(f.request.requestId)).toEqual(before);
    expect(f.execute).toHaveBeenCalledTimes(1);
  });

  it("reads actual native active-work settlements after recreation, keeping queued restart distinct", async () => {
    const f = setup(true);
    const stop = { ...f.request, requestId: "native-stop", operation: "stop" as const };
    const restart = { ...f.request, requestId: "native-restart" };
    await f.make().dispatch(stop);
    await vi.waitFor(async () => expect(await f.make().receipt(stop)).toMatchObject({ state: "rejected", accepted: false, code: "active_work_blocked" }));
    await f.make().dispatch(restart);
    await vi.waitFor(async () => expect(await f.make().receipt(restart)).toMatchObject({ state: "queued", accepted: true, code: "restart_queued" }));
    const before = await new AssistantProjectLifecycleRequestStore({ directory: f.directory }).get(restart.requestId);
    expect(await f.make().dispatch(restart)).toMatchObject({ state: "queued", code: "restart_queued" });
    expect(await new AssistantProjectLifecycleRequestStore({ directory: f.directory }).get(restart.requestId)).toEqual(before);
  });

  it("recovers the native receipt after controller/store recreation without redispatch", async () => {
    const f = setup();
    const first = await f.make().dispatch(f.request);
    expect(first).toMatchObject({ state: "completed", code: "accepted", accepted: true });
    expect(await f.make().dispatch(f.request)).toEqual(first);
    expect(await f.make().receipt(f.request)).toEqual(first);
    expect(f.execute).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(first)).not.toContain(f.root);
    expect(JSON.stringify(first)).not.toContain("SECRET");
    expect(JSON.stringify(first)).not.toContain("cmd_");
  });

  it("reads the same receipt while a sibling directory is created under the project", async () => {
    const f = setup();
    const first = await f.make().dispatch(f.request);
    expect(first.state).toBe("completed");
    sibling.create = join(f.root, "unrelated-folder");
    try {
      const recovered = await f.make().receipt(f.request);
      expect(sibling.create).toBe("");
      expect(recovered).toEqual(first);
      expect(f.execute).toHaveBeenCalledTimes(1);
    } finally { sibling.create = ""; }
  });

  it("never replays a reservation left unbound by a crash", async () => {
    const f = setup();
    await new AssistantProjectLifecycleRequestStore({ directory: f.directory }).reserve(f.request);
    expect(await f.make().dispatch(f.request)).toMatchObject({ state: "unknown", code: "request_unbound" });
    expect(f.execute).not.toHaveBeenCalled();
  });

  it("checks project permission before reserving capacity or revealing an unbound request", async () => {
    const f = setup();
    const store = new AssistantProjectLifecycleRequestStore({ directory: f.directory, maxRequests: 1 });
    const controller = createAssistantProjectLifecycleRequests({ facade: f.facade, store });
    const denied = { ...f.request, requestId: "bogus-request", projectId: "unregistered" };
    expect(await controller.dispatch(denied)).toMatchObject({ state: "unknown", code: "project_unavailable" });
    expect(await store.get(denied.requestId)).toBeNull();
    expect(await controller.dispatch(f.request)).toMatchObject({ state: "completed" });
    const unavailable = { ...f.facade, bindingFor: () => { throw new Error("revoked"); } };
    expect(await createAssistantProjectLifecycleRequests({ facade: unavailable, store }).receipt(f.request))
      .toMatchObject({ state: "unknown", code: "project_unavailable" });
    expect(f.execute).toHaveBeenCalledTimes(1);
  });

  it("rejects request ID reuse for another operation and revocation of a bound receipt", async () => {
    const f = setup(), controller = f.make();
    await controller.dispatch(f.request);
    expect(await controller.dispatch({ ...f.request, operation: "stop" })).toMatchObject({ state: "rejected", code: "request_conflict" });
    f.revoke();
    expect(await controller.receipt(f.request)).toMatchObject({ state: "unknown", code: "project_unavailable" });
    expect(f.execute).toHaveBeenCalledTimes(1);
  });

  it.each(["missing", "error", "timeout", "handoff", "wrong-command", "queued", "blocked"])("projects %s evidence without inventing completion", async kind => {
    const f = setup(), controller = f.make();
    await controller.dispatch(f.request);
    const row = await new AssistantProjectLifecycleRequestStore({ directory: f.directory }).get(f.request.requestId);
    const path = mainLineCommandResultPath(f.runtimeManagerDir, row!.command!.commandId);
    const raw = JSON.parse(readFileSync(path, "utf8"));
    if (kind === "missing") rmSync(path);
    else {
      if (kind === "error") raw.completed = false;
      if (kind === "timeout") raw.timedOut = true;
      if (kind === "handoff") raw.source = "daemon";
      if (kind === "wrong-command") raw.commandId = "cmd_other";
      if (kind === "queued") raw.code = "restart_queued";
      if (kind === "blocked") { raw.code = "active_work_blocked"; raw.accepted = false; raw.ok = false; }
      writeFileSync(path, JSON.stringify(raw));
    }
    f.unrelated();
    const result = await f.make(true).dispatch(f.request);
    expect(result.state).toBe(kind === "queued" ? "queued" : kind === "blocked" ? "rejected" : "unknown");
    expect(await new AssistantProjectLifecycleRequestStore({ directory: f.directory }).get(f.request.requestId)).toEqual(row);
    expect(f.execute).toHaveBeenCalledTimes(1);
  });

  it("does not reserve on read-only lookup and rejects extra authority or getters", async () => {
    const f = setup(), controller = f.make();
    expect((await controller.receipt(f.request)).state).toBe("not_found");
    expect(await new AssistantProjectLifecycleRequestStore({ directory: f.directory }).get(f.request.requestId)).toBeNull();
    const getter = vi.fn(() => f.request.requestId);
    for (const input of [{ ...f.request, force: true }, { ...f.request, get requestId() { return getter(); } }]) {
      expect((await controller.dispatch(input)).code).toBe("request_invalid");
    }
    expect(getter).not.toHaveBeenCalled();
    expect(f.execute).not.toHaveBeenCalled();
  });

  it.each(["hardlink", "junction", "invalid-utf8", "oversized"])("refuses %s native receipt evidence without replay", async kind => {
    const f = setup(), controller = f.make();
    await controller.dispatch(f.request);
    const row = await new AssistantProjectLifecycleRequestStore({ directory: f.directory }).get(f.request.requestId);
    const path = mainLineCommandResultPath(f.runtimeManagerDir, row!.command!.commandId);
    if (kind === "hardlink") linkSync(path, join(f.root, "linked.json"));
    if (kind === "junction") {
      const moved = join(f.root, "moved-results");
      renameSync(join(f.runtimeManagerDir, "results"), moved);
      symlinkSync(moved, join(f.runtimeManagerDir, "results"), process.platform === "win32" ? "junction" : "dir");
    }
    if (kind === "invalid-utf8") writeFileSync(path, Buffer.from([0xff, 0xfe]));
    if (kind === "oversized") writeFileSync(path, " ".repeat(65 * 1024));
    expect(await controller.dispatch(f.request)).toMatchObject({ state: "unknown", code: "receipt_unavailable" });
    expect(f.execute).toHaveBeenCalledTimes(1);
  });

  it("keeps a command-less lifecycle_failed uncertain and never replays the original request ID", async () => {
    const runLifecycle = vi.fn(async () => { throw new Error("synthetic lifecycle failure"); });
    const f = setup(false, { runLifecycle });
    expect(await f.make().dispatch(f.request)).toMatchObject({ state: "unknown", code: "lifecycle_failed" });
    expect(await f.make(true).receipt(f.request)).toMatchObject({ state: "unknown", code: "request_unbound" });
    expect(await f.make(true).dispatch(f.request)).toMatchObject({ state: "unknown", code: "request_unbound" });
    expect(runLifecycle).toHaveBeenCalledTimes(1);
    expect(f.execute).not.toHaveBeenCalled();
  });

  it("keeps a command-less cancellation uncertain and never replays the original request ID", async () => {
    const runLifecycle = vi.fn((input: RunWorkbenchLifecycleInput) => new Promise<never>((_resolve, reject) => {
      input.signal?.addEventListener("abort", () => reject(new Error("aborted")), { once: true });
    }));
    const f = setup(false, { runLifecycle }), abort = new AbortController();
    const pending = f.make().dispatch(f.request, { signal: abort.signal });
    await vi.waitFor(() => expect(runLifecycle).toHaveBeenCalledTimes(1));
    abort.abort();
    expect(await pending).toMatchObject({ state: "unknown", code: "cancelled" });
    expect(await f.make(true).receipt(f.request)).toMatchObject({ state: "unknown", code: "request_unbound" });
    expect(await f.make(true).dispatch(f.request)).toMatchObject({ state: "unknown", code: "request_unbound" });
    expect(runLifecycle).toHaveBeenCalledTimes(1);
    expect(f.execute).not.toHaveBeenCalled();
  });

  it("keeps a known prerequisite rejection definite and does not execute it", async () => {
    const runLifecycle = vi.fn(async () => { throw new Error("must not run"); });
    const f = setup(false, { resolveRuntimeContext: async () => null, runLifecycle });
    expect(await f.make().dispatch(f.request)).toMatchObject({ state: "rejected", code: "prerequisite_required" });
    expect(await f.make(true).dispatch(f.request)).toMatchObject({ state: "unknown", code: "request_unbound" });
    expect(runLifecycle).not.toHaveBeenCalled();
    expect(f.execute).not.toHaveBeenCalled();
  });
});
