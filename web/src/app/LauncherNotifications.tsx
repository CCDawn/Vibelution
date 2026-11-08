import { createContext, useCallback, useContext, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { useOperationFeedback } from "./operationFeedback";

/** Launcher presentation only. These entries never own task or conversation state. */
export type LauncherNoticeFeature = "conversation" | "approvals" | "tasks" | "assistant";

export type LauncherNoticeAction = {
  id: string;
  label: string;
  run: () => unknown | Promise<unknown>;
  pending?: boolean;
  disabled?: boolean;
};
export type LauncherNotice = {
  id: string;
  kind: "connection" | "appearance" | "history" | "theme" | "delivery";
  tone: "warning" | "info";
  title: string;
  description: string;
  labels?: string[];
  /** Affected reads, used only to compose the compact notification view. */
  features?: LauncherNoticeFeature[];
  details?: string;
  actions?: LauncherNoticeAction[];
  /** Presentation key shared with the session-only history, never a task identity. */
  historyKey?: string;
};

type Publish = (owner: string, notices: LauncherNotice[]) => void;
const PublishContext = createContext<Publish | null>(null);
const NoticesContext = createContext<LauncherNotice[]>([]);

export function LauncherNotificationProvider({ children }: { children: ReactNode }) {
  const [sources, setSources] = useState<Record<string, LauncherNotice[]>>({});
  const publish = useCallback<Publish>((owner, notices) => {
    setSources(previous => {
      if (!notices.length) {
        if (!(owner in previous)) return previous;
        const next = { ...previous };
        delete next[owner];
        return next;
      }
      return { ...previous, [owner]: notices };
    });
  }, []);
  const notices = useMemo(() => Object.values(sources).flat(), [sources]);
  return <PublishContext.Provider value={publish}><NoticesContext.Provider value={notices}>
    {children}
  </NoticesContext.Provider></PublishContext.Provider>;
}

export function useLauncherNotices() {
  return useContext(NoticesContext);
}

/** A producer publishes semantic changes only; retry callbacks always read its
 * latest render so neither polling nor a session switch leaves stale actions. */
export function usePublishLauncherNotices(notices: LauncherNotice[]): boolean {
  const publish = useContext(PublishContext);
  const owner = useId();
  const current = useRef(notices);
  const previousWarnings = useRef(new Set<string>());
  const warningHistoryKeys = useRef(new Map<string, string>());
  const feedback = useOperationFeedback(typeof document !== "undefined" && document.documentElement.lang === "en" ? "Runtime" : "运行提醒");
  const sourceRoute = typeof window === "undefined" ? "/" : `${window.location.pathname}${window.location.search}${window.location.hash}`;
  current.current = notices;
  const signature = JSON.stringify(notices.map(notice => ({
    ...notice, actions: notice.actions?.map(({ run: _run, ...action }) => action),
  })));
  useEffect(() => {
    if (!publish) return;
    const warnings = current.current.filter(notice => notice.tone === "warning");
    const historyKey = (notice: LauncherNotice) => JSON.stringify(["runtime", sourceRoute, notice.kind, notice.id]);
    for (const id of warningHistoryKeys.current.keys()) {
      if (!warnings.some(notice => notice.id === id)) warningHistoryKeys.current.delete(id);
    }
    for (const notice of warnings) {
      if (!warningHistoryKeys.current.has(notice.id)) warningHistoryKeys.current.set(notice.id, historyKey(notice));
      const key = JSON.stringify([notice.id, notice.title]);
      if (!previousWarnings.current.has(key)) feedback.report({ message: notice.title, tone: "warning", details: notice.details, key: warningHistoryKeys.current.get(notice.id) });
    }
    previousWarnings.current = new Set(warnings.map(notice => JSON.stringify([notice.id, notice.title])));
    const snapshot = current.current.map(notice => ({
      ...notice,
      id: `${owner}:${notice.id}`,
      historyKey: warningHistoryKeys.current.get(notice.id) ?? historyKey(notice),
      actions: notice.actions?.map(action => ({
        ...action,
        run: () => current.current.find(candidate => candidate.id === notice.id)
          ?.actions?.find(candidate => candidate.id === action.id)?.run(),
      })),
    }));
    publish(owner, snapshot);
    return () => publish(owner, []);
  }, [owner, publish, signature, feedback, sourceRoute]);
  return publish !== null;
}
