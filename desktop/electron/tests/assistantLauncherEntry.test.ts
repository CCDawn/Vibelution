import { describe, expect, it, vi } from "vitest";
import { createAssistantLauncherEntry } from "../src/assistant/launcherEntry.js";

describe("Resident assistant Launcher entry", () => {
  it("opens directly without selecting or connecting a project", async () => {
    const present = vi.fn(async () => undefined);
    const open = createAssistantLauncherEntry({ isQuitting: () => false, present });
    await expect(open()).resolves.toEqual({ opened: true });
    expect(present).toHaveBeenCalledOnce();
  });
  it("coalesces concurrent clicks and retries after failure", async () => {
    let finish!: () => void;
    const present = vi.fn().mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve; }))
      .mockRejectedValueOnce(new Error("unavailable")).mockResolvedValue(undefined);
    const open = createAssistantLauncherEntry({ isQuitting: () => false, present });
    const first = open(); expect(open()).toBe(first); finish();
    await expect(first).resolves.toEqual({ opened: true });
    await expect(open()).rejects.toThrow("unavailable");
    await expect(open()).resolves.toEqual({ opened: true });
    expect(present).toHaveBeenCalledTimes(3);
  });
  it("does not present during shutdown", async () => {
    const present = vi.fn(async () => undefined);
    const open = createAssistantLauncherEntry({ isQuitting: () => true, present });
    await expect(open()).resolves.toEqual({ opened: false });
    expect(present).not.toHaveBeenCalled();
  });
  it("serializes normal and fixed model-connection opens so neither target is swallowed", async () => {
    let finishNormal!: () => void;
    let finishModel!: () => void;
    const present = vi.fn()
      .mockImplementationOnce(() => new Promise<void>(resolve => { finishNormal = resolve; }))
      .mockResolvedValue(undefined);
    const presentModelConnection = vi.fn(() => new Promise<void>(resolve => { finishModel = resolve; }));
    const open = createAssistantLauncherEntry({ isQuitting: () => false, present, presentModelConnection });
    const normal = open();
    const model = open("modelConnection");
    const coalescedModel = open("modelConnection");
    expect(coalescedModel).toBe(model);
    expect(presentModelConnection).not.toHaveBeenCalled();
    finishNormal();
    await expect(normal).resolves.toEqual({ opened: true });
    expect(presentModelConnection).toHaveBeenCalledOnce();
    const normalAgain = open();
    expect(present).toHaveBeenCalledTimes(1);
    finishModel();
    await expect(model).resolves.toEqual({ opened: true });
    await expect(normalAgain).resolves.toEqual({ opened: true });
    expect(present).toHaveBeenCalledTimes(2);
    expect(presentModelConnection).toHaveBeenCalledTimes(1);
  });
  it("keeps a queued destination after failure and restores later opens", async () => {
    const present = vi.fn().mockRejectedValueOnce(new Error("unavailable")).mockResolvedValue(undefined);
    const presentModelConnection = vi.fn(async () => undefined);
    const open = createAssistantLauncherEntry({ isQuitting: () => false, present, presentModelConnection });
    const normal = open();
    const model = open("modelConnection");
    await expect(normal).rejects.toThrow("unavailable");
    await expect(model).resolves.toEqual({ opened: true });
    expect(presentModelConnection).toHaveBeenCalledOnce();
    await expect(open()).resolves.toEqual({ opened: true });
    expect(present).toHaveBeenCalledTimes(2);
  });
  it("fails closed for a fixed model destination without falling back to a normal open", async () => {
    const present = vi.fn(async () => undefined);
    const open = createAssistantLauncherEntry({ isQuitting: () => false, present });
    await expect(open("modelConnection")).rejects.toThrow("ASSISTANT_LAUNCHER_UNAVAILABLE");
    expect(present).not.toHaveBeenCalled();
    await expect(open()).resolves.toEqual({ opened: true });
  });
  it("serializes conversation, projects, model and legacy opens on their fixed callbacks", async () => {
    let finishConversation!: () => void;
    const presentConversation = vi.fn()
      .mockImplementationOnce(() => new Promise<void>(resolve => { finishConversation = resolve; }))
      .mockResolvedValue(undefined);
    const presentProjects = vi.fn(async () => undefined);
    const presentModelConnection = vi.fn(async () => undefined);
    const present = vi.fn(async () => undefined);
    const open = createAssistantLauncherEntry({ isQuitting: () => false, present,
      presentConversation, presentProjects, presentModelConnection });
    const conversation = open("conversation");
    const projects = open("projects");
    const model = open("modelConnection");
    const legacy = open();
    expect(presentConversation).toHaveBeenCalledOnce();
    expect(presentProjects).not.toHaveBeenCalled();
    expect(presentModelConnection).not.toHaveBeenCalled();
    expect(present).not.toHaveBeenCalled();
    finishConversation();
    await expect(Promise.all([conversation, projects, model, legacy])).resolves.toEqual([
      { opened: true }, { opened: true }, { opened: true }, { opened: true },
    ]);
    expect(presentConversation).toHaveBeenCalledExactlyOnceWith();
    expect(presentProjects).toHaveBeenCalledExactlyOnceWith();
    expect(presentModelConnection).toHaveBeenCalledExactlyOnceWith();
    expect(present).toHaveBeenCalledExactlyOnceWith();
  });
  it.each(["conversation", "projects"] as const)("fails closed when the fixed %s callback is absent", async target => {
    const present = vi.fn(async () => undefined);
    const open = createAssistantLauncherEntry({ isQuitting: () => false, present });
    await expect(open(target)).rejects.toThrow("ASSISTANT_LAUNCHER_UNAVAILABLE");
    expect(present).not.toHaveBeenCalled();
  });
  it("rejects any destination outside the closed whitelist", async () => {
    const present = vi.fn(async () => undefined);
    const presentModelConnection = vi.fn(async () => undefined);
    const open = createAssistantLauncherEntry({ isQuitting: () => false, present, presentModelConnection });
    await expect(open("https://example.test/private" as never)).rejects.toThrow("ASSISTANT_LAUNCHER_UNAVAILABLE");
    expect(present).not.toHaveBeenCalled();
    expect(presentModelConnection).not.toHaveBeenCalled();
  });
});
