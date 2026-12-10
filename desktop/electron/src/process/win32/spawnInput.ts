/**
 * Spawn input validation, ported from object_string/optional_log_max_bytes
 * and the inline containDescendants check in the retired workbench_job.node
 * addon (job_object.c). Check order and error texts are part of the contract
 * and must stay aligned with the C addon.
 */

export const WORKBENCH_LOG_MAX_BYTES = 64 * 1024 * 1024;
export const WORKBENCH_DRAIN_BUFFER_BYTES = 32 * 1024;
const WORKBENCH_LOG_MAX_BYTES_LIMIT = 1024 * 1024 * 1024;

export type WorkbenchJobSpawnEnv = Record<string, string | undefined>;

export type ValidatedWorkbenchJobSpawn = {
  executable: string;
  arguments: unknown;
  cwd: string;
  env: unknown;
  stdoutPath: string;
  stderrPath: string;
  maxLogBytes: number;
  containDescendants: boolean;
};

type SpawnInputLike = Record<string, unknown>;

/**
 * Reads a required string field. A property access that itself throws is
 * reported as a missing field, mirroring the addon's failed property lookup;
 * primitive inputs simply have no such property, matching the addon.
 */
function objectString(input: SpawnInputLike, name: string): string {
  let value: unknown;
  try {
    value = input[name];
  } catch {
    throw new Error("missing spawn field");
  }
  if (typeof value !== "string") {
    throw new Error("spawn field is not a string");
  }
  return value;
}

function optionalLogMaxBytes(input: SpawnInputLike): number {
  let present = false;
  let value: unknown;
  try {
    present = "maxLogBytes" in input;
    if (present) value = input.maxLogBytes;
  } catch {
    throw new TypeError("maxLogBytes must be a number between 32 KiB and 1 GiB");
  }
  if (!present) {
    return WORKBENCH_LOG_MAX_BYTES;
  }
  if (typeof value !== "number" || Number.isNaN(value)
    || value < WORKBENCH_DRAIN_BUFFER_BYTES || value > WORKBENCH_LOG_MAX_BYTES_LIMIT) {
    throw new TypeError("maxLogBytes must be a number between 32 KiB and 1 GiB");
  }
  // The addon cast the double through ULONGLONG, truncating fractions.
  return Math.trunc(value);
}

function containDescendantsFlag(input: SpawnInputLike): boolean {
  let value: unknown;
  try {
    if (!("containDescendants" in input)) {
      return false;
    }
    value = input.containDescendants;
  } catch {
    // A throwing getter fails the property read like the addon's lookup.
    throw new TypeError("containDescendants must be a boolean");
  }
  if (typeof value !== "boolean") {
    throw new TypeError("containDescendants must be a boolean");
  }
  return value;
}

export function validateSpawnInput(input: unknown): ValidatedWorkbenchJobSpawn {
  if (input === null || input === undefined) {
    // Matches the retired addon's observable behavior, not the C source's
    // fallback text: the pending napi exception wins over the later
    // napi_throw_error, so callers saw this TypeError, not "missing spawn
    // field". Do not "fix" this back to the C wording.
    throw new TypeError("Cannot convert undefined or null to object");
  }
  const record = input as SpawnInputLike;
  const executable = objectString(record, "executable");
  const cwd = objectString(record, "cwd");
  const stdoutPath = objectString(record, "stdoutPath");
  const stderrPath = objectString(record, "stderrPath");
  let args: unknown;
  let env: unknown;
  try {
    args = record.arguments;
    env = record.env;
  } catch {
    throw new Error("spawn input is incomplete");
  }
  const maxLogBytes = optionalLogMaxBytes(record);
  const containDescendants = containDescendantsFlag(record);
  return { executable, arguments: args, cwd, env, stdoutPath, stderrPath, maxLogBytes, containDescendants };
}
