/**
 * kernel32 bindings for the workbench job FFI, replacing the retired
 * workbench_job.node addon (native/workbench-job/job_object.c). koffi is
 * loaded lazily through a CJS require because the job API is synchronous and
 * the loader must stay importable on every platform; nothing at module scope
 * touches koffi or Windows.
 */
import { createRequire } from "node:module";
import type koffiDefault from "koffi";
import type { LibraryHandle } from "koffi";

type KoffiModule = typeof koffiDefault;

/** Job limit flags. */
export const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000;
// Neighbors on the same job-limit flag word, verified against Windows
// metadata — do not "fix" BREAKAWAY_OK to either of them:
// JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x400,
// JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x1000.
export const JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x800;
/** QueryInformationJobObject/SetInformationJobObject info classes. */
export const JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1;
export const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9;
/** STARTUPINFOW.dwFlags. */
export const STARTF_USESTDHANDLES = 0x100;
/** CreateProcessW creation flags; the no-console combination is contractual. */
export const CREATE_SUSPENDED = 0x4;
export const CREATE_NO_WINDOW = 0x8000000;
export const CREATE_NEW_PROCESS_GROUP = 0x200;
export const CREATE_UNICODE_ENVIRONMENT = 0x400;
export const EXTENDED_STARTUPINFO_PRESENT = 0x80000;
/** PROC_THREAD_ATTRIBUTE_HANDLE_LIST. */
export const PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x20002;
/** HANDLE_FLAG_INHERIT for SetHandleInformation. */
export const HANDLE_FLAG_INHERIT = 0x1;
/** CreateFileW desired access and share modes. */
export const GENERIC_READ = 0x80000000;
export const GENERIC_WRITE = 0x40000000;
export const FILE_SHARE_READ = 0x1;
export const FILE_SHARE_WRITE = 0x2;
export const FILE_SHARE_DELETE = 0x4;
/** CreateFileW disposition and attributes. */
export const OPEN_EXISTING = 3;
export const FILE_ATTRIBUTE_NORMAL = 0x80;

const INVALID_HANDLE_VALUE = (1n << 64n) - 1n;
const DWORD_FAILURE = 4294967295;

let cachedKoffi: KoffiModule | null = null;
let cachedBindings: Kernel32 | null = null;

/** Normalizes koffi's small-number/bigint handle decoding to BigInt. */
export function normalizeHandle(value: unknown): bigint {
  if (typeof value === "bigint") return value;
  return BigInt(Number(value));
}

export function isInvalidHandle(handle: bigint): boolean {
  return handle === 0n || handle === INVALID_HANDLE_VALUE || handle === -1n;
}

export function isDWORDFailure(value: number): boolean {
  return value === DWORD_FAILURE;
}

/** Encodes a JS string as a NUL-terminated UTF-16LE buffer. */
export function wideStringBuffer(text: string): Buffer {
  const buffer = Buffer.alloc(Buffer.byteLength(text, "utf16le") + 2);
  buffer.write(text, 0, "utf16le");
  return buffer;
}

/**
 * Loads the koffi runtime on first use, converting the predictable failure
 * modes into actionable setup guidance instead of raw module errors.
 */
export function loadKoffi(): KoffiModule {
  if (cachedKoffi !== null) return cachedKoffi;
  const requireKoffi = createRequire(import.meta.url);
  let loaded: KoffiModule;
  try {
    loaded = requireKoffi("koffi") as KoffiModule;
  } catch (error) {
    const code = (error as NodeJS.ErrnoException | null)?.code;
    if (code === "ERR_DLOPEN_FAILED") {
      throw new Error(
        "workbench job FFI (koffi) platform binary could not be loaded; reinstall dependencies in desktop/electron without --omit=optional"
      );
    }
    if (code === "MODULE_NOT_FOUND") {
      throw new Error("workbench job FFI (koffi) is not installed; run npm install in desktop/electron");
    }
    throw error;
  }
  cachedKoffi = loaded;
  return loaded;
}

/**
 * Test seam: substitutes a fake koffi runtime (or null to restore the real
 * one) and invalidates the bindings cache, so binding-count behavior can be
 * asserted without Windows.
 */
export function __setKoffiForTests(fake: KoffiModule | null): void {
  cachedKoffi = fake;
  cachedBindings = null;
}

export type Kernel32 = {
  GetLastError(): number;
  CreateJobObjectW(name: null): bigint;
  SetInformationJobObject(job: bigint, infoClass: number, limits: unknown, size: number): boolean;
  QueryInformationJobObject(job: bigint, infoClass: number, out: Buffer, size: number, returnLength: null): boolean;
  TerminateJobObject(job: bigint, exitCode: number): boolean;
  TerminateProcess(process: bigint, exitCode: number): boolean;
  CreateProcessW(
    applicationName: Buffer,
    commandLine: Buffer,
    processAttributes: null,
    threadAttributes: null,
    inheritHandles: number,
    creationFlags: number,
    environment: Buffer,
    currentDirectory: Buffer,
    startupInfo: unknown,
    processInformation: Buffer
  ): boolean;
  AssignProcessToJobObject(job: bigint, process: bigint): boolean;
  ResumeThread(thread: bigint): number;
  CloseHandle(handle: bigint): boolean;
  WaitForSingleObject(handle: bigint, milliseconds: number): number;
  GetExitCodeProcess(process: bigint, out: Buffer): boolean;
  CreatePipe(outRead: Buffer, outWrite: Buffer, security: unknown, size: number): boolean;
  SetHandleInformation(handle: bigint, mask: number, flags: number): boolean;
  CreateFileW(
    path: Buffer,
    access: number,
    share: number,
    security: unknown,
    disposition: number,
    attributes: number,
    template: null
  ): bigint;
  ReadFile(file: bigint, buffer: Buffer, count: number, outRead: Buffer, overlapped: null): boolean;
  PeekNamedPipe(
    pipe: bigint,
    buffer: null,
    size: number,
    outRead: null,
    outAvailable: Buffer,
    outLeft: null
  ): boolean;
  CreateMutexW(security: null, initialOwner: number, name: Buffer): bigint;
  ReleaseMutex(handle: bigint): boolean;
  GetCurrentThreadId(): number;
  InitializeProcThreadAttributeList(list: null | bigint, count: number, flags: number, outSize: Buffer): boolean;
  UpdateProcThreadAttribute(
    list: bigint,
    flags: number,
    attribute: bigint,
    value: Buffer,
    size: number,
    previous: null,
    out: null
  ): boolean;
  DeleteProcThreadAttributeList(list: bigint): void;
  free(memory: unknown): void;
};

/**
 * Declares a named koffi struct once. Fresh module instances in tests share
 * the same koffi runtime, so an identical redeclaration must not throw.
 */
function declareStruct(koffi: KoffiModule, name: string, definition: Record<string, string>): void {
  try {
    koffi.sizeof(name);
    return;
  } catch {
    koffi.struct(name, definition);
  }
}

export function getKernel32(): Kernel32 {
  if (cachedBindings !== null) return cachedBindings;
  const koffi = loadKoffi();
  const kernel32: LibraryHandle = koffi.load("kernel32.dll");

  declareStruct(koffi, "WORKBENCH_SECURITY_ATTRIBUTES", {
    nLength: "uint32_t",
    lpSecurityDescriptor: "void *",
    bInheritHandle: "int32_t"
  });
  declareStruct(koffi, "WORKBENCH_STARTUPINFOW", {
    cb: "uint32_t",
    lpReserved: "void *",
    lpDesktop: "void *",
    lpTitle: "void *",
    dwX: "uint32_t",
    dwY: "uint32_t",
    dwXSize: "uint32_t",
    dwYSize: "uint32_t",
    dwXCountChars: "uint32_t",
    dwYCountChars: "uint32_t",
    dwFillAttribute: "uint32_t",
    dwFlags: "uint32_t",
    wShowWindow: "uint16_t",
    cbReserved2: "uint16_t",
    lpReserved2: "void *",
    hStdInput: "uint64_t",
    hStdOutput: "uint64_t",
    hStdError: "uint64_t"
  });
  declareStruct(koffi, "WORKBENCH_STARTUPINFOEXW", {
    StartupInfo: "WORKBENCH_STARTUPINFOW",
    lpAttributeList: "void *"
  });
  declareStruct(koffi, "WORKBENCH_PROCESS_INFORMATION", {
    hProcess: "uint64_t",
    hThread: "uint64_t",
    dwProcessId: "uint32_t",
    dwThreadId: "uint32_t"
  });
  declareStruct(koffi, "WORKBENCH_BASIC_ACCOUNTING_INFORMATION", {
    TotalUserTime: "int64_t",
    TotalKernelTime: "int64_t",
    TotalThisPeriodDeltaUserTime: "int64_t",
    TotalThisPeriodDeltaKernelTime: "int64_t",
    TotalPageFaultCount: "uint32_t",
    TotalProcesses: "uint32_t",
    ActiveProcesses: "uint32_t",
    TotalTerminatedProcesses: "uint32_t"
  });
  declareStruct(koffi, "WORKBENCH_IO_COUNTERS", {
    ReadOperationCount: "uint64_t",
    WriteOperationCount: "uint64_t",
    OtherOperationCount: "uint64_t",
    ReadTransferCount: "uint64_t",
    WriteTransferCount: "uint64_t",
    OtherTransferCount: "uint64_t"
  });
  declareStruct(koffi, "WORKBENCH_BASIC_LIMIT_INFORMATION", {
    PerProcessUserTimeLimit: "int64_t",
    PerJobUserTimeLimit: "int64_t",
    LimitFlags: "uint32_t",
    MinimumWorkingSetSize: "uint64_t",
    MaximumWorkingSetSize: "uint64_t",
    ActiveProcessLimit: "uint32_t",
    Affinity: "uint64_t",
    PriorityClass: "uint32_t",
    SchedulingClass: "uint32_t"
  });
  declareStruct(koffi, "WORKBENCH_EXTENDED_LIMIT_INFORMATION", {
    BasicLimitInformation: "WORKBENCH_BASIC_LIMIT_INFORMATION",
    IoInfo: "WORKBENCH_IO_COUNTERS",
    ProcessMemoryLimit: "uint64_t",
    JobMemoryLimit: "uint64_t",
    PeakProcessMemoryUsed: "uint64_t",
    PeakJobMemoryUsed: "uint64_t"
  });

  const expectedSizes: Array<[string, number]> = [
    ["WORKBENCH_STARTUPINFOEXW", 112],
    ["WORKBENCH_PROCESS_INFORMATION", 24],
    ["WORKBENCH_SECURITY_ATTRIBUTES", 24],
    ["WORKBENCH_EXTENDED_LIMIT_INFORMATION", 144],
    ["WORKBENCH_BASIC_ACCOUNTING_INFORMATION", 48]
  ];
  for (const [name, expected] of expectedSizes) {
    const actual = koffi.sizeof(name);
    if (actual !== expected) {
      throw new Error(`workbench job FFI struct layout mismatch for ${name}: expected ${expected} bytes, got ${actual}`);
    }
  }

  // Every binding is declared exactly once. Re-declaring on each call would
  // churn allocations on the 10 ms output pump and, worse, let koffi's
  // declaration step call into system APIs between a failed call and the
  // GetLastError read, clobbering the thread's last-error code.
  const func = (name: string, result: string, args: string[]): ((...fnArgs: unknown[]) => unknown) =>
    kernel32.func("__stdcall", name, result, args);

  const raw = {
    GetLastError: func("GetLastError", "uint32_t", []),
    CreateJobObjectW: func("CreateJobObjectW", "void *", ["void *", "void *"]),
    SetInformationJobObject: func("SetInformationJobObject", "int32_t", ["void *", "int32_t", "WORKBENCH_EXTENDED_LIMIT_INFORMATION *", "uint32_t"]),
    QueryInformationJobObject: func("QueryInformationJobObject", "int32_t", ["void *", "int32_t", "void *", "uint32_t", "void *"]),
    TerminateJobObject: func("TerminateJobObject", "int32_t", ["void *", "uint32_t"]),
    TerminateProcess: func("TerminateProcess", "int32_t", ["void *", "uint32_t"]),
    CreateProcessW: func("CreateProcessW", "int32_t", ["void *", "void *", "void *", "void *", "int32_t", "uint32_t", "void *", "void *", "WORKBENCH_STARTUPINFOEXW *", "WORKBENCH_PROCESS_INFORMATION *"]),
    AssignProcessToJobObject: func("AssignProcessToJobObject", "int32_t", ["void *", "void *"]),
    ResumeThread: func("ResumeThread", "uint32_t", ["void *"]),
    CloseHandle: func("CloseHandle", "int32_t", ["void *"]),
    WaitForSingleObject: func("WaitForSingleObject", "uint32_t", ["void *", "uint32_t"]),
    GetExitCodeProcess: func("GetExitCodeProcess", "int32_t", ["void *", "void *"]),
    CreatePipe: func("CreatePipe", "int32_t", ["void **", "void **", "WORKBENCH_SECURITY_ATTRIBUTES *", "uint32_t"]),
    SetHandleInformation: func("SetHandleInformation", "int32_t", ["void *", "uint32_t", "uint32_t"]),
    CreateFileW: func("CreateFileW", "void *", ["void *", "uint32_t", "uint32_t", "WORKBENCH_SECURITY_ATTRIBUTES *", "uint32_t", "uint32_t", "void *"]),
    ReadFile: func("ReadFile", "int32_t", ["void *", "void *", "uint32_t", "void *", "void *"]),
    PeekNamedPipe: func("PeekNamedPipe", "int32_t", ["void *", "void *", "uint32_t", "void *", "void *", "void *"]),
    CreateMutexW: func("CreateMutexW", "void *", ["void *", "int32_t", "void *"]),
    ReleaseMutex: func("ReleaseMutex", "int32_t", ["void *"]),
    GetCurrentThreadId: func("GetCurrentThreadId", "uint32_t", []),
    InitializeProcThreadAttributeList: func("InitializeProcThreadAttributeList", "int32_t", ["void *", "int32_t", "uint32_t", "void **"]),
    UpdateProcThreadAttribute: func("UpdateProcThreadAttribute", "int32_t", ["void *", "uint32_t", "uint64_t", "void *", "uint64_t", "void *", "void *"]),
    DeleteProcThreadAttributeList: func("DeleteProcThreadAttributeList", "void", ["void *"])
  };

  cachedBindings = {
    GetLastError: () => Number(raw.GetLastError()),
    CreateJobObjectW: (name) => normalizeHandle(raw.CreateJobObjectW(null, name)),
    SetInformationJobObject: (job, infoClass, limits, size) => raw.SetInformationJobObject(job, infoClass, limits, size) !== 0,
    QueryInformationJobObject: (job, infoClass, out, size, returnLength) =>
      raw.QueryInformationJobObject(job, infoClass, out, size, returnLength) !== 0,
    TerminateJobObject: (job, exitCode) => raw.TerminateJobObject(job, exitCode) !== 0,
    TerminateProcess: (process, exitCode) => raw.TerminateProcess(process, exitCode) !== 0,
    CreateProcessW: (applicationName, commandLine, processAttributes, threadAttributes, inheritHandles, creationFlags, environment, currentDirectory, startupInfo, processInformation) =>
      raw.CreateProcessW(applicationName, commandLine, processAttributes, threadAttributes, inheritHandles, creationFlags, environment, currentDirectory, startupInfo, processInformation) !== 0,
    AssignProcessToJobObject: (job, process) => raw.AssignProcessToJobObject(job, process) !== 0,
    ResumeThread: (thread) => Number(raw.ResumeThread(thread)),
    CloseHandle: (handle) => raw.CloseHandle(handle) !== 0,
    WaitForSingleObject: (handle, milliseconds) => Number(raw.WaitForSingleObject(handle, milliseconds)),
    GetExitCodeProcess: (process, out) => raw.GetExitCodeProcess(process, out) !== 0,
    CreatePipe: (outRead, outWrite, security, size) => raw.CreatePipe(outRead, outWrite, security, size) !== 0,
    SetHandleInformation: (handle, mask, flags) => raw.SetHandleInformation(handle, mask, flags) !== 0,
    CreateFileW: (path, access, share, security, disposition, attributes, template) =>
      normalizeHandle(raw.CreateFileW(path, access, share, security, disposition, attributes, template)),
    ReadFile: (file, buffer, count, outRead, overlapped) => raw.ReadFile(file, buffer, count, outRead, overlapped) !== 0,
    PeekNamedPipe: (pipe, buffer, size, outRead, outAvailable, outLeft) =>
      raw.PeekNamedPipe(pipe, buffer, size, outRead, outAvailable, outLeft) !== 0,
    CreateMutexW: (security, initialOwner, name) => normalizeHandle(raw.CreateMutexW(security, initialOwner, name)),
    ReleaseMutex: (handle) => raw.ReleaseMutex(handle) !== 0,
    GetCurrentThreadId: () => Number(raw.GetCurrentThreadId()),
    InitializeProcThreadAttributeList: (list, count, flags, outSize) =>
      raw.InitializeProcThreadAttributeList(list, count, flags, outSize) !== 0,
    UpdateProcThreadAttribute: (list, flags, attribute, value, size, previous, out) =>
      raw.UpdateProcThreadAttribute(list, flags, attribute, value, size, previous, out) !== 0,
    DeleteProcThreadAttributeList: (list) => raw.DeleteProcThreadAttributeList(list),
    free: (memory) => koffi.free(memory)
  };
  return cachedBindings;
}

/** Opens a read handle that keeps other writers out; used to pin dist/main.js. */
export function openSharedReadHandle(path: string): bigint {
  const kernel32 = getKernel32();
  return kernel32.CreateFileW(wideStringBuffer(path), GENERIC_READ, FILE_SHARE_READ, null, OPEN_EXISTING, 0, null);
}
