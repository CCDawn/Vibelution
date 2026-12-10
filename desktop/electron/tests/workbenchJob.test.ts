import { existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { buildSync } from "esbuild";
import { afterEach, describe, expect, it, vi } from "vitest";
import { beginNaturalWorkbenchShutdown } from "../src/process/workbenchBackend.js";

import {
  __setWorkbenchJobNativeForTests,
  captureTrackedWorkbenchJobNaturalRetirement,
  captureTrackedWorkbenchJobRetirement,
  closeTrackedWorkbenchJob,
  hasTrackedWorkbenchJob,
  spawnTrackedWorkbenchProcess,
  terminateTrackedWorkbenchJob,
  type WorkbenchJobDrainStatus,
  type WorkbenchJobHandle,
  type WorkbenchJobNative
} from "../src/process/workbenchJob.js";

const completeDrainStatus = () => ({ complete: true, channels: [] });

describe("workbench job registry", () => {
  afterEach(() => {
    __setWorkbenchJobNativeForTests(undefined);
    vi.useRealTimers();
  });

  it("holds a captured natural Job without force when root, children or output remain", async () => {
    vi.useFakeTimers();
    let active = 1, exited = false, drained = false;
    const terminate = vi.fn(() => true), close = vi.fn();
    __setWorkbenchJobNativeForTests({ spawn: () => ({ pid: 987654321, job: {} }), terminate,
      activeCount: () => active, exitCode: () => exited ? 0 : null,
      drainStatus: () => ({ complete: drained, channels: [] }), close });
    const input = { executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err" };
    spawnTrackedWorkbenchProcess("C:/natural-protected", input);
    const captured = captureTrackedWorkbenchJobNaturalRetirement("C:/natural-protected", 987654321)!;
    await vi.advanceTimersByTimeAsync(2_000);
    expect(await captured()).toBe(false);
    expect(await terminateTrackedWorkbenchJob("C:/natural-protected")).toBe(false);
    expect(() => spawnTrackedWorkbenchProcess("C:/natural-protected", input)).toThrow("natural retirement");
    expect(terminate).not.toHaveBeenCalled();
    active = 0;
    expect(await captured()).toBe(false);
    exited = true;
    expect(await captured()).toBe(false);
    drained = true;
    await vi.advanceTimersByTimeAsync(2_000);
    expect(close).not.toHaveBeenCalled();
    expect(() => spawnTrackedWorkbenchProcess("C:/natural-protected", input)).toThrow("natural retirement");
    expect(await captured()).toBe(true);
    expect(close).toHaveBeenCalledOnce();
    expect(terminate).not.toHaveBeenCalled();
    captured.release();
  });

  it("retains the captured Job until the root exit is signaled after empty accounting and completed drains", async () => {
    vi.useFakeTimers();
    let exitCode: number | null = null;
    const close = vi.fn();
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: process.pid, job: {} }), terminate: () => true,
      activeCount: () => 0, drainStatus: completeDrainStatus, exitCode: () => exitCode, close
    });
    spawnTrackedWorkbenchProcess("C:/root-exit-retirement", {
      executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err"
    });
    const retire = captureTrackedWorkbenchJobRetirement("C:/root-exit-retirement", process.pid)!;
    const attempt = retire();
    await vi.advanceTimersByTimeAsync(8_000);
    await expect(attempt).resolves.toBe(false);
    expect(close).not.toHaveBeenCalled();
    expect(hasTrackedWorkbenchJob("C:/root-exit-retirement")).toBe(true);
    expect(retire.isCurrent()).toBe(true);
    exitCode = 1;
    await expect(retire()).resolves.toBe(true);
    expect(close).toHaveBeenCalledOnce();
    expect(hasTrackedWorkbenchJob("C:/root-exit-retirement")).toBe(false);
  });

  it("does not let the reaper release an unsignaled root with empty accounting and completed drains", async () => {
    vi.useFakeTimers();
    let exitCode: number | null = null;
    const close = vi.fn();
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: process.pid, job: {} }), terminate: () => true,
      activeCount: () => 0, drainStatus: completeDrainStatus, exitCode: () => exitCode, close
    });
    spawnTrackedWorkbenchProcess("C:/root-exit-reaper", {
      executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err"
    });
    await vi.advanceTimersByTimeAsync(2_000);
    expect(close).not.toHaveBeenCalled();
    expect(hasTrackedWorkbenchJob("C:/root-exit-reaper")).toBe(true);
    exitCode = 1;
    await vi.advanceTimersByTimeAsync(1_000);
    expect(close).toHaveBeenCalledOnce();
    expect(hasTrackedWorkbenchJob("C:/root-exit-reaper")).toBe(false);
  });

  it("waits for root exit when gracefully closing a Job whose drains already completed", async () => {
    vi.useFakeTimers();
    let exitCode: number | null = null;
    const close = vi.fn();
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: process.pid, job: {} }), terminate: () => true,
      activeCount: () => 0, drainStatus: completeDrainStatus, exitCode: () => exitCode, close
    });
    spawnTrackedWorkbenchProcess("C:/root-exit-graceful", {
      executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err"
    });
    const closing = closeTrackedWorkbenchJob("C:/root-exit-graceful");
    await vi.advanceTimersByTimeAsync(100);
    expect(close).not.toHaveBeenCalled();
    expect(hasTrackedWorkbenchJob("C:/root-exit-graceful")).toBe(true);
    exitCode = 1;
    await vi.advanceTimersByTimeAsync(20);
    await expect(closing).resolves.toBe(true);
    expect(close).toHaveBeenCalledOnce();
  });

  it("blocks replacement until the previous root is signaled even when accounting and drains are empty", () => {
    vi.useFakeTimers();
    let exitCode: number | null = null;
    const spawn = vi.fn(() => ({ pid: process.pid, job: {} }));
    const close = vi.fn();
    __setWorkbenchJobNativeForTests({
      spawn, terminate: () => true, activeCount: () => 0,
      drainStatus: completeDrainStatus, exitCode: () => exitCode, close
    });
    const input = { executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err" };
    spawnTrackedWorkbenchProcess("C:/root-exit-replacement", input);
    expect(() => spawnTrackedWorkbenchProcess("C:/root-exit-replacement", input)).toThrow("still terminating or draining");
    expect(spawn).toHaveBeenCalledOnce();
    expect(close).not.toHaveBeenCalled();
    exitCode = 1;
    spawnTrackedWorkbenchProcess("C:/root-exit-replacement", input);
    expect(spawn).toHaveBeenCalledTimes(2);
    expect(close).toHaveBeenCalledOnce();
  });

  it("confirms completed retirement on the next 20 ms poll while preserving incomplete drains", async () => {
    vi.useFakeTimers();
    let drained = false;
    const close = vi.fn();
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: process.pid, job: {} }), terminate: () => true,
      activeCount: () => 0, drainStatus: () => ({ complete: drained, channels: [] }), close
    });
    spawnTrackedWorkbenchProcess("C:/fast-retirement", {
      executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err"
    });
    const retirement = terminateTrackedWorkbenchJob("C:/fast-retirement", process.pid);
    await vi.advanceTimersByTimeAsync(20);
    expect(close).not.toHaveBeenCalled();
    drained = true;
    await vi.advanceTimersByTimeAsync(19);
    expect(close).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await expect(retirement).resolves.toBe(true);
    expect(close).toHaveBeenCalledOnce();
  });

  it("releases an idle job after natural exit without another lifecycle command", async () => {
    vi.useFakeTimers();
    let active = 1;
    const close = vi.fn();
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: process.pid, job: {} }), terminate: () => true,
      activeCount: () => active, drainStatus: completeDrainStatus, close
    });
    spawnTrackedWorkbenchProcess("C:/natural-exit", {
      executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err"
    });
    active = 0;
    await vi.advanceTimersByTimeAsync(1_000);
    expect(close).toHaveBeenCalledOnce();
    expect(hasTrackedWorkbenchJob("C:/natural-exit")).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("waits for the remaining log drains after a graceful process exit", async () => {
    vi.useFakeTimers();
    let drained = false;
    const close = vi.fn();
    const terminate = vi.fn(() => true);
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: process.pid, job: {} }), terminate,
      activeCount: () => 0, drainStatus: () => ({ complete: drained, channels: [] }), close
    });
    spawnTrackedWorkbenchProcess("C:/graceful-drain", {
      executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err"
    });
    const closing = closeTrackedWorkbenchJob("C:/graceful-drain");
    await vi.advanceTimersByTimeAsync(200);
    expect(close).not.toHaveBeenCalled();
    expect(hasTrackedWorkbenchJob("C:/graceful-drain")).toBe(true);
    drained = true;
    await vi.advanceTimersByTimeAsync(100);
    await expect(closing).resolves.toBe(true);
    expect(close).toHaveBeenCalledOnce();
    expect(terminate).not.toHaveBeenCalled();
    expect(hasTrackedWorkbenchJob("C:/graceful-drain")).toBe(false);
  });

  it("accepts the same job already released by the reaper during graceful close", async () => {
    vi.useFakeTimers();
    let drained = false;
    let closed = false;
    const close = vi.fn(() => { closed = true; });
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: process.pid, job: {} }), terminate: () => true,
      activeCount: () => { if (closed) throw new Error("released native handle"); return 0; },
      drainStatus: () => { if (closed) throw new Error("released native handle"); return { complete: drained, channels: [] }; },
      close
    });
    spawnTrackedWorkbenchProcess("C:/graceful-reaper", {
      executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err"
    });
    await vi.advanceTimersByTimeAsync(50);
    const closing = closeTrackedWorkbenchJob("C:/graceful-reaper");
    await vi.advanceTimersByTimeAsync(900);
    drained = true;
    await vi.advanceTimersByTimeAsync(100);
    await expect(closing).resolves.toBe(true);
    expect(close).toHaveBeenCalledOnce();
  });

  it("keeps ownership when graceful log draining exceeds its bounded deadline", async () => {
    vi.useFakeTimers();
    const close = vi.fn();
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: process.pid, job: {} }), terminate: () => true,
      activeCount: () => 0, drainStatus: () => ({ complete: false, channels: [] }), close
    });
    spawnTrackedWorkbenchProcess("C:/graceful-timeout", {
      executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err"
    });
    const closing = closeTrackedWorkbenchJob("C:/graceful-timeout");
    await vi.advanceTimersByTimeAsync(8_000);
    await expect(closing).resolves.toBe(false);
    expect(hasTrackedWorkbenchJob("C:/graceful-timeout")).toBe(true);
    expect(close).not.toHaveBeenCalled();
  });

  it("keeps the old job registered until both output drains finish before replacement", async () => {
    vi.useFakeTimers();
    let generation = 0;
    const counts = new Map<object, number>();
    const drains = new Map<object, boolean>();
    const jobs: object[] = [];
    const close = vi.fn((job) => counts.set(job, 0));
    const terminate = vi.fn((job: object) => { counts.set(job, 0); return true; });
    __setWorkbenchJobNativeForTests({
      spawn: () => {
        const job = {};
        jobs.push(job);
        counts.set(job, 1);
        drains.set(job, false);
        return { pid: process.pid + (++generation), job };
      }, terminate, activeCount: (job) => counts.get(job) ?? 0,
      drainStatus: (job) => ({ complete: drains.get(job) ?? true, channels: [] }), close
    });
    const input = { executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err" };
    const old = spawnTrackedWorkbenchProcess("C:/replacement", input);
    const retireOld = captureTrackedWorkbenchJobRetirement("C:/replacement", old.pid)!;
    expect(retireOld.isCurrent()).toBe(true);
    const retirement = terminateTrackedWorkbenchJob("C:/replacement", old.pid);
    expect(() => spawnTrackedWorkbenchProcess("C:/replacement", input)).toThrow("still terminating or draining");
    expect(hasTrackedWorkbenchJob("C:/replacement")).toBe(true);
    drains.set(jobs[0], true);
    await vi.advanceTimersByTimeAsync(100);
    await retirement;
    expect(hasTrackedWorkbenchJob("C:/replacement")).toBe(false);
    expect(retireOld.isCurrent()).toBe(false);
    const replacement = spawnTrackedWorkbenchProcess("C:/replacement", input);
    expect(retireOld.isCurrent()).toBe(false);
    const calls = terminate.mock.calls.length;
    await expect(terminateTrackedWorkbenchJob("C:/replacement", old.pid)).resolves.toBe(false);
    expect(terminate.mock.calls.length).toBe(calls);
    await expect(retireOld()).resolves.toBe(true);
    expect(terminate.mock.calls.length).toBe(calls);
    expect(replacement.pid).not.toBe(old.pid);
  });

  it.each(["terminate throws", "terminate rejects", "close throws"])(
    "retains ownership and blocks replacement when %s",
    async (failure) => {
      const spawn = vi.fn(() => ({ pid: process.pid, job: {} }));
      let active = failure === "close throws" ? 0 : 1;
      const terminate = vi.fn(() => { active = 0; return true; });
      const close = vi.fn();
      __setWorkbenchJobNativeForTests({ spawn, terminate, activeCount: () => active, drainStatus: completeDrainStatus, close });
      const input = { executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err" };
      const old = spawnTrackedWorkbenchProcess("C:/failed-replacement", input);
      if (failure === "terminate throws") terminate.mockImplementationOnce(() => { throw new Error("terminate failed"); });
      if (failure === "terminate rejects") terminate.mockReturnValueOnce(false);
      if (failure === "close throws") close.mockImplementationOnce(() => { throw new Error("close failed"); });
      expect(() => spawnTrackedWorkbenchProcess("C:/failed-replacement", input)).toThrow();
      expect(spawn).toHaveBeenCalledOnce();
      expect(hasTrackedWorkbenchJob("C:/failed-replacement")).toBe(true);
      await expect(terminateTrackedWorkbenchJob("C:/failed-replacement", old.pid)).resolves.toBe(true);
      expect(hasTrackedWorkbenchJob("C:/failed-replacement")).toBe(false);
    }
  );

  it("retains the captured job when native termination is not confirmed", async () => {
    const terminate = vi.fn(() => false);
    const close = vi.fn();
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: process.pid, job: {} }), terminate, activeCount: () => 0,
      drainStatus: completeDrainStatus, close
    });
    const old = spawnTrackedWorkbenchProcess("C:/unconfirmed-retirement", {
      executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err"
    });
    const retire = captureTrackedWorkbenchJobRetirement("C:/unconfirmed-retirement", old.pid)!;
    await expect(terminateTrackedWorkbenchJob("C:/unconfirmed-retirement", old.pid)).resolves.toBe(false);
    await expect(retire()).resolves.toBe(false);
    expect(close).not.toHaveBeenCalled();
    expect(hasTrackedWorkbenchJob("C:/unconfirmed-retirement")).toBe(true);
    terminate.mockReturnValue(true);
    await expect(retire()).resolves.toBe(true);
    expect(hasTrackedWorkbenchJob("C:/unconfirmed-retirement")).toBe(false);
  });

  it("does not authorize HTTP or native termination of a replacement that reused the same PID", async () => {
    const jobs: object[] = [];
    const terminate = vi.fn(() => true);
    __setWorkbenchJobNativeForTests({
      spawn: () => { const job = {}; jobs.push(job); return { pid: process.pid, job }; },
      terminate, activeCount: () => 0, drainStatus: completeDrainStatus, close: () => undefined
    });
    const input = { executable: "pythonw.exe", arguments: [], cwd: "C:/", env: {}, stdoutPath: "out", stderrPath: "err" };
    spawnTrackedWorkbenchProcess("C:/same-pid-replacement", input);
    const retireOld = captureTrackedWorkbenchJobRetirement("C:/same-pid-replacement", process.pid)!;
    expect(retireOld.isCurrent()).toBe(true);
    spawnTrackedWorkbenchProcess("C:/same-pid-replacement", input);
    expect(retireOld.isCurrent()).toBe(false);
    expect(captureTrackedWorkbenchJobRetirement("C:/same-pid-replacement", process.pid)!.isCurrent()).toBe(true);
    await expect(retireOld()).resolves.toBe(true);
    expect(terminate).not.toHaveBeenCalled();
    expect(hasTrackedWorkbenchJob("C:/same-pid-replacement")).toBe(true);
    expect(jobs).toHaveLength(2);
  });

  it("terminates the tracked group before a later tree walk would be needed", async () => {
    const jobs: WorkbenchJobHandle[] = [];
    let active = 2;
    const native: WorkbenchJobNative = {
      spawn: () => {
        const job = { id: jobs.length + 1 };
        jobs.push(job);
        active = 2;
        return { pid: 4100 + jobs.length, job };
      },
      terminate: () => {
        active = 0;
        return true;
      },
      activeCount: () => active,
      drainStatus: completeDrainStatus,
      close: () => undefined
    };
    __setWorkbenchJobNativeForTests(native);
    spawnTrackedWorkbenchProcess("C:/repo", {
      executable: "pythonw.exe",
      arguments: ["scripts/web_workbench.py"],
      cwd: "C:/repo",
      env: {},
      stdoutPath: "C:/repo/out.log",
      stderrPath: "C:/repo/err.log"
    });
    expect(hasTrackedWorkbenchJob("c:/repo")).toBe(true);
    await expect(terminateTrackedWorkbenchJob("C:\\repo")).resolves.toBe(true);
    expect(hasTrackedWorkbenchJob("C:/repo")).toBe(false);
    __setWorkbenchJobNativeForTests(undefined);
  });
});

const nativeAddon = process.platform === "win32"
  ? describe
  : describe.skip;

nativeAddon("windows workbench job", () => {
  it("does not terminate a live descendant after the captured root exits", async () => {
    __setWorkbenchJobNativeForTests(undefined);
    const { loadWorkbenchJobNative } = await import("../src/process/workbenchJob.js");
    const native = loadWorkbenchJobNative() as WorkbenchJobNative;
    const terminate = vi.fn((job: WorkbenchJobHandle) => native.terminate(job));
    const observed: string[] = [];
    __setWorkbenchJobNativeForTests({ ...native, terminate, activeCount: (job) => { const value = native.activeCount(job); observed.push(`active:${value}`); return value; }, close: (job) => { observed.push("close"); native.close(job); } });
    const directory = mkdtempSync(join(tmpdir(), "vibelution-natural-child-"));
    const childPath = join(directory, "child.txt"), donePath = join(directory, "done.txt"), startPath = join(directory, "start.txt");
    const python = spawnSync("python", ["-c", "import sys; print(sys.executable)"], { encoding: "utf8", windowsHide: true });
    expect(python.status).toBe(0);
    const childCode = `import os,time,pathlib; pathlib.Path(${JSON.stringify(startPath)}).write_text(str(os.getpid())); time.sleep(5); pathlib.Path(${JSON.stringify(donePath)}).write_text('done')`;
    const script = ["import sys,subprocess,pathlib,time;",
      `child=subprocess.Popen([sys.executable,'-c',${JSON.stringify(childCode)}],creationflags=0x08000000);`,
      `pathlib.Path(${JSON.stringify(childPath)}).write_text(str(child.pid));print('root-out',flush=True);print('root-err',file=sys.stderr,flush=True);time.sleep(1.5)`].join("");
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => ["SYSTEMROOT", "WINDIR", "PATH", "PATHEXT"].includes(key.toUpperCase())));
    env.TEMP = directory; env.TMP = directory;
    const spawned = spawnTrackedWorkbenchProcess(directory, { executable: python.stdout.trim(), arguments: ["-c", script], cwd: directory,
      env, containDescendants: true, stdoutPath: join(directory, "stdout.log"), stderrPath: join(directory, "stderr.log") });
    const captured = captureTrackedWorkbenchJobNaturalRetirement(directory, spawned.pid)!;
    try {
      const deadline = Date.now() + 10_000;
      while (!existsSync(childPath) && Date.now() < deadline) await new Promise(done => setTimeout(done, 20));
      const childPid = Number(readFileSync(childPath, "utf8"));
      const monitorPath = join(directory, "monitor.txt");
      const monitor = spawn("python", ["-c", [
        "import ctypes,sys",
        "k=ctypes.WinDLL('kernel32',use_last_error=True)",
        "k.OpenProcess.restype=ctypes.c_void_p",
        "k.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_ulong]",
        "k.GetExitCodeProcess.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_ulong)]",
        "h=k.OpenProcess(0x101000,False,int(sys.argv[1]))",
        "result=k.WaitForSingleObject(h,8000) if h else -1",
        "code=ctypes.c_ulong()",
        "ok=k.GetExitCodeProcess(h,ctypes.byref(code)) if h else 0",
        "open(sys.argv[2],'w').write(f'{result},{ok},{code.value},{ctypes.get_last_error()}')",
      ].join(";"), String(childPid), monitorPath], { windowsHide: true, stdio: "ignore" });
      const monitorExited = new Promise<number | null>(done => monitor.once("exit", done));
      expect(await captured()).toBe(false);
      await new Promise(done => setTimeout(done, 2300));
      expect(pidAlive(spawned.pid)).toBe(false);
      expect(readFileSync(startPath, "utf8")).toBe(String(childPid));
      expect(pidAlive(childPid), `child pid ${childPid}, native exit ${existsSync(monitorPath) ? readFileSync(monitorPath, "utf8") : "missing"}, done ${existsSync(donePath)}, tracked ${hasTrackedWorkbenchJob(directory)}, terminate ${terminate.mock.calls.length}, observations ${observed.join(";")}, stderr: ${existsSync(join(directory, "stderr.log")) ? readFileSync(join(directory, "stderr.log"), "utf8") : "missing"}`).toBe(true);
      expect(await captured()).toBe(false);
      expect(terminate).not.toHaveBeenCalled();
      while (!existsSync(donePath) && Date.now() < deadline) await new Promise(done => setTimeout(done, 20));
      expect(readFileSync(donePath, "utf8")).toBe("done");
      let drained = await captured();
      while (!drained && Date.now() < deadline) { await new Promise(done => setTimeout(done, 20)); drained = await captured(); }
      expect(drained).toBe(true);
      expect(await monitorExited).toBe(0);
      expect(readFileSync(monitorPath, "utf8")).toMatch(/^0,1,0,/);
      expect(readFileSync(join(directory, "stdout.log"), "utf8")).toContain("root-out");
      expect(readFileSync(join(directory, "stderr.log"), "utf8")).toContain("root-err");
      expect(terminate).not.toHaveBeenCalled();
    } finally {
      captured.release();
      if (hasTrackedWorkbenchJob(directory)) await terminateTrackedWorkbenchJob(directory);
      __setWorkbenchJobNativeForTests(undefined);
      await removeTempDirectory(directory);
    }
  }, 15_000);

  it("waits for a real task and graceful backend exit without terminating its Job", async () => {
    __setWorkbenchJobNativeForTests(undefined);
    const { loadWorkbenchJobNative } = await import("../src/process/workbenchJob.js");
    const native = loadWorkbenchJobNative() as WorkbenchJobNative;
    const terminate = vi.fn((job: WorkbenchJobHandle) => native.terminate(job));
    const observed: string[] = [];
    __setWorkbenchJobNativeForTests({ ...native, terminate, activeCount: (job) => { const value = native.activeCount(job); observed.push(`active:${value}`); return value; }, close: (job) => { observed.push("close"); native.close(job); } });
    const directory = mkdtempSync(join(tmpdir(), "vibelution-natural-task-"));
    const portPath = join(directory, "port.txt"), donePath = join(directory, "done.txt");
    const script = [
      "const http=require('node:http'),fs=require('node:fs');let active=true;",
      `setTimeout(()=>{active=false;fs.writeFileSync(${JSON.stringify(donePath)},'done');},1800);`,
      "const server=http.createServer((req,res)=>{if(req.url!=='/api/runtime/shutdown'){res.writeHead(404).end();return;}",
      "if(active){res.writeHead(409).end();return;}res.writeHead(202).end();server.close(()=>process.exit(0));});",
      `server.listen(0,'127.0.0.1',()=>fs.writeFileSync(${JSON.stringify(portPath)},String(server.address().port)));`,
    ].join("");
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => ["SYSTEMROOT", "WINDIR", "PATH", "PATHEXT"].includes(key.toUpperCase())));
    env.TEMP = directory; env.TMP = directory;
    const spawned = spawnTrackedWorkbenchProcess(directory, { executable: process.execPath, arguments: ["-e", script], cwd: directory,
      env, containDescendants: true, stdoutPath: join(directory, "stdout.log"), stderrPath: join(directory, "stderr.log") });
    const captured = captureTrackedWorkbenchJobNaturalRetirement(directory, spawned.pid)!;
    try {
      const deadline = Date.now() + 10_000;
      while (!existsSync(portPath) && Date.now() < deadline) await new Promise(done => setTimeout(done, 20));
      expect(existsSync(portPath)).toBe(true);
      const owner = beginNaturalWorkbenchShutdown({ job: captured, port: Number(readFileSync(portPath, "utf8")),
        controlToken: "private-fixture-token", verifyBinding: () => undefined });
      expect(await owner.observe()).toBe("pending");
      expect(pidAlive(spawned.pid)).toBe(true);
      expect(existsSync(donePath)).toBe(false);
      expect(terminate).not.toHaveBeenCalled();
      while (!existsSync(donePath) && Date.now() < deadline) await new Promise(done => setTimeout(done, 20));
      expect(readFileSync(donePath, "utf8")).toBe("done");
      await vi.waitFor(async () => expect(await owner.observe()).toBe("drained"), { timeout: 10_000 });
      expect(pidAlive(spawned.pid)).toBe(false);
      expect(terminate).not.toHaveBeenCalled();
    } finally {
      captured.release();
      if (hasTrackedWorkbenchJob(directory)) await terminateTrackedWorkbenchJob(directory);
      __setWorkbenchJobNativeForTests(undefined);
      await removeTempDirectory(directory);
    }
  }, 30_000);

  it("gracefully closes real output pipes after delayed drain completion", async () => {
    __setWorkbenchJobNativeForTests(undefined);
    const { loadWorkbenchJobNative } = await import("../src/process/workbenchJob.js");
    const native = loadWorkbenchJobNative();
    const directory = mkdtempSync(join(tmpdir(), "vibelution-graceful-drain-"));
    const stdoutPath = join(directory, "stdout.log");
    const stderrPath = join(directory, "stderr.log");
    const releaseAt = Date.now() + 1_200;
    __setWorkbenchJobNativeForTests({
      ...native,
      drainStatus: (job) => {
        const status = native.drainStatus(job);
        return { ...status, complete: status.complete && Date.now() >= releaseAt };
      }
    });
    const spawned = spawnTrackedWorkbenchProcess(directory, {
      executable: process.execPath,
      arguments: ["-e", "process.stdout.write('x'.repeat(65536));process.stderr.write('y'.repeat(65536));"],
      cwd: directory, env: { ...process.env }, stdoutPath, stderrPath
    });
    try {
      await expect(closeTrackedWorkbenchJob(directory)).resolves.toBe(true);
      expect(pidAlive(spawned.pid)).toBe(false);
      expect(hasTrackedWorkbenchJob(directory)).toBe(false);
      expect(readFileSync(stdoutPath, "utf8")).toBe("x".repeat(65536));
      expect(readFileSync(stderrPath, "utf8")).toBe("y".repeat(65536));
    } finally {
      await terminateTrackedWorkbenchJob(directory);
      __setWorkbenchJobNativeForTests(undefined);
      await removeTempDirectory(directory);
    }
  }, 10_000);

  it("reclaims surviving children when their owned root exits naturally", async () => {
    __setWorkbenchJobNativeForTests(undefined);
    const directory = mkdtempSync(join(tmpdir(), "vibelution-orphan-job-"));
    const childPidPath = join(directory, "child-pid.txt");
    const script = [
      "const {spawn}=require('node:child_process');const fs=require('node:fs');",
      "const child=spawn(process.execPath,['-e','setInterval(()=>{},1000)'],{stdio:'ignore',windowsHide:true});",
      `fs.writeFileSync(${JSON.stringify(childPidPath)},String(child.pid));`,
      "setTimeout(()=>process.exit(0),100);"
    ].join("");
    const spawned = spawnTrackedWorkbenchProcess(directory, {
      executable: process.execPath, arguments: ["-e", script], cwd: directory, env: { ...process.env },
      stdoutPath: join(directory, "stdout.log"), stderrPath: join(directory, "stderr.log")
    });
    try {
      const deadline = Date.now() + 8_000;
      let childPid = 0;
      while (Date.now() < deadline) {
        try {
          childPid = Number(readFileSync(childPidPath, "utf8"));
        } catch {
          // The child publishes its identity after the owned root starts.
        }
        // Windows Job accounting and process-exit visibility can settle on
        // different ticks. Require both within the original cleanup budget.
        if (childPid > 0 && !hasTrackedWorkbenchJob(directory)
          && !pidAlive(spawned.pid) && !pidAlive(childPid)) break;
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      expect(childPid).toBeGreaterThan(0);
      expect(pidAlive(spawned.pid), `owned root ${spawned.pid} still alive`).toBe(false);
      expect(pidAlive(childPid), `owned child ${childPid} still alive`).toBe(false);
      expect(hasTrackedWorkbenchJob(directory)).toBe(false);
    } finally {
      await terminateTrackedWorkbenchJob(directory);
      await removeTempDirectory(directory);
    }
  }, 12_000);

  it("reaps the native handle after a process exits by itself", async () => {
    __setWorkbenchJobNativeForTests(undefined);
    const directory = mkdtempSync(join(tmpdir(), "vibelution-natural-job-"));
    const spawned = spawnTrackedWorkbenchProcess(directory, {
      executable: process.execPath, arguments: ["-e", "setTimeout(()=>{},100)"],
      cwd: directory, env: { ...process.env },
      stdoutPath: join(directory, "stdout.log"), stderrPath: join(directory, "stderr.log")
    });
    try {
      const deadline = Date.now() + 5_000;
      while (hasTrackedWorkbenchJob(directory) && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      expect(pidAlive(spawned.pid)).toBe(false);
      expect(hasTrackedWorkbenchJob(directory)).toBe(false);
    } finally {
      await terminateTrackedWorkbenchJob(directory);
      await removeTempDirectory(directory);
    }
  }, 10_000);
  it("kills the spawned process and the child it starts", async () => {
    const { loadWorkbenchJobNative } = await import("../src/process/workbenchJob.js");
    const native = loadWorkbenchJobNative();
    const directory = mkdtempSync(join(tmpdir(), "vibelution-job-"));
    const childPidPath = join(directory, "child-pid.txt");
    const stdoutPath = join(directory, "stdout.log");
    const stderrPath = join(directory, "stderr.log");
    const script = [
      "const {spawn}=require('node:child_process');",
      "const fs=require('node:fs');",
      "const child=spawn(process.execPath,['-e','setInterval(()=>{},1000)'],{stdio:'ignore',windowsHide:true});",
      `fs.writeFileSync(${JSON.stringify(childPidPath)}, String(child.pid));`,
      "setInterval(()=>{},1000);"
    ].join("");
    const spawned = native.spawn({
      executable: process.execPath,
      arguments: ["-e", script],
      cwd: directory,
      env: { ...process.env, PATH: process.env.PATH ?? "" },
      stdoutPath,
      stderrPath
    });
    try {
      const deadline = Date.now() + 5_000;
      let childPid = 0;
      while (Date.now() < deadline && childPid <= 0) {
        try {
          childPid = Number(readFileSync(childPidPath, "utf8"));
        } catch {
          await new Promise((resolve) => setTimeout(resolve, 50));
        }
      }
      expect(childPid).toBeGreaterThan(0);
      expect(native.activeCount(spawned.job)).toBeGreaterThan(0);
      native.terminate(spawned.job);
      const gone = Date.now() + 8_000;
      while (Date.now() < gone && (native.activeCount(spawned.job) > 0 || !native.drainStatus(spawned.job).complete)) {
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      expect(native.activeCount(spawned.job)).toBe(0);
      expect(native.drainStatus(spawned.job).complete).toBe(true);
      expect(pidAlive(spawned.pid)).toBe(false);
      expect(pidAlive(childPid)).toBe(false);
    } finally {
      await cleanupNativeJob(native, spawned.job, directory);
    }
  }, 20_000);

  it("bounds both output logs, drains both streams, and releases file handles on exit", async () => {
    __setWorkbenchJobNativeForTests(undefined);
    const directory = mkdtempSync(join(tmpdir(), "vibelution-bounded-job-"));
    const stdoutPath = join(directory, "stdout.log");
    const stderrPath = join(directory, "stderr.log");
    const maxLogBytes = 64 * 1024;
    const native = (await import("../src/process/workbenchJob.js")).loadWorkbenchJobNative();
    const script = [
      "const fs=require('node:fs');const out=Buffer.alloc(4096,65);const err=Buffer.alloc(4096,66);",
      "for(let i=0;i<1024;i++){fs.writeSync(1,out);fs.writeSync(2,err);}"
    ].join("");
    const spawned = native.spawn({
      executable: process.execPath,
      arguments: ["-e", script],
      cwd: directory,
      env: { ...process.env },
      stdoutPath,
      stderrPath,
      maxLogBytes
    });
    try {
      const deadline = Date.now() + 12_000;
      let status = native.drainStatus(spawned.job);
      while (Date.now() < deadline && (native.activeCount(spawned.job) > 0 || !status.complete)) {
        await new Promise((resolve) => setTimeout(resolve, 50));
        status = native.drainStatus(spawned.job);
      }
      expect(native.activeCount(spawned.job)).toBe(0);
      expect(status.complete).toBe(true);
      expect(status.channels).toEqual(expect.arrayContaining([
        expect.objectContaining({ stream: "stdout", complete: true, errorCode: 0 }),
        expect.objectContaining({ stream: "stderr", complete: true, errorCode: 0 })
      ]));
      expect(status.channels.every((channel) => channel.rotations > 0)).toBe(true);
      for (const path of [stdoutPath, stderrPath]) {
        const files = [path, `${path}.1`, `${path}.2`, `${path}.3`].filter(existsSync);
        expect(files.length).toBeGreaterThan(1);
        expect(files.every((file) => statSync(file).size <= maxLogBytes)).toBe(true);
        expect(files.reduce((total, file) => total + statSync(file).size, 0)).toBeLessThanOrEqual(maxLogBytes * 4);
      }
      expect(pidAlive(spawned.pid)).toBe(false);
      native.close(spawned.job);
      rmSync(directory, { recursive: true, force: false });
      expect(existsSync(directory)).toBe(false);
    } finally {
      await cleanupNativeJob(native, spawned.job, directory);
    }
  }, 20_000);

  it("keeps the newest bytes when bounding an existing log before appending", async () => {
    __setWorkbenchJobNativeForTests(undefined);
    const directory = mkdtempSync(join(tmpdir(), "vibelution-trimmed-job-"));
    const stdoutPath = join(directory, "stdout.log");
    const stderrPath = join(directory, "stderr.log");
    const maxLogBytes = 64 * 1024;
    const recentBytes = Buffer.alloc(maxLogBytes, 0x42);
    writeFileSync(stdoutPath, Buffer.concat([Buffer.alloc(maxLogBytes, 0x41), recentBytes]));
    const native = (await import("../src/process/workbenchJob.js")).loadWorkbenchJobNative();
    const spawned = native.spawn({
      executable: process.execPath,
      arguments: ["-e", "require('node:fs').writeSync(1, Buffer.from('current-output'))"],
      cwd: directory,
      env: { ...process.env },
      stdoutPath,
      stderrPath,
      maxLogBytes
    });
    try {
      const deadline = Date.now() + 8_000;
      while (Date.now() < deadline
        && (native.activeCount(spawned.job) > 0 || !native.drainStatus(spawned.job).complete)) {
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
      expect(native.activeCount(spawned.job)).toBe(0);
      expect(native.drainStatus(spawned.job).complete).toBe(true);
      expect(readFileSync(`${stdoutPath}.1`)).toEqual(recentBytes);
      expect(readFileSync(stdoutPath, "utf8")).toBe("current-output");
      expect(statSync(`${stdoutPath}.1`).size).toBe(maxLogBytes);
      native.close(spawned.job);
    } finally {
      await cleanupNativeJob(native, spawned.job, directory);
    }
  }, 15_000);

  it("fills the remaining log capacity before rotating a drain buffer", async () => {
    __setWorkbenchJobNativeForTests(undefined);
    const directory = mkdtempSync(join(tmpdir(), "vibelution-split-job-"));
    const stdoutPath = join(directory, "stdout.log");
    const stderrPath = join(directory, "stderr.log");
    const maxLogBytes = 32 * 1024;
    const existingBytes = 30_000;
    const outputBytes = maxLogBytes;
    writeFileSync(stdoutPath, Buffer.alloc(existingBytes, 0x41));
    const native = (await import("../src/process/workbenchJob.js")).loadWorkbenchJobNative();
    const spawned = native.spawn({
      executable: process.execPath,
      arguments: ["-e", `require('node:fs').writeSync(1, Buffer.alloc(${outputBytes}, 0x42))`],
      cwd: directory,
      env: { ...process.env },
      stdoutPath,
      stderrPath,
      maxLogBytes
    });
    try {
      const deadline = Date.now() + 8_000;
      while (Date.now() < deadline
        && (native.activeCount(spawned.job) > 0 || !native.drainStatus(spawned.job).complete)) {
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
      expect(native.activeCount(spawned.job)).toBe(0);
      const status = native.drainStatus(spawned.job);
      expect(status.complete).toBe(true);
      expect(status.channels).toEqual(expect.arrayContaining([
        expect.objectContaining({ stream: "stdout", errorCode: 0, rotations: 1 })
      ]));
      expect(readFileSync(`${stdoutPath}.1`)).toEqual(Buffer.concat([
        Buffer.alloc(existingBytes, 0x41),
        Buffer.alloc(maxLogBytes - existingBytes, 0x42)
      ]));
      expect(readFileSync(stdoutPath)).toEqual(Buffer.alloc(outputBytes - (maxLogBytes - existingBytes), 0x42));
      native.close(spawned.job);
    } finally {
      await cleanupNativeJob(native, spawned.job, directory);
    }
  }, 15_000);

  it("drains multi-megabyte stdout and stderr byte-exactly", async () => {
    const { loadWorkbenchJobNative } = await import("../src/process/workbenchJob.js");
    const native = loadWorkbenchJobNative();
    const directory = mkdtempSync(join(tmpdir(), "vibelution-big-drain-"));
    const stdoutPath = join(directory, "stdout.log");
    const stderrPath = join(directory, "stderr.log");
    const blockBytes = 32 * 1024;
    const stdoutBlocks = 96; // 3 MiB
    const stderrBlocks = 8;
    const script = [
      "const fs=require('node:fs');const block=Buffer.alloc(32*1024);",
      "function emit(count,fd,tag){for(let i=0;i<count;i++){block.fill(0);",
      "block.write(tag+String(i).padStart(7,'0'),0,'utf8');",
      "for(let o=16;o<block.length;o++)block[o]=(i*31+o)&0xff;fs.writeSync(fd,block);}}",
      `emit(${stdoutBlocks},1,'S');emit(${stderrBlocks},2,'E');`
    ].join("");
    const spawned = native.spawn({
      executable: process.execPath, arguments: ["-e", script], cwd: directory,
      env: { ...process.env }, stdoutPath, stderrPath
    });
    try {
      const deadline = Date.now() + 20_000;
      let status = native.drainStatus(spawned.job);
      while (Date.now() < deadline && (native.activeCount(spawned.job) > 0 || !status.complete)) {
        await new Promise((resolve) => setTimeout(resolve, 50));
        status = native.drainStatus(spawned.job);
      }
      expect(status.complete).toBe(true);
      expect(status.channels.every((channel) => channel.complete && channel.errorCode === 0 && channel.droppedBytes === 0)).toBe(true);
      const expected = (count: number, tag: string): Buffer => {
        const parts: Buffer[] = [];
        for (let i = 0; i < count; i += 1) {
          const block = Buffer.alloc(blockBytes);
          block.write(tag + String(i).padStart(7, "0"), 0, "utf8");
          for (let o = 16; o < block.length; o += 1) block[o] = (i * 31 + o) & 0xff;
          parts.push(block);
        }
        return Buffer.concat(parts);
      };
      expect(readFileSync(stdoutPath)).toEqual(expected(stdoutBlocks, "S"));
      expect(readFileSync(stderrPath)).toEqual(expected(stderrBlocks, "E"));
      expect(native.exitCode(spawned.job)).toBe(0);
      native.close(spawned.job);
    } finally {
      await cleanupNativeJob(native, spawned.job, directory);
    }
  }, 30_000);

  it("keeps draining through a synchronous main-thread stall and finishes idle", async () => {
    const { loadWorkbenchJobNative } = await import("../src/process/workbenchJob.js");
    const native = loadWorkbenchJobNative();
    const directory = mkdtempSync(join(tmpdir(), "vibelution-busy-pump-"));
    const stdoutPath = join(directory, "stdout.log");
    const chunks = 48;
    const chunkBytes = 4096;
    const script = [
      "const fs=require('node:fs');let i=0;",
      "const timer=setInterval(()=>{if(i>=48){clearInterval(timer);return;}",
      "fs.writeSync(1,Buffer.alloc(4096,0x50+(i%7)));i+=1;},5);"
    ].join("");
    const spawned = native.spawn({
      executable: process.execPath, arguments: ["-e", script], cwd: directory,
      env: { ...process.env }, stdoutPath, stderrPath: join(directory, "stderr.log")
    });
    try {
      // Starve the pump while the child fills and blocks on the 64 KiB pipe.
      const stallStart = Date.now();
      while (Date.now() - stallStart < 300) { /* deliberate synchronous busy wait */ }
      const deadline = Date.now() + 15_000;
      while (Date.now() < deadline && (native.activeCount(spawned.job) > 0 || !native.drainStatus(spawned.job).complete)) {
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
      const status = native.drainStatus(spawned.job);
      expect(status.complete).toBe(true);
      expect(status.channels.every((channel) => channel.complete && channel.errorCode === 0)).toBe(true);
      const parts: Buffer[] = [];
      for (let i = 0; i < chunks; i += 1) parts.push(Buffer.alloc(chunkBytes, 0x50 + (i % 7)));
      expect(readFileSync(stdoutPath)).toEqual(Buffer.concat(parts));
      expect(native.exitCode(spawned.job)).toBe(0);
      native.close(spawned.job);
    } finally {
      await cleanupNativeJob(native, spawned.job, directory);
    }
  }, 20_000);

  it("tracks job activity across root exit and termination", async () => {
    const { loadWorkbenchJobNative } = await import("../src/process/workbenchJob.js");
    const native = loadWorkbenchJobNative();
    const directory = mkdtempSync(join(tmpdir(), "vibelution-active-count-"));
    const grandchildPidPath = join(directory, "grandchild-pid.txt");
    let grandchildPid = 0; // Kept out here so the finally block can clean up.
    try {
      // A single live child keeps the Job count at exactly one.
      const sleeping = native.spawn({
        executable: process.execPath, arguments: ["-e", "setInterval(()=>{},250)"], cwd: directory,
        env: { ...process.env }, stdoutPath: join(directory, "s-out.log"), stderrPath: join(directory, "s-err.log")
      });
      expect(native.activeCount(sleeping.job)).toBe(1);
      native.terminate(sleeping.job);
      await waitNativeIdle(native, sleeping.job, 15_000);
      expect(native.activeCount(sleeping.job)).toBe(0);
      native.close(sleeping.job);

      // The root spawns a detached grandchild and then exits. Detachment is
      // what makes the assertion stable: libuv reaps non-detached children
      // when their parent dies, which says nothing about Job membership.
      const script = [
        "const {spawn}=require('node:child_process');const fs=require('node:fs');",
        "const hb=spawn(process.execPath,['-e','setInterval(()=>{},1000)'],{detached:true,stdio:'ignore',windowsHide:true});",
        "hb.unref();",
        `fs.writeFileSync(${JSON.stringify(grandchildPidPath)},String(hb.pid));`,
        "setTimeout(()=>process.exit(0),300);"
      ].join("");
      const owned = native.spawn({
        executable: process.execPath, arguments: ["-e", script], cwd: directory,
        env: { ...process.env }, stdoutPath: join(directory, "o-out.log"), stderrPath: join(directory, "o-err.log"),
        containDescendants: true
      });
      const deadline = Date.now() + 10_000;
      while (Date.now() < deadline && grandchildPid <= 0) {
        try { grandchildPid = Number(readFileSync(grandchildPidPath, "utf8")); } catch { await new Promise((r) => setTimeout(r, 25)); }
      }
      expect(grandchildPid).toBeGreaterThan(0);
      while (Date.now() < deadline && native.exitCode(owned.job) === null) {
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
      expect(native.exitCode(owned.job)).toBe(0);
      expect(pidAlive(owned.pid)).toBe(false);
      // The detached grandchild stays in the Job after the root exits.
      let settled = false;
      while (Date.now() < deadline) {
        if (native.activeCount(owned.job) === 1 && pidAlive(grandchildPid)) { settled = true; break; }
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
      expect(settled, `active=${native.activeCount(owned.job)} alive=${pidAlive(grandchildPid)} pid=${grandchildPid}`).toBe(true);
      // Terminating the Job ends the surviving descendant.
      native.terminate(owned.job);
      const gone = Date.now() + 15_000;
      while (Date.now() < gone && (native.activeCount(owned.job) > 0 || pidAlive(grandchildPid))) {
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
      expect(native.activeCount(owned.job)).toBe(0);
      expect(pidAlive(grandchildPid), `grandchild ${grandchildPid} outlived its termination`).toBe(false);
      await waitNativeIdle(native, owned.job, 15_000);
      native.close(owned.job);
      grandchildPid = 0; // Fully reaped; the finally block has nothing left to clean.
    } finally {
      // Never leak the detached interval child on an assertion failure.
      if (grandchildPid > 0 && pidAlive(grandchildPid)) {
        try { process.kill(grandchildPid); } catch { /* Already gone. */ }
        const until = Date.now() + 2_000;
        while (Date.now() < until && pidAlive(grandchildPid)) {
          await new Promise((resolve) => setTimeout(resolve, 50));
        }
      }
      for (let attempt = 0; attempt < 10; attempt += 1) {
        try {
          rmSync(directory, { recursive: true, force: true });
          break;
        } catch {
          // The terminated grandchild's directory handle lingers briefly.
          await new Promise((resolve) => setTimeout(resolve, 100));
        }
      }
    }
  }, 30_000);

  it("rejects an early close, closes once idle, and rejects closed handles", async () => {
    const { loadWorkbenchJobNative } = await import("../src/process/workbenchJob.js");
    const native = loadWorkbenchJobNative();
    const directory = mkdtempSync(join(tmpdir(), "vibelution-close-lifecycle-"));
    const spawned = native.spawn({
      executable: process.execPath, arguments: ["-e", "setInterval(()=>{},250)"], cwd: directory,
      env: { ...process.env }, stdoutPath: join(directory, "out.log"), stderrPath: join(directory, "err.log")
    });
    try {
      expect(() => native.close(spawned.job))
        .toThrow("workbench job cannot close until processes and stdout/stderr drains exit");
      native.terminate(spawned.job);
      await waitNativeIdle(native, spawned.job, 15_000);
      expect(native.close(spawned.job)).toBeUndefined();
      const job: WorkbenchJobHandle = spawned.job;
      expect(() => native.activeCount(job)).toThrow("workbench job handle is closed");
      expect(() => native.terminate(job)).toThrow("workbench job handle is closed");
      expect(() => native.drainStatus(job)).toThrow("workbench job handle is closed");
      expect(() => native.exitCode!(job)).toThrow("workbench job handle is closed");
      expect(() => native.close(job)).toThrow("workbench job handle is closed");
    } finally {
      // On an early assertion failure the job is still live; full teardown
      // keeps the failure reason visible instead of an EPERM from rmSync.
      await cleanupNativeJob(native, spawned.job, directory);
    }
  }, 20_000);

  it("passes quoted arguments and unicode environment values verbatim", async () => {
    const { loadWorkbenchJobNative } = await import("../src/process/workbenchJob.js");
    const native = loadWorkbenchJobNative();
    const directory = mkdtempSync(join(tmpdir(), "vibelution-argv-echo-"));
    const stdoutPath = join(directory, "stdout.log");
    const args = ["plain", "with space", "with\ttab", 'quote"in', "trail\\", "", "中文值", "eq=sign"];
    const echo = "process.stdout.write(JSON.stringify({argv:process.argv.slice(1),"
      + "env:{A:process.env.A,B:process.env.B,C:process.env.C,D:process.env.D}}));";
    const env = {
      PATH: process.env.PATH ?? "", SYSTEMROOT: process.env.SYSTEMROOT ?? "",
      A: "v", B: "with space", C: "x=y", D: "值"
    };
    const spawned = native.spawn({
      executable: process.execPath, arguments: ["-e", echo, ...args], cwd: directory,
      env, stdoutPath, stderrPath: join(directory, "stderr.log")
    });
    try {
      const deadline = Date.now() + 15_000;
      while (Date.now() < deadline && (native.activeCount(spawned.job) > 0 || !native.drainStatus(spawned.job).complete)) {
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
      expect(native.drainStatus(spawned.job).complete).toBe(true);
      const parsed = JSON.parse(readFileSync(stdoutPath, "utf8")) as { argv: string[]; env: Record<string, string> };
      expect(parsed.argv).toEqual(args);
      expect(parsed.env).toEqual({ A: "v", B: "with space", C: "x=y", D: "值" });
      native.close(spawned.job);
    } finally {
      await cleanupNativeJob(native, spawned.job, directory);
    }
  }, 20_000);

  it("pins a real dist directory with an open main.js handle until released", async () => {
    vi.resetModules();
    const { pathToFileURL } = await import("node:url");
    const { pinRunningDist, pinnedDistMain } = await import("../src/process/win32/distPin.js");
    const { getKernel32 } = await import("../src/process/win32/kernel32.js");
    const root = mkdtempSync(join(tmpdir(), "vibelution-dist-pin-"));
    try {
      const modulePath = join(root, "dist", "process", "win32", "workbenchJobNative.js");
      const mainPath = join(root, "dist", "main.js");
      mkdirSync(join(root, "dist", "process", "win32"), { recursive: true });
      writeFileSync(modulePath, "export {};\n", "utf8");
      writeFileSync(mainPath, "// pinned\n", "utf8");
      pinRunningDist(pathToFileURL(modulePath).href);
      const handle = pinnedDistMain();
      expect(handle).not.toBe(0n);
      // The launcher's rename-based publish must see the dist as busy.
      expect(() => renameSync(join(root, "dist"), join(root, "dist-moved"))).toThrow();
      getKernel32().CloseHandle(handle);
      renameSync(join(root, "dist"), join(root, "dist-moved"));
      renameSync(join(root, "dist-moved"), join(root, "dist"));
    } finally {
      rmSync(root, { recursive: true, force: true });
      vi.resetModules();
    }
  }, 15_000);

  it("terminates an abandoned job when its handle is garbage-collected", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-gc-finalizer-"));
    try {
      // The fixture runs in its own --expose-gc process: dropping the handle,
      // forcing GC with real event-loop waits, and observing the child must
      // all happen where the FinalizationRegistry callback can fire.
      const script = join(root, "fixture.mjs");
      buildSync({
        stdin: { resolveDir: process.cwd(), sourcefile: "fixture.ts", contents: `
          import { readFileSync, writeFileSync } from 'node:fs';
          import { join } from 'node:path';
          import { loadWorkbenchJobNative } from ${JSON.stringify(resolve("src/process/workbenchJob.ts"))};
          const root = process.env.FIXTURE_ROOT;
          const native = loadWorkbenchJobNative();
          const pidPath = join(root, 'child-pid.txt');
          // Spawn inside a function so the handle binding dies with the call;
          // a top-level const would stay reachable for the whole module and
          // the finalizer would never fire.
          const pid = (() => {
            const spawned = native.spawn({
              executable: process.execPath, arguments: ['-e', 'setInterval(()=>{},1000)'],
              cwd: root, env: { PATH: process.env.PATH ?? '', SYSTEMROOT: process.env.SYSTEMROOT ?? '' },
              stdoutPath: join(root, 'out.log'), stderrPath: join(root, 'err.log')
            });
            writeFileSync(pidPath, String(spawned.pid));
            return spawned.pid;
          })();
          for (let round = 0; round < 12; round += 1) {
            await new Promise((resolveDelay) => setTimeout(resolveDelay, 100));
            global.gc();
          }
          let dead = false;
          const until = Date.now() + 5000;
          while (Date.now() < until) {
            try { process.kill(pid, 0); } catch { dead = true; break; }
            await new Promise((resolveDelay) => setTimeout(resolveDelay, 100));
            global.gc();
          }
          process.stdout.write(JSON.stringify({ dead, pid }));
        ` },
        bundle: true, platform: "node", format: "esm", outfile: script, logLevel: "silent"
      });
      const child = spawnSync(process.execPath, ["--expose-gc", script], {
        windowsHide: true, encoding: "utf8", timeout: 30_000,
        env: { ...process.env, FIXTURE_ROOT: root, NODE_PATH: resolve("node_modules") }
      });
      expect(child.status, String(child.error ?? child.stderr)).toBe(0);
      const result = JSON.parse(child.stdout) as { dead: boolean; pid: number };
      expect(result.pid).toBeGreaterThan(0);
      expect(result.dead, `child ${result.pid} survived its abandoned handle`).toBe(true);
    } finally {
      await removeTempDirectory(root);
    }
  }, 30_000);
});

/** Deletes a test temp directory whose handles may linger briefly. */
async function removeTempDirectory(directory: string): Promise<void> {
  for (let attempt = 0; attempt < 10; attempt += 1) {
    try {
      rmSync(directory, { recursive: true, force: true });
      return;
    } catch {
      await new Promise((resolveDelay) => setTimeout(resolveDelay, 100));
    }
  }
}

/** Polls a native-level job until the root exit, both drains, and idle agree. */
async function waitNativeIdle(
  native: WorkbenchJobNative,
  job: WorkbenchJobHandle,
  timeoutMs: number
): Promise<WorkbenchJobDrainStatus> {
  const deadline = Date.now() + timeoutMs;
  let status = native.drainStatus(job);
  while (Date.now() < deadline && (native.activeCount(job) > 0 || !status.complete || native.exitCode?.(job) === null)) {
    await new Promise((resolve) => setTimeout(resolve, 50));
    status = native.drainStatus(job);
  }
  return status;
}

/** Best-effort native-level cleanup that mirrors the addon's finalizer. */
async function cleanupNativeJob(
  native: WorkbenchJobNative,
  job: WorkbenchJobHandle,
  directory: string
): Promise<void> {
  try {
    if (native.activeCount(job) > 0) native.terminate(job);
    await waitNativeIdle(native, job, 8_000);
    try { native.close(job); } catch { /* Already closed by a verified path. */ }
  } catch {
    // The native finalizer remains the last cleanup owner.
  }
  await removeTempDirectory(directory);
}

describe("workbench job native capability", () => {
  /** Isolates the loader from the real FFI while pinning the win32 platform. */
  async function withIsolatedLoader(
    nativeModuleFactory: () => unknown,
    body: (isolated: typeof import("../src/process/workbenchJob.js")) => Promise<void> | void
  ): Promise<void> {
    vi.resetModules();
    const load = vi.fn(nativeModuleFactory);
    vi.doMock("../src/process/win32/workbenchJobNative.js", () => ({ createWorkbenchJobNativeModule: load }));
    vi.doMock("node:worker_threads", async (importOriginal) => ({
      ...await importOriginal<typeof import("node:worker_threads")>(), isMainThread: true
    }));
    const originalPlatform = process.platform;
    Object.defineProperty(process, "platform", { value: "win32" });
    try {
      const isolated = await import("../src/process/workbenchJob.js");
      await body(isolated);
    } finally {
      Object.defineProperty(process, "platform", { value: originalPlatform });
      vi.doUnmock("../src/process/win32/workbenchJobNative.js");
      vi.doUnmock("node:worker_threads");
      vi.resetModules();
    }
  }

  it("rejects production bindings missing root exit status instead of caching an unsafe binding", async () => {
    const load = vi.fn(() => ({ drainStatus: completeDrainStatus }));
    await withIsolatedLoader(load, async (isolated) => {
      expect(() => isolated.loadWorkbenchJobNative()).toThrow("root process exit status");
      expect(() => isolated.loadWorkbenchJobNative()).toThrow("root process exit status");
      expect(load).toHaveBeenCalledTimes(2);
      isolated.__setWorkbenchJobNativeForTests({
        spawn: () => ({ pid: process.pid, job: {} }), terminate: () => true,
        activeCount: () => 0, drainStatus: completeDrainStatus, close: () => undefined
      });
      expect(isolated.loadWorkbenchJobNative().exitCode).toBeUndefined();
    });
  });

  it("refuses to load the FFI off the main thread before touching koffi", async () => {
    vi.resetModules();
    vi.doMock("node:worker_threads", async (importOriginal) => ({
      ...await importOriginal<typeof import("node:worker_threads")>(), isMainThread: false
    }));
    try {
      const isolated = await import("../src/process/workbenchJob.js");
      expect(() => isolated.loadWorkbenchJobNative())
        .toThrow("workbench job native binding is only available on the main thread");
    } finally {
      vi.doUnmock("node:worker_threads");
      vi.resetModules();
    }
  });

  it("reports the Windows-only boundary instead of probing the FFI elsewhere", async () => {
    vi.resetModules();
    const originalPlatform = process.platform;
    Object.defineProperty(process, "platform", { value: "linux" });
    try {
      const isolated = await import("../src/process/workbenchJob.js");
      expect(() => isolated.loadWorkbenchJobNative())
        .toThrow("workbench job objects are only available on Windows");
    } finally {
      Object.defineProperty(process, "platform", { value: originalPlatform });
      vi.resetModules();
    }
  });
});

function pidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}
