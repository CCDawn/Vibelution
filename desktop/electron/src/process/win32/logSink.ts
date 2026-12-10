/**
 * Bounded rotating log sink, ported from trim_log_file/move_log_file/
 * prepare_log/rotate_log/write_log_chunk and the drain bookkeeping of the
 * retired workbench_job.node addon (job_object.c). Uses synchronous Node fs
 * calls instead of Win32 file APIs so the pure logic stays testable on any
 * platform; Node errno values are mapped back to the Win32 numbers callers
 * observe through drain status.
 *
 * The C addon retried a conflicting rename three times with a 10 ms sleep on
 * a worker thread. There is no worker thread here and the main thread must
 * not sleep: a conflicting rotation now returns a retry signal and the pump
 * retries on a later tick at least WORKBENCH_ROTATE_RETRY_MS apart, at most
 * WORKBENCH_ROTATE_ATTEMPTS times, before taking the C failure path.
 */
import {
  closeSync,
  fstatSync,
  ftruncateSync,
  openSync,
  readSync,
  renameSync,
  writeSync
} from "node:fs";
import {
  ERROR_SUCCESS,
  ERROR_WRITE_FAULT,
  isRotateRetryErrorCode,
  win32ErrorCodeFromNodeError
} from "./win32Errors.js";

export const WORKBENCH_LOG_MAX_BYTES = 64 * 1024 * 1024;
export const WORKBENCH_LOG_BACKUPS = 3;
export const WORKBENCH_DRAIN_BUFFER_BYTES = 32 * 1024;
export const WORKBENCH_ROTATE_ATTEMPTS = 3;
export const WORKBENCH_ROTATE_RETRY_MS = 10;

export type WorkbenchLogWriteOutcome =
  | { kind: "written" }
  | { kind: "dropped"; bytes: number }
  | { kind: "rotationRetry"; retryAfterMs: number };

type MoveLogFile = (source: string, destination: string) => { ok: boolean; errorCode: number; retry: boolean };

/** trim_log_file: shrink an existing log to its newest maxBytes in place. */
function trimLogFile(path: string, maxBytes: number): { ok: boolean; errorCode: number } {
  let fd: number;
  try {
    fd = openSync(path, "r+");
  } catch (error) {
    const errorCode = win32ErrorCodeFromNodeError(error);
    // A missing historical log is not an error; the addon returned success.
    if (errorCode === 2 || errorCode === 3) return { ok: true, errorCode: ERROR_SUCCESS };
    return { ok: false, errorCode };
  }
  try {
    let size = 0;
    try {
      size = fstatSync(fd).size;
    } catch (error) {
      return { ok: false, errorCode: win32ErrorCodeFromNodeError(error) };
    }
    if (size > maxBytes) {
      const buffer = Buffer.alloc(WORKBENCH_DRAIN_BUFFER_BYTES);
      let offset = 0;
      while (offset < maxBytes) {
        const chunk = Math.min(buffer.length, maxBytes - offset);
        let readCount = 0;
        try {
          readCount = readSync(fd, buffer, 0, chunk, size - maxBytes + offset);
        } catch (error) {
          return { ok: false, errorCode: win32ErrorCodeFromNodeError(error) };
        }
        if (readCount !== chunk) {
          return { ok: false, errorCode: 38 }; // ERROR_HANDLE_EOF
        }
        let writtenOffset = 0;
        while (writtenOffset < chunk) {
          let written = 0;
          try {
            written = writeSync(fd, buffer, writtenOffset, chunk - writtenOffset, offset + writtenOffset);
          } catch (error) {
            return { ok: false, errorCode: win32ErrorCodeFromNodeError(error) };
          }
          if (written === 0) {
            return { ok: false, errorCode: ERROR_WRITE_FAULT };
          }
          writtenOffset += written;
        }
        offset += chunk;
      }
      try {
        ftruncateSync(fd, maxBytes);
      } catch (error) {
        return { ok: false, errorCode: win32ErrorCodeFromNodeError(error) };
      }
    }
    return { ok: true, errorCode: ERROR_SUCCESS };
  } finally {
    try {
      closeSync(fd);
    } catch {
      // The addon ignored close failures while trimming.
    }
  }
}

/** move_log_file with the sharing-conflict classification kept intact. */
export const moveLogFile: MoveLogFile = (source, destination) => {
  try {
    renameSync(source, destination);
    return { ok: true, errorCode: ERROR_SUCCESS, retry: false };
  } catch (error) {
    const errorCode = win32ErrorCodeFromNodeError(error);
    // A vanished source means there is nothing to move; the addon succeeded.
    if (errorCode === 2 || errorCode === 3) return { ok: true, errorCode: ERROR_SUCCESS, retry: false };
    return { ok: false, errorCode, retry: isRotateRetryErrorCode(errorCode) };
  }
};

function backupPath(path: string, index: number): string {
  return `${path}.${index}`;
}

export type WorkbenchLogSinkOptions = {
  /** Test seam; production always uses the real rename. */
  moveFile?: MoveLogFile;
};

/**
 * One bounded log file plus its backups. Mirrors the addon's per-channel
 * drain bookkeeping: errorCode (first failure wins), droppedBytes while the
 * sink is disabled, and rotation count.
 */
export class WorkbenchLogSink {
  errorCode = 0;
  droppedBytes = 0;
  rotations = 0;

  private readonly path: string;
  private readonly maxBytes: number;
  private readonly moveFile: MoveLogFile;
  private fd: number | null = null;
  private fileBytes = 0;
  private prepared = false;
  private disabled = false;
  /** Unwritten tail held across a rotation that is waiting to retry. */
  private pendingTail: Buffer | null = null;
  private rotateAttempts = 0;
  private lastRotateError = 0;
  private retryNotBefore = 0;

  constructor(path: string, maxBytes: number, options: WorkbenchLogSinkOptions = {}) {
    this.path = path;
    this.maxBytes = maxBytes;
    this.moveFile = options.moveFile ?? moveLogFile;
  }

  get sinkDisabled(): boolean {
    return this.disabled;
  }

  get retryPending(): boolean {
    return this.pendingTail !== null;
  }

  get retryAfter(): number {
    return this.retryNotBefore;
  }

  /** prepare_log: converge historical files, then open the sink for append. */
  prepare(): void {
    if (this.prepared) return;
    this.prepared = true;
    for (let index = 0; index <= WORKBENCH_LOG_BACKUPS; index += 1) {
      const trimmed = trimLogFile(index === 0 ? this.path : backupPath(this.path, index), this.maxBytes);
      if (!trimmed.ok) {
        this.recordError(trimmed.errorCode);
        this.disabled = true;
        return;
      }
    }
    try {
      this.fd = openSync(this.path, "a");
    } catch (error) {
      this.recordError(win32ErrorCodeFromNodeError(error));
      this.disabled = true;
      return;
    }
    try {
      const size = fstatSync(this.fd).size;
      this.fileBytes = size < 0 ? 0 : size;
    } catch (error) {
      this.recordError(win32ErrorCodeFromNodeError(error));
      this.closeFile();
      this.disabled = true;
    }
  }

  /** Drops a chunk without writing; the addon did this while disabled. */
  drop(count: number): void {
    if (count > 0) this.droppedBytes += count;
  }

  write(chunk: Buffer): WorkbenchLogWriteOutcome {
    if (this.disabled) {
      this.drop(chunk.length);
      return { kind: "dropped", bytes: chunk.length };
    }
    return this.consume(chunk);
  }

  /** Retries a conflicted rotation and flushes the held tail. */
  resume(): WorkbenchLogWriteOutcome {
    if (this.disabled) {
      const tail = this.pendingTail;
      this.pendingTail = null;
      if (tail === null) return { kind: "dropped", bytes: 0 };
      this.drop(tail.length);
      return { kind: "dropped", bytes: tail.length };
    }
    const tail = this.pendingTail;
    if (tail === null) return { kind: "written" };
    // consume() re-holds the tail itself when the rotation must retry again.
    this.pendingTail = null;
    return this.consume(tail);
  }

  /** Closes the file handle; idempotent and safe after failures. */
  finish(): void {
    this.closeFile();
    this.pendingTail = null;
  }

  /** First error wins, and a zero error means a write fault, as in the addon. */
  recordError(errorCode: number): void {
    if (this.errorCode !== 0) return;
    this.errorCode = errorCode === ERROR_SUCCESS ? ERROR_WRITE_FAULT : errorCode;
  }

  private closeFile(): void {
    if (this.fd === null) return;
    try {
      closeSync(this.fd);
    } catch {
      // The addon ignored sink close failures.
    }
    this.fd = null;
  }

  private consume(chunk: Buffer): WorkbenchLogWriteOutcome {
    let offset = 0;
    while (offset < chunk.length) {
      if (this.fileBytes >= this.maxBytes) {
        const rotation = this.rotate();
        if (rotation === "retry") {
          this.pendingTail = chunk.subarray(offset);
          this.retryNotBefore = Date.now() + WORKBENCH_ROTATE_RETRY_MS;
          return { kind: "rotationRetry", retryAfterMs: WORKBENCH_ROTATE_RETRY_MS };
        }
        if (rotation === "failed") {
          this.recordError(this.lastRotateError);
          const dropped = chunk.length - offset;
          this.drop(dropped);
          this.closeFile();
          this.disabled = true;
          this.pendingTail = null;
          return { kind: "dropped", bytes: dropped };
        }
      }
      let size = chunk.length - offset;
      const available = this.maxBytes - this.fileBytes;
      if (size > available) size = available;
      let writtenTotal = 0;
      try {
        while (writtenTotal < size) {
          const written = writeSync(this.fd!, chunk, offset + writtenTotal, size - writtenTotal, null);
          if (written === 0) {
            this.recordError(ERROR_WRITE_FAULT);
            break;
          }
          writtenTotal += written;
        }
      } catch (error) {
        this.recordError(win32ErrorCodeFromNodeError(error));
      }
      if (writtenTotal < size) {
        const dropped = chunk.length - offset - writtenTotal;
        this.drop(dropped);
        this.closeFile();
        this.disabled = true;
        this.pendingTail = null;
        return { kind: "dropped", bytes: dropped };
      }
      offset += size;
      this.fileBytes += size;
    }
    return { kind: "written" };
  }

  private rotate(): "ok" | "retry" | "failed" {
    this.closeFile();
    for (let index = WORKBENCH_LOG_BACKUPS - 1; index >= 1; index -= 1) {
      const moved = this.moveFile(backupPath(this.path, index), backupPath(this.path, index + 1));
      if (moved.retry && !moved.ok) return this.noteRotateRetry(moved.errorCode);
      if (!moved.ok) return this.noteRotateFailure(moved.errorCode);
    }
    const firstBackup = this.moveFile(this.path, backupPath(this.path, 1));
    if (firstBackup.retry && !firstBackup.ok) return this.noteRotateRetry(firstBackup.errorCode);
    if (!firstBackup.ok) return this.noteRotateFailure(firstBackup.errorCode);
    try {
      this.fd = openSync(this.path, "w");
    } catch (error) {
      return this.noteRotateFailure(win32ErrorCodeFromNodeError(error));
    }
    this.fileBytes = 0;
    this.rotateAttempts = 0;
    this.lastRotateError = 0;
    this.retryNotBefore = 0;
    this.rotations += 1;
    return "ok";
  }

  private noteRotateRetry(errorCode: number): "retry" | "failed" {
    this.rotateAttempts += 1;
    this.lastRotateError = errorCode;
    if (this.rotateAttempts >= WORKBENCH_ROTATE_ATTEMPTS) {
      // Exhausted the budget the addon spent sleeping inside move_log_file.
      return "failed";
    }
    return "retry";
  }

  private noteRotateFailure(errorCode: number): "failed" {
    this.rotateAttempts = WORKBENCH_ROTATE_ATTEMPTS;
    this.lastRotateError = errorCode;
    return "failed";
  }
}
