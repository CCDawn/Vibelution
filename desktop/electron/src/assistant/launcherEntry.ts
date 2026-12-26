export type AssistantLauncherEntryTarget = "launcher" | "modelConnection";

export type AssistantLauncherEntryActions = {
  isQuitting(): boolean;
  present(): Promise<void>;
  /** Fixed main-owned destination; renderers never choose a route. */
  presentModelConnection?(): Promise<void>;
};

type Opened = { opened: boolean };
type Pending = {
  target: AssistantLauncherEntryTarget;
  promise: Promise<Opened>;
  resolve(value: Opened): void;
  reject(error: unknown): void;
};

/** Coalesce human requests without selecting or starting a project. Requests
 * for different fixed destinations run in order so a normal open cannot
 * swallow a model-settings navigation (or the reverse). */
export function createAssistantLauncherEntry(actions: AssistantLauncherEntryActions):
(target?: AssistantLauncherEntryTarget) => Promise<Opened> {
  let active: Pending | null = null;
  let queued: Pending | null = null;

  function start(entry: Pending): Promise<Opened> {
    active = entry;
    const operation = (async (): Promise<Opened> => {
      if (actions.isQuitting()) return { opened: false };
      if (entry.target === "modelConnection") {
        if (!actions.presentModelConnection) throw new Error("ASSISTANT_LAUNCHER_UNAVAILABLE");
        await actions.presentModelConnection();
      } else {
        await actions.present();
      }
      return { opened: !actions.isQuitting() };
    })();
    operation.then(value => {
      if (active === entry) active = null;
      entry.resolve(value);
      if (queued) {
        const next = queued;
        queued = null;
        start(next);
      }
    }, error => {
      if (active === entry) active = null;
      entry.reject(error);
      if (queued) {
        const next = queued;
        queued = null;
        start(next);
      }
    });
    return entry.promise;
  }

  return (target: AssistantLauncherEntryTarget = "launcher") => {
    if (actions.isQuitting()) return Promise.resolve({ opened: false });
    if (target !== "launcher" && target !== "modelConnection") {
      return Promise.reject(new Error("ASSISTANT_LAUNCHER_UNAVAILABLE"));
    }
    if (active?.target === target) return active.promise;
    if (queued?.target === target) return queued.promise;
    let resolve!: (value: Opened) => void;
    let reject!: (error: unknown) => void;
    const promise = new Promise<Opened>((ok, fail) => { resolve = ok; reject = fail; });
    const entry: Pending = { target, promise, resolve, reject };
    if (active) queued = entry;
    else start(entry);
    return promise;
  };
}
