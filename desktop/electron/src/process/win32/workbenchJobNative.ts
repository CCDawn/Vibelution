/**
 * Workbench job FFI implementation, replacing the retired workbench_job.node
 * addon (native/workbench-job/job_object.c) function by function. Error
 * texts, check order, and cleanup semantics follow the C source.
 *
 * Disclosed differences from the C addon:
 * - The C addon blocked on two reader threads; this implementation pumps the
 *   pipes from the main thread with a ~10 ms unref'd interval, a per-round
 *   byte/time budget, and a synchronous pump pass at the start of every
 *   drainStatus so a just-exited child is visible immediately.
 * - Rotation conflicts retry on later pump ticks (data stays in the pipe)
 *   instead of sleeping on a worker thread.
 * - Arguments and environment values are never truncated; the addon cut both
 *   silently at 32768 bytes.
 * - A missing log parent directory reports errorCode 2 (Node ENOENT) where
 *   the addon saw 3 (ERROR_PATH_NOT_FOUND); Node errno cannot tell the two
 *   apart and the number is diagnostic only.
 */
import type { WorkbenchJobDrainStatus, WorkbenchJobHandle, WorkbenchJobNative } from "../workbenchJob.js";
import { buildCommandLine } from "./commandLine.js";
import { buildEnvBlock } from "./envBlock.js";
import { pinRunningDist } from "./distPin.js";
import {
  CREATE_NEW_PROCESS_GROUP,
  CREATE_NO_WINDOW,
  CREATE_SUSPENDED,
  CREATE_UNICODE_ENVIRONMENT,
  EXTENDED_STARTUPINFO_PRESENT,
  FILE_ATTRIBUTE_NORMAL,
  FILE_SHARE_READ,
  FILE_SHARE_WRITE,
  GENERIC_READ,
  HANDLE_FLAG_INHERIT,
  JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
  JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
  JOB_OBJECT_LIMIT_BREAKAWAY_OK,
  JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
  OPEN_EXISTING,
  PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
  STARTF_USESTDHANDLES,
  getKernel32,
  isDWORDFailure,
  isInvalidHandle,
  loadKoffi,
  wideStringBuffer
} from "./kernel32.js";
import { WORKBENCH_DRAIN_BUFFER_BYTES, WorkbenchLogSink } from "./logSink.js";
import { validateSpawnInput } from "./spawnInput.js";
import {
  WAIT_ABANDONED,
  WAIT_FAILED,
  WAIT_OBJECT_0,
  WAIT_TIMEOUT,
  isDrainEofErrorCode
} from "./win32Errors.js";

/** Job object FFI replaces the addon; keep the close-after-idle budget tight. */
const WORKBENCH_PUMP_INTERVAL_MS = 10;
const WORKBENCH_PUMP_ROUND_TIME_MS = 8;
const WORKBENCH_PUMP_ROUND_BYTES = 256 * 1024;
const WORKBENCH_BASIC_ACCOUNTING_SIZE = 48;
const ACTIVE_PROCESSES_OFFSET = 40;
const PIPE_BUFFER_BYTES = 64 * 1024;
const PROC_THREAD_ATTRIBUTE_HANDLE_LIST_SIZE = 3 * 8;

type DrainChannel = {
  stream: "stdout" | "stderr";
  pipe: bigint;
  sink: WorkbenchLogSink;
  done: boolean;
  readonly buffer: Buffer;
};

export type WorkbenchJobMutexAcquisition = { handle: object; abandoned: boolean };

export type WorkbenchJobNativeModule = WorkbenchJobNative & {
  tryAcquireReminderMutex(key: unknown): WorkbenchJobMutexAcquisition | null;
  releaseReminderMutex(handle: unknown): void;
};

function throwWin(what: string): never {
  throw new Error(`${what} failed: ${getKernel32().GetLastError()}`);
}

/**
 * Keeps a per-process registry of reminder mutexes. Handles are strongly
 * referenced here until explicit same-thread release, exactly like the
 * addon's napi reference, so the OS mutex cannot be closed out from under a
 * holder by garbage collection.
 */
type ReminderMutexRecord = { key: string; handle: bigint; ownerThreadId: number; token: object };
const activeReminderMutexes = new Map<string, ReminderMutexRecord>();
const reminderMutexTokens = new Map<object, ReminderMutexRecord>();
// Weak so repeated acquire/release cycles cannot accumulate tokens forever.
const releasedReminderMutexTokens = new WeakSet<object>();
const REMINDER_MUTEX_NAME_PREFIX = "Local\\Vibelution.ReminderSource.v1.";

function tryAcquireReminderMutex(key: unknown): WorkbenchJobMutexAcquisition | null {
  if (typeof key !== "string" || !/^[0-9a-f]{64}$/.test(key)) {
    throw new Error("REMINDER_MUTEX_INVALID");
  }
  if (activeReminderMutexes.has(key)) {
    return null;
  }
  const kernel32 = getKernel32();
  const handle = kernel32.CreateMutexW(null, 0, wideStringBuffer(REMINDER_MUTEX_NAME_PREFIX + key));
  if (isInvalidHandle(handle)) {
    throw new Error("REMINDER_MUTEX_UNAVAILABLE");
  }
  const wait = kernel32.WaitForSingleObject(handle, 0);
  if (wait === WAIT_TIMEOUT) {
    kernel32.CloseHandle(handle);
    return null;
  }
  if (wait !== WAIT_OBJECT_0 && wait !== WAIT_ABANDONED) {
    kernel32.CloseHandle(handle);
    throw new Error("REMINDER_MUTEX_UNAVAILABLE");
  }
  const token: object = {};
  const record: ReminderMutexRecord = { key, handle, ownerThreadId: kernel32.GetCurrentThreadId(), token };
  activeReminderMutexes.set(key, record);
  reminderMutexTokens.set(token, record);
  return { handle: token, abandoned: wait === WAIT_ABANDONED };
}

function releaseReminderMutex(handle: unknown): void {
  if (typeof handle !== "object" || handle === null) {
    throw new Error("REMINDER_MUTEX_INVALID");
  }
  const record = reminderMutexTokens.get(handle);
  if (record === undefined) {
    // A handle this module issued but that was already released stays
    // recognized; anything else never came from here.
    if (releasedReminderMutexTokens.has(handle)) {
      throw new Error("REMINDER_MUTEX_RELEASE_UNAVAILABLE");
    }
    throw new Error("REMINDER_MUTEX_INVALID");
  }
  const kernel32 = getKernel32();
  if (record.handle === 0n || record.ownerThreadId !== kernel32.GetCurrentThreadId()
    || !kernel32.ReleaseMutex(record.handle)) {
    throw new Error("REMINDER_MUTEX_RELEASE_UNAVAILABLE");
  }
  kernel32.CloseHandle(record.handle);
  record.handle = 0n;
  activeReminderMutexes.delete(record.key);
  reminderMutexTokens.delete(record.token);
  releasedReminderMutexTokens.add(record.token);
}

/**
 * The opaque handle callers receive is a bare object pointing at this state
 * through a module-private symbol. The state never references the handle, so
 * dropping the handle makes it collectable even while the pump timer keeps
 * the state alive; the finalizer then runs dispose() exactly like the addon's
 * job_finalize did.
 */
const JOB_STATE = Symbol("workbenchJobState");

const jobHandleRegistry = new FinalizationRegistry((state: WorkbenchJobState) => {
  state.dispose();
});

/** One spawned Job plus its two output channels; owns every OS handle. */
class WorkbenchJobState {
  jobHandle: bigint;
  rootProcess = 0n;
  readonly channels: DrainChannel[];

  private pumpTimer: ReturnType<typeof setInterval> | null = null;

  constructor(jobHandle: bigint, channels: DrainChannel[]) {
    this.jobHandle = jobHandle;
    this.channels = channels;
    // The addon's drain threads started before the child ever resumed.
    this.startPump();
  }

  /** Stops pump timers and closes sink files; idempotent. */
  releaseDrains(): void {
    this.stopPump();
    for (const channel of this.channels) {
      if (channel.pipe !== 0n) {
        try {
          getKernel32().CloseHandle(channel.pipe);
        } catch {
          // The addon ignored pipe close failures during teardown.
        }
        channel.pipe = 0n;
      }
      channel.sink.finish();
      channel.done = true;
    }
  }

  /** job_finalize/job_box_destroy: terminate, close, and stop every timer. */
  dispose(): void {
    try {
      const kernel32 = getKernel32();
      if (this.jobHandle !== 0n) {
        try {
          kernel32.TerminateJobObject(this.jobHandle, 1);
        } catch {
          // The finalizer must not surface job failures.
        }
        try {
          kernel32.CloseHandle(this.jobHandle);
        } catch {
          // Already closed by an explicit close.
        }
        this.jobHandle = 0n;
      }
      if (this.rootProcess !== 0n) {
        try {
          kernel32.CloseHandle(this.rootProcess);
        } catch {
          // Already closed by an explicit close.
        }
        this.rootProcess = 0n;
      }
      this.releaseDrains();
    } catch {
      // GC finalizers must never throw into the runtime.
    }
  }

  private startPump(): void {
    if (this.pumpTimer !== null) return;
    const timer = setInterval(() => {
      try {
        this.pumpOnce();
      } catch {
        // Pump callbacks must never escape into the runtime.
      }
    }, WORKBENCH_PUMP_INTERVAL_MS);
    timer.unref?.();
    this.pumpTimer = timer;
  }

  private stopPump(): void {
    if (this.pumpTimer !== null) {
      clearInterval(this.pumpTimer);
      this.pumpTimer = null;
    }
  }

  /** One bounded pump pass over every unfinished channel. */
  pumpOnce(): void {
    const deadline = Date.now() + WORKBENCH_PUMP_ROUND_TIME_MS;
    for (const channel of this.channels) {
      if (channel.done || channel.pipe === 0n) continue;
      this.pumpChannel(channel, deadline);
    }
    if (this.channels.every((channel) => channel.done)) {
      this.stopPump();
    }
  }

  private pumpChannel(channel: DrainChannel, deadline: number): void {
    const kernel32 = getKernel32();
    const availableBuffer = Buffer.alloc(8);
    const bytesReadBuffer = Buffer.alloc(8);
    let budget = WORKBENCH_PUMP_ROUND_BYTES;
    while (!channel.done && channel.pipe !== 0n && budget > 0) {
      const now = Date.now();
      if (now >= deadline) return;
      channel.sink.prepare();
      if (channel.sink.retryPending) {
        if (now < channel.sink.retryAfter) return;
        if (channel.sink.resume().kind === "rotationRetry") return;
        continue;
      }
      if (now < channel.sink.retryAfter) return;
      if (!kernel32.PeekNamedPipe(channel.pipe, null, 0, null, availableBuffer, null)) {
        this.finishChannel(channel, kernel32.GetLastError());
        return;
      }
      const available = availableBuffer.readUInt32LE(0);
      if (available === 0) return;
      const requested = Math.min(available, WORKBENCH_DRAIN_BUFFER_BYTES, budget);
      if (!kernel32.ReadFile(channel.pipe, channel.buffer, requested, bytesReadBuffer, null)
        || bytesReadBuffer.readUInt32LE(0) === 0) {
        this.finishChannel(channel, kernel32.GetLastError());
        return;
      }
      const read = bytesReadBuffer.readUInt32LE(0);
      budget -= read;
      if (channel.sink.write(channel.buffer.subarray(0, read)).kind === "rotationRetry") return;
    }
  }

  private finishChannel(channel: DrainChannel, rawError: number): void {
    if (!isDrainEofErrorCode(rawError)) {
      channel.sink.recordError(rawError);
    }
    if (channel.pipe !== 0n) {
      try {
        getKernel32().CloseHandle(channel.pipe);
      } catch {
        // The addon ignored read-end close failures at EOF.
      }
      channel.pipe = 0n;
    }
    channel.sink.finish();
    channel.done = true;
  }
}

function drainChannel(stream: "stdout" | "stderr", pipe: bigint, path: string, maxLogBytes: number): DrainChannel {
  return {
    stream,
    pipe,
    sink: new WorkbenchLogSink(path, maxLogBytes),
    done: false,
    buffer: Buffer.alloc(WORKBENCH_DRAIN_BUFFER_BYTES)
  };
}

/** Reads JOBOBJECT_BASIC_ACCOUNTING_INFORMATION.ActiveProcesses. */
function queryActiveProcesses(jobHandle: bigint, what: string): number {
  const kernel32 = getKernel32();
  const accounting = Buffer.alloc(WORKBENCH_BASIC_ACCOUNTING_SIZE);
  if (!kernel32.QueryInformationJobObject(jobHandle, JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION, accounting, accounting.length, null)) {
    throwWin(what);
  }
  return accounting.readUInt32LE(ACTIVE_PROCESSES_OFFSET);
}

function unwrapJob(job: unknown): WorkbenchJobState {
  const state = typeof job === "object" && job !== null
    ? (job as Record<PropertyKey, unknown>)[JOB_STATE]
    : undefined;
  if (!(state instanceof WorkbenchJobState) || state.jobHandle === 0n) {
    throw new Error("workbench job handle is closed");
  }
  return state;
}

function spawnNative(...args: unknown[]): { pid: number; job: WorkbenchJobHandle } {
  if (args.length < 1) {
    throw new Error("spawn input is required");
  }
  const kernel32 = getKernel32();
  const koffi = loadKoffi();
  const validated = validateSpawnInput(args[0]);
  const commandLine = buildCommandLine(validated.executable, validated.arguments);
  const envBlock = buildEnvBlock(validated.env);
  const executableBuffer = wideStringBuffer(validated.executable);
  const commandBuffer = wideStringBuffer(commandLine);
  const cwdBuffer = wideStringBuffer(validated.cwd);
  const maxLogBytes = validated.maxLogBytes;

  // C parity: every handle opened below is closed on any failure path, in
  // reverse order, exactly like the addon's cleanup labels.
  let job = 0n;
  let stdinHandle = 0n;
  let stdoutRead = 0n;
  let stdoutWrite = 0n;
  let stderrRead = 0n;
  let stderrWrite = 0n;
  let attributeMemory: unknown = null;
  let attributeList = 0n;
  try {
    job = kernel32.CreateJobObjectW(null);
    if (isInvalidHandle(job)) throwWin("CreateJobObjectW");
    const limitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
      | (validated.containDescendants ? 0 : JOB_OBJECT_LIMIT_BREAKAWAY_OK);
    const limits = {
      BasicLimitInformation: {
        PerProcessUserTimeLimit: 0n, PerJobUserTimeLimit: 0n, LimitFlags: limitFlags,
        MinimumWorkingSetSize: 0n, MaximumWorkingSetSize: 0n, ActiveProcessLimit: 0,
        Affinity: 0n, PriorityClass: 0, SchedulingClass: 0
      },
      IoInfo: {
        ReadOperationCount: 0n, WriteOperationCount: 0n, OtherOperationCount: 0n,
        ReadTransferCount: 0n, WriteTransferCount: 0n, OtherTransferCount: 0n
      },
      ProcessMemoryLimit: 0n, JobMemoryLimit: 0n, PeakProcessMemoryUsed: 0n, PeakJobMemoryUsed: 0n
    };
    if (!kernel32.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, limits, koffi.sizeof("WORKBENCH_EXTENDED_LIMIT_INFORMATION"))) {
      throwWin("SetInformationJobObject");
    }

    stdinHandle = kernel32.CreateFileW(
      wideStringBuffer("\\\\.\\NUL"), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
      { nLength: 24, lpSecurityDescriptor: null, bInheritHandle: 1 }, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, null
    );
    if (isInvalidHandle(stdinHandle)) throwWin("CreateFileW(stdin)");

    const pipeSecurity = { nLength: 24, lpSecurityDescriptor: null, bInheritHandle: 1 };
    const stdoutReadBuffer = Buffer.alloc(8);
    const stdoutWriteBuffer = Buffer.alloc(8);
    const stderrReadBuffer = Buffer.alloc(8);
    const stderrWriteBuffer = Buffer.alloc(8);
    if (!kernel32.CreatePipe(stdoutReadBuffer, stdoutWriteBuffer, pipeSecurity, PIPE_BUFFER_BYTES)) {
      throwWin("CreatePipe(stdout)");
    }
    stdoutRead = stdoutReadBuffer.readBigUInt64LE(0);
    stdoutWrite = stdoutWriteBuffer.readBigUInt64LE(0);
    if (!kernel32.SetHandleInformation(stdoutRead, HANDLE_FLAG_INHERIT, 0)) {
      throwWin("CreatePipe(stdout)");
    }
    if (!kernel32.CreatePipe(stderrReadBuffer, stderrWriteBuffer, pipeSecurity, PIPE_BUFFER_BYTES)) {
      throwWin("CreatePipe(stderr)");
    }
    stderrRead = stderrReadBuffer.readBigUInt64LE(0);
    stderrWrite = stderrWriteBuffer.readBigUInt64LE(0);
    if (!kernel32.SetHandleInformation(stderrRead, HANDLE_FLAG_INHERIT, 0)) {
      throwWin("CreatePipe(stderr)");
    }

    const attributeSizeBuffer = Buffer.alloc(8);
    kernel32.InitializeProcThreadAttributeList(null, 1, 0, attributeSizeBuffer);
    const attributeSize = Number(attributeSizeBuffer.readBigUInt64LE(0));
    if (attributeSize <= 0) throwWin("InitializeProcThreadAttributeList");
    const memory = koffi.alloc("uint8_t", attributeSize);
    attributeMemory = memory;
    attributeList = typeof memory === "bigint" ? memory : koffi.address(memory);
    if (!kernel32.InitializeProcThreadAttributeList(attributeList, 1, 0, attributeSizeBuffer)) {
      throwWin("InitializeProcThreadAttributeList");
    }
    const inherited = Buffer.alloc(PROC_THREAD_ATTRIBUTE_HANDLE_LIST_SIZE);
    inherited.writeBigUInt64LE(stdinHandle, 0);
    inherited.writeBigUInt64LE(stdoutWrite, 8);
    inherited.writeBigUInt64LE(stderrWrite, 16);
    if (!kernel32.UpdateProcThreadAttribute(
      attributeList, 0, BigInt(PROC_THREAD_ATTRIBUTE_HANDLE_LIST), inherited,
      PROC_THREAD_ATTRIBUTE_HANDLE_LIST_SIZE, null, null
    )) {
      throwWin("UpdateProcThreadAttribute");
    }

    const startupInfo = {
      StartupInfo: {
        cb: koffi.sizeof("WORKBENCH_STARTUPINFOEXW"),
        lpReserved: null, lpDesktop: null, lpTitle: null,
        dwX: 0, dwY: 0, dwXSize: 0, dwYSize: 0, dwXCountChars: 0, dwYCountChars: 0,
        dwFillAttribute: 0, dwFlags: STARTF_USESTDHANDLES,
        wShowWindow: 0, cbReserved2: 0, lpReserved2: null,
        hStdInput: stdinHandle, hStdOutput: stdoutWrite, hStdError: stderrWrite
      },
      lpAttributeList: attributeList
    };
    const creationFlags = CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
      | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT;
    const processInformation = Buffer.alloc(koffi.sizeof("WORKBENCH_PROCESS_INFORMATION"));
    if (!kernel32.CreateProcessW(
      executableBuffer, commandBuffer, null, null, 1, creationFlags,
      envBlock, cwdBuffer, startupInfo, processInformation
    )) {
      throwWin("CreateProcessW");
    }
    const processHandle = processInformation.readBigUInt64LE(0);
    const threadHandle = processInformation.readBigUInt64LE(8);
    const processId = processInformation.readUInt32LE(16);

    if (!kernel32.AssignProcessToJobObject(job, processHandle)) {
      const assignError = kernel32.GetLastError();
      kernel32.TerminateProcess(processHandle, 1);
      kernel32.CloseHandle(threadHandle);
      kernel32.CloseHandle(processHandle);
      throw new Error(`AssignProcessToJobObject failed: ${assignError}`);
    }

    const state = new WorkbenchJobState(job, [
      drainChannel("stdout", stdoutRead, validated.stdoutPath, maxLogBytes),
      drainChannel("stderr", stderrRead, validated.stderrPath, maxLogBytes)
    ]);
    job = 0n;
    stdoutRead = 0n;
    stderrRead = 0n;

    kernel32.CloseHandle(stdoutWrite);
    stdoutWrite = 0n;
    kernel32.CloseHandle(stderrWrite);
    stderrWrite = 0n;
    if (isDWORDFailure(kernel32.ResumeThread(threadHandle))) {
      const resumeError = kernel32.GetLastError();
      kernel32.TerminateJobObject(state.jobHandle, 1);
      kernel32.CloseHandle(threadHandle);
      kernel32.CloseHandle(processHandle);
      state.dispose();
      throw new Error(`ResumeThread failed: ${resumeError}`);
    }
    kernel32.CloseHandle(threadHandle);
    // Preserve the exact root identity after exit; never reopen by reusable PID.
    state.rootProcess = processHandle;
    kernel32.DeleteProcThreadAttributeList(attributeList);
    attributeList = 0n;
    koffi.free(attributeMemory);
    attributeMemory = null;
    kernel32.CloseHandle(stdinHandle);
    stdinHandle = 0n;

    // The handle is the registry target; the state rides along as the held
    // value and gets disposed whenever the handle is collected.
    const jobHandle: WorkbenchJobHandle = { [JOB_STATE]: state };
    jobHandleRegistry.register(jobHandle, state, jobHandle);
    return { pid: processId, job: jobHandle };
  } catch (error) {
    // Reverse-order cleanup of whatever is still open; handed-off handles
    // were zeroed at transfer, mirroring the addon's goto labels.
    if (attributeList !== 0n) {
      try {
        kernel32.DeleteProcThreadAttributeList(attributeList);
      } catch {
        // Best-effort teardown.
      }
    }
    if (attributeMemory !== null) {
      try {
        koffi.free(attributeMemory);
      } catch {
        // Best-effort teardown.
      }
    }
    for (const handle of [stderrWrite, stdoutWrite, stderrRead, stdoutRead, stdinHandle, job]) {
      if (handle !== 0n) {
        try {
          kernel32.CloseHandle(handle);
        } catch {
          // Best-effort teardown.
        }
      }
    }
    throw error;
  }
}

function terminateNative(job: unknown): boolean {
  const box = unwrapJob(job);
  if (!getKernel32().TerminateJobObject(box.jobHandle, 1)) {
    throwWin("TerminateJobObject");
  }
  return true;
}

function activeCountNative(job: unknown): number {
  return queryActiveProcesses(unwrapJob(job).jobHandle, "QueryInformationJobObject");
}

function exitCodeNative(...args: unknown[]): number | null {
  if (args.length < 1) {
    throw new TypeError("workbench job handle is required");
  }
  const box = unwrapJob(args[0]);
  const kernel32 = getKernel32();
  if (box.rootProcess === 0n) {
    throw new Error("workbench root process handle is unavailable");
  }
  const wait = kernel32.WaitForSingleObject(box.rootProcess, 0);
  if (wait === WAIT_TIMEOUT) return null;
  if (wait === WAIT_FAILED) throwWin("WaitForSingleObject(root process)");
  if (wait !== WAIT_OBJECT_0) {
    throw new Error("workbench root process wait returned an unexpected status");
  }
  const codeBuffer = Buffer.alloc(4);
  if (!kernel32.GetExitCodeProcess(box.rootProcess, codeBuffer)) {
    throwWin("GetExitCodeProcess");
  }
  return codeBuffer.readUInt32LE(0);
}

function drainStatusNative(job: unknown): WorkbenchJobDrainStatus {
  const box = unwrapJob(job);
  // Pump synchronously so a just-exited child is complete right away.
  box.pumpOnce();
  return {
    complete: box.channels.every((channel) => channel.done),
    channels: box.channels.map((channel) => ({
      stream: channel.stream,
      complete: channel.done,
      errorCode: channel.sink.errorCode,
      droppedBytes: channel.sink.droppedBytes,
      rotations: channel.sink.rotations
    }))
  };
}

function closeNative(job: unknown): void {
  const box = unwrapJob(job);
  if (queryActiveProcesses(box.jobHandle, "QueryInformationJobObject") !== 0
    || !box.channels.every((channel) => channel.done)) {
    throw new Error("workbench job cannot close until processes and stdout/stderr drains exit");
  }
  const kernel32 = getKernel32();
  if (box.rootProcess !== 0n) {
    if (!kernel32.CloseHandle(box.rootProcess)) throwWin("CloseHandle(root process)");
    box.rootProcess = 0n;
  }
  if (!kernel32.CloseHandle(box.jobHandle)) throwWin("CloseHandle(job)");
  box.jobHandle = 0n;
  box.releaseDrains();
  // Explicitly closed handles must not be disposed a second time later.
  jobHandleRegistry.unregister(job as object);
}

/**
 * Builds the native module: loads koffi once, pins dist/main.js when running
 * as the compiled desktop dist, and returns the addon-compatible surface.
 */
export function createWorkbenchJobNativeModule(): WorkbenchJobNativeModule {
  if (process.platform !== "win32") {
    throw new Error("workbench job objects are only available on Windows");
  }
  getKernel32();
  pinRunningDist(import.meta.url);
  return {
    spawn: spawnNative as WorkbenchJobNative["spawn"],
    terminate: terminateNative,
    activeCount: activeCountNative,
    exitCode: exitCodeNative,
    drainStatus: drainStatusNative,
    close: closeNative,
    tryAcquireReminderMutex,
    releaseReminderMutex
  };
}
