import { spawn, type ChildProcess } from "node:child_process";
import type { WorkbenchJobNative } from "../process/workbenchJob.js";

// The resident host owns a process group separate from Electron and any
// project. Only signal a live, owned group. The launcher unit also owns
// the cgroup, so an unexpected Electron exit cannot orphan a host on msa2.
type LinuxJob = { child: ChildProcess; group: number; retired: boolean };
function alive(job: LinuxJob): boolean {
  if (job.retired) return false;
  try { process.kill(-job.group, 0); return true; }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ESRCH") throw error;
    job.retired = true;
    return false;
  }
}

export const linuxAssistantJob: WorkbenchJobNative = {
  spawn(input) {
    const child = spawn(input.executable, input.arguments, {
      cwd: input.cwd, env: input.env, detached: true, stdio: "ignore",
    });
    child.once("error", () => { /* The host reports spawn failure or exit. */ });
    if (!child.pid || child.pid <= 1) throw new Error("ASSISTANT_SPAWN_INVALID");
    return { pid: child.pid, job: { child, group: child.pid, retired: false } };
  },
  activeCount(handle) { return alive(handle as LinuxJob) ? 1 : 0; },
  exitCode(handle) { return (handle as LinuxJob).child.exitCode; },
  terminate(handle) {
    const job = handle as LinuxJob;
    if (!alive(job)) return true;
    try { return process.kill(-job.group, "SIGKILL"); }
    catch { return !alive(job); }
  },
  // No redirected log pipes. Readiness and lifecycle use the authenticated
  // loopback protocol and the private generation directory.
  drainStatus() { return { complete: true, channels: [] }; },
  close(handle) {
    if (alive(handle as LinuxJob)) throw new Error("ASSISTANT_TERMINATE_UNCONFIRMED");
  },
};
