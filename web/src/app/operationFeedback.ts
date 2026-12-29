import type { ReactNode } from "react";
import { create } from "zustand";

import type { VToastTone } from "../components/vui";

type Notice = {
  id: number;
  message: string;
  tone: "warning" | "danger";
  targetUrl: string;
  count: number;
  read: boolean;
};

type FeedbackState = {
  notices: Notice[];
  markRead: (id?: number) => void;
  clear: () => void;
};

let nextId = 0;
// Window lifetime only. Never persist notifications to storage or the session journal.
export const useOperationFeedbackStore = create<FeedbackState>(set => ({
  notices: [],
  markRead: id => set(state => ({
    notices: state.notices.map(item => id === undefined || id === item.id ? { ...item, read: true } : item),
  })),
  clear: () => set({ notices: [] }),
}));

export function recordOperationFeedback(
  value: ReactNode,
  tone: VToastTone,
  location = typeof window === "undefined" ? "" : window.location.pathname,
) {
  if (tone !== "warning" && tone !== "danger") return;
  if (typeof value !== "string" || !value.trim()) return;
  const message = value.trim().slice(0, 500);
  // Keep only the same-app path. Queries, fragments and external targets have no place in history.
  const path = location.split(/[?#]/, 1)[0];
  const targetUrl = /^\/(?!\/)[^\\\s]*$/.test(path) ? path : "";
  useOperationFeedbackStore.setState(state => {
    const previous = state.notices.find(item =>
      item.message === message && item.tone === tone && item.targetUrl === targetUrl);
    const notice: Notice = {
      id: previous?.id ?? ++nextId, message, tone, targetUrl, count: (previous?.count ?? 0) + 1, read: false,
    };
    return { notices: [notice, ...state.notices.filter(item => item.id !== notice.id)].slice(0, 50) };
  });
}

export function useUnreadOperations() {
  return useOperationFeedbackStore(state => state.notices.reduce((sum, item) => sum + Number(!item.read), 0));
}
