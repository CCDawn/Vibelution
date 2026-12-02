import { EventEmitter, once } from "node:events";
import { join } from "node:path";
import { PassThrough } from "node:stream";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ModelSettingsWorkerClient, type ModelSettingsWorkerSpawn } from "../src/process/modelSettingsWorker.js";

type RequestFrame = { id: string; payload: unknown };

function harness({
  exitOnEof = true, exitOnKill = true, env, pythonPath = "C:/Python/python.exe",
}: { exitOnEof?: boolean; exitOnKill?: boolean; env?: NodeJS.ProcessEnv; pythonPath?: string } = {}) {
  function createChild() {
    const stdin = new PassThrough();
    const stdout = new PassThrough();
    const emitter = new EventEmitter();
    const exit = () => {
      emitter.emit("exit", 0, null);
      stdout.end();
      emitter.emit("close", 0, null);
    };
    const kill = vi.fn(() => {
      if (exitOnKill) exit();
      return true;
    });
    const frames: RequestFrame[] = [];
    stdin.on("data", (line: Buffer) => frames.push(JSON.parse(line.toString("utf8"))));
    if (exitOnEof) stdin.once("finish", exit);
    const child = Object.assign(emitter, { stdin, stdout, kill, unref: vi.fn() });
    return {
      child, frames, exit,
      reply: (index: number, payload: unknown) => stdout.write(`${JSON.stringify({
        id: frames[index].id, ok: true, payload,
      })}\n`),
    };
  }
  const children: ReturnType<typeof createChild>[] = [];
  const spawnImpl = vi.fn<ModelSettingsWorkerSpawn>(() => {
    const instance = createChild();
    children.push(instance);
    return instance.child as unknown as ReturnType<ModelSettingsWorkerSpawn>;
  });
  const client = new ModelSettingsWorkerClient({
    workspaceRoot: "C:/Vibelution",
    pythonPath,
    operatorConfigPath: "C:/Operator/config.toml",
    env,
    spawnImpl,
  });
  return { client, children, spawnImpl };
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

describe("ModelSettingsWorkerClient", () => {
  it("spawns lazily, sends credentials only on stdin, and matches out-of-order replies", async () => {
    const { client, children, spawnImpl } = harness();
    const token = "worker-test-secret-6066";
    expect(spawnImpl).not.toHaveBeenCalled();
    const first = client.invoke({ action: "addProvider", body: { apiKey: token } });
    const second = client.invoke({ action: "workspace" });
    expect(spawnImpl).toHaveBeenCalledTimes(1);
    const [command, args, { env, ...options }] = spawnImpl.mock.calls[0];
    expect(command).toBe("C:/Python/python.exe");
    expect(args).toEqual([
      "-u", join("C:/Vibelution", "scripts", "launcher_model_settings_worker.py"),
      "--workspace", "C:/Vibelution", "--config", "C:/Operator/config.toml",
    ]);
    expect(options).toEqual({
      cwd: "C:/Vibelution", shell: false, windowsHide: true, stdio: ["pipe", "pipe", "ignore"],
    });
    expect(env.PYTHONIOENCODING).toBe("utf-8");
    expect(env.PYTHONUTF8).toBe("1");
    expect(JSON.stringify({ args, env }).includes(token)).toBe(false);
    const worker = children[0];
    expect(worker.frames[0].payload).toEqual({ action: "addProvider", body: { apiKey: token } });
    expect(worker.frames[0].id).not.toBe(worker.frames[1].id);
    const secondLine = JSON.stringify({ id: worker.frames[1].id, ok: true, payload: "模型" });
    const bytes = Buffer.from(`${secondLine}\n`, "utf8");
    const split = bytes.indexOf(Buffer.from("模")) + 1;
    worker.child.stdout.write(bytes.subarray(0, split));
    worker.child.stdout.write(Buffer.concat([bytes.subarray(split), Buffer.from(`${JSON.stringify({
      id: worker.frames[0].id, ok: false,
      error: { code: "LAUNCHER_IPC_HTTP_409", message: "Reload and try again." },
    })}\n`)]));
    await expect(second).resolves.toEqual({ ok: true, payload: "模型" });
    await expect(first).resolves.toEqual({
      ok: false, error: { code: "LAUNCHER_IPC_HTTP_409", message: "Reload and try again." },
    });
    await client.close();
    expect(worker.child.kill).not.toHaveBeenCalled();
  });

  it("spawns with the selected environment snapshot without reintroducing parent Python paths", async () => {
    vi.stubEnv("PYTHONPATH", "C:/OldPython/imports");
    vi.stubEnv("PYTHONHOME", "C:/OldPython");
    vi.stubEnv("HOME", "C:/OldProfile");
    const env = { HOME: "C:/SelectedProfile", VIBELUTION_DATA_HOME: "C:/SelectedData" };
    const { client, children, spawnImpl } = harness({ env });
    const pending = client.invoke({ action: "workspace" });
    const spawnedEnv = spawnImpl.mock.calls[0][2].env;
    expect(spawnedEnv.HOME).toBe("C:/SelectedProfile");
    expect(spawnedEnv.VIBELUTION_DATA_HOME).toBe("C:/SelectedData");
    expect(spawnedEnv.PYTHONPATH).toBeUndefined();
    expect(spawnedEnv.PYTHONHOME).toBeUndefined();
    expect(spawnedEnv.PYTHONIOENCODING).toBe("utf-8");
    children[0].reply(0, null);
    await pending;
    await client.close();
  });

  it.each([
    ["C:/Python/pythonw.exe", "C:/Python/python.exe"],
    ["C:\\Python\\PYTHONW.EXE", "C:\\Python\\python.exe"],
  ])("uses the stdio-capable sibling of %s", async (pythonPath, expected) => {
    const { client, children, spawnImpl } = harness({ pythonPath });
    const pending = client.invoke({ action: "workspace" });
    expect(spawnImpl.mock.calls[0][0]).toBe(expected);
    expect(spawnImpl.mock.calls[0][2].windowsHide).toBe(true);
    children[0].reply(0, null);
    await pending;
    await client.close();
  });

  it("rejects oversized byte-counted requests before starting a worker", async () => {
    const { client, spawnImpl } = harness();
    await expect(client.invoke({ action: "preview", body: "模".repeat(700_000) })).resolves.toMatchObject({
      ok: false, error: { code: "LAUNCHER_IPC_HTTP_413" },
    });
    expect(spawnImpl).not.toHaveBeenCalled();
    await client.close();
  });

  it("retires the worker on an oversized unterminated response and fails all pending requests", async () => {
    const { client, children, spawnImpl } = harness();
    const first = client.invoke({ action: "workspace" });
    const saving = client.invoke({ action: "apply" });
    children[0].child.stdout.write(Buffer.alloc(4 * 1024 * 1024, 0x61));
    children[0].child.stdout.write(Buffer.alloc(4 * 1024 * 1024, 0x61));
    await expect(first).resolves.toMatchObject({ ok: false, error: { message: expect.stringContaining("too large") } });
    await expect(saving).resolves.toMatchObject({ ok: false, error: { message: expect.stringContaining("Reload") } });
    await client.close();
    expect(children[0].child.stdin.writableEnded).toBe(true);
    expect(spawnImpl).toHaveBeenCalledTimes(1);
  });

  it("limits in-flight requests, retains a timed-out mutation's slot, and accepts a late reply without replay", async () => {
    vi.useFakeTimers();
    const { client, children, spawnImpl } = harness();
    const attempts = Array.from({ length: 8 }, () => client.invoke({ action: "testLlm" }));
    const probes = attempts.slice(0, 4);
    for (const rejected of attempts.slice(4)) {
      await expect(rejected).resolves.toMatchObject({ ok: false, error: { code: "LAUNCHER_IPC_HTTP_429" } });
    }
    const saving = client.invoke({ action: "apply" });
    const local = ["workspace", "preview", "suggestProviderId"].map((action) => client.invoke({ action }));
    const expectBusy = async () => expect(client.invoke({ action: "workspace" })).resolves.toMatchObject({
      ok: false, error: { code: "LAUNCHER_IPC_HTTP_429" },
    });
    await expectBusy();
    await vi.advanceTimersByTimeAsync(15_000);
    await expect(saving).resolves.toMatchObject({ ok: false, error: { message: expect.stringContaining("Reload") } });
    await expectBusy();
    const worker = children[0];
    expect(worker.frames).toHaveLength(8);
    expect(worker.frames.slice(4).map((frame) => frame.payload)).toEqual([
      { action: "apply" }, { action: "workspace" }, { action: "preview" }, { action: "suggestProviderId" },
    ]);
    expect(spawnImpl).toHaveBeenCalledTimes(1);
    expect(worker.child.kill).not.toHaveBeenCalled();
    worker.reply(4, "late apply");
    const reread = client.invoke({ action: "workspace" });
    expect(worker.frames).toHaveLength(9);
    worker.reply(8, "saved settings");
    await expect(reread).resolves.toEqual({ ok: true, payload: "saved settings" });
    for (const [index, probe] of probes.entries()) {
      worker.reply(index, "probe result");
      await expect(probe).resolves.toEqual({ ok: true, payload: "probe result" });
    }
    for (const [index, request] of local.entries()) {
      worker.reply(index + 5, "late local result");
      await expect(request).resolves.toMatchObject({ ok: false, error: { code: "LAUNCHER_IPC_NETWORK_ERROR" } });
    }
    await client.close();
  });

  it("keeps timed-out probes in the probe budget but allows local reads and saves", async () => {
    vi.useFakeTimers();
    const { client, children, spawnImpl } = harness();
    const probes = Array.from({ length: 4 }, () => client.invoke({ action: "testDecisionModel" }));
    await vi.advanceTimersByTimeAsync(120_000);
    for (const probe of probes) {
      await expect(probe).resolves.toMatchObject({ ok: false, error: { code: "LAUNCHER_IPC_NETWORK_ERROR" } });
    }
    await expect(client.invoke({ action: "discoverProvider" })).resolves.toMatchObject({
      ok: false, error: { code: "LAUNCHER_IPC_HTTP_429" },
    });
    const workspace = client.invoke({ action: "workspace" });
    const apply = client.invoke({ action: "apply" });
    const worker = children[0];
    expect(worker.frames).toHaveLength(6);
    worker.reply(4, "workspace");
    worker.reply(5, "saved");
    await expect(workspace).resolves.toEqual({ ok: true, payload: "workspace" });
    await expect(apply).resolves.toEqual({ ok: true, payload: "saved" });
    worker.reply(0, "late probe");
    const nextProbe = client.invoke({ action: "checkModelCapabilities" });
    expect(worker.frames).toHaveLength(7);
    worker.reply(6, "capabilities");
    await expect(nextProbe).resolves.toEqual({ ok: true, payload: "capabilities" });
    expect(spawnImpl).toHaveBeenCalledTimes(1);
    await client.close();
  });

  it.each([
    { action: "apply", status: 500, message: expect.stringContaining("Reload model settings") },
    {
      action: "apply", status: 500,
      workerMessage: "Model settings save result is unknown. Reload model settings before retrying.",
      message: "Model settings save result is unknown. Reload model settings before retrying.",
    },
    { action: "apply", status: 422, message: "Worker rejected the operation." },
    { action: "workspace", status: 500, message: "Worker rejected the operation." },
  ])("reports an uncertain save only once for apply server errors ($action, $status)", async ({
    action, status, message, workerMessage = "Worker rejected the operation.",
  }) => {
    const { client, children } = harness();
    const pending = client.invoke({ action });
    const worker = children[0];
    const code = `LAUNCHER_IPC_HTTP_${status}`;
    worker.child.stdout.write(`${JSON.stringify({
      id: worker.frames[0].id, ok: false, error: { code, message: workerMessage },
    })}\n`);
    await expect(pending).resolves.toEqual({ ok: false, error: { code, message } });
    await client.close();
  });

  it.each(["discoverProvider", "testLlm", "testDecisionModel", "checkModelCapabilities"])(
    "uses the full probe deadline for %s", async (action) => {
      vi.useFakeTimers();
      const { client, children } = harness();
      const onResult = vi.fn();
      const pending = client.invoke({ action }).then(onResult);
      await vi.advanceTimersByTimeAsync(119_999);
      expect(onResult).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(1);
      await pending;
      expect(onResult).toHaveBeenCalledWith(expect.objectContaining({ ok: false }));
      expect(children[0].frames).toHaveLength(1);
      await client.close();
    },
  );

  it.each(["exit", "protocol error"])("starts a fresh generation after %s without replaying pending requests", async (cause) => {
    const { client, children, spawnImpl } = harness();
    const first = client.invoke({ action: "workspace" });
    const abandoned = children[0];
    if (cause === "exit") abandoned.exit();
    else abandoned.child.stdout.write('{"id":null,"ok":false}\n');
    await expect(first).resolves.toMatchObject({ ok: false, error: { code: "LAUNCHER_IPC_NETWORK_ERROR" } });
    expect(spawnImpl).toHaveBeenCalledTimes(1);
    const next = client.invoke({ action: "preview" });
    await vi.waitFor(() => expect(children).toHaveLength(2));
    expect(children[1].frames).toHaveLength(1);
    expect(children[1].frames[0].id).not.toBe(abandoned.frames[0].id);
    expect(children[1].frames[0].payload).toEqual({ action: "preview" });
    children[1].reply(0, null);
    await expect(next).resolves.toEqual({ ok: true, payload: null });
    await client.close();
  });

  it("delivers a reply buffered after process exit and before stdio closes", async () => {
    const { client, children, spawnImpl } = harness({ exitOnEof: false });
    const result = vi.fn();
    const pending = client.invoke({ action: "apply" }).then(result);
    const worker = children[0];
    worker.child.emit("exit", 0, null);
    await Promise.resolve();
    expect(result).not.toHaveBeenCalled();
    expect(spawnImpl).toHaveBeenCalledTimes(1);
    worker.reply(0, "saved");
    worker.child.stdout.end();
    worker.child.emit("close", 0, null);
    await pending;
    expect(result).toHaveBeenCalledExactlyOnceWith({ ok: true, payload: "saved" });
    await client.close();
    expect(worker.child.kill).not.toHaveBeenCalled();
  });

  it("keeps the exit code when stdout ends before exit and close", async () => {
    const { client, children } = harness({ exitOnEof: false });
    const result = vi.fn();
    const pending = client.invoke({ action: "workspace" }).then(result);
    const { child } = children[0];
    const ended = once(child.stdout, "end");
    child.stdout.end();
    await ended;
    expect(result).not.toHaveBeenCalled();
    child.emit("exit", 23, null);
    await Promise.resolve();
    expect(result).not.toHaveBeenCalled();
    child.emit("close", 23, null);
    await pending;
    expect(result).toHaveBeenCalledExactlyOnceWith({
      ok: false, error: { code: "LAUNCHER_IPC_NETWORK_ERROR", message: "Model settings worker exited (23)." },
    });
    await client.close();
  });

  it.each([false, true])("drains both saves before retiring a stalled probe (caller timed out: %s)", async (timedOut) => {
    vi.useFakeTimers();
    const { client, children } = harness({ exitOnEof: false });
    const first = client.invoke({ action: "apply" });
    const second = client.invoke({ action: "apply" });
    const probe = client.invoke({ action: "testLlm" });
    if (timedOut) {
      await vi.advanceTimersByTimeAsync(15_000);
      for (const saving of [first, second]) {
        await expect(saving).resolves.toMatchObject({
          ok: false, error: { message: expect.stringContaining("Reload") },
        });
      }
    }
    const worker = children[0];
    const closing = client.close();
    await vi.advanceTimersByTimeAsync(3_000);
    expect(worker.child.stdin.writableEnded).toBe(true);
    expect(worker.child.kill).not.toHaveBeenCalled();
    worker.reply(0, "first save");
    await vi.advanceTimersByTimeAsync(3_000);
    expect(worker.child.kill).not.toHaveBeenCalled();
    worker.reply(1, "second save");
    if (!timedOut) {
      await expect(first).resolves.toEqual({ ok: true, payload: "first save" });
      await expect(second).resolves.toEqual({ ok: true, payload: "second save" });
    }
    await vi.advanceTimersByTimeAsync(1_999);
    expect(worker.child.kill).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(worker.child.kill).toHaveBeenCalledExactlyOnceWith("SIGKILL");
    await closing;
    await expect(probe).resolves.toMatchObject({ ok: false, error: { code: "LAUNCHER_IPC_NETWORK_ERROR" } });
  });

  it("uses EOF and waits for true child close if a protocol fault leaves a save unconfirmed", async () => {
    vi.useFakeTimers();
    const { client, children } = harness({ exitOnEof: false });
    const pending = client.invoke({ action: "apply" });
    const worker = children[0];
    worker.child.stdout.write('{"id":null,"ok":false}\n');
    await expect(pending).resolves.toMatchObject({ ok: false, error: { message: expect.stringContaining("Reload") } });
    const onClosed = vi.fn();
    const closing = client.close().then(onClosed);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(worker.child.stdin.writableEnded).toBe(true);
    expect(worker.child.kill).not.toHaveBeenCalled();
    expect(onClosed).not.toHaveBeenCalled();
    worker.exit();
    await closing;
    expect(onClosed).toHaveBeenCalledTimes(1);
  });

  it("closes with EOF and bounds cleanup of its owned child when no saves are active", async () => {
    vi.useFakeTimers();
    const { client, children, spawnImpl } = harness({ exitOnEof: false, exitOnKill: false });
    const pending = client.invoke({ action: "testLlm" });
    const closing = client.close();
    expect(client.close()).toBe(closing);
    const worker = children[0];
    await vi.advanceTimersByTimeAsync(1_999);
    expect(worker.child.stdin.writableEnded).toBe(true);
    expect(worker.child.kill).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(worker.child.kill).toHaveBeenCalledExactlyOnceWith("SIGKILL");
    await vi.advanceTimersByTimeAsync(1_000);
    await closing;
    await expect(pending).resolves.toMatchObject({ ok: false, error: { code: "LAUNCHER_IPC_NETWORK_ERROR" } });
    expect(worker.child.unref).toHaveBeenCalledTimes(1);
    await expect(client.invoke({ action: "workspace" })).resolves.toMatchObject({
      ok: false, error: { code: "LAUNCHER_IPC_HOST_NOT_READY" },
    });
    expect(spawnImpl).toHaveBeenCalledTimes(1);
  });
});
