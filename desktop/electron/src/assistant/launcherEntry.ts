import { queueLauncherOpens } from "../windows/launcherOpenQueue.js";

export type AssistantLauncherEntryTarget = "launcher" | "projects" | "conversation" | "modelConnection";

export type AssistantLauncherEntryActions = {
  isQuitting(): boolean;
  /** Legacy current-page presentation retained for tray/deep-link callers. */
  present(): Promise<void>;
  /** Fixed main-owned destinations; renderers never choose a route. */
  presentProjects?(): Promise<void>;
  presentConversation?(): Promise<void>;
  presentModelConnection?(): Promise<void>;
};

/** Human requests only. Opening the launcher never starts a project. */
export function createAssistantLauncherEntry(actions: AssistantLauncherEntryActions) {
  const open = queueLauncherOpens(async (target: AssistantLauncherEntryTarget) => {
    if (actions.isQuitting()) return { opened: false };
    if (target === "modelConnection" && actions.presentModelConnection) await actions.presentModelConnection();
    else if (target === "conversation" && actions.presentConversation) await actions.presentConversation();
    else if (target === "projects" && actions.presentProjects) await actions.presentProjects();
    else if (target === "launcher") await actions.present();
    else throw new Error("ASSISTANT_LAUNCHER_UNAVAILABLE");
    return { opened: !actions.isQuitting() };
  });
  return (target: AssistantLauncherEntryTarget = "launcher") =>
    actions.isQuitting() ? Promise.resolve({ opened: false }) : open(target);
}
