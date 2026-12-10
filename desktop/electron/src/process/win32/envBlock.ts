/**
 * UTF-16 environment block assembly, ported from build_env_block in the
 * retired workbench_job.node addon (job_object.c). Entry order follows
 * Object.keys, which matches the addon's napi property-name iteration.
 * Values that are not strings (undefined, null, numbers, booleans, objects)
 * are skipped exactly like the addon, whose string conversion failed for
 * them. Unlike the C version there is no 32768-byte truncation.
 */
import type { WorkbenchJobSpawnEnv } from "./spawnInput.js";

export function buildEnvBlock(env: unknown): Buffer {
  if (env === null || env === undefined) {
    // Matches the retired addon's observable behavior, not the C source's
    // "env must be an object" fallback: the pending napi exception wins over
    // the later napi_throw_error. Do not "fix" this back to the C wording.
    throw new TypeError("Cannot convert undefined or null to object");
  }
  const entries: string[] = [];
  // Non-object values fall through: Object.keys matches the addon's property
  // names for primitives too (numbers and booleans yield no entries).
  for (const key of Object.keys(env as WorkbenchJobSpawnEnv)) {
    const value = (env as WorkbenchJobSpawnEnv)[key];
    if (typeof value !== "string") {
      continue;
    }
    entries.push(`${key}=${value}`);
  }
  // A UTF-16 environment block is terminated by an empty wide string.
  return Buffer.from(`${entries.join("\0")}\0\0`, "utf16le");
}
