import { spawn, type ChildProcessByStdio } from "node:child_process";
import { join } from "node:path";
import type { Readable, Writable } from "node:stream";
import { TextDecoder } from "node:util";
import {
  LAUNCHER_IPC_HOST_NOT_READY,
  LAUNCHER_IPC_HTTP_ERROR_PREFIX,
  LAUNCHER_IPC_INVALID_PAYLOAD,
  LAUNCHER_IPC_NETWORK_ERROR,
  type LauncherIpcInvokeResult,
} from "../protocol/launcherIpcHost.js";
import { pythonBridgeEnv } from "./pythonBridgeEnv.js";

const MAX_REQUEST_BYTES = 2 * 1024 * 1024;
const MAX_RESPONSE_BYTES = 8 * 1024 * 1024;
const MAX_IN_FLIGHT = 8;
const MAX_PROBES_IN_FLIGHT = 4;
const CLOSE_GRACE_MS = 2_000;
const KILL_GRACE_MS = 1_000;
const PROBE_ACTIONS = new Set(["discoverProvider", "testLlm", "testDecisionModel", "checkModelCapabilities"]);
const SAVE_RESULT_UNKNOWN = "save result is unknown. Reload model settings before retrying.";
const UTF8 = new TextDecoder("utf-8", { fatal: true });

export type ModelSettingsWorkerSpawn = (
  command: string,
  args: string[],
  options: {
    cwd: string;
    env: NodeJS.ProcessEnv;
    shell: false;
    windowsHide: true;
    stdio: ["pipe", "pipe", "ignore"];
  },
) => Pick<ChildProcessByStdio<Writable, Readable, null>, "stdin" | "stdout" | "on" | "once" | "kill" | "unref">;

type PendingRequest = {
  caller: { resolve: (result: LauncherIpcInvokeResult) => void; timer: ReturnType<typeof setTimeout> } | null;
  appliesChanges: boolean;
  isProbe: boolean;
};

type Worker = {
  child: ReturnType<ModelSettingsWorkerSpawn>;
  closed: Promise<void>;
  exited: boolean;
  // A timed-out operation still occupies a worker slot until its reply arrives.
  requests: Map<string, PendingRequest>;
  checkAppliesDrained?: () => void;
  partial: Buffer | null;
  partialLength: number;
};

function failure(code: string, message: string): LauncherIpcInvokeResult {
  return { ok: false, error: { code, message } };
}

function transportFailure(message: string, appliesChanges = false): LauncherIpcInvokeResult {
  return failure(LAUNCHER_IPC_NETWORK_ERROR, appliesChanges
    ? `${message} The ${SAVE_RESULT_UNKNOWN}`
    : message);
}

function settleCaller(request: PendingRequest, result: LauncherIpcInvokeResult): void {
  const caller = request.caller;
  request.caller = null;
  if (caller) {
    clearTimeout(caller.timer);
    caller.resolve(result);
  }
}

function waitForClose(closed: Promise<void>, ms: number): Promise<boolean> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), ms);
    void closed.then(() => {
      clearTimeout(timer);
      resolve(true);
    });
  });
}

export class ModelSettingsWorkerClient {
  private worker: Worker | null = null;
  private retirement: Promise<void> | null = null;
  private nextId = 1;
  private closed = false;

  constructor(private readonly input: {
    workspaceRoot: string;
    pythonPath: string;
    operatorConfigPath: string;
    env?: NodeJS.ProcessEnv;
    spawnImpl?: ModelSettingsWorkerSpawn;
  }) {}

  async invoke(payload: unknown): Promise<LauncherIpcInvokeResult> {
    if (!this.closed && this.retirement) await this.retirement;
    if (this.closed) return failure(LAUNCHER_IPC_HOST_NOT_READY, "Model settings worker is closed.");
    const action = (payload as { action?: unknown } | null)?.action;
    if (typeof action !== "string") {
      return failure(LAUNCHER_IPC_INVALID_PAYLOAD, "Invalid model settings request.");
    }
    const isProbe = PROBE_ACTIONS.has(action);
    const requests = this.worker?.requests;
    if (requests && (requests.size >= MAX_IN_FLIGHT || (isProbe
      && [...requests.values()].filter((request) => request.isProbe).length >= MAX_PROBES_IN_FLIGHT))) {
      return failure(`${LAUNCHER_IPC_HTTP_ERROR_PREFIX}429`, "Model settings worker is busy. Try again shortly.");
    }
    const id = String(this.nextId++);
    let line: string;
    try {
      line = `${JSON.stringify({ id, payload })}\n`;
    } catch {
      return failure(LAUNCHER_IPC_INVALID_PAYLOAD, "Invalid model settings request.");
    }
    if (Buffer.byteLength(line, "utf8") > MAX_REQUEST_BYTES) {
      return failure(`${LAUNCHER_IPC_HTTP_ERROR_PREFIX}413`, "Model settings request is too large.");
    }

    let worker: Worker;
    try {
      worker = this.worker ?? this.startWorker();
    } catch {
      return transportFailure("Model settings worker could not start.");
    }
    const appliesChanges = action === "apply";
    const timeoutMs = isProbe ? 120_000 : 15_000;
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        settleCaller(request, transportFailure("Model settings request timed out.", appliesChanges));
      }, timeoutMs);
      const request = { caller: { resolve, timer }, appliesChanges, isProbe };
      worker.requests.set(id, request);
      try {
        worker.child.stdin.write(line, "utf8", (error) => {
          if (error) this.beginRetirement(worker);
        });
      } catch {
        this.beginRetirement(worker);
      }
    });
  }

  close(): Promise<void> {
    this.closed = true;
    if (this.worker) this.beginRetirement(this.worker);
    return this.retirement ?? Promise.resolve();
  }

  private startWorker(): Worker {
    const { workspaceRoot, pythonPath, operatorConfigPath, env, spawnImpl = spawn } = this.input;
    // pythonw has no standard streams. The direct hidden spawn suppresses the console.
    const stdioPythonPath = pythonPath.replace(/(^|[\\/])pythonw\.exe$/i, "$1python.exe");
    const child = spawnImpl(stdioPythonPath, [
      "-u", join(workspaceRoot, "scripts", "launcher_model_settings_worker.py"),
      "--workspace", workspaceRoot, "--config", operatorConfigPath,
    ], {
      cwd: workspaceRoot,
      env: pythonBridgeEnv(env),
      shell: false,
      windowsHide: true,
      stdio: ["pipe", "pipe", "ignore"],
    });
    const closed = new Promise<void>((resolve) => {
      child.once("close", () => resolve());
    });
    const worker: Worker = { child, closed, exited: false, requests: new Map(), partial: null, partialLength: 0 };
    this.worker = worker;
    child.once("close", (code) => this.stopWorker(worker, code === null
      ? "Model settings worker exited."
      : `Model settings worker exited (${code}).`));
    child.once("exit", () => {
      worker.exited = true;
      this.beginRetirement(worker);
    });
    child.on("error", () => this.stopWorker(worker, "Model settings worker failed."));
    // A dead input pipe or an exit event can precede replies buffered on stdout.
    child.stdin.on("error", () => this.beginRetirement(worker));
    child.stdout.on("error", () => this.stopWorker(worker, "Model settings worker output closed."));
    // Wait for the child's close event to classify missing replies with its exit code.
    child.stdout.once("end", () => this.beginRetirement(worker));
    child.stdout.on("data", (chunk: Buffer) => this.receive(worker, chunk));
    return worker;
  }

  private receive(worker: Worker, chunk: Buffer): void {
    let offset = 0;
    while (this.worker === worker && offset < chunk.length) {
      const newline = chunk.indexOf(0x0a, offset);
      const part = chunk.subarray(offset, newline < 0 ? chunk.length : newline);
      if (worker.partialLength + part.length + 1 > MAX_RESPONSE_BYTES) {
        this.stopWorker(worker, "Model settings worker response is too large.");
        return;
      }
      let line = part;
      if (newline < 0 || worker.partial) {
        const needed = worker.partialLength + part.length;
        if (!worker.partial || worker.partial.length < needed) {
          const growth = (worker.partial?.length ?? 2_048) * 2;
          const buffer = Buffer.allocUnsafe(Math.min(MAX_RESPONSE_BYTES, Math.max(needed, growth)));
          worker.partial?.copy(buffer, 0, 0, worker.partialLength);
          worker.partial = buffer;
        }
        part.copy(worker.partial, worker.partialLength);
        worker.partialLength = needed;
        if (newline < 0) return;
        line = worker.partial.subarray(0, worker.partialLength);
        worker.partial = null;
        worker.partialLength = 0;
      }
      if (!this.acceptResponse(worker, line)) {
        this.stopWorker(worker, "Model settings worker returned an invalid response.");
        return;
      }
      offset = newline + 1;
    }
  }

  private acceptResponse(worker: Worker, line: Buffer): boolean {
    let response: { id?: unknown; ok?: unknown; payload?: unknown; error?: { code?: unknown; message?: unknown } };
    try {
      response = JSON.parse(UTF8.decode(line));
    } catch {
      return false;
    }
    const id = response?.id;
    if (typeof id !== "string") return false;
    const pending = worker.requests.get(id);
    if (!pending) return false;
    let result: LauncherIpcInvokeResult;
    if (response.ok === true && Object.hasOwn(response, "payload")) {
      result = { ok: true, payload: response.payload };
    } else if (response.ok === false && typeof response.error?.code === "string"
      && /^LAUNCHER_IPC_HTTP_[45]\d{2}$/.test(response.error.code) && typeof response.error.message === "string") {
      const { code, message } = response.error;
      const saveUnconfirmed = pending.appliesChanges && code.startsWith(`${LAUNCHER_IPC_HTTP_ERROR_PREFIX}5`)
        && !message.includes(SAVE_RESULT_UNKNOWN);
      result = failure(code, saveUnconfirmed ? `${message} The ${SAVE_RESULT_UNKNOWN}` : message);
    } else {
      return false;
    }
    worker.requests.delete(id);
    settleCaller(pending, result);
    if (pending.appliesChanges) worker.checkAppliesDrained?.();
    return true;
  }

  private stopWorker(worker: Worker, message: string): void {
    if (this.worker !== worker) return;
    this.beginRetirement(worker);
    this.worker = null;
    worker.partial = null;
    for (const pending of worker.requests.values()) {
      settleCaller(pending, transportFailure(message, pending.appliesChanges));
    }
  }

  private beginRetirement(worker: Worker): void {
    if (this.worker !== worker || this.retirement) return;
    const appliesDrained = new Promise<void>((resolve) => {
      worker.checkAppliesDrained = () => {
        for (const request of worker.requests.values()) {
          if (request.appliesChanges) return;
        }
        resolve();
      };
      worker.checkAppliesDrained();
    });
    this.retirement = Promise.resolve().then(async () => {
      const { child, closed } = worker;
      child.stdin.end();
      // EOF lets the worker drain accepted saves. A caller timeout or a broken
      // protocol does not make it safe to interrupt an unconfirmed save.
      await Promise.race([appliesDrained, closed]);
      if (await waitForClose(closed, CLOSE_GRACE_MS)) return;
      if (!worker.exited) {
        try {
          child.kill("SIGKILL");
        } catch {
          // Drop only this worker's pipes if its owned process cannot be signalled.
        }
      }
      if (await waitForClose(closed, KILL_GRACE_MS)) return;
      child.stdin.destroy();
      child.stdout.destroy();
      child.unref();
    }).finally(() => {
      this.stopWorker(worker, "Model settings worker closed.");
      worker.requests.clear();
      worker.checkAppliesDrained = undefined;
      this.retirement = null;
    });
  }
}
