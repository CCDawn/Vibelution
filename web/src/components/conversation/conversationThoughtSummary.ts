/**
 * Collapsed thinking-lane presentation helpers (ZCode reasoning parity).
 *
 * The collapsed thought header keeps a single-line horizontal summary of the
 * latest thought sentence: the viewport hides overflow, pins the newest words
 * to the right edge and fades both edges with a CSS mask. These helpers stay
 * DOM-free so the sentence extraction and the scroll-follow gate are unit
 * testable.
 */
import {
  isThoughtLowSurrogateCode,
  isThoughtWhitespaceCode,
  THOUGHT_SUMMARY_TAIL_MAX_CHARS,
} from "./conversationThoughtText";

export type ThoughtStreamingSummary = {
  /** Identity of the source line; lets the viewport re-sync when the line changes. */
  key: string;
  text: string;
};

/** Distance from the scroll bottom that still counts as "following". */
const THOUGHT_BOTTOM_LOCK_DISTANCE_PX = 2;

export type ThoughtScrollMetrics = {
  clientHeight: number;
  scrollHeight: number;
  scrollTop: number;
};

type CachedThoughtSummary = {
  text: string;
  summary: ThoughtStreamingSummary | null;
  displayStart: number;
  /** Exclusive end offset of the last non-whitespace character. */
  lineEnd: number;
  lineIndex: number;
  /** Total line breaks in ``text``; -1 when unknown (empty/whitespace-only). */
  lineBreakCount: number;
};

let cachedThoughtSummary: CachedThoughtSummary | null = null;

function countThoughtLineBreaks(value: string, from: number, to: number): number {
  let count = 0;
  for (let index = from; index < to; index += 1) {
    const code = value.charCodeAt(index);
    if (code === 10) {
      count += 1;
    } else if (code === 13 && (index + 1 >= value.length || value.charCodeAt(index + 1) !== 10)) {
      count += 1;
    }
  }
  return count;
}

function scanThoughtSummaryTail(value: string): {
  end: number;
  displayStart: number;
  summaryText: string;
} | null {
  let end = value.length - 1;
  while (end >= 0 && isThoughtWhitespaceCode(value.charCodeAt(end))) {
    end -= 1;
  }
  if (end < 0) {
    return null;
  }
  const floor = Math.max(0, end - THOUGHT_SUMMARY_TAIL_MAX_CHARS + 1);
  let lineStart = -1;
  for (let index = end; index >= floor; index -= 1) {
    const code = value.charCodeAt(index);
    if (code === 10 || (code === 13 && value.charCodeAt(index + 1) !== 10)) {
      lineStart = index + 1;
      break;
    }
  }
  let displayStart = lineStart >= 0 ? lineStart : floor;
  if (displayStart > 0 && isThoughtLowSurrogateCode(value.charCodeAt(displayStart))) {
    displayStart -= 1;
  }
  return {
    end,
    displayStart,
    summaryText: value.slice(displayStart, end + 1).trim(),
  };
}

function resolveThoughtLineMetrics(
  value: string,
  displayStart: number,
  end: number,
  cached: CachedThoughtSummary | null,
): { lineIndex: number; lineBreakCount: number } {
  if (
    cached
    && cached.summary
    && cached.lineBreakCount >= 0
    && cached.lineIndex >= 0
    && value.length >= cached.text.length
    && (cached.text.length === 0 || cached.text.charCodeAt(cached.text.length - 1) !== 13)
    && value.startsWith(cached.text)
  ) {
    const previousLength = cached.text.length;
    const lineBreakCount = cached.lineBreakCount
      + countThoughtLineBreaks(value, previousLength, value.length);
    const continuesSameLine = displayStart === cached.displayStart
      || countThoughtLineBreaks(value, cached.lineEnd, end + 1) === 0;
    if (continuesSameLine) {
      return { lineIndex: cached.lineIndex, lineBreakCount };
    }
    if (displayStart >= previousLength) {
      return {
        lineIndex: cached.lineBreakCount
          + countThoughtLineBreaks(value, previousLength, displayStart),
        lineBreakCount,
      };
    }
  }

  // Fallback for initial/replaced text: one linear pass for both counters.
  let lineIndex = 0;
  let lineBreakCount = 0;
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code === 10 || (code === 13 && (index + 1 >= value.length || value.charCodeAt(index + 1) !== 10))) {
      lineBreakCount += 1;
      if (index < displayStart) {
        lineIndex += 1;
      }
    }
  }
  return { lineIndex, lineBreakCount };
}

/**
 * Latest thought sentence: the last non-empty line of the streamed text, with
 * the source line index as identity so repeated renders of the same line do
 * not re-trigger viewport syncs.
 *
 * Scans only the bounded tail instead of normalizing/splitting the whole text;
 * a single overlong line is trimmed to its newest ``THOUGHT_SUMMARY_TAIL_MAX_CHARS``
 * characters for display. The previous input/result is cached so unchanged
 * frames do not re-scan.
 */
export function resolveThoughtStreamingSummary(text: string): ThoughtStreamingSummary | null {
  const value = String(text ?? "");
  const cached = cachedThoughtSummary;
  if (cached && cached.text === value) {
    return cached.summary;
  }
  const scanned = scanThoughtSummaryTail(value);
  if (!scanned) {
    cachedThoughtSummary = {
      text: value,
      summary: null,
      displayStart: 0,
      lineEnd: 0,
      lineIndex: -1,
      lineBreakCount: -1,
    };
    return null;
  }
  const { lineIndex, lineBreakCount } = resolveThoughtLineMetrics(
    value,
    scanned.displayStart,
    scanned.end,
    cached,
  );
  const summary: ThoughtStreamingSummary = {
    key: String(lineIndex),
    text: scanned.summaryText,
  };
  cachedThoughtSummary = {
    text: value,
    summary,
    displayStart: scanned.displayStart,
    lineEnd: scanned.end + 1,
    lineIndex,
    lineBreakCount,
  };
  return summary;
}

export function thoughtScrollDistanceFromBottom(metrics: ThoughtScrollMetrics): number {
  return Math.max(0, metrics.scrollHeight - metrics.clientHeight - metrics.scrollTop);
}

/** True when the scroll viewport sits at (or within tolerance of) the bottom. */
export function isThoughtScrollAtBottom(metrics: ThoughtScrollMetrics): boolean {
  return thoughtScrollDistanceFromBottom(metrics) <= THOUGHT_BOTTOM_LOCK_DISTANCE_PX;
}
