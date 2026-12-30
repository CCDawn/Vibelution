import { describe, it, expect } from "vitest";
import { linuxAssistantJob as native } from "../src/assistant/linuxAssistantJob.js";

const input = { executable: process.execPath, cwd: process.cwd(), env: {},
  stdoutPath: "", stderrPath: "", containDescendants: true };
describe.skipIf(process.platform !== "linux")("Linux standalone assistant lifecycle", () => {
  it("observes natural exit and drains before retirement", async () => {
    const {job} = native.spawn({...input, arguments: ["-e", "process.exit(7)"]});
    await expect.poll(() => native.activeCount(job)).toBe(0);
    expect(native.exitCode?.(job)).toBe(7);
    expect(native.drainStatus(job).complete).toBe(true);
    native.close(job);
    expect(native.terminate(job)).toBe(true);
  });
  it("can retire one group without touching another host", async () => {
    const start = () => native.spawn({...input, arguments: ["-e","setInterval(()=>{},1000)"]}).job;
    const first = start(), second = start();
    try {
      expect(() => native.close(first)).toThrow();
      expect(native.terminate(first)).toBe(true);
      await expect.poll(() => native.activeCount(first)).toBe(0);
      expect(native.activeCount(second)).toBe(1);
    } finally {
      native.terminate(first);
      native.terminate(second);
    }
    await expect.poll(() => native.activeCount(second)).toBe(0);
    native.close(second);
  });
  it("does not publish a missing interpreter as ready", () => {
    expect(() => native.spawn({...input, executable:"/not/installed/python", arguments:[]})).toThrow();
  });
});
