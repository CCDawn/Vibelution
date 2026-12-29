import { isAbsolute } from "node:path";
import { parentPort, workerData } from "node:worker_threads";
import { sha256DirectoryTree } from "../packaging/frontendBundle.js";

if (!parentPort) throw new Error("ASSISTANT_PAYLOAD_HASH_FAILED");
try {
  if (typeof workerData !== "string" || !isAbsolute(workerData)) throw new Error("invalid root");
  const port = parentPort;
  let files = 0;
  const sha256 = sha256DirectoryTree(workerData, () => {
    if (++files % 64 === 0) port.postMessage({ files });
  });
  port.postMessage({ ok: true, sha256 });
} catch {
  // Never serialize native filesystem errors, package paths, or environment values.
  parentPort.postMessage({ ok: false });
}
