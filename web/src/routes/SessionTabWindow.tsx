import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { SessionSummary } from "../api/types";
import styles from "./SessionTabWindow.styles";

// Use equal-width slots only on long rails. The scroll range must not change
// as titles, status badges and editors enter or leave the viewport.
const TAB_WIDTH = 200;
const OVERSCAN = 4;

type Props = {
  sessions: readonly SessionSummary[];
  keep: readonly (string | null | undefined)[];
  renderTab: (session: SessionSummary) => ReactNode;
};

export function SessionTabWindow({ sessions, keep, renderTab }: Props) {
  const track = useRef<HTMLDivElement>(null);
  const [focused, setFocused] = useState<string | null>(null);
  const positions = useMemo(() => new Map(sessions.map((session, i) => [session.id, i])), [sessions]);
  const [range, setRange] = useState({ start: 0, end: 10 });

  useLayoutEffect(() => {
    const strip = track.current;
    const rail = strip?.closest<HTMLElement>("[data-session-tab-rail]");
    if (!strip || !rail) return;
    const update = () => {
      // Group chips share this scroller and can change width independently.
      const viewport = rail.getBoundingClientRect();
      const origin = strip.getBoundingClientRect().left;
      const start = Math.max(0, Math.floor((viewport.left - origin) / TAB_WIDTH) - OVERSCAN);
      const end = Math.ceil((viewport.right - origin) / TAB_WIDTH) + OVERSCAN;
      setRange(old => old.start === start && old.end === end ? old : { start, end });
    };
    update();
    rail.addEventListener("scroll", update, { passive: true });
    let previousWidth = rail.clientWidth;
    const observer = new ResizeObserver(() => {
      // Keep a visible selection in view on shrink, but respect manual scroll.
      const width = rail.clientWidth;
      if (width < previousWidth) {
        const selected = strip.querySelector<HTMLElement>('[data-selected="true"]');
        if (selected) {
          const right = selected.getBoundingClientRect().right - rail.getBoundingClientRect().left;
          if (right > width && right <= previousWidth + 1) {
            selected.scrollIntoView({ block: "nearest", inline: "nearest" });
          }
        }
      }
      previousWidth = width;
      update();
    });
    observer.observe(rail);
    const group = strip.closest<HTMLElement>("[data-pane-dock-target=session-bar]");
    if (group) observer.observe(group);
    return () => {
      rail.removeEventListener("scroll", update);
      observer.disconnect();
    };
  }, [sessions.length]);

  // Keep interaction owners and keyboard endpoints mounted even on a distant
  // scroll. The parent still navigates and reorders the complete session list.
  const mounted = new Set<number>([0, sessions.length - 1]);
  for (const id of [...keep, focused]) {
    const index = id ? positions.get(id) : undefined;
    if (index !== undefined) mounted.add(index);
  }
  for (let i = range.start; i < Math.min(range.end, sessions.length); i++) mounted.add(i);
  return (
    <div ref={track} className={styles.tabTrack} style={{ width: sessions.length * TAB_WIDTH }}>
      {[...mounted].sort((a, b) => a - b).map(index => {
        const session = sessions[index];
        return (
          <div key={session.id} className={styles.tabSlot} style={{ left: index * TAB_WIDTH, width: TAB_WIDTH }}
            onFocusCapture={() => setFocused(session.id)}
            onBlurCapture={() => setFocused(null)}>
            {renderTab(session)}
          </div>
        );
      })}
    </div>
  );
}
