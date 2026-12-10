/**
 * Win32 error code constants mirrored from the retired workbench_job.node
 * addon (native/workbench-job/job_object.c). Error numbers are part of the
 * observable contract: spawn failure messages and drain channel status both
 * surface them verbatim.
 */
export const ERROR_SUCCESS = 0;
export const ERROR_FILE_NOT_FOUND = 2;
export const ERROR_PATH_NOT_FOUND = 3;
export const ERROR_TOO_MANY_OPEN_FILES = 4;
export const ERROR_ACCESS_DENIED = 5;
export const ERROR_INVALID_HANDLE = 6;
export const ERROR_NOT_ENOUGH_MEMORY = 8;
export const ERROR_NOT_SAME_DEVICE = 17;
export const ERROR_WRITE_FAULT = 29;
export const ERROR_SHARING_VIOLATION = 32;
export const ERROR_LOCK_VIOLATION = 33;
export const ERROR_HANDLE_EOF = 38;
export const ERROR_GEN_FAILURE = 31;
export const ERROR_FILE_EXISTS = 80;
export const ERROR_INVALID_PARAMETER = 87;
export const ERROR_DISK_FULL = 112;
export const ERROR_DIR_NOT_EMPTY = 145;
export const ERROR_BUSY = 170;
export const ERROR_BROKEN_PIPE = 109;
export const ERROR_NO_DATA = 232;
export const ERROR_OPERATION_ABORTED = 995;

export const WAIT_OBJECT_0 = 0;
export const WAIT_ABANDONED = 128;
export const WAIT_TIMEOUT = 258;
export const WAIT_FAILED = 4294967295;

/** Pipe read errors the C addon treated as a normal end of stream. */
export const DRAIN_EOF_ERROR_CODES = [
  ERROR_BROKEN_PIPE,
  ERROR_NO_DATA,
  ERROR_OPERATION_ABORTED
] as const;

/**
 * move_log_file retried these sharing conflicts with a short backoff; the
 * main-thread pump keeps the same retriable set and retries on later ticks.
 */
export const ROTATE_RETRY_ERROR_CODES = [
  ERROR_SHARING_VIOLATION,
  ERROR_LOCK_VIOLATION,
  ERROR_ACCESS_DENIED,
  ERROR_BUSY
] as const;

const NODE_TO_WIN32: Record<string, number> = {
  ENOENT: ERROR_FILE_NOT_FOUND,
  ENOTDIR: ERROR_PATH_NOT_FOUND,
  EACCES: ERROR_ACCESS_DENIED,
  // Windows renames blocked by an open handle surface as EPERM; the C addon
  // saw the raw ERROR_LOCK_VIOLATION and retried those.
  EPERM: ERROR_LOCK_VIOLATION,
  EBUSY: ERROR_SHARING_VIOLATION,
  ENOMEM: ERROR_NOT_ENOUGH_MEMORY,
  EMFILE: ERROR_TOO_MANY_OPEN_FILES,
  ENOSPC: ERROR_DISK_FULL,
  EIO: ERROR_WRITE_FAULT,
  EBADF: ERROR_INVALID_HANDLE,
  EINVAL: ERROR_INVALID_PARAMETER,
  EXDEV: ERROR_NOT_SAME_DEVICE,
  ENOTEMPTY: ERROR_DIR_NOT_EMPTY,
  EEXIST: ERROR_FILE_EXISTS
};

/** Best-effort mapping from a Node errno to the Win32 numbers callers see. */
export function win32ErrorCodeFromNodeError(error: unknown): number {
  const code = (error as NodeJS.ErrnoException | null)?.code;
  if (typeof code === "string") {
    const mapped = NODE_TO_WIN32[code];
    if (mapped !== undefined) return mapped;
  }
  return ERROR_GEN_FAILURE;
}

export function isRotateRetryErrorCode(errorCode: number): boolean {
  return (ROTATE_RETRY_ERROR_CODES as readonly number[]).includes(errorCode);
}

export function isDrainEofErrorCode(errorCode: number): boolean {
  return (DRAIN_EOF_ERROR_CODES as readonly number[]).includes(errorCode);
}
