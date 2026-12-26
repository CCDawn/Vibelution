import { queueLauncherOpens } from "../windows/launcherOpenQueue.js";

export type AssistantLauncherEntryTarget = "launcher" | "modelConnection";

export type AssistantLauncherEntryActions = {
  isQuitting(): boolean;
  present(): Promise<void>;
  /** Fixed main-owned destination; renderers never choose a route. */
  presentModelConnection?(): Promise<void>;
};

/** Human requests only. Opening the launcher never starts a project. */
export function createAssistantLauncherEntry(actions: AssistantLauncherEntryActions) {
  const open = queueLauncherOpens(async (target: AssistantLauncherEntryTarget) => {
    if (actions.isQuitting()) return { opened: false };
    if (target === "modelConnection" && actions.presentModelConnection) await actions.presentModelConnection();
    else if (target === "launcher") await actions.present();
    else throw new Error("ASSISTANT_LAUNCHER_UNAVAILABLE");
    return { opened: !actions.isQuitting() };
  });
  return (target: AssistantLauncherEntryTarget = "launcher") =>
    actions.isQuitting() ? Promise.resolve({ opened: false }) : open(target);
}
