import { closeSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { buildCommandLine } from "../src/process/win32/commandLine.js";
import { buildEnvBlock } from "../src/process/win32/envBlock.js";
import { resolveDistPinTarget } from "../src/process/win32/distPin.js";
import {
  JOB_OBJECT_LIMIT_BREAKAWAY_OK,
  JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
  __setKoffiForTests,
  getKernel32
} from "../src/process/win32/kernel32.js";
import { moveLogFile, WorkbenchLogSink } from "../src/process/win32/logSink.js";
import { validateSpawnInput } from "../src/process/win32/spawnInput.js";
import { win32ErrorCodeFromNodeError } from "../src/process/win32/win32Errors.js";

describe("workbench job win32 command line", () => {
  it("keeps the verified job limit flag values", () => {
    // Windows metadata: BREAKAWAY_OK=0x800 (SILENT_BREAKAWAY_OK is 0x1000,
    // DIE_ON_UNHANDLED_EXCEPTION is 0x400 — do not conflate them).
    expect(JOB_OBJECT_LIMIT_BREAKAWAY_OK).toBe(0x800);
    expect(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE).toBe(0x2000);
  });

  it("declares each kernel32 binding exactly once and reuses it", () => {
    // Mirror of the x64 layout table getKernel32 asserts after registration.
    const sizes: Record<string, number> = {
      WORKBENCH_STARTUPINFOEXW: 112,
      WORKBENCH_PROCESS_INFORMATION: 24,
      WORKBENCH_SECURITY_ATTRIBUTES: 24,
      WORKBENCH_EXTENDED_LIMIT_INFORMATION: 144,
      WORKBENCH_BASIC_ACCOUNTING_INFORMATION: 48
    };
    const declared = new Map<string, number>();
    const fakeKoffi = {
      struct: (name: string) => { declared.set(name, sizes[name] ?? 1); },
      sizeof: (name: string) => {
        const size = declared.get(name) ?? sizes[name];
        if (size === undefined) throw new Error(`Unknown or invalid type name '${name}'`);
        return size;
      },
      load: () => ({
        func: (_convention: string, name: string) => {
          declared.set(`func:${name}`, (declared.get(`func:${name}`) ?? 0) + 1);
          return () => 1;
        }
      })
    };
    __setKoffiForTests(fakeKoffi as never);
    try {
      const kernel32 = getKernel32();
      // One declaration per function during initialization.
      expect(declared.get("func:PeekNamedPipe")).toBe(1);
      expect(declared.get("func:ReadFile")).toBe(1);
      expect(declared.get("func:GetLastError")).toBe(1);
      for (let round = 0; round < 5; round += 1) {
        expect(kernel32.PeekNamedPipe(1n, null, 0, null, Buffer.alloc(8), null)).toBe(true);
        expect(kernel32.ReadFile(1n, Buffer.alloc(4), 4, Buffer.alloc(8), null)).toBe(true);
        expect(kernel32.GetLastError()).toBe(1);
      }
      // The hot pump path must never re-declare a binding: each name maps to
      // one kernel32.func call for the whole process.
      expect(declared.get("func:PeekNamedPipe")).toBe(1);
      expect(declared.get("func:ReadFile")).toBe(1);
      expect(declared.get("func:GetLastError")).toBe(1);
    } finally {
      __setKoffiForTests(null);
    }
  });

  it("quotes spaces, tabs, vertical tabs, quotes, and empty arguments", () => {
    expect(buildCommandLine("x.exe", [])).toBe("x.exe");
    expect(buildCommandLine("x.exe", ["plain"])).toBe("x.exe plain");
    expect(buildCommandLine("x.exe", [""])).toBe('x.exe ""');
    expect(buildCommandLine("x.exe", ["", "b"])).toBe('x.exe "" b');
    expect(buildCommandLine("x.exe", ["a b"])).toBe("x.exe \"a b\"");
    expect(buildCommandLine("x.exe", ["a\tb"])).toBe("x.exe \"a\tb\"");
    expect(buildCommandLine("x.exe", ["a\vb"])).toBe("x.exe \"a\vb\"");
    expect(buildCommandLine("x.exe", ['a"b'])).toBe("x.exe \"a\\\"b\"");
    expect(buildCommandLine("x.exe", ["中文 值"])).toBe("x.exe \"中文 值\"");
  });

  it("doubles trailing backslashes only inside quoted arguments like the addon", () => {
    // A lone trailing backslash has no quoting trigger, so it stays raw.
    const backslash = String.fromCharCode(92);
    expect(buildCommandLine("x.exe", ["a" + backslash])).toBe("x.exe a" + backslash);
    expect(buildCommandLine("x.exe", ["a b" + backslash])).toBe("x.exe " + '"' + "a b" + backslash.repeat(2) + '"');
    expect(buildCommandLine("x.exe", [backslash + '"x'])).toBe("x.exe " + '"' + backslash.repeat(3) + '"x"');
    expect(buildCommandLine("x.exe", ["a b" + backslash.repeat(4)])).toBe("x.exe " + '"' + "a b" + backslash.repeat(8) + '"');
    expect(buildCommandLine("x.exe", [backslash.repeat(2) + "x"])).toBe("x.exe " + backslash.repeat(2) + "x");
  });

  it("rejects non-array arguments and non-string elements", () => {
    expect(() => buildCommandLine("x.exe", "a")).toThrow("arguments must be an array");
    expect(() => buildCommandLine("x.exe", null)).toThrow("arguments must be an array");
    expect(() => buildCommandLine("x.exe", [1])).toThrow("argument is not a string");
  });
});

describe("workbench job win32 environment block", () => {
  it("builds a double-NUL-terminated UTF-16 block in key order", () => {
    expect(buildEnvBlock({ A: "1" }).toString("utf16le")).toBe("A=1\0\0");
    expect(buildEnvBlock({ B: "1", A: "2" }).toString("utf16le")).toBe("B=1\0A=2\0\0");
    expect(buildEnvBlock({}).toString("utf16le")).toBe("\0\0");
    expect(buildEnvBlock({ X: "a=b" }).toString("utf16le")).toBe("X=a=b\0\0");
    expect(buildEnvBlock({ 路: "值" }).toString("utf16le")).toBe("路=值\0\0");
  });

  it("skips undefined, null, and non-string values like the addon", () => {
    expect(buildEnvBlock({ A: undefined, B: null, C: 5, D: true, E: { v: 1 }, F: "x" } as never).toString("utf16le"))
      .toBe("F=x\0\0");
  });

  it("matches the addon's conversion failures and primitive passthrough", () => {
    expect(() => buildEnvBlock(null)).toThrow(TypeError);
    expect(() => buildEnvBlock(null)).toThrow("Cannot convert undefined or null to object");
    expect(() => buildEnvBlock(undefined)).toThrow("Cannot convert undefined or null to object");
    // A primitive env behaves like its own property names, as in the addon.
    expect(buildEnvBlock("A=1").toString("utf16le")).toBe(buildEnvBlock({ 0: "A", 1: "=", 2: "1" }).toString("utf16le"));
    expect(buildEnvBlock(42).toString("utf16le")).toBe("\0\0");
  });
});

describe("workbench job win32 spawn validation", () => {
  const valid = {
    executable: "python.exe",
    cwd: "C:/repo",
    stdoutPath: "C:/repo/out.log",
    stderrPath: "C:/repo/err.log",
    arguments: [],
    env: {}
  };

  it("requires string fields in the addon's order", () => {
    expect(() => validateSpawnInput(undefined)).toThrow(TypeError);
    expect(() => validateSpawnInput(undefined)).toThrow("Cannot convert undefined or null to object");
    expect(() => validateSpawnInput(null)).toThrow("Cannot convert undefined or null to object");
    expect(() => validateSpawnInput(42)).toThrow("spawn field is not a string");
    expect(() => validateSpawnInput({})).toThrow("spawn field is not a string");
    expect(() => validateSpawnInput({ ...valid, executable: 5 })).toThrow("spawn field is not a string");
    expect(() => validateSpawnInput({ ...valid, stderrPath: null })).toThrow("spawn field is not a string");
    const throwing = { ...valid };
    Object.defineProperty(throwing, "cwd", { get() { throw new Error("boom"); } });
    expect(() => validateSpawnInput(throwing)).toThrow("missing spawn field");
  });

  it("reports an incomplete input when the arguments or env lookup throws", () => {
    const throwing = { ...valid };
    Object.defineProperty(throwing, "arguments", { get() { throw new Error("boom"); } });
    expect(() => validateSpawnInput(throwing)).toThrow("spawn input is incomplete");
  });

  it("validates maxLogBytes between 32 KiB and 1 GiB with the addon default", () => {
    expect(validateSpawnInput(valid).maxLogBytes).toBe(64 * 1024 * 1024);
    expect(validateSpawnInput({ ...valid, maxLogBytes: 32768 }).maxLogBytes).toBe(32768);
    expect(validateSpawnInput({ ...valid, maxLogBytes: 1024 * 1024 * 1024 }).maxLogBytes).toBe(1024 * 1024 * 1024);
    expect(validateSpawnInput({ ...valid, maxLogBytes: 32768.9 }).maxLogBytes).toBe(32768);
    const message = "maxLogBytes must be a number between 32 KiB and 1 GiB";
    for (const bad of [32767, NaN, 1024 * 1024 * 1024 + 1, "5", null]) {
      expect(() => validateSpawnInput({ ...valid, maxLogBytes: bad })).toThrow(TypeError);
      expect(() => validateSpawnInput({ ...valid, maxLogBytes: bad })).toThrow(message);
    }
  });

  it("checks containDescendants after maxLogBytes and requires a boolean", () => {
    expect(validateSpawnInput(valid).containDescendants).toBe(false);
    expect(validateSpawnInput({ ...valid, containDescendants: true }).containDescendants).toBe(true);
    expect(() => validateSpawnInput({ ...valid, containDescendants: "yes" }))
      .toThrow("containDescendants must be a boolean");
    const both = { ...valid, containDescendants: "yes", maxLogBytes: 1 };
    expect(() => validateSpawnInput(both)).toThrow("maxLogBytes");
    const throwing = { ...valid };
    Object.defineProperty(throwing, "containDescendants", { get() { throw new Error("boom"); } });
    expect(() => validateSpawnInput(throwing)).toThrow("containDescendants must be a boolean");
  });
});

describe("workbench job win32 log sink", () => {
  const chunkBytes = 128;

  function makeChunk(index: number): Buffer {
    return Buffer.alloc(chunkBytes, (index % 251) + 1);
  }

  it("maps Node errno values onto the addon's Win32 numbers", () => {
    expect(win32ErrorCodeFromNodeError({ code: "ENOENT" })).toBe(2);
    expect(win32ErrorCodeFromNodeError({ code: "EACCES" })).toBe(5);
    expect(win32ErrorCodeFromNodeError({ code: "EBUSY" })).toBe(32);
    expect(win32ErrorCodeFromNodeError({ code: "EPERM" })).toBe(33);
    expect(win32ErrorCodeFromNodeError({ code: "WHATEVER" })).toBe(31);
    expect(win32ErrorCodeFromNodeError(new Error("x"))).toBe(31);
  });

  it("trims an oversized log to its newest bytes before appending", () => {
    const directory = mkdtempSync(join(tmpdir(), "wjob-sink-trim-"));
    try {
      const path = join(directory, "stdout.log");
      const maxBytes = 1024;
      writeFileSync(path, Buffer.concat([Buffer.alloc(2048, 0x41), Buffer.alloc(maxBytes, 0x42)]));
      const sink = new WorkbenchLogSink(path, maxBytes);
      sink.prepare();
      expect(sink.sinkDisabled).toBe(false);
      // A full file rotates on the next write, exactly like the addon.
      sink.write(Buffer.from("next"));
      expect(readFileSync(`${path}.1`)).toEqual(Buffer.alloc(maxBytes, 0x42));
      expect(readFileSync(path)).toEqual(Buffer.from("next"));
      sink.finish();
    } finally {
      rmSync(directory, { recursive: true, force: true });
    }
  });

  it("rotates with backups and keeps the newest bytes byte-exactly", () => {
    const directory = mkdtempSync(join(tmpdir(), "wjob-sink-rotate-"));
    try {
      const path = join(directory, "stdout.log");
      const maxBytes = 4096;
      const total = 20000;
      const sink = new WorkbenchLogSink(path, maxBytes);
      sink.prepare();
      const written: Buffer[] = [];
      for (let offset = 0; offset < total; offset += chunkBytes) {
        const chunk = makeChunk(offset / chunkBytes);
        written.push(chunk);
        expect(sink.write(chunk).kind).toBe("written");
      }
      sink.finish();
      expect(sink.errorCode).toBe(0);
      expect(sink.rotations).toBeGreaterThan(0);
      expect(sink.droppedBytes).toBe(0);
      const retained = ["", ".1", ".2", ".3"].map((suffix) => `${path}${suffix}`);
      for (const file of retained) {
        expect(existsSync(file)).toBe(true);
        expect(readFileSync(file).length).toBeLessThanOrEqual(maxBytes);
      }
      const concatenated = Buffer.concat([...retained].reverse().map((file) => readFileSync(file)));
      const full = Buffer.concat(written);
      expect(concatenated).toEqual(full.subarray(full.length - concatenated.length));
    } finally {
      rmSync(directory, { recursive: true, force: true });
    }
  });

  it("fills remaining capacity before rotating and counts one rotation", () => {
    const directory = mkdtempSync(join(tmpdir(), "wjob-sink-split-"));
    try {
      const path = join(directory, "stdout.log");
      const maxBytes = 4096;
      writeFileSync(path, Buffer.alloc(3000, 0x41));
      const sink = new WorkbenchLogSink(path, maxBytes);
      sink.prepare();
      const outcome = sink.write(Buffer.alloc(maxBytes, 0x42));
      expect(outcome.kind).toBe("written");
      sink.finish();
      expect(sink.rotations).toBe(1);
      expect(readFileSync(`${path}.1`)).toEqual(
        Buffer.concat([Buffer.alloc(3000, 0x41), Buffer.alloc(maxBytes - 3000, 0x42)])
      );
      expect(readFileSync(path)).toEqual(Buffer.alloc(maxBytes - (maxBytes - 3000), 0x42));
    } finally {
      rmSync(directory, { recursive: true, force: true });
    }
  });

  it("retries a conflicted rotation on later resumes, then succeeds", () => {
    const directory = mkdtempSync(join(tmpdir(), "wjob-sink-retry-"));
    try {
      const path = join(directory, "stdout.log");
      const maxBytes = 1024;
      let conflicts = 1;
      const sink = new WorkbenchLogSink(path, maxBytes, {
        moveFile: (source, destination) => {
          if (conflicts > 0) {
            conflicts -= 1;
            return { ok: false, retry: true, errorCode: 32 };
          }
          return moveLogFile(source, destination);
        }
      });
      sink.prepare();
      sink.write(Buffer.alloc(512, 0x41));
      const chunk = Buffer.alloc(maxBytes, 0x42);
      expect(sink.write(chunk).kind).toBe("rotationRetry");
      expect(sink.retryPending).toBe(true);
      expect(sink.retryAfter).toBeGreaterThan(0);
      expect(sink.rotations).toBe(0);
      expect(sink.resume().kind).toBe("written");
      expect(sink.rotations).toBe(1);
      expect(sink.retryPending).toBe(false);
      expect(sink.retryAfter).toBe(0);
      expect(sink.droppedBytes).toBe(0);
      sink.finish();
    } finally {
      rmSync(directory, { recursive: true, force: true });
    }
  });

  it("takes the addon failure path after three conflicting rotation attempts", () => {
    const directory = mkdtempSync(join(tmpdir(), "wjob-sink-fail-"));
    try {
      const path = join(directory, "stdout.log");
      const maxBytes = 1024;
      const sink = new WorkbenchLogSink(path, maxBytes, {
        moveFile: () => ({ ok: false, retry: true, errorCode: 32 })
      });
      sink.prepare();
      sink.write(Buffer.alloc(512, 0x41));
      const chunk = Buffer.alloc(maxBytes, 0x42);
      // The chunk fills the file halfway, then the mid-chunk rotation fails.
      expect(sink.write(chunk).kind).toBe("rotationRetry");
      expect(sink.resume().kind).toBe("rotationRetry");
      const failed = sink.resume();
      expect(failed).toEqual({ kind: "dropped", bytes: 512 });
      expect(sink.sinkDisabled).toBe(true);
      expect(sink.errorCode).toBe(32);
      expect(sink.rotations).toBe(0);
      expect(sink.droppedBytes).toBe(512);
      expect(sink.write(Buffer.alloc(16, 0x43)).kind).toBe("dropped");
      expect(sink.droppedBytes).toBe(512 + 16);
      sink.finish();
    } finally {
      rmSync(directory, { recursive: true, force: true });
    }
  });

  it("disables the sink with the first write error and drops the remainder", () => {
    const directory = mkdtempSync(join(tmpdir(), "wjob-sink-writefail-"));
    try {
      const path = join(directory, "stdout.log");
      const sink = new WorkbenchLogSink(path, 1024 * 1024);
      sink.prepare();
      // Simulate a failed log file handle the way a lost WriteFile did in C.
      closeSync((sink as unknown as { fd: number }).fd);
      (sink as unknown as { fd: number | null }).fd = -1;
      const chunk = Buffer.alloc(2048, 0x44);
      const outcome = sink.write(chunk);
      expect(outcome.kind).toBe("dropped");
      expect(sink.sinkDisabled).toBe(true);
      expect(sink.errorCode).toBeGreaterThan(0);
      expect(sink.droppedBytes).toBe(chunk.length);
      sink.finish();
    } finally {
      rmSync(directory, { recursive: true, force: true });
    }
  });

  it("records prepare failures on the channel without throwing and drops output", () => {
    const directory = mkdtempSync(join(tmpdir(), "wjob-sink-prep-"));
    try {
      const path = join(directory, "missing-dir", "stdout.log");
      const sink = new WorkbenchLogSink(path, 1024 * 1024);
      sink.prepare();
      expect(sink.sinkDisabled).toBe(true);
      expect(sink.errorCode).toBeGreaterThan(0);
      const chunk = Buffer.alloc(64, 0x45);
      expect(sink.write(chunk).kind).toBe("dropped");
      expect(sink.droppedBytes).toBe(chunk.length);
      sink.finish();
    } finally {
      rmSync(directory, { recursive: true, force: true });
    }
  });
});

describe("workbench job win32 dist pin decision", () => {
  it("pins only a real dist directory holding main.js", () => {
    const root = mkdtempSync(join(tmpdir(), "wjob-pin-decide-"));
    try {
      const modulePath = join(root, "dist", "process", "win32", "workbenchJobNative.js");
      mkdirSync(join(root, "dist", "process", "win32"), { recursive: true });
      writeFileSync(modulePath, "export {};\n", "utf8");
      expect(resolveDistPinTarget(modulePath)).toBeNull();
      writeFileSync(join(root, "dist", "main.js"), "// main\n", "utf8");
      expect(resolveDistPinTarget(modulePath)).toBe(join(root, "dist", "main.js"));
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("never pins src trees, asar trees, or missing main.js", () => {
    const root = mkdtempSync(join(tmpdir(), "wjob-pin-skip-"));
    try {
      const distModule = join(root, "dist", "process", "win32", "workbenchJobNative.js");
      mkdirSync(join(root, "dist", "process", "win32"), { recursive: true });
      writeFileSync(distModule, "export {};\n", "utf8");
      writeFileSync(join(root, "dist", "main.js"), "// main\n", "utf8");
      const srcModule = join(root, "src", "process", "win32", "workbenchJobNative.ts");
      expect(resolveDistPinTarget(srcModule)).toBeNull();
      const asarModule = join(root, "app.asar", "dist", "process", "win32", "workbenchJobNative.js");
      expect(resolveDistPinTarget(asarModule)).toBeNull();
      const unpackedModule = join(root, "app.asar.unpacked", "dist", "process", "win32", "workbenchJobNative.js");
      expect(resolveDistPinTarget(unpackedModule)).toBeNull();
      const noMain = join(root, "other.dist", "process", "win32", "k.js");
      expect(resolveDistPinTarget(noMain)).toBeNull();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});
