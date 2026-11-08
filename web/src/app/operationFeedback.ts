import { useMemo } from "react";
import { create } from "zustand";

export type OperationFeedbackTone = "success" | "error" | "warning" | "info";
export type OperationFeedbackInput = {
  message: string;
  tone: OperationFeedbackTone;
  details?: string;
  key?: string;
  retain?: boolean;
  toast?: boolean;
};
export type OperationFeedbackNotice = OperationFeedbackInput & {
  id: string;
  source: string;
  targetUrl: string;
  createdAt: number;
  updatedAt: number;
  count: number;
  read: boolean;
};

type FeedbackState = {
  notices: OperationFeedbackNotice[];
  toasts: OperationFeedbackNotice[];
  publish: (source: string, targetUrl: string, input: OperationFeedbackInput) => void;
  dismissToast: (id: string) => void;
  markRead: (ids: string[]) => void;
  clear: () => void;
};
let nextId = 0;

/** Window-lifetime presentation state only. No persistence, Session or query writes. */
export const useOperationFeedbackStore = create<FeedbackState>((set) => ({
  notices: [],
  toasts: [],
  publish: (source, targetUrl, input) => {
    const message = input.message.trim();
    if (!message) return;
    const now = Date.now();
    const retain = input.retain ?? (input.tone === "error" || input.tone === "warning");
    const key = input.key ?? JSON.stringify([source, targetUrl, input.tone, message]);
    set(state => {
      const previous = retain ? state.notices.find(notice => notice.key === key) : undefined;
      const notice: OperationFeedbackNotice = {
        ...input, message, key, source, targetUrl, retain,
        id: previous?.id ?? `operation-${++nextId}`,
        createdAt: previous?.createdAt ?? now, updatedAt: now,
        count: (previous?.count ?? 0) + 1, read: false,
      };
      return {
        notices: retain ? [notice, ...state.notices.filter(item => item.id !== notice.id)] : state.notices,
        // A short bounded stack avoids covering the work area during batch operations.
        toasts: input.toast === false ? state.toasts : [...state.toasts.filter(item => item.id !== notice.id), notice].slice(-3),
      };
    });
  },
  dismissToast: id => set(state => ({ toasts: state.toasts.filter(notice => notice.id !== id) })),
  markRead: ids => set(state => state.notices.some(notice => !notice.read && ids.includes(notice.id))
    ? { notices: state.notices.map(notice => ids.includes(notice.id) ? { ...notice, read: true } : notice) } : state),
  clear: () => set({ notices: [] }),
}));

/** Capture the originating route before an asynchronous action can outlive its page. */
export function useOperationFeedback(source: string) {
  const targetUrl = typeof window === "undefined" ? "/" : `${window.location.pathname}${window.location.search}${window.location.hash}`;
  return useMemo(() => {
    const report = (input: OperationFeedbackInput) => useOperationFeedbackStore.getState().publish(source, targetUrl, input);
    return {
      report,
      success: (message: string) => report({ message, tone: "success" }),
      error: (message: string) => report({ message, tone: "error" }),
      warning: (message: string) => report({ message, tone: "warning" }),
      info: (message: string) => report({ message, tone: "info" }),
    };
  }, [source, targetUrl]);
}
