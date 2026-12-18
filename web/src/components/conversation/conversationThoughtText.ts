/**
 * Bounded text windows for thought lanes.
 *
 * Streaming reasoning can grow to hundreds of kilobytes and update on every
 * animation frame. The collapsed summary and the expanded live body therefore
 * project a bounded tail window into the DOM instead of splitting and mounting
 * the whole text each frame. The source string is never truncated by these
 * helpers: callers keep the full text for settled rendering, copy, search and
 * lazy body upgrades.
 *
 * Pure and React-free so both lanes share the tail math and tests can pin the
 * budgets without mounting components.
 */

/** Collapsed one-line summary: longest tail window kept in DOM for one line. */
export const THOUGHT_SUMMARY_TAIL_MAX_CHARS = 240;
/** Expanded live body: newest lines rendered while a unit is still streaming. */
export const THOUGHT_BODY_TAIL_MAX_LINES = 80;
/** Expanded live body: newest characters rendered while a unit is still streaming. */
export const THOUGHT_BODY_TAIL_MAX_CHARS = 8000;

export type ThoughtBodyLine = {
  /** Stable identity derived from the line's absolute start offset in the source text. */
  key: string;
  text: string;
};

export type ThoughtBodyWindow = {
  /** Visible tail slice, or the whole text when within budget / not streaming. */
  text: string;
  lines: ThoughtBodyLine[];
  /** True when earlier content was omitted from the rendered DOM. */
  truncated: boolean;
  /** Number of source characters before the visible tail. */
  omittedChars: number;
};

/** JS trim() whitespace: tabs/newlines/control whitespace, NBSP, Zs, BOM, line separators. */
export function isThoughtWhitespaceCode(code: number): boolean {
  return (
    code === 32
    || (code >= 9 && code <= 13)
    || code === 0x00a0
    || code === 0x1680
    || (code >= 0x2000 && code <= 0x200a)
    || code === 0x2028
    || code === 0x2029
    || code === 0x202f
    || code === 0x205f
    || code === 0x3000
    || code === 0xfeff
  );
}

export function isThoughtLowSurrogateCode(code: number): boolean {
  return code >= 0xdc00 && code <= 0xdfff;
}

function normalizeBudget(value: number | undefined, fallback: number): number {
  const numeric = Math.floor(Number(value));
  return Number.isFinite(numeric) && numeric >= 1 ? numeric : fallback;
}

function splitWindowLines(
  slice: string,
  absoluteStart: number,
  startsMidLine: boolean,
): ThoughtBodyLine[] {
  const lines: ThoughtBodyLine[] = [];
  let lineStart = 0;
  let absoluteOffset = absoluteStart;
  let firstLine = true;
  for (let index = 0; index <= slice.length; index += 1) {
    if (index === slice.length || slice.charCodeAt(index) === 10) {
      // A head window that starts mid-line keeps a constant key while that
      // same partial line grows, so React reuses the node instead of
      // remounting it on every streamed delta.
      const key = firstLine && startsMidLine ? "partial" : String(absoluteOffset);
      lines.push({ key, text: slice.slice(lineStart, index) });
      firstLine = false;
      absoluteOffset += index - lineStart + 1;
      lineStart = index + 1;
    }
  }
  return lines;
}

/**
 * Resolve the DOM window for a thought body.
 *
 * While streaming, the window keeps at most ``maxLines`` newest lines and
 * ``maxChars`` newest characters, cutting on a `\n` boundary when the line
 * budget binds first. When settled or within budget the full text is returned
 * unchanged. Line keys are absolute source offsets so sliding the tail window
 * reuses existing line nodes instead of remounting the whole body.
 */
export function resolveThoughtBodyWindow(
  text: string,
  options: {
    streaming?: boolean;
    maxLines?: number;
    maxChars?: number;
  } = {},
): ThoughtBodyWindow {
  const value = String(text ?? "");
  const streaming = options.streaming !== false;
  const maxLines = normalizeBudget(options.maxLines, THOUGHT_BODY_TAIL_MAX_LINES);
  const maxChars = normalizeBudget(options.maxChars, THOUGHT_BODY_TAIL_MAX_CHARS);
  if (!streaming) {
    return {
      text: value,
      lines: splitWindowLines(value, 0, false),
      truncated: false,
      omittedChars: 0,
    };
  }
  const length = value.length;
  if (length === 0) {
    return {
      text: "",
      lines: splitWindowLines("", 0, false),
      truncated: false,
      omittedChars: 0,
    };
  }

  let start = Math.max(0, length - maxChars);
  if (start > 0 && start < length) {
    // Prefer starting on a line boundary rather than leaving a dangling newline
    // at the head of the window; otherwise keep surrogate pairs intact.
    if (value.charCodeAt(start) === 10) {
      start += 1;
    } else if (value.charCodeAt(start) === 13 && value.charCodeAt(start + 1) === 10) {
      start += 2;
    } else if (isThoughtLowSurrogateCode(value.charCodeAt(start))) {
      start -= 1;
    }
  }

  let lineBreaks = 0;
  for (let index = length - 1; index >= start; index -= 1) {
    if (value.charCodeAt(index) !== 10) {
      continue;
    }
    lineBreaks += 1;
    if (lineBreaks >= maxLines) {
      // Drop the line before the boundary: keep exactly maxLines newest lines.
      start = index + 1;
      break;
    }
  }

  const visible = value.slice(start);
  const startsMidLine = start > 0 && value.charCodeAt(start - 1) !== 10;
  return {
    text: visible,
    lines: splitWindowLines(visible, start, startsMidLine),
    truncated: start > 0,
    omittedChars: start,
  };
}
