import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import {
  isThoughtScrollAtBottom,
  resolveThoughtStreamingSummary,
  type ThoughtStreamingSummary,
} from "./conversationThoughtSummary";
import { resolveThoughtBodyWindow } from "./conversationThoughtText";
import { VButton } from "../vui";
import styles from "./ConversationView.styles";
import thoughtWindowStyles from "./conversationThoughtWindow.styles";

/**
 * Height-capped thought body; sticks to bottom while streaming until the user
 * scrolls away from the bottom, then pauses follow until they return.
 *
 * While a unit is live the body mounts only a bounded tail window so a 900KB
 * reasoning stream does not create thousands of line nodes every frame. Once
 * the unit settles the full text is rendered; the reader can also explicitly
 * pull the full text in while it is still streaming.
 */
export function ThoughtScrollBody({
  text,
  streaming,
  className,
}: {
  text: string;
  streaming: boolean;
  className?: string;
}) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  // Starts true on every (re)mount so an expand or fresh stream follows the
  // newest content; onScroll flips it off as soon as the user leaves the bottom.
  const autoFollowBottomRef = useRef(true);
  const [fullTextRequested, setFullTextRequested] = useState(false);
  const visibleWindow = useMemo(
    () => resolveThoughtBodyWindow(text, { streaming: streaming && !fullTextRequested }),
    [fullTextRequested, streaming, text],
  );
  const handleScroll = useCallback(() => {
    const node = scrollRef.current;
    if (!node) {
      return;
    }
    autoFollowBottomRef.current = isThoughtScrollAtBottom({
      clientHeight: node.clientHeight,
      scrollHeight: node.scrollHeight,
      scrollTop: node.scrollTop,
    });
  }, []);
  useLayoutEffect(() => {
    if (!streaming) {
      return;
    }
    const node = scrollRef.current;
    if (!node) {
      return;
    }
    if (autoFollowBottomRef.current) {
      node.scrollTop = node.scrollHeight;
    }
  }, [streaming, visibleWindow.text]);
  const showTailHint = streaming && !fullTextRequested && visibleWindow.truncated;
  return (
    <>
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        className={[styles.thoughtScrollBody, className].filter(Boolean).join(" ")}
        data-thought-scroll-body="true"
        data-thought-scroll-streaming={streaming ? "true" : undefined}
        data-thought-body-truncated={visibleWindow.truncated ? "true" : undefined}
      >
        <div className={styles.thoughtBodyRail}>
          <div className={styles.codexTranscriptReasoningText}>
            {visibleWindow.lines.map((line) => (
              <span key={line.key} className={styles.thoughtLine}>
                {renderThoughtLine(line.text, line.key)}
              </span>
            ))}
          </div>
        </div>
      </div>
      {showTailHint ? (
        <div className={thoughtWindowStyles.thoughtWindowHint} data-thought-body-tail-hint="true">
          <span>…前文已折叠</span>
          <VButton
            type="button"
            contentLayout="plain"
            className={thoughtWindowStyles.thoughtWindowToggle}
            data-thought-body-show-full="true"
            onClick={() => setFullTextRequested(true)}
          >
            展开全文
          </VButton>
        </div>
      ) : null}
    </>
  );
}

/**
 * Inline code is the only rich text a reasoning unit gets: thinking is prose,
 * not a second markdown surface. Everything else stays literal.
 */
function renderThoughtLine(line: string, lineKey: string) {
  if (!line.includes("`")) {
    return line;
  }
  const parts: React.ReactNode[] = [];
  const pattern = /`([^`\n]+)`/g;
  let cursor = 0;
  let match: RegExpExecArray | null = pattern.exec(line);
  while (match) {
    if (match.index > cursor) {
      parts.push(line.slice(cursor, match.index));
    }
    parts.push(
      <code key={`${lineKey}-${match.index}`} className={styles.thoughtInlineCode}>
        {match[1]}
      </code>,
    );
    cursor = match.index + match[0].length;
    match = pattern.exec(line);
  }
  if (cursor < line.length) {
    parts.push(line.slice(cursor));
  }
  return parts;
}

/**
 * Collapsed thought summary: the latest thought sentence in one nowrap line.
 * Overflow hides and the viewport pins the newest words at the right edge;
 * short summaries stay left-aligned (the inner span's min-width fills the
 * viewport and flex-end only shifts real overflow). A CSS mask fades both
 * edges only once the line actually overflows.
 *
 * The ResizeObserver is attached once per visible summary instead of being
 * recreated on every streamed delta, and overflow is derived from observed
 * widths rather than forcing layout reads on every frame.
 */
export function ThoughtStreamingSummary({ text }: { text: string }) {
  const viewportRef = useRef<HTMLSpanElement | null>(null);
  const contentRef = useRef<HTMLSpanElement | null>(null);
  const [overflowing, setOverflowing] = useState(false);
  const summary: ThoughtStreamingSummary | null = resolveThoughtStreamingSummary(text);
  const summaryText = summary?.text ?? "";
  const hasSummary = Boolean(summary);

  useEffect(() => {
    if (!hasSummary) {
      setOverflowing(false);
      return;
    }
    const viewport = viewportRef.current;
    const content = contentRef.current;
    if (!viewport || !content) {
      return;
    }
    if (typeof ResizeObserver === "undefined") {
      return;
    }
    const measuredWidths = new Map<Element, number>();
    let disposed = false;
    const applyWidths = () => {
      if (disposed) {
        return;
      }
      const contentWidth = measuredWidths.get(content) ?? content.scrollWidth;
      const viewportWidth = measuredWidths.get(viewport) ?? viewport.clientWidth;
      setOverflowing((current) => {
        const next = contentWidth > viewportWidth + 1;
        return current === next ? current : next;
      });
    };
    const resizeObserver = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const width = entry.contentRect?.width;
        if (typeof width === "number" && Number.isFinite(width)) {
          measuredWidths.set(entry.target, width);
        }
      }
      applyWidths();
    });
    resizeObserver.observe(viewport);
    resizeObserver.observe(content);
    return () => {
      disposed = true;
      resizeObserver.disconnect();
    };
  }, [hasSummary]);

  // Fallback for environments without ResizeObserver (SSR test DOMs, legacy
  // engines): measure once when the viewport appears — never per streamed
  // delta, which is what caused layout jitter on every frame.
  useEffect(() => {
    if (!hasSummary || typeof ResizeObserver !== "undefined") {
      return;
    }
    const viewport = viewportRef.current;
    const content = contentRef.current;
    if (!viewport || !content) {
      return;
    }
    const contentWidth = content.scrollWidth > 0 ? content.scrollWidth : content.clientWidth;
    const viewportWidth = viewport.clientWidth;
    const next = contentWidth > viewportWidth + 1;
    setOverflowing((current) => (current === next ? current : next));
  }, [hasSummary]);

  if (!summary) {
    return null;
  }
  return (
    <>
      <span className={styles.timelineCellSeparator} aria-hidden="true">·</span>
      <span
        ref={viewportRef}
        className={[
          styles.thoughtStreamingSummary,
          overflowing ? styles.thoughtStreamingSummaryMasked : "",
        ].filter(Boolean).join(" ")}
        style={{ display: "flex", justifyContent: "flex-end" }}
        data-thought-streaming-summary="true"
        data-thought-summary-mask={overflowing ? "both" : "none"}
      >
        <span
          ref={contentRef}
          className={styles.thoughtStreamingSummaryText}
          style={{ minWidth: "100%", flexShrink: 0 }}
        >
          {summary.text}
        </span>
      </span>
    </>
  );
}

/**
 * Progress narration body: clamped preview while settled, full scrollable text
 * while live or expanded. No box chrome so it reads lighter than the thinking lane.
 */
export function ProgressScrollBody({
  text,
  streaming,
  clamped,
}: {
  text: string;
  streaming: boolean;
  clamped: boolean;
}) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    if (!streaming || clamped) {
      return;
    }
    const node = scrollRef.current;
    if (!node) {
      return;
    }
    node.scrollTop = node.scrollHeight;
  }, [clamped, streaming, text]);
  if (clamped) {
    return (
      <div className={styles.codexTranscriptProgressClamped} data-codex-progress-clamped="true">
        {text}
      </div>
    );
  }
  return (
    <div
      ref={scrollRef}
      className={styles.codexTranscriptProgressBody}
      data-codex-progress-body="true"
      data-codex-progress-streaming={streaming ? "true" : undefined}
    >
      <pre className={styles.codexTranscriptProgressText}>{text}</pre>
    </div>
  );
}

const PROGRESS_CLAMP_LINES = 3;
const PROGRESS_CLAMP_CHARACTERS_PER_LINE = 72;

/**
 * Codex parity: only offer an expand toggle when expanding would reveal
 * something the 3-line clamp hides; a short update stays static text.
 */
export function progressTextExceedsClamp(text: string) {
  const segments = String(text ?? "").split("\n");
  let lines = 0;
  for (const segment of segments) {
    lines += Math.max(1, Math.ceil(segment.length / PROGRESS_CLAMP_CHARACTERS_PER_LINE));
  }
  return lines > PROGRESS_CLAMP_LINES;
}

export function replaceDividerPlaceholder(template: string, token: string, value: string) {
  return template.split(`{${token}}`).join(value);
}

const THOUGHT_DURATION_TICK_MS = 1000;

/**
 * ZCode thought-duration semantics, client clock only: the timer starts at the
 * unit's first live render, ticks every second while (and only while) the unit
 * is expanded and live, and freezes when the unit settles. Units that arrive
 * already settled (history loads) have no client-clock reading — they show a
 * duration only when the server carried canonical reasoning stamps
 * (`settledDurationSeconds`, see conversationThoughtDuration.ts); otherwise
 * they render nothing rather than fabricate one.
 */
export const ThoughtDurationLabel = React.memo(function ThoughtDurationLabel({
  live,
  expanded,
  settledDurationSeconds,
  settledSecondsTemplate,
  settledMomentsLabel,
}: {
  live: boolean;
  expanded: boolean;
  /** Server-derived total for units that arrived settled; undefined when the stamps are absent. */
  settledDurationSeconds?: number;
  settledSecondsTemplate: string;
  settledMomentsLabel: string;
}) {
  const startedAtRef = useRef<number | null>(null);
  const [elapsedSeconds, setElapsedSeconds] = useState<number | null>(null);

  // First live render opens the client-side measurement window.
  useEffect(() => {
    if (live && startedAtRef.current === null) {
      startedAtRef.current = Date.now();
    }
  }, [live]);

  // Per-second cadence is tied to visibility: only an expanded live unit ticks.
  // A self-rescheduling timeout (not an interval) keeps the ticking scoped to
  // this label and clears with the effect on expand/settle changes.
  useEffect(() => {
    if (!live || !expanded || startedAtRef.current === null) {
      return undefined;
    }
    let timer: number | null = null;
    const syncElapsed = () => {
      setElapsedSeconds(
        Math.max(0, Math.round((Date.now() - (startedAtRef.current ?? Date.now())) / THOUGHT_DURATION_TICK_MS)),
      );
      timer = window.setTimeout(syncElapsed, THOUGHT_DURATION_TICK_MS);
    };
    syncElapsed();
    return () => {
      if (timer !== null) {
        window.clearTimeout(timer);
      }
    };
  }, [live, expanded]);

  // Freeze once: settle closes the window with the last honest reading.
  useEffect(() => {
    if (!live && startedAtRef.current !== null) {
      setElapsedSeconds(
        Math.max(0, Math.round((Date.now() - startedAtRef.current) / THOUGHT_DURATION_TICK_MS)),
      );
    }
  }, [live]);

  if (live) {
    // Nothing ticked yet (collapsed live unit): no duration label.
    if (elapsedSeconds === null) {
      return null;
    }
    return (
      <span
        className={styles.thoughtDuration}
        data-thought-duration="live"
      >
        <span className={styles.timelineCellSeparator} aria-hidden="true">·</span>
        {`${elapsedSeconds}s`}
      </span>
    );
  }
  // Settled: server-derived canonical stamps win (they bracket the true
  // measurement window; the client window only opens at first render), then
  // the client-clock frozen reading. Units with neither show nothing.
  const frozenSeconds = settledDurationSeconds
    ?? (startedAtRef.current !== null && elapsedSeconds !== null ? elapsedSeconds : null);
  if (frozenSeconds === null) {
    return null;
  }
  const frozenLabel = frozenSeconds < 1
    ? settledMomentsLabel
    : replaceDividerPlaceholder(settledSecondsTemplate, "seconds", String(frozenSeconds));
  return (
    <span
      className={styles.thoughtDuration}
      data-thought-duration="settled"
    >
      <span className={styles.timelineCellSeparator} aria-hidden="true">·</span>
      {frozenLabel}
    </span>
  );
});
