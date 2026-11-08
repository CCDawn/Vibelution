import { CheckCircle2, CircleAlert, Info, TriangleAlert, X } from "lucide-react";
import { useEffect, useState } from "react";
import { VIconButton, VSurface } from "../components/vui";
import { useOperationFeedbackStore, type OperationFeedbackNotice } from "./operationFeedback";
import styles from "./OperationFeedbackToasts.styles";

export function FeedbackIcon({ tone }: { tone: OperationFeedbackNotice["tone"] }) {
  const Icon = tone === "success" ? CheckCircle2 : tone === "error" ? CircleAlert : tone === "warning" ? TriangleAlert : Info;
  return <Icon size={16} aria-hidden="true" className={styles[tone]} />;
}

function FeedbackToast({ notice }: { notice: OperationFeedbackNotice }) {
  const dismiss = useOperationFeedbackStore(state => state.dismissToast);
  const [visible, setVisible] = useState(false);
  const [paused, setPaused] = useState(false);
  const [windowPaused, setWindowPaused] = useState(document.hidden);
  const zh = document.documentElement.lang !== "en";
  useEffect(() => { const timer = window.setTimeout(() => setVisible(true), 20); return () => window.clearTimeout(timer); }, []);
  useEffect(() => {
    const pause = () => setWindowPaused(true);
    const resume = () => setWindowPaused(document.hidden);
    window.addEventListener("blur", pause); window.addEventListener("focus", resume);
    document.addEventListener("visibilitychange", resume);
    return () => { window.removeEventListener("blur", pause); window.removeEventListener("focus", resume); document.removeEventListener("visibilitychange", resume); };
  }, []);
  useEffect(() => {
    if (paused || windowPaused) return;
    // Resume with a full reading interval after hover/focus instead of vanishing immediately.
    const duration = notice.tone === "success" || notice.tone === "info" ? 3_000 : 6_000;
    const fade = window.setTimeout(() => setVisible(false), duration);
    const remove = window.setTimeout(() => dismiss(notice.id), duration + 180);
    return () => { window.clearTimeout(fade); window.clearTimeout(remove); };
  }, [dismiss, notice.id, notice.updatedAt, notice.count, notice.tone, paused, windowPaused]);
  return <VSurface as="article" tone="popover" elevation="overlay" padding="compact"
    data-vui="feedback-toast"
    data-testid="operation-feedback-toast" data-tone={notice.tone}
    className={`${styles.toast} ${visible ? styles.visible : styles.hidden}`}
    onMouseEnter={() => { setPaused(true); setVisible(true); }} onMouseLeave={() => setPaused(false)}
    onFocus={() => { setPaused(true); setVisible(true); }}
    onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setPaused(false); }}>
    <FeedbackIcon tone={notice.tone} />
    <div className={styles.copy} role={notice.tone === "error" ? "alert" : "status"}>
      <span className={styles.source}>{notice.source}</span><span className={`${styles.message} ${styles.toastMessage}`}>{notice.message}</span>
    </div>
    <VIconButton variant="ghost" density="compact" label={zh ? "关闭提示" : "Dismiss message"}
      icon={<X size={14} />} onPress={() => dismiss(notice.id)} />
  </VSurface>;
}

export function OperationFeedbackToasts() {
  const toasts = useOperationFeedbackStore(state => state.toasts);
  return <aside className={styles.viewport} aria-live="polite" aria-relevant="additions text" aria-atomic={false}
    aria-label={document.documentElement.lang === "en" ? "Operation feedback" : "操作反馈"}>
    {toasts.map(notice => <FeedbackToast key={`${notice.id}:${notice.updatedAt}:${notice.count}`} notice={notice} />)}
  </aside>;
}
